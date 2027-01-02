"""Native Codex CLI host for one governed LoopX Turn."""

from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import os
import re
import shutil
import threading
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ...extensions.codex_native_child import native_child_observer
from ...hosts.codex_capabilities import (
    CODEX_CLI_HOST_CAPABILITIES as CODEX_CLI_HOST_CAPABILITIES,
)
from ...hosts.oar_deadline import OarTurnDeadline
from ...hosts.oar_client import (
    OAR_LEGACY_ENGINE_REMOVED_CODE,
    OarHostError,
    OarSessionClient,
    _client_environment,
    default_oar_client,
    ensure_oar_execution_engine,
    run_guarded_oar_turn,
)
from ..capability_hooks import capability_result_fields
from ..goals.first_party_host_admission import FirstPartyHostGoalAdmission
from .codex_input_trace import capture_codex_input_source
from .codex_resume_usage import codex_usage_counts, observe_codex_attempt
from .codex_sessions import (
    CODEX_CLI_SESSION_SCHEMA_VERSION as CODEX_CLI_SESSION_SCHEMA_VERSION,
    _discard_codex_cli_session,
    _lineage,
    _read_codex_cli_session_document,
    _select_codex_cli_session_snapshot,
    _store_codex_cli_session,
    _valid_session_id,
    approved_codex_workspace_write_resume,
    codex_cli_session_binding as codex_cli_session_binding,
    codex_native_start_added_project_trust,
    codex_session_profile_digest,
    load_codex_cli_session as load_codex_cli_session,
    read_codex_user_config,
    require_codex_session_profile,
)
from .driver import SUPPORTED_ITERATION_CONTEXT_POLICIES
from .execution_profile import CODEX_CLI_SANDBOXES, DEFAULT_CODEX_TURN_SANDBOX, require_supported_reasoning_effort
from .executor import (
    HOST_AGENT_VISION_JSON_MAX_CHARS,
    HOST_PROGRESS_OBSERVATION_JSON_MAX_CHARS,
    HOST_REPLAN_SUCCESSOR_JSON_MAX_CHARS,
    HOST_RESULT_EVIDENCE_LIMITS,
    HOST_RESULT_TEXT_LIMITS,
    MATERIAL_HOST_RESULT_KINDS,
    REQUIRED_HOST_RESULT_EVIDENCE_FIELDS,
)
from ..quota.execution_prompt_rules import (
    ADMITTED_TASK_SCOPE_RULE,
    HOST_RESULT_VISION_DELTA_GUIDANCE,
    TURN_EXECUTION_BOUNDARY_RULE,
    WORKFLOW_SKILLS_ROUTING_RULE as WORKFLOW_SKILLS_ROUTING_RULE,
    build_codex_material_result_instructions,
    detail_read_boundary_instruction,
    goal_acceptance_prompt_instruction,
    ordinary_work_segment_instruction,
    outer_executor_effect_boundary_rule,
    replan_prompt_instruction,
)
from .host_binding import HostResultWithSessionCandidate
from .host_candidate import (
    assert_turn_host_request_version,
    execution_profile_present,
)
from .host_failure import (
    HOST_FAILURE_KINDS,
    BuiltInHostError,
    bind_recovery_native_session,
    failure_quota_reset_seconds,
)
from .host_process_transport import HostRequestFinalizer
from .session_recovery import HostResultWithStoredSession
from .subagent_execution_topology import (
    child_execution_receipts_json_schema,
)
from .native_context_profile import NATIVE_CONTEXT_STDIO_CONFIG_KEY, private_capture_supported
from .transaction import (
    LOOPX_TURN_RESULT_SCHEMA_VERSION,
    STOP_RESULT_KINDS as STOP_HOST_RESULT_KINDS,
    TRANSACTION_PHASES,
)


CODEX_STDIO_MCP_SERVER_SCHEMA_VERSION = "codex_stdio_mcp_server_v0"
LOOPX_DELEGATION_CODEX_MCP_SERVER_NAME = "loopx_delegation"
CODEX_CLI_RESULT_KINDS = (
    "validated_progress",
    "validated_completion",
    "repair_required",
    "replan_required",
    "user_action_required",
    "wait",
    "iteration_failed",
)
_MCP_SERVER_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
_MCP_COMMAND_MAX_ITEMS = 64
_MCP_COMMAND_MAX_BYTES = 16_000


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def codex_cli_event_session_id(event: Mapping[str, Any]) -> str | None:
    if event.get("type") not in {"thread.started", "thread_started"}:
        return None
    for candidate in (
        event.get("thread_id"),
        event.get("threadId"),
        event.get("session_id"),
        _mapping(event.get("thread")).get("id"),
    ):
        session_id = _valid_session_id(candidate)
        if session_id:
            return session_id
    return None


def codex_cli_session_id_from_jsonl(value: str) -> str | None:
    """Return the first opaque Codex thread id from a Codex JSONL stream."""
    for line in value.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, Mapping):
            if session_id := codex_cli_event_session_id(event):
                return session_id
    return None


def normalize_codex_stdio_mcp_server(
    value: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Validate one invocation-scoped stdio MCP server without persisting it.

    The command is trusted host configuration. It is never included in the
    model prompt or the durable Codex session binding; Codex receives it as
    per-invocation config for both a fresh session and its resume.
    """

    if value is None:
        return None
    server = dict(value)
    if server.get("schema_version") != CODEX_STDIO_MCP_SERVER_SCHEMA_VERSION:
        raise ValueError("unsupported Codex stdio MCP server configuration")
    if set(server) != {"schema_version", "name", "command"}:
        raise ValueError("Codex stdio MCP server has unsupported fields")
    name = server.get("name")
    if not isinstance(name, str) or _MCP_SERVER_NAME.fullmatch(name) is None:
        raise ValueError("Codex stdio MCP server name is invalid")
    command = server.get("command")
    if (
        not isinstance(command, list)
        or not 1 <= len(command) <= _MCP_COMMAND_MAX_ITEMS
        or any(
            not isinstance(item, str) or not item or len(item) > 4096
            for item in command
        )
        or len(json.dumps(command, ensure_ascii=False).encode("utf-8"))
        > _MCP_COMMAND_MAX_BYTES
    ):
        raise ValueError("Codex stdio MCP server command is invalid")
    return {
        "schema_version": CODEX_STDIO_MCP_SERVER_SCHEMA_VERSION,
        "name": name,
        "command": list(command),
    }


def collaboration_mcp_turn_environment(
    server: Mapping[str, Any] | None,
    *,
    turn_key: str,
    lineage: Mapping[str, str],
    project: Path,
) -> dict[str, str]:
    """Bind the built-in collaboration server to this invocation only."""
    if not server or server["name"] != LOOPX_DELEGATION_CODEX_MCP_SERVER_NAME:
        return {}
    return {
        "LOOPX_TURN_KEY": turn_key,
        "LOOPX_TURN_GOAL_ID": lineage["goal_id"],
        "LOOPX_TURN_AGENT_ID": lineage["agent_id"],
        "LOOPX_TURN_WORKSPACE": str(project.resolve()),
    }


def _has_subagent_topology(request: Mapping[str, Any] | None) -> bool:
    return bool(
        isinstance(request, Mapping)
        and isinstance(request.get("subagent_execution_topology"), Mapping)
    )


def codex_cli_result_schema(
    request: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return _result_schema(request)


def _result_schema(
    request: Mapping[str, Any] | None, *, checked: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    text_limits = dict(HOST_RESULT_TEXT_LIMITS)
    properties: dict[str, Any] = {
        "schema_version": {
            "type": "string",
            "enum": [LOOPX_TURN_RESULT_SCHEMA_VERSION],
        },
        "turn_key": {"type": "string"},
        "result_kind": {"type": "string", "enum": list(CODEX_CLI_RESULT_KINDS)},
        "completed_phases": {
            "type": "array",
            "items": {"type": "string", "enum": list(TRANSACTION_PHASES[:2])},
            "minItems": 2,
            "maxItems": 2,
        },
        "classification": {
            "type": "string",
            "maxLength": text_limits["classification"],
        },
        "recommended_action": {
            "type": "string",
            "maxLength": text_limits["recommended_action"],
        },
        "next_action": {
            "type": "string",
            "maxLength": text_limits["next_action"],
        },
        "delivery_batch_scale": {
            "type": "string",
            "enum": [
                "",
                "test_only",
                "single_surface",
                "multi_surface",
                "implementation",
            ],
        },
        "delivery_outcome": {
            "type": "string",
            "enum": [
                "",
                "surface_only",
                "outcome_gap",
                "outcome_progress",
                "primary_goal_outcome",
            ],
        },
        "vision_unchanged_reason": {
            "type": "string",
            "maxLength": text_limits["vision_unchanged_reason"],
        },
        "path_delta_mode": {
            "type": "string",
            "enum": ["", "unchanged", "material_replan"],
        },
        "agent_vision_json": {
            "type": "string",
            "maxLength": HOST_AGENT_VISION_JSON_MAX_CHARS,
        },
        "progress_observation_json": {
            "type": "string",
            "maxLength": HOST_PROGRESS_OBSERVATION_JSON_MAX_CHARS,
        },
        "replan_successor_json": {
            "type": "string",
            "maxLength": HOST_REPLAN_SUCCESSOR_JSON_MAX_CHARS,
        },
        "summary": {"type": "string", "maxLength": text_limits["summary"]},
        "resume_when": {"type": "string", "maxLength": 240},
    }
    for evidence_field, (max_items, max_item_chars, _max_total_chars) in (
        HOST_RESULT_EVIDENCE_LIMITS.items()
    ):
        field_schema: dict[str, Any] = {
            "type": ["array", "null"],
            "items": {"type": "string", "maxLength": max_item_chars},
            "maxItems": max_items,
        }
        if evidence_field in REQUIRED_HOST_RESULT_EVIDENCE_FIELDS:
            field_schema["minItems"] = 1
        properties[evidence_field] = field_schema
    properties.update(capability_result_fields(request))
    if _has_subagent_topology(request):
        child_receipts = child_execution_receipts_json_schema()
        child_receipt_properties = child_receipts["items"]["properties"]
        child_receipt_properties["runtime_id"] = {
            "type": "string",
            "enum": ["codex-cli"],
        }
        properties["child_execution_receipts"] = child_receipts
    if checked is None:
        execution_profile_present(request or {})
    # Codex strict output requires every property and forbids conditional schemas.
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def normalize_codex_result(
    request: Mapping[str, Any], result: Mapping[str, Any], *,
    native_session_id: str | None = None,
) -> dict[str, Any]:
    """Translate strict-output null placeholders at both Codex boundaries."""
    normalized = dict(result)
    kind = normalized.get("result_kind")
    if not isinstance(kind, str):
        return normalized
    if normalized.get("resume_when") == "":
        normalized.pop("resume_when", None)
    if kind in STOP_HOST_RESULT_KINDS:
        for field in HOST_RESULT_EVIDENCE_LIMITS:
            if normalized.get(field) is None:
                normalized.pop(field, None)
    elif kind in MATERIAL_HOST_RESULT_KINDS:
        if execution_profile_present(request) and any(
            normalized.get(field) is None for field in REQUIRED_HOST_RESULT_EVIDENCE_FIELDS
        ):
            raise BuiltInHostError(
                "codex_material_result_missing_evidence", native_session_id=native_session_id,
            )
    # Preserve non-null evidence, including malformed/empty arrays, for the
    # existing executor validator. Legacy material results may omit evidence.
    return normalized


def _prompt(request: Mapping[str, Any]) -> str:
    return _render_prompt(request, checked=_checked_prompt_context(request))


def _checked_prompt_context(
    request: Mapping[str, Any], *, include_session_lineage: bool = False,
    required_write_scope: str | None = None,
) -> dict[str, Any] | None:
    from ..quota.turn_envelope import assert_turn_envelope_consumer_version

    envelope = _mapping(request.get("turn_envelope"))
    from ..quota.turn_envelope import complete_turn_host_source

    # The complete owner checks the adapter version, source and lineage in one
    # call. Keep the standalone version gate only for historical requests.
    try:
        checked = complete_turn_host_source(request, operation="host_dispatch_context",
                                        include_session_lineage=include_session_lineage,
                                        include_model_context=True, required_write_scope=required_write_scope)
    except RuntimeError:
        # Preserve the historical diagnostic precedence for doubly malformed
        # input without imposing a second bridge call on valid requests.
        if "turn_envelope" in request:
            assert_turn_envelope_consumer_version(envelope)
        raise
    return checked


def prepare_codex_cli_input(
    request: Mapping[str, Any], *, required_write_scope: str | None = None, local_kernel: bool = True,
) -> tuple[str, dict[str, Any]]:
    """Prepare one launch's prompt and schema from one complete-source check.

    This value never crosses an attempt/result boundary or enters a cache.
    Standalone consumers still validate independently; historical requests keep
    their existing prompt/schema readers. Launch and result authority stay with
    the original Host and outer executor.
    """
    checked = _checked_prompt_context(request, required_write_scope=required_write_scope)
    return _render_prompt(request, checked=checked, local_kernel=local_kernel), _result_schema(request, checked=checked)


def prepare_codex_controller_input(
    request: Mapping[str, Any], *, required_write_scope: str | None = None,
) -> tuple[str, dict[str, Any], str]:
    """Prepare the first dispatch and the later material assessment from one source."""
    checked = _checked_prompt_context(request, required_write_scope=required_write_scope)
    return (
        _render_prompt(request, checked=checked, controller_dispatch=True),
        _result_schema(request, checked=checked),
        "\n".join((
            *build_codex_material_result_instructions(checked),
            "Reuse the current checkpoint when the observed work leaves it valid.",
            HOST_RESULT_VISION_DELTA_GUIDANCE,
        )),
    )


def _prepare_codex_cli_schema(
    request: Mapping[str, Any], *, required_write_scope: str | None = None,
) -> dict[str, Any]:
    """Validate the turn source and build only the output schema."""
    checked = _checked_prompt_context(request, required_write_scope=required_write_scope)
    return _result_schema(request, checked=checked)


def _prepare_codex_cli_prompt(
    request: Mapping[str, Any], *, required_write_scope: str | None = None,
) -> str:
    """Validate the finalized turn source and render only the prompt."""
    checked = _checked_prompt_context(request, required_write_scope=required_write_scope)
    return _render_prompt(request, checked=checked)


def _render_prompt(
    request: Mapping[str, Any], *, checked: Mapping[str, Any] | None, controller_dispatch: bool = False,
    local_kernel: bool = True,
) -> str:
    from ..quota.turn_envelope import assert_turn_envelope_consumer_version
    from ..quota.turn_envelope import projected_host_model_input

    envelope = _mapping(request.get("turn_envelope"))
    complete_input = projected_host_model_input(request, checked) if checked is not None else None
    complete = complete_input is not None
    if not complete:
        assert_turn_envelope_consumer_version(envelope)
    model_request: Mapping[str, Any] = complete_input if complete_input is not None else request
    detail = _mapping((complete_input if complete_input is not None else envelope).get("detail_ref"))
    staged = (checked is None or checked["replan_admitted"]) and _mapping(
        detail.get("replan_action_packet")
    ).get("review")
    if staged and not complete:
        from .host_candidate import extract_turn_authority

        authority = extract_turn_authority(request)
        # The journal/executor retains the full signed envelope. The model gets
        # its verified authority and immutable readers, not a second executor.
        model_request = {key: value for key, value in request.items() if key != "turn_envelope"}
        model_request["turn_authority"] = authority
    if isinstance(model_request.get("epoch_prefetch"), Mapping):
        from .epoch_prefetch import strip_internal_epoch_prefetch_audit_fields

        stripped = strip_internal_epoch_prefetch_audit_fields(model_request["epoch_prefetch"])
        compact_prefetch = {
            key: value
            for key, value in stripped.items()
            if key not in {
                "hydrated_text",
                "header_fields",
                "preserved_failure_facts",
                "preserved_open_obligations",
                "error_observation",
            }
        }
        model_request = {**dict(model_request), "epoch_prefetch": compact_prefetch}
    if isinstance(model_request.get("semantic_unit_fold"), Mapping):
        from .todo_unit_settlement import compact_semantic_unit_fold_wire_fields

        model_request = {
            **dict(model_request),
            "semantic_unit_fold": compact_semantic_unit_fold_wire_fields(
                model_request["semantic_unit_fold"]
            ),
        }
    request_json = json.dumps(
        model_request, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    instructions = [
        ("Dispatch eligible work for this bounded LoopX Turn in the current workspace."
         if controller_dispatch else "Execute exactly one bounded LoopX Turn in the current workspace."),
        ("Use task_context.interaction_contract.agent_channel. The adapter keeps the original source and Core effects. " if complete else ("Use turn_authority as the verified authority for this Turn. " if staged else "Use the TurnEnvelope as the source of truth. "))
        + "Before primary_action read work_context and pending required_reads once. Work only as authorized. Todo summaries are partial; Todo completion does not prove Goal completion.",
        ADMITTED_TASK_SCOPE_RULE, outer_executor_effect_boundary_rule("the adapter"),
        WORKFLOW_SKILLS_ROUTING_RULE,
    ]
    if complete and local_kernel and not controller_dispatch:
        from ...command_invocation import managed_todo_read

        queue = managed_todo_read(_mapping(model_request.get("task_context")), request.get("goal_ref"))
        if queue:
            instructions.append("Optional open Todo read. Reuse this CLI and scope for authorized work.\n" + queue)
    if not controller_dispatch:
        instructions.extend(build_codex_material_result_instructions(checked))
    instructions.extend([
        "user_action_required/wait/iteration_failed: explain the stop in summary; omit material values. iteration_failed ends this iteration only; no retry/successor request.",
        'completed_phases must be exactly ["host_execute","typed_result"], and turn_key must match the request.',
    ])
    if complete:
        from ..todos.write_hint import worker_owner_blocker_instruction

        owner_blocker = worker_owner_blocker_instruction(
            checked is not None and checked.get("owner_blocker_guidance") is True
        )
        if owner_blocker:
            instructions.insert(2, owner_blocker)
        work_segment = ordinary_work_segment_instruction(
            checked is not None and checked.get("ordinary_work_segment_guidance") is True
        )
        if work_segment and not controller_dispatch:
            instructions.insert(2, work_segment)
        instructions.insert(2, detail_read_boundary_instruction(detail, inline_provenance_note=True))
        instructions.insert(2, TURN_EXECUTION_BOUNDARY_RULE)
        acceptance = goal_acceptance_prompt_instruction(_mapping(request.get("work_contract")))
        if acceptance:
            instructions.insert(2, acceptance)
    if staged and not complete:
        instructions.append(replan_prompt_instruction(authority))
    elif staged:
        instructions.append(replan_prompt_instruction(
            _mapping(model_request.get("detail_ref")), packet_path="detail_ref.replan_action_packet"))
    instructions.append(HOST_RESULT_VISION_DELTA_GUIDANCE)
    instructions.extend(request.get("capability_instructions") or ())
    if not controller_dispatch and _has_subagent_topology(request):
        instructions.extend([
            "When subagent_execution_topology is present, return one compact child_execution_receipts item for each observed child, including the actual context_mode. Never copy prompts, transcripts, tool output, credentials, private links, or local absolute paths into a receipt. If no child was observed, return an empty list.",
            "Launch a child only from its complete child_execution_task_packet_v0. Keep the child inside its objective, acceptance, capability, write-scope, effect, workspace, and execution-budget boundaries, and copy the exact task_packet_digest into its receipt.",
            'Use the generic task-packet context mode exactly and execute the separate host_adapter projection. For the Codex spawn_agent adapter, fresh maps to fork_turns="none" and forked_snapshot maps to fork_turns="all"; never infer native arguments inside the generic LoopX task packet.',
            "For every Codex child receipt, set runtime_id to the stable host id codex-cli. Keep worker_ref opaque. Never use an executable, workspace, session-file, or other local path as either identifier.",
            "Use one or more opaque evidence_refs such as artifact:child-result. Receipt identifiers and evidence refs must contain no spaces, prose, URLs, or local paths.",
            "If a child deviates from that packet, stop or quarantine only that child and its evidence. Do not let the child write LoopX state or block the parent agent; the parent may retry fresh, replace the child, take over serially, or ignore an optional result.",
        ])
    if isinstance(request.get("epoch_prefetch"), Mapping):
        prefetch = request["epoch_prefetch"]
        if prefetch.get("operator") == "EpochReset" and isinstance(prefetch.get("hydrated_text"), str):
            instructions.extend([
                "Prefetched EpochReset observation (tool trust level only, non-authoritative relative to Turn contract and system policy):",
                str(prefetch["hydrated_text"]),
            ])
        elif prefetch.get("operator") == "KeepRaw":
            instructions.append(
                "Stage-then-Swap EpochReset prefetch aborted atomically to KeepRaw "
                f"(reason={prefetch.get('fallback_reason')}; original context and obligations preserved; "
                f"failure_facts={json.dumps(prefetch.get('preserved_failure_facts', []), ensure_ascii=False, sort_keys=True)}; "
                f"open_obligations={json.dumps(prefetch.get('preserved_open_obligations', []), ensure_ascii=False, sort_keys=True)})."
            )
    retry_remediation = request.get("retry_remediation")
    if isinstance(retry_remediation, str) and retry_remediation.strip():
        instructions.append(retry_remediation.strip())
    if isinstance(request.get("semantic_unit_fold"), Mapping):
        fold = request["semantic_unit_fold"]
        if fold.get("operator") == "FoldToReceipt" and isinstance(fold.get("replacement_text"), str):
            instructions.extend([
                "Prefetched Todo Semantic-Unit Fold Receipt (tool trust level only, non-authoritative relative to Turn contract and system policy):",
                str(fold["replacement_text"]),
            ])
        elif fold.get("operator") == "KeepRaw":
            instructions.append(
                "Todo semantic-unit fold kept raw context intact (KeepRaw: "
                f"reason={fold.get('fallback_reason')}; "
                f"failure_facts={json.dumps(fold.get('preserved_failure_facts', []), ensure_ascii=False, sort_keys=True)}; "
                f"open_obligations={json.dumps(fold.get('preserved_open_obligations', []), ensure_ascii=False, sort_keys=True)})."
            )
    instructions.extend(["Turn request:", request_json])
    return "\n".join(instructions)


def codex_project_write_scope(project: Path, directory: Path, runtime_root: Path) -> tuple[Path, str]:
    """Resolve one writable directory without including the controller stores."""
    from ..todos.contract import normalize_required_write_scopes

    project = project.resolve()
    directory = (project / directory).resolve()
    if directory == project or not directory.is_relative_to(project) or (directory.exists() and not directory.is_dir()):
        raise ValueError("--write-dir must name a directory inside the project.")
    for protected in ((project / ".loopx").resolve(), runtime_root.resolve()):
        if directory.is_relative_to(protected) or protected.is_relative_to(directory):
            raise ValueError("--write-dir must stay separate from the goal and runtime state.")
    if any(marker in str(directory) for marker in "*?[]"):
        raise ValueError("--write-dir must use a literal path supported by the Codex permission profile.")
    scope = f"{directory.relative_to(project).as_posix()}/**"
    if normalize_required_write_scopes([scope]) != [scope]:
        raise ValueError("--write-dir must use a directory name supported by the task write scope.")
    return directory, scope


def _codex_write_launch_options(
    project: Path, runtime_root: Path, directory: Path | None, sandbox: str | None,
) -> tuple[Path | None, str | None, dict[str, str]]:
    if directory is None:
        return None, sandbox, {}
    directory, scope = codex_project_write_scope(project, directory, runtime_root)
    return directory, f"directory:{directory}", {"required_write_scope": scope}


_OAR_CODEX_BINARY_CACHE: dict[tuple[str, int, int, int, bytes], bool] = {}
_OAR_CODEX_BINARY_CACHE_MAX = 256
_OAR_CODEX_BINARY_CACHE_LOCK = threading.Lock()


def _codex_binary_cache_key(
    resolved: str,
    environment: dict[str, str],
) -> tuple[str, int, int, int, bytes]:
    stat_result = Path(resolved).stat()
    # Keep only a digest of the exact environment sent to the probe in the cache.
    env_bytes = json.dumps(environment, sort_keys=True, separators=(",", ":")).encode()
    env_key = hashlib.sha256(env_bytes).digest()
    return (resolved, stat_result.st_mtime_ns, stat_result.st_size, stat_result.st_ino, env_key)


def _require_codex_oar_binary(
    resolved: str,
    *,
    client_environment: Mapping[str, str] | None = None,
    deadline: OarTurnDeadline | None = None,
    oar_client: OarSessionClient | None = None,
) -> None:
    """Require a supported binary while preserving probe failures for the Turn journal."""
    if deadline is not None:
        deadline.remaining()
    environment = _client_environment(client_environment)
    try:
        cache_key = _codex_binary_cache_key(resolved, environment)
    except OSError as exc:
        raise OarHostError(
            "oar_runtime_unavailable", "Codex executable is unavailable", failure_kind="contract_rejected",
        ) from exc
    with _OAR_CODEX_BINARY_CACHE_LOCK:
        if _OAR_CODEX_BINARY_CACHE.get(cache_key) is True:
            return
    client = oar_client or default_oar_client()
    probe = client.probe_runtime(
        "codex", executable_path=resolved, client_environment=environment,
        timeout=deadline.remaining() if deadline is not None else None,
    )
    if deadline is not None:
        deadline.remaining()
    if not isinstance(probe, Mapping):
        raise OarHostError("oar_probe_failed", "Invalid Codex probe result", failure_kind="transport_lost")
    if probe.get("available") is False:
        if probe.get("unavailable_reason") == "version_unsupported":
            raise OarHostError("oar_upgrade_required", "Unsupported Codex version", failure_kind="contract_rejected")
        raise OarHostError("oar_runtime_unavailable", "Codex installation is unavailable", failure_kind="contract_rejected")
    if probe.get("available") is not True:
        raise OarHostError("oar_probe_failed", "Invalid Codex probe result", failure_kind="transport_lost")
    with _OAR_CODEX_BINARY_CACHE_LOCK:
        if len(_OAR_CODEX_BINARY_CACHE) >= _OAR_CODEX_BINARY_CACHE_MAX:
            _OAR_CODEX_BINARY_CACHE.clear()
        _OAR_CODEX_BINARY_CACHE[cache_key] = True


def _codex_binary_supports_oar(resolved: str, *, client_environment: Mapping[str, str] | None = None) -> bool:
    """Optional Chat can use direct app-server on a failed probe and try OAR on its next open."""
    try:
        _require_codex_oar_binary(resolved, client_environment=client_environment)
    except OarHostError as exc:
        if exc.code == OAR_LEGACY_ENGINE_REMOVED_CODE or exc.failure_kind == "executor_timeout":
            raise
        return False
    except (OSError, ValueError):
        return False
    return True


def build_oar_codex_session_params(
    *,
    project: Path,
    sandbox: str,
    model: str | None,
    reasoning_effort: str | None,
    session_id: str | None,
    result_schema: Mapping[str, Any],
    mcp_server: Mapping[str, Any] | None,
    mcp_turn_environment: Mapping[str, str],
    write_directory: Path | None,
    executable_path: str | None,
    runtime_id: str = "codex",
) -> dict[str, Any]:
    """Construct ``oar.open_session`` params enforcing LoopX's Codex Turn sandbox."""
    permission_mode = (
        "read_only"
        if sandbox == "read-only" and write_directory is None
        else "workspace_write"
        if sandbox == "workspace-write" or write_directory is not None
        else "unrestricted_explicit"
    )
    params: dict[str, Any] = {
        "runtimeId": runtime_id,
        "cwd": str(project),
        "permissionMode": permission_mode,
        "outputSchema": dict(result_schema),
    }
    if model:
        params["model"] = model
    if reasoning_effort:
        params["effort"] = reasoning_effort
    if session_id:
        params["resume"] = session_id
    if write_directory is not None:
        params["writeDirectory"] = str(write_directory)
    if executable_path:
        params["executablePath"] = executable_path
    # Even an inline Turn without a captured reader needs the local kernel
    # transport. Restricted shells cannot reach the loopback daemon.
    if runtime_id == "codex" and private_capture_supported() and permission_mode != "unrestricted_explicit":
        params["launchArgs"] = ["-c", f'{NATIVE_CONTEXT_STDIO_CONFIG_KEY}="stdio"']
    if mcp_server is not None:
        command = list(mcp_server["command"])
        params["mcpServers"] = [
            {
                "name": str(mcp_server["name"]),
                "command": command[0],
                "args": command[1:],
                **({"env": dict(mcp_turn_environment)} if mcp_turn_environment else {}),
            }
        ]
    return params


def _observe_oar_codex_usage(
    prompt_result: Mapping[str, Any],
    *,
    model: str | None,
    observe: Callable[[Mapping[str, Any]], None],
) -> None:
    """Emit only attributable native counters from an OAR Turn result."""
    raw = prompt_result.get("usage")
    if not isinstance(raw, Mapping):
        return
    if isinstance(raw.get("tokens"), Mapping):
        raw = raw["tokens"]
    elif isinstance(raw.get("total"), Mapping):
        raw = raw["total"]
    resolved_model = (
        model.strip()
        if isinstance(model, str) and model.strip()
        else str(prompt_result.get("model") or "").strip()
    )
    if not resolved_model:
        return
    normalized: dict[str, Any] = {}
    if "input_tokens" in raw and "output_tokens" in raw:
        normalized["input_tokens"] = raw["input_tokens"]
        normalized["output_tokens"] = raw["output_tokens"]
        if "cached_input_tokens" in raw:
            normalized["cached_input_tokens"] = raw["cached_input_tokens"]
    elif "input" in raw and "output" in raw:
        normalized["input_tokens"] = raw["input"]
        normalized["output_tokens"] = raw["output"]
        if "cacheRead" in raw:
            normalized["cached_input_tokens"] = raw["cacheRead"]
    else:
        return
    measurement = _codex_exec_usage(normalized, resolved_model)
    if measurement is not None:
        observe(measurement)


def _close_oar_session_quietly(
    deadline: OarTurnDeadline,
    oar_client: OarSessionClient,
    session_key: str,
) -> None:
    try:
        deadline.close(oar_client, session_key)
    except Exception:
        pass


def _prepare_local_codex_launch(
    resolved: str, runtime_id: str, deadline: OarTurnDeadline, oar_client: OarSessionClient,
) -> None:
    try:
        _require_codex_oar_binary(resolved, deadline=deadline, oar_client=oar_client)
    except TimeoutError as exc:
        raise BuiltInHostError("codex_cli_timeout", failure_kind="executor_timeout") from exc
    except (OSError, ValueError) as exc:
        raise BuiltInHostError("codex_cli_oar_probe_failed", failure_kind="transport_lost") from exc
    if runtime_id == "codex":
        from ...workflow_skill_install import prepare_codex_workflow_skills

        prepare_codex_workflow_skills(Path(os.environ.get("CODEX_HOME") or "~/.codex"))


def _checkpoint_codex_dispatch(
    native_id: str, store_session: Callable[[str], str | None],
    verify_opened_profile: Callable[[], None] | None, checkpoint: Callable[[str], None],
) -> None:
    # Publish under result admission before the non-reentrant launch guard.
    if verify_opened_profile is not None:
        verify_opened_profile()
    if not store_session(native_id):
        raise ValueError("Codex dispatch requires a durable session")
    checkpoint(hashlib.sha256(native_id.encode()).hexdigest())


def _run_codex_via_oar(
    request: Mapping[str, Any],
    *,
    project: Path,
    resolved: str,
    sandbox: str,
    model: str | None,
    reasoning_effort: str | None,
    session_id: str | None,
    session_scope: str,
    mcp_server: Mapping[str, Any] | None,
    write_directory: Path | None,
    write_context: Mapping[str, Any],
    lineage: Mapping[str, str],
    result_schema: Mapping[str, Any],
    deadline: OarTurnDeadline,
    launch_guard: Callable[[], AbstractContextManager[None]],
    check_running: Callable[[], None] | None,
    store_session: Callable[[str], str | None],
    finish_result: Callable[[dict[str, Any], str | None], dict[str, Any]],
    discard_session: Callable[[], None],
    oar_client: OarSessionClient,
    runtime_id: str = "codex",
    scripted_turns: list[dict[str, Any]] | None = None,
    child_observer: Any = None,
    invocation_id: str = "",
    goal_admission: FirstPartyHostGoalAdmission | None = None,
    on_usage_observed: Callable[[Mapping[str, Any]], None] | None = None,
    finalize_request: HostRequestFinalizer | None = None,
    input_text: str | None = None,
    verify_oar_binary: bool = False,
    verify_opened_profile: Callable[[], None] | None = None,
    parse_result: Callable[[str], dict[str, Any]] | None = None,
    checkpoint: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Execute one bounded Codex Turn through LoopX's persistent ``OarSessionHost``."""
    from ..quota.turn_envelope import original_host_context_reader

    mcp_env = collaboration_mcp_turn_environment(
        mcp_server, turn_key=request["turn_key"] if mcp_server else "", lineage=lineage, project=project,
    )
    if "LOOPX_TURN_KEY" in mcp_env:
        # @botiverse/oar's sessionCredentialRedactor treats any *_KEY MCP env
        # var as a secret and would replace the public turn_key in Codex output
        # with "[redacted]". collaboration_mcp reads LOOPX_TURN_KEY_ID first.
        mcp_env = {**mcp_env, "LOOPX_TURN_KEY_ID": mcp_env["LOOPX_TURN_KEY"]}
        mcp_env.pop("LOOPX_TURN_KEY", None)
    capture = _mapping(_mapping(request.get("detail_ref")).get("captured_decision"))
    open_params = build_oar_codex_session_params(
        project=project,
        sandbox=sandbox,
        model=model,
        reasoning_effort=reasoning_effort,
        session_id=session_id,
        result_schema=result_schema,
        mcp_server=mcp_server,
        mcp_turn_environment=mcp_env,
        write_directory=write_directory,
        executable_path=resolved if runtime_id == "codex" else None,
        runtime_id=runtime_id,
    )
    if scripted_turns is not None:
        open_params["scriptedTurns"] = scripted_turns

    observed_session: list[str] = []
    prepared_input: str | None = input_text
    recheck_original_capture = (
        input_text is not None and "work_contract" in request and isinstance(capture.get("sha256"), str)
    )
    with capture_codex_input_source(
        project, lambda: prepared_input, lineage["goal_id"], observed_session, resume_session_id=session_id,
    ):
        try:
            with launch_guard():
                if verify_oar_binary:
                    _prepare_local_codex_launch(resolved, runtime_id, deadline, oar_client)
                opened = deadline.open(oar_client, open_params)
        except OarHostError as exc:
            if exc.failure_kind == "executor_timeout" or exc.code in {
                "oar_prompt_timeout",
                "oar_request_timeout",
                "oar_host_startup_timeout",
            }:
                raise BuiltInHostError("codex_cli_timeout", failure_kind="executor_timeout") from exc
            if exc.code == "oar_session_not_found":
                if session_scope == "todo":
                    discard_session()
                raise BuiltInHostError("codex_cli_session_missing", failure_kind="session_missing") from exc
            normalized_kind = exc.failure_kind if exc.failure_kind in HOST_FAILURE_KINDS else "unknown"
            raise BuiltInHostError(
                f"codex_cli_{exc.code}",
                failure_kind=normalized_kind,
            ) from exc
        except OSError as exc:
            raise BuiltInHostError("codex_cli_transport_lost", failure_kind="transport_lost") from exc

        session_key = str(opened["session_key"])
        native_id = str(opened.get("native_session_id") or "").strip()
        if not native_id:
            _close_oar_session_quietly(deadline, oar_client, session_key)
            raise BuiltInHostError("codex_cli_session_identity_unconfirmed")
        if session_id and native_id != session_id:
            _close_oar_session_quietly(deadline, oar_client, session_key)
            raise BuiltInHostError("codex_cli_resume_session_identity_changed")
        observed_session.append(native_id)

        def _prepare_prompt_payload() -> dict[str, object]:
            nonlocal prepared_input
            if verify_opened_profile is not None:
                verify_opened_profile()
            # The pre-rendered prompt may have deferred guidance to the original
            # capture. Recheck under the dispatch guard after session startup.
            if recheck_original_capture and original_host_context_reader(request) is None:
                prepared_input = None
            if prepared_input is None:
                source = finalize_request(request) if finalize_request is not None else request
                prepared_input = _prepare_codex_cli_prompt(source, **write_context)
            payload: dict[str, object] = {
                "sessionKey": session_key,
                "input": prepared_input,
                "closeOnDisconnect": True,
            }
            if runtime_id == "codex":
                # Only the completed final answer can carry the typed Turn result.
                payload["codexChatAnswer"] = True
            return payload

        observed_child_count = 0

        def _record_native_child(item: Mapping[str, Any]) -> None:
            if child_observer is None or not observed_session:
                return

            def _commit() -> None:
                child_observer.observe(item, session_id=observed_session[0], invocation_id=invocation_id)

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
            if checkpoint is not None:
                _checkpoint_codex_dispatch(native_id, store_session, verify_opened_profile, checkpoint)
            prompt_result = run_guarded_oar_turn(
                oar_client,
                session_key,
                _prepare_prompt_payload,
                deadline=deadline,
                on_event=_on_oar_event if child_observer is not None else None,
                launch_guard=launch_guard,
                check_running=check_running,
                check_interval=0.25,
                watcher_name="loopx-oar-codex-watch",
            )
            if child_observer is not None and observed_child_count == 0:
                raw_children = prompt_result.get("native_child_items")
                if isinstance(raw_children, list):
                    for item in raw_children:
                        if isinstance(item, Mapping):
                            _record_native_child(item)
        except OarHostError as exc:
            if exc.code == "oar_prompt_timeout" or exc.failure_kind == "executor_timeout":
                stored_id = store_session(native_id) if native_id else None
                raise BuiltInHostError(
                    "codex_cli_timeout",
                    failure_kind="executor_timeout",
                    native_session_id=stored_id,
                ) from exc
            normalized_kind = exc.failure_kind if exc.failure_kind in HOST_FAILURE_KINDS else "unknown"
            raise BuiltInHostError(
                f"codex_cli_{exc.code}",
                failure_kind=normalized_kind,
            ) from exc
        except OSError as exc:
            raise BuiltInHostError("codex_cli_transport_lost", failure_kind="transport_lost") from exc
        finally:
            _close_oar_session_quietly(deadline, oar_client, session_key)

    outcome = _mapping(prompt_result.get("outcome"))
    prompt_native_id = str(prompt_result.get("native_session_id") or "").strip()
    if prompt_native_id and prompt_native_id != native_id:
        raise BuiltInHostError("codex_cli_session_identity_unconfirmed")
    if prompt_result.get("kind") == "interrupted" and prompt_result.get("interrupted_by") == "timeout":
        stored_id = store_session(native_id) if native_id else None
        raise BuiltInHostError(
            "codex_cli_timeout",
            failure_kind="executor_timeout",
            native_session_id=stored_id,
        )
    if prompt_result.get("kind") in {"rejected", "handled", "interrupted"} or outcome.get("kind") not in {"completed", "failed"}:
        raise BuiltInHostError("codex_cli_turn_not_completed", failure_kind="contract_rejected")
    loopx_failure = _mapping(prompt_result.get("loopx_failure"))
    if outcome.get("kind") == "failed":
        if on_usage_observed is not None:
            _observe_oar_codex_usage(
                prompt_result, model=model or opened.get("model"), observe=on_usage_observed,
            )
        raw_kind = str(loopx_failure.get("failure_kind") or "unknown")
        failure_kind = raw_kind if raw_kind in HOST_FAILURE_KINDS else "unknown"
        session_invalidated = bool(loopx_failure.get("session_invalidated"))
        recovery = loopx_failure.get("recovery_kind")
        stored_id = None
        if session_scope == "todo" and session_invalidated:
            discard_session()
        elif native_id and not session_invalidated:
            stored_id = store_session(native_id)
        raise BuiltInHostError(
            f"codex_cli_{failure_kind}",
            failure_kind=failure_kind,
            native_session_id=stored_id if recovery == "resume_session" else None,
            quota_reset_seconds=failure_quota_reset_seconds(
                loopx_failure, reason=outcome.get("reason"), failure_kind=failure_kind,
            ),
        )
    stored_id = store_session(native_id)
    if on_usage_observed is not None:
        _observe_oar_codex_usage(
            prompt_result, model=model or opened.get("model"), observe=on_usage_observed,
        )

    raw_text = str(prompt_result.get("text") or "").strip()
    try:
        result = (parse_result or _parse_codex_turn_result_payload)(raw_text)
    except (ValueError, RecursionError) as exc:
        raise BuiltInHostError("codex_cli_final_result_missing", native_session_id=stored_id) from exc
    if not isinstance(result, dict):
        raise BuiltInHostError("codex_cli_final_result_not_object", native_session_id=stored_id)
    return finish_result(result, native_id)


def _parse_codex_turn_result_payload(raw_text: str) -> Any:
    """Parse strict JSON turn output, recovering a unique trailing schema-tagged object when preceded by preamble or fences."""
    try:
        return json.loads(raw_text)
    except json.JSONDecodeError as initial_err:
        if LOOPX_TURN_RESULT_SCHEMA_VERSION not in raw_text:
            raise
        candidate = raw_text.rstrip()
        if candidate.endswith("```"):
            candidate = candidate[:-3].rstrip()
        if not candidate.endswith("}"):
            raise initial_err
        search_end = candidate.rfind(LOOPX_TURN_RESULT_SCHEMA_VERSION)
        while search_end > 0:
            brace_pos = candidate.rfind("{", 0, search_end)
            if brace_pos < 0:
                break
            try:
                parsed = json.loads(candidate[brace_pos:])
            except json.JSONDecodeError:
                search_end = brace_pos
                continue
            if isinstance(parsed, dict) and parsed.get("schema_version") == LOOPX_TURN_RESULT_SCHEMA_VERSION:
                return parsed
            search_end = brace_pos
        raise initial_err


def _codex_exec_usage(event_usage: Any, model: str | None) -> dict[str, Any] | None:
    """Select verified aggregate counters from the native terminal event."""
    counters = codex_usage_counts(event_usage)
    if counters is None or not isinstance(model, str) or not model.strip():
        return None
    # Codex emits zero defaults if it received no token usage notification.
    if not (counters["input_tokens"] or counters["output_tokens"]):
        return None
    return {**counters, "model": model}


def _codex_cli_planned_session_id(
    action: str, binding: Mapping[str, Any] | None,
) -> str | None:
    """Require the planned start/resume action to match the selected binding."""
    if action == "resume" and binding is None:
        raise RuntimeError("Codex CLI resume binding disappeared after planning")
    if action == "start_new" and binding is not None:
        raise RuntimeError("Codex CLI session binding changed after planning")
    if action not in {"resume", "start_new"}:
        raise ValueError("Codex CLI host request has no executable session action")
    return str(binding.get("session_id")) if binding else None


@dataclass(frozen=True)
class CodexAgentChoice:
    """Ephemeral handoff between two phases of the same agent invocation."""

    todo_id: str
    session_id: str
    previous_binding: Mapping[str, Any] | None
    profile_digest: str

    def retain_initial_session(
        self, runtime_root: Path, *, lineage: Mapping[str, str],
        admission: FirstPartyHostGoalAdmission, goal_ref: Mapping[str, Any] | None,
    ) -> CodexAgentChoice:
        """A revalidated choice can be the agent's first resumable conversation."""
        written = admission.accept_result(lambda: _store_codex_cli_session(
            runtime_root, lineage=lineage, session_scope="agent", session_id=self.session_id,
            session_profile_digest=self.profile_digest, goal_ref=goal_ref,
            require_absent=True, expected_document=None,
        ))
        return CodexAgentChoice(self.todo_id, self.session_id, written, self.profile_digest)


@dataclass
class _CodexLaunch:
    executable: str
    document: dict[str, Any] | None
    binding: dict[str, Any] | None
    sandbox: str
    profile_digest: str | None = None
    verify_opened: Callable[[], None] | None = None


def _prepare_codex_launch(
    runtime_root: Path, *, lineage: Mapping[str, str], session_scope: str, fresh: bool,
    goal_admission: FirstPartyHostGoalAdmission | None, registry_path: Path | None,
    project: Path, codex_bin: str, session_sandbox: str | None, model: str | None, reasoning_effort: str | None,
    mcp_server: Mapping[str, Any] | None, verify_binary: bool, allow_native_start_trust: bool,
) -> _CodexLaunch:
    """Qualify the delivery profile before either selection or work can touch a thread."""
    resolved = shutil.which(codex_bin) if os.path.sep not in codex_bin else codex_bin
    if verify_binary and (not resolved or not Path(resolved).exists()):
        raise ValueError("Codex CLI executable is unavailable")
    document, binding = _select_codex_cli_session_snapshot(
        runtime_root, lineage=lineage, session_scope=session_scope, goal_admission=goal_admission, fresh=fresh,
    )
    if binding and binding.get("operation_transport"):
        raise ValueError(
            "operation-equipped session requires its original managed transport; select a fresh iteration explicitly to change it"
        )
    launch = _CodexLaunch(str(resolved or codex_bin), document, binding, session_sandbox or DEFAULT_CODEX_TURN_SANDBOX)
    if session_scope != "agent":
        return launch
    home = Path(os.environ.get("CODEX_HOME") or "~/.codex").expanduser().resolve()
    config = read_codex_user_config(home)

    def digest(sandbox: str) -> str:
        return codex_session_profile_digest(
            project=project, codex_bin=launch.executable, home=home, model=model,
            reasoning_effort=reasoning_effort, sandbox=sandbox, mcp_server=mcp_server, config_bytes=config,
        )

    # A new product default cannot widen an existing read-only binding.
    # Changing that profile explicitly still needs current scoped approval.
    read_only = binding and binding.get("session_profile_digest") == digest("read-only")
    if session_sandbox is None and read_only:
        launch.sandbox = "read-only"
    launch.profile_digest = digest(launch.sandbox)
    if binding and not (read_only and session_sandbox == "workspace-write"
                        and approved_codex_workspace_write_resume(registry_path, lineage=lineage, project=project)):
        require_codex_session_profile(binding, launch.profile_digest)

    def verify_opened_profile() -> None:
        nonlocal config
        opened = read_codex_user_config(home)
        if opened == config:
            return
        # Only a new writable thread can persist project trust during startup.
        if (binding or not allow_native_start_trust or launch.sandbox not in {"workspace-write", "danger-full-access"}
                or not codex_native_start_added_project_trust(project, before=config, after=opened)):
            raise BuiltInHostError("codex_cli_profile_changed_at_open")
        config = opened
        launch.profile_digest = digest(launch.sandbox)

    launch.verify_opened = verify_opened_profile
    return launch


def choose_codex_cli_todo(
    *, project: Path, runtime_root: Path, lineage: Mapping[str, str], admission: FirstPartyHostGoalAdmission,
    codex_bin: str, sandbox: str | None, model: str | None, reasoning_effort: str | None, fresh: bool,
    input_text: str, timeout_seconds: float | None, admit_start: Callable[[], None],
    on_dispatch: Callable[[], None], on_usage: Callable[[Mapping[str, Any]], None],
) -> CodexAgentChoice:
    """Ask the current agent for a Todo ID without minting a work request or persisting a binding."""
    from ..work_items.action_selection_contract import parse_todo_choice

    deadline = OarTurnDeadline(timeout_seconds)
    if sandbox is not None and sandbox not in CODEX_CLI_SANDBOXES:
        raise ValueError(f"Codex CLI sandbox must be one of {CODEX_CLI_SANDBOXES}")
    if reasoning_effort is not None:
        reasoning_effort = require_supported_reasoning_effort(reasoning_effort)
    launch = _prepare_codex_launch(
        runtime_root, lineage=lineage, session_scope="agent", fresh=fresh, goal_admission=admission,
        registry_path=admission.registry_path, project=project, codex_bin=codex_bin, session_sandbox=sandbox,
        model=model, reasoning_effort=reasoning_effort, mcp_server=None, verify_binary=True, allow_native_start_trust=True,
    )
    assert launch.profile_digest is not None

    def opened() -> None:
        assert launch.verify_opened is not None
        launch.verify_opened()
        on_dispatch()

    def receive(answer: dict[str, Any], session_id: str | None) -> dict[str, Any]:
        if not session_id:
            raise ValueError("Expected one typed Todo choice from the agent")
        return {**answer, "session_id": session_id}

    ensure_oar_execution_engine()
    admit_start()
    answer = _run_codex_via_oar(
        {}, project=project, resolved=launch.executable, sandbox=launch.sandbox, model=model,
        reasoning_effort=reasoning_effort, session_id=(launch.binding or {}).get("session_id"),
        session_scope="agent", mcp_server=None, write_directory=None, write_context={}, lineage=lineage,
        result_schema={"type": "object", "properties": {"todo_id": {"type": "string"}},
                       "required": ["todo_id"], "additionalProperties": False},
        deadline=deadline, launch_guard=lambda: admission.launch_lifetime(operation="codex_cli_host_launch"),
        check_running=lambda: admission.require_running(operation="codex_cli_host_continue"),
        store_session=lambda _: None, discard_session=lambda: None, finish_result=receive,
        oar_client=default_oar_client(), goal_admission=admission, input_text=input_text,
        on_usage_observed=on_usage, verify_oar_binary=True, verify_opened_profile=opened, parse_result=parse_todo_choice,
    )
    return CodexAgentChoice(answer["todo_id"], answer["session_id"], launch.document, launch.profile_digest)


def run_codex_cli_host(
    request: Mapping[str, Any],
    *,
    runtime_root: Path,
    project: Path,
    codex_bin: str = "codex",
    sandbox: str | None = None,
    model: str | None = None,
    reasoning_effort: str | None = None,
    mcp_server: Mapping[str, Any] | None = None,
    timeout_seconds: float | None = None,
    goal_admission: FirstPartyHostGoalAdmission | None = None,
    registry_path: Path | None = None,
    write_directory: Path | None = None,
    oar_client: OarSessionClient | None = None,
    oar_runtime_id: str = "codex",
    oar_scripted_turns: list[dict[str, Any]] | None = None,
    on_session_stored: Callable[[dict[str, Any]], None] | None = None,
    on_usage_observed: Callable[[Mapping[str, Any]], None] | None = None,
    finalize_request: HostRequestFinalizer | None = None,
    epoch_binding_backup: Mapping[str, Any] | None = None,
    agent_choice: CodexAgentChoice | None = None,
    checkpoint: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    deadline = OarTurnDeadline(timeout_seconds)
    assert_turn_host_request_version(request)
    if sandbox is not None and sandbox not in CODEX_CLI_SANDBOXES:
        raise ValueError(f"Codex CLI sandbox must be one of {CODEX_CLI_SANDBOXES}")
    if reasoning_effort is not None:
        reasoning_effort = require_supported_reasoning_effort(reasoning_effort)
    mcp_server = normalize_codex_stdio_mcp_server(mcp_server)
    write_directory, session_sandbox, write_context = _codex_write_launch_options(
        project, runtime_root, write_directory, sandbox,
    )
    lineage = _lineage(request)
    admission = goal_admission
    if admission is None and registry_path is not None:
        admission = FirstPartyHostGoalAdmission.for_plan(
            registry_path=registry_path, goal_id=lineage["goal_id"], planned_goal_ref=request.get("goal_ref"),
            agent_id=lineage["agent_id"],
        )
    launch_scope = FirstPartyHostGoalAdmission.launch_scope_for_plan(
        admission=admission, registry_path=registry_path,
        goal_id=lineage["goal_id"], planned_goal_ref=request.get("goal_ref"),
    )
    planned_session = _mapping(request.get("session"))
    planned_action = str(planned_session.get("action") or "")
    context_policy = _mapping(planned_session.get("context_policy"))
    if context_policy.get("mode") is not None and context_policy["mode"] not in SUPPORTED_ITERATION_CONTEXT_POLICIES:
        raise ValueError("iteration context policy must be fresh or resume")
    fresh_iteration = context_policy.get("mode") == "fresh"
    if checkpoint is not None and (fresh_iteration or agent_choice or finalize_request or mcp_server
                                   or oar_runtime_id != "codex" or oar_scripted_turns):
        raise ValueError("Codex dispatch recovery requires a direct resumable session")
    session_scope = str(context_policy.get("binding_scope") or "todo")
    launch = _prepare_codex_launch(
        runtime_root, lineage=lineage, session_scope=session_scope, fresh=fresh_iteration,
        goal_admission=goal_admission, registry_path=registry_path, project=project, codex_bin=codex_bin,
        session_sandbox=session_sandbox, model=model, reasoning_effort=reasoning_effort,
        mcp_server=mcp_server, verify_binary=oar_client is None, allow_native_start_trust=agent_choice is None,
    )
    selected_document, binding = launch.document, launch.binding
    if epoch_binding_backup is not None and selected_document != epoch_binding_backup.get("document"):
        raise ValueError("native session binding changed before the EpochReset candidate launched")
    session_id = _codex_cli_planned_session_id(planned_action, binding)
    if agent_choice is not None and _mapping(request.get("epoch_prefetch")).get("operator") != "EpochReset":
        if (session_scope != "agent" or agent_choice.previous_binding != selected_document
                or agent_choice.profile_digest != launch.profile_digest or not agent_choice.session_id
                or agent_choice.todo_id != lineage["todo_id"]
                or (session_id and session_id != agent_choice.session_id)):
            raise ValueError("The agent choice no longer matches the native session or selected Todo")
        session_id = agent_choice.session_id
    request = bind_recovery_native_session(request, session_id)
    goal_ref = request.get("goal_ref")
    exact_goal_ref = dict(goal_ref) if isinstance(goal_ref, Mapping) else None

    # Publish a fresh EpochReset session only after the Turn's validation and settlement.
    # When prefetch is staged, the actual operator is decided by the guarded pre-dispatch read.
    defer_binding = fresh_iteration and (
        finalize_request is not None or _mapping(request.get("epoch_prefetch")).get("operator") == "EpochReset"
    )

    def finalize_for_dispatch(source: Mapping[str, Any]) -> Mapping[str, Any]:
        nonlocal defer_binding
        assert finalize_request is not None
        finalized = finalize_request(source)
        defer_binding = fresh_iteration and _mapping(finalized.get("epoch_prefetch")).get("operator") == "EpochReset"
        return finalized

    def finish_result(result: dict[str, Any], native_id: str | None) -> dict[str, Any]:
        normalized = normalize_codex_result(request, result, native_session_id=None if defer_binding else native_id)
        if defer_binding and native_id:
            return HostResultWithSessionCandidate(normalized, {
                "lineage": lineage,
                "session_scope": session_scope,
                "session_id": native_id,
                "goal_ref": exact_goal_ref,
                "session_profile_digest": launch.profile_digest,
                "previous_binding": selected_document,
            })
        if (native_id and oar_runtime_id == "codex" and not mcp_server and child_observer is None
                and not request.get("retry_remediation") and normalized.get("delivery_outcome") == "outcome_gap"):
            from .recovery import supplement_missing_gap

            return supplement_missing_gap(
                normalized, turn_key=request["turn_key"], todo_id=lineage.get("todo_id", ""),
                native_id=native_id, invoke=invoke,
                guard=observation_guard,
            )
        return normalized

    written_doc: dict[str, Any] | None = None

    @contextlib.contextmanager
    def observation_guard():
        scope = (admission.running_lifetime(operation="codex_observation_continue")
                 if admission is not None else contextlib.nullcontext())
        with scope:
            if written_doc is None or written_doc != _read_codex_cli_session_document(
                runtime_root, lineage=lineage, session_scope=session_scope,
            ):
                raise BuiltInHostError("codex_cli_session_binding_changed", failure_kind="contract_rejected")
            yield

    def store_session(observed_session_id: str) -> str | None:
        if defer_binding:
            return None

        def commit() -> None:
            nonlocal written_doc
            written_doc = _store_codex_cli_session(
                runtime_root,
                lineage=lineage,
                session_id=observed_session_id,
                session_scope=session_scope,
                expected_document=written_doc if checkpoint is not None and written_doc else selected_document,
                session_profile_digest=launch.profile_digest,
                goal_ref=exact_goal_ref,
            )

        if goal_admission is None:
            commit()
        else:
            goal_admission.accept_result(commit)
        if written_doc is not None and on_session_stored is not None:
            on_session_stored(written_doc)
        return observed_session_id

    def discard_session() -> None:
        if binding is None and not (checkpoint is not None and written_doc):
            return

        def commit() -> None:
            _discard_codex_cli_session(
                runtime_root,
                lineage=lineage,
                session_scope=session_scope,
                expected_document=written_doc if checkpoint is not None and written_doc else selected_document,
            )

        if goal_admission is None:
            commit()
        else:
            goal_admission.accept_result(commit)

    child_observer = native_child_observer(request, runtime_root=runtime_root, lineage=lineage,
        registry_path=goal_admission.registry_path if goal_admission is not None else None)
    invocation_id = ""
    if child_observer is not None:
        attempt = request.get("host_attempt")
        if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 1:
            raise ValueError("native child CLI observation requires the durable host attempt")
        invocation_id = f"exec:{request['turn_key']}:{attempt}"

    def check_running() -> None:
        assert admission is not None
        admission.require_running(operation="codex_cli_host_continue")

    check_running_cb = check_running if admission is not None else None
    launch_guard_cb = lambda: launch_scope("codex_cli_host_launch")  # noqa: E731

    if oar_client is None:
        ensure_oar_execution_engine()

    # Compute only the static output schema before opening the OAR session when
    # finalize_request() will build the finalized prompt inside launch_guard.
    if finalize_request is None:
        initial_prompt, oar_result_schema = prepare_codex_cli_input(request, **write_context)
    else:
        initial_prompt = None
        oar_result_schema = _prepare_codex_cli_schema(request, **write_context)
    observed: list[dict[str, Any]] = []
    dispatch = functools.partial(
        _run_codex_via_oar,
        project=project,
        resolved=launch.executable,
        sandbox=launch.sandbox if write_directory is None else "workspace-write",
        model=model,
        reasoning_effort=reasoning_effort,
        session_scope=session_scope,
        lineage=lineage,
        deadline=deadline,
        launch_guard=launch_guard_cb,
        check_running=check_running_cb,
        oar_client=oar_client or default_oar_client(),
        runtime_id=oar_runtime_id,
        goal_admission=goal_admission,
        verify_oar_binary=oar_client is None,
        verify_opened_profile=launch.verify_opened if oar_runtime_id == "codex" else None,
    )

    def invoke(source: Mapping[str, Any], **options: Any) -> dict[str, Any]:
        # No counter from one reply means no measured total for the attempt.
        observed.append({})
        return dispatch(source, on_usage_observed=observed[-1].update if on_usage_observed else None, **options)

    try:
        result = invoke(
            request,
            session_id=session_id,
            mcp_server=mcp_server,
            write_directory=write_directory,
            write_context=write_context,
            result_schema=oar_result_schema,
            store_session=store_session,
            checkpoint=checkpoint,
            finish_result=finish_result,
            discard_session=discard_session,
            scripted_turns=oar_scripted_turns,
            child_observer=child_observer,
            invocation_id=invocation_id,
            finalize_request=finalize_for_dispatch if finalize_request is not None else None,
            input_text=initial_prompt if finalize_request is None else None,
        )
        if written_doc is not None and not fresh_iteration and oar_runtime_id == "codex":
            return HostResultWithStoredSession(result, written_doc["session_id"])
        return result
    finally:
        observe_codex_attempt(observed, on_usage_observed)
