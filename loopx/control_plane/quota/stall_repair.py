from __future__ import annotations

from collections.abc import Mapping
from enum import Enum
from pathlib import Path
from typing import Any, cast

from .. import compact_control_plane_policy, control_plane_self_repair_allows
from ..effect_runtime import effect_runtime_result
from .effective_action import EffectiveAction
from ..todos.decision_scope import (
    build_required_decision_scope_consistency,
    build_required_decision_scope_repair_hint,
    standing_decision_authority_for_agent,
)
from ..todos.user_gate import open_todo_count, open_user_gate_todo_items

QUOTA_STALL_REPAIR_METHOD = "quota.stall_repair.evaluate"
QUOTA_STALL_REPAIR_REQUEST_SCHEMA = "quota_stall_repair_policy_request_v0"
QUOTA_STALL_REPAIR_RESULT_SCHEMA = "quota_stall_repair_policy_result_v0"

STALL_HEALTH_ITEM_COMPACT_FIELDS = (
    "goal_id",
    "status",
    "waiting_on",
    "severity",
    "source",
    "recommended_action",
)
DECISION_SCOPE_REPAIR_TRIGGER = "required_decision_scope_projection_drift"
USER_GATE_SCOPE_REPAIR_TRIGGER = "user_gate_scope_projection_drift"
RUNTIME_CAPABILITY_USER_GATE_REPAIR_TRIGGER = "runtime_capability_user_gate_overreach"
TODO_PROJECTION_REPAIR_TRIGGERS = frozenset(
    {
        DECISION_SCOPE_REPAIR_TRIGGER,
        USER_GATE_SCOPE_REPAIR_TRIGGER,
        RUNTIME_CAPABILITY_USER_GATE_REPAIR_TRIGGER,
    }
)


def _wire_value(value: Any) -> Any:
    if isinstance(value, Enum):
        return _wire_value(value.value)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Mapping):
        return {str(key): _wire_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_wire_value(item) for item in value]
    return value


def _call_policy(operation: str, payload: dict[str, Any]) -> Any:
    response = effect_runtime_result(
        QUOTA_STALL_REPAIR_METHOD,
        {
            "schema_version": QUOTA_STALL_REPAIR_REQUEST_SCHEMA,
            "operation": operation,
            **payload,
        },
    )
    if (
        not isinstance(response, Mapping)
        or response.get("schema_version") != QUOTA_STALL_REPAIR_RESULT_SCHEMA
    ):
        raise RuntimeError(
            "TypeScript quota.stall_repair.evaluate returned an invalid response"
        )
    return response.get("result")


def standing_decision_authority_from_status_item(
    item: dict[str, Any],
    *,
    project_asset: dict[str, Any] | None,
    agent_id: str | None,
) -> dict[str, Any] | None:
    """Read and agent-scope a standing authority receipt from status."""

    authority = item.get("standing_decision_authority")
    if not isinstance(authority, dict):
        authority = (
            cast(dict[str, Any], project_asset.get("standing_decision_authority"))
            if project_asset
            and isinstance(project_asset.get("standing_decision_authority"), dict)
            else None
        )
    return standing_decision_authority_for_agent(authority, agent_id=agent_id)


def standing_decision_authority_payload_from_status_item(
    item: dict[str, Any],
    *,
    project_asset: dict[str, Any] | None,
    agent_id: str | None,
) -> dict[str, Any]:
    authority = standing_decision_authority_from_status_item(
        item,
        project_asset=project_asset,
        agent_id=agent_id,
    )
    return {"standing_decision_authority": authority} if authority else {}


def _source_todo_items(
    summary: dict[str, Any] | None,
    source_items: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    candidates = list(source_items or [])
    if source_items is None and isinstance(summary, dict):
        for key in (
            "items",
            "first_open_items",
            "backlog_items",
            "executable_backlog_items",
        ):
            values = summary.get(key)
            if isinstance(values, list):
                candidates.extend(item for item in values if isinstance(item, dict))
    result: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for item in candidates:
        identity = (
            str(item.get("todo_id") or "").strip(),
            str(item.get("text") or "").strip(),
        )
        if identity in seen:
            continue
        seen.add(identity)
        result.append(item)
    return result


def build_runtime_capability_user_gate_repair_hint(
    *,
    user_todo_summary: dict[str, Any] | None,
    agent_todo_summary: dict[str, Any] | None,
    user_todo_source_items: list[dict[str, Any]] | None,
    agent_todo_source_items: list[dict[str, Any]] | None,
    agent_id: str | None,
    available_capabilities: Any,
) -> dict[str, Any] | None:
    """Detect an execution request misclassified as an owner decision gate."""
    if not agent_id:
        return None
    open_gates = open_user_gate_todo_items(
        {"items": _source_todo_items(user_todo_summary, user_todo_source_items)}
    )
    if not open_gates:
        return None
    result = _call_policy(
        "runtime_capability_user_gate_repair",
        {
            "open_user_gates": _wire_value(open_gates),
            "agent_todo_summary": _wire_value(agent_todo_summary),
            "agent_todo_source_items": _wire_value(agent_todo_source_items),
            "agent_id": _wire_value(agent_id),
            "available_capabilities": _wire_value(available_capabilities),
        },
    )
    if not isinstance(result, dict):
        return None
    return {
        **result,
        "effective_action": EffectiveAction.RUNTIME_USER_GATE_PROJECTION_REPAIR.value,
    }


def build_quota_stall_self_repair_hint(
    item: dict[str, Any],
    *,
    state: str,
    plan_ok: bool,
    health_items: list[Any],
    user_todo_summary: dict[str, Any] | None,
    agent_todo_summary: dict[str, Any] | None,
    agent_id: str | None,
    user_todo_source_items: list[dict[str, Any]] | None = None,
    agent_todo_source_items: list[dict[str, Any]] | None = None,
    standing_decision_authority: dict[str, Any] | None = None,
    available_capabilities: Any = None,
) -> dict[str, Any] | None:
    coordination = (
        cast(dict[str, Any], item.get("coordination"))
        if isinstance(item.get("coordination"), dict)
        else {}
    )
    decision_scope_consistency = build_required_decision_scope_consistency(
        agent_todo_summary,
        user_todo_summary,
        agent_id=agent_id,
        registered_agent_ids=coordination.get("registered_agents"),
        agent_source_items=agent_todo_source_items,
        user_source_items=user_todo_source_items,
        standing_decision_authority=standing_decision_authority,
    )
    decision_scope_repair = build_required_decision_scope_repair_hint(
        decision_scope_consistency
    )
    if decision_scope_repair:
        return decision_scope_repair
    runtime_user_gate_repair = build_runtime_capability_user_gate_repair_hint(
        user_todo_summary=user_todo_summary,
        agent_todo_summary=agent_todo_summary,
        user_todo_source_items=user_todo_source_items,
        agent_todo_source_items=agent_todo_source_items,
        agent_id=agent_id,
        available_capabilities=available_capabilities,
    )
    if runtime_user_gate_repair:
        return runtime_user_gate_repair

    control_plane = compact_control_plane_policy(item.get("control_plane"))
    if not control_plane:
        return None
    result = _call_policy(
        "control_plane_stall_repair",
        {
            "item": _wire_value(item),
            "state": state,
            "plan_ok": bool(plan_ok),
            "health_items": _wire_value(health_items),
            "control_plane": _wire_value(control_plane),
            "allow_health_blocker_repair": control_plane_self_repair_allows(
                control_plane, "health_blocker_repair"
            ),
            "allow_waiting_projection_repair": control_plane_self_repair_allows(
                control_plane, "waiting_projection_repair"
            ),
            "has_user_todos": open_todo_count(user_todo_summary) > 0,
            "has_agent_todos": open_todo_count(agent_todo_summary) > 0,
        },
    )
    if not isinstance(result, dict):
        return None
    if result.get("trigger") == "health_blocker":
        return {
            **result,
            "effective_action": EffectiveAction.CONTROL_PLANE_HEALTH_REPAIR.value,
        }
    if result.get("trigger") == "waiting_without_owner_projection":
        return {
            **result,
            "effective_action": EffectiveAction.CONTROL_PLANE_PROJECTION_REPAIR.value,
        }
    return cast(dict[str, Any], result)


def apply_stall_repair_delivery_guard(
    repair: dict[str, Any] | None,
    *,
    normal_delivery_allowed: bool,
    recovery_allowed: bool,
    reason: str,
) -> tuple[bool, bool, str]:
    if not repair:
        return normal_delivery_allowed, recovery_allowed, reason
    result = _call_policy(
        "delivery_guard",
        {
            "repair": _wire_value(repair),
            "normal_delivery_allowed": bool(normal_delivery_allowed),
            "recovery_allowed": bool(recovery_allowed),
            "reason": reason,
        },
    )
    return (
        bool(result["normal_delivery_allowed"]),
        bool(result["recovery_allowed"]),
        str(result["reason"]),
    )


def stall_repair_blocked_action_scope(repair: dict[str, Any] | None) -> str | None:
    if not repair:
        return None
    result = _call_policy("blocked_action_scope", {"repair": _wire_value(repair)})
    return result if isinstance(result, str) else None


def stall_repair_payload(repair: dict[str, Any] | None) -> dict[str, Any]:
    if not repair:
        return {}
    result = _call_policy("repair_payload", {"repair": _wire_value(repair)})
    return cast(dict[str, Any], result) if isinstance(result, dict) else {}
