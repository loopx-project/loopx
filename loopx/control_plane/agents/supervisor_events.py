from __future__ import annotations

from collections.abc import Mapping
from enum import Enum
from pathlib import Path
from typing import Any

from ...paths import validate_goal_id_path_segment
from ..effect_runtime import EffectRuntimeRejected, effect_runtime_projection_result
from ..runtime.time import now_utc_iso
from .supervisor_event_log import EVENT_CONTRACT, SupervisorEventConflictError, SupervisorEventStore

SUPERVISOR_EVENT_LOG_NAME = "supervisor-events.jsonl"


class SupervisorReceiptOutcome(str, Enum):
    EXECUTED = EVENT_CONTRACT["outcomes"]["executed"]
    REJECTED = EVENT_CONTRACT["outcomes"]["rejected"]
    FAILED = EVENT_CONTRACT["outcomes"]["failed"]


class SupervisorRollbackMode(str, Enum):
    COMPENSATING_ACTION = EVENT_CONTRACT["rollback"]["compensating"]
    NOT_REVERSIBLE = EVENT_CONTRACT["rollback"]["irreversible"]


def supervisor_event_log_path(runtime_root: Path, goal_id: str) -> Path:
    # Supervisor events share the same goal-scoped storage boundary as rollout
    # events; validate before constructing a path so CLI reads and writes cannot
    # escape the runtime goals directory.
    safe_goal_id = validate_goal_id_path_segment(goal_id)
    return runtime_root.expanduser() / "goals" / safe_goal_id / SUPERVISOR_EVENT_LOG_NAME


def _plan(goal_id: str, events: list[dict[str, Any]], action: str, **inputs: Any) -> dict[str, Any]:
    try:
        plan = effect_runtime_projection_result("agent.supervisor.policy", {
            "operation": "event_log", "action": action, "goal_id": goal_id,
            "events": events, **inputs,
        })
    except EffectRuntimeRejected as error:
        raise ValueError(str(error)) from None
    if not isinstance(plan, dict):
        raise RuntimeError("Invalid supervisor log response")
    if plan.get("status") == EVENT_CONTRACT["outcomes"]["rejected"]:
        raise SupervisorEventConflictError(str(plan["reason_code"]))
    if not isinstance(plan.get("projection"), dict) or plan["projection"].get("goal_id") != goal_id:
        raise RuntimeError("Invalid supervisor log projection")
    return plan


def _record(log_path: Path, goal_id: str, action: str, execute: bool, **inputs: Any) -> dict[str, Any]:
    from ...file_lock import exclusive_file_lock

    goal_id = validate_goal_id_path_segment(goal_id)
    with exclusive_file_lock(log_path, operation="supervisor_event"):
        store = SupervisorEventStore(log_path)
        events = store.load()
        if events and events[0]["goal_id"] != goal_id:
            raise SupervisorEventConflictError("supervisor log belongs to another Goal")
        plan = _plan(goal_id, events, action, recorded_at=now_utc_iso(), **inputs)
        event = plan.get("event")
        if (plan.get("status") != "planned" or plan.get("kind") not in ("append", "replay")
                or not isinstance(event, dict) or event.get("goal_id") != goal_id):
            raise RuntimeError("Invalid supervisor log plan")
        replay = plan["kind"] == "replay"
        if execute:
            store.publish_locked(event, replay=replay, events=events)
        return {
            "ok": True,
            "mode": "supervisor_proposal" if action == "propose" else "supervisor_receipt",
            "dry_run": not execute,
            "appended": execute and not replay,
            "would_append": not replay,
            "event": event,
            "projection": plan["projection"],
        }


def record_supervisor_proposal(
    *, log_path: Path, goal_id: str, supervisor: Mapping[str, Any],
    decision: Mapping[str, Any], execute: bool,
) -> dict[str, Any]:
    return _record(log_path, goal_id, "propose", execute, supervisor=dict(supervisor),
                   decision=dict(decision) if isinstance(decision, Mapping) else decision)


def record_supervisor_receipt(
    *, log_path: Path, goal_id: str, receipt: Mapping[str, Any], execute: bool,
    host_capabilities: list[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    return _record(log_path, goal_id, "receipt", execute,
                   receipt=dict(receipt) if isinstance(receipt, Mapping) else receipt,
                   host_capabilities=list(host_capabilities or []))


def load_supervisor_event_projection(log_path: Path, *, goal_id: str) -> dict[str, Any]:
    goal_id = validate_goal_id_path_segment(goal_id)
    return _plan(goal_id, SupervisorEventStore(log_path).load(), "list")["projection"]


def render_supervisor_event_markdown(payload: dict[str, Any]) -> str:
    if not payload.get("ok"):
        return "\n".join(
            [
                "# LoopX Supervisor Event",
                "",
                "- ok: `False`",
                f"- error: {payload.get('error') or 'unknown error'}",
            ]
        )
    projection = payload.get("projection") or payload
    lines = [
        "# LoopX Supervisor Events",
        "",
        f"- goal_id: `{projection.get('goal_id')}`",
        f"- proposals: `{projection.get('proposal_count') or 0}`",
        f"- receipts: `{projection.get('receipt_count') or 0}`",
        "",
    ]
    for item in projection.get("items") or []:
        lines.append(
            f"- `{item.get('decision_id')}` kind=`{item.get('kind')}` "
            f"status=`{item.get('execution_status')}`"
        )
    return "\n".join(lines)
