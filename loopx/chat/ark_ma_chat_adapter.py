"""First-class LoopX Chat adapter backed by Ark Managed Agent sessions.

Supports both direct HTTPS transport (including per-request BYOK model headers
resolved strictly from environment variables in memory) and CLI subprocess
transport through the shared ``ArkMaClient`` contract in ``ark_ma_turn_host``.
Default-off unless explicitly configured via environment variables.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
import math
import os
from pathlib import Path
import shutil
import threading
from typing import Any
import uuid

from ..chat import VisibleResponseStreamFilter, _turn_prompt, parse_agent_response
from ..chat_agent import CodexChatAgentError, CodexChatTimeoutError, _host_tool_gate
from ..control_plane.turn_driver.ark_ma_turn_host import (
    ARK_MA_HOST_KIND,
    ArkMaClient,
    ArkMaClientError,
    ArkMaHttpClient,
    ArkMaSubprocessClient,
    ArkMaTurnEventSummary,
    DEFAULT_ARK_MA_AGENT_ID_ENV,
    DEFAULT_ARK_MA_API_KEY_ENV_VAR,
    DEFAULT_ARK_MA_BASE_URL_ENV,
    DEFAULT_ARK_MA_CLI_ENV,
    DEFAULT_ARK_MA_DEFAULT_API_KEY_ENV,
    DEFAULT_ARK_MA_MODEL_AUTH_ENV_VAR,
    _extract_created_session_id,
    reduce_ark_ma_turn_events,
    resolve_ark_ma_client_from_env,
)
from ..control_plane.turn_driver.ark_ma_self_hosted_tools import (
    build_workspace_self_hosted_tool_executor,
    self_hosted_tools_enabled,
)
from ..control_plane.turn_driver.ark_ma_machine_config import (
    has_configured_ark_ma_agent_bindings,
    resolve_ark_ma_agent_binding,
)

EventSink = Callable[[str, dict[str, Any]], None]

ARK_MA_CHAT_AGENT_ID = ARK_MA_HOST_KIND
ARK_MA_CHAT_ADAPTER_KIND = "ark_managed_agent"
ARK_MA_CHAT_DISPLAY_NAME = "Ark Managed Agent"
DEFAULT_ARK_MA_TIMEOUT_SECONDS_ENV = "LOOPX_ARK_MA_TIMEOUT_SECONDS"
DEFAULT_ARK_MA_IDLE_TIMEOUT_SECONDS_ENV = "LOOPX_ARK_MA_IDLE_TIMEOUT_SECONDS"
ARK_MA_UPSTREAM_TURN_PREFIX = "arkma:"


class ArkMaShutdownDetachedError(Exception):
    """Raised internally when Core detaches from an active remote Ark MA turn for restart."""


def format_ark_ma_upstream_turn_id(session_id: str, anchor_event_id: str) -> str:
    """Encode a restart-reattachable Ark MA turn anchor into ``upstream_turn_id``."""
    return f"{ARK_MA_UPSTREAM_TURN_PREFIX}{session_id.strip()}:{anchor_event_id.strip()}"


def parse_ark_ma_upstream_turn_id(raw: object) -> tuple[str, str] | None:
    """Parse a persisted ``arkma:<session_id>:<anchor_event_id>`` identifier."""
    if not isinstance(raw, str):
        return None
    value = raw.strip()
    if not value.startswith(ARK_MA_UPSTREAM_TURN_PREFIX):
        return None
    remainder = value[len(ARK_MA_UPSTREAM_TURN_PREFIX):]
    session_id, sep, anchor_event_id = remainder.partition(":")
    if not sep or not session_id.strip() or not anchor_event_id.strip():
        return None
    return session_id.strip(), anchor_event_id.strip()


def _ark_ma_chat_error(
    summary: str,
    *,
    error_code: str = "ark_ma_turn_failed",
    action: str | None = None,
    failure_kind: str | None = None,
    terminal_error_type: str | None = None,
) -> CodexChatAgentError:
    error = CodexChatAgentError(
        summary,
        error_code=error_code,
        failure_kind=failure_kind,
        gate=_host_tool_gate(
            summary,
            action or "Check the Ark Managed Agent configuration and credentials, then retry.",
        ),
    )
    if terminal_error_type is not None:
        error.native_error_info = {"terminal_error_type": terminal_error_type}
    return error


def ark_ma_chat_readiness(
    environ: Mapping[str, str] | None = None,
    *,
    runtime_root: Path | None = None,
    managed_agent_id: str | None = None,
) -> dict[str, Any]:
    """Live readiness probe for the Ark Managed Agent chat endpoint (default-off)."""
    source = environ if environ is not None else os.environ
    use_model_auth: bool | None = None
    clean_managed_agent = (managed_agent_id or "").strip() or None
    if clean_managed_agent is not None:
        binding = resolve_ark_ma_agent_binding(
            runtime_root,
            managed_agent_id=clean_managed_agent,
            environ=source,
        )
        agent_id = (binding.ark_agent_id or "").strip()
        use_model_auth = binding.use_model_auth
        if not agent_id:
            return {
                "available": False,
                "unavailable_reason": "ark_ma_not_configured",
                "environment_variable": DEFAULT_ARK_MA_AGENT_ID_ENV,
            }
    else:
        agent_id = (source.get(DEFAULT_ARK_MA_AGENT_ID_ENV) or "").strip()
        if not agent_id and not has_configured_ark_ma_agent_bindings(runtime_root, environ=source):
            return {
                "available": False,
                "unavailable_reason": "ark_ma_not_configured",
                "environment_variable": DEFAULT_ARK_MA_AGENT_ID_ENV,
            }
    base_url = (source.get(DEFAULT_ARK_MA_BASE_URL_ENV) or "").strip()
    api_key_env = (source.get(DEFAULT_ARK_MA_API_KEY_ENV_VAR) or DEFAULT_ARK_MA_DEFAULT_API_KEY_ENV).strip()
    api_key_present = bool(source.get(api_key_env, "").strip())
    model_auth_env = (
        ""
        if use_model_auth is False
        else (source.get(DEFAULT_ARK_MA_MODEL_AUTH_ENV_VAR) or "").strip()
    )
    if base_url and api_key_present:
        if model_auth_env and not source.get(model_auth_env, "").strip():
            return {
                "available": False,
                "unavailable_reason": "api_key_not_set",
                "environment_variable": model_auth_env,
            }
        return {
            "available": True,
            "transport": "http",
        }
    cli_executable = (source.get(DEFAULT_ARK_MA_CLI_ENV) or "").strip()
    if cli_executable:
        found = (
            cli_executable
            if Path(cli_executable).is_absolute() and Path(cli_executable).exists()
            else shutil.which(cli_executable)
        )
        if found:
            return {
                "available": True,
                "transport": "cli",
                "executable": cli_executable,
            }
        return {
            "available": False,
            "unavailable_reason": "executable_not_found",
            "executable": cli_executable,
        }
    return {
        "available": False,
        "unavailable_reason": "ark_ma_transport_not_configured",
        "environment_variable": DEFAULT_ARK_MA_BASE_URL_ENV,
    }


def _parse_vault_ids(raw: str | None) -> tuple[str, ...]:
    if not raw or not raw.strip():
        return ()
    return tuple(part.strip() for part in raw.split(",") if part.strip())


def _resolve_timeout_seconds(default_timeout: float | None, environ: Mapping[str, str]) -> float | None:
    raw = str(environ.get(DEFAULT_ARK_MA_TIMEOUT_SECONDS_ENV) or "").strip()
    if not raw:
        return default_timeout
    if raw.lower() in {"0", "none", "off", "false", "unlimited", "unbounded"}:
        return None
    try:
        parsed = float(raw)
    except ValueError:
        return default_timeout
    if not math.isfinite(parsed) or parsed <= 0:
        return None
    return max(30.0, parsed)


def _resolve_idle_timeout_seconds(default_idle: float | None, environ: Mapping[str, str]) -> float | None:
    raw = str(environ.get(DEFAULT_ARK_MA_IDLE_TIMEOUT_SECONDS_ENV) or "").strip()
    if not raw:
        return default_idle
    if raw.lower() in {"0", "none", "off", "false", "unlimited", "unbounded"}:
        return None
    try:
        parsed = float(raw)
    except ValueError:
        return default_idle
    if not math.isfinite(parsed) or parsed <= 0:
        return None
    return max(30.0, parsed)


@dataclass
class ArkMaChatAdapter:
    """Stateful LoopX ChatRuntimeAdapter backed by a remote Ark Managed Agent session."""

    work_dir: Path
    ark_agent_id: str
    session_id: str = ""
    environment_id: str | None = None
    vault_ids: tuple[str, ...] = ()
    context_summary: str = ""
    timeout_sec: float | None = None
    idle_timeout_sec: float | None = 600.0
    client: ArkMaClient | None = None
    self_hosted_tools: bool = False
    default_read_only_tools: bool = False
    default_read_only_bash_prefixes: tuple[str, ...] = ()
    tool_receipt_dir: Path | None = None
    adapter_kind: str = ARK_MA_CHAT_ADAPTER_KIND
    context_generation: str = field(default_factory=lambda: uuid.uuid4().hex, init=False, repr=False)
    resolved_model: str | None = field(default=None, init=False)
    last_usage: dict[str, Any] | None = field(default=None, init=False)
    last_compaction_observed: bool = field(default=False, init=False)
    _session_thread_id: str | None = field(default=None, init=False, repr=False)
    _primed: bool = field(default=False, init=False, repr=False)
    _closed: bool = field(default=False, init=False, repr=False)
    _unhealthy: bool = field(default=False, init=False, repr=False)
    _active_cancel: threading.Event | None = field(default=None, init=False, repr=False)
    _active_detach: threading.Event | None = field(default=None, init=False, repr=False)
    _active_turn_ids: set[str] = field(default_factory=set, init=False, repr=False)
    _active_turn_ready: threading.Event | None = field(default=None, init=False, repr=False)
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
            "agent_reasoning_effort": None,
            "agent_service_tier": None,
        }

    @classmethod
    def start(
        cls,
        *,
        work_dir: Path,
        resume_thread_id: str | None = None,
        context_summary: str = "",
        managed_agent_id: str | None = None,
        runtime_root: Path | None = None,
        ark_agent_id: str | None = None,
        environment_id: str | None = None,
        vault_ids: Sequence[str] | None = None,
        timeout_sec: float | None = None,
        idle_timeout_sec: float | None = 600.0,
        client: ArkMaClient | None = None,
        self_hosted_tools: bool | None = None,
        default_read_only_tools: bool | None = None,
        default_read_only_bash_prefixes: Sequence[str] | None = None,
        environ: Mapping[str, str] | None = None,
        tool_receipt_dir: Path | None = None,
    ) -> "ArkMaChatAdapter":
        source = environ if environ is not None else os.environ
        binding = resolve_ark_ma_agent_binding(
            runtime_root,
            managed_agent_id=managed_agent_id,
            ark_agent_id=ark_agent_id,
            environment_id=environment_id,
            vault_ids=vault_ids,
            environ=source,
        )
        resolved_agent_id = (binding.ark_agent_id or "").strip()
        if not resolved_agent_id:
            raise _ark_ma_chat_error(
                f"Ark Managed Agent requires {DEFAULT_ARK_MA_AGENT_ID_ENV} to be configured.",
                error_code="ark_ma_not_configured",
            )
        resolved_env_id = binding.environment_id
        resolved_vaults = binding.vault_ids
        resolved_client = client or resolve_ark_ma_client_from_env(
            use_model_auth=binding.use_model_auth,
            environ=source,
        )
        if resolved_client is None:
            raise _ark_ma_chat_error(
                "Ark Managed Agent transport is not configured.",
                error_code="ark_ma_transport_not_configured",
            )
        adapter = cls(
            work_dir=work_dir.resolve(),
            ark_agent_id=resolved_agent_id,
            session_id=(resume_thread_id or "").strip(),
            environment_id=resolved_env_id,
            vault_ids=resolved_vaults,
            context_summary=context_summary,
            timeout_sec=_resolve_timeout_seconds(timeout_sec, source),
            idle_timeout_sec=_resolve_idle_timeout_seconds(idle_timeout_sec, source),
            client=resolved_client,
            self_hosted_tools=(
                bool(self_hosted_tools)
                if self_hosted_tools is not None
                else self_hosted_tools_enabled(source)
            ),
            default_read_only_tools=(
                bool(default_read_only_tools)
                if default_read_only_tools is not None
                else binding.read_only_tools
            ),
            default_read_only_bash_prefixes=(
                tuple(str(item).strip() for item in default_read_only_bash_prefixes if str(item).strip())
                if default_read_only_bash_prefixes is not None
                else binding.read_only_bash_prefixes
            ),
            tool_receipt_dir=(
                Path(tool_receipt_dir)
                if tool_receipt_dir is not None
                else (Path(runtime_root) / "chat" / "ark-ma-tool-receipts" if runtime_root is not None else None)
            ),
        )
        if resume_thread_id and resume_thread_id.strip():
            adapter._primed = True
        else:
            adapter._ensure_session()
        return adapter

    def capabilities(self) -> dict[str, Any]:
        return {
            "adapter_kind": self.adapter_kind,
            "streaming": True,
            "resume": True,
            "interrupt": True,
            "steering": isinstance(self.client, ArkMaHttpClient),
            "tool_calls": True,
            "self_hosted_tools": self.self_hosted_tools,
            "image_attachments": not isinstance(self.client, ArkMaSubprocessClient),
        }

    def _ensure_session(self) -> str:
        with self.lock:
            if self.session_id:
                return self.session_id
            assert self.client is not None
            title = f"loopx-chat-{self.work_dir.name}"[:120]
            try:
                if isinstance(self.client, (ArkMaHttpClient, ArkMaSubprocessClient)):
                    created = self.client.create_session(
                        agent_id=self.ark_agent_id,
                        environment_id=self.environment_id,
                        title=title,
                        vault_ids=self.vault_ids,
                        timeout_seconds=min(90.0, self.timeout_sec) if self.timeout_sec else 90.0,
                        launch_guard=self._launch_guard,
                    )
                else:
                    guard_ctx = self._launch_guard() if self._launch_guard is not None else nullcontext()
                    with guard_ctx:
                        created = self.client.create_session(
                            agent_id=self.ark_agent_id,
                            environment_id=self.environment_id,
                            title=title,
                            vault_ids=self.vault_ids,
                            timeout_seconds=min(90.0, self.timeout_sec) if self.timeout_sec else 90.0,
                        )
            except ArkMaClientError as exc:
                self._unhealthy = True
                if exc.failure_kind == "executor_timeout":
                    raise CodexChatTimeoutError(str(exc), gate=None) from exc
                raise _ark_ma_chat_error(
                    f"Failed to create Ark Managed Agent session: {exc}",
                    failure_kind=exc.failure_kind,
                ) from exc
            self.session_id = _extract_created_session_id(created)
            self._unhealthy = False
            return self.session_id

    def _validate_native_task_policy(self, policy: Mapping[str, object]) -> dict[str, Any]:
        if self._launch_guard is None:
            raise ValueError("native Task transport requires the current host launch guard")
        if not isinstance(policy, Mapping):
            raise ValueError("native Task policy must be a mapping")
        if policy.get("type") != "remote_managed_sandbox":
            raise ValueError(
                "Ark Managed Agent native Task transport executes in a remote managed sandbox; "
                "require explicit remote_managed_sandbox policy disclosure"
            )
        workspace_raw = policy.get("workspacePath")
        if workspace_raw is not None:
            if not isinstance(workspace_raw, str) or not workspace_raw.strip():
                raise ValueError("native Task policy workspacePath must be a non-empty path")
            if Path(workspace_raw).resolve() != self.work_dir.resolve():
                raise ValueError("native Task policy workspacePath does not match the bound session workspace")
        return {
            "type": "remote_managed_sandbox",
            "sandboxEnforced": bool(policy.get("sandboxEnforced", True)),
            "readOnlyEnforced": bool(policy.get("readOnlyEnforced", False)),
            "workspacePath": str(self.work_dir.resolve()),
            **(
                {"admittedWriteScope": str(policy["admittedWriteScope"])}
                if isinstance(policy.get("admittedWriteScope"), str) and policy["admittedWriteScope"]
                else {}
            ),
        }

    def _run_turn(
        self,
        message: str,
        event_sink: EventSink | None,
        *,
        raw_prompt: bool = False,
        read_only_tools: bool = False,
        disable_tools: bool = False,
        content_blocks: Sequence[Mapping[str, Any]] | None = None,
        pending_queue_notice: Callable[[], str | None] | None = None,
        on_usage: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        if self._closed:
            raise _ark_ma_chat_error("Ark Managed Agent session is closed.", error_code="session_closed")
        session_id = self._ensure_session()
        prompt = (
            message
            if raw_prompt or self._primed
            else _turn_prompt(message, context_summary=self.context_summary)
        )
        cancel_event = threading.Event()
        detach_event = threading.Event()
        turn_ready = threading.Event()
        initial_turn_id = f"{session_id}:{uuid.uuid4().hex[:8]}"
        with self.lock:
            self._active_cancel = cancel_event
            self._active_detach = detach_event
            self._active_turn_ids = {initial_turn_id}
            self._active_turn_ready = turn_ready

        def emit(kind: str, payload: dict[str, Any]) -> None:
            if event_sink is not None and not cancel_event.is_set():
                event_sink(kind, payload)

        display_filter = VisibleResponseStreamFilter(protected_paths=[self.work_dir])
        emit("turn.started", {"upstream_turn_id": initial_turn_id})
        emit("agent.phase", {"phase": "ark_managed_agent", "label": "正在 Ark Managed Agent 上执行"})

        def on_stream_event(ev: dict[str, Any]) -> None:
            ev_type = str(ev.get("type") or "").strip()
            if ev_type == "agent.tool_use":
                tool_name = str(ev.get("name") or "tool")
                emit("agent.phase", {"phase": "tool_use", "label": f"正在调用工具 {tool_name}"})
            elif ev_type == "span.model_request_start":
                emit("agent.phase", {"phase": "reasoning", "label": "正在推理"})

        def on_anchor(anchor_event_id: str) -> None:
            formatted = format_ark_ma_upstream_turn_id(session_id, anchor_event_id)
            with self.lock:
                if self._active_cancel is cancel_event:
                    self._active_turn_ids.add(formatted)
            turn_ready.set()
            emit("turn.started", {"upstream_turn_id": formatted})

        effective_read_only = bool(read_only_tools or self.default_read_only_tools)
        executor_kwargs: dict[str, Any] = {
            "work_dir": self.work_dir,
            "read_only": effective_read_only,
        }
        if self.default_read_only_bash_prefixes:
            executor_kwargs["read_only_bash_prefixes"] = self.default_read_only_bash_prefixes
        try:
            assert self.client is not None
            if isinstance(self.client, ArkMaHttpClient):
                if self.self_hosted_tools and disable_tools:
                    def _disabled_tool_executor(
                        tool_use: Mapping[str, Any], _timeout: float | None
                    ) -> tuple[str, bool]:
                        tool_name = str(tool_use.get("name") or "tool")
                        return (
                            f"Tool execution ({tool_name}) is disabled during contract reformatting. "
                            "Return ONLY the reformatted JSON object using already-verified evidence.",
                            True,
                        )
                    executor = _disabled_tool_executor
                elif self.self_hosted_tools:
                    executor = build_workspace_self_hosted_tool_executor(**executor_kwargs)
                else:
                    executor = None
                events = self.client.send_turn_events(
                    session_id=session_id,
                    text=prompt,
                    session_thread_id=self._session_thread_id,
                    timeout_seconds=self.timeout_sec,
                    idle_timeout_seconds=self.idle_timeout_sec,
                    on_event=on_stream_event,
                    on_anchor=on_anchor,
                    cancel_event=cancel_event,
                    detach_event=detach_event,
                    tool_executor=executor,
                    launch_guard=self._launch_guard,
                    tool_receipt_dir=self.tool_receipt_dir,
                    content_blocks=content_blocks,
                    pending_queue_notice=None if disable_tools else pending_queue_notice,
                )
            elif isinstance(self.client, ArkMaSubprocessClient):
                if content_blocks:
                    raise ValueError("image attachments require the Ark Managed Agent HTTP transport")
                events = self.client.send_turn_events(
                    session_id=session_id,
                    text=prompt,
                    session_thread_id=self._session_thread_id,
                    timeout_seconds=self.timeout_sec,
                    launch_guard=self._launch_guard,
                )
            else:
                guard_ctx = self._launch_guard() if self._launch_guard is not None else nullcontext()
                with guard_ctx:
                    kwargs: dict[str, Any] = {
                        "session_id": session_id,
                        "text": prompt,
                        "session_thread_id": self._session_thread_id,
                        "timeout_seconds": self.timeout_sec,
                    }
                    if content_blocks:
                        kwargs["content_blocks"] = content_blocks
                    events = self.client.send_turn_events(**kwargs)
        except ArkMaClientError as exc:
            if exc.failure_kind == "executor_timeout":
                raise CodexChatTimeoutError(str(exc), gate=None) from exc
            raise _ark_ma_chat_error(
                f"Ark Managed Agent turn failed: {exc}",
                failure_kind=exc.failure_kind,
            ) from exc
        finally:
            turn_ready.set()
            with self.lock:
                if self._active_cancel is cancel_event:
                    self._active_cancel = None
                    self._active_turn_ids.clear()
                    self._active_turn_ready = None
                if self._active_detach is detach_event:
                    self._active_detach = None

        if detach_event.is_set():
            raise ArkMaShutdownDetachedError("Ark Managed Agent turn detached for Core restart.")

        return self._finalize_turn_events(
            events,
            cancel_event=cancel_event,
            display_filter=display_filter,
            emit=emit,
            on_usage=on_usage,
        )

    def reattach_turn(
        self,
        *,
        anchor_event_id: str,
        event_sink: EventSink | None = None,
        read_only_tools: bool = False,
        on_usage: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        """Resume polling and self-hosted tool callbacks for an already-dispatched turn."""
        if self._closed:
            raise _ark_ma_chat_error("Ark Managed Agent session is closed.", error_code="session_closed")
        session_id = self._ensure_session()
        if not isinstance(self.client, ArkMaHttpClient):
            raise _ark_ma_chat_error(
                "Ark Managed Agent turn reattach requires HTTP transport.",
                error_code="ark_ma_reattach_unsupported",
            )
        cancel_event = threading.Event()
        detach_event = threading.Event()
        turn_ready = threading.Event()
        turn_ready.set()
        initial_reattach_id = format_ark_ma_upstream_turn_id(session_id, anchor_event_id)
        with self.lock:
            self._active_cancel = cancel_event
            self._active_detach = detach_event
            self._active_turn_ids = {initial_reattach_id}
            self._active_turn_ready = turn_ready

        def emit(kind: str, payload: dict[str, Any]) -> None:
            if event_sink is not None and not cancel_event.is_set():
                event_sink(kind, payload)

        display_filter = VisibleResponseStreamFilter(protected_paths=[self.work_dir])
        emit("turn.started", {"upstream_turn_id": initial_reattach_id})
        emit("agent.phase", {"phase": "ark_managed_agent", "label": "正在重连 Ark Managed Agent 活跃执行"})

        def on_stream_event(ev: dict[str, Any]) -> None:
            ev_type = str(ev.get("type") or "").strip()
            if ev_type == "agent.tool_use":
                tool_name = str(ev.get("name") or "tool")
                emit("agent.phase", {"phase": "tool_use", "label": f"正在调用工具 {tool_name}"})
            elif ev_type == "span.model_request_start":
                emit("agent.phase", {"phase": "reasoning", "label": "正在推理"})

        def on_anchor(next_anchor: str) -> None:
            formatted = format_ark_ma_upstream_turn_id(session_id, next_anchor)
            with self.lock:
                if self._active_cancel is cancel_event:
                    self._active_turn_ids.add(formatted)
            emit("turn.started", {"upstream_turn_id": formatted})

        effective_read_only = bool(read_only_tools or self.default_read_only_tools)
        executor_kwargs: dict[str, Any] = {
            "work_dir": self.work_dir,
            "read_only": effective_read_only,
        }
        if self.default_read_only_bash_prefixes:
            executor_kwargs["read_only_bash_prefixes"] = self.default_read_only_bash_prefixes
        try:
            executor = (
                build_workspace_self_hosted_tool_executor(**executor_kwargs)
                if self.self_hosted_tools
                else None
            )
            events = self.client.resume_turn_events(
                session_id=session_id,
                anchor_event_id=anchor_event_id,
                session_thread_id=self._session_thread_id,
                timeout_seconds=self.timeout_sec,
                idle_timeout_seconds=self.idle_timeout_sec,
                on_event=on_stream_event,
                on_anchor=on_anchor,
                cancel_event=cancel_event,
                detach_event=detach_event,
                tool_executor=executor,
                tool_receipt_dir=self.tool_receipt_dir,
            )
        except ArkMaClientError as exc:
            if exc.failure_kind == "executor_timeout":
                raise CodexChatTimeoutError(str(exc), gate=None) from exc
            raise _ark_ma_chat_error(f"Ark Managed Agent turn reattach failed: {exc}") from exc
        finally:
            turn_ready.set()
            with self.lock:
                if self._active_cancel is cancel_event:
                    self._active_cancel = None
                    self._active_turn_ids.clear()
                    self._active_turn_ready = None
                if self._active_detach is detach_event:
                    self._active_detach = None

        if detach_event.is_set():
            raise ArkMaShutdownDetachedError("Ark Managed Agent turn detached for Core restart.")

        return self._finalize_turn_events(
            events,
            cancel_event=cancel_event,
            display_filter=display_filter,
            emit=emit,
            on_usage=on_usage,
        )

    def _finalize_turn_events(
        self,
        events: Sequence[dict[str, Any]],
        *,
        cancel_event: threading.Event,
        display_filter: VisibleResponseStreamFilter,
        emit: Callable[[str, dict[str, Any]], None],
        on_usage: Callable[[dict[str, Any]], None] | None,
    ) -> dict[str, Any]:
        summary: ArkMaTurnEventSummary = reduce_ark_ma_turn_events(events)
        if summary.session_thread_id:
            self._session_thread_id = summary.session_thread_id
        if summary.model_id:
            self.resolved_model = summary.model_id
        self.last_compaction_observed = summary.compaction_observed
        if summary.compaction_observed:
            self.context_generation = uuid.uuid4().hex
        usage = summary.host_attempt_usage_measurement()
        self.last_usage = usage
        if usage is not None and on_usage is not None:
            on_usage(usage)

        if cancel_event.is_set():
            return parse_agent_response(
                summary.assistant_text or "",
                protected_paths=[self.work_dir],
            )
        if summary.terminal_error_type:
            detail = summary.terminal_error_message or summary.terminal_error_type
            raise _ark_ma_chat_error(
                f"Ark Managed Agent reported session error ({summary.terminal_error_type}): {detail}",
                error_code="ark_ma_session_error",
                terminal_error_type=summary.terminal_error_type,
            )
        raw_text = summary.assistant_text.strip()
        if not raw_text:
            raise _ark_ma_chat_error(
                "Ark Managed Agent returned no assistant response for this turn.",
                error_code="ark_ma_empty_response",
            )
        self._primed = True
        response = parse_agent_response(
            raw_text,
            protected_paths=[self.work_dir],
            team_plan_context=getattr(self, "team_plan_context", None),
        )
        visible = display_filter.feed(str(response.get("message") or "")) + display_filter.finish()
        if visible:
            emit("answer.delta", {"text": visible})
        emit("answer.final", {"response": response})
        return response

    def start_turn(
        self,
        message: str,
        event_sink: EventSink | None = None,
        *,
        on_usage: Callable[[dict[str, Any]], None] | None = None,
        on_usage_observed: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        return self._run_turn(
            message,
            event_sink,
            raw_prompt=False,
            on_usage=on_usage or on_usage_observed,
        )

    def start_turn_with_attachments(
        self,
        message: str,
        event_sink: EventSink | None = None,
        attachments: Sequence[Mapping[str, Any]] | None = None,
        *,
        on_usage: Callable[[dict[str, Any]], None] | None = None,
        on_usage_observed: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        from .attachments import normalize_chat_image_attachments

        normalized = normalize_chat_image_attachments(list(attachments or []))
        content_blocks: list[dict[str, Any]] = [
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": str(row["mime_type"]),
                    "data": str(row["data_url"]).split(",", 1)[1],
                },
            }
            for row in normalized
        ]
        return self._run_turn(
            message,
            event_sink,
            raw_prompt=False,
            content_blocks=content_blocks or None,
            on_usage=on_usage or on_usage_observed,
        )

    def start_native_task_turn(
        self,
        message: str,
        event_sink: EventSink | None,
        policy: Mapping[str, object],
        *,
        disable_tools: bool = False,
        pending_queue_notice: Callable[[], str | None] | None = None,
        on_usage: Callable[[dict[str, Any]], None] | None = None,
        on_usage_observed: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        text = str(message or "")
        if not text.strip():
            raise ValueError("user message is required")
        disclosure = self._validate_native_task_policy(policy)
        return self._run_turn(
            text,
            event_sink,
            raw_prompt=True,
            read_only_tools=disclosure.get("admittedWriteScope") == "read_only_advisory",
            disable_tools=disable_tools,
            pending_queue_notice=pending_queue_notice,
            on_usage=on_usage or on_usage_observed,
        )

    def steer_turn(
        self,
        message: str,
        expected_turn_id: str,
        client_message_id: str | None = None,
    ) -> dict[str, str]:
        """Inject live mid-turn steering into the currently active Ark MA turn."""
        del client_message_id  # Ark MA server assigns event IDs; LoopX tracks client_ingress_id.
        text = str(message or "").strip()
        selected = str(expected_turn_id or "").strip()
        if not text or not selected:
            raise ValueError("steering requires a message and expected active turn id")
        if not isinstance(self.client, ArkMaHttpClient):
            raise _ark_ma_chat_error(
                "Ark Managed Agent live steering requires the HTTP transport.",
                error_code="steer_unsupported",
            )
        with self.lock:
            closed = self._closed
            unhealthy = self._unhealthy
            session_id = self.session_id
            session_thread_id = self._session_thread_id
            active_match = selected in self._active_turn_ids
            turn_ready = self._active_turn_ready
        if closed or unhealthy or not session_id:
            raise _ark_ma_chat_error(
                "Ark Managed Agent session is unavailable for steering.",
                error_code="steer_session_unavailable",
            )
        if not active_match:
            raise _ark_ma_chat_error(
                f"Ark Managed Agent steering target '{selected}' is not the active turn.",
                error_code="steer_turn_mismatch",
            )
        steer_timeout = min(30.0, self.timeout_sec) if self.timeout_sec is not None else 30.0
        if turn_ready is not None and not turn_ready.is_set():
            turn_ready.wait(timeout=min(5.0, max(0.1, steer_timeout)))
            with self.lock:
                if self._closed or self._unhealthy or selected not in self._active_turn_ids:
                    raise _ark_ma_chat_error(
                        f"Ark Managed Agent steering target '{selected}' is no longer active.",
                        error_code="steer_turn_mismatch",
                    )
        try:
            result = self.client.steer_active_turn(
                session_id=session_id,
                text=text,
                session_thread_id=session_thread_id,
                timeout_seconds=steer_timeout,
            )
        except ArkMaClientError as exc:
            lowered = str(exc).lower()
            is_mismatch = (
                "no active ark ma turn" in lowered
                or "already ended" in lowered
                or "ended before" in lowered
            )
            raise _ark_ma_chat_error(
                f"Ark Managed Agent steering was not delivered to turn '{selected}': {exc}",
                error_code="steer_turn_mismatch" if is_mismatch else "steer_rejected",
                failure_kind=exc.failure_kind,
            ) from exc
        response: dict[str, str] = {
            "turn_id": selected,
            "landed": str(result.get("landed") or "steered"),
            "delivery_mode": str(result.get("delivery_mode") or "mid_turn_steer"),
        }
        event_id = str(result.get("event_id") or "").strip()
        if event_id:
            response["event_id"] = event_id
        return response

    def interrupt_turn(self, turn_id: str | None = None) -> None:
        with self.lock:
            cancel = self._active_cancel
        if cancel is not None:
            cancel.set()

    def detach_for_shutdown(self) -> None:
        """Detach local polling on Core shutdown without interrupting the remote cloud turn."""
        with self.lock:
            detach = self._active_detach
            cancel = self._active_cancel
            self._closed = True
        if detach is not None:
            detach.set()
        if cancel is not None:
            cancel.set()

    def close_session(self) -> None:
        self.interrupt_turn()
        with self.lock:
            self._closed = True

    def healthcheck(self) -> bool:
        with self.lock:
            return not self._closed and not self._unhealthy and bool(self.session_id)


def ark_ma_supports_image_attachments(
    *,
    adapter: object | None = None,
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Return True iff the active or configured Ark MA transport can send image blocks."""
    if isinstance(adapter, ArkMaChatAdapter):
        return not isinstance(adapter.client, ArkMaSubprocessClient)
    if adapter is not None and hasattr(adapter, "capabilities"):
        caps = adapter.capabilities()
        if isinstance(caps, Mapping) and "image_attachments" in caps:
            return bool(caps.get("image_attachments"))
    try:
        resolved = resolve_ark_ma_client_from_env(
            environ=environ if environ is not None else os.environ,
        )
    except Exception:  # noqa: BLE001 - fail closed to text-only on unavailable transport config
        return False
    return resolved is not None and not isinstance(resolved, ArkMaSubprocessClient)
