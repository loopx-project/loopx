"""Typed host-result validation and path-delta normalization for LoopX Turn execution.

Extracted from ``executor.py`` so bounded public-evidence checks, path-delta /
agent-vision normalization, and host-result contract validation stay cohesive
and independently testable while ``executor.py`` retains re-exports for callers.
"""
from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from ...authority import validate_public_safe_text
from ..capability_hooks import capability_result_fields, project_turn_context
from ..goals.goal_vision import normalize_goal_vision_packet
from ..reward_memory import reward_memory_automation_enabled
from ..work_items.delivery_batch_scale import require_delivery_batch_scale
from ..work_items.delivery_outcome import (
    explain_turn_scoped_settlement_gap,
    require_delivery_outcome,
)
from . import subagent_execution_topology as subagent
from .driver import turn_host_lineage
from .host_candidate import HOST_RESULT_EVIDENCE_LIMITS
from .replan_successor import (
    bounded_public_text as _bounded_public_text,
    has_nonempty_replan_successor,
    parse_host_replan_successor,
    validate_autonomous_replan_host_contract,
)
from .transaction import (
    LOOPX_TURN_RESULT_SCHEMA_VERSION,
    STOP_RESULT_KINDS as STOP_HOST_RESULT_KINDS,
    TRANSACTION_PHASES,
)
from .turn_contract_generated import LoopXTurnResultKind

HOST_AGENT_VISION_JSON_MAX_CHARS = 3_200
HOST_PROGRESS_OBSERVATION_JSON_MAX_CHARS = 4_096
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


def _validate_material_host_result(
    plan: Mapping[str, Any],
    result: Mapping[str, Any],
    *,
    kind: LoopXTurnResultKind | None,
    normalized: dict[str, object],
    from_journal: bool,
    errors: list[str],
) -> dict[str, Any] | None:
    progress_observation: dict[str, Any] | None = None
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
            # Observation transport does not add a no-spend Host closeout.
            # Refuse new candidates before preparing an impossible write.
            # Saved results retain provider readback/recovery: an effect
            # may already have committed under an older producer.
            settlement_gap = explain_turn_scoped_settlement_gap(
                str(normalized["delivery_outcome"]), None,
            )
            if settlement_gap:
                errors.append(settlement_gap)
    except ValueError as exc:
        errors.append(str(exc))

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
    return progress_observation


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
            "type": "string",
            "maxLength": HOST_REWARD_MEMORY_REFLECTION_JSON_MAX_CHARS,
        }
    allowed_fields = HOST_RESULT_FIELDS | subagent.subagent_host_result_fields(plan) | set(optional_fields)
    if from_journal:
        allowed_fields = allowed_fields | {"agent_vision", "progress_observation", "replan_successor"}
    unknown = sorted(set(result) - allowed_fields)
    if unknown:
        errors.append("unsupported host result fields: " + ", ".join(unknown))
    if result.get("schema_version") != LOOPX_TURN_RESULT_SCHEMA_VERSION:
        errors.append("unsupported host result schema_version")

    raw_transaction = plan.get("transaction")
    transaction: dict[str, Any] = raw_transaction if isinstance(raw_transaction, dict) else {}
    turn_key = str(transaction.get("turn_key") or "")
    if not turn_key or str(result.get("turn_key") or "") != turn_key:
        errors.append("host result turn_key does not match the transaction plan")

    try:
        kind: LoopXTurnResultKind | None = LoopXTurnResultKind(str(result.get("result_kind") or ""))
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
        if not isinstance(descriptor, Mapping):
            continue
        max_len = descriptor.get("maxLength")
        if not isinstance(max_len, int):
            continue
        text = _bounded_public_text(
            result, field, limit=max_len, required=False, errors=errors,
        )
        if text:
            if material:
                normalized[field] = text
            else:
                errors.append("non-material host results cannot declare optional capability results")
    progress_observation = None
    if material:
        progress_observation = _validate_material_host_result(
            plan,
            result,
            kind=kind,
            normalized=normalized,
            from_journal=from_journal,
            errors=errors,
        )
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
        "result": (
            normalized
            if progress_observation is None
            else {**normalized, "progress_observation": progress_observation}
        ),
        "errors": errors,
    }


__all__ = [
    "HOST_AGENT_VISION_JSON_MAX_CHARS",
    "HOST_PATH_DELTA_MODES",
    "HOST_PROGRESS_OBSERVATION_JSON_MAX_CHARS",
    "HOST_RESULT_FIELDS",
    "HOST_RESULT_TEXT_LIMITS",
    "HOST_REWARD_MEMORY_REFLECTION_JSON_MAX_CHARS",
    "MATERIAL_HOST_RESULT_KINDS",
    "_bounded_public_evidence",
    "_normalize_host_path_delta",
    "validate_loopx_turn_host_result",
]
