"""Project, merge and repair semantic replan guard companion fields."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from pathlib import Path

from ...file_lock import exclusive_cross_runtime_file_lock
from ...rollout_event_log import (
    _append_rollout_event_line,
    _safe_details,
    build_rollout_event,
    load_rollout_events,
    rollout_event_log_path,
)
from ..effect_runtime import EffectRuntimeRejected, effect_runtime_projection_result
from ..todos.contract import normalize_todo_id
from ..work_items.autonomous_replan_obligation import (
    AUTONOMOUS_REPLAN_DEFAULT_STOP_CONDITION,
    AUTONOMOUS_REPLAN_DEFAULT_STOP_CONTRACT_ID,
    AUTONOMOUS_REPLAN_DIGEST_COMPATIBILITY_STOP_CONDITION,
)
from .error_codes import (
    HeartbeatReceiptIdentityConflictError,
    MalformedSettlementStateError,
)

def replan_capability_receipt_details(guard: Mapping[str, object]) -> dict[str, object]:
    """Use the same receipt fields for Quota, Turn and reentry checks."""
    return {
        "semantic_replan_capability_id": guard["capability_id"],
        "semantic_replan_gap_id": guard["gap_id"],
        "semantic_replan_frontier_revision": guard["frontier_revision"],
    }


def replan_review_receipt_details(
    obligation: object, *, agent_id: str | None, semantic_replan_obligation_id: str | None,
) -> dict[str, object]:
    """Encode only the bounded review source admitted by the shared replan policy."""
    if (
        not semantic_replan_obligation_id
        or not isinstance(obligation, Mapping)
        or obligation.get("obligation_id") != semantic_replan_obligation_id
    ):
        return {}
    from ..work_items.replan_semantics_codec import project_replan_semantics

    source = project_replan_semantics({
        "operation": "receipt_review_source",
        "agent_id": agent_id,
        "obligation": {key: value for key, value in obligation.items() if key != "replan_context"},
    })
    review = source["review_source"] if isinstance(source, Mapping) else None
    if not isinstance(review, Mapping):
        return {}
    # Retain a short public stop clause verbatim.  A longer clause can
    # still preserve its semantic identity through a digest, but only
    # when the public metadata serializer accepts the entire source
    # without private markers or whitespace normalization.  Unsafe or
    # otherwise lossy sources keep legacy strict recovery.
    try:
        safe = _safe_details({
            "semantic_replan_review_kind": review["kind"],
            "semantic_replan_review_stop_condition": review["stop_condition"],
            **({"semantic_replan_review_trigger_checkpoints": review["trigger_checkpoints"]}
               if "trigger_checkpoints" in review else {}),
        })
    except ValueError:
        safe = {}
    stop_condition = review.get("stop_condition")
    checkpoints = review.get("trigger_checkpoints")
    checkpoints_preserved = safe.get("semantic_replan_review_trigger_checkpoints") == checkpoints
    if checkpoints_preserved and safe.get("semantic_replan_review_stop_condition") == stop_condition:
        return dict(safe)
    if not (
        checkpoints_preserved
        and safe.get("semantic_replan_review_kind") == review.get("kind")
        and isinstance(stop_condition, str)
        and len(stop_condition) > 240
        and " ".join(stop_condition.split()) == stop_condition
    ):
        return {}
    stop_details: dict[str, object] = {
        "semantic_replan_review_kind": safe["semantic_replan_review_kind"],
        # Older readers require the scalar stop field.  Keep them
        # fail-closed on this path while a current reader verifies
        # the full clause through its digest (and known contract,
        # when available).
        "semantic_replan_review_stop_condition": (
            AUTONOMOUS_REPLAN_DIGEST_COMPATIBILITY_STOP_CONDITION
        ),
        "semantic_replan_review_stop_condition_sha256": hashlib.sha256(
            stop_condition.encode("utf-8")
        ).hexdigest(),
    }
    if stop_condition == AUTONOMOUS_REPLAN_DEFAULT_STOP_CONDITION:
        stop_details["semantic_replan_review_stop_contract_id"] = (
            AUTONOMOUS_REPLAN_DEFAULT_STOP_CONTRACT_ID
        )
    if isinstance(checkpoints, str):
        stop_details["semantic_replan_review_trigger_checkpoints"] = checkpoints
    return stop_details


def _call_receipt_policy(operation: str, params: dict[str, object]) -> dict[str, object]:
    try:
        result = effect_runtime_projection_result("quota.heartbeat_receipt.plan", {"operation": operation, **params})
    except EffectRuntimeRejected as exc:
        if exc.diagnostic_code == "heartbeat_receipt_identity_conflict":
            raise HeartbeatReceiptIdentityConflictError(str(exc)) from None
        raise ValueError(str(exc)) from None
    if not isinstance(result, dict):
        raise TypeError(f"TypeScript {operation} shape mismatch")
    return result


def _apply_receipt_details_patch(
    base_details: Mapping[str, object],
    plan: Mapping[str, object],
    *,
    incoming_details: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Apply TS field-level updates/deletes onto Python's lossless scalar metadata."""
    patch = plan.get("details_patch")
    if not isinstance(patch, Mapping):
        raise TypeError("missing receipt changes")
    removed, updates = patch.get("delete"), patch.get("set")
    if not isinstance(removed, list) or not all(isinstance(k, str) for k in removed) or not isinstance(updates, Mapping):
        raise TypeError("invalid receipt changes")
    merged = dict(base_details)
    if incoming_details is not None:
        merged.update(incoming_details)
    for key in removed:
        merged.pop(key, None)
    merged.update(updates)
    return merged


def _guard_snapshot(event: Mapping[str, object]) -> dict[str, object]:
    details = event.get("details")
    return {
        "event_id": event.get("event_id"),
        "causality": event.get("causality"),
        "details": {
            k: v for k, v in details.items()
            if k.startswith("semantic_replan_") or k in ("settlement_receipt_revision", "settlement_effect_id")
        } if isinstance(details, Mapping) else {},
    }


def has_orphaned_identity_upgrade_replan_guard(event: Mapping[str, object] | None) -> bool:
    details = event.get("details") if event else None
    if not event or not isinstance(details, Mapping) or details.get("settlement_receipt_revision") != "identity_upgrade":
        return False
    return _call_receipt_policy("repair", {"effective": _guard_snapshot(event)})["orphaned"] is True


def _repair_facts(effective: Mapping[str, object], matching: Sequence[Mapping[str, object]]) -> dict[str, object]:
    return {
        "matching": [_guard_snapshot(row) for row in matching],
        "effective_index": next(i for i, row in enumerate(matching) if row is effective),
    }


def _repair_details(effective: Mapping[str, object], matching: Sequence[Mapping[str, object]]) -> dict[str, object] | None:
    details = effective.get("details")
    if not isinstance(details, Mapping) or details.get("settlement_receipt_revision") != "identity_upgrade":
        return None
    plan = _call_receipt_policy("repair", {
        "effective": _guard_snapshot(effective), **_repair_facts(effective, matching),
    })
    if plan.get("details_patch") is None:
        return None
    return _apply_receipt_details_patch(details, plan)


def is_malformed_settlement_state_error(error: BaseException) -> bool:
    """Return True when TS settlement readback emitted ``malformed_settlement_state``."""

    return (
        isinstance(error, MalformedSettlementStateError)
        or getattr(error, "diagnostic_code", None) == "malformed_settlement_state"
    )


def append_repaired_identity_upgrade_receipt(
    log_path: Path,
    *,
    goal_id: str,
    agent_id: str,
    turn_instance_id: str,
    effective: Mapping[str, object],
    repaired_details: Mapping[str, object],
    goal_ref: Mapping[str, object] | None,
) -> dict[str, object]:
    """Append a corrective quota_should_run receipt preserving settlement binding."""

    effective_details_value = effective.get("details")
    effective_details: Mapping[str, object] = (
        effective_details_value if isinstance(effective_details_value, Mapping) else {}
    )
    source_event_id = str(effective.get("event_id") or "").strip() or None
    repaired = build_rollout_event(
        goal_id=goal_id,
        event_kind="quota_should_run",
        goal_ref=goal_ref,
        agent_id=agent_id,
        todo_id=normalize_todo_id(
            repaired_details.get("todo_id") or effective_details.get("todo_id")
        ),
        run_id=turn_instance_id,
        status=str(effective.get("status") or "normal_run"),
        summary=(
            "heartbeat quota receipt repaired stale semantic replan guard "
            f"for turn={turn_instance_id}"
        ),
        source_event_id=source_event_id,
        caused_by=source_event_id,
        details=dict(repaired_details),
    )
    _append_rollout_event_line(log_path, repaired)
    return repaired


def repair_orphaned_identity_upgrade_heartbeat_receipt(
    runtime_root: Path,
    *,
    goal_id: str,
    agent_id: str,
    turn_instance_id: str,
    goal_ref: Mapping[str, object] | None = None,
) -> tuple[dict[str, object] | None, bool]:
    """Append a same-binding cleanup event when identity_upgrade leaked parent guard."""

    from .heartbeat_receipt import _effective_heartbeat_receipt, _heartbeat_receipt_events

    log_path = rollout_event_log_path(runtime_root, goal_id)
    if not log_path.exists():
        return None, False
    with exclusive_cross_runtime_file_lock(
        log_path, operation="repair_heartbeat_receipt_replan_guard"
    ):
        events = load_rollout_events(log_path)
        matching = _heartbeat_receipt_events(
            events,
            goal_id=goal_id,
            agent_id=agent_id,
            turn_instance_id=turn_instance_id,
            goal_ref=goal_ref,
        )
        effective, existing_identity = _effective_heartbeat_receipt(matching)
        if effective is None or existing_identity is None:
            return effective, False
        repaired_details = _repair_details(
            effective, matching
        )
        if repaired_details is None:
            return effective, False
        repaired = append_repaired_identity_upgrade_receipt(
            log_path,
            goal_id=goal_id,
            agent_id=agent_id,
            turn_instance_id=turn_instance_id,
            effective=effective,
            repaired_details=repaired_details,
            goal_ref=goal_ref,
        )
        return repaired, True


def repair_orphaned_identity_upgrade_heartbeat_receipts_for_agent(
    runtime_root: Path,
    *,
    goal_id: str,
    agent_id: str,
    goal_ref: Mapping[str, object] | None = None,
) -> int:
    """Repair all historical Turn receipts for one agent that leaked parent guards."""

    from .heartbeat_receipt import (
        _agent_heartbeat_receipt_events,
        _effective_heartbeat_receipt,
    )

    log_path = rollout_event_log_path(runtime_root, goal_id)
    if not log_path.exists():
        return 0
    with exclusive_cross_runtime_file_lock(
        log_path, operation="repair_heartbeat_receipt_replan_guard"
    ):
        events = load_rollout_events(log_path)
        agent_events = _agent_heartbeat_receipt_events(
            events, goal_id=goal_id, agent_id=agent_id, goal_ref=goal_ref,
        )
        events_by_turn: dict[str, list[dict[str, object]]] = {}
        for event in agent_events:
            turn_id = str(event.get("run_id") or "").strip()
            if turn_id:
                events_by_turn.setdefault(turn_id, []).append(event)
        repaired_count = 0
        for turn_id, turn_events in events_by_turn.items():
            effective, existing_identity = _effective_heartbeat_receipt(turn_events)
            if effective is None or existing_identity is None:
                continue
            repaired_details = _repair_details(
                effective, turn_events
            )
            if repaired_details is None:
                continue
            append_repaired_identity_upgrade_receipt(
                log_path,
                goal_id=goal_id,
                agent_id=agent_id,
                turn_instance_id=turn_id,
                effective=effective,
                repaired_details=repaired_details,
                goal_ref=goal_ref,
            )
            repaired_count += 1
        return repaired_count
