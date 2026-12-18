"""One shared fresh Turn decision for every Turn subcommand that needs one.

``run-once`` and ``managed-step`` must agree on what "the current governing
decision" means. Both read the same live status, preserve Quota selection
requirements and compose the same complete ``loopx_turn_envelope_v1`` source.

The owner carries the inputs the decision was derived from as well, because a
Turn that later spends quota or re-checks the scheduler must use the same live
status, the same scheduler context and the same activation-bound capability
hooks as the decision it already took. A call site that re-derives one of those
inputs is free to drift from the decision it is settling.

Nothing here executes, writes, or spends: it only projects the control plane's
current decision into the complete source the loop controller consumes.
"""

from __future__ import annotations

import argparse
import shlex
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from ..control_plane.quota.heartbeat_receipt import heartbeat_receipt_view
from ..control_plane.quota.live_decision import build_live_quota_should_run_decision
from ..control_plane.capability_hooks import TurnStartContextProjector
from ..control_plane.quota.effective_action import EffectiveAction
from ..control_plane.quota.error_codes import TURN_RECEIPT_IDENTITY_CONFLICT_MESSAGE
from ..control_plane.quota.turn_envelope import (
    compose_turn_decision,
    work_lane_obligation_id_for_decision,
)
from ..control_plane.quota.settlement import (
    SettlementIdentity, build_turn_scoped_cli_settlement_plan, read_heartbeat_settlement,
)
from ..control_plane.quota.settlement_cli import quota_rollout_details
from ..control_plane.goals.first_party_host_admission import FirstPartyHostRuntimeRejected
from ..control_plane.turn_driver.driver import build_loopx_turn_plan
from ..control_plane.scheduler.execution_context import (
    SchedulerExecutionContextResolution,
    scheduler_execution_context_for_turn,
)
from ..status import AUTONOMOUS_REPLAN_PERIODIC_LOOKBACK, collect_status
from ..control_plane.effect_runtime import effect_runtime_request_scope, effect_runtime_result
from ..control_plane.work_items.action_selection_contract import (
    action_portfolio_requires_explicit_selection, decision_selection_admission,
)
from ..control_plane.work_items.autonomous_replan_obligation import replan_obligation_id_from_packet
from ..control_plane.work_items.replan_settlement import project_replan_settlement_contract
from ..turn_identity import normalize_turn_instance_id
from .lark_inbox import build_lark_operator_inbox_urgency_projector
from .quota_action_selection import read_quota_action_selection, require_matching_receipt_todo
from .quota_context import live_admission_inputs

#: The route source every Turn owner attributes its decision to.
TURN_DECISION_ROUTE_SOURCE = "loopx_turn_plan"


def _attach_original_replan_settlement(
    decision: dict[str, Any], *, registry_path: Path, runtime_root: Path,
    goal_id: str, agent_id: str,
    turn_instance_id: str | None, goal_ref: Mapping[str, object] | None,
    receipt_bound_todo_id: str | None = None,
) -> dict[str, Any]:
    """Give an outer executor the existing quota-owned scoped plan.

    Outer-controller profiles omit in-agent settlement commands because the
    controller executes effects. Their genuine planning binding still belongs
    to the same shared settlement owner, not to a made-up Todo or Host session.
    """
    obligation = replan_obligation_id_from_packet(decision.get("replan_action_packet"))
    if not turn_instance_id or not obligation or decision.get("should_run") is not True:
        return decision
    if decision.get("effective_action") in {
        EffectiveAction.LARK_INBOX_REPLY_DUE.value,
        EffectiveAction.OPERATOR_INBOX_MATERIAL_REVIEW_DUE.value,
    }:
        return decision
    agent = (decision.get("interaction_contract") or {}).get("agent_channel") or {}
    selected = decision.get("selected_todo")
    if selected and (not isinstance(selected, Mapping) or not selected.get("todo_id")):
        raise ValueError("Projected replan Todo is missing its identity")
    contract = project_replan_settlement_contract(
        selected_todo_id=selected.get("todo_id") if isinstance(selected, Mapping) else None,
        semantic_replan_obligation_id=obligation,
        turn_observation={
            "effective_action": decision.get("effective_action"),
            "must_attempt": agent.get("must_attempt"),
            "delivery_allowed": agent.get("delivery_allowed"),
            "receipt_bound_todo_id": receipt_bound_todo_id,
        },
    )
    binding = contract["settlement_binding"]
    if binding["kind"] == "todo":
        return decision
    decision.pop("selected_todo", None)
    cli = (decision.get("interaction_contract") or {}).get("cli_channel")
    if not isinstance(cli, dict) or cli.get("settlement_plan"):
        return decision
    cli["settlement_plan"] = build_turn_scoped_cli_settlement_plan(
        goal_id=goal_id, agent_id=agent_id,
        replan_obligation_id=binding["id"], turn_instance_id=turn_instance_id,
        command_prefix=shlex.join(["loopx", "--registry", str(registry_path),
                                  "--runtime-root", str(runtime_root)]),
        scoped_cli_args="", lifecycle_actor_args="", goal_ref=goal_ref,
    ).as_dict()
    return decision


def _attach_work_lane_settlement(
    decision: dict[str, Any], *, registry_path: Path, runtime_root: Path,
    goal_id: str, agent_id: str,
    turn_instance_id: str | None, fallback_turn_instance_id: str | None,
    goal_ref: Mapping[str, object] | None,
    receipt_bound_todo_id: str | None = None,
    receipt_bound_replan_obligation_id: str | None = None,
    request_subject: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Attach the TS-owned work-lane settlement identity for Todo-less blocking lanes."""
    if (
        receipt_bound_todo_id
        or receipt_bound_replan_obligation_id
        or request_subject is not None
        or decision.get("should_run") is not True
        or decision.get("selected_todo") is not None
    ):
        return decision
    cli = (decision.get("interaction_contract") or {}).get("cli_channel")
    if not isinstance(cli, dict) or cli.get("settlement_plan"):
        return decision
    obligation_id = work_lane_obligation_id_for_decision(decision)
    if not obligation_id:
        return decision
    effective_turn_instance_id = turn_instance_id or fallback_turn_instance_id or f"plan-{obligation_id}"
    cli["settlement_plan"] = build_turn_scoped_cli_settlement_plan(
        goal_id=goal_id,
        agent_id=agent_id,
        work_lane_obligation_id=obligation_id,
        turn_instance_id=effective_turn_instance_id,
        command_prefix=shlex.join(["loopx", "--registry", str(registry_path),
                                  "--runtime-root", str(runtime_root)]),
        scoped_cli_args="",
        lifecycle_actor_args="",
        goal_ref=goal_ref,
    ).as_dict()
    return decision


class TurnChoiceRequired(ValueError):
    """Expose an open choice without binding the suggestion or spending."""

    code = "action_selection_required"

    def __init__(
        self, decision: Mapping[str, Any], turn_instance_id: str | None, *, automatic: bool = False,
    ) -> None:
        self.decision = decision
        self.payload: dict[str, Any] = {"selection_required": True}
        if turn_instance_id:
            self.payload["turn_instance_id"] = turn_instance_id
        portfolio = decision.get("action_portfolio")
        if isinstance(portfolio, Mapping):
            if (portfolio.get("schema_version") != "quota_action_portfolio_v2"
                    or not action_portfolio_requires_explicit_selection(decision)):
                raise ValueError("Turn selection requires a current explicit-choice portfolio")
            # The global portfolio can include attempts this session has
            # retained. Only a fresh automatic offer can narrow it again.
            if not automatic:
                self.payload["action_portfolio"] = dict(portfolio)
        super().__init__(
            "No task was bound. The managed session must recheck available tasks before retrying."
            if automatic else
            "Choose any currently eligible Todo. Retry with --todo-id and keep the same Turn identity."
        )


class TurnTodoSelectionError(ValueError):
    """Transport quota's existing refusal, without a new admission rule."""

    def __init__(self, projection: dict[str, Any]) -> None:
        self.code = projection["error_code"]
        self.payload = {"selection_rejection": projection["selection_rejection"]}
        reason = projection["selection_rejection"].get("reason_code")
        super().__init__(
            "Requested Turn Todo is not currently eligible; no alternate task was selected"
            + (f"; reason={reason}" if reason else "")
        )


class TurnQuotaDecisionError(ValueError):
    """Preserve a pre-contract Quota refusal instead of failing downstream envelope checks."""

    def __init__(self, decision: Mapping[str, Any]) -> None:
        raw_code = decision.get("error_code") or decision.get("status")
        self.code = (
            raw_code.strip()
            if isinstance(raw_code, str) and raw_code.strip()
            else "quota_decision_failed"
        )
        self.payload: dict[str, Any] = {
            key: value.strip()
            for key in ("status", "state", "recommended_action")
            if isinstance(value := decision.get(key), str) and value.strip()
        }
        reason = decision.get("reason") or decision.get("error")
        message = (
            reason.strip()
            if isinstance(reason, str) and reason.strip()
            else f"quota decision failed ({self.code})"
        )
        super().__init__(message)


def collect_turn_status_payload(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
) -> dict[str, Any]:
    """Read the live status the Turn decision is derived from."""

    return collect_status(
        registry_path=registry_path,
        runtime_root_override=runtime_root_arg,
        limit=max(max(0, args.limit), AUTONOMOUS_REPLAN_PERIODIC_LOOKBACK),
        goal_id=args.goal_id,
        available_capabilities=args.available_capabilities,
        agent_lane_id=args.agent_id,
        include_presentation_projections=False,
    )


def _build_turn_decision(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root: Path,
    status_payload: dict[str, Any],
    scheduler_execution_context: Mapping[str, Any] | SchedulerExecutionContextResolution,
    operator_inbox_urgency_projector: Callable[..., dict[str, Any]],
    turn_instance_id: str | None,
    turn_start_hook_dispatch: Mapping[str, Any] | None = None,
    turn_context_projector: TurnStartContextProjector | None = None,
    goal_ref: Mapping[str, object] | None = None,
    request_subject: Mapping[str, Any] | None = None,
    receipt_bound_todo_id: str | None = None,
    receipt_bound_replan_obligation_id: str | None = None,
    retained_action_selection_todo_id: str | None = None,
) -> Callable[..., dict[str, Any]]:
    """Return the ``build_turn_decision`` every Turn owner resolves through.

    ``turn_start_hook_dispatch`` is the caller's business: an executing Turn
    may publish Go/No-Go hooks before deciding, while a read-only managed step
    must not. Passing the projection in keeps that choice with the caller.
    Every other input is the owner's, so the two commands cannot disagree about
    the status, the scheduler context or the capability hooks behind a decision.
    """

    # run-once executes in its explicit project, not the process that requests
    # the plan (for example the App or delegation service). Resolve once and
    # carry only that host fact into the original workspace guard. Commands
    # without a host project retain the established invocation-cwd boundary.
    project = getattr(args, "project", None)
    workspace_path = (
        Path(project).expanduser().resolve()
        if getattr(args, "turn_command", None) == "run-once" and project is not None else None
    )
    # Once a receipt owns this Turn, project the original settlement lane.
    # An unbound fresh request has no receipt clock for recovery decisions.
    bound_turn = turn_instance_id if receipt_bound_todo_id or receipt_bound_replan_obligation_id else None
    fallback_work_lane_turn_id = (
        None
        if turn_instance_id is not None or getattr(args, "turn_command", None) == "plan"
        else f"turn-wl-{uuid4().hex[:16]}"
    )

    def build_turn_decision(
        *, requested_action_todo_id: str | None = None
    ) -> dict[str, Any]:
        decision = build_live_quota_should_run_decision(
            status_payload,
            inline_goal_source=True,
            available_capabilities=args.available_capabilities,
            include_scheduler_detail=False,
            codex_app_current_rrule=None,
            route_source=TURN_DECISION_ROUTE_SOURCE,
            scheduler_execution_context=scheduler_execution_context,
            operator_inbox_urgency_projector=operator_inbox_urgency_projector,
            requested_action_todo_id=requested_action_todo_id,
            requires_separate_replan=getattr(args, "requires_separate_replan", False),
            retained_action_selection_todo_id=retained_action_selection_todo_id,
            receipt_bound_todo_id=receipt_bound_todo_id,
            receipt_bound_replan_obligation_id=receipt_bound_replan_obligation_id,
            turn_instance_id=bound_turn,
            # A fresh execution can already own the lease after adopting a
            # claim. Its identity must not start the receipt recovery clock.
            execution_turn_instance_id=(
                turn_instance_id
                if getattr(args, "turn_command", None) == "run-once" and getattr(args, "execute", False)
                else None
            ),
            inspect_bound_todo_as_prior=receipt_bound_todo_id is not None,
            turn_start_hook_dispatch=dict(turn_start_hook_dispatch or {}),
            turn_context_projector=turn_context_projector,
            workspace_path=workspace_path,
            goal_ref=goal_ref,
            **live_admission_inputs(
                registry_path=registry_path, runtime_root=runtime_root, goal_id=args.goal_id, agent_id=args.agent_id,
            ),
        )
        if decision.get("ok") is False and not isinstance(
            decision.get("interaction_contract"), Mapping
        ):
            raise TurnQuotaDecisionError(decision)
        decision = _attach_request_settlement(decision, registry_path=registry_path,
            runtime_root=runtime_root, goal_id=args.goal_id, agent_id=args.agent_id,
            request_subject=request_subject, turn_instance_id=turn_instance_id, goal_ref=goal_ref)
        decision = _attach_original_replan_settlement(
            decision, registry_path=registry_path, runtime_root=runtime_root,
            goal_id=args.goal_id, agent_id=args.agent_id,
            turn_instance_id=turn_instance_id, goal_ref=goal_ref,
            receipt_bound_todo_id=receipt_bound_todo_id,
        )
        return _attach_work_lane_settlement(
            decision, registry_path=registry_path, runtime_root=runtime_root,
            goal_id=args.goal_id, agent_id=args.agent_id,
            turn_instance_id=turn_instance_id,
            fallback_turn_instance_id=fallback_work_lane_turn_id,
            goal_ref=goal_ref,
            receipt_bound_todo_id=receipt_bound_todo_id,
            receipt_bound_replan_obligation_id=receipt_bound_replan_obligation_id,
            request_subject=request_subject,
        )

    return build_turn_decision


def _attach_request_settlement(decision: dict[str, Any], *, registry_path: Path,
        runtime_root: Path, goal_id: str, agent_id: str, request_subject,
        turn_instance_id: str | None, goal_ref) -> dict[str, Any]:
    """Use the collaboration owner for both initial and pre-Host request reads."""
    if request_subject is None:
        return decision
    decision = effect_runtime_result("collaboration.delegation.request_decision", {
        "decision": decision, "request_subject": dict(request_subject),
    })
    if decision.get("request_subject") is not None:
        cli = decision["interaction_contract"]["cli_channel"]
        cli["settlement_plan"] = build_turn_scoped_cli_settlement_plan(
            goal_id=goal_id, agent_id=agent_id, request_subject=request_subject,
            turn_instance_id=turn_instance_id,
            command_prefix=shlex.join(["loopx", "--registry", str(registry_path), "--runtime-root", str(runtime_root)]),
            scoped_cli_args="", lifecycle_actor_args="", goal_ref=goal_ref,
        ).as_dict()
        cli["next_cli_actions"] = [step["command_template"] for step in cli["settlement_plan"]["ordered_steps"]
            if step["kind"] in ("durable_writeback", "quota_spend")]
    return decision


@dataclass(frozen=True)
class FreshTurnDecisionOwner:
    """The one owner of a fresh Turn decision and the inputs behind it.

    A Turn that already decided must settle against what it decided with: the
    same live status, the same scheduler context and the same
    activation-bound operator-inbox projector. Carrying them here is what keeps
    a later spend or scheduler re-check on the decision's own inputs instead of
    a second reading of the same arguments.
    """

    status_payload: Mapping[str, Any]
    scheduler_execution_context: Mapping[str, Any] | SchedulerExecutionContextResolution
    operator_inbox_urgency_projector: Callable[..., dict[str, Any]]
    build_turn_decision: Callable[..., dict[str, Any]]
    requested_todo_id: str | None = None
    request_subject: Mapping[str, Any] | None = None
    receipt_bound_todo_id: str | None = None
    turn_instance_id: str | None = None
    pending_selection: bool = False
    retained_choice: bool = False

    def resolve(self) -> dict[str, Any]:
        """Only the current Quota admission can turn a choice into work."""
        with effect_runtime_request_scope():
            if self.request_subject is not None or self.receipt_bound_todo_id is not None or self.retained_choice:
                return self.build_turn_decision()
            if self.requested_todo_id is None:
                decision = self.build_turn_decision()
                interaction = decision.get("interaction_contract") or {}
                channel = interaction.get("cli_channel") or {}
                if (channel.get("selection_required") is True
                        or action_portfolio_requires_explicit_selection(decision)
                        or (self.pending_selection and decision.get("normal_delivery_allowed") is True)):
                    raise TurnChoiceRequired(decision, self.turn_instance_id)
                return decision
            todo_id = self.requested_todo_id
            decision = self.build_turn_decision(requested_action_todo_id=todo_id)
            selected = decision.get("selected_todo")
            if (not isinstance(selected, dict) or selected.get("todo_id") != todo_id
                    or not decision_selection_admission(decision, requested_todo_id=todo_id).admitted):
                summary = self.status_payload.get("contract_summary")
                raise TurnTodoSelectionError(effect_runtime_result("turn.selection.rejection", {
                    "requested_todo_id": todo_id, "decision": decision,
                    "contract_error_count": summary.get("errors") if isinstance(summary, Mapping) else None,
                }))
            selected["selected_by"] = "turn_explicit_todo"
            return decision


def build_fresh_turn_decision_owner(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root: Path,
    runtime_root_arg: str | None,
    turn_start_hook_dispatch: Mapping[str, Any] | None = None,
    turn_context_projector: TurnStartContextProjector | None = None,
    goal_ref: Mapping[str, object] | None = None,
    request_subject: Mapping[str, Any] | None = None,
    operator_inbox_urgency_projector: Callable[..., dict[str, Any]] | None = None,
) -> FreshTurnDecisionOwner:
    """Read the live status and derive the shared decision inputs from it.

    ``runtime_root_arg`` is only the override the status read forwards, as
    ``collect_status`` documents. The root every activation check uses is the
    resolved ``runtime_root``: when a registry declares
    ``common_runtime_root`` and the command omits ``--runtime-root``, the raw
    argument is None and the check would otherwise read the operator's global
    extension state instead of this registry's own.
    """

    with effect_runtime_request_scope():
        turn_instance_id = normalize_turn_instance_id(getattr(args, "turn_instance_id", None))
        status_payload = collect_turn_status_payload(
            args,
            registry_path=registry_path,
            runtime_root_arg=runtime_root_arg,
        )
        scheduler_execution_context = scheduler_execution_context_for_turn(
            host=args.host,
            execution_mode=args.execution_mode,
            scheduler_owner=args.scheduler_owner,
        )
        resolved_inbox_urgency_projector = (
            operator_inbox_urgency_projector
            if operator_inbox_urgency_projector is not None
            else build_lark_operator_inbox_urgency_projector(
                runtime_root_arg=runtime_root,
            )
        )
        selection = read_quota_action_selection(
            runtime_root=runtime_root, goal_id=args.goal_id, agent_id=args.agent_id,
            turn_instance_id=turn_instance_id, goal_ref=goal_ref,
            requested_todo_id=getattr(args, "todo_id", None),
        )
        if selection.receipt_bound_todo_id is not None:
            require_matching_receipt_todo(
                selection.requested_todo_id, selection.receipt_bound_todo_id,
                conflict_message=TURN_RECEIPT_IDENTITY_CONFLICT_MESSAGE,
            )
        guard = (
            heartbeat_receipt_view(selection.receipt, turn_instance_id=turn_instance_id, status="replayed")
            if selection.receipt and turn_instance_id else {}
        )
        return FreshTurnDecisionOwner(
            status_payload=status_payload,
            scheduler_execution_context=scheduler_execution_context,
            operator_inbox_urgency_projector=resolved_inbox_urgency_projector,
            build_turn_decision=_build_turn_decision(
                args,
                registry_path=registry_path,
                runtime_root=runtime_root,
                status_payload=status_payload,
                scheduler_execution_context=scheduler_execution_context,
                operator_inbox_urgency_projector=resolved_inbox_urgency_projector,
                turn_instance_id=turn_instance_id,
                turn_start_hook_dispatch=turn_start_hook_dispatch,
                turn_context_projector=turn_context_projector,
                goal_ref=goal_ref, request_subject=request_subject,
                receipt_bound_todo_id=selection.receipt_bound_todo_id,
                receipt_bound_replan_obligation_id=selection.receipt_bound_replan_obligation_id,
                retained_action_selection_todo_id=selection.retained_todo_id_for_decision,
            ),
            turn_instance_id=turn_instance_id, pending_selection=guard.get("selection_required") is True,
            retained_choice=selection.retained_todo_id_for_decision is not None,
            requested_todo_id=selection.requested_todo_id, request_subject=request_subject,
            receipt_bound_todo_id=selection.receipt_bound_todo_id,
        )


def current_turn_host_launch_decision(
    args: argparse.Namespace, *, registry_path: Path, runtime_root: Path,
    identity: SettlementIdentity,
    planned_effective_action: object,
    planned_selected_work_basis: str | None,
    scheduler_execution_context: Mapping[str, Any],
    operator_inbox_urgency_projector: Callable[..., dict[str, Any]],
    turn_start_hook_dispatch: Mapping[str, Any] | None = None,
    goal_ref: Mapping[str, object] | None = None,
    fresh_dispatch: bool = False,
    native_in_process_host: bool = False,
) -> dict[str, Any]:
    """Re-read the original Turn's eligibility inside its launch lifetime.

    The caller supplies the real receipt identity; a Host session or turn_key
    cannot reconstruct it. This read neither creates another receipt nor
    substitutes a newly selected task into the already planned Host request.
    An observed replan packet is context, not a second settlement binding.
    Both native callers transport the obligation recorded in this identity.
    """
    # A replan observation may accompany a Todo-bound Turn. Only the recorded
    # settlement identity can bind admission to an obligation; passing the
    # observed obligation as well would erase the original Todo selection.
    # A fresh dispatch has no causal cutoff. An earlier observation for its
    # ID cannot exclude a host attempt that started while the plan waited.
    with effect_runtime_request_scope():
        current = build_live_quota_should_run_decision(
            collect_turn_status_payload(args, registry_path=registry_path,
                                        runtime_root_arg=str(runtime_root)),
            available_capabilities=args.available_capabilities, include_scheduler_detail=False,
            codex_app_current_rrule=None,
            route_source=TURN_DECISION_ROUTE_SOURCE,
            scheduler_execution_context=scheduler_execution_context,
            operator_inbox_urgency_projector=operator_inbox_urgency_projector,
            receipt_bound_todo_id=identity.todo_id or None,
            receipt_bound_replan_obligation_id=identity.replan_obligation_id,
            turn_instance_id=None if fresh_dispatch else identity.turn_instance_id,
            turn_start_hook_dispatch=turn_start_hook_dispatch,
            workspace_path=Path(args.project).expanduser().resolve(), goal_ref=goal_ref,
            **live_admission_inputs(
                registry_path=registry_path, runtime_root=runtime_root,
                goal_id=identity.goal_id, agent_id=identity.agent_id,
            ),
        )
        current = _attach_request_settlement(current, registry_path=registry_path,
            runtime_root=runtime_root, goal_id=identity.goal_id, agent_id=identity.agent_id,
            request_subject=identity.request_subject,
            turn_instance_id=identity.turn_instance_id, goal_ref=goal_ref)
        launch = {"current": current, "planned_effective_action": planned_effective_action}
        # The shared typed launch owner retains refusal precedence (including
        # Stop/witness failures) and compares the original effective action.
        if (current.get("should_run") is not True
                or current.get("effective_action") != planned_effective_action):
            return launch
        selected = current.get("selected_todo")
        if (
            identity.request_subject is None and identity.todo_id is not None
            and isinstance(selected, Mapping) and selected.get("todo_id") != identity.todo_id
        ):
            raise FirstPartyHostRuntimeRejected("current_turn_selection_changed")
        _attach_original_replan_settlement(current, registry_path=registry_path,
            runtime_root=runtime_root, goal_id=identity.goal_id, agent_id=identity.agent_id,
            turn_instance_id=identity.turn_instance_id, goal_ref=goal_ref,
            receipt_bound_todo_id=identity.todo_id or None)
        _attach_work_lane_settlement(current, registry_path=registry_path,
            runtime_root=runtime_root, goal_id=identity.goal_id, agent_id=identity.agent_id,
            turn_instance_id=identity.turn_instance_id, fallback_turn_instance_id=None,
            goal_ref=goal_ref,
            receipt_bound_todo_id=identity.todo_id or None,
            receipt_bound_replan_obligation_id=identity.replan_obligation_id,
            request_subject=identity.request_subject)
        current_contract = compose_turn_decision(
            current, scheduler_execution_context=scheduler_execution_context,
        )
        # Reuse the existing side-effect-free Host route projection, including
        # delivery, user-gate and protocol checks. No plan/session is persisted.
        host = getattr(args, "host", "generic-cli")
        from ..control_plane.turn_driver.driver import resolve_turn_session_scope

        session_scope = resolve_turn_session_scope(
            host=host,
            requested_session_scope=getattr(args, "session_scope", None),
            codex_operation_tools=bool(getattr(args, "codex_operation_tools", False)),
            dsh_operation_module=getattr(args, "dsh_operation_module", None),
            dsh_runner=getattr(args, "dsh_runner", None),
            delegated_request=identity.request_subject is not None,
            decision=(
                current_contract
                if (identity.replan_obligation_id or identity.work_lane_obligation_id) and not identity.todo_id
                else None
            ),
            expected_turn_instance_id=identity.turn_instance_id,
            expected_replan_obligation_id=identity.replan_obligation_id,
            expected_work_lane_obligation_id=identity.work_lane_obligation_id,
            native_in_process_host=native_in_process_host,
        )
        plan = build_loopx_turn_plan(
            current_contract, host=args.host, execution_mode=args.execution_mode,
            scheduler_owner=args.scheduler_owner, turn_instance_id=identity.turn_instance_id,
            iteration_context_policy=getattr(args, "iteration_context", "resume"),
            session_scope=session_scope,
            goal_ref=goal_ref, include_selected_work_basis=planned_selected_work_basis is not None,
            **({"native_in_process_host": True} if native_in_process_host else {}),
        )
        route = plan["route"]
        if route.get("would_invoke_host") is not True:
            raise FirstPartyHostRuntimeRejected("goal_launch_not_allowed")
        if identity.request_subject is None and (plan["route"].get("selected_todo") or {}).get("todo_id") != identity.todo_id:
            raise FirstPartyHostRuntimeRejected("current_turn_selection_changed")
        if (
            identity.replan_obligation_id
            or identity.request_subject is not None
            or identity.work_lane_obligation_id
        ) and plan["transaction"]["settlement_plan"]["identity"] != identity.as_dict():
            raise FirstPartyHostRuntimeRejected("current_turn_selection_changed")
        if planned_selected_work_basis is not None and plan.get("_selected_work_basis") != planned_selected_work_basis:
            raise FirstPartyHostRuntimeRejected("current_turn_work_changed")
        if getattr(args, "resume_turn_key", None) and identity.todo_id is not None:
            # A new Host attempt must qualify against the retained preparation,
            # just like quota reentry. Frozen-result settlement never launches a
            # Host and keeps its separate completion-lease recovery path.
            current_details = quota_rollout_details(current, args, todo_id=identity.todo_id)
            current_details["settlement_effect_id"] = identity.effect_id
            retained = read_heartbeat_settlement(
                runtime_root, goal_id=identity.goal_id, agent_id=identity.agent_id,
                todo_id=identity.todo_id, turn_instance_id=identity.turn_instance_id,
                registry_path=registry_path, goal_ref=goal_ref,
                heartbeat_reentry_guard=current_details,
            )
            if retained is None or (retained.native_child_admission or {}).get("report_permission") != "new_operation":
                raise FirstPartyHostRuntimeRejected("goal_launch_not_allowed")
        return launch


def current_heartbeat_host_launch_decision(
    *, registry_path: Path, runtime_root: Path, project: Path,
    goal_id: str, agent_id: str, turn_instance_id: str,
    original_quota: Mapping[str, Any] | None = None,
    goal_ref: Mapping[str, object] | None = None,
) -> dict[str, Any]:
    """Re-read one native heartbeat/initial-plan launch without minting a receipt.

    Unlike an executing governed Turn, a first heartbeat or planning wake can
    legitimately have no chosen Todo and no committed guard yet. Reuse the
    public quota owner's original-selection reader and full live decision. A
    checkpoint continuation additionally retains its exact held packet; its
    committed binding cannot be replaced with the enclosing wake's identity.
    Call only inside the Goal launch lifetime, immediately before native spawn.
    """
    from ..control_plane.scheduler.execution_context import scheduler_execution_context_for_runtime_profile

    with effect_runtime_request_scope():
        original_turn = normalize_turn_instance_id(turn_instance_id)
        if original_turn is None:
            raise FirstPartyHostRuntimeRejected("heartbeat_launch_turn_missing")
        args = argparse.Namespace(
            goal_id=goal_id, agent_id=agent_id, limit=0,
            available_capabilities=["shell", "filesystem_write"],
        )
        selection = read_quota_action_selection(
            runtime_root=runtime_root, goal_id=goal_id, agent_id=agent_id,
            turn_instance_id=original_turn, goal_ref=goal_ref,
        )
        if original_quota is not None:
            held = original_quota.get("heartbeat_receipt")
            if (original_quota.get("goal_id") != goal_id or not isinstance(held, Mapping)
                    or held.get("turn_instance_id") != original_turn or selection.receipt is None):
                raise FirstPartyHostRuntimeRejected("heartbeat_launch_original_receipt_missing")
            current_receipt = heartbeat_receipt_view(
                selection.receipt, turn_instance_id=original_turn, status="replayed",
            )
            if (not held.get("event_id") or current_receipt.get("event_id") != held.get("event_id")
                    or current_receipt.get("settlement_identity") != held.get("settlement_identity")):
                raise FirstPartyHostRuntimeRejected("heartbeat_launch_original_binding_changed")
        current = build_live_quota_should_run_decision(
            collect_turn_status_payload(args, registry_path=registry_path, runtime_root_arg=str(runtime_root)),
            available_capabilities=args.available_capabilities,
            include_scheduler_detail=False, codex_app_current_rrule=None,
            scheduler_execution_context=scheduler_execution_context_for_runtime_profile("generic_cli"),
            operator_inbox_urgency_projector=build_lark_operator_inbox_urgency_projector(runtime_root_arg=runtime_root),
            receipt_bound_todo_id=selection.receipt_bound_todo_id,
            receipt_bound_replan_obligation_id=selection.receipt_bound_replan_obligation_id,
            retained_action_selection_todo_id=selection.retained_todo_id_for_decision,
            turn_instance_id=original_turn, workspace_path=project, goal_ref=goal_ref,
            **live_admission_inputs(
                registry_path=registry_path, runtime_root=runtime_root, goal_id=goal_id, agent_id=agent_id,
            ),
        )
        # Initial heartbeat/planning has not chosen an action yet. Its generic
        # prompt asks the Host to consume the current decision after launch. A
        # held continuation already has an action and cannot substitute another.
        return {"current": current, "planned_effective_action": (
            original_quota.get("effective_action") if original_quota is not None
            else current.get("effective_action"))}


def build_fresh_envelope_for_managed_step(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root: Path,
    runtime_root_arg: str | None,
) -> dict[str, Any]:
    """Compose the same current source consumed by an executing Turn.

    Read-only: no Turn-start hooks are dispatched and no Turn instance is
    minted, because the managed step only decides whether the outer scheduler
    may wake the same failed Turn again.
    """

    with effect_runtime_request_scope():
        owner = build_fresh_turn_decision_owner(
            args,
            registry_path=registry_path,
            runtime_root=runtime_root,
            runtime_root_arg=runtime_root_arg,
        )
        return compose_turn_decision(
            owner.resolve(),
            scheduler_execution_context=owner.scheduler_execution_context,
        )


def resolve_native_next_execution_action(
    *,
    registry_path: Any,
    runtime_root: Any,
    goal_id: str,
    agent_id: str,
    host: str = "generic-cli",
    executor_id: str | None = None,
    todo_id: str | None = None,
    turn_instance_id: str | None = None,
    turn_key: str | None = None,
    retry_failed: bool = False,
    workspace_path: Any = None,
    decision: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Read live native Quota/Turn/lease authorities and decide the next legal execution action."""
    from ..control_plane.todos.list_readback import list_goal_todos
    from ..control_plane.turn_driver.journal_store import load_turn_journal, turn_journal_path
    from ..control_plane.turn_driver.loop_controller import decide_next_execution_action

    reg_path = Path(registry_path).expanduser().resolve()
    rt_root = Path(runtime_root).expanduser().resolve()
    ws_path = Path(workspace_path).expanduser().resolve() if workspace_path is not None else None
    live_decision = decision
    if live_decision is None:
        status = collect_status(
            registry_path=reg_path,
            runtime_root_override=str(rt_root),
            limit=AUTONOMOUS_REPLAN_PERIODIC_LOOKBACK,
            goal_id=goal_id,
            agent_lane_id=agent_id,
            available_capabilities=None,
            include_presentation_projections=False,
        )
        live_decision = build_live_quota_should_run_decision(
            status,
            inline_goal_source=True,
            available_capabilities=None,
            include_scheduler_detail=False,
            codex_app_current_rrule=None,
            route_source=TURN_DECISION_ROUTE_SOURCE,
            requested_action_todo_id=todo_id,
            turn_instance_id=turn_instance_id,
            workspace_path=ws_path,
            scheduler_execution_context=scheduler_execution_context_for_turn(
                host=host,
                execution_mode="isolated-headless",
            ),
            **live_admission_inputs(
                registry_path=reg_path,
                runtime_root=rt_root,
                goal_id=goal_id,
                agent_id=agent_id,
            ),
        )
    execution_holds: set[str] = set()
    listed = list_goal_todos(
        registry_path=reg_path,
        runtime_root_arg=str(rt_root),
        goal_id=goal_id,
        agent_id=agent_id,
        role="agent",
        execution_holds=execution_holds,
    )
    open_candidate_ids = [
        str(row["todo_id"])
        for row in (listed.get("todos") or [])
        if isinstance(row, Mapping)
        and isinstance(row.get("todo_id"), str)
        and row.get("status") == "open"
        and row.get("claimed_by") == agent_id
        and row.get("task_class") == "advancement_task"
        and (todo_id is None or row.get("todo_id") == todo_id)
    ]
    journal = (
        load_turn_journal(turn_journal_path(rt_root, goal_id=goal_id, turn_key=turn_key))
        if turn_key
        else None
    )
    return decide_next_execution_action(
        decision=live_decision,
        host=host,
        executor_id=executor_id,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_key=turn_key,
        journal=journal,
        retry_failed=retry_failed,
        lease_hold=(
            {
                "candidate_todo_ids": open_candidate_ids,
                "active_lease_todo_ids": sorted(execution_holds),
            }
            if execution_holds
            else None
        ),
    )


__all__ = [
    "FreshTurnDecisionOwner",
    "TURN_DECISION_ROUTE_SOURCE",
    "TurnQuotaDecisionError",
    "build_fresh_envelope_for_managed_step",
    "build_fresh_turn_decision_owner",
    "collect_turn_status_payload",
    "resolve_native_next_execution_action",
]
