from __future__ import annotations

from typing import Any, TYPE_CHECKING, cast

from ..goals.acceptance_readback import configured_checks
from .effective_action import EffectiveAction

from collections.abc import Callable, Mapping
from pathlib import Path

from ..effect_runtime import effect_runtime_request_scope, effect_runtime_result

if TYPE_CHECKING:
    from ..goals.goal_frontier.fallback_source import FallbackTodoSource

from ...quota import (
    _build_quota_plan_for_goal,
)
from ..agents.agent_scope import (
    _attach_agent_identity_contracts,
)
from ..agents.agent_scope_frontier import AgentScopeFrontierAction
from ..agents.identity import (
    build_quota_agent_identity,
)
from ..agents.workspace_guard import (
    build_agent_workspace_guard,
    observe_goal_local_workspace,
)
from ..quota.decision_summary import (
    goal_missing_state_blocker as _goal_missing_state_blocker,
    quota_plan_items as _quota_plan_items,
)
from ..quota.goal_boundary import (
    registry_goal_by_id as _registry_goal_by_id,
)
from ..quota.projection_repair import build_boundary_projection_repair_hint
from ..projection_envelope_facts import seal_projection_envelope, source_fact
from ..runtime.time import now_utc_iso
from ..quota.selected_todo_projection import selected_todo_projection
from ..quota.states import (
    AutomaticTurnPauseCause,
    automatic_turn_pause_cause,
)
from ..quota.states import (
    quota_item_is_paused as _quota_item_is_paused,
)
from ..scheduler.automation_liveness import build_automation_liveness
from ..scheduler.execution_context import (
    SchedulerExecutionContextResolution,
    resolve_scheduler_execution_context,
)
from ..todos.write_hint import build_todo_write_hint
from ..work_items.autonomous_replan_obligation import (
    AUTONOMOUS_REPLAN_DEFAULT_STOP_CONDITION,
    build_autonomous_replan_obligation_payload,
)
from ..work_items.lifecycle_recovery import attach_receipt_replan_context
from ..work_items.interaction_contract import (
    _build_interaction_contract_projection,
)
from .effect_program import (
    ReceiptBoundMonitorPhase,
    ReceiptBoundReplayPhase,
    ReceiptBoundTerminalPhase,
)
from .should_run_packet import (
    _attach_automation_cadence_readback,
    _build_quota_should_run_payload,
    _execution_obligation,
    _QuotaDecisionRoute,
    _resolve_quota_should_run_route,
    _scheduler_hint,
)
from .should_run_prepare import (
    _prepare_quota_should_run_item,
    _QuotaDecisionPreparation,
)

QUOTA_PAUSED_MODE = "quota_paused"
GOAL_STOPPED_MODE = "goal_stopped"
HOST_TURN_INTERRUPTED_MODE = "host_turn_interrupted"


def _tracked_read_callback(
    callback: Callable[..., Any] | None,
    *,
    source_id: str,
    direct_sources: dict[str, dict[str, Any]],
) -> Callable[..., Any] | None:
    """Record a supplied live reader only when quota invokes it."""

    if callback is None:
        return None

    def tracked(*args: Any, **kwargs: Any) -> Any:
        read_at = now_utc_iso()
        try:
            result = callback(*args, **kwargs)
        except (OSError, RuntimeError, ValueError):
            direct_sources[source_id] = source_fact(
                source_id,
                read_status="unreadable",
                last_read_at=read_at,
                unreadable_count=1,
            )
            raise
        read_status = (
            "unreadable"
            if isinstance(result, Mapping)
            and result.get("projection_status") == "unavailable"
            else "read"
        )
        direct_sources[source_id] = source_fact(
            source_id,
            read_status=read_status,
            last_read_at=read_at,
            item_count=0 if result is None else 1,
            unreadable_count=1 if read_status == "unreadable" else 0,
        )
        return result

    return tracked


def _automation_cadence_source(
    payload: Mapping[str, Any], *, observed_at: str
) -> dict[str, Any] | None:
    readback = payload.get("automation_cadence_readback")
    if not isinstance(readback, Mapping):
        return None
    eligibility = readback.get("eligibility")
    reason = (
        str(eligibility.get("reason") or "")
        if isinstance(eligibility, Mapping)
        else "owner_read_failed"
    )
    if reason == "runtime_root_unavailable":
        return source_fact("automation_cadence", read_status="not_read")
    if reason == "owner_read_failed":
        return source_fact(
            "automation_cadence",
            read_status="unreadable",
            last_read_at=observed_at,
            unreadable_count=1,
        )
    return source_fact(
        "automation_cadence",
        last_read_at=observed_at,
        item_count=1,
    )


def _attach_quota_should_run_envelope(
    payload: dict[str, Any],
    status_payload: Mapping[str, Any],
    *,
    safe_goal_id: str,
    direct_sources: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    observed_at = now_utc_iso()
    status_envelope = status_payload.get("projection_envelope")
    has_status_envelope = isinstance(status_envelope, Mapping)
    cadence_source = _automation_cadence_source(payload, observed_at=observed_at)
    goal_found = not (
        payload.get("state") == "unknown"
        and payload.get("status") == "goal_not_found"
    )
    omitted = []
    if not goal_found:
        omitted.append(
            {
                "reason": "goal_not_found",
                "count": 1,
                "refs": [safe_goal_id] if safe_goal_id else [],
            }
        )
    payload["projection_envelope"] = seal_projection_envelope(
        projection="quota_should_run",
        observed_at=observed_at,
        sources=[
            *[dict(row) for row in direct_sources.values()],
            *([cadence_source] if cadence_source else []),
            *(
                []
                if has_status_envelope
                else [source_fact("status", read_status="not_read")]
            ),
        ],
        coverage={
            "scope": "goal",
            "expected_count": 1,
            "included_count": 1 if goal_found else 0,
            "omitted": omitted,
        },
        upstream=[dict(cast(dict[str, Any], status_envelope))] if has_status_envelope else [],
    )
    return payload


def _app_scheduler_state_read_observer(
    direct_sources: dict[str, dict[str, Any]],
    observe_state: Callable[[Mapping[str, Any]], None] | None,
) -> Callable[[Mapping[str, Any]], None]:
    def record(readback: Mapping[str, Any]) -> None:
        previous = direct_sources.get("app_scheduler_state", {})
        unreadable_count = int(previous.get("unreadable_count") or 0)
        if readback.get("read_status") == "unreadable":
            unreadable_count += 1
        item_count = max(
            int(previous.get("item_count") or 0),
            1 if isinstance(readback.get("state"), Mapping) else 0,
        )
        direct_sources["app_scheduler_state"] = source_fact(
            "app_scheduler_state",
            read_status="unreadable" if unreadable_count else "read",
            last_read_at=now_utc_iso(),
            item_count=item_count,
            unreadable_count=unreadable_count,
        )
        if observe_state is not None:
            observe_state(readback)

    return record


def _record_unread_app_scheduler_state_source(
    resolved_scheduler_context: SchedulerExecutionContextResolution,
    direct_sources: dict[str, dict[str, Any]],
) -> None:
    context = resolved_scheduler_context.context
    if not (
        resolved_scheduler_context.ok
        and context is not None
        and context.app_automation_applicable
        and "app_scheduler_state" not in direct_sources
    ):
        return
    direct_sources["app_scheduler_state"] = source_fact(
        "app_scheduler_state",
        read_status="not_read",
    )


def _workspace_guard_stall_obligation(
    prepared: _QuotaDecisionPreparation,
    *,
    stall: Mapping[str, Any],
    selected_todo: Mapping[str, Any] | None,
    replan_explore_reader: Callable[[str, str | None], Mapping[str, Any] | None] | None = None,
) -> dict[str, Any]:
    todo_id = str(stall.get("todo_id") or (selected_todo or {}).get("todo_id") or "").strip() or None
    bounces = int(stall.get("consecutive_bounces") or 0)
    threshold = int(stall.get("threshold") or 2)
    summary = prepared.agent_todo_summary or {}
    deferred_ready_count = int(summary.get("current_agent_deferred_resume_count") or 0)
    ready_deferred_ids = [
        str(row.get("todo_id"))
        for row in (summary.get("current_agent_deferred_resume_candidates") or [])
        if isinstance(row, Mapping) and str(row.get("todo_id") or "").strip()
    ][:3]
    trigger: dict[str, Any] = {
        "kind": "workspace_guard_stall",
        "section": "workspace_guard_stall",
        "text": str(
            stall.get("reason")
            or "consecutive agent_workspace_repair bounces without progress require control-plane replanning"
        ),
        "agent_id": prepared.agent_frontier_id,
        "consecutive_bounces": bounces,
        "threshold": threshold,
        **({"todo_id": todo_id} if todo_id else {}),
        **(
            {"bounce_turn_ids": list(stall["bounce_turn_ids"])}
            if isinstance(stall.get("bounce_turn_ids"), list)
            else {}
        ),
        **(
            {
                "current_agent_deferred_resume_count": deferred_ready_count,
                "ready_deferred_todo_ids": ready_deferred_ids,
            }
            if deferred_ready_count > 0
            else {}
        ),
    }
    target_label = todo_id or "the selected Todo"
    deferred_note = (
        f" Ready deferred Todo(s) ({', '.join(ready_deferred_ids) or deferred_ready_count}) are also available."
        if deferred_ready_count > 0
        else ""
    )
    obligation = build_autonomous_replan_obligation_payload(
        schema_version="autonomous_replan_obligation_v0",
        agent_id=prepared.agent_frontier_id,
        include_agent_id=True,
        stall_threshold=threshold,
        trigger_count=1,
        triggers=[trigger],
        guidance_actions=[
            "defer_or_rescope_workspace_blocked_todo",
            "switch_to_independent_worktree",
            "write_blocker",
            "update_agent_vision",
        ],
        todo_actions=[],
        stop_condition=AUTONOMOUS_REPLAN_DEFAULT_STOP_CONDITION,
        recommended_action=(
            f"workspace_guard bounced {bounces} consecutive turns on {target_label} without repository progress. "
            "Do NOT edit repository files in this canonical checkout; perform zero-repo-edit control-plane replanning "
            "(defer, re-scope, or record a concrete blocker/vision update, or relocate to an independent git worktree)."
            f"{deferred_note}"
        ),
    )
    return attach_receipt_replan_context(
        obligation,
        None,
        goal_id=prepared.safe_goal_id,
        agent_id=prepared.agent_frontier_id,
        source_status=prepared.status_payload,
        explore_reader=replan_explore_reader,
        goal_acceptance_contract=summary.get("goal_acceptance_contract"),
        todo_items=(
            prepared.agent_todo_terminal_source_items
            if prepared.agent_todo_terminal_source_items is not None
            else prepared.agent_todo_planning_source_items
        ),
        preferred_todo_id=todo_id,
        triaged_backlog_hygiene_digests=prepared.triaged_backlog_hygiene_digests,
    ) or obligation


def _apply_workspace_guard_stall_escalation(
    prepared: _QuotaDecisionPreparation,
    *,
    workspace_guard: Mapping[str, Any] | None,
    selected_todo: Mapping[str, Any] | None,
    runtime_root: str | Path | None,
    turn_instance_id: str | None,
    goal_ref: Mapping[str, object] | None,
    replan_explore_reader: Callable[[str, str | None], Mapping[str, Any] | None] | None,
) -> None:
    effective_runtime_root = runtime_root or prepared.status_payload.get("runtime_root")
    if not (workspace_guard and effective_runtime_root and prepared.agent_frontier_id):
        return
    selected_todo_id = (
        str(selected_todo.get("todo_id") or "").strip() or None
        if isinstance(selected_todo, Mapping)
        else None
    )
    stall = effect_runtime_result(
        "quota.workspace_guard_stall.evaluate",
        {
            "runtime_root": str(effective_runtime_root),
            "goal_id": prepared.safe_goal_id,
            "agent_id": prepared.agent_frontier_id,
            "todo_id": selected_todo_id,
            "current_turn_instance_id": turn_instance_id,
            "goal_ref": dict(goal_ref) if goal_ref is not None else None,
        },
        retry_safe=True,
    )
    if not isinstance(stall, Mapping):
        return
    if stall.get("detected") is True or int(stall.get("consecutive_bounces") or 0) > 0:
        prepared.workspace_guard_stall = dict(stall)
    if (
        stall.get("detected") is True
        and prepared.replan_obligation is None
        and prepared.receipt_bound_todo_id is None
        and not prepared.inbox_priority_due
    ):
        prepared.replan_obligation = _workspace_guard_stall_obligation(
            prepared,
            stall=stall,
            selected_todo=selected_todo,
            replan_explore_reader=replan_explore_reader,
        )


def _apply_selected_todo_guards(
    prepared: _QuotaDecisionPreparation,
    route: _QuotaDecisionRoute,
    *,
    workspace_path: Path | None = None,
    direct_sources: dict[str, dict[str, Any]] | None = None,
    runtime_root: str | Path | None = None,
    turn_instance_id: str | None = None,
    goal_ref: Mapping[str, object] | None = None,
    replan_explore_reader: Callable[[str, str | None], Mapping[str, Any] | None] | None = None,
) -> _QuotaDecisionRoute:
    """Bind workspace and boundary guards to the exact projected Todo.

    Delivery continuity and agent steering can reorder runnable candidates.  These
    guards therefore run after the delivery route has selected a Todo, then freeze
    that selection while the policy route is recomputed with any resulting repair.
    """

    # Only standalone replanning skips selected-Todo guards. Both guard
    # helpers can fall back to a recommendation when given no selection.
    if (
        route.replan_decision_allowed
        or route.effective_action
        == AgentScopeFrontierAction.SUCCESSOR_REPLAN_REQUIRED.value
    ):
        return route

    selected_todo = selected_todo_projection(
        agent_lane_next_action=route.agent_lane_next_action,
        work_lane_contract=route.payload_work_lane_contract,
        agent_scope_frontier=route.agent_scope_frontier,
    )
    if (
        selected_todo is None
        and prepared.requested_action_todo_id is not None
        and (prepared.action_selection_qualification or {}).get("state")
        in {"deferred", "rejected"}
    ):
        # The typed selection owner refused this choice before workspace checks.
        # A guard's legacy default fallback must not replace that refusal with
        # a repair for a different, unselected Todo.
        return route
    summary = prepared.agent_todo_summary or {}
    no_executable_work = not selected_todo and not any(
        summary.get(field) for field in (
            "first_executable_items", "executable_backlog_items", "monitor_due_items",
        )
    )
    if (
        summary.get("all_advancement_held") is True and no_executable_work
        and (route.normal_delivery_allowed or route.recovery_allowed)
        and not prepared.inbox_priority_due and prepared.receipt_bound_todo_id is None
    ):
        # Do not replace the last occupied offer with untargeted Goal work.
        prepared.normal_delivery_allowed = False
        prepared.recovery_allowed = False
        prepared.reason = "All eligible tasks have active execution leases. Recheck after release or expiry."
        return _resolve_quota_should_run_route(prepared)
    acceptance = summary.get("goal_acceptance_contract")
    if isinstance(acceptance, dict) and configured_checks(acceptance) is not None:
        # The typed owner retains completed/archived work. A failed preflight
        # check on an empty Goal is not evidence that any work has happened;
        # preserve its initial planning. A currently accepted result can still
        # suppress redundant empty delivery without declaring the Goal complete.
        has_existing_work_basis = bool(acceptance.get("tasks")) or acceptance.get("status") == "accepted"
        if (
            route.normal_delivery_allowed
            and not route.recovery_allowed
            and prepared.receipt_bound_todo_id is None
            and not prepared.inbox_priority_due
            and has_existing_work_basis
            and no_executable_work
        ):
            # An empty generic Goal recommendation cannot replace the owner's
            # current acceptance scope with another paid work attempt.
            # Original receipt recovery, admitted replan and actual independent
            # work retain their own routes; this only removes new empty delivery.
            prepared.normal_delivery_allowed = False
            prepared.reason = (
                f"Current scoped acceptance is {acceptance.get('status') or 'unavailable'}; "
                "no executable work is available. Inspect the preserved contract "
                "and results with loopx goal-acceptance inspect, then verify or "
                "repair the existing requirement."
            )
            route = _resolve_quota_should_run_route(prepared)
        held_ids = acceptance.get("held_todo_ids") or []
        held_selection = bool(selected_todo and selected_todo.get("todo_id") in held_ids)
        # Native guards already filtered these lanes. Do not let a generic
        # Goal recommendation recreate advancement permission from held work.
        no_runnable_work = bool(held_ids) and no_executable_work
        if (
            (route.normal_delivery_allowed or route.recovery_allowed)
            and not prepared.inbox_priority_due
            and (held_selection or no_runnable_work)
        ):
            prepared.normal_delivery_allowed = False
            prepared.recovery_allowed = False
            prepared.reason = (
                "Goal acceptance holds the current work; inspect its contract and "
                "ask the owner to configure or rebind the current Todo."
            )
            route = _resolve_quota_should_run_route(prepared)
    workspace_guard = None
    # A compact legacy projection may legitimately omit every boundary field.
    # Observe the selected workspace without inventing a write grant.
    goal_boundary = prepared.goal_boundary or {}
    captured_workspace: dict[str, Any] = {}
    local_workspace = observe_goal_local_workspace(
        prepared.item, selected_todo, goal_boundary.get("write_scope", []),
        captured_out=captured_workspace,
    )
    if captured_workspace:
        prepared.captured_local_workspace = captured_workspace
    if direct_sources is not None:
        direct_sources["delivery_workspace"] = source_fact(
            "delivery_workspace",
            last_read_at=now_utc_iso(),
            item_count=1 if selected_todo else 0,
        )
    item_todos = prepared.item.get("agent_todos") if isinstance(prepared.item, Mapping) else None
    asset_todos = prepared.project_asset.get("agent_todos") if isinstance(prepared.project_asset, Mapping) else None
    raw_todos = item_todos if isinstance(item_todos, dict) and item_todos else asset_todos
    if not prepared.inbox_priority_due:
        workspace_guard = build_agent_workspace_guard(
            prepared.item,
            prepared.agent_identity,
            agent_todo_summary=prepared.agent_todo_summary,
            selected_todo=selected_todo,
            current_path=workspace_path,
            local_workspace=local_workspace,
            project_asset=prepared.project_asset,
            raw_agent_todo_summary=raw_todos if isinstance(raw_todos, dict) else None,
        )
    boundary_projection_repair = build_boundary_projection_repair_hint(
        {**goal_boundary, "write_scope": [
            *goal_boundary.get("write_scope", []),
            *local_workspace.get("allowed_write_scopes", []),
        ]},
        prepared.agent_todo_summary,
        candidate_should_run=bool(route.should_run),
        capability_gate=prepared.capability_gate,
        selected_todo=selected_todo,
        raw_agent_todo_summary=raw_todos if isinstance(raw_todos, dict) else None,
        goal_repo=prepared.item.get("repo") if isinstance(prepared.item, dict) else None,
    )
    if not workspace_guard and not boundary_projection_repair:
        return route

    prepared.workspace_guard = workspace_guard
    _apply_workspace_guard_stall_escalation(
        prepared,
        workspace_guard=workspace_guard,
        selected_todo=selected_todo,
        runtime_root=runtime_root,
        turn_instance_id=turn_instance_id,
        goal_ref=goal_ref,
        replan_explore_reader=replan_explore_reader,
    )
    if isinstance(route.agent_lane_next_action, dict):
        prepared.guarded_agent_lane_next_action = route.agent_lane_next_action
    if boundary_projection_repair:
        prepared.boundary_projection_repair = boundary_projection_repair
        prepared.stall_self_repair = boundary_projection_repair
        prepared.self_repair_allowed = True
        prepared.normal_delivery_allowed = False
        prepared.recovery_allowed = False
        prepared.reason = str(
            boundary_projection_repair.get("reason") or prepared.reason
        )
    return _resolve_quota_should_run_route(prepared)


def build_quota_paused_should_run_payload(
    status_payload: dict[str, Any],
    *,
    safe_goal_id: str,
    requested_agent_id: str | None,
    item: dict[str, Any],
    plan: dict[str, Any],
    goal_health_ok: bool,
    include_scheduler_detail: bool,
    codex_app_current_rrule: Any,
    codex_app_automation_id: Any = None,
    resolved_scheduler_context: SchedulerExecutionContextResolution,
    runtime_root: str | Path | None = None,
    goal_ref: Mapping[str, object] | None = None,
    host_turn_interrupt: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Project one canonical hard-pause contract with no lane contradiction.

    Whether the owner stopped the Goal lifecycle, set its compute quota to zero,
    or pressed Stop in Codex App, every automatic authority field resolves to
    `should_run=false`, all delivery/repair permissions false, `DONT_NOTIFY`, no
    quota spend, and a scheduler cadence that is never `run_now`. The typed
    pause cause preserves the distinct resume authority for the host scheduler.
    """

    quota = cast(dict[str, Any], item.get("quota")) if isinstance(item.get("quota"), dict) else {}
    quota = {**quota, "state": "paused"}
    pause_cause = automatic_turn_pause_cause(
        {"quota": quota}
    ) or AutomaticTurnPauseCause.COMPUTE_QUOTA_ZERO
    goal_stopped = pause_cause is AutomaticTurnPauseCause.GOAL_STOPPED
    host_interrupted = pause_cause is AutomaticTurnPauseCause.HOST_TURN_INTERRUPTED
    recommended_mode = (
        GOAL_STOPPED_MODE
        if goal_stopped
        else HOST_TURN_INTERRUPTED_MODE
        if host_interrupted
        else QUOTA_PAUSED_MODE
    )
    reason = (
        "previous Codex App turn was interrupted by Stop; pause the recurring heartbeat until explicit user resume"
        if host_interrupted
        else str(
            quota.get("reason")
            or (
                "goal is stopped by owner; automatic agent turns are paused"
                if goal_stopped
                else "compute quota is 0; automatic agent turns are paused"
            )
        )
    )
    agent_identity = build_quota_agent_identity(item, agent_id=requested_agent_id)
    heartbeat_recommendation = {
        "source": "quota.should-run",
        "recommended_mode": recommended_mode,
        "notify": "DONT_NOTIFY",
        "reason": reason,
        "spend_policy": (
            "do not append quota spend while the Goal lifecycle is stopped"
            if goal_stopped
            else "do not append quota spend after a Codex App Stop interrupt"
            if host_interrupted
            else "do not append quota spend while compute quota is paused"
        ),
    }
    execution_obligation = _execution_obligation(
        should_run=False,
        effective_action=EffectiveAction.QUOTA_SKIP.value,
        heartbeat_recommendation=heartbeat_recommendation,
    )
    payload: dict[str, Any] = {
        "ok": goal_health_ok,
        "status_health_ok": goal_health_ok,
        "mode": "should-run",
        "goal_id": safe_goal_id,
        "decision": "skip",
        "should_run": False,
        "normal_delivery_allowed": False,
        "recovery_delivery_allowed": False,
        "self_repair_allowed": False,
        "capability_repair_allowed": False,
        "workspace_repair_allowed": False,
        "effective_action": EffectiveAction.QUOTA_SKIP.value,
        "actionable_by_codex": False,
        "reason": reason,
        "quota": quota,
        "pause_cause": pause_cause.value,
        "state": "paused",
        "safe_bypass_allowed": False,
        "waiting_on": item.get("waiting_on"),
        "status": item.get("status"),
        "lifecycle_phase": item.get("lifecycle_phase"),
        "lifecycle_flags": item.get("lifecycle_flags"),
        "source": item.get("source"),
        "recommended_action": reason,
        "requires_user_action": False,
        "heartbeat_recommendation": heartbeat_recommendation,
        "execution_obligation": execution_obligation,
        "plan_summary": plan.get("summary"),
        "todo_write_hint": build_todo_write_hint(safe_goal_id),
    }
    payload = _attach_agent_identity_contracts(
        payload=payload,
        agent_identity=agent_identity,
    )
    if goal_ref is not None:
        payload["goal_ref"] = dict(goal_ref)
    if host_interrupted and isinstance(host_turn_interrupt, Mapping):
        payload["host_turn_interrupt"] = dict(host_turn_interrupt)
    effective_agent_id = (
        str(agent_identity.get("agent_id") or "").strip()
        if isinstance(agent_identity, Mapping)
        else ""
    ) or requested_agent_id
    _attach_automation_cadence_readback(
        payload,
        goal_id=safe_goal_id,
        agent_id=effective_agent_id,
        automation_id=codex_app_automation_id,
        runtime_root=(
            runtime_root
            or status_payload.get("runtime_root")
        ),
        resolved_scheduler_context=resolved_scheduler_context,
    )
    payload["automation_liveness"] = build_automation_liveness(payload)
    payload["interaction_contract"], arbitration = _build_interaction_contract_projection(
        payload, agent_scope_frontier_actions=[action.value for action in AgentScopeFrontierAction],
        available_capabilities=None,
        scheduler_execution_context=resolved_scheduler_context,
        runtime_root=(
            str(runtime_root)
            if runtime_root
            else str(status_payload.get("runtime_root"))
            if status_payload.get("runtime_root")
            else None
        ),
    )
    payload["scheduler_hint"] = _scheduler_hint(
        payload, arbitration=arbitration,
        include_detail=include_scheduler_detail,
        available_capabilities=None,
        codex_app_current_rrule=codex_app_current_rrule,
        codex_app_automation_id=codex_app_automation_id,
        scheduler_execution_context=resolved_scheduler_context,
    )
    return payload


def _apply_missing_state_health_guidance(
    payload: dict[str, Any],
    status_payload: dict[str, Any],
    *,
    goal_id: str,
) -> None:
    """Name the registry health blocker and its repair on a health skip.

    The live quota lane can still carry the generic "run the first adapter
    tick" action while status has already reported the Goal's active state file
    as missing. Replace that guidance on the eligible health skip so the packet
    points at the same reconnect/retire repair as the status finding. Other
    skip routes (operator gate, terminal closure, monitor quiet, automation
    upgrade) keep their own channel and interaction contract.
    """

    if payload.get("should_run") is True:
        return
    if payload.get("status_health_ok") is not False:
        return
    if payload.get("effective_action") != EffectiveAction.QUOTA_SKIP.value:
        return
    if payload.get("state") != "eligible":
        return
    if payload.get("safe_bypass_allowed") is True:
        return
    blocker = _goal_missing_state_blocker(status_payload, goal_id=goal_id)
    if blocker is None:
        return
    recommended = str(blocker.get("recommended_action") or "").strip()
    message = str(blocker.get("message") or "").strip()
    payload["state"] = "blocked_health"
    payload["status"] = "state_file_missing"
    payload["source"] = "global_registry"
    payload["reason"] = recommended or message or payload.get("reason")
    if recommended:
        payload["recommended_action"] = recommended


@effect_runtime_request_scope()
def build_quota_should_run(
    status_payload: dict[str, Any],
    *,
    goal_id: str,
    agent_id: str | None = None,
    available_capabilities: Any = None,
    include_scheduler_detail: bool = False,
    include_agent_todo_detail: bool = False,
    codex_app_current_rrule: Any = None,
    codex_app_automation_id: Any = None,
    scheduler_execution_context: (
        Mapping[str, Any] | SchedulerExecutionContextResolution | None
    ) = None,
    operator_inbox_urgency_projector: Callable[..., dict[str, Any]] | None = None,
    receipt_bound_todo_id: str | None = None,
    requested_action_todo_id: str | None = None,
    requires_separate_replan: bool = False,
    retained_action_selection_todo_id: str | None = None,
    receipt_bound_monitor_phase: ReceiptBoundMonitorPhase | None = None,
    receipt_bound_replay_phase: ReceiptBoundReplayPhase | None = None,
    receipt_bound_terminal_phase: ReceiptBoundTerminalPhase | None = None,
    receipt_bound_replan_obligation_id: str | None = None,
    receipt_bound_replan_guard_scoped: bool = False,
    receipt_event: Mapping[str, Any] | None = None,
    receipt_bound_replan_execution_pending: bool = False,
    receipt_bound_successor_replan: bool = False,
    receipt_bound_guard_recorded_at: str | None = None,
    receipt_bound_guard_turn_instance_id: str | None = None,
    receipt_bound_replan_review: Mapping[str, Any] | None = None,
    turn_instance_id: str | None = None,
    execution_turn_instance_id: str | None = None,
    quota_preview: bool = False,
    runtime_root: str | Path | None = None,
    workspace_path: Path | None = None,
    goal_ref: Mapping[str, object] | None = None,
    authoritative_fallback_todo_items: FallbackTodoSource = None,
    replan_explore_reader: Callable[[str, str | None], Mapping[str, Any] | None] | None = None,
    app_scheduler_state_observer: Callable[[Mapping[str, Any]], None] | None = None,
    reuse_fresh_canonical_snapshot: bool = False,
    host_turn_interrupt: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    safe_goal_id = str(goal_id or "").strip()
    direct_sources: dict[str, dict[str, Any]] = {}
    tracked_operator_inbox_reader = _tracked_read_callback(
        operator_inbox_urgency_projector,
        source_id="operator_inbox",
        direct_sources=direct_sources,
    )
    tracked_replan_explore_reader = _tracked_read_callback(
        replan_explore_reader,
        source_id="replan_explore",
        direct_sources=direct_sources,
    )
    resolved_scheduler_context = resolve_scheduler_execution_context(
        scheduler_execution_context
    )
    if receipt_bound_replay_phase is None:
        receipt_bound_replay_phase = receipt_bound_terminal_phase
    registry_goals = _registry_goal_by_id(status_payload)
    plan, goal_health_ok = _build_quota_plan_for_goal(
        status_payload, goal_id=safe_goal_id, registry_goals=registry_goals,
    )
    item = next(
        (
            candidate
            for candidate in _quota_plan_items(plan)
            if candidate.get("goal_id") == safe_goal_id
        ),
        None,
    )
    health_items = (
        cast(list[Any], plan.get("health_items"))
        if isinstance(plan.get("health_items"), list)
        else []
    )
    health_item = next(
        (
            candidate
            for candidate in health_items
            if isinstance(candidate, dict) and candidate.get("goal_id") == safe_goal_id
        ),
        None,
    )
    if item:
        host_interrupted = (
            not _quota_item_is_paused(item)
            and isinstance(host_turn_interrupt, Mapping)
            and host_turn_interrupt.get("status") == "interrupted"
        )
        if _quota_item_is_paused(item) or host_interrupted:
            paused_item = (
                {
                    **item,
                    "quota": {
                        **(
                            cast(dict[str, Any], item.get("quota"))
                            if isinstance(item.get("quota"), dict)
                            else {}
                        ),
                        "state": "paused",
                        "pause_cause": AutomaticTurnPauseCause.HOST_TURN_INTERRUPTED.value,
                    },
                }
                if host_interrupted
                else item
            )
            payload = build_quota_paused_should_run_payload(
                status_payload,
                safe_goal_id=safe_goal_id,
                requested_agent_id=agent_id,
                item=paused_item,
                plan=plan,
                goal_health_ok=goal_health_ok,
                include_scheduler_detail=include_scheduler_detail,
                codex_app_current_rrule=codex_app_current_rrule,
                codex_app_automation_id=codex_app_automation_id,
                resolved_scheduler_context=resolved_scheduler_context,
                runtime_root=runtime_root,
                goal_ref=goal_ref,
                host_turn_interrupt=host_turn_interrupt if host_interrupted else None,
            )
            return _attach_quota_should_run_envelope(
                payload,
                status_payload,
                safe_goal_id=safe_goal_id,
                direct_sources=direct_sources,
            )
        prepared = _prepare_quota_should_run_item(
            status_payload,
            safe_goal_id=safe_goal_id,
            requested_agent_id=agent_id,
            available_capabilities=available_capabilities,
            include_scheduler_detail=include_scheduler_detail,
            codex_app_current_rrule=codex_app_current_rrule,
            codex_app_automation_id=codex_app_automation_id,
            resolved_scheduler_context=resolved_scheduler_context,
            operator_inbox_urgency_projector=tracked_operator_inbox_reader,
            registry_goal=registry_goals.get(safe_goal_id) or {},
            plan=plan,
            goal_health_ok=goal_health_ok,
            item=item,
            health_items=health_items,
            receipt_bound_todo_id=receipt_bound_todo_id,
            requested_action_todo_id=requested_action_todo_id,
            retained_action_selection_todo_id=retained_action_selection_todo_id,
            receipt_bound_monitor_phase=receipt_bound_monitor_phase,
            receipt_bound_replay_phase=receipt_bound_replay_phase,
            receipt_bound_replan_obligation_id=receipt_bound_replan_obligation_id,
            receipt_bound_replan_guard_scoped=receipt_bound_replan_guard_scoped,
            receipt_bound_replan_execution_pending=receipt_bound_replan_execution_pending,
            receipt_bound_successor_replan=receipt_bound_successor_replan,
            authoritative_fallback_todo_items=authoritative_fallback_todo_items,
            replan_explore_reader=tracked_replan_explore_reader,
            receipt_bound_guard_recorded_at=receipt_bound_guard_recorded_at,
            receipt_bound_guard_turn_instance_id=receipt_bound_guard_turn_instance_id,
            receipt_bound_replan_review=receipt_bound_replan_review,
            reuse_fresh_canonical_snapshot=reuse_fresh_canonical_snapshot,
            goal_ref=goal_ref,
        )
        if runtime_root is not None and turn_instance_id and prepared.agent_frontier_id:
            prepared.vision_initialization_context = {
                "runtime_root": str(runtime_root), "goal_id": safe_goal_id,
                "agent_id": prepared.agent_frontier_id, "turn_instance_id": turn_instance_id,
                "goal_ref": dict(goal_ref) if goal_ref is not None else None,
                "receipt_bound": bool(receipt_bound_todo_id or receipt_bound_replan_obligation_id),
                "todo_summary": prepared.agent_todo_summary,
                "todo_items": prepared.agent_todo_planning_source_items,
                "replan_obligation": prepared.replan_obligation,
                "acceptance_gaps": prepared.goal_frontier_projection.get("acceptance_gaps"),
            }
        if prepared.replan_obligation:
            candidate = prepared.receipt_bound_agent_next_action or prepared.requested_action_candidate or {}
            details = (receipt_event or {}).get("details") or {}
            prepared.periodic_replan_work = {
                "requested": prepared.requested_action_todo_id,
                "requires_separate_replan": requires_separate_replan,
                "bound": receipt_bound_todo_id,
                "phase": receipt_bound_replay_phase,
                "receipt_action": (receipt_event or {}).get("status"),
                "receipt_delivery": details.get("delivery_allowed"),
                "lease_required": details.get("prepared_lease_required"),
                "claim_epoch": details.get("claim_lease_epoch"),
                "receipt_replan_obligation_id": details.get("semantic_replan_obligation_id"),
                "candidate": {key: candidate.get(key) for key in ("todo_id", "task_class", "status")},
                "lane": (prepared.work_lane_contract or {}).get("lane"),
                "monitor_only": prepared.agent_monitor_only,
            }
        route = _resolve_quota_should_run_route(prepared)
        route = _apply_selected_todo_guards(
            prepared,
            route,
            workspace_path=workspace_path,
            direct_sources=direct_sources,
            runtime_root=runtime_root,
            turn_instance_id=turn_instance_id,
            goal_ref=goal_ref,
            replan_explore_reader=tracked_replan_explore_reader,
        )
        payload = _build_quota_should_run_payload(
            prepared,
            route,
            execution_turn_instance_id=execution_turn_instance_id,
            quota_preview=quota_preview,
            turn_instance_id=turn_instance_id,
            include_agent_todo_detail=include_agent_todo_detail,
            runtime_root=runtime_root,
            workspace_path=workspace_path,
            goal_ref=goal_ref,
            scheduler_state_read_observer=_app_scheduler_state_read_observer(
                direct_sources, app_scheduler_state_observer,
            ),
        )
        _apply_missing_state_health_guidance(
            payload,
            status_payload,
            goal_id=safe_goal_id,
        )
        _record_unread_app_scheduler_state_source(
            resolved_scheduler_context,
            direct_sources,
        )
        return _attach_quota_should_run_envelope(
            payload,
            status_payload,
            safe_goal_id=safe_goal_id,
            direct_sources=direct_sources,
        )
    if health_item:
        payload = {
            "ok": False,
            "mode": "should-run",
            "goal_id": safe_goal_id,
            "decision": "skip",
            "should_run": False,
            "reason": str(
                health_item.get("recommended_action")
                or "health item blocks automatic compute"
            ),
            "state": "blocked_health",
            "waiting_on": health_item.get("waiting_on"),
            "status": health_item.get("status"),
            "source": health_item.get("source"),
            "recommended_action": health_item.get("recommended_action"),
            "plan_summary": plan.get("summary"),
        }
        _attach_automation_cadence_readback(
            payload,
            goal_id=safe_goal_id,
            agent_id=agent_id,
            automation_id=codex_app_automation_id,
            runtime_root=runtime_root or status_payload.get("runtime_root"),
            resolved_scheduler_context=resolved_scheduler_context,
        )
        return _attach_quota_should_run_envelope(
            payload,
            status_payload,
            safe_goal_id=safe_goal_id,
            direct_sources=direct_sources,
        )
    payload = {
        "ok": False,
        "mode": "should-run",
        "goal_id": safe_goal_id,
        "decision": "skip",
        "should_run": False,
        "reason": "goal is not present in the registered quota plan",
        "state": "unknown",
        "waiting_on": None,
        "status": "goal_not_found",
        "source": "quota",
        "recommended_action": (
            "run `loopx registry` and connect or sync the goal before spending compute"
        ),
        "plan_summary": plan.get("summary"),
    }
    return _attach_quota_should_run_envelope(
        payload,
        status_payload,
        safe_goal_id=safe_goal_id,
        direct_sources=direct_sources,
    )
