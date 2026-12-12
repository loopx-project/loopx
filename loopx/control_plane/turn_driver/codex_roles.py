"""Native Controller/Worker preview for one complete, admitted Codex Turn."""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from contextvars import copy_context
from pathlib import Path
from typing import Any

from ...hosts.codex_exec import codex_exec_command
from ..effect_runtime import effect_runtime_result
from ..goals.first_party_host_admission import FirstPartyHostGoalAdmission
from .codex_cli import (
    codex_cli_event_session_id,
    normalize_codex_result,
    prepare_codex_controller_input,
)
from .decision_capture import open_regular_capture
from .codex_sessions import codex_session_profile_digest
from .codex_resume_usage import CodexResumeUsageCapture, codex_usage_counts
from .executor import MATERIAL_HOST_RESULT_KINDS, STOP_HOST_RESULT_KINDS, RoleReceiptRemediation
from .host_failure import BuiltInHostError
from .host_process_transport import HostOutputLines, HostProcessInterruptionUnconfirmed, run_host_process
from .journal_store import remember_controller_turn, turn_journal_path, turn_runtime_artifact_mutation


def _object_schema(fields: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


def _controller_decision_schema(result: dict[str, Any]) -> dict[str, Any]:
    return _object_schema({
        "instruction": {"type": ["string", "null"]},
        "result": {"anyOf": [result, {"type": "null"}]},
    })


_WORKER_RESULT = _object_schema({"finding": {"type": "string"},
    "artifacts": {"type": "array", "items": {"type": "string"}}})

_TOKEN_COUNTERS = (
    "input_tokens", "output_tokens", "cached_input_tokens",
    "cache_write_input_tokens", "reasoning_output_tokens",
)


def _observe_role_tokens(value: object, previous: dict[str, int] | None) -> dict[str, int] | None:
    """Keep a proven cumulative total, with missing or reset usage left unknown."""
    if previous is None or not isinstance(value, Mapping):
        return None
    counters = {field: value[field] for field in _TOKEN_COUNTERS if field in value}
    if any(type(count) is not int or not previous.get(field, 0) <= count <= 2**53 - 1
           for field, count in counters.items()):
        return None
    inputs, outputs = counters.get("input_tokens"), counters.get("output_tokens")
    if inputs is None or outputs is None or not (inputs or outputs) or counters.get("cached_input_tokens", 0) > inputs:
        return None
    return counters


def _continued_role_tokens(
    value: object, previous: dict[str, int] | None, source: CodexResumeUsageCapture | None,
    *, model: str | None, message: str,
) -> dict[str, int] | None:
    """Measure the source-bound native appends of this new C1 attempt."""
    counts = codex_usage_counts(value)
    if counts is None or previous is None or source is None or not model:
        return None
    delta = source.read_attempt(message, counts, model=model)
    if delta is None:
        return None
    tokens = {field: previous.get(field, 0) + delta[field] for field in ("input_tokens", "output_tokens")}
    if "cache_tokens" in delta and (not previous or "cached_input_tokens" in previous):
        tokens["cached_input_tokens"] = previous.get("cached_input_tokens", 0) + delta["cache_tokens"]
    return _observe_role_tokens(tokens, {})


def _toml(value: Any) -> str:
    if isinstance(value, dict):
        return "{" + ", ".join(f"{json.dumps(key)} = {_toml(item)}" for key, item in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(map(_toml, value)) + "]"
    return json.dumps(value)


def _role_options(workspace: Path, binary: str, timeout: float, *, read_only: bool = False) -> list[str]:
    context = {
        "kind": "project_workspace",
        "project_ref": hashlib.sha256(os.fsencode(workspace)).hexdigest()[:24],
        "workspace_path": str(workspace), "audience": "local_owner",
        "grant": "workspace_read" if read_only else "workspace_write", "filesystem_scope": "workspace_only",
    }
    policy = effect_runtime_result("collaboration.project.session_identity", {"context": context})
    config = policy["host_config"]
    filesystem = config["permissions"][policy["permissions_profile"]]["filesystem"][":workspace_roots"]
    filesystem.update({name: "deny" for name in (".codex", ".loopx", ".git")})
    config.update(approval_policy="never", features={
        "apps": False, "multi_agent": False, "multi_agent_v2": False, "hooks": False,
        "plugins": False, "remote_plugin": False, "plugin_sharing": False, "goals": False,
        "browser_use": False, "computer_use": False, "code_mode": False,
    })
    # An empty map does not erase native project or account MCP entries.
    # Inspect only the native inventory and mask its names before either role starts.
    inventory = subprocess.run([binary, "mcp", "list", "--json"], cwd=workspace,
        capture_output=True, timeout=min(15, timeout), check=True)
    servers = json.loads(inventory.stdout)
    if not isinstance(servers, list):
        raise ValueError("Codex role preview requires a native MCP inventory")
    masks = {}
    for server in servers:
        if server["enabled"] is False:
            continue
        name = server["name"]
        address = {"stdio": "command", "streamable_http": "url"}.get(server["transport"]["type"])
        if not isinstance(name, str) or not name or address is None:
            raise ValueError("Codex role preview cannot disable an unrecognized native MCP server")
        masks[name] = {"enabled": False, address: ""}
    if masks:
        config["mcp_servers"] = masks
    return ["--strict-config", "--ignore-rules", *(
        arg for key, value in config.items() for arg in ("-c", f"{key}={_toml(value)}")
    )]


def _worker_report(result: Mapping[str, Any], workspace: Path) -> str:
    finding, artifacts = result.get("finding"), result.get("artifacts")
    if not isinstance(finding, str) or not finding.strip() or not isinstance(artifacts, list):
        raise ValueError("Worker returned an invalid report")
    for artifact in artifacts:
        if not isinstance(artifact, str) or not artifact:
            raise ValueError("Worker returned an invalid artifact reference")
        path = Path(artifact)
        if path.is_absolute() or any(part in {"..", ".codex", ".loopx", ".git"} for part in path.parts):
            raise ValueError("Worker returned an out-of-scope artifact reference")
        physical = (workspace / path).resolve()
        if (not physical.is_relative_to(workspace)
                or any(part in {".codex", ".loopx", ".git"} for part in physical.relative_to(workspace).parts)):
            raise ValueError("Worker returned an out-of-scope artifact reference")
    return json.dumps({"finding": finding, "artifacts": artifacts}, ensure_ascii=False)


def run_codex_roles(
    request: Mapping[str, Any], *, workspace: Path, codex_bin: str,
    model: str | None, reasoning_effort: str | None, timeout_seconds: float, write_scope: str,
    profile_digest: str,
    admission: FirstPartyHostGoalAdmission, record_observation: Callable[[Mapping[str, Any]], None],
    receipt_remediation: RoleReceiptRemediation,
    inherited_sessions: Mapping[str, str] | None = None,
    operator_input_root: Path | None = None,
) -> dict[str, Any]:
    """Keep role IO native and leave task acceptance and settlement with Core."""
    if request.get("schema_version") != "loopx_turn_host_request_v1":
        raise ValueError("Codex role preview requires a complete C1 Host request")
    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError("Codex role preview requires one finite positive deadline")
    binary = shutil.which(codex_bin)
    if binary is None:
        raise ValueError("Codex CLI executable is unavailable")
    deadline = time.monotonic() + timeout_seconds

    def remaining() -> float:
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise BuiltInHostError("codex_role_deadline", failure_kind="executor_timeout")
        return seconds

    prompt, result_schema, assessment_instructions = prepare_codex_controller_input(
        request, required_write_scope=write_scope,
    )
    options = _role_options(workspace, binary, remaining())
    # The model-facing schema follows the existing Worker-return requirement.
    before_worker_schema = _controller_decision_schema({
        **result_schema,
        "properties": {
            **result_schema["properties"],
            "result_kind": {"type": "string", "enum": sorted(kind.value for kind in STOP_HOST_RESULT_KINDS)},
        },
    })
    assessment_schema = _controller_decision_schema(result_schema)
    sessions = dict(inherited_sessions or {})
    observed_sessions: dict[str, str] = {}
    native_calls: dict[str, dict[str, Any]] = {}
    role_tokens: dict[str, dict[str, int] | None] = {}
    role_token_floors: dict[str, dict[str, int]] = {}

    def check_running() -> None:
        remaining()
        admission.require_running(operation="codex_role_continue")

    input_journal = None
    if operator_input_root is not None:
        input_journal = turn_journal_path(operator_input_root, goal_id=admission.goal_id, turn_key=request["turn_key"])

    def respond_to_input(worker_sequence: int, check_reply: Callable[[], None]) -> bool:
        assert input_journal is not None
        check_reply()
        target = {"journal_path": str(input_journal), "turn_key": request["turn_key"],
            "worker_sequence": worker_sequence}
        with turn_runtime_artifact_mutation(input_journal):
            reserved = effect_runtime_result("turn_journal.controller_input.advance", target).get("input")
        if reserved is None:
            return False
        instruction = (
            "The project owner supplied the following input while your Worker was running. "
            "Respond substantively based on the evidence you have. The Worker continues its admitted "
            "work. Do not start any work or claim it completed. Retain the owner's input when "
            "assessing the Worker return and deciding the next permitted step. Return only answer.\n"
            + json.dumps(reserved["text"], ensure_ascii=False)
        )
        reply = send("controller", instruction, _object_schema({"answer": {"type": "string"}}),
                     foreground=True, running_check=check_reply)
        with turn_runtime_artifact_mutation(input_journal):
            effect_runtime_result("turn_journal.controller_input.advance", {
                **target, "operation_id": reserved["operation_id"], "answer": reply.get("answer"),
            })
        return True

    def send(
        role: str, message: str, schema: dict[str, Any], *, foreground: bool = False,
        read_only: bool = False, running_check: Callable[[], None] = check_running,
    ) -> dict[str, Any]:
        current_profile = codex_session_profile_digest(project=workspace, codex_bin=binary,
            home=Path(os.environ.get("CODEX_HOME") or "~/.codex"), model=model,
            reasoning_effort=reasoning_effort, sandbox="workspace_only")
        if current_profile != profile_digest:
            raise BuiltInHostError("codex_role_profile_changed")
        call = {
            "sequence": native_calls.get(role, {}).get("sequence", 0) + 1,
            "input_sha256": hashlib.sha256(message.encode()).hexdigest(),
            "returned": False,
        }
        if read_only:
            call["receipt_correction"] = True
        previous = sessions.get(role)
        if (foreground or read_only) and previous is None:
            raise BuiltInHostError("original_controller_session_unavailable")
        # A foreground reply must match its known Controller. The Worker can
        # discover its identity concurrently, so only the main path snapshots peers.
        peer_sessions = () if foreground else tuple(session for other, session in sessions.items() if other != role)
        source = CodexResumeUsageCapture.before_launch(workspace, previous) if inherited_sessions and previous and model else None
        observed = completed = None
        native_error = None
        usage, starts, usage_stream_valid = None, 0, True

        def observe(line: str) -> None:
            nonlocal observed, completed, native_error, usage, starts, usage_stream_valid
            if native_error is not None:
                return
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                if line.strip():
                    usage_stream_valid = False
                return
            if not isinstance(event, dict):
                usage_stream_valid = False
                return
            if candidate := codex_cli_event_session_id(event):
                if (observed not in (None, candidate) or previous not in (None, candidate)
                        or candidate in peer_sessions):
                    native_error = "codex_role_session_identity_changed"
                    return
                if not foreground and observed is None and role not in observed_sessions:
                    sessions[role] = candidate
                    observed_sessions[role] = candidate
                    record_observation({"sessions": dict(observed_sessions)})
                    if role == "controller" and input_journal is not None:
                        from .driver import turn_host_lineage

                        lineage = turn_host_lineage(request)
                        remember_controller_turn(
                            input_journal, candidate, goal_id=lineage["goal_id"], agent_id=lineage["agent_id"],
                            turn_key=request["turn_key"],
                        )
                observed = candidate
            kind = event.get("type")
            if kind == "turn.started":
                starts += 1
                usage_stream_valid = usage_stream_valid and observed is not None and not completed
            elif kind == "turn.completed":
                if observed is None or completed:
                    native_error = "codex_role_native_completion_ambiguous"
                    return
                completed = True
                usage = event.get("usage") if starts == 1 else None
            elif not isinstance(kind, str) or kind == "turn.failed":
                usage_stream_valid = False

        events = HostOutputLines(observe)
        with tempfile.TemporaryDirectory(prefix="loopx-codex-role-") as directory:
            schema_path, output = Path(directory) / "schema.json", Path(directory) / "result.json"
            schema_path.write_text(json.dumps(schema), encoding="utf-8")
            config_arguments = (
                _role_options(workspace, binary, remaining(), read_only=True) if foreground or read_only else options
            )
            command = codex_exec_command(
                codex_bin=binary, project=workspace, schema_path=schema_path, output_path=output,
                sandbox=None, model=model, reasoning_effort=reasoning_effort,
                session_id=previous, permission_profile=config_arguments,
            )
            if foreground:
                running_check()
            else:
                native_calls[role] = call
                record_observation({"native_calls": dict(native_calls)})
            try:
                status = run_host_process(
                    command, project=workspace, input_text=message, timeout_seconds=remaining(),
                    drain_timeout_seconds=2.0, on_stdout=events.feed, on_stderr=lambda _text: None,
                    launch_guard=lambda: admission.launch_lifetime(operation="codex_role_launch"),
                    check_running=running_check, interrupt_before_terminate=True,
                )
            except HostProcessInterruptionUnconfirmed as exc:
                raise BuiltInHostError("codex_cli_stop_unconfirmed") from exc
            running_check()
            events.finish()
            if native_error is not None:
                raise BuiltInHostError(native_error)
            if status["outcome"] == "timeout":
                raise BuiltInHostError("codex_role_deadline", failure_kind="executor_timeout")
            if (status["outcome"] != "exited" or status["returncode"] != 0 or not status["output_complete"]
                    or not events.complete or not completed):
                raise BuiltInHostError("codex_role_native_completion_unconfirmed")
            raw_usage = usage if usage_stream_valid and starts == 1 else None
            if inherited_sessions:
                role_tokens[role] = _continued_role_tokens(raw_usage, role_tokens.get(role, {}),
                    source, model=model, message=message)
            else:
                floor = role_token_floors.setdefault(role, {})
                tokens = _observe_role_tokens(raw_usage, floor if role_tokens.get(role, {}) is not None else None)
                role_tokens[role] = tokens
                if tokens is not None:
                    # An omitted optional counter does not erase its earlier lower bound.
                    floor.update(tokens)
            with os.fdopen(open_regular_capture(output), "rb") as stream:
                data = stream.read(131073)
            if len(data) > 131072:
                raise ValueError("Codex role result exceeds the Host budget")
            result = json.loads(data)
            if not isinstance(result, dict):
                raise ValueError("Codex role result must be a JSON object")
            if not foreground:
                native_calls[role] = {**call, "returned": True}
                record_observation({"native_calls": dict(native_calls)})
            return result

    def run_worker(message: str) -> dict[str, Any]:
        if input_journal is None:
            return send("worker", message, _WORKER_RESULT)
        cancelled = threading.Event()
        reply: Future[bool] | None = None

        def check_reply() -> None:
            check_running()
            if cancelled.is_set():
                raise BuiltInHostError("codex_role_worker_interrupted")

        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="loopx-c1-controller") as controller:
            def observe_worker() -> None:
                nonlocal reply
                check_running()
                if reply is not None:
                    if not reply.done():
                        return
                    reply.result()
                sequence = native_calls["worker"]["sequence"]
                reply = controller.submit(copy_context().run, respond_to_input, sequence, check_reply)

            try:
                returned = send("worker", message, _WORKER_RESULT, running_check=observe_worker)
            except BaseException:
                cancelled.set()
                interruption = reply.exception() if reply is not None else None
                # An unconfirmed reply interruption outranks the Worker error.
                if isinstance(interruption, BuiltInHostError) and interruption.reason == "codex_cli_stop_unconfirmed":
                    raise interruption
                raise
            if reply is not None:
                reply.result()
        # Ingress for this call is closed by the Worker return. Finish the
        # accepted follow-ups on the same Controller before its assessment.
        sequence = native_calls["worker"]["sequence"]
        while respond_to_input(sequence, check_running):
            pass
        return returned

    message = (
        "You are the Controller for this admitted Turn. Use the following complete Turn request as "
        "the authority for the role pair. Inspect the workspace as needed. Before a Worker return, "
        "return a scoped instruction through the instruction field so the Host can start the isolated Worker. "
        "Delegate the admitted delivery work even when an existing artifact only needs verification. "
        "Use a typed stop only when the contract requires stopping before dispatch. Include task and "
        "success criteria without private Core data, Turn credentials, or authority. After a Worker return, verify its "
        "artifacts and choose a further scoped instruction or the typed Turn result. Set the unused "
        "field to null. Core independently validates and settles the result.\n\n"
    ) + prompt
    while True:
        schema = assessment_schema if "worker" in native_calls else before_worker_schema
        decision = send("controller", message, schema)
        instruction, result = decision.get("instruction"), decision.get("result")
        if result is not None:
            if instruction is not None or not isinstance(result, dict):
                raise ValueError("Controller returned an ambiguous decision")
            if "worker" not in native_calls and result.get("result_kind") in MATERIAL_HOST_RESULT_KINDS:
                raise ValueError("Controller material result requires a Worker return")
            normalized = normalize_codex_result(request, result)
            if "worker" in native_calls and (remediation := receipt_remediation(normalized)):
                # A rejected receipt grants no new work. Resume only its original
                # Controller with the existing deadline and a read-only profile.
                correction = send(
                    "controller",
                    "Correct the original Turn receipt. Use the Worker result already delivered. "
                    "Keep the original evidence and correct its contract fields. "
                    "Do not change artifacts or request more work. When the admitted Goal path remains valid, "
                    "reuse the current checkpoint with vision_unchanged_reason and leave agent_vision_json empty. "
                    "Return only the corrected result.\n\n"
                    + remediation + f"\n\nDelivery reference: {uuid.uuid4().hex}",
                    _object_schema({"instruction": {"type": "null"}, "result": result_schema}),
                    read_only=True,
                )
                if (correction.keys() == {"instruction", "result"} and correction["instruction"] is None
                        and isinstance(correction["result"], dict)):
                    normalized = normalize_codex_result(request, correction["result"])
            record_observation({"token_usage": {role: tokens for role, tokens in role_tokens.items() if tokens is not None}})
            return normalized
        if not isinstance(instruction, str) or not instruction.strip() or len(instruction) > 16000:
            raise ValueError("Controller returned an invalid scoped instruction")
        worker_input = (instruction + "\nReturn a finding and workspace-relative artifact references."
                        + f"\nDelivery reference: {uuid.uuid4().hex}")
        returned = run_worker(worker_input)
        report = _worker_report(returned, workspace)
        # The exact native user message identifies this delivery even when
        # successive Worker reports have identical content.
        message = f"Worker return:\nDelivery reference: {uuid.uuid4().hex}\n"
        if schema is before_worker_schema:
            message += assessment_instructions + "\n\n"
        message += report


def recover_codex_role_result(
    request: Mapping[str, Any], observation: Mapping[str, Any], *, workspace: Path, home: Path,
) -> dict[str, Any] | None:
    """Observe a completed Controller delivery without sending or resuming a session."""
    from .codex_role_continuity import native_role_input_sha256

    calls = observation.get("native_calls")
    if isinstance(calls, Mapping):
        worker = calls.get("worker", {})
        controller_call = calls.get("controller", {})
        if not worker.get("returned"):
            return None
        expected_offset = 2 if controller_call.get("receipt_correction") is True else 1
        if controller_call.get("sequence") != worker["sequence"] + expected_offset:
            return None
    digest = native_role_input_sha256(observation, "controller")
    controller = observation["sessions"].get("controller")
    if digest is None or controller is None:
        return None
    from ...codex_app_thread_activity import indexed_active_codex_rollout
    from ...hosts.codex_rollout_file import read_completed_exec_turn_message

    path = indexed_active_codex_rollout(home, controller)
    if path is None:
        return None
    try:
        message = read_completed_exec_turn_message(path, session_id=controller, workspace=str(workspace),
            input_sha256=digest)
        if message is None:
            return None
        decision = json.loads(message)
        if (not isinstance(decision, dict) or set(decision) != {"instruction", "result"}
                or decision["instruction"] is not None or not isinstance(decision["result"], dict)):
            return None
        return normalize_codex_result(request, decision["result"])
    except (OSError, ValueError, BuiltInHostError):
        return None
