"""The steward channel's managed-host transport backed by OAR ``dshRuntime``.

Every Chat turn runs on the resolved managed execution profile pinned strictly
read-only (``DSH_PERMISSION_MODE=read-only`` enforced by
``buildLoopxSessionOptions``). When no custom ``runner`` seam is supplied,
turns run on LoopX's persistent ``OarSessionHost`` with live event streaming
and real native ``oar.abort`` cancellation.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
import os
from pathlib import Path
import shutil
import threading
import time
from typing import Any
import uuid

from ..chat import VisibleResponseStreamFilter, _turn_prompt, parse_agent_response
from ..chat_agent import CodexChatAgentError, CodexChatTimeoutError
from ..control_plane.turn_driver.host_binding import (
    MANAGED_RUNTIME_PROBE_SCHEMA_VERSION, MANAGED_TURN_HOST, dsh_output_token_budget, managed_executor_binding,
)
from ..hosts.dsh.turn_host_adapter import (
    build_oar_dsh_session_params,
    normalize_runner_outcome,
    resolve_dsh_home,
    run_dsh_turn,
    terminal_error_reason,
    terminal_output_budget_state,
)
from ..hosts.oar_deadline import OarTurnDeadline
from ..hosts.oar_client import (
    OAR_TERMINAL_SESSION_REJECTIONS, OarHostError, OarSessionClient, default_oar_client,
    is_oar_root_event, oar_execution_engine_selected,
)
from .oar_turn import OarChatTurn

EventSink = Callable[[str, dict[str, Any]], None]

HISTORY_LIMIT = 12
STEWARD_SEGMENT_ENV = {"DSH_PERMISSION_MODE": "read-only"}
MANAGED_HOST_CHAT_TIMEOUT = "managed_host_chat_timeout"
MANAGED_HOST_CHAT_FAILED = "managed_host_chat_failed"
MANAGED_HOST_CHAT_SEGMENT_IN_FLIGHT = "managed_host_chat_segment_in_flight"
SEGMENT_HANDOFF_GRACE_SEC = 5.0


def _segment_timeout() -> CodexChatTimeoutError:
    return CodexChatTimeoutError(
        "The managed host did not finish this segment within the channel timeout.",
        gate=None, error_code=MANAGED_HOST_CHAT_TIMEOUT,
    )


def managed_dsh_chat_binding(
    environ: dict[str, str] | None = None, *, verify_installation: bool = False,
    module_probe: Callable[[str], bool] | None = None,
) -> dict[str, Any]:
    """Project the managed profile and the installation of its selected Chat engine."""
    uses_oar = oar_execution_engine_selected(environ)
    binding = managed_executor_binding(
        MANAGED_TURN_HOST, environ=environ, ordinary_dsh_uses_oar=uses_oar, module_probe=module_probe,
    )
    if uses_oar and binding["available"] is None:
        # Inventory (also read while opening other Agents' model menus) only
        # looks up the executable. Verify its native identity/version on admission.
        env = os.environ if environ is None else environ
        command = env.get("OAR_DSH_BIN", "").strip() or "dsh"
        executable = shutil.which(command, path=env.get("PATH"))
        available = executable is not None
        scope = "oar_executable"
        if verify_installation and executable is not None:
            scope = "oar_runtime"
            try:
                probe = default_oar_client().probe_runtime("dsh", executable_path=executable)
                available = probe.get("runtime_id") == "dsh" and probe.get("available") is True
            except (OarHostError, OSError, ValueError):
                available = False
        binding["available"] = available
        if not available:
            binding["unavailable_reason"] = "oar_dsh_runtime_unavailable"
        binding["runtime_probe"] = {
            "schema_version": MANAGED_RUNTIME_PROBE_SCHEMA_VERSION,
            "scope": scope, "runtime_id": "dsh", "available": available,
        }
    return binding


@dataclass
class _SegmentSlot:
    oar_turn: OarChatTurn | None = None
    thread: threading.Thread | None = None
    active: bool = False
    done: threading.Event = field(default_factory=threading.Event)
    interrupted: bool = False

    def is_active(self) -> bool:
        return self.active or (self.thread is not None and self.thread.is_alive())


@dataclass
class DshChatAdapter:
    """Chat transport for the managed DSH host, strictly read-only."""

    objective: str
    work_dir: Path
    provider: str
    model: str
    reasoning_effort: str
    session_id: str = field(default_factory=lambda: "dsh-chat-" + uuid.uuid4().hex)
    history: list[dict[str, Any]] = field(default_factory=list)
    timeout_sec: float = 600.0
    max_tokens: int | None = None
    cordis: Path | None = None
    runtime_bin: str | None = None
    runner: Callable[..., Any] | None = None
    credential: Mapping[str, str] | None = None
    oar_client: OarSessionClient | None = None
    _oar_session_key: str | None = field(default=None, init=False, repr=False)
    _oar_unhealthy: bool = field(default=False, init=False, repr=False)
    _slot: _SegmentSlot | None = field(default=None, init=False, repr=False)
    _slot_lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    @property
    def upstream_thread_id(self) -> str:
        return self.session_id

    def _uses_oar(self) -> bool:
        return self.runner is None and (
            self.oar_client is not None or oar_execution_engine_selected()
        )

    def capabilities(self) -> dict[str, Any]:
        return {
            "adapter_kind": "deepseek_harness_segment",
            "streaming": self._uses_oar(),
            "resume": True,
            "interrupt": self._uses_oar(),
            "tool_calls": False,
            "trust_scope": "read_only",
        }

    def _prompt(self, message: str, *, include_history: bool = True) -> str:
        if not include_history:
            return _turn_prompt(message)
        history_lines = [
            f"{item.get('role', 'user')}: {str(item.get('content') or '').strip()}"
            for item in self.history[-HISTORY_LIMIT:]
            if str(item.get("content") or "").strip()
        ]
        history_block = (
            "\nPrevious visible Chat messages:\n" + "\n".join(history_lines)
            if history_lines
            else ""
        )
        return f"{self.objective.strip()}{history_block}\n\n{_turn_prompt(message)}"

    def _claim_segment_slot(self, turn_deadline: OarTurnDeadline | None) -> _SegmentSlot:
        deadline = time.monotonic() + SEGMENT_HANDOFF_GRACE_SEC
        if turn_deadline is not None and turn_deadline.expires_at is not None:
            deadline = min(deadline, turn_deadline.expires_at)
        while True:
            with self._slot_lock:
                previous = self._slot
                if previous is None or not previous.is_active():
                    slot = _SegmentSlot(active=True, oar_turn=OarChatTurn() if turn_deadline is not None else None)
                    self._slot = slot
                    return slot
                prev_thread = previous.thread
                prev_done = previous.done
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                if turn_deadline is not None and deadline == turn_deadline.expires_at:
                    raise _segment_timeout()
                raise CodexChatAgentError(
                    "The managed host is still running the previous segment; "
                    "a second executor for this binding is refused.",
                    gate=None,
                    error_code=MANAGED_HOST_CHAT_SEGMENT_IN_FLIGHT,
                )
            if prev_thread is not None and prev_thread.is_alive():
                prev_thread.join(remaining)
            else:
                prev_done.wait(remaining)

    def _run_oar_turn(
        self,
        message: str,
        budget: Mapping[str, Any],
        event_sink: EventSink,
        slot: _SegmentSlot,
        deadline: OarTurnDeadline,
    ) -> dict[str, Any]:
        client = self.oar_client or default_oar_client()
        segment_env = {**dict(self.credential or {}), **STEWARD_SEGMENT_ENV}
        dsh_home = resolve_dsh_home(self.work_dir)
        dsh_home.mkdir(parents=True, exist_ok=True)
        with self._slot_lock:
            session_key = self._oar_session_key
        reusing_session = session_key is not None
        if session_key is None:
            open_params = build_oar_dsh_session_params(
                provider=self.provider,
                model=self.model,
                reasoning_effort=self.reasoning_effort,
                workspace=self.work_dir,
                dsh_home=dsh_home,
                max_tokens=budget["max_tokens"],
                cordis=self.cordis,
                runtime_bin=self.runtime_bin,
                env=segment_env,
            )
            opened = deadline.open(client, open_params, startup_timeout=65)
            session_key = str(opened["session_key"])
            native_id = str(opened.get("native_session_id") or "")
            with self._slot_lock:
                self._oar_session_key = session_key
                self._oar_unhealthy = False
                if native_id:
                    self.session_id = native_id
                already_interrupted = slot.interrupted
            if already_interrupted:
                return {
                    "final_response": "",
                    "finish_reason": "interrupted",
                    "events": [],
                    "_streamed_visible": False,
                }
        # Only prepend objective + prior visible history when opening a fresh
        # or recovered OAR session; reused persistent sessions already hold the
        # conversation transcript natively.
        prompt = self._prompt(message, include_history=not reusing_session)

        display_filter = VisibleResponseStreamFilter(protected_paths=[self.work_dir])
        streamed_visible = False

        def on_stream_event(event: dict[str, object]) -> None:
            nonlocal streamed_visible
            if slot.interrupted or not is_oar_root_event(event, self.session_id):
                return
            kind = str(event.get("kind") or "")
            if kind == "text_delta":
                delta = str(event.get("text") or "")
                visible = display_filter.feed(delta)
                if visible and not slot.interrupted:
                    streamed_visible = True
                    event_sink("answer.delta", {"text": visible})
            elif kind == "reasoning":
                event_sink("agent.phase", {"phase": "managed_host_segment", "label": "正在分析问题"})

        prepared = False

        def prepare_prompt() -> dict[str, object]:
            nonlocal prepared
            payload = deadline.prompt_params({"sessionKey": session_key, "input": prompt})
            prepared = True
            return payload

        try:
            assert slot.oar_turn is not None
            res = slot.oar_turn.prompt(client, session_key, prepare_prompt, on_event=on_stream_event, timeout=deadline.remaining())
            deadline.remaining()
        except OarHostError as exc:
            if exc.failure_kind == "executor_timeout" or exc.code == "oar_prompt_timeout":
                if not reusing_session and not prepared:
                    # A fresh session never received the visible history. Reopen
                    # it on retry so the first submitted prompt still carries it.
                    self._invalidate_oar_session(client, session_key, deadline=deadline)
                raise
            if exc.code in OAR_TERMINAL_SESSION_REJECTIONS or exc.failure_kind == "transport_lost":
                self._invalidate_oar_session(client, session_key)
            raise CodexChatAgentError(
                "The managed host failed to run this segment.",
                gate=None,
                error_code=MANAGED_HOST_CHAT_FAILED,
            ) from exc

        raw_outcome = res.get("outcome")
        outcome: dict[str, Any] = raw_outcome if isinstance(raw_outcome, dict) else {}
        if not slot.interrupted and res.get("kind") == "interrupted" and res.get("interrupted_by") == "timeout":
            raise _segment_timeout()
        if slot.interrupted or res.get("kind") == "interrupted" or outcome.get("kind") in {"aborted", "interrupted"}:
            with self._slot_lock:
                slot.interrupted = True
            return {
                "final_response": str(res.get("text") or ""),
                "finish_reason": "interrupted",
                "events": [],
                "_streamed_visible": streamed_visible,
            }
        tail = display_filter.finish()
        if tail and not slot.interrupted:
            streamed_visible = True
            event_sink("answer.delta", {"text": tail})
        if res.get("kind") in {"rejected", "handled"} or outcome.get("kind") != "completed":
            if outcome.get("failure") == "limit_reached":
                return {
                    "final_response": str(res.get("text") or ""),
                    "finish_reason": "max-tokens",
                    "events": [],
                    "_streamed_visible": streamed_visible,
                }
            if (
                (res.get("kind") == "rejected" and str(res.get("code") or "") in OAR_TERMINAL_SESSION_REJECTIONS)
                or (outcome.get("kind") == "failed" and outcome.get("failure") == "runtime_exited")
            ):
                self._invalidate_oar_session(client, session_key)
            raise CodexChatAgentError(
                "The managed host failed to run this segment.",
                gate=None,
                error_code=MANAGED_HOST_CHAT_FAILED,
            )
        return {
            "final_response": str(res.get("text") or ""),
            "finish_reason": "stop",
            "events": [],
            "_streamed_visible": streamed_visible,
        }

    def _run_custom_runner(self, prompt: str, budget: Mapping[str, Any], slot: _SegmentSlot) -> dict[str, Any]:
        runner = self.runner or run_dsh_turn
        segment_env = {**dict(self.credential or {}), **STEWARD_SEGMENT_ENV}
        outcome: dict[str, Any] = {}
        failure: list[BaseException] = []

        def run() -> None:
            try:
                raw_out = runner(
                    prompt=prompt,
                    session_id=self.session_id,
                    workspace=self.work_dir,
                    session_root=resolve_dsh_home(self.work_dir),
                    provider=self.provider,
                    model=self.model,
                    reasoning_effort=self.reasoning_effort,
                    max_tokens=budget["max_tokens"],
                    cordis=self.cordis,
                    runtime_bin=self.runtime_bin,
                    request_timeout_seconds=self.timeout_sec,
                    env=segment_env,
                )
                if isinstance(raw_out, str):
                    outcome.update({"final_response": raw_out, "finish_reason": None, "events": []})
                elif isinstance(raw_out, dict):
                    outcome.update(normalize_runner_outcome(raw_out))
                else:
                    raise CodexChatAgentError(
                        "The managed host returned an unreadable segment result.",
                        gate=None,
                        error_code=MANAGED_HOST_CHAT_FAILED,
                    )
            except BaseException as exc:  # noqa: BLE001
                failure.append(exc)

        worker = threading.Thread(target=run, name="loopx-dsh-chat-segment", daemon=True)
        slot.thread = worker
        worker.start()
        worker.join(self.timeout_sec)
        if worker.is_alive():
            raise _segment_timeout()
        if failure:
            error = failure[0]
            if isinstance(error, CodexChatAgentError):
                raise error
            raise CodexChatAgentError(
                "The managed host failed to run this segment.",
                gate=None,
                error_code=MANAGED_HOST_CHAT_FAILED,
            ) from error
        return outcome

    def start_turn(self, message: str, event_sink: EventSink) -> dict[str, Any]:
        deadline = OarTurnDeadline(self.timeout_sec) if self._uses_oar() else None
        slot = self._claim_segment_slot(deadline)
        try:
            budget = dsh_output_token_budget(self.max_tokens)
            if not budget["valid"]:
                raise CodexChatAgentError(
                    "The managed host requires a positive per-request output-token limit.",
                    gate=None,
                    error_code="invalid_output_token_limit",
                )
            event_sink("turn.started", {"upstream_turn_id": slot.oar_turn.id if slot.oar_turn else self.session_id})
            event_sink("agent.phase", {"phase": "managed_host_segment", "label": "正在托管宿主上处理"})
            outcome = (
                self._run_oar_turn(message, budget, event_sink, slot, deadline)
                if deadline is not None
                else self._run_custom_runner(self._prompt(message), budget, slot)
            )
            if terminal_error_reason(outcome) is not None:
                raise CodexChatAgentError(
                    "The managed host failed to run this segment.",
                    gate=None, error_code=MANAGED_HOST_CHAT_FAILED,
                )
            budget_state = terminal_output_budget_state(outcome)
            if budget_state is not None:
                raise CodexChatAgentError(
                    "The managed host exhausted its per-request output budget. "
                    "No answer was accepted; inspect the session before a bounded recovery.",
                    gate=None,
                    error_code=f"dsh_output_budget_exhausted_{budget_state}",
                )
            raw = str(outcome.get("final_response") or "").strip()
            if not raw:
                raise CodexChatAgentError(
                    "The managed host returned no answer for this segment.",
                    gate=None,
                    error_code=MANAGED_HOST_CHAT_FAILED,
                )
            response = parse_agent_response(
                raw,
                protected_paths=[self.work_dir],
                team_plan_context=getattr(self, "team_plan_context", None),
            )
            if slot.interrupted:
                return response
            self.history.extend([
                {"role": "user", "content": message},
                {"role": "assistant", "content": str(response.get("message") or "")},
            ])
            del self.history[:-HISTORY_LIMIT]
            if not outcome.get("_streamed_visible"):
                event_sink("answer.delta", {"text": str(response.get("message") or "")})
            event_sink("answer.final", {"response": response})
            return response
        except OarHostError as exc:
            if exc.failure_kind == "executor_timeout" or exc.code == "oar_prompt_timeout":
                raise _segment_timeout() from exc
            raise
        finally:
            with self._slot_lock:
                slot.active = False
                slot.done.set()

    def interrupt_turn(self, turn_id: str | None = None) -> None:
        with self._slot_lock:
            slot = self._slot
            if slot is None or not slot.is_active():
                return
            turn = slot.oar_turn
            if turn is not None and turn_id is not None and turn.id != turn_id:
                return
            slot.interrupted = True
        if turn is not None:
            turn.interrupt()

    def _invalidate_oar_session(
        self, client: OarSessionClient, session_key: str, *, deadline: OarTurnDeadline | None = None,
    ) -> None:
        with self._slot_lock:
            if self._oar_session_key != session_key:
                return
            self._oar_session_key = None
            self._oar_unhealthy = True
        try:
            # The executor may have exited while its session is still registered on Core.
            if deadline is None:
                client.close_session(session_key, existing_host_only=True)
            else:
                deadline.close(client, session_key)
        except (OarHostError, OSError):
            pass

    def close_session(self) -> None:
        with self._slot_lock:
            session_key = self._oar_session_key
            self._oar_session_key = None
        if session_key is not None:
            try:
                (self.oar_client or default_oar_client()).close_session(session_key, existing_host_only=True)
            except Exception:
                pass

    def healthcheck(self) -> bool:
        with self._slot_lock:
            return not self._oar_unhealthy
