from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
import os
from pathlib import Path
import shlex
from typing import Any, Literal, cast

from ...command_invocation import loopx_cli_argv
from ...install_contract import render_host_cli_command
from ..effect_runtime import EffectRuntimeRejected, effect_runtime_result
from ..settlement_driver import decode_settlement_result
from .accounting_admission import quota_accounting_admission
from .error_codes import (
    HeartbeatReceiptIdentityConflictError,
    MalformedSettlementStateError,
)
from .effect_program import (
    SETTLEMENT_IDENTITY_SCHEMA_VERSION,
    SETTLEMENT_PLAN_SCHEMA_VERSION,
    SETTLEMENT_RECEIPT_SCHEMA_VERSION,
    SettlementBindingKind,
    SettlementFailure,
    SettlementFailureKind,
    SettlementIdentity,
    SettlementPlan,
    SettlementReceipt,
    SettlementResult,
    SettlementStep,
    SettlementStepKind,
    ReceiptBoundMonitorPhase,
    ReceiptBoundReplayPhase,
    build_codex_app_settlement_plan,
    build_turn_scoped_cli_settlement_plan,
    settlement_binding_args,
    settlement_result_payload,
    settlement_step_command,
    turn_instance_arg,
)

QUOTA_SETTLEMENT_READBACK_REQUEST_SCHEMA = (
    "loopx_quota_settlement_readback_request_v0"
)
QUOTA_SETTLEMENT_BATCH_STATUS_REQUEST_SCHEMA = (
    "loopx_quota_settlement_batch_status_request_v0"
)
_MAX_SETTLEMENT_BATCH_STATUS_ITEMS = 512
QUOTA_SETTLEMENT_READBACK_RESULT_SCHEMA = (
    "loopx_quota_settlement_readback_result_v0"
)
SEMANTIC_REPLAN_GUARD_SCHEMA = "semantic_replan_guard_v0"


def _checkpoint_instructions(checkpoint: Mapping[str, Any]) -> str:
    lines = [
        "Submit a checkpoint-only refresh with the same Goal, Agent, Todo/obligation, "
        "Turn, and delivery fields, from the original working directory.",
        "- Read first: Run `loopx checkpoint-context` with the same `--goal-id`, "
        "`--agent-id`, `--todo-id` or `--replan-obligation-id`, `--turn-instance-id`, "
        "and original registry/runtime/project/state-file options. Include "
        "`--dependency-todo-id` for any additional upstream Todo result used in the "
        "judgment. Read its returned basis and judge again; echo `read_context_id` "
        "as `--checkpoint-read-context` in the supplement. Confirmations for the "
        "same Turn are serial: a reread replaces the old receipt. If stale or "
        "replaced, reread and rejudge; never substitute a new token onto an old judgment.",
        "- Preserve: Keep original values and presence for target, scope, and isolation "
        "options: `--registry`, `--runtime-root`, `--project`, `--state-file`, "
        "`--progress-scope`, `--agent-lane`, `--available-capability`, "
        "`--no-global-sync`, `--suppress-external-sinks`, `--resume-external-sinks`; "
        "identity and delivery options: "
        "`--goal-id`, `--agent-id`, `--todo-id`, `--replan-obligation-id`, "
        "`--turn-instance-id`, `--completion-todo-id`, `--completion-turn-key`, "
        "`--classification`, `--recommended-action`, `--delivery-batch-scale`, "
        "`--delivery-outcome`, `--delivery-boundary`, `--delivery-workspace-path`, "
        "`--progress-result-class`, `--progress-surface-id`, `--progress-hypothesis-id`, "
        "`--progress-probe-kind`, `--progress-blocker-id`, `--progress-coverage-scope-id`, "
        "`--progress-evidence-id`, `--progress-coverage-complete`. Do not add options absent "
        "from the original command or change its delivery target.",
        "- Remove: Remove previously executed state-mutation options, even when their "
        "values are unchanged: `--next-action`, `--next-action-basis`, `--autonomous-replan-recorded`, "
        "`--repair-delta-kind`, `--usage-json`, `--usage-codex-session`. "
        "Remove dependent options that become invalid without them.",
        "- Add: Echo `--checkpoint-read-context` from the read, and add only one valid vision decision: a valid `--agent-vision-json` packet "
        "or inline `--vision-*` patch containing your authored vision content.",
    ]
    if checkpoint.get("missing_baseline") is True:
        lines.append(
            "No persisted vision baseline is available; an unchanged reason cannot "
            "satisfy this checkpoint."
        )
    else:
        lines[-1] += (
            " Alternatively use `--vision-unchanged-reason` only if a persisted vision "
            "exists and its scope and acceptance still apply."
        )
    lines.append(
        "Do not repeat implementation, manufacture a successor, or begin another "
        "Turn solely to repair this checkpoint. Keep the ordinary one-spend "
        "settlement order. Recovery remains subject to existing validation and "
        "does not certify acceptance or bypass replan, identity, or terminal gates."
    )
    return "\n".join(lines)


def render_first_refresh_checkpoint_hint(payload: dict[str, Any]) -> list[str]:
    """Explain the first committed missing checkpoint without changing admission."""
    recovery = payload.get("refresh_recovery")
    identity = payload.get("settlement_identity")
    checkpoint = payload.get("vision_checkpoint")
    if (
        payload.get("ok") is True
        and payload.get("appended") is True
        and payload.get("dry_run") is False
        and isinstance(recovery, dict)
        and recovery.get("decision") == "append"
        and recovery.get("reason") == "first_writeback"
        and isinstance(identity, dict)
        and identity
        and isinstance(checkpoint, dict)
        and checkpoint.get("required") is True
        and checkpoint.get("satisfied") is False
        and checkpoint.get("decision") == "missing_required"
    ):
        return [
            "The writeback succeeded, but the required vision checkpoint is still unsatisfied.",
            _checkpoint_instructions(checkpoint),
        ]
    return []


def render_refresh_recovery_markdown(payload: dict[str, Any]) -> str | None:
    """Present an admitted recovery result without deriving settlement policy."""
    recovery = payload.get("refresh_recovery") or {}
    if recovery.get("decision") not in {"replay", "repair_receipt", "reject"}:
        return None
    lines = [
        "# LoopX State Refresh",
        "",
        f"- ok: `{payload.get('ok')}`",
        f"- recovery: `{recovery['decision']}`",
        f"- reason: `{recovery.get('reason')}`",
        "- appended: `False` — original writeback preserved; no new delivery or spend.",
    ]
    lines.extend(render_settlement_progress_markdown(payload))
    checkpoint = payload.get("vision_checkpoint") or {}
    if checkpoint:
        lines.append(
            f"- vision_checkpoint: `{checkpoint.get('decision')}`; satisfied={checkpoint.get('satisfied')}"
        )
    if payload.get("error"):
        lines.append(str(payload["error"]))
    elif checkpoint.get("satisfied") is False:
        lines.append(_checkpoint_instructions(checkpoint))
    return "\n".join(lines)


@dataclass(frozen=True, slots=True)
class QuotaSpendPrecheck:
    identity: SettlementResult[SettlementIdentity]
    settlement: SettlementResult[dict[str, Any]]
    progress: dict[str, Any] | None
    spend_run_present: bool
    spend_request_rejection: SettlementResult[dict[str, Any]] | None


@dataclass(frozen=True, slots=True)
class QuotaSettlementReadback:
    identity: SettlementResult[SettlementIdentity]
    writeback: SettlementResult[dict[str, Any]]
    spend: SettlementResult[dict[str, Any]]
    delivery: SettlementResult[dict[str, Any]]
    settlement: SettlementResult[dict[str, Any]]
    terminal_closeout: SettlementResult[dict[str, Any]]
    terminal_settlement: SettlementResult[dict[str, Any]]
    workspace_causality: dict[str, str] | None
    semantic_replan_guard: dict[str, Any] | None
    writeback_run: dict[str, Any] | None
    spend_run: dict[str, Any] | None
    heartbeat_receipt: dict[str, Any] | None
    writeback_event: dict[str, Any] | None
    spend_event: dict[str, Any] | None
    completion_event: dict[str, Any] | None
    monitor_phase: ReceiptBoundMonitorPhase | None
    replay_phase: ReceiptBoundReplayPhase | None
    supersede_event: dict[str, Any] | None = None
    refresh_recovery: dict[str, Any] | None = None
    external_delivery: dict[str, Any] | None = None
    progress: dict[str, Any] | None = None
    native_child_admission: dict[str, Any] | None = None
    heartbeat_reentry_qualification: dict[str, Any] | None = None
    successor_replan_pending: bool = False
    successor_supersede_writeback: bool = False
    replan_execution_pending: bool = False
    admission_recorded_at: str | None = None
    admission_event_id: str | None = None
    admission_next_action_basis: str | None = None
    prepared_lease: dict[str, Any] | None = None
    prepared_lease_required: bool = False
    claim_lease_epoch: int | None = None
    legacy_claim_only_admission: bool = False
    native_inbox_directory_matches: bool | None = None

    def pending_writeback_for(self, identity: SettlementIdentity) -> bool:
        """Only an open original receipt with no partial or terminal delivery."""
        return (self.identity.failure is None and self.identity.value == identity
                and self.replay_phase is ReceiptBoundReplayPhase.OPEN
                and all(item is None for item in (
                    self.writeback_run, self.writeback_event, self.spend_run, self.spend_event,
                    self.completion_event, self.supersede_event,
                )))

    def pending_spend_for(self, identity: SettlementIdentity) -> bool:
        """One confirmed delivery and no debit or partial debit for this exact Turn."""
        return (self.identity.value == identity and self.delivery.failure is None and self.writeback.failure is None
                and (self.writeback_run or {}).get("settlement_identity") == identity.as_dict()
                and self.replay_phase is ReceiptBoundReplayPhase.SETTLEMENT_PENDING
                and self.spend.failure is not None and self.spend.failure.kind is SettlementFailureKind.RECEIPT_MISSING
                and self.spend_run is None and self.spend_event is None)


def render_owed_host_command(argv: list[str]) -> str:
    return render_host_cli_command(argv)


def _absolute_command_path(path: Path | None) -> Path | None:
    if path is None:
        return None
    expanded = path.expanduser()
    return expanded if expanded.is_absolute() else expanded.resolve()


def receipt_bound_execution_preparation(
    readback: QuotaSettlementReadback, *, runtime_root: Path | None, workspace_path: Path | None = None,
) -> dict[str, Any] | None:
    """Resolve live proof only against the generation admitted by this receipt."""
    from .execution_preparation import matching_active_task_lease_preparation

    identity = readback.identity.value
    if runtime_root is None or identity is None or not identity.todo_id or not readback.prepared_lease:
        return None
    return matching_active_task_lease_preparation(
        runtime_root=runtime_root, goal_id=identity.goal_id,
        todo_id=identity.todo_id, agent_id=identity.agent_id,
        prepared_lease=readback.prepared_lease, workspace_path=workspace_path,
    )


def build_receipt_bound_cli_settlement_plan(
    readback: QuotaSettlementReadback,
    *,
    runtime_root: Path | None,
    command_prefix: str,
    goal_ref: Mapping[str, object] | None,
    available_capabilities: object = None,
    lifecycle_actor_args: str = "",
    writeback_path_args: str = "",
    composed_settlement: bool = True,
    auxiliary_monitor_poll_committed: bool = False,
) -> SettlementPlan:
    """Render the original effect and its current proof through the typed plan owner."""
    from ..agents.capability_gate import runtime_capabilities_for_cli_projection

    identity, progress = readback.identity.value, readback.progress
    if identity is None or progress is None:
        raise RuntimeError("original settlement identity and progress are required to render its plan")
    return build_turn_scoped_cli_settlement_plan(
        goal_id=identity.goal_id, agent_id=identity.agent_id, todo_id=identity.todo_id,
        replan_obligation_id=identity.replan_obligation_id, request_subject=identity.request_subject,
        work_lane_obligation_id=identity.work_lane_obligation_id,
        turn_instance_id=identity.turn_instance_id,
        command_prefix=command_prefix, goal_ref=goal_ref,
        scoped_cli_args="".join(
            f" --available-capability {shlex.quote(capability)}"
            for capability in runtime_capabilities_for_cli_projection(available_capabilities)
        ),
        lifecycle_actor_args=lifecycle_actor_args, writeback_path_args=writeback_path_args,
        quota_spend_source=progress["quota_spend_source"], composed_settlement=composed_settlement,
        execution_preparation=(
            receipt_bound_execution_preparation(readback, runtime_root=runtime_root)
            if progress["next_step"] == SettlementStepKind.DURABLE_WRITEBACK.value else None
        ),
        auxiliary_monitor_poll_committed=auxiliary_monitor_poll_committed,
    )


def settled_codex_replan_identity(
    readback: QuotaSettlementReadback | None,
) -> SettlementIdentity | None:
    from ..scheduler.execution_context import SchedulerRuntimeProfile

    if readback is None:
        return None
    identity = readback.identity.value
    heartbeat = readback.heartbeat_receipt or {}
    details = heartbeat.get("details")
    if (
        identity is None
        or identity.binding_kind != SettlementBindingKind.AUTONOMOUS_REPLAN
        or readback.replay_phase != ReceiptBoundReplayPhase.SETTLED
        or (readback.progress or {}).get("closeout_kind") != "typed_blocked_writeback_no_spend"
        or not isinstance(details, Mapping)
        or details.get("scheduler_runtime_profile") != SchedulerRuntimeProfile.CODEX_APP_HEARTBEAT.value
    ):
        return None
    return identity


def attach_settled_replan_scheduler_handoff(
    payload: dict[str, Any],
    readback: QuotaSettlementReadback,
    *,
    registry_path: Path,
    runtime_root: Path,
    goal_ref: Mapping[str, object] | None,
) -> None:
    """Return a fresh observation route without creating another work Turn."""
    identity = settled_codex_replan_identity(readback)
    if payload.get("ok") is not True or identity is None:
        return
    argv = [
        *loopx_cli_argv(), "--registry", str(registry_path.resolve()),
        "--runtime-root", str(runtime_root.resolve()), "--format", "json",
        "quota", "should-run", "--codex-app", "--dry-run", "--scheduler-observation",
        "--goal-id", identity.goal_id, "--agent-id", identity.agent_id,
        "--settled-replan-turn-id", identity.turn_instance_id,
    ]
    if goal_ref is not None:
        argv.extend(["--goal-instance-id", str(goal_ref["goal_instance_id"])])
    payload["scheduler_handoff"] = {
        "kind": "scheduler_handoff",
        "owner": "host",
        "inside_agent_settlement": False,
        "original_settlement_identity": identity.as_dict(),
        "read_only": True,
        "command": render_owed_host_command(argv),
        "instruction": "Read the current scheduler projection once before yielding. "
                       "The observation carries no scheduler write or work admission.",
    }


def attach_settlement_receipt(
    payload: dict[str, object],
    result: SettlementResult[Any],
    *,
    repair_requested: bool = False,
    failure_field: Literal["error", "reason"] = "error",
) -> None:
    """Render the selected typed result without inferring repair from a normal replay."""
    payload["settlement_result"] = settlement_result_payload(result)
    if result.failure is not None:
        payload["ok"] = False
        payload["receipt_repair_required"] = True
        payload[failure_field] = result.failure.reason
    elif repair_requested:
        payload["receipt_repair_required"] = False
        payload["receipt_repaired"] = True


def attach_settlement_progress(
    payload: dict[str, Any],
    readback: QuotaSettlementReadback,
    *,
    registry_path: Path | None = None,
    runtime_root: Path | None = None,
    goal_ref: Mapping[str, Any] | None = None,
) -> None:
    """Render the TS-owned receipt progress without deriving a second settlement rule."""
    progress = readback.progress
    if not isinstance(progress, dict) or progress.get("schema_version") != "quota_settlement_progress_v0":
        raise RuntimeError("TypeScript quota settlement progress missing or invalid")
    payload["settlement_progress"] = dict(progress)
    payload.pop("settlement_owed", None)
    identity = readback.identity.value
    if payload.get("ok") is not True or identity is None:
        return
    resolved_registry = _absolute_command_path(registry_path)
    resolved_runtime = _absolute_command_path(runtime_root)
    if progress.get("checkpoint_recovery_required") is True:
        argv = [*loopx_cli_argv()]
        if resolved_registry is not None:
            argv.extend(["--registry", str(resolved_registry)])
        if resolved_runtime is not None:
            argv.extend(["--runtime-root", str(resolved_runtime)])
        argv.extend([
            "--format", "json", "checkpoint-context", "--goal-id", identity.goal_id,
            "--agent-id", identity.agent_id, "--turn-instance-id", identity.turn_instance_id,
        ])
        if identity.todo_id:
            argv.extend(["--todo-id", identity.todo_id])
        else:
            argv.extend(["--replan-obligation-id", str(identity.replan_obligation_id)])
        if goal_ref is not None:
            argv.extend(["--goal-instance-id", str(goal_ref["goal_instance_id"])])
        payload["settlement_progress"]["checkpoint_context_command"] = render_owed_host_command(argv)
        return
    if progress.get("next_step") != "quota_spend":
        return
    route = loopx_cli_argv()
    prefix = shlex.join(route)
    if resolved_registry is not None:
        prefix += f" --registry {shlex.quote(str(resolved_registry))}"
    if resolved_runtime is not None:
        prefix += f" --runtime-root {shlex.quote(str(resolved_runtime))}"
    plan = build_receipt_bound_cli_settlement_plan(
        readback, runtime_root=resolved_runtime, command_prefix=prefix,
        goal_ref=goal_ref, composed_settlement=False,
    )
    command = settlement_step_command(plan.as_dict(), SettlementStepKind.QUOTA_SPEND)
    owed = {
        **identity.as_dict(), "schema_version": "turn_settlement_owed_v0",
        "kind": "quota_spend", "recovery_does_not_spend": True,
        "reason": (
            "quota spend is committed but its receipt is missing; retry the same identity to repair it without another debit"
            if progress["state"] == "spend_receipt_required" else
            "writeback is verified; execute quota spend once for the same settlement identity"
        ),
        "command": command,
    }
    # PowerShell quoting applies to every argument, even with an unquoted launcher.
    # Keep the argv for the composed CLI so it does not have to parse shell text.
    if os.name == "nt" or route[0].lower().endswith(".ps1"):
        argv = shlex.split(command)
        owed.update(command=render_owed_host_command(argv), command_argv=argv)
    payload["settlement_owed"] = owed


def attach_auxiliary_monitor_settlement_resume(
    result: dict[str, object],
    *,
    runtime_root: Path | None,
    registry_path: Path | None,
    goal_id: str,
    agent_id: str | None,
    todo_id: str | None,
    turn_instance_id: str | None,
    available_capabilities: object,
    goal_ref: Mapping[str, object] | None,
) -> None:
    # The open-work readback may now select another Todo. Render the
    # original receipt's closeout separately; never borrow that selection
    # to construct this Turn's refresh/spend commands.
    readback = read_heartbeat_settlement(
        cast(Path, runtime_root), goal_id=goal_id, agent_id=agent_id, todo_id=todo_id,
        turn_instance_id=turn_instance_id, registry_path=registry_path, goal_ref=goal_ref,
    )
    if readback is None or readback.identity.value is None or readback.progress is None:
        raise RuntimeError("auxiliary monitor receipt lost its original settlement readback")
    attach_settlement_progress(
        result, readback, registry_path=registry_path, runtime_root=runtime_root, goal_ref=goal_ref,
    )
    identity, progress = readback.identity.value, readback.progress
    prefix = shlex.join(loopx_cli_argv())
    if registry_path is not None:
        prefix += f" --registry {shlex.quote(str(registry_path))}"
    prefix += f" --runtime-root {shlex.quote(str(runtime_root))}"
    plan = build_receipt_bound_cli_settlement_plan(
        readback, runtime_root=runtime_root, command_prefix=prefix, goal_ref=goal_ref,
        available_capabilities=available_capabilities, auxiliary_monitor_poll_committed=True,
    )
    ordered_steps = plan.as_dict().get("ordered_steps")
    if not isinstance(ordered_steps, list):
        raise RuntimeError("auxiliary monitor settlement plan is missing ordered steps")
    result["settlement_resume"] = {
        "schema_version": "auxiliary_monitor_settlement_resume_v0",
        "identity": identity.as_dict(),
        "progress_ref": "$.settlement_progress",
        "next_step": next((step for step in ordered_steps if step.get("kind") == progress["next_step"]), None),
        "grants_new_delivery": False,
    }
    # A later discovery projection is not a second settlement plan. The
    # top-level resume/readback above owns this original Turn's closeout.
    raw_after = result.get("after")
    after = raw_after if isinstance(raw_after, Mapping) else {}
    contract = after.get("interaction_contract")
    cli = contract.get("cli_channel") if isinstance(contract, Mapping) else None
    selected = after.get("selected_todo")
    selected_id = selected.get("todo_id") if isinstance(selected, Mapping) else None
    if isinstance(cli, dict) and selected_id != identity.todo_id:
        cli.pop("settlement_plan", None)
        cli.pop("next_cli_actions", None)
        cli.update(spend_allowed_now=False, spend_after_validation=False, settlement_resume_ref="$.settlement_resume")


def render_settlement_progress_markdown(payload: dict[str, Any]) -> list[str]:
    recovery = payload.get("settlement_recovery")
    if isinstance(recovery, dict):
        identity = recovery["settlement_identity"]
        label = "Pending settlement" if recovery.get("settlement_progress") else "Settlement readback"
        lines = [f"- {label}: `{identity['turn_instance_id']}`", recovery["instruction"]]
        if guard_workspace := recovery.get("recovery_guard_workspace_path"):
            lines.append(f"- Run the recovery guard from `{guard_workspace}`.")
        delivery_workspace = recovery.get("delivery_workspace_path")
        if delivery_workspace and delivery_workspace != guard_workspace:
            lines.append(f"- Delivery workspace for the retried writeback: `{delivery_workspace}`.")
        for command in recovery["next_cli_actions"]:
            lines.extend(["", "```sh", command, "```"])
        return lines
    if payload.get("settlement_recovery_error"):
        return [f"- Settlement recovery could not be read: {payload['settlement_recovery_error']}"]
    progress = payload.get("settlement_progress")
    if not isinstance(progress, dict):
        return []
    lines = [f"- settlement: `{progress.get('state')}`"]
    if progress.get("closeout_kind") == "typed_blocked_writeback_no_spend":
        lines.append("- closeout: typed blocked writeback; no quota slot spent")
    elif progress.get("closeout_kind") == "capability_duty_retired_no_spend":
        lines.append("- closeout: exact invalidated capability duty retired; no quota slot spent")
    owed = payload.get("settlement_owed")
    if isinstance(owed, dict):
        lines.extend([f"- settlement_owed: {owed['reason']}", "", "```sh", owed["command"], "```"])
    return lines


__all__ = [
    "SETTLEMENT_IDENTITY_SCHEMA_VERSION",
    "SETTLEMENT_PLAN_SCHEMA_VERSION",
    "SETTLEMENT_RECEIPT_SCHEMA_VERSION",
    "SettlementFailure",
    "SettlementFailureKind",
    "SettlementIdentity",
    "SettlementPlan",
    "SettlementReceipt",
    "SettlementResult",
    "SettlementStep",
    "SettlementStepKind",
    "build_codex_app_settlement_plan",
    "build_turn_scoped_cli_settlement_plan",
    "read_heartbeat_settlement",
    "read_heartbeat_settlements_settled_batch",
    "prefetch_admission_settlement_cache",
    "settlement_binding_args",
    "settlement_result_payload",
    "settlement_step_command",
    "turn_instance_arg",
]


def _readback_result(
    payload: Any,
    *,
    identity: bool = False,
) -> SettlementResult[Any]:
    if not isinstance(payload, Mapping):
        raise RuntimeError("TypeScript quota settlement readback result shape mismatch")
    result = payload.get("result")
    projection = payload.get("payload")
    if not isinstance(result, Mapping) or not isinstance(projection, Mapping):
        raise RuntimeError("TypeScript quota settlement readback result shape mismatch")
    return decode_settlement_result(
        result,
        value_decoder=(
            SettlementIdentity.from_runtime_payload if identity else None
        ),
        projection_payload=projection,
    )


def _optional_readback_record(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise RuntimeError("TypeScript quota settlement readback result shape mismatch")
    return dict(value)


def _optional_readback_text(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise RuntimeError("TypeScript quota settlement readback result shape mismatch")
    return value


def _semantic_replan_guard(value: Any) -> dict[str, Any] | None:
    guard = _optional_readback_record(value)
    if guard is None:
        return None
    scope = guard.get("scope")
    selected_obligation_id = guard.get("selected_obligation_id")
    selected_obligation_is_malformed = (
        selected_obligation_id is not None
        and not isinstance(selected_obligation_id, str)
    )
    legacy_guard_claims_selection = (
        scope == "legacy_unscoped" and selected_obligation_id is not None
    )
    if (
        guard.get("schema_version") != SEMANTIC_REPLAN_GUARD_SCHEMA
        or scope not in {"legacy_unscoped", "turn_guard"}
        or selected_obligation_is_malformed
        or legacy_guard_claims_selection
    ):
        raise RuntimeError("TypeScript semantic replan guard shape mismatch")
    result: dict[str, Any] = {
        "schema_version": SEMANTIC_REPLAN_GUARD_SCHEMA,
        "scope": str(scope),
        "selected_obligation_id": selected_obligation_id,
    }
    if "selected_capability_guard" in guard:
        capability = guard["selected_capability_guard"]
        if not isinstance(capability, dict) or selected_obligation_id is None:
            raise RuntimeError("selected capability guard requires a typed object and obligation")
        # The TS readback owner validates the schema and ids. Preserve the
        # selected authority evidence when adapting the receipt to refresh.
        result["selected_capability_guard"] = dict(capability)
    if "selected_review_source" in guard:
        review = guard["selected_review_source"]
        if not isinstance(review, dict) or selected_obligation_id is None:
            raise RuntimeError("selected review source requires a typed object and obligation")
        # Semantic eligibility and scalar bounds belong to the TS owner.
        result["selected_review_source"] = dict(review)
    return result


def _read_heartbeat_settlement_payload(
    runtime_root: Path,
    *,
    goal_id: str,
    fields: Mapping[str, Any],
    registry_path: Path | None,
    goal_ref: Mapping[str, Any] | None,
    source_admission: Mapping[str, Any] | None = None,
) -> Mapping[str, Any] | None:
    def read(admission: Mapping[str, Any] | None) -> Any:
        try:
            return effect_runtime_result(
                "quota.settlement.read",
                {
                    "schema_version": QUOTA_SETTLEMENT_READBACK_REQUEST_SCHEMA,
                    "runtime_root": str(runtime_root.expanduser()),
                    "goal_id": goal_id,
                    **fields,
                    **({"goal_ref": dict(goal_ref)} if goal_ref is not None else {}),
                    **(
                        {"source_admission": dict(admission)}
                        if admission is not None
                        else {}
                    ),
                },
                large_local_snapshot=True,
            )
        except EffectRuntimeRejected as exc:
            if exc.diagnostic_code == "heartbeat_receipt_identity_conflict":
                raise HeartbeatReceiptIdentityConflictError(str(exc)) from None
            if exc.diagnostic_code == "malformed_settlement_state":
                raise MalformedSettlementStateError(str(exc)) from None
            raise ValueError(str(exc)) from None

    if source_admission is not None:
        payload = read(source_admission)
    else:
        with quota_accounting_admission(
            runtime_root=runtime_root,
            registry_path=registry_path,
            goal_id=goal_id,
            goal_ref=goal_ref,
            operation="quota-settlement-read",
            lock_legacy_index=False,
        ) as admission:
            payload = read(admission)
    if not isinstance(payload, Mapping) or (
        payload.get("schema_version")
        != QUOTA_SETTLEMENT_READBACK_RESULT_SCHEMA
    ):
        raise RuntimeError("TypeScript quota settlement readback result shape mismatch")
    if payload.get("found") is False:
        if set(payload) != {"schema_version", "found"}:
            raise RuntimeError(
                "TypeScript quota settlement readback result shape mismatch"
            )
        return None
    if payload.get("found") is not True:
        raise RuntimeError("TypeScript quota settlement readback result shape mismatch")
    return payload


def read_quota_spend_precheck(
    runtime_root: Path,
    *,
    goal_id: str,
    agent_id: str | None,
    todo_id: str | None,
    turn_instance_id: str | None,
    replan_obligation_id: str | None = None,
    infer_turn_instance_id: bool = False,
    allow_unbound_binding: bool = False,
    registry_path: Path | None = None,
    goal_ref: Mapping[str, Any] | None = None,
    spend_request: Mapping[str, Any] | None = None,
) -> QuotaSpendPrecheck | None:
    """Read the identity and replay controls before building a fresh preview."""

    payload = _read_heartbeat_settlement_payload(
        runtime_root,
        goal_id=goal_id,
        fields={
            "agent_id": agent_id,
            "todo_id": todo_id,
            "turn_instance_id": turn_instance_id,
            "replan_obligation_id": replan_obligation_id,
            "infer_turn_instance_id": infer_turn_instance_id,
            "allow_unbound_binding": allow_unbound_binding,
            "spend_precheck": True,
            **({"spend_request": dict(spend_request)} if spend_request is not None else {}),
        },
        registry_path=registry_path,
        goal_ref=goal_ref,
    )
    if payload is None:
        return None
    spend_run_present = payload.get("spend_run_present")
    if not isinstance(spend_run_present, bool):
        raise RuntimeError("TypeScript quota spend precheck result shape mismatch")
    return QuotaSpendPrecheck(
        identity=_readback_result(payload.get("identity"), identity=True),
        settlement=_readback_result(payload.get("settlement")),
        progress=_optional_readback_record(payload.get("progress")),
        spend_run_present=spend_run_present,
        spend_request_rejection=(
            _readback_result(payload["spend_request_rejection"])
            if "spend_request_rejection" in payload else None
        ),
    )


def read_heartbeat_settlement(
    runtime_root: Path,
    *,
    goal_id: str,
    agent_id: str | None,
    todo_id: str | None,
    turn_instance_id: str | None,
    replan_obligation_id: str | None = None,
    infer_turn_instance_id: bool = False,
    allow_unbound_binding: bool = False,
    resolve_original_binding: bool = False,
    pending_closeout: bool = False,
    refresh_retry: dict[str, Any] | None = None,
    registry_path: Path | None = None,
    goal_ref: Mapping[str, Any] | None = None,
    source_admission: Mapping[str, Any] | None = None,
    borrow_source_admission: bool = False,
    heartbeat_reentry_guard: dict[str, Any] | None = None,
    include_record_bodies: bool = True,
    tolerate_malformed_history: bool = False,
    inbox_observed_directory_sha256: str | None = None,
    confirm_spend_ref: str | None = None,
) -> QuotaSettlementReadback | None:
    """Read one complete heartbeat settlement through the TS domain owner."""

    payload = _read_heartbeat_settlement_payload(
        runtime_root,
        goal_id=goal_id,
        fields={
            "agent_id": agent_id,
            "todo_id": todo_id,
            "turn_instance_id": turn_instance_id,
            "replan_obligation_id": replan_obligation_id,
            "infer_turn_instance_id": infer_turn_instance_id,
            "allow_unbound_binding": allow_unbound_binding,
            **(
                {"include_record_bodies": include_record_bodies}
                if include_record_bodies is not True
                else {}
            ),
            **(
                {"tolerate_malformed_history": True}
                if tolerate_malformed_history
                else {}
            ),
            **({"resolve_original_binding": True} if resolve_original_binding else {}),
            **({"confirm_spend_ref": confirm_spend_ref} if confirm_spend_ref is not None else {}),
            **({"pending_closeout": True} if pending_closeout else {}),
            **({"inbox_observed_directory_sha256": inbox_observed_directory_sha256}
               if inbox_observed_directory_sha256 is not None else {}),
            **({"refresh_retry": refresh_retry} if refresh_retry is not None else {}),
            **({"borrow_source_admission": True} if borrow_source_admission else {}),
            **(
                {"heartbeat_reentry_guard": heartbeat_reentry_guard}
                if heartbeat_reentry_guard is not None
                else {}
            ),
        },
        registry_path=registry_path,
        goal_ref=goal_ref,
        source_admission=source_admission,
    )
    if payload is None:
        return None
    workspace_causality = _optional_readback_record(
        payload.get("workspace_causality")
    )
    monitor_phase = payload.get("monitor_phase")
    replay_phase = payload.get("replay_phase")
    if monitor_phase not in {None, "poll_due", "settlement_pending", "settled"} or (
        replay_phase not in {None, "open", "settlement_pending", "settled"}
    ):
        raise RuntimeError("TypeScript quota settlement readback result shape mismatch")
    return QuotaSettlementReadback(
        identity=_readback_result(payload.get("identity"), identity=True),
        writeback=_readback_result(payload.get("writeback")),
        spend=_readback_result(payload.get("spend")),
        delivery=_readback_result(payload.get("delivery")),
        settlement=_readback_result(payload.get("settlement")),
        terminal_closeout=_readback_result(payload.get("terminal_closeout")),
        terminal_settlement=_readback_result(payload.get("terminal_settlement")),
        workspace_causality=(
            {str(key): str(value) for key, value in workspace_causality.items()}
            if workspace_causality is not None
            else None
        ),
        semantic_replan_guard=_semantic_replan_guard(
            payload.get("semantic_replan_guard")
        ),
        writeback_run=_optional_readback_record(payload.get("writeback_run")),
        refresh_recovery=_optional_readback_record(payload.get("refresh_recovery")),
        external_delivery=_optional_readback_record(payload.get("external_delivery")),
        progress=_optional_readback_record(payload.get("progress")),
        native_child_admission=_optional_readback_record(payload.get("native_child_admission")),
        heartbeat_reentry_qualification=_optional_readback_record(payload.get("heartbeat_reentry_qualification")),
        successor_replan_pending=payload.get("successor_replan_pending") is True,
        successor_supersede_writeback=payload.get("successor_supersede_writeback") is True,
        replan_execution_pending=payload.get("replan_execution_pending") is True,
        spend_run=_optional_readback_record(payload.get("spend_run")),
        heartbeat_receipt=_optional_readback_record(payload.get("heartbeat_receipt")),
        writeback_event=_optional_readback_record(payload.get("writeback_event")),
        spend_event=_optional_readback_record(payload.get("spend_event")),
        completion_event=_optional_readback_record(payload.get("completion_event")),
        supersede_event=_optional_readback_record(payload.get("supersede_event")),
        monitor_phase=(
            ReceiptBoundMonitorPhase(str(monitor_phase))
            if monitor_phase is not None
            else None
        ),
        replay_phase=(
            ReceiptBoundReplayPhase(str(replay_phase))
            if replay_phase is not None
            else None
        ),
        admission_recorded_at=_optional_readback_text(payload.get("admission_recorded_at")),
        admission_event_id=_optional_readback_text(payload.get("admission_event_id")),
        admission_next_action_basis=_optional_readback_text(payload.get("admission_next_action_basis")),
        prepared_lease=_optional_readback_record(payload.get("prepared_lease")),
        prepared_lease_required=payload.get("prepared_lease_required") is True,
        claim_lease_epoch=payload.get("claim_lease_epoch") if type(payload.get("claim_lease_epoch")) is int else None,
        legacy_claim_only_admission=payload.get("legacy_claim_only_admission") is True,
        native_inbox_directory_matches=payload["native_inbox_directory_matches"] is True
        if "native_inbox_directory_matches" in payload else None,
    )


def read_heartbeat_settlements_settled_batch(
    runtime_root: Path,
    *,
    goal_id: str,
    items: Sequence[Mapping[str, str | None]],
    tolerate_malformed_history: bool = False,
) -> list[bool]:
    """Check settled status for many admissions under one Goal snapshot per chunk."""
    if not items:
        return []
    resolved_root = runtime_root.expanduser().resolve()
    out: list[bool] = []
    with quota_accounting_admission(
        runtime_root=resolved_root,
        registry_path=None,
        goal_id=goal_id,
        goal_ref=None,
        operation="read",
    ) as admission:
        for start in range(0, len(items), _MAX_SETTLEMENT_BATCH_STATUS_ITEMS):
            chunk = items[start : start + _MAX_SETTLEMENT_BATCH_STATUS_ITEMS]
            wire_items = [
                {
                    "agent_id": item.get("agent_id"),
                    "todo_id": item.get("todo_id"),
                    "turn_instance_id": item.get("turn_instance_id"),
                    "replan_obligation_id": item.get("replan_obligation_id"),
                }
                for item in chunk
            ]
            try:
                payload = effect_runtime_result(
                    "quota.settlement.read",
                    {
                        "schema_version": QUOTA_SETTLEMENT_BATCH_STATUS_REQUEST_SCHEMA,
                        "runtime_root": str(resolved_root),
                        "goal_id": goal_id,
                        "tolerate_malformed_history": bool(tolerate_malformed_history),
                        "items": wire_items,
                        **({"source_admission": dict(admission)} if admission is not None else {}),
                    },
                    large_local_snapshot=True,
                )
                settled = payload.get("settled") if isinstance(payload, Mapping) else None
                if (
                    isinstance(settled, list)
                    and len(settled) == len(chunk)
                    and all(isinstance(flag, bool) for flag in settled)
                ):
                    out.extend(settled)
                else:
                    out.extend([False] * len(chunk))
            except Exception:
                out.extend([False] * len(chunk))
    return out


def prefetch_admission_settlement_cache(
    admissions: Iterable[Any],
    *,
    runtime_root: Path | None,
    settlement_cache: dict[tuple[str, str, str, str], bool],
) -> None:
    """Populate ``settlement_cache`` in one TS snapshot read per Goal."""
    if runtime_root is None:
        return
    try:
        resolved_target = runtime_root.expanduser().resolve()
    except (OSError, RuntimeError, ValueError):
        return
    by_goal: dict[str, list[tuple[tuple[str, str, str, str], dict[str, str | None]]]] = {}
    seen: set[tuple[str, str, str, str]] = set(settlement_cache.keys())
    for admission in admissions:
        raw_root = getattr(admission, "runtime_root", None)
        goal_id = getattr(admission, "goal_id", None)
        turn_id = getattr(admission, "turn_instance_id", None)
        if not raw_root or not goal_id or not turn_id:
            continue
        try:
            if Path(raw_root).expanduser().resolve() != resolved_target:
                continue
        except (OSError, RuntimeError, ValueError):
            continue
        agent_id = getattr(admission, "agent_id", None)
        todo_id = getattr(admission, "todo_id", None)
        cache_key = (goal_id, turn_id, agent_id or "", todo_id or "")
        if cache_key in seen:
            continue
        seen.add(cache_key)
        by_goal.setdefault(goal_id, []).append(
            (
                cache_key,
                {
                    "agent_id": agent_id,
                    "todo_id": todo_id,
                    "turn_instance_id": turn_id,
                    "replan_obligation_id": getattr(admission, "replan_obligation_id", None),
                },
            )
        )
    for goal_id, pairs in by_goal.items():
        if len(pairs) < 2:
            continue
        flags = read_heartbeat_settlements_settled_batch(
            resolved_target,
            goal_id=goal_id,
            items=[item for _, item in pairs],
            tolerate_malformed_history=True,
        )
        for (cache_key, _), flag in zip(pairs, flags, strict=True):
            settlement_cache[cache_key] = flag
