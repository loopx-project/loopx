from __future__ import annotations

from collections.abc import Mapping
from enum import Enum
from typing import Any, TypeGuard

from ..effect_runtime import effect_runtime_projection_result
from ..todos.contract import (
    TODO_TASK_CLASS_ADVANCEMENT,
    normalize_todo_claimed_by,
    normalize_todo_excluded_agents,
)
from ..todos.todo_semantics import (
    todo_item_claimed_by_agent_or_unclaimed,
    todo_item_excludes_agent,
    todo_item_is_actionable_open,
    todo_item_task_class,
)


AGENT_SCOPE_FRONTIER_SCHEMA_VERSION = "agent_scope_frontier_v1"
AGENT_LANE_FRONTIER_HINT_SCHEMA_VERSION = "agent_lane_frontier_hint_v0"


class AgentScopeFrontierAction(str, Enum):
    AGENT_SCOPE_EXHAUSTED = "agent_scope_exhausted"
    AGENT_SCOPE_WAIT = "agent_scope_wait"
    REASSIGNMENT_REQUIRED = "reassignment_required"
    SUCCESSOR_REPLAN_REQUIRED = "successor_replan_required"


class AgentLaneFrontierHintDecision(str, Enum):
    CLAIM_UNOWNED_IN_SCOPE = "claim_unowned_in_scope"
    ADD_NEXT_ADVANCEMENT = "add_next_advancement"
    RECORD_NO_FOLLOWUP = "record_no_followup"
    QUIET_NOOP_BLOCKER = "quiet_noop_blocker"


def agent_scope_frontier_action(value: Any) -> AgentScopeFrontierAction | None:
    try:
        return AgentScopeFrontierAction(str(value or ""))
    except ValueError:
        return None


def read_frontier_action(payload: Mapping[str, Any]) -> str:
    """Read the canonical action, retaining the persisted v0 alias as fallback."""
    return str(payload.get("action") or payload.get("effective_action") or "")


def build_agent_scope_frontier_payload(
    *,
    agent_id: str,
    action: AgentScopeFrontierAction,
    quiet_noop_allowed: bool,
    spend_policy: str,
    reason: str,
    recommended_action: str,
    candidate_counts: dict[str, Any],
    requires_replan: bool = False,
    extra_fields: dict[str, Any] | None = None,
) -> dict[str, Any]:
    reserved = {"schema_version", "action", "effective_action"}.intersection(
        extra_fields or {}
    )
    if reserved:
        raise ValueError(
            "agent-scope frontier extra_fields contain reserved keys: "
            + ", ".join(sorted(reserved))
        )
    payload: dict[str, Any] = {
        "schema_version": AGENT_SCOPE_FRONTIER_SCHEMA_VERSION,
        "agent_id": agent_id,
        "action": action.value,
        "blocks_delivery": True,
        "quiet_noop_allowed": quiet_noop_allowed,
        "spend_policy": spend_policy,
        "reason": reason,
        "recommended_action": recommended_action,
        "candidate_counts": candidate_counts,
    }
    if requires_replan:
        payload["requires_replan"] = True
    if extra_fields:
        payload.update(extra_fields)
    return payload


def _dict_items(value: object) -> list[dict[str, object]]:
    """Filter a list value down to dictionary items."""
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _mapping_for_wire(value: object) -> dict[str, object] | None:
    if isinstance(value, dict):
        return value
    if isinstance(value, Mapping):
        return {str(key): entry for key, entry in value.items()}
    return None


_DEFERRED_RESUME_SUMMARY_KEYS = (
    "current_agent_deferred_resume_candidates",
    "unclaimed_deferred_resume_candidates",
    "deferred_resume_candidates",
)
_MONITOR_BLOCKED_RESUME_SUMMARY_KEYS = (
    "current_agent_monitor_blocked_resume_candidates",
    "unclaimed_monitor_blocked_resume_candidates",
    "monitor_blocked_resume_candidates",
)
_BLOCKING_HANDOFF_GATES_SUMMARY_KEYS = (
    "current_agent_handoff_gates",
    "handoff_gates",
)
_ROUTE_CONTINUATION_REPLAN_SUMMARY_KEYS = (
    "current_agent_route_continuation_replan_candidates",
    "unclaimed_route_continuation_replan_candidates",
    "route_continuation_replan_candidates",
)


def _project_summary_for_wire(
    value: object,
    keys: tuple[str, ...],
) -> dict[str, object] | None:
    if not isinstance(value, Mapping):
        return None
    return {key: value[key] for key in keys if key in value}


def _evaluate_policy_list(action: str, params: dict[str, object]) -> list[dict[str, object]]:
    response: object = effect_runtime_projection_result(
        "agents.scope.evaluate",
        {"action": action, **params},
    )
    if not isinstance(response, Mapping) or "result" not in response:
        raise RuntimeError("TypeScript agents.scope.evaluate returned invalid payload")
    result = response["result"]
    if not isinstance(result, list) or not all(isinstance(item, Mapping) for item in result):
        raise RuntimeError("TypeScript agents.scope.evaluate returned non-list result")
    return [dict(item) for item in result]


def _agent_identity_has_scoped_lane(
    agent_identity: Mapping[str, object] | None,
) -> TypeGuard[Mapping[str, object]]:
    return isinstance(agent_identity, dict) and bool(
        normalize_todo_claimed_by(agent_identity.get("agent_id"))
    )


def agent_scope_item_claimed_by(item: Mapping[str, object]) -> str | None:
    return normalize_todo_claimed_by(item.get("claimed_by"))


def agent_scope_item_excluded_agents(item: Mapping[str, object]) -> list[str]:
    return normalize_todo_excluded_agents(item.get("excluded_agents"))


def agent_scope_item_claimed_by_agent_or_unclaimed(
    item: dict[str, object], *, agent_id: str | None
) -> bool:
    return todo_item_claimed_by_agent_or_unclaimed(item, agent_id=agent_id)


def agent_scope_item_matches_agent_or_unclaimed(
    item: dict[str, object], *, agent_id: str | None
) -> bool:
    normalized_agent_id = normalize_todo_claimed_by(agent_id)
    if not normalized_agent_id:
        return True
    if todo_item_excludes_agent(item, agent_id=normalized_agent_id):
        return False
    return agent_scope_item_claimed_by_agent_or_unclaimed(item, agent_id=normalized_agent_id)


def agent_scope_count_advancement_items(items: object, *, claimed_by: str | None = None) -> int:
    if not isinstance(items, list):
        return 0
    normalized_claimed_by = (
        "__unclaimed__"
        if claimed_by == "__unclaimed__"
        else normalize_todo_claimed_by(claimed_by)
        if claimed_by is not None
        else None
    )
    count = 0
    for item in items:
        if (
            not isinstance(item, dict)
            or not todo_item_is_actionable_open(item)
            or todo_item_task_class(item) != TODO_TASK_CLASS_ADVANCEMENT
        ):
            continue
        item_claimed_by = agent_scope_item_claimed_by(item)
        if normalized_claimed_by == "__unclaimed__":
            if item_claimed_by:
                continue
        elif normalized_claimed_by is not None and item_claimed_by != normalized_claimed_by:
            continue
        count += 1
    return count


def _selectable_unclaimed_advancement_count(agent_todo_summary: Mapping[str, object]) -> int:
    executable_items = agent_todo_summary.get("executable_backlog_items")
    source_items = (
        executable_items
        if isinstance(executable_items, list)
        else agent_todo_summary.get("unclaimed_priority_open_items")
    )
    return agent_scope_count_advancement_items(source_items, claimed_by="__unclaimed__")


def _agent_scope_deferred_resume_candidates(
    agent_todo_summary: Mapping[str, object] | None, *, agent_id: str | None
) -> list[dict[str, object]]:
    summary = _project_summary_for_wire(
        agent_todo_summary, _DEFERRED_RESUME_SUMMARY_KEYS
    )
    if summary is None:
        return []
    return _evaluate_policy_list(
        "deferred_resume_candidates",
        {"agent_todo_summary": summary, "agent_id": agent_id},
    )


def _agent_scope_monitor_blocked_resume_candidates(
    agent_todo_summary: Mapping[str, object] | None, *, agent_id: str | None
) -> list[dict[str, object]]:
    summary = _project_summary_for_wire(
        agent_todo_summary, _MONITOR_BLOCKED_RESUME_SUMMARY_KEYS
    )
    if summary is None:
        return []
    return _evaluate_policy_list(
        "monitor_blocked_resume_candidates",
        {"agent_todo_summary": summary, "agent_id": agent_id},
    )


def agent_scope_blocking_handoff_gates(
    agent_todo_summary: Mapping[str, object] | None, *, agent_id: str | None
) -> list[dict[str, object]]:
    summary = _project_summary_for_wire(
        agent_todo_summary, _BLOCKING_HANDOFF_GATES_SUMMARY_KEYS
    )
    if summary is None:
        return []
    return _evaluate_policy_list(
        "blocking_handoff_gates",
        {"agent_todo_summary": summary, "agent_id": agent_id},
    )


def _agent_scope_route_continuation_replan_candidates(
    agent_todo_summary: Mapping[str, object] | None, *, agent_id: str | None
) -> list[dict[str, object]]:
    summary = _project_summary_for_wire(
        agent_todo_summary, _ROUTE_CONTINUATION_REPLAN_SUMMARY_KEYS
    )
    if summary is None:
        return []
    return _evaluate_policy_list(
        "route_continuation_replan_candidates",
        {"agent_todo_summary": summary, "agent_id": agent_id},
    )
