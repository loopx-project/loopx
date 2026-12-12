"""Typed LoopX Turn transaction planning and receipt validation."""

from __future__ import annotations
from .turn_contract_generated import LoopXTurnResultKind as LoopXTurnResultKind  # compatibility re-export

import json
from collections.abc import Mapping
from hashlib import sha256
from typing import Any

from ...turn_identity import normalize_turn_instance_id
from ..work_items.delivery_batch_scale import require_delivery_batch_scale
from ..work_items.delivery_outcome import (
    explain_turn_scoped_settlement_gap,
    require_delivery_outcome,
)
from ..effect_program import (
    SettlementIdentity,
    SettlementPlan,
    SettlementStep,
    SettlementStepKind,
    TURN_TRANSACTION_PHASES,
    TURN_BLOCKED_CLOSEOUT,
)

LOOPX_TURN_TRANSACTION_PLAN_SCHEMA_VERSION = "loopx_turn_transaction_plan_v0"
LOOPX_TURN_RESULT_SCHEMA_VERSION = "loopx_turn_result_v0"
LOOPX_TURN_RECEIPT_SCHEMA_VERSION = "loopx_turn_receipt_v0"
LOOPX_TURN_RECEIPT_VALIDATION_SCHEMA_VERSION = "loopx_turn_receipt_validation_v0"
LOOPX_TURN_EXECUTION_SCHEMA_VERSION = "loopx_turn_execution_v0"
HOST_PROGRESS_OBSERVATION_JSON_MAX_CHARS = 4_096
TRANSACTION_PHASES = TURN_TRANSACTION_PHASES
BLOCKED_TRANSACTION_PHASES = tuple(
    TURN_BLOCKED_CLOSEOUT if phase == "quota_spend" else phase for phase in TRANSACTION_PHASES
)

MATERIAL_RESULT_KINDS = {
    LoopXTurnResultKind.VALIDATED_PROGRESS,
    LoopXTurnResultKind.VALIDATED_COMPLETION,
    LoopXTurnResultKind.REPAIR_REQUIRED,
    LoopXTurnResultKind.REPLAN_REQUIRED,
}
NO_SPEND_RESULT_KINDS = {
    LoopXTurnResultKind.USER_ACTION_REQUIRED,
    LoopXTurnResultKind.WAIT,
    LoopXTurnResultKind.ITERATION_FAILED,
    LoopXTurnResultKind.HOST_FAILURE,
    LoopXTurnResultKind.VALIDATION_FAILED,
    LoopXTurnResultKind.WRITEBACK_FAILED,
    LoopXTurnResultKind.QUOTA_SPEND_FAILED,
}
STOP_RESULT_KINDS = {
    LoopXTurnResultKind.USER_ACTION_REQUIRED,
    LoopXTurnResultKind.WAIT,
    LoopXTurnResultKind.ITERATION_FAILED,
}
FAILURE_PHASES = {
    LoopXTurnResultKind.HOST_FAILURE: "host_execute",
    LoopXTurnResultKind.VALIDATION_FAILED: "validation",
    LoopXTurnResultKind.WRITEBACK_FAILED: "durable_writeback",
    LoopXTurnResultKind.QUOTA_SPEND_FAILED: "quota_spend",
    LoopXTurnResultKind.TERMINAL_CLOSEOUT_FAILED: "terminal_closeout",
}


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _canonical_hash(value: Any) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return "sha256:" + sha256(encoded).hexdigest()


def loopx_turn_execution_committed(execution: Mapping[str, Any]) -> bool:
    """Return whether one public execution completed its durable transaction."""

    validation = _mapping(execution.get("validation"))
    receipt = _mapping(execution.get("receipt"))
    effects = _mapping(execution.get("effects"))
    return bool(
        execution.get("status") == "committed"
        and receipt.get("status") == "committed"
        and validation.get("status") in {"passed", "progress"}
        and effects.get("state_written") is True
        and effects.get("quota_spent") is True
    )


def loopx_turn_execution_recovery_required(
    execution: Mapping[str, Any],
) -> bool:
    """Return whether a failed public execution requests repair or replan."""

    validation = _mapping(execution.get("validation"))
    receipt = _mapping(execution.get("receipt"))
    recovery_kind = (
        validation.get("recovery_kind")
        or receipt.get("result_kind")
        or execution.get("result_kind")
    )
    return bool(
        recovery_kind in {"repair_required", "replan_required"}
        and (
            validation.get("status") == "failed"
            or receipt.get("failed_phase")
            or execution.get("status") in {"failed", "validation_failed"}
        )
    )


def loopx_turn_execution_has_durable_effects(
    execution: Mapping[str, Any],
) -> bool:
    """Return whether an execution wrote state or spent quota."""

    effects = _mapping(execution.get("effects"))
    return bool(
        effects.get("state_written") is True or effects.get("quota_spent") is True
    )


def build_loopx_turn_transaction_plan(
    *,
    planned: bool,
    lineage: Mapping[str, str],
    host: str,
    execution_mode: str,
    session_action: str,
    scheduler_owner: str = "none",
    turn_instance_id: str | None = None,
    goal_ref: Mapping[str, object] | None = None,
    settlement_identity: SettlementIdentity | None = None,
) -> dict[str, Any]:
    normalized_instance_id = normalize_turn_instance_id(turn_instance_id)
    if (
        normalized_instance_id is None
        and settlement_identity is not None
        and settlement_identity.todo_id is None
        and settlement_identity.turn_instance_id
    ):
        normalized_instance_id = normalize_turn_instance_id(settlement_identity.turn_instance_id)
    identity = {
        "lineage": dict(lineage),
        "host": host,
        "execution_mode": execution_mode,
        "scheduler_owner": scheduler_owner,
        "session_action": session_action,
    }
    if normalized_instance_id is not None:
        identity["turn_instance_id"] = normalized_instance_id
    if goal_ref is not None:
        identity["goal_ref"] = dict(goal_ref)
    turn_key = _canonical_hash(identity)
    settlement_identity = settlement_identity or SettlementIdentity(
        goal_id=str(lineage.get("goal_id") or ""),
        agent_id=str(lineage.get("agent_id") or ""),
        todo_id=str(lineage.get("todo_id") or ""),
        turn_instance_id=normalized_instance_id or turn_key,
    )
    effect_ref = "$.identity.effect_id"
    settlement_plan = SettlementPlan(
        identity=settlement_identity,
        steps=(
            SettlementStep(
                kind=SettlementStepKind.VALIDATION,
                owner="turn_driver",
                precondition="typed host result passed independent task validation",
                idempotency_key_ref=effect_ref,
                expected_receipt="validation_receipt",
            ),
            SettlementStep(
                kind=SettlementStepKind.DURABLE_WRITEBACK,
                owner="turn_driver_callback_adapter",
                precondition="validation receipt exists",
                idempotency_key_ref=effect_ref,
                expected_receipt="durable_writeback_receipt",
            ),
            SettlementStep(
                kind=SettlementStepKind.QUOTA_SPEND,
                owner="turn_driver_callback_adapter",
                precondition="matching durable writeback receipt exists",
                idempotency_key_ref=effect_ref,
                expected_receipt="quota_spend_receipt",
            ),
            SettlementStep(
                kind=SettlementStepKind.TERMINAL_CLOSEOUT,
                owner="turn_driver_callback_adapter",
                precondition=(
                    "validated completion durably declares no_followup and "
                    "matching quota spend receipt exists"
                ),
                idempotency_key_ref=effect_ref,
                expected_receipt="terminal_closeout_receipt",
                conditional=True,
            ),
        ),
    )
    plan: dict[str, Any] = {
        "schema_version": LOOPX_TURN_TRANSACTION_PLAN_SCHEMA_VERSION,
        "status": "planned" if planned else "not_applicable",
        "turn_key": turn_key,
        "phases": list(TRANSACTION_PHASES) if planned else [],
        "commit_policy": "result<validate<writeback<spend;apply<ack;cadence:no-spend",
        "receipt_seed": {
            "schema_version": LOOPX_TURN_RECEIPT_SCHEMA_VERSION,
            "status": "not_executed",
            "next_phase": TRANSACTION_PHASES[0] if planned else None,
        },
    }
    if planned:
        plan["settlement_plan"] = settlement_plan.as_dict()
        if goal_ref is not None:
            plan["settlement_plan"]["goal_ref"] = dict(goal_ref)
    if normalized_instance_id is not None:
        plan["turn_instance_id"] = normalized_instance_id
    if goal_ref is not None:
        plan["goal_ref"] = dict(goal_ref)
    return plan


def normalize_material_delivery(
    transaction: Mapping[str, Any], result: Mapping[str, Any], *,
    kind: LoopXTurnResultKind | None, from_journal: bool, errors: list[str],
) -> tuple[dict[str, str], dict[str, Any] | None]:
    """Validate new observations against the exact subject. Persisted effects require readback."""
    normalized: dict[str, str] = {}
    progress_observation = None
    raw_progress = result.get("progress_observation_json", "")
    try:
        from ..work_items.progress_observation import normalize_progress_observation

        if from_journal and "progress_observation" in result:
            if "progress_observation_json" in result:
                raise ValueError("cached progress observation cannot also supply JSON")
            progress_observation = normalize_progress_observation(result["progress_observation"])
        elif not isinstance(raw_progress, str):
            raise ValueError("progress_observation_json must be a JSON string")
        elif raw_progress.strip():
            if len(raw_progress) > HOST_PROGRESS_OBSERVATION_JSON_MAX_CHARS:
                raise ValueError("progress_observation_json exceeds the Host result limit")
            progress_observation = normalize_progress_observation(json.loads(raw_progress))
    except (TypeError, ValueError) as exc:
        errors.append(f"invalid progress observation: {exc}")
    try:
        normalized["delivery_batch_scale"] = require_delivery_batch_scale(
            result.get("delivery_batch_scale")
        ).value
    except ValueError as exc:
        errors.append(str(exc))
    try:
        normalized["delivery_outcome"] = require_delivery_outcome(
            result.get("delivery_outcome")
        ).value
        if not from_journal:
            identity = _mapping(_mapping(transaction.get("settlement_plan")).get("identity"))
            if (normalized["delivery_outcome"] == "outcome_gap"
                    and kind is LoopXTurnResultKind.VALIDATED_COMPLETION):
                errors.append("outcome_gap cannot complete a Todo")
            settlement_gap = explain_turn_scoped_settlement_gap(
                normalized["delivery_outcome"], progress_observation,
                work_item_id=identity.get("todo_id"),
                replan_obligation_id=identity.get("replan_obligation_id"),
            )
            if settlement_gap:
                errors.append(settlement_gap)
    except ValueError as exc:
        errors.append(str(exc))
    return normalized, progress_observation


def _result_kind(value: Any, errors: list[str]) -> LoopXTurnResultKind | None:
    try:
        return LoopXTurnResultKind(str(value or ""))
    except ValueError:
        errors.append("unsupported execution result kind")
        return None


def _completed_phases(value: Any, errors: list[str], order: tuple[str, ...]) -> list[str]:
    if not isinstance(value, list):
        errors.append("completed_phases must be a list")
        return []
    phases = [str(item) for item in value]
    expected = list(order[: len(phases)])
    if phases != expected:
        errors.append("completed_phases must be an ordered transaction prefix")
    return phases


def _settlement_identity(
    transaction_plan: Mapping[str, Any],
    errors: list[str],
) -> dict[str, str]:
    settlement_plan = _mapping(transaction_plan.get("settlement_plan"))
    identity = _mapping(settlement_plan.get("identity"))
    normalized = {
        "goal_id": str(identity.get("goal_id") or ""),
        "agent_id": str(identity.get("agent_id") or ""),
        "todo_id": str(identity.get("todo_id") or ""),
        "effect_id": str(identity.get("effect_id") or ""),
    }
    if (
        identity.get("replan_obligation_id") is not None
        or identity.get("request_subject") is not None
        or identity.get("work_lane_obligation_id") is not None
    ):
        try:
            parsed = SettlementIdentity.from_runtime_payload(identity)
        except RuntimeError:
            errors.append("transaction plan is missing its typed settlement identity")
        else:
            if parsed.request_subject is not None:
                normalized["request_binding_id"] = parsed.binding_id
            elif parsed.work_lane_obligation_id is not None:
                normalized["work_lane_obligation_id"] = str(parsed.work_lane_obligation_id)
            else:
                normalized["replan_obligation_id"] = str(parsed.replan_obligation_id)
    elif not all(normalized.values()):
        errors.append("transaction plan is missing its typed settlement identity")
    return normalized


def require_loopx_turn_completion_outcome(
    completion: Any,
    *,
    expected_todo_id: str,
) -> dict[str, Any]:
    """Validate the durable Todo lifecycle outcome of a completed Turn."""

    if not isinstance(completion, Mapping):
        raise TypeError("validated completion is missing its durable Todo outcome")
    todo_id = str(completion.get("todo_id") or "")
    if not expected_todo_id or todo_id != expected_todo_id:
        raise ValueError("validated completion is missing its durable Todo outcome")
    continuation = str(completion.get("continuation") or "")
    if continuation not in {"successor", "active_goal", "no_followup"}:
        raise ValueError("validated completion has an invalid continuation outcome")
    outcome: dict[str, Any] = {
        "todo_id": todo_id,
        "continuation": continuation,
    }
    if continuation == "successor":
        successor_ids = completion.get("successor_todo_ids")
        if (
            not isinstance(successor_ids, list)
            or not successor_ids
            or not all(isinstance(item, str) and item for item in successor_ids)
        ):
            raise ValueError("successor completion requires successor Todo ids")
        outcome["successor_todo_ids"] = list(successor_ids)
    return outcome


def validate_loopx_turn_receipt(
    transaction_plan: Mapping[str, Any],
    execution_result: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate one public-safe host result against its transaction plan."""

    plan = _mapping(transaction_plan)
    result = _mapping(execution_result)
    errors: list[str] = []
    if plan.get("schema_version") != LOOPX_TURN_TRANSACTION_PLAN_SCHEMA_VERSION:
        errors.append("unsupported transaction plan schema")
    if plan.get("status") != "planned":
        errors.append("transaction plan is not executable")
    if result.get("schema_version") != LOOPX_TURN_RESULT_SCHEMA_VERSION:
        errors.append("unsupported execution result schema")

    turn_key = str(plan.get("turn_key") or "")
    if not turn_key or str(result.get("turn_key") or "") != turn_key:
        errors.append("execution result turn_key does not match the transaction plan")
    settlement_identity = _settlement_identity(plan, errors)

    kind = _result_kind(result.get("result_kind"), errors)
    blocked = result.get("closeout_kind") == TURN_BLOCKED_CLOSEOUT
    order = BLOCKED_TRANSACTION_PHASES if blocked else TRANSACTION_PHASES
    completed = _completed_phases(result.get("completed_phases"), errors, order)
    if blocked:
        from ..work_items.delivery_outcome import qualifies_turn_scoped_blocker_settlement

        if (kind not in MATERIAL_RESULT_KINDS or kind is LoopXTurnResultKind.VALIDATED_COMPLETION
                or TURN_BLOCKED_CLOSEOUT not in completed
                or not qualifies_turn_scoped_blocker_settlement(
                    result.get("delivery_outcome"), result.get("progress_observation"),
                    work_item_id=settlement_identity.get("todo_id") or None,
                    replan_obligation_id=settlement_identity.get("replan_obligation_id"),
                )):
            errors.append("blocked closeout requires its bound observation and cannot complete a Todo")
    failed_phase = str(result.get("failed_phase") or "") or None
    expected_next = order[len(completed)] if len(completed) < len(order) else None

    terminal_closeout_failure = bool(
        failed_phase == "terminal_closeout"
        and kind is LoopXTurnResultKind.TERMINAL_CLOSEOUT_FAILED
        and completed == list(TRANSACTION_PHASES[:5])
    )
    if failed_phase and failed_phase != expected_next and not terminal_closeout_failure:
        errors.append("failed_phase must be the next uncompleted transaction phase")
    if failed_phase and kind not in FAILURE_PHASES:
        errors.append("failed_phase is only valid for a typed failure result")
    if kind in FAILURE_PHASES and failed_phase != FAILURE_PHASES[kind]:
        errors.append(f"{kind.value} must declare failed_phase={FAILURE_PHASES[kind]}")
    if kind in MATERIAL_RESULT_KINDS and "validation" not in completed:
        errors.append("material result requires completed validation")
    if kind in NO_SPEND_RESULT_KINDS and "quota_spend" in completed:
        errors.append(f"{kind.value} cannot spend quota")

    ok = not errors
    fully_committed = completed == list(order)
    failed = kind in FAILURE_PHASES if kind is not None else False
    stopped = kind in STOP_RESULT_KINDS if kind is not None else False
    status = (
        "invalid"
        if not ok
        else "failed"
        if failed
        else "stopped"
        if stopped
        else "committed"
        if fully_committed
        else "validated"
        if "validation" in completed
        else "in_progress"
    )
    return {
        "ok": ok,
        "schema_version": LOOPX_TURN_RECEIPT_VALIDATION_SCHEMA_VERSION,
        "turn_key": turn_key or None,
        "lineage": {
            "goal_id": settlement_identity["goal_id"],
            "agent_id": settlement_identity["agent_id"],
            "todo_id": settlement_identity["todo_id"],
            **({"replan_obligation_id": settlement_identity["replan_obligation_id"]}
               if settlement_identity.get("replan_obligation_id") else {}),
            **({"request_binding_id": settlement_identity["request_binding_id"]}
               if settlement_identity.get("request_binding_id") else {}),
            **({"work_lane_obligation_id": settlement_identity["work_lane_obligation_id"]}
               if settlement_identity.get("work_lane_obligation_id") else {}),
        },
        "settlement_effect_id": settlement_identity["effect_id"] or None,
        **({"closeout_kind": TURN_BLOCKED_CLOSEOUT} if blocked and ok else {}),
        "result_kind": kind.value if kind is not None else None,
        "completed_phases": completed,
        "failed_phase": failed_phase,
        "status": status,
        "next_phase": (
            None
            if fully_committed or (ok and stopped)
            else failed_phase or expected_next
        ),
        "commit_eligibility": {
            "writeback": ok
            and kind in MATERIAL_RESULT_KINDS
            and "validation" in completed,
            "quota_spend": (
                ok
                and kind in MATERIAL_RESULT_KINDS
                and not blocked
                and "durable_writeback" in completed
            ),
            "scheduler_ack": ok and "scheduler_apply" in completed,
        },
        "errors": errors,
    }
