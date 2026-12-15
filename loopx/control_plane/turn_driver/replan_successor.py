"""Typed outer-adapter replan successor contract for Todo-less Turn settlement."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

from ...authority import validate_public_safe_text
from ..coordination.coordination_state_contract_generated import COORDINATION_STATE_CONTRACT
from ..todos.contract import replan_successor_semantic_binding
from .turn_contract_generated import LoopXTurnResultKind

TURN_REPLAN_SUCCESSOR_SCHEMA_VERSION = "turn_replan_successor_v0"
HOST_REPLAN_SUCCESSOR_JSON_MAX_CHARS = 2_400
REPLAN_SUCCESSOR_TEXT_MAX_CHARS = 600
REPLAN_SUCCESSOR_PRIORITIES = frozenset(COORDINATION_STATE_CONTRACT["todo_priority"]["values"])
REPLAN_SUCCESSOR_MODES = frozenset({"create_successor", "settle_no_followup"})
_OUTCOME_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}$")
_CREATE_FIELDS = frozenset(
    {"schema_version", "mode", "text", "priority", "action_kind", "target_key", "outcome_id"}
)
_SETTLE_FIELDS = frozenset({"schema_version", "mode"})
_MATERIAL_KINDS = frozenset({
    LoopXTurnResultKind.VALIDATED_PROGRESS,
    LoopXTurnResultKind.VALIDATED_COMPLETION,
    LoopXTurnResultKind.REPAIR_REQUIRED,
    LoopXTurnResultKind.REPLAN_REQUIRED,
})


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def bounded_public_text(
    result: Mapping[str, Any], field: str, *, limit: int, required: bool, errors: list[str],
    omit_if_overlong: bool = False,
) -> str | None:
    """Validate one bounded public-safe string field and record any error."""
    value = result.get(field)
    if value is not None and not isinstance(value, str):
        errors.append(f"{field} must be a string")
        return None
    text = (value or "").strip()
    if required and not text:
        errors.append(f"{field} is required")
        return None
    if not text:
        return None
    overlong = len(text) > limit
    if overlong and (required or not omit_if_overlong):
        errors.append(f"{field} exceeds {limit} characters")
        return None
    try:
        validate_public_safe_text(f"host_result.{field}", text)
    except ValueError as exc:
        errors.append(str(exc))
        return None
    # Inspect the full source for unsafe content even if it will be omitted.
    return None if overlong else text


def is_todoless_autonomous_replan_plan(plan: Mapping[str, Any]) -> bool:
    """Return True when the plan targets an autonomous_replan without a selected Todo."""
    identity = _mapping(_mapping(_mapping(plan.get("transaction")).get("settlement_plan")).get("identity"))
    if identity.get("binding_kind") != "autonomous_replan" or identity.get("todo_id"):
        return False
    return not bool(_mapping(plan.get("route")).get("selected_todo")
        or _mapping(plan.get("work_contract")).get("selected_todo")
        or _mapping(_mapping(plan.get("turn_envelope")).get("action")).get("selected_todo"))


def is_todoless_autonomous_replan_journal(journal: Mapping[str, Any]) -> bool:
    """Return True when a Turn journal targets a Todo-less autonomous_replan."""
    receipt = _mapping(journal.get("receipt"))
    lineage = _mapping(receipt.get("lineage"))
    plan = _mapping(journal.get("plan"))
    identity = _mapping(_mapping(_mapping(plan.get("transaction")).get("settlement_plan")).get("identity"))
    work_contract = _mapping(plan.get("work_contract"))
    if (
        str(lineage.get("todo_id") or "").strip()
        or str(identity.get("todo_id") or "").strip()
        or bool(work_contract.get("selected_todo"))
        or bool(_mapping(plan.get("route")).get("selected_todo"))
        or bool(_mapping(_mapping(plan.get("turn_envelope")).get("action")).get("selected_todo"))
    ):
        return False
    if is_todoless_autonomous_replan_plan(plan):
        return True
    obligation = _mapping(work_contract.get("autonomous_replan_obligation"))
    return bool(
        str(lineage.get("replan_obligation_id") or "").strip()
        or (identity.get("binding_kind") == "autonomous_replan" and str(identity.get("replan_obligation_id") or "").strip())
        or str(obligation.get("obligation_id") or "").strip()
    )


def validation_retry_reinvokes_host(journal: Mapping[str, Any]) -> bool:
    """Return True when a failed validation Turn must clear cached host_result and re-invoke."""
    if journal.get("validation_stage") != "task_postcondition":
        return True
    task_validation = journal.get("task_validation")
    return (
        is_todoless_autonomous_replan_journal(journal)
        and isinstance(task_validation, Mapping)
        and task_validation.get("status") == "failed"
    )


def admitted_replan_obligation_and_packet(plan: Mapping[str, Any]) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    """Read the admitted autonomous_replan_obligation and replan_action_packet."""
    for holder_key in ("work_contract", "turn_envelope"):
        holder = _mapping(plan.get(holder_key))
        if holder:
            return _mapping(holder.get("autonomous_replan_obligation")), _mapping(holder.get("replan_action_packet"))
    return {}, {}


def plan_requires_replan_successor(plan: Mapping[str, Any]) -> bool:
    """Return True when a Todo-less autonomous_replan requires successor materialization."""
    if not is_todoless_autonomous_replan_plan(plan):
        return False
    obligation, packet = admitted_replan_obligation_and_packet(plan)
    satisfying = obligation.get("satisfying_semantic_outcomes")
    required_any = _mapping(packet.get("uncovered_frontier")).get("required_any_of")
    return (
        obligation.get("resolution_mode") == "todo_lifecycle_settlement"
        or (isinstance(satisfying, list) and satisfying == ["new_runnable_successor"])
        or (isinstance(required_any, list) and required_any == ["new_runnable_successor"])
    )


def replan_obligation_trigger_todos(plan: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return completed_advancement_without_successor triggers from the plan obligation."""
    raw_triggers = admitted_replan_obligation_and_packet(plan)[0].get("triggers")
    if not isinstance(raw_triggers, list):
        return []
    return [
        {"kind": "completed_advancement_without_successor", "todo_id": str(item["todo_id"]).strip(),
         **({"completion_turn_key": str(item["completion_turn_key"]).strip()}
            if isinstance(item.get("completion_turn_key"), str) and item["completion_turn_key"].strip() else {})}
        for item in raw_triggers
        if isinstance(item, Mapping) and item.get("kind") == "completed_advancement_without_successor"
        and str(item.get("todo_id") or "").strip()
    ]


def normalize_turn_replan_successor(value: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and normalize one turn_replan_successor_v0 payload."""
    if not isinstance(value, Mapping):
        raise ValueError("replan_successor must be a JSON object")
    if value.get("schema_version") != TURN_REPLAN_SUCCESSOR_SCHEMA_VERSION:
        raise ValueError(f"replan_successor schema_version must be {TURN_REPLAN_SUCCESSOR_SCHEMA_VERSION}")
    mode = value.get("mode")
    if not isinstance(mode, str) or mode not in REPLAN_SUCCESSOR_MODES:
        raise ValueError("replan_successor mode must be create_successor or settle_no_followup")
    unexpected = sorted(set(value) - (_CREATE_FIELDS if mode == "create_successor" else _SETTLE_FIELDS))
    if unexpected:
        raise ValueError("replan_successor has unsupported fields: " + ", ".join(unexpected))
    if mode == "settle_no_followup":
        return {"schema_version": TURN_REPLAN_SUCCESSOR_SCHEMA_VERSION, "mode": mode}

    raw_text = value.get("text")
    if not isinstance(raw_text, str) or not raw_text.strip():
        raise ValueError("replan_successor text is required")
    text = raw_text.strip()
    if len(text) > REPLAN_SUCCESSOR_TEXT_MAX_CHARS:
        raise ValueError(f"replan_successor text exceeds {REPLAN_SUCCESSOR_TEXT_MAX_CHARS} characters")
    validate_public_safe_text("host_result.replan_successor.text", text)

    raw_priority = value.get("priority")
    priority = (
        "P1"
        if raw_priority is None
        else (raw_priority.strip().upper() if isinstance(raw_priority, str) else "")
    )
    if priority not in REPLAN_SUCCESSOR_PRIORITIES:
        raise ValueError(
            "replan_successor priority must be one of: "
            + ", ".join(COORDINATION_STATE_CONTRACT["todo_priority"]["values"])
        )

    raw_action, raw_target = value.get("action_kind"), value.get("target_key")
    if not isinstance(raw_action, str) or not isinstance(raw_target, str):
        raise ValueError("replan_successor requires string action_kind and target_key")
    binding = replan_successor_semantic_binding(
        action_kind=raw_action, target_key=raw_target, explore_result_node_refs=None,
    )
    if binding is None or "target_key" not in binding:
        raise ValueError("replan_successor requires a valid action_kind and target_key")
    validate_public_safe_text("host_result.replan_successor.target_key", binding["target_key"])

    normalized: dict[str, Any] = {
        "schema_version": TURN_REPLAN_SUCCESSOR_SCHEMA_VERSION, "mode": mode, "text": text,
        "priority": priority, "action_kind": binding["action_kind"], "target_key": binding["target_key"],
    }
    if value.get("outcome_id") is not None:
        raw_oid = value["outcome_id"]
        if not isinstance(raw_oid, str) or not _OUTCOME_ID_PATTERN.fullmatch(raw_oid.strip()):
            raise ValueError("replan_successor outcome_id must be a valid non-empty identifier")
        oid = raw_oid.strip()
        validate_public_safe_text("host_result.replan_successor.outcome_id", oid)
        normalized["outcome_id"] = oid
    return normalized


def parse_host_replan_successor(
    result: Mapping[str, Any], *, from_journal: bool, errors: list[str],
) -> dict[str, Any] | None:
    """Decode replan_successor_json or cached replan_successor on a material result."""
    raw_json = result.get("replan_successor_json", "")
    try:
        if from_journal and "replan_successor" in result:
            if "replan_successor_json" in result:
                raise ValueError("cached replan_successor cannot also supply JSON")
            if not isinstance(result["replan_successor"], Mapping):
                raise ValueError("cached replan_successor must be a JSON object")
            return normalize_turn_replan_successor(result["replan_successor"])
        if not isinstance(raw_json, str):
            raise ValueError("replan_successor_json must be a JSON string")
        stripped = raw_json.strip()
        if not stripped:
            return None
        if len(raw_json) > HOST_REPLAN_SUCCESSOR_JSON_MAX_CHARS:
            raise ValueError("replan_successor_json exceeds the Host result limit")
        return normalize_turn_replan_successor(json.loads(stripped))
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        errors.append(f"invalid replan_successor: {exc}")
        return None


def has_nonempty_replan_successor(result: Mapping[str, Any], *, from_journal: bool) -> bool:
    """Return True when a non-material result illegally carries a replan successor."""
    if from_journal and "replan_successor" in result:
        return True
    if "replan_successor_json" not in result:
        return False
    raw = result["replan_successor_json"]
    return not isinstance(raw, str) or bool(raw.strip())


def validate_autonomous_replan_host_contract(
    plan: Mapping[str, Any], *, kind: LoopXTurnResultKind | None,
    replan_successor: Mapping[str, Any] | None, agent_vision: Mapping[str, Any] | None,
    from_journal: bool, errors: list[str],
) -> None:
    """Enforce host_result_contract rules for Todo-less autonomous_replan Turns."""
    if replan_successor is not None:
        if kind is not LoopXTurnResultKind.REPLAN_REQUIRED:
            errors.append("replan_successor_json requires result_kind replan_required")
        if replan_successor.get("mode") == "settle_no_followup":
            path_delta = _mapping(_mapping(agent_vision).get("path_delta"))
            if not isinstance(agent_vision, Mapping) or agent_vision.get("state") != "no_followup" or path_delta.get("outcome") != "stop":
                errors.append("replan_successor settle_no_followup requires agent_vision state=no_followup and path_delta.outcome=stop")
    if not from_journal and is_todoless_autonomous_replan_plan(plan) and kind in _MATERIAL_KINDS:
        if kind is not LoopXTurnResultKind.REPLAN_REQUIRED:
            errors.append("autonomous_replan without a selected todo requires result_kind replan_required")
        if plan_requires_replan_successor(plan) and replan_successor is None:
            errors.append("autonomous_replan requiring new_runnable_successor requires replan_successor_json")
