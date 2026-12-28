"""Check Chat session reuse and bind cancellation to a specific OAR prompt."""

from __future__ import annotations

import inspect
import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from typing import TypedDict

from .agent import CodexChatAgentError, _host_tool_gate
from ..hosts.oar_client import (
    OAR_TERMINAL_SESSION_REJECTIONS,
    OarHostError,
    OarSessionClient,
    StreamEventCallback,
    _bound_live_status,
    _call_abort_with_fence,
    abort_streaming_oar_turn,
)


def oar_session_is_live(
    client: OarSessionClient, session_key: str, *,
    expected_model: str | None = None, expected_effort: str | None = None,
) -> bool:
    """Check a bound handle and its idle settings in a single status read."""
    try:
        telemetry = client.session_telemetry(session_key, status_only=True, timeout=5.0)
    except (OarHostError, OSError):
        return False
    status = _bound_live_status(telemetry, session_key)
    if status is None:
        return False
    # An active provider still owns its work. Only idle handles can be
    # replaced through normal resume to recover a changed selection.
    return status["kind"] == "running" or (
        (expected_model is None or telemetry.get("model") == expected_model)
        and (expected_effort is None or telemetry.get("effort") == expected_effort)
    )


def _accepts_kwarg(fn: object, name: str) -> bool:
    try:
        params = inspect.signature(fn).parameters  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return True
    return name in params or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
    )


def _session_confirmed_idle(client: object, key: str) -> bool:
    telemetry_fn = getattr(client, "session_telemetry", None)
    if not callable(telemetry_fn):
        return False
    try:
        telemetry = telemetry_fn(key, status_only=True, timeout=0.5)
    except OarHostError as exc:
        return exc.code in OAR_TERMINAL_SESSION_REJECTIONS
    except (TimeoutError, OSError):
        return False
    if not isinstance(telemetry, dict):
        return False
    live = _bound_live_status(telemetry, key)
    return (live is not None and live.get("kind") == "idle") or telemetry.get("exited") is True


class _StreamOptions(TypedDict, total=False):
    idle_timeout: float
    launch_guard: Callable[[], AbstractContextManager[object]]


class OarChatTurn:
    def __init__(self) -> None:
        self.id = uuid.uuid4().hex
        self._lock = threading.Lock()
        self._stopped = False
        self._unconfirmed = False
        self._prompt_or_end = threading.Event()
        self._dispatch: tuple[OarSessionClient, str, threading.Event] | None = None

    def prompt_started(self) -> None:
        self._prompt_or_end.set()

    def wait_for_prompt(self, timeout: float) -> bool:
        # Chat publishes the ID before the launch guard so Stop can still
        # prevent dispatch. Steering must wait for the daemon's root event.
        if not self._prompt_or_end.wait(timeout):
            return False
        with self._lock:
            return self._dispatch is not None and not self._stopped and not self._unconfirmed

    def is_unconfirmed(self) -> bool:
        with self._lock:
            return self._unconfirmed

    def mark_unconfirmed(self, client: OarSessionClient, key: str) -> None:
        with self._lock:
            self._unconfirmed = True
            if self._dispatch is None:
                self._dispatch = (client, key, threading.Event())

    def prompt(
        self, client: OarSessionClient, key: str, params: Callable[[], dict[str, object]],
        *, on_event: StreamEventCallback, timeout: float | None = None,
        idle_timeout: float | None = None,
        launch_guard: Callable[[], AbstractContextManager[object]] | None = None,
    ) -> dict[str, object]:
        done = threading.Event()

        def prepare() -> dict[str, object]:
            # prompt_stream calls this after connecting, immediately before send.
            with self._lock:
                if self._stopped:
                    raise CodexChatAgentError("The Chat turn was interrupted.", error_code="interrupted", gate=None)
                payload = {**params(), "turn_id": self.id}
                self._dispatch = (client, key, done)
                # The archive retains the prompt input UUID, not the live
                # cancellation handle. Keep one identity in both wire formats.
                if "input_id" not in payload and "inputId" not in payload:
                    payload["input_id"] = str(uuid.UUID(self.id))
                return payload

        unconfirmed = False
        try:
            kwargs: _StreamOptions = {}
            if idle_timeout is not None and _accepts_kwarg(client.prompt_stream, "idle_timeout"):
                kwargs["idle_timeout"] = idle_timeout
            if launch_guard is not None:
                kwargs["launch_guard"] = launch_guard
            return client.prompt_stream(prepare, on_event=on_event, timeout=timeout, **kwargs)
        except OarHostError as exc:
            if exc.code == "oar_abort_unconfirmed":
                unconfirmed = True
            raise
        finally:
            with self._lock:
                if unconfirmed and self._dispatch is not None:
                    self._unconfirmed = True
                else:
                    self._unconfirmed = False
                    self._dispatch = None
                    done.set()
                self._prompt_or_end.set()

    def interrupt(self) -> None:
        with self._lock:
            self._stopped = True
            self._prompt_or_end.set()
            unconfirmed = self._unconfirmed
            dispatch = self._dispatch
        if dispatch is None:
            return
        client, key, done = dispatch
        if unconfirmed:
            try:
                reply = _call_abort_with_fence(client, key, expected_turn_id=self.id, timeout=5.0)
            except OarHostError as exc:
                if exc.code != "oar_turn_mismatch" and exc.code not in OAR_TERMINAL_SESSION_REJECTIONS:
                    raise OarHostError(
                        "oar_abort_unconfirmed",
                        f"OAR did not confirm cancellation of turn '{self.id}' ({exc.code}: {exc})",
                        failure_kind="transport_lost",
                    ) from exc
            except (TimeoutError, OSError) as exc:
                raise OarHostError(
                    "oar_abort_unconfirmed",
                    f"OAR did not confirm cancellation of turn '{self.id}' ({type(exc).__name__}: {exc})",
                    failure_kind="transport_lost",
                ) from exc
            else:
                outcome = reply.get("outcome") if isinstance(reply, dict) else None
                accepted = isinstance(outcome, dict) and outcome.get("kind") == "accepted"
                no_active = isinstance(outcome, dict) and outcome.get("code") == "no_active_turn"
                if not accepted and not (no_active and _session_confirmed_idle(client, key)):
                    reason = (
                        str(outcome.get("code") or outcome.get("kind"))
                        if isinstance(outcome, dict)
                        else "invalid response"
                    )
                    raise OarHostError(
                        "oar_abort_unconfirmed",
                        f"OAR did not confirm cancellation of turn '{self.id}' ({reason})",
                        failure_kind="transport_lost",
                    )
            with self._lock:
                self._unconfirmed = False
                self._dispatch = None
                done.set()
            return
        abort_streaming_oar_turn(client, key, self.id, done)


class OarChatTurns:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._current: OarChatTurn | None = None

    @contextmanager
    def start(self) -> Iterator[OarChatTurn]:
        turn = OarChatTurn()
        with self._lock:
            if self._current is not None:
                if self._current.is_unconfirmed():
                    summary = f"Cancellation of previous turn '{self._current.id}' remains unconfirmed."
                    raise CodexChatAgentError(
                        summary,
                        error_code="oar_abort_unconfirmed",
                        gate=_host_tool_gate(
                            summary,
                            "Inspect or interrupt the active turn before sending a new prompt.",
                        ),
                    )
                raise CodexChatAgentError("Another Chat turn is active.", error_code="oar_session_busy", gate=None)
            self._current = turn
        try:
            yield turn
        finally:
            with self._lock:
                if self._current is turn and not turn.is_unconfirmed():
                    self._current = None

    def wait_for_prompt(self, turn_id: str, timeout: float) -> bool:
        with self._lock:
            turn = self._current
        return turn is not None and turn.id == turn_id and turn.wait_for_prompt(timeout)

    def current_id(self) -> str | None:
        with self._lock:
            return self._current.id if self._current is not None else None

    def has_unconfirmed(self, turn_id: str | None = None) -> bool:
        with self._lock:
            turn = self._current
        if turn is None or not turn.is_unconfirmed():
            return False
        return turn_id is None or turn.id == turn_id

    def interrupt(self, turn_id: str | None) -> None:
        with self._lock:
            turn = self._current
        if turn is not None and (turn_id is None or turn.id == turn_id):
            was_retained_unconfirmed = turn.is_unconfirmed()
            turn.interrupt()
            if was_retained_unconfirmed:
                with self._lock:
                    if self._current is turn and not turn.is_unconfirmed():
                        self._current = None
