"""Guarded streaming OAR turn orchestration and turn-fenced abort helpers."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
import inspect
import logging
import sys
import threading
import time
from types import TracebackType
from typing import TYPE_CHECKING
import uuid

if TYPE_CHECKING:
    from .oar_client import StreamEventCallback
    from .oar_deadline import OarTurnDeadline

_LOGGER = logging.getLogger(__name__)
OAR_PROMPT_SOCKET_GRACE_SECONDS = 15.0


def _oar_client_module():
    from . import oar_client
    return oar_client


def _call_abort_with_fence(
    client: object,
    session_key: str,
    *,
    expected_turn_id: str,
    timeout: float,
) -> dict[str, object]:
    oar_client = _oar_client_module()
    if isinstance(client, oar_client.OarSessionClient):
        return client.abort(session_key, expected_turn_id=expected_turn_id, timeout=timeout)
    abort_fn = getattr(client, "abort")
    kwargs: dict[str, object] = {}
    try:
        params = inspect.signature(abort_fn).parameters
        has_var_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
        if has_var_kw or "expected_turn_id" in params:
            kwargs["expected_turn_id"] = expected_turn_id
        if has_var_kw or "timeout" in params:
            kwargs["timeout"] = timeout
    except (TypeError, ValueError):
        pass
    reply = abort_fn(session_key, **kwargs)
    return reply if isinstance(reply, dict) else {}


def abort_streaming_oar_turn(
    client: object, session_key: str, turn_id: str, stream_done: threading.Event,
    *, retry_timeout: float = 5.0, rpc_timeout: float = 5.0,
) -> None:
    """Cancel only this dispatch; its control frame may arrive ahead of its prompt."""
    oar_client = _oar_client_module()
    deadline = time.monotonic() + max(0.1, retry_timeout)
    reason = "no_active_turn"
    while not stream_done.is_set():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            reply = _call_abort_with_fence(
                client, session_key, expected_turn_id=turn_id, timeout=min(max(0.25, rpc_timeout), remaining),
            )
        except oar_client.OarHostError as exc:
            if exc.code == "oar_turn_mismatch" or exc.code in oar_client.OAR_TERMINAL_SESSION_REJECTIONS:
                return
            raise
        outcome = reply.get("outcome")
        if isinstance(outcome, dict) and outcome.get("kind") == "accepted":
            return
        if not isinstance(outcome, dict) or outcome.get("code") != "no_active_turn":
            reason = str(outcome.get("code") or outcome.get("kind")) if isinstance(outcome, dict) else "invalid response"
            break
        stream_done.wait(min(0.025, remaining))
    if not stream_done.is_set():
        raise oar_client.OarHostError(
            "oar_abort_unconfirmed",
            f"OAR did not confirm cancellation of turn '{turn_id}' ({reason})",
            failure_kind="transport_lost",
        )


def _resolve_guarded_turn_id(
    prompt_params: dict[str, object] | Callable[[], dict[str, object]],
    explicit_turn_id: str | None,
) -> str:
    if isinstance(explicit_turn_id, str) and explicit_turn_id.strip():
        return explicit_turn_id.strip()
    if isinstance(prompt_params, dict):
        wire_turn = prompt_params.get("turn_id", prompt_params.get("turnId"))
        if isinstance(wire_turn, str) and wire_turn.strip():
            return wire_turn.strip()
    return f"oar-turn-{uuid.uuid4().hex[:12]}"


def _inject_turn_id(payload: dict[str, object], turn_id: str) -> dict[str, object]:
    wire_turn = payload.get("turn_id", payload.get("turnId"))
    if isinstance(wire_turn, str) and wire_turn.strip() == turn_id:
        if "turn_id" in payload:
            return payload
        return {**payload, "turn_id": turn_id}
    return {**payload, "turn_id": turn_id}


def run_guarded_oar_turn(
    client: object,
    session_key: str,
    prompt_params: dict[str, object] | Callable[[], dict[str, object]],
    *,
    turn_id: str | None = None,
    deadline: OarTurnDeadline | None = None,
    on_event: StreamEventCallback | None = None,
    idle_timeout: float | None = None,
    launch_guard: Callable[[], AbstractContextManager[object]] | None = None,
    check_running: Callable[[], None] | None = None,
    check_interval: float = 0.25,
    abort_retry_timeout: float = 5.0,
    abort_rpc_timeout: float = 5.0,
    socket_grace_seconds: float = OAR_PROMPT_SOCKET_GRACE_SECONDS,
    watcher_name: str = "loopx-oar-turn-watch",
) -> dict[str, object]:
    """Execute one guarded streaming OAR turn on ``OarSessionClient`` or a test double."""
    oar_client = _oar_client_module()
    allocated_turn_id = _resolve_guarded_turn_id(prompt_params, turn_id)
    has_deadline = deadline is not None and deadline.expires_at is not None
    connect_timeout = deadline.remaining() if has_deadline and deadline is not None else None
    stream_timeout = (
        deadline.stream_timeout(grace_seconds=socket_grace_seconds)
        if has_deadline and deadline is not None
        else None
    )

    if callable(prompt_params) or has_deadline:
        def _prepare_payload() -> dict[str, object]:
            base = prompt_params() if callable(prompt_params) else dict(prompt_params)
            resolved = (
                deadline.prompt_params(base)
                if has_deadline and deadline is not None and "timeoutMs" not in base
                else dict(base)
            )
            return _inject_turn_id(resolved, allocated_turn_id)

        stream_params: dict[str, object] | Callable[[], dict[str, object]] = _prepare_payload
    else:
        stream_params = _inject_turn_id(dict(prompt_params), allocated_turn_id)

    state_lock = threading.Lock()
    dispatch_state = "pending"
    stream_done = threading.Event()
    stop_watch = threading.Event()
    cancel_event = threading.Event()
    admission_error: list[BaseException] = []
    abort_error: list[BaseException] = []
    is_real_client = isinstance(client, oar_client.OarSessionClient)

    def _abort_active_turn() -> None:
        try:
            oar_client.abort_streaming_oar_turn(
                client, session_key, allocated_turn_id, stream_done,
                retry_timeout=abort_retry_timeout, rpc_timeout=abort_rpc_timeout,
            )
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("OAR guarded turn abort failed for session=%s turn=%s: %s", session_key, allocated_turn_id, exc)
            abort_error.append(exc)
            cancel_event.set()

    def _watch_running() -> None:
        interval = max(0.01, float(check_interval))
        while not stop_watch.wait(interval):
            if check_running is None:
                return
            try:
                check_running()
            except BaseException as exc:  # noqa: BLE001
                with state_lock:
                    if not admission_error:
                        admission_error.append(exc)
                wait_deadline = time.monotonic() + (5.0 if is_real_client else 0.05)
                while not stream_done.is_set():
                    with state_lock:
                        state = dispatch_state
                    if state == "aborted_before_send":
                        return
                    if state != "pending":
                        break
                    if not is_real_client and time.monotonic() >= wait_deadline:
                        break
                    stream_done.wait(0.01)
                if stream_done.is_set():
                    return
                _abort_active_turn()
                return

    effective_launch_guard: Callable[[], AbstractContextManager[object]] | None = launch_guard
    if check_running is not None:
        @contextmanager
        def _guarded_dispatch() -> Iterator[None]:
            nonlocal dispatch_state
            guard_cm = launch_guard() if launch_guard is not None else nullcontext()
            try:
                guard_cm.__enter__()
            except BaseException:
                with state_lock:
                    dispatch_state = "aborted_before_send"
                raise
            exc_info: tuple[type[BaseException] | None, BaseException | None, TracebackType | None] = (
                None,
                None,
                None,
            )
            try:
                with state_lock:
                    if admission_error:
                        dispatch_state = "aborted_before_send"
                        raise admission_error[0]
                    dispatch_state = "sending"
                # When an owning launch_guard is supplied, entering it already
                # validates Goal admission while holding the non-reentrant
                # registry lock; calling check_running() inside that fence
                # self-deadlocks on the same file lock.
                if launch_guard is None:
                    try:
                        check_running()
                    except BaseException as exc:  # noqa: BLE001
                        with state_lock:
                            if not admission_error:
                                admission_error.append(exc)
                            dispatch_state = "aborted_before_send"
                        raise
                yield
                with state_lock:
                    dispatch_state = "sent"
            except BaseException:
                exc_info = sys.exc_info()
                raise
            finally:
                guard_cm.__exit__(*exc_info)

        effective_launch_guard = _guarded_dispatch

    watcher: threading.Thread | None = None
    if check_running is not None:
        watcher = threading.Thread(target=_watch_running, name=watcher_name, daemon=True)
        watcher.start()

    stream_kwargs: dict[str, object] = {"timeout": stream_timeout}
    if on_event is not None:
        stream_kwargs["on_event"] = on_event
    if idle_timeout is not None:
        stream_kwargs["idle_timeout"] = idle_timeout
    if effective_launch_guard is not None:
        stream_kwargs["launch_guard"] = effective_launch_guard
    if is_real_client:
        if connect_timeout is not None:
            stream_kwargs["connect_timeout"] = connect_timeout
        if check_running is not None:
            stream_kwargs["cancel_event"] = cancel_event

    prompt_result: dict[str, object] | None = None
    stream_exc: BaseException | None = None
    try:
        prompt_stream_fn = getattr(client, "prompt_stream")
        prompt_result = prompt_stream_fn(stream_params, **stream_kwargs)
    except BaseException as exc:  # noqa: BLE001
        stream_exc = exc
    finally:
        stream_done.set()
        stop_watch.set()
        if watcher is not None:
            watcher.join(timeout=max(2.0, abort_retry_timeout + 1.0))

    if abort_error:
        cause = abort_error[0]
        if isinstance(cause, oar_client.OarHostError) and cause.code == "oar_abort_unconfirmed":
            raise cause
        raise oar_client.OarHostError(
            "oar_abort_unconfirmed",
            f"OAR could not confirm cancellation of turn '{allocated_turn_id}': {cause}",
            failure_kind="transport_lost",
        ) from cause
    if admission_error:
        if stream_exc is not None and stream_exc is not admission_error[0]:
            raise admission_error[0] from stream_exc
        raise admission_error[0]
    if stream_exc is not None:
        raise stream_exc
    if check_running is not None:
        check_running()
    assert prompt_result is not None
    return prompt_result
