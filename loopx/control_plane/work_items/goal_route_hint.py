"""Python transport facade for TypeScript-owned goal route hint synthesis.

Action-text alignment remains owned by ``loopx.state_projection``; all todo
filtering, compact candidate projection, handoff-gate selection, lane counts,
and route-decision precedence live in
``loopx/control_plane/work_items/goal_route_hint_policy.ts`` under the
``work_item.goal_route_hint.project`` effect-runtime handler.
"""

from __future__ import annotations

import math
from enum import Enum
from typing import Any, cast

from ...state_projection import actions_are_projection_aligned
from ..effect_runtime import effect_runtime_result

GOAL_ROUTE_HINT_SCHEMA_VERSION = "goal_route_hint_v0"
GOAL_ROUTE_HINT_ITEM_LIMIT = 3

_POLICY_METHOD = "work_item.goal_route_hint.project"
_POLICY_REQUEST_SCHEMA = "goal_route_hint_policy_request_v0"
_POLICY_RESULT_SCHEMA = "goal_route_hint_policy_result_v0"

_SUMMARY_WIRE_KEYS = (
    "claimed_advancement_open_items",
    "claimed_by_others_items",
    "executable_backlog_items",
    "unclaimed_priority_open_items",
    "current_agent_handoff_gates",
    "handoff_gates",
    "current_agent_claimed_advancement_count",
    "claimed_advancement_open_count",
)


def _compact_text(value: Any, *, limit: int = 260) -> str:
    text = " ".join(str(value or "").strip().split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _wire_scalar(value: Any) -> Any:
    if isinstance(value, Enum):
        return (
            value.value
            if isinstance(value.value, (bool, int, float, str))
            else str(value.value)
        )
    if value is None or isinstance(value, (bool, int, float, str)):
        return (
            str(value)
            if isinstance(value, float) and not math.isfinite(value)
            else value
        )
    return str(value)


def _wire_json(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _wire_json(entry) for key, entry in value.items()}
    if isinstance(value, (list, tuple)):
        return [_wire_json(entry) for entry in value]
    if isinstance(value, (set, frozenset)):
        items = [_wire_json(entry) for entry in value]
        return sorted(items, key=lambda item: (type(item).__name__, str(item)))
    return _wire_scalar(value)


def _wire_summary(summary: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(summary, dict):
        return None
    return {
        key: _wire_json(summary[key])
        for key in _SUMMARY_WIRE_KEYS
        if key in summary
    }


def build_goal_route_hint(
    *,
    agent_identity: dict[str, Any] | None,
    agent_todo_summary: dict[str, Any] | None,
    agent_lane_next_action: dict[str, Any] | None,
    agent_scope_frontier: dict[str, Any] | None,
    agent_lane_frontier_hint: dict[str, Any] | None,
    active_state_next_action: Any,
    latest_run_recommended_action: Any,
    selected_recommended_action: Any,
) -> dict[str, Any] | None:
    if not isinstance(agent_identity, dict):
        return None
    active_text = _compact_text(active_state_next_action, limit=260)
    selected_text = _compact_text(selected_recommended_action, limit=260)
    selected_aligned = (
        actions_are_projection_aligned(active_text, selected_text)
        if active_text and selected_text
        else False
    )
    response = effect_runtime_result(
        _POLICY_METHOD,
        {
            "schema_version": _POLICY_REQUEST_SCHEMA,
            "agent_identity": {"agent_id": _wire_scalar(agent_identity.get("agent_id"))},
            "agent_todo_summary": _wire_summary(agent_todo_summary),
            "agent_lane_next_action": (
                _wire_json(agent_lane_next_action)
                if isinstance(agent_lane_next_action, dict)
                else None
            ),
            "agent_scope_frontier": (
                _wire_json(agent_scope_frontier)
                if isinstance(agent_scope_frontier, dict)
                else None
            ),
            "agent_lane_frontier_hint": (
                _wire_json(agent_lane_frontier_hint)
                if isinstance(agent_lane_frontier_hint, dict)
                else None
            ),
            "active_state_next_action": _wire_scalar(active_state_next_action),
            "latest_run_recommended_action": _wire_scalar(latest_run_recommended_action),
            "selected_recommended_action": _wire_scalar(selected_recommended_action),
            "selected_action_aligned": selected_aligned,
        },
    )
    if not isinstance(response, dict) or response.get("schema_version") != _POLICY_RESULT_SCHEMA:
        raise RuntimeError("TypeScript goal route hint policy result shape mismatch")
    return cast(dict[str, Any] | None, response.get("goal_route_hint"))
