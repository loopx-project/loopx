"""One bounded LoopX Turn host execution with resumable local receipts."""

from __future__ import annotations

import json
import secrets
from contextlib import AbstractContextManager, nullcontext
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

from ...authority import validate_public_safe_text
from ...file_lock import exclusive_file_lock
from ..effect_runtime import EffectRuntimeConflict
from ..quota.spend_commit import QuotaRunIndexConflict
from ..effect_program import (
    SettlementStepKind,
    interpret_turn_result_packet,
    settlement_result_payload,
)
from ..goals.first_party_host_admission import (
    FirstPartyHostGoalAdmission,
    FirstPartyHostRuntimeRejected,
)
from ..goals.goal_vision import normalize_goal_vision_packet
from . import subagent_execution_topology as subagent
from .command_validation import (
    TaskValidator,
    build_loopx_turn_command_validator,
    normalize_host_argv as normalize_host_argv,
    turn_transport_refusal,
    host_request_schema_mismatch,
    normalize_reward_memory_reflection_validation,
    reward_memory_reflection_digest,
)
from .driver import (
    COMPLETE_TURN_PLAN_SCHEMA_VERSION,
    selected_turn_todo, turn_host_lineage,
)
from .decision_capture import LocalChatHostRunner, StagedTurnDecisionCapture, stage_turn_decision_capture
from .epoch_prefetch import (
    attach_epoch_metadata_to_journal,
    attach_turn_replay_epoch_metadata,
    finalize_turn_epoch_prefetch_request,
    prepare_turn_execution_epoch_context,
    project_epoch_prefetch_receipt,
    reset_failed_turn_journal_with_epoch_metadata,
)
from .host_input import HostInputRenderer, UNSET_HOST_INPUT_RENDERER
from .quiet_turn_store import (
    assert_no_conflicting_quiet_turn_skip,
    commit_turn_quiet_state_after_success,
    effective_turn_agent_id,
    maybe_skip_quiet_turn_before_admission,
    resolve_quiet_wait_or_replay_before_admission,
    resolve_turn_request_or_quiet_wait,
)
from .execution_readback import deferred_progress_payload, empty_turn_effects, execution_payload, preview_execution_payload
from .host_process_transport import (
    HOST_RESULT_MAX_BYTES,
    HostRequestFinalizer,
    run_generic_cli_host as _run_host,
    serialize_generic_cli_host_input as serialize_generic_cli_host_input,
)
from .host_recovery import (
    GenericHostRecoveryDescriptor, check_pending_codex_dispatch, prepare_host_invocation,
    record_host_dispatch, recover_host_candidate,
)
from .host_candidate import (
    HOST_RESULT_EVIDENCE_LIMITS as HOST_RESULT_EVIDENCE_LIMITS,
    LOOPX_TURN_HOST_REQUEST_SCHEMA_VERSION as LOOPX_TURN_HOST_REQUEST_SCHEMA_VERSION,
    TurnHostReplayRequest,
    _assemble_loopx_turn_host_request,
    _complete_loopx_turn_host_request,
    build_loopx_turn_host_request as build_loopx_turn_host_request,
    validate_turn_preview_request,
)
from .host_binding import (
    HostResultWithSessionCandidate,
    managed_executor_unavailable_payload,
    settle_validated_session_candidate,
)
from .host_failure import (
    PRE_DISPATCH_RE_RAISED_LAUNCH_CODES,
    BuiltInHostError,
    record_failed_host_stage_journal,
    record_predispatch_launch_rejection,
)
from .journal_store import (
    LOOPX_TURN_JOURNAL_SCHEMA_VERSION,
    journal_committed_effect_id as _journal_committed_effect_id,
    load_turn_journal as _load_journal,
    record_host_attempt_runtime,
    record_host_attempt_usage,
    turn_journal_path,
    write_turn_journal_checkpoint as _write_journal,
)
from .lane_fence import single_executor_per_turn_lane
from .recovery import (
    CLI_START_REPLAY_GUIDANCE,
    CliStartReplay,
    accept_recovered_host_result,
    assess_existing_turn_recovery,
    assess_locked_turn_recovery,
    build_turn_recovery_audit,
    host_attempt_requirements,
    host_result_contract_retry_remediation,
    inspect_loopx_turn_journal as inspect_loopx_turn_journal,
    require_turn_recovery_continuation,
)
from .replan_successor import (
    HOST_REPLAN_SUCCESSOR_JSON_MAX_CHARS as HOST_REPLAN_SUCCESSOR_JSON_MAX_CHARS,
    bounded_public_text as _bounded_public_text,
    has_nonempty_replan_successor,
    parse_host_replan_successor,
    validate_autonomous_replan_host_contract,
)
from .post_settlement import PostSettlement, recover_post_settlement, run_post_settlement_callback
from ..capability_hooks import capability_result_fields, project_turn_context
from ..reward_memory import reward_memory_automation_enabled
from .session_recovery import SessionBindingResolver
from .settlement import (
    SourceJournalPersist,
    TurnEffectResolver,
    TurnSettlementEffectAdmission,
    TurnSettlementJournalAdapter,
    execute_turn_driver_settlement,
    invoke_result_effect,
    invoke_turn_effect,
    terminal_closeout_requirement,
    turn_settlement_failure_outcome,
    turn_settlement_outcome,
    turn_effect_resolvers,
)
from .transaction import (
    BLOCKED_TRANSACTION_PHASES,
    HOST_PROGRESS_OBSERVATION_JSON_MAX_CHARS as HOST_PROGRESS_OBSERVATION_JSON_MAX_CHARS,
    normalize_material_delivery,
    TURN_BLOCKED_CLOSEOUT,
    LOOPX_TURN_RESULT_SCHEMA_VERSION,
    STOP_RESULT_KINDS as STOP_HOST_RESULT_KINDS,
    TRANSACTION_PHASES,
    build_loopx_turn_transaction_plan,
    validate_loopx_turn_receipt,
)
from .turn_contract_generated import LoopXTurnResultKind

__all__ = [
    "build_loopx_turn_command_validator",
    "reward_memory_reflection_digest",
]

LOOPX_TURN_JOURNAL_INSPECTION_SCHEMA_VERSION = "loopx_turn_journal_inspection_v1"
LOOPX_TURN_TASK_VALIDATION_SCHEMA_VERSION = "loopx_turn_task_validation_v0"
HOST_AGENT_VISION_JSON_MAX_CHARS = 3_200
HOST_REWARD_MEMORY_REFLECTION_JSON_MAX_CHARS = 2_400
HOST_PATH_DELTA_MODES = {"", "unchanged", "material_replan"}
HOST_RESULT_TEXT_LIMITS = (
    ("classification", 120),
    ("recommended_action", 1_200),
    ("next_action", 1_200),
    ("vision_unchanged_reason", 240),
    ("summary", 400),
)
MATERIAL_HOST_RESULT_KINDS = {
    LoopXTurnResultKind.VALIDATED_PROGRESS,
    LoopXTurnResultKind.VALIDATED_COMPLETION,
    LoopXTurnResultKind.REPAIR_REQUIRED,
    LoopXTurnResultKind.REPLAN_REQUIRED,
}
HOST_RESULT_FIELDS = {
    "schema_version",
    "turn_key",
    "result_kind",
    "completed_phases",
    "classification",
    "recommended_action",
    "next_action",
    "delivery_batch_scale",
    "delivery_outcome",
    "vision_unchanged_reason",
    "path_delta_mode",
    "agent_vision_json",
    "progress_observation_json",
    "replan_successor_json",
    "summary",
    "reward_memory_reflection_json",
    *HOST_RESULT_EVIDENCE_LIMITS,
}


Writeback = Callable[..., dict[str, Any]]
CompletionWriteback = Callable[..., dict[str, Any]]
CompletionIntent = Callable[[dict[str, Any]], dict[str, Any]]
TerminalCloseout = Callable[..., dict[str, Any]]
Spend = Callable[..., dict[str, Any]]
Scheduler = Callable[[dict[str, Any]], dict[str, Any]]
HostRunner = Callable[[Mapping[str, Any]], dict[str, Any]]
RoleReceiptRemediation = Callable[[Mapping[str, Any]], str | None]
JournalPersist = Callable[[Mapping[str, Any]], None]


@dataclass(frozen=True)
class LaunchFinalizingHostRunner:
    """A built-in Host that can finalize its request inside its launch guard."""

    run: Callable[[Mapping[str, Any], HostRequestFinalizer | None, Callable[[str], None] | None], dict[str, Any]]

    def __call__(self, request: Mapping[str, Any]) -> dict[str, Any]:
        return self.run(request, None, None)


@dataclass(frozen=True)
class JournaledRoleHostRunner:
    """The native role adapter reports its process observations to the Turn owner."""

    run: Callable[
        [Mapping[str, Any], Callable[[Mapping[str, Any]], None], RoleReceiptRemediation],
        dict[str, Any],
    ]
    profile_digest: str | None
    write_scope: str | None
    recover: Callable[[Mapping[str, Any], Mapping[str, Any]], dict[str, Any] | None]
    prepare: Callable[[Mapping[str, Any]], None] | None = None

    def __call__(self, request: Mapping[str, Any]) -> dict[str, Any]:
        raise ValueError("native role preview requires a durable Turn journal")


def _build_staged_dispatch_request(plan: Mapping[str, Any]) -> dict[str, Any]:
    """Assemble staged input for the immediate mandatory dispatch check."""
    request = _assemble_loopx_turn_host_request(plan)
    if plan.get("schema_version") == COMPLETE_TURN_PLAN_SCHEMA_VERSION:
        # The builder already emits the v1 carrier. Dispatch checks its source
        # before admission or publication.
        return request
    return _complete_loopx_turn_host_request(request)


def _native_role_write_scope(
    request: Mapping[str, Any], runner: HostRunner | None,
) -> str | None:
    if not isinstance(runner, JournaledRoleHostRunner):
        return None
    from ...extensions.codex_native_child import configured_native_child_limit

    if configured_native_child_limit(request) is not None:
        raise ValueError("Codex role preview cannot reuse an admitted native-child topology")
    return runner.write_scope


def _prepare_host_dispatch(
    request: dict[str, Any], plan: Mapping[str, Any], *, journal_path: Path,
    journal: Mapping[str, Any] | None, decision: Mapping[str, Any] | None,
    require_capture: bool, adapter_schema: str | None, generic: bool,
    runner: HostRunner | None,
) -> tuple[StagedTurnDecisionCapture | None, dict[str, Any], str | None]:
    """Check the final request before reserving a start or publishing a capture."""
    from ..quota.turn_envelope import complete_turn_host_source

    capture = None
    if require_capture:
        capture = stage_turn_decision_capture(
            journal["plan"] if journal is not None else plan, journal_path=journal_path,
            decision=decision, existing_journal=journal is not None,
            local_capture_reader=isinstance(runner, LocalChatHostRunner),
        )
        # Recovery revalidates the session and retry guidance for this attempt.
        # Capture only owns the original work source.
        prepared = _build_staged_dispatch_request({**capture.plan, "session": request["session"]})
        if "retry_remediation" in request:
            prepared["retry_remediation"] = request["retry_remediation"]
        if generic and prepared["schema_version"] != request["schema_version"]:
            reason = host_request_schema_mismatch(prepared["schema_version"], adapter_schema)
            if reason is not None:
                return capture, prepared, reason
        request = prepared
    complete_turn_host_source(
        request, operation="host_dispatch_context", required_write_scope=_native_role_write_scope(request, runner),
    )
    if isinstance(runner, JournaledRoleHostRunner) and runner.prepare is not None:
        runner.prepare(request)
    return capture, request, None


def _bounded_public_evidence(
    result: Mapping[str, Any],
    field: str,
    *,
    required: bool,
    errors: list[str],
) -> list[str] | None:
    max_items, max_item_chars, max_total_chars = HOST_RESULT_EVIDENCE_LIMITS[field]
    raw = result.get(field)
    if raw is None:
        if required:
            errors.append(
                f"{field} is required for a material host result carrying "
                "execution_profile"
            )
        return None
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        errors.append(f"{field} must be an array of strings")
        return None
    evidence = [item.strip() for item in raw]
    if not evidence or any(not item for item in evidence):
        errors.append(f"{field} must contain 1-{max_items} non-empty strings")
        return None
    if len(evidence) > max_items:
        errors.append(f"{field} must contain at most {max_items} items")
        return None
    if any(len(item) > max_item_chars for item in evidence):
        errors.append(
            f"{field} items must contain at most {max_item_chars} characters"
        )
        return None
    if sum(len(item) for item in evidence) > max_total_chars:
        errors.append(
            f"{field} must contain at most {max_total_chars} characters total"
        )
        return None
    for index, item in enumerate(evidence):
        try:
            validate_public_safe_text(f"host_result.{field}[{index}]", item)
        except ValueError as exc:
            errors.append(str(exc))
            return None
    return evidence


def _normalize_host_path_delta(
    plan: Mapping[str, Any],
    result: Mapping[str, Any],
    *,
    unchanged_reason: str,
    errors: list[str],
    from_journal: bool = False,
    allow_stop_outcome: bool = False,
) -> tuple[str, dict[str, Any] | None]:
    raw_path_delta_mode = result.get("path_delta_mode")
    path_delta_mode = ""
    if raw_path_delta_mode is None and "path_delta_mode" in result:
        errors.append("path_delta_mode must be a string")
    elif raw_path_delta_mode is not None and not isinstance(raw_path_delta_mode, str):
        path_delta_mode = ""
        errors.append("path_delta_mode must be a string")
    else:
        path_delta_mode = str(raw_path_delta_mode or "").strip()
    raw_agent_vision = result.get("agent_vision_json")
    if raw_agent_vision is None:
        agent_vision_json = ""
        if "agent_vision_json" in result:
            errors.append("agent_vision_json must be a JSON string")
    elif isinstance(raw_agent_vision, str):
        agent_vision_json = raw_agent_vision.strip()
    else:
        agent_vision_json = ""
        errors.append("agent_vision_json must be a JSON string")

    # Older generic hosts only supplied an unchanged reason. Keep that
    # contract valid while making new hosts classify material path changes.
    if not path_delta_mode:
        path_delta_mode = "material_replan" if agent_vision_json else "unchanged"
    if path_delta_mode not in HOST_PATH_DELTA_MODES - {""}:
        errors.append("path_delta_mode must be unchanged or material_replan")

    agent_vision: dict[str, Any] | None = None
    submitted_path_delta = None
    if from_journal and "agent_vision" in result:
        # Keep one decoded packet for Goal fields and capability attachments.
        # Revalidate Goal semantics through their owner; capability owners
        # validate their existing inline payloads before durable writeback.
        try:
            if "agent_vision_json" in result:
                raise ValueError("cached vision cannot carry both packet forms")
            packet = result["agent_vision"]
            if not isinstance(packet, dict):
                raise TypeError("cached agent_vision must be a JSON object")
            submitted_path_delta = packet.get("path_delta")
            lineage = turn_host_lineage(plan)
            goal_vision = normalize_goal_vision_packet(
                packet, goal_id=lineage["goal_id"], agent_id=lineage["agent_id"] or None,
            )
            agent_vision = goal_vision
            if "explore_result" in packet:
                agent_vision = {**goal_vision, "explore_result": packet["explore_result"]}
        except (TypeError, ValueError, RuntimeError) as exc:
            errors.append(f"invalid cached agent_vision: {exc}")
    elif agent_vision_json:
        if len(agent_vision_json) > HOST_AGENT_VISION_JSON_MAX_CHARS:
            errors.append(
                "agent_vision_json exceeds "
                f"{HOST_AGENT_VISION_JSON_MAX_CHARS} characters"
            )
        else:
            try:
                packet = json.loads(agent_vision_json)
                if not isinstance(packet, dict):
                    raise TypeError("agent_vision_json must decode to a JSON object")
                submitted_path_delta = packet.get("path_delta")
                lineage = turn_host_lineage(plan)
                goal_vision = normalize_goal_vision_packet(
                    packet, goal_id=lineage["goal_id"], agent_id=lineage["agent_id"] or None,
                )
                agent_vision = goal_vision
                if "explore_result" in packet:
                    agent_vision = {**goal_vision, "explore_result": packet["explore_result"]}
            except (json.JSONDecodeError, TypeError, ValueError, RuntimeError) as exc:
                errors.append(f"invalid agent_vision_json: {exc}")

    # The mode and outcome can disagree even when other vision fields fail
    # normalization. Report that inconsistency in the same rejection.
    path_delta = agent_vision.get("path_delta") if agent_vision is not None else submitted_path_delta
    if path_delta_mode == "material_replan":
        if agent_vision is None:
            errors.append(
                "material_replan requires agent_vision_json with goal_path_delta_v0"
            )
        elif not isinstance(path_delta, dict):
            errors.append(
                "material_replan agent_vision_json requires goal_path_delta_v0"
            )
        if isinstance(path_delta, dict) and path_delta.get("outcome") != (
            "stop" if allow_stop_outcome else "replan"
        ):
            errors.append(
                "material_replan goal_path_delta_v0 outcome must be "
                + ("stop" if allow_stop_outcome else "replan")
            )
        if unchanged_reason:
            errors.append("material_replan cannot also declare vision_unchanged_reason")
    elif path_delta_mode == "unchanged":
        if isinstance(path_delta, dict) and path_delta.get("outcome") not in ("continue", "no_change"):
            errors.append("unchanged goal_path_delta_v0 outcome must be continue or no_change")
        if agent_vision is not None:
            if not isinstance(path_delta, dict):
                errors.append("unchanged agent_vision_json requires goal_path_delta_v0")
            if unchanged_reason:
                errors.append("fresh agent_vision cannot also declare vision_unchanged_reason")
        elif not agent_vision_json and not unchanged_reason:
            errors.append("unchanged path_delta_mode requires vision_unchanged_reason")

    return path_delta_mode, agent_vision


def validate_loopx_turn_host_result(
    plan: Mapping[str, Any],
    value: Mapping[str, Any],
    *,
    completion_lifecycle_configured: bool = False,
    from_journal: bool = False,
) -> dict[str, Any]:
    result = dict(value)
    errors: list[str] = []
    optional_fields = capability_result_fields(project_turn_context(plan, from_journal=from_journal))
    if (
        from_journal
        and "turn_context_contributions" not in plan
        and reward_memory_automation_enabled(plan, operation="automatic_ingest")
    ):
        # Pre-registration journals already admitted this bounded wire field.
        # Preserve the cached result that independent validation attested;
        # never reconstruct context, activate a Host, or change ingest policy.
        optional_fields["reward_memory_reflection_json"] = {
            "type": "string", "maxLength": HOST_REWARD_MEMORY_REFLECTION_JSON_MAX_CHARS,
        }
    allowed_fields = HOST_RESULT_FIELDS | subagent.subagent_host_result_fields(plan) | set(optional_fields)
    if from_journal:
        allowed_fields = allowed_fields | {"agent_vision", "progress_observation", "replan_successor"}
    unknown = sorted(set(result) - allowed_fields)
    if unknown:
        errors.append("unsupported host result fields: " + ", ".join(unknown))
    if result.get("schema_version") != LOOPX_TURN_RESULT_SCHEMA_VERSION:
        errors.append("unsupported host result schema_version")

    transaction = (
        plan.get("transaction") if isinstance(plan.get("transaction"), dict) else {}
    )
    turn_key = str(transaction.get("turn_key") or "")
    if not turn_key or str(result.get("turn_key") or "") != turn_key:
        errors.append("host result turn_key does not match the transaction plan")

    try:
        kind = LoopXTurnResultKind(str(result.get("result_kind") or ""))
    except ValueError:
        kind = None
        errors.append("unsupported host result kind")
    if (
        kind is LoopXTurnResultKind.VALIDATED_COMPLETION
        and not completion_lifecycle_configured
    ):
        errors.append("validated_completion requires a todo lifecycle adapter")
    if (
        kind not in MATERIAL_HOST_RESULT_KINDS | STOP_HOST_RESULT_KINDS
        and kind is not LoopXTurnResultKind.VALIDATED_COMPLETION
    ):
        errors.append("host result kind is not accepted by run-once")

    phases = result.get("completed_phases")
    if phases != list(TRANSACTION_PHASES[:2]):
        errors.append("host result completed_phases must be host_execute, typed_result")

    material = kind in MATERIAL_HOST_RESULT_KINDS
    normalized: dict[str, object] = {
        "schema_version": LOOPX_TURN_RESULT_SCHEMA_VERSION,
        "turn_key": turn_key,
        "result_kind": kind.value if kind else None,
        "completed_phases": list(TRANSACTION_PHASES[:2]),
    }
    for field, limit in HOST_RESULT_TEXT_LIMITS:
        text = _bounded_public_text(
            result,
            field,
            limit=limit,
            required=material and field not in {"summary", "vision_unchanged_reason"},
            errors=errors,
        )
        if text:
            normalized[field] = text
    # Old/custom hosts may still return this field. Ignore it while disabled:
    # ordinary work must not gain a memory validation gate or retain the content.
    for field, descriptor in optional_fields.items():
        text = _bounded_public_text(
            result, field, limit=descriptor["maxLength"], required=False, errors=errors,
        )
        if text:
            if material:
                normalized[field] = text
            else:
                errors.append("non-material host results cannot declare optional capability results")
    progress_observation = None
    if material:
        delivery, progress_observation = normalize_material_delivery(
            transaction, result, kind=kind, from_journal=from_journal, errors=errors,
        )
        normalized.update(delivery)
        for field in HOST_RESULT_EVIDENCE_LIMITS:
            evidence = _bounded_public_evidence(
                result,
                field,
                required=False,
                errors=errors,
            )
            if evidence is not None:
                normalized[field] = evidence

        unchanged_reason = str(normalized.get("vision_unchanged_reason") or "")
        replan_successor = parse_host_replan_successor(
            result, from_journal=from_journal, errors=errors,
        )
        path_delta_mode, agent_vision = _normalize_host_path_delta(
            plan,
            result,
            unchanged_reason=unchanged_reason,
            errors=errors,
            from_journal=from_journal,
            allow_stop_outcome=(replan_successor or {}).get("mode") == "settle_no_followup",
        )
        if (
            path_delta_mode == "material_replan"
            and kind is not LoopXTurnResultKind.REPLAN_REQUIRED
        ):
            errors.append(
                "material_replan path_delta_mode requires result_kind replan_required"
            )
        validate_autonomous_replan_host_contract(
            plan,
            kind=kind,
            replan_successor=replan_successor,
            agent_vision=agent_vision,
            from_journal=from_journal,
            errors=errors,
        )
        normalized["path_delta_mode"] = path_delta_mode
        if agent_vision is not None:
            normalized["agent_vision"] = agent_vision
        if replan_successor is not None:
            normalized["replan_successor"] = replan_successor
    elif (
        str(result.get("path_delta_mode") or "").strip()
        or str(result.get("agent_vision_json") or "").strip()
        or (from_journal and "agent_vision" in result)
        or ("progress_observation_json" in result and result["progress_observation_json"] != "")
        or (from_journal and "progress_observation" in result)
        or has_nonempty_replan_successor(result, from_journal=from_journal)
        or any(field in result for field in HOST_RESULT_EVIDENCE_LIMITS)
    ):
        errors.append(
            "non-material host results cannot declare path_delta_mode or "
            "agent_vision_json, progress observation, replan_successor, or work/validation evidence"
        )
    if subagent.subagent_execution_topology(plan) is not None:
        subagent.observe_subagent_host_result(plan, result, normalized, errors)
    return {
        "ok": not errors,
        "result": (normalized if progress_observation is None else
                   {**normalized, "progress_observation": progress_observation}),
        "errors": errors,
    }


def _task_validation_receipt(
    *,
    status: str,
    validator_kind: str,
    summary: str,
    recovery_kind: str | None = None,
    exit_code: int | None = None,
    reward_memory_reflection_validation: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    errors: list[str] = []
    if status not in {
        "passed",
        "progress",
        "failed",
        "inconclusive",
        "unavailable",
        "not_required",
    }:
        errors.append("unsupported task validation status")
    if not validator_kind or len(validator_kind) > 80:
        errors.append("task validator kind must contain at most 80 characters")
    if not summary or len(summary) > 240:
        errors.append("task validation summary must contain at most 240 characters")
    for field, text in (("validator_kind", validator_kind), ("summary", summary)):
        if text:
            try:
                validate_public_safe_text(f"task_validation.{field}", text)
            except ValueError as exc:
                errors.append(str(exc))
    if recovery_kind is not None and recovery_kind not in {
        LoopXTurnResultKind.REPAIR_REQUIRED.value,
        LoopXTurnResultKind.REPLAN_REQUIRED.value,
    }:
        errors.append(
            "task validation recovery_kind must be repair_required or replan_required"
        )
    if status in {"failed", "inconclusive", "unavailable"} and recovery_kind is None:
        errors.append("failed task validation requires a typed recovery_kind")
    if status in {"passed", "progress", "not_required"} and recovery_kind is not None:
        errors.append("successful task validation cannot declare recovery_kind")
    if exit_code is not None and (not isinstance(exit_code, int) or exit_code < 0):
        errors.append("task validation exit_code must be a non-negative integer")
    if status == "passed" and exit_code not in {None, 0}:
        errors.append("passed task validation cannot declare a non-zero exit_code")
    if status == "progress" and exit_code in {None, 0}:
        errors.append("progress task validation requires a non-zero exit_code")
    effective_status = status if not errors else "inconclusive"
    effective_recovery_kind = recovery_kind
    if errors and effective_recovery_kind is None:
        effective_recovery_kind = LoopXTurnResultKind.REPAIR_REQUIRED.value
    receipt = {
        "ok": not errors and status in {"passed", "progress", "not_required"},
        "schema_version": LOOPX_TURN_TASK_VALIDATION_SCHEMA_VERSION,
        "status": effective_status,
        "validator_kind": validator_kind or "invalid",
        "summary": summary or "task validation receipt is invalid",
        "recovery_kind": effective_recovery_kind,
        "exit_code": exit_code,
        "errors": errors,
    }
    if reward_memory_reflection_validation is not None:
        receipt["reward_memory_reflection_validation"] = dict(
            reward_memory_reflection_validation
        )
    return receipt


def _run_task_validator(
    plan: Mapping[str, Any],
    result: Mapping[str, Any],
    *,
    validator: TaskValidator | None,
) -> dict[str, Any]:
    if validator is None:
        return _task_validation_receipt(
            status="unavailable",
            validator_kind="none",
            summary="independent task validator is required for material host results",
            recovery_kind=LoopXTurnResultKind.REPAIR_REQUIRED.value,
        )
    try:
        value = validator(plan, result)
    except Exception:  # noqa: BLE001 - validator plugins fail closed at this boundary
        return _task_validation_receipt(
            status="inconclusive",
            validator_kind="callback",
            summary="independent task validator did not produce a receipt",
            recovery_kind=LoopXTurnResultKind.REPAIR_REQUIRED.value,
        )
    if not isinstance(value, Mapping):
        return _task_validation_receipt(
            status="inconclusive",
            validator_kind="callback",
            summary="independent task validator returned an invalid receipt",
            recovery_kind=LoopXTurnResultKind.REPAIR_REQUIRED.value,
        )
    unknown = sorted(
        set(value)
        - {
            "status",
            "validator_kind",
            "summary",
            "recovery_kind",
            "exit_code",
            "reward_memory_reflection_validation",
        }
    )
    if unknown:
        return _task_validation_receipt(
            status="inconclusive",
            validator_kind="callback",
            summary="independent task validator returned unsupported receipt fields",
            recovery_kind=LoopXTurnResultKind.REPAIR_REQUIRED.value,
        )
    status = str(value.get("status") or "")
    if status == "not_required":
        return _task_validation_receipt(
            status="inconclusive",
            validator_kind="callback",
            summary="material host results cannot skip independent task validation",
            recovery_kind=LoopXTurnResultKind.REPAIR_REQUIRED.value,
        )
    exit_code_value = value.get("exit_code")
    if exit_code_value is not None and (
        not isinstance(exit_code_value, int) or isinstance(exit_code_value, bool)
    ):
        return _task_validation_receipt(
            status="inconclusive",
            validator_kind="callback",
            summary="independent task validator returned an invalid exit code",
            recovery_kind=LoopXTurnResultKind.REPAIR_REQUIRED.value,
        )
    reflection_validation = None
    if value.get("reward_memory_reflection_validation") is not None:
        try:
            reflection_validation = normalize_reward_memory_reflection_validation(
                value["reward_memory_reflection_validation"],
                result=result,
            )
        except ValueError:
            return _task_validation_receipt(
                status="inconclusive",
                validator_kind="callback",
                summary="independent reward memory reflection validation is invalid",
                recovery_kind=LoopXTurnResultKind.REPAIR_REQUIRED.value,
            )
    return _task_validation_receipt(
        status=status,
        validator_kind=str(value.get("validator_kind") or ""),
        summary=str(value.get("summary") or ""),
        recovery_kind=(
            str(value["recovery_kind"])
            if value.get("recovery_kind") is not None
            else None
        ),
        exit_code=exit_code_value,
        reward_memory_reflection_validation=reflection_validation,
    )


def _receipt(
    plan: Mapping[str, Any],
    result: Mapping[str, Any],
    *,
    completed_phases: Sequence[str],
    failure_kind: LoopXTurnResultKind | None = None,
    failed_phase: str | None = None,
) -> dict[str, Any]:
    payload = {
        "schema_version": LOOPX_TURN_RESULT_SCHEMA_VERSION,
        "turn_key": result.get("turn_key"),
        "result_kind": (
            failure_kind.value if failure_kind else result.get("result_kind")
        ),
        "completed_phases": list(completed_phases),
        "failed_phase": failed_phase,
    }
    if TURN_BLOCKED_CLOSEOUT in completed_phases:
        payload.update(
            closeout_kind=TURN_BLOCKED_CLOSEOUT, delivery_outcome=result.get("delivery_outcome"),
            progress_observation=result.get("progress_observation"),
        )
    return validate_loopx_turn_receipt(
        plan.get("transaction") if isinstance(plan.get("transaction"), dict) else {},
        payload,
    )


def _host_failure(
    plan: Mapping[str, Any],
    *,
    kind: LoopXTurnResultKind,
    completed_phases: Sequence[str],
    failed_phase: str,
    reason: str,
) -> dict[str, Any]:
    transaction = (
        plan.get("transaction") if isinstance(plan.get("transaction"), dict) else {}
    )
    result = {"turn_key": transaction.get("turn_key"), "result_kind": kind.value}
    return {
        "ok": False,
        "reason": reason,
        "receipt": _receipt(
            plan,
            result,
            completed_phases=completed_phases,
            failure_kind=kind,
            failed_phase=failed_phase,
        ),
    }


def _run_host_runner(
    request: Mapping[str, Any],
    *,
    runner: HostRunner,
    finalize_request: HostRequestFinalizer | None = None,
    record_role_observation: Callable[[Mapping[str, Any]], None] | None = None,
    role_receipt_remediation: RoleReceiptRemediation | None = None,
    checkpoint: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    if isinstance(runner, JournaledRoleHostRunner):
        if (finalize_request is not None or record_role_observation is None
                or role_receipt_remediation is None):
            raise ValueError("native role preview requires the original captured Turn and journal")
        invoke = partial(runner.run, request, record_role_observation, role_receipt_remediation)
    elif isinstance(runner, LaunchFinalizingHostRunner):
        invoke = partial(runner.run, request, finalize_request, checkpoint)
    else:
        if finalize_request is not None:
            request = finalize_request(request)
        invoke = partial(runner, request)
    try:
        value = invoke()
    except BuiltInHostError as exc:
        return {
            "ok": False,
            "reason": exc.reason,
            "returncode": None,
            "failure_kind": exc.failure_kind,
            **(
                {"recovery_kind": exc.recovery_kind, "native_session_sha256": exc.native_session_sha256}
                if exc.recovery_kind is not None
                else {}
            ),
        }
    except FirstPartyHostRuntimeRejected:
        raise
    except Exception as exc:  # noqa: BLE001 - host adapters fail closed at boundary
        return {"ok": False, "reason": type(exc).__name__, "returncode": None}
    if not isinstance(value, dict):
        return {"ok": False, "reason": "built-in host result must be one JSON object"}
    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )
    if len(encoded) > HOST_RESULT_MAX_BYTES:
        return {
            "ok": False,
            "reason": "built-in host result exceeded the result budget",
        }
    return {"ok": True, "value": value, "returncode": 0}


def _compact_callback(payload: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: payload.get(key)
        for key in (
            "ok",
            "appended",
            "classification",
            "generated_at",
            "slots",
            "reason",
        )
        if key in payload
    }


def _host_request_finalizer(
    runner: HostRunner | None, plan: Mapping[str, Any], request: Mapping[str, Any],
    original_request: Mapping[str, Any], *, metadata: dict[str, Any], options: Mapping[str, Any],
    journal: dict[str, Any], persist: Callable[[Mapping[str, Any]], None], journal_path: Path,
    goal_id: str, settlement_lineage: Mapping[str, Any] | None,
) -> HostRequestFinalizer | None:
    """Resolve staged epoch input first, then bind only this launch's opted-in native observation."""
    prefetch = request.get("epoch_prefetch")
    staged = (isinstance(metadata.get("epoch_prefetch"), Mapping) and isinstance(prefetch, Mapping)
              and prefetch.get("operator") == "EpochReset")

    def finalize_prefetch(dispatch_request: Mapping[str, Any]) -> Mapping[str, Any]:
        finalized, receipt = finalize_turn_epoch_prefetch_request(
            dispatch_request, original_request, metadata["epoch_prefetch"], options=options,
        )
        if receipt is not None:
            metadata["epoch_prefetch"] = receipt
            journal["epoch_prefetch"] = project_epoch_prefetch_receipt(receipt)
            persist(journal)
        return finalized

    finalize = finalize_prefetch if staged else None
    if (not isinstance(runner, LocalChatHostRunner) or (plan.get("host") or {}).get("kind") != "codex-app-server"
            or not ("semantic_unit_anchor" in metadata or "semantic_unit_fold" in metadata)):
        return finalize
    from .todo_unit_settlement import native_fold_finalizer

    return native_fold_finalizer(
        journal, persist, finalize, metadata=metadata, goal_state_root=journal_path.parent.parent,
        goal_id=goal_id, agent_id=effective_turn_agent_id(plan, settlement_lineage),
    )


def _host_result_stage(
    plan: Mapping[str, Any],
    request: Mapping[str, Any],
    *,
    host_runner: HostRunner | None,
    argv: Sequence[str] | None,
    completion_lifecycle_configured: bool,
    project: Path,
    timeout_seconds: float | None,
    journal: dict[str, Any],
    persist_journal: JournalPersist,
    effects: dict[str, bool],
    confirm_start: Callable[[], None] | None = None,
    usage_runtime_root: Path | None = None,
    usage_goal_id: str = "",
    host_usage_readback: Callable[[], Mapping[str, Any] | None] | None = None,
    host_launch_guard: Callable[[], AbstractContextManager[None]] | None = None,
    finalize_request: HostRequestFinalizer | None = None,
    capture_dispatch: Callable[[str], None] | None = None,
) -> tuple[dict[str, Any] | None, list[str], dict[str, Any] | None]:
    completed_phases = list(journal.get("completed_phases") or [])
    from_journal = "typed_result" in completed_phases
    result = (
        journal.get("host_result")
        if isinstance(journal.get("host_result"), dict)
        else None
    )
    candidate = None
    checked_role_receipt: tuple[dict[str, Any], dict[str, Any]] | None = None
    if "typed_result" not in completed_phases:
        journal.pop("host_session_candidate", None)
        journal.pop("native_revert_anchor", None)
        journal["host_attempt_count"] = int(journal.get("host_attempt_count") or 0) + 1
        record_host_attempt_runtime(journal)
        if host_usage_readback is not None:
            journal.setdefault("host_attempt_usage", {})
        persist_journal(journal)
        from ...extensions.codex_native_child import configured_native_child_limit
        if configured_native_child_limit(request) is not None:
            # Reuse the journal's durable attempt identity; replay never creates
            # another identity, and a real host retry always advances it.
            request = {**request, "host_attempt": journal["host_attempt_count"]}
        # The attempt is durable now, so a later restart must not resume this
        # reservation. Confirmation failure stops before the host starts.
        if confirm_start is not None:
            confirm_start()
        from ...usage_goal import observe_goal_execution

        rejected_launch = None
        dispatch_captured = False

        def capture_stdin(wire: str) -> None:
            nonlocal dispatch_captured
            assert capture_dispatch is not None
            capture_dispatch(wire)
            dispatch_captured = True

        pinned_session = (request.get("session") or {}).get("native_session_sha256")

        def record_role_observation(fields: Mapping[str, Any]) -> None:
            observation = journal.setdefault("codex_role_observation", {
                "attempt": journal["host_attempt_count"], "sessions": {},
            })
            observation.update(fields)
            persist_journal(journal)

        def role_receipt_remediation(value: Mapping[str, Any]) -> str | None:
            nonlocal checked_role_receipt
            validation = validate_loopx_turn_host_result(
                plan, value, completion_lifecycle_configured=completion_lifecycle_configured,
            )
            checked_role_receipt = (dict(value), validation)
            if validation["ok"]:
                return None
            return host_result_contract_retry_remediation({
                "plan": plan, "validation_stage": "host_result_contract",
                "reason": "; ".join(validation["errors"]),
            })

        try:
            with observe_goal_execution(
                usage_runtime_root or project,
                usage_goal_id,
                host=str((plan.get("host") or {}).get("kind") or "unknown"),
            ):
                host_observation = (
                    _run_host_runner(
                        request,
                        runner=host_runner,
                        finalize_request=finalize_request,
                        checkpoint=capture_stdin if capture_dispatch is not None else None,
                        **({
                            "record_role_observation": record_role_observation,
                            "role_receipt_remediation": role_receipt_remediation,
                        } if isinstance(host_runner, JournaledRoleHostRunner) else {}),
                    )
                    if host_runner is not None
                    else _run_host(
                        request,
                        argv=argv or [],
                        project=project,
                        timeout_seconds=timeout_seconds,
                        launch_guard=host_launch_guard,
                        finalize_request=finalize_request,
                        **({"capture_dispatch": capture_stdin} if capture_dispatch is not None else {}),
                    )
                )
        except FirstPartyHostRuntimeRejected as exc:
            # Stdio checks the Goal only before spawn. A native Host can reject
            # after dispatch too, so retain reconciliation for other failures.
            if host_runner is not None and exc.code != "current_turn_work_changed":
                if exc.code in PRE_DISPATCH_RE_RAISED_LAUNCH_CODES:
                    failure = _host_failure(
                        plan, kind=LoopXTurnResultKind.HOST_FAILURE,
                        completed_phases=[], failed_phase="host_execute", reason=str(exc),
                    )
                    record_predispatch_launch_rejection(
                        exc, journal, reason=failure["reason"], receipt=failure["receipt"],
                        result_kind=LoopXTurnResultKind.HOST_FAILURE.value,
                        native_session_sha256=pinned_session, persist_journal=persist_journal,
                    )
                raise
            rejected_launch = exc.code
            host_observation = {"ok": False, "reason": str(exc), "failure_kind": "contract_rejected"}
        if host_usage_readback is not None:
            record_host_attempt_usage(journal, host_usage_readback())
        spawn_failed = host_observation.get("process_outcome") == "spawn_failed"
        effects["host_invoked"] = rejected_launch is None and not spawn_failed
        if not host_observation.get("ok"):
            if dispatch_captured and not spawn_failed:
                # A lost response is ambiguous after the original input was
                # captured for a receipt-capable Host. Leave the durable intent
                # in progress so even an explicit retry cannot dispatch again.
                pending = {**journal, "reason": "Original Host outcome is unknown; resume the original Turn."}
                return None, [], execution_payload(plan, pending, execute=True, replayed=False, effects=effects)
            failure = _host_failure(
                plan,
                kind=LoopXTurnResultKind.HOST_FAILURE,
                completed_phases=[],
                failed_phase="host_execute",
                reason=str(host_observation.get("reason") or "host execution failed"),
            )
            record_failed_host_stage_journal(
                journal, reason=failure["reason"], receipt=failure["receipt"],
                result_kind=LoopXTurnResultKind.HOST_FAILURE.value,
                failure_kind=str(host_observation.get("failure_kind") or "unknown"),
                recovery_kind="resume_session" if pinned_session is not None else host_observation.get("recovery_kind"),
                native_session_sha256=pinned_session or host_observation.get("native_session_sha256"),
                persist_journal=persist_journal,
            )
            terminal = execution_payload(plan, journal, execute=True, replayed=False, effects=effects)
            if rejected_launch is not None:
                terminal["error_code"] = rejected_launch
            return None, [], terminal
        value = host_observation["value"]
        candidate = value.candidate if isinstance(value, HostResultWithSessionCandidate) else None
        result = dict(value)
        completed_phases = list(TRANSACTION_PHASES[:2])

    recorded_plan = journal.get("plan")
    if checked_role_receipt is not None and result == checked_role_receipt[0]:
        validation = checked_role_receipt[1]
    else:
        validation = validate_loopx_turn_host_result(
            recorded_plan if from_journal and isinstance(recorded_plan, Mapping) else plan,
            result or {},
            completion_lifecycle_configured=completion_lifecycle_configured,
            from_journal=from_journal,
        )
    if not validation.get("ok"):
        failure = _host_failure(
            plan,
            kind=LoopXTurnResultKind.VALIDATION_FAILED,
            completed_phases=list(TRANSACTION_PHASES[:2]),
            failed_phase="validation",
            reason="; ".join(
                validation.get("errors") or ["host result validation failed"]
            ),
        )
        journal.update(
            status="failed",
            reason=failure["reason"],
            receipt=failure["receipt"],
            completed_phases=list(TRANSACTION_PHASES[:2]),
            result_kind=LoopXTurnResultKind.VALIDATION_FAILED.value,
            validation_stage="host_result_contract",
        )
        persist_journal(journal)
        return (
            None,
            list(TRANSACTION_PHASES[:2]),
            execution_payload(
                plan,
                journal,
                execute=True,
                replayed=False,
                effects=effects,
            ),
        )

    normalized = dict(validation["result"])
    if len(completed_phases) < 2:
        completed_phases = list(TRANSACTION_PHASES[:2])
    journal.update(
        host_result=normalized,
        result_kind=normalized.get("result_kind"),
        completed_phases=completed_phases,
    )
    if candidate is not None:
        journal["host_session_candidate"] = candidate
    persist_journal(journal)
    return normalized, completed_phases, None


def _task_validation_stage(
    plan: Mapping[str, Any],
    result: Mapping[str, Any],
    *,
    task_validator: TaskValidator | None,
    completed_phases: list[str],
    journal: dict[str, Any],
    persist_journal: JournalPersist,
    effects: dict[str, bool],
    defer_progress_settlement: Callable[[], bool] | None,
) -> tuple[list[str], dict[str, Any] | None]:
    turn = interpret_turn_result_packet(result)
    kind = LoopXTurnResultKind(turn.observation.decision)
    if kind in STOP_HOST_RESULT_KINDS:
        completed_phases = list(TRANSACTION_PHASES[:3])
        journal.update(
            status="stopped",
            completed_phases=completed_phases,
            task_validation=_task_validation_receipt(
                status="not_required",
                validator_kind="stop_result",
                summary="task validation is not required for a typed stop result",
            ),
            receipt=_receipt(plan, result, completed_phases=completed_phases),
            scheduler={"disposition": "not_applicable"},
        )
        persist_journal(journal)
        return completed_phases, execution_payload(
            plan,
            journal,
            execute=True,
            replayed=False,
            effects=effects,
        )

    stored_task_validation = (
        journal.get("task_validation")
        if isinstance(journal.get("task_validation"), dict)
        else None
    )
    task_validation = (
        stored_task_validation
        if "validation" in completed_phases
        and stored_task_validation is not None
        and stored_task_validation.get("ok") is True
        else _run_task_validator(
            plan,
            result,
            validator=task_validator,
        )
    )
    journal["task_validation"] = task_validation
    if not task_validation.get("ok"):
        reason = str(
            task_validation.get("summary") or "independent task validation failed"
        )
        failure = _host_failure(
            plan,
            kind=LoopXTurnResultKind.VALIDATION_FAILED,
            completed_phases=list(TRANSACTION_PHASES[:2]),
            failed_phase="validation",
            reason=reason,
        )
        journal.update(
            status="failed",
            reason=reason,
            receipt=failure["receipt"],
            completed_phases=list(TRANSACTION_PHASES[:2]),
            result_kind=LoopXTurnResultKind.VALIDATION_FAILED.value,
            validation_stage="task_postcondition",
        )
        persist_journal(journal)
        return list(TRANSACTION_PHASES[:2]), execution_payload(
            plan,
            journal,
            execute=True,
            replayed=False,
            effects=effects,
        )

    if "validation" not in completed_phases:
        completed_phases = list(TRANSACTION_PHASES[:3])
    journal.update(
        result_kind=result.get("result_kind"),
        completed_phases=completed_phases,
        validation_stage="task_postcondition",
    )
    persist_journal(journal)
    return completed_phases, deferred_progress_payload(plan, journal, effects, defer_progress_settlement)


def _accept_codex_completion(
    journal: dict[str, Any], plan: Mapping[str, Any], witness: Mapping[str, Any], *,
    session_binding_resolver: SessionBindingResolver | None, task_validator: TaskValidator | None,
    completion_lifecycle_configured: bool, persist_journal: JournalPersist,
) -> bool:
    """Require independent validation before publishing either ordered checkpoint."""
    candidate = witness["candidate"]
    if (session_binding_resolver is None or task_validator is None
            or candidate.get("result_kind") != LoopXTurnResultKind.VALIDATED_COMPLETION.value
            or candidate.get("turn_key") != journal["turn_key"]
            or not candidate.get("work_evidence") or not candidate.get("validation_evidence")):
        return False
    binding = session_binding_resolver(plan["work_contract"])
    if not binding or binding.get("native_session_sha256") != witness["native_session_sha256"]:
        return False
    staged = dict(journal)
    if not accept_recovered_host_result(
        staged, plan, candidate, validator=validate_loopx_turn_host_result,
        completion_lifecycle_configured=completion_lifecycle_configured, persist_journal=lambda _: None,
    ):
        return False
    validation = _run_task_validator(plan, staged["host_result"], validator=task_validator)
    if not validation.get("ok"):
        return False
    persist_journal(dict(staged))
    staged.update(task_validation=validation, validation_stage="task_postcondition",
                  completed_phases=list(TRANSACTION_PHASES[:3]))
    persist_journal(staged)
    journal.update(staged)
    return True


def _ensure_turn_settlement_plan(
    plan: Mapping[str, Any],
    transaction_plan: dict[str, Any],
) -> dict[str, str] | None:
    # Check the complete source once before either new execution or journal
    # recovery. Reuse this call-local identity below; never cache it across a
    # host attempt, source replacement or another invocation.
    lineage = turn_host_lineage(plan) if "work_contract" in plan or plan.get("schema_version") == COMPLETE_TURN_PLAN_SCHEMA_VERSION else None
    if isinstance(transaction_plan.get("settlement_plan"), Mapping):
        return lineage
    if lineage is None:
        # Preserve the historical decoder, including its exact string handling.
        envelope = plan.get("turn_envelope")
        if not isinstance(envelope, Mapping):
            return None
        selected_todo = selected_turn_todo(envelope)
        lineage = {
            "goal_id": str(envelope.get("goal_id") or ""),
            "agent_id": str(envelope.get("agent_id") or ""),
            "todo_id": str(selected_todo.get("todo_id") or ""),
        }
    if not all(lineage.values()):
        return lineage
    host = plan.get("host")
    host_fields = host if isinstance(host, Mapping) else {}
    built = build_loopx_turn_transaction_plan(
        planned=True,
        lineage=lineage,
        host=str(host_fields.get("kind") or "generic-cli"),
        execution_mode=str(host_fields.get("execution_mode") or "isolated-headless"),
        session_action=str(host_fields.get("session_action") or "resume"),
        turn_instance_id=(
            transaction_plan.get("turn_instance_id") or transaction_plan.get("turn_key")
        ),
        goal_ref=(
            plan.get("goal_ref")
            if isinstance(plan.get("goal_ref"), Mapping)
            else None
        ),
    )
    settlement_plan = built.get("settlement_plan")
    if isinstance(settlement_plan, Mapping):
        transaction_plan["settlement_plan"] = settlement_plan
    return lineage


def _typed_settlement_stage(
    plan: Mapping[str, Any],
    result: dict[str, Any],
    *,
    completed_phases: list[str],
    journal: dict[str, Any],
    persist_journal: JournalPersist,
    effects: dict[str, bool],
    writeback: Writeback,
    completion_writeback: CompletionWriteback | None,
    completion_intent: CompletionIntent | None,
    terminal_closeout: TerminalCloseout | None,
    spend: Spend,
    effect_resolvers: Mapping[SettlementStepKind, TurnEffectResolver],
    spend_confirmation_only: bool,
    scheduler: Scheduler,
    post_settlement: PostSettlement | None,
    adopt_session_candidate: Callable[[Mapping[str, Any]], bool] | None,
    source_effects: TurnSettlementEffectAdmission | None,
    persist_source_journal: SourceJournalPersist | None,
) -> dict[str, Any]:
    transaction_plan = (
        plan.get("transaction") if isinstance(plan.get("transaction"), Mapping) else {}
    )

    terminal_closeout_required = False
    completion_intent_error: str | None = None
    if result.get("result_kind") == LoopXTurnResultKind.VALIDATED_COMPLETION.value:
        if (
            completion_writeback is None
            or completion_intent is None
            or terminal_closeout is None
        ):
            raise ValueError(
                "validated_completion requires intent, lifecycle writeback, "
                "and terminal closeout adapters"
            )
        terminal_closeout_required, completion_intent_error = (
            terminal_closeout_requirement(
                plan=plan,
                result=result,
                journal=journal,
                completion_intent=completion_intent,
            )
        )

    def writeback_effect(effect_ref: str) -> Mapping[str, Any]:
        if completion_intent_error:
            return {
                "ok": False,
                "appended": False,
                "reason": completion_intent_error,
            }
        if (
            result.get("result_kind") == LoopXTurnResultKind.VALIDATED_COMPLETION.value
            and not terminal_closeout_required
        ):
            if completion_writeback is None:
                raise ValueError(
                    "validated_completion requires a todo lifecycle adapter"
                )
            return invoke_result_effect(completion_writeback, result, effect_ref)
        return invoke_result_effect(writeback, result, effect_ref)

    def spend_effect(effect_ref: str) -> Mapping[str, Any]:
        try:
            return invoke_turn_effect(spend, effect_ref)
        except QuotaRunIndexConflict as exc:
            # A failed run-index precondition proves this spend did not commit.
            # Project it as a settlement rejection; ambiguous provider errors
            # must remain prepared for readback and recovery.
            return {
                "ok": False,
                "appended": False,
                "reason": str(exc),
                "reason_code": exc.reason_code,
            }

    blocked = result.get("delivery_outcome") == "outcome_gap" and "quota_spend" not in completed_phases
    tail_step = (
        SettlementStepKind.TERMINAL_CLOSEOUT if terminal_closeout_required
        else SettlementStepKind.DURABLE_WRITEBACK if blocked else SettlementStepKind.QUOTA_SPEND
    )
    journal_adapter = TurnSettlementJournalAdapter(
        journal=journal,
        effects=effects,
        persist=lambda: persist_journal(journal),
        compact_payload=_compact_callback,
        source_effects=source_effects,
        persist_source=persist_source_journal,
        deferred_release_step=tail_step if source_effects is not None else None,
    )

    terminal_effect = None
    terminal_checkpoint = None
    if terminal_closeout_required:
        assert terminal_closeout is not None
        terminal_effect = partial(invoke_result_effect, terminal_closeout, result)
        terminal_checkpoint = journal_adapter.checkpoint_terminal

    settlement_result = execute_turn_driver_settlement(
        transaction_plan,
        transaction_phases=BLOCKED_TRANSACTION_PHASES if blocked else TRANSACTION_PHASES,
        blocked_result=({key: result.get(key) for key in (
            "result_kind", "delivery_outcome", "progress_observation",
        )} if blocked else None),
        completed_phases=completed_phases,
        writeback_payload=(
            journal.get("writeback")
            if isinstance(journal.get("writeback"), Mapping)
            else None
        ),
        quota_spend_payload=(
            journal.get("quota_spend")
            if isinstance(journal.get("quota_spend"), Mapping)
            else None
        ),
        writeback=writeback_effect,
        spend=spend_effect,
        checkpoint=journal_adapter.checkpoint,
        committed_effect_id=_journal_committed_effect_id(journal),
        terminal_closeout_required=terminal_closeout_required,
        terminal_closeout_payload=(
            journal.get("terminal_closeout")
            if isinstance(journal.get("terminal_closeout"), Mapping)
            else None
        ),
        terminal_closeout=terminal_effect,
        terminal_checkpoint=terminal_checkpoint,
        prepare=journal_adapter.prepare,
        resume_prepare=journal_adapter.prepare if source_effects is not None else None,
        abort=journal_adapter.abort,
        allow_absent_reexecute=journal_adapter.allows_absent_reexecute,
        effect_attempts=journal_adapter.effect_attempts,
        effect_resolvers=effect_resolvers,
        spend_confirmation_only=spend_confirmation_only,
        turn_result_kind=str(result.get("result_kind") or "") or None,
    )

    journal["settlement_result"] = settlement_result_payload(settlement_result)
    if settlement_result.failure is not None:
        result_kind, completed_phases, failed_phase = turn_settlement_failure_outcome(
            settlement_result
        )
        failure = _host_failure(
            plan,
            kind=result_kind,
            completed_phases=completed_phases,
            failed_phase=failed_phase,
            reason=settlement_result.failure.reason,
        )
        journal.update(
            status="failed",
            result_kind=result_kind.value,
            reason=failure["reason"],
            receipt=failure["receipt"],
        )
        persist_journal(journal)
        return execution_payload(
            plan,
            journal,
            execute=True,
            replayed=False,
            effects=effects,
        )

    settlement_state = settlement_result.value
    if settlement_state is None:
        raise ValueError("typed Turn settlement completed without a receipt")
    outcome = turn_settlement_outcome(settlement_result)
    if outcome is None:
        raise RuntimeError("TypeScript Turn settlement omitted its canonical outcome")
    result = {**result, "result_kind": outcome["result_kind"]}
    completed_phases = [str(phase) for phase in outcome["completed_phases"]]
    if blocked:
        if outcome.get("closeout_kind") != TURN_BLOCKED_CLOSEOUT or settlement_state.quota_spend is not None:
            raise RuntimeError("Blocked Turn requires a Quota no-spend closeout")
        scheduler_input = dict((settlement_state.writeback or {})["quota_closeout"])
        journal["completed_phases"] = completed_phases
    elif settlement_state.quota_spend is not None:
        scheduler_input = dict(settlement_state.quota_spend)
    else:
        raise ValueError("typed Turn settlement completed without a quota spend receipt")
    tail_effect: tuple[SettlementStepKind, str] | None = None
    if source_effects is None:
        persist_journal(journal)
    else:
        effect_id = _journal_committed_effect_id(journal)
        if effect_id is None or persist_source_journal is None:
            raise RuntimeError("source Turn tail admission identity is unavailable")
        tail_effect = (tail_step, f"{effect_id}#{tail_step.value}")
        journal_adapter.hold_tail(tail_effect[0], tail_effect[1])

    def persist_tail_checkpoint(*, release: bool) -> None:
        if tail_effect is None:
            persist_journal(journal)
            return
        if release:
            journal_adapter.release_tail(tail_effect[0], tail_effect[1])
        else:
            journal_adapter.hold_tail(tail_effect[0], tail_effect[1])

    settle_validated_session_candidate(journal, outcome["result_kind"], adopt_session_candidate)
    scheduler_payload = scheduler(scheduler_input)
    journal["scheduler"] = scheduler_payload
    run_post_settlement_callback(
        plan=plan,
        result=result,
        post_settlement=post_settlement,
        journal=journal,
        persist_journal=persist_journal,
    )
    if scheduler_payload.get("completed") is not True:
        journal.update(
            status="scheduler_action_required",
            receipt=_receipt(plan, result, completed_phases=completed_phases),
        )
        persist_tail_checkpoint(release=False)
        return execution_payload(
            plan,
            journal,
            execute=True,
            replayed=False,
            effects=effects,
        )

    completed_phases = list(BLOCKED_TRANSACTION_PHASES if blocked else TRANSACTION_PHASES)
    effects["scheduler_acknowledged"] = bool(scheduler_payload.get("acknowledged"))
    journal.update(
        status="committed",
        completed_phases=completed_phases,
        receipt=_receipt(plan, result, completed_phases=completed_phases),
    )
    persist_tail_checkpoint(release=True)
    return execution_payload(
        plan,
        journal,
        execute=True,
        replayed=False,
        effects=effects,
    )


def _recover_original_role_result(
    journal: dict[str, Any], plan: Mapping[str, Any], request: Mapping[str, Any], *,
    runner: HostRunner | None, completion_lifecycle_configured: bool, persist_journal: JournalPersist,
    resume_existing_turn: bool, task_validator: TaskValidator | None,
) -> bool:
    if (not resume_existing_turn or task_validator is None
            or plan.get("schema_version") != COMPLETE_TURN_PLAN_SCHEMA_VERSION):
        return False
    host = plan.get("host")
    original_profile = host.get("codex_role_preview") if isinstance(host, Mapping) else None
    observation = journal.get("codex_role_observation")
    if (not isinstance(runner, JournaledRoleHostRunner) or not original_profile
            or runner.profile_digest != original_profile or not isinstance(observation, Mapping)):
        return False
    return accept_recovered_host_result(
        journal, plan, runner.recover(request, observation), validator=validate_loopx_turn_host_result,
        completion_lifecycle_configured=completion_lifecycle_configured, persist_journal=persist_journal,
    )


def _admit_host_start(
    admit_start: Callable[[Mapping[str, Any]], dict[str, Any]] | None,
    *,
    needs_host: bool,
    journal: Mapping[str, Any] | None,
    turn_key: str,
    plan: Mapping[str, Any],
    host_projection: Mapping[str, Any],
    effects: Mapping[str, bool],
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    if not needs_host or admit_start is None:
        return None, None
    admission = admit_start({
        "turn_key": turn_key,
        "attempt": int(journal.get("host_attempt_count") or 0) + 1
        if journal is not None
        else 1,
    })
    if admission.get("admitted") is True:
        return admission, None
    waiting = {
        "status": "interval_wait",
        "host": host_projection,
        "completed_phases": [],
        "reason": str(
            admission.get("reason") or "automatic start not admitted"
        ),
        "admission": admission,
    }
    return admission, execution_payload(
        plan, waiting, execute=True, replayed=False, effects=effects
    )


def _read_retained_turn_result(
    plan: Mapping[str, Any], journal: Mapping[str, Any], *,
    request: Mapping[str, Any],
    journal_path: Path,
    goal_id: str,
    agent_id: str,
    turn_key: str,
    project: Path,
    quiet_options: Mapping[str, Any],
    empty_effects: dict[str, bool],
    recovery_decision: Mapping[str, Any],
    post_settlement: PostSettlement | None,
) -> dict[str, Any]:
    """Return the terminal receipt and read back any owed capability result under the journal lock."""
    payload = attach_turn_replay_epoch_metadata(
        execution_payload(plan, journal, execute=True, replayed=True, effects=empty_effects),
        plan=plan, request=request, journal_path=journal_path,
        goal_id=goal_id, agent_id=agent_id, turn_key=turn_key, project=project,
        options=quiet_options, existing_journal=journal,
    )
    payload.update(recover_post_settlement(plan=plan, post_settlement=post_settlement, journal=journal))
    payload["recovery"] = build_turn_recovery_audit(
        recovery_decision, journal, status="finished", host_invoked=False,
    )
    return payload


def _preview_turn_execution(
    plan: Mapping[str, Any], transaction: Mapping[str, Any], *,
    host_runner: HostRunner | None, resume_existing_turn: bool,
    host_projection: Mapping[str, Any], effects: Mapping[str, bool],
) -> dict[str, Any]:
    role_write_scope = (
        lambda request: _native_role_write_scope(request, host_runner)
    ) if isinstance(host_runner, JournaledRoleHostRunner) else None
    validate_turn_preview_request(
        plan, transaction, resume_existing_turn=resume_existing_turn, role_write_scope=role_write_scope,
    )
    return preview_execution_payload(plan, host_projection, effects)


@single_executor_per_turn_lane(execution_payload)
def run_loopx_turn_once(
    plan: Mapping[str, Any],
    *,
    host_argv: Sequence[str] | None = None,
    host_adapter_request_schema: str | None = None,
    host_recovery: GenericHostRecoveryDescriptor | None = None,
    host_runner: HostRunner | None = None,
    host_usage_readback: Callable[[], Mapping[str, Any] | None] | None = None,
    session_binding_resolver: SessionBindingResolver | None = None,
    project: Path,
    runtime_root: Path,
    goal_id: str,
    timeout_seconds: float | None,
    execute: bool,
    retry_failed: bool = False,
    resume_existing_turn: bool = False,
    explicit_replay: bool = False,
    cli_start_replay: CliStartReplay | None = None,
    terminal_role_replay: bool = False,
    decision_capture_payload: Mapping[str, Any] | None = None,
    require_decision_capture: bool = False,
    task_validator: TaskValidator | None = None,
    writeback: Writeback | None = None,
    completion_writeback: CompletionWriteback | None = None,
    completion_intent: CompletionIntent | None = None,
    terminal_closeout: TerminalCloseout | None = None,
    spend: Spend | None = None,
    writeback_resolver: TurnEffectResolver | None = None,
    spend_resolver: TurnEffectResolver | None = None,
    spend_confirmation_only: bool = False,
    terminal_closeout_resolver: TurnEffectResolver | None = None,
    scheduler: Scheduler | None = None,
    post_settlement: PostSettlement | None = None,
    adopt_session_candidate: Callable[[Mapping[str, Any]], bool] | None = None,
    settlement_admission: Callable[[], AbstractContextManager] | None = None,
    defer_progress_settlement: Callable[[], bool] | None = None,
    admit_start: Callable[[Mapping[str, Any]], dict[str, Any]] | None = None,
    confirm_start: Callable[[], None] | None = None,
    goal_admission: FirstPartyHostGoalAdmission | None = None,
    host_launch_guard: Callable[[], AbstractContextManager[None]] | None = None,
    epoch_prefetch: Mapping[str, Any] | None = None,
    quiet_turn: bool | Mapping[str, Any] = False,
    semantic_unit_fold: Mapping[str, Any] | None = None,
    host_input_renderer: HostInputRenderer | None | object = UNSET_HOST_INPUT_RENDERER,
) -> dict[str, Any]:
    argv, host_projection = prepare_host_invocation(
        plan, host_argv=host_argv, host_runner=host_runner, resume_existing_turn=resume_existing_turn,
        host_recovery=host_recovery, task_validator=task_validator,
    )
    transaction_plan = plan.get("transaction") if isinstance(plan.get("transaction"), dict) else {}
    settlement_lineage = _ensure_turn_settlement_plan(plan, transaction_plan)
    planned_host = plan.get("host") if isinstance(plan.get("host"), Mapping) else {}
    quiet_options = {
        "epoch_prefetch": epoch_prefetch, "quiet_turn": quiet_turn,
        "semantic_unit_fold": semantic_unit_fold, "decision_capture_payload": decision_capture_payload,
        "host": "generic-cli" if argv is not None else str(planned_host.get("kind") or ""),
        "host_input_renderer": host_input_renderer,
    }
    empty_effects = empty_turn_effects()
    if not execute:
        return _preview_turn_execution(
            plan, transaction_plan, host_runner=host_runner, resume_existing_turn=resume_existing_turn,
            host_projection=host_projection, effects=empty_effects,
        )
    request_builder = TurnHostReplayRequest(explicit_replay=execute and explicit_replay)
    request, turn_key = resolve_turn_request_or_quiet_wait(
        plan=plan, transaction_plan=transaction_plan, execute=execute,
        runtime_root=runtime_root, goal_id=goal_id, quiet_turn=quiet_turn,
        decision_capture_payload=decision_capture_payload,
        journal_path_fn=turn_journal_path, request_builder=request_builder.initial,
    )
    fail_closed = managed_executor_unavailable_payload(
        plan, execute=execute, host_projection=host_projection
    )
    if fail_closed is not None:
        # Refuse before journal/host/quota when the planned executor cannot launch.
        return execution_payload(
            plan, fail_closed, execute=True, replayed=False, effects=empty_effects
        )
    if writeback is None or spend is None or scheduler is None:
        raise ValueError(
            "executing run-once requires writeback, spend, and scheduler callbacks"
        )

    completion_lifecycle_configured = all(callback is not None for callback in (
        completion_writeback, completion_intent, terminal_closeout,
    ))
    journal_path = turn_journal_path(runtime_root, goal_id=goal_id, turn_key=turn_key)

    def persist_journal(snapshot: Mapping[str, Any]) -> None:
        if goal_admission is None or not goal_admission.enabled:
            _write_journal(journal_path, snapshot)
            return
        try:
            with goal_admission.source_journal_admission(
                runtime_root=runtime_root,
            ) as source_admission:
                if source_admission is None:
                    raise RuntimeError("source journal admission was not produced")
                _write_journal(
                    journal_path,
                    snapshot,
                    source_admission=source_admission,
                )
        except EffectRuntimeConflict as exc:
            if exc.diagnostic_code in {
                "goal_not_registered",
                "goal_authority_unavailable",
                "goal_instance_id_missing",
                "stale_goal_instance",
            }:
                raise FirstPartyHostRuntimeRejected(exc.diagnostic_code) from exc
            raise

    def persist_source_journal(source_admission: Mapping[str, Any]) -> None:
        _write_journal(
            journal_path,
            journal,
            source_admission=source_admission,
        )

    with exclusive_file_lock(journal_path):
        journal = _load_journal(journal_path)
        if cli_start_replay is not None:
            cli_start_replay.require_plan(journal.get("plan") if journal is not None else None)
        # Settlement recovery uses its cached host result and must not reserve
        # another interval. A new host attempt, including failed-result retry,
        # goes through admission before any host or journal attempt mutation.
        needs_host, validation_reinvokes_host, recorded_plan = host_attempt_requirements(
            journal, terminal_role_replay=terminal_role_replay)
        recovery_decision: dict[str, Any] | None = None
        if journal is not None:
            if goal_admission is not None:
                # One lifetime owner checks source instances and legacy registrations;
                # recovery does not reserve another quota interval.
                with goal_admission.launch_lifetime(
                    operation="turn_recovery_lifetime",
                ):
                    pass
            if recorded_plan is not None:
                # Recovery uses the recorded source through Host dispatch,
                # cached-result validation and settlement.
                plan, request = recorded_plan, request_builder.recorded(recorded_plan, stopped=journal.get("status") == "stopped")
            elif request is None:
                request = build_loopx_turn_host_request(plan)
            agent_id = effective_turn_agent_id(plan, settlement_lineage)
            assert_no_conflicting_quiet_turn_skip(
                journal_path=journal_path, goal_id=goal_id, agent_id=agent_id, turn_key=turn_key,
            )

            witness = None

            def recover_original_result() -> bool:
                nonlocal witness
                if host_recovery is not None and isinstance(host_runner, LaunchFinalizingHostRunner):
                    if (not explicit_replay or recorded_plan is None or journal.get("completed_phases")
                            or "host_result" in journal
                            or journal.get("host") != {"executable": "built-in", "kind": "codex-cli"}):
                        return False
                    witness = recover_host_candidate(
                        journal_path, turn_key=turn_key, attempt=journal.get("host_attempt_count"),
                        binding=journal.get("host_dispatch_capture"), argv=["codex-cli"], descriptor=host_recovery,
                        project=project, timeout_seconds=timeout_seconds, codex=True,
                    )
                    if witness is None or "candidate" not in witness:
                        return False
                    if goal_admission is not None:
                        with goal_admission.launch_lifetime(operation="turn_receipt_recovery_lifetime"):
                            pass
                    return _accept_codex_completion(
                        journal, plan, witness, session_binding_resolver=session_binding_resolver,
                        task_validator=task_validator, completion_lifecycle_configured=completion_lifecycle_configured,
                        persist_journal=persist_journal,
                    )
                if host_recovery is None:
                    return _recover_original_role_result(
                        journal, plan, request, runner=host_runner,
                        resume_existing_turn=resume_existing_turn, task_validator=task_validator,
                        completion_lifecycle_configured=completion_lifecycle_configured,
                        persist_journal=persist_journal,
                    )
                if not explicit_replay or not resume_existing_turn or recorded_plan is None:
                    return False
                candidate = recover_host_candidate(
                    journal_path, turn_key=turn_key, attempt=journal.get("host_attempt_count"),
                    binding=journal.get("host_dispatch_capture"), argv=argv, descriptor=host_recovery, project=project, timeout_seconds=timeout_seconds,
                )
                if candidate is not None and goal_admission is not None:
                    with goal_admission.launch_lifetime(operation="turn_receipt_recovery_lifetime"):
                        pass
                return accept_recovered_host_result(
                    journal, plan, candidate, validator=validate_loopx_turn_host_result,
                    completion_lifecycle_configured=completion_lifecycle_configured,
                    persist_journal=persist_journal,
                )

            assessment, original_result_recovered = assess_locked_turn_recovery(
                journal,
                request,
                goal_id=goal_id,
                agent_id=agent_id,
                turn_key=turn_key,
                retry_failed=retry_failed,
                terminal_role_replay=terminal_role_replay,
                session_binding_resolver=session_binding_resolver,
                recover_original_result=(lambda: False) if cli_start_replay is not None else recover_original_result,
            )
            if (assessment.decision.get("reason") == "host_outcome_unknown" and retry_failed
                    and witness is not None and "candidate" not in witness):
                # Reuse failed-attempt policy, identity and retry limits. Do
                # not change the original journal on any failed check.
                reconciled = dict(journal)
                failure = _host_failure(plan, kind=LoopXTurnResultKind.HOST_FAILURE, completed_phases=[],
                                        failed_phase="host_execute", reason="codex_cli_transport_lost")
                record_failed_host_stage_journal(
                    reconciled, reason=failure["reason"], receipt=failure["receipt"],
                    result_kind=LoopXTurnResultKind.HOST_FAILURE.value, failure_kind="transport_lost",
                    recovery_kind="resume_session", native_session_sha256=witness["native_session_sha256"],
                    persist_journal=lambda _: None,
                )
                assessment = assess_existing_turn_recovery(
                    reconciled, request, goal_id=goal_id, agent_id=agent_id, turn_key=turn_key,
                    retry_failed=True, session_binding_resolver=session_binding_resolver,
                )
                if assessment.decision.get("action") == "continue":
                    journal.update(reconciled)
            needs_host = needs_host and not original_result_recovered
            recovery_decision = assessment.decision
            action = recovery_decision.get("action")
            if cli_start_replay is not None and action != "return_existing":
                raise ValueError(f"The original dispatch has no replayable terminal result. {CLI_START_REPLAY_GUIDANCE}")
            if action == "return_existing":
                return _read_retained_turn_result(
                    plan, journal, request=request, journal_path=journal_path,
                    goal_id=goal_id, agent_id=agent_id, turn_key=turn_key, project=project,
                    quiet_options=quiet_options, empty_effects=empty_effects,
                    recovery_decision=recovery_decision, post_settlement=post_settlement,
                )
            request = require_turn_recovery_continuation(assessment)
        else:
            quiet_early, request = resolve_quiet_wait_or_replay_before_admission(
                plan=plan, request=request, journal_path=journal_path,
                goal_id=goal_id, turn_key=turn_key, settlement_lineage=settlement_lineage,
                host_projection=host_projection, empty_effects=empty_effects,
                needs_host=needs_host, goal_admission=goal_admission, options=quiet_options,
                payload_builder=execution_payload, request_builder=build_loopx_turn_host_request,
            )
            if quiet_early is not None:
                return quiet_early

        assert request is not None
        if needs_host and goal_admission is not None:
            goal_admission.require_current()
        if (reason := turn_transport_refusal(
            argv=argv, built_in=host_runner is not None, needs_host=needs_host,
            role_profile=host_runner.profile_digest if isinstance(host_runner, JournaledRoleHostRunner) else None,
            request_schema=request["schema_version"], adapter_schema=host_adapter_request_schema,
            journal=journal, recovery=recovery_decision, task_validator=task_validator,
            recorded_role_profile=(plan.get("host") or {}).get("codex_role_preview"),
        )) is not None:
            return execution_payload(
                plan, {"status": "unavailable", "host": host_projection, "reason": reason},
                execute=True, replayed=False, effects=empty_effects,
            )
        if journal is None and needs_host and (quiet_skip_payload := maybe_skip_quiet_turn_before_admission(
            plan=plan, journal_path=journal_path, goal_id=goal_id, turn_key=turn_key,
            settlement_lineage=settlement_lineage, host_projection=host_projection,
            empty_effects=empty_effects, payload_builder=execution_payload, options=quiet_options,
        )) is not None:
            return quiet_skip_payload
        capture, request, reason = (
            _prepare_host_dispatch(
                request, plan, journal_path=journal_path, journal=journal, decision=decision_capture_payload,
                require_capture=require_decision_capture, adapter_schema=host_adapter_request_schema,
                generic=argv is not None, runner=host_runner,
            )
            if needs_host else (None, request, None)
        )
        if reason is not None:
            return execution_payload(
                plan, {"status": "unavailable", "host": host_projection, "reason": reason},
                execute=True, replayed=False, effects=empty_effects,
            )
        if needs_host:
            check_pending_codex_dispatch(journal_path, plan)
        admission, admission_payload = _admit_host_start(
            admit_start, needs_host=needs_host, journal=journal, turn_key=turn_key,
            plan=plan, host_projection=host_projection, effects=empty_effects,
        )
        if admission_payload is not None:
            return admission_payload
        if capture is not None:
            plan = capture.publish()
        original_request = request
        epoch_metadata, request = prepare_turn_execution_epoch_context(
            plan=plan, request=request, journal_path=journal_path, goal_id=goal_id, turn_key=turn_key,
            project=project, settlement_lineage=settlement_lineage, options=quiet_options, existing_journal=journal, capture=capture, needs_host=needs_host)
        if journal is not None and recovery_decision is not None:
            journal["recovery_audit"] = build_turn_recovery_audit(
                recovery_decision, journal, status="started", host_invoked=None,
            )
            persist_journal(journal)

        if journal and journal.get("status") == "failed":
            reset_failed_turn_journal_with_epoch_metadata(
                journal,
                validation_reinvokes_host=validation_reinvokes_host,
                completed_prefix=list(TRANSACTION_PHASES[:2]),
                epoch_metadata=epoch_metadata,
            )
            persist_journal(journal)
        reserved_start = admission is not None and admission.get("reserved") is True
        if journal is None or reserved_start:
            journal = journal or {
                "schema_version": LOOPX_TURN_JOURNAL_SCHEMA_VERSION,
                "turn_key": turn_key,
                "goal_id": goal_id,
                "status": "in_progress",
                "host": host_projection,
                "completed_phases": [],
                "host_attempt_count": 0,
                "plan": dict(plan),
            }
            attach_epoch_metadata_to_journal(journal, epoch_metadata)
            if reserved_start:
                journal["admission"] = admission
            # The accepted reservation belongs to the initial snapshot. Keep
            # the later durable Host-attempt checkpoint and confirmation separate.
            persist_journal(journal)

        effects = dict(empty_effects)

        def finish_recovery(payload: dict[str, Any]) -> dict[str, Any]:
            if recovery_decision is None:
                return payload
            journal["recovery_audit"] = build_turn_recovery_audit(
                recovery_decision,
                journal,
                status="finished",
                host_invoked=effects.get("host_invoked") is True,
            )
            persist_journal(journal)
            payload["recovery"] = dict(journal["recovery_audit"])
            return payload

        def checkpoint_dispatch(value: str) -> None:
            assert host_recovery is not None
            if isinstance(host_runner, LaunchFinalizingHostRunner):
                check_pending_codex_dispatch(journal_path, plan, publish=True)
                value = json.dumps({"turn_key": turn_key, "attempt": journal["host_attempt_count"],
                                    "nonce": secrets.token_hex(16),
                                    "native_session_sha256": value}, sort_keys=True)
            record_host_dispatch(value, journal=journal, persist_journal=persist_journal, path=journal_path,
                                 turn_key=turn_key, argv=argv or ["codex-cli"], descriptor=host_recovery, project=project)

        result, completed_phases, terminal = _host_result_stage(
            plan,
            request,
            host_runner=host_runner,
            usage_runtime_root=runtime_root,
            usage_goal_id=goal_id,
            host_usage_readback=host_usage_readback,
            argv=argv,
            completion_lifecycle_configured=completion_lifecycle_configured,
            project=project,
            timeout_seconds=timeout_seconds,
            journal=journal,
            persist_journal=persist_journal,
            effects=effects,
            confirm_start=confirm_start if reserved_start else None,
            host_launch_guard=host_launch_guard,
            capture_dispatch=checkpoint_dispatch if host_recovery is not None and (argv is not None or host_runner is not None) else None,
            finalize_request=_host_request_finalizer(
                host_runner, plan, request, original_request, metadata=epoch_metadata, options=quiet_options,
                journal=journal, persist=persist_journal, journal_path=journal_path, goal_id=goal_id,
                settlement_lineage=settlement_lineage,
            ),
        )
        if terminal is not None:
            return finish_recovery(terminal)
        assert result is not None

        completed_phases, terminal = _task_validation_stage(
            plan,
            result,
            task_validator=task_validator,
            completed_phases=completed_phases,
            journal=journal,
            persist_journal=persist_journal,
            effects=effects,
            defer_progress_settlement=defer_progress_settlement,
        )
        if terminal is not None:
            return finish_recovery(terminal)

        with settlement_admission() if settlement_admission is not None else nullcontext():
            settled = _typed_settlement_stage(
                plan,
                result,
                completed_phases=completed_phases,
                journal=journal,
                persist_journal=persist_journal,
                effects=effects,
                writeback=writeback,
                completion_writeback=completion_writeback,
                completion_intent=completion_intent,
                terminal_closeout=terminal_closeout,
                spend=spend,
                spend_confirmation_only=spend_confirmation_only,
                effect_resolvers=turn_effect_resolvers(
                    writeback=writeback_resolver,
                    spend=spend_resolver,
                    terminal_closeout=terminal_closeout_resolver,
                ),
                scheduler=scheduler,
                post_settlement=post_settlement,
                adopt_session_candidate=adopt_session_candidate,
                source_effects=(
                    goal_admission.turn_effect_admission(
                        turn_key=turn_key,
                        journal_path=journal_path,
                    )
                    if goal_admission is not None
                    else None
                ),
                persist_source_journal=(
                    persist_source_journal
                    if goal_admission is not None and goal_admission.enabled
                    else None
                ),
            )
        commit_turn_quiet_state_after_success(
            settled=settled, epoch_metadata=epoch_metadata, plan=plan,
            journal_path=journal_path, goal_id=goal_id,
            settlement_lineage=settlement_lineage, options=quiet_options,
            result=result, journal=journal,
        )
        return finish_recovery(settled)
