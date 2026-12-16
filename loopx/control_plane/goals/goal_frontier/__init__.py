from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
import re

from ...agents.agent_scope import (
    agent_scope_blocking_handoff_gates,
    agent_scope_count_advancement_items as _count_advancement_items,
    agent_scope_item_claimed_by,
    agent_scope_item_claimed_by_agent_or_unclaimed,
)
from ...agents.runtime_model import peer_work_key, select_peer_for_work
from ...runtime.time import now_utc_iso
# Refs #4447: the todo contract owns this vocabulary; import it instead of
# restating the literal in every module that classifies a Todo.
from ...todos.contract import (
    TODO_TASK_CLASS_ADVANCEMENT,
    TODO_TASK_CLASS_MONITOR,
    normalize_todo_replan_obligation_id as normalize_todo_replan_obligation_id,
)
from ...todos.succession_warning import todo_succession_gap_items
from ...todos.todo_semantics import (
    todo_advancement_frontier_counts,
    todo_item_is_watch_only_monitor,
    todo_scoped_runnable_advancement_count,
    todo_summary_open_task_counts,
)
from ...todos.user_gate import open_todo_count as _open_todo_count
from ...work_items.autonomous_replan_ack import (
    autonomous_replan_ack_matches_frontier as autonomous_replan_ack_matches_frontier,
)
from ...work_items.autonomous_replan_policy import AUTONOMOUS_REPLAN_DEFAULT_STOP_CONDITION
from ...work_items.autonomous_replan_obligation import (
    MONITOR_NO_CHANGE_STREAK_THRESHOLD,
    build_autonomous_replan_obligation_payload,
    ensure_replan_novelty_policy,
    todo_lifecycle_settlement_obligation,
    with_replan_novelty_guidance,
)
from ...work_items.lifecycle_recovery import attach_receipt_replan_context
from ...work_items.replan_history_codec import project_replan_history
from ..goal_vision_policy import completed_todo_replan_threshold, goal_vision_repeats_advancement_until_closed
from ..goal_vision_read_model import (
    VISION_ACCEPTANCE_GAP_TRIGGER as VISION_ACCEPTANCE_GAP_TRIGGER,
    VISION_SUCCESSOR_GAP_TRIGGER as VISION_SUCCESSOR_GAP_TRIGGER,
    acceptance_gaps_from_agent_vision as acceptance_gaps_from_agent_vision,
    parse_vision_todo_delta_entries as parse_vision_todo_delta_entries,
)
from ..goal_vision_state import goal_vision_state_is_closed
from ..goal_vision_wait import build_goal_vision_wait_state
from . import outcome_continuity
from .acceptance import (
    incoming_delegation_gap,
    GOAL_ACCEPTANCE_HOLD_TRIGGERS,
    VISION_PROFILE_MISSING_TRIGGER as VISION_PROFILE_MISSING_TRIGGER,
    acceptance_gaps_from_agent_profile_requirement as acceptance_gaps_from_agent_profile_requirement,
    acceptance_gaps_from_held_goal_binding,
    acceptance_gaps_from_outcomes,
    project_legacy_acceptance_hold_ack,
)
from .ack_policy import (
    _replan_evidence_acknowledged as _replan_evidence_acknowledged,
    _succession_gap_acknowledged as _succession_gap_acknowledged,
    _vision_gap_acknowledged as _vision_gap_acknowledged,
    _vision_gap_acknowledgement,
    attach_rejected_replan_feedback,
    frontier_review_acknowledged,
    obligation_satisfied_by_ack,
    projected_autonomous_replan_ack_for_agent as projected_autonomous_replan_ack_for_agent,
    receipt_bound_delegation_successor_candidate,
    replan_successor_transition_ack,
)
from .fallback_source import (
    VISION_FRONTIER_TODO_DELTA_ACTIONS,  # noqa: F401
    FallbackDeclaration,  # noqa: F401
    FallbackTodoSource,
    agent_scoped_selectable_advancement_todo_ids,  # noqa: F401
    declared_fallback_gap_from_agent_vision,
    parse_fallback_declarations,  # noqa: F401
)
from .long_todo_chain import (
    LongTodoChainAckDecision,
    LongTodoChainObservation,
    evaluate_long_todo_chain,
)
from .projection import (
    AUTONOMOUS_REPLAN_DECISION_SCHEMA_VERSION as AUTONOMOUS_REPLAN_DECISION_SCHEMA_VERSION,
    AUTONOMOUS_REPLAN_REQUIRED_MODE as AUTONOMOUS_REPLAN_REQUIRED_MODE,
    GOAL_FRONTIER_PROJECTION_SCHEMA_VERSION as GOAL_FRONTIER_PROJECTION_SCHEMA_VERSION,
    VISION_CONTINUATION_AUDIT_SCHEMA_VERSION as VISION_CONTINUATION_AUDIT_SCHEMA_VERSION,
    VISION_GAP_JUDGE_SCHEMA_VERSION as VISION_GAP_JUDGE_SCHEMA_VERSION,
    GoalFrontierProjectionContext as GoalFrontierProjectionContext,
    _deferred_successors as _deferred_successors,
    autonomous_replan_is_required as autonomous_replan_is_required,
    build_autonomous_replan_decision as build_autonomous_replan_decision,
    build_autonomous_replan_recommendation as build_autonomous_replan_recommendation,
    build_goal_frontier_projection as build_goal_frontier_projection,
    build_vision_continuation_audit as build_vision_continuation_audit,
    build_vision_gap_judge as build_vision_gap_judge,
    compact_replan_obligation as compact_replan_obligation,
    safe_non_negative_int as safe_non_negative_int,
)
from .replan_rules import (
    AUTONOMOUS_REPLAN_OBLIGATION_SCHEMA_VERSION as AUTONOMOUS_REPLAN_OBLIGATION_SCHEMA_VERSION,
    FRONTIER_EXHAUSTED_MONITOR_TRIGGER as FRONTIER_EXHAUSTED_MONITOR_TRIGGER,
    TODO_SUCCESSION_GAP_TRIGGER as TODO_SUCCESSION_GAP_TRIGGER,
    GoalFrontierReplanFacts,
    build_rule_replan_obligation,
    select_goal_frontier_replan_rule,
)
from .semantic_history import (
    _latest_runs_for_goal,
    acknowledged_replan_obligation_id as _acknowledged_replan_obligation_id,  # noqa: F401
    latest_agent_vision_from_runs as latest_agent_vision_from_runs,
    latest_agent_vision_from_status_payload,
    latest_autonomous_replan_ack_from_status_payload as latest_autonomous_replan_ack_from_status_payload,
    latest_missing_vision_checkpoint_from_status_payload,
    latest_replan_ack_feedback_from_status_payload as latest_replan_ack_feedback_from_status_payload,
    receipt_bound_replan_ack_history as receipt_bound_replan_ack_history,
    receipt_bound_replan_source_acks,
    resolve_replan_ack_history_state,
)
from .terminal import (
    GOAL_TERMINAL_SOURCE_COMPLETENESS_SCHEMA_VERSION,  # noqa: F401
    GOAL_TERMINAL_STATE_SCHEMA_VERSION,  # noqa: F401
    VISION_CHECKPOINT_NO_FOLLOWUP_RESOLUTION,  # noqa: F401
    _terminal_no_followup_resolves_vision_checkpoint,
    derive_goal_terminal_state,
    goal_frontier_is_terminal_no_followup as goal_frontier_is_terminal_no_followup,  # noqa: F401
)

Payload = dict[str, object]
PayloadView = Mapping[str, object]

AUTONOMOUS_REPLAN_SCOPE_SCHEMA_VERSION = "autonomous_replan_scope_v0"

_REPLAN_OWNER_KEYS = ("agent_id", "claimed_by", "bound_agent", "owner_agent", "target_agent", "blocks_agent")


def _as_dict(value: object) -> Payload:
    return value if isinstance(value, dict) else {}


def _opt_dict(value: object) -> Payload | None:
    return value if isinstance(value, dict) else None


def _dict_items(value: object) -> list[Payload]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        return []
    return [item for item in value if isinstance(item, dict)]


def _opt_str(value: object) -> str | None:
    text = str(value or "").strip()
    return text or None


def select_autonomous_replan_obligation(
    item: PayloadView, project_asset: PayloadView | None = None, *, agent_id: str | None = None,
) -> Payload | None:
    sources: tuple[PayloadView, ...] = (item, project_asset if isinstance(project_asset, dict) else {})
    safe_agent_id = _opt_str(agent_id)
    if safe_agent_id:
        for source in sources:
            obligations = _opt_dict(source.get("autonomous_replan_obligations_by_agent"))
            if obligations is not None and (value := _opt_dict(obligations.get(safe_agent_id))) is not None:
                return value
    for source in sources:
        if (value := _opt_dict(source.get("autonomous_replan_obligation"))) is not None:
            return value
    return None


def align_autonomous_replan_guidance_with_acceptance_policy(
    replan_obligation: Payload | None, *, acceptance_gaps: Sequence[PayloadView] | None,
) -> Payload | None:
    """Remove wait-only guidance when the active vision requires advancement."""
    if not isinstance(replan_obligation, dict):
        return replan_obligation
    trigger_kinds = {_opt_str(t.get("kind")) or "" for t in _dict_items(replan_obligation.get("triggers"))}
    if "blocked_successor_no_progress_repeat" not in trigger_kinds or not any(
        goal_vision_repeats_advancement_until_closed(gap.get("advancement_policy"))
        for gap in _dict_items(acceptance_gaps)
    ):
        return replan_obligation

    raw_actions = replan_obligation.get("todo_actions")
    todo_actions = raw_actions if isinstance(raw_actions, list) else []
    aligned = dict(replan_obligation)
    aligned["guidance_actions"] = ["discover_safe_successor", "create_runnable_todo", "successor_or_supersede"]
    aligned["todo_actions"] = [
        {
            **action,
            "text": (
                "discover and promote one safe in-scope evidence-backed runnable "
                "todo, or replace the blocked successor through an explicit "
                "successor/supersede transition"
            ),
        }
        if isinstance(action, dict) and action.get("action") == "add" and action.get("role") == "agent"
        else action
        for action in todo_actions
    ]
    aligned["recommended_action"] = with_replan_novelty_guidance(
        "run a bounded autonomous replan for the exact blocked successor: "
        "create or claim one safe in-scope runnable advancement todo, or record "
        "an explicit successor/supersede transition; a maintenance-only "
        "continuation does not satisfy a repeat-until-closed vision"
    )
    aligned["satisfying_semantic_outcomes"] = [
        "fresh_vision_path_outcome", "new_runnable_successor", "new_concrete_blocker",
        "coverage_backed_exploration_exhausted", "coverage_backed_no_followup",
    ]
    return aligned


def _normalize_replan_agent_id(value: object) -> str | None:
    return _opt_str(value)


def _autonomous_replan_owner_agent_ids(replan_obligation: PayloadView | None) -> list[str]:
    if not isinstance(replan_obligation, dict):
        return []
    sources: list[PayloadView] = [replan_obligation, *_dict_items(replan_obligation.get("triggers"))]
    return list(dict.fromkeys(
        owner
        for source in sources
        for key in _REPLAN_OWNER_KEYS
        if (owner := _normalize_replan_agent_id(source.get(key))) is not None
    ))


def autonomous_replan_scope_decision(
    replan_obligation: PayloadView | None,
    *,
    agent_id: str | None,
    registered_agent_ids: Sequence[str] | None = None,
) -> Payload:
    """Return whether a replan obligation belongs to this agent lane.

    Explicit agent-owned replans are consumed only by that agent. Unscoped
    goal-level replans are deterministically assigned to one registered peer.
    """
    normalized_agent_id = _normalize_replan_agent_id(agent_id)
    owners = _autonomous_replan_owner_agent_ids(replan_obligation)
    required = autonomous_replan_is_required(replan_obligation)
    selected_peer_agent: str | None = None
    if not required:
        applies, scope = False, "not_required"
    elif not normalized_agent_id:
        applies, scope = True, "unscoped_quota_call"
    elif owners:
        applies, scope = normalized_agent_id in owners, "explicit_agent_owner"
    else:
        obligation_dict = _as_dict(replan_obligation)
        selected_peer_agent = select_peer_for_work(
            registered_agent_ids or [],
            # Display evidence and prose are mutable projections, not work
            # identity. Normalize before both selection and permission checks.
            work_key=peer_work_key(
                {
                    "obligation_id": obligation_dict.get("obligation_id")
                    or ensure_replan_novelty_policy(obligation_dict)["obligation_id"],
                },
                fallback="autonomous_replan",
            ),
        )
        applies = bool(selected_peer_agent and normalized_agent_id == selected_peer_agent)
        scope = "deterministic_peer_assignment"
    return {
        "schema_version": AUTONOMOUS_REPLAN_SCOPE_SCHEMA_VERSION,
        "required": required, "applies": applies, "scope": scope,
        "agent_id": normalized_agent_id, "agent_model": "peer_v1",
        "owner_agent_ids": owners, "selected_peer_agent": selected_peer_agent,
    }


_PERIODIC_REPORT_REVIEW_BINDING_RE = re.compile(r"^periodic-report-review:r[a-f0-9]{64}$")


def _is_bound_periodic_report_review_todo(item: PayloadView) -> bool:
    if str(item.get("role") or "").strip().lower() != "user":
        return False
    if str(item.get("task_class") or "").strip() != "user_action":
        return False
    if str(item.get("action_kind") or "").strip() != "review_periodic_report":
        return False
    binding_ref = item.get("capability_binding_ref")
    return isinstance(binding_ref, str) and bool(_PERIODIC_REPORT_REVIEW_BINDING_RE.fullmatch(binding_ref))


def _blocking_user_open_count(summary: Payload | None) -> int:
    if not isinstance(summary, dict):
        return 0
    gate_items = summary.get("gate_open_items")
    if isinstance(gate_items, list):
        return sum(1 for item in gate_items if isinstance(item, dict) and _todo_item_is_actionable_open(item))
    # Legacy or partial summaries without typed gate projection fail closed.
    return _open_todo_count(summary)


def _frontier_owning_user_open_count(summary: Payload | None) -> int:
    """Exclude passive periodic-report reading-queue items from owning an empty frontier."""
    open_count = _open_todo_count(summary)
    if not isinstance(summary, dict) or open_count <= 0:
        return open_count
    passive_count = summary.get("periodic_report_review_open_count")
    if isinstance(passive_count, int) and not isinstance(passive_count, bool) and passive_count >= 0:
        return max(0, open_count - passive_count)
    gate_items = summary.get("gate_open_items")
    action_items = summary.get("user_action_items")
    if isinstance(gate_items, list) and isinstance(action_items, list):
        actionable_gates = [
            item for item in gate_items if isinstance(item, dict) and _todo_item_is_actionable_open(item)
        ]
        actionable_actions = [
            item for item in action_items if isinstance(item, dict) and _todo_item_is_actionable_open(item)
        ]
        if len(actionable_gates) + len(actionable_actions) == open_count:
            return len(actionable_gates) + sum(
                1
                for item in actionable_actions
                if not _is_bound_periodic_report_review_todo(item)
            )
    return open_count


def _todo_item_is_actionable_open(item: PayloadView) -> bool:
    if item.get("done") is True:
        return False
    return str(item.get("status") or "open").strip().lower() in {"", "open", "todo", "active", "pending"}


def _todo_task_class(item: PayloadView) -> str:
    return str(item.get("task_class") or "").strip()


def _summary_task_counts(summary: Payload | None) -> dict[str, int]:
    open_count = _open_todo_count(summary)
    if not isinstance(summary, dict):
        return {"open": open_count, "advancement": 0, "monitor": 0, "monitor_due": 0, "watch_only_monitor_due": 0}
    executable = summary.get("executable_backlog_items")
    monitor_open = summary.get("monitor_open_items")
    open_monitors = [i for i in _dict_items(monitor_open) if _todo_item_is_actionable_open(i)] if isinstance(monitor_open, list) else []
    if isinstance(summary.get("watch_only_monitor_count"), int):
        watch_only_count = safe_non_negative_int(summary.get("watch_only_monitor_count"))
    elif isinstance(monitor_open, list):
        watch_only_count = sum(1 for item in open_monitors if todo_item_is_watch_only_monitor(item))
    else:
        watch_only_count = 0
    if isinstance(summary.get("convergence_open_count"), int):
        open_count = safe_non_negative_int(summary.get("convergence_open_count"))
    else:
        # Compatibility-only fallback for summaries produced before the typed
        # TypeScript lane owner exposed convergence_open_count.
        open_count = max(0, open_count - watch_only_count)
    work_counts = todo_summary_open_task_counts(summary) if summary.get("work_counts") is not None else None
    if isinstance(work_counts, dict):
        advancement_count = safe_non_negative_int(work_counts.get("advancement"))
        monitor_count = max(0, safe_non_negative_int(work_counts.get("monitor")) - watch_only_count)
    else:
        advancement_count = (
            _count_advancement_items(executable)
            if isinstance(executable, list)
            else safe_non_negative_int(summary.get("claimed_advancement_open_count"))
            + sum(1 for i in _dict_items(summary.get("unclaimed_priority_open_items")) if _todo_task_class(i) == TODO_TASK_CLASS_ADVANCEMENT)
        )
        monitor_count = (
            sum(1 for i in open_monitors if _todo_task_class(i) == TODO_TASK_CLASS_MONITOR and not todo_item_is_watch_only_monitor(i))
            if isinstance(monitor_open, list)
            else safe_non_negative_int(summary.get("claimed_monitor_open_count"))
        )
    watch_only_due = safe_non_negative_int(summary.get("watch_only_monitor_due_count"))
    return {
        "open": open_count,
        "advancement": advancement_count,
        "monitor": monitor_count,
        "monitor_due": max(0, safe_non_negative_int(summary.get("monitor_due_count")) - watch_only_due),
        "watch_only_monitor_due": watch_only_due,
    }


def _monitor_no_change_streak_trigger(
    agent_todo_summary: Payload | None, *, agent_id: str | None,
) -> Payload | None:
    if not isinstance(agent_todo_summary, dict):
        return None
    monitor_items = agent_todo_summary.get("monitor_open_items")
    if not isinstance(monitor_items, list):
        return None
    eligible = [
        item for item in monitor_items
        if isinstance(item, dict)
        and _todo_item_is_actionable_open(item)
        and _todo_task_class(item) == TODO_TASK_CLASS_MONITOR
        and not todo_item_is_watch_only_monitor(item)
        and (not agent_id or agent_scope_item_claimed_by(item) == agent_id)
    ]
    if not eligible:
        return None
    # The enclosing frontier already established that no advancement is
    # selectable. Keep its eligibility facts, but share count/expiry/winner
    # selection and the existing public trigger with the typed replan owner.
    return project_replan_history(
        operation="frontier_monitor_streak",
        agent_id=agent_id,
        agent_todos={"monitor_open_items": eligible},
        streak_threshold=MONITOR_NO_CHANGE_STREAK_THRESHOLD,
    )


def _frontier_advancement_counts(
    *, agent_todo_summary: Payload | None, agent_id: str | None,
) -> dict[str, int]:
    return todo_advancement_frontier_counts(agent_todo_summary, agent_id=agent_id)


def _is_continuous_monitor_lane(work_lane_contract: PayloadView | None) -> bool:
    return bool(work_lane_contract and work_lane_contract.get("lane") == TODO_TASK_CLASS_MONITOR)


def _is_monitor_only_lane(work_lane_contract: PayloadView | None) -> bool:
    return bool(
        work_lane_contract is not None
        and _is_continuous_monitor_lane(work_lane_contract)
        and (
            work_lane_contract.get("must_attempt_work") is False
            or work_lane_contract.get("monitor_kind") == "todo_monitor_due"
        )
    )


def _monitor_only_lane_has_future_schedule(agent_todo_summary: PayloadView | None) -> bool:
    if not isinstance(agent_todo_summary, dict):
        return False
    if "monitor_due_count" not in agent_todo_summary or "monitor_schedule_gap_count" not in agent_todo_summary:
        return False
    if safe_non_negative_int(agent_todo_summary.get("monitor_due_count")) > 0:
        return False
    if safe_non_negative_int(agent_todo_summary.get("monitor_schedule_gap_count")) > 0:
        return False
    monitor_items = agent_todo_summary.get("monitor_open_items")
    return isinstance(monitor_items, list) and len(monitor_items) > 0


def _blocking_handoff_gate_count(agent_todo_summary: Payload | None, *, agent_id: str | None) -> int:
    if not agent_id or not isinstance(agent_todo_summary, dict):
        return 0
    return len(agent_scope_blocking_handoff_gates(agent_todo_summary, agent_id=agent_id))


def _ready_deferred_successor_count(agent_todo_summary: Payload | None, *, agent_id: str | None) -> int:
    if not isinstance(agent_todo_summary, dict):
        return 0
    current_count = safe_non_negative_int(agent_todo_summary.get("current_agent_deferred_resume_count"))
    unclaimed_count = safe_non_negative_int(agent_todo_summary.get("unclaimed_deferred_resume_count"))
    if current_count or unclaimed_count:
        return current_count + unclaimed_count
    return sum(
        1 for item in _dict_items(agent_todo_summary.get("deferred_resume_candidates"))
        if agent_scope_item_claimed_by_agent_or_unclaimed(item, agent_id=agent_id)
    )


def _evaluate_long_chain_with_rearm(
    *, agent_todo_summary: Payload | None, agent_counts: dict[str, int], frontier_counts: dict[str, int],
    agent_id: str | None, agent_todo_source_items: list[Payload] | None,
    latest_replan_ack: Payload | None, prior_rearm_ack: Payload | None,
    current_transition_replan_ack: Payload | None,
) -> tuple[LongTodoChainObservation | None, LongTodoChainAckDecision | None]:
    def evaluate(ack: Payload | None) -> tuple[LongTodoChainObservation | None, LongTodoChainAckDecision | None]:
        return evaluate_long_todo_chain(
            agent_todo_summary=agent_todo_summary, agent_counts=agent_counts,
            frontier_counts=frontier_counts, agent_id=agent_id,
            agent_todo_source_items=agent_todo_source_items, latest_replan_ack=ack,
        )

    observation, ack_decision = evaluate(current_transition_replan_ack or latest_replan_ack)
    if (
        ack_decision and not ack_decision.acknowledged
        and ack_decision.rearmed_after_obligation_id is None and prior_rearm_ack is not None
    ):
        _, prior_decision = evaluate(prior_rearm_ack)
        if prior_decision and not prior_decision.acknowledged and prior_decision.rearmed_after_obligation_id is not None:
            ack_decision = LongTodoChainAckDecision(
                acknowledged=False, rearmed_after_obligation_id=prior_decision.rearmed_after_obligation_id,
            )
    return observation, ack_decision


def derive_goal_frontier_replan_obligation_from_summaries(
    *,
    user_todo_summary: Payload | None,
    agent_todo_summary: Payload | None,
    work_lane_contract: PayloadView | None,
    agent_id: str | None,
    existing_replan_obligation: PayloadView | None,
    agent_todo_source_items: list[Payload] | None = None,
    latest_replan_ack: Payload | None = None,
    prior_rearm_ack: Payload | None = None,
    current_transition_replan_ack: Payload | None = None,
    acceptance_gaps: list[Payload] | None = None,
    monitor_lane_semantically_valid: bool = True,
    capability_obligation: Payload | None = None,
    vision_settlement_query: bool = False,
    vision_acknowledgement: Payload | None = None,
    _frontier_counts: dict[str, int] | None = None,
    _idle_delegation_revision: str | None = None,
) -> Payload | None:
    """Return a compact replan obligation when the goal frontier has no advancement.

    This keeps the per-goal completion/replan rule in the goal-frontier policy
    seam. Quota should consume the resulting obligation instead of embedding
    monitor/vision semantics in its scheduler path.
    """
    agent_counts = _summary_task_counts(agent_todo_summary)
    # Only the enclosing context reduction supplies this fresh, same-agent
    # snapshot. Standalone callers still classify their current source.
    frontier_counts = (
        _frontier_counts if _frontier_counts is not None
        else _frontier_advancement_counts(agent_todo_summary=agent_todo_summary, agent_id=agent_id)
    )
    total_frontier_advancement = sum(frontier_counts.values())
    selectable_frontier_advancement = (
        frontier_counts["current_agent_claimed_advancement_count"] + frontier_counts["unclaimed_advancement_count"]
    )
    monitor_no_change_trigger = (
        _monitor_no_change_streak_trigger(agent_todo_summary, agent_id=agent_id)
        if selectable_frontier_advancement == 0 else None
    )
    compact_acceptance_gaps = sorted(
        _dict_items(acceptance_gaps),
        # An enforced hold must survive the bounded trigger projection. Its
        # exact checkpoint is required to settle; generic vision gaps follow.
        key=lambda gap: gap.get("kind") not in GOAL_ACCEPTANCE_HOLD_TRIGGERS,
    )
    delegations = [gap for gap in compact_acceptance_gaps if gap.get("kind") == "unlinked_incoming_delegation"]
    if delegations:
        scoped = [gap.get("frontier_revision") for gap in delegations if gap.get("agent_id") == agent_id]
        # A qualified review affects this decision only. Retain all commitments.
        runnable = (0 if _idle_delegation_revision and _idle_delegation_revision in scoped else
                    todo_scoped_runnable_advancement_count(agent_todo_summary, agent_id=agent_id))
        if runnable is not None:
            selectable_frontier_advancement = runnable
    elif any(gap.get("vision_todo_ids") for gap in compact_acceptance_gaps):
        # Diagnostic claim counts retain executor-excluded work. A causal
        # acceptance obligation needs an actually selectable Todo identity.
        selectable_frontier_advancement = len(
            agent_scoped_selectable_advancement_todo_ids(agent_todo_summary, agent_id=agent_id)
        )
    gap_kinds = {gap.get("kind") for gap in compact_acceptance_gaps}
    successor_vision_required = bool(gap_kinds & {VISION_SUCCESSOR_GAP_TRIGGER, VISION_PROFILE_MISSING_TRIGGER})
    succession_gap_items = (
        [] if vision_settlement_query else todo_succession_gap_items(agent_todo_summary, agent_id=agent_id)
    )
    long_chain_observation, long_chain_ack_decision = _evaluate_long_chain_with_rearm(
        agent_todo_summary=agent_todo_summary, agent_counts=agent_counts, frontier_counts=frontier_counts,
        agent_id=agent_id, agent_todo_source_items=agent_todo_source_items,
        latest_replan_ack=latest_replan_ack, prior_rearm_ack=prior_rearm_ack,
        current_transition_replan_ack=current_transition_replan_ack,
    )
    summary_map = _as_dict(agent_todo_summary)
    replan_rule = select_goal_frontier_replan_rule(
        GoalFrontierReplanFacts(
            existing_replan_required=autonomous_replan_is_required(existing_replan_obligation),
            blocking_handoff_gate_count=_blocking_handoff_gate_count(agent_todo_summary, agent_id=agent_id),
            ready_deferred_successor_count=_ready_deferred_successor_count(agent_todo_summary, agent_id=agent_id),
            successor_vision_required=successor_vision_required,
            blocking_user_open_count=_blocking_user_open_count(user_todo_summary),
            user_open_count=_frontier_owning_user_open_count(user_todo_summary),
            succession_gap_count=len(succession_gap_items),
            succession_gap_acknowledged=_succession_gap_acknowledged(succession_gap_items, latest_replan_ack),
            vision_gap_acknowledged=(
                vision_acknowledgement["acknowledged"] is True if vision_acknowledgement is not None
                else _vision_gap_acknowledged(compact_acceptance_gaps, latest_replan_ack)
            ),
            agent_advancement_count=agent_counts.get("advancement", 0),
            total_frontier_advancement=total_frontier_advancement,
            acceptance_gap_count=len(compact_acceptance_gaps),
            # An already-admitted vision review may create its successor before
            # writeback. Reconstruct its source only for exact receipt validation;
            # this query never replaces the ordinary frontier decision.
            selectable_frontier_advancement=0 if vision_settlement_query else selectable_frontier_advancement,
            outcome_checkpoint_replan_required=outcome_continuity.VISION_OUTCOME_CHECKPOINT_REQUIRED_TRIGGER in gap_kinds,
            long_todo_chain_triggered=bool(
                long_chain_observation is not None and long_chain_ack_decision is not None
                and not long_chain_ack_decision.acknowledged
            ),
            current_agent_blocker_count=safe_non_negative_int(summary_map.get("current_agent_blocker_count")),
            capability_gap_pending=bool(capability_obligation and capability_obligation.get("required") is True),
            monitor_no_change_streak_triggered=monitor_no_change_trigger is not None,
            monitor_only_lane=_is_monitor_only_lane(work_lane_contract),
            monitor_count=agent_counts.get("monitor", 0),
            monitor_due_count=safe_non_negative_int(summary_map.get("monitor_due_count")),
            monitor_schedule_gap_count=safe_non_negative_int(summary_map.get("monitor_schedule_gap_count")),
            future_monitor_schedule_present=_monitor_only_lane_has_future_schedule(agent_todo_summary),
            monitor_lane_semantically_valid=monitor_lane_semantically_valid,
        )
    )
    if not replan_rule.derives_obligation:
        return None
    return build_rule_replan_obligation(
        replan_rule.rule,
        agent_id=agent_id,
        agent_counts=agent_counts,
        future_schedule_present=_monitor_only_lane_has_future_schedule(agent_todo_summary),
        compact_acceptance_gaps=compact_acceptance_gaps,
        succession_gap_items=succession_gap_items,
        long_chain_observation=long_chain_observation,
        long_chain_ack_decision=long_chain_ack_decision,
        monitor_no_change_trigger=monitor_no_change_trigger,
        capability_obligation=capability_obligation,
        latest_replan_ack=latest_replan_ack,
        prior_rearm_ack=prior_rearm_ack,
    )


def build_goal_frontier_projection_from_summaries(
    *, goal_id: str, agent_id: str | None, user_todo_summary: Payload | None,
    agent_todo_summary: Payload | None, work_lane_contract: PayloadView | None,
    replan_obligation: PayloadView | None, acceptance_gaps: Sequence[PayloadView] | None = None,
    vision_wait_state: PayloadView | None = None, fallback_gaps: list[Payload] | None = None,
    todo_backlog_hygiene: PayloadView | None = None,
    _frontier_counts: dict[str, int] | None = None,
) -> Payload:
    user_counts = _summary_task_counts(user_todo_summary)
    agent_counts = _summary_task_counts(agent_todo_summary)
    # Only the enclosing context reduction supplies this fresh, same-agent
    # snapshot. Standalone callers still classify their current source.
    frontier_counts = (
        _frontier_counts if _frontier_counts is not None
        else _frontier_advancement_counts(agent_todo_summary=agent_todo_summary, agent_id=agent_id)
    )
    selectable = frontier_counts["current_agent_claimed_advancement_count"] + frontier_counts["unclaimed_advancement_count"]
    monitor_only_lane = bool(
        _is_monitor_only_lane(work_lane_contract)
        and agent_counts.get("monitor", 0) > 0 and agent_counts.get("advancement", 0) == 0
        and (selectable == 0 if agent_id else sum(frontier_counts.values()) == 0)
    )
    projection = build_goal_frontier_projection(
        goal_id=goal_id, agent_id=agent_id, user_counts=user_counts, agent_counts=agent_counts,
        current_agent_claimed_advancement_count=frontier_counts["current_agent_claimed_advancement_count"],
        unclaimed_advancement_count=frontier_counts["unclaimed_advancement_count"],
        other_agent_claimed_advancement_count=frontier_counts["other_agent_claimed_advancement_count"],
        monitor_only_lane=monitor_only_lane, replan_obligation=replan_obligation,
        acceptance_gaps=acceptance_gaps, vision_wait_state=vision_wait_state, fallback_gaps=fallback_gaps,
        deferred_successors=_deferred_successors(agent_todo_summary, agent_id=agent_id),
        todo_backlog_hygiene=todo_backlog_hygiene,
    )
    source_completeness, terminal_state = derive_goal_terminal_state(
        user_todo_summary=user_todo_summary, agent_todo_summary=agent_todo_summary, projection=projection,
    )
    work_counts = _opt_dict(_as_dict(agent_todo_summary).get("work_counts"))
    _as_dict(projection["normalized_progress"]).update({
        "agent_counts_complete": work_counts is not None and work_counts.get("complete") is True,
        "agent_unclassified_open_count": work_counts.get("hidden") if work_counts is not None else None,
    })
    if terminal_state:
        projection["source_completeness"] = source_completeness
        projection["terminal_state"] = terminal_state
    return projection


def _collect_source_acceptance_gaps(
    *, goal_id: str, agent_id: str | None, goal_status: str | None, status_payload: Payload,
    project_asset: PayloadView | None, user_todo_summary: Payload | None,
    agent_todo_summary: Payload | None, agent_todo_source_items: list[Payload] | None,
    agent_profile: PayloadView | None, latest_agent_vision: Payload | None,
) -> list[Payload]:
    latest_missing_checkpoint = latest_missing_vision_checkpoint_from_status_payload(status_payload, goal_id=goal_id, agent_id=agent_id)
    latest_vision_checkpoint = outcome_continuity.latest_outcome_vision_checkpoint_from_status_payload(status_payload, goal_id=goal_id, agent_id=agent_id)
    execution_profile = _opt_dict(_as_dict(project_asset).get("execution_profile"))
    completion_gaps = (
        [] if _as_dict(execution_profile).get("replan_after_effective_turns") is not None
        else outcome_continuity.acceptance_gaps_from_todo_completion_checkpoint(
            latest_agent_vision, latest_vision_checkpoint,
            agent_todo_summary=agent_todo_summary, agent_id=agent_id,
            completed_todo_threshold=completed_todo_replan_threshold(execution_profile),
        )
    )
    gaps = (
        acceptance_gaps_from_agent_profile_requirement(
            agent_profile, agent_id=agent_id, agent_vision=latest_agent_vision, missing_checkpoint=latest_missing_checkpoint,
        )
        + acceptance_gaps_from_agent_vision(latest_agent_vision, goal_status=goal_status)
        + outcome_continuity.acceptance_gaps_from_vision_checkpoint(latest_missing_checkpoint)
        + outcome_continuity.acceptance_gaps_from_outcome_checkpoint(latest_agent_vision, latest_vision_checkpoint)
        + completion_gaps
        + acceptance_gaps_from_outcomes(agent_todo_summary, agent_id=agent_id)
        + acceptance_gaps_from_held_goal_binding(agent_todo_summary, agent_todo_source_items, agent_id=agent_id)
    )
    if _terminal_no_followup_resolves_vision_checkpoint(
        user_todo_summary=user_todo_summary, agent_todo_summary=agent_todo_summary, checkpoint=latest_missing_checkpoint,
    ):
        return [gap for gap in gaps if gap.get("kind") != outcome_continuity.VISION_CHECKPOINT_MISSING_TRIGGER]
    return gaps


def _collect_historical_ack_candidates(
    scoped_ack_history: object, latest_agent_replan_ack: Payload | None, receipt_bound_replan_obligation_id: str | None,
) -> list[Payload]:
    candidates: list[Payload] = [{"historical_ack": dict(c)} for c in _dict_items(scoped_ack_history)[:8]]
    if latest_agent_replan_ack is not None and receipt_bound_replan_obligation_id:
        candidates.append({"historical_ack": latest_agent_replan_ack})
    return candidates


def _reconstruct_receipt_bound_candidates(
    *, goal_id: str, agent_id: str | None, status_payload: Payload, user_todo_summary: Payload | None,
    agent_todo_summary: Payload | None, work_lane_contract: PayloadView | None,
    agent_todo_source_items: list[Payload] | None, acceptance_gaps: list[Payload],
    frontier_counts: dict[str, int], live: Payload | None, receipt_bound_replan_obligation_id: str | None,
    receipt_bound_guard_recorded_at: str | None, unbound_vision_observed_at: str | None,
) -> tuple[Payload | None, Payload | None]:
    # Completing the last Todo can put lifecycle work ahead of an admitted Vision review.
    # Rebuild its exact digest for the guarded Turn only. Live scheduling keeps the lifecycle rule.
    vision_candidate: Payload | None = None
    if receipt_bound_replan_obligation_id and (
        live is None or (
            live.get("obligation_id") != receipt_bound_replan_obligation_id
            and acceptance_gaps and todo_lifecycle_settlement_obligation(live) is not None
        )
    ):
        for source_ack_candidate in receipt_bound_replan_source_acks(
            status_payload, goal_id=goal_id, agent_id=agent_id, recorded_before=receipt_bound_guard_recorded_at,
        ):
            source = derive_goal_frontier_replan_obligation_from_summaries(
                user_todo_summary=user_todo_summary, agent_todo_summary=agent_todo_summary,
                work_lane_contract=work_lane_contract, agent_id=agent_id,
                existing_replan_obligation=None, agent_todo_source_items=agent_todo_source_items,
                latest_replan_ack=source_ack_candidate, acceptance_gaps=acceptance_gaps,
                vision_acknowledgement=_vision_gap_acknowledgement(
                    acceptance_gaps, source_ack_candidate, unbound_vision_observed_at=unbound_vision_observed_at,
                ),
                vision_settlement_query=True, _frontier_counts=frontier_counts,
            )
            if _as_dict(source).get("obligation_id") == receipt_bound_replan_obligation_id:
                source_ack = replan_successor_transition_ack(
                    agent_todo_summary, agent_id=agent_id, replan_obligation=source,
                    agent_todo_items=agent_todo_source_items,
                )
                vision_candidate = {
                    "obligation": source, "ack": source_ack, "reconstructed_vision_review": True,
                }
                break

    lifecycle_candidate: Payload | None = None
    if receipt_bound_replan_obligation_id and receipt_bound_guard_recorded_at:
        from ...work_items.lifecycle_recovery import receipt_bound_lifecycle_candidate

        lifecycle_candidate = receipt_bound_lifecycle_candidate(
            selected_obligation_id=receipt_bound_replan_obligation_id,
            guard_recorded_at=receipt_bound_guard_recorded_at, agent_id=agent_id,
            items=agent_todo_source_items or [],
            derive=lambda summary: derive_goal_frontier_replan_obligation_from_summaries(
                user_todo_summary=None, agent_todo_summary=summary,
                work_lane_contract=work_lane_contract, agent_id=agent_id,
                existing_replan_obligation=None, agent_todo_source_items=agent_todo_source_items,
                # Reconstruct the admitted closed-row source, not the current
                # frontier: independent agent work or user gates may have arrived
                # after admission. This candidate still requires the original
                # obligation digest; live gates retain authority over new work.
            ),
        )
    return vision_candidate, lifecycle_candidate


def _resolve_frontier_obligation_ack(
    *, bounded_research: PayloadView, frontier_replan_obligation: Payload | None,
    agent_todo_summary: Payload | None, agent_id: str | None,
    agent_todo_source_items: list[Payload] | None,
) -> tuple[list[Payload], Payload | None]:
    capability_transitions = _dict_items(bounded_research.get("settlement_transitions"))
    frontier_dict = _as_dict(frontier_replan_obligation)
    if frontier_dict.get("capability_guard"):
        frontier_id = frontier_dict.get("obligation_id")
        ack = next(
            (
                _opt_dict(c.get("ack")) for c in capability_transitions
                if _as_dict(c.get("obligation")).get("obligation_id") == frontier_id
            ),
            None,
        )
    else:
        ack = replan_successor_transition_ack(
            agent_todo_summary, agent_id=agent_id, replan_obligation=frontier_replan_obligation,
            agent_todo_items=agent_todo_source_items,
        )
    return capability_transitions, ack


def build_goal_frontier_projection_context_from_status(
    *,
    goal_id: str,
    agent_id: str | None,
    status_payload: Payload,
    item: PayloadView,
    project_asset: PayloadView | None,
    user_todo_summary: Payload | None,
    agent_todo_summary: Payload | None,
    work_lane_contract: PayloadView | None,
    neutral_replan_ack_classifications: set[str],
    agent_todo_source_items: list[Payload] | None = None,
    fallback_todo_source_items: FallbackTodoSource = None,
    available_capabilities: object = None,
    registered_agent_ids: list[str] | None = None,
    goal_status: str | None = None,
    agent_profile: PayloadView | None = None,
    receipt_bound_replan_obligation_id: str | None = None,
    receipt_bound_guard_recorded_at: str | None = None,
    staged_successor_id: str | None = None,
    receipt_bound_replan_review: PayloadView | None = None,
    replan_explore_reader: Callable[[str, str | None], PayloadView | None] | None = None,
    preferred_todo_id: str | None = None,
    goal_ref: PayloadView | None = None,
    todo_backlog_hygiene: PayloadView | None = None,
    triaged_backlog_hygiene_digests: Sequence[str] | None = None,
) -> GoalFrontierProjectionContext:
    """Build the quota-facing goal-frontier read model.

    Quota decides delivery permission, but this helper owns the goal-frontier
    state reduction: existing obligation scope, latest replan ACK, open
    per-agent vision gaps, derived replan obligation, and final projection.
    """
    replan_obligation = select_autonomous_replan_obligation(item, project_asset, agent_id=agent_id)
    if replan_obligation:
        replan_obligation = ensure_replan_novelty_policy(replan_obligation)
    replan_scope = autonomous_replan_scope_decision(
        replan_obligation, agent_id=agent_id, registered_agent_ids=registered_agent_ids,
    )
    if replan_scope.get("required") and not replan_scope.get("applies"):
        replan_obligation = None

    latest_agent_replan_ack, scoped_ack_history, latest_replan_ack_feedback, prior_rearm_ack = (
        resolve_replan_ack_history_state(
            status_payload, goal_id=goal_id, agent_id=agent_id,
            neutral_classifications=neutral_replan_ack_classifications,
            receipt_bound_replan_obligation_id=receipt_bound_replan_obligation_id,
        )
    )
    latest_agent_vision = latest_agent_vision_from_status_payload(status_payload, goal_id=goal_id, agent_id=agent_id)
    source_acceptance_gaps = _collect_source_acceptance_gaps(
        goal_id=goal_id, agent_id=agent_id, goal_status=goal_status, status_payload=status_payload,
        project_asset=project_asset, user_todo_summary=user_todo_summary,
        agent_todo_summary=agent_todo_summary, agent_todo_source_items=agent_todo_source_items,
        agent_profile=agent_profile, latest_agent_vision=latest_agent_vision,
    )
    todo_succession_gap_open = bool(todo_succession_gap_items(agent_todo_summary, agent_id=agent_id))
    replan_obligation = align_autonomous_replan_guidance_with_acceptance_policy(
        replan_obligation, acceptance_gaps=source_acceptance_gaps,
    )
    frontier_counts = _frontier_advancement_counts(agent_todo_summary=agent_todo_summary, agent_id=agent_id)
    # Commitment floors include open work held by a receipt-owned retry. The
    # typed selection projection, when complete for this lane, owns how much
    # work is actually runnable; a commitment is not an execution candidate.
    selectable_advancement_count = todo_scoped_runnable_advancement_count(agent_todo_summary, agent_id=agent_id)
    if selectable_advancement_count is None:
        selectable_advancement_count = (
            frontier_counts["current_agent_claimed_advancement_count"] + frontier_counts["unclaimed_advancement_count"]
        )
    intake = incoming_delegation_gap(
        status_payload, agent_id=agent_id, items=agent_todo_source_items, runnable=selectable_advancement_count,
    )
    if intake:
        source_acceptance_gaps.append(intake)
    vision_wait_state = build_goal_vision_wait_state(
        agent_todo_summary=agent_todo_summary, source_items=agent_todo_source_items, agent_id=agent_id,
        acceptance_gaps=source_acceptance_gaps, selectable_advancement_count=selectable_advancement_count,
    )
    acceptance_gaps = (
        [gap for gap in source_acceptance_gaps if gap.get("kind") != VISION_ACCEPTANCE_GAP_TRIGGER]
        if vision_wait_state else source_acceptance_gaps
    )
    fallback_gap = declared_fallback_gap_from_agent_vision(
        latest_agent_vision, agent_todo_summary=agent_todo_summary, agent_id=agent_id,
        agent_todo_source_items=fallback_todo_source_items,
        rollout_events=_latest_runs_for_goal(status_payload, goal_id=goal_id),
        available_capabilities=available_capabilities,
    )
    declared_fallback_gaps = [fallback_gap] if isinstance(fallback_gap, dict) else []
    projected_replan_ack = projected_autonomous_replan_ack_for_agent(item, project_asset, agent_id=agent_id)
    runtime_root_raw = status_payload.get("runtime_root")
    effective_replan_ack = project_legacy_acceptance_hold_ack(
        latest_agent_replan_ack or projected_replan_ack, acceptance_gaps=source_acceptance_gaps,
        goal_id=goal_id, agent_id=agent_id,
        runtime_root=runtime_root_raw if isinstance(runtime_root_raw, str) else None,
    )
    replan_transition_ack = replan_successor_transition_ack(
        agent_todo_summary, agent_id=agent_id, replan_obligation=replan_obligation,
        agent_todo_items=agent_todo_source_items,
    )
    # Keep the validated history-obligation transition distinct from any
    # successor frontier obligation derived below. Exact Turn settlement may
    # still owe this receipt even when the next decision has another duty.
    run_replan_transition_ack = replan_transition_ack
    run_transition_candidate: Payload = {"obligation": replan_obligation, "ack": replan_transition_ack}
    if autonomous_replan_is_required(replan_obligation) and obligation_satisfied_by_ack(
        replan_obligation, replan_transition_ack or effective_replan_ack,
        acceptance_gaps=source_acceptance_gaps, todo_succession_gap_open=todo_succession_gap_open,
    ):
        replan_obligation = None
        replan_scope = autonomous_replan_scope_decision(
            replan_obligation, agent_id=agent_id, registered_agent_ids=registered_agent_ids,
        )
    bounded_research = _as_dict(status_payload.get("bounded_research_frontier"))
    summary = _as_dict(agent_todo_summary)
    unbound_vision_observed_at = None
    if (
        not vision_wait_state and not selectable_advancement_count
        and not _blocking_user_open_count(user_todo_summary)
        and not _blocking_handoff_gate_count(agent_todo_summary, agent_id=agent_id)
        and not safe_non_negative_int(summary.get("current_agent_blocker_count"))
        and not safe_non_negative_int(summary.get("monitor_due_count"))
        and any(gap.get("kind") == VISION_ACCEPTANCE_GAP_TRIGGER for gap in acceptance_gaps)
    ):
        unbound_vision_observed_at = receipt_bound_guard_recorded_at or now_utc_iso()
    vision_acknowledgement = _vision_gap_acknowledgement(
        acceptance_gaps, effective_replan_ack, unbound_vision_observed_at=unbound_vision_observed_at,
    )
    frontier_replan_obligation = derive_goal_frontier_replan_obligation_from_summaries(
        user_todo_summary=user_todo_summary, agent_todo_summary=agent_todo_summary,
        work_lane_contract=work_lane_contract, agent_id=agent_id,
        existing_replan_obligation=replan_obligation, agent_todo_source_items=agent_todo_source_items,
        latest_replan_ack=effective_replan_ack, prior_rearm_ack=prior_rearm_ack,
        current_transition_replan_ack=replan_transition_ack, _frontier_counts=frontier_counts,
        _idle_delegation_revision=_opt_str(intake["frontier_revision"]) if intake else None,
        acceptance_gaps=acceptance_gaps, vision_acknowledgement=vision_acknowledgement,
        monitor_lane_semantically_valid=not goal_vision_state_is_closed(_as_dict(latest_agent_vision).get("state")),
        capability_obligation=_opt_dict(bounded_research.get("obligation")),
    )
    if (
        frontier_replan_obligation is None and replan_obligation is None
        and goal_status == "active" and agent_id and agent_todo_source_items
        and not vision_wait_state and not selectable_advancement_count
        and not _ready_deferred_successor_count(agent_todo_summary, agent_id=agent_id)
        and not _blocking_user_open_count(user_todo_summary)
        and not _blocking_handoff_gate_count(agent_todo_summary, agent_id=agent_id)
        and not safe_non_negative_int(summary.get("monitor_due_count"))
        and any(todo.get("status") == "blocked" for todo in agent_todo_source_items)
    ):
        from ...work_items.replan_context_codec import project_blocked_backlog_trigger

        trigger = project_blocked_backlog_trigger(
            goal_id=goal_id, agent_id=agent_id, source_status=status_payload, todo_items=agent_todo_source_items,
        )
        if trigger is not None:
            frontier_replan_obligation = build_autonomous_replan_obligation_payload(
                schema_version="autonomous_replan_obligation_v0", stall_threshold=1,
                trigger_count=1, triggers=[trigger], guidance_actions=[], todo_actions=[],
                stop_condition=AUTONOMOUS_REPLAN_DEFAULT_STOP_CONDITION, agent_id=agent_id,
                recommended_action=(
                    "Review the bounded stale blocked Todo candidates against current Goal evidence and authority. "
                    "Use existing lifecycle operations for any authorized disposition."
                ),
            )
    capability_transitions, frontier_transition_ack = _resolve_frontier_obligation_ack(
        bounded_research=bounded_research, frontier_replan_obligation=frontier_replan_obligation,
        agent_todo_summary=agent_todo_summary, agent_id=agent_id,
        agent_todo_source_items=agent_todo_source_items,
    )
    live_candidate = {"obligation": frontier_replan_obligation, "ack": frontier_transition_ack}
    # Keep run-derived ACKs separate from live frontier transitions. Settlement
    # validates their Goal, Agent, obligation, chronology and Turn independently.
    historical_ack_candidates = _collect_historical_ack_candidates(
        scoped_ack_history, latest_agent_replan_ack, receipt_bound_replan_obligation_id,
    )
    vision_candidate, lifecycle_candidate = _reconstruct_receipt_bound_candidates(
        goal_id=goal_id, agent_id=agent_id, status_payload=status_payload,
        user_todo_summary=user_todo_summary, agent_todo_summary=agent_todo_summary,
        work_lane_contract=work_lane_contract, agent_todo_source_items=agent_todo_source_items,
        acceptance_gaps=acceptance_gaps, frontier_counts=frontier_counts,
        live=frontier_replan_obligation,
        receipt_bound_replan_obligation_id=receipt_bound_replan_obligation_id,
        receipt_bound_guard_recorded_at=receipt_bound_guard_recorded_at,
        unbound_vision_observed_at=unbound_vision_observed_at,
    )
    delegation_candidate = receipt_bound_delegation_successor_candidate(
        review=receipt_bound_replan_review, obligation_id=receipt_bound_replan_obligation_id,
        agent_id=agent_id, agent_todo_summary=agent_todo_summary, agent_todo_items=agent_todo_source_items,
    )
    if frontier_review_acknowledged(
        frontier_replan_obligation, frontier_transition_ack or effective_replan_ack,
        status_payload=status_payload, goal_id=goal_id, agent_id=agent_id, goal_ref=goal_ref,
        acceptance_gaps=source_acceptance_gaps, todo_succession_gap_open=todo_succession_gap_open,
        allow_monitor_history=receipt_bound_replan_obligation_id is None,
    ):
        frontier_replan_obligation = None
        replan_transition_ack = frontier_transition_ack
    if frontier_replan_obligation:
        replan_obligation = ensure_replan_novelty_policy(frontier_replan_obligation)
        replan_scope = autonomous_replan_scope_decision(
            replan_obligation, agent_id=agent_id, registered_agent_ids=registered_agent_ids,
        )

    replan_obligation = attach_rejected_replan_feedback(replan_obligation, latest_replan_ack_feedback)
    replan_obligation = attach_receipt_replan_context(
        replan_obligation, lifecycle_candidate, goal_id=goal_id, agent_id=agent_id,
        source_status=status_payload, explore_reader=replan_explore_reader,
        todo_items=agent_todo_source_items, staged_successor_id=staged_successor_id,
        goal_acceptance_contract=_opt_dict(_as_dict(agent_todo_summary).get("goal_acceptance_contract")),
        receipt_bound_replan_obligation_id=receipt_bound_replan_obligation_id,
        preferred_todo_id=preferred_todo_id,
        triaged_backlog_hygiene_digests=triaged_backlog_hygiene_digests,
    )
    goal_frontier_projection = build_goal_frontier_projection_from_summaries(
        goal_id=goal_id, agent_id=agent_id, user_todo_summary=user_todo_summary,
        agent_todo_summary=agent_todo_summary, work_lane_contract=work_lane_contract,
        replan_obligation=replan_obligation, acceptance_gaps=acceptance_gaps,
        vision_wait_state=vision_wait_state, fallback_gaps=declared_fallback_gaps,
        todo_backlog_hygiene=todo_backlog_hygiene,
        _frontier_counts=frontier_counts,
    )
    if not autonomous_replan_is_required(replan_obligation) and (
        recheck_deadline := _opt_dict(vision_acknowledgement.get("recheck_deadline"))
    ) is not None:
        goal_frontier_projection["vision_recheck_deadline"] = recheck_deadline
    if latest_replan_ack_feedback:
        goal_frontier_projection["replan_ack_feedback"] = latest_replan_ack_feedback
    return GoalFrontierProjectionContext({
        "schema_version": "goal_frontier_projection_context_v0",
        "replan_obligation": replan_obligation,
        "replan_scope": replan_scope,
        "goal_frontier_projection": goal_frontier_projection,
        "acceptance_gaps": acceptance_gaps,
        "vision_wait_state": vision_wait_state,
        "latest_replan_ack": latest_agent_replan_ack,
        "projected_replan_ack": projected_replan_ack,
        "replan_transition_ack": replan_transition_ack,
        "run_replan_transition_ack": run_replan_transition_ack,
        "replan_transition_candidates": [
            run_transition_candidate,
            live_candidate,
            *([vision_candidate] if vision_candidate else []),
            *historical_ack_candidates,
            *capability_transitions,
            *([lifecycle_candidate] if lifecycle_candidate else []),
            *([delegation_candidate] if delegation_candidate else []),
        ],
    })
