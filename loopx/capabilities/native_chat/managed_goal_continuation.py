"""Wake original opted-in conversations using the existing Core admission and worker."""
from __future__ import annotations

import hashlib
from typing import Any

from .steward_commands import native_command
from .steward_monitor_turns import resolve_advancement_turn_id


def advance_idle_session(service: Any, monitor: Any, actor: dict[str, Any]) -> dict[str, Any] | None:
    agent = actor["agent_id"]
    session = actor["session_id"]
    guard = native_command(service.controller, [
        "quota", "should-run", "--goal-id", actor["goal_id"], "--agent-id", agent,
        "--dry-run", "--context-delivery", "off",
    ])
    if guard.get("should_run") is not True:
        return None
    cadence = guard.get("automation_cadence_readback") or {}
    if (cadence.get("eligibility") or {}).get("eligible_now") is False:
        return None
    action = guard.get("effective_action")
    if action in {"lark_inbox_reply_due", "operator_inbox_material_review_due"}:
        from ...extensions.lark.managed_session_inbox import handle_managed_inbox

        return handle_managed_inbox(service, actor, guard)
    if action == "autonomous_replan_required":
        obligation = (guard.get("replan_action_packet") or {}).get("obligation_id")
        if not isinstance(obligation, str) or not obligation:
            return None
        operation = "replan." + hashlib.sha256(obligation.encode()).hexdigest()[:40]
        if service.store.turn_for_client(session, "managed." + operation) is not None:
            return None
        turn, created = service.submit(session, agent_id=agent, operation_id=operation, _automatic=True)
        return turn if created else None
    if action != "normal_run":
        return None
    selected = guard.get("selected_todo") or {}
    if selected.get("task_class") != "advancement_task" or selected.get("claimed_by") != agent:
        return None
    # Try the selected task first. A retained attempt (including a blocker)
    # must not pin the employee to an unchanged revision. Explicit submission
    # checks eligibility again with the quota owner before any model runs.
    rows = [row for row in monitor.todos(actor)
            if row.get("status") == "open" and row.get("task_class") == "advancement_task"
            and row.get("claimed_by") == agent and row.get("resume_ready") is not False
            and row.get("action_kind") != "generate_periodic_report"
            and not str(row.get("target_key") or "").startswith("cadence_")]
    rows.sort(key=lambda row: (row["todo_id"] != selected["todo_id"], str(row.get("priority") or "P1"),
                               str(row.get("created_at") or ""), row["todo_id"]))
    for todo in rows:
        operation = resolve_advancement_turn_id(service.store, actor, todo)
        if operation is None:
            continue
        accepted, created = service.submit(session, agent_id=agent, operation_id=operation,
                                           todo_id=todo["todo_id"], _automatic=True)
        if created:
            return accepted
    return None
