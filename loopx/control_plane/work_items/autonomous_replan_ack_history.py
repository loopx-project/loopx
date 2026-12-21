"""GoalRef ownership filtering and receipt-bound rollout history order facade.

Delegates ownership filtering and single-pass writeback-order matching to
``autonomous_replan_ack_history_policy.ts`` under
``work_item.autonomous_replan_ack_history.project`` in one O(1) runtime
crossing, preserving original Python mapping objects and exact single-read
scan efficiency over rollout events.
"""

from __future__ import annotations

from collections.abc import Mapping, MutableMapping, Sequence
from enum import Enum
from typing import TypeVar

from ..effect_runtime import EffectRuntimeRejected, effect_runtime_projection_result
from ..goals.goal_ref_validation import exact_goal_ref

AckMapping = Mapping[str, object]
AckObject = dict[str, object]
_RunT = TypeVar("_RunT", bound=Mapping[str, object])
_MutableRecordT = TypeVar("_MutableRecordT", bound=MutableMapping[str, object])

_POLICY_METHOD = "work_item.autonomous_replan_ack_history.project"
_REQUEST_SCHEMA = "autonomous_replan_ack_history_policy_request_v0"
_RESULT_SCHEMA = "autonomous_replan_ack_history_policy_result_v0"


def _unwrap(value: object) -> object:
    return value.value if isinstance(value, Enum) else value


def _binding_text(value: object) -> str:
    raw = _unwrap(value)
    return str(raw or "").strip()


def _wire_scalar(value: object) -> object:
    raw = _unwrap(value)
    if raw is None or isinstance(raw, (bool, int, float, str)):
        return raw
    return str(raw)


def _event_details(event: AckMapping) -> AckMapping:
    details = event.get("details")
    return details if isinstance(details, Mapping) else {}


def _parsed_exact_goal_ref(value: object) -> dict[str, str] | None:
    """Parse one exact GoalRef, keeping the native string-only rule."""
    if not isinstance(value, Mapping):
        return None
    goal_id = value.get("goal_id")
    instance_id = value.get("goal_instance_id")
    if not isinstance(goal_id, str) or not isinstance(instance_id, str):
        return None
    try:
        return exact_goal_ref(goal_id, instance_id)
    except ValueError:
        return None


def _owner_goal_ref(goal_ref: AckMapping | None, *, goal_id: str) -> dict[str, str] | None:
    """Normalize the quota owner. None is the alias owner."""
    if goal_ref is None:
        return None
    owner = _parsed_exact_goal_ref(goal_ref)
    if owner is None or owner["goal_id"] != _binding_text(goal_id):
        raise ValueError("historical ACK GoalRef does not match goal_id")
    return owner


def _record_owned_by_goal_ref(record: AckMapping, owner: dict[str, str] | None) -> bool:
    """Match quotaOwnerOwnsProjection for one rollout or run-index row."""
    if owner is None:
        return "goal_ref" not in record
    if "goal_ref" not in record:
        return False
    return _parsed_exact_goal_ref(record.get("goal_ref")) == owner


def _owned_records(records: Sequence[_RunT] | None, owner: dict[str, str] | None) -> list[_RunT]:
    return [
        record for record in records or ()
        if isinstance(record, Mapping) and _record_owned_by_goal_ref(record, owner)
    ]


def _wire_goal_ref(value: object) -> object:
    if not isinstance(value, Mapping):
        return None
    return {
        "goal_id": _wire_scalar(value.get("goal_id")),
        "goal_instance_id": _wire_scalar(value.get("goal_instance_id")),
    }


def _wire_run(run: AckMapping) -> dict[str, object]:
    ack = run.get("autonomous_replan_ack")
    ack_map: AckMapping = ack if isinstance(ack, Mapping) else {}
    delta = ack_map.get("semantic_delta")
    delta_map: AckMapping = delta if isinstance(delta, Mapping) else {}
    identity = run.get("settlement_identity")
    identity_map: AckMapping = identity if isinstance(identity, Mapping) else {}
    return {
        "has_goal_ref": "goal_ref" in run,
        "goal_ref": _wire_goal_ref(run.get("goal_ref")) if "goal_ref" in run else None,
        "ack_recorded": ack_map.get("recorded") is True,
        "turn_instance_id": _wire_scalar(run.get("turn_instance_id")),
        "ack_obligation_id": _wire_scalar(delta_map.get("obligation_id")),
        "todo_id": _wire_scalar(run.get("todo_id")),
        "settlement_todo_id": _wire_scalar(identity_map.get("todo_id")),
        "settlement_effect_id": _wire_scalar(identity_map.get("effect_id")),
    }


def _wire_event(event: AckMapping) -> dict[str, object]:
    # Read event_kind exactly once to keep single-pass scan efficiency.
    details = _event_details(event)
    return {
        "has_goal_ref": "goal_ref" in event,
        "goal_ref": _wire_goal_ref(event.get("goal_ref")) if "goal_ref" in event else None,
        "event_kind": _wire_scalar(event.get("event_kind")),
        "goal_id": _wire_scalar(event.get("goal_id")),
        "agent_id": _wire_scalar(event.get("agent_id")),
        "run_id": _wire_scalar(event.get("run_id")),
        "event_id": _wire_scalar(event.get("event_id")),
        "recorded_at": _wire_scalar(event.get("recorded_at")),
        "todo_id": _wire_scalar(event.get("todo_id")),
        "details": {
            "autonomous_replan_recorded": details.get("autonomous_replan_recorded") is True,
            "replan_obligation_id": _wire_scalar(details.get("replan_obligation_id")),
            "settlement_effect_id": _wire_scalar(details.get("settlement_effect_id")),
            "todo_id": _wire_scalar(details.get("todo_id")),
            "pending_action_selection_todo_id": _wire_scalar(
                details.get("pending_action_selection_todo_id")
            ),
        },
    }


def _invoke_policy(operation: str, payload: dict[str, object]) -> dict[str, object]:
    try:
        response = effect_runtime_projection_result(
            _POLICY_METHOD,
            {"schema_version": _REQUEST_SCHEMA, "operation": operation, **payload},
        )
    except EffectRuntimeRejected as exc:
        if "does not match goal_id" in str(exc):
            raise ValueError("historical ACK GoalRef does not match goal_id") from None
        raise
    if not isinstance(response, dict) or response.get("schema_version") != _RESULT_SCHEMA:
        raise RuntimeError("Invalid TypeScript autonomous replan ACK history response")
    return response


def drop_unowned_recorded_replan_acks(
    runs: Sequence[_RunT] | None, *, goal_id: str, goal_ref: AckMapping | None,
) -> tuple[list[_RunT], bool]:
    """Drop recorded replan ACKs that belong to another Goal instance."""
    owner = _owner_goal_ref(goal_ref, goal_id=goal_id)
    mapping_runs = [run for run in runs or () if isinstance(run, Mapping)]
    response = _invoke_policy(
        "drop_unowned",
        {"goal_id": goal_id, "goal_ref": owner, "runs": [_wire_run(r) for r in mapping_runs]},
    )
    kept_indexes = response.get("kept_indexes")
    changed = response.get("changed")
    if not isinstance(kept_indexes, list) or not isinstance(changed, bool):
        raise RuntimeError("Invalid TypeScript drop_unowned response")
    kept = [mapping_runs[idx] for idx in kept_indexes if isinstance(idx, int)]
    return kept, changed


def _admission_event_index(
    events: Sequence[AckMapping], *, goal_id: str, agent_id: str,
    turn_instance_id: str, recorded_at: str,
    owner_goal_ref: dict[str, str] | None, event_id: str | None = None,
) -> int | None:
    response = _invoke_policy(
        "admission_event_index",
        {
            "goal_id": goal_id, "agent_id": agent_id, "turn_instance_id": turn_instance_id,
            "recorded_at": recorded_at, "owner_goal_ref": owner_goal_ref, "event_id": event_id,
            "events": [_wire_event(e) for e in events if isinstance(e, Mapping)],
        },
    )
    idx = response.get("index")
    return idx if isinstance(idx, int) else None


def _source_run(
    runs: Sequence[AckMapping] | None, *, turn_instance_id: str, obligation_id: str,
    owner_goal_ref: dict[str, str] | None,
) -> AckMapping:
    mapping_runs = [r for r in runs or () if isinstance(r, Mapping)]
    goal_id = owner_goal_ref["goal_id"] if owner_goal_ref else ""
    idx = _invoke_policy(
        "source_run_index",
        {
            "goal_id": goal_id, "turn_instance_id": turn_instance_id,
            "obligation_id": obligation_id, "owner_goal_ref": owner_goal_ref,
            "runs": [_wire_run(r) for r in mapping_runs],
        },
    ).get("index")
    return mapping_runs[idx] if isinstance(idx, int) and 0 <= idx < len(mapping_runs) else {}


def _expected_todo_receipt(
    run: AckMapping, events: Sequence[AckMapping], *,
    goal_id: str, agent_id: str, turn_instance_id: str, obligation_id: str,
    owner_goal_ref: dict[str, str] | None,
) -> tuple[str, str]:
    response = _invoke_policy(
        "expected_todo_receipt",
        {
            "goal_id": goal_id, "agent_id": agent_id, "turn_instance_id": turn_instance_id,
            "obligation_id": obligation_id, "owner_goal_ref": owner_goal_ref,
            "run": _wire_run(run),
            "events": [_wire_event(e) for e in events if isinstance(e, Mapping)],
        },
    )
    todo_id, effect_id = response.get("todo_id"), response.get("effect_id")
    return (
        todo_id if isinstance(todo_id, str) else "",
        effect_id if isinstance(effect_id, str) else "",
    )


def _writeback_event_is_bound(
    event: AckMapping, run: AckMapping, events: Sequence[AckMapping], *,
    goal_id: str, agent_id: str, obligation_id: str, turn_instance_id: str,
    owner_goal_ref: dict[str, str] | None,
) -> bool:
    bound = _invoke_policy(
        "writeback_event_is_bound",
        {
            "goal_id": goal_id, "agent_id": agent_id, "obligation_id": obligation_id,
            "turn_instance_id": turn_instance_id, "owner_goal_ref": owner_goal_ref,
            "event": _wire_event(event), "run": _wire_run(run),
            "events": [_wire_event(e) for e in events if isinstance(e, Mapping)],
        },
    ).get("bound")
    return bound is True


def _original_writeback_event_index(
    events: Sequence[AckMapping], runs: Sequence[AckMapping] | None, *,
    goal_id: str, agent_id: str, obligation_id: str, turn_instance_id: str,
    owner_goal_ref: dict[str, str] | None,
) -> int | None:
    idx = _invoke_policy(
        "original_writeback_event_index",
        {
            "goal_id": goal_id, "agent_id": agent_id, "obligation_id": obligation_id,
            "turn_instance_id": turn_instance_id, "owner_goal_ref": owner_goal_ref,
            "runs": [_wire_run(r) for r in runs or () if isinstance(r, Mapping)],
            "events": [_wire_event(e) for e in events if isinstance(e, Mapping)],
        },
    ).get("index")
    return idx if isinstance(idx, int) else None


def _attach_writeback_order_owned(
    candidates: Sequence[_MutableRecordT], events: Sequence[AckMapping], *,
    goal_id: str, agent_id: str, obligation_id: str,
    guard_recorded_at: str | None, guard_turn_instance_id: str | None,
    owned_runs: Sequence[AckMapping], owner: dict[str, str] | None,
    admission_event_id: str | None = None,
) -> None:
    if not candidates:
        return
    response = _invoke_policy(
        "attach_writeback_order",
        {
            "goal_id": goal_id,
            "agent_id": agent_id,
            "obligation_id": obligation_id,
            "guard_recorded_at": guard_recorded_at,
            "guard_turn_instance_id": guard_turn_instance_id,
            "admission_event_id": admission_event_id,
            "owner_goal_ref": owner,
            "candidate_turns": [_binding_text(c.get("turn_instance_id")) for c in candidates],
            "events": [_wire_event(e) for e in events if isinstance(e, Mapping)],
            "owned_runs": [_wire_run(r) for r in owned_runs if isinstance(r, Mapping)],
        },
    )
    attachments = response.get("attachments")
    if not isinstance(attachments, list) or len(attachments) != len(candidates):
        raise RuntimeError("Invalid TypeScript attach_writeback_order response")
    for candidate, attachment in zip(candidates, attachments, strict=True):
        if not isinstance(attachment, dict):
            continue
        for key, value in attachment.items():
            if isinstance(key, str):
                candidate[key] = value


def attach_historical_ack_writeback_order(
    candidates: Sequence[_MutableRecordT], events: Sequence[AckMapping], *,
    goal_id: str, agent_id: str, obligation_id: str,
    guard_recorded_at: str | None, guard_turn_instance_id: str | None,
    runs: Sequence[AckMapping] | None = None, goal_ref: AckMapping | None = None,
    admission_event_id: str | None = None,
) -> None:
    """Copy the original refresh event order onto matching ACK candidates."""
    owner = _owner_goal_ref(goal_ref, goal_id=goal_id)
    _attach_writeback_order_owned(
        candidates, events, goal_id=goal_id, agent_id=agent_id,
        obligation_id=obligation_id, guard_recorded_at=guard_recorded_at,
        guard_turn_instance_id=guard_turn_instance_id,
        owned_runs=_owned_records(runs, owner), owner=owner,
        admission_event_id=admission_event_id,
    )
