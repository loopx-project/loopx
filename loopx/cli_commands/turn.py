from __future__ import annotations

import argparse
import shlex
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .turn_action_selection import NativeTaskSelector

from ..control_plane.effect_runtime import effect_runtime_request_scope
from ..control_plane.goals.first_party_host_admission import (
    FirstPartyHostGoalAdmission,
    capture_first_party_host_goal_ref,
)
from ..control_plane.operator_provider import operator_provider_environ
from ..hosts.capabilities import builtin_native_session_file
from ..control_plane.quota.effective_action import EffectiveAction
from ..control_plane.quota.turn_envelope import compose_turn_decision
from ..control_plane.runtime.runtime_projection_route import resolve_goal_command_source
from ..control_plane.runtime.status_projection_cache import (
    resolve_status_projection_cache_runtime_root,
)
from ..control_plane.turn_driver.journal_store import load_loopx_turn_resume_source
from ..control_plane.turn_driver import (
    build_loopx_turn_plan,
    resolve_turn_session_scope,
)
from .turn_dsh_options import validate_dsh_turn_options
from .turn_inspection import handle_turn_journal_inspection
from .turn_registration import register_turn_commands as register_turn_commands
from .turn_registration import turn_cli_execution_mode
from .turn_rendering import (
    attach_bound_turn_recovery_locator,
    build_turn_error_payload,
    project_turn_plan_inspection,
    render_loopx_turn_execution_markdown as _render_loopx_turn_execution_markdown,
    render_loopx_turn_plan_markdown as _render_loopx_turn_plan_markdown,
)
from .turn_selection import (
    managed_executor_cli_binding,
    resolve_turn_resume_session_binding,
)

PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]],
    None,
]
FormatSelector = Callable[..., str]


def handle_turn_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
    output_format: FormatSelector,
    print_payload: PrintPayload,
    native_host_runner: Callable[..., dict[str, Any]] | None = None,
    native_session_binding_resolver: Callable[[Mapping[str, Any]], dict[str, Any]] | None = None,
    native_host_usage_readback: Callable[[], Mapping[str, Any] | None] | None = None,
    native_task_selector: NativeTaskSelector | None = None,
    native_execution_preparer: Callable[[Mapping[str, Any]], str | None] | None = None,
    native_completion_lease_resolver: Callable[[], Mapping[str, Any]] | None = None,
    native_spend_confirmation_only: bool = False,
    native_task_validator: Callable[[Mapping[str, Any], Mapping[str, Any]], Mapping[str, Any]] | None = None,
    native_operator_inbox_urgency_projector: Callable[..., dict[str, Any]] | None = None,
) -> int | None:
    if args.command != "turn":
        return None
    with effect_runtime_request_scope():
        return _handle_turn_command_scoped(
            args,
            registry_path=registry_path,
            runtime_root_arg=runtime_root_arg,
            output_format=output_format,
            print_payload=print_payload,
            native_host_runner=native_host_runner,
            native_session_binding_resolver=native_session_binding_resolver,
            native_host_usage_readback=native_host_usage_readback,
            native_task_selector=native_task_selector,
            native_execution_preparer=native_execution_preparer,
            native_completion_lease_resolver=native_completion_lease_resolver,
            native_spend_confirmation_only=native_spend_confirmation_only,
            native_task_validator=native_task_validator,
            native_operator_inbox_urgency_projector=native_operator_inbox_urgency_projector,
        )


def _handle_turn_command_scoped(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
    output_format: FormatSelector,
    print_payload: PrintPayload,
    native_host_runner: Callable[..., dict[str, Any]] | None = None,
    native_session_binding_resolver: Callable[[Mapping[str, Any]], dict[str, Any]] | None = None,
    native_host_usage_readback: Callable[[], Mapping[str, Any] | None] | None = None,
    native_task_selector: NativeTaskSelector | None = None,
    native_execution_preparer: Callable[[Mapping[str, Any]], str | None] | None = None,
    native_completion_lease_resolver: Callable[[], Mapping[str, Any]] | None = None,
    native_spend_confirmation_only: bool = False,
    native_task_validator: Callable[[Mapping[str, Any], Mapping[str, Any]], Mapping[str, Any]] | None = None,
    native_operator_inbox_urgency_projector: Callable[..., dict[str, Any]] | None = None,
) -> int | None:
    if args.turn_command == "submit-controller-input":
        from .turn_controller_input import handle_controller_input

        return handle_controller_input(
            args, registry_path=registry_path, runtime_root_arg=runtime_root_arg,
            output_format=output_format, print_payload=print_payload,
        )
    inspection_result = handle_turn_journal_inspection(
        args,
        registry_path=registry_path,
        runtime_root_arg=runtime_root_arg,
        output_format=output_format,
        print_payload=print_payload,
    )
    if inspection_result is not None:
        return inspection_result
    if args.turn_command == "managed-step":
        from .turn_managed_step import handle_turn_managed_step

        return handle_turn_managed_step(
            args, registry_path=registry_path, runtime_root_arg=runtime_root_arg,
            output_format=output_format, print_payload=print_payload,
        )
    payload: dict[str, Any] = {}
    role_launch_fingerprint = None
    turn_start_hook_dispatch: dict[str, Any] = {}
    preparation_state_written: bool | None = False

    def project_preparation_effects(value: dict[str, Any]) -> None:
        if choice := getattr(args, "_agent_choice", None):
            choice.project(value)
        effects = value.setdefault("effects", {})
        if preparation_state_written is not False and effects.get("state_written") is not True:
            effects["state_written"] = preparation_state_written
    try:
        host_recovery = None
        recovery_command = getattr(args, "host_recovery_command_json", None)
        if recovery_command is not None:
            from ..control_plane.turn_driver.host_recovery import GenericHostRecoveryDescriptor
            if args.host not in {"generic-cli", "codex-cli"} or not getattr(args, "validation_command_json", None):
                raise ValueError("--host-recovery-command-json requires generic-cli or codex-cli with --validation-command-json")
            host_recovery = GenericHostRecoveryDescriptor.parse(
                recovery_command, validator=args.validation_command_json if args.host == "codex-cli" else None,
            )
        args.execution_mode = turn_cli_execution_mode(args.host, args.execution_mode)
        if args.host == "oar":
            from ..control_plane.turn_driver.oar_turn_host import normalize_oar_turn_runtime_id

            args.oar_runtime = normalize_oar_turn_runtime_id(getattr(args, "oar_runtime", None))
        if (native_host_runner is not None or native_session_binding_resolver is not None) and (
            args.host not in {"codex-app-server", "oar"}
            or native_host_runner is None
            or native_session_binding_resolver is None
        ):
            raise ValueError("an app-server Turn requires its original host connection and session resolver")
        cli_oar_runtime = args.oar_runtime if args.host == "oar" and native_host_runner is None else None
        if native_spend_confirmation_only and (native_host_runner is None or not args.execute
                                               or not getattr(args, "resume_turn_key", None)):
            raise ValueError("quota confirmation requires the original native Turn")
        if native_completion_lease_resolver is not None and native_host_runner is None:
            raise ValueError("a native completion lease requires its original host connection")
        if native_host_usage_readback is not None and native_host_runner is None:
            raise ValueError("a native usage readback requires its original host connection")
        if native_task_selector is not None and (native_host_runner is None or native_task_validator is None):
            raise ValueError("native task selection requires the original host and task validator")
        if native_task_validator is not None and native_host_runner is None:
            raise ValueError("a native task validator requires its original host connection")
        if native_execution_preparer is not None and native_host_runner is None:
            raise ValueError("native task preparation requires its original host connection")
        registry_path, runtime_root_arg = resolve_goal_command_source(
            registry_path, runtime_root_arg, args.goal_id,
        )
        runtime_root = resolve_status_projection_cache_runtime_root(
            registry_path=registry_path,
            runtime_root_override=runtime_root_arg,
        )
        from .turn_cadence import managed_cadence_start, managed_start_requests, uses_effect_bound_start_identity

        preparation_admission: dict[str, Any] | None = None
        execution_preparer = native_execution_preparer
        preparation_error = "native task preparation did not make the same Todo ready"
        if (
            execution_preparer is None
            and args.turn_command == "run-once"
            and bool(getattr(args, "execute", False))
            and uses_effect_bound_start_identity(
                args.host,
                getattr(args, "host_adapter_request_schema", None),
                getattr(args, "validation_command_json", None),
                native_in_process=native_host_runner is not None,
            )
        ):
            from ..control_plane.turn_driver.codex_execution_preparation import (
                builtin_execution_preparation_claim,
                unconsumed_preparation_refusal,
            )

            from .turn_host_request import prepare_turn_host_arguments
            from ..control_plane.turn_driver.command_validation import (
                build_loopx_turn_command_validator, normalize_host_argv,
            )

            project_cwd = Path(args.project).expanduser().resolve()

            def admit_preparation(identity):
                nonlocal preparation_admission
                _, raw_argv, _ = prepare_turn_host_arguments(
                    args, native_host_runner=None, native_session_binding_resolver=None,
                    native_task_validator=None, validator_builder=build_loopx_turn_command_validator,
                )
                if raw_argv is not None:
                    normalize_host_argv(raw_argv)
                args.turn_instance_id = identity.turn_instance_id
                cadence = managed_cadence_start(
                    runtime_root=runtime_root, goal_id=args.goal_id, agent_id=args.agent_id,
                    automation_id=args.automation_id, manual_reason=args.manual_interval_bypass_reason,
                    **managed_start_requests(args, identity),
                )
                preparation_admission = cadence.admit({"attempt": 1})
                return preparation_admission.get("admitted") is True

            def record_claim(receipt: Mapping[str, Any]) -> None:
                nonlocal preparation_state_written
                # Echo the canonical mutation receipt. A missing/unchanged
                # claim field cannot prove the earlier binding wrote nothing.
                preparation_state_written = True if receipt.get("changed") is True else None

            preparation_error = "execution preparation did not make the same Todo ready"

            def execution_preparer(decision: Mapping[str, Any]) -> str | None:
                prepared_todo = builtin_execution_preparation_claim(
                    decision,
                    agent_id=args.agent_id,
                    registry_path=registry_path.expanduser().resolve(),
                    runtime_root=runtime_root.resolve(),
                    cwd=project_cwd,
                    turn_instance_id=args.turn_instance_id,
                    goal_ref=goal_ref,
                    admit_start=admit_preparation,
                    on_claim=record_claim,
                )
                if prepared_todo is None and preparation_admission is None:
                    refusal = unconsumed_preparation_refusal(
                        decision, goal_id=args.goal_id, agent_id=args.agent_id,
                    )
                    if refusal is not None:
                        raise refusal
                return prepared_todo

        goal_ref = capture_first_party_host_goal_ref(registry_path=registry_path, goal_id=args.goal_id)
        resume_instance = getattr(args, "resume_turn_instance_id", None)
        if getattr(args, "codex_controller_worker_preview", None) is None:
            if args.iteration_context is None:
                args.iteration_context = "resume"
        elif not args.resume_turn_key and resume_instance is None:
            from .turn_host_request import codex_role_iteration_context

            args.iteration_context = codex_role_iteration_context(
                args.iteration_context, args.codex_controller_worker_continue_from,
            )
        cli_start_sha256 = None
        cli_start_replay = None
        if (args.turn_command == "run-once" and args.execute and args.turn_instance_id
                and not args.resume_turn_key and resume_instance is None and native_host_runner is None):
            from .turn_replay import read_cli_start_replay

            cli_start_sha256, cli_start_replay = read_cli_start_replay(
                args, runtime_root=runtime_root, goal_ref=goal_ref,
            )
            if cli_start_replay is not None:
                args.resume_turn_key = cli_start_replay.turn_key
                args.turn_instance_id = None
        if resume_instance is not None:
            from ..control_plane.turn_driver.journal_store import find_loopx_turn_key_by_instance

            # Resolve before work selection, delegation and start hooks. All
            # admission and recovery decisions then use the recorded plan.
            args.resume_turn_key = find_loopx_turn_key_by_instance(
                runtime_root, goal_id=args.goal_id, agent_id=args.agent_id,
                turn_instance_id=resume_instance,
            )
            if args.resume_turn_key is None:
                raise ValueError("No confirmed journal for the original Turn instance; reconcile before retrying")
        if cli_start_replay is None and getattr(args, "todo_id", None) is not None and (
            getattr(args, "resume_turn_key", None)
            or any(getattr(args, key, None) for key in ("resume_goal_id", "resume_agent_id", "resume_todo_id"))
        ):
            raise ValueError("--todo-id selects fresh work and cannot retarget a resumed Turn or session")
        expected_role_launch = getattr(args, "expect_role_launch_fingerprint", None)
        if expected_role_launch is not None and (
            not getattr(args, "validation_from_task", False) or not args.execute
            or not args.turn_instance_id or getattr(args, "resume_turn_key", None)
        ):
            raise ValueError("role launch confirmation requires a new exact Turn with the original Task validator")
        if getattr(args, "validation_from_task", False) and not getattr(args, "resume_turn_key", None):
            from .turn_host_request import bind_role_task_validation

            bind_role_task_validation(args, registry_path=registry_path, runtime_root=runtime_root, todo_id=args.todo_id)
        if (
            getattr(args, "codex_controller_worker_preview", None) is not None
            and not getattr(args, "resume_turn_key", None)
        ):
            # A fresh request with a known incompatible policy must stop
            # before the start hooks, context freeze, or execution claim.
            from ..capabilities.context_strategy import resolve_context_strategy_config
            from ..control_plane.turn_driver.command_validation import CodexRoleValidatorUnavailable
            from .turn_host_request import (
                CodexRoleContextStrategyError,
                CodexRoleReviewChangedError,
                preflight_codex_role_launch,
                require_codex_role_preview_context_strategy,
            )

            try:
                require_codex_role_preview_context_strategy(resolve_context_strategy_config(
                    cli_mode=args.context_strategy_mode,
                    cli_json=args.context_strategy_json,
                    registry_path=registry_path,
                    goal_id=args.goal_id,
                ))
                if args.execute or getattr(args, "validation_from_task", False) and args.turn_instance_id:
                    role_launch_fingerprint = preflight_codex_role_launch(
                        args, registry_path=registry_path, runtime_root=runtime_root)
            except (CodexRoleContextStrategyError, CodexRoleValidatorUnavailable) as exc:
                if expected_role_launch is not None:
                    raise CodexRoleReviewChangedError(str(exc)) from exc
                raise
            if expected_role_launch is not None and expected_role_launch != role_launch_fingerprint:
                raise CodexRoleReviewChangedError("the reviewed role launch changed before execution")
        delegated_context = None
        turn_execution_config: dict[str, Any] | None = None
        if cli_start_replay is None and getattr(args, "delegation_context_json", None) is not None:
            if getattr(args, "resume_turn_key", None):
                raise ValueError("--delegation-context-json supplies fresh input; resume uses its original captured context")
            from ..control_plane.collaboration.delegation_context import delegated_turn_context

            delegated_context = delegated_turn_context(
                args.delegation_context_json, registry_path=registry_path, runtime_root=runtime_root,
                goal_id=args.goal_id, agent_id=args.agent_id, todo_id=getattr(args, "todo_id", None),
                turn_instance_id=args.turn_instance_id, workspace=Path(args.project),
                preview=not getattr(args, "execute", False),
            )
        goal_admission = FirstPartyHostGoalAdmission.for_plan(
            registry_path=registry_path,
            goal_id=args.goal_id,
            planned_goal_ref=goal_ref,
            # This caller retains only source-profile admission. Legacy Host
            # runners capture their launch witness when execution is requested;
            # inspecting a plan must not create their registry writer lock.
            capture_launch_authority=False,
        )
        strict_goal_admission = goal_admission if goal_admission.enabled else None
        if getattr(args, "codex_operation_tools", False) and args.host != "codex-cli":
            raise ValueError("--codex-operation-tools requires the codex-cli host")
        dsh_operation_module, builtin_dsh_session = validate_dsh_turn_options(args)
        operation_tools = bool(getattr(args, "codex_operation_tools", False) or dsh_operation_module)
        request_file = getattr(args, "operation_request_file", None)
        request_sha256 = getattr(args, "operation_request_sha256", None)
        if request_file is not None or request_sha256 is not None:
            if not operation_tools:
                raise ValueError("--operation-request-file requires an owned operation transport")
            from ..control_plane.turn_driver.operation_requests import operation_request_source

            operation_request_source(
                Path(request_file) if request_file is not None else None, request_sha256,
            )
        if getattr(args, "codex_confirmed_operation_id", None) and not operation_tools:
            raise ValueError(
                "confirmed operation continuation requires the owned operation transport"
            )
        if (
            getattr(args, "codex_operation_source_route_json", None) is not None
            and not operation_tools
        ):
            raise ValueError(
                "--operation-source-route-json requires --codex-operation-tools for codex-cli or --dsh-operation-module for dsh"
            )
        decision: dict[str, Any] | None = None
        recorded_execution_context = None
        terminal_role_replay = False
        # A resumed Turn already chose its transaction. New work and context
        # belong to the next Turn, not to recovery of this journal.
        if args.turn_command == "run-once" and args.resume_turn_key:
            resume_requested, _session_binding = resolve_turn_resume_session_binding(args)
            if args.turn_instance_id:
                raise ValueError(
                    "--resume-turn-key cannot be combined with --turn-instance-id"
                )
            if resume_requested and cli_start_replay is None:
                raise ValueError(
                    "--resume-turn-key cannot be combined with host session identity flags"
                )
            payload, recorded_execution_context = load_loopx_turn_resume_source(
                runtime_root, goal_id=args.goal_id, turn_key=args.resume_turn_key,
                agent_id=args.agent_id, prepare_execution=bool(args.execute),
            )
            if cli_start_replay is not None:
                cli_start_replay.require_plan(payload)
            if getattr(args, "validation_from_task", False):
                from .turn_host_request import bind_role_task_validation

                if (args.execute and args.host == "codex-cli" and not args.retry_failed_turn
                        and args.codex_controller_worker_preview is not None
                        and payload["host"].get("codex_role_preview")):
                    from ..control_plane.turn_driver.recovery import inspect_loopx_turn_journal

                    inspection = inspect_loopx_turn_journal(runtime_root, goal_id=args.goal_id,
                        agent_id=args.agent_id, turn_key=args.resume_turn_key)
                    recovery = inspection["recovery_decision"]
                    terminal_role_replay = (
                        isinstance(recovery, Mapping)
                        and recovery.get("action") == "return_existing"
                        and recovery.get("reason") == "terminal_result_retained"
                    )
                if not terminal_role_replay:
                    if recorded_execution_context is None:
                        from ..control_plane.turn_driver.driver import read_turn_execution_context

                        recorded_execution_context = read_turn_execution_context(payload)
                    bind_role_task_validation(args, registry_path=registry_path, runtime_root=runtime_root,
                        todo_id=recorded_execution_context["selected_todo"].get("todo_id"))
            goal_admission = FirstPartyHostGoalAdmission.for_plan(
                registry_path=registry_path,
                goal_id=args.goal_id,
                planned_goal_ref=payload.get("goal_ref"),
                capture_launch_authority=False,
            )
            strict_goal_admission = goal_admission if goal_admission.enabled else None
            if strict_goal_admission is not None:
                strict_goal_admission.require_current()
            resumed_goal_ref = payload.get("goal_ref")
            goal_ref = (
                dict(resumed_goal_ref)
                if isinstance(resumed_goal_ref, Mapping)
                else None
            )
            from .lark_inbox import build_lark_operator_inbox_urgency_projector

            operator_inbox_urgency_projector = (
                native_operator_inbox_urgency_projector
                if native_operator_inbox_urgency_projector is not None
                else build_lark_operator_inbox_urgency_projector(
                    runtime_root_arg=runtime_root,
                )
            )
            operator_environ = operator_provider_environ(bound_runtime_root=runtime_root)
        else:
            # Planning and dry-run execution inspect existing admitted intents.
            # Only an executing wake may sync inboxes or reserve a calendar window.
            turn_start_hook_dispatch = {}
            if args.turn_command == "run-once" and args.execute:
                from ..capabilities.periodic_report.runtime_hooks import extend_cadence_turn_start_dispatch
                from ..control_plane.turn_driver.replan_successor_publication import (
                    reconcile_settled_replan_successors,
                )
                from .lark_inbox import dispatch_goal_lark_turn_start_hooks

                reconcile_settled_replan_successors(
                    registry_path=registry_path,
                    runtime_root=runtime_root,
                    runtime_root_arg=runtime_root_arg,
                    goal_id=args.goal_id,
                    agent_id=args.agent_id,
                    goal_ref=goal_ref,
                )
                turn_start_hook_dispatch = dispatch_goal_lark_turn_start_hooks(
                    registry_path=registry_path,
                    runtime_root_arg=runtime_root,
                    goal_id=args.goal_id,
                    agent_id=args.agent_id,
                )
                turn_start_hook_dispatch = extend_cadence_turn_start_dispatch(
                    turn_start_hook_dispatch, registry_path=registry_path, runtime_root=runtime_root,
                    goal_id=args.goal_id, agent_id=args.agent_id)
                from ..capabilities.turn_start import (
                    extend_turn_start_dispatch as extend_registered_capabilities,
                )

                turn_start_hook_dispatch = extend_registered_capabilities(
                    turn_start_hook_dispatch,
                    registry_path=registry_path,
                    runtime_root=runtime_root,
                    goal_id=args.goal_id,
                    agent_id=args.agent_id,
                    available=args.available_capabilities,
                )
                if native_host_runner is None and args.agent_id and getattr(args, "session_scope", None) == "agent":
                    from ..control_plane.turn_driver.session_recovery import ensure_turn_executor_continuity

                    ensure_turn_executor_continuity(
                        runtime_root,
                        goal_id=args.goal_id,
                        agent_id=args.agent_id,
                        host=args.host,
                        runtime_id=getattr(args, "oar_runtime", None),
                    )

            from ..capabilities.turn_start import observe_agent_turn_context

            # Narrowly delegated work receives context from its original request.
            turn_start_hook_dispatch = observe_agent_turn_context(
                turn_start_hook_dispatch, registry_path=registry_path, runtime_root=runtime_root,
                goal_id=args.goal_id, agent_id=args.agent_id, read_inbox=not delegated_context,
            )
            if delegated_context:
                # Invocation material shares normal capture/delivery. It is not a
                # capability observation, another decision or a new read command.
                for key in ("required_reads", "contexts"):
                    turn_start_hook_dispatch[key] = [*turn_start_hook_dispatch.get(key, []),
                                                     *delegated_context[key]]
            # `run-once` and `managed-step` must resolve the same governing decision
            # from the same live status, scheduler context and capability hooks, so
            # this Turn takes all of them -- and its later settle-against inputs --
            # from the shared decision owner instead of rebuilding them per command.
            from ..capabilities.explore.turn_context import turn_context_projector

            def read_decision_owner():
                from .turn_decision import build_fresh_turn_decision_owner

                return build_fresh_turn_decision_owner(
                    args,
                    registry_path=registry_path,
                    runtime_root=runtime_root,
                    runtime_root_arg=runtime_root_arg,
                    turn_start_hook_dispatch=turn_start_hook_dispatch,
                    turn_context_projector=turn_context_projector(
                        registry_path=registry_path,
                        runtime_root=runtime_root,
                        goal_id=args.goal_id,
                        agent_id=args.agent_id,
                        todo_id=getattr(args, "todo_id", None),
                    ),
                    goal_ref=goal_ref,
                    request_subject=delegated_context.get("request_subject") if delegated_context else None,
                    operator_inbox_urgency_projector=native_operator_inbox_urgency_projector,
                    automatic_todo_ids=native_task_selector.automatic_ids if native_task_selector else (),
                )

            from .turn_action_selection import resolve_fresh_turn
            from ..control_plane.runtime.run_index_source import turn_history_scope

            with turn_history_scope():
                decision_owner, fresh = resolve_fresh_turn(
                    args, read_owner=read_decision_owner, registry_path=registry_path,
                    runtime_root=runtime_root, goal_ref=goal_ref, native_selector=native_task_selector,
                )
                if (args.turn_command == "run-once" and args.execute
                        and fresh.get("effective_action") == EffectiveAction.AGENT_WORKSPACE_REPAIR.value):
                    # A fresh repair is an instruction to the controller. No
                    # transaction exists yet, so never advertise a journal replay.
                    from .turn_decision import TurnQuotaDecisionError

                    raise TurnQuotaDecisionError({"error_code": fresh["effective_action"],
                        "reason": "Select a matching independent workspace and recheck admission before execution."})
                operator_inbox_urgency_projector = decision_owner.operator_inbox_urgency_projector
                scheduler_context = decision_owner.scheduler_execution_context
                decision = compose_turn_decision(fresh, scheduler_execution_context=scheduler_context)
                resume_requested, session_binding = resolve_turn_resume_session_binding(args)
                if execution_preparer is not None and args.turn_command == "run-once" and args.execute:
                    prepared_todo = execution_preparer(decision)
                    if preparation_admission is not None and preparation_admission.get("admitted") is not True:
                        from ..control_plane.turn_driver.execution_readback import execution_payload
                        waiting_plan = build_loopx_turn_plan(
                            decision, host=args.host, execution_mode=args.execution_mode,
                            scheduler_owner=args.scheduler_owner, session_binding=session_binding,
                            turn_instance_id=args.turn_instance_id, iteration_context_policy=args.iteration_context,
                            session_scope=args.session_scope, goal_ref=goal_ref,
                        )
                        waiting = execution_payload(
                            waiting_plan, {"status": "interval_wait", "host": waiting_plan["host"],
                                "completed_phases": [], "reason": preparation_admission.get("reason"),
                                "admission": preparation_admission},
                            execute=True, replayed=False, effects=waiting_plan["effects"],
                        )
                        print_payload(waiting, output_format(args), _render_loopx_turn_execution_markdown)
                        return 1
                    if prepared_todo is not None:
                        # Host preparation changes canonical lease state. Plan and
                        # settle against a fresh read of the same Turn and Todo.
                        decision_owner = read_decision_owner()
                        operator_inbox_urgency_projector = decision_owner.operator_inbox_urgency_projector
                        scheduler_context = decision_owner.scheduler_execution_context
                        decision = compose_turn_decision(decision_owner.resolve(), scheduler_execution_context=scheduler_context)
                        preparation = decision.get("execution_preparation") or {}
                        if (preparation.get("state") != "ready" or preparation.get("todo_id") != prepared_todo
                                or (decision.get("selected_todo") or {}).get("todo_id") != prepared_todo
                                or decision.get("normal_delivery_allowed") is not True):
                            raise ValueError(preparation_error)
            if (
                args.turn_command == "run-once"
                and args.execute
                and getattr(args, "turn_instance_id", None)
                and not getattr(args, "resume_turn_key", None)
                and decision.get("effective_action") == EffectiveAction.UNSETTLED_HOST_TURN_RECOVERY.value
            ):
                from ..turn_identity import normalize_turn_instance_id

                exact_instance_id = normalize_turn_instance_id(args.turn_instance_id)
                recovery = decision.get("unsettled_host_turn_recovery")
                progress = decision.get("settlement_progress")
                if (
                    exact_instance_id is not None
                    and isinstance(recovery, Mapping)
                    and recovery.get("scope") == "current_turn"
                    and recovery.get("turn_instance_id") == exact_instance_id
                    and isinstance(progress, Mapping)
                    and progress.get("state") == "settled"
                ):
                    # Refuse before building a fresh execution plan. Keep the
                    # canonical receipt recovery action and only advertise a
                    # replay key after checking the original Todo/Goal binding.
                    payload = build_turn_error_payload(
                        payload, ValueError("This Turn is already settled; recover its original receipt before new work"),
                        turn_command="run-once", prior_decision=decision,
                    )
                    attach_bound_turn_recovery_locator(
                        payload, runtime_root=runtime_root, goal_id=args.goal_id, agent_id=args.agent_id,
                        turn_instance_id=exact_instance_id, goal_ref=goal_ref,
                    )
                    from ..capabilities.turn_start import attach_turn_start_effects

                    attach_turn_start_effects(payload, turn_start_hook_dispatch)
                    project_preparation_effects(payload)
                    print_payload(payload, output_format(args), _render_loopx_turn_execution_markdown)
                    return 1
            # Operation-equipped app-server sessions retain their Todo-bound
            # approval/handoff contract; this option controls exec conversation reuse.
            native_in_process_oar = bool(
                args.host == "oar" and native_host_runner is not None
            )
            session_scope = resolve_turn_session_scope(
                host=args.host,
                requested_session_scope=args.session_scope,
                codex_operation_tools=bool(getattr(args, "codex_operation_tools", False)),
                dsh_operation_module=dsh_operation_module,
                dsh_runner=getattr(args, "dsh_runner", None),
                delegated_request=bool(
                    delegated_context and delegated_context.get("request_subject") is not None
                ),
                decision=decision,
                native_in_process_host=native_in_process_oar,
            )
            from .turn_host_request import resolve_turn_plan_configs

            strategy_config, turn_execution_config = resolve_turn_plan_configs(args, registry_path, decision)
            selected_todo_id = str((decision.get("selected_todo") or {}).get("todo_id") or "")
            effective_iteration_context = args.iteration_context
            _staged_handoff: dict[str, Any] | None = None
            if strategy_config.get("mode") == "auto":
                from ..capabilities.context_strategy import prepare_planned_iteration_context_for_strategy

                effective_iteration_context, _staged_handoff = prepare_planned_iteration_context_for_strategy(
                    runtime_root=runtime_root,
                    goal_id=args.goal_id,
                    agent_id=args.agent_id,
                    todo_id=selected_todo_id,
                    host=args.host,
                    requested_iteration_context=args.iteration_context,
                    session_scope=session_scope,
                    strategy_config=strategy_config,
                    resume_requested=resume_requested,
                    resume_turn_key=getattr(args, "resume_turn_key", None),
                    persist_backup=False,
                )
            _research_fork_pending: dict[str, Any] | None = None
            if turn_execution_config.get("research_mode_enabled") is True:
                from ..capabilities.explore.turn_research_hooks import (
                    prepare_planned_iteration_context_for_research_mode,
                )

                effective_iteration_context, _research_fork_pending = prepare_planned_iteration_context_for_research_mode(
                    runtime_root=runtime_root,
                    goal_id=args.goal_id,
                    agent_id=args.agent_id,
                    requested_iteration_context=effective_iteration_context,
                    research_mode_config=turn_execution_config.get("research_mode"),
                    resume_requested=resume_requested,
                    resume_turn_key=getattr(args, "resume_turn_key", None),
                )

            inspect_codex_binding = (
                args.turn_command == "plan"
                and args.include_transaction_detail
                and args.host == "codex-cli"
                and decision.get("normal_delivery_allowed") is True
            )

            def _resolve_plan_for_iteration_context(iter_ctx: str) -> dict[str, Any]:
                resolved_binding = session_binding
                if native_session_binding_resolver is not None:
                    resolved_binding = native_session_binding_resolver(decision)
                if (args.host == "oar" and native_session_binding_resolver is None and not resume_requested
                        and not getattr(args, "resume_turn_key", None) and iter_ctx != "fresh"
                        and (decision.get("selected_todo") or session_scope == "agent")
                        and decision.get("effective_action") != EffectiveAction.GOVERNED_CAPABILITY_INTENT.value):
                    from ..control_plane.turn_driver.oar_turn_host import oar_turn_session_binding

                    resolved_binding = oar_turn_session_binding(
                        runtime_root, runtime_id=args.oar_runtime, work_contract=decision,
                        goal_admission=strict_goal_admission, session_scope=session_scope,
                        read_only=args.turn_command == "plan",
                    )
                if (
                    (
                        inspect_codex_binding
                        or (args.turn_command == "run-once" and (args.host == "codex-cli" or dsh_operation_module))
                        or (builtin_dsh_session and (decision.get("selected_todo") or session_scope == "agent"))
                    )
                    and not resume_requested
                    and not getattr(args, "resume_turn_key", None)
                    and iter_ctx != "fresh"
                    and decision.get("effective_action") != EffectiveAction.GOVERNED_CAPABILITY_INTENT.value
                ):
                    from ..control_plane.turn_driver.codex_cli import codex_cli_session_binding

                    resolved_binding = codex_cli_session_binding(
                        runtime_root, work_contract=decision,
                        goal_admission=strict_goal_admission,
                        session_scope=session_scope, host=args.host,
                        session_file=builtin_native_session_file(
                            args.host, managed_operation=bool(dsh_operation_module),
                        ),
                        read_only=inspect_codex_binding,
                    )
                return build_loopx_turn_plan(
                    decision,
                    host=args.host,
                    execution_mode=args.execution_mode,
                    scheduler_owner=args.scheduler_owner,
                    session_binding=resolved_binding,
                    turn_instance_id=args.turn_instance_id,
                    iteration_context_policy=iter_ctx,
                    session_scope=session_scope,
                    goal_ref=goal_ref,
                    inspect_material=args.turn_command == "plan",
                    inspect_plan=(args.turn_command == "plan" and not args.include_transaction_detail
                                  and output_format(args) == "json"),
                    **({"native_in_process_host": True} if native_in_process_oar else {}),
                )

            payload = _resolve_plan_for_iteration_context(effective_iteration_context)
            auto_epoch_reset_candidate = bool(
                args.turn_command == "run-once"
                and getattr(args, "execute", False)
                and _staged_handoff is not None
                and _research_fork_pending is None
                and args.iteration_context == "resume"
                and effective_iteration_context == "fresh"
            )
            # Resolve machine authentication once for the readback and host launch.
            operator_environ = operator_provider_environ(bound_runtime_root=runtime_root)

            def _bind_plan_runtime_metadata(target_payload: dict[str, Any]) -> None:
                if cli_oar_runtime is not None:
                    target_payload["oar_runtime"] = cli_oar_runtime
                if cli_start_sha256 is not None:
                    target_payload["cli_start_sha256"] = cli_start_sha256
                if delegated_context is not None and (
                    getattr(args, "execute", False) or delegated_context.get("request_subject") is not None
                ):
                    import json
                    # Private operation metadata stays outside model input. A resumed
                    # Turn keeps this locator and its original captured request.
                    target_payload["delegation_operation_locator"] = json.loads(args.delegation_context_json)
                target_payload["managed_executor"] = managed_executor_cli_binding(args, environ=operator_environ)
                if turn_execution_config.get("active") is True:
                    target_payload["turn_execution_config"] = dict(turn_execution_config["projection"])

            _bind_plan_runtime_metadata(payload)
            if (
                args.turn_command == "run-once"
                and args.execute
                and (payload.get("route") or {}).get("would_invoke_host") is True
            ):
                transaction = payload.get("transaction")
                transaction = transaction if isinstance(transaction, Mapping) else {}
                turn_instance_id = str(
                    transaction.get("turn_instance_id")
                    or transaction.get("turn_key")
                    or ""
                )
                from ..capabilities.turn_context import attach_turn_context

                attach_turn_context(
                    payload, registry_path=registry_path, goal_id=args.goal_id,
                    agent_id=args.agent_id, decision=decision, turn_instance_id=turn_instance_id,
                    runtime_root=runtime_root,
                    context_strategy_config={
                        **strategy_config,
                        "finalize_auto_epoch_reset": auto_epoch_reset_candidate,
                    },
                    research_mode_config=turn_execution_config.get("research_mode") or {},
                )
                cs_readback = (
                    payload.get("context_strategy_state")
                    if isinstance(payload.get("context_strategy_state"), Mapping)
                    else {}
                )
                if auto_epoch_reset_candidate and cs_readback.get("handoff_delivered") is not True:
                    # Final source validation rejected the staged EpochReset at context freeze;
                    # fall back to the caller's requested `resume` session so we never start
                    # an empty fresh session without its handoff.
                    effective_iteration_context = args.iteration_context
                    payload = _resolve_plan_for_iteration_context(effective_iteration_context)
                    _bind_plan_runtime_metadata(payload)
                    if (payload.get("route") or {}).get("would_invoke_host") is True:
                        fallback_tx = (
                            payload.get("transaction")
                            if isinstance(payload.get("transaction"), Mapping)
                            else {}
                        )
                        fallback_instance_id = str(
                            fallback_tx.get("turn_instance_id")
                            or fallback_tx.get("turn_key")
                            or ""
                        )
                        attach_turn_context(
                            payload, registry_path=registry_path, goal_id=args.goal_id,
                            agent_id=args.agent_id, decision=decision,
                            turn_instance_id=fallback_instance_id,
                            runtime_root=runtime_root,
                            context_strategy_config={
                                **strategy_config,
                                "finalize_auto_epoch_reset": False,
                            },
                            research_mode_config=turn_execution_config.get("research_mode") or {},
                        )
            capability_action = payload.get("capability_action")
            if isinstance(capability_action, dict):
                # Bind the adapter handoff to this invocation, while leaving the
                # signed, provider-neutral intent untouched. This only projects
                # argv; the Turn driver never executes a projected shell string.
                intent = capability_action["intent"]
                command = shlex.split(intent["command"])
                capability_action["command_argv"] = [command[0], "--registry", str(registry_path),
                    "--runtime-root", str(runtime_root), *command[1:]]
                capability_action["command"] = shlex.join(capability_action["command_argv"])
        if args.turn_command == "plan":
            if not args.include_transaction_detail:
                # The current plan has one source, so inspection retains it.
                # Execution still requires its explicit surface, even if a
                # caller restores omitted session/transaction metadata.
                payload = dict(payload)
                payload["boundary"] = {**payload.get("boundary", {}), "inspection_only": True}
                payload.pop("session", None)
                payload.pop("transaction", None)
                boundary = payload.get("boundary")
                if isinstance(boundary, dict):
                    boundary.pop("opaque_session_handle_omitted", None)
                project_turn_plan_inspection(payload, runtime_root)
            else:
                from ..hosts.capabilities import get_host_capabilities

                descriptor = get_host_capabilities(args.host)
                if descriptor is not None:
                    payload["host"]["supported_capabilities"] = list(descriptor.supported_capabilities)
                # The typed settlement plan is used by validation and
                # execution, but is not part of the agent-facing CLI contract.
                transaction = payload.get("transaction")
                if isinstance(transaction, dict):
                    transaction.pop("settlement_plan", None)
        elif args.turn_command == "run-once":
            if payload.get("route", {}).get("kind") == "capability_action_required":
                # The normal host transaction forbids Core mutations. A
                # capability may prepare artifacts and require authored input;
                # never run its command as an arbitrary host/shell adapter.
                payload.update(mode="run_once", status="capability_action_required",
                               execute=bool(args.execute), executed=False)
                from ..capabilities.turn_start import attach_turn_start_effects
                attach_turn_start_effects(payload, turn_start_hook_dispatch)
                project_preparation_effects(payload)
                print_payload(payload, output_format(args), _render_loopx_turn_plan_markdown)
                return 0

            if (
                getattr(args, "host_hard_token_budget", None) is not None
                and not getattr(args, "spend_ceiling_guard", False)
            ):
                # A per-Turn token budget is only executable through the managed
                # spend-ceiling gate: without the gate nothing would carry the
                # bound to the Host, so the request would launch unbounded while
                # the command line promised a cap. Refuse before any launch.
                payload.update(
                    mode="run_once", status="spend_ceiling_unavailable",
                    execute=bool(args.execute), executed=False,
                    spend_ceiling={
                        "error": (
                            "--host-hard-token-budget requires --spend-ceiling-guard"
                        ),
                        "reason_code": "spend_ceiling_guard_required",
                    },
                )
                from ..capabilities.turn_start import attach_turn_start_effects

                attach_turn_start_effects(payload, turn_start_hook_dispatch)
                project_preparation_effects(payload)
                print_payload(
                    payload, output_format(args),
                    _render_loopx_turn_execution_markdown,
                )
                return 1

            spend_admission: dict[str, Any] | None = None
            spend_turn_instance_id = ""
            if (
                getattr(args, "spend_ceiling_guard", False)
                and args.execute
                and (payload.get("route") or {}).get("would_invoke_host") is True
            ):
                transaction = payload.get("transaction")
                transaction = transaction if isinstance(transaction, Mapping) else {}
                spend_turn_instance_id = str(
                    transaction.get("turn_instance_id")
                    or transaction.get("turn_key")
                    or ""
                )
                from .spend_ceiling_turn import (
                    admit_turn_spend,
                    estimate_from_args,
                    host_launch_bound_from_args,
                )

                try:
                    # The bound must be carried by the exact command this
                    # Turn launches, so take the same normalized argv the
                    # execution path will use before any admission write.
                    spend_host_argv: list[str] | None = None
                    spend_project = Path(args.project).expanduser().resolve()
                    if args.host == "generic-cli":
                        from .turn_host_request import prepare_turn_host_arguments
                        from ..control_plane.turn_driver.command_validation import (
                            build_loopx_turn_command_validator,
                            normalize_host_argv,
                        )

                        _, spend_raw_argv, _ = prepare_turn_host_arguments(
                            args,
                            native_host_runner=None,
                            native_session_binding_resolver=None,
                            native_task_validator=None,
                            validator_builder=build_loopx_turn_command_validator,
                        )
                        spend_host_argv = (
                            normalize_host_argv(spend_raw_argv)
                            if spend_raw_argv is not None else None
                        )
                    launch_bound = host_launch_bound_from_args(
                        args,
                        spend_turn_instance_id,
                        host_argv=spend_host_argv,
                        project_root=spend_project,
                    )
                    spend_admission = admit_turn_spend(
                        runtime_root=runtime_root,
                        goal_id=args.goal_id,
                        agent_id=args.agent_id,
                        turn_instance_id=spend_turn_instance_id,
                        launch_bound=launch_bound,
                        advisory_estimate=estimate_from_args(args),
                    )
                except (OSError, ValueError, RuntimeError) as exc:
                    from .host_bound_capability import (
                        HostBoundCapabilityUnavailable,
                    )

                    spend_error: dict[str, Any] = {"error": str(exc)}
                    if isinstance(exc, HostBoundCapabilityUnavailable):
                        # The typed reason the quota owner uses for a hard
                        # rule without a proof the selected Host can apply it.
                        spend_error["reason_code"] = "spend_launch_bound_unavailable"
                    payload.update(
                        mode="run_once", status="spend_ceiling_unavailable",
                        execute=bool(args.execute), executed=False,
                        spend_ceiling=spend_error,
                    )
                    from ..capabilities.turn_start import attach_turn_start_effects

                    attach_turn_start_effects(payload, turn_start_hook_dispatch)
                    project_preparation_effects(payload)
                    print_payload(
                        payload, output_format(args),
                        _render_loopx_turn_execution_markdown,
                    )
                    return 1
                if spend_admission.get("admitted") is not True:
                    payload.update(
                        mode="run_once", status="spend_ceiling_denied",
                        execute=bool(args.execute), executed=False,
                        spend_ceiling=spend_admission.get("decision") or {},
                    )
                    from ..capabilities.turn_start import attach_turn_start_effects

                    attach_turn_start_effects(payload, turn_start_hook_dispatch)
                    project_preparation_effects(payload)
                    print_payload(
                        payload, output_format(args),
                        _render_loopx_turn_execution_markdown,
                    )
                    return 1
                if launch_bound is not None:
                    # The Host launcher reads this exact bound back from the
                    # request it sends; admission holds against the same one.
                    # A denied or unavailable admission sends nothing, so the
                    # payload only carries a bound the Host will actually get.
                    payload["spend_launch_bound"] = dict(launch_bound)
                if spend_admission.get("reservation") is not None:
                    # A hold covers exactly one potentially chargeable launch.
                    # The quota owner hands out that permit atomically, so a
                    # retry after a lost Host readback reuses the history but
                    # cannot start a second process against the same hold.
                    from .spend_ceiling_turn import begin_turn_spend_launch

                    try:
                        launch_permit = begin_turn_spend_launch(
                            runtime_root=runtime_root,
                            goal_id=args.goal_id,
                            agent_id=args.agent_id,
                            turn_instance_id=spend_turn_instance_id,
                        )
                    except (OSError, ValueError, RuntimeError) as exc:
                        launch_permit = {
                            "allowed": False,
                            "reason_code": "spend_launch_already_issued",
                            "error": str(exc),
                        }
                    if launch_permit.get("allowed") is not True:
                        spend_error = {
                            "decision": "deny",
                            "reason_code": launch_permit.get("reason_code")
                            or "spend_launch_already_issued",
                            "reservation": launch_permit.get("reservation"),
                        }
                        if launch_permit.get("error"):
                            spend_error["error"] = launch_permit["error"]
                        payload.update(
                            mode="run_once", status="spend_ceiling_denied",
                            execute=bool(args.execute), executed=False,
                            spend_ceiling=spend_error,
                        )
                        from ..capabilities.turn_start import attach_turn_start_effects

                        attach_turn_start_effects(payload, turn_start_hook_dispatch)
                        project_preparation_effects(payload)
                        print_payload(
                            payload, output_format(args),
                            _render_loopx_turn_execution_markdown,
                        )
                        return 1

            from .turn_run_once import execute_turn_run_once

            payload = execute_turn_run_once(
                args,
                payload=payload,
                decision=decision,
                registry_path=registry_path,
                runtime_root=runtime_root,
                runtime_root_arg=runtime_root_arg,
                goal_ref=goal_ref,
                goal_admission=strict_goal_admission,
                operator_environ=operator_environ,
                operator_inbox_urgency_projector=operator_inbox_urgency_projector,
                turn_start_hook_dispatch=turn_start_hook_dispatch,
                native_host_runner=native_host_runner,
                native_session_binding_resolver=native_session_binding_resolver,
                native_host_usage_readback=native_host_usage_readback,
                native_completion_lease_resolver=native_completion_lease_resolver,
                native_spend_confirmation_only=native_spend_confirmation_only,
                recorded_execution_context=recorded_execution_context,
                native_task_validator=native_task_validator,
                cli_start_replay=cli_start_replay,
                turn_execution_config=turn_execution_config,
                terminal_role_replay=terminal_role_replay,
                host_recovery=host_recovery,
            )
            if payload.get("status") == "preview" and role_launch_fingerprint is not None:
                payload["role_launch_fingerprint"] = role_launch_fingerprint
            if spend_admission is not None and spend_admission.get("admitted") is True:
                from .spend_ceiling_turn import (
                    host_started_from_payload,
                    settle_or_release_turn_spend,
                )

                try:
                    settlement = settle_or_release_turn_spend(
                        runtime_root=runtime_root,
                        goal_id=args.goal_id,
                        agent_id=args.agent_id,
                        turn_instance_id=spend_turn_instance_id,
                        host_started=host_started_from_payload(payload),
                        # The Host result can fail validation for other
                        # reasons, so the executor publishes the bound
                        # readback outcome as its own typed fact. Only an
                        # explicit ``accepted`` settles a bounded launch here:
                        # a rejected echo, a missing field (a crashed or
                        # truncated Host result) and an ambiguous attempt all
                        # leave the hold in place instead of freeing headroom
                        # the launch never proved bounded.
                        bound_readback_confirmed=(
                            launch_bound is None
                            or payload.get("spend_launch_bound_readback") == "accepted"
                        ),
                    )
                except (OSError, ValueError, RuntimeError) as exc:
                    settlement = {"settled": False, "error": str(exc)}
                if settlement is not None:
                    payload["spend_ceiling_settlement"] = settlement
        else:
            raise ValueError("turn requires the `plan` or `run-once` subcommand")
    except Exception as exc:  # noqa: BLE001 - CLI boundary renders typed JSON failure
        from ..usage_ping import capture_failure

        capture_failure(exc)
        payload = build_turn_error_payload(
            payload, exc, turn_command=args.turn_command,
        )
    from ..capabilities.turn_start import attach_turn_start_effects
    attach_turn_start_effects(payload, turn_start_hook_dispatch)
    project_preparation_effects(payload)
    renderer = (
        _render_loopx_turn_execution_markdown
        if args.turn_command == "run-once"
        else lambda value: _render_loopx_turn_plan_markdown(
            value, include_transaction_detail=args.include_transaction_detail,
        )
    )
    print_payload(payload, output_format(args), renderer)
    return 0 if payload.get("ok") else 1
