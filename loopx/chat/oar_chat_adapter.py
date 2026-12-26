"""Unified Chat adapter over LoopX's persistent ``OarSessionHost``.

Exposes OAR built-in runtimes through ``OarSessionClient`` with streaming
deltas, real handshake model confirmation, fail-closed permission-mode
enforcement (rejecting ``read_only`` when the selected runtime has no verified
native read-only boundary), fail-closed rejection on non-completed turn
outcomes, native abort, and session cleanup.
"""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Mapping
from contextlib import AbstractContextManager, nullcontext
import copy
from dataclasses import dataclass, field
import math
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading
import time
from typing import Any, Callable
import uuid

from ..chat import VisibleResponseStreamFilter, _turn_prompt, parse_agent_response
from .agent import CodexChatAgentError, CodexChatTimeoutError, _host_tool_gate
from ..presentation.codex_activity import OarActivitySteps
from ..hosts.oar_client import (
    DEFAULT_RPC_TIMEOUT_SECONDS,
    OAR_TERMINAL_SESSION_REJECTIONS,
    OarHostError,
    OarSessionClient,
    _bound_live_status,
    default_oar_client,
    is_oar_root_event,
)

from .oar_turn import OarChatTurn, OarChatTurns, oar_session_is_live
from .context_usage import context_usage_from_oar_result

EventSink = Callable[[str, dict[str, Any]], None]


_OAR_TIMEOUT_PUBLIC_SUMMARIES: dict[str, str] = {
    "oar_host_startup_timeout": "turn timed out while starting the runtime host.",
    "oar_open_timeout": "turn timed out while opening the runtime session.",
    "oar_prompt_timeout": "turn timed out waiting for the runtime.",
    "oar_host_startup_failed": "runtime host failed to start.",
}


def public_oar_startup_summary(label: str, exc: OarHostError | OSError) -> str:
    """Return a user-safe startup summary without daemon stderr details.

    Startup failures can embed local paths and tracebacks in ``exc.message``;
    only the typed code and an allow-listed public sentence are surfaced.
    """
    code = getattr(exc, "code", None)
    reason = _OAR_TIMEOUT_PUBLIC_SUMMARIES.get(code or "")
    if reason:
        return f"{label} OAR session could not start: {reason}"
    if isinstance(exc, OSError):
        return f"{label} OAR session could not start: {type(exc).__name__}."
    return f"{label} OAR session could not start: {code or 'provider_error'}."


def classify_oar_timeout(
    exc: OarHostError,
    *,
    label: str,
    hard_expired: bool,
) -> tuple[str, str]:
    """Classify an OAR timeout without misreporting non-idle timeouts or leaking internals."""
    if exc.code == "oar_idle_timeout":
        return "idle_timeout", f"{label} turn stopped producing activity."
    if hard_expired:
        return "hard_timeout", f"{label} turn reached its hard time limit."
    reason = _OAR_TIMEOUT_PUBLIC_SUMMARIES.get(exc.code, "turn timed out.")
    return "executor_timeout", f"{label} {reason}"


def _oar_chat_error(
    label: str,
    summary: str,
    *,
    error_code: str = "provider_error",
    action: str | None = None,
) -> CodexChatAgentError:
    return CodexChatAgentError(
        summary,
        error_code=error_code,
        gate=_host_tool_gate(
            summary,
            action or f"Check the local {label} installation and authentication, then retry.",
        ),
    )


_OAR_MODEL_OPTIONS_CACHE_TTL_SECONDS = 120.0
_OAR_MODEL_OPTIONS_CACHE_MAX_ENTRIES = 32


@dataclass
class _OarModelOptionsFlight:
    event: threading.Event
    generation: int
    seq: int
    result: dict[str, Any] | None = None
    error: BaseException | None = None


_oar_model_options_lock = threading.Lock()
_oar_model_options_cache: OrderedDict[tuple[str, str, str], tuple[float, dict[str, Any]]] = OrderedDict()
_oar_model_options_inflight: dict[tuple[str, str, str], _OarModelOptionsFlight] = {}
_oar_model_options_key_seq: dict[tuple[str, str, str], int] = {}
_oar_model_options_cache_generation = 0


def clear_oar_model_options_cache() -> None:
    """Clear the bounded in-memory OAR model catalog cache (used by tests)."""
    global _oar_model_options_cache_generation
    with _oar_model_options_lock:
        _oar_model_options_cache_generation += 1
        _oar_model_options_cache.clear()
        _oar_model_options_inflight.clear()
        _oar_model_options_key_seq.clear()


def _probe_oar_chat_model_options(
    work_dir: Path, *, agent_id: str, runtime_id: str, display_name: str,
) -> dict[str, Any]:
    from ..capabilities.native_chat.model_settings import normalize_agent_model_id
    from .acp import _compact_label

    try:
        probe = default_oar_client().probe_runtime(runtime_id, cwd=str(work_dir), include_models=True)
    except OarHostError as exc:
        raise _oar_chat_error(display_name, f"Could not read the local {display_name} model catalog.",
                              error_code="provider_unavailable") from exc
    if probe.get("available") is not True:
        raise _oar_chat_error(display_name, f"The {display_name} CLI is unavailable.", error_code="provider_unavailable")
    listing = probe.get("models")
    if isinstance(listing, dict) and listing.get("kind") == "unauthenticated":
        raise _oar_chat_error(display_name, f"Sign in to the local {display_name} CLI and retry.",
                              error_code="authentication_required")
    options = []
    selected = None
    if isinstance(listing, dict) and listing.get("kind") == "ok":
        for item in listing["models"]:
            if item.get("disabled"):
                continue
            value = normalize_agent_model_id(item["id"])
            options.append({"value": value, "label": _compact_label(item.get("displayName"), fallback=value),
                            "reasoning_efforts": [normalize_agent_model_id(level) for level in item.get("effortLevels", [])]})
            if item.get("default") is True:
                selected = value
    return {"agent_id": agent_id, "oar_runtime_id": runtime_id, "supported": bool(options),
            "model": {"id": "model", "label": "Model", "selected": selected, "options": options}}


def oar_chat_model_options(
    work_dir: Path, *, agent_id: str, runtime_id: str, display_name: str, force_refresh: bool = False,
) -> dict[str, Any]:
    """Read one OAR runtime's creation-form choices without opening a Chat turn.

    Caches only successful, non-empty catalogs with bounded LRU+TTL eviction and
    coalesces concurrent probes per ``(agent_id, runtime_id, resolved work_dir)``.
    """
    cache_key = (agent_id, runtime_id, str(Path(work_dir).resolve()))
    leader = False
    with _oar_model_options_lock:
        if not force_refresh:
            cached = _oar_model_options_cache.get(cache_key)
            if cached is not None:
                stored_at, payload = cached
                if time.monotonic() - stored_at < _OAR_MODEL_OPTIONS_CACHE_TTL_SECONDS:
                    _oar_model_options_cache.move_to_end(cache_key)
                    return copy.deepcopy(payload)
                _oar_model_options_cache.pop(cache_key, None)
            flight = _oar_model_options_inflight.get(cache_key)
        else:
            flight = None
        if flight is None:
            seq = _oar_model_options_key_seq.get(cache_key, 0) + 1
            _oar_model_options_key_seq[cache_key] = seq
            flight = _OarModelOptionsFlight(
                event=threading.Event(),
                generation=_oar_model_options_cache_generation,
                seq=seq,
            )
            _oar_model_options_inflight[cache_key] = flight
            leader = True

    if not leader:
        flight.event.wait()
        if flight.error is not None:
            raise flight.error
        assert flight.result is not None
        return copy.deepcopy(flight.result)

    try:
        result = _probe_oar_chat_model_options(
            work_dir, agent_id=agent_id, runtime_id=runtime_id, display_name=display_name,
        )
        flight.result = copy.deepcopy(result)
        model_info = result.get("model")
        has_options = isinstance(model_info, dict) and bool(model_info.get("options"))
        if result.get("supported") is True and has_options:
            with _oar_model_options_lock:
                if (
                    _oar_model_options_cache_generation == flight.generation
                    and _oar_model_options_key_seq.get(cache_key) == flight.seq
                ):
                    _oar_model_options_cache[cache_key] = (time.monotonic(), copy.deepcopy(result))
                    _oar_model_options_cache.move_to_end(cache_key)
                    while len(_oar_model_options_cache) > _OAR_MODEL_OPTIONS_CACHE_MAX_ENTRIES:
                        _oar_model_options_cache.popitem(last=False)
        return copy.deepcopy(result)
    except BaseException as exc:
        flight.error = exc
        raise
    finally:
        with _oar_model_options_lock:
            if _oar_model_options_inflight.get(cache_key) is flight:
                _oar_model_options_inflight.pop(cache_key, None)
        flight.event.set()


DEFAULT_AGY_OAR_MAX_TRANSCRIPT_BYTES = 12 * 1024 * 1024
_AGY_THREAD_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_AGY_STREAM_TIMEOUT_MARKERS = ("stream idle timeout", "context deadline exceeded")


def _agy_idle_override() -> float | None:
    """Silence alone is not a failure. Honor an explicit operator limit."""
    try:
        seconds = float(os.environ.get("LOOPX_MANAGED_OAR_IDLE_TIMEOUT_SECONDS", "0"))
    except ValueError:
        return None
    return seconds if math.isfinite(seconds) and seconds > 0 else None


def _agy_oar_max_transcript_bytes() -> int:
    raw = os.environ.get("LOOPX_AGY_MAX_TRANSCRIPT_BYTES")
    if raw is not None and raw.strip():
        try:
            return int(raw.strip())
        except ValueError:
            return DEFAULT_AGY_OAR_MAX_TRANSCRIPT_BYTES
    return DEFAULT_AGY_OAR_MAX_TRANSCRIPT_BYTES


def _latest_terminal_managed_failure_or_untyped(controller: Any, session: Mapping[str, Any]) -> bool:
    if session.get("last_error_code") in {"idle_timeout", "upstream_stream_timeout", "executor_timeout"}:
        return True
    sid = str(session.get("session_id") or "")
    if not sid:
        return False
    from .store import TERMINAL_TURN_STATES

    store = controller.store
    seen: set[str] = set()
    try:
        messages = store.messages(sid)
    except Exception:
        return False
    for row in reversed(messages):
        tid = row.get("turn_id") if isinstance(row, Mapping) else None
        if not isinstance(tid, str) or not tid or tid in seen:
            continue
        seen.add(tid)
        if len(seen) > 16:
            break
        try:
            turn = store.load_turn(sid, tid)
        except Exception:
            continue
        if not isinstance(turn, Mapping) or turn.get("origin") != "native_loopx":
            continue
        if turn.get("status") not in TERMINAL_TURN_STATES:
            continue
        if turn.get("error_code") in {"idle_timeout", "upstream_stream_timeout", "executor_timeout"}:
            return True
        nlx = (turn.get("response") or {}).get("native_loopx") if isinstance(turn.get("response"), Mapping) else None
        if isinstance(nlx, Mapping):
            if nlx.get("error_code") in {"idle_timeout", "upstream_stream_timeout", "executor_timeout"}:
                return True
            if nlx.get("result_kind") == "wait":
                from ..capabilities.native_chat.managed_progress import stopped_wait_reason

                # Older host-only results carry the explicit diagnostic inline.
                if "receipt" not in nlx:
                    host = nlx.get("host_result")
                    return isinstance(host, Mapping) and host.get("classification") == "no_typed_host_result"
                if turn.get("session_id") != sid:
                    return False
                return stopped_wait_reason(controller, store, turn, nlx) == "no_typed_host_result"
        return False
    return False


def should_rotate_bloated_agy_oar_thread(
    controller: Any, *, session: Mapping[str, Any], selected_agent: str, native_resume: str | None,
) -> bool:
    """Rotate managed agy-cli OAR sessions off bloated or stream-stalled upstream threads."""
    if not (session.get("managed_agent_id") and selected_agent == "agy-cli" and native_resume):
        return False
    if not _AGY_THREAD_ID_RE.fullmatch(native_resume):
        return False
    max_bytes = _agy_oar_max_transcript_bytes()
    if max_bytes <= 0:
        return False
    brain_root_raw = os.environ.get("LOOPX_AGY_BRAIN_ROOT")
    brain_root = (
        Path(brain_root_raw).expanduser()
        if brain_root_raw and brain_root_raw.strip()
        else Path.home() / ".gemini" / "antigravity-cli" / "brain"
    )
    transcript = brain_root / native_resume / ".system_generated" / "logs" / "transcript.jsonl"
    try:
        size = transcript.stat().st_size if transcript.is_file() else 0
    except OSError:
        size = 0
    if size >= max_bytes:
        return True
    if not _latest_terminal_managed_failure_or_untyped(controller, session):
        return False
    if size >= max(1, max_bytes // 3):
        return True
    if size > 0:
        try:
            with transcript.open("rb") as fh:
                fh.seek(max(0, size - 4096))
                tail = fh.read().decode("utf-8", errors="replace").lower()
            if any(marker in tail for marker in _AGY_STREAM_TIMEOUT_MARKERS):
                return True
        except OSError:
            pass
    return False


@dataclass
class OarChatAdapter:
    """First-class LoopX Chat adapter backed directly by ``OarSessionClient``."""

    runtime_id: str
    display_name: str
    work_dir: Path
    session_id: str
    executable: str | None = None
    context_summary: str = ""
    requested_model: str | None = None
    requested_reasoning_effort: str | None = None
    resolved_model: str | None = None
    resolved_reasoning_effort: str | None = None
    service_tier: str | None = None
    resumed: bool = False
    permission_mode: str = "read_only"
    idle_timeout_sec: float | None = None
    hard_timeout_sec: float | None = None
    oar_client: OarSessionClient | None = None
    oar_scripted_turns: list[dict[str, Any]] | None = None
    # A requested resume id alone does not attest the native thread on a new connection.
    confirmed_native_id: str | None = field(default=None, init=False, repr=False)
    _oar_session_key: str | None = field(default=None, init=False, repr=False)
    _accepts_images: bool = field(default=False, init=False, repr=False)
    _accepts_steering_images: bool = field(default=False, init=False, repr=False)
    _turns: OarChatTurns = field(default_factory=OarChatTurns, init=False, repr=False)
    _unhealthy: bool = field(default=False, init=False, repr=False)
    context_generation: str = field(default_factory=lambda: uuid.uuid4().hex, init=False, repr=False)
    _turn_prompt_primed: bool = field(default=False, init=False, repr=False)
    _launch_guard: Callable[[], AbstractContextManager[None]] | None = field(default=None, init=False, repr=False)
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    @property
    def upstream_thread_id(self) -> str:
        return self.session_id

    @property
    def current_model_id(self) -> str | None:
        return self.resolved_model

    @property
    def model_settings(self) -> dict[str, str | None]:
        return {
            "agent_reasoning_effort": self.resolved_reasoning_effort,
            "agent_service_tier": self.service_tier,
        }

    @classmethod
    def start(
        cls,
        *,
        runtime_id: str,
        display_name: str,
        work_dir: Path,
        executable: str | None = None,
        resume_thread_id: str | None = None,
        context_summary: str = "",
        model: str | None = None,
        reasoning_effort: str | None = None,
        permission_mode: str = "read_only",
        idle_timeout_sec: float | None = None,
        hard_timeout_sec: float | None = None,
        oar_client: OarSessionClient | None = None,
        oar_scripted_turns: list[dict[str, Any]] | None = None,
    ) -> "OarChatAdapter":
        resolved_bin: str | None = None
        if executable:
            candidate = (
                executable
                if Path(executable).is_absolute() and Path(executable).exists()
                else shutil.which(executable)
            )
            if not candidate and oar_client is None:
                raise _oar_chat_error(
                    display_name,
                    f"{display_name} CLI executable '{executable}' was not found.",
                    error_code="executable_not_found",
                )
            resolved_bin = str(candidate) if candidate else executable
        adapter = cls(
            runtime_id=runtime_id,
            display_name=display_name,
            work_dir=work_dir.resolve(),
            session_id=resume_thread_id or str(uuid.uuid4()),
            executable=resolved_bin,
            context_summary=context_summary,
            requested_model=model,
            requested_reasoning_effort=reasoning_effort,
            resumed=bool(resume_thread_id),
            permission_mode=permission_mode,
            idle_timeout_sec=idle_timeout_sec,
            hard_timeout_sec=hard_timeout_sec,
            oar_client=oar_client,
            oar_scripted_turns=oar_scripted_turns,
        )
        # Open session eagerly so handshake metadata (real model/effort/native_id)
        # and availability errors surface cleanly at session start.
        adapter._ensure_oar_session()
        return adapter

    @property
    def accepts_images(self) -> bool:
        return self._accepts_images

    @property
    def accepts_steering_images(self) -> bool:
        return self._accepts_steering_images

    def capabilities(self) -> dict[str, Any]:
        return {
            "adapter_kind": "oar_runtime",
            "oar_runtime_id": self.runtime_id,
            "permission_mode": self.permission_mode,
            "streaming": True,
            "resume": True,
            "interrupt": True,
            "steering": True,
            "tool_calls": True,
        }

    def _ensure_oar_session(self) -> tuple[OarSessionClient, str]:
        client = self.oar_client or default_oar_client()
        with self.lock:
            if self._oar_session_key is not None:
                return client, self._oar_session_key
            open_params: dict[str, object] = {
                "runtimeId": self.runtime_id,
                "cwd": str(self.work_dir),
                "permissionMode": self.permission_mode,
            }
            if self.executable and self.runtime_id != "scripted":
                open_params["executablePath"] = self.executable
            if self.requested_model:
                open_params["model"] = self.requested_model
            if self.requested_reasoning_effort:
                open_params["effort"] = self.requested_reasoning_effort
            if self.resumed and self.session_id:
                open_params["resume"] = self.session_id
            if self.oar_scripted_turns is not None:
                open_params["scriptedTurns"] = self.oar_scripted_turns
            try:
                opened = client.open_session(open_params)
            except OarHostError as exc:
                self._unhealthy = True
                raise _oar_chat_error(
                    self.display_name,
                    public_oar_startup_summary(self.display_name, exc),
                    error_code=exc.failure_kind or exc.code,
                ) from exc
            self._oar_session_key = str(opened["session_key"])
            capabilities = opened.get("capabilities")
            self._accepts_images = isinstance(capabilities, Mapping) and capabilities.get("images") is True
            self._accepts_steering_images = (
                self._accepts_images
                and isinstance(capabilities, Mapping)
                and capabilities.get("steer") is True
            )
            self._unhealthy = False
            observed_id = opened.get("native_session_id")
            self.confirmed_native_id = observed_id if isinstance(observed_id, str) else None
            native_id = str(observed_id or "")
            if native_id:
                self.session_id = native_id
            # Record ONLY confirmed values observed from the runtime handshake.
            observed_model = opened.get("model")
            if isinstance(observed_model, str) and observed_model.strip():
                self.resolved_model = observed_model.strip()
            observed_effort = opened.get("effort")
            if isinstance(observed_effort, str) and observed_effort.strip():
                self.resolved_reasoning_effort = observed_effort.strip()
            observed_tier = opened.get("service_tier")
            if isinstance(observed_tier, str) and observed_tier.strip():
                self.service_tier = observed_tier.strip()
            return client, self._oar_session_key

    def _validate_native_task_policy(self, policy: Mapping[str, object]) -> dict[str, Any]:
        if self._launch_guard is None:
            raise ValueError("native Task transport requires the current host launch guard")
        if self.permission_mode != "unrestricted_explicit":
            raise ValueError(
                "OAR native Task transport requires an explicitly authorized unrestricted_explicit session"
            )
        from .endpoint_catalog import OAR_MANAGED_UNRESTRICTED_RUNTIME_IDS

        if not (
            self.runtime_id in OAR_MANAGED_UNRESTRICTED_RUNTIME_IDS
            or (self.runtime_id == "scripted" and self.oar_client is not None)
        ):
            raise ValueError(
                f"OAR runtime '{self.runtime_id}' is not authorized for managed native Task execution"
            )
        if not isinstance(policy, Mapping):
            raise ValueError("native Task policy must be a mapping")
        if (
            policy.get("type") != "unrestricted_explicit"
            or policy.get("permissionMode") != "unrestricted_explicit"
            or policy.get("sandboxEnforced") is not False
            or policy.get("readOnlyEnforced") is not False
        ):
            raise ValueError(
                "OAR Antigravity native Task transport cannot enforce Codex readOnly/workspaceWrite sandboxes; "
                "require explicit unrestricted_explicit policy disclosure"
            )
        workspace_raw = policy.get("workspacePath")
        if workspace_raw is not None:
            if not isinstance(workspace_raw, str) or not workspace_raw.strip():
                raise ValueError("native Task policy workspacePath must be a non-empty path")
            if Path(workspace_raw).resolve() != self.work_dir.resolve():
                raise ValueError("native Task policy workspacePath does not match the bound OAR session workspace")
        policy_runtime = policy.get("oarRuntimeId")
        if policy_runtime is not None and self.runtime_id != "scripted" and policy_runtime != self.runtime_id:
            raise ValueError("native Task policy oarRuntimeId does not match the bound OAR session runtime")
        return {
            "type": "unrestricted_explicit",
            "permissionMode": "unrestricted_explicit",
            "oarRuntimeId": str(policy_runtime or self.runtime_id),
            "sandboxEnforced": False,
            "readOnlyEnforced": False,
            "workspacePath": str(self.work_dir.resolve()),
            **(
                {"admittedWriteScope": str(policy["admittedWriteScope"])}
                if isinstance(policy.get("admittedWriteScope"), str) and policy["admittedWriteScope"]
                else {}
            ),
        }

    def start_turn(self, message: str, event_sink: EventSink | None = None) -> dict[str, Any]:
        with self._turns.start() as turn:
            return self._run_turn(message, event_sink, turn, launch_guard=self._launch_guard)

    def start_turn_with_attachments(
        self, message: str, event_sink: EventSink | None, attachments: list[dict[str, Any]],
    ) -> dict[str, Any]:
        from .attachments import materialize_oar_attachments

        if self.permission_mode != "unrestricted_explicit":
            raise ValueError("This endpoint does not allow local image input")
        with self._turns.start() as turn, tempfile.TemporaryDirectory(prefix="loopx-oar-attach-") as folder:
            _, images = materialize_oar_attachments(attachments, Path(folder), images_only=True)
            return self._run_turn(message, event_sink, turn, images=images, launch_guard=self._launch_guard)

    def start_native_task_turn(
        self,
        message: str,
        event_sink: EventSink | None,
        policy: Mapping[str, object],
        *,
        attachments: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Transport one Core-admitted native Task through the current launch guard.

        OAR Antigravity has no verified native readOnly/workspaceWrite sandbox,
        so this method enforces explicit ``unrestricted_explicit`` policy
        disclosure and rejects Codex sandbox policy claims fail-closed.
        """
        text = str(message or "")
        if not text.strip():
            raise ValueError("user message is required")
        disclosure = self._validate_native_task_policy(policy)
        if attachments and self.permission_mode != "unrestricted_explicit":
            raise ValueError("This endpoint does not allow local image input")
        with self._turns.start() as turn, (
            tempfile.TemporaryDirectory(prefix="loopx-oar-attach-") if attachments else nullcontext()
        ) as folder:
            images = None
            if attachments and folder:
                from .attachments import materialize_oar_attachments

                text_blocks, materialized_images = materialize_oar_attachments(
                    attachments, Path(folder), images_only=False
                )
                if text_blocks:
                    text = text + "\n\n" + "\n\n".join(text_blocks)
                if self.accepts_images:
                    images = materialized_images
                elif materialized_images:
                    note_lines = "\n".join(
                        f"- {item['path']} ({item['mediaType']})" for item in materialized_images
                    )
                    text = (
                        text
                        + "\n\nAttached image files materialized locally for this Turn (inspect with file tools):\n"
                        + note_lines
                    )
            return self._run_turn(
                text,
                event_sink,
                turn,
                raw_prompt=True,
                images=images,
                launch_guard=self._launch_guard,
                sandbox_disclosure=disclosure,
            )

    def steer_turn(
        self,
        message: str,
        expected_turn_id: str,
        client_message_id: str | None = None,
        *,
        attachments: list[dict[str, Any]] | None = None,
    ) -> dict[str, str]:
        """Deliver steering input via ``OarSessionClient.steer_or_queue``.

        Honestly reports whether the runtime accepted mid-turn steering
        (``landed="steered"``) or queued the input for the next turn
        (``landed="queued"``) without faking mid-turn interruption.
        """
        from .attachments import materialize_oar_attachments

        text = str(message or "").strip()
        selected = str(expected_turn_id or "").strip()
        has_attachments = bool(attachments)
        if (not text and not has_attachments) or not selected:
            raise ValueError("steering requires a message and expected active turn id")
        if has_attachments and (self.permission_mode != "unrestricted_explicit" or not self._accepts_steering_images):
            raise ValueError("This endpoint does not allow live image steering")
        if not self._turns.wait_for_prompt(selected, DEFAULT_RPC_TIMEOUT_SECONDS):
            raise _oar_chat_error(
                self.display_name,
                f"{self.display_name} steering target is not an active prompt.",
                error_code="steer_turn_mismatch",
                action="Send a new message or retry against the active turn.",
            )
        with self.lock:
            session_key = self._oar_session_key
            unhealthy = self._unhealthy
            client = self.oar_client or default_oar_client()
        if session_key is None or unhealthy:
            raise _oar_chat_error(
                self.display_name,
                f"{self.display_name} OAR session is unavailable for steering.",
                error_code="steer_session_unavailable",
                action="Reconnect or start a new session before retrying.",
            )
        try:
            if has_attachments:
                with tempfile.TemporaryDirectory(prefix="loopx-oar-steer-") as folder:
                    _, images = materialize_oar_attachments(attachments, Path(folder), images_only=True)
                    response = client.steer_or_queue(
                        session_key,
                        text,
                        input_id=client_message_id,
                        expected_turn_id=selected,
                        require_steer=True,
                        images=images,
                    )
            else:
                response = client.steer_or_queue(
                    session_key,
                    text,
                    input_id=client_message_id,
                    expected_turn_id=selected,
                    require_steer=False,
                )
        except OarHostError as exc:
            raise _oar_chat_error(
                self.display_name,
                f"{self.display_name} steering was not delivered to turn '{selected}': {exc}",
                error_code="steer_turn_mismatch" if exc.code == "oar_turn_mismatch" else "steer_rejected",
                action="Send a new message or retry once the active turn settles.",
            ) from exc
        raw_result = response.get("result")
        result = raw_result if isinstance(raw_result, dict) else {}
        landed = str(result.get("landed") or "").strip()
        confirmed_turn_id = str(response.get("turn_id") or "").strip()
        if landed == "rejected":
            reason = str(result.get("reason") or result.get("code") or "steering rejected")
            raise _oar_chat_error(
                self.display_name,
                f"{self.display_name} rejected steering input: {reason}",
                error_code="steer_rejected",
                action="Send a new message or retry once the active turn settles.",
            )
        if landed not in {"steered", "queued"} or confirmed_turn_id != selected:
            raise _oar_chat_error(
                self.display_name,
                f"{self.display_name} steering did not land on the expected active turn.",
                error_code="steer_turn_mismatch",
                action="Send a new message or retry against the active turn.",
            )
        return {
            "turn_id": confirmed_turn_id,
            "landed": landed,
            "delivery_mode": "mid_turn_steer" if landed == "steered" else "queued_next_turn",
        }

    def _run_turn(
        self,
        message: str,
        event_sink: EventSink | None,
        turn: OarChatTurn,
        *,
        raw_prompt: bool = False,
        images: list[dict[str, str]] | None = None,
        launch_guard: Callable[[], AbstractContextManager[object]] | None = None,
        sandbox_disclosure: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        emit: EventSink = event_sink if event_sink is not None else (lambda _kind, _payload: None)
        client, session_key = self._ensure_oar_session()
        if images and not self.accepts_images:
            raise ValueError("This runtime did not advertise image input. No message was sent.")
        started_payload: dict[str, Any] = {"upstream_turn_id": turn.id}
        if sandbox_disclosure is not None:
            started_payload["sandbox_policy"] = dict(sandbox_disclosure)
        emit("turn.started", started_payload)
        emit("agent.phase", {"label": f"正在连接 {self.display_name}"})
        parts: list[str] = []
        stream_errors: list[str] = []
        display_filter = VisibleResponseStreamFilter(protected_paths=[self.work_dir])
        activity_steps = OarActivitySteps(protected_paths=[self.work_dir])
        visible_delta_count = 0

        def emit_activity(items: list[tuple[str, dict[str, Any]]]) -> None:
            for phase_kind, step in items:
                label = (
                    f"{self.display_name} 正在思考"
                    if phase_kind == "reasoning"
                    else f"{self.display_name} 正在调用工具"
                )
                emit("agent.phase", {"label": label, "step": step})

        def on_stream_event(event: dict[str, object]) -> None:
            nonlocal visible_delta_count
            kind = str(event.get("kind") or "")
            if kind in {"error", "stream_error", "turn_error", "runtime_error"}:
                err_text = str(event.get("error") or event.get("message") or event.get("reason") or "").strip()
                if err_text:
                    stream_errors.append(err_text)
            if kind == "turn_started" and is_oar_root_event(event, self.session_id):
                turn.prompt_started()
            elif kind in {
                "tool_call_started",
                "tool_call_input",
                "tool_call_progress",
                "tool_call_ended",
                "reasoning",
            }:
                steps = activity_steps.consume(event)
                if steps:
                    emit_activity(steps)
                elif kind == "tool_call_started":
                    emit("agent.phase", {"label": f"{self.display_name} 正在调用工具"})
                elif kind == "reasoning":
                    emit("agent.phase", {"label": f"{self.display_name} 正在思考"})
            elif kind in {"context_compaction", "contextCompaction", "compacted"}:
                self.context_generation = uuid.uuid4().hex
            elif kind == "text_delta" and is_oar_root_event(event, self.session_id):
                emit_activity(activity_steps.consume(event))
                chunk = str(event.get("text") or "")
                parts.append(chunk)
                visible = display_filter.feed(chunk)
                if visible:
                    visible_delta_count += 1
                    emit("answer.delta", {"text": visible})

        runtime_profile = (
            "trusted_owner"
            if self.permission_mode == "unrestricted_explicit"
            else "restricted"
        )
        prompt = (
            message
            if raw_prompt
            else _turn_prompt(
                message,
                context_summary=self.context_summary,
                runtime_profile=runtime_profile,
                session_primed=self._turn_prompt_primed,
            )
        )
        idle_timeout = self.idle_timeout_sec
        if idle_timeout is None and self.runtime_id == "antigravity" and self.permission_mode == "unrestricted_explicit":
            idle_timeout = _agy_idle_override()
        hard_deadline = (
            time.monotonic() + self.hard_timeout_sec
            if self.hard_timeout_sec is not None
            else None
        )
        try:
            prompt_result = turn.prompt(
                client,
                session_key,
                lambda: {
                    "sessionKey": session_key, "input": prompt,
                    **({"images": images} if images else {}),
                    **({"expectedModel": self.requested_model} if raw_prompt and self.requested_model else {}),
                    **({"expectedEffort": self.requested_reasoning_effort}
                       if raw_prompt and self.requested_reasoning_effort else {}),
                },
                on_event=on_stream_event,
                timeout=self.hard_timeout_sec,
                idle_timeout=idle_timeout,
                launch_guard=launch_guard,
            )
        except OarHostError as exc:
            if exc.code == "oar_abort_unconfirmed":
                self._unhealthy = True
                raise self._unconfirmed_timeout_error(turn.id, cause=exc)
            if exc.code in {"oar_prompt_timeout", "oar_idle_timeout"} or exc.failure_kind == "executor_timeout":
                timeout_observed_at = time.monotonic()
                if not self._confirm_session_turn_stopped(client, session_key):
                    turn.mark_unconfirmed(client, session_key)
                    self._unhealthy = True
                    raise self._unconfirmed_timeout_error(turn.id, cause=exc)
                if self.runtime_id == "antigravity" and self.permission_mode == "unrestricted_explicit":
                    # Drop the cached OAR session so the next turn re-enters session_open
                    # and can rotate away from a bloated or stream-stalled upstream thread.
                    self._unhealthy = True
                # Cancellation/terminal state is confirmed; keep the persistent
                # OAR session healthy for subsequent turns.
                hard_expired = (
                    exc.code != "oar_idle_timeout"
                    and hard_deadline is not None
                    and timeout_observed_at >= hard_deadline
                )
                error_code, summary = classify_oar_timeout(
                    exc,
                    label=self.display_name,
                    hard_expired=hard_expired,
                )
                raise CodexChatTimeoutError(
                    summary,
                    error_code=error_code,
                    gate=_host_tool_gate(summary, "Interrupt the turn or retry in the same session."),
                ) from exc
            self._unhealthy = True
            raise _oar_chat_error(
                self.display_name,
                f"{self.display_name} turn failed: {exc}",
                error_code=exc.failure_kind or exc.code,
            ) from exc

        native_id = str(prompt_result.get("native_session_id") or "")
        if native_id:
            if native_id != self.session_id:
                self.context_generation = uuid.uuid4().hex
            self.session_id = native_id

        run_kind = str(prompt_result.get("kind") or "")
        raw_outcome = prompt_result.get("outcome")
        outcome: dict[str, Any] = raw_outcome if isinstance(raw_outcome, dict) else {}
        outcome_kind = str(outcome.get("kind") or "")
        if run_kind == "rejected":
            code = str(prompt_result.get("code") or "")
            if code in OAR_TERMINAL_SESSION_REJECTIONS:
                with self.lock:
                    if self._oar_session_key == session_key:
                        self._unhealthy = True
            if prompt_result.get("failure") == "input_too_large":
                raise _oar_chat_error(
                    self.display_name,
                    f"{self.display_name} rejected the input before starting the turn.",
                    error_code="input_too_large",
                    action="Reduce the initial context and retry.",
                )
            reason = str(prompt_result.get("reason") or code or "prompt rejected")
            raise _oar_chat_error(
                self.display_name,
                f"{self.display_name} rejected prompt: {reason}",
                error_code="protocol_error",
            )
        if run_kind == "interrupted" or outcome_kind in {"aborted", "interrupted"}:
            raise _oar_chat_error(
                self.display_name,
                f"{self.display_name} turn was interrupted.",
                error_code="interrupted",
                action="Send a new message to continue in this session.",
            )
        if outcome_kind == "failed":
            raw_failure = prompt_result.get("loopx_failure")
            failure_kind = (
                str(raw_failure.get("failure_kind") or "runtime_error")
                if isinstance(raw_failure, dict)
                else "runtime_error"
            )
            if outcome.get("failure") == "runtime_exited":
                self._unhealthy = True
            raise _oar_chat_error(
                self.display_name,
                str(outcome.get("reason") or f"{self.display_name} reported a terminal turn failure."),
                error_code=failure_kind,
            )
        if run_kind != "ended" or outcome_kind != "completed":
            emit_activity(activity_steps.finish_turn(completed=False))
            raise _oar_chat_error(
                self.display_name,
                f"{self.display_name} turn did not complete.",
                error_code="protocol_error",
            )
        emit_activity(activity_steps.finish_turn(completed=True))

        # OAR's prompt result carries the latest context fullness and token
        # composition. Persist the truthful projection for the context ring;
        # older hosts that omit both reports keep the previous reading.
        context_usage = context_usage_from_oar_result(prompt_result)
        if context_usage is not None:
            emit("context_usage.updated", {"context_usage": context_usage})

        result_text = str(prompt_result.get("text") or "")
        streamed_response = "".join(parts)
        raw_response = streamed_response if streamed_response.strip() else result_text
        if stream_errors and (not raw_response.strip() or (raw_prompt and "{" not in raw_response)):
            self._unhealthy = True
            raise _oar_chat_error(
                self.display_name,
                f"{self.display_name} encountered upstream stream errors without a verifiable result: {stream_errors[-1]}",
                error_code="upstream_stream_timeout",
            )
        if not raw_response.strip():
            raise _oar_chat_error(
                self.display_name,
                f"{self.display_name} completed without returning an answer.",
                error_code="provider_empty_response",
            )
        if not raw_prompt:
            self._turn_prompt_primed = True
        if not parts and result_text:
            visible = display_filter.feed(result_text)
            if visible:
                visible_delta_count += 1
                emit("answer.delta", {"text": visible})
        visible_tail = display_filter.finish()
        if visible_tail:
            visible_delta_count += 1
            emit("answer.delta", {"text": visible_tail})
        response = parse_agent_response(
            raw_response,
            protected_paths=[self.work_dir],
            team_plan_context=getattr(self, "team_plan_context", None),
        )
        self.resumed = True
        emit("agent.phase", {"label": "正在整理回答"})
        if visible_delta_count == 0:
            emit("answer.delta", {"text": str(response.get("message") or "")})
        emit("answer.final", {"response": response})
        return response

    def _confirm_session_turn_stopped(self, client: OarSessionClient, session_key: str) -> bool:
        telemetry_fn = getattr(client, "session_telemetry", None)
        if not callable(telemetry_fn):
            return True
        try:
            telemetry = telemetry_fn(session_key, status_only=True, timeout=0.5)
        except OarHostError as exc:
            return exc.code in OAR_TERMINAL_SESSION_REJECTIONS
        except (TimeoutError, OSError):
            return False
        if not isinstance(telemetry, dict):
            return False
        live = _bound_live_status(telemetry, session_key)
        return (live is not None and live.get("kind") == "idle") or telemetry.get("exited") is True

    def _unconfirmed_timeout_error(self, turn_id: str, *, cause: BaseException) -> CodexChatAgentError:
        summary = (
            f"{self.display_name} turn timed out and cancellation of turn '{turn_id}' remains unconfirmed."
        )
        err = _oar_chat_error(
            self.display_name,
            summary,
            error_code="oar_abort_unconfirmed",
            action="Inspect or interrupt the active turn before sending a new prompt; do not retry in this session until it stops.",
        )
        err.__cause__ = cause
        return err

    def interrupt_turn(self, turn_id: str | None = None) -> None:
        was_unconfirmed = self._turns.has_unconfirmed(turn_id)
        self._turns.interrupt(turn_id)
        if was_unconfirmed and not self._turns.has_unconfirmed():
            with self.lock:
                if self._oar_session_key is not None:
                    self._unhealthy = False

    def close_session(self) -> None:
        self.close_session_confirmed()

    def close_session_confirmed(self) -> bool:
        """Only a matching Hub disposal receipt can release an unpublished checkout."""
        with self.lock:
            session_key = self._oar_session_key
            self._oar_session_key = None
        if not session_key:
            return False
        try:
            receipt = (self.oar_client or default_oar_client()).close_session(session_key, existing_host_only=True)
        except Exception:
            return False
        return (isinstance(receipt, Mapping) and receipt.get("schema_version") == "loopx_oar_session_closed_v0"
                and receipt.get("session_key") == session_key and receipt.get("closed") is True)

    def healthcheck(self) -> bool:
        with self.lock:
            session_key = self._oar_session_key
            if self._unhealthy or session_key is None:
                return False
            client = self.oar_client or default_oar_client()
        managed = self.permission_mode == "unrestricted_explicit"
        live = oar_session_is_live(
            client, session_key,
            expected_model=self.requested_model if managed else None,
            expected_effort=self.requested_reasoning_effort if managed else None,
        )
        with self.lock:
            return live and not self._unhealthy and self._oar_session_key == session_key
