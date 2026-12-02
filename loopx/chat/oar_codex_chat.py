"""OAR-backed backend for ordinary (non-isolated) Codex Chat sessions.

High-isolation Codex Chat sessions — workspace-only ``permissions_profile`` with
``config/read`` layer checks and ``public_source_reader``, Linux ``setpriv``
``worker_identity``, multi-account ``codex_auth`` overrides, ``dynamic_tools``,
review modes, and custom ``CODEX_HOME`` — intentionally stay on the dedicated
direct ``codex app-server`` security shell in :mod:`loopx.chat_agent`.

Ordinary owner-local Codex Chat sessions delegate here so session lifecycle,
NDJSON streaming, steering, compaction, abort, and subagent observation share
LoopX's unified :class:`OarSessionClient` runtime.
"""

from __future__ import annotations

import queue
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path
from typing import Any

from ..chat import (
    CHAT_REVIEW_CLOSE_TAG,
    CHAT_REVIEW_OPEN_TAG,
    VisibleResponseStreamFilter,
    _turn_prompt,
)
from ..control_plane.turn_driver.codex_cli import _codex_binary_supports_oar
from ..hosts.oar_client import (
    OarHostError,
    OarSessionClient,
    default_oar_client,
    oar_execution_engine_selected,
)


def is_ordinary_oar_codex_chat_eligible(
    *,
    resolved_binary: str,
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
    compatibility_catalog_path: Path | None,
    fork_thread_id: str | None,
    account_runtime_root: Path | None,
    host_config: Mapping[str, Any] | None,
    execution_mode: bool,
    oar_client: OarSessionClient | None,
) -> bool:
    """Return True only when no Codex app-server-only security/isolation hook is active."""
    if any(
        (
            permissions_profile is not None,
            worker_identity is not None,
            bool(dynamic_tools),
            api_transport is not None,
            retain_transport,
            bool(provider_override),
            read_only_review,
            metadata_review_context is not None,
            answer_review_context is not None,
            owner_git_write,
            codex_home is not None,
            compatibility_catalog_path is not None,
            fork_thread_id is not None,
            account_runtime_root is not None,
            bool(host_config),
            execution_mode,
        )
    ):
        return False
    if oar_client is not None:
        return True
    return oar_execution_engine_selected() and _codex_binary_supports_oar(resolved_binary)


def start_oar_codex_chat_session(
    session_cls: type[Any],
    *,
    resolved_binary: str,
    root: Path,
    goal_id: str | None,
    objective: str,
    selected_sandbox: str,
    runtime_profile: str,
    project_context: dict[str, str] | None,
    resume_thread_id: str | None,
    model: str | None,
    reasoning_effort: str | None,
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
    open_params: dict[str, object] = {
        "runtimeId": oar_runtime_id,
        "cwd": str(root),
        "permissionMode": (
            "workspace_write" if selected_sandbox == "workspace-write" else "read_only"
        ),
    }
    if oar_runtime_id == "codex":
        open_params["executablePath"] = resolved_binary
    if resume_thread_id:
        open_params["resume"] = resume_thread_id
    if model:
        open_params["model"] = model
    if reasoning_effort:
        open_params["effort"] = reasoning_effort
    if oar_scripted_turns is not None:
        open_params["scriptedTurns"] = oar_scripted_turns

    try:
        with launch_guard() if launch_guard is not None else nullcontext():
            opened = client.open_session(open_params, timeout=max(30.0, response_timeout_sec))
    except OarHostError as exc:
        raise error_cls(
            f"OAR Codex chat session could not start: {exc}",
            gate=gate_fn(
                "Codex host tool could not start via OAR for LoopX Chat.",
                "Verify the Codex CLI installation and authentication, then retry.",
            ),
        ) from exc

    session_key = str(opened["session_key"])
    thread_id = str(opened.get("native_session_id") or session_key)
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
        resolved_model=model,
        reasoning_effort=reasoning_effort,
        resolved_reasoning_effort=reasoning_effort,
        _launch_guard=launch_guard,
        _oar_client=client,
        _oar_session_key=session_key,
        _oar_runtime_id=oar_runtime_id,
    )


def send_oar_codex_chat_turn(
    session: Any,
    user_message: str,
    *,
    on_event: Callable[[str, dict[str, Any]], None] | None,
    output_schema: dict[str, Any] | None,
    project_collaboration: bool,
    on_native_item: Callable[[dict[str, Any]], None] | None,
    turn_start_guard: Callable[[], AbstractContextManager[None]] | None,
    check_running: Callable[[], None] | None,
    reply_image_turn_id: str | None,
    reply_documents: bool,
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
    text, output_schema = prepare_native_turn_text(
        session,
        user_message,
        output_schema=output_schema,
        project_collaboration=project_collaboration,
        native_task=native_task,
        sandbox_policy=sandbox_policy,
        turn_start_guard=turn_start_guard,
    )
    image_dir = None
    if reply_image_turn_id is not None:
        from ..capabilities.native_chat.file_discovery import reply_image_directory

        image_dir = session.work_dir.resolve() / reply_image_directory(reply_image_turn_id)
    if output_schema is None:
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
        if kind == "text_delta":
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

    stop_watch = threading.Event()
    admission_error: list[BaseException] = []

    def _watch_running() -> None:
        while not stop_watch.wait(0.25):
            if check_running is None:
                return
            try:
                check_running()
            except BaseException as exc:  # noqa: BLE001
                admission_error.append(exc)
                try:
                    client.abort(session_key)
                except Exception:
                    pass
                return

    watcher: threading.Thread | None = None
    if check_running is not None:
        watcher = threading.Thread(
            target=_watch_running, name="loopx-oar-codex-chat-watch", daemon=True
        )
        watcher.start()

    limits = [v for v in (session.hard_timeout_sec, session.idle_timeout_sec) if v is not None]
    timeout_sec = min(limits) if limits else max(session.response_timeout_sec, 600.0)
    prompt_payload: dict[str, object] = {
        "sessionKey": session_key,
        "input": text,
        "timeoutMs": int(max(1.0, timeout_sec) * 1000),
    }

    try:
        with turn_start_guard() if turn_start_guard is not None else nullcontext():
            pass
        prompt_result = client.prompt_stream(
            prompt_payload,
            on_event=handle_stream_event,
            timeout=timeout_sec + 15.0,
        )
    except OarHostError as exc:
        if admission_error:
            raise admission_error[0] from exc
        if exc.code == "oar_prompt_timeout" or exc.failure_kind == "executor_timeout":
            raise timeout_error_cls(
                "Codex Chat turn reached its time limit.",
                error_code="hard_timeout",
                gate=gate_fn(
                    "Codex Chat turn reached its time limit.",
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
        stop_watch.set()
        if watcher is not None:
            watcher.join(timeout=2.0)
        session.current_turn_id = ""

    if admission_error:
        raise admission_error[0]
    if check_running is not None:
        check_running()

    raw_outcome = prompt_result.get("outcome")
    outcome: dict[str, Any] = raw_outcome if isinstance(raw_outcome, dict) else {}
    outcome_kind = str(outcome.get("kind") or "")
    if outcome_kind == "aborted":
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

    native_id = str(prompt_result.get("native_session_id") or "")
    if native_id:
        session.thread_id = native_id
    emit_visible(display_filter.finish())
    streamed = "".join(parts)
    result_text = str(prompt_result.get("text") or "")
    raw_response = streamed if streamed.strip() else result_text
    if not parts and result_text:
        emit_visible(display_filter.feed(result_text))
        emit_visible(display_filter.finish())

    response = native_turn_response(
        session,
        raw_response,
        output_schema=output_schema,
        reply_image_turn_id=reply_image_turn_id,
        reply_documents=reply_documents,
    )
    if output_schema is None and on_event:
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
) -> str:
    text = str(user_message or "").strip()
    selected = str(expected_turn_id or "").strip()
    if not text or not selected:
        raise ValueError("steering requires a message and expected active turn id")
    client: OarSessionClient = session._oar_client
    client.steer_or_queue(
        session._oar_session_key,
        text,
        input_id=client_message_id,
    )
    return selected


def interrupt_oar_codex_chat(session: Any) -> None:
    if session._oar_client is not None and session._oar_session_key is not None:
        try:
            session._oar_client.abort(session._oar_session_key)
        except Exception:
            pass


def compact_oar_codex_chat(session: Any) -> int | None:
    if session._oar_client is not None and session._oar_session_key is not None:
        session._oar_client.compact(
            session._oar_session_key,
            timeout_ms=int(max(5.0, session.response_timeout_sec) * 1000),
        )
    return int(time.time())


def close_oar_codex_chat(session: Any) -> None:
    session_key = session._oar_session_key
    session._oar_session_key = None
    if session._oar_client is not None and session_key is not None:
        try:
            session._oar_client.close_session(session_key)
        except Exception:
            pass
