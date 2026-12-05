"""Unified OAR-backed managed-operation Turn host for DSH and Codex.

Provides built-in operation tools over OAR's authenticated in-process ``serveMcpTools`` HTTP MCP bridge backed by a per-turn loopback
callback wired directly to ``managed_operation_host.operation_tool_handler``.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import ExitStack, suppress
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import threading
from typing import Any
import uuid

from ...extensions.codex_native_child import native_child_observer
from ...hosts.dsh.turn_host_adapter import (
    build_result,
    extract_turn_authority,
    parse_model_json,
    render_prompt,
)
from ...hosts.oar_deadline import oar_timeout_ms
from ...hosts.oar_client import OarHostError, OarSessionClient, default_oar_client
from ..goals.first_party_host_admission import (
    FirstPartyHostGoalAdmission,
    FirstPartyHostRuntimeRejected,
)
from . import managed_operation_host as operations
from .codex_sessions import _lineage, select_managed_operation_session
from .host_binding import OAR_DSH_OUTPUT_LIMIT_UNSUPPORTED, dsh_output_token_budget
from .host_candidate import assert_turn_host_request_version
from .host_failure import BuiltInHostError
from .operation_requests import operation_request_source, request_reference_instruction

OAR_DSH_OPERATION_TRANSPORT = "oar-dsh-operation-mcp-v0"
OAR_CODEX_OPERATION_TRANSPORT = "oar-codex-operation-mcp-v0"
_RUNNING_GOAL_CHECK_SECONDS = 1.0


class _LoopbackOperationCallbackServer:
    """Ephemeral 127.0.0.1 HTTP endpoint dispatching ``loopx_operation`` calls."""

    def __init__(self, handler: Callable[[str, Any, dict[str, Any]], dict[str, Any]]) -> None:
        self._handler = handler
        self._lock = threading.Lock()
        self._native_context: dict[str, Any] = {}
        self.callback_auth = secrets.token_hex(24)
        parent = self

        class _RequestHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                del format, args

            def do_POST(self) -> None:
                if self.headers.get("x-loopx-callback-token") != parent.callback_auth:
                    self.send_response(403)
                    self.end_headers()
                    return
                length = int(self.headers.get("content-length") or "0")
                raw = self.rfile.read(min(length, 262_144))
                try:
                    payload = json.loads(raw.decode("utf-8"))
                    tool_name = str(payload.get("tool") or "")
                    arguments = payload.get("arguments")
                    with parent._lock:
                        native = dict(parent._native_context)
                    result = parent._handler(tool_name, arguments, native)
                except Exception:  # noqa: BLE001
                    result = {
                        "ok": False,
                        "error": "operation_admission_rejected",
                        "execution_allowed": False,
                    }
                encoded = json.dumps(result, separators=(",", ":")).encode("utf-8")
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _RequestHandler)
        self._thread = threading.Thread(
            target=self._server.serve_forever, name="loopx-oar-operation-cb", daemon=True,
        )
        self._thread.start()

    @property
    def url(self) -> str:
        raw_host, port = self._server.server_address[:2]
        host = raw_host.decode("utf-8") if isinstance(raw_host, (bytes, bytearray)) else str(raw_host)
        return f"http://{host}:{int(port)}/operation"

    def set_native_context(self, *, thread_id: str, host_turn_id: str) -> None:
        with self._lock:
            self._native_context = {"thread_id": thread_id, "host_turn_id": host_turn_id}

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5.0)

    def __enter__(self) -> _LoopbackOperationCallbackServer:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()


def _send_oar_operation_prompt(
    client: OarSessionClient,
    prompt_payload: dict[str, object],
    *,
    timeout_seconds: float,
    child_observer: Any,
    session_id: str,
    invocation_id: str,
    goal_admission: FirstPartyHostGoalAdmission | None,
    launch_guard: Callable[[], Any],
) -> dict[str, object]:
    """Dispatch the admitted prompt and retain native-child stream evidence."""
    observed_child_count = 0

    def record_native_child(item: Mapping[str, Any]) -> None:
        if child_observer is None:
            return

        def commit() -> None:
            child_observer.observe(item, session_id=session_id, invocation_id=invocation_id)

        if goal_admission is None:
            commit()
        else:
            goal_admission.accept_result(commit)

    def on_oar_event(event: Mapping[str, Any]) -> None:
        nonlocal observed_child_count
        if event.get("kind") == "native_child_item" and isinstance(event.get("item"), Mapping):
            observed_child_count += 1
            record_native_child(event["item"])

    if child_observer is not None:
        if isinstance(client, OarSessionClient):
            prompt_result = client.prompt_stream(
                prompt_payload,
                on_event=on_oar_event,
                timeout=timeout_seconds + 15.0,
                launch_guard=launch_guard,
            )
        else:
            with launch_guard():
                pass
            prompt_result = client.prompt_stream(
                prompt_payload,
                on_event=on_oar_event,
                timeout=timeout_seconds + 15.0,
            )
        if observed_child_count == 0:
            raw_children = prompt_result.get("native_child_items")
            if isinstance(raw_children, list):
                for item in raw_children:
                    if isinstance(item, Mapping):
                        record_native_child(item)
    elif isinstance(client, OarSessionClient):
        prompt_result = client.prompt(
            prompt_payload,
            timeout=timeout_seconds + 15.0,
            launch_guard=launch_guard,
        )
    else:
        with launch_guard():
            pass
        prompt_result = client.prompt(
            prompt_payload,
            timeout=timeout_seconds + 15.0,
        )
    return prompt_result


def run_oar_operation_host(
    request: Mapping[str, Any],
    *,
    host: str,
    runtime_id: str,
    runtime_root: Path,
    registry_path: Path,
    project: Path,
    provider: str,
    model: str,
    reasoning_effort: str,
    max_tokens: int | None = None,
    dsh_home: Path | None = None,
    sandbox: str = "read-only",
    timeout_seconds: float = 120.0,
    runtime_bin: Path | None = None,
    source_route: Mapping[str, str] | None = None,
    goal_admission: FirstPartyHostGoalAdmission | None = None,
    confirmed_operation_id: str | None = None,
    operation_request_file: Path | None = None,
    operation_request_sha256: str | None = None,
    env: Mapping[str, str] | None = None,
    oar_client: OarSessionClient | None = None,
    scripted_turns: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute one admitted managed-operation Turn over OAR + ``serveMcpTools``."""
    assert_turn_host_request_version(request)
    if host not in {"dsh", "codex-cli"}:
        raise ValueError("unsupported owned operation host")
    if not all(isinstance(v, str) and v for v in (model, reasoning_effort)):
        raise ValueError("an explicit managed operation profile is required")
    if host == "dsh" and (
        max_tokens is None
        or not dsh_output_token_budget(max_tokens, operation=True)["valid"]
        or not 0 < timeout_seconds <= 600
    ):
        raise ValueError("DSH operation run requires bounded token and time budgets")

    authority = extract_turn_authority(request, include_session_lineage=True)
    lineage = _lineage(
        request,
        checked_lineage=(authority["_session_lineage"] if "work_contract" in request else None),
    )
    if not all(lineage.values()):
        raise ValueError("managed operation tools require a Todo-bound Turn")

    # OAR's DSH bridge forwards model and effort, but neither create nor
    # resume passes a maxTokens option to the provider. Refuse before opening
    # a session, including when resuming a binding written by an older build.
    if runtime_id == "dsh":
        raise BuiltInHostError(OAR_DSH_OUTPUT_LIMIT_UNSUPPORTED, failure_kind="contract_rejected")

    transport = OAR_DSH_OPERATION_TRANSPORT if host == "dsh" else OAR_CODEX_OPERATION_TRANSPORT
    request_source = operation_request_source(operation_request_file, operation_request_sha256)
    profile: dict[str, Any] = {
        "transport": transport,
        "runtime_id": runtime_id,
        "provider": provider,
        "model": model,
        "reasoning_effort": reasoning_effort,
        "workspace": str(project.resolve()),
        **({"max_tokens": max_tokens, "dsh_home": str(dsh_home.resolve())} if host == "dsh" and dsh_home else {"sandbox": sandbox}),
    }
    if env is not None and env.get("DEEPSEEK_BASE_URL"):
        profile["provider_endpoint_sha256"] = hashlib.sha256(
            env["DEEPSEEK_BASE_URL"].encode("utf-8")
        ).hexdigest()
    if request_source is not None:
        profile["operation_request"] = request_source.profile(source_route)
    admission = goal_admission or FirstPartyHostGoalAdmission.for_plan(
        registry_path=registry_path,
        goal_id=lineage["goal_id"],
        planned_goal_ref=request.get("goal_ref"),
        agent_id=lineage["agent_id"],
    )
    profile_digest = hashlib.sha256(
        json.dumps(profile, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

    selection = select_managed_operation_session(
        runtime_root, request=request, lineage=lineage, host=host,
        transport=transport, profile_digest=profile_digest, model=model,
        reasoning_effort=reasoning_effort, goal_admission=goal_admission,
    )
    binding = selection.binding
    operations.require_confirmed_operation_resume(
        runtime_root=runtime_root, registry_path=registry_path, request=request,
        lineage=lineage, binding=binding, host=host, profile_digest=profile_digest,
        model=model, reasoning_effort=reasoning_effort,
        confirmed_operation_id=confirmed_operation_id,
    )

    session_id = str(binding["session_id"]) if binding else f"oar-op-{uuid.uuid4().hex}"
    handler = operations.operation_tool_handler(
        runtime_root=runtime_root,
        registry_path=registry_path,
        lineage=lineage,
        session_id=session_id,
        profile_digest=profile_digest,
        model=model,
        reasoning_effort=reasoning_effort,
        source_route=source_route,
        goal_admission=goal_admission,
        host=host,
        frozen_request=(
            request_source.bind(request, lineage=lineage, session_id=session_id, profile_digest=profile_digest)
            if request_source is not None
            else None
        ),
    )

    client = oar_client or default_oar_client()
    with _LoopbackOperationCallbackServer(handler) as callback, ExitStack() as cleanup:
        open_params: dict[str, object] = {
            "runtimeId": runtime_id,
            "cwd": str(project.resolve()),
            "permissionMode": "read_only" if sandbox == "read-only" else "workspace_write",
            "model": model,
            "effort": reasoning_effort,
            **({"resume": session_id} if binding else {}),
            **({"executablePath": str(runtime_bin.resolve())} if runtime_bin else {}),
            **({"env": dict(env)} if env else {}),
        }
        open_params["attachControlPlaneMcp"] = True
        open_params["callbackTools"] = [
            {
                "name": operations.OPERATION_TOOL["name"],
                "description": operations.OPERATION_TOOL["description"],
                "inputSchema": operations.OPERATION_TOOL["inputSchema"],
                "callbackUrl": callback.url,
                "callbackToken": callback.callback_auth,
            }
        ]
        if scripted_turns is not None:
            open_params["scriptedTurns"] = scripted_turns

        with admission.launch_lifetime(operation=f"{host}_operation_process_launch"):
            opened = client.open_session(open_params)
        session_key = str(opened["session_key"])
        # The handle is live before binding and prompt preparation can fail.
        @cleanup.callback
        def close_opened_session() -> None:
            with suppress(Exception):
                client.close_session(session_key)

        native_session_id = opened.get("native_session_id")
        if not isinstance(native_session_id, str) or not native_session_id.strip() or (
            binding and native_session_id != session_id
        ):
            raise ValueError("OAR did not return the selected native operation session")
        if not binding:
            session_id = native_session_id
            handler = operations.operation_tool_handler(
                runtime_root=runtime_root,
                registry_path=registry_path,
                lineage=lineage,
                session_id=session_id,
                profile_digest=profile_digest,
                model=model,
                reasoning_effort=reasoning_effort,
                source_route=source_route,
                goal_admission=goal_admission,
                host=host,
                frozen_request=(
                    request_source.bind(request, lineage=lineage, session_id=session_id, profile_digest=profile_digest)
                    if request_source is not None
                    else None
                ),
            )
            callback._handler = handler

        route = operations.operation_executor_route(
            lineage, host=host, session_id=session_id, profile_digest=profile_digest,
        )
        host_turn_id = f"oar-{uuid.uuid4().hex[:12]}"
        callback.set_native_context(thread_id=session_id, host_turn_id=host_turn_id)
        selection.store(session_id)
        continuations = (
            operations.operation_continuations(
                runtime_root=runtime_root, registry_path=registry_path, lineage=lineage,
                route=route, goal_ref=request.get("goal_ref"),
            )
            if (runtime_root / "chat" / "actions" / "actions.json").is_file()
            else []
        )
        operations.record_operation_start(
            runtime_root=runtime_root, registry_path=registry_path,
            continuations=continuations, route=route, model=model,
            reasoning_effort=reasoning_effort, host_turn_id=host_turn_id,
            turn_key=request["turn_key"],
        )

        prompt = render_prompt(authority) + (
            "\nUse loopx_operation for context/pending/prepare/inspect/consume/report. "
            "Prepare creates only a canonical proposal and may run before human confirmation. "
            "Only first successful consume with execution_allowed=true permits the exact domain effect. "
            "Consumed or unknown submissions require original evidence reconciliation, never retry. "
            "Final prose is not an operation outcome. Do not invent missing terms.\n"
            "Canonical locators for this binding: "
            + json.dumps(continuations, sort_keys=True)
            + request_reference_instruction(request_source is not None)
        )
        child_observer = (
            native_child_observer(
                request,
                runtime_root=runtime_root,
                lineage=lineage,
                registry_path=goal_admission.registry_path if goal_admission is not None else None,
            )
            if host == "codex-cli"
            else None
        )
        prompt_result = _execute_watched_oar_operation_prompt(
            client=client,
            admission=admission,
            host=host,
            session_key=session_key,
            prompt=prompt,
            lineage=lineage,
            turn_key=str(request["turn_key"]),
            timeout_seconds=timeout_seconds,
            child_observer=child_observer,
            session_id=session_id,
            invocation_id=host_turn_id,
            goal_admission=goal_admission,
        )

    raw_outcome = prompt_result.get("outcome")
    outcome: dict[str, Any] = raw_outcome if isinstance(raw_outcome, dict) else {}
    if prompt_result.get("kind") in {"rejected", "handled", "interrupted"} or outcome.get("kind") != "completed":
        raw_failure = prompt_result.get("loopx_failure")
        loopx_failure: dict[str, Any] = raw_failure if isinstance(raw_failure, dict) else {}
        raise BuiltInHostError(
            f"{host}_operation_native_turn_failed",
            failure_kind=str(loopx_failure.get("failure_kind") or "unknown"),
            recovery_kind="resume_session",
        )
    return build_result(request, parse_model_json(str(prompt_result.get("text") or "")))


def _execute_watched_oar_operation_prompt(
    *,
    client: Any,
    admission: FirstPartyHostGoalAdmission,
    host: str,
    session_key: str,
    prompt: str,
    lineage: Mapping[str, str],
    turn_key: str,
    timeout_seconds: float,
    child_observer: Any = None,
    session_id: str = "",
    invocation_id: str = "",
    goal_admission: FirstPartyHostGoalAdmission | None = None,
) -> dict[str, Any]:
    prompt_payload: dict[str, object] = {
        "sessionKey": session_key,
        "input": prompt,
        "timeoutMs": oar_timeout_ms(timeout_seconds),
        "grant": {
            "goalId": lineage["goal_id"],
            "turnId": turn_key,
            "actorId": lineage["agent_id"],
            # Managed operations use the approval-bound callback.
            "allowWrite": False,
        },
    }
    admission_rejected: list[FirstPartyHostRuntimeRejected] = []
    stop_unconfirmed: list[BuiltInHostError] = []
    stop_watch = threading.Event()
    abort_lock = threading.Lock()
    aborted = False

    def abort_live_turn() -> None:
        nonlocal aborted
        with abort_lock:
            if aborted:
                return
            aborted = True
        try:
            client.abort(session_key)
        except OarHostError as abort_exc:
            stop_unconfirmed.append(
                BuiltInHostError(f"{host}_operation_host_stop_unconfirmed")
            )
            stop_unconfirmed[-1].__cause__ = abort_exc

    def watch_running_goal() -> None:
        interval = max(0.01, float(_RUNNING_GOAL_CHECK_SECONDS))
        while not stop_watch.wait(interval):
            try:
                admission.require_running(operation=f"{host}_operation_turn_continue")
            except FirstPartyHostRuntimeRejected as rejected_exc:
                admission_rejected.append(rejected_exc)
                abort_live_turn()
                return

    watcher = threading.Thread(
        target=watch_running_goal,
        name="loopx-oar-operation-admission-watch",
        daemon=True,
    )

    def turn_start_guard() -> Any:
        return admission.launch_lifetime(operation=f"{host}_operation_turn_start")

    try:
        watcher.start()
        prompt_result = _send_oar_operation_prompt(
            client,
            prompt_payload,
            timeout_seconds=timeout_seconds,
            child_observer=child_observer,
            session_id=session_id,
            invocation_id=invocation_id,
            goal_admission=goal_admission,
            launch_guard=turn_start_guard,
        )
    except FirstPartyHostRuntimeRejected:
        stop_watch.set()
        watcher.join(timeout=5.0)
        abort_live_turn()
        if stop_unconfirmed:
            raise stop_unconfirmed[0] from stop_unconfirmed[0].__cause__
        raise
    except OarHostError as exc:
        stop_watch.set()
        watcher.join(timeout=5.0)
        if stop_unconfirmed:
            raise stop_unconfirmed[0] from stop_unconfirmed[0].__cause__
        if admission_rejected:
            raise admission_rejected[0] from exc
        raise BuiltInHostError(
            f"{host}_operation_native_turn_failed",
            failure_kind=exc.failure_kind or "unknown",
            recovery_kind="resume_session",
        ) from exc
    finally:
        stop_watch.set()
        watcher.join(timeout=5.0)

    if stop_unconfirmed:
        raise stop_unconfirmed[0]
    if admission_rejected:
        raise admission_rejected[0]
    admission.require_running(operation=f"{host}_operation_turn_continue")
    return prompt_result
