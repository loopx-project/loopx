"""Python adapter for the TypeScript-owned agent-scope policy."""

from __future__ import annotations

from collections.abc import Mapping

from ..effect_runtime import effect_runtime_projection_result
from ..todos.contract import (
    TODO_TASK_CLASS_ADVANCEMENT,
    normalize_todo_blocks_agent,
    normalize_todo_bound_agent,
    normalize_todo_id,
)
from ..todos.todo_semantics import (
    todo_item_is_actionable_open,
    todo_item_task_class,
)
from ..work_items.work_lane import (
    work_lane_contract_is_due_monitor_attempt,
    work_lane_contract_requires_current_agent_attempt,
)
from .agent_scope_frontier import (
    AGENT_LANE_FRONTIER_HINT_SCHEMA_VERSION as AGENT_LANE_FRONTIER_HINT_SCHEMA_VERSION,
    AgentLaneFrontierHintDecision as AgentLaneFrontierHintDecision,
    AgentScopeFrontierAction as AgentScopeFrontierAction,
    _agent_identity_has_scoped_lane as _agent_identity_has_scoped_lane,
    _agent_scope_deferred_resume_candidates as _agent_scope_deferred_resume_candidates,
    _agent_scope_monitor_blocked_resume_candidates as _agent_scope_monitor_blocked_resume_candidates,
    _agent_scope_route_continuation_replan_candidates as _agent_scope_route_continuation_replan_candidates,
    _dict_items as _dict_items,
    _mapping_for_wire as _mapping_for_wire,
    _selectable_unclaimed_advancement_count as _selectable_unclaimed_advancement_count,
    _slice_summary_for_wire as _slice_summary_for_wire,
    agent_scope_blocking_handoff_gates as agent_scope_blocking_handoff_gates,
    agent_scope_count_advancement_items as agent_scope_count_advancement_items,
    agent_scope_frontier_action as _frontier_action,
    agent_scope_item_claimed_by as agent_scope_item_claimed_by,
    agent_scope_item_claimed_by_agent_or_unclaimed as agent_scope_item_claimed_by_agent_or_unclaimed,
    agent_scope_item_excluded_agents as agent_scope_item_excluded_agents,
    agent_scope_item_matches_agent_or_unclaimed as agent_scope_item_matches_agent_or_unclaimed,
    build_agent_scope_frontier_payload,
)

_agent_scope_frontier_action = _frontier_action

AGENT_TASK_SCOPE = "goal_all_read_claimed_run_global_read_v0"

_USER_GATE_SUMMARY_KEYS: tuple[str, ...] = (
    "gate_open_items",
    "first_open_items",
    "items",
    "backlog_items",
)
_USER_OVERRIDE_SUMMARY_KEYS: tuple[str, ...] = (
    *_USER_GATE_SUMMARY_KEYS,
    "other_agent_scoped_open_count",
    "other_agent_bound_user_action_open_count",
)
_GATE_FALLBACK_AGENT_KEYS: tuple[str, ...] = (
    "claim_scope",
    "monitor_due_items",
    "deferred_resume_candidates",
    "executable_backlog_items",
    "first_executable_items",
)
_GATE_FALLBACK_AGENT_KEYS_WITH_CAP_GATE: tuple[str, ...] = (
    "claim_scope",
    "monitor_due_items",
    "deferred_resume_candidates",
)
_OVERRIDE_AGENT_SUMMARY_KEYS: tuple[str, ...] = (
    "first_executable_items",
    "monitor_due_items",
    "monitor_open_items",
)
_FRONTIER_AGENT_SUMMARY_KEYS: tuple[str, ...] = (
    "claim_scope",
    "work_counts",
    "current_agent_claimed_advancement_count",
    "current_agent_claimed_advancement_items",
    "current_agent_claimed_monitor_count",
    "current_agent_claimed_monitor_items",
    "claimed_advancement_open_items",
    "claimed_monitor_open_items",
    "executable_backlog_items",
    "unclaimed_priority_open_items",
    "other_agent_claimed_items",
    "items",
    "backlog_items",
    "first_open_items",
    "deferred_items",
    "deferred_count",
    "deferred_work_counts",
    "deferred_resume_candidates",
    "current_agent_deferred_resume_candidates",
    "unclaimed_deferred_resume_candidates",
    "resume_blocked_items",
    "monitor_open_items",
    "monitor_due_items",
    "current_agent_monitor_blocked_resume_candidates",
    "unclaimed_monitor_blocked_resume_candidates",
    "monitor_blocked_resume_candidates",
    "handoff_gates",
    "current_agent_handoff_gates",
    "current_agent_cleared_without_successor_handoff_gates",
    "route_continuation_replan_candidates",
    "current_agent_route_continuation_replan_candidates",
    "unclaimed_route_continuation_replan_candidates",
)


def _attach_agent_identity_contracts(
    *, payload: dict[str, object], agent_identity: Mapping[str, object] | None
) -> dict[str, object]:
    if not agent_identity:
        return payload
    payload["agent_identity"] = agent_identity
    payload["task_scope"] = AGENT_TASK_SCOPE
    return payload


def _todo_task_class(item: Mapping[str, object]) -> str:
    return todo_item_task_class(item)


def _todo_item_is_actionable_open(item: dict[str, object]) -> bool:
    return todo_item_is_actionable_open(item)


def agent_scope_item_blocks_agent(item: Mapping[str, object]) -> str | None:
    return normalize_todo_blocks_agent(item.get("blocks_agent"))


def agent_scope_item_bound_agent(item: Mapping[str, object]) -> str | None:
    return normalize_todo_bound_agent(item.get("bound_agent"))


def _lane_context(work_lane_contract: dict[str, object] | None) -> dict[str, object]:
    if not isinstance(work_lane_contract, dict):
        return {
            "is_due_monitor_attempt": False,
            "requires_current_agent_attempt": False,
            "lane": "",
            "has_advancement_contract": False,
            "selected_todo_id": None,
            "monitor_due_items": [],
        }
    return {
        "is_due_monitor_attempt": work_lane_contract_is_due_monitor_attempt(work_lane_contract),
        "requires_current_agent_attempt": work_lane_contract_requires_current_agent_attempt(
            work_lane_contract
        ),
        "lane": str(work_lane_contract.get("lane") or ""),
        "has_advancement_contract": bool(
            work_lane_contract.get("lane") == TODO_TASK_CLASS_ADVANCEMENT
            and work_lane_contract.get("must_attempt_work") is True
        ),
        "selected_todo_id": normalize_todo_id(work_lane_contract.get("selected_todo_id")),
        "monitor_due_items": _dict_items(work_lane_contract.get("monitor_due_items")),
    }


def _evaluate_policy(action: str, params: dict[str, object]) -> dict[str, object] | None:
    response: object = effect_runtime_projection_result(
        "agents.scope.evaluate",
        {"action": action, **params},
    )
    if not isinstance(response, Mapping) or "result" not in response:
        raise RuntimeError("TypeScript agents.scope.evaluate returned invalid payload")
    result = response["result"]
    if result is None:
        return None
    if not isinstance(result, Mapping):
        raise RuntimeError("TypeScript agents.scope.evaluate returned non-object result")
    return dict(result)


def _materialize_frontier_payload(decision: Mapping[str, object]) -> dict[str, object]:
    raw_action = decision.get("action")
    if raw_action == AgentScopeFrontierAction.AGENT_SCOPE_EXHAUSTED.value:
        action = AgentScopeFrontierAction.AGENT_SCOPE_EXHAUSTED
    elif raw_action == AgentScopeFrontierAction.AGENT_SCOPE_WAIT.value:
        action = AgentScopeFrontierAction.AGENT_SCOPE_WAIT
    elif raw_action == AgentScopeFrontierAction.REASSIGNMENT_REQUIRED.value:
        action = AgentScopeFrontierAction.REASSIGNMENT_REQUIRED
    elif raw_action == AgentScopeFrontierAction.SUCCESSOR_REPLAN_REQUIRED.value:
        action = AgentScopeFrontierAction.SUCCESSOR_REPLAN_REQUIRED
    else:
        raise ValueError(f"unsupported agent-scope frontier action: {raw_action!r}")
    counts = decision.get("candidate_counts")
    extra = decision.get("extra_fields")
    return build_agent_scope_frontier_payload(
        agent_id=str(decision["agent_id"]),
        action=action,
        quiet_noop_allowed=decision.get("quiet_noop_allowed") is True,
        spend_policy=str(decision["spend_policy"]),
        reason=str(decision["reason"]),
        recommended_action=str(decision["recommended_action"]),
        candidate_counts=dict(counts) if isinstance(counts, Mapping) else {},
        requires_replan=decision.get("requires_replan") is True,
        extra_fields=dict(extra) if isinstance(extra, Mapping) and extra else None,
    )


def _scoped_user_gate_fallback(
    user_todo_summary: Mapping[str, object] | None,
    agent_todo_summary: Mapping[str, object] | None,
    *,
    capability_gate: Mapping[str, object] | None = None,
    allow_unrelated_gate: bool = False,
    monitor_debt_backoff_active: bool = False,
    requested_todo_id: str | None = None,
    requested_candidate: dict[str, object] | None = None,
) -> dict[str, object] | None:
    if not isinstance(user_todo_summary, dict) or not isinstance(agent_todo_summary, dict):
        return None
    wire_capability_gate = _mapping_for_wire(capability_gate)
    agent_keys = (
        _GATE_FALLBACK_AGENT_KEYS_WITH_CAP_GATE
        if isinstance(wire_capability_gate, dict)
        and isinstance(wire_capability_gate.get("runnable_candidates"), list)
        else _GATE_FALLBACK_AGENT_KEYS
    )
    return _evaluate_policy(
        "scoped_user_gate_fallback",
        {
            "user_todo_summary": _slice_summary_for_wire(user_todo_summary, _USER_GATE_SUMMARY_KEYS),
            "agent_todo_summary": _slice_summary_for_wire(agent_todo_summary, agent_keys),
            "capability_gate": wire_capability_gate,
            "allow_unrelated_gate": bool(allow_unrelated_gate),
            "monitor_debt_backoff_active": bool(monitor_debt_backoff_active),
            "requested_todo_id": requested_todo_id,
            "requested_candidate": requested_candidate if isinstance(requested_candidate, dict) else None,
        },
    )


def _agent_scoped_user_todo_override(
    *,
    state: str,
    item: Mapping[str, object],
    user_todo_summary: Mapping[str, object] | None,
    agent_todo_summary: Mapping[str, object] | None,
    agent_identity: Mapping[str, object] | None,
) -> dict[str, object] | None:
    if (
        state != "operator_gate"
        or not isinstance(agent_identity, dict)
        or not isinstance(user_todo_summary, dict)
    ):
        return None
    return _evaluate_policy(
        "agent_scoped_user_todo_override",
        {
            "state": state,
            "item": _mapping_for_wire(item) or {},
            "user_todo_summary": _slice_summary_for_wire(user_todo_summary, _USER_OVERRIDE_SUMMARY_KEYS),
            "agent_todo_summary": _slice_summary_for_wire(agent_todo_summary, _OVERRIDE_AGENT_SUMMARY_KEYS),
            "agent_identity": agent_identity,
        },
    )


def _agent_lane_frontier_hint(
    *,
    goal_id: str,
    agent_identity: Mapping[str, object] | None,
    agent_todo_summary: Mapping[str, object] | None,
    agent_lane_next_action: Mapping[str, object] | None,
    agent_scope_frontier: Mapping[str, object] | None,
    work_lane_contract: dict[str, object] | None,
) -> dict[str, object] | None:
    if not _agent_identity_has_scoped_lane(agent_identity):
        return None
    return _evaluate_policy(
        "agent_lane_frontier_hint",
        {
            "goal_id": goal_id,
            "agent_identity": _mapping_for_wire(agent_identity),
            "agent_todo_summary": _slice_summary_for_wire(agent_todo_summary, _FRONTIER_AGENT_SUMMARY_KEYS),
            "agent_lane_next_action": agent_lane_next_action
            if isinstance(agent_lane_next_action, dict)
            else None,
            "agent_scope_frontier": _mapping_for_wire(agent_scope_frontier),
            "lane_context": _lane_context(work_lane_contract),
        },
    )


def _agent_scope_no_candidate_frontier(
    *,
    agent_identity: Mapping[str, object] | None,
    agent_todo_summary: dict[str, object] | None,
    agent_lane_next_action: dict[str, object] | None,
    work_lane_contract: dict[str, object] | None,
    candidate_should_run: bool,
    vision_wait_state: Mapping[str, object] | None = None,
    due_monitor_can_be_preempted: bool = False,
    monitor_debt_active: bool = False,
) -> dict[str, object] | None:
    if not candidate_should_run or not _agent_identity_has_scoped_lane(agent_identity):
        return None
    if not isinstance(agent_todo_summary, dict):
        return None
    decision = _evaluate_policy(
        "agent_scope_no_candidate_frontier",
        {
            "agent_identity": _mapping_for_wire(agent_identity),
            "agent_todo_summary": _slice_summary_for_wire(agent_todo_summary, _FRONTIER_AGENT_SUMMARY_KEYS),
            "agent_lane_next_action": agent_lane_next_action
            if isinstance(agent_lane_next_action, dict)
            else None,
            "lane_context": _lane_context(work_lane_contract),
            "candidate_should_run": True,
            "has_vision_wait_state": bool(vision_wait_state),
            "due_monitor_can_be_preempted": bool(due_monitor_can_be_preempted),
            "monitor_debt_active": bool(monitor_debt_active),
        },
    )
    if decision is None:
        return None
    return _materialize_frontier_payload(decision)
