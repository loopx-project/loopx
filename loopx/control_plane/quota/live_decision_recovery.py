from __future__ import annotations

from collections.abc import Iterable, Mapping
from functools import partial
from pathlib import Path
from typing import cast

from ...agent_registry import load_goal_from_registry, registered_agent_ids_for_goal
from ..agents.identity import build_quota_agent_identity
from ..scheduler.arbitration import SchedulerArbitration
from ..scheduler.execution_context import (
    SchedulerExecutionContextResolution,
    resolve_scheduler_execution_context,
)
from .effect_program import ReceiptBoundMonitorPhase, ReceiptBoundReplayPhase
from .live_decision_contracts import (
    ApplyUnsettledRecoveryFn,
    ApplyWaitRecoveryFn,
    AttachSettlementProgressFn,
    BoundedResearchFrontierProjector,
    BuildSchedulerHintFn,
    HostObservationResolver,
    HostTurnInterruptObserver,
    LoadAppSchedulerStateFn,
    ReadHeartbeatSettlementFn,
)
from .live_decision_replan import (
    _original_replan_settlement_required,
    _prepared_execution_needs_readback,
    _receipt_bound_recovery_todo,
    owner_resume_action_id,
    resolve_host_rrule_and_automation,
)
from .settlement import QuotaSettlementReadback


def observe_codex_app_host_turn_interrupt(
    *,
    codex_app_host: bool,
    goals: Iterable[Mapping[str, object]],
    goal_id: str,
    agent_id: str | None,
    observer: HostTurnInterruptObserver | None = None,
) -> dict[str, object] | None:
    """Return a public-safe Codex App Stop observation when the wake follows Stop."""

    if not codex_app_host:
        return None
    from ...thread_agent_binding import list_attached_session_bindings, normalize_todo_claimed_by

    if observer is None:
        from ...codex_app_thread_activity import observe_codex_app_heartbeat_interrupt

        observer = observe_codex_app_heartbeat_interrupt

    target = normalize_todo_claimed_by(agent_id)
    bound: set[str] = set()
    peers: set[str] = set()
    foreign: set[str] = set()
    for binding in list_attached_session_bindings(goals):
        if binding["host_surface"] != "codex-app":
            continue
        thread = binding["session_id"]
        if binding["goal_id"] != goal_id:
            foreign.add(thread)
        elif target and binding["agent_id"] != target:
            peers.add(thread)
        else:
            bound.add(thread)
    # Different Goals can bind the same thread. A conflicting agent in this
    # Goal still excludes it, even if the requested agent also appears.
    observation = observer(bound_thread_ids=bound, excluded_thread_ids=peers | (foreign - bound))
    if isinstance(observation, Mapping) and observation.get("status") == "interrupted":
        return dict(observation)
    return None


def resolve_live_decision_preflight(
    status_payload: dict[str, object],
    *,
    goal_id: str,
    agent_id: str | None,
    codex_app_current_rrule: str | None,
    registry_path: Path,
    runtime_root: Path,
    scheduler_execution_context: (
        Mapping[str, object] | SchedulerExecutionContextResolution | None
    ),
    host_observation_resolver: HostObservationResolver | None,
    host_turn_interrupt_observer: HostTurnInterruptObserver | None,
    bounded_research_frontier_projector: BoundedResearchFrontierProjector | None,
) -> tuple[
    SchedulerExecutionContextResolution,
    dict[str, object] | None,
    bool,
    str,
    str,
    dict[str, object],
    Mapping[str, object] | None,
    dict[str, object] | None,
]:
    """Resolve host context, observed schedule state, frontier, and remote config."""

    resolved_context = resolve_scheduler_execution_context(scheduler_execution_context)
    from ..coordination.remote_authority_gateway import remote_authority_config

    host_ctx = resolved_context.context
    app_automation_applicable = (
        resolved_context.ok
        and host_ctx is not None
        and host_ctx.app_automation_applicable
    )
    codex_app_host = bool(
        app_automation_applicable
        and host_ctx is not None
        and host_ctx.host_surface.value == "codex_app"
    )
    goals: list[dict[str, object]] = []
    if codex_app_host:
        from ...registry import find_registry_goal, registry_goals
        from ..hook_runtime.request_scope import load_scoped_registry
        from ..projects.registry_codec import load_registry

        registry = load_scoped_registry(registry_path, loader=load_registry)
        registered_goal = find_registry_goal(registry, goal_id)
        goals = registry_goals(registry)
    else:
        registered_goal = load_goal_from_registry(registry_path, goal_id)
    observed_rrule, observed_automation_id = resolve_host_rrule_and_automation(
        codex_app_host=codex_app_host,
        codex_app_current_rrule=codex_app_current_rrule,
        host_observation_resolver=host_observation_resolver,
        goal_id=goal_id,
        agent_id=agent_id,
    )
    decision_status_payload: dict[str, object] = {
        **status_payload,
        "runtime_root": str(runtime_root),
    }
    if bounded_research_frontier_projector is not None:
        frontier = bounded_research_frontier_projector(
            runtime_root=runtime_root,
            goal_id=goal_id,
            agent_id=agent_id,
            status_payload=status_payload,
        )
        if isinstance(frontier, Mapping):
            decision_status_payload = {
                **decision_status_payload,
                "bounded_research_frontier": dict(frontier),
            }
    remote_config = remote_authority_config(registered_goal)
    host_interrupt = observe_codex_app_host_turn_interrupt(
        codex_app_host=codex_app_host, goals=goals, goal_id=goal_id,
        agent_id=agent_id, observer=host_turn_interrupt_observer,
    )
    return (
        resolved_context,
        registered_goal,
        codex_app_host,
        observed_rrule,
        observed_automation_id,
        decision_status_payload,
        remote_config,
        host_interrupt,
    )


def apply_live_decision_post_hooks_recovery(
    payload: dict[str, object],
    *,
    settlement_readback: QuotaSettlementReadback | None,
    receipt_bound_monitor_phase: ReceiptBoundMonitorPhase | None,
    receipt_bound_replay_phase: ReceiptBoundReplayPhase | None,
    receipt_bound_todo_id: str | None,
    registry_path: Path,
    runtime_root: Path,
    goal_id: str,
    agent_id: str | None,
    turn_instance_id: str | None,
    inspect_bound_todo_as_prior: bool,
    available_capabilities: list[str] | None,
    include_scheduler_detail: bool,
    resolved_context: SchedulerExecutionContextResolution,
    app_scheduler_state: dict[str, object] | None,
    observed_rrule: str,
    observed_automation_id: str,
    goal_ref: Mapping[str, object] | None,
    registered_goal: dict[str, object] | None,
    hook_dispatch: Mapping[str, object],
    apply_recovery_fn: ApplyUnsettledRecoveryFn,
    attach_settlement_fn: AttachSettlementProgressFn,
    apply_wait_recovery_fn: ApplyWaitRecoveryFn,
    build_scheduler_hint_fn: BuildSchedulerHintFn,
) -> None:
    """Apply unsettled host recovery, receipt-bound wait recovery, and hook failure projection."""

    def bound_wait_todo() -> str | None:
        return _receipt_bound_recovery_todo(
            payload,
            receipt_bound_todo_id,
            agent_id=agent_id,
            turn_instance_id=turn_instance_id,
            replay_phase=receipt_bound_replay_phase,
        )

    def recover_prior(exclude_turn_instance_id: str | None) -> bool:
        return apply_recovery_fn(
            payload,
            inspect_current_execution_loss=_prepared_execution_needs_readback(
                payload, settlement_readback, receipt_bound_todo_id
            ),
            registry_path=registry_path,
            runtime_root=runtime_root,
            goal_id=goal_id,
            agent_id=agent_id,
            current_turn_instance_id=exclude_turn_instance_id,
            available_capabilities=available_capabilities,
            project_scheduler_hint=partial(
                build_scheduler_hint_fn,
                include_detail=include_scheduler_detail,
                scheduler_execution_context=resolved_context,
                available_capabilities=available_capabilities,
                codex_app_scheduler_state=app_scheduler_state,
                codex_app_current_rrule=observed_rrule,
                codex_app_automation_id=observed_automation_id or None,
            ),
            scheduler_execution_context=resolved_context,
            goal_ref=goal_ref,
            owner_action_id=owner_resume_action_id(registered_goal),
        )

    # A fresh Host plan may read a bound receipt without owning its admission.
    # Preserve the original prior-closeout scan unless the same receipt needs
    # the narrower wait check. That check still follows any earlier recovery.
    wait_before_bound_closeout = inspect_bound_todo_as_prior and bound_wait_todo() is not None
    check_prior = (
        receipt_bound_replay_phase is not ReceiptBoundReplayPhase.SETTLED
        and not _original_replan_settlement_required(payload, settlement_readback)
    )
    exclude_turn = None if inspect_bound_todo_as_prior and not wait_before_bound_closeout else turn_instance_id
    prior_recovered = check_prior and recover_prior(exclude_turn)
    wait_recovered = False
    if (recovery_todo_id := bound_wait_todo()) and agent_id and turn_instance_id:
        if settlement_readback is not None:
            attach_settlement_fn(
                payload,
                settlement_readback,
                registry_path=registry_path,
                runtime_root=runtime_root,
                goal_ref=goal_ref,
            )
        wait_recovered = apply_wait_recovery_fn(
            payload,
            registry_path=registry_path,
            runtime_root=runtime_root,
            goal_id=goal_id,
            agent_id=agent_id,
            todo_id=recovery_todo_id,
            turn_instance_id=turn_instance_id,
            available_capabilities=available_capabilities,
            scheduler_execution_context=resolved_context,
            monitor_phase=(
                receipt_bound_monitor_phase.value
                if receipt_bound_monitor_phase
                else None
            ),
            readback=settlement_readback,
            replay_phase=receipt_bound_replay_phase,
        )
    if wait_before_bound_closeout and check_prior and not (prior_recovered or wait_recovered):
        recover_prior(None)
    if hook_dispatch["failures"]:
        payload["capability_hook_dispatch"] = {
            key: value for key, value in hook_dispatch.items() if key != "projections"
        }


def run_remote_authority_wait_preflight(
    status_payload: dict[str, object],
    *,
    configured_goal: dict[str, object],
    goal_id: str,
    agent_id: str | None,
    registry_path: Path,
    runtime_root: Path,
    goal_ref: Mapping[str, object] | None,
    scheduler_context: SchedulerExecutionContextResolution,
    available_capabilities: list[str] | None,
    turn_instance_id: str | None,
    include_scheduler_detail: bool,
    codex_app_rrule: str,
    codex_app_automation_id: str | None,
    receipt_bound_todo_id: str | None,
    receipt_bound_replan_obligation_id: str | None,
    read_settlement_fn: ReadHeartbeatSettlementFn,
    attach_settlement_fn: AttachSettlementProgressFn,
    apply_wait_recovery_fn: ApplyWaitRecoveryFn,
    apply_recovery_fn: ApplyUnsettledRecoveryFn,
    build_scheduler_hint_fn: BuildSchedulerHintFn,
    load_scheduler_state_fn: LoadAppSchedulerStateFn,
    host_turn_interrupt: Mapping[str, object] | None = None,
) -> tuple[dict[str, object] | None, dict[str, object], bool, bool]:
    """Run hard-pause check and recovery preflight for remote-authority wait decisions."""

    from ...quota import _build_quota_plan_for_goal
    from .decision_summary import quota_plan_items
    from .should_run import build_quota_paused_should_run_payload
    from .states import AutomaticTurnPauseCause, quota_item_is_paused

    plan, health_ok = _build_quota_plan_for_goal(status_payload, goal_id=goal_id)
    item = next(
        (row for row in quota_plan_items(plan) if row.get("goal_id") == goal_id),
        None,
    )
    host_interrupted = (
        item is not None
        and not quota_item_is_paused(item)
        and isinstance(host_turn_interrupt, Mapping)
        and host_turn_interrupt.get("status") == "interrupted"
    )
    if item is not None and (quota_item_is_paused(item) or host_interrupted):
        paused_item = (
            {
                **item,
                "quota": {
                    **(
                        cast(dict[str, object], item.get("quota"))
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
        paused = cast(
            dict[str, object],
            build_quota_paused_should_run_payload(
                status_payload,
                safe_goal_id=goal_id,
                requested_agent_id=agent_id,
                item=paused_item,
                plan=plan,
                goal_health_ok=health_ok,
                include_scheduler_detail=include_scheduler_detail,
                codex_app_current_rrule=codex_app_rrule,
                codex_app_automation_id=codex_app_automation_id,
                resolved_scheduler_context=scheduler_context,
                runtime_root=runtime_root,
                goal_ref=goal_ref,
                host_turn_interrupt=host_turn_interrupt if host_interrupted else None,
            ),
        )
        return paused, paused, False, False

    scope_matches = (
        goal_ref is None
        or goal_ref.get("goal_instance_id") == configured_goal.get("goal_instance_id")
    ) and agent_id in registered_agent_ids_for_goal(configured_goal)
    readback = (
        read_settlement_fn(
            runtime_root,
            goal_id=goal_id,
            agent_id=agent_id,
            todo_id=receipt_bound_todo_id,
            turn_instance_id=turn_instance_id,
            registry_path=registry_path,
            goal_ref=goal_ref,
            replan_obligation_id=(
                None if receipt_bound_todo_id else receipt_bound_replan_obligation_id
            ),
        )
        if scope_matches and turn_instance_id
        else None
    )
    settled = (
        readback is not None and readback.replay_phase is ReceiptBoundReplayPhase.SETTLED
    )
    payload: dict[str, object] = {
        "ok": True,
        "mode": "should-run",
        "goal_id": goal_id,
        "agent_id": agent_id,
        "should_run": False,
        "normal_delivery_allowed": False,
        "requires_user_action": False,
    }
    if goal_ref is not None:
        payload["goal_ref"] = dict(goal_ref)

    def project_recovery_scheduler_hint(
        decision: dict[str, object],
        *,
        arbitration: SchedulerArbitration,
    ) -> dict[str, object]:
        from .should_run_packet import _attach_automation_cadence_readback

        decision["agent_identity"] = build_quota_agent_identity(
            configured_goal, agent_id=agent_id
        )
        # The outstanding receipt still belongs to the local host after a
        # remote switch. Use its cadence floor just as on ordinary admission.
        _attach_automation_cadence_readback(
            decision, goal_id=goal_id, agent_id=agent_id, automation_id=codex_app_automation_id,
            runtime_root=runtime_root, resolved_scheduler_context=scheduler_context,
        )
        host = scheduler_context.context
        state = None
        if scheduler_context.ok and host is not None and host.app_automation_applicable:
            state = load_scheduler_state_fn(
                runtime_root,
                goal_id=goal_id,
                agent_id=agent_id,
                surface=host.host_surface.value,
            )
        return build_scheduler_hint_fn(
            decision,
            arbitration=arbitration,
            include_detail=include_scheduler_detail,
            available_capabilities=available_capabilities,
            scheduler_execution_context=scheduler_context,
            codex_app_scheduler_state=state,
            codex_app_current_rrule=codex_app_rrule,
            codex_app_automation_id=codex_app_automation_id,
        )

    if scope_matches and not settled:
        if (
            receipt_bound_todo_id
            and agent_id
            and turn_instance_id
            and readback is not None
            and readback.replay_phase is ReceiptBoundReplayPhase.SETTLEMENT_PENDING
        ):
            attach_settlement_fn(
                payload,
                readback,
                registry_path=registry_path,
                runtime_root=runtime_root,
                goal_ref=goal_ref,
            )
            if apply_wait_recovery_fn(
                payload,
                registry_path=registry_path,
                runtime_root=runtime_root,
                goal_id=goal_id,
                agent_id=agent_id,
                todo_id=receipt_bound_todo_id,
                turn_instance_id=turn_instance_id,
                available_capabilities=available_capabilities,
                scheduler_execution_context=scheduler_context,
                monitor_phase=(
                    readback.monitor_phase.value if readback.monitor_phase else None
                ),
                readback=readback,
                replay_phase=readback.replay_phase,
            ):
                return payload, payload, scope_matches, settled
        if apply_recovery_fn(
            payload,
            registry_path=registry_path,
            runtime_root=runtime_root,
            goal_id=goal_id,
            agent_id=agent_id,
            current_turn_instance_id=turn_instance_id,
            available_capabilities=available_capabilities,
            scheduler_execution_context=scheduler_context,
            project_scheduler_hint=project_recovery_scheduler_hint,
            goal_ref=goal_ref,
            owner_action_id=owner_resume_action_id(configured_goal),
        ):
            return payload, payload, scope_matches, settled
    return None, payload, scope_matches, settled
