"""Native Controller/Worker preview for one complete, admitted Codex Turn."""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import subprocess
import tempfile
import time
import uuid
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from ..effect_runtime import effect_runtime_result
from ..goals.first_party_host_admission import FirstPartyHostGoalAdmission
from .codex_cli import (
    _codex_command,
    _run_codex_exec,
    codex_cli_event_session_id,
    normalize_codex_result,
    prepare_codex_cli_input,
)
from .decision_capture import open_regular_capture
from .codex_sessions import codex_session_profile_digest
from .codex_resume_usage import CodexResumeUsageCapture, codex_usage_counts
from .executor import MATERIAL_HOST_RESULT_KINDS
from .host_failure import BuiltInHostError
from .host_process_transport import HostOutputLines


def _object_schema(fields: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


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
    delta = source.read_attempt(message, {**counts, "model": model})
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


def _role_options(workspace: Path, binary: str, timeout: float) -> list[str]:
    context = {
        "kind": "project_workspace",
        "project_ref": hashlib.sha256(os.fsencode(workspace)).hexdigest()[:24],
        "workspace_path": str(workspace), "audience": "local_owner",
        "grant": "workspace_write", "filesystem_scope": "workspace_only",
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
    inherited_sessions: Mapping[str, str] | None = None,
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

    prompt, result_schema = prepare_codex_cli_input(request, required_write_scope=write_scope)
    options = _role_options(workspace, binary, remaining())
    decision_schema = _object_schema({"instruction": {"type": ["string", "null"]},
        "result": {"anyOf": [result_schema, {"type": "null"}]}})
    sessions = dict(inherited_sessions or {})
    observed_sessions: dict[str, str] = {}
    role_tokens: dict[str, dict[str, int] | None] = {}
    role_token_floors: dict[str, dict[str, int]] = {}

    def check_running() -> None:
        remaining()
        admission.require_running(operation="codex_role_continue")

    def send(role: str, message: str, schema: dict[str, Any]) -> dict[str, Any]:
        current_profile = codex_session_profile_digest(project=workspace, codex_bin=binary,
            home=Path(os.environ.get("CODEX_HOME") or "~/.codex"), model=model,
            reasoning_effort=reasoning_effort, sandbox="workspace_only")
        if current_profile != profile_digest:
            raise BuiltInHostError("codex_role_profile_changed")
        previous = sessions.get(role)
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
                        or any(candidate == session for other, session in sessions.items() if other != role)):
                    native_error = "codex_role_session_identity_changed"
                    return
                if observed is None and role not in observed_sessions:
                    sessions[role] = candidate
                    observed_sessions[role] = candidate
                    record_observation({"sessions": dict(observed_sessions)})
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
            command = _codex_command(codex_bin=binary, project=workspace, schema_path=schema_path,
                output_path=output, sandbox=None, model=model, reasoning_effort=reasoning_effort,
                session_id=previous, mcp_server=None, mcp_turn_environment={}, config_arguments=options)
            status = _run_codex_exec(command, project=workspace, input_text=message,
                timeout_seconds=remaining(), on_stdout=events.feed, on_stderr=lambda _text: None,
                launch_guard=lambda: admission.launch_lifetime(operation="codex_role_launch"),
                check_running=check_running)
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
            return result

    message = prompt + (
        "\nYou are the Controller for this admitted Turn. Inspect the workspace and delegate its work "
        "to the isolated Worker through instruction. Give the Worker the task and relevant success criteria, "
        "with no private Core data, Turn credentials, or authority. Check the returned artifacts and direct "
        "corrections if needed. Return only the typed result to close the Turn, or a scoped instruction "
        "to continue. Set the unused field to null. Core independently validates and settles the result."
    )
    worker_input_digest = None
    while True:
        decision = send("controller", message, decision_schema)
        instruction, result = decision.get("instruction"), decision.get("result")
        if result is not None:
            if instruction is not None or not isinstance(result, dict):
                raise ValueError("Controller returned an ambiguous decision")
            if worker_input_digest is None and result.get("result_kind") in MATERIAL_HOST_RESULT_KINDS:
                raise ValueError("Controller material result requires a Worker return")
            record_observation({"token_usage": {role: tokens for role, tokens in role_tokens.items() if tokens is not None}})
            return normalize_codex_result(request, result)
        if not isinstance(instruction, str) or not instruction.strip() or len(instruction) > 16000:
            raise ValueError("Controller returned an invalid scoped instruction")
        worker_input = (instruction + "\nReturn a finding and workspace-relative artifact references."
                        + f"\nDelivery reference: {uuid.uuid4().hex}")
        returned = send("worker", worker_input, _WORKER_RESULT)
        worker_input_digest = hashlib.sha256(worker_input.encode()).hexdigest()
        report = _worker_report(returned, workspace)
        # The exact native user message identifies this delivery even when
        # successive Worker reports have identical content.
        message = f"Worker return:\nDelivery reference: {uuid.uuid4().hex}\n{report}"
        record_observation({
            "controller_input_sha256": hashlib.sha256(message.encode()).hexdigest(),
            "worker_input_sha256": worker_input_digest,
        })


def recover_codex_role_result(
    request: Mapping[str, Any], observation: Mapping[str, Any], *, workspace: Path, home: Path,
) -> dict[str, Any] | None:
    """Observe a completed Controller delivery without sending or resuming a session."""
    digest = observation.get("controller_input_sha256")
    if not isinstance(digest, str):
        return None
    controller = observation["sessions"]["controller"]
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
