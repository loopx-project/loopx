"""Shared orchestration around the typed Turn recovery decision."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .replan_successor import is_todoless_autonomous_replan_plan
from .session_recovery import (
    SessionBindingResolver,
    assess_failed_turn_retry_request,
)
from .turn_journal_runtime import interpret_turn_journal_projection


LOOPX_TURN_RECOVERY_AUDIT_SCHEMA_VERSION = "loopx_turn_recovery_audit_v0"


class TurnRecoveryBlockedError(ValueError):
    """A typed journal recovery refusal with its public-safe decision."""

    def __init__(self, decision: Mapping[str, Any], message: str) -> None:
        super().__init__(message)
        self.decision = dict(decision)


@dataclass(frozen=True)
class TurnRecoveryAssessment:
    """One typed decision plus the request and provider check it consumed."""

    inspection: dict[str, object]
    decision: dict[str, Any]
    request: dict[str, Any]
    error: ValueError | None


def assess_existing_turn_recovery(
    journal: Mapping[str, Any],
    request: Mapping[str, Any],
    *,
    goal_id: str,
    agent_id: str,
    turn_key: str,
    retry_failed: bool,
    session_binding_resolver: SessionBindingResolver | None,
    assess_session: bool = True,
    session_recovery_check: Mapping[str, Any] | None = None,
    recovery_error: ValueError | None = None,
) -> TurnRecoveryAssessment:
    """Ask the TS-owned decision once, after any relevant Host Session check."""

    resolved_request = dict(request)
    resolved_check = (
        dict(session_recovery_check)
        if isinstance(session_recovery_check, Mapping)
        else None
    )
    resolved_error = recovery_error
    if assess_session and journal.get("status") == "failed" and retry_failed:
        resolved_request, resolved_check, resolved_error = (
            assess_failed_turn_retry_request(
                request,
                journal,
                session_binding_resolver=session_binding_resolver,
            )
        )
        remediation = host_result_contract_retry_remediation(journal)
        if remediation:
            resolved_request["retry_remediation"] = remediation
    inspection = interpret_turn_journal_projection(
        journal,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_key=turn_key,
        retry_failed=retry_failed,
        session_recovery_check=resolved_check,
    )
    decision_value = inspection.get("recovery_decision")
    if not isinstance(decision_value, Mapping):
        raise RuntimeError("Turn journal recovery decision shape mismatch")
    return TurnRecoveryAssessment(
        inspection=inspection,
        decision=dict(decision_value),
        request=resolved_request,
        error=resolved_error,
    )


def require_turn_recovery_continuation(
    assessment: TurnRecoveryAssessment,
) -> dict[str, Any]:
    """Return the reconciled request or raise the decision-bearing refusal."""

    if assessment.decision.get("action") == "continue":
        return dict(assessment.request)
    message = (
        str(assessment.error)
        if assessment.error is not None
        else "LoopX Turn journal recovery is blocked"
    )
    if assessment.decision.get("reason") == "host_outcome_unknown":
        message = (
            "Original Host attempt outcome is unknown; reconcile its execution and "
            "downstream effects before retrying. Preserve the original Turn journal."
        )
    raise TurnRecoveryBlockedError(assessment.decision, message)


def _is_autonomous_replan_plan(plan: Mapping[str, Any]) -> bool:
    if is_todoless_autonomous_replan_plan(plan):
        return True
    tx = plan.get("transaction")
    settlement = tx.get("settlement_plan") if isinstance(tx, Mapping) else None
    identity = settlement.get("identity") if isinstance(settlement, Mapping) else None
    return isinstance(identity, Mapping) and identity.get("binding_kind") == "autonomous_replan"


def _redact_remediation_detail(raw: object, *, limit: int = 240) -> str:
    from ..runtime.public_safety import PUBLIC_SAFE_LOCAL_PATH_PATTERNS, compact_text

    text = str(raw or "").strip()
    for pattern in PUBLIC_SAFE_LOCAL_PATH_PATTERNS:
        text = pattern.sub("<local-path-redacted>", text)
    return compact_text(text, limit=limit)


def host_result_contract_retry_remediation(
    journal: Mapping[str, Any],
) -> str | None:
    """Return concise, redacted retry guidance when a prior Turn attempt failed."""
    plan = journal.get("plan")
    autonomous_replan = isinstance(plan, Mapping) and _is_autonomous_replan_plan(plan)

    if journal.get("validation_stage") == "host_result_contract":
        reason = str(journal.get("reason") or "").strip()
        detail = f" ({_redact_remediation_detail(reason, limit=200)})" if reason else ""
        if autonomous_replan:
            if not (isinstance(plan, Mapping) and is_todoless_autonomous_replan_plan(plan)):
                return None
            return (
                f"Prior host_result_contract failed on a Todo-less autonomous_replan Turn{detail}. "
                "Set result_kind='replan_required' and supply a valid replan_successor_json "
                "(mode='create_successor' with concise text <= 600 chars, or mode='settle_no_followup' "
                "with agent_vision.state='no_followup' and path_delta.outcome='stop')."
            )
        return (
            f"Prior host_result_contract failed{detail}. "
            "Do not replay the rejected JSON unchanged: fix the rejected fields "
            "(keep summary, work_evidence, and validation_evidence public-safe without "
            "raw host/temp paths or secrets) before returning the JSON result."
        )
    receipt = journal.get("receipt")
    failed_phase = receipt.get("failed_phase") if isinstance(receipt, Mapping) else None
    task_validation = journal.get("task_validation")
    if (
        failed_phase == "validation"
        or journal.get("validation_stage") == "task_postcondition"
        or (isinstance(task_validation, Mapping) and task_validation.get("ok") is False)
    ):
        raw_summary = (
            (task_validation.get("summary") if isinstance(task_validation, Mapping) else None)
            or journal.get("reason")
            or "independent task validation failed"
        )
        safe_summary = _redact_remediation_detail(raw_summary, limit=240)
        if autonomous_replan:
            return (
                f"Prior autonomous_replan validation failed: {safe_summary}. "
                "Fix the rejected fields (keep replan_successor_json.text <= 600 chars, and when "
                "changing durable vision fields include path_delta with "
                "schema_version='goal_path_delta_v0' and outcome='replan' or omit agent_vision_json)."
            )
        return (
            f"Prior task validation failed: {safe_summary}. "
            "Address the failing validation requirement before returning a completion or progress result."
        )
    settlement = journal.get("settlement_result")
    failure = settlement.get("failure") if isinstance(settlement, Mapping) else None
    if (
        journal.get("result_kind") == "writeback_failed"
        or failed_phase == "durable_writeback"
        or (isinstance(failure, Mapping) and failure.get("step_kind") == "durable_writeback")
    ):
        raw_reason = (
            (failure.get("reason") if isinstance(failure, Mapping) else None)
            or journal.get("reason")
            or "durable writeback rejected"
        )
        safe_reason = _redact_remediation_detail(raw_reason, limit=240)
        if autonomous_replan:
            return (
                f"Prior autonomous_replan writeback was rejected: {safe_reason}. "
                "Fix the rejected vision/path_delta or replan payload before retrying."
            )
        return (
            f"Prior durable writeback was rejected: {safe_reason}. "
            "Fix the rejected payload before retrying."
        )
    return None


def build_turn_recovery_audit(
    decision: Mapping[str, Any],
    journal: Mapping[str, Any],
    *,
    status: str,
    host_invoked: bool | None,
) -> dict[str, Any]:
    """Build the allowlisted planned-versus-actual recovery record."""

    return {
        "schema_version": LOOPX_TURN_RECOVERY_AUDIT_SCHEMA_VERSION,
        "planned": dict(decision),
        "actual": {
            "status": status,
            "journal_status": str(journal.get("status") or ""),
            "completed_phases": [
                str(phase) for phase in list(journal.get("completed_phases") or [])
            ],
            "host_invoked": host_invoked,
        },
    }
