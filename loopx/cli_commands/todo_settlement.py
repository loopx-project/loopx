"""Settlement and post-writeback hook helpers for `loopx todo` commands."""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
from pathlib import Path
import shlex
from typing import Any

from ..capabilities.todo_replan_cadence.machine_defaults import (
    resolve_todo_replan_cadence_goal,
)
from ..control_plane.agents.capability_gate import (
    runtime_capabilities_for_cli_projection,
)
from ..control_plane.capability_hooks import PostWritebackHookRegistration
from ..control_plane.coordination.local_authority import (
    read_canonical_todos_if_promoted,
)
from ..control_plane.effect_program import SettlementBindingKind
from ..control_plane.goals.goal_frontier.ack_policy import replan_successor_transition_ack
from ..control_plane.quota.settlement import (
    QuotaSettlementReadback,
    SettlementIdentity,
    SettlementStepKind,
    attach_settlement_progress,
    build_turn_scoped_cli_settlement_plan,
    read_heartbeat_settlement,
    settlement_result_payload,
    settlement_step_command,
)
from ..control_plane.runtime.time import chronology_key
from ..control_plane.todos.contract import replan_successor_semantic_binding
from ..control_plane.todos.goal_todo_projection import summary_items
from ..control_plane.todos.resume_condition import TodoResumeRolloutEvents, evaluate_todo_resume_conditions
from ..control_plane.todos.todo_semantics import todo_item_is_actionable_open
from ..control_plane.turn_driver.journal_store import turn_journal_observed_capabilities
from ..control_plane.work_items.replan_history_codec import (
    effective_turn_cadence_context,
)
from ..control_plane.work_items.replan_semantics_codec import receipt_bound_successor_review
from ..control_plane.work_items.semantic_replan_writeback import (
    qualify_replan_writeback,
)
from ..history import load_index, load_registry
from ..paths import resolve_runtime_root
from ..registry import registry_goals
from .post_writeback import (
    PostWritebackProjectionBuilder,
    dispatch_committed_cli_post_writeback_hooks,
    post_writeback_source_failure,
)


def _read_todo_turn_settlement(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root: Path,
    goal_ref: dict[str, str] | None,
) -> QuotaSettlementReadback:
    """Transport the original lifecycle tuple to the TS identity owner."""
    readback = read_heartbeat_settlement(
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


def _completion_settlement_error(
    settlement_readback: QuotaSettlementReadback,
    *,
    no_follow_up: bool,
) -> str | None:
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
    identity: SettlementIdentity,
    *,
    args: argparse.Namespace,
    registry_path: Path,
    runtime_root: Path,
    goal_ref: dict[str, str] | None,
    quota_spend_source: str = "heartbeat",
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
    plan = build_turn_scoped_cli_settlement_plan(
        goal_id=identity.goal_id,
        agent_id=identity.agent_id,
        todo_id=identity.todo_id,
        replan_obligation_id=identity.replan_obligation_id,
        turn_instance_id=identity.turn_instance_id,
        command_prefix=prefix,
        scoped_cli_args="",
        lifecycle_actor_args=actor_args,
        writeback_path_args=path_args,
        goal_ref=goal_ref,
        quota_spend_source=quota_spend_source,
        composed_settlement=True,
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
        snapshot = read_canonical_todos_if_promoted(runtime_root=runtime_root, goal_id=goal_id)
        if snapshot.get("provider_revision") != preview.get("provider_revision"):
            raise ValueError("canonical Todo revision changed before successor validation")
        condition = evaluate_todo_resume_conditions(
            [todo], source_items=snapshot["todos"],
            rollout_events=TodoResumeRolloutEvents([], runtime_root=runtime_root, goal_id=goal_id),
        ).get(todo["todo_id"])
        todo = {**todo, "resume_ready": (condition or {}).get("satisfied") is True}
    if not isinstance(todo, dict) or not todo_item_is_actionable_open(todo):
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
    receipt = read_heartbeat_settlement(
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
        or identity.binding_kind is not SettlementBindingKind.AUTONOMOUS_REPLAN
        or identity.replan_obligation_id != requested
        or guard.get("scope") != "turn_guard"
        or guard.get("selected_obligation_id") != requested
    ):
        return None
    return receipt_bound_successor_review(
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
        replan_successor_semantic_binding(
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
    registry = load_registry(registry_path)
    runtime_root = resolve_runtime_root(registry, runtime_root_arg)
    canonical = read_canonical_todos_if_promoted(
        runtime_root=runtime_root, goal_id=args.goal_id, include_summary=True,
    )
    todo_fields = canonical["_todo_fields"]
    state_text = ""
    existing_runs, _ = load_index(
        runtime_root / "goals" / args.goal_id / "runs" / "index.jsonl"
    )
    newest_first_runs = [
        run
        for _, run in sorted(
            enumerate(existing_runs),
            key=lambda item: (
                *chronology_key(item[1].get("generated_at")),
                item[0],
            ),
            reverse=True,
        )
    ]
    registry_goal = next(
        (
            item
            for item in registry_goals(registry)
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
    obligation, _ = qualify_replan_writeback(
        capability_evidence=capability_evidence,
        todo_fields=todo_fields,
        newest_first_runs=newest_first_runs,
        state_text=state_text,
        agent_id=args.claimed_by,
        goal_id=args.goal_id,
        registry_goal=registry_goal,
        effective_turn_cadence=effective_turn_cadence_context(
            resolve_todo_replan_cadence_goal(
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
        if recovered is not None and not replan_successor_transition_ack(
            todo_fields.get("agent_todos"),
            agent_id=args.claimed_by,
            replan_obligation=recovered,
            agent_todo_items=summary_items(todo_fields, "agent"),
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
    runtime_root = resolve_runtime_root(
        load_registry(registry_path),
        runtime_root_arg,
    )
    settlement_readback = read_heartbeat_settlement(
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
    payload["settlement_result"] = settlement_result_payload(settlement_result)
    if settlement_result.failure is not None:
        payload["ok"] = False
        payload["receipt_repair_required"] = True
        payload["error"] = settlement_result.failure.reason
    elif not args.no_follow_up:
        attach_settlement_progress(
            payload,
            settlement_readback,
            registry_path=registry_path,
            runtime_root=runtime_root,
            goal_ref=goal_ref,
        )
        progress = settlement_readback.progress
        assert progress is not None
        if progress.get("next_step") == "durable_writeback":
            identity = settlement_readback.identity.value
            assert identity is not None
            plan = _todo_settlement_plan(
                identity,
                args=args,
                registry_path=registry_path,
                runtime_root=runtime_root,
                goal_ref=goal_ref,
                quota_spend_source=progress["quota_spend_source"],
            )
            payload["settlement_plan"] = plan
            payload["next_cli_actions"] = [
                settlement_step_command(plan, SettlementStepKind.DURABLE_WRITEBACK)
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
            observed = turn_journal_observed_capabilities(
                resolve_runtime_root(
                    load_registry(registry_path),
                    runtime_root_arg,
                ),
                settlement_identity=identity,
                goal_ref=goal_ref,
            )
            projected = runtime_capabilities_for_cli_projection(observed)
            if projected:
                payload["available_capabilities"] = projected
            payload["post_writeback_hooks"] = dispatch_committed_cli_post_writeback_hooks(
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
        payload["post_writeback_hooks"] = post_writeback_source_failure(
            post_writeback_hooks
        )
