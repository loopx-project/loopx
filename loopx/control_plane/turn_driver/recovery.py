"""Shared orchestration around the typed Turn recovery decision."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from ...public_safe_text import TEXT_OWNER_CATEGORIES, classify_private_text
from .epoch_prefetch import reset_failed_turn_journal_with_epoch_metadata
from .session_recovery import (
    SessionBindingResolver,
    assess_failed_turn_retry_request,
)
from .turn_contract_generated import LoopXTurnResultKind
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


def inject_failed_turn_validation_remediation(
    request: Mapping[str, Any],
    journal: Mapping[str, Any],
    *,
    validation_reinvokes_host: bool,
) -> dict[str, Any]:
    """Attach public-safe retry remediation before clearing validation failure metadata."""

    updated_request = dict(request)
    if (
        not validation_reinvokes_host
        or journal.get("result_kind") != LoopXTurnResultKind.VALIDATION_FAILED.value
    ):
        return updated_request
    attempt_no = int(journal.get("host_attempt_count") or 1)
    prior_stage = str(journal.get("validation_stage") or "validation")
    safe_stage = (
        prior_stage
        if prior_stage
        and classify_private_text(prior_stage, categories=TEXT_OWNER_CATEGORIES) is None
        else "validation"
    )
    raw_reason = " ".join(str(journal.get("reason") or "").split())[:240]
    safe_reason = (
        raw_reason
        if raw_reason
        and classify_private_text(raw_reason, categories=TEXT_OWNER_CATEGORIES) is None
        else "prior Turn validation failed"
    )
    remediation = (
        f"Retry remediation: prior attempt #{attempt_no} on this Turn failed "
        f"{safe_stage} validation ({safe_reason}). Do NOT replay the rejected JSON "
        "result verbatim. For host_result_contract private-looking-value errors, "
        "replace any /tmp/..., /home/..., /Users/..., or /opt/... local paths, "
        "file:// URLs, internal/private/loopback/metadata addresses, raw SSH "
        "targets, or credential-like tokens in summary, recommended_action, "
        "next_action, vision_unchanged_reason, work_evidence, and "
        "validation_evidence with workspace-relative paths or logical artifact "
        "names before returning the corrected JSON result (verified ordinary public "
        "URLs required by the task remain allowed)."
    )
    updated_request["capability_instructions"] = [
        *(updated_request.get("capability_instructions") or ()),
        remediation,
    ]
    return updated_request


def prepare_failed_turn_retry(
    request: Mapping[str, Any],
    journal: dict[str, Any],
    *,
    validation_reinvokes_host: bool,
    completed_prefix: list[str],
    epoch_metadata: Mapping[str, Any],
) -> dict[str, Any]:
    """Inject validation retry remediation before resetting failed journal fields."""

    updated_request = inject_failed_turn_validation_remediation(
        request,
        journal,
        validation_reinvokes_host=validation_reinvokes_host,
    )
    reset_failed_turn_journal_with_epoch_metadata(
        journal,
        validation_reinvokes_host=validation_reinvokes_host,
        completed_prefix=completed_prefix,
        epoch_metadata=epoch_metadata,
    )
    return updated_request
