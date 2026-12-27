from __future__ import annotations

from collections.abc import Iterator, Mapping
from enum import Enum
from pathlib import Path
from typing import Any, cast

from ..effect_runtime import effect_runtime_result
from ..todos.contract import normalize_todo_id

QUOTA_SELECTED_TODO_PROJECTION_METHOD = "quota.selected_todo.project"
QUOTA_SELECTED_TODO_PROJECTION_REQUEST_SCHEMA = "quota_selected_todo_projection_request_v0"
QUOTA_SELECTED_TODO_PROJECTION_RESULT_SCHEMA = "quota_selected_todo_projection_result_v0"

# Transport columns only. The typed owner decides which row and values to use.
_MONITOR_ROWS = (
    "monitor_due_items", "monitor_schedule_gap_items",
    "resume_blocked_by_monitor_items",
)
_WRITE_FIELDS = (
    "todo_id", "required_write_scopes", "task_repository",
    "required_capabilities", "continuation_policy",
)


def _columns(row: object, fields: tuple[str, ...]) -> dict[str, Any] | None:
    if not isinstance(row, Mapping):
        return None
    return {key: row[key] for key in fields if key in row}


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
            **_wire_value(payload),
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
    if result is None and operation == "project":
        return None
    if not isinstance(result, dict):
        raise RuntimeError("invalid selected Todo projection result")
    return cast(dict[str, Any], result)


def _monitor_source(lane: dict[str, Any] | None) -> dict[str, Any] | None:
    """Join the legacy lane locally, preserving provenance without shipping other monitors."""
    if not isinstance(lane, dict) or not (target := normalize_todo_id(lane.get("selected_todo_id"))):
        return None
    for key in _MONITOR_ROWS:
        rows = lane.get(key)
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, dict) and normalize_todo_id(row.get("todo_id") or row.get("id")) == target:
                    return {"source": f"work_lane_contract.{key}", "item": row}
    return {"source": "work_lane_contract.selected_todo_id", "item": {"todo_id": target}}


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
            "agent_lane_next_action": agent_lane_next_action,
            "monitor": _monitor_source(work_lane_contract),
            "agent_scope_frontier": _columns(
                agent_scope_frontier, ("action", "deferred_resume_candidates")
            ),
        },
    )


def raw_todo_rows(summary: object) -> Iterator[tuple[str, dict[str, Any]]]:
    """Read ordered rows locally. Summary lists precede orchestration candidates."""
    if not isinstance(summary, Mapping):
        return
    authority = summary.get("task_orchestration_authority")
    candidates = authority.get("candidate_items") if isinstance(authority, Mapping) else None
    for rows in (*summary.values(), candidates):
        if isinstance(rows, list):
            for item in rows:
                if isinstance(item, dict) and (key := normalize_todo_id(item.get("todo_id"))):
                    yield key, item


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
    target = normalize_todo_id(selected_todo.get("todo_id"))
    if not target or "required_write_scopes" in selected_todo:
        return dict(selected_todo)
    matches = []
    for summary in raw_summaries:
        for key, row in raw_todo_rows(summary):
            if key == target:
                matches.append(_columns(row, _WRITE_FIELDS))
                break
    if not matches:
        return dict(selected_todo)
    return _call_policy(
        "resolve_write_contract",
        {"selected_todo": selected_todo, "matches": matches},
    )
