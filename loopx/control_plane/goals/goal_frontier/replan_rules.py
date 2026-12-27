"""Python transport facade for TypeScript-owned goal-frontier replan rules.

Rule precedence selection, wire presentation indices, and autonomous replan
obligation assembly live in
``loopx/control_plane/goals/goal_frontier/replan_rules_policy.ts`` under the
``goal.replan_rules.evaluate`` effect-runtime handler.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from enum import Enum
from typing import cast

from ...effect_runtime import effect_runtime_result
from ...todos.succession_warning import TODO_SUCCESSION_WARNING_REASON_CODE
from .long_todo_chain import LongTodoChainAckDecision, LongTodoChainObservation

Payload = dict[str, object]
PayloadView = Mapping[str, object]

GOAL_FRONTIER_REPLAN_RULE_DECISION_SCHEMA_VERSION = (
    "goal_frontier_replan_rule_decision_v0"
)
AUTONOMOUS_REPLAN_OBLIGATION_SCHEMA_VERSION = "autonomous_replan_obligation_v0"
FRONTIER_EXHAUSTED_MONITOR_TRIGGER = "frontier_exhausted_monitor_lane"
TODO_SUCCESSION_GAP_TRIGGER = TODO_SUCCESSION_WARNING_REASON_CODE

_POLICY_METHOD = "goal.replan_rules.evaluate"
_POLICY_REQUEST_SCHEMA = "goal_frontier_replan_rule_policy_request_v0"
_POLICY_RESULT_SCHEMA = "goal_frontier_replan_rule_policy_result_v0"


class GoalFrontierReplanRule(str, Enum):
    EXISTING_OBLIGATION = "existing_obligation"
    BLOCKING_HANDOFF_GATE = "blocking_handoff_gate"
    READY_DEFERRED_SUCCESSOR = "ready_deferred_successor"
    OPEN_USER_TODO = "open_user_todo"
    USER_ACTION_OWNS_EMPTY_FRONTIER = "user_action_owns_empty_frontier"
    TODO_SUCCESSION_GAP = "todo_succession_gap"
    VISION_ACCEPTANCE_GAP = "vision_acceptance_gap"
    LONG_TODO_CHAIN = "long_todo_chain"
    CURRENT_AGENT_BLOCKER = "current_agent_blocker"
    MONITOR_NO_CHANGE_STREAK = "monitor_no_change_streak"
    NOT_MONITOR_ONLY = "not_monitor_only"
    NO_OPEN_MONITOR = "no_open_monitor"
    ADVANCEMENT_REMAINS = "advancement_remains"
    DUE_MONITOR_EXECUTION = "due_monitor_execution"
    FUTURE_MONITOR_WAIT = "future_monitor_wait"
    MONITOR_FRONTIER_EXHAUSTED = "monitor_frontier_exhausted"
    CAPABILITY_EVIDENCE_GAP = "capability_evidence_gap"


# Stable presentation indices for the v0 wire contract. Optional rules append
# here; their actual precedence is owned by the TypeScript interpreter.
GOAL_FRONTIER_REPLAN_RULE_ORDER = tuple(GoalFrontierReplanRule)


@dataclass(frozen=True)
class GoalFrontierReplanFacts:
    existing_replan_required: bool = False
    blocking_handoff_gate_count: int = 0
    ready_deferred_successor_count: int = 0
    successor_vision_required: bool = False
    blocking_user_open_count: int = 0
    user_open_count: int = 0
    succession_gap_count: int = 0
    succession_gap_acknowledged: bool = False
    vision_gap_acknowledged: bool = False
    agent_advancement_count: int = 0
    total_frontier_advancement: int = 0
    acceptance_gap_count: int = 0
    selectable_frontier_advancement: int = 0
    outcome_checkpoint_replan_required: bool = False
    long_todo_chain_triggered: bool = False
    current_agent_blocker_count: int = 0
    capability_gap_pending: bool = False
    monitor_no_change_streak_triggered: bool = False
    monitor_only_lane: bool = False
    monitor_count: int = 0
    monitor_due_count: int = 0
    monitor_schedule_gap_count: int = 0
    future_monitor_schedule_present: bool = False
    monitor_lane_semantically_valid: bool = True


@dataclass(frozen=True)
class GoalFrontierReplanRuleDecision:
    rule: GoalFrontierReplanRule
    derives_obligation: bool
    reason: str

    def to_payload(self) -> dict[str, object]:
        return {
            "schema_version": GOAL_FRONTIER_REPLAN_RULE_DECISION_SCHEMA_VERSION,
            "rule": self.rule.value,
            "rule_index": GOAL_FRONTIER_REPLAN_RULE_ORDER.index(self.rule),
            "derives_obligation": self.derives_obligation,
            "reason": self.reason,
        }


def _wire_mapping(value: PayloadView | None) -> Payload | None:
    if value is None:
        return None
    return dict(value) if not isinstance(value, dict) else value


def _wire_sequence(values: Sequence[PayloadView]) -> list[Payload]:
    return [dict(item) if not isinstance(item, dict) else item for item in values]


def _wire_obligation_inputs(
    *,
    agent_id: str | None,
    agent_counts: Mapping[str, int],
    future_schedule_present: bool,
    compact_acceptance_gaps: Sequence[PayloadView],
    succession_gap_items: Sequence[PayloadView],
    long_chain_observation: LongTodoChainObservation | None,
    long_chain_ack_decision: LongTodoChainAckDecision | None,
    monitor_no_change_trigger: Payload | None,
    capability_obligation: Payload | None,
    latest_replan_ack: PayloadView | None,
    prior_rearm_ack: PayloadView | None,
) -> Payload:
    return {
        "agent_id": agent_id,
        "agent_counts": dict(agent_counts),
        "future_schedule_present": bool(future_schedule_present),
        "compact_acceptance_gaps": _wire_sequence(compact_acceptance_gaps),
        "succession_gap_items": _wire_sequence(succession_gap_items),
        "long_chain_observation": (
            {
                "trigger": dict(long_chain_observation.trigger),
                "threshold": long_chain_observation.threshold,
                "trigger_count": long_chain_observation.trigger_count,
            }
            if long_chain_observation is not None
            else None
        ),
        "long_chain_ack_decision": (
            {
                "rearmed_after_obligation_id": (
                    long_chain_ack_decision.rearmed_after_obligation_id
                ),
            }
            if long_chain_ack_decision is not None
            else None
        ),
        "monitor_no_change_trigger": _wire_mapping(monitor_no_change_trigger),
        "capability_obligation": _wire_mapping(capability_obligation),
        "latest_replan_ack": _wire_mapping(latest_replan_ack),
        "prior_rearm_ack": _wire_mapping(prior_rearm_ack),
    }


def _evaluate(operation: str, **payload: object) -> Payload:
    response = effect_runtime_result(
        _POLICY_METHOD,
        {"schema_version": _POLICY_REQUEST_SCHEMA, "operation": operation, **payload},
    )
    if not isinstance(response, dict) or response.get("schema_version") != _POLICY_RESULT_SCHEMA:
        raise RuntimeError("TypeScript goal-frontier replan rules result shape mismatch")
    return response


def project_goal_outcomes(
    *, goal_id: str, lanes: Sequence[PayloadView],
    status_payload: PayloadView | None = None, run: PayloadView | None = None,
) -> list[dict]:
    """Share one Goal history across every observed agent, preserving lane order."""
    from .semantic_history import _run_history_goal

    if not lanes:
        return []
    status = None
    if status_payload is not None:
        goal = _run_history_goal(status_payload, goal_id=goal_id) or {}
        status = {"run_history": {"goals": [{
            key: goal.get(key) for key in ("id", "semantic_history", "latest_runs")
        }]}}
    result = _evaluate(
        "outcome_continuity", goal_id=goal_id, status_payload=status,
        run=_wire_mapping(run), lanes=_wire_sequence(lanes),
    )
    projections = result.get("projections")
    if not isinstance(projections, list) or len(projections) != len(lanes):
        raise RuntimeError("Invalid outcome continuity count")
    for projection in projections:
        for key in ("missing_gaps", "outcome_gaps", "completion_gaps"):
            gaps = projection.get(key) if isinstance(projection, dict) else None
            if not isinstance(gaps, list) or not all(isinstance(entry, dict) for entry in gaps):
                raise RuntimeError("Invalid outcome continuity projection")
    return projections


def project_outcome_continuity(
    *, goal_id: str, agent_id: str | None, agent_vision: PayloadView | None,
    status_payload: PayloadView | None = None, run: PayloadView | None = None,
    missing_checkpoint: PayloadView | None = None, agent_todo_summary: PayloadView | None = None,
    completed_todo_threshold: int | None = None,
) -> dict:
    """Use the same evidence projection for writeback and frontier reads."""
    return project_goal_outcomes(
        goal_id=goal_id, status_payload=status_payload, run=run, lanes=[{
            "agent_id": agent_id, "agent_vision": _wire_mapping(agent_vision),
            "missing_checkpoint": _wire_mapping(missing_checkpoint),
            "agent_todo_summary": {"recent_completed_advancement_items":
                (agent_todo_summary or {}).get("recent_completed_advancement_items")},
            "completed_todo_threshold": completed_todo_threshold,
        }],
    )[0]


def _decode_decision(raw: object) -> GoalFrontierReplanRuleDecision:
    if not isinstance(raw, Mapping):
        raise RuntimeError("TypeScript goal-frontier replan rules decision missing")
    return GoalFrontierReplanRuleDecision(
        rule=GoalFrontierReplanRule(str(raw["rule"])),
        derives_obligation=bool(raw["derives_obligation"]),
        reason=str(raw["reason"]),
    )


def select_goal_frontier_replan_rule(
    facts: GoalFrontierReplanFacts,
) -> GoalFrontierReplanRuleDecision:
    """Select the first matching goal-frontier rule in policy order."""
    response = _evaluate("select", facts=asdict(facts))
    return _decode_decision(response.get("decision"))


def build_rule_replan_obligation(
    rule: GoalFrontierReplanRule,
    *,
    agent_id: str | None,
    agent_counts: Mapping[str, int],
    future_schedule_present: bool,
    compact_acceptance_gaps: Sequence[PayloadView],
    succession_gap_items: Sequence[PayloadView],
    long_chain_observation: LongTodoChainObservation | None,
    long_chain_ack_decision: LongTodoChainAckDecision | None,
    monitor_no_change_trigger: Payload | None,
    capability_obligation: Payload | None,
    latest_replan_ack: PayloadView | None,
    prior_rearm_ack: PayloadView | None,
) -> Payload | None:
    """Build the autonomous replan obligation payload for a deriving frontier rule."""
    response = _evaluate(
        "build_obligation",
        rule=rule.value,
        **_wire_obligation_inputs(
            agent_id=agent_id,
            agent_counts=agent_counts,
            future_schedule_present=future_schedule_present,
            compact_acceptance_gaps=compact_acceptance_gaps,
            succession_gap_items=succession_gap_items,
            long_chain_observation=long_chain_observation,
            long_chain_ack_decision=long_chain_ack_decision,
            monitor_no_change_trigger=monitor_no_change_trigger,
            capability_obligation=capability_obligation,
            latest_replan_ack=latest_replan_ack,
            prior_rearm_ack=prior_rearm_ack,
        ),
    )
    return cast(Payload | None, response.get("obligation"))


def evaluate_goal_frontier_replan_obligation(
    facts: GoalFrontierReplanFacts,
    *,
    agent_id: str | None,
    agent_counts: Mapping[str, int],
    future_schedule_present: bool,
    compact_acceptance_gaps: Sequence[PayloadView],
    succession_gap_items: Sequence[PayloadView],
    long_chain_observation: LongTodoChainObservation | None,
    long_chain_ack_decision: LongTodoChainAckDecision | None,
    monitor_no_change_trigger: Payload | None,
    capability_obligation: Payload | None,
    latest_replan_ack: PayloadView | None,
    prior_rearm_ack: PayloadView | None,
) -> Payload | None:
    """Select the frontier rule and derive its obligation in a single TS crossing."""
    response = _evaluate(
        "evaluate",
        facts=asdict(facts),
        **_wire_obligation_inputs(
            agent_id=agent_id,
            agent_counts=agent_counts,
            future_schedule_present=future_schedule_present,
            compact_acceptance_gaps=compact_acceptance_gaps,
            succession_gap_items=succession_gap_items,
            long_chain_observation=long_chain_observation,
            long_chain_ack_decision=long_chain_ack_decision,
            monitor_no_change_trigger=monitor_no_change_trigger,
            capability_obligation=capability_obligation,
            latest_replan_ack=latest_replan_ack,
            prior_rearm_ack=prior_rearm_ack,
        ),
    )
    return cast(Payload | None, response.get("obligation"))
