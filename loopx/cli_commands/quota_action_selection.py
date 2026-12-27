from __future__ import annotations

import argparse
from collections.abc import Mapping
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .quota_context import QuotaCommandContext

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "EffectiveAction": ("loopx.control_plane.quota.effective_action", "EffectiveAction"),
    "AutomaticTurnPauseCause": ("loopx.control_plane.quota.states", "AutomaticTurnPauseCause"),
    "HeartbeatReceiptIdentityConflictError": (
        "loopx.control_plane.quota.error_codes",
        "HeartbeatReceiptIdentityConflictError",
    ),
    "QuotaActionSelectionConflictError": (
        "loopx.control_plane.quota.error_codes",
        "QuotaActionSelectionConflictError",
    ),
    "QuotaActionSelectionConflictKind": (
        "loopx.control_plane.quota.error_codes",
        "QuotaActionSelectionConflictKind",
    ),
    "QuotaCommandValidationError": ("loopx.control_plane.quota.error_codes", "QuotaCommandValidationError"),
    "find_heartbeat_receipt": ("loopx.control_plane.quota.heartbeat_receipt", "find_heartbeat_receipt"),
    "heartbeat_receipt_pending_action_todo_id": (
        "loopx.control_plane.quota.heartbeat_receipt",
        "heartbeat_receipt_pending_action_todo_id",
    ),
    "heartbeat_receipt_semantic_replan_obligation_id": (
        "loopx.control_plane.quota.heartbeat_receipt",
        "heartbeat_receipt_semantic_replan_obligation_id",
    ),
    "heartbeat_receipt_settlement_replan_obligation_id": (
        "loopx.control_plane.quota.heartbeat_receipt",
        "heartbeat_receipt_settlement_replan_obligation_id",
    ),
    "heartbeat_receipt_settlement_todo_id": (
        "loopx.control_plane.quota.heartbeat_receipt",
        "heartbeat_receipt_settlement_todo_id",
    ),
    "retain_pending_heartbeat_action_selection": (
        "loopx.control_plane.quota.heartbeat_receipt",
        "retain_pending_heartbeat_action_selection",
    ),
    "GUIDED_START_TURN_RUNTIME_PROFILES": (
        "loopx.control_plane.scheduler.execution_context",
        "GUIDED_START_TURN_RUNTIME_PROFILES",
    ),
    "render_scheduler_execution_args": (
        "loopx.control_plane.scheduler.execution_context",
        "render_scheduler_execution_args",
    ),
    "resolve_scheduler_execution_context": (
        "loopx.control_plane.scheduler.execution_context",
        "resolve_scheduler_execution_context",
    ),
    "normalize_todo_id": ("loopx.control_plane.todos.contract", "normalize_todo_id"),
    "bind_action_selection_recovery_command": (
        "loopx.control_plane.work_items.action_selection_contract",
        "bind_action_selection_recovery_command",
    ),
    "build_action_selection_recovery_fields": (
        "loopx.control_plane.work_items.action_selection_contract",
        "build_action_selection_recovery_fields",
    ),
    "decision_selection_admission": (
        "loopx.control_plane.work_items.action_selection_contract",
        "decision_selection_admission",
    ),
    "QuotaCommandContext": ("loopx.cli_commands.quota_context", "QuotaCommandContext"),
}


def _resolve(name: str) -> Any:
    if name in globals():
        return globals()[name]
    target = _LAZY_IMPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    return getattr(import_module(module_name), attr_name)


def __getattr__(name: str) -> Any:
    return _resolve(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_IMPORTS))


@dataclass(frozen=True, slots=True)
class RequestedQuotaActionSelection:
    requested_todo_id: str | None
    receipt: dict[str, object] | None
    receipt_bound_todo_id: str | None
    receipt_bound_replan_obligation_id: str | None
    receipt_pending_action_todo_id: str | None
    receipt_identity_upgraded: bool

    @property
    def requested_todo_id_for_decision(self) -> str | None:
        if self.receipt_bound_todo_id is not None:
            return None
        return self.requested_todo_id

    @property
    def retained_todo_id_for_decision(self) -> str | None:
        if (
            self.requested_todo_id is not None
            or self.receipt_bound_todo_id is not None
            or self.receipt_bound_replan_obligation_id is not None
        ):
            return None
        return self.receipt_pending_action_todo_id


@dataclass(frozen=True, slots=True)
class ActionSelectionPreflightResult:
    rejected: bool
    receipt: dict[str, object] | None
    receipt_status: str
    receipt_appended: bool


def _requested_quota_action_todo_id(
    args: argparse.Namespace,
) -> str | None:
    if not (
        # Hosts may supply their own Turn identity without guided-start support.
        # Forward their explicit selection to the same typed admission owner.
        bool(getattr(args, "turn_instance_id", None))
        or bool(args.codex_app)
        or bool(getattr(args, "trae_app", False))
        or bool(getattr(args, "antigravity_app", False))
        or args.runtime_profile
        in {profile.value for profile in _resolve("GUIDED_START_TURN_RUNTIME_PROFILES")}
    ):
        return None
    return _resolve("normalize_todo_id")(args.todo_id)


def load_requested_quota_action_selection(
    args: argparse.Namespace,
    *,
    runtime_root: Path,
    turn_instance_id: str | None,
    goal_ref: Mapping[str, object] | None = None,
    retained_todo_id: str | None = None,
) -> RequestedQuotaActionSelection:
    return read_quota_action_selection(
        runtime_root=runtime_root,
        goal_id=args.goal_id,
        agent_id=args.agent_id,
        turn_instance_id=turn_instance_id,
        goal_ref=goal_ref,
        requested_todo_id=_requested_quota_action_todo_id(args),
        retained_todo_id=retained_todo_id,
    )


def read_quota_action_selection(
    *,
    runtime_root: Path,
    goal_id: str,
    agent_id: str | None,
    turn_instance_id: str | None,
    goal_ref: Mapping[str, object] | None = None,
    requested_todo_id: str | None = None,
    retained_todo_id: str | None = None,
) -> RequestedQuotaActionSelection:
    """Read the original selection without changing admission or its receipt."""

    if not turn_instance_id:
        return RequestedQuotaActionSelection(
            requested_todo_id=requested_todo_id,
            receipt=None,
            receipt_bound_todo_id=None,
            receipt_bound_replan_obligation_id=None,
            receipt_pending_action_todo_id=None,
            receipt_identity_upgraded=False,
        )
    existing = _resolve("find_heartbeat_receipt")(
        runtime_root,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_instance_id=turn_instance_id,
        goal_ref=goal_ref,
    )
    if retained_todo_id is not None and existing:
        # A first-call inline retry has not published a receipt. A concurrent
        # caller acquiring this Turn must not be overwritten by its local choice.
        raise _resolve("HeartbeatReceiptIdentityConflictError")(
            "heartbeat receipt appeared during first-call selection reentry; "
            "read the existing Turn receipt before retrying the original choice"
        )
    if not existing:
        return RequestedQuotaActionSelection(
            requested_todo_id=requested_todo_id,
            receipt=None,
            receipt_bound_todo_id=None,
            receipt_bound_replan_obligation_id=None,
            receipt_pending_action_todo_id=retained_todo_id,
            receipt_identity_upgraded=False,
        )
    details_value = existing.get("details")
    details: Mapping[str, object] = (
        details_value if isinstance(details_value, Mapping) else {}
    )
    # Recovery discovery can name a replan without admitting its settlement.
    # Only a bound Todo carries that generation beside its settlement identity.
    receipt_todo_id = _resolve("heartbeat_receipt_settlement_todo_id")(existing)
    return RequestedQuotaActionSelection(
        requested_todo_id=requested_todo_id,
        receipt=existing,
        receipt_bound_todo_id=receipt_todo_id,
        receipt_bound_replan_obligation_id=(
            (_resolve("heartbeat_receipt_semantic_replan_obligation_id")(existing)
             if receipt_todo_id else None)
            or _resolve("heartbeat_receipt_settlement_replan_obligation_id")(existing)
        ),
        receipt_pending_action_todo_id=(
            _resolve("heartbeat_receipt_pending_action_todo_id")(existing)
        ),
        receipt_identity_upgraded=(
            str(details.get("settlement_receipt_revision") or "") == "identity_upgrade"
        ),
    )


def require_matching_receipt_todo(
    requested_todo_id: str | None, receipt_bound_todo_id: str,
    *,
    conflict_message: str = (
        "heartbeat receipt settlement identity conflicts with the "
        "current selected Todo: explicitly requested Todo differs"
    ),
) -> None:
    if requested_todo_id and requested_todo_id != receipt_bound_todo_id:
        raise _resolve("HeartbeatReceiptIdentityConflictError")(conflict_message)


def _requested_quota_action_selection_preflight(
    payload: dict[str, object],
    *,
    requested_todo_id: str | None,
    receipt_bound_todo_id: str | None,
    receipt_bound_replan_obligation_id: str | None,
    receipt_pending_action_todo_id: str | None = None,
    receipt_identity_upgraded: bool = False,
) -> dict[str, object] | None:
    if not requested_todo_id:
        return None
    if receipt_bound_todo_id:
        require_matching_receipt_todo(requested_todo_id, receipt_bound_todo_id)
        return None
    effective_action = _resolve("EffectiveAction")
    pause_cause = _resolve("AutomaticTurnPauseCause")
    conflict_err = _resolve("QuotaActionSelectionConflictError")
    conflict_kind = _resolve("QuotaActionSelectionConflictKind")
    if payload.get("effective_action") == effective_action.UNSETTLED_HOST_TURN_RECOVERY.value:
        # Recovery preempts the choice. Keep the exact recovery actions in the
        # response; the rollout owner leaves this Turn unbound until reentry.
        return None
    if (
        payload.get("effective_action") == effective_action.QUOTA_SKIP.value
        and payload.get("pause_cause") == pause_cause.HOST_TURN_INTERRUPTED.value
        and payload.get("should_run") is False
    ):
        # A Codex App Stop interrupt preempts any carried-over --todo-id choice
        # on the subsequent scheduled wake so the pause directive is delivered
        # cleanly without fabricating a selection conflict or binding this Turn.
        return None
    selected_todo_id, admitted, agent_must_attempt, agent_delivery_allowed = _resolve("decision_selection_admission")(
        payload, requested_todo_id=requested_todo_id,
    )
    if receipt_bound_replan_obligation_id:
        if not receipt_identity_upgraded and not receipt_pending_action_todo_id:
            # A Turn that started directly in autonomous replan has no Todo
            # selection authority to replace.  A later same-Turn --todo-id is
            # therefore a harmless settled replay, not successor delivery.
            return None
        if requested_todo_id == receipt_pending_action_todo_id:
            return None
        raise conflict_err(
            conflict_kind.CONFLICT,
            requested_todo_id=requested_todo_id,
            selected_todo_id=receipt_pending_action_todo_id,
            qualification_state=(
                "retained_selection" if receipt_pending_action_todo_id else None
            ),
            receipt_replan_obligation_id=receipt_bound_replan_obligation_id,
        )
    if admitted:
        return None

    qualification_value = payload.get("action_selection_qualification")
    qualification: Mapping[str, object] = (
        qualification_value if isinstance(qualification_value, Mapping) else {}
    )
    if not isinstance(qualification_value, Mapping):
        raise conflict_err(
            conflict_kind.UNQUALIFIED,
            requested_todo_id=requested_todo_id,
            selected_todo_id=selected_todo_id,
        )
    qualification_state = str(qualification.get("state") or "")
    if qualification_state not in {"deferred", "rejected"}:
        if selected_todo_id == requested_todo_id:
            # The projection selects exactly what was requested, so there is no
            # selection to reconcile: the Turn simply was not admitted to settle
            # it.  Naming a conflict here would put the same id on both sides of
            # the sentence and hide the refusal that actually happened, so name
            # the admission facts instead, and the unsettled prior Turn when the
            # same payload already carries that typed recovery.
            recovery_value = payload.get("unsettled_host_turn_recovery")
            recovery: Mapping[str, object] = (
                recovery_value if isinstance(recovery_value, Mapping) else {}
            )
            prior_turn_id = str(recovery.get("prior_turn_instance_id") or "") or None
            repair = str(recovery.get("repair") or "") or None
            interaction = payload.get("interaction_contract")
            cli_channel = interaction.get("cli_channel") if isinstance(interaction, Mapping) else None
            preparation = cli_channel.get("execution_preparation") if isinstance(cli_channel, Mapping) else None
            blocked_preparation = None
            if (
                isinstance(preparation, Mapping)
                and preparation.get("todo_id") == requested_todo_id
                and preparation.get("state") == "blocked_by_conflict"
                and preparation.get("delivery_allowed") is False
            ):
                reason_code, reason = preparation.get("reason_code"), preparation.get("reason")
                if isinstance(reason_code, str) and isinstance(reason, str):
                    blocked_preparation = {
                        "state": "blocked_by_conflict", "reason_code": reason_code, "reason": reason,
                    }
            raise conflict_err(
                conflict_kind.NOT_ADMITTED,
                requested_todo_id=requested_todo_id,
                selected_todo_id=selected_todo_id,
                qualification_state=qualification_state,
                unsettled_prior_turn_instance_id=prior_turn_id,
                unsettled_repair=repair,
                admission_must_attempt=agent_must_attempt,
                admission_delivery_allowed=agent_delivery_allowed,
                execution_preparation=blocked_preparation,
            )
        raise conflict_err(
            conflict_kind.CONFLICT,
            requested_todo_id=requested_todo_id,
            selected_todo_id=selected_todo_id,
            qualification_state=qualification_state,
        )
    return _resolve("build_action_selection_recovery_fields")(payload)


def reconcile_requested_quota_action_selection(
    payload: dict[str, object],
    args: argparse.Namespace,
    *,
    registry_path: Path,
    context: QuotaCommandContext,
    selection: RequestedQuotaActionSelection,
    goal_ref: Mapping[str, object] | None = None,
) -> ActionSelectionPreflightResult:
    recovery = _requested_quota_action_selection_preflight(
        payload,
        requested_todo_id=selection.requested_todo_id,
        receipt_bound_todo_id=selection.receipt_bound_todo_id,
        receipt_bound_replan_obligation_id=(
            selection.receipt_bound_replan_obligation_id
        ),
        receipt_pending_action_todo_id=selection.receipt_pending_action_todo_id,
        receipt_identity_upgraded=selection.receipt_identity_upgraded,
    )
    if recovery is None:
        return ActionSelectionPreflightResult(
            rejected=False,
            receipt=selection.receipt,
            receipt_status="replayed",
            receipt_appended=False,
        )

    # A recovery command must be able to reproduce the caller's scheduler flags.
    scheduler = context.scheduler_context
    if scheduler is not None:
        scheduler = _resolve("resolve_scheduler_execution_context")(scheduler)
        if not scheduler.ok:
            raise _resolve("QuotaCommandValidationError")(
                "invalid scheduler_execution_context: " + "; ".join(scheduler.errors)
            )
    payload.update(recovery)
    _resolve("bind_action_selection_recovery_command")(
        payload,
        registry_path=str(registry_path),
        runtime_root=str(context.runtime_root),
        goal_id=args.goal_id,
        agent_id=args.agent_id,
        turn_instance_id=context.heartbeat_turn_id,
        available_capabilities=args.available_capabilities,
        scheduler_args=_resolve("render_scheduler_execution_args")(scheduler_execution_context=scheduler),
        goal_ref=goal_ref,
        caller_guidance=getattr(args, "caller_guidance", None),
    )
    receipt, receipt_status, receipt_appended = _retain_deferred_action_selection(
        payload,
        args,
        runtime_root=context.runtime_root,
        turn_instance_id=context.heartbeat_turn_id,
        selection=selection,
        goal_ref=goal_ref,
    )
    return ActionSelectionPreflightResult(
        rejected=True,
        receipt=receipt,
        receipt_status=receipt_status,
        receipt_appended=receipt_appended,
    )


def inline_action_selection_reentry_args(
    payload: Mapping[str, object],
    args: argparse.Namespace,
    *,
    selection: RequestedQuotaActionSelection,
    preflight: ActionSelectionPreflightResult,
    turn_instance_id: str | None,
) -> argparse.Namespace | None:
    """Adapt one typed reentry, retaining the choice until the final receipt.

    Before the first receipt there is no effect to recover: the caller can
    carry its choice directly into one fresh guard. Existing receipts still
    require durable retention before reentry.
    """
    qualification = payload.get("action_selection_qualification")
    if (
        not isinstance(qualification, Mapping)
        or qualification.get("inline_reentry_allowed") is not True
        or selection.requested_todo_id is None
        or turn_instance_id is None
    ):
        return None
    if preflight.receipt is None:
        if selection.receipt is not None:
            return None
    elif _resolve("heartbeat_receipt_pending_action_todo_id")(preflight.receipt) != selection.requested_todo_id:
        return None
    # Re-enter the real guard; changed quota, gates, leases and capabilities
    # must be read again. No explicit selection on this hop means no recursion.
    reentry = argparse.Namespace(**vars(args))
    reentry.todo_id = None
    reentry.begin_turn = False
    reentry.turn_instance_id = turn_instance_id
    return reentry


def commit_requested_action_selection(
    payload: Mapping[str, object],
    *,
    requested_todo_id: str | None,
) -> None:
    """Project the exact requested selection only after receipt reconciliation."""

    selected_todo = payload.get("selected_todo")
    if (
        requested_todo_id
        and isinstance(selected_todo, dict)
        and _resolve("normalize_todo_id")(selected_todo.get("todo_id")) == requested_todo_id
    ):
        selected_todo["selection_binding"] = "heartbeat_receipt"


def _retain_deferred_action_selection(
    payload: Mapping[str, object],
    args: argparse.Namespace,
    *,
    runtime_root: Path,
    turn_instance_id: str | None,
    selection: RequestedQuotaActionSelection,
    goal_ref: Mapping[str, object] | None,
) -> tuple[dict[str, object] | None, str, bool]:
    """Append a deferred explicit choice without granting settlement authority."""

    qualification = payload.get("action_selection_qualification")
    if (
        not turn_instance_id
        or selection.receipt is None
        or selection.requested_todo_id is None
        or not isinstance(qualification, Mapping)
        or qualification.get("state") != "deferred"
    ):
        return selection.receipt, "replayed", False
    retained, appended = _resolve("retain_pending_heartbeat_action_selection")(
        runtime_root,
        goal_id=args.goal_id,
        agent_id=args.agent_id,
        turn_instance_id=turn_instance_id,
        todo_id=selection.requested_todo_id,
        reason=str(qualification.get("reason") or "current_delivery_gate"),
        goal_ref=goal_ref,
    )
    return retained, "selection_retained" if appended else "replayed", appended
