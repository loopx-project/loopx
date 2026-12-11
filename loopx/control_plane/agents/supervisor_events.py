"""Python facade and file-locked store adapter for TS-owned supervisor events policy."""

from __future__ import annotations

from collections.abc import Mapping
from enum import Enum
from pathlib import Path
from typing import Any

from ..effect_runtime import EffectRuntimeRejected, effect_runtime_result
from .supervisor import normalize_supervisor_decision
from .supervisor_event_log import (
    LOCAL_PRIVATE_PRIVACY,
    SUPERVISOR_PROPOSED,
    SUPERVISOR_RECEIPT_RECORDED,
    SupervisorEventStore,
    make_supervisor_event,
)

SUPERVISOR_EVENT_LOG_NAME = "supervisor-events.jsonl"
SUPERVISOR_EVENT_PROJECTION_SCHEMA_VERSION = "supervisor_event_projection_v0"
SUPERVISOR_RECEIPT_SCHEMA_VERSION = "supervisor_host_receipt_v1"


class SupervisorReceiptOutcome(str, Enum):
    EXECUTED = "executed"
    REJECTED = "rejected"
    FAILED = "failed"


class SupervisorRollbackMode(str, Enum):
    COMPENSATING_ACTION = "compensating_action"
    NOT_REVERSIBLE = "not_reversible"


def _call_policy(operation: str, **params: object) -> dict[str, Any]:
    try:
        result = effect_runtime_result(
            "agent.supervisor_events.policy",
            {"operation": operation, **params},
            large_local_snapshot=True,
        )
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from None
    if not isinstance(result, Mapping):
        raise RuntimeError("TypeScript agent.supervisor_events.policy returned invalid payload")
    return dict(result)


def _plain_json(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _plain_json(entry) for key, entry in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain_json(entry) for entry in value]
    return value


def supervisor_event_log_path(runtime_root: Path, goal_id: str) -> Path:
    # Supervisor events share the same goal-scoped storage boundary as rollout
    # events; validate before constructing a path so CLI reads and writes cannot
    # escape the runtime goals directory.
    from ...history import validate_goal_id_path_segment

    safe_goal_id = validate_goal_id_path_segment(goal_id)
    return runtime_root.expanduser() / "goals" / safe_goal_id / SUPERVISOR_EVENT_LOG_NAME


def build_supervisor_proposal_event(
    *,
    goal_id: str,
    supervisor: Mapping[str, Any],
    decision: Mapping[str, Any],
    recorded_at: str | None = None,
) -> dict[str, Any]:
    from ...history import validate_goal_id_path_segment

    safe_goal_id = validate_goal_id_path_segment(goal_id)
    normalized = normalize_supervisor_decision(decision, supervisor=supervisor)
    _call_policy("reject_inline_secrets", value=normalized, field="decision")
    decision_id = str(normalized["decision_id"])
    supervisor_agent_id = str(supervisor.get("agent_id") or "")
    return make_supervisor_event(
        event_id=f"supervisor-proposal-{decision_id}",
        goal_id=safe_goal_id,
        event_type=SUPERVISOR_PROPOSED,
        refs={
            "decision_id": decision_id,
            "supervisor_agent_id": supervisor_agent_id,
        },
        payload={"decision": normalized},
        recorded_at=recorded_at,
    )


def normalize_supervisor_receipt(
    raw: Mapping[str, Any],
    *,
    proposal: Mapping[str, Any],
    host_capabilities: list[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    return dict(
        _call_policy(
            "normalize_supervisor_receipt",
            raw=_plain_json(raw),
            proposal=_plain_json(proposal),
            host_capabilities=list(host_capabilities) if host_capabilities is not None else None,
            valid_outcomes=[item.value for item in SupervisorReceiptOutcome],
            valid_rollback_modes=[item.value for item in SupervisorRollbackMode],
            executed_outcome=SupervisorReceiptOutcome.EXECUTED.value,
        )["result"]
    )


def build_supervisor_receipt_event(
    *,
    goal_id: str,
    proposal_event: Mapping[str, Any],
    receipt: Mapping[str, Any],
    host_capabilities: list[str] | tuple[str, ...] | None = None,
    recorded_at: str | None = None,
) -> dict[str, Any]:
    from ...history import validate_goal_id_path_segment

    safe_goal_id = validate_goal_id_path_segment(goal_id)
    proposal = proposal_event.get("payload")
    if not isinstance(proposal, Mapping):
        raise ValueError("proposal event is missing payload")
    normalized = normalize_supervisor_receipt(
        receipt,
        proposal=proposal,
        host_capabilities=host_capabilities,
    )
    return make_supervisor_event(
        event_id=f"supervisor-receipt-{normalized['receipt_id']}",
        goal_id=safe_goal_id,
        event_type=SUPERVISOR_RECEIPT_RECORDED,
        refs={
            "decision_id": normalized["decision_id"],
            "receipt_id": normalized["receipt_id"],
        },
        payload={"receipt": normalized},
        recorded_at=recorded_at,
    )


def record_supervisor_proposal(
    *,
    log_path: Path,
    goal_id: str,
    supervisor: Mapping[str, Any],
    decision: Mapping[str, Any],
    execute: bool,
) -> dict[str, Any]:
    from ...file_lock import exclusive_file_lock

    with exclusive_file_lock(log_path, operation="supervisor_event"):
        store = SupervisorEventStore(log_path)
        events = store.load()
        event = build_supervisor_proposal_event(
            goal_id=goal_id,
            supervisor=supervisor,
            decision=decision,
        )
        prior = next(
            (item for item in events if item.get("event_id") == event.get("event_id")),
            None,
        )
        appended, created = store.record_locked(event, execute=execute, events=events)
        projection_events = events if prior is not None else [*events, appended]
        return {
            "ok": True,
            "mode": "supervisor_proposal",
            "dry_run": not execute,
            "appended": created,
            "would_append": prior is None,
            "event": appended,
            "projection": build_supervisor_event_projection(projection_events, goal_id=goal_id),
        }


def record_supervisor_receipt(
    *,
    log_path: Path,
    goal_id: str,
    receipt: Mapping[str, Any],
    execute: bool,
    host_capabilities: list[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    from ...file_lock import exclusive_file_lock
    from ...history import validate_goal_id_path_segment

    with exclusive_file_lock(log_path, operation="supervisor_event"):
        store = SupervisorEventStore(log_path)
        events = store.load()
        safe_goal_id = validate_goal_id_path_segment(goal_id)
        precheck = _call_policy(
            "plan_receipt_record_precheck",
            events=events,
            receipt=_plain_json(receipt),
            host_capabilities=list(host_capabilities) if host_capabilities is not None else None,
            valid_outcomes=[item.value for item in SupervisorReceiptOutcome],
            valid_rollback_modes=[item.value for item in SupervisorRollbackMode],
            proposed_event_type=SUPERVISOR_PROPOSED,
            receipt_event_type=SUPERVISOR_RECEIPT_RECORDED,
            executed_outcome=SupervisorReceiptOutcome.EXECUTED.value,
        )["result"]
        normalized = dict(precheck["normalized_receipt"])
        event = make_supervisor_event(
            event_id=str(precheck["event_id"]),
            goal_id=safe_goal_id,
            event_type=SUPERVISOR_RECEIPT_RECORDED,
            refs={
                "decision_id": normalized["decision_id"],
                "receipt_id": normalized["receipt_id"],
            },
            payload={"receipt": normalized},
        )
        prior = next(
            (item for item in events if item.get("event_id") == event.get("event_id")),
            None,
        )
        appended, created = store.record_locked(event, execute=execute, events=events)
        projection_events = events if prior is not None else [*events, appended]
        return {
            "ok": True,
            "mode": "supervisor_receipt",
            "dry_run": not execute,
            "appended": created,
            "would_append": prior is None,
            "event": appended,
            "projection": build_supervisor_event_projection(projection_events, goal_id=goal_id),
        }


def build_supervisor_event_projection(
    events: list[dict[str, Any]],
    *,
    goal_id: str,
) -> dict[str, Any]:
    return dict(
        _call_policy(
            "build_supervisor_event_projection",
            events=events,
            goal_id=goal_id,
            proposed_event_type=SUPERVISOR_PROPOSED,
            receipt_event_type=SUPERVISOR_RECEIPT_RECORDED,
            ledger_privacy=LOCAL_PRIVATE_PRIVACY,
        )["result"]
    )


def load_supervisor_event_projection(log_path: Path, *, goal_id: str) -> dict[str, Any]:
    return build_supervisor_event_projection(
        SupervisorEventStore(log_path).load(),
        goal_id=goal_id,
    )


def render_supervisor_event_markdown(payload: dict[str, Any]) -> str:
    return str(
        _call_policy(
            "render_supervisor_event_markdown",
            payload=_plain_json(payload),
        )["result"]
    )
