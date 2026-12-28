"""Pure signal compaction and machine-signal classification facade for ``loopx diagnose``.

Signal compaction, scoped contract-health isolation, machine-signal
classification, scheduler-hint summarization, and goal overview projection are
single-owned by ``diagnose_projection_policy.ts`` under
``status.diagnose_projection.project``.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from enum import Enum

from ..effect_runtime import effect_runtime_projection_result
from ..goals.contract_health import CONTRACT_ERROR_DIAGNOSTIC_SCHEMA_VERSION

SYNTHETIC_CONTRACT_GOAL_ID = "loopx-contract"

_POLICY_METHOD = "status.diagnose_projection.project"
_REQUEST_SCHEMA = "diagnose_projection_policy_request_v0"
_RESULT_SCHEMA = "diagnose_projection_policy_result_v0"


def _as_mapping(value: object) -> Mapping[str, object]:
    return value if isinstance(value, Mapping) else {}


def _as_items(value: object) -> Sequence[object]:
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return value
    return ()


def _wire_json(value: object) -> object:
    value_type = type(value)
    if value_type is str or value_type is int or value_type is bool or value is None:
        return value
    if value_type is float:
        return value if math.isfinite(value) else str(value)
    if value_type is dict:
        return {
            key if type(key) is str else str(key): _wire_json(entry)
            for key, entry in value.items()
        }
    if value_type is list or value_type is tuple:
        return [_wire_json(entry) for entry in value]
    if isinstance(value, Mapping):
        return {str(key): _wire_json(entry) for key, entry in value.items()}
    if isinstance(value, (list, tuple)):
        return [_wire_json(entry) for entry in value]
    if isinstance(value, (set, frozenset)):
        items = [_wire_json(entry) for entry in value]
        return sorted(items, key=lambda item: (type(item).__name__, str(item)))
    raw = value.value if isinstance(value, Enum) else value
    if raw is None or isinstance(raw, (bool, int, float, str)):
        return str(raw) if isinstance(raw, float) and not math.isfinite(raw) else raw
    return str(raw)


def _invoke_policy(operation: str, payload: dict[str, object]) -> dict[str, object]:
    response = effect_runtime_projection_result(
        _POLICY_METHOD,
        {"schema_version": _REQUEST_SCHEMA, "operation": operation, **payload},
    )
    if not isinstance(response, dict) or response.get("schema_version") != _RESULT_SCHEMA:
        raise RuntimeError("Invalid TypeScript diagnose projection policy response")
    return response


def _synthetic_contract_mask(items: Sequence[Mapping[str, object]]) -> list[bool]:
    """Classify a page in order without transmitting the embedded Quota or Todo data."""
    if not items:
        return []
    identities = [{"goal_id": item.get("goal_id"), "source": item.get("source")} for item in items]
    mask = _invoke_policy("synthetic_contract_mask", {"items": _wire_json(identities)}).get("synthetic")
    if not isinstance(mask, list) or len(mask) != len(items) or not all(isinstance(flag, bool) for flag in mask):
        raise RuntimeError("Invalid TypeScript synthetic_contract_mask response")
    return mask


def plan_diagnosis(status: Mapping[str, object], goal_id: str | None, limit: int, signal_limit: int) -> dict:
    result = _invoke_policy("plan_diagnosis", {
        "status_payload": _wire_json(status), "goal_id": goal_id, "limit": limit,
        "signal_limit": signal_limit,
        "contract_error_diagnostic_schema_version": CONTRACT_ERROR_DIAGNOSTIC_SCHEMA_VERSION,
    })
    targets = result.get("targets")
    if not isinstance(targets, list) or not all(
        isinstance(t, dict) and isinstance(t.get("goal_id"), str)
        and isinstance(t.get("synthetic"), bool) and isinstance(t.get("unregistered"), bool)
        for t in targets
    ):
        raise RuntimeError("Invalid diagnosis targets")
    return result


def project_goals(status_ok: object, failed_goals: object, rows: Sequence[Mapping[str, object]]) -> tuple[list[dict], dict]:
    # Carry opaque host contracts through unchanged. Neither is a diagnosis input.
    passthrough = []
    inputs = []
    for row in rows:
        quota = dict(_as_mapping(row["quota"]))
        passthrough.append({
            field: dict(_as_mapping(quota.pop(field, None)))
            for field in ("work_lane_contract", "goal_boundary")
        })
        inputs.append({**row, "quota": quota})
    result = _invoke_policy("project_goals", {
        "status_ok": _wire_json(status_ok), "failed_goals": failed_goals, "rows": _wire_json(inputs),
    })
    packets = result.get("packets")
    overview = result.get("selected_overview_contract")
    if (not isinstance(packets, list) or len(packets) != len(rows)
            or not all(isinstance(p, dict) for p in packets) or not isinstance(overview, dict)):
        raise RuntimeError("Invalid diagnosis projection")
    for packet, contracts in zip(packets, passthrough, strict=True):
        packet.update(contracts)
    return packets, overview
