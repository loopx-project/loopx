"""Host receipt normalization and parent-child topology reconciliation."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence

from ..effect_runtime import EffectRuntimeRejected, effect_runtime_projection_result
from . import subagent_execution_contracts
from .subagent_execution_contracts import _RECEIPT_FIELDS, _mapping

_SUBAGENT_RECONCILIATION_METHOD = "turn_driver.subagent_reconciliation.evaluate"
_SUBAGENT_RECONCILIATION_REQUEST_SCHEMA = (
    "turn_driver_subagent_reconciliation_request_v0"
)
_REF_SCALAR_FIELDS = (
    "bundle_id",
    "lane_id",
    "goal_id",
    "todo_id",
    "runtime_id",
    "worker_ref",
    "source_state_ref",
    "task_packet_digest",
    "workspace_ref",
)


def _to_wire_json(value: object) -> object:
    if isinstance(value, Mapping):
        return {str(k): _to_wire_json(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_to_wire_json(item) for item in value]
    if isinstance(value, tuple):
        return [_to_wire_json(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _validate_receipt_public_safety(
    raw_receipt: Mapping[str, object],
    *,
    index: int,
) -> None:
    prefix = f"child_execution_receipts[{index}]"
    for key in _REF_SCALAR_FIELDS:
        val = raw_receipt.get(key)
        if isinstance(val, str):
            text = val.strip()
            if text:
                subagent_execution_contracts.validate_public_safe_value(
                    text, path=f"{prefix}.{key}"
                )
    for list_key in ("effect_classes", "evidence_refs"):
        items = raw_receipt.get(list_key)
        if isinstance(items, list):
            for item in items:
                if isinstance(item, str):
                    text = item.strip()
                    if text:
                        subagent_execution_contracts.validate_public_safe_value(
                            text, path=f"{prefix}.{list_key}[]"
                        )


def normalize_subagent_host_execution_receipts(
    value: object,
) -> list[dict[str, object]]:
    """Validate and normalize host-reported child execution receipts."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("child_execution_receipts must be a list")
    wire_items = [
        {str(k): _to_wire_json(v) for k, v in item.items()}
        if isinstance(item, Mapping)
        else _to_wire_json(item)
        for item in value
    ]
    try:
        response = effect_runtime_projection_result(
            _SUBAGENT_RECONCILIATION_METHOD,
            {
                "schema_version": _SUBAGENT_RECONCILIATION_REQUEST_SCHEMA,
                "operation": "normalize_receipts",
                "value": wire_items,
            },
        )
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from None
    raw_receipts = response.get("receipts")
    if not isinstance(raw_receipts, list):
        raise RuntimeError(
            "turn_driver.subagent_reconciliation.evaluate(normalize_receipts) returned non-list"
        )
    receipts = [dict(item) for item in raw_receipts if isinstance(item, Mapping)]
    for index, raw_item in enumerate(value):
        if isinstance(raw_item, Mapping):
            _validate_receipt_public_safety(raw_item, index=index)
    return receipts


def _mapping_list(raw: object) -> list[Mapping[str, object]]:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return []
    return [row for row in raw if isinstance(row, Mapping)]


def _compact_wire_lane(lane: Mapping[str, object]) -> dict[str, object]:
    raw_allowed = lane.get("allowed_effect_classes")
    allowed_effects = (
        [_to_wire_json(item) for item in raw_allowed]
        if isinstance(raw_allowed, Iterable)
        and not isinstance(raw_allowed, (str, bytes))
        else []
    )
    task_packet = _mapping(lane.get("task_packet"))
    expected_context_mode = _mapping(task_packet.get("context")).get("mode")
    raw_fallbacks = _mapping(task_packet.get("guard")).get("fallback_actions")
    fallback_actions = (
        [_to_wire_json(item) for item in raw_fallbacks]
        if isinstance(raw_fallbacks, Sequence)
        and not isinstance(raw_fallbacks, (str, bytes))
        else []
    )
    return {
        "lane_id": _to_wire_json(lane.get("lane_id")),
        "todo_id": _to_wire_json(lane.get("todo_id")),
        "execution_kind": _to_wire_json(lane.get("execution_kind")),
        "task_packet_digest": _to_wire_json(lane.get("task_packet_digest")),
        "expected_context_mode": _to_wire_json(expected_context_mode),
        "allowed_effect_classes": allowed_effects,
        "workspace_requirement": _to_wire_json(lane.get("workspace_requirement")),
        "workspace_ref": _to_wire_json(lane.get("workspace_ref")),
        "fallback_actions": fallback_actions,
    }


def _compact_wire_receipt(receipt: Mapping[str, object]) -> dict[str, object]:
    return {
        field: _to_wire_json(receipt[field])
        for field in _RECEIPT_FIELDS
        if field in receipt
    }


def _lane_reason_codes(
    *,
    topology: Mapping[str, object],
    lane: Mapping[str, object],
    receipt: Mapping[str, object],
    duplicate_count: int,
) -> list[str]:
    response = effect_runtime_projection_result(
        _SUBAGENT_RECONCILIATION_METHOD,
        {
            "schema_version": _SUBAGENT_RECONCILIATION_REQUEST_SCHEMA,
            "operation": "lane_reason_codes",
            "topology": {
                "bundle_id": _to_wire_json(topology.get("bundle_id")),
                "goal_id": _to_wire_json(topology.get("goal_id")),
                "source_state_ref": _to_wire_json(topology.get("source_state_ref")),
            },
            "lane": _compact_wire_lane(lane),
            "receipt": _compact_wire_receipt(receipt),
            "duplicate_count": duplicate_count,
        },
    )
    raw = response.get("reason_codes")
    return [str(x) for x in raw] if isinstance(raw, list) else []


def _lane_status(
    receipt: Mapping[str, object] | None,
    *,
    reason_codes: Sequence[str],
) -> str:
    response = effect_runtime_projection_result(
        _SUBAGENT_RECONCILIATION_METHOD,
        {
            "schema_version": _SUBAGENT_RECONCILIATION_REQUEST_SCHEMA,
            "operation": "lane_status",
            "receipt": _compact_wire_receipt(receipt) if receipt is not None else None,
            "reason_codes": list(reason_codes),
        },
    )
    return str(response.get("status") or "")


def _lane_reconciliation(
    *,
    topology: Mapping[str, object],
    lane: Mapping[str, object],
    observed: Sequence[Mapping[str, object]],
) -> tuple[dict[str, object], list[dict[str, object]]]:
    response = effect_runtime_projection_result(
        _SUBAGENT_RECONCILIATION_METHOD,
        {
            "schema_version": _SUBAGENT_RECONCILIATION_REQUEST_SCHEMA,
            "operation": "lane_reconciliation",
            "topology": {
                "bundle_id": _to_wire_json(topology.get("bundle_id")),
                "goal_id": _to_wire_json(topology.get("goal_id")),
                "source_state_ref": _to_wire_json(topology.get("source_state_ref")),
            },
            "lane": _compact_wire_lane(lane),
            "observed": [_compact_wire_receipt(item) for item in observed],
        },
    )
    result = response.get("result")
    duplicates = response.get("duplicates")
    if not isinstance(result, dict) or not isinstance(duplicates, list):
        raise RuntimeError(
            "turn_driver.subagent_reconciliation.evaluate(lane_reconciliation) returned invalid shape"
        )
    return dict(result), [dict(item) for item in duplicates if isinstance(item, Mapping)]


def _orphaned_receipt_projection(
    receipt: Mapping[str, object],
    *,
    unadmitted: bool,
) -> dict[str, object]:
    response = effect_runtime_projection_result(
        _SUBAGENT_RECONCILIATION_METHOD,
        {
            "schema_version": _SUBAGENT_RECONCILIATION_REQUEST_SCHEMA,
            "operation": "orphaned_receipt",
            "receipt": _compact_wire_receipt(receipt),
            "unadmitted": unadmitted,
        },
    )
    projection = response.get("projection")
    if not isinstance(projection, dict):
        raise RuntimeError(
            "turn_driver.subagent_reconciliation.evaluate(orphaned_receipt) returned non-object"
        )
    return dict(projection)


def reconcile_subagent_execution(
    topology: Mapping[str, object] | None,
    receipts: Sequence[Mapping[str, object]],
) -> dict[str, object] | None:
    """Reconcile planned topology lanes against normalized child execution receipts."""
    if not topology and not receipts:
        return None
    topology_map: Mapping[str, object] = topology or {}
    wire_topology = {
        "bundle_id": _to_wire_json(topology_map.get("bundle_id")),
        "goal_id": _to_wire_json(topology_map.get("goal_id")),
        "source_state_ref": _to_wire_json(topology_map.get("source_state_ref")),
        "lanes": [
            _compact_wire_lane(lane)
            for lane in _mapping_list(topology_map.get("lanes"))
        ],
        "pre_spawn_rejections": [
            _to_wire_json(item)
            for item in _mapping_list(topology_map.get("pre_spawn_rejections"))
        ],
    }
    response = effect_runtime_projection_result(
        _SUBAGENT_RECONCILIATION_METHOD,
        {
            "schema_version": _SUBAGENT_RECONCILIATION_REQUEST_SCHEMA,
            "operation": "reconcile",
            "topology_present": bool(topology),
            "topology": wire_topology,
            "receipts": [_compact_wire_receipt(receipt) for receipt in receipts],
        },
    )
    reconciliation = response.get("reconciliation")
    if reconciliation is None:
        return None
    if not isinstance(reconciliation, dict):
        raise RuntimeError(
            "turn_driver.subagent_reconciliation.evaluate(reconcile) returned non-object"
        )
    return reconciliation
