from __future__ import annotations

from collections.abc import Mapping
from enum import Enum
from pathlib import Path
from typing import Any, cast

from ..effect_runtime import effect_runtime_result

QUOTA_SELECTED_TODO_PROJECTION_METHOD = "quota.selected_todo.project"
QUOTA_SELECTED_TODO_PROJECTION_REQUEST_SCHEMA = "quota_selected_todo_projection_request_v0"
QUOTA_SELECTED_TODO_PROJECTION_RESULT_SCHEMA = "quota_selected_todo_projection_result_v0"

SELECTED_TODO_COMPACT_FIELDS = (
    "todo_id",
    "index",
    "role",
    "priority",
    "status",
    "task_class",
    "action_kind",
    "task_domain",
    "capability_binding_ref",
    "task_repository",
    "continuation_policy",
    "required_capabilities",
    "claimed_by",
    "bound_agent",
    "goal_bound",
    "blocks_agent",
    "excluded_agents",
    "unblocks_todo_id",
    "resume_when",
    "resume_ready",
    "resume_condition",
    "target_key",
    "next_due_at",
    "expires_at",
    "content_revision",
)
SELECTED_TODO_AGENT_FIELDS = (
    "agent_id",
    "selected_by",
    "confidence",
    "claim_required_before_work",
    "selection_binding",
    "selection_reason",
    "delivery_boundary",
)
WORK_LANE_SELECTED_TODO_ITEM_FIELDS = (
    "monitor_due_items",
    "monitor_schedule_gap_items",
    "resume_blocked_by_monitor_items",
)


def _wire_value(value: Any) -> Any:
    if isinstance(value, Enum):
        return _wire_value(value.value)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Mapping):
        return {str(key): _wire_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_wire_value(item) for item in value]
    return value


def _call_policy(operation: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    response = effect_runtime_result(
        QUOTA_SELECTED_TODO_PROJECTION_METHOD,
        {
            "schema_version": QUOTA_SELECTED_TODO_PROJECTION_REQUEST_SCHEMA,
            "operation": operation,
            **payload,
        },
    )
    if (
        not isinstance(response, Mapping)
        or response.get("schema_version") != QUOTA_SELECTED_TODO_PROJECTION_RESULT_SCHEMA
    ):
        raise RuntimeError(
            "TypeScript quota.selected_todo.project returned an invalid response"
        )
    result = response.get("result")
    return cast(dict[str, Any], result) if isinstance(result, dict) else None


def selected_todo_projection(
    *,
    agent_lane_next_action: dict[str, Any] | None,
    work_lane_contract: dict[str, Any] | None,
    agent_scope_frontier: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    if (
        not isinstance(agent_scope_frontier, dict)
        and not isinstance(agent_lane_next_action, dict)
        and not isinstance(work_lane_contract, dict)
    ):
        return None
    return _call_policy(
        "project",
        {
            "agent_lane_next_action": _wire_value(agent_lane_next_action),
            "work_lane_contract": _wire_value(work_lane_contract),
            "agent_scope_frontier": _wire_value(agent_scope_frontier),
        },
    )


def lookup_raw_todo(raw_summary: object, todo_id: Any) -> dict[str, Any] | None:
    """Return the matching uncompacted Todo dict from a raw agent_todos summary."""
    if not isinstance(raw_summary, Mapping) or not todo_id:
        return None
    return _call_policy(
        "lookup_raw",
        {
            "raw_summary": _wire_value(raw_summary),
            "todo_id": _wire_value(todo_id),
        },
    )


def raw_agent_todo_summaries_from_status(
    status_payload: Mapping[str, Any] | None,
    *,
    goal_id: str | None = None,
) -> tuple[object, ...]:
    """Extract canonical and project-asset agent_todos mappings for a Goal."""
    if not isinstance(status_payload, Mapping):
        return ()
    queue = status_payload.get("attention_queue")
    items = queue.get("items") if isinstance(queue, Mapping) else None
    if not isinstance(items, list):
        return ()
    target_goal = str(goal_id or "").strip()
    for item in items:
        if not isinstance(item, Mapping):
            continue
        if target_goal and str(item.get("goal_id") or "").strip() != target_goal:
            continue
        project_asset = item.get("project_asset")
        return (
            item.get("agent_todos"),
            project_asset.get("agent_todos") if isinstance(project_asset, Mapping) else None,
        )
    return ()


def resolve_selected_todo_write_contract(
    selected_todo: Mapping[str, Any] | None,
    *raw_summaries: object,
) -> dict[str, Any] | None:
    """Return a selected Todo copy enriched with raw write-contract fields."""
    if not isinstance(selected_todo, Mapping):
        return None
    if "required_write_scopes" in selected_todo:
        return dict(selected_todo)
    return _call_policy(
        "resolve_write_contract",
        {
            "selected_todo": _wire_value(selected_todo),
            "raw_summaries": [_wire_value(summary) for summary in raw_summaries],
        },
    )
