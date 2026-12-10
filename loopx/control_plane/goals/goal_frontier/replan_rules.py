"""Goal-frontier replan rule selection: thin Python facade over the TypeScript owner."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from enum import Enum
from typing import cast

from ...effect_runtime import effect_runtime_result
from ...todos.succession_warning import TODO_SUCCESSION_WARNING_REASON_CODE
from ...work_items.autonomous_replan_obligation import (
    build_autonomous_replan_obligation_payload,
)
from .long_todo_chain import LongTodoChainAckDecision, LongTodoChainObservation
from .semantic_history import acknowledged_replan_obligation_id as _acknowledged_replan_obligation_id

Payload = dict[str, object]
PayloadView = Mapping[str, object]

GOAL_FRONTIER_REPLAN_RULE_DECISION_SCHEMA_VERSION = "goal_frontier_replan_rule_decision_v0"
AUTONOMOUS_REPLAN_OBLIGATION_SCHEMA_VERSION = "autonomous_replan_obligation_v0"
FRONTIER_EXHAUSTED_MONITOR_TRIGGER = "frontier_exhausted_monitor_lane"
TODO_SUCCESSION_GAP_TRIGGER = TODO_SUCCESSION_WARNING_REASON_CODE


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


# Stable presentation indices for the v0 wire contract.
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


def select_goal_frontier_replan_rule(
    facts: GoalFrontierReplanFacts,
) -> GoalFrontierReplanRuleDecision:
    """Delegate goal-frontier replan rule selection to the single TypeScript owner."""
    result = effect_runtime_result("goal.frontier_replan_rule.select", asdict(facts))
    if not isinstance(result, dict):
        raise TypeError("TypeScript goal-frontier replan rule decision is malformed")
    return GoalFrontierReplanRuleDecision(
        rule=GoalFrontierReplanRule(str(result["rule"])),
        derives_obligation=bool(result["derives_obligation"]),
        reason=str(result["reason"]),
    )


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
    """Delegate deriving frontier rule obligation assembly to the single TypeScript owner."""
    if rule is GoalFrontierReplanRule.CAPABILITY_EVIDENCE_GAP:
        return capability_obligation
    rearm_source = latest_replan_ack or prior_rearm_ack
    vision_rearmed_id = (
        _acknowledged_replan_obligation_id(dict(rearm_source) if isinstance(rearm_source, Mapping) else None)
        if rule is GoalFrontierReplanRule.VISION_ACCEPTANCE_GAP
        else None
    )
    if rule is GoalFrontierReplanRule.LONG_TODO_CHAIN:
        assert long_chain_observation is not None and long_chain_ack_decision is not None
    if rule is GoalFrontierReplanRule.MONITOR_NO_CHANGE_STREAK:
        assert monitor_no_change_trigger is not None
    result = effect_runtime_result(
        "goal.frontier_replan_rule.build_obligation_spec",
        {
            "rule": rule.value,
            "agent_id": agent_id,
            "agent_counts": dict(agent_counts),
            "future_schedule_present": future_schedule_present,
            "compact_acceptance_gaps": [dict(g) for g in compact_acceptance_gaps],
            "succession_gap_items": [dict(i) for i in succession_gap_items],
            "long_chain_observation": (
                {
                    "threshold": long_chain_observation.threshold,
                    "trigger_count": long_chain_observation.trigger_count,
                    "trigger": dict(long_chain_observation.trigger),
                }
                if long_chain_observation is not None
                else None
            ),
            "long_chain_rearmed_after_obligation_id": (
                long_chain_ack_decision.rearmed_after_obligation_id
                if long_chain_ack_decision is not None
                else None
            ),
            "monitor_no_change_trigger": (
                dict(monitor_no_change_trigger) if monitor_no_change_trigger is not None else None
            ),
            "vision_rearmed_after_obligation_id": vision_rearmed_id,
        },
    )
    spec = result.get("spec") if isinstance(result, dict) else None
    if not isinstance(spec, dict):
        raise TypeError("TypeScript goal-frontier rule obligation spec is malformed")
    return build_autonomous_replan_obligation_payload(
        schema_version=str(spec["schema_version"]),
        stall_threshold=int(spec["stall_threshold"]),
        trigger_count=int(spec["trigger_count"]),
        triggers=cast(list[PayloadView], spec["triggers"]),
        guidance_actions=cast(list[str], spec["guidance_actions"]),
        todo_actions=cast(list[PayloadView], spec["todo_actions"]),
        stop_condition=str(spec["stop_condition"]),
        recommended_action=str(spec["recommended_action"]),
        agent_id=cast(str | None, spec.get("agent_id")),
        include_agent_id=bool(spec.get("include_agent_id")),
        rearmed_after_obligation_id=cast(str | None, spec.get("rearmed_after_obligation_id")),
        extra_fields=cast(PayloadView | None, spec.get("extra_fields")),
    )
