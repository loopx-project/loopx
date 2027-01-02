"""Coordinator-child execution topology projection and host result wiring."""

from __future__ import annotations

from collections.abc import Mapping, MutableMapping, Sequence
from typing import Protocol, cast

from ..agent_context import envelope_agent_context
from ..effect_runtime import effect_runtime_projection_result
from .subagent_execution_contracts import (
    CHILD_CONTEXT_INHERITANCE as CHILD_CONTEXT_INHERITANCE,
    CHILD_CONTEXT_MODES as CHILD_CONTEXT_MODES,
    CHILD_EXECUTION_GUARD_SCHEMA_VERSION as CHILD_EXECUTION_GUARD_SCHEMA_VERSION,
    CHILD_EXECUTION_REJECTION_SCHEMA_VERSION as CHILD_EXECUTION_REJECTION_SCHEMA_VERSION,
    CHILD_EXECUTION_TASK_PACKET_SCHEMA_VERSION as CHILD_EXECUTION_TASK_PACKET_SCHEMA_VERSION,
    CHILD_FALLBACK_ACTIONS as CHILD_FALLBACK_ACTIONS,
    EXECUTION_KINDS as EXECUTION_KINDS,
    HOST_RESULT_FIELDS as HOST_RESULT_FIELDS,
    KNOWN_EFFECT_CLASSES as KNOWN_EFFECT_CLASSES,
    MAX_CHILD_EXECUTION_RECEIPTS as MAX_CHILD_EXECUTION_RECEIPTS,
    MAX_EFFECT_CLASSES as MAX_EFFECT_CLASSES,
    MAX_EVIDENCE_REFS as MAX_EVIDENCE_REFS,
    OPAQUE_REF_PATTERN as OPAQUE_REF_PATTERN,
    RECEIPT_STATUSES as RECEIPT_STATUSES,
    SUBAGENT_CONTROL_PLANE_RECONCILIATION_SCHEMA_VERSION as SUBAGENT_CONTROL_PLANE_RECONCILIATION_SCHEMA_VERSION,
    SUBAGENT_EXECUTION_TOPOLOGY_SCHEMA_VERSION as SUBAGENT_EXECUTION_TOPOLOGY_SCHEMA_VERSION,
    SUBAGENT_HOST_EXECUTION_RECEIPT_SCHEMA_VERSION as SUBAGENT_HOST_EXECUTION_RECEIPT_SCHEMA_VERSION,
    ChildExecutionLane as ChildExecutionLane,
    ChildExecutionReceiptsSchema as ChildExecutionReceiptsSchema,
    ChildExecutionTopologyError as ChildExecutionTopologyError,
    ChildReceiptItemSchema as ChildReceiptItemSchema,
    _OPAQUE_REF as _OPAQUE_REF,
    _RECEIPT_FIELDS as _RECEIPT_FIELDS,
    _child_context_contract as _child_context_contract,
    _child_execution_lane as _child_execution_lane,
    _child_guard_policy as _child_guard_policy,
    _child_pre_spawn_rejection,
    _child_task_packet as _child_task_packet,
    _digest as _digest,
    _mapping,
    _opaque_ref as _opaque_ref,
    _opaque_refs as _opaque_refs,
    _required_text as _required_text,
    _sha256_ref as _sha256_ref,
    child_execution_receipts_json_schema as child_execution_receipts_json_schema,
    subagent_bundle_id as subagent_bundle_id,
    subagent_lane_id as subagent_lane_id,
)
from .subagent_execution_reconciliation import (
    _lane_reason_codes as _lane_reason_codes,
    _lane_reconciliation as _lane_reconciliation,
    _lane_status as _lane_status,
    _orphaned_receipt_projection as _orphaned_receipt_projection,
    normalize_subagent_host_execution_receipts as normalize_subagent_host_execution_receipts,
    reconcile_subagent_execution as reconcile_subagent_execution,
)

_SUBAGENT_TOPOLOGY_METHOD = "turn_driver.subagent_topology.project"
_SUBAGENT_TOPOLOGY_REQUEST_SCHEMA = "turn_driver_subagent_topology_request_v0"


class _EnvelopeAgentContextFn(Protocol):
    def __call__(
        self,
        envelope: Mapping[str, object],
        *,
        phase: str,
        observations: Mapping[str, object] | None = None,
    ) -> dict[str, object] | None: ...


def subagent_execution_topology(
    plan: Mapping[str, object],
) -> Mapping[str, object] | None:
    """Return the plan's subagent_execution_topology mapping when present."""
    topology = plan.get("subagent_execution_topology")
    return topology if isinstance(topology, Mapping) else None


def subagent_host_result_fields(plan: Mapping[str, object]) -> frozenset[str]:
    """Return additional host-result fields admitted when subagent topology is present."""
    return (
        HOST_RESULT_FIELDS
        if subagent_execution_topology(plan) is not None
        else frozenset()
    )


def build_subagent_execution_topology(
    *,
    turn_envelope: Mapping[str, object],
    child_operations: Sequence[Mapping[str, object]],
    turn_key: str,
    source_state_ref: str,
) -> dict[str, object] | None:
    """Build bounded coordinator-child execution topology for adaptive turns."""
    if not child_operations:
        return None
    orchestration = _mapping(turn_envelope.get("task_orchestration_contract"))
    if (
        orchestration.get("schema_version") != "task_orchestration_contract_v2"
        or orchestration.get("mode") != "adaptive"
    ):
        return None
    normalized_source_state_ref = _opaque_ref(
        source_state_ref,
        field="topology.source_state_ref",
    )
    goal_id = _opaque_ref(
        turn_envelope.get("goal_id"),
        field="topology.goal_id",
    )
    coordinator_agent_id = _opaque_ref(
        orchestration.get("coordinator_agent_id") or turn_envelope.get("agent_id"),
        field="topology.coordinator_agent_id",
    )
    assert normalized_source_state_ref is not None
    assert goal_id is not None
    assert coordinator_agent_id is not None
    bundle_id = subagent_bundle_id(turn_key=turn_key)
    configured_max_children = orchestration.get("max_children")

    candidates: list[dict[str, object]] = []
    for operation in child_operations:
        capacity_rejection = _child_pre_spawn_rejection(
            operation,
            reason_code="child_capacity_exceeded",
        )
        lane: dict[str, object] | None = None
        incomplete_rejection: dict[str, object] | None = None
        try:
            lane = cast(
                dict[str, object],
                _child_execution_lane(
                    operation,
                    bundle_id=bundle_id,
                    source_state_ref=normalized_source_state_ref,
                ),
            )
        except (ChildExecutionTopologyError, ValueError):
            incomplete_rejection = _child_pre_spawn_rejection(
                operation,
                reason_code="child_task_packet_incomplete",
            )
        candidates.append(
            {
                "lane": lane,
                "incomplete_rejection": incomplete_rejection,
                "capacity_rejection": capacity_rejection,
            }
        )

    response = effect_runtime_projection_result(
        _SUBAGENT_TOPOLOGY_METHOD,
        {
            "schema_version": _SUBAGENT_TOPOLOGY_REQUEST_SCHEMA,
            "operation": "build_topology",
            "goal_id": goal_id,
            "bundle_id": bundle_id,
            "coordinator_agent_id": coordinator_agent_id,
            "source_state_ref": normalized_source_state_ref,
            "configured_max_children": (
                configured_max_children
                if isinstance(configured_max_children, int)
                and not isinstance(configured_max_children, bool)
                else None
            ),
            "candidates": candidates,
        },
    )
    topology = response.get("topology")
    if not isinstance(topology, dict):
        raise RuntimeError(
            "turn_driver.subagent_topology.project(build_topology) returned non-object topology"
        )
    return cast(dict[str, object], topology)


def bind_child_operations_to_topology(
    child_operations: Sequence[Mapping[str, object]],
    topology: Mapping[str, object] | None,
) -> list[dict[str, object]]:
    """Bind child operations to their admitted topology lanes."""
    if not topology:
        return [dict(operation) for operation in child_operations]
    if not child_operations:
        return []
    wire_topology: dict[str, object] = {
        "bundle_id": topology.get("bundle_id"),
        "source_state_ref": topology.get("source_state_ref"),
        "lanes": (
            [dict(lane) for lane in raw_lanes if isinstance(lane, Mapping)]
            if isinstance((raw_lanes := topology.get("lanes")), Sequence)
            and not isinstance(raw_lanes, (str, bytes))
            else []
        ),
    }
    response = effect_runtime_projection_result(
        _SUBAGENT_TOPOLOGY_METHOD,
        {
            "schema_version": _SUBAGENT_TOPOLOGY_REQUEST_SCHEMA,
            "operation": "bind_child_operations",
            "child_operations": [dict(op) for op in child_operations],
            "topology": wire_topology,
        },
    )
    bound = response.get("bound_operations")
    if not isinstance(bound, list):
        raise RuntimeError(
            "turn_driver.subagent_topology.project(bind_child_operations) returned non-list"
        )
    return cast(list[dict[str, object]], bound)


def subagent_host_request_projection(
    plan: Mapping[str, object],
) -> dict[str, object]:
    """Project delegation context, child operations, and topology for host request."""
    wire_plan: dict[str, object] = {}
    context = plan.get("delegation_context")
    if isinstance(context, Mapping):
        wire_plan["delegation_context"] = dict(context)
    child_operations = plan.get("child_operations")
    if isinstance(child_operations, list) and child_operations:
        wire_plan["child_operations"] = child_operations
    topology = plan.get("subagent_execution_topology")
    if isinstance(topology, Mapping):
        wire_plan["subagent_execution_topology"] = dict(topology)
    if not wire_plan:
        return {}
    response = effect_runtime_projection_result(
        _SUBAGENT_TOPOLOGY_METHOD,
        {
            "schema_version": _SUBAGENT_TOPOLOGY_REQUEST_SCHEMA,
            "operation": "host_request_projection",
            "plan": wire_plan,
        },
    )
    projection = response.get("projection")
    if not isinstance(projection, dict):
        raise RuntimeError(
            "turn_driver.subagent_topology.project(host_request_projection) returned non-object"
        )
    return cast(dict[str, object], projection)


def observe_subagent_host_result(
    plan: Mapping[str, object],
    result: Mapping[str, object],
    normalized: MutableMapping[str, object],
    errors: list[str],
) -> None:
    """Normalize child execution receipts and attach reconciliation onto host result."""
    try:
        receipts = normalize_subagent_host_execution_receipts(
            result.get("child_execution_receipts")
        )
    except ValueError as exc:
        errors.append(str(exc))
        receipts = []
    raw_topology = plan.get("subagent_execution_topology")
    topology = raw_topology if isinstance(raw_topology, Mapping) else None
    if receipts:
        normalized["child_execution_receipts"] = receipts
    reconciliation = reconcile_subagent_execution(topology, receipts)
    if reconciliation is not None:
        normalized["subagent_reconciliation"] = reconciliation
        from ..quota.turn_envelope import read_turn_plan_work

        raw_counts = reconciliation["counts"]
        observations: dict[str, object] = {"reconciliation_counts": raw_counts}
        envelope_fn: _EnvelopeAgentContextFn = envelope_agent_context
        context = envelope_fn(
            read_turn_plan_work(plan),
            phase="after_delegate_result",
            observations=observations,
        )
        if context is not None:
            normalized["agent_context"] = context


def subagent_execution_payload_projection(
    journal: Mapping[str, object],
) -> dict[str, object]:
    """Extract subagent reconciliation and post-delegation agent context from journal."""
    host_result = _mapping(journal.get("host_result"))
    reconciliation = host_result.get("subagent_reconciliation")
    if not isinstance(reconciliation, Mapping):
        return {}
    wire_host_result: dict[str, object] = {
        "subagent_reconciliation": dict(reconciliation),
    }
    context = host_result.get("agent_context")
    if isinstance(context, Mapping):
        wire_host_result["agent_context"] = dict(context)
    response = effect_runtime_projection_result(
        _SUBAGENT_TOPOLOGY_METHOD,
        {
            "schema_version": _SUBAGENT_TOPOLOGY_REQUEST_SCHEMA,
            "operation": "execution_payload_projection",
            "host_result": wire_host_result,
        },
    )
    projection = response.get("projection")
    if not isinstance(projection, dict):
        raise RuntimeError(
            "turn_driver.subagent_topology.project(execution_payload_projection) returned non-object"
        )
    return cast(dict[str, object], projection)
