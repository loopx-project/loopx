from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping
from functools import partial
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..control_plane.scheduler.execution_context import (
        SchedulerExecutionContextResolution,
    )

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "EffectiveAction": ("..control_plane.quota.effective_action", "EffectiveAction"),
    "project_live_explore_composition_frontier": (
        "..capabilities.explore.composition_frontier",
        "project_live_explore_composition_frontier",
    ),
    "external_progress_review_context": (
        "..capabilities.progress_review.context",
        "external_progress_review_context",
    ),
    "repository_delivery_interaction_hook": (
        "..capabilities.repository_change_window",
        "repository_delivery_interaction_hook",
    ),
    "find_heartbeat_receipt": (
        "..control_plane.quota.heartbeat_receipt",
        "find_heartbeat_receipt",
    ),
    "heartbeat_receipt_settlement_replan_obligation_id": (
        "..control_plane.quota.heartbeat_receipt",
        "heartbeat_receipt_settlement_replan_obligation_id",
    ),
    "heartbeat_receipt_settlement_todo_id": (
        "..control_plane.quota.heartbeat_receipt",
        "heartbeat_receipt_settlement_todo_id",
    ),
    "build_live_quota_should_run_decision": (
        "..control_plane.quota.live_decision",
        "build_live_quota_should_run_decision",
    ),
    "read_live_quota_snapshot": (
        "..control_plane.quota.live_decision",
        "read_live_quota_snapshot",
    ),
    "record_quota_scheduler_failure_for_decision": (
        "..control_plane.quota.scheduler_ack",
        "record_quota_scheduler_failure_for_decision",
    ),
    "HostSurface": ("..control_plane.scheduler.execution_context", "HostSurface"),
    "SchedulerExecutionContextResolution": (
        "..control_plane.scheduler.execution_context",
        "SchedulerExecutionContextResolution",
    ),
    "resolve_scheduler_execution_context": (
        "..control_plane.scheduler.execution_context",
        "resolve_scheduler_execution_context",
    ),
    "record_quota_scheduler_ack": ("..quota", "record_quota_scheduler_ack"),
    "resolve_codex_app_automation_rrule": (
        "..upgrade",
        "resolve_codex_app_automation_rrule",
    ),
}


def _resolve(name: str) -> Any:
    if name in globals():
        return globals()[name]
    module_name, attr_name = _LAZY_IMPORTS[name]
    return getattr(import_module(module_name, __package__), attr_name)


def __getattr__(name: str) -> Any:
    if name in _LAZY_IMPORTS:
        return _resolve(name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _build_scheduler_followup_decision(
    status_payload: dict[str, object],
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root: Path,
    heartbeat_receipt: Mapping[str, object] | None,
    turn_instance_id: str | None,
    codex_app_current_rrule: str | None,
    scheduler_context: Mapping[str, object]
    | SchedulerExecutionContextResolution
    | None,
    operator_inbox_urgency_projector: Callable[..., dict[str, object]],
    goal_ref: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Rebuild a scheduler follow-up from the originating receipt-bound Turn."""

    receipt_todo_id = (
        _resolve("heartbeat_receipt_settlement_todo_id")(heartbeat_receipt)
        if heartbeat_receipt
        else None
    )
    receipt_replan_id = (
        _resolve("heartbeat_receipt_settlement_replan_obligation_id")(heartbeat_receipt)
        if heartbeat_receipt
        else None
    )
    return _resolve("build_live_quota_should_run_decision")(
        status_payload,
        goal_id=args.goal_id,
        agent_id=args.agent_id,
        available_capabilities=args.available_capabilities,
        include_scheduler_detail=False,
        codex_app_current_rrule=codex_app_current_rrule,
        registry_path=registry_path,
        runtime_root=runtime_root,
        host_observation_resolver=_resolve("resolve_codex_app_automation_rrule"),
        scheduler_execution_context=scheduler_context,
        operator_inbox_urgency_projector=operator_inbox_urgency_projector,
        bounded_research_frontier_projector=_resolve(
            "project_live_explore_composition_frontier"
        ),
        progress_review_context_reader=_resolve("external_progress_review_context"),
        receipt_bound_todo_id=receipt_todo_id,
        receipt_bound_replan_obligation_id=receipt_replan_id,
        turn_instance_id=turn_instance_id,
        interaction_projection_hooks=(
            _resolve("repository_delivery_interaction_hook")(repo_path=Path.cwd()),
        ),
        goal_ref=goal_ref,
        # The compatibility ACK/failure route writes scheduler cadence, not
        # settlement facts: one damaged audit row must not turn a valid return
        # into a failure before the tolerant native fence runs. Exact
        # settlement branches keep the strict readback.
        tolerate_malformed_settlement_history=True,
    )


def build_scheduler_followup_payload(
    status_payload: dict[str, object],
    args: argparse.Namespace,
    *,
    status_reloader: Callable[[], dict[str, object]] | None = None,
    registry_path: Path,
    runtime_root: Path,
    turn_instance_id: str | None,
    scheduler_context: Mapping[str, object]
    | SchedulerExecutionContextResolution
    | None,
    operator_inbox_urgency_projector: Callable[..., dict[str, object]],
    goal_ref: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Execute one scheduler ACK/failure command against its live decision."""

    heartbeat_receipt = (
        _resolve("find_heartbeat_receipt")(
            runtime_root,
            goal_id=args.goal_id,
            agent_id=args.agent_id,
            turn_instance_id=turn_instance_id,
            goal_ref=goal_ref,
        )
        if turn_instance_id
        else None
    )
    observed_rrule = str(
        getattr(args, "app_automation_current_rrule", None)
        or getattr(args, "codex_app_current_rrule", None)
        or ""
    ).strip()
    HostSurface = _resolve("HostSurface")
    resolved_context = _resolve("resolve_scheduler_execution_context")(scheduler_context)
    codex_app_host = bool(
        resolved_context.ok
        and resolved_context.context is not None
        and resolved_context.context.host_surface is HostSurface.CODEX_APP
    )
    if (
        (
            args.quota_command == "scheduler-fail-current" and not observed_rrule
            or bool(getattr(args, "host_match_observed", False))
        )
        and codex_app_host
    ):
        host_observation = _resolve("resolve_codex_app_automation_rrule")(
            goal_id=args.goal_id,
            agent_id=args.agent_id,
        )
        observed_rrule = (
            str(host_observation.get("rrule") or "")
            if host_observation.get("available") is True else ""
        )

    decide = partial(
        _build_scheduler_followup_decision,
        args=args,
        registry_path=registry_path,
        runtime_root=runtime_root,
        heartbeat_receipt=heartbeat_receipt,
        turn_instance_id=turn_instance_id,
        codex_app_current_rrule=(
            args.applied_rrule
            if bool(getattr(args, "host_match_observed", False)) and not codex_app_host
            else observed_rrule
        ),
        scheduler_context=scheduler_context,
        operator_inbox_urgency_projector=operator_inbox_urgency_projector,
        goal_ref=goal_ref,
    )
    status_payload, before_decision = _resolve("read_live_quota_snapshot")(
        status_payload, decide, status_reloader
    )
    receipt_todo_id = (
        _resolve("heartbeat_receipt_settlement_todo_id")(heartbeat_receipt)
        if heartbeat_receipt
        else None
    )
    receipt_replan_id = (
        _resolve("heartbeat_receipt_settlement_replan_obligation_id")(heartbeat_receipt)
        if heartbeat_receipt
        else None
    )
    if (
        turn_instance_id
        and receipt_todo_id is None
        and receipt_replan_id is not None
        and before_decision.get("effective_action")
        == _resolve("EffectiveAction").HEARTBEAT_SETTLED_SKIP.value
    ):
        return {
            "ok": True,
            "schema_version": "quota_scheduler_followup_settled_replay_v0",
            "mode": args.quota_command,
            "goal_id": args.goal_id,
            "agent_id": args.agent_id,
            "turn_instance_id": turn_instance_id,
            "decision": "skip",
            "should_run": False,
            "status": "heartbeat_settled_skip",
            "state": "settled_replay",
            "reason": (
                "the receipt-bound heartbeat turn is already settled; "
                "a fresh turn owns scheduler cadence reconciliation"
            ),
            "idempotent_replay": True,
            "write_performed": False,
            "appended": False,
            "registry_mutated": False,
            "scheduler_state_mutated": False,
            "quota_spend_performed": False,
            "delivery_outcome": "surface_only",
        }
    if args.quota_command == "scheduler-fail-current":
        return _resolve("record_quota_scheduler_failure_for_decision")(
            before_decision,
            runtime_root=runtime_root,
            goal_id=args.goal_id,
            agent_id=args.agent_id,
            execute=bool(args.execute),
            surface=args.surface,
            state_key=args.state_key,
            failed_rrule=args.failed_rrule,
            observed_host_rrule=observed_rrule,
            failure_kind=args.failure_kind,
            turn_instance_id=turn_instance_id,
            goal_ref=goal_ref,
            registry_path=registry_path,
        )
    return _resolve("record_quota_scheduler_ack")(
        status_payload,
        goal_id=args.goal_id,
        execute=bool(args.execute),
        agent_id=args.agent_id,
        available_capabilities=args.available_capabilities,
        surface=args.surface,
        state_key=args.state_key,
        applied_rrule=args.applied_rrule,
        reset_token=args.reset_token,
        identity_signature=args.identity_signature,
        reason_summary=args.reason_summary,
        use_current_hint=bool(
            args.use_current_hint or args.quota_command == "scheduler-ack-current"
        ),
        host_match_observed=bool(getattr(args, "host_match_observed", False)),
        scheduler_execution_context=scheduler_context,
        operator_inbox_urgency_projector=operator_inbox_urgency_projector,
        before_decision=before_decision,
        turn_instance_id=turn_instance_id,
        goal_ref=goal_ref,
        registry_path=registry_path,
    )
