from __future__ import annotations

from typing import Any, TYPE_CHECKING, cast

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

if TYPE_CHECKING:
    from ..goals.goal_frontier.fallback_source import FallbackTodoSource

from ...materials import goal_state_path

from ...quota import (
    AUTONOMOUS_REPLAN_ACK_NEUTRAL_CLASSIFICATIONS,
    _resolve_reward_memory_experiment_from_status,
    quota_status,
)
from ..agents.agent_lane_recommendation import (
    build_agent_lane_next_action,
    build_explicit_advancement_next_action,
    build_receipt_bound_advancement_next_action,
    build_receipt_bound_monitor_next_action,
)
from ..agents.agent_lane_recommendation import (
    scope_status_item_to_agent_lane as _scope_status_item_to_agent_lane,
)
from ..agents.agent_scope import (
    _agent_scope_deferred_resume_candidates,
    _agent_scoped_user_todo_override,
    _scoped_user_gate_fallback,
)
from ..agents.identity import (
    build_identity_aware_prompt_upgrade,
    build_quota_agent_identity,
)
from ..effect_program import ReceiptBoundMonitorPhase, ReceiptBoundReplayPhase
from ..goals.goal_frontier import (
    build_goal_frontier_projection_context_from_status,
)
from ..goals.goal_frontier.semantic_history import latest_agent_vision_from_status_payload
from ..quota.blocked_transition_notice import build_blocked_transition_notice
from ..quota.error_codes import HeartbeatReceiptIdentityConflictError
from ..effect_runtime import EffectRuntimeRejected
from ..work_items.replan_semantics_codec import project_replan_semantics
from ..work_items.lifecycle_recovery import attach_receipt_replan_context
from ..agents.capability_memory import resolve_agent_capabilities
from ..quota.goal_boundary import (
    goal_boundary as _goal_boundary,
)
from ..quota.policy_constants import (
    MONITOR_DUE_ITEM_LIMIT,
)
from ..quota.projection_repair import (
    build_state_projection_gap,
    build_state_projection_gap_repair_hint,
)
from ..quota.recent_runs import (
    build_monitor_debt_arbitration as _build_monitor_debt_arbitration,
)
from ..quota.recent_runs import (
    goal_latest_runs as _goal_latest_runs,
)
from ..quota.recent_runs import (
    latest_accountable_agent_delivery as _latest_accountable_agent_delivery,
)
from ..quota.stall_repair import (
    apply_stall_repair_delivery_guard,
    build_quota_stall_self_repair_hint,
)
from ..quota.stall_repair import (
    standing_decision_authority_from_status_item as _standing_decision_authority_from_status_item,
)
from ..quota.task_orchestration import (
    apply_task_orchestration_contract,
    build_quota_work_lane_contract,
    task_orchestration_contract_is_actionable,
)
from ..scheduler.execution_context import (
    SchedulerExecutionContextResolution,
)
from ..status.monitor_display_projection import build_project_asset
from ..todos.contract import (
    TODO_STATUS_BLOCKED,
    TODO_STATUS_DEFERRED,
    TODO_STATUS_OPEN,
    TODO_TASK_CLASS_ADVANCEMENT,
    TODO_TASK_CLASS_BLOCKER,
    TODO_TASK_CLASS_MONITOR,
    normalize_todo_claimed_by,
    normalize_todo_id,
    normalize_todo_replan_obligation_id,
    normalize_todo_resume_when,
    normalize_todo_status,
)
from ..todos.todo_semantics import (
    todo_item_is_actionable_open as projection_todo_item_is_actionable_open,
    todo_item_is_due_monitor as projection_todo_item_is_due_monitor,
    todo_item_is_expired_monitor as projection_todo_item_is_expired_monitor,
    todo_item_next_due_at as projection_todo_item_next_due_at,
    todo_item_task_class as projection_todo_item_task_class,
)
from ..todos.quota_summary import (
    select_quota_todo_contexts,
    select_task_orchestration_authority_items,
)
from ..todos.summary_item import compact_todo_summary_item, compact_todo_summary_items
from ..todos.user_gate import (
    open_todo_count as _open_todo_count,
)
from ..work_items.capability_monitor_fallback import (
    build_capability_gate_with_monitor_fallback,
)
from ..work_items.primary_action import protocol_action_text as _protocol_action_text
from ..work_items.project_asset import project_asset_quota_summary
from ..work_items.work_lane import (
    lark_inbox_reply_due_work_lane_contract,
    operator_inbox_material_review_due_work_lane_contract,
    preserve_heartbeat_receipt_bound_work_lane,
    receipt_bound_deferred_work_lane,
    scoped_user_gate_due_monitor_contract,
    work_lane_contract_is_lark_inbox_reply_due,
    work_lane_contract_is_operator_inbox_material_review_due,
)


@dataclass(slots=True)
class _QuotaDecisionPreparation:
    status_payload: dict[str, Any]
    safe_goal_id: str
    goal_state_file: str | None
    requested_agent_id: str | None
    plan: dict[str, Any]
    goal_health_ok: bool
    item: dict[str, Any]
    quota: dict[str, Any]
    state: str
    normal_delivery_allowed: bool
    recovery_allowed: bool
    reason: str
    agent_identity: dict[str, Any] | None
    project_asset: dict[str, Any]
    agent_lane_recommendation: Any
    effective_available_capabilities: Any
    runtime_available_capabilities: Any
    receipt_bound_todo_id: str | None
    receipt_bound_successor_replan: bool
    requested_action_todo_id: str | None
    requested_action_candidate: dict[str, Any] | None
    action_selection_qualification: dict[str, Any] | None
    receipt_bound_monitor_phase: ReceiptBoundMonitorPhase | None
    receipt_bound_replay_phase: ReceiptBoundReplayPhase | None
    receipt_bound_replan_execution_pending: bool
    user_todo_summary: dict[str, Any] | None
    agent_todo_summary: dict[str, Any] | None
    agent_todo_planning_source_items: list[dict[str, Any]]
    agent_scoped_user_todo_override: dict[str, Any] | None
    goal_boundary: dict[str, Any] | None
    automation_prompt_upgrade: dict[str, Any] | None
    automation_prompt_upgrade_required: bool
    blocked_priority_fallback: dict[str, Any] | None
    stall_self_repair: dict[str, Any] | None
    self_repair_allowed: bool
    monitor_debt_arbitration: dict[str, Any]
    agent_monitor_only: bool
    work_lane_contract: dict[str, Any] | None
    receipt_bound_agent_next_action: dict[str, Any] | None
    task_orchestration_contract: dict[str, Any] | None
    capability_gate: dict[str, Any] | None
    capability_monitor_fallback: dict[str, Any] | None
    scoped_user_gate_fallback: dict[str, Any] | None
    inbox_reply_due: bool
    inbox_material_review_due: bool
    workspace_guard: dict[str, Any] | None
    guarded_agent_lane_next_action: dict[str, Any] | None
    agent_frontier_id: str | None
    registered_agent_ids: list[str]
    replan_obligation: dict[str, Any] | None
    replan_scope: dict[str, Any]
    goal_frontier_projection: dict[str, Any]
    latest_replan_ack: dict[str, Any] | None
    projection_gap: dict[str, Any] | None
    boundary_projection_repair: dict[str, Any] | None
    include_scheduler_detail: bool
    codex_app_current_rrule: Any
    codex_app_automation_id: Any
    resolved_scheduler_context: SchedulerExecutionContextResolution
    delivery_continuity_anchor: dict[str, Any] | None
    delivery_continuity_todo: dict[str, Any] | None
    prioritize_initial_replan_todo: Callable[[dict[str, Any], Mapping[str, object] | None], dict[str, Any]]
    vision_initialization_context: dict[str, Any] | None = None
    captured_local_workspace: dict[str, Any] | None = None
    workspace_guard_stall: dict[str, Any] | None = None
    agent_todo_terminal_source_items: list[dict[str, Any]] | None = None
    todo_backlog_hygiene: dict[str, Any] | None = None
    triaged_backlog_hygiene_digests: list[str] | None = None

    @property
    def inbox_priority_due(self) -> bool:
        return self.inbox_reply_due or self.inbox_material_review_due


def _preserve_receipt_bound_replan_obligation(
    replan_obligation: Mapping[str, Any] | None,
    receipt_bound_replan_obligation_id: str | None,
    *, guard_scoped: bool = False,
    agent_id: str | None = None,
    replay_phase: ReceiptBoundReplayPhase | None = None,
    transition_candidates: list[dict[str, Any]] | None = None,
    receipt_review: Mapping[str, Any] | None = None,
    goal_id: str | None = None,
    guard_recorded_at: str | None = None,
    guard_turn_instance_id: str | None = None,
) -> dict[str, Any] | None:
    preserved_replan_id = normalize_todo_replan_obligation_id(
        receipt_bound_replan_obligation_id
    )
    if not preserved_replan_id and not guard_scoped:
        return dict(replan_obligation) if replan_obligation is not None else None
    try:
        result = project_replan_semantics({
            "operation": "receipt_bound_obligation",
            "current_obligation": dict(replan_obligation) if replan_obligation is not None else None,
            "selected_obligation_id": preserved_replan_id, "guard_scoped": guard_scoped,
            "agent_id": agent_id,
            "replay_phase": replay_phase.value if replay_phase is not None else None,
            "transition_candidates": transition_candidates or [],
            "receipt_review": receipt_review,
            "goal_id": goal_id,
            "guard_recorded_at": guard_recorded_at,
            "guard_turn_instance_id": guard_turn_instance_id,
        })
    except EffectRuntimeRejected as exc:
        if exc.diagnostic_code == "heartbeat_receipt_identity_conflict":
            raise HeartbeatReceiptIdentityConflictError(str(exc)) from None
        raise
    obligation = result.get("obligation") if isinstance(result, Mapping) else None
    if obligation is None and preserved_replan_id is None and guard_scoped:
        return None
    if not isinstance(obligation, Mapping) or obligation.get("obligation_id") != preserved_replan_id:
        raise RuntimeError("TypeScript receipt-bound replan obligation shape mismatch")
    return dict(obligation)


def _prepare_quota_replan_context(
    *,
    status_payload: dict[str, Any],
    safe_goal_id: str,
    agent_frontier_id: str | None,
    item: dict[str, Any],
    project_asset: dict[str, Any],
    user_todo_summary: dict[str, Any] | None,
    agent_todo_summary: dict[str, Any] | None,
    agent_todo_terminal_source_items: list[dict[str, Any]],
    authoritative_fallback_todo_items: FallbackTodoSource,
    effective_available_capabilities: Any,
    work_lane_contract: dict[str, Any] | None,
    registered_agent_ids: list[str],
    registry_goal: dict[str, Any],
    agent_identity: dict[str, Any] | None,
    receipt_bound_replan_obligation_id: str | None,
    receipt_bound_replan_guard_scoped: bool,
    receipt_bound_replay_phase: ReceiptBoundReplayPhase | None,
    receipt_bound_guard_recorded_at: str | None,
    receipt_bound_guard_turn_instance_id: str | None,
    receipt_bound_replan_review: Mapping[str, Any] | None,
    replan_explore_reader: Callable[[str, str | None], Mapping[str, Any] | None] | None,
    preferred_todo_id: str | None,
    goal_ref: Mapping[str, object] | None,
    todo_backlog_hygiene: dict[str, Any] | None = None,
    triaged_backlog_hygiene_digests: list[str] | None = None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Project the current frontier and contextualize its receipt-bound review."""
    # Once the settlement owner verifies writeback, an old review's sources
    # cannot be prerequisites for spending its receipt (or replaying it).
    reconstruct_review = receipt_bound_replay_phase not in (
        ReceiptBoundReplayPhase.SETTLEMENT_PENDING, ReceiptBoundReplayPhase.SETTLED,
    )
    goal_frontier_context = build_goal_frontier_projection_context_from_status(
        replan_explore_reader=replan_explore_reader,
        goal_id=safe_goal_id,
        agent_id=agent_frontier_id,
        status_payload=status_payload,
        item=item,
        project_asset=project_asset,
        user_todo_summary=user_todo_summary,
        agent_todo_summary=agent_todo_summary,
        agent_todo_source_items=agent_todo_terminal_source_items,
        fallback_todo_source_items=authoritative_fallback_todo_items,
        available_capabilities=effective_available_capabilities,
        work_lane_contract=work_lane_contract,
        neutral_replan_ack_classifications=AUTONOMOUS_REPLAN_ACK_NEUTRAL_CLASSIFICATIONS,
        registered_agent_ids=registered_agent_ids,
        goal_status=str(registry_goal.get("status") or ""),
        agent_profile=_quota_agent_profile(agent_identity),
        receipt_bound_replan_obligation_id=(
            receipt_bound_replan_obligation_id if reconstruct_review else None
        ),
        receipt_bound_guard_recorded_at=receipt_bound_guard_recorded_at,
        receipt_bound_replan_review=(
            receipt_bound_replan_review if reconstruct_review and receipt_bound_replan_guard_scoped else None
        ),
        preferred_todo_id=preferred_todo_id,
        goal_ref=goal_ref,
        todo_backlog_hygiene=todo_backlog_hygiene,
        triaged_backlog_hygiene_digests=triaged_backlog_hygiene_digests,
    )
    replan_obligation = (
        None
        if receipt_bound_replay_phase is ReceiptBoundReplayPhase.SETTLED
        else _preserve_receipt_bound_replan_obligation(
            goal_frontier_context.get("replan_obligation") if reconstruct_review else None,
            receipt_bound_replan_obligation_id,
            guard_scoped=receipt_bound_replan_guard_scoped,
            agent_id=agent_frontier_id,
            replay_phase=receipt_bound_replay_phase,
            transition_candidates=(
                goal_frontier_context.get("replan_transition_candidates") if reconstruct_review else None
            ),
            receipt_review=receipt_bound_replan_review,
            goal_id=safe_goal_id,
            guard_recorded_at=receipt_bound_guard_recorded_at,
            guard_turn_instance_id=receipt_bound_guard_turn_instance_id,
        )
    )
    if replan_obligation and not replan_obligation.get("replan_context") and not replan_obligation.get("settlement_action_packet"):
        replan_obligation = attach_receipt_replan_context(
            replan_obligation, None, goal_id=safe_goal_id, agent_id=agent_frontier_id,
            source_status=status_payload,
            explore_reader=replan_explore_reader,
            goal_acceptance_contract=(agent_todo_summary or {}).get("goal_acceptance_contract"),
            todo_items=agent_todo_terminal_source_items,
            preferred_todo_id=preferred_todo_id,
            triaged_backlog_hygiene_digests=triaged_backlog_hygiene_digests,
        )
    return goal_frontier_context, replan_obligation


def _extract_hygiene_digest_token(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    token = value.strip().lower()
    for prefix in ("backlog-hygiene:", "todo-backlog-hygiene:"):
        if token.startswith(prefix):
            token = token[len(prefix):].strip()
            break
    if len(token) == 64 and all(ch in "0123456789abcdef" for ch in token):
        return token
    return None


def _triaged_backlog_hygiene_digests_from_status(
    status_payload: dict[str, Any],
    *,
    goal_id: str,
    agent_id: str | None,
    item: Mapping[str, Any],
    project_asset: Mapping[str, Any] | None,
) -> list[str]:
    """Collect already-recorded hygiene summary digests from accepted replan ACKs."""
    digests: set[str] = set()

    def collect_ack(ack: object, vision: object = None) -> None:
        if not isinstance(ack, Mapping) or ack.get("recorded") is not True:
            return
        ack_agent = normalize_todo_claimed_by(ack.get("agent_id"))
        if agent_id and ack_agent and ack_agent != agent_id:
            return
        delta = ack.get("semantic_delta")
        if not isinstance(delta, Mapping) or delta.get("accepted") is not True:
            return
        for raw in (
            ack.get("todo_backlog_hygiene_digest"),
            ack.get("backlog_hygiene_summary_digest"),
            delta.get("todo_backlog_hygiene_digest"),
            delta.get("backlog_hygiene_summary_digest"),
        ):
            if token := _extract_hygiene_digest_token(raw):
                digests.add(token)
        checkpoints = delta.get("trigger_checkpoints")
        if isinstance(checkpoints, list):
            for checkpoint in checkpoints:
                if not isinstance(checkpoint, Mapping):
                    continue
                for raw in (
                    checkpoint.get("todo_backlog_hygiene_digest"),
                    checkpoint.get("backlog_hygiene_summary_digest"),
                    checkpoint.get("summary_digest")
                    if checkpoint.get("kind") == "todo_backlog_hygiene"
                    else None,
                ):
                    if token := _extract_hygiene_digest_token(raw):
                        digests.add(token)
        if isinstance(vision, Mapping):
            path_delta = vision.get("path_delta")
            refs = path_delta.get("evidence_refs") if isinstance(path_delta, Mapping) else None
            if isinstance(refs, list):
                for ref in refs:
                    if isinstance(ref, str) and ref.strip().lower().startswith(("backlog-hygiene:", "todo-backlog-hygiene:")):
                        if token := _extract_hygiene_digest_token(ref):
                            digests.add(token)

    for run in _goal_latest_runs(status_payload, goal_id=goal_id):
        if not isinstance(run, Mapping):
            continue
        run_agent = normalize_todo_claimed_by(run.get("agent_id"))
        if agent_id and run_agent and run_agent != agent_id:
            continue
        collect_ack(run.get("autonomous_replan_ack"), run.get("agent_vision"))
    for container in (item, project_asset):
        if isinstance(container, Mapping):
            collect_ack(container.get("autonomous_replan_ack"))
    return sorted(digests)


def _same_todo_identity(left: dict[str, Any], right: dict[str, Any]) -> bool:
    left_id = str(left.get("todo_id") or "").strip()
    right_id = str(right.get("todo_id") or "").strip()
    if left_id and right_id:
        return left_id == right_id
    return (
        left.get("index") == right.get("index")
        and str(left.get("text") or "").strip() == str(right.get("text") or "").strip()
    )


def _blocked_priority_fallback(
    agent_todo_summary: dict[str, Any] | None,
    *,
    selected_executable: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    if not isinstance(agent_todo_summary, dict):
        return None
    first_open = (
        cast(list[Any], agent_todo_summary.get("first_open_items"))
        if isinstance(agent_todo_summary.get("first_open_items"), list)
        else []
    )
    first_executable = (
        cast(list[Any], agent_todo_summary.get("first_executable_items"))
        if isinstance(agent_todo_summary.get("first_executable_items"), list)
        else []
    )
    selected = selected_executable or next(
        (item for item in first_executable if isinstance(item, dict)), None,
    )
    if not selected:
        return None

    blocked_items: list[dict[str, Any]] = []
    transition_notices: list[dict[str, Any]] = []
    owner_visible_blocker = False
    for item in first_open:
        if not isinstance(item, dict):
            continue
        if _same_todo_identity(item, selected):
            break
        task_class = _todo_task_class(item)
        future_monitor = bool(
            task_class == TODO_TASK_CLASS_MONITOR
            and projection_todo_item_next_due_at(item) is not None
            and not projection_todo_item_is_expired_monitor(item)
            and not projection_todo_item_is_due_monitor(item)
        )
        resume_condition_pending = bool(
            normalize_todo_resume_when(item.get("resume_when"))
            and item.get("resume_ready") is False
        )
        if task_class != TODO_TASK_CLASS_ADVANCEMENT and not future_monitor:
            continue
        if item.get("done") is True:
            continue
        status = normalize_todo_status(item.get("status")) or TODO_STATUS_OPEN
        if (
            status == TODO_STATUS_OPEN
            and not future_monitor
            and not resume_condition_pending
        ):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        blocked_items.append(item)
        # A scheduled future monitor window is a deferral, not a blocker, so it
        # never earns an owner notice. An advancement item that is blocked, or
        # that waits on an unsatisfied resume condition, does: the owner is
        # told why the higher-priority work is not moving while fallback
        # delivery continues, without being asked to act.
        if not future_monitor and (
            status == TODO_STATUS_BLOCKED or resume_condition_pending
        ):
            owner_visible_blocker = True
            notice = build_blocked_transition_notice(
                item,
                selected_executable=selected,
            )
            if notice is not None:
                transition_notices.append(notice)

    if not blocked_items:
        return None
    blocked_items = compact_todo_summary_items(blocked_items, strip_text=True)
    selected_text = str(selected.get("text") or "").strip()
    selected_item = compact_todo_summary_item(selected, text=selected_text) if selected_text else dict(selected)
    return {
        "schema_version": "blocked_priority_fallback_v0",
        "kind": "blocked_priority_fallback",
        "severity": "warning",
        "notify_user": owner_visible_blocker,
        "requires_user_action": False,
        "reason": (
            (
                "a higher-priority agent todo is blocked before the selected "
                "executable fallback; the fallback continues and no owner "
                "action is required"
            )
            if owner_visible_blocker
            else (
                "a higher-priority agent todo is deferred or scheduled for a "
                "future monitor window before the selected executable fallback"
            )
        ),
        "blocked_items": blocked_items[:3],
        "blocked_transition_notices": transition_notices[:3],
        "selected_executable": selected_item,
        "recommended_action": (
            "Keep the blocked core todo visible in status while selecting fallback; "
            "continue the fallback only if it still matches the latest user priority."
        ),
    }


def _automation_prompt_upgrade(
    goal: dict[str, Any],
    *,
    goal_id: str,
    agent_identity: dict[str, Any] | None,
) -> dict[str, Any] | None:
    return build_identity_aware_prompt_upgrade(
        goal,
        goal_id=goal_id,
        agent_identity=agent_identity,
    )


def _todo_task_class(item: dict[str, Any]) -> str:
    return projection_todo_item_task_class(item)


def _todo_item_is_actionable_open(item: dict[str, Any]) -> bool:
    return projection_todo_item_is_actionable_open(item)


def _outcome_floor_blocker_already_projected(
    agent_todo_summary: dict[str, Any] | None,
) -> bool:
    if not isinstance(agent_todo_summary, dict):
        return False
    if _open_todo_count(agent_todo_summary) <= 0:
        return False

    executable_items = (
        cast(list[Any], agent_todo_summary.get("first_executable_items"))
        if isinstance(agent_todo_summary.get("first_executable_items"), list)
        else []
    )
    if any(
        isinstance(item, dict) and _todo_item_is_actionable_open(item)
        for item in executable_items
    ):
        return False

    first_open = (
        cast(list[Any], agent_todo_summary.get("first_open_items"))
        if isinstance(agent_todo_summary.get("first_open_items"), list)
        else []
    )
    visible_open = [
        item
        for item in first_open
        if isinstance(item, dict) and _todo_item_is_actionable_open(item)
    ]
    if not visible_open:
        return False
    visible_classes = [_todo_task_class(item) for item in visible_open]
    return (
        TODO_TASK_CLASS_BLOCKER in visible_classes
        and all(task_class != TODO_TASK_CLASS_ADVANCEMENT for task_class in visible_classes)
    )


def _recovery_delivery_allowed(quota: dict[str, Any], *, plan_ok: bool) -> bool:
    return (
        bool(plan_ok)
        and quota.get("safe_bypass_allowed") is True
        and str(quota.get("safe_bypass_kind") or "") == "outcome_floor_recovery"
    )


def _quota_agent_profile(agent_identity: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(agent_identity, dict):
        return None
    profile = agent_identity.get("agent_profile")
    return profile if isinstance(profile, dict) else None


def _agent_monitor_only(agent_identity: Mapping[str, Any] | None) -> bool:
    return bool(
        isinstance(agent_identity, Mapping)
        and agent_identity.get("work_mode") == "monitor_only"
    )


def _build_agent_work_lane(
    item: dict[str, Any],
    *,
    status_payload: dict[str, Any],
    project_asset: dict[str, Any],
    goal_id: str,
    agent_id: str | None,
    goal_boundary: dict[str, Any] | None,
    agent_identity: dict[str, Any] | None,
    agent_todo_summary: dict[str, Any] | None,
    agent_todo_source_items: list[dict[str, Any]],
    user_todo_source_items: list[dict[str, Any]],
    available_capabilities: Any,
    monitor_debt_arbitration: dict[str, Any] | None,
) -> tuple[bool, dict[str, Any] | None, dict[str, Any] | None]:
    monitor_only = _agent_monitor_only(agent_identity)
    work_lane = build_quota_work_lane_contract(
        item,
        status_payload=status_payload,
        goal_id=goal_id,
        agent_id=agent_id,
        agent_todo_summary=agent_todo_summary,
        monitor_due_item_limit=MONITOR_DUE_ITEM_LIMIT,
        monitor_debt_arbitration=monitor_debt_arbitration,
        advancement_allowed=not monitor_only,
    )
    if monitor_only:
        return monitor_only, work_lane, None
    task_orchestration, work_lane = apply_task_orchestration_contract(
        fallback_work_lane_contract=work_lane,
        goal_boundary=goal_boundary,
        agent_identity=agent_identity,
        agent_todo_summary=agent_todo_summary,
        raw_agent_todo_summary=(
            cast(dict[str, Any], item.get("agent_todos"))
            if isinstance(item.get("agent_todos"), dict)
            else cast(dict[str, Any], project_asset.get("agent_todos"))
            if isinstance(project_asset.get("agent_todos"), dict)
            else None
        ),
        raw_user_todo_summary=(
            cast(dict[str, Any], item.get("user_todos"))
            if isinstance(item.get("user_todos"), dict)
            else cast(dict[str, Any], project_asset.get("user_todos"))
            if isinstance(project_asset.get("user_todos"), dict)
            else None
        ),
        agent_todo_source_items=agent_todo_source_items,
        user_todo_source_items=user_todo_source_items,
        available_capabilities=available_capabilities,
        parent_goal_id=goal_id,
        agent_management_projection=(
            cast(dict[str, Any], status_payload.get("agent_management_projection"))
            if isinstance(status_payload.get("agent_management_projection"), dict)
            else None
        ),
    )
    return monitor_only, work_lane, task_orchestration


def _deferred_receipt_bound_work_lane(
    *, todo_id: str, source_items: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Keep a deferred Todo's old receipt visible without selecting new work."""

    if any(
        normalize_todo_id(source_item.get("todo_id")) == todo_id
        and normalize_todo_status(source_item.get("status")) == TODO_STATUS_DEFERRED
        for source_item in source_items
    ):
        return receipt_bound_deferred_work_lane(todo_id=todo_id)
    return None


def _with_auxiliary_gate_scope(
    work_lane: dict[str, Any] | None, gates: list[dict[str, Any]], *, agent_id: str | None,
) -> dict[str, Any] | None:
    if not isinstance(work_lane, dict):
        return work_lane
    auxiliary = work_lane.get("auxiliary_monitor_poll")
    if not isinstance(auxiliary, dict) or not isinstance(auxiliary.get("monitor_due_items"), list):
        return work_lane
    from ..todos.decision_scope import todo_gate_scope_projections
    scopes = todo_gate_scope_projections(gates, auxiliary["monitor_due_items"], agent_id=agent_id)
    selected_scope = next((scope for scope in scopes
        if scope.get("todo_id") == auxiliary.get("selected_todo_id")), None)
    return {**work_lane, "auxiliary_monitor_poll": {**auxiliary, "gate_scope": selected_scope}}


def _pending_receipt_resume_is_ready(
    pending: bool, goal_health_ok: bool, state: str,
    summary: dict[str, Any] | None, identity: dict[str, Any] | None,
    todo_id: str | None,
) -> bool:
    # The receipt is a resume duty, not authority to release a new/future wait.
    return pending and goal_health_ok and state == "eligible" and any(
        normalize_todo_id(candidate.get("todo_id")) == todo_id
        for candidate in _agent_scope_deferred_resume_candidates(
            cast(dict[str, Any], summary),
            agent_id=normalize_todo_claimed_by((identity or {}).get("agent_id")),
        )
    )


def _receipt_delivery_continuity(
    payload: dict[str, Any], goal_id: str, agent_id: str | None,
    todos: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    anchor = (
        _latest_accountable_agent_delivery(payload, goal_id=goal_id, agent_id=agent_id)
        if agent_id else None
    )
    todo_id = normalize_todo_id((anchor or {}).get("todo_id"))
    todo = next((candidate for candidate in todos
                 if normalize_todo_id(candidate.get("todo_id")) == todo_id), None)
    return anchor, todo


def _prepare_gate_selection_candidates(
    *, agent_identity: dict[str, Any] | None,
    source_items: list[dict[str, Any]], planning_items: list[dict[str, Any]],
    available_capabilities: Any, requested_todo_id: str | None,
    receipt_bound_todo_id: str | None,
) -> tuple[dict[str, Any] | None, str | None, dict[str, Any] | None]:
    """Transport exact candidates through the existing selection/gate owners."""
    # Resolve the exact choice before selecting a gate-independent route. The
    # ranked fallback is advice, not an additional permission boundary.
    requested_action_candidate = (
        build_explicit_advancement_next_action(
            agent_identity=agent_identity,
            agent_todo_items=planning_items,
            available_capabilities=available_capabilities,
            todo_id=requested_todo_id,
            selection_binding="pending_action_selection",
        )
        if requested_todo_id
        else None
    )
    # Recovery keeps the committed work identity. Requalify that exact work
    # against the current gate instead of borrowing an unrelated default's
    # independence after the explicit selection has become a receipt.
    fallback_todo_id = receipt_bound_todo_id or requested_todo_id
    fallback_candidate = (
        build_receipt_bound_advancement_next_action(
            agent_identity=agent_identity,
            agent_todo_items=source_items,
            available_capabilities=available_capabilities,
            receipt_bound_todo_id=receipt_bound_todo_id,
        ) if receipt_bound_todo_id else requested_action_candidate
    )
    source_candidate = next((item for item in source_items
        if item.get("todo_id") == fallback_todo_id), None) if fallback_candidate else None
    return requested_action_candidate, fallback_todo_id, source_candidate


def _apply_agent_scoped_user_todo_override(
    source_item: dict[str, Any],
    *,
    quota: dict[str, Any],
    project_asset: dict[str, Any],
    override: dict[str, Any],
    registry_goal: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Keep the scoped quota decision and its cached projection coherent."""
    item = {**source_item, **override.pop("item_patch", {})}
    quota = {**quota, **override.pop("quota_patch", {})}
    # Resolve the current lane through the existing quota owner. Removing a
    # foreign gate does not remove exhaustion, focus waits or lifecycle stops.
    for field in ("safe_bypass_allowed", "safe_bypass_kind", "safe_bypass_policy", "blocked_action_scope"):
        quota.pop(field, None)
    scoped_quota = quota_status(
        {**registry_goal, "quota": quota},
        waiting_on=item.get("waiting_on"), severity=source_item.get("severity"),
        lifecycle_phase=source_item.get("lifecycle_phase"),
        lifecycle_flags=source_item.get("lifecycle_flags"), status=source_item.get("status"),
    )
    state = str(scoped_quota["state"])
    reason = str(
        override["reason"] if state == override["to_state"] else scoped_quota["reason"]
    )
    override["to_state"] = state
    quota = {**quota, **scoped_quota, str(override["kind"]): override, "reason": reason}
    if project_asset:
        shared_asset_inputs = {
            "operator_question": source_item.get("operator_question"),
            "agent_command": source_item.get("agent_command"),
            "missing_gates": source_item.get("missing_gates"),
            "next_handoff_condition": source_item.get("next_handoff_condition"),
        }
        source_asset = build_project_asset(
            status=str(source_item.get("status") or ""),
            waiting_on=str(source_item.get("waiting_on") or ""),
            recommended_action=str(source_item.get("recommended_action") or ""),
            **shared_asset_inputs,
        )
        scoped_asset = build_project_asset(
            status=str(item.get("status") or ""),
            waiting_on=str(item.get("waiting_on") or ""),
            recommended_action=str(item.get("recommended_action") or ""),
            **shared_asset_inputs,
        )
        # Only replace a derived stop instruction. Opaque caller constraints
        # are retained verbatim and never participate in quota admission.
        cached_stop = project_asset.get("stop_condition")
        if cached_stop and cached_stop != source_asset["stop_condition"]:
            scoped_asset["stop_condition"] = cached_stop
        project_asset = {**project_asset, **scoped_asset}
        if "quota" in project_asset:
            project_asset["quota"] = project_asset_quota_summary(quota)
        item = {**item, "project_asset": project_asset}
    return {**item, "quota": quota}, quota, project_asset


def _prepare_quota_should_run_item(
    status_payload: dict[str, Any],
    *,
    safe_goal_id: str,
    requested_agent_id: str | None,
    available_capabilities: Any,
    include_scheduler_detail: bool,
    codex_app_current_rrule: Any,
    codex_app_automation_id: Any = None,
    resolved_scheduler_context: SchedulerExecutionContextResolution,
    operator_inbox_urgency_projector: Callable[..., dict[str, Any]] | None,
    registry_goal: dict[str, Any],
    plan: dict[str, Any],
    goal_health_ok: bool,
    item: dict[str, Any],
    health_items: list[Any],
    receipt_bound_todo_id: str | None,
    requested_action_todo_id: str | None,
    retained_action_selection_todo_id: str | None = None,
    receipt_bound_monitor_phase: ReceiptBoundMonitorPhase | None,
    receipt_bound_replay_phase: ReceiptBoundReplayPhase | None,
    receipt_bound_replan_obligation_id: str | None,
    receipt_bound_replan_guard_scoped: bool = False,
    receipt_bound_replan_execution_pending: bool = False,
    receipt_bound_successor_replan: bool = False,
    authoritative_fallback_todo_items: FallbackTodoSource = None,
    replan_explore_reader: Callable[[str, str | None], Mapping[str, Any] | None] | None = None,
    receipt_bound_guard_recorded_at: str | None = None,
    receipt_bound_guard_turn_instance_id: str | None = None,
    receipt_bound_replan_review: Mapping[str, Any] | None = None,
    reuse_fresh_canonical_snapshot: bool = False,
    goal_ref: Mapping[str, object] | None = None,
) -> _QuotaDecisionPreparation:
    quota = cast(dict[str, Any], item.get("quota")) if isinstance(item.get("quota"), dict) else {}
    state = str(quota.get("state") or "unknown")
    normal_delivery_allowed = goal_health_ok and state == "eligible"
    recovery_allowed = _recovery_delivery_allowed(quota, plan_ok=goal_health_ok)
    reason = str(quota.get("reason") or "quota state is not eligible")
    if not goal_health_ok:
        reason = "status or contract health is not ok; skip automatic compute"
    agent_identity = build_quota_agent_identity(item, agent_id=requested_agent_id)
    agent_frontier_id = (
        normalize_todo_claimed_by(agent_identity.get("agent_id"))
        if isinstance(agent_identity, dict)
        else None
    )
    item, project_asset, agent_lane_recommendation = _scope_status_item_to_agent_lane(
        item=item,
        latest_runs=_goal_latest_runs(status_payload, goal_id=safe_goal_id),
        agent_id=requested_agent_id,
        public_safe_compact_text=_protocol_action_text,
    )
    availability = resolve_agent_capabilities(
        status_payload, goal_id=safe_goal_id, agent_identity=agent_identity,
        item=item, project_asset=project_asset, available=available_capabilities,
    )
    effective_available_capabilities = availability["effective"]
    # Prepared facts only accelerate waits for an active vision. The frontier
    # can still build wait facts from its terminal rows when needed.
    latest_vision = latest_agent_vision_from_status_payload(
        status_payload, goal_id=safe_goal_id, agent_id=agent_frontier_id,
    )
    triaged_backlog_hygiene_digests = _triaged_backlog_hygiene_digests_from_status(
        status_payload,
        goal_id=safe_goal_id,
        agent_id=agent_frontier_id,
        item=item,
        project_asset=project_asset,
    )
    backlog_hygiene_out: dict[str, object] = {}
    user_todo_summary, agent_todo_summary, agent_todo_display_views, user_todo_source_items = select_quota_todo_contexts(
        item.get("user_todos"),
        project_asset.get("user_todos") if project_asset else None,
        item.get("agent_todos"),
        project_asset.get("agent_todos") if project_asset else None,
        agent_identity=agent_identity,
        available_capabilities=effective_available_capabilities,
        reuse_fresh_canonical_snapshot=reuse_fresh_canonical_snapshot,
        consume_vision_wait_basis=latest_vision is not None,
        consume_backlog_hygiene=True,
        triaged_backlog_hygiene_digests=triaged_backlog_hygiene_digests,
        backlog_hygiene_out=backlog_hygiene_out,
    )
    todo_backlog_hygiene = (
        cast(dict[str, Any], backlog_hygiene_out)
        if backlog_hygiene_out
        else None
    )
    # Only this Agent source is consumed as summary, planning and retained
    # terminal rows below. User-source and general display calls stay single-view.
    agent_todo_source_items = agent_todo_display_views["summary"]
    agent_todo_planning_source_items = agent_todo_display_views["planning"]
    task_orchestration_agent_items = select_task_orchestration_authority_items(
        item.get("agent_todos"),
        project_asset.get("agent_todos") if project_asset else None,
        role="agent",
        fallback_source_items=agent_todo_source_items,
    )
    task_orchestration_user_blockers = select_task_orchestration_authority_items(
        item.get("user_todos"),
        project_asset.get("user_todos") if project_asset else None,
        role="user",
        fallback_source_items=user_todo_source_items,
    )
    agent_scoped_user_todo_override = _agent_scoped_user_todo_override(
        state=state,
        item=item,
        user_todo_summary=user_todo_summary,
        agent_todo_summary=agent_todo_summary,
        agent_identity=agent_identity,
    )
    if agent_scoped_user_todo_override:
        item, quota, project_asset = _apply_agent_scoped_user_todo_override(
            item, quota=quota, project_asset=project_asset,
            override=agent_scoped_user_todo_override, registry_goal=registry_goal,
        )
        state, reason = str(quota["state"]), str(quota["reason"])
        normal_delivery_allowed = goal_health_ok and state == "eligible"
        recovery_allowed = _recovery_delivery_allowed(quota, plan_ok=goal_health_ok)
    if recovery_allowed and _outcome_floor_blocker_already_projected(agent_todo_summary):
        quota = {
            **quota,
            "safe_bypass_allowed": False,
            "safe_bypass_kind": None,
            "outcome_floor_blocker_projected": True,
            "reason": (
                "handoff outcome floor blocker already projected: no executable "
                "agent todo exists; wait for fresh ranker/cross-domain evidence "
                "or a new manifest before spending recovery compute"
            ),
        }
        recovery_allowed = False
        reason = str(quota["reason"])
    boundary_agent_id = normalize_todo_claimed_by((agent_identity or {}).get("agent_id"))
    delivery_continuity_anchor, delivery_continuity_todo = _receipt_delivery_continuity(
        status_payload, safe_goal_id, boundary_agent_id, agent_todo_source_items,
    )
    reward_memory_experiment_status = _resolve_reward_memory_experiment_from_status(
        status_payload,
        goal_id=safe_goal_id,
        agent_id=boundary_agent_id,
    )
    boundary_registry_value = str(status_payload.get("registry") or "").strip()
    goal_boundary = _goal_boundary(
        registry_goal or item,
        item=item,
        agent_id=boundary_agent_id,
        registry_path=Path(boundary_registry_value) if boundary_registry_value else None,
        operator_inbox_urgency_projector=operator_inbox_urgency_projector,
        reward_memory_experiment_status=reward_memory_experiment_status,
    )
    workspace_guard = None
    automation_prompt_upgrade = _automation_prompt_upgrade(
        item,
        goal_id=safe_goal_id,
        agent_identity=agent_identity,
    )
    automation_prompt_upgrade_required = bool(
        automation_prompt_upgrade
        and automation_prompt_upgrade.get("blocks_should_run") is True
    )
    blocked_priority_fallback = _blocked_priority_fallback(agent_todo_summary)
    stall_self_repair = build_quota_stall_self_repair_hint(
        item,
        state=state,
        plan_ok=goal_health_ok,
        health_items=health_items,
        user_todo_summary=user_todo_summary,
        agent_todo_summary=agent_todo_summary,
        agent_id=boundary_agent_id,
        user_todo_source_items=user_todo_source_items,
        agent_todo_source_items=agent_todo_source_items,
        standing_decision_authority=_standing_decision_authority_from_status_item(
            item,
            project_asset=project_asset,
            agent_id=boundary_agent_id,
        ),
        available_capabilities=effective_available_capabilities,
    )
    self_repair_allowed = bool(stall_self_repair and stall_self_repair.get("allowed"))
    normal_delivery_allowed, recovery_allowed, reason = apply_stall_repair_delivery_guard(
        stall_self_repair,
        normal_delivery_allowed=normal_delivery_allowed,
        recovery_allowed=recovery_allowed,
        reason=reason,
    )
    monitor_debt_arbitration = _build_monitor_debt_arbitration(
        status_payload,
        goal_id=safe_goal_id,
        agent_id=boundary_agent_id,
    )
    agent_monitor_only, work_lane_contract, task_orchestration_contract = (
        _build_agent_work_lane(
            item,
            status_payload=status_payload,
            project_asset=project_asset,
            goal_id=safe_goal_id,
            agent_id=boundary_agent_id,
            goal_boundary=goal_boundary,
            agent_identity=agent_identity,
            agent_todo_summary=agent_todo_summary,
            agent_todo_source_items=task_orchestration_agent_items,
            user_todo_source_items=task_orchestration_user_blockers,
            available_capabilities=availability["runtime_available"],
            monitor_debt_arbitration=monitor_debt_arbitration,
        )
    )
    capability_gate, capability_monitor_contract, capability_monitor_fallback = (
        build_capability_gate_with_monitor_fallback(
            agent_todo_summary,
            available_capabilities=effective_available_capabilities,
            agent_identity=agent_identity,
            monitor_item_limit=MONITOR_DUE_ITEM_LIMIT,
        )
    )
    if task_orchestration_contract_is_actionable(task_orchestration_contract):
        capability_monitor_contract = capability_monitor_fallback = None
    work_lane_contract = capability_monitor_contract or work_lane_contract
    requested_action_candidate, fallback_todo_id, fallback_source_candidate = (
        _prepare_gate_selection_candidates(
            agent_identity=agent_identity, source_items=agent_todo_source_items,
            planning_items=agent_todo_planning_source_items,
            available_capabilities=effective_available_capabilities,
            requested_todo_id=requested_action_todo_id,
            receipt_bound_todo_id=receipt_bound_todo_id,
        )
    )
    scoped_user_gate_fallback = _scoped_user_gate_fallback(
        user_todo_summary,
        agent_todo_summary,
        capability_gate=capability_gate,
        allow_unrelated_gate=bool(quota.get("safe_bypass_allowed")),
        monitor_debt_backoff_active=bool(monitor_debt_arbitration.get("active")),
        requested_todo_id=fallback_todo_id,
        requested_candidate=fallback_source_candidate,
    )
    work_lane_contract = (
        scoped_user_gate_due_monitor_contract(
            scoped_user_gate_fallback,
            current_contract=work_lane_contract,
        )
        or work_lane_contract
    )
    work_lane_contract = operator_inbox_material_review_due_work_lane_contract(
        goal_boundary,
        current_contract=work_lane_contract,
    )
    work_lane_contract = lark_inbox_reply_due_work_lane_contract(
        goal_boundary,
        current_contract=work_lane_contract,
    )
    inbox_reply_due = work_lane_contract_is_lark_inbox_reply_due(work_lane_contract)
    inbox_material_review_due = (
        work_lane_contract_is_operator_inbox_material_review_due(work_lane_contract)
    )
    inbox_priority_due = inbox_reply_due or inbox_material_review_due
    receipt_bound_agent_next_action = None
    receipt_bound_successor_replan = _pending_receipt_resume_is_ready(
        receipt_bound_successor_replan, goal_health_ok, state,
        agent_todo_summary, agent_identity, receipt_bound_todo_id,
    )
    if (
        receipt_bound_todo_id
        and not inbox_priority_due
        and not task_orchestration_contract_is_actionable(task_orchestration_contract)
    ):
        candidate = build_agent_lane_next_action(
            agent_identity=agent_identity,
            agent_todo_summary=agent_todo_summary,
            capability_gate=capability_gate,
            scoped_user_gate_fallback=scoped_user_gate_fallback,
            receipt_bound_todo_id=receipt_bound_todo_id,
            active_next_action=(
                item.get("active_state_next_action")
                or (
                    cast(dict[str, object], item.get("project_asset")).get("next_action")
                    if isinstance(item.get("project_asset"), dict)
                    else None
                )
            ),
        )
        if not (
            isinstance(candidate, dict)
            and candidate.get("selection_binding") == "heartbeat_receipt"
        ):
            candidate = build_receipt_bound_advancement_next_action(
                agent_identity=agent_identity,
                agent_todo_items=agent_todo_source_items,
                available_capabilities=effective_available_capabilities,
                receipt_bound_todo_id=receipt_bound_todo_id,
            )
        if not (
            isinstance(candidate, dict)
            and candidate.get("selection_binding") == "heartbeat_receipt"
        ):
            candidate = build_receipt_bound_monitor_next_action(
                agent_identity=agent_identity,
                agent_todo_items=agent_todo_source_items,
                available_capabilities=effective_available_capabilities,
                receipt_bound_todo_id=receipt_bound_todo_id,
                receipt_bound_monitor_phase=receipt_bound_monitor_phase,
            )
        if (
            isinstance(candidate, dict)
            and candidate.get("selection_binding") == "heartbeat_receipt"
        ):
            receipt_bound_agent_next_action = candidate
            work_lane_contract = (
                preserve_heartbeat_receipt_bound_work_lane(
                    work_lane_contract,
                    selected_todo=candidate,
                )
                or work_lane_contract
            )
        elif not receipt_bound_successor_replan:
            # The old Turn still owns its committed settlement identity, but a
            # deferred Todo is not an executable candidate.  A successor may be
            # selected only by a fresh Turn; do not leak it through work-lane
            # fallback on this replay.
            work_lane_contract = (
                _deferred_receipt_bound_work_lane(
                    todo_id=receipt_bound_todo_id,
                    source_items=agent_todo_planning_source_items,
                )
                or work_lane_contract
            )
    if inbox_priority_due:
        task_orchestration_contract = capability_gate = capability_monitor_contract = None
        capability_monitor_fallback = scoped_user_gate_fallback = workspace_guard = None
    else:
        workspace_guard = None
    registered_agent_ids = (
        list(agent_identity.get("registered_agents") or [])
        if isinstance(agent_identity, dict)
        else []
    )
    goal_frontier_context, replan_obligation = _prepare_quota_replan_context(
        status_payload=status_payload,
        safe_goal_id=safe_goal_id,
        agent_frontier_id=agent_frontier_id,
        item=item,
        project_asset=project_asset,
        user_todo_summary=user_todo_summary,
        agent_todo_summary=agent_todo_summary,
        agent_todo_terminal_source_items=agent_todo_display_views["terminal"],
        authoritative_fallback_todo_items=authoritative_fallback_todo_items,
        effective_available_capabilities=effective_available_capabilities,
        work_lane_contract=work_lane_contract,
        registered_agent_ids=registered_agent_ids,
        registry_goal=registry_goal,
        agent_identity=agent_identity,
        receipt_bound_replan_obligation_id=receipt_bound_replan_obligation_id,
        receipt_bound_replan_guard_scoped=receipt_bound_replan_guard_scoped,
        receipt_bound_replay_phase=receipt_bound_replay_phase,
        receipt_bound_guard_recorded_at=receipt_bound_guard_recorded_at,
        receipt_bound_guard_turn_instance_id=receipt_bound_guard_turn_instance_id,
        receipt_bound_replan_review=receipt_bound_replan_review,
        replan_explore_reader=replan_explore_reader,
        preferred_todo_id=receipt_bound_todo_id,
        goal_ref=goal_ref,
        todo_backlog_hygiene=todo_backlog_hygiene,
        triaged_backlog_hygiene_digests=triaged_backlog_hygiene_digests,
    )
    initial_choice = (
        requested_action_todo_id or retained_action_selection_todo_id
        if not (receipt_bound_todo_id or receipt_bound_replan_obligation_id) else None
    )

    def prioritize_initial_replan_todo(
        obligation: dict[str, Any], selected_todo: Mapping[str, object] | None,
    ) -> dict[str, Any]:
        # A retained choice can be deferred by an independent replan. Only the
        # projected selection survives that reentry as the Turn's Todo.
        if initial_choice is None or selected_todo is None:
            return obligation
        selected_todo_id = normalize_todo_id(selected_todo.get("todo_id"))
        if selected_todo_id != initial_choice:
            return obligation
        entries = (obligation.get("replan_context") or {}).get("todo_meta_goals")
        if not entries or any(row["meta_goal"]["todo_id"] == selected_todo_id for row in entries):
            return obligation
        return attach_receipt_replan_context(
            obligation, None, goal_id=safe_goal_id, agent_id=agent_frontier_id,
            source_status=status_payload, explore_reader=replan_explore_reader,
            goal_acceptance_contract=cast(Mapping[str, Any] | None, (agent_todo_summary or {}).get("goal_acceptance_contract")),
            todo_items=agent_todo_display_views["terminal"], preferred_todo_id=selected_todo_id,
            triaged_backlog_hygiene_digests=triaged_backlog_hygiene_digests,
        ) or obligation
    replan_scope = goal_frontier_context.get("replan_scope") or {}
    goal_frontier_projection = (
        cast(dict[str, Any], goal_frontier_context.get("goal_frontier_projection"))
        if isinstance(goal_frontier_context.get("goal_frontier_projection"), dict)
        else {}
    )
    projection_gap = build_state_projection_gap(item, project_asset)
    projection_gap_repair = build_state_projection_gap_repair_hint(
        projection_gap,
        candidate_should_run=bool(
            normal_delivery_allowed or recovery_allowed or self_repair_allowed
        ),
        user_todo_summary=user_todo_summary,
        agent_todo_summary=agent_todo_summary,
        work_lane_contract=work_lane_contract,
    )
    if projection_gap_repair:
        stall_self_repair = projection_gap_repair
        self_repair_allowed = True
        normal_delivery_allowed = False
        recovery_allowed = False
        reason = str(projection_gap_repair.get("reason") or reason)
    boundary_projection_repair = None
    state_path = goal_state_path(registry_goal)
    return _QuotaDecisionPreparation(
        status_payload=status_payload,
        safe_goal_id=safe_goal_id,
        goal_state_file=str(state_path.resolve()) if state_path else None,
        requested_agent_id=requested_agent_id,
        plan=plan,
        goal_health_ok=goal_health_ok,
        item=item,
        quota=quota,
        state=state,
        normal_delivery_allowed=normal_delivery_allowed,
        recovery_allowed=recovery_allowed,
        reason=reason,
        agent_identity=agent_identity,
        project_asset=project_asset,
        agent_lane_recommendation=agent_lane_recommendation,
        effective_available_capabilities=effective_available_capabilities,
        runtime_available_capabilities=availability["runtime_available"],
        receipt_bound_todo_id=receipt_bound_todo_id,
        receipt_bound_successor_replan=receipt_bound_successor_replan,
        requested_action_todo_id=requested_action_todo_id,
        requested_action_candidate=requested_action_candidate,
        action_selection_qualification=None,
        receipt_bound_monitor_phase=receipt_bound_monitor_phase,
        receipt_bound_replay_phase=receipt_bound_replay_phase,
        receipt_bound_replan_execution_pending=receipt_bound_replan_execution_pending,
        user_todo_summary=user_todo_summary,
        agent_todo_summary=agent_todo_summary,
        agent_todo_planning_source_items=agent_todo_planning_source_items,
        agent_scoped_user_todo_override=agent_scoped_user_todo_override,
        goal_boundary=goal_boundary,
        automation_prompt_upgrade=automation_prompt_upgrade,
        automation_prompt_upgrade_required=automation_prompt_upgrade_required,
        blocked_priority_fallback=blocked_priority_fallback,
        stall_self_repair=stall_self_repair,
        self_repair_allowed=self_repair_allowed,
        monitor_debt_arbitration=monitor_debt_arbitration,
        agent_monitor_only=agent_monitor_only,
        work_lane_contract=(
            _with_auxiliary_gate_scope(work_lane_contract, task_orchestration_user_blockers,
                agent_id=boundary_agent_id) if scoped_user_gate_fallback else work_lane_contract
        ),
        receipt_bound_agent_next_action=receipt_bound_agent_next_action,
        task_orchestration_contract=task_orchestration_contract,
        capability_gate=capability_gate,
        capability_monitor_fallback=capability_monitor_fallback,
        scoped_user_gate_fallback=scoped_user_gate_fallback,
        inbox_reply_due=inbox_reply_due,
        inbox_material_review_due=inbox_material_review_due,
        workspace_guard=workspace_guard,
        guarded_agent_lane_next_action=None,
        agent_frontier_id=agent_frontier_id,
        registered_agent_ids=registered_agent_ids,
        replan_obligation=replan_obligation,
        replan_scope=replan_scope,
        goal_frontier_projection=goal_frontier_projection,
        latest_replan_ack=goal_frontier_context.get("latest_replan_ack"),
        projection_gap=projection_gap,
        boundary_projection_repair=boundary_projection_repair,
        include_scheduler_detail=include_scheduler_detail,
        codex_app_current_rrule=codex_app_current_rrule,
        codex_app_automation_id=codex_app_automation_id,
        resolved_scheduler_context=resolved_scheduler_context,
        delivery_continuity_anchor=delivery_continuity_anchor,
        delivery_continuity_todo=delivery_continuity_todo,
        prioritize_initial_replan_todo=prioritize_initial_replan_todo,
        agent_todo_terminal_source_items=agent_todo_display_views["terminal"],
        todo_backlog_hygiene=todo_backlog_hygiene,
        triaged_backlog_hygiene_digests=triaged_backlog_hygiene_digests,
    )
