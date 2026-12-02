"""Unified OAR-backed managed-operation Turn host for DSH and Codex.

Replaces the legacy ``deepseek-harness-sdk`` 0.1.5rc1/0.2.1a3 AF_UNIX
``DshOperationConnection`` + JS overlay injection with OAR's authenticated
in-process ``serveMcpTools`` HTTP MCP bridge backed by a per-turn loopback
callback wired directly to ``managed_operation_host.operation_tool_handler``.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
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
    build_oar_dsh_session_params,
    build_result,
    extract_turn_authority,
    parse_model_json,
    render_prompt,
)
from ...hosts.oar_client import OarHostError, OarSessionClient, default_oar_client
from ..goals.first_party_host_admission import (
    FirstPartyHostGoalAdmission,
    FirstPartyHostRuntimeRejected,
)
from . import managed_operation_host as operations
from .codex_sessions import _lineage, select_managed_operation_session
from .host_candidate import assert_turn_host_request_version
from .host_failure import BuiltInHostError
from .operation_requests import operation_request_source, request_reference_instruction

OAR_DSH_OPERATION_TRANSPORT = "oar-dsh-operation-mcp-v0"
OAR_CODEX_OPERATION_TRANSPORT = "oar-codex-operation-mcp-v0"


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
        or type(max_tokens) is not int
        or not 1 <= max_tokens <= 32768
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
    route = operations.operation_executor_route(
        lineage, host=host, session_id=session_id, profile_digest=profile_digest,
    )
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
    with _LoopbackOperationCallbackServer(handler) as callback:
        if runtime_id == "dsh":
            assert dsh_home is not None
            dsh_home.mkdir(parents=True, exist_ok=True)
            open_params = build_oar_dsh_session_params(
                provider=provider,
                model=model,
                reasoning_effort=reasoning_effort,
                workspace=project.resolve(),
                dsh_home=dsh_home.resolve(),
                max_tokens=max_tokens,
                cordis=None,
                runtime_bin=str(runtime_bin.resolve()) if runtime_bin else None,
                env=env,
                resume_session_id=session_id if binding else None,
            )
        else:
            open_params = {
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

        opened = client.open_session(open_params)
        session_key = str(opened["session_key"])
        native_session_id = str(opened.get("native_session_id") or session_id)
        if not binding:
            session_id = native_session_id
            route = operations.operation_executor_route(
                lineage, host=host, session_id=session_id, profile_digest=profile_digest,
            )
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
        observed_child_count = 0

        def _record_native_child(item: Mapping[str, Any]) -> None:
            if child_observer is None:
                return

            def _commit() -> None:
                child_observer.observe(item, session_id=session_id, invocation_id=host_turn_id)

            if goal_admission is None:
                _commit()
            else:
                goal_admission.accept_result(_commit)

        def _on_oar_event(event: Mapping[str, Any]) -> None:
            nonlocal observed_child_count
            if event.get("kind") == "native_child_item" and isinstance(event.get("item"), Mapping):
                observed_child_count += 1
                _record_native_child(event["item"])

        try:
            prompt_payload: dict[str, object] = {
                "sessionKey": session_key,
                "input": prompt,
                "timeoutMs": int(max(1.0, timeout_seconds) * 1000),
                "grant": {
                    "goalId": lineage["goal_id"],
                    "turnId": str(request["turn_key"]),
                    "actorId": lineage["agent_id"],
                    "allowWrite": sandbox != "read-only",
                },
            }
            if child_observer is not None:
                prompt_result = client.prompt_stream(
                    prompt_payload,
                    on_event=_on_oar_event,
                    timeout=timeout_seconds + 15.0,
                )
                if observed_child_count == 0:
                    raw_children = prompt_result.get("native_child_items")
                    if isinstance(raw_children, list):
                        for item in raw_children:
                            if isinstance(item, Mapping):
                                _record_native_child(item)
            else:
                prompt_result = client.prompt(
                    prompt_payload,
                    timeout=timeout_seconds + 15.0,
                )
        except FirstPartyHostRuntimeRejected:
            try:
                client.abort(session_key)
            except Exception:
                pass
            raise
        except OarHostError as exc:
            raise BuiltInHostError(
                f"{host}_operation_native_turn_failed",
                failure_kind=exc.failure_kind or "unknown",
                recovery_kind="resume_session",
            ) from exc
        finally:
            try:
                client.close_session(session_key)
            except Exception:
                pass

    raw_outcome = prompt_result.get("outcome")
    outcome: dict[str, Any] = raw_outcome if isinstance(raw_outcome, dict) else {}
    if outcome.get("kind") == "failed":
        raw_failure = prompt_result.get("loopx_failure")
        loopx_failure: dict[str, Any] = raw_failure if isinstance(raw_failure, dict) else {}
        raise BuiltInHostError(
            f"{host}_operation_native_turn_failed",
            failure_kind=str(loopx_failure.get("failure_kind") or "unknown"),
            recovery_kind="resume_session",
        )
    return build_result(request, parse_model_json(str(prompt_result.get("text") or "")))
