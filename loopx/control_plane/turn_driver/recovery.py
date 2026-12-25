"""Shared orchestration around the typed Turn recovery decision."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

from ...file_lock import LOCK_HOLDER_DEAD, LOCK_HOLDER_RELEASED, lock_holder_liveness
from ...runtime import validate_goal_id_path_segment
from ..quota.error_codes import HeartbeatReceiptIdentityConflictError
from .decision_capture import stage_turn_decision_capture
from .execution_readback import project_codex_role_observation
from ..quota.turn_envelope import COMPLETE_TURN_PLAN_SCHEMA_VERSION
from .journal_store import (
    load_turn_journal,
    project_host_attempt_runtime,
    project_host_attempt_usage,
    turn_journal_path,
)
from .replan_successor import (
    REPLAN_SUCCESSOR_TEXT_MAX_CHARS,
    is_todoless_autonomous_replan_plan,
    plan_requires_replan_successor,
    validation_retry_reinvokes_host,
)
from .session_recovery import (
    SessionBindingResolver,
    assess_failed_turn_retry_request,
)
from ..work_items.work_item_regular_file_io import read_regular_file_bytes
from .transaction import HOST_PROGRESS_OBSERVATION_JSON_MAX_CHARS, LOOPX_TURN_RESULT_SCHEMA_VERSION, TRANSACTION_PHASES
from .turn_journal_runtime import interpret_turn_journal_projection

_MAX_RECOVERY_REGISTRY_BYTES = 16 * 1024 * 1024


LOOPX_TURN_RECOVERY_AUDIT_SCHEMA_VERSION = "loopx_turn_recovery_audit_v0"
CLI_START_REPLAY_GUIDANCE = "Use --resume-turn-instance-id to inspect or recover the original Turn."

_REPLAN_FIELD_REPAIR = (
    f"Fix the rejected fields. Keep replan_successor_json.text <= {REPLAN_SUCCESSOR_TEXT_MAX_CHARS} chars. "
    "When changing durable vision fields, include path_delta with "
    "schema_version='goal_path_delta_v0' and outcome='replan'."
)


@dataclass(frozen=True)
class CliStartReplay:
    turn_key: str
    identity: Mapping[str, object]
    start_sha256: str

    def require_plan(self, plan: object) -> None:
        if not isinstance(plan, Mapping) or not plan.get("cli_start_sha256"):
            raise ValueError(f"The original CLI start cannot be verified. {CLI_START_REPLAY_GUIDANCE}")
        transaction = plan.get("transaction")
        if not isinstance(transaction, Mapping) or transaction.get("turn_key") != self.turn_key:
            raise HeartbeatReceiptIdentityConflictError("Host dispatch key and Turn journal disagree")
        settlement = transaction.get("settlement_plan")
        if not isinstance(settlement, Mapping) or settlement.get("identity") != self.identity:
            raise HeartbeatReceiptIdentityConflictError("Host dispatch journal and Turn receipt disagree")
        if plan["cli_start_sha256"] != self.start_sha256:
            raise HeartbeatReceiptIdentityConflictError(
                f"This Turn instance belongs to a different CLI invocation. {CLI_START_REPLAY_GUIDANCE}"
            )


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


def host_attempt_requirements(
    journal: Mapping[str, Any] | None, *, terminal_role_replay: bool = False,
) -> tuple[bool, bool, Mapping[str, Any] | None]:
    """Choose the Host attempt, result retry and recorded complete input."""
    if journal is None:
        if terminal_role_replay:
            raise ValueError("The original role Turn has no terminal receipt")
        return True, False, None
    receipt = journal.get("receipt")
    retry_validation = (
        journal.get("status") == "failed"
        and isinstance(receipt, Mapping)
        and receipt.get("failed_phase") == "validation"
        and validation_retry_reinvokes_host(journal)
    )
    needs_host = retry_validation or "typed_result" not in list(journal.get("completed_phases") or [])
    recorded = journal.get("plan")
    if isinstance(recorded, Mapping) and recorded.get("schema_version") == COMPLETE_TURN_PLAN_SCHEMA_VERSION:
        return needs_host, retry_validation, recorded
    return needs_host, retry_validation, None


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


def accept_recovered_host_result(
    journal: dict[str, Any], plan: Mapping[str, Any], result: Mapping[str, Any] | None, *,
    validator: Callable[..., dict[str, Any]], completion_lifecycle_configured: bool,
    persist_journal: Callable[[Mapping[str, Any]], None],
) -> bool:
    if result is None:
        return False
    validation = validator(plan, result, completion_lifecycle_configured=completion_lifecycle_configured)
    if not validation.get("ok"):
        return False
    accepted = validation["result"]
    journal.update(host_result=accepted, result_kind=accepted["result_kind"],
        completed_phases=list(TRANSACTION_PHASES[:2]))
    persist_journal(journal)
    return True


def assess_locked_turn_recovery(
    journal: Mapping[str, Any], request: Mapping[str, Any], *,
    goal_id: str, agent_id: str, turn_key: str, retry_failed: bool,
    session_binding_resolver: SessionBindingResolver | None,
    recover_original_result: Callable[[], bool],
    terminal_role_replay: bool = False,
) -> tuple[TurnRecoveryAssessment, bool]:
    """Reassess under the caller's journal lock after an original result is proven."""
    assess = partial(assess_existing_turn_recovery, journal, request,
        goal_id=goal_id, agent_id=agent_id, turn_key=turn_key, retry_failed=retry_failed,
        session_binding_resolver=session_binding_resolver)
    assessment = assess()
    if terminal_role_replay:
        if (assessment.decision.get("action"), assessment.decision.get("reason")) != (
            "return_existing", "terminal_result_retained",
        ):
            raise ValueError("The original role Turn has no valid terminal receipt")
        return assessment, False
    if assessment.decision.get("reason") == "host_outcome_unknown" and recover_original_result():
        return assess(), True
    return assessment, False


def inspect_loopx_turn_journal(
    runtime_root: Path,
    *,
    goal_id: str,
    agent_id: str,
    turn_key: str,
    retry_failed: bool = False,
    session_binding_resolver: SessionBindingResolver | None = None,
    require_decision_capture: bool = False,
    controller_attachment: tuple[Path, str] | None = None,
) -> dict[str, object]:
    """Inspect one canonical Turn journal without granting execution authority."""

    from .executor import build_loopx_turn_host_request

    safe_goal_id = validate_goal_id_path_segment(goal_id)
    if not agent_id or agent_id != agent_id.strip():
        raise ValueError("agent_id must be a non-empty exact identity")
    path = turn_journal_path(
        runtime_root,
        goal_id=safe_goal_id,
        turn_key=turn_key,
    )
    try:
        # Execution retains the mutation lock while the Host is running.
        journal = load_turn_journal(path)
        if journal is None:
            raise ValueError("LoopX Turn journal does not exist")

        request: dict[str, Any] = {}
        session_check = None
        recovery_error = None
        assess_session = True
        if retry_failed and journal.get("status") == "failed":
            plan = journal.get("plan")
            if isinstance(plan, Mapping):
                try:
                    request = build_loopx_turn_host_request(plan)
                except (TypeError, ValueError) as exc:
                    assess_session = False
                    recovery_error = ValueError("failed-Turn Host request is invalid")
                    session_check = {
                        "kind": "host_session_binding",
                        "outcome": "failed",
                        "reason": "host_request_invalid",
                    }
                    recovery_error.__cause__ = exc

        assessment = assess_existing_turn_recovery(
            journal,
            request,
            goal_id=safe_goal_id,
            agent_id=agent_id,
            turn_key=turn_key,
            retry_failed=retry_failed,
            session_binding_resolver=session_binding_resolver,
            assess_session=assess_session,
            session_recovery_check=session_check,
            recovery_error=recovery_error,
        )
        if controller_attachment is not None:
            from .codex_role_continuity import require_original_controller_attachment

            if assessment.inspection.get("journal_consistent") is not True:
                raise ValueError("Cannot attach to an inconsistent Turn journal")
            registry_path, session_id = controller_attachment
            registry_path = registry_path.expanduser().resolve()
            input_enabled = journal["plan"]["host"].get("codex_role_operator_input") is True
            registry_bytes = (
                read_regular_file_bytes(
                    registry_path,
                    max_bytes=_MAX_RECOVERY_REGISTRY_BYTES,
                    label="controller registry",
                    allow_hard_links=True,
                )
                if input_enabled
                else None
            )
            require_original_controller_attachment(
                journal, runtime_root=runtime_root, registry_path=registry_path,
                goal_id=safe_goal_id, session_id=session_id,
            )
            if registry_bytes is not None:
                from ...registry import find_registry_goal
                from ..effect_runtime import effect_runtime_result
                from ..goals.activation import goal_activation_state
                from ..goals.activation_service import goal_activation_source_fingerprint
                from ..projects.registry_codec import decode_project_registry

                if (
                    read_regular_file_bytes(
                        registry_path,
                        max_bytes=_MAX_RECOVERY_REGISTRY_BYTES,
                        label="controller registry",
                        allow_hard_links=True,
                    )
                    != registry_bytes
                ):
                    raise ValueError("Goal registration changed during the Controller read")
                goal = find_registry_goal(decode_project_registry(registry_bytes), safe_goal_id)
                if goal is not None:
                    assessment.inspection["controller_goal_activation"] = {
                        "state": goal_activation_state(goal).value,
                        "title": goal.get("display_name") or goal.get("title") or safe_goal_id,
                        "source_fingerprint": goal_activation_source_fingerprint(
                            goal_id=safe_goal_id, source_registry=registry_path, source_bytes=registry_bytes,
                        ),
                    }
                assessment.inspection["controller_input_enabled"] = True
                if assessment.inspection.get("journal_status") == "in_progress":
                    holder, _ = lock_holder_liveness(path)
                    if holder in {LOCK_HOLDER_DEAD, LOCK_HOLDER_RELEASED}:
                        assessment.inspection["controller_execution_lost"] = True
                inbox = effect_runtime_result("turn_journal.controller_input.project", {
                    "journal_path": str(path), "turn_key": turn_key, "include_text": True,
                })
                if inbox.get("input") is not None:
                    assessment.inspection["controller_input"] = inbox["input"]
                assessment.inspection["controller_inputs"] = inbox["inputs"]
                assessment.inspection["controller_input_has_capacity"] = inbox["has_capacity"]
        if (require_decision_capture
                and assessment.decision.get("action") == "continue"
                and assessment.decision.get("reinvoke_host") is True):
            # Use dispatch's read-only check only when recovery needs Host
            # input. Stored results and terminal replay need no new input.
            try:
                stage_turn_decision_capture(
                    journal["plan"], journal_path=path,
                    decision=None, existing_journal=True,
                )
            except json.JSONDecodeError:
                raise ValueError("Turn decision capture contains malformed JSON") from None
            except OSError:
                raise ValueError("Turn decision capture could not be read") from None
        inspected = assessment.inspection
        if inspected.get("journal_consistent") is True:
            inspected.update(project_codex_role_observation(journal, journal["plan"]))
            host_usage = project_host_attempt_usage(journal)
            if host_usage is not None:
                inspected["host_attempt_usage"] = host_usage
            host_runtime = project_host_attempt_runtime(journal)
            if host_runtime is not None:
                inspected["host_attempt_runtime"] = host_runtime
        return inspected
    except json.JSONDecodeError:
        raise ValueError("LoopX Turn journal contains malformed JSON") from None
    except OSError:
        raise ValueError("LoopX Turn journal could not be read") from None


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
    from ..runtime.public_safety import compact_text
    from .host_candidate import redact_turn_detail

    return compact_text(redact_turn_detail(raw), limit=limit)


def supplement_missing_gap(
    result: dict[str, Any], *, turn_key: str, todo_id: str, native_id: str,
    invoke: Callable[..., dict[str, Any]], guard: Callable[[], AbstractContextManager[None]],
) -> dict[str, Any]:
    """One observation-only readback in the original thread before outer validation."""
    if (not todo_id or result.get("turn_key") != turn_key
            or result.get("schema_version") != LOOPX_TURN_RESULT_SCHEMA_VERSION
            or result.get("result_kind") != "validated_progress"
            or result.get("completed_phases") != list(TRANSACTION_PHASES[:2])
            or result.get("delivery_outcome") != "outcome_gap"
            or result.get("progress_observation_json", "") != ""
            or not (result.get("work_evidence") or result.get("validation_evidence"))):
        return result

    from ..quota.execution_prompt_rules import PROGRESS_OBSERVATION_RULE

    fields = {
        "turn_key": {"type": "string", "enum": [turn_key]},
        "progress_observation_json": {"type": "string", "maxLength": HOST_PROGRESS_OBSERVATION_JSON_MAX_CHARS},
    }
    prompt = (
        "Your last outcome_gap lacks its blocked observation. Return only turn_key and "
        "progress_observation_json from evidence already verified in this thread. No tools, further work "
        "or changes. Leave the field empty if the blocker or its evidence is unknown. "
        + PROGRESS_OBSERVATION_RULE + "\n"
        + json.dumps({"turn_key": turn_key, "work_item_id": todo_id}, separators=(",", ":"))
    )
    answer = invoke(
        {"turn_key": turn_key}, input_text=prompt, session_id=native_id, sandbox="read-only", launch_guard=guard,
        mcp_server=None, write_directory=None, write_context={},
        result_schema={"type": "object", "additionalProperties": False, "required": list(fields), "properties": fields},
        store_session=lambda observed: observed, discard_session=lambda: None,
        finish_result=lambda value, _: value,
    )
    # Never accept a revised outcome, work claim, task, or settlement from this reply.
    with guard():
        if set(answer) != set(fields) or answer.get("turn_key") != turn_key:
            return result
        return {**result, "progress_observation_json": answer["progress_observation_json"]}


def host_result_contract_retry_remediation(
    journal: Mapping[str, Any],
) -> str | None:
    """Return concise, redacted retry guidance when a prior Turn attempt failed."""
    plan = journal.get("plan")
    autonomous_replan = isinstance(plan, Mapping) and _is_autonomous_replan_plan(plan)

    if journal.get("validation_stage") == "host_result_contract":
        reason = str(journal.get("reason") or "").strip()
        detail = f" ({_redact_remediation_detail(reason, limit=600)})" if reason else ""
        if autonomous_replan:
            if not (isinstance(plan, Mapping) and is_todoless_autonomous_replan_plan(plan)):
                return None
            from ..quota.execution_prompt_rules import MATERIAL_REPLAN_OUTCOME_RULE

            successor = (
                "Supply replan_successor_json with mode='create_successor' "
                f"(text <= {REPLAN_SUCCESSOR_TEXT_MAX_CHARS} chars) when useful work remains. "
                "Use mode='settle_no_followup' only when all Goal requirements are satisfied or exhausted, "
                "with path_delta_mode=material_replan, agent_vision.state='no_followup' and path_delta.outcome='stop'. "
                if plan_requires_replan_successor(plan)
                else 'For an admitted outcome needing no successor, leave replan_successor_json="". '
            )
            return (
                f"Prior host_result_contract failed on a Todo-less autonomous_replan Turn{detail}. "
                "Do not replay the rejected JSON unchanged: fix the rejected fields before returning the JSON result. "
                "Replace absolute local paths or private identifiers in evidence with workspace-relative paths or "
                "logical artifact labels. "
                f"For material results set result_kind='replan_required'. {successor}{MATERIAL_REPLAN_OUTCOME_RULE} "
                "With agent_vision_json leave vision_unchanged_reason='' and omit unsupported previous_review "
                "fields. For an unchanged path without new vision, leave agent_vision_json='' and set "
                "vision_unchanged_reason."
            )
        return (
            f"Prior host_result_contract failed{detail}. "
            "Do not replay the rejected JSON unchanged: fix the rejected fields "
            "before returning the JSON result. Replace absolute local paths in evidence "
            "with workspace-relative paths or logical artifact labels."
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
            stride_hint = (
                " For stride_review_basis_mismatch, cite only delivered evidence_ref IDs from "
                "review.recent_evidence or decision_followthrough (never previous_decision.evidence_ref), "
                "and set previous_review.adoption='unknown' and goal_gain='unknown' (plus "
                "information_gain='unknown' when decision_followthrough.observations is empty) when "
                "no subsequent observation links to planned_work."
                if "stride_review_basis_mismatch" in str(raw_summary)
                else ""
            )
            return (
                f"Prior autonomous_replan validation failed: {safe_summary}. "
                f"{_REPLAN_FIELD_REPAIR}{stride_hint}"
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
                f"{_REPLAN_FIELD_REPAIR}"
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
