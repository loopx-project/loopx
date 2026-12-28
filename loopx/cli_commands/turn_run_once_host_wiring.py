from __future__ import annotations

import argparse
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from functools import cache, partial
from pathlib import Path
from typing import Any, cast

from ..capabilities.context_strategy import resolve_context_strategy_config
from ..control_plane.agents.workspace_guard import capture_delivery_workspace
from ..control_plane.goals.first_party_host_admission import (
    FirstPartyHostGoalAdmission,
    FirstPartyHostRuntimeRejected,
)
from ..control_plane.quota.error_codes import QuotaRunIndexConflict, stale_spend_preview
from ..control_plane.quota.settlement import (
    QuotaSettlementReadback,
    SettlementIdentity,
    SettlementStepKind,
    read_heartbeat_settlement,
)
from ..control_plane.quota.live_decision import read_live_quota_snapshot
from ..control_plane.quota.settlement_workspace_causality import build_delivery_workspace_causality
from ..control_plane.quota.spend_sources import quota_spend_source_for_execution_context
from ..control_plane.turn_driver import inspect_loopx_turn_journal
from ..control_plane.turn_driver.decision_capture import LocalChatHostRunner
from ..control_plane.turn_driver.quiet_turn_store import build_cli_quiet_turn_option
from ..file_lock import LockAcquireTimeoutError
from ..hosts.capabilities import builtin_native_session_file
from ..usage_ping import capture_failure
from .turn_cadence import managed_start_requests, uses_effect_bound_start_identity
from .turn_host_request import (
    build_codex_cli_host_runner,
    build_codex_role_host_runner,
    require_codex_role_preview_context_strategy,
)
from .turn_post_writeback import drain_committed_turn_post_writeback_hooks
from .turn_rendering import (
    attach_bound_turn_recovery_locator,
    attach_failed_turn_journal_observation,
    build_turn_error_payload,
    read_turn_journal_readback,
)


@dataclass(frozen=True)
class TurnCompletionWorkspace:
    delivery_path: Path | None
    validation_path: Path | None
    delivery_exempt: bool
    capture: Callable[[], dict[str, Any] | None]


def bind_turn_completion_workspace(
    *, project: Path, registry_path: Path, goal_id: str, selected_todo: Mapping[str, Any],
    writeback: Mapping[str, Any], settlement_identity: SettlementIdentity, native_validation: bool,
) -> TurnCompletionWorkspace:
    causality = (
        build_delivery_workspace_causality(selected_todo, source="selected_todo_contract")
        if isinstance(selected_todo, Mapping) and selected_todo.get("todo_id")
        else None
    )
    delivery_exempt = causality is not None and causality.get("requirement") == "not_required"
    delivery_path = (
        project
        if isinstance(writeback.get("delivery_workspace_causality"), dict)
        and not (settlement_identity.replan_obligation_id and not selected_todo)
        and not delivery_exempt
        else None
    )
    # Non-delivery tasks can still require validation in the native checkout.
    validation_only = native_validation and delivery_exempt

    @cache
    def capture() -> dict[str, Any] | None:
        # Inspect the delivered revision lazily, once, before independent validation.
        if validation_only:
            from ..control_plane.todos.completion_validation import native_validation_checkout

            return native_validation_checkout(registry_path, goal_id, project)
        if delivery_path is None:
            return None
        snapshot = capture_delivery_workspace(
            delivery_path,
            peer_independent_worktree_required=bool(selected_todo.get("task_repository")),
            repository_source="turn.delivery_workspace",
        )
        if selected_todo.get("task_repository") and not snapshot:
            raise ValueError("the selected delivery workspace could not be verified")
        return snapshot

    return TurnCompletionWorkspace(delivery_path, project if validation_only else delivery_path, delivery_exempt, capture)


@dataclass(frozen=True)
class TurnExecutionWiring:
    dispatch_operation: str | None
    strategy_config: dict[str, Any]
    planned_binding_scope: str
    planned_turn_key: str
    observe_codex_usage: bool
    read_host_usage: Callable[[], Mapping[str, Any] | None]
    host_runner: Callable[[Mapping[str, Any]], dict[str, Any]] | None
    session_binding_resolver: Callable[[Mapping[str, Any]], dict[str, Any] | None] | None
    settlement_admission: Callable[[], Any] | None
    defer_progress_settlement: Callable[[], bool] | None
    admit_managed_start: Callable[[Mapping[str, Any]], dict[str, Any]]
    confirm_managed_start: Callable[[], Any]
    quiet_turn_option: bool | dict[str, Any]


def resolve_turn_host_execution_binding(
    *,
    args: argparse.Namespace,
    payload: Mapping[str, Any],
    transaction: Mapping[str, Any],
    settlement_identity: SettlementIdentity,
    role_preview: dict[str, Any] | None,
    strategy_config: Mapping[str, Any],
    registry_path: Path,
    runtime_root: Path,
    project: Path,
    goal_ref: Mapping[str, object] | None,
    goal_admission: FirstPartyHostGoalAdmission | None,
    operator_environ: Mapping[str, str],
    current_launch_decision: Callable[[Path], Mapping[str, Any]],
    bind_heartbeat_settlement_receipt: Callable[..., None],
    native_host_runner: Callable[..., dict[str, Any]] | None,
    native_session_binding_resolver: Callable[[Mapping[str, Any]], dict[str, Any]] | None,
    on_candidate_session_stored: Callable[[dict[str, Any]], None] | None,
    observe_usage: Callable[[Mapping[str, Any]], None],
    observe_codex_usage: bool,
    run_once_module: Any,
) -> tuple[
    Callable[[Mapping[str, Any]], dict[str, Any]] | None,
    Callable[[Mapping[str, Any]], dict[str, Any] | None] | None,
    str | None,
]:
    """Bind the selected Host runner, session resolver, and dispatch operation."""
    host_runner: Callable[[Mapping[str, Any]], dict[str, Any]] | None = None
    session_binding_resolver: Callable[[Mapping[str, Any]], dict[str, Any] | None] | None = None
    dispatch_operation: str | None = None

    if args.host == "codex-app-server" or (
        args.host == "oar" and native_host_runner is not None
    ):
        assert native_host_runner is not None
        native_admission = (goal_admission or FirstPartyHostGoalAdmission.for_plan(
            registry_path=registry_path, goal_id=args.goal_id, planned_goal_ref=goal_ref,
        )).with_launch_decision(current_launch_decision)

        def run_native_host(request: Mapping[str, Any]) -> dict[str, Any]:
            return native_host_runner(request, lambda: native_admission.launch_lifetime(
                operation="native_conversation_turn_launch"))

        native_remediate = getattr(native_host_runner, "remediate_contract", None)
        remediate_native_host = None
        if callable(native_remediate):
            def remediate_native_host(
                request: Mapping[str, Any],
                rejected_result: Mapping[str, Any],
                remediation: str,
            ) -> dict[str, Any] | None:
                return native_remediate(
                    request,
                    rejected_result,
                    remediation,
                    lambda: native_admission.running_lifetime(
                        operation="native_conversation_turn_launch"
                    ),
                )

        host_runner = LocalChatHostRunner(
            run_native_host,
            remediate_contract=remediate_native_host,
        )
        session_binding_resolver = native_session_binding_resolver
    elif args.host == "codex-cli":
        if role_preview is not None:
            if role_preview["digest"] is not None:
                require_codex_role_preview_context_strategy(strategy_config)
            preview_admission = (goal_admission or FirstPartyHostGoalAdmission.for_plan(
                registry_path=registry_path, goal_id=args.goal_id, planned_goal_ref=goal_ref, agent_id=args.agent_id,
            )).with_launch_decision(current_launch_decision)
            host_runner = build_codex_role_host_runner(role_preview, preview_admission, runtime_root=runtime_root)
        else:
            host_runner = build_codex_cli_host_runner(
                args, runtime_root=runtime_root, project=project,
                registry_path=registry_path, goal_ref=goal_ref,
                goal_admission=goal_admission,
                current_launch_decision=current_launch_decision,
                run_codex_cli_host=run_once_module.run_codex_cli_host,
                on_session_stored=on_candidate_session_stored,
                on_usage_observed=observe_usage if observe_codex_usage else None,
            )

        def resolve_built_in_session_binding(
            turn_envelope: Mapping[str, Any],
        ) -> dict[str, Any] | None:
            session_scope = str((payload.get("session", {}).get("context_policy") or {}).get("binding_scope") or "todo")
            return cast(dict[str, Any] | None, run_once_module.codex_cli_session_binding(
                runtime_root, goal_admission=goal_admission,
                session_scope=session_scope,
                include_native_session_digest=True,
                **({"work_contract": payload["work_contract"]} if "work_contract" in payload
                   else {"turn_envelope": turn_envelope}),
            ))

        session_binding_resolver = resolve_built_in_session_binding
    elif args.host == "dsh":
        from .turn_dsh_host import native_dispatch_operation

        dispatch_operation = native_dispatch_operation(args, settlement_identity.binding_kind)
        native_dsh_dispatch = dispatch_operation is not None
        dsh_operation = bool(getattr(args, "dsh_operation_module", None))
        if dsh_operation:
            host_runner = getattr(run_once_module, "build_dsh_operation_host_runner")(
                args, runtime_root=runtime_root, registry_path=registry_path,
                workspace=project, environ=operator_environ,
                goal_admission=goal_admission,
            )
        else:
            host_runner = getattr(run_once_module, "build_dsh_host_runner")(
                args, workspace=project, environ=operator_environ,
                runtime_root=runtime_root, goal_admission=goal_admission,
                before_prompt=(partial(
                    bind_heartbeat_settlement_receipt,
                    host_dispatch_turn_key=transaction["turn_key"],
                ) if native_dsh_dispatch else None),
                on_session_stored=on_candidate_session_stored,
            )
        if dsh_operation or (not getattr(args, "dsh_runner", None)
                             and (payload.get("session") or {}).get("action") == "resume"):
            def resolve_dsh_session(envelope: Mapping[str, Any]) -> dict[str, Any] | None:
                session_scope = str((payload.get("session", {}).get("context_policy") or {}).get("binding_scope") or "todo")
                return cast(dict[str, Any] | None, run_once_module.codex_cli_session_binding(
                    runtime_root, goal_admission=goal_admission, host="dsh",
                    session_scope=session_scope,
                    session_file=builtin_native_session_file(args.host, managed_operation=dsh_operation),
                    include_native_session_digest=not dsh_operation,
                    **({"work_contract": payload["work_contract"]} if "work_contract" in payload
                       else {"turn_envelope": envelope}),
                ))

            session_binding_resolver = resolve_dsh_session
    elif args.host == "oar":
        from ..control_plane.turn_driver.oar_turn_host import (
            build_oar_turn_host_runner,
            oar_turn_session_file,
        )

        host_runner = build_oar_turn_host_runner(
            args,
            runtime_root=runtime_root,
            registry_path=registry_path,
            project=project,
            goal_ref=goal_ref,
            goal_admission=goal_admission,
            current_launch_decision=current_launch_decision,
        )

        def resolve_oar_session(envelope: Mapping[str, Any]) -> dict[str, str] | None:
            session_scope = str((payload.get("session", {}).get("context_policy") or {}).get("binding_scope") or "todo")
            return cast(dict[str, str] | None, run_once_module.codex_cli_session_binding(
                runtime_root, goal_admission=goal_admission, host="oar",
                session_scope=session_scope,
                session_file=oar_turn_session_file(args.oar_runtime),
                include_native_session_digest=True,
                **({"work_contract": payload["work_contract"]} if "work_contract" in payload
                   else {"turn_envelope": envelope}),
            ))

        session_binding_resolver = resolve_oar_session

    return host_runner, session_binding_resolver, dispatch_operation


def resolve_turn_settlement_admission(
    *,
    args: argparse.Namespace,
    payload: Mapping[str, Any],
    settlement_identity: SettlementIdentity,
    registry_path: Path,
    runtime_root: Path,
    project: Path,
    goal_admission: FirstPartyHostGoalAdmission | None,
) -> tuple[Callable[[], Any] | None, Callable[[], bool] | None]:
    """Build settlement lifetime admission and deferred progress predicates."""
    request_locator = payload.get("delegation_operation_locator")
    settlement_admission: Callable[[], Any] | None = None
    defer_progress_settlement: Callable[[], bool] | None = None
    if settlement_identity.request_subject is not None:
        if not isinstance(request_locator, dict):
            raise ValueError("request Turn is missing its original delegation locator")
        from ..control_plane.collaboration.delegation_context import request_settlement_lifetime

        def request_admission() -> Any:
            return request_settlement_lifetime(
                request_locator, settlement_identity,
                registry_path=registry_path, runtime_root=runtime_root, workspace=project,
            )

        settlement_admission = request_admission
    elif args.execute and settlement_identity.todo_id and isinstance(request_locator, dict):
        from ..control_plane.collaboration.delegation_context import awaiting_delegated_todo_completion

        def defer_delegated_progress() -> bool:
            return awaiting_delegated_todo_completion(
                request_locator, settlement_identity,
                registry_path=registry_path, runtime_root=runtime_root, workspace=project,
            )

        defer_progress_settlement = defer_delegated_progress

    if args.host == "codex-cli" and goal_admission is not None:
        request_lifetime = settlement_admission or nullcontext

        @contextmanager
        def codex_settlement_admission() -> Iterator[None]:
            with request_lifetime():
                # Independent validation can outlive the running Goal.
                # Check the original authority before any settlement effect.
                goal_admission.require_running(operation="codex_cli_turn_settle")
                yield

        settlement_admission = codex_settlement_admission
    return settlement_admission, defer_progress_settlement


def resolve_turn_execution_wiring(
    *,
    args: argparse.Namespace,
    payload: Mapping[str, Any],
    decision: Mapping[str, Any] | None,
    transaction: Mapping[str, Any],
    settlement_identity: SettlementIdentity,
    role_preview: dict[str, Any] | None,
    registry_path: Path,
    runtime_root: Path,
    project: Path,
    goal_ref: Mapping[str, object] | None,
    goal_admission: FirstPartyHostGoalAdmission | None,
    operator_environ: Mapping[str, str],
    current_launch_decision: Callable[[Path], Mapping[str, Any]],
    bind_heartbeat_settlement_receipt: Callable[..., None],
    native_host_runner: Callable[..., dict[str, Any]] | None,
    native_session_binding_resolver: Callable[[Mapping[str, Any]], dict[str, Any]] | None,
    run_once_module: Any,
) -> TurnExecutionWiring:
    """Resolve context strategy, Host binding, settlement admission, and cadence hooks."""
    raw_strategy_config = resolve_context_strategy_config(
        cli_mode=getattr(args, "context_strategy_mode", None),
        cli_json=getattr(args, "context_strategy_json", None),
        registry_path=registry_path,
        goal_id=args.goal_id,
        decision=decision if isinstance(decision, Mapping) else None,
    )
    strategy_config: dict[str, Any] = dict(raw_strategy_config) if isinstance(raw_strategy_config, Mapping) else {}
    raw_session = payload.get("session")
    planned_session_info: Mapping[str, Any] = raw_session if isinstance(raw_session, Mapping) else {}
    raw_policy = planned_session_info.get("context_policy")
    planned_context_policy: Mapping[str, Any] = raw_policy if isinstance(raw_policy, Mapping) else {}
    planned_binding_scope = str(planned_context_policy.get("binding_scope") or "todo")
    planned_turn_key = str(transaction.get("turn_key") or "")
    on_candidate_session_stored: Callable[[dict[str, Any]], None] | None = None
    if args.execute and strategy_config.get("mode") == "auto":
        from ..capabilities.context_strategy import record_candidate_session_binding_for_epoch_reset

        def _record_candidate_doc(written_doc: dict[str, Any]) -> None:
            record_candidate_session_binding_for_epoch_reset(
                runtime_root=runtime_root,
                goal_id=args.goal_id,
                agent_id=args.agent_id,
                session_scope=planned_binding_scope,
                candidate_document=written_doc,
                candidate_turn_key=planned_turn_key,
            )

        on_candidate_session_stored = _record_candidate_doc

    observed_host_usage: Mapping[str, Any] | None = None

    def observe_usage(measurement: Mapping[str, Any]) -> None:
        nonlocal observed_host_usage
        observed_host_usage = measurement

    observe_codex_usage = (
        args.host == "codex-cli"
        and role_preview is None
        and not getattr(args, "codex_operation_tools", False)
    )

    def read_host_usage() -> Mapping[str, Any] | None:
        return observed_host_usage

    host_runner, session_binding_resolver, dispatch_operation = resolve_turn_host_execution_binding(
        args=args,
        payload=payload,
        transaction=transaction,
        settlement_identity=settlement_identity,
        role_preview=role_preview,
        strategy_config=strategy_config,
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
        on_candidate_session_stored=on_candidate_session_stored,
        observe_usage=observe_usage,
        observe_codex_usage=observe_codex_usage,
        run_once_module=run_once_module,
    )
    settlement_admission, defer_progress_settlement = resolve_turn_settlement_admission(
        args=args,
        payload=payload,
        settlement_identity=settlement_identity,
        registry_path=registry_path,
        runtime_root=runtime_root,
        project=project,
        goal_admission=goal_admission,
    )

    request_locator = payload.get("delegation_operation_locator")

    def on_managed_start_admitted() -> None:
        if settlement_identity.request_subject is not None:
            from ..control_plane.collaboration.delegation_context import (
                require_current_request_operation,
            )
            assert isinstance(request_locator, dict)
            require_current_request_operation(
                request_locator, settlement_identity,
                registry_path=registry_path, runtime_root=runtime_root, workspace=project,
            )
        # A Host retry is new work: retain the recorded preparation so the
        # shared launch/requalification owner can reject a replaced lease.
        # Only a validated settlement effect may resolve and bind a
        # recovery lease for an existing frozen result.
        bind_heartbeat_settlement_receipt()

    managed_cadence = run_once_module.managed_cadence_start(
        runtime_root=runtime_root,
        goal_id=args.goal_id,
        agent_id=args.agent_id,
        automation_id=args.automation_id,
        manual_reason=args.manual_interval_bypass_reason,
        on_admitted=on_managed_start_admitted,
        **(managed_start_requests(args, settlement_identity) if (
            getattr(args, "_agent_choice", None) or getattr(args, "_bound_selection", None)
            or uses_effect_bound_start_identity(
                args.host, getattr(args, "host_adapter_request_schema", None),
                getattr(args, "validation_command_json", None),
                native_in_process=native_host_runner is not None,
            )
        ) else {}),
    )

    def admit_managed_start(identity: Mapping[str, Any]) -> dict[str, Any]:
        # An interrupted reservation can still need its first dispatch without
        # explicit retry. Cached results bypass this Host admission entirely.
        if "oar_runtime" in payload and (
            args.host != "oar" or native_host_runner is not None or args.oar_runtime != payload["oar_runtime"]
        ):
            raise ValueError("Host dispatch requires the original OAR runtime")
        if dispatch_operation is not None and not getattr(args, "resume_turn_key", None):
            # The plan can predate another Turn's dispatch. Recheck inside
            # the executing lane before reserving cadence or binding work.
            admission = goal_admission or FirstPartyHostGoalAdmission.for_plan(
                registry_path=registry_path, goal_id=args.goal_id, planned_goal_ref=goal_ref,
                agent_id=args.agent_id,
            )
            with admission.with_launch_decision(current_launch_decision).launch_lifetime(
                operation=dispatch_operation,
            ):
                pass
        return cast(dict[str, Any], managed_cadence.admit(identity))

    quiet_turn_option: bool | dict[str, Any] = False
    if getattr(args, "quiet_turn", False):
        quiet_turn_option = build_cli_quiet_turn_option(
            payload, goal_id=args.goal_id, agent_id=args.agent_id,
        )

    return TurnExecutionWiring(
        dispatch_operation=dispatch_operation,
        strategy_config=strategy_config,
        planned_binding_scope=planned_binding_scope,
        planned_turn_key=planned_turn_key,
        observe_codex_usage=observe_codex_usage,
        read_host_usage=read_host_usage,
        host_runner=host_runner,
        session_binding_resolver=session_binding_resolver,
        settlement_admission=settlement_admission,
        defer_progress_settlement=defer_progress_settlement,
        admit_managed_start=admit_managed_start,
        confirm_managed_start=managed_cadence.confirm,
        quiet_turn_option=quiet_turn_option,
    )


def finalize_turn_run_once_result(
    result: dict[str, Any],
    *,
    args: argparse.Namespace,
    payload: Mapping[str, Any],
    transaction: Mapping[str, Any],
    registry_path: Path,
    runtime_root: Path,
    runtime_root_arg: str | None,
    settlement_identity: SettlementIdentity,
    selected_todo: Mapping[str, Any],
    goal_ref: Mapping[str, object] | None,
    wiring: TurnExecutionWiring,
    writeback_abort_metadata: Mapping[str, object],
    resolved_exec_config: Mapping[str, Any] | None = None,
    run_once_module: Any,
) -> dict[str, Any]:
    """Attach post-execution journal observations, successor state, and failure metadata."""
    if args.execute:
        attach_failed_turn_journal_observation(
            result, payload=payload, runtime_root=runtime_root,
            goal_id=args.goal_id, agent_id=args.agent_id,
            inspect_journal=run_once_module.inspect_loopx_turn_journal,
            retry_failed=bool(getattr(args, "retry_failed_turn", False)),
        )
    if args.execute and wiring.strategy_config.get("mode") == "auto":
        from ..capabilities.context_strategy import restore_session_binding_on_unsettled_epoch_reset

        restore_session_binding_on_unsettled_epoch_reset(
            runtime_root=runtime_root,
            goal_id=args.goal_id,
            agent_id=args.agent_id,
            session_scope=wiring.planned_binding_scope,
            strategy_config=wiring.strategy_config,
            turn_result=result,
            todo_id=str(settlement_identity.todo_id or ""),
            candidate_turn_key=wiring.planned_turn_key,
        )
    if args.execute:
        if result.get("status") == "committed":
            pub_receipt = run_once_module.publish_settled_replan_successor(
                registry_path=registry_path, runtime_root=runtime_root,
                runtime_root_arg=runtime_root_arg, settlement_identity=settlement_identity,
                selected_todo=selected_todo,
                turn_key=str(
                    result.get("turn_key")
                    or result.get("resume_turn_key")
                    or (transaction.get("turn_key") if isinstance(transaction, Mapping) else "")
                    or ""
                ),
                goal_ref=goal_ref,
            )
            if isinstance(pub_receipt, Mapping):
                result["replan_successor_publication"] = dict(pub_receipt)
        result.update(drain_committed_turn_post_writeback_hooks(
            registry_path=registry_path, runtime_root=runtime_root,
            identity=settlement_identity, goal_ref=goal_ref,
            available_capabilities=args.available_capabilities,
        ))
    if (
        result.get("ok") is False
        and result.get("result_kind") == "writeback_failed"
    ):
        if (
            isinstance(result.get("reason"), str)
            and result["reason"]
            and "error" not in result
        ):
            result["error"] = result["reason"]
        if (
            isinstance(writeback_abort_metadata.get("reason_code"), str)
            and "error_code" not in result
        ):
            result["error_code"] = writeback_abort_metadata["reason_code"]
        if "staged_replan_successor" in writeback_abort_metadata:
            result["staged_replan_successor"] = writeback_abort_metadata["staged_replan_successor"]
        if "cleanup_diagnostics" in writeback_abort_metadata:
            result["cleanup_diagnostics"] = writeback_abort_metadata["cleanup_diagnostics"]
    if (
        isinstance(resolved_exec_config, Mapping)
        and resolved_exec_config.get("active") is True
        and isinstance(result, dict)
    ):
        result["turn_execution_config"] = dict(resolved_exec_config["projection"])
    if (
        args.execute
        and args.agent_id
        and isinstance(result, Mapping)
        and not result.get("replayed")
    ):
        from ..control_plane.turn_driver.replan_successor import admitted_replan_obligation_and_packet
        from ..control_plane.turn_driver.session_recovery import observe_turn_executor_activity

        effects = result.get("effects")
        committed = result.get("status") == "committed"
        obligation, _ = admitted_replan_obligation_and_packet(payload)
        observe_turn_executor_activity(
            runtime_root, goal_id=args.goal_id, agent_id=args.agent_id, host=args.host,
            runtime_id=getattr(args, "oar_runtime", None),
            work_attempted=bool(
                isinstance(effects, Mapping)
                and effects.get("host_invoked") is True
                and selected_todo.get("todo_id")
            ),
            turn_committed=committed,
            committed_replan=obligation if (
                committed and settlement_identity.replan_obligation_id
                and obligation.get("obligation_id") == settlement_identity.replan_obligation_id
            ) else None,
        )
    return result


def build_turn_run_once_exception_payload(
    exc: Exception,
    *,
    args: argparse.Namespace,
    payload: dict[str, Any],
    runtime_root: Path,
    execution_started: bool,
    prior_launch_decision: Mapping[str, Any] | None,
    writeback_abort_metadata: Mapping[str, object],
    run_once_module: Any = None,
) -> dict[str, Any]:
    """Render an unexpected exception into a typed turn run-once error packet."""
    if (isinstance(exc, FirstPartyHostRuntimeRejected) and exc.code == "goal_launch_not_allowed"
            and prior_launch_decision is not None):
        # The launch check runs before cadence reservation, journal
        # publication, and submission. The prior Turn carries the debt.
        return build_turn_error_payload(
            payload, exc, turn_command="run-once", prior_decision=prior_launch_decision,
        )
    capture_failure(exc)
    journal_readback = None
    if execution_started:
        transaction = payload.get("transaction") or {}
        inspect_journal = (
            run_once_module.inspect_loopx_turn_journal
            if run_once_module is not None
            else inspect_loopx_turn_journal
        )
        journal_readback = read_turn_journal_readback(
            runtime_root, goal_id=args.goal_id, agent_id=args.agent_id,
            turn_key=str(transaction.get("turn_key") or ""),
            inspect_journal=inspect_journal,
            retry_failed=bool(getattr(args, "retry_failed_turn", False)),
        )
    err_payload = build_turn_error_payload(
        payload,
        exc,
        turn_command="run-once",
        execution_started=execution_started,
        journal_readback=journal_readback,
    )
    attach_bound_turn_recovery_locator(
        err_payload, runtime_root=runtime_root, goal_id=args.goal_id, agent_id=args.agent_id,
        turn_instance_id=getattr(args, "turn_instance_id", None), goal_ref=payload.get("goal_ref"),
    )
    if "staged_replan_successor" in writeback_abort_metadata:
        err_payload["staged_replan_successor"] = writeback_abort_metadata["staged_replan_successor"]
    if "cleanup_diagnostics" in writeback_abort_metadata:
        err_payload["cleanup_diagnostics"] = writeback_abort_metadata["cleanup_diagnostics"]
    return err_payload


def build_turn_settlement_callbacks(
    *,
    args: argparse.Namespace,
    payload: dict[str, Any],
    decision: Mapping[str, Any] | None,
    selected_todo: Mapping[str, Any] | None,
    execution_context: Mapping[str, Any],
    registry_path: Path,
    runtime_root: Path,
    runtime_root_arg: str | None,
    goal_ref: Any,
    workspace: TurnCompletionWorkspace,
    settlement_identity: SettlementIdentity,
    native_task: bool,
    replan_guard_scoped: bool,
    replan_obligation_id: str | None,
    task_lease_proof: Callable[[], Any],
    task_lease_epoch: Callable[[], Any],
    operator_inbox_urgency_projector: Any,
    require_effect_ref: Callable[[str, SettlementStepKind], None],
    append_settlement_event: Callable[..., None],
    run_once_module: Any,
) -> tuple[
    Callable[..., dict[str, object]],
    Callable[[dict[str, object]], dict[str, object]],
    Callable[..., None],
]:
    """Build spend, scheduler, and heartbeat-receipt callbacks bound to turn_run_once seams."""
    from ..control_plane.goals.turn_publication import publication_constraints

    # A later native Turn may already have settled when this one is repaired.
    # Bind the admission and debit to the original work even on an explicit retry.
    work = settlement_identity
    obligation = work.replan_obligation_id or work.work_lane_obligation_id or work.request_subject is not None
    # A report can finish in a shared checkout even when the next task needs
    # a worktree. Bind the debit to the admitted task and its own evidence.
    todo = work.todo_id if (native_task or workspace.delivery_exempt) and not obligation else None
    source = (quota_spend_source_for_execution_context(payload.get("scheduler_execution_context"))
              if todo or obligation else None)

    def current_status() -> dict[str, object]:
        return cast(
            dict[str, object],
            run_once_module.collect_turn_status_payload(
                args,
                registry_path=registry_path,
                runtime_root_arg=runtime_root_arg,
            ),
        )

    def original_settlement() -> QuotaSettlementReadback:
        from .turn_settlement_probes import read_original_settlement

        return read_original_settlement(
            runtime_root=runtime_root, registry_path=registry_path, goal_ref=goal_ref, settlement_identity=work,
        )

    def spend_once(effect_ref: str) -> dict[str, object]:
        require_effect_ref(effect_ref, SettlementStepKind.QUOTA_SPEND)
        debit_source = source or "adapter"
        # A CLI refresh can settle the original Turn before its adapter resumes.
        # Replay that exact debit with the host source, preserving fresh adapter writes.
        if not source and getattr(args, "resume_turn_key", None):
            original = original_settlement()
            host_source = quota_spend_source_for_execution_context(payload.get("scheduler_execution_context"))
            if (original.spend_run and original.spend_run.get("turn_instance_id") == work.turn_instance_id
                    and original.spend_run.get("effect_ref") == effect_ref
                    and (original.progress or {}).get("quota_spend_source") == host_source):
                debit_source = host_source
        spent: dict[str, object] = run_once_module.spend_quota_slot(
            current_status(),
            **publication_constraints(),
            goal_id=args.goal_id,
            slots=1,
            execute=True,
            source=debit_source,
            agent_id=args.agent_id,
            workspace_path=workspace.delivery_path,
            todo_id=todo,
            replan_obligation_id=work.replan_obligation_id,
            turn_instance_id=work.turn_instance_id if source else None,
            available_capabilities=args.available_capabilities,
            scheduler_execution_context=(
                payload.get("scheduler_execution_context")
                if isinstance(payload.get("scheduler_execution_context"), dict)
                else None
            ),
            operator_inbox_urgency_projector=operator_inbox_urgency_projector,
            effect_ref=effect_ref,
            registry_path=registry_path,
            goal_ref=goal_ref,
        )
        return spent

    def spend(*, effect_ref: str) -> dict[str, object]:
        try:
            spent = spend_once(effect_ref)
        except LockAcquireTimeoutError as timeout:
            # The index/source lock is taken before the debit writer. A
            # timeout alone says nothing about another writer or a lost reply.
            if (not todo or not timeout.waited_for("quota_spend_commit")
                    or effect_ref != work.effect_id + "#quota_spend"):
                raise
            original = original_settlement()
            if not original.pending_spend_for(work):
                raise
            retry = True
        except QuotaRunIndexConflict as conflict:
            if conflict.settlement_identity is not None and conflict.settlement_identity != work:
                raise
            retry = True
        else:
            # Quota can also reject the snapshot before entering the debit
            # writer. Require its exact typed refusal for this original effect.
            retry = native_task and stale_spend_preview(spent, work.as_dict(), effect_ref)
        if retry:
            # One shared budget across refusal kinds. Rebuild status and
            # repeat full admission for the original effect, outside all locks.
            spent = spend_once(effect_ref)
        if spent.get("ok") and (
            spent.get("appended")
            or spent.get("idempotent_replay")
            or spent.get("receipt_repair_required")
        ):
            readback = read_heartbeat_settlement(
                runtime_root,
                goal_id=settlement_identity.goal_id,
                agent_id=settlement_identity.agent_id,
                todo_id=settlement_identity.todo_id,
                turn_instance_id=settlement_identity.turn_instance_id,
                replan_obligation_id=settlement_identity.replan_obligation_id,
                registry_path=registry_path,
                goal_ref=goal_ref,
            )
            if readback is None:
                raise RuntimeError(run_once_module.EXACT_SETTLEMENT_READBACK_NOT_FOUND)
            event = readback.spend_event
            if event is None:
                append_settlement_event(
                    spent,
                    event_kind="quota_spend",
                    status="appended",
                    details={"command": "turn run-once"},
                )
            return {**spent, "appended": True, "effect_ref": effect_ref}
        return spent

    def scheduler(_spend_payload: dict[str, object]) -> dict[str, object]:
        turn_scheduler_context = (
            payload.get("scheduler_execution_context")
            if isinstance(payload.get("scheduler_execution_context"), dict)
            else None
        )
        decide = partial(
            run_once_module.build_live_quota_should_run_decision,
            goal_id=args.goal_id,
            agent_id=args.agent_id,
            available_capabilities=args.available_capabilities,
            include_scheduler_detail=False,
            codex_app_current_rrule=None,
            registry_path=registry_path,
            runtime_root=runtime_root,
            route_source="loopx_turn_run_once",
            scheduler_execution_context=turn_scheduler_context,
            operator_inbox_urgency_projector=operator_inbox_urgency_projector,
            bounded_research_frontier_projector=(
                run_once_module.project_live_explore_composition_frontier
            ),
            goal_ref=goal_ref,
        )
        _, latest = read_live_quota_snapshot(current_status(), decide, current_status)
        hint = (
            latest.get("scheduler_hint")
            if isinstance(latest.get("scheduler_hint"), dict)
            else {}
        )
        phase = hint.get("execution_phase")
        return (
            dict(phase)
            if isinstance(phase, dict)
            else {
                "disposition": "contract_error",
                "completed": False,
                "acknowledged": False,
                "apply_needed": False,
            }
        )

    def bind_heartbeat_settlement_receipt(
        *, host_dispatch_turn_key: str | None = None, progress_writeback_only: bool = False,
    ) -> None:
        replan_packet = execution_context["replan_action_packet"]
        capability_guard = (
            replan_packet.get("capability_guard")
            if isinstance(replan_packet, Mapping)
            else None
        )
        run_once_module.ensure_turn_heartbeat_settlement_receipt(
            runtime_root,
            settlement_identity,
            semantic_replan_guard_scoped=replan_guard_scoped,
            semantic_replan_obligation_id=replan_obligation_id,
            semantic_replan_capability_guard=capability_guard,
            quota_spend_source=source,
            goal_ref=goal_ref,
            task_lease_proof=task_lease_proof(),
            task_lease_epoch=task_lease_epoch(),
            selected_todo_at_admission=(
                (decision.get("selected_todo") if decision is not None else None)
                or (selected_todo if selected_todo else None)
            ),
            decision_at_admission=decision,
            agent_lane_at_admission=decision.get("agent_lane_next_action") if decision is not None else None,
            host_dispatch_turn_key=host_dispatch_turn_key,
            progress_writeback_only=progress_writeback_only,
        )

    return spend, scheduler, bind_heartbeat_settlement_receipt
