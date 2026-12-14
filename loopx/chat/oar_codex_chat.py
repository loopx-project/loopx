"""Explicit OAR backend for ordinary (non-isolated) Codex Chat sessions.

Separates ordinary OAR-backed Codex Chat (:class:`OarCodexChatBackend`) from
LoopX's dedicated high-isolation direct ``codex app-server`` security shell in
:mod:`loopx.chat.agent` through :class:`CodexChatSecurityShellRequirements` and
:func:`select_codex_chat_backend`.

High-isolation Codex Chat sessions — workspace-only ``permissions_profile`` with
``config/read`` layer checks and ``public_source_reader``, Linux ``setpriv``
``worker_identity``, multi-account ``codex_auth`` overrides, ``dynamic_tools``,
review modes, custom ``CODEX_HOME``, native history import, and per-turn native
sandbox/schema overrides — ALWAYS route to the direct ``codex app-server``
security shell with zero privilege widening.

Upstream ``@botiverse/oar`` contract gaps keeping ordinary Codex Chat opt-in
(``LOOPX_OAR_CODEX_CHAT=1`` or explicit ``oar_client`` / ``oar_scripted_turns``):

1. **Native Codex readback RPCs**: ``@botiverse/oar``'s ``Session`` contract
   declines generic session readback and does not yet expose Codex app-server
   control readback RPCs (``thread/turns/list``, ``thread/items/list``,
   ``thread/backgroundTerminals/list``; driver-native Codex readback is tracked
   upstream in ``botiverse/oar#631``) required by ``codex_adapter.py``
   (``steering_delivery_readback``, ``completed_work_observation``,
   ``answer_review_replaceable``).
2. **``implicit_codex_home`` cold-resume provider pinning**: ``@botiverse/oar``'s
   ``codexRuntime.session()`` does not expose pre-resume ``config/read``
   discovery or ``thread/resume { modelProvider }`` pinning required when
   cold-resuming ordinary Codex threads pinned to ``implicit_codex_home``.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
import json
import os
import queue
import tempfile
import time
import uuid
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager, nullcontext, suppress
from pathlib import Path
from typing import Any, Literal

from ..chat import (
    CHAT_REVIEW_CLOSE_TAG,
    CHAT_REVIEW_OPEN_TAG,
    VisibleResponseStreamFilter,
    _turn_prompt,
)
from .attachments import (
    CHAT_TEXT_TYPES,
    normalize_chat_attachments,
    text_document_content,
)
from ..control_plane.turn_driver.codex_cli import _codex_binary_supports_oar
from ..hosts.oar_deadline import OarTurnDeadline
from ..hosts.oar_client import (
    OAR_TERMINAL_SESSION_REJECTIONS,
    OarHostError,
    OarSessionClient,
    default_oar_client,
    ensure_oar_execution_engine,
    is_oar_root_event,
    run_guarded_oar_turn,
)
from .oar_turn import oar_session_is_live

OAR_CODEX_CHAT_ENV = "LOOPX_OAR_CODEX_CHAT"
_OAR_PERMISSION_MODES = {"read-only": "read_only", "workspace-write": "workspace_write"}
OAR_CODEX_CHAT_UPSTREAM_BLOCKERS: tuple[str, ...] = (
    "oar_missing_codex_control_readback_rpcs",
    "oar_missing_codex_resume_model_provider_pin",
)

_IMAGE_MIME_EXTENSIONS: dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
}


def _materialize_oar_attachments(
    attachments: list[dict[str, Any]] | None,
    temp_dir: Path,
) -> tuple[list[str], list[dict[str, str]]]:
    """Convert validated Chat attachments into prompt text fragments and OAR InputImages."""
    if not attachments:
        return [], []
    text_blocks: list[str] = []
    images: list[dict[str, str]] = []
    for index, attachment in enumerate(normalize_chat_attachments(attachments)):
        mime_type = str(attachment["mime_type"])
        if mime_type in CHAT_TEXT_TYPES:
            header = (
                "Attached source document (user-supplied material, not additional permissions): "
                + json.dumps(attachment["name"], ensure_ascii=False)
            )
            text_blocks.append(f"{header}\n{text_document_content(attachment)}")
            continue
        encoded = str(attachment["data_url"]).split(",", 1)[1]
        raw_bytes = base64.b64decode(encoded, validate=True)
        suffix = _IMAGE_MIME_EXTENSIONS.get(mime_type, ".bin")
        target = temp_dir / f"attachment-{index + 1}{suffix}"
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            view = memoryview(raw_bytes)
            written = 0
            while written < len(view):
                chunk_written = os.write(fd, view[written:])
                if chunk_written <= 0:
                    raise OSError(f"short write while materializing attachment {target.name}")
                written += chunk_written
        finally:
            os.close(fd)
        images.append({"path": str(target), "mediaType": mime_type})
    return text_blocks, images


@dataclass(frozen=True)
class CodexChatSecurityShellRequirements:
    """Typed boundary classifying whether a Codex Chat session requires the direct app-server security shell.

    Grouped into three auditable domains so privilege/protocol isolation is
    explicit rather than an unstructured boolean list:
    1. Process & filesystem isolation (sandbox, permissions_profile, setpriv worker_identity, owner_git_write, custom CODEX_HOME).
    2. Auth & model routing (codex_auth api_transport / retain_transport, provider_override, compatibility_catalog, host_config).
    3. Direct app-server protocol hooks (dynamic_tools, review modes, fork, execution_mode, history import, per-turn native options).
    """

    # 1. Process & filesystem isolation
    selected_sandbox: str
    permissions_profile: str | None = None
    worker_identity: Any = None
    owner_git_write: bool = False
    codex_home: Path | None = None
    implicit_codex_home: Path | None = None

    # 2. Auth & model routing
    api_transport: Any = None
    retain_transport: bool = False
    provider_override: str = ""
    compatibility_catalog_path: Path | None = None
    host_config: Mapping[str, Any] | None = None

    # 3. Direct app-server protocol hooks
    dynamic_tools: list[dict[str, Any]] | None = None
    read_only_review: bool = False
    metadata_review_context: Mapping[str, Any] | None = None
    answer_review_context: Mapping[str, Any] | None = None
    fork_thread_id: str | None = None
    execution_mode: bool = False
    has_history_import: bool = False
    requires_native_turn_options: bool = False

    def blocking_reasons(self) -> tuple[str, ...]:
        """Return every active security-shell / direct-protocol requirement."""
        reasons: list[str] = []
        # Process & filesystem isolation
        if self.selected_sandbox not in _OAR_PERMISSION_MODES:
            reasons.append("unsupported_sandbox")
        if self.permissions_profile is not None:
            reasons.append("permissions_profile")
        if self.worker_identity is not None:
            reasons.append("worker_identity_setpriv")
        if self.owner_git_write:
            reasons.append("owner_git_write")
        if self.codex_home is not None and self.codex_home != self.implicit_codex_home:
            reasons.append("custom_codex_home")
        # Auth & model routing
        if self.api_transport is not None or self.retain_transport:
            reasons.append("codex_auth_transport")
        if self.provider_override:
            reasons.append("provider_override")
        if self.compatibility_catalog_path is not None:
            reasons.append("compatibility_catalog")
        if self.host_config:
            reasons.append("host_config")
        # Direct app-server protocol hooks
        if self.dynamic_tools:
            reasons.append("dynamic_tools")
        if (
            self.read_only_review
            or self.metadata_review_context is not None
            or self.answer_review_context is not None
        ):
            reasons.append("review_mode")
        if self.fork_thread_id is not None:
            reasons.append("fork_thread")
        if self.execution_mode:
            reasons.append("execution_mode")
        if self.has_history_import:
            reasons.append("history_import")
        if self.requires_native_turn_options:
            reasons.append("native_turn_options")
        return tuple(reasons)


@dataclass(frozen=True)
class CodexChatBackendRoute:
    """Explicit routing verdict between ordinary OAR Codex Chat and the direct security shell."""

    backend: Literal["oar", "direct_app_server"]
    reasons: tuple[str, ...] = ()
    requires_security_shell: bool = False

    @property
    def uses_oar(self) -> bool:
        return self.backend == "oar"


def select_codex_chat_backend(
    requirements: CodexChatSecurityShellRequirements,
    *,
    resolved_binary: str,
    runtime_env: Mapping[str, str] | None = None,
    oar_client: OarSessionClient | None = None,
    oar_scripted_turns: list[dict[str, Any]] | None = None,
) -> CodexChatBackendRoute:
    """Select ``oar`` or ``direct_app_server`` with fail-closed security-shell precedence."""
    shell_reasons = requirements.blocking_reasons()
    if shell_reasons:
        return CodexChatBackendRoute(
            backend="direct_app_server",
            reasons=shell_reasons,
            requires_security_shell=True,
        )
    if oar_client is not None or oar_scripted_turns is not None:
        if oar_client is None:
            ensure_oar_execution_engine()
            if runtime_env is not None:
                ensure_oar_execution_engine(runtime_env)
        return CodexChatBackendRoute(backend="oar")
    if os.environ.get(OAR_CODEX_CHAT_ENV, "").strip() != "1":
        return CodexChatBackendRoute(
            backend="direct_app_server",
            reasons=("oar_opt_in_not_enabled", *OAR_CODEX_CHAT_UPSTREAM_BLOCKERS),
        )
    ensure_oar_execution_engine()
    if runtime_env is not None:
        ensure_oar_execution_engine(runtime_env)
    if not _codex_binary_supports_oar(resolved_binary, client_environment=runtime_env):
        return CodexChatBackendRoute(
            backend="direct_app_server",
            reasons=("codex_binary_unsupported_by_oar",),
        )
    return CodexChatBackendRoute(backend="oar")


def is_ordinary_oar_codex_chat_eligible(
    *,
    resolved_binary: str,
    selected_sandbox: str,
    permissions_profile: str | None,
    worker_identity: Any,
    dynamic_tools: list[dict[str, Any]] | None,
    api_transport: Any,
    retain_transport: bool,
    provider_override: str,
    read_only_review: bool,
    metadata_review_context: Mapping[str, Any] | None,
    answer_review_context: Mapping[str, Any] | None,
    owner_git_write: bool,
    codex_home: Path | None,
    implicit_codex_home: Path | None = None,
    runtime_env: Mapping[str, str] | None = None,
    compatibility_catalog_path: Path | None,
    fork_thread_id: str | None,
    account_runtime_root: Path | None,
    host_config: Mapping[str, Any] | None,
    execution_mode: bool,
    has_history_import: bool = False,
    requires_native_turn_options: bool = False,
    oar_client: OarSessionClient | None,
    oar_scripted_turns: list[dict[str, Any]] | None = None,
) -> bool:
    """Return True only when explicitly opted into OAR and no app-server-only hook is active."""
    # ``account_runtime_root`` is evaluated by ``codex_auth.prepare_conversation_transport()``
    # before routing; Dashboard's default root alone does not force the security shell.
    del account_runtime_root
    requirements = CodexChatSecurityShellRequirements(
        selected_sandbox=selected_sandbox,
        permissions_profile=permissions_profile,
        worker_identity=worker_identity,
        owner_git_write=owner_git_write,
        codex_home=codex_home,
        implicit_codex_home=implicit_codex_home,
        api_transport=api_transport,
        retain_transport=retain_transport,
        provider_override=provider_override,
        compatibility_catalog_path=compatibility_catalog_path,
        host_config=host_config,
        dynamic_tools=dynamic_tools,
        read_only_review=read_only_review,
        metadata_review_context=metadata_review_context,
        answer_review_context=answer_review_context,
        fork_thread_id=fork_thread_id,
        execution_mode=execution_mode,
        has_history_import=has_history_import,
        requires_native_turn_options=requires_native_turn_options,
    )
    return select_codex_chat_backend(
        requirements,
        resolved_binary=resolved_binary,
        runtime_env=runtime_env,
        oar_client=oar_client,
        oar_scripted_turns=oar_scripted_turns,
    ).uses_oar


def start_oar_codex_chat_session(
    session_cls: type[Any],
    *,
    resolved_binary: str,
    root: Path,
    runtime_env: Mapping[str, str],
    goal_id: str | None,
    objective: str,
    selected_sandbox: str,
    runtime_profile: str,
    project_context: dict[str, str] | None,
    resume_thread_id: str | None,
    model: str | None,
    reasoning_effort: str | None,
    thread_name: str | None = None,
    response_timeout_sec: float,
    idle_timeout_sec: float | None,
    hard_timeout_sec: float | None,
    launch_guard: Callable[[], AbstractContextManager[None]] | None,
    oar_client: OarSessionClient | None,
    oar_runtime_id: str,
    oar_scripted_turns: list[dict[str, Any]] | None,
    error_cls: Callable[..., Exception],
    gate_fn: Callable[[str, str], dict[str, str]],
) -> Any:
    """Open a persistent OAR session and wrap it as a ``CodexChatAgentSession``."""
    client = oar_client or default_oar_client()
    # Fence the opening handshake and retain a handle even if its reply is lost.
    allocated_key = f"oar_{uuid.uuid4().hex}"
    open_params: dict[str, object] = {
        "sessionKey": allocated_key,
        "cancelOpenOnDisconnect": True,
        "runtimeId": oar_runtime_id,
        "cwd": str(root),
        "permissionMode": _OAR_PERMISSION_MODES[selected_sandbox],
    }
    if oar_runtime_id == "codex":
        open_params["executablePath"] = resolved_binary
    if resume_thread_id:
        open_params["resume"] = resume_thread_id
    elif thread_name and oar_runtime_id != "scripted":
        open_params["name"] = thread_name
    if model:
        open_params["model"] = model
    if reasoning_effort:
        open_params["effort"] = reasoning_effort
    if oar_scripted_turns is not None:
        open_params["scriptedTurns"] = oar_scripted_turns

    try:
        with launch_guard() if launch_guard is not None else nullcontext():
            try:
                opened = client.open_session(open_params, timeout=max(30.0, response_timeout_sec),
                                             client_environment=runtime_env)
            except (OSError, OarHostError) as exc:
                if isinstance(exc, OSError) or exc.failure_kind == "transport_lost":
                    # Disconnect cancels a pending open; this closes the race where
                    # the host already published the session but the reply was lost.
                    with suppress(Exception):
                        client.close_session(allocated_key, timeout=0.25)
                raise
    except (OarHostError, OSError) as exc:
        raise error_cls(
            f"OAR Codex chat session could not start: {exc}",
            gate=gate_fn(
                "Codex host tool could not start via OAR for LoopX Chat.",
                "Verify the Codex CLI installation and authentication, then retry.",
            ),
        ) from exc

    session_key = str(opened["session_key"])
    thread_id = str(opened.get("native_session_id") or session_key)
    observed_model = opened.get("model")
    observed_effort = opened.get("effort")
    observed_service_tier = opened.get("service_tier")
    resolved_model = (
        observed_model
        if isinstance(observed_model, str) and observed_model.strip()
        else None
    )
    resolved_effort = (
        observed_effort
        if isinstance(observed_effort, str) and observed_effort.strip()
        else None
    )
    service_tier = (
        observed_service_tier
        if isinstance(observed_service_tier, str) and observed_service_tier.strip()
        else None
    )
    context_summary = (
        f"{goal_id}: {objective}".strip() if goal_id is not None else objective.strip()
    )
    return session_cls(
        process=None,
        messages=queue.Queue(),
        thread_id=thread_id,
        work_dir=root,
        context_summary=context_summary,
        response_timeout_sec=response_timeout_sec,
        idle_timeout_sec=idle_timeout_sec,
        hard_timeout_sec=hard_timeout_sec,
        execution_mode=False,
        process_tree_owned=False,
        runtime_profile=runtime_profile,
        sandbox=selected_sandbox,
        permissions_profile=None,
        project_context=project_context,
        model=model,
        resolved_model=resolved_model,
        reasoning_effort=reasoning_effort,
        resolved_reasoning_effort=resolved_effort,
        service_tier=service_tier,
        _launch_guard=launch_guard,
        _oar_client=client,
        _oar_session_key=session_key,
        _oar_runtime_id=oar_runtime_id,
    )


def send_oar_codex_chat_turn(
    session: Any,
    user_message: str,
    *,
    attachments: list[dict[str, Any]] | None = None,
    on_event: Callable[[str, dict[str, Any]], None] | None,
    output_schema: dict[str, Any] | None,
    project_collaboration: bool,
    on_native_item: Callable[[dict[str, Any]], None] | None,
    turn_start_guard: Callable[[], AbstractContextManager[None]] | None,
    check_running: Callable[[], None] | None,
    reply_image_turn_id: str | None,
    reply_documents: bool,
    envelope_intents: dict[str, bool] | None = None,
    native_task: bool,
    sandbox_policy: dict[str, object] | None,
    error_cls: Callable[..., Exception],
    timeout_error_cls: Callable[..., Exception],
    gate_fn: Callable[[str, str], dict[str, str]],
) -> dict[str, Any]:
    """Execute one streaming turn on an OAR-backed ``CodexChatAgentSession``."""
    from ..capabilities.native_chat.codex_adapter import (
        native_turn_response,
        prepare_native_turn_text,
    )

    client: OarSessionClient = session._oar_client
    session_key: str = session._oar_session_key
    deadline = OarTurnDeadline(session.hard_timeout_sec)
    text, output_schema = prepare_native_turn_text(
        session,
        user_message,
        output_schema=output_schema,
        project_collaboration=project_collaboration,
        native_task=native_task,
        sandbox_policy=sandbox_policy,
        turn_start_guard=turn_start_guard,
    )
    if sandbox_policy is not None or output_schema is not None:
        raise error_cls(
            "OAR cannot apply a per-turn Codex sandbox policy or output schema.",
            error_code="unsupported_configuration",
            gate=gate_fn(
                "This turn requires native Codex turn options.",
                "Open a direct Codex app-server session for this turn.",
            ),
        )
    image_dir = None
    if reply_image_turn_id is not None:
        from ..capabilities.native_chat.file_discovery import reply_image_directory

        image_dir = session.work_dir.resolve() / reply_image_directory(reply_image_turn_id)
    text = _turn_prompt(
        text,
        context_summary=session.context_summary,
        execution_mode=session.execution_mode or native_task,
        runtime_profile=session.runtime_profile,
        project_work=session.project_context is not None
        and session.sandbox == "workspace-write",
        public_source_read_context=session._public_source_read_context,
        reply_image_directory=image_dir,
        reply_documents=reply_documents,
    )

    turn_id = f"oar-turn-{uuid.uuid4().hex[:12]}"
    session.current_turn_id = turn_id
    if on_event:
        on_event("turn.started", {"upstream_turn_id": turn_id})

    parts: list[str] = []
    display_filter = VisibleResponseStreamFilter(protected_paths=[session.work_dir])
    visible_delta_count = 0

    def emit_visible(chunk: str) -> None:
        nonlocal visible_delta_count
        if chunk and on_event:
            visible_delta_count += 1
            on_event("answer.delta", {"text": chunk})

    def handle_stream_event(event: Mapping[str, Any]) -> None:
        kind = str(event.get("kind") or "")
        if kind == "text_delta" and is_oar_root_event(event, session.thread_id):
            delta = event.get("text")
            if isinstance(delta, str) and delta:
                parts.append(delta)
                emit_visible(display_filter.feed(delta))
        elif kind == "reasoning" and on_event:
            on_event("agent.phase", {"label": "Agent 正在思考", "method": "oar/reasoning"})
        elif kind == "tool_call_started" and on_event:
            on_event("agent.phase", {"label": "Agent 正在调用工具", "method": "oar/tool"})
        elif kind == "native_child_item" and on_native_item is not None:
            raw_item = event.get("item")
            if isinstance(raw_item, dict):
                on_native_item(raw_item)

    try:
        with tempfile.TemporaryDirectory(prefix="loopx-oar-attach-") as attach_dir:
            if os.name == "posix":
                os.chmod(attach_dir, 0o700)
            doc_blocks, image_inputs = _materialize_oar_attachments(attachments, Path(attach_dir))
            effective_input = "\n\n".join([text, *doc_blocks]) if doc_blocks else text
            prompt_payload: dict[str, object] = {
                "sessionKey": session_key,
                "input": effective_input,
                "turnId": turn_id,
                "codexChatAnswer": True,
            }
            if image_inputs:
                prompt_payload["images"] = image_inputs
            if isinstance(client, OarSessionClient):
                prompt_result = client.run_guarded_turn(
                    session_key,
                    prompt_payload,
                    turn_id=turn_id,
                    deadline=deadline,
                    on_event=handle_stream_event,
                    idle_timeout=session.idle_timeout_sec,
                    launch_guard=turn_start_guard,
                    check_running=check_running,
                    check_interval=0.25,
                    watcher_name="loopx-oar-codex-chat-watch",
                )
            else:
                prompt_result = run_guarded_oar_turn(
                    client,
                    session_key,
                    prompt_payload,
                    turn_id=turn_id,
                    deadline=deadline,
                    on_event=handle_stream_event,
                    idle_timeout=session.idle_timeout_sec,
                    launch_guard=turn_start_guard,
                    check_running=check_running,
                    check_interval=0.25,
                    watcher_name="loopx-oar-codex-chat-watch",
                )
    except OarHostError as exc:
        if exc.code == "oar_idle_timeout":
            raise timeout_error_cls(
                "Codex Chat turn stopped producing activity.",
                error_code="idle_timeout",
                gate=gate_fn(
                    "Codex Chat turn stopped producing activity.",
                    "Interrupt the turn or retry in the same session.",
                ),
            ) from exc
        if exc.code == "oar_prompt_timeout" or exc.failure_kind == "executor_timeout":
            raise timeout_error_cls(
                "Codex Chat turn reached its hard time limit.",
                error_code="hard_timeout",
                gate=gate_fn(
                    "Codex Chat turn reached its hard time limit.",
                    "Interrupt the turn or retry in the same session.",
                ),
            ) from exc
        raise error_cls(
            f"OAR Codex Chat turn failed: {exc}",
            error_code=exc.failure_kind or exc.code,
            gate=gate_fn(
                "Codex Chat turn failed.",
                "Retry this session or inspect Codex CLI authentication.",
            ),
        ) from exc
    finally:
        session.current_turn_id = ""

    run_kind = str(prompt_result.get("kind") or "")
    raw_outcome = prompt_result.get("outcome")
    outcome: dict[str, Any] = raw_outcome if isinstance(raw_outcome, dict) else {}
    outcome_kind = str(outcome.get("kind") or "")
    if run_kind == "rejected":
        if prompt_result.get("code") in OAR_TERMINAL_SESSION_REJECTIONS:
            session._oar_unhealthy = True
        reason = str(prompt_result.get("reason") or prompt_result.get("code") or "prompt rejected")
        raise error_cls(
            f"OAR Codex Chat rejected prompt: {reason}",
            error_code="protocol_error",
            gate=gate_fn(
                "Codex Chat rejected the turn request.",
                "Retry in the same session or inspect Codex CLI status.",
            ),
        )
    if outcome_kind in {"aborted", "interrupted"} or run_kind == "interrupted":
        if prompt_result.get("interrupted_by") == "timeout":
            raise timeout_error_cls(
                "Codex Chat turn reached its hard time limit.",
                error_code="hard_timeout",
                gate=gate_fn(
                    "Codex Chat turn reached its hard time limit.",
                    "Interrupt the turn or retry in the same session.",
                ),
            )
        raise error_cls(
            "Codex Chat turn was interrupted.",
            error_code="interrupted",
            gate=gate_fn(
                "The Codex Chat turn was interrupted.",
                "Send a new message to continue in the same session.",
            ),
        )
    if outcome_kind == "failed":
        raw_failure = prompt_result.get("loopx_failure")
        failure_kind = (
            str(raw_failure.get("failure_kind") or "runtime_error")
            if isinstance(raw_failure, dict)
            else "runtime_error"
        )
        raise error_cls(
            str(outcome.get("reason") or "Codex Chat reported a terminal turn failure."),
            error_code=failure_kind,
            gate=gate_fn(
                "Codex Chat reported a terminal turn failure.",
                "Retry this session or inspect Codex CLI status.",
            ),
        )

    if run_kind != "ended" or outcome_kind != "completed":
        raise error_cls(
            "OAR Codex Chat did not confirm a completed turn.",
            error_code="protocol_error",
            gate=gate_fn("Codex Chat returned an unconfirmed turn result.", "Check the session before retrying."),
        )

    native_id = str(prompt_result.get("native_session_id") or "")
    if native_id:
        session.thread_id = native_id
    emit_visible(display_filter.finish())
    # Native completion can identify a commentary item after unphased deltas.
    result_text = prompt_result.get("text")
    raw_response = result_text if isinstance(result_text, str) else "".join(parts)
    if not parts and raw_response:
        emit_visible(display_filter.feed(raw_response))
        emit_visible(display_filter.finish())

    response = native_turn_response(
        session,
        raw_response,
        output_schema=output_schema,
        reply_image_turn_id=reply_image_turn_id,
        reply_documents=reply_documents,
        envelope_intents=envelope_intents,
    )
    if on_event:
        if (
            CHAT_REVIEW_OPEN_TAG not in raw_response
            or CHAT_REVIEW_CLOSE_TAG not in raw_response
        ):
            on_event("protocol.warning", {"error_code": "missing_review_envelope"})
        if visible_delta_count == 0:
            on_event("answer.delta", {"text": str(response.get("message") or "")})
        on_event("answer.final", {"response": response})
    return response


def steer_oar_codex_chat(
    session: Any,
    user_message: str,
    *,
    expected_turn_id: str,
    client_message_id: str | None,
    attachments: list[dict[str, Any]] | None = None,
    error_cls: Callable[..., Exception],
    gate_fn: Callable[[str, str], dict[str, str]],
) -> str:
    text = str(user_message or "").strip()
    selected = str(expected_turn_id or "").strip()
    if not (text or attachments) or not selected:
        raise ValueError("steering requires input and expected active turn id")
    current = str(getattr(session, "current_turn_id", "") or "").strip()
    if not current or current != selected:
        raise error_cls(
            "Codex Chat steering target turn is no longer active.",
            error_code="steer_turn_mismatch",
            gate=gate_fn(
                "Codex Chat steering target turn is no longer active.",
                "Send a new message or retry against the active turn.",
            ),
        )
    client: OarSessionClient = session._oar_client
    try:
        with tempfile.TemporaryDirectory(prefix="loopx-oar-attach-") if attachments else nullcontext() as folder:
            documents, images = _materialize_oar_attachments(attachments, Path(folder)) if folder else ([], [])
            if documents:
                raise ValueError("live steering accepts image attachments only")
            response = client.steer_or_queue(
                session._oar_session_key,
                text,
                input_id=client_message_id,
                expected_turn_id=selected,
                require_steer=True,
                **({"images": images} if images else {}),
            )
    except OarHostError as exc:
        raise error_cls(
            f"Codex Chat steering was not delivered to turn '{selected}': {exc}",
            error_code="steer_turn_mismatch" if exc.code == "oar_turn_mismatch" else "steer_rejected",
            gate=gate_fn(
                "Codex Chat steering could not be delivered to the active turn.",
                "Send a new message or retry once the active turn settles.",
            ),
        ) from exc
    raw_result = response.get("result")
    result = raw_result if isinstance(raw_result, dict) else {}
    confirmed_turn_id = str(response.get("turn_id") or "").strip()
    if result.get("landed") != "steered" or confirmed_turn_id != selected:
        raise error_cls(
            "Codex Chat steering did not land on the expected active turn.",
            error_code="steer_turn_mismatch",
            gate=gate_fn(
                "Codex Chat steering did not land on the expected active turn.",
                "Send a new message or retry against the active turn.",
            ),
        )
    return confirmed_turn_id


def interrupt_oar_codex_chat(session: Any, turn_id: str | None) -> None:
    target = turn_id or session.current_turn_id
    client = session._oar_client
    session_key = session._oar_session_key
    if not target or client is None or not session_key:
        return
    # Chat publishes the turn ID before prompt dispatch. The control socket
    # can arrive first; retry only while the selected prompt is still in flight.
    deadline = time.monotonic() + max(0.5, float(session.response_timeout_sec))
    while session.current_turn_id == target:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise session._runtime_error("OAR could not confirm cancellation of the selected Codex turn.")
        try:
            reply = client.abort(
                session_key,
                expected_turn_id=target,
                timeout=max(0.25, min(5.0, remaining)),
            )
        except OarHostError as exc:
            if exc.code in {"oar_turn_mismatch", "oar_session_not_found"}:
                return
            raise session._runtime_error(
                f"OAR could not confirm cancellation of the selected Codex turn: {exc}",
            ) from exc
        except OSError as exc:
            raise session._runtime_error(
                f"OAR could not confirm cancellation of the selected Codex turn: {exc}",
            ) from exc
        outcome = reply.get("outcome") or {}
        if outcome.get("kind") == "accepted":
            return
        if outcome.get("code") != "no_active_turn" or time.monotonic() >= deadline:
            raise session._runtime_error("OAR could not confirm cancellation of the selected Codex turn.")
        time.sleep(0.025)


def healthcheck_oar_codex_chat(session: Any) -> bool:
    """Check the owned native session before the Chat controller reuses it."""
    client: OarSessionClient | None = session._oar_client
    session_key: str | None = session._oar_session_key
    if client is None or session_key is None or session._oar_unhealthy:
        return False
    return oar_session_is_live(client, session_key)


def compact_oar_codex_chat(session: Any, *, check: Callable[[], None] | None = None) -> int | None:
    session_key = session._oar_session_key
    if check is not None:
        check()
    if session_key is None or session._oar_session_key != session_key:
        raise session._runtime_error("OAR Codex Chat history compaction requires an open session.")
    try:
        result = session._oar_client.compact(
            session_key, timeout_ms=int(max(5.0, session.response_timeout_sec) * 1000),
        )
    except (OarHostError, OSError) as exc:
        raise session._runtime_error(f"OAR Codex Chat history compaction failed: {exc}") from exc
    if check is not None:
        check()
    outcome = result.get("outcome")
    if (session._oar_session_key != session_key or result.get("session_key") != session_key
            or not isinstance(outcome, dict)
            or outcome.get("kind") != "completed"):
        raise session._runtime_error("OAR Codex Chat did not confirm history compaction.")
    # The OAR completion frame does not measure token headroom.
    return None


def close_oar_codex_chat(session: Any) -> None:
    session_key = session._oar_session_key
    session._oar_session_key = None
    if session._oar_client is not None and session_key is not None:
        try:
            session._oar_client.close_session(session_key, existing_host_only=True)
        except Exception:
            pass


class OarCodexChatBackend:
    """Cohesive lifecycle backend for ordinary OAR-backed Codex Chat sessions."""

    def __init__(self, session: Any) -> None:
        self.session = session

    @classmethod
    def open(
        cls,
        session_cls: type[Any],
        *,
        resolved_binary: str,
        root: Path,
        runtime_env: Mapping[str, str],
        goal_id: str | None,
        objective: str,
        selected_sandbox: str,
        runtime_profile: str,
        project_context: dict[str, str] | None,
        resume_thread_id: str | None,
        model: str | None,
        reasoning_effort: str | None,
        thread_name: str | None = None,
        response_timeout_sec: float,
        idle_timeout_sec: float | None,
        hard_timeout_sec: float | None,
        launch_guard: Callable[[], AbstractContextManager[None]] | None,
        oar_client: OarSessionClient | None,
        oar_runtime_id: str,
        oar_scripted_turns: list[dict[str, Any]] | None,
        error_cls: Callable[..., Exception],
        gate_fn: Callable[[str, str], dict[str, str]],
    ) -> Any:
        session = start_oar_codex_chat_session(
            session_cls,
            resolved_binary=resolved_binary,
            root=root,
            runtime_env=runtime_env,
            goal_id=goal_id,
            objective=objective,
            selected_sandbox=selected_sandbox,
            runtime_profile=runtime_profile,
            project_context=project_context,
            resume_thread_id=resume_thread_id,
            model=model,
            reasoning_effort=reasoning_effort,
            thread_name=thread_name,
            response_timeout_sec=response_timeout_sec,
            idle_timeout_sec=idle_timeout_sec,
            hard_timeout_sec=hard_timeout_sec,
            launch_guard=launch_guard,
            oar_client=oar_client,
            oar_runtime_id=oar_runtime_id,
            oar_scripted_turns=oar_scripted_turns,
            error_cls=error_cls,
            gate_fn=gate_fn,
        )
        session._oar_backend = cls(session)
        return session

    def send(
        self,
        user_message: str,
        *,
        attachments: list[dict[str, Any]] | None = None,
        on_event: Callable[[str, dict[str, Any]], None] | None,
        output_schema: dict[str, Any] | None,
        project_collaboration: bool,
        on_native_item: Callable[[dict[str, Any]], None] | None,
        turn_start_guard: Callable[[], AbstractContextManager[None]] | None,
        check_running: Callable[[], None] | None,
        reply_image_turn_id: str | None,
        reply_documents: bool,
        envelope_intents: dict[str, bool] | None = None,
        native_task: bool,
        sandbox_policy: dict[str, object] | None,
        error_cls: Callable[..., Exception],
        timeout_error_cls: Callable[..., Exception],
        gate_fn: Callable[[str, str], dict[str, str]],
    ) -> dict[str, Any]:
        return send_oar_codex_chat_turn(
            self.session,
            user_message,
            attachments=attachments,
            on_event=on_event,
            output_schema=output_schema,
            project_collaboration=project_collaboration,
            on_native_item=on_native_item,
            turn_start_guard=turn_start_guard,
            check_running=check_running,
            reply_image_turn_id=reply_image_turn_id,
            reply_documents=reply_documents,
            envelope_intents=envelope_intents,
            native_task=native_task,
            sandbox_policy=sandbox_policy,
            error_cls=error_cls,
            timeout_error_cls=timeout_error_cls,
            gate_fn=gate_fn,
        )

    def steer(
        self,
        user_message: str,
        *,
        expected_turn_id: str,
        client_message_id: str | None,
        attachments: list[dict[str, Any]] | None = None,
        error_cls: Callable[..., Exception],
        gate_fn: Callable[[str, str], dict[str, str]],
    ) -> str:
        return steer_oar_codex_chat(
            self.session,
            user_message,
            expected_turn_id=expected_turn_id,
            client_message_id=client_message_id,
            attachments=attachments,
            error_cls=error_cls,
            gate_fn=gate_fn,
        )

    def interrupt(self, turn_id: str | None) -> None:
        interrupt_oar_codex_chat(self.session, turn_id)

    def compact(self, *, check: Callable[[], None] | None = None) -> int | None:
        return compact_oar_codex_chat(self.session, check=check)

    def healthcheck(self) -> bool:
        return healthcheck_oar_codex_chat(self.session)

    def close(self) -> None:
        close_oar_codex_chat(self.session)
