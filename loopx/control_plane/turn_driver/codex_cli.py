"""Native Codex CLI host for one governed LoopX Turn."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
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
from .codex_resume_usage import codex_usage_counts
from .codex_sessions import (
    CODEX_CLI_SESSION_SCHEMA_VERSION as CODEX_CLI_SESSION_SCHEMA_VERSION,
    _discard_codex_cli_session,
    _lineage,
    _select_codex_cli_session_snapshot,
    _store_codex_cli_session,
    _valid_session_id,
    approved_codex_workspace_write_resume,
    codex_cli_session_binding as codex_cli_session_binding,
    codex_session_profile_digest,
    load_codex_cli_session as load_codex_cli_session,
    require_codex_session_profile,
)
from .driver import SUPPORTED_ITERATION_CONTEXT_POLICIES
from .execution_profile import require_supported_reasoning_effort
from .executor import (
    HOST_AGENT_VISION_JSON_MAX_CHARS,
    HOST_PROGRESS_OBSERVATION_JSON_MAX_CHARS,
    HOST_REPLAN_SUCCESSOR_JSON_MAX_CHARS,
    HOST_RESULT_EVIDENCE_LIMITS,
    HOST_RESULT_TEXT_LIMITS,
    MATERIAL_HOST_RESULT_KINDS,
)
from .host_binding import HostResultWithSessionCandidate
from .host_candidate import (
    HOST_RESULT_VISION_DELTA_GUIDANCE,
    PUBLIC_SAFE_HOST_RESULT_EVIDENCE_GUIDANCE,
    assert_turn_host_request_version,
    execution_profile_present,
)
from .host_failure import (
    HOST_FAILURE_KINDS,
    BuiltInHostError,
    bind_recovery_native_session,
)
from .host_process_transport import (
    HostOutputLines as HostOutputLines,
    HostProcessInterruptionUnconfirmed as HostProcessInterruptionUnconfirmed,
    HostRequestFinalizer,
    run_host_process as run_host_process,
)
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
CODEX_CLI_SANDBOXES = ("read-only", "workspace-write", "danger-full-access")
_MCP_SERVER_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
_MCP_COMMAND_MAX_ITEMS = 64
_MCP_COMMAND_MAX_BYTES = 16_000


OUTPUT_DRAIN_TIMEOUT_SECONDS = 2.0
_STRUCTURED_FAILURE_CATEGORIES = {
    "-32001": "provider_overloaded",
    "authentication_failed": "auth_failed",
    "insufficient_quota": "quota_exhausted",
    "invalid_api_key": "auth_failed",
    "invalid_json_schema": "output_schema_rejected",
    "model_at_capacity": "provider_capacity",
    "output_schema_rejected": "output_schema_rejected",
    "quota_exceeded": "quota_exhausted",
    "rate_limit_exceeded": "rate_limited",
    "rate_limited": "rate_limited",
    "server_is_overloaded": "provider_overloaded",
    "server_overloaded": "provider_overloaded",
    "serveroverloaded": "provider_overloaded",
    "session_not_found": "session_missing",
    "slow_down": "provider_overloaded",
    "thread_not_found": "session_missing",
    "too_many_requests": "rate_limited",
    "unauthorized": "auth_failed",
    "usage_not_included": "quota_exhausted",
    "usagelimitexceeded": "quota_exhausted",
}
_STRUCTURED_HTTP_STATUS_CATEGORIES = {
    401: "auth_failed",
    429: "rate_limited",
    503: "provider_overloaded",
}
_FAILURE_KINDS = {
    "auth_failed": "auth_failed",
    "model_requires_newer_codex": "contract_rejected",
    "output_schema_rejected": "contract_rejected",
    "provider_capacity": "provider_capacity",
    "provider_overloaded": "provider_overloaded",
    "quota_exhausted": "quota_exhausted",
    "rate_limited": "rate_limited",
    "session_missing": "session_missing",
    "unknown": "unknown",
}
_FAILURE_CATEGORY_PRIORITY = {
    "unknown": 0,
    "session_missing": 1,
    "model_requires_newer_codex": 1,
    "output_schema_rejected": 1,
    "auth_failed": 1,
    "quota_exhausted": 1,
    "rate_limited": 2,
    "provider_capacity": 3,
    "provider_overloaded": 3,
}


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


def _diagnostic_failure_category(line: str) -> str | None:
    text = line.lower().replace("\u2019", "'")
    if any(
        marker in text
        for marker in (
            "selected model is at capacity",
            "model is at capacity",
            "provider is at capacity",
        )
    ):
        return "provider_capacity"
    if any(
        marker in text
        for marker in (
            "server overloaded",
            "server is overloaded",
            "service overloaded",
            "service is overloaded",
        )
    ):
        return "provider_overloaded"
    if "requires a newer version of codex" in text:
        return "model_requires_newer_codex"
    if "invalid_json_schema" in text or ("output schema" in text and "invalid" in text):
        return "output_schema_rejected"
    if any(
        marker in text
        for marker in ("unauthorized", "authentication failed", "login required")
    ):
        return "auth_failed"
    if any(
        marker in text
        for marker in (
            "quota exceeded",
            "exceeded your current quota",
            "check your plan and billing",
            "usage is not included",
            "you've hit your usage limit",
            "upgrade to plus",
        )
    ):
        return "quota_exhausted"
    if any(marker in text for marker in ("rate limit", "too many requests")):
        return "rate_limited"
    if "session" in text and "not found" in text:
        return "session_missing"
    return None


def _meaningful_structured_value(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, str)) and bool(str(value).strip())


def _structured_failure_category(value: Any) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    return _STRUCTURED_FAILURE_CATEGORIES.get(str(value).strip().lower())


def _structured_http_status_category(value: Any) -> str | None:
    if isinstance(value, bool):
        return None
    try:
        status = int(value)
    except (TypeError, ValueError):
        return None
    return _STRUCTURED_HTTP_STATUS_CATEGORIES.get(status)


def _codex_error_info_category(value: Any) -> tuple[str | None, bool]:
    """Classify a structured Codex ``codexErrorInfo`` field for rollout recovery."""
    if _meaningful_structured_value(value):
        return _structured_failure_category(value), True
    if not isinstance(value, Mapping) or not value:
        return None, False
    if len(value) != 1:
        return None, True
    variant, details = next(iter(value.items()))
    category = _structured_failure_category(variant)
    if category is not None:
        return category, True
    detail = _mapping(details)
    for field in ("httpStatusCode", "http_status_code", "statusCode", "status_code"):
        if field in detail:
            return _structured_http_status_category(detail.get(field)), True
    return None, True


def _event_error_containers(event: Mapping[str, Any]) -> tuple[dict[str, Any], ...]:
    error = _mapping(event.get("error"))
    response_error = _mapping(_mapping(event.get("response")).get("error"))
    params = _mapping(event.get("params"))
    params_error = _mapping(params.get("error"))
    turn_error = _mapping(_mapping(params.get("turn")).get("error"))
    return tuple(
        container
        for container in (error, response_error, params_error, turn_error)
        if container
    )


def _is_failure_event(
    event: Mapping[str, Any],
    error_containers: tuple[dict[str, Any], ...],
) -> bool:
    event_type = str(event.get("type") or "")
    method = str(event.get("method") or "")
    if event_type in {"error", "response.failed", "turn.failed", "turn_failed"} or method == "error":
        return True
    if method == "turn/completed":
        turn = _mapping(_mapping(event.get("params")).get("turn"))
        return str(turn.get("status") or "").lower() == "failed" and bool(error_containers)
    return (
        not event_type
        and not method
        and "id" in event
        and isinstance(event.get("error"), Mapping)
    )


def _select_failure_category(categories: list[str]) -> str | None:
    if not categories:
        return None
    return min(
        categories,
        key=lambda category: (_FAILURE_CATEGORY_PRIORITY.get(category, 99), category),
    )


def _event_failure_categories(event: Mapping[str, Any]) -> tuple[str | None, str | None]:
    """Return exact structured and fallback diagnostic classes separately."""
    error_containers = _event_error_containers(event)
    if not _is_failure_event(event, error_containers):
        return None, None

    code_categories: list[str] = []
    for container in (event, *error_containers):
        for field in ("code", "error_code", "errorCode"):
            candidate = container.get(field)
            if _meaningful_structured_value(candidate):
                code_categories.append(_structured_failure_category(candidate) or "unknown")
    if code_categories:
        return _select_failure_category(code_categories), None

    info_present = False
    info_categories: list[str] = []
    for container in (event, *error_containers):
        for field in ("codex_error_info", "codexErrorInfo"):
            candidate = container.get(field)
            if candidate is None:
                continue
            category, present = _codex_error_info_category(candidate)
            info_present = info_present or present
            if category is not None:
                info_categories.append(category)
    if info_categories:
        return _select_failure_category(info_categories), None
    if info_present:
        return "unknown", None

    type_categories = [
        category
        for container in error_containers
        if _meaningful_structured_value(container.get("type"))
        and (category := _structured_failure_category(container.get("type"))) is not None
    ]
    if type_categories:
        return _select_failure_category(type_categories), None

    status_categories = [
        category
        for container in (event, *error_containers)
        for field in ("httpStatusCode", "http_status_code", "statusCode", "status_code")
        if field in container
        and (category := _structured_http_status_category(container.get(field))) is not None
    ]
    if status_categories:
        return _select_failure_category(status_categories), None

    for container in (event, *error_containers):
        for field in ("message", "detail"):
            candidate = container.get(field)
            if isinstance(candidate, str):
                category = _diagnostic_failure_category(candidate)
                if category is not None:
                    return None, category
    return None, None


class CodexFailureObservation:
    """Reduce native Codex error frames without retaining provider prose or tool output."""

    def __init__(self) -> None:
        self.structured: set[str] = set()
        self.diagnostics: set[str] = set()

    def observe_event(self, event: Mapping[str, Any]) -> None:
        structured, diagnostic = _event_failure_categories(event)
        if structured:
            self.structured.add(structured)
        if diagnostic:
            self.diagnostics.add(diagnostic)

    def observe_stdout(self, line: str) -> bool:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            return False
        if not isinstance(event, Mapping):
            return False
        self.observe_event(event)
        return True

    def observe_stderr(self, line: str) -> None:
        if category := _diagnostic_failure_category(line):
            self.diagnostics.add(category)

    def category(self, *, complete: bool = True) -> str:
        if not complete:
            return "unknown"
        return (
            _select_failure_category(list(self.structured))
            or _select_failure_category(list(self.diagnostics))
            or "exit_nonzero"
        )

    def failure_kind(self, *, complete: bool = True) -> str:
        return _FAILURE_KINDS.get(self.category(complete=complete), "unknown")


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


def _codex_mcp_config_arguments(
    value: Mapping[str, Any] | None,
    *,
    turn_environment: Mapping[str, str],
) -> list[str]:
    server = normalize_codex_stdio_mcp_server(value)
    if server is None:
        return []
    name = server["name"]
    command = server["command"]
    pairs = [
        f"mcp_servers.{name}.command={json.dumps(command[0])}",
        f"mcp_servers.{name}.args={json.dumps(command[1:])}",
        f"mcp_servers.{name}.enabled=true",
        f"mcp_servers.{name}.required=true",
        f'mcp_servers.{name}.default_tools_approval_mode="approve"',
        f"mcp_servers.{name}.startup_timeout_sec=30",
        f"mcp_servers.{name}.tool_timeout_sec=60",
    ]
    pairs.extend(
        f"mcp_servers.{name}.env.{key}={json.dumps(value, ensure_ascii=False)}"
        for key, value in turn_environment.items()
    )
    return [item for pair in pairs for item in ("-c", pair)]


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
    }
    for evidence_field, (max_items, max_item_chars, _max_total_chars) in (
        HOST_RESULT_EVIDENCE_LIMITS.items()
    ):
        properties[evidence_field] = {
            "type": ["array", "null"],
            "items": {"type": "string", "maxLength": max_item_chars},
            "minItems": 1,
            "maxItems": max_items,
        }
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
    if kind in STOP_HOST_RESULT_KINDS:
        for field in HOST_RESULT_EVIDENCE_LIMITS:
            if normalized.get(field) is None:
                normalized.pop(field, None)
    elif kind in MATERIAL_HOST_RESULT_KINDS:
        if execution_profile_present(request) and any(
            normalized.get(field) is None for field in HOST_RESULT_EVIDENCE_LIMITS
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


_CODEX_MATERIAL_RESULT_INSTRUCTIONS = (
    "Return only the schema-constrained result. Use validated_completion when the selected Todo's full requirements are met; the adapter runs its declared completion validation and durably completes it before accountable writeback. Use validated_progress for partial work; progress alone never completes a Todo. Neither result proves Goal closure. For validated_progress, validated_completion, repair_required, or replan_required, fill every material field with public-safe evidence.",
    "For those material results, preserve the actual delivery_batch_scale and delivery_outcome selected from the signed execution_profile's work and outcome requirements. Return work_evidence and validation_evidence as separate non-empty arrays of short public-safe strings; name the artifact or observed work in the first and the independent command or readback in the second. For legacy requests without execution_profile, use null when evidence is not supplied. For stop results, set both evidence fields to null.",
    PUBLIC_SAFE_HOST_RESULT_EVIDENCE_GUIDANCE,
    "For those material results, set path_delta_mode=material_replan and result_kind=replan_required only when this Turn changes a prior assumption, route, scope, acceptance rule, or stops prior work; then provide a complete bounded agent vision packet with goal_path_delta_v0 in agent_vision_json and leave vision_unchanged_reason empty.",
    "For routine continuation, retry, successor creation, or no-change replanning, explicitly set path_delta_mode=unchanged. Reuse the current checkpoint with vision_unchanged_reason and empty agent_vision_json, or record new progress/completion evidence in a fresh agent_vision_json packet with path_delta.outcome continue or no_change and empty vision_unchanged_reason.",
    "On a Todo-less autonomous_replan Turn, material results MUST set result_kind=replan_required (which may use path_delta_mode=unchanged when continuing the same Goal path via a successor, or path_delta_mode=material_replan when changing direction). When autonomous_replan_obligation or replan_action_packet requires new_runnable_successor (or resolution_mode=todo_lifecycle_settlement), supply replan_successor_json as JSON {\"schema_version\":\"turn_replan_successor_v0\",\"mode\":\"create_successor\",\"text\":\"...\",\"priority\":\"P1\",\"action_kind\":\"implement|validate|research|submit|repair\",\"target_key\":\"<kebab-key>\"} (with optional \"outcome_id\" to link an uncovered Goal outcome) when useful in-scope work remains, OR {\"schema_version\":\"turn_replan_successor_v0\",\"mode\":\"settle_no_followup\"} paired with path_delta_mode=material_replan, agent_vision.state=\"no_followup\", and path_delta.outcome=\"stop\" only when all Goal acceptance requirements are satisfied or exhausted; otherwise leave replan_successor_json=\"\". Keep replan_successor_json.text concise (<= 600 chars), and whenever agent_vision_json modifies any durable vision field (vision_summary, role_scope, success_bar, non_goals), include path_delta with schema_version=\"goal_path_delta_v0\" and outcome=\"replan\" (or omit agent_vision_json and set vision_unchanged_reason when vision is unchanged).",
    "When replan_action_packet requires a semantic delta, return progress_observation_json as a JSON-encoded typed_progress_observation_v0 with result_class, the observed surface_id/hypothesis_id/probe_kind or blocker/coverage fields, and opaque evidence_ids. Report only independently checked evidence; a plan summary or a vision change alone cannot substitute for the required observation. Otherwise leave this field empty.",
)


def prepare_codex_cli_input(
    request: Mapping[str, Any], *, required_write_scope: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """Prepare one launch's prompt and schema from one complete-source check.

    This value never crosses an attempt/result boundary or enters a cache.
    Standalone consumers still validate independently; historical requests keep
    their existing prompt/schema readers. Launch and result authority stay with
    the original Host and outer executor.
    """
    checked = _checked_prompt_context(request, required_write_scope=required_write_scope)
    return _render_prompt(request, checked=checked), _result_schema(request, checked=checked)


def prepare_codex_controller_input(
    request: Mapping[str, Any], *, required_write_scope: str | None = None,
) -> tuple[str, dict[str, Any], str]:
    """Prepare the first dispatch and the later material assessment from one source."""
    checked = _checked_prompt_context(request, required_write_scope=required_write_scope)
    return (
        _render_prompt(request, checked=checked, controller_dispatch=True),
        _result_schema(request, checked=checked),
        "\n".join((
            *_CODEX_MATERIAL_RESULT_INSTRUCTIONS,
            "Reuse the current checkpoint when the observed work leaves it valid. "
            "If writing agent_vision_json, include outcome, prior_assumption, and observed_reality "
            "in path_delta, with a non-empty retained, changed, or stopped list.",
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
    staged = _mapping(detail.get("replan_action_packet")).get("review")
    if staged and not complete:
        from .host_candidate import extract_turn_authority, replan_prompt_instruction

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
        ("Use task_context for the admitted work. Its interaction_contract.agent_channel carries work_context, required_reads and primary_action; the outer adapter retains the complete original source and Core effect instructions. " if complete else ("Use turn_authority as the verified authority for this Turn. " if staged else "Use the TurnEnvelope as the source of truth. "))
        + "Read work_context and remaining required_reads before primary_action; do not repeat fulfilled reads; perform work only when its contract allows it. The selected Todo summary is not its full requirements, and completing that work does not prove Goal completion.",
        "Do not write LoopX state, spend quota, or apply scheduler changes; the adapter owns those effects.",
    ]
    if not controller_dispatch:
        instructions.extend(_CODEX_MATERIAL_RESULT_INSTRUCTIONS)
    instructions.extend([
        "For user_action_required, wait, or iteration_failed, leave material-only fields empty and explain the stop in summary. iteration_failed ends only this iteration and never requests a retry or successor.",
        'completed_phases must be exactly ["host_execute","typed_result"], and turn_key must match the request.',
    ])
    if complete:
        from ..todos.write_hint import worker_owner_blocker_instruction
        from .host_candidate import (
            TURN_EXECUTION_BOUNDARY_RULE,
            captured_context_read_instruction,
            goal_acceptance_prompt_instruction,
            ordinary_work_segment_instruction,
        )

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
        detail_read = captured_context_read_instruction(detail) or (
            "Use detail_ref.full_decision only for original context missing after compaction. "
        )
        instructions.insert(2,
            "Read the supplied task_context before dependent work. "
            "The host has validated the complete original observation and derived this task view. "
            "detail_ref.captured_decision preserves its Goal/Agent/Turn and source hash provenance; "
            "it is not a prerequisite filesystem read when that observation is present here. "
            "The private capture may be unreadable from sandboxed tools. "
            + detail_read
            + "Never rerun admission to recover the original context. "
            "Other required reads remain mandatory. "
            "Missing or invalid original evidence still holds dependent work and closure; "
            "inline delivery grants no new permissions.")
        instructions.insert(2, TURN_EXECUTION_BOUNDARY_RULE)
        acceptance = goal_acceptance_prompt_instruction(_mapping(request.get("work_contract")))
        if acceptance:
            instructions.insert(2, acceptance)
    if staged and not complete:
        instructions.append(replan_prompt_instruction(authority))
    elif staged:
        from .host_candidate import replan_prompt_instruction

        instructions.append(replan_prompt_instruction(
            _mapping(model_request.get("detail_ref")), packet_path="detail_ref.replan_action_packet"))
    instructions.append(HOST_RESULT_VISION_DELTA_GUIDANCE)
    instructions.extend(request.get("capability_instructions") or ())
    checkpointed_approval = (checked["checkpointed_write_approval"] if checked is not None
        else _mapping(envelope.get("boundary")).get("checkpointed_boundary_authority"))
    if checkpointed_approval:
        instructions.append(
            "The boundary's checkpointed_boundary_authority records existing write approval "
            "only within its active_write_scope. It satisfies the write approval requirement "
            "for those scopes; other scopes, publish, and production actions retain their gates."
        )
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
    project: Path, runtime_root: Path, directory: Path | None, sandbox: str,
) -> tuple[Path | None, str, dict[str, str]]:
    if directory is None:
        return None, sandbox, {}
    directory, scope = codex_project_write_scope(project, directory, runtime_root)
    return directory, f"directory:{directory}", {"required_write_scope": scope}


def _codex_command(
    *,
    codex_bin: str,
    project: Path,
    schema_path: Path | None,
    output_path: Path | None,
    sandbox: str | None,
    model: str | None,
    reasoning_effort: str | None,
    session_id: str | None,
    mcp_server: Mapping[str, Any] | None,
    mcp_turn_environment: Mapping[str, str],
    write_directory: Path | None = None,
    captured_decision: Mapping[str, Any] | None = None,
    config_arguments: list[str] | None = None,
) -> list[str]:
    if sandbox is None:
        if not config_arguments or write_directory is not None or mcp_server is not None:
            raise ValueError("Codex CLI requires an isolated native permissions profile")
        sandbox_arguments = config_arguments
    elif write_directory is not None:
        # Entry names can merge with ambient config. Use this invocation's own
        # profile and bind sessions to the stable directory separately.
        profile = f"loopx_{os.urandom(16).hex()}"
        rule = f'{{{json.dumps(str(write_directory), ensure_ascii=False)}="write"}}'
        sandbox_arguments = [
            "--strict-config", "--ignore-rules",
            "-c", f'permissions.{profile}={{extends=":read-only",filesystem={rule},network={{enabled=false}}}}',
            "-c", f'default_permissions="{profile}"',
            "-c", 'approval_policy="never"',
        ]
    elif session_id:
        sandbox_arguments = ["-c", f'sandbox_mode="{sandbox}"']
    else:
        sandbox_arguments = ["--sandbox", sandbox]
    if session_id:
        command = [
            codex_bin,
            "exec",
            "--skip-git-repo-check",
            "-C",
            str(project),
            "resume",
            *sandbox_arguments,
            "--json",
        ]
    else:
        command = [
            codex_bin,
            "exec",
            "--skip-git-repo-check",
            *sandbox_arguments,
            "-C",
            str(project),
            "--json",
        ]
    if schema_path is not None:
        command.extend(["--output-schema", str(schema_path)])
    if output_path is not None:
        command.extend(["--output-last-message", str(output_path)])
    if model:
        command.extend(["--model", model])
    if reasoning_effort:
        command.extend(
            [
                "-c",
                f"model_reasoning_effort={json.dumps(reasoning_effort)}",
            ]
        )
    command.extend(_codex_mcp_config_arguments(
        mcp_server, turn_environment=mcp_turn_environment,
    ))
    if (
        captured_decision is not None
        and isinstance(captured_decision.get("sha256"), str)
        and private_capture_supported()
        and (sandbox != "danger-full-access" or write_directory is not None)
    ):
        # Keep reader, pagination, and error recovery in the same networkless shell.
        command.extend(["-c", f'{NATIVE_CONTEXT_STDIO_CONFIG_KEY}="stdio"'])
    if session_id:
        command.append(session_id)
    command.append("-")
    return command


def _run_codex_exec(
    command: list[str],
    *,
    project: Path,
    input_text: str | Callable[[], str],
    timeout_seconds: float | None,
    on_stdout: Callable[[str], None],
    on_stderr: Callable[[str], None],
    launch_guard: Callable[[], AbstractContextManager[None]],
    check_running: Callable[[], None] | None,
) -> dict[str, Any]:
    try:
        observation = run_host_process(
            command, project=project, input_text=input_text, timeout_seconds=timeout_seconds,
            drain_timeout_seconds=OUTPUT_DRAIN_TIMEOUT_SECONDS, on_stdout=on_stdout, on_stderr=on_stderr,
            launch_guard=launch_guard, check_running=check_running,
            interrupt_before_terminate=check_running is not None,
        )
    except HostProcessInterruptionUnconfirmed as exc:
        raise BuiltInHostError("codex_cli_stop_unconfirmed") from exc
    if check_running is not None:
        check_running()
    return observation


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
    captured_decision: Mapping[str, Any] | None = None,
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
    if (
        runtime_id == "codex"
        and captured_decision is not None
        and isinstance(captured_decision.get("sha256"), str)
        and private_capture_supported()
        and (sandbox != "danger-full-access" or write_directory is not None)
    ):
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
) -> dict[str, Any]:
    """Execute one bounded Codex Turn through LoopX's persistent ``OarSessionHost``."""
    from ..quota.turn_envelope import original_host_context_reader

    mcp_env = collaboration_mcp_turn_environment(
        mcp_server, turn_key=request["turn_key"], lineage=lineage, project=project,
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
        captured_decision=capture,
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
                    try:
                        _require_codex_oar_binary(resolved, deadline=deadline, oar_client=oar_client)
                    except TimeoutError as exc:
                        raise BuiltInHostError("codex_cli_timeout", failure_kind="executor_timeout") from exc
                    except (OSError, ValueError) as exc:
                        raise BuiltInHostError("codex_cli_oar_probe_failed", failure_kind="transport_lost") from exc
                opened = deadline.open(oar_client, open_params, startup_timeout=65.0)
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
        )
    stored_id = store_session(native_id)
    if on_usage_observed is not None:
        _observe_oar_codex_usage(
            prompt_result, model=model or opened.get("model"), observe=on_usage_observed,
        )

    raw_text = str(prompt_result.get("text") or "").strip()
    try:
        result = _parse_codex_turn_result_payload(raw_text)
    except (ValueError, RecursionError) as exc:
        raise BuiltInHostError("codex_cli_final_result_missing", native_session_id=stored_id) from exc
    if not isinstance(result, dict):
        raise BuiltInHostError("codex_cli_final_result_not_object", native_session_id=stored_id)
    return finish_result(normalize_codex_result(request, result, native_session_id=stored_id), native_id)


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


def run_codex_cli_host(
    request: Mapping[str, Any],
    *,
    runtime_root: Path,
    project: Path,
    codex_bin: str = "codex",
    sandbox: str = "read-only",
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
) -> dict[str, Any]:
    deadline = OarTurnDeadline(timeout_seconds)
    assert_turn_host_request_version(request)
    if sandbox not in CODEX_CLI_SANDBOXES:
        raise ValueError(f"Codex CLI sandbox must be one of {CODEX_CLI_SANDBOXES}")
    if reasoning_effort is not None:
        reasoning_effort = require_supported_reasoning_effort(reasoning_effort)
    mcp_server = normalize_codex_stdio_mcp_server(mcp_server)
    resolved = shutil.which(codex_bin) if os.path.sep not in codex_bin else codex_bin
    if oar_client is None and (not resolved or not Path(resolved).exists()):
        raise ValueError("Codex CLI executable is unavailable")
    resolved = str(resolved or codex_bin)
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
    session_scope = str(context_policy.get("binding_scope") or "todo")
    selected_document, binding = _select_codex_cli_session_snapshot(
        runtime_root, lineage=lineage, session_scope=session_scope,
        goal_admission=goal_admission, fresh=fresh_iteration,
    )
    if epoch_binding_backup is not None and selected_document != epoch_binding_backup.get("document"):
        raise ValueError("native session binding changed before the EpochReset candidate launched")
    profile_digest = (codex_session_profile_digest(
        project=project, codex_bin=str(resolved),
        home=Path(os.environ.get("CODEX_HOME", "~/.codex")).expanduser(),
        model=model, reasoning_effort=reasoning_effort, sandbox=session_sandbox, mcp_server=mcp_server,
    ) if session_scope == "agent" else None)
    if binding and profile_digest:
        approved_write_resume = (
            session_sandbox == "workspace-write"
            and binding.get("session_profile_digest") == codex_session_profile_digest(
                project=project, codex_bin=str(resolved),
                home=Path(os.environ.get("CODEX_HOME", "~/.codex")).expanduser(),
                model=model, reasoning_effort=reasoning_effort, sandbox="read-only",
                mcp_server=mcp_server,
            )
            and approved_codex_workspace_write_resume(
                registry_path, lineage=lineage, project=project,
            )
        )
        if not approved_write_resume:
            require_codex_session_profile(binding, profile_digest)
    session_id = _codex_cli_planned_session_id(planned_action, binding)
    request = bind_recovery_native_session(request, session_id)
    if binding and binding.get("operation_transport"):
        raise ValueError(
            "operation-equipped session requires its original managed transport; select a fresh iteration explicitly to change it"
        )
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

    def finish_result(normalized: dict[str, Any], native_id: str | None) -> dict[str, Any]:
        if defer_binding and native_id:
            return HostResultWithSessionCandidate(normalized, {
                "lineage": lineage,
                "session_scope": session_scope,
                "session_id": native_id,
                "goal_ref": exact_goal_ref,
                "session_profile_digest": profile_digest,
                "previous_binding": selected_document,
            })
        return normalized

    def store_session(observed_session_id: str) -> str | None:
        if defer_binding:
            return None
        written_doc: dict[str, Any] | None = None

        def commit() -> None:
            nonlocal written_doc
            written_doc = _store_codex_cli_session(
                runtime_root,
                lineage=lineage,
                session_id=observed_session_id,
                session_scope=session_scope,
                expected_document=selected_document,
                session_profile_digest=profile_digest,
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
        if binding is None:
            return

        def commit() -> None:
            _discard_codex_cli_session(
                runtime_root,
                lineage=lineage,
                session_scope=session_scope,
                expected_document=selected_document,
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
    return _run_codex_via_oar(
        request,
        project=project,
        resolved=resolved,
        sandbox=sandbox,
        model=model,
        reasoning_effort=reasoning_effort,
        session_id=session_id,
        session_scope=session_scope,
        mcp_server=mcp_server,
        write_directory=write_directory,
        write_context=write_context,
        lineage=lineage,
        result_schema=oar_result_schema,
        deadline=deadline,
        launch_guard=launch_guard_cb,
        check_running=check_running_cb,
        store_session=store_session,
        finish_result=finish_result,
        discard_session=discard_session,
        oar_client=oar_client or default_oar_client(),
        runtime_id=oar_runtime_id,
        scripted_turns=oar_scripted_turns,
        child_observer=child_observer,
        invocation_id=invocation_id,
        goal_admission=goal_admission,
        on_usage_observed=on_usage_observed,
        finalize_request=finalize_for_dispatch if finalize_request is not None else None,
        input_text=initial_prompt if finalize_request is None else None,
        verify_oar_binary=oar_client is None,
    )
