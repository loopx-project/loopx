"""Compatibility transport for the TypeScript-owned Turn envelope transaction."""

from __future__ import annotations

import base64
from collections.abc import Mapping
from copy import deepcopy
import json
import math
import os
import shlex
from typing import Any, cast
import zlib

from ..content_digest import BARE_SHA256_PATTERN
from ..effect_runtime import effect_runtime_projection_result, effect_runtime_result
from ..runtime.tcp_pool import encode_rpc_json, source_number_tokens
from ..scheduler.execution_context import (
    SchedulerExecutionContextResolution,
    render_scheduler_execution_args,
    resolve_scheduler_execution_context,
)

TURN_ENVELOPE_SCHEMA_VERSION = "loopx_turn_envelope_v0"
COMPLETE_TURN_DECISION_VERSION = "loopx_turn_envelope_v1"
TURN_ENVELOPE_BUDGET_BYTES = 8_192
CONTRACT_CAPSULE_SCHEMA_VERSION = "loopx_contract_capsule_v0"
ACTION_SIGNATURE_SCHEMA_VERSION = "loopx_action_signature_v0"
ACTION_SIGNATURE_COVERAGE_V0 = "turn_envelope_action_dimensions_v0"
ACTION_SIGNATURE_COVERAGE_V1 = "turn_envelope_action_dimensions_v1"
ACTION_SIGNATURE_COVERAGE_V2 = "turn_envelope_action_dimensions_v2"
ACTION_SIGNATURE_COVERAGE_V3 = "turn_envelope_action_dimensions_v3"
ACTION_SIGNATURE_COVERAGE_V4 = "turn_envelope_action_dimensions_v4"
ACTION_SIGNATURE_COVERAGE_V5 = "turn_envelope_action_dimensions_v5"
ACTION_SIGNATURE_COVERAGE = ACTION_SIGNATURE_COVERAGE_V0
PLANNING_HORIZON_DETAIL_REFS_REF = "$.detail_ref"


def _apply_context_projection_changes(
    source: dict[str, Any], result: dict[str, Any], *, base: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Apply typed display edits to the original Python facts, without policy."""
    if set(result) != {"changes"} or not isinstance(result["changes"], list):
        raise RuntimeError("TypeScript context projection must return changes")
    # JSON transport has no aliasing. Keep Python's exact numeric values while
    # separating repeated caller-owned objects before applying path edits.
    projected = json.loads(json.dumps(source if base is None else base, allow_nan=False))
    try:
        for change in result["changes"]:
            path = change["path"]
            if not isinstance(path, list):
                raise ValueError("projection path must be a list")
            if not path and "remove" in change:
                raise ValueError("projection root cannot be removed")
            parent: Any = projected
            for key in path[:-1]:
                parent = parent[key]
            if "remove" in change:
                del parent[path[-1]]
                continue
            if "from" in change:
                value: Any = source
                for part in change["from"]:
                    value = value[part]
            else:
                value = change["value"]
            if not path:
                if not isinstance(value, dict):
                    raise ValueError("projection root must be an object")
                projected = deepcopy(value)
                continue
            key = path[-1]
            if isinstance(parent, list) and key == len(parent):
                parent.append(deepcopy(value))
            else:
                parent[key] = deepcopy(value)
    except (KeyError, IndexError, TypeError, ValueError) as error:
        raise RuntimeError("Invalid TypeScript context projection changes") from error
    return cast(dict[str, Any], projected)


def pack_turn_source(
    source: Mapping[str, Any], *, max_encoded_fraction: float = 1.0,
) -> dict[str, str] | None:
    """Use the lossless wire for bounded sources that compress well."""
    raw = encode_rpc_json(source)
    if 16 * 1024 <= len(raw) <= 16 * 1024 * 1024:
        data = base64.b64encode(zlib.compress(raw, level=1)).decode("ascii")
        if len(data) <= 2 * 1024 * 1024 and len(data) + 128 < len(raw) * max_encoded_fraction:
            return {"encoding": "deflate-base64-json-v0", "data": data}
    return None


_SEMANTIC_UNIT_DIGEST_OPERATIONS = frozenset({
    "semantic_unit_fold_plan_projection",
    "semantic_unit_fold_build_settlement",
    "semantic_unit_fold_prefix_digest",
    "semantic_unit_fold_partition_exploratory",
    "semantic_unit_fold_covered_digests",
})


def _semantic_unit_source_number_tokens(value: object) -> list[list[object]]:
    """Capture Python JSON number spellings that differ from JS JSON.stringify (1.0, -0.0, 1e-05, >2^53)."""
    tokens: list[list[object]] = []

    def visit(item: object, path: list[object]) -> None:
        if isinstance(item, float):
            if not math.isfinite(item):
                raise ValueError("Context source numbers must be finite")
            if item.is_integer() or (0.0 < abs(item) < 1e-4) or abs(item) >= 1e16:
                tokens.append([path, json.dumps(item, allow_nan=False)])
        elif type(item) is int and abs(item) > 2**53 - 1:
            tokens.append([path, json.dumps(item, allow_nan=False)])
        elif isinstance(item, Mapping):
            for key, child in item.items():
                visit(child, [*path, key])
        elif isinstance(item, (list, tuple)):
            for index, child in enumerate(item):
                visit(child, [*path, index])

    visit(value, [])
    return tokens


def _turn_envelope_result(
    operation: str,
    **params: object,
) -> dict[str, Any]:
    """Call the coarse TS owner and fail closed on transport shape drift."""

    request = {"operation": operation, **params}
    payload = params.get("payload")
    complete = isinstance(payload, Mapping) and payload.get("schema_version") == COMPLETE_TURN_DECISION_VERSION
    staged_replan = (
        operation in {"build", "quota_signature", "replan_cli_view", "bind_capture",
                      "capability_automation_source"}
        and isinstance(payload, Mapping)
        and (
            (operation == "replan_cli_view" and params.get("source_edits") is True)
            or (payload.get("replan_action_packet") and (payload.get("replan_read_path") or params.get("reader_argv")))
        )
    )
    if complete or operation == "compose_complete" or operation == "replan_view" or staged_replan or operation == "reference_context":
        tokens = source_number_tokens(payload)
        if tokens:
            request["source_number_tokens"] = tokens
    elif operation in {"context_delivery", "context_recovery", "progressive_context_delivery", "context_read_sections"}:
        tokens = source_number_tokens(params)
        if tokens:
            request["source_number_tokens"] = tokens
    elif operation in _SEMANTIC_UNIT_DIGEST_OPERATIONS:
        tokens = _semantic_unit_source_number_tokens(params)
        if tokens:
            request["source_number_tokens"] = tokens
    if operation == "attach_complete_turn_context" and isinstance(params.get("context_additions"), Mapping):
        addition_tokens = source_number_tokens(params["context_additions"])
        if addition_tokens:
            request["context_addition_tokens"] = addition_tokens
    source_field = "context" if operation == "context_delivery" else "payload"
    compact_source = (
        operation in {"compose_complete", "attach_complete_turn_context", "context_delivery"}
        or (operation == "capability_automation_source" and set(params) == {"payload"})
    )
    source = params.get(source_field)
    if compact_source and isinstance(source, Mapping):
        # Base64 of ordinary prose can cost more tokens than inline JSON.
        # Large repeated Goal bodies qualify only with a threefold byte reduction.
        fraction = 1.0 if operation == "capability_automation_source" else 1 / 3
        transport = pack_turn_source(source, max_encoded_fraction=fraction)
        if transport is not None:
            del request[source_field]
            request["source_transport"] = transport
    # Planning returns both the work projection and its action signature. Their
    # combined size can exceed the response limit even for an inline request.
    if operation == "planning_facts":
        result = effect_runtime_result(
            "quota.turn_envelope.evaluate", request, large_local_snapshot=True,
        )
    else:
        result = effect_runtime_projection_result("quota.turn_envelope.evaluate", request)
    if not isinstance(result, Mapping):
        raise RuntimeError("TypeScript Turn envelope result must be an object")
    if operation == "replan_view" and "source_number_tokens" in request:
        return _apply_context_projection_changes(cast(dict[str, Any], payload), dict(result), base={})
    return dict(result)


LOOPX_TURN_PLAN_SCHEMA_VERSION = "loopx_turn_plan_v0"
COMPLETE_TURN_PLAN_SCHEMA_VERSION = "loopx_turn_plan_v1"
LOOPX_TURN_HOST_REQUEST_SCHEMA = "loopx_turn_host_request_v0"
COMPLETE_TURN_HOST_REQUEST_SCHEMA = "loopx_turn_host_request_v1"


def _wire_mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def turn_plan_host_source(request: Mapping[str, Any]) -> Mapping[str, Any]:
    # Result validation and completion also read the private plan. Its schema
    # is not a model wire version; adapt only its existing source carriers.
    if request.get("schema_version") == COMPLETE_TURN_PLAN_SCHEMA_VERSION:
        if "work_contract" not in request or "turn_envelope" in request or "source_decision_hash" not in request:
            raise ValueError("complete Turn plan requires one source without an executor adapter")
        return {"schema_version": "loopx_turn_host_request_v1",
                "turn_key": _wire_mapping(request.get("transaction")).get("turn_key"),
                **{key: request[key] for key in ("work_contract", "source_decision_hash", "detail_ref")
                   if key in request}}
    return ({key: request[key] for key in ("work_contract", "turn_envelope") if key in request}
            if request.get("schema_version") == LOOPX_TURN_PLAN_SCHEMA_VERSION else request)


def captured_turn_host_input(request: Mapping[str, Any]) -> dict[str, Any]:
    """Use the checked wire or transfer original-reader metadata from v0."""
    if "turn_envelope" not in request:
        return {**request, "schema_version": COMPLETE_TURN_HOST_REQUEST_SCHEMA}
    envelope = _wire_mapping(request.get("turn_envelope"))
    model_input = {**{key: value for key, value in request.items() if key != "turn_envelope"},
                   "schema_version": COMPLETE_TURN_HOST_REQUEST_SCHEMA}
    detail = _wire_mapping(envelope.get("detail_ref"))
    captured = _wire_mapping(detail.get("captured_decision"))
    if captured:
        model_input["source_decision_hash"] = _wire_mapping(envelope.get("action_signature"))["source_decision_hash"]
        model_input["detail_ref"] = {
            "full_decision": detail["full_decision"],
            "captured_decision": {**captured, "source_hash_ref": "$.source_decision_hash"},
        }
        readers = _wire_mapping(detail.get("replan_action_packet"))
        if readers.get("review"):
            model_input["detail_ref"]["replan_action_packet"] = {
                key: value for key, value in readers.items() if key in {"review", "writeback"}
            }
    return model_input


def assert_turn_host_request_version(request: Mapping[str, Any]) -> None:
    """Decode the two published Host transports;"""
    version = request.get("schema_version")
    if version not in (LOOPX_TURN_HOST_REQUEST_SCHEMA, COMPLETE_TURN_HOST_REQUEST_SCHEMA):
        raise ValueError("unsupported LoopX Turn host request schema")
    if version == COMPLETE_TURN_HOST_REQUEST_SCHEMA and (
        "work_contract" not in request or "turn_envelope" in request
    ):
        raise ValueError("complete Host request requires work_contract without an executor adapter")


def turn_host_source_check_wire(request: Mapping[str, Any], *, operation: str) -> dict[str, Any]:
    wire = {"payload": request["work_contract"]}
    if request.get("schema_version") == COMPLETE_TURN_HOST_REQUEST_SCHEMA:
        wire["complete_host_request"] = {key: request[key] for key in (
            "schema_version", "turn_key", "source_decision_hash", "detail_ref",
        ) if key in request}
    elif "turn_envelope" in request or operation != "complete_host_lineage":
        # An explicit historical adapter still requires full validation.
        wire["envelope"] = _wire_mapping(request.get("turn_envelope"))
    return wire


def original_host_context_reader(request: Mapping[str, Any]) -> str | None:
    """Return a reader only while the admitted capture remains private and exact."""
    if os.name == "nt":
        return None
    capture = _wire_mapping(_wire_mapping(request.get("detail_ref")).get("captured_decision"))
    path = capture.get("path")
    digest = capture.get("sha256")
    if not (isinstance(path, str) and path
            and isinstance(digest, str) and BARE_SHA256_PATTERN.fullmatch(digest)
            and capture.get("turn_key") == request.get("turn_key")):
        return None
    from ...command_invocation import current_loopx_cli_argv
    from ..turn_driver.decision_capture import context_capture_read_command, read_context_capture_file
    from ..turn_driver.native_context_profile import (
        NATIVE_CONTEXT_FIRST_READ_FALLBACK_BYTES, private_capture_supported,
    )

    if not private_capture_supported():
        return None
    try:
        original_path, _, _ = read_context_capture_file(path, digest, private=True)
    except (OSError, ValueError, RecursionError):
        return None
    page_limit = NATIVE_CONTEXT_FIRST_READ_FALLBACK_BYTES
    return context_capture_read_command(
        original_path, digest, reader_argv=current_loopx_cli_argv(),
        page_bytes=page_limit, max_page_output_bytes=page_limit,
    )


def complete_turn_host_source(
    request: Mapping[str, Any], *, operation: str = "host_context",
    include_session_lineage: bool = False,
    include_model_context: bool = False,
    recorded_capability_result: bool = False,
    required_write_scope: str | None = None,
    allow_local_capture_reader: bool = True,
) -> dict[str, Any] | None:
    if "schema_version" in request:
        assert_turn_host_request_version(request)
    if "work_contract" not in request:
        if required_write_scope is not None:
            raise ValueError("A Codex write directory requires the complete admitted work source.")
        return None
    wire = turn_host_source_check_wire(request, operation=operation)
    reader = (original_host_context_reader(request)
              if allow_local_capture_reader and include_model_context and "complete_host_request" in wire else None)
    if reader is not None:
        from ...command_invocation import current_loopx_cli_argv

        wire["original_context_readable"] = True
        wire["model_context_read_command"] = f"{reader} --select '<pointer>'"
        wire["model_context_reader_argv"] = current_loopx_cli_argv()
    checked = _turn_envelope_result(operation, **wire,
                                 **({"required_write_scope": required_write_scope} if required_write_scope is not None else {}),
                                 **({"recorded_capability_result": True} if recorded_capability_result else {}),
                                 **({"include_model_context": True} if include_model_context else {}),
                                 **({"include_session_lineage": True} if include_session_lineage else {}))
    if include_model_context:
        changes = checked.pop("model_context_changes", None)
        if not isinstance(changes, dict):
            raise RuntimeError("TypeScript Host model-context projection is missing")
        checked["model_context"] = _apply_context_projection_changes(
            dict(request["work_contract"]), changes,
        )
        if reader is not None:
            checked["original_context_reader"] = reader
    return checked


def projected_host_model_input(request: Mapping[str, Any], checked: Mapping[str, Any]) -> dict[str, Any]:
    """Render task data with original-reader provenance, never a new source.

    The full v1 wire/journal remains unchanged. Applying the TS owner's path
    edits above preserves original Python numbers and complete task text.
    """
    context = checked.get("model_context")
    if not isinstance(context, dict):
        raise RuntimeError("checked Host model-context projection is missing")
    original = captured_turn_host_input(request)
    detail = _wire_mapping(original.get("detail_ref"))
    reader = checked.get("original_context_reader")
    if reader is not None:
        updated_detail: dict[str, Any] = {**detail, "context_read": reader}
        offloaded_pointers = checked.get("model_context_offloaded_pointers")
        section_digests = checked.get("model_context_section_digests")
        if isinstance(offloaded_pointers, list) and offloaded_pointers:
            updated_detail["context_read_command"] = f"{reader} --select <pointer>"
            updated_detail["offloaded_pointers"] = list(offloaded_pointers)
            if isinstance(section_digests, Mapping):
                updated_detail["section_digests"] = dict(section_digests)
        original["detail_ref"] = updated_detail
    elif os.name == "nt":
        capture = _wire_mapping(detail.get("captured_decision"))
        path = capture.get("path")
        if (isinstance(path, str) and path and capture.get("turn_key") == original.get("turn_key")
                and detail.get("full_decision") == f"cat -- {shlex.quote(path)}"):
            from ...install_contract import powershell_literal

            original["detail_ref"] = {
                **detail,
                "full_decision": f"Get-Content -LiteralPath {powershell_literal(path)} -Raw -Encoding utf8 -ErrorAction Stop",
            }
    return {**{key: value for key, value in original.items()
               if key not in {"work_contract", "schema_version"}},
            "schema_version": checked["model_context_schema_version"],
            "source_schema_version": original["schema_version"], "task_context": context}


def selected_turn_todo(envelope: Mapping[str, Any]) -> dict[str, Any]:
    """Transport historical selection to the shared work/settlement owner.

    Only Python's original scalar codec remains here. Pure source edits retain
    unknown fields and exact numbers without another JSON value decoder.
    """
    orchestration = _wire_mapping(envelope.get("task_orchestration_contract"))
    source = {"selected_todo": _wire_mapping(_wire_mapping(envelope.get("action")).get("selected_todo")),
              "task_orchestration_contract": orchestration}
    edits = _turn_envelope_result("selected_work_todo", payload=source,
        historical_primary_text=str(orchestration.get("primary_todo_id") or "").strip())
    selected: dict[str, Any] = _apply_context_projection_changes(source, edits)["selected_todo"]
    return selected


def read_turn_plan_work(plan: Mapping[str, Any]) -> dict[str, Any]:
    """Read checked execution facts; current plans never regenerate a v0 view."""
    if plan.get("schema_version") == COMPLETE_TURN_PLAN_SCHEMA_VERSION or "work_contract" in plan:
        result = complete_turn_host_source(turn_plan_host_source(plan), operation="plan_work")
        assert result is not None
        return result
    if plan.get("schema_version") not in (None, LOOPX_TURN_PLAN_SCHEMA_VERSION):
        raise ValueError("unsupported Turn plan version")
    return _wire_mapping(plan.get("turn_envelope"))


def read_recorded_turn_plan_lineage(
    plan: Mapping[str, Any], *, execution_goal_id: str | None = None, agent_id: str | None = None,
) -> dict[str, Any]:
    """Check a saved source and optionally project its same-source execution context."""
    tokens = source_number_tokens(plan.get("work_contract"))
    options: dict[str, Any] = {"source_number_tokens": tokens} if tokens else {}
    if execution_goal_id is not None:
        options.update(include_execution_context=True, goal_id=execution_goal_id)
        if agent_id is not None:
            options["agent_id"] = agent_id
    return _turn_envelope_result("recorded_plan_lineage", plan=plan, **options)


def turn_host_lineage(request: Mapping[str, Any]) -> dict[str, str]:
    """Read identity from the complete owner, with historical request decoding."""
    checked = complete_turn_host_source(turn_plan_host_source(request), operation="complete_host_lineage")
    if checked is not None:
        return checked
    envelope = _wire_mapping(request.get("turn_envelope"))
    todo = selected_turn_todo(envelope)
    return {
        "goal_id": str(envelope.get("goal_id") or "").strip(),
        "agent_id": str(envelope.get("agent_id") or "").strip(),
        "todo_id": str(todo.get("todo_id") or "").strip(),
    }


def assert_turn_envelope_consumer_version(envelope: Mapping[str, Any]) -> None:
    """Use the typed wire-version gate before any Host consumes this packet."""
    _turn_envelope_result("consumer_version", envelope=dict(envelope))


def turn_envelope_action_signature_document(
    envelope: Mapping[str, Any],
) -> dict[str, Any]:
    return _turn_envelope_result(
        "envelope_signature",
        envelope=dict(envelope),
    )


def quota_action_signature_document(payload: Mapping[str, Any]) -> dict[str, Any]:
    return _turn_envelope_result(
        "quota_signature",
        payload=dict(payload),
    )


def quota_capability_automation_source(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Read checked capability gates before the native quota source is sealed."""
    return _turn_envelope_result("capability_automation_source", payload=dict(payload))


def _turn_settlement_identity(
    operation: str, envelope: Mapping[str, Any], *, turn_instance_id: str | None,
) -> dict[str, Any] | None:
    identity = _turn_envelope_result(operation, envelope=dict(envelope), turn_instance_id=turn_instance_id).get("identity")
    if identity is None:
        return None
    if not isinstance(identity, Mapping):
        raise RuntimeError("TypeScript Turn settlement identity must be an object")
    return dict(identity)


def turn_envelope_replan_settlement_identity(
    envelope: Mapping[str, Any], *, turn_instance_id: str | None,
) -> dict[str, Any] | None:
    return _turn_settlement_identity("replan_settlement_identity", envelope, turn_instance_id=turn_instance_id)


def compose_turn_decision(
    payload: Mapping[str, Any], *, scheduler_execution_context: (
        Mapping[str, Any] | SchedulerExecutionContextResolution | None
    ) = None,
    composed_settlement: bool = False,
    include_vision_detail: bool = False,
    explicit_vision_detail: bool = False,
    include_goal_acceptance_detail: bool = False,
    explicit_goal_acceptance_detail: bool | None = None,
    cli_argv: tuple[str, ...] | list[str] | None = None,
    capture_reference_file: str | None = None,
    cli_registry: str | None = None,
    cli_runtime_root: str | None = None,
) -> dict[str, Any]:
    """Transport complete source facts to the existing typed composition owner."""
    resolution = resolve_scheduler_execution_context(scheduler_execution_context)
    args = render_scheduler_execution_args(scheduler_execution_context=resolution) if resolution.ok and resolution.context is not None else ""
    source = dict(payload)
    result = _turn_envelope_result("compose_complete", payload=source,
        scheduler_execution_args=args, source_edits=True,
        **({"composed_settlement": composed_settlement} if composed_settlement is not False else {}),
        **({"include_vision_detail": True} if include_vision_detail else {}),
        **({"explicit_vision_detail": True} if explicit_vision_detail else {}),
        **({"include_goal_acceptance_detail": True} if include_goal_acceptance_detail else {}),
        **({"explicit_goal_acceptance_detail": explicit_goal_acceptance_detail}
           if explicit_goal_acceptance_detail is not None else {}),
        **({"cli_argv": list(cli_argv)} if cli_argv is not None else {}),
        **({"capture_reference_file": capture_reference_file} if capture_reference_file is not None else {}),
        **({"cli_registry": cli_registry} if cli_registry is not None else {}),
        **({"cli_runtime_root": cli_runtime_root} if cli_runtime_root is not None else {}))
    return _apply_context_projection_changes(source, result)


def attach_complete_turn_context(
    payload: Mapping[str, Any],
    context_additions: Mapping[str, Any],
) -> dict[str, Any]:
    """Seal validated turn-context fields onto an already-composed decision."""
    source = dict(payload)
    additions = dict(context_additions)
    result = _turn_envelope_result(
        "attach_complete_turn_context",
        payload=source,
        context_additions=additions,
        source_edits=True,
    )
    return _apply_context_projection_changes({**source, **additions}, result)


def is_legacy_saved_quota_decision(payload: Mapping[str, Any]) -> bool:
    """Recognize saved raw/v0 carriers that predate complete-source checking."""
    return (
        "contract_binding" not in payload
        and payload.get("schema_version", TURN_ENVELOPE_SCHEMA_VERSION) == TURN_ENVELOPE_SCHEMA_VERSION
    )


def assert_complete_turn_decision(payload: Mapping[str, Any]) -> None:
    """Validate the original contract; keep its host binding and caller-owned bytes."""
    _turn_envelope_result("complete_consumer", payload=dict(payload))


def turn_envelope_scoped_settlement_identity(
    envelope: Mapping[str, Any], *, turn_instance_id: str | None,
) -> dict[str, Any] | None:
    return _turn_settlement_identity("scoped_settlement_identity", envelope, turn_instance_id=turn_instance_id)


def build_turn_envelope(
    payload: Mapping[str, Any],
    *,
    scheduler_execution_context: (
        Mapping[str, Any] | SchedulerExecutionContextResolution | None
    ) = None,
    captured_decision_path: str | None = None,
) -> dict[str, Any]:
    """Project one full quota decision through the canonical TS transaction."""
    resolution = resolve_scheduler_execution_context(scheduler_execution_context)
    scheduler_execution_args: object = ""
    if resolution.ok and resolution.context is not None:
        scheduler_execution_args = render_scheduler_execution_args(
            scheduler_execution_context=resolution,
        )
    # A captured complete contract already records the original host binding.
    # Only transport that value when no caller override was supplied; TS checks
    # its integrity and rejects an explicit conflicting binding.
    if scheduler_execution_context is None and payload.get("schema_version") == COMPLETE_TURN_DECISION_VERSION:
        binding = payload.get("contract_binding")
        scheduler_execution_args = binding.get("scheduler_execution_args") if isinstance(binding, Mapping) else None
    return _turn_envelope_result(
        "build",
        payload=dict(payload),
        scheduler_execution_args=scheduler_execution_args,
        **({"captured_decision_path": captured_decision_path}
           if captured_decision_path is not None else {}),
    )


def bind_turn_decision_capture(
    payload: Mapping[str, Any], envelope: Mapping[str, Any] | None = None, *,
    captured_decision_path: str, turn_instance_id: str, turn_key: str,
    reader_argv: list[str] | None = None,
    complete_host_request: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate and bind original native Turn evidence through the existing TS owner."""
    return _turn_envelope_result(
        "bind_capture", payload=dict(payload),
        **({"complete_host_request": dict(complete_host_request)} if complete_host_request is not None
           else {"envelope": dict(envelope or {})}),
        captured_decision_path=captured_decision_path,
        turn_instance_id=turn_instance_id, turn_key=turn_key,
        **({"reader_argv": reader_argv} if reader_argv is not None else {}),
    )


def project_captured_replan_cli_view(
    payload: dict[str, Any], *, captured_decision_path: str | None = None,
) -> dict[str, Any]:
    """Stage replan reads against the verified capture without rewriting its source."""
    if not isinstance(payload.get("replan_read_path"), str):
        return payload
    result = _turn_envelope_result("replan_cli_view", payload=payload, source_edits=True,
        **({"captured_decision_path": captured_decision_path} if captured_decision_path is not None else {}))
    return _apply_context_projection_changes(payload, result)


def prepare_context_delivery(
    context: Mapping[str, Any], *, scope: Mapping[str, str], capture_id: str,
    baseline: Mapping[str, Any] | None = None,
    retained: Mapping[str, Any] | None = None,
    continuity: Mapping[str, Any] | None = None,
    surface: str = "work_context", native_projection: Mapping[str, Any] | None = None,
    consumed_pointers: Mapping[str, str] | None = None, observe_first_read: bool = False,
    include_initial_read_plan: bool = False,
    include_vision_detail: bool = False,
    include_goal_acceptance_detail: bool = False,
    include_agent_todos_detail: bool = False,
) -> dict[str, Any]:
    """Prepare under the Host's explicit continuity basis, not a model assertion.

    Quota and Turn hosts pass their complete immutable projection (or the shared
    work_context) and its capture id. Surface binding prevents cross-projection reuse.
    Unsupported hosts omit retention and keep complete delivery. A candidate is
    not an ACK. Confirmed input and native delivery assumptions stay distinct.
    """
    source: dict[str, Any] = dict(context=dict(context), scope=dict(scope), capture_id=capture_id, surface=surface,
        baseline=dict(baseline) if baseline is not None else None,
        retained=dict(retained) if retained is not None else None,
        continuity=dict(continuity) if continuity is not None else None)
    if native_projection is not None:
        source["native_projection"] = dict(native_projection)
    if include_initial_read_plan:
        source["include_initial_read_plan"] = True
    if include_vision_detail:
        source["include_vision_detail"] = True
    if include_goal_acceptance_detail:
        source["include_goal_acceptance_detail"] = True
    if include_agent_todos_detail:
        source["include_agent_todos_detail"] = True
    if consumed_pointers is not None:
        source["consumed_pointers"] = dict(consumed_pointers)
        if consumed_pointers and observe_first_read:
            source["observe_first_read"] = True
    result = _turn_envelope_result("context_delivery", **source, source_edits=True)
    transaction = _apply_context_projection_changes(source, result)
    if native_projection is not None:
        delivery = transaction["delivery"]
        if delivery["mode"] == "full" and "context" not in delivery:
            # Preserve the separately owned delivery body for callers.
            delivery["context"] = deepcopy(transaction["context"])
    return transaction


def selection_inbox(decision: Mapping[str, Any], agent_id: str) -> dict[str, Any]:
    """Send only the Quota hook inputs needed for the private, read-only selector."""
    channel = _wire_mapping(_wire_mapping(decision.get("interaction_contract")).get("agent_channel"))
    sources = _wire_mapping(channel.get("work_context")).get("sources")
    if (decision.get("ok") is not True or channel.get("must_attempt") is not True
            or _wire_mapping(decision.get("agent_identity")).get("agent_id") != agent_id
            or not isinstance(sources, list)):
        return {}
    inbox = [source for source in sources if _wire_mapping(source).get("kind") == "operator_inbox"]
    if not inbox:
        return {}
    return _turn_envelope_result("selection_inbox", agent_id=agent_id, sources=inbox,
                                 required_reads=channel.get("required_reads"))


def prepare_progressive_context(context: Mapping[str, Any], *, source_reference: Mapping[str, Any],
                                surface: str = "quota_packet", scope: Mapping[str, Any] | None = None,
                                include_initial_read_plan: bool = False,
                                initial_read: bool = False,
                                include_vision_detail: bool = False,
                                include_goal_acceptance_detail: bool = False,
                                include_agent_todos_detail: bool = False) -> dict[str, Any]:
    """Stateless IO adapter to the same typed presentation owner; no Delta identity."""
    source: dict[str, Any] = dict(
        context=dict(context), native_projection=dict(source_reference), surface=surface,
        **({"scope": dict(scope)} if scope is not None else {}),
        **({"include_initial_read_plan": True} if include_initial_read_plan else {}),
        **({"initial_read": True} if initial_read else {}),
        **({"include_vision_detail": True} if include_vision_detail else {}),
        **({"include_goal_acceptance_detail": True} if include_goal_acceptance_detail else {}),
        **({"include_agent_todos_detail": True} if include_agent_todos_detail else {}),
    )
    result = _turn_envelope_result("progressive_context_delivery", **source, source_edits=True)
    navigation = result.pop("navigation_plan", None)
    prepared = _apply_context_projection_changes(source, result)
    if navigation is not None:
        prepared["navigation_plan"] = navigation
    return prepared


def update_native_context_lifecycle(state: Mapping[str, Any], event: Mapping[str, Any], *,
                                    new_epoch: str, pages: list[dict[str, Any]],
                                    pages_verified: bool = False,
                                    resume_verified: bool = False,
                                    resume_sections: Mapping[str, str] | None = None,
                                    semantic_unit_anchor: Mapping[str, Any] | None = None,
                                    semantic_unit_fold: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Native IO adapter; the shared typed owner reduces continuity assumptions."""
    source = dict(state)
    result = _turn_envelope_result("native_context_lifecycle", state=source, source_edits=True,
        event=dict(event), new_epoch=new_epoch, pages=pages, pages_verified=pages_verified,
        resume_verified=resume_verified, **({"resume_sections": dict(resume_sections)} if resume_sections else {}),
        **({"semantic_unit_anchor": dict(semantic_unit_anchor)} if semantic_unit_anchor is not None else {}),
        **({"semantic_unit_fold": dict(semantic_unit_fold)} if semantic_unit_fold is not None else {}))
    try:
        return _apply_context_projection_changes(source, result)
    except RuntimeError as error:
        # The native hook retires an invalid reduction under the journal lock.
        raise ValueError("Invalid native context journal edits") from error


def restore_context_delivery(
    delivery: Mapping[str, Any], *, baseline: Mapping[str, Any] | None,
    current: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate/reconstruct or return the same-capture full body without effects."""
    source = dict(delivery=dict(delivery), baseline=dict(baseline) if baseline is not None else None,
        current=dict(current))
    result = _turn_envelope_result("context_recovery", **source, source_edits=True)
    return _apply_context_projection_changes(source, result)


def plan_stage_then_swap_prefetch(
    *,
    epoch_prefetch: Any = None,
    fold_baseline: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Plan bounded EpochReset or Todo-fold prefetch via the TypeScript policy."""
    return _turn_envelope_result(
        "stage_then_swap_plan",
        epoch_prefetch=dict(epoch_prefetch) if isinstance(epoch_prefetch, Mapping) else epoch_prefetch,
        **({"fold_baseline": dict(fold_baseline)} if fold_baseline is not None else {}),
    )


def evaluate_epoch_prefetch_swap(
    *,
    epoch_prefetch: Mapping[str, Any],
    context_epoch: str,
    reclaimed_turns: int = 0,
    dropped_failures: int = 0,
    failure_facts: list[str] | tuple[str, ...] = (),
    open_obligations: list[str] | tuple[str, ...] = (),
    source_ref: Mapping[str, str] | None = None,
    exit_code: int | None = None,
    timed_out: bool = False,
    truncated: bool = False,
    raw_bytes_read: int = 0,
    prefetched_output: str = "",
    baseline_bytes: int | None = None,
    baseline_tokens: int | None = None,
    hydrated_tokens: int | None = None,
    tokenizer: Mapping[str, Any] | None = None,
    require_token_gate: bool = False,
    latency_ms: int = 0,
    error_observation: str | None = None,
) -> dict[str, Any]:
    """Evaluate bounded prefetch output and anti-whitewashing receipt via TS."""
    payload: dict[str, Any] = {
        "epoch_prefetch": dict(epoch_prefetch),
        "context_epoch": context_epoch,
        "reclaimed_turns": reclaimed_turns,
        "dropped_failures": dropped_failures,
        "failure_facts": list(failure_facts),
        "open_obligations": list(open_obligations),
        "source_ref": dict(source_ref) if source_ref is not None else None,
        "exit_code": exit_code,
        "timed_out": timed_out,
        "truncated": truncated,
        "raw_bytes_read": raw_bytes_read,
        "prefetched_output": prefetched_output,
        "baseline_bytes": baseline_bytes,
        "latency_ms": latency_ms,
        "require_token_gate": require_token_gate,
    }
    if baseline_tokens is not None:
        payload["baseline_tokens"] = baseline_tokens
    if hydrated_tokens is not None:
        payload["hydrated_tokens"] = hydrated_tokens
    if tokenizer is not None:
        payload["tokenizer"] = dict(tokenizer)
    if error_observation:
        payload["error_observation"] = error_observation
    return _turn_envelope_result("stage_then_swap_evaluate", **payload)


def evaluate_epoch_prefetch_prompt_gate(
    *,
    epoch_prefetch: Mapping[str, Any] | None = None,
    has_inline_exploratory: bool,
    replace_exploratory_context: bool,
    host_input_measurable: bool = True,
    rendered_prompt_baseline_bytes: int | None,
    rendered_prompt_delivered_bytes: int | None,
    rendered_prompt_baseline_tokens: int | None,
    rendered_prompt_delivered_tokens: int | None,
    external_baseline_bytes: int | None = None,
    external_baseline_tokens: int | None = None,
    potential_bytes_saved: int | None = None,
    tokenizer: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Adjudicate EpochReset vs KeepRaw on delivered prompt bytes, tokens, and cold prefill."""
    payload: dict[str, Any] = {
        "has_inline_exploratory": has_inline_exploratory,
        "replace_exploratory_context": replace_exploratory_context,
        "host_input_measurable": host_input_measurable,
        "rendered_prompt_baseline_bytes": rendered_prompt_baseline_bytes,
        "rendered_prompt_delivered_bytes": rendered_prompt_delivered_bytes,
        "rendered_prompt_baseline_tokens": rendered_prompt_baseline_tokens,
        "rendered_prompt_delivered_tokens": rendered_prompt_delivered_tokens,
        "external_baseline_bytes": external_baseline_bytes,
        "external_baseline_tokens": external_baseline_tokens,
        "potential_bytes_saved": potential_bytes_saved,
        "tokenizer": dict(tokenizer) if tokenizer is not None else None,
    }
    if epoch_prefetch is not None:
        payload["epoch_prefetch"] = dict(epoch_prefetch)
    return _turn_envelope_result("stage_then_swap_prompt_gate", **payload)


def compute_quiet_turn_state_digest(
    *,
    goal_id: str,
    agent_id: str,
    route: Mapping[str, Any] | None = None,
    work_contract: Mapping[str, Any] | None = None,
    turn_envelope: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute canonical volatile-free Quiet-Turn state digest and contract eligibility via TS."""
    payload: dict[str, Any] = {
        "goal_id": goal_id,
        "agent_id": agent_id,
        "route": dict(route) if isinstance(route, Mapping) else None,
        "work_contract": dict(work_contract) if isinstance(work_contract, Mapping) else None,
        "turn_envelope": dict(turn_envelope) if isinstance(turn_envelope, Mapping) else None,
    }
    return _turn_envelope_result("quiet_turn_state_digest", **payload)


def evaluate_quiet_turn(
    *,
    enabled: bool = True,
    quiet_noop_allowed: bool = True,
    must_attempt: bool = False,
    state_changed: bool | None = None,
    current_state_digest: str | None = None,
    previous_state_digest: str | None = None,
    work_contract: Mapping[str, Any] | None = None,
    turn_envelope: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate Quiet-Turn zero-tax skip metadata via TS."""
    payload: dict[str, Any] = {
        "enabled": enabled,
        "quiet_noop_allowed": quiet_noop_allowed,
        "must_attempt": must_attempt,
    }
    if state_changed is not None:
        payload["state_changed"] = state_changed
    if current_state_digest is not None:
        payload["current_state_digest"] = current_state_digest
    if previous_state_digest is not None:
        payload["previous_state_digest"] = previous_state_digest
    if work_contract is not None:
        payload["work_contract"] = dict(work_contract)
    if turn_envelope is not None:
        payload["turn_envelope"] = dict(turn_envelope)
    return _turn_envelope_result("quiet_turn_evaluate", **payload)


def record_semantic_unit_anchor(
    *,
    todo_id: str,
    turn_instance_id: str,
    anchor_step_index: int,
    prefix_digest: str,
    context_epoch: str,
    anchor_surface_seq: int | None = None,
    goal_id: str | None = None,
    agent_id: str | None = None,
) -> dict[str, Any]:
    """Bind a Todo semantic-unit anchor to an exact parent KV prefix digest and epoch via TS."""
    payload: dict[str, Any] = {
        "todo_id": todo_id,
        "turn_instance_id": turn_instance_id,
        "anchor_step_index": anchor_step_index,
        "prefix_digest": prefix_digest,
        "context_epoch": context_epoch,
    }
    if anchor_surface_seq is not None:
        payload["anchor_surface_seq"] = anchor_surface_seq
    if goal_id is not None:
        payload["goal_id"] = goal_id
    if agent_id is not None:
        payload["agent_id"] = agent_id
    return _turn_envelope_result("semantic_unit_anchor_record", **payload)


def build_semantic_unit_fold_swap(
    *,
    enabled: bool = False,
    anchor: Mapping[str, Any] | None = None,
    todo_id: str,
    turn_instance_id: str,
    context_epoch: str,
    prefix_digest: str | None = None,
    now_step_index: int | None = None,
    now_surface_seq: int | None = None,
    completion_receipt: Mapping[str, Any] | None = None,
    baseline_tokens: int | None = None,
    replacement_tokens: int | None = None,
    baseline_bytes: int | None = None,
    min_net_savings_tokens: int | None = None,
    cold_prefill_amortization_tokens: int | None = None,
    tokenizer_encoding: str | None = None,
    tokenizer: Mapping[str, Any] | None = None,
    obs_next_cmd: Mapping[str, Any] | None = None,
    surface_prefix_intact: bool = True,
    tool_pairing_valid: bool = True,
    quiescent_boundary: bool = True,
    failure_facts: list[str] | tuple[str, ...] = (),
    open_obligations: list[str] | tuple[str, ...] = (),
    host_id: str | None = None,
    supported_capabilities: list[str] | tuple[str, ...] | None = None,
    iteration_context: str | None = None,
    session_action: str | None = None,
    forced_session_mode: str | None = None,
    surface_op: str | None = None,
    goal_id: str | None = None,
    verifier_gate: Mapping[str, Any] | bool | None = None,
) -> dict[str, Any]:
    """Evaluate a receipt-gated Todo-unit suffix fold swap or fail closed to KeepRaw via TS."""
    payload: dict[str, Any] = {
        "enabled": enabled,
        "anchor": dict(anchor) if anchor is not None else None,
        "todo_id": todo_id,
        "turn_instance_id": turn_instance_id,
        "context_epoch": context_epoch,
        "prefix_digest": prefix_digest,
        "now_step_index": now_step_index,
        "completion_receipt": dict(completion_receipt) if completion_receipt is not None else None,
        "baseline_tokens": baseline_tokens,
        "replacement_tokens": replacement_tokens,
        "baseline_bytes": baseline_bytes,
        "tokenizer": dict(tokenizer) if tokenizer is not None else None,
        "obs_next_cmd": dict(obs_next_cmd) if obs_next_cmd is not None else None,
        "surface_prefix_intact": surface_prefix_intact,
        "tool_pairing_valid": tool_pairing_valid,
        "quiescent_boundary": quiescent_boundary,
        "failure_facts": list(failure_facts),
        "open_obligations": list(open_obligations),
    }
    if now_surface_seq is not None:
        payload["now_surface_seq"] = now_surface_seq
    if min_net_savings_tokens is not None:
        payload["min_net_savings_tokens"] = min_net_savings_tokens
    if cold_prefill_amortization_tokens is not None:
        payload["cold_prefill_amortization_tokens"] = cold_prefill_amortization_tokens
    if tokenizer_encoding is not None:
        payload["tokenizer_encoding"] = tokenizer_encoding
    if host_id is not None:
        payload["host_id"] = host_id
    if supported_capabilities is not None:
        payload["supported_capabilities"] = list(supported_capabilities)
    if iteration_context is not None:
        payload["iteration_context"] = iteration_context
    if session_action is not None:
        payload["session_action"] = session_action
    if forced_session_mode is not None:
        payload["forced_session_mode"] = forced_session_mode
    if surface_op is not None:
        payload["surface_op"] = surface_op
    if goal_id is not None:
        payload["goal_id"] = goal_id
    if verifier_gate is not None:
        payload["verifier_gate"] = dict(verifier_gate) if isinstance(verifier_gate, Mapping) else verifier_gate
    return _turn_envelope_result("semantic_unit_fold_swap", **payload)


def decode_semantic_unit_fold_option(options: Mapping[str, Any] | None) -> dict[str, Any]:
    """Decode canonical top-level opt-in semantic_unit_fold option via TS."""
    return _turn_envelope_result(
        "semantic_unit_fold_decode_option",
        options=dict(options) if isinstance(options, Mapping) else {},
    )


def plan_next_turn_semantic_unit_fold_projection(**kwargs: Any) -> dict[str, Any]:
    """Compute Turn 2 semantic-unit fold projection or KeepRaw rollback via TS."""
    return _turn_envelope_result("semantic_unit_fold_plan_projection", **kwargs)


def resolve_semantic_unit_turn_scope(**kwargs: Any) -> dict[str, Any]:
    """Resolve Todo settlement scope, completion record, and replay key via TS."""
    return _turn_envelope_result("semantic_unit_fold_resolve_scope", **kwargs)


def build_settlement_fold_eval_request(**kwargs: Any) -> dict[str, Any]:
    """Build verified settlement fold request and covered exploratory digests via TS."""
    return _turn_envelope_result("semantic_unit_fold_build_settlement", **kwargs)


def compute_semantic_unit_prefix_digest(**kwargs: Any) -> dict[str, Any]:
    """Compute deterministic parent prefix digest via TS."""
    return _turn_envelope_result("semantic_unit_fold_prefix_digest", **kwargs)


def partition_semantic_unit_exploratory(**kwargs: Any) -> dict[str, Any]:
    """Partition exploratory context bound to folded Todo via TS."""
    return _turn_envelope_result("semantic_unit_fold_partition_exploratory", **kwargs)


def strip_semantic_unit_fold_wire(**kwargs: Any) -> dict[str, Any]:
    """Strip internal semantic_unit_fold telemetry/text fields before wire delivery via TS."""
    return _turn_envelope_result("semantic_unit_fold_wire_strip", **kwargs)


def compute_covered_exploratory_digests(**kwargs: Any) -> dict[str, Any]:
    """Compute ordered SHA-256 digests for covered exploratory span via TS."""
    return _turn_envelope_result("semantic_unit_fold_covered_digests", **kwargs)


def parse_context_strategy_proposal(
    *,
    proposal_json: Any = None,
) -> dict[str, Any]:
    """Parse and validate an optional piggybacked Agent context-strategy proposal via TS."""
    return _turn_envelope_result(
        "context_strategy_parse_proposal",
        proposal_json=proposal_json,
    )


def resolve_host_context_strategy_execution(
    *,
    proposed_operator: str,
    boundary_kind: str = "active_hypothesis",
    host_id: str,
    supported_capabilities: list[str] | tuple[str, ...] = (),
    forced_session_mode: str = "dynamic",
) -> dict[str, Any]:
    """Map an Agent-proposed context operator onto physical HostCapabilities via TS."""
    return _turn_envelope_result(
        "context_strategy_host_execution",
        proposed_operator=proposed_operator,
        boundary_kind=boundary_kind,
        host_id=host_id,
        supported_capabilities=list(supported_capabilities),
        forced_session_mode=forced_session_mode,
    )


def adjudicate_context_strategy_adoption(
    *,
    proposal_json: Any,
    host_id: str,
    supported_capabilities: list[str] | tuple[str, ...] = (),
    forced_session_mode: str = "dynamic",
    context_epoch: str,
    next_context_epoch: str | None = None,
    result_kind: str,
    turn_settled: bool,
    turn_summary: str = "",
    core_failure_facts: list[str] | tuple[str, ...] = (),
    core_open_obligations: list[str] | tuple[str, ...] = (),
    source_ref: Mapping[str, str] | None = None,
    prefetch_probe: Mapping[str, Any] | None = None,
    baseline_history_tokens: int | None = None,
    replacement_tokens: int | None = None,
    parent_prefix_tokens: int = 0,
    policy: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Adjudicate Agent proposal x HostCapabilities x Core token/obligation gates via TS."""
    payload: dict[str, Any] = {
        "proposal_json": proposal_json,
        "host_id": host_id,
        "supported_capabilities": list(supported_capabilities),
        "forced_session_mode": forced_session_mode,
        "context_epoch": context_epoch,
        "result_kind": result_kind,
        "turn_settled": turn_settled,
        "turn_summary": turn_summary,
        "core_failure_facts": list(core_failure_facts),
        "core_open_obligations": list(core_open_obligations),
        "source_ref": dict(source_ref) if source_ref is not None else None,
        "prefetch_probe": dict(prefetch_probe) if prefetch_probe is not None else None,
        "baseline_history_tokens": baseline_history_tokens,
        "replacement_tokens": replacement_tokens,
        "parent_prefix_tokens": parent_prefix_tokens,
        "policy": dict(policy) if policy is not None else {},
    }
    if next_context_epoch is not None:
        payload["next_context_epoch"] = next_context_epoch
    return _turn_envelope_result("context_strategy_adjudicate", **payload)


def normalize_external_verifier_scope_receipt(
    *,
    identity: Mapping[str, Any],
    provider_result: Mapping[str, Any],
    evidence_refs: Mapping[str, Any],
    falsification_refs: list[str] | tuple[str, ...] = (),
) -> dict[str, Any]:
    """Normalize an external Domain Operator verdict into a VerifiedScopeIdentity-bound receipt via TS."""
    return _turn_envelope_result(
        "verifier_scope_receipt_normalize",
        identity=dict(identity),
        provider_result=dict(provider_result),
        evidence_refs=dict(evidence_refs),
        falsification_refs=list(falsification_refs),
    )


def evaluate_semantic_unit_verifier_gate(
    *,
    verifier_gate: Mapping[str, Any] | bool | None,
    todo_id: str,
    context_epoch: str,
    goal_id: str | None = None,
    has_open_obligations: bool = False,
) -> dict[str, Any]:
    """Evaluate the Verifier Tree close gate via the single TS control-plane owner."""
    payload: dict[str, Any] = {
        "verifier_gate": dict(verifier_gate) if isinstance(verifier_gate, Mapping) else verifier_gate,
        "todo_id": todo_id,
        "context_epoch": context_epoch,
        "has_open_obligations": bool(has_open_obligations),
    }
    if goal_id is not None:
        payload["goal_id"] = goal_id
    return _turn_envelope_result("verifier_fold_gate_evaluate", **payload)


def work_lane_obligation_id_for_decision(decision: Mapping[str, Any]) -> str | None:
    """Derive the canonical work-lane obligation id through the single TS owner."""
    result = _turn_envelope_result("work_lane_obligation_id", decision=dict(decision))
    value = result.get("work_lane_obligation_id")
    return value if isinstance(value, str) and value else None


def validate_replayed_semantic_unit_verifier_gate(
    *,
    cached_fold: Mapping[str, Any],
    verifier_gate: Mapping[str, Any] | bool | None,
    todo_id: str,
    context_epoch: str,
    goal_id: str | None = None,
    has_open_obligations: bool = False,
    mode: str = "same_scope_replay",
) -> dict[str, Any]:
    """Validate a cached FoldToReceipt against the current verifier_gate via the single TS owner."""
    payload: dict[str, Any] = {
        "cached_fold": dict(cached_fold),
        "verifier_gate": dict(verifier_gate) if isinstance(verifier_gate, Mapping) else verifier_gate,
        "todo_id": todo_id,
        "context_epoch": context_epoch,
        "has_open_obligations": bool(has_open_obligations),
        "mode": mode,
    }
    if goal_id is not None:
        payload["goal_id"] = goal_id
    return _turn_envelope_result("verifier_fold_replay_validate", **payload)
