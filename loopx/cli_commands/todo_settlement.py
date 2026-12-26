"""Settlement and post-writeback hook helpers for `loopx todo` commands."""

from __future__ import annotations

import argparse
import importlib
from collections.abc import Mapping, Sequence
from pathlib import Path
import shlex
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..control_plane.capability_hooks import PostWritebackHookRegistration
    from ..control_plane.quota.settlement import QuotaSettlementReadback
    from ..control_plane.quota.settlement import SettlementIdentity
    from .post_writeback import PostWritebackProjectionBuilder

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "resolve_todo_replan_cadence_goal": ("..capabilities.todo_replan_cadence.machine_defaults", "resolve_todo_replan_cadence_goal"),
    "runtime_capabilities_for_cli_projection": ("..control_plane.agents.capability_gate", "runtime_capabilities_for_cli_projection"),
    "capture_delivery_workspace": ("..control_plane.agents.workspace_guard", "capture_delivery_workspace"),
    "read_canonical_todos_if_promoted": ("..control_plane.coordination.local_authority", "read_canonical_todos_if_promoted"),
    "SettlementBindingKind": ("..control_plane.effect_program", "SettlementBindingKind"),
    "replan_successor_transition_ack": ("..control_plane.goals.goal_frontier.ack_policy", "replan_successor_transition_ack"),
    "SettlementStepKind": ("..control_plane.quota.settlement", "SettlementStepKind"),
    "attach_settlement_progress": ("..control_plane.quota.settlement", "attach_settlement_progress"),
    "attach_settlement_receipt": ("..control_plane.quota.settlement", "attach_settlement_receipt"),
    "build_receipt_bound_cli_settlement_plan": ("..control_plane.quota.settlement", "build_receipt_bound_cli_settlement_plan"),
    "read_heartbeat_settlement": ("..control_plane.quota.settlement", "read_heartbeat_settlement"),
    "settlement_step_command": ("..control_plane.quota.settlement", "settlement_step_command"),
    "chronology_key": ("..control_plane.runtime.time", "chronology_key"),
    "replan_successor_semantic_binding": ("..control_plane.todos.contract", "replan_successor_semantic_binding"),
    "summary_items": ("..control_plane.todos.goal_todo_projection", "summary_items"),
    "TodoResumeRolloutEvents": ("..control_plane.todos.resume_condition", "TodoResumeRolloutEvents"),
    "evaluate_todo_resume_conditions": ("..control_plane.todos.resume_condition", "evaluate_todo_resume_conditions"),
    "todo_item_is_actionable_open": ("..control_plane.todos.todo_semantics", "todo_item_is_actionable_open"),
    "turn_journal_observed_capabilities": ("..control_plane.turn_driver.journal_store", "turn_journal_observed_capabilities"),
    "effective_turn_cadence_context": ("..control_plane.work_items.replan_history_codec", "effective_turn_cadence_context"),
    "receipt_bound_successor_review": ("..control_plane.work_items.replan_semantics_codec", "receipt_bound_successor_review"),
    "qualify_replan_writeback": ("..control_plane.work_items.semantic_replan_writeback", "qualify_replan_writeback"),
    "load_index_snapshot": ("..history", "load_index_snapshot"),
    "load_registry": ("..history", "load_registry"),
    "resolve_runtime_root": ("..paths", "resolve_runtime_root"),
    "registry_goals": ("..registry", "registry_goals"),
    "dispatch_committed_cli_post_writeback_hooks": (".post_writeback", "dispatch_committed_cli_post_writeback_hooks"),
    "post_writeback_source_failure": (".post_writeback", "post_writeback_source_failure"),
}


def _lazy(name: str) -> Any:
    if name in globals():
        return globals()[name]
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise KeyError(name)
    module_name, attr_name = target
    module = importlib.import_module(module_name, __package__)
    return getattr(module, attr_name)


def __getattr__(name: str) -> Any:
    if name in _LAZY_EXPORTS:
        return _lazy(name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _read_todo_turn_settlement(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root: Path,
    goal_ref: dict[str, str] | None,
) -> QuotaSettlementReadback:
    """Transport the original lifecycle tuple to the TS identity owner."""
    readback = _lazy("read_heartbeat_settlement")(
        runtime_root,
        goal_id=args.goal_id,
        agent_id=args.agent_id,
        todo_id=args.todo_id,
        turn_instance_id=args.turn_instance_id,
        registry_path=registry_path,
        goal_ref=goal_ref,
    )
    if readback is None:
        raise RuntimeError("exact settlement readback unexpectedly returned not-found")
    if readback.identity.failure is not None:
        raise ValueError(readback.identity.failure.reason)
    if readback.identity.value is None:
        operation = "completion" if args.todo_command == "complete" else "supersede"
        raise ValueError(f"turn-scoped Todo {operation} has no identity")
    return readback


def _turn_completion_delivery_workspace() -> dict[str, Any] | None:
    """Snapshot the caller's worktree for a Turn-scoped completion that precedes its writeback."""
    return _lazy("capture_delivery_workspace")(
        Path.cwd(),
        peer_independent_worktree_required=True,
        repository_source="todo.complete.turn_settlement",
    )


def _unsettled_turn_holding_todo(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root: Path,
) -> tuple[str, str, list[str], tuple[str, str] | None] | None:
    """Name the agent's open Turn whose prepared lease an unscoped completion would release.

    An unscoped `todo complete` releases the hard lease without writing a
    Turn-scoped completion receipt, so the Turn that prepared that lease can no
    longer settle. Return `(turn_instance_id, agent_id, missing_receipts,
    workspace_blocker)` only when all of these hold:
    - the agent holds the Todo's live hard lease;
    - the two-stage closeout owner names the agent's newest unsettled Turn,
      bound to this advancement Todo (a monitor cycle closes by its lifecycle,
      so completing it does not strand the Turn);
    - that Turn has no completion, supersede, or writeback receipt yet;
    - the live lease is exactly that Turn's prepared lease, so completing inside
      the Turn passes its first-writeback lease check. A later generation is
      left alone: whether the Turn can take it over depends on the full
      completed-lease takeover rule, which this check does not duplicate;
    - the Goal is not stopped (a stopped Goal owes no prior-Turn closeout, and
      its Turns can no longer write back), the request targets an agent Todo,
      and it does not hand the claim to another agent (the Turn's first
      writeback then finds no retired lease proof);
    - Goal acceptance does not already block the Todo's completion.
    `workspace_blocker` is `(status, task_repository)` when the Todo declares a
    `task_repository`, its completion runs validation (its own declared check
    or Goal acceptance criteria bound to it), and the validation-workspace
    owner would reject the caller's directory for the Turn-scoped retry: before
    its first writeback that retry validates in a clean independent git
    worktree of the repository. The completion is still refused, since it would
    strand the Turn from any directory; the caller names the worktree first.
    The check is best effort: its queries are read-only and run before any
    write, so a query that is unavailable, times out, or finds unreadable or
    conflicting history fails open. The completion then proceeds as it would
    without the check, and the Turn's own closeout still reports that history.
    """
    from ..agent_registry import load_goal_from_registry
    from ..control_plane.goals.activation import goal_is_stopped
    from ..control_plane.quota.execution_preparation import (
        active_task_lease_matches_prepared_receipt,
        agent_holds_live_hard_lease,
    )
    from ..control_plane.quota.unsettled_host_turn import owed_host_turn_recovery
    from ..control_plane.todos.completion_validation import (
        completion_validation_workspace_status,
    )
    from ..control_plane.todos.contract import normalize_todo_claimed_by
    from ..control_plane.todos.list_readback import list_goal_todos

    # The completion owner lowercases the actor but takes the Todo id as given,
    # rejecting one that is not already trimmed; leave that error to it.
    agent_id = normalize_todo_claimed_by(args.agent_id)
    todo_id = args.todo_id if isinstance(args.todo_id, str) else ""
    if not agent_id or not todo_id or todo_id != todo_id.strip():
        return None
    if getattr(args, "role", None) not in (None, "agent"):
        return None
    handoff = getattr(args, "claimed_by", None)
    if handoff and not getattr(args, "clear_claim", False) and normalize_todo_claimed_by(handoff) != agent_id:
        return None
    try:
        goal = load_goal_from_registry(registry_path, args.goal_id)
        if goal is None or goal_is_stopped(goal):
            return None
        if not agent_holds_live_hard_lease(
            runtime_root=runtime_root, goal_id=args.goal_id, todo_id=todo_id, agent_id=agent_id,
        ):
            return None
        todo = list_goal_todos(
            registry_path=registry_path,
            goal_id=args.goal_id,
            todo_id=todo_id,
            project=Path(args.project).expanduser() if getattr(args, "project", None) else None,
            state_file=Path(args.state_file).expanduser() if getattr(args, "state_file", None) else None,
            runtime_root_arg=str(runtime_root),
        ).get("todo")
        if not isinstance(todo, dict):
            return None
        acceptance = todo.get("goal_acceptance_guard")
        if isinstance(acceptance, dict) and acceptance.get("allowed") is False:
            # Goal acceptance rejects this completion before any write, with
            # or without the Turn, so the lease stays; leave that error to it.
            return None
        recovery = owed_host_turn_recovery(
            registry_path=registry_path,
            runtime_root=runtime_root,
            goal_id=args.goal_id,
            agent_id=agent_id,
        )
        if (
            recovery is None
            or recovery.get("binding_kind") != "todo"
            or recovery.get("binding_id") != todo_id
            or recovery.get("binding_task_class") != "advancement_task"
        ):
            return None
        turn_instance_id = recovery.get("prior_turn_instance_id")
        if not isinstance(turn_instance_id, str) or not turn_instance_id:
            return None
        readback = _lazy("read_heartbeat_settlement")(
            runtime_root,
            goal_id=args.goal_id,
            agent_id=agent_id,
            todo_id=todo_id,
            turn_instance_id=turn_instance_id,
            registry_path=registry_path,
        )
        if (
            readback is None
            or readback.completion_event is not None
            or readback.supersede_event is not None
            or readback.writeback_run is not None
            or readback.writeback_event is not None
            or not active_task_lease_matches_prepared_receipt(
                runtime_root=runtime_root,
                goal_id=args.goal_id,
                todo_id=todo_id,
                agent_id=agent_id,
                prepared_lease=readback.prepared_lease,
            )
        ):
            return None
        workspace_blocker = None
        task_repository = todo.get("task_repository")
        if task_repository and (
            todo.get("completion_validation_required") is True
            or isinstance(acceptance, dict)
        ):
            # The snapshot the Turn-scoped completion takes before its first
            # writeback, judged by the owner that will validate the retry.
            status = completion_validation_workspace_status(
                registry_path=registry_path,
                goal_id=args.goal_id,
                task_repository=str(task_repository),
                delivery_workspace=_turn_completion_delivery_workspace(),
                validation_workspace_path=Path.cwd(),
            )
            if status == "workspace_unavailable":
                # No Goal repository: validation fails with or without the Turn.
                return None
            if status is not None:
                workspace_blocker = (status, str(task_repository))
    except (OSError, RuntimeError, TypeError, ValueError):
        # Read-only and before any write, as in the execution-preparation read.
        return None
    missing = recovery.get("missing_receipts")
    return (
        turn_instance_id,
        agent_id,
        [str(name) for name in missing] if isinstance(missing, list) else [],
        workspace_blocker,
    )


def _completion_settlement_error(
    settlement_readback: QuotaSettlementReadback,
    *,
    no_follow_up: bool,
) -> str | None:
    # A successor_replan_required Turn admits only non-delivery replanning
    # (delivery_allowed=false, closeout_required=false). Completing a Todo
    # directly under that Turn would bind completion_turn_key to an unsettled
    # non-closeout Turn and strand later lifecycle reentry.
    if settlement_readback.successor_replan_pending:
        return (
            "turn-scoped Todo completion requires a delivery-admitted Turn; "
            "this Turn is still in successor_replan_required (delivery_allowed=false). "
            "Requalify this Turn via quota should-run with the same "
            "--turn-instance-id before completing the Todo."
        )
    # Todo acceptance and Turn settlement are distinct facts. Ordinary
    # completion can precede accounting (including controller validation).
    # Only terminal intent requires the full chain before closing out.
    if not no_follow_up or settlement_readback.settlement.failure is None:
        return None
    return (
        "terminal no-follow-up closeout requires matching writeback and quota spend receipts: "
        + settlement_readback.settlement.failure.reason
    )


def _todo_settlement_plan(
    readback: QuotaSettlementReadback,
    *,
    args: argparse.Namespace,
    registry_path: Path,
    runtime_root: Path,
    goal_ref: dict[str, str] | None,
) -> dict[str, object]:
    """Render the native plan with the original route and supplied lease facts."""
    actor_args = ""
    path_args = ""
    for name, option in (
        ("project", "--project"),
        ("state_file", "--state-file"),
        ("claim_operation_id", "--claim-operation-id"),
        ("task_lease_idempotency_key", "--task-lease-idempotency-key"),
        ("task_lease_expected_version", "--task-lease-expected-version"),
    ):
        value = getattr(args, name, None)
        if value is not None:
            argument = f" {option} {shlex.quote(str(value))}"
            actor_args += argument
            if name in {"project", "state_file"}:
                path_args += argument
    prefix = (
        f"loopx --registry {shlex.quote(str(registry_path))}"
        f" --runtime-root {shlex.quote(str(runtime_root))}"
    )
    plan = _lazy("build_receipt_bound_cli_settlement_plan")(
        readback, runtime_root=runtime_root, command_prefix=prefix,
        lifecycle_actor_args=actor_args, writeback_path_args=path_args, goal_ref=goal_ref,
    ).as_dict()

    from ..capabilities.explore.turn_context import project_settlement_attachment

    return project_settlement_attachment(
        plan, registry_path=registry_path, runtime_root=runtime_root
    )


def require_runnable_recovered_successor(
    preview: Mapping[str, Any], *, runtime_root: Path, goal_id: str,
) -> None:
    """Qualify the planned Todo before binding or committing its transition."""
    todo = preview.get("todo")
    if isinstance(todo, dict) and todo.get("status") == "open" and todo.get("resume_when"):
        snapshot = _lazy("read_canonical_todos_if_promoted")(runtime_root=runtime_root, goal_id=goal_id)
        if snapshot.get("provider_revision") != preview.get("provider_revision"):
            raise ValueError("canonical Todo revision changed before successor validation")
        condition = _lazy("evaluate_todo_resume_conditions")(
            [todo], source_items=snapshot["todos"],
            rollout_events=_lazy("TodoResumeRolloutEvents")([], runtime_root=runtime_root, goal_id=goal_id),
        ).get(todo["todo_id"])
        todo = {**todo, "resume_ready": (condition or {}).get("satisfied") is True}
    if not isinstance(todo, dict) or not _lazy("todo_item_is_actionable_open")(todo):
        raise ValueError("a receipt-bound replan successor must be runnable before creation")


def _original_successor_obligation(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root: Path,
    goal_ref: dict[str, str] | None,
    requested: str,
) -> dict[str, Any] | None:
    turn_id = getattr(args, "turn_instance_id", None)
    if not turn_id:
        return None
    receipt = _lazy("read_heartbeat_settlement")(
        runtime_root,
        goal_id=args.goal_id,
        agent_id=args.claimed_by,
        todo_id=None,
        turn_instance_id=turn_id,
        resolve_original_binding=True,
        registry_path=registry_path,
        goal_ref=goal_ref,
    )
    if receipt is None or receipt.identity.failure is not None or not receipt.replan_execution_pending:
        return None
    identity = receipt.identity.value
    guard = receipt.semantic_replan_guard or {}
    review = guard.get("selected_review_source")
    if (
        identity is None
        or identity.binding_kind is not _lazy("SettlementBindingKind").AUTONOMOUS_REPLAN
        or identity.replan_obligation_id != requested
        or guard.get("scope") != "turn_guard"
        or guard.get("selected_obligation_id") != requested
    ):
        return None
    return _lazy("receipt_bound_successor_review")(
        obligation_id=requested,
        agent_id=identity.agent_id,
        review=review if isinstance(review, dict) else None,
    )


def _validated_replan_successor_obligation(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
    goal_ref: dict[str, str] | None = None,
) -> tuple[str | None, str | None]:
    requested = str(getattr(args, "replan_obligation_id", None) or "").strip()
    if not requested:
        return None, None
    if not (
        args.role == "agent"
        and args.task_class == "advancement_task"
        and args.claimed_by
    ):
        raise ValueError(
            "--replan-obligation-id requires --role agent --task-class "
            "advancement_task and --claimed-by"
        )
    if (
        _lazy("replan_successor_semantic_binding")(
            action_kind=args.action_kind,
            target_key=args.monitor_target_key,
            explore_result_node_refs=args.explore_result_node_refs,
        )
        is None
    ):
        raise ValueError(
            "--replan-obligation-id requires --action-kind and either "
            "--target-key or --explore-result-node-ref"
        )
    registry = _lazy("load_registry")(registry_path)
    runtime_root = _lazy("resolve_runtime_root")(registry, runtime_root_arg)
    canonical = _lazy("read_canonical_todos_if_promoted")(
        runtime_root=runtime_root, goal_id=args.goal_id, include_summary=True,
    )
    todo_fields = canonical["_todo_fields"]
    state_text = ""
    # Qualification uses recorded decision history. Artifact availability is
    # a separate read-time observation and cannot validate a replan obligation.
    existing_runs = _lazy("load_index_snapshot")(
        runtime_root / "goals" / args.goal_id / "runs" / "index.jsonl",
        include_artifact_status=False,
    ).records
    newest_first_runs = [
        run
        for _, run in sorted(
            enumerate(existing_runs),
            key=lambda item: (
                *_lazy("chronology_key")(item[1].get("generated_at")),
                item[0],
            ),
            reverse=True,
        )
    ]
    registry_goal = next(
        (
            item
            for item in _lazy("registry_goals")(registry)
            if str(item.get("id") or "").strip() == args.goal_id
        ),
        None,
    )
    from ..capabilities.explore.research_frontier import (
        prepare_research_replan_evidence,
    )

    capability_evidence = prepare_research_replan_evidence(
        runtime_root=runtime_root,
        goal_id=args.goal_id,
        agent_id=args.claimed_by,
        registry_goal=registry_goal,
        state_text=state_text,
    )
    obligation, _ = _lazy("qualify_replan_writeback")(
        capability_evidence=capability_evidence,
        todo_fields=todo_fields,
        newest_first_runs=newest_first_runs,
        state_text=state_text,
        agent_id=args.claimed_by,
        goal_id=args.goal_id,
        registry_goal=registry_goal,
        effective_turn_cadence=_lazy("effective_turn_cadence_context")(
            _lazy("resolve_todo_replan_cadence_goal")(
                registry_goal or {"id": args.goal_id},
                runtime_root,
            ),
            runtime_root,
            registry_path=registry_path,
        ),
    )
    expected_provider_revision = None
    if (obligation or {}).get("obligation_id") != requested:
        recovered = _original_successor_obligation(
            args,
            registry_path=registry_path,
            runtime_root=runtime_root,
            goal_ref=goal_ref,
            requested=requested,
        )
        if recovered is not None and not _lazy("replan_successor_transition_ack")(
            todo_fields.get("agent_todos"),
            agent_id=args.claimed_by,
            replan_obligation=recovered,
            agent_todo_items=_lazy("summary_items")(todo_fields, "agent"),
        ):
            # Compare against the snapshot used to establish that a successor
            # is still owed, including when a second creator races this one.
            revision = canonical.get("provider_revision")
            if not isinstance(revision, str) or not revision:
                raise ValueError("receipt-bound successor requires a canonical provider revision")
            obligation = recovered
            expected_provider_revision = revision
    current = str((obligation or {}).get("obligation_id") or "").strip()
    if not current:
        raise ValueError(
            "--replan-obligation-id was provided but this agent has no open "
            "replan obligation"
        )
    if current != requested:
        raise ValueError(
            "--replan-obligation-id does not match the current open obligation: "
            f"expected {current}"
        )
    if (obligation or {}).get("capability_guard"):
        from ..capabilities.explore.research_evidence import _research_result

        if capability_evidence is None:
            raise ValueError("selected capability successor owner is not available")
        _research_result(
            "explore.research.composition_successor",
            {
                "frontier": capability_evidence.frontier,
                "agent_id": args.claimed_by,
                "obligation_id": requested,
                "todo": {
                    "replan_obligation_id": requested,
                    "claimed_by": args.claimed_by,
                    "action_kind": args.action_kind,
                    "task_class": args.task_class,
                    "explore_result_node_refs": args.explore_result_node_refs,
                    "target_key": args.monitor_target_key,
                    "status": args.status or "open",
                    "resume_when": args.resume_when,
                },
            },
        )
    return current, expected_provider_revision


def reconcile_todo_complete_settlement(
    payload: dict[str, object],
    *,
    args: argparse.Namespace,
    registry_path: Path,
    runtime_root_arg: str | None,
    goal_ref: dict[str, str] | None,
    settlement_identity: SettlementIdentity,
) -> None:
    runtime_root = _lazy("resolve_runtime_root")(
        _lazy("load_registry")(registry_path),
        runtime_root_arg,
    )
    settlement_readback = _lazy("read_heartbeat_settlement")(
        runtime_root,
        goal_id=args.goal_id,
        agent_id=args.agent_id,
        todo_id=args.todo_id,
        turn_instance_id=settlement_identity.turn_instance_id,
        registry_path=registry_path,
        goal_ref=goal_ref,
    )
    if settlement_readback is None:
        raise RuntimeError("exact settlement readback unexpectedly returned not-found")
    settlement_result = (
        settlement_readback.terminal_settlement
        if args.no_follow_up and settlement_identity is not None
        else settlement_readback.identity
    )
    _lazy("attach_settlement_receipt")(payload, settlement_result)
    if settlement_result.failure is None and not args.no_follow_up:
        _lazy("attach_settlement_progress")(
            payload,
            settlement_readback,
            registry_path=registry_path,
            runtime_root=runtime_root,
            goal_ref=goal_ref,
        )
        progress = settlement_readback.progress
        assert progress is not None
        if progress.get("next_step") == "durable_writeback":
            plan = _todo_settlement_plan(
                settlement_readback,
                args=args,
                registry_path=registry_path,
                runtime_root=runtime_root,
                goal_ref=goal_ref,
            )
            payload["settlement_plan"] = plan
            payload["next_cli_actions"] = [
                _lazy("settlement_step_command")(plan, _lazy("SettlementStepKind").DURABLE_WRITEBACK)
            ]


def dispatch_todo_complete_post_writeback(
    payload: dict[str, object],
    *,
    args: argparse.Namespace,
    registry_path: Path,
    runtime_root_arg: str | None,
    goal_ref: dict[str, str] | None,
    settlement_identity: SettlementIdentity,
    post_writeback_hooks: Sequence[PostWritebackHookRegistration],
    post_writeback_projection_builder: PostWritebackProjectionBuilder | None,
    admission_factory: Any,
) -> None:
    identity = settlement_identity.as_dict()
    committed_at = str(payload.get("updated_at") or "").strip()
    receipt_id = payload.get("completion_receipt_id")
    if not committed_at:
        return
    try:
        admission = admission_factory.for_plan(
            registry_path=registry_path,
            goal_id=args.goal_id,
            planned_goal_ref=goal_ref,
        )
        with admission.current_lifetime(
            operation="todo_post_writeback_hooks",
        ):
            # The source lifetime lock keeps the journal evidence and
            # its consumers bound to the same exact Goal instance.
            observed = _lazy("turn_journal_observed_capabilities")(
                _lazy("resolve_runtime_root")(
                    _lazy("load_registry")(registry_path),
                    runtime_root_arg,
                ),
                settlement_identity=identity,
                goal_ref=goal_ref,
            )
            projected = _lazy("runtime_capabilities_for_cli_projection")(observed)
            if projected:
                payload["available_capabilities"] = projected
            payload["post_writeback_hooks"] = _lazy("dispatch_committed_cli_post_writeback_hooks")(
                payload=payload,
                registry_path=registry_path,
                runtime_root_arg=runtime_root_arg,
                goal_id=args.goal_id,
                event_kind="todo_complete",
                identity=identity,
                state_version=receipt_id or committed_at,
                receipt_id=receipt_id,
                committed_at=committed_at,
                hooks=post_writeback_hooks,
                projection_builder=post_writeback_projection_builder,
            )
    except Exception:
        # Optional post-writeback composition cannot invalidate or
        # repeat the Todo completion that already committed above.
        payload.pop("available_capabilities", None)
        payload["post_writeback_hooks"] = _lazy("post_writeback_source_failure")(
            post_writeback_hooks
        )
