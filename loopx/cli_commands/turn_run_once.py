from __future__ import annotations

import argparse
from functools import cache, partial
import sys as _sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING as _TYPE_CHECKING
from typing import Any

from ..capabilities.explore.composition_frontier import (
    project_live_explore_composition_frontier as project_live_explore_composition_frontier,
)
from ..capabilities.turn_context import configured_post_settlement
from ..cli_rollout import append_cli_rollout_event
from ..control_plane.agents.workspace_guard import capture_delivery_workspace
from ..control_plane.goals.first_party_host_admission import (
    FirstPartyHostGoalAdmission,
)
from ..control_plane.quota.effective_action import EffectiveAction
from ..control_plane.quota.execution_preparation import (
    active_task_lease_matches_prepared_receipt,
    prepared_lease_receipt_fields,
    read_active_task_lease_epoch,
)
from ..control_plane.quota.heartbeat_receipt import (
    ensure_turn_heartbeat_settlement_receipt as ensure_turn_heartbeat_settlement_receipt,
)
from ..control_plane.quota.live_decision import (
    build_live_quota_should_run_decision as build_live_quota_should_run_decision,
)
from ..control_plane.quota.settlement import (
    SettlementIdentity,
    SettlementStepKind,
    read_heartbeat_settlement,
)
from ..control_plane.quota.settlement_workspace_causality import (
    build_delivery_workspace_causality,
)
from ..control_plane.quota.spend_sources import (
    quota_spend_source_for_execution_context as quota_spend_source_for_execution_context,
)
from ..control_plane.work_items.autonomous_replan_obligation import (
    replan_obligation_id_from_packet,
)
from ..control_plane.todos.durable_completion import read_durable_completion_evidence
from ..control_plane.turn_driver import (
    build_loopx_turn_command_validator,
    codex_cli_session_binding as codex_cli_session_binding,
    inspect_loopx_turn_journal as inspect_loopx_turn_journal,
    run_codex_cli_host as run_codex_cli_host,
    run_loopx_turn_once,
)
from ..control_plane.turn_driver.host_input import resolve_host_input_renderer
from ..control_plane.turn_driver.host_recovery import GenericHostRecoveryDescriptor
from ..control_plane.turn_driver.recovery import CliStartReplay
from ..control_plane.turn_driver.transaction import LoopXTurnResultKind
from ..quota import spend_quota_slot as spend_quota_slot
from ..state_refresh import refresh_state_run
from .refresh_settlement import refresh_from_current_source
from ..control_plane.todos.path_resolution import resolve_todo_state_path
from ..control_plane.turn_driver.codex_sessions import adopt_native_session_candidate
from .turn_cadence import managed_cadence_start as managed_cadence_start
from .turn_host_request import bind_codex_role_preview, prepare_turn_host_request
from .turn_decision import (
    collect_turn_status_payload as collect_turn_status_payload,
    current_turn_host_launch_decision,
)
from .turn_settlement_probes import (
    EXACT_SETTLEMENT_READBACK_NOT_FOUND as EXACT_SETTLEMENT_READBACK_NOT_FOUND,
    append_turn_settlement_event,
    build_turn_settlement_resolvers,
    finish_turn_explore_delivery,
    quota_closeout_projection,
    read_original_settlement,
    require_settlement_effect_ref,
)
from .turn_todo_writeback import (
    build_replan_task_validator,
    cleanup_staged_replan_successor_on_abort,
    materialize_replan_successor_before_refresh,
    publish_settled_replan_successor as publish_settled_replan_successor,
    refresh_turn_candidate,
    resolve_codex_completion_lease,
    write_turn_validated_completion,
)
from .turn_run_once_host_wiring import (
    build_turn_run_once_exception_payload,
    build_turn_settlement_callbacks,
    finalize_turn_run_once_result,
    resolve_turn_execution_wiring,
)
from .project_lifecycle_inputs import split_explore_result_input

if _TYPE_CHECKING:
    from .turn_dsh_host import (
        build_dsh_host_runner as build_dsh_host_runner,
        build_dsh_operation_host_runner as build_dsh_operation_host_runner,
    )

# Keep the existing import and patch seams without loading an unselected host.
_DSH_HOST_EXPORTS = ("build_dsh_host_runner", "build_dsh_operation_host_runner")


def __getattr__(name: str) -> Any:
    if name not in _DSH_HOST_EXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from . import turn_dsh_host

    value = getattr(turn_dsh_host, name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_DSH_HOST_EXPORTS))


def execute_turn_run_once(
    args: argparse.Namespace,
    *,
    payload: dict[str, Any],
    decision: Mapping[str, Any] | None = None,
    registry_path: Path,
    runtime_root: Path,
    runtime_root_arg: str | None,
    goal_ref: Mapping[str, object] | None,
    goal_admission: FirstPartyHostGoalAdmission | None,
    operator_environ: Mapping[str, str],
    operator_inbox_urgency_projector: Callable[..., dict[str, Any]],
    turn_start_hook_dispatch: Mapping[str, Any] | None = None,
    native_host_runner: Callable[..., dict[str, Any]] | None = None,
    native_session_binding_resolver: Callable[[Mapping[str, Any]], dict[str, Any]] | None = None,
    native_host_usage_readback: Callable[[], Mapping[str, Any] | None] | None = None,
    native_completion_lease_resolver: Callable[[], Mapping[str, Any]] | None = None,
    native_spend_confirmation_only: bool = False,
    native_task_validator: Callable[[Mapping[str, Any], Mapping[str, Any]], Mapping[str, Any]] | None = None,
    recorded_execution_context: dict[str, Any] | None = None,
    cli_start_replay: CliStartReplay | None = None,
    turn_execution_config: Mapping[str, Any] | None = None,
    terminal_role_replay: bool = False,
    host_recovery: GenericHostRecoveryDescriptor | None = None,
) -> dict[str, Any]:
    """Adapt one prepared CLI Turn plan to the bounded Turn driver."""
    execution_started = False
    prior_launch_decision: Mapping[str, Any] | None = None
    writeback_abort_metadata: dict[str, object] = {}
    try:
        if args.execute and goal_admission is None:
            # Cached-result recovery still requires the current Goal lifetime.
            goal_admission = FirstPartyHostGoalAdmission.for_plan(
                registry_path=registry_path, goal_id=args.goal_id,
                planned_goal_ref=goal_ref, agent_id=args.agent_id,
            )
        project, raw_argv, task_validator, execution_context = prepare_turn_host_request(
            args, payload, native_host_runner=native_host_runner,
            native_session_binding_resolver=native_session_binding_resolver,
            native_task_validator=native_task_validator,
            validator_builder=build_loopx_turn_command_validator,
            recorded_execution_context=recorded_execution_context,
        )
        role_preview = bind_codex_role_preview(args, payload, project=project,
            runtime_root=runtime_root, registry_path=registry_path, has_validator=task_validator is not None,
            goal_admission=goal_admission if args.execute else None,
            terminal_role_replay=terminal_role_replay)
        selected_todo = execution_context["selected_todo"]
        if (
            task_validator is None
            and getattr(args, "role_task_validation", None) is None
            and native_host_runner is None
            and args.agent_id
        ):
            from ..control_plane.coordination.local_authority import local_authority_is_promoted
            from ..control_plane.turn_driver.command_validation import (
                CanonicalTaskValidationUnavailable,
                CanonicalTurnTaskValidation,
            )
            from ..control_plane.work_items.interaction_contract import operator_inbox_material_review_lane_fields
            from .lark_inbox import capture_material_review_work_lane, verify_material_review_work_lane

            planned_route = payload.get("route") if isinstance(payload.get("route"), Mapping) else {}
            if planned_route.get("effective_action") == EffectiveAction.OPERATOR_INBOX_MATERIAL_REVIEW_DUE.value:
                page_ref, limit = operator_inbox_material_review_lane_fields(payload)
                captured_mat = capture_material_review_work_lane(
                    registry_path=registry_path, goal_id=args.goal_id, agent_id=args.agent_id,
                    page_ref=page_ref, limit=limit,
                )
                tracker = CanonicalTurnTaskValidation(
                    registry_path=registry_path, runtime_root=runtime_root, goal_id=args.goal_id,
                    agent_id=args.agent_id, workspace=project,
                )
                task_validator = tracker.build_validator(
                    captured_material_page_state=captured_mat, verify_work_lane=verify_material_review_work_lane,
                )
            elif (
                isinstance(selected_todo, Mapping)
                and selected_todo.get("todo_id")
                and local_authority_is_promoted(runtime_root=runtime_root, goal_id=args.goal_id)
            ):
                read_only_host = (
                    (args.host == "codex-cli" and getattr(args, "codex_sandbox", None) == "read-only")
                    or (args.host == "oar" and getattr(args, "oar_sandbox", None) == "read-only")
                )
                tracker = CanonicalTurnTaskValidation(
                    registry_path=registry_path, runtime_root=runtime_root, goal_id=args.goal_id,
                    agent_id=args.agent_id, workspace=project,
                )
                try:
                    tracker.prepare(payload, allow_observation=True)
                except CanonicalTaskValidationUnavailable:
                    tracker = None
                if tracker is not None:
                    tracker.allow_undeclared_progress = not read_only_host
                    if tracker.task_validator is not None or (
                        tracker.observing_undeclared_task and tracker.allow_undeclared_progress
                    ):
                        task_validator = tracker.build_validator()
        if native_host_runner is None and args.agent_id and "executor_handoff_orientation" not in payload:
            from ..control_plane.turn_driver.session_recovery import render_executor_handoff_orientation

            orientation = render_executor_handoff_orientation(
                runtime_root, goal_id=args.goal_id, agent_id=args.agent_id,
            )
            if orientation:
                payload = {**payload, "executor_handoff_orientation": orientation}
        owned_validation = getattr(args, "role_task_validation", None)
        if owned_validation is not None:
            from .turn_host_request import read_role_task_validation

            validation_todo = owned_validation["todo_id"]
            if selected_todo.get("todo_id") != validation_todo or task_validator is None:
                raise ValueError("the selected Todo does not match the original role validation")
            approved_basis = owned_validation["observation"]["basis_sha256"]

            def read_original_validation():
                current = read_role_task_validation(args, registry_path=registry_path,
                    runtime_root=runtime_root, todo_id=validation_todo)
                if current["observation"]["basis_sha256"] != approved_basis:
                    raise ValueError("the original role validation declaration changed")
                return current

            # The execution claim may change between preflight and the admitted
            # plan. Fence work and its current claim after that claim is read.
            admitted_task_basis = read_original_validation()["task_basis_sha256"]
            validate_role_result = task_validator

            def validate_owned_role_result(plan: Mapping[str, Any], result: Mapping[str, Any]) -> Mapping[str, Any]:
                if read_original_validation()["task_basis_sha256"] != admitted_task_basis:
                    raise ValueError("the selected role task or claim changed before validation")
                receipt = validate_role_result(plan, result)
                if read_original_validation()["task_basis_sha256"] != admitted_task_basis:
                    raise ValueError("the selected role task or claim changed during validation")
                return receipt

            task_validator = validate_owned_role_result
        expected_todo_text_sha256 = execution_context["sha256"]
        initial_lease_proof = execution_context.get("task_lease_proof") or None
        initial_lease_epoch = execution_context.get("task_lease_epoch")
        task_lease_proof = initial_lease_proof
        task_lease_epoch = initial_lease_epoch
        rebound_lease_active = False
        cached_completion_lease: dict[str, Any] | None = None

        def resolve_completion_lease() -> dict[str, Any]:
            nonlocal cached_completion_lease
            if cached_completion_lease is None:
                if native_completion_lease_resolver is not None:
                    cached_completion_lease = dict(native_completion_lease_resolver())
                else:
                    proof = execution_context.get("task_lease_proof") or {}
                    if (
                        args.host in {"codex-cli", "oar", "dsh"}
                        and native_host_runner is None
                        and proof
                        and initial_lease_epoch is not None
                    ):
                        proof = resolve_codex_completion_lease(
                            runtime_root, settlement_identity, proof, initial_lease_epoch,
                        )
                    cached_completion_lease = {
                        "task_lease_idempotency_key": proof.get("idempotency_key"),
                        "task_lease_expected_version": proof.get("expected_version"),
                    }
            return dict(cached_completion_lease)

        def rebind_resumed_settlement_lease() -> None:
            nonlocal task_lease_proof, task_lease_epoch, rebound_lease_active
            if (
                rebound_lease_active
                or not args.execute
                or not getattr(args, "resume_turn_key", None)
                or native_completion_lease_resolver is None
                or not selected_todo.get("todo_id")
            ):
                return
            resolved_lease = resolve_completion_lease()
            if resolved_lease.get("task_lease_idempotency_key") is None:
                return
            rebound_proof = {
                "idempotency_key": resolved_lease["task_lease_idempotency_key"],
                "expected_version": resolved_lease["task_lease_expected_version"],
            }
            task_lease_epoch = read_active_task_lease_epoch(
                runtime_root=runtime_root,
                goal_id=args.goal_id,
                todo_id=str(selected_todo["todo_id"]),
                agent_id=args.agent_id,
                requested_proof=rebound_proof,
            )
            task_lease_proof = rebound_proof
            rebound_lease_active = True
            bind_heartbeat_settlement_receipt()
        transaction = (
            payload.get("transaction")
            if isinstance(payload.get("transaction"), Mapping)
            else {}
        )
        settlement_plan = (
            transaction.get("settlement_plan")
            if isinstance(transaction.get("settlement_plan"), Mapping)
            else {}
        )
        raw_identity = (
            settlement_plan.get("identity")
            if isinstance(settlement_plan.get("identity"), Mapping)
            else {}
        )
        settlement_identity = SettlementIdentity(
            goal_id=str(raw_identity.get("goal_id") or args.goal_id),
            agent_id=str(raw_identity.get("agent_id") or args.agent_id),
            todo_id=str(
                raw_identity.get("todo_id") or selected_todo.get("todo_id") or ""
            ),
            turn_instance_id=str(
                raw_identity.get("turn_instance_id")
                or transaction.get("turn_instance_id")
                or transaction.get("turn_key")
                or ""
            ),
            replan_obligation_id=(raw_identity.get("replan_obligation_id")
                                  if isinstance(raw_identity, Mapping) else None),
            request_subject=raw_identity.get("request_subject"),
            work_lane_obligation_id=(raw_identity.get("work_lane_obligation_id")
                                     if isinstance(raw_identity, Mapping) else None),
        )
        persisted_effect_id = str(raw_identity.get("effect_id") or "")
        if (
            persisted_effect_id
            and persisted_effect_id != settlement_identity.effect_id
        ):
            raise ValueError("Turn settlement identity effect_id is inconsistent")
        replan_guard_scoped = execution_context["replan_guard_scoped"]
        replan_obligation_id = (
            replan_obligation_id_from_packet(
                execution_context["replan_action_packet"]
            )
            if replan_guard_scoped and not settlement_identity.work_lane_obligation_id
            else None
        )

        require_effect_ref = partial(require_settlement_effect_ref, settlement_identity=settlement_identity)
        append_settlement_event = partial(
            append_turn_settlement_event,
            goal_id=args.goal_id, registry_path=registry_path,
            runtime_root=runtime_root, runtime_root_arg=runtime_root_arg,
            goal_ref=goal_ref, settlement_identity=settlement_identity,
            append_cli_rollout_event=append_cli_rollout_event,
        )
        finish_explore_delivery = partial(
            finish_turn_explore_delivery, registry_path=registry_path,
            runtime_root=runtime_root, settlement_identity=settlement_identity,
        )

        writeback_contract = execution_context["writeback"]
        selected_todo_workspace_causality = (
            build_delivery_workspace_causality(
                selected_todo,
                source="selected_todo_contract",
            )
            if isinstance(selected_todo, Mapping) and selected_todo.get("todo_id")
            else None
        )
        delivery_workspace_path = (
            project
            if isinstance(
                writeback_contract.get("delivery_workspace_causality"), dict
            )
            and not (settlement_identity.replan_obligation_id and not selected_todo)
            and (
                selected_todo_workspace_causality is None
                or selected_todo_workspace_causality.get("requirement") != "not_required"
            )
            else None
        )
        # A non-delivery task has no repository spend requirement. Its
        # declared completion check still belongs to the native checkout.
        validation_only = (
            native_host_runner is not None and task_validator is not None
            and selected_todo_workspace_causality is not None
            and selected_todo_workspace_causality.get("requirement") == "not_required"
        )

        @cache
        def completion_workspace() -> dict[str, Any] | None:
            # Admission guards the checkout before dispatch. The revision to
            # validate is the one the host *delivered*, including its commits.
            if validation_only:
                from ..control_plane.todos.completion_validation import native_validation_checkout

                return native_validation_checkout(registry_path, args.goal_id, project)
            if delivery_workspace_path is None:
                return None
            snapshot = capture_delivery_workspace(
                delivery_workspace_path,
                peer_independent_worktree_required=bool(selected_todo.get("task_repository")),
                repository_source="turn.delivery_workspace",
            )
            if selected_todo.get("task_repository") and not snapshot:
                raise ValueError("the selected delivery workspace could not be verified")
            return snapshot

        if (delivery_workspace_path is not None or validation_only) and task_validator is not None:
            validate_delivery = task_validator

            def validate_delivered_revision(
                plan: Mapping[str, Any], result: Mapping[str, Any],
            ) -> Mapping[str, Any]:
                if result.get("result_kind") == LoopXTurnResultKind.VALIDATED_COMPLETION.value:
                    # Freeze before running any independent command. Completion
                    # rechecks this snapshot, including the revision and layout.
                    completion_workspace()
                return validate_delivery(plan, result)

            task_validator = validate_delivered_revision

        def split_candidate_vision(
            result: dict[str, object],
        ) -> tuple[dict[str, object] | None, dict[str, object] | None]:
            return split_explore_result_input(
                dict(result["agent_vision"]) if isinstance(result.get("agent_vision"), dict) else None,
                None,
                scope_context=dict(
                    registry_path=registry_path, runtime_root_override=str(runtime_root),
                    goal_id=settlement_identity.goal_id, agent_id=settlement_identity.agent_id,
                    todo_id=settlement_identity.todo_id,
                    turn_instance_id=settlement_identity.turn_instance_id,
                ),
            )

        def refresh_candidate(
            result: dict[str, object],
            *,
            completion_todo_id: str | None = None,
            completion_turn_key: str | None = None,
            staged_replan_successor_todo_id: str | None = None,
            dry_run: bool = False,
        ) -> dict[str, object]:
            return refresh_turn_candidate(
                result,
                refresh_state_fn=lambda **params: refresh_from_current_source(
                    refresh_state_run, original=settlement_identity, root=runtime_root, **params,
                ),
                split_vision_fn=split_candidate_vision,
                registry_path=registry_path,
                runtime_root_arg=runtime_root_arg,
                goal_id=args.goal_id,
                agent_id=args.agent_id,
                selected_todo=selected_todo,
                settlement_identity=settlement_identity,
                delivery_workspace_path=delivery_workspace_path,
                task_lease_proof=task_lease_proof,
                rebound_lease_active=rebound_lease_active,
                expected_writeback_source=(cached_completion_lease or {}).get("expected_writeback_source"),
                retry_failed_turn=bool(args.retry_failed_turn),
                no_global_sync=bool(args.no_global_sync),
                goal_ref=goal_ref,
                completion_todo_id=completion_todo_id,
                completion_turn_key=completion_turn_key,
                staged_replan_successor_todo_id=staged_replan_successor_todo_id,
                dry_run=dry_run,
                retain_pending_completion=isinstance(payload.get("delegation_operation_locator"), Mapping),
            )
        if (
            (args.host == "generic-cli" or owned_validation is not None)
            and task_validator is not None
            and initial_lease_proof
            and selected_todo.get("todo_id")
        ):
            validate_task = task_validator
            validation_todo_id = str(selected_todo["todo_id"])
            validation_lease = prepared_lease_receipt_fields(
                initial_lease_proof, lease_epoch=initial_lease_epoch,
            )

            def validate_with_original_lease(
                plan: Mapping[str, Any], result: Mapping[str, Any],
            ) -> Mapping[str, Any]:
                # Launching an independent validator is a new command. A
                # cached host result does not renew its execution authority.
                # Non-completion writeback accepts a version advance in the
                # captured lease generation. Completing the Todo uses exact CAS.
                allows_renewal = result.get("result_kind") in (
                    LoopXTurnResultKind.VALIDATED_PROGRESS.value,
                    LoopXTurnResultKind.REPAIR_REQUIRED.value,
                    LoopXTurnResultKind.REPLAN_REQUIRED.value,
                )
                if not active_task_lease_matches_prepared_receipt(
                    runtime_root=runtime_root, goal_id=args.goal_id,
                    todo_id=validation_todo_id, agent_id=args.agent_id,
                    prepared_lease=validation_lease,
                    allow_same_generation_lease_renewal=allows_renewal,
                ):
                    return {
                        "status": "unavailable",
                        "validator_kind": "command",
                        "summary": "The original task lease could not be verified before independent validation.",
                        "recovery_kind": LoopXTurnResultKind.REPAIR_REQUIRED.value,
                    }
                return validate_task(plan, result)

            task_validator = validate_with_original_lease

        # Always enforce the Todo-less native governance validator (composing
        # after any caller-supplied task validator).
        if settlement_identity.replan_obligation_id and not selected_todo:
            task_validator = build_replan_task_validator(
                caller_validator=task_validator,
                validation_command_scope=getattr(args, "validation_command_scope", "all"),
                registry_path=registry_path,
                runtime_root=runtime_root,
                runtime_root_arg=runtime_root_arg,
                settlement_identity=settlement_identity,
                refresh_candidate=refresh_candidate,
            )

        def _record_abort_metadata(payload_map: Mapping[str, object]) -> None:
            reason_code = payload_map.get("reason_code")
            if isinstance(reason_code, str) and reason_code:
                writeback_abort_metadata["reason_code"] = reason_code
            staged_val = payload_map.get("staged_replan_successor")
            if isinstance(staged_val, Mapping):
                writeback_abort_metadata["staged_replan_successor"] = dict(staged_val)
            cleanup_val = payload_map.get("cleanup_diagnostics")
            if isinstance(cleanup_val, Mapping):
                writeback_abort_metadata["cleanup_diagnostics"] = dict(cleanup_val)

        def writeback(
            result: dict[str, object],
            *,
            completion_todo_id: str | None = None,
            completion_turn_key: str | None = None,
            effect_ref: str,
        ) -> dict[str, object]:
            writeback_abort_metadata.clear()
            require_effect_ref(effect_ref, SettlementStepKind.DURABLE_WRITEBACK)
            if args.execute and completion_todo_id is None:
                rebind_resumed_settlement_lease()
            staged_successor, materialization_failure = (
                materialize_replan_successor_before_refresh(
                    payload,
                    result,
                    registry_path=registry_path,
                    runtime_root=runtime_root,
                    runtime_root_arg=runtime_root_arg,
                    settlement_identity=settlement_identity,
                    selected_todo=selected_todo,
                    abort_metadata_sink=writeback_abort_metadata,
                )
                if completion_todo_id is None
                else (None, None)
            )
            if materialization_failure is not None:
                _record_abort_metadata(materialization_failure)
                return materialization_failure
            committed = False
            cleanup_done = False
            try:
                refresh = refresh_candidate(
                    result,
                    completion_todo_id=completion_todo_id,
                    completion_turn_key=completion_turn_key,
                    staged_replan_successor_todo_id=(
                        staged_successor["todo_id"] if staged_successor is not None else None
                    ),
                )
                if refresh.get("ok") and (
                    refresh.get("appended")
                    or refresh.get("idempotent_replay")
                    or refresh.get("receipt_repair_required")
                ):
                    # Receipt repair returns the verified original Run without
                    # appending it again. Its committed payload can deliver the
                    # requested attachment before repairing the quota receipt.
                    refresh = finish_explore_delivery({
                        **refresh, "appended": True,
                        "idempotent_replay": bool(
                            refresh.get("idempotent_replay") or refresh.get("receipt_repair_required")
                        ),
                    })
                    if refresh.get("ok") is True:
                        committed = True
                        # The shared quota owner treats this receipt as proof of
                        # completed writeback. Keep it absent while a requested
                        # attachment is still pending, even though the Run exists.
                        append_settlement_event(
                            refresh,
                            event_kind="refresh_state",
                            status="appended",
                            details={"command": "turn run-once"},
                        )
                        # Turn callbacks acknowledge committed data, including
                        # the original primary record returned on receipt repair.
                        if result.get("delivery_outcome") == "outcome_gap":
                            refresh["quota_closeout"] = quota_closeout_projection(read_original_settlement(
                                runtime_root=runtime_root, registry_path=registry_path,
                                goal_ref=goal_ref, settlement_identity=settlement_identity,
                            ))
                        return {**refresh, "appended": True}
                if staged_successor is not None:
                    staged_info, cleanup_diag = cleanup_staged_replan_successor_on_abort(
                        registry_path=registry_path,
                        runtime_root_arg=runtime_root_arg,
                        settlement_identity=settlement_identity,
                        staged_successor=staged_successor,
                    )
                    cleanup_done = True
                    aborted = {
                        **refresh,
                        "staged_replan_successor": staged_info,
                        **({"cleanup_diagnostics": cleanup_diag} if cleanup_diag is not None else {}),
                    }
                    _record_abort_metadata(aborted)
                    return aborted
                _record_abort_metadata(refresh)
                return refresh
            finally:
                if not committed and not cleanup_done and staged_successor is not None:
                    staged_info_exc, cleanup_diag_exc = cleanup_staged_replan_successor_on_abort(
                        registry_path=registry_path, runtime_root_arg=runtime_root_arg,
                        settlement_identity=settlement_identity, staged_successor=staged_successor,
                    )
                    _record_abort_metadata({
                        "staged_replan_successor": staged_info_exc,
                        **({"cleanup_diagnostics": cleanup_diag_exc} if cleanup_diag_exc is not None else {}),
                    })

        def completion_intent(_result: dict[str, object]) -> dict[str, object]:
            todo_id = str(selected_todo.get("todo_id") or "")
            if not todo_id:
                raise ValueError(
                    "validated_completion requires one selected todo for lifecycle writeback"
                )
            _state_project, state_file = resolve_todo_state_path(
                registry_path=registry_path,
                goal_id=args.goal_id,
                project=None,
                state_file=None,
            )
            return read_durable_completion_evidence(
                state_file, todo_id=todo_id, registry_path=registry_path,
                goal_id=args.goal_id, runtime_root=runtime_root, operation="intent",
            )

        def todo_completion(
            result: dict[str, object],
            *,
            effect_ref: str,
        ) -> dict[str, object]:
            todo_id = str(selected_todo.get("todo_id") or "")
            if not todo_id:
                raise ValueError(
                    "validated_completion requires one selected todo for lifecycle writeback"
                )
            if owned_validation is not None:
                read_original_validation()
            completion = write_turn_validated_completion(
                registry_path=registry_path,
                runtime_root_arg=runtime_root_arg,
                goal_id=args.goal_id,
                todo_id=todo_id,
                completion_turn_key=settlement_identity.turn_instance_id,
                expected_todo_text_sha256=expected_todo_text_sha256,
                evidence=(
                    "LoopX Turn validated completion: "
                    + str(result.get("summary") or result["classification"])
                ),
                note=str(result["next_action"]),
                agent_id=args.agent_id,
                completion_delivery_workspace=completion_workspace(),
                completion_validation_workspace_path=project if validation_only else delivery_workspace_path,
                **resolve_completion_lease(),
            )
            if completion.get("ok") is not True:
                return completion
            # Project the continuation the Todo lifecycle durably recorded,
            # never a host-normalized continuation. Contradictory or
            # dangling durable state fails closed before any further
            # writeback so the typed settlement sees the truthful outcome.
            state_file = completion.get("state_file")
            if not isinstance(state_file, str) or not state_file:
                return {
                    "ok": False,
                    "appended": False,
                    "reason": (
                        "validated completion lifecycle did not report its "
                        "durable Todo state file"
                    ),
                }
            try:
                completion_outcome = read_durable_completion_evidence(
                    Path(state_file), todo_id=todo_id, registry_path=registry_path,
                    goal_id=args.goal_id, runtime_root=runtime_root, operation="outcome",
                )
            except ValueError as exc:
                return {
                    "ok": False,
                    "appended": False,
                    "reason": f"durable completion projection failed: {exc}",
                }
            completion_payload = {
                "ok": bool(completion.get("ok")),
                # A completed Todo is idempotent under Turn replay: after an
                # interrupted journal write, the retry may observe it done.
                "appended": bool(completion.get("completed"))
                and bool(
                    completion.get("changed") or completion.get("idempotent_replay")
                ),
                "completion": completion_outcome,
            }
            if completion_payload["ok"] and completion_payload["appended"]:
                append_settlement_event(
                    completion_payload,
                    event_kind="todo_complete",
                    status=(
                        "terminal_no_followup"
                        if completion_outcome.get("continuation") == "no_followup"
                        else "completed"
                    ),
                    details={
                        "command": "turn run-once",
                        "no_followup": (
                            completion_outcome.get("continuation") == "no_followup"
                        ),
                    },
                )
            return completion_payload

        def require_isolated_codex_writeback() -> None:
            if args.host != "codex-cli" or not getattr(args, "codex_operation_tools", False):
                return
            from ..control_plane.turn_driver.codex_worker_identity import worker_isolation_requested

            if worker_isolation_requested():
                if goal_admission is None:
                    raise ValueError("isolated managed Codex writeback requires current Goal authority")
                goal_admission.require_running(operation="isolated_codex_durable_writeback")

        def completion_writeback(
            result: dict[str, object],
            *,
            effect_ref: str,
        ) -> dict[str, object]:
            nonlocal rebound_lease_active
            require_effect_ref(effect_ref, SettlementStepKind.DURABLE_WRITEBACK)
            require_isolated_codex_writeback()
            prior = completion_readback()
            if prior is None:
                if args.execute:
                    rebind_resumed_settlement_lease()
                # A rejected attachment must not leave the Todo completed.
                # The primary writer still rechecks the same capability owner
                # before commit; this preview authorizes no later effects.
                _, attachment = split_candidate_vision(result)
                if attachment is not None:
                    from ..capabilities.explore.result_writeback import prepare_result_attachment

                    prepare_result_attachment(
                        attachment, registry_path=registry_path, runtime_root=runtime_root,
                        goal_id=settlement_identity.goal_id, agent_id=settlement_identity.agent_id,
                        todo_id=settlement_identity.todo_id,
                        turn_instance_id=settlement_identity.turn_instance_id,
                    )
                completion = todo_completion(result, effect_ref=effect_ref)
            else:
                # Completion may have atomically retired the execution lease
                # before refresh failed. Read its exact canonical Turn receipt;
                # resubmitting completion with a different/missing old fence is
                # neither a new execution grant nor an idempotent request.
                retained = read_heartbeat_settlement(runtime_root,
                    goal_id=settlement_identity.goal_id, agent_id=settlement_identity.agent_id,
                    todo_id=settlement_identity.todo_id, turn_instance_id=settlement_identity.turn_instance_id,
                    replan_obligation_id=settlement_identity.replan_obligation_id,
                    registry_path=registry_path, goal_ref=goal_ref)
                if retained is None:
                    raise RuntimeError(EXACT_SETTLEMENT_READBACK_NOT_FOUND)
                if retained.prepared_lease is not None:
                    if not isinstance(initial_lease_proof, Mapping):
                        rebound_lease_active = True
                    else:
                        initial_epoch_int = (
                            int(initial_lease_epoch)
                            if isinstance(initial_lease_epoch, int)
                            and not isinstance(initial_lease_epoch, bool)
                            else None
                        )
                        initial_fields = prepared_lease_receipt_fields(
                            initial_lease_proof, lease_epoch=initial_epoch_int,
                        )
                        if (
                            retained.prepared_lease.get("prepared_lease_key_sha256")
                            != initial_fields.get("prepared_lease_key_sha256")
                            or retained.prepared_lease.get("prepared_lease_epoch")
                            != initial_fields.get("prepared_lease_epoch")
                        ):
                            rebound_lease_active = True
                if retained.completion_event is None:
                    append_settlement_event({"ok": True, "appended": True}, event_kind="todo_complete",
                        status="terminal_no_followup" if prior["continuation"] == "no_followup" else "completed",
                        details={"command": "turn recovery probe", "no_followup": prior["continuation"] == "no_followup"})
                if (
                    args.execute
                    and selected_todo_workspace_causality is not None
                    and selected_todo_workspace_causality.get("requirement") == "not_required"
                    and retained.workspace_causality is None
                ):
                    bind_heartbeat_settlement_receipt()
                completion = {"ok": True, "appended": True, "completion": prior}
            if not completion.get("ok"):
                return completion
            todo_id = str(selected_todo.get("todo_id") or "")
            refresh = writeback(
                result,
                completion_todo_id=todo_id,
                completion_turn_key=settlement_identity.turn_instance_id,
                effect_ref=effect_ref,
            )
            return {
                "ok": bool(refresh.get("ok")),
                "appended": bool(completion.get("appended"))
                and bool(refresh.get("appended")),
                "classification": refresh.get("classification"),
                "completion": completion["completion"],
            }

        def terminal_closeout(
            result: dict[str, object],
            *,
            effect_ref: str,
        ) -> dict[str, object]:
            require_effect_ref(effect_ref, SettlementStepKind.TERMINAL_CLOSEOUT)
            if args.host == "codex-cli":
                # Builtin completion has already retired the original lease.
                # Verify the exact terminal receipt; never start another completion.
                observed = terminal_closeout_resolver(effect_ref)
                receipt = observed.get("payload")
                if observed.get("kind") == "committed" and isinstance(receipt, dict):
                    return receipt
                return {
                    "ok": False,
                    "appended": False,
                    "reason": observed.get("reason") or "Builtin terminal completion receipt is missing",
                }
            return todo_completion(result, effect_ref=effect_ref)

        def codex_writeback(
            result: dict[str, object], *, effect_ref: str,
        ) -> dict[str, object]:
            # Accountable refresh requires durable controller validation even for
            # a predeclared terminal Todo. Other hosts keep their existing order.
            if result.get("result_kind") == "validated_completion":
                return completion_writeback(result, effect_ref=effect_ref)
            require_isolated_codex_writeback()
            return writeback(result, effect_ref=effect_ref)

        (
            completion_readback,
            writeback_resolver,
            spend_resolver,
            terminal_closeout_resolver,
        ) = build_turn_settlement_resolvers(
            spend_confirmation_only=native_spend_confirmation_only,
            goal_id=args.goal_id,
            registry_path=registry_path,
            runtime_root=runtime_root,
            goal_ref=goal_ref,
            selected_todo=selected_todo,
            settlement_identity=settlement_identity,
            require_effect_ref=require_effect_ref,
            append_settlement_event=append_settlement_event,
            finish_explore_delivery=finish_explore_delivery,
        )
        spend, scheduler, bind_heartbeat_settlement_receipt = build_turn_settlement_callbacks(
            args=args,
            payload=payload,
            decision=decision,
            selected_todo=selected_todo,
            execution_context=execution_context,
            registry_path=registry_path,
            runtime_root=runtime_root,
            runtime_root_arg=runtime_root_arg,
            goal_ref=goal_ref,
            delivery_workspace_path=delivery_workspace_path,
            settlement_identity=settlement_identity,
            native_task=native_host_runner is not None,
            replan_guard_scoped=replan_guard_scoped,
            replan_obligation_id=replan_obligation_id,
            task_lease_proof=lambda: task_lease_proof,
            task_lease_epoch=lambda: task_lease_epoch,
            operator_inbox_urgency_projector=operator_inbox_urgency_projector,
            require_effect_ref=require_effect_ref,
            append_settlement_event=append_settlement_event,
            run_once_module=_sys.modules[__name__],
        )

        dispatch_operation: str | None = None

        def current_launch_decision(current_registry: Path) -> Mapping[str, Any]:
            nonlocal prior_launch_decision
            # Native and stdio transports recheck the original work at launch.
            # A global route checks its source even if the mirror is unchanged.
            launch = current_turn_host_launch_decision(
                args, registry_path=current_registry, runtime_root=runtime_root,
                identity=settlement_identity,
                planned_effective_action=execution_context["effective_action"],
                planned_selected_work_basis=execution_context.get("selected_work_basis"),
                scheduler_execution_context=payload.get("scheduler_execution_context") or {},
                operator_inbox_urgency_projector=operator_inbox_urgency_projector,
                turn_start_hook_dispatch=turn_start_hook_dispatch, goal_ref=goal_ref,
                fresh_dispatch=dispatch_operation is not None,
                native_in_process_host=bool(
                    args.host == "oar" and native_host_runner is not None
                ),
            )
            if dispatch_operation is not None:
                current = launch["current"]
                recovery = current.get("unsettled_host_turn_recovery")
                if (current.get("effective_action") == EffectiveAction.UNSETTLED_HOST_TURN_RECOVERY.value
                        and isinstance(recovery, Mapping)):
                    prior_launch_decision = current
            return launch

        wiring = resolve_turn_execution_wiring(
            args=args,
            payload=payload,
            decision=decision,
            transaction=transaction,
            settlement_identity=settlement_identity,
            role_preview=role_preview,
            registry_path=registry_path,
            runtime_root=runtime_root,
            project=project,
            goal_ref=goal_ref,
            goal_admission=goal_admission,
            operator_environ=operator_environ,
            current_launch_decision=current_launch_decision,
            bind_heartbeat_settlement_receipt=bind_heartbeat_settlement_receipt,
            native_host_runner=native_host_runner,
            native_session_binding_resolver=native_session_binding_resolver,
            run_once_module=_sys.modules[__name__],
        )
        dispatch_operation = wiring.dispatch_operation

        from .turn_host_request import resolve_turn_argument_config

        resolved_exec_config = (
            dict(turn_execution_config)
            if isinstance(turn_execution_config, Mapping)
            else resolve_turn_argument_config(args, registry_path, decision)
        )
        effective_semantic_unit_fold = resolved_exec_config.get("semantic_unit_fold")
        effective_research_mode = resolved_exec_config.get("research_mode")

        execution_started = bool(args.execute)
        result = run_loopx_turn_once(
            payload,
            decision_capture_payload=decision,
            require_decision_capture=True,
            host_argv=raw_argv,
            host_adapter_request_schema=getattr(args, "host_adapter_request_schema", None),
            host_recovery=host_recovery,
            host_runner=wiring.host_runner,
            host_usage_readback=wiring.read_host_usage if wiring.observe_codex_usage else native_host_usage_readback,
            session_binding_resolver=wiring.session_binding_resolver,
            project=project,
            runtime_root=runtime_root,
            goal_id=args.goal_id,
            timeout_seconds=args.timeout_seconds,
            execute=bool(args.execute),
            retry_failed=bool(args.retry_failed_turn) and cli_start_replay is None,
            resume_existing_turn=(args.host == "generic-cli" or role_preview is not None)
            and bool(getattr(args, "resume_turn_key", None)),
            explicit_replay=bool(getattr(args, "resume_turn_key", None)),
            cli_start_replay=cli_start_replay,
            terminal_role_replay=terminal_role_replay,
            task_validator=task_validator,
            settlement_admission=wiring.settlement_admission,
            defer_progress_settlement=wiring.defer_progress_settlement,
            writeback=(
                codex_writeback
                if args.host == "codex-cli" or (native_host_runner is None and args.host in {"oar", "dsh"})
                else writeback
            )
            if args.execute else None,
            completion_writeback=completion_writeback if args.execute else None,
            completion_intent=completion_intent if args.execute else None,
            terminal_closeout=terminal_closeout if args.execute else None,
            spend=spend if args.execute else None,
            writeback_resolver=writeback_resolver if args.execute else None,
            spend_resolver=spend_resolver if args.execute else None,
            spend_confirmation_only=native_spend_confirmation_only,
            terminal_closeout_resolver=(
                terminal_closeout_resolver if args.execute else None
            ),
            scheduler=scheduler if args.execute else None,
            post_settlement=(configured_post_settlement(
                payload, registry_path=registry_path, goal_id=args.goal_id, agent_id=args.agent_id,
                runtime_root=runtime_root, project=project, context_strategy_config=wiring.strategy_config,
                research_mode_config=(
                    effective_research_mode if isinstance(effective_research_mode, Mapping) else {}
                ),
            ) if args.execute else None),
            admit_start=wiring.admit_managed_start if args.execute else None,
            confirm_start=wiring.confirm_managed_start if args.execute else None,
            goal_admission=goal_admission,
            host_launch_guard=(partial(
                goal_admission.with_launch_decision(current_launch_decision).launch_lifetime,
                operation="turn_external_host_launch",
            ) if raw_argv is not None and goal_admission is not None else None),
            adopt_session_candidate=(partial(
                adopt_native_session_candidate, runtime_root, goal_admission=goal_admission, host=args.host,
            ) if args.host in {"codex-cli", "dsh"} else None),
            epoch_prefetch=resolved_exec_config.get("epoch_prefetch", getattr(args, "epoch_prefetch_json", None)),
            quiet_turn=wiring.quiet_turn_option,
            semantic_unit_fold=(
                effective_semantic_unit_fold
                if isinstance(effective_semantic_unit_fold, Mapping)
                else None
            ),
            host_input_renderer=resolve_host_input_renderer(args.host, options=vars(args)),
        )
        finalized = finalize_turn_run_once_result(
            result,
            args=args,
            payload=payload,
            transaction=transaction,
            registry_path=registry_path,
            runtime_root=runtime_root,
            runtime_root_arg=runtime_root_arg,
            settlement_identity=settlement_identity,
            selected_todo=selected_todo,
            goal_ref=goal_ref,
            wiring=wiring,
            writeback_abort_metadata=writeback_abort_metadata,
            run_once_module=_sys.modules[__name__],
        )
        if resolved_exec_config.get("active") is True and isinstance(finalized, dict):
            finalized["turn_execution_config"] = dict(resolved_exec_config["projection"])
        if args.execute and args.agent_id and isinstance(finalized, Mapping):
            from ..control_plane.turn_driver.session_recovery import observe_turn_executor_activity

            effects = finalized.get("effects")
            host_invoked = isinstance(effects, Mapping) and effects.get("host_invoked") is True
            committed = finalized.get("status") == "committed"
            replan_settled = committed and (
                bool(settlement_identity.replan_obligation_id)
                or finalized.get("result_kind") == "replan_required"
            )
            observe_turn_executor_activity(
                runtime_root,
                goal_id=args.goal_id,
                agent_id=args.agent_id,
                host=args.host,
                runtime_id=getattr(args, "oar_runtime", None),
                work_attempted=bool(host_invoked and selected_todo.get("todo_id")),
                turn_committed=committed,
                replan_committed=replan_settled,
            )
        return finalized
    except Exception as exc:  # noqa: BLE001 - CLI boundary renders typed JSON failure
        return build_turn_run_once_exception_payload(
            exc,
            args=args,
            payload=payload,
            runtime_root=runtime_root,
            execution_started=execution_started,
            prior_launch_decision=prior_launch_decision,
            writeback_abort_metadata=writeback_abort_metadata,
            run_once_module=_sys.modules[__name__],
        )


__all__ = [name for name in globals() if not name.startswith("_")] + list(_DSH_HOST_EXPORTS)
