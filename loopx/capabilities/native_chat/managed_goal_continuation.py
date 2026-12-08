"""Wake original opted-in conversations using the existing Core admission and worker."""
from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence
from typing import Any

from ...cli_commands.lark_inbox import build_lark_operator_inbox_urgency_projector
from .steward_commands import native_command, native_goal_source
from .steward_monitor_turns import resolve_advancement_turn_id


def _scoped_inbox_projector(
    controller: Any,
    goal_id: str,
    *,
    allowed_reply_routes: Sequence[str],
) -> Callable[..., dict[str, Any]]:
    runtime_root_arg: Any = None
    if getattr(controller, "registry_path", None) is not None:
        try:
            _, runtime_root_arg = native_goal_source(controller, goal_id)
        except (OSError, ValueError):
            runtime_root_arg = getattr(controller, "coordination_runtime_root", None)
    return build_lark_operator_inbox_urgency_projector(
        runtime_root_arg=runtime_root_arg,
        allowed_reply_routes=allowed_reply_routes,
        defer_material_review_preemption=True,
    )


_PRIORITY_ORDER = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}


def _should_run_guard(
    controller: Any,
    *,
    goal_id: str,
    agent_id: str,
    allowed_reply_routes: Sequence[str],
    todo_id: str | None = None,
) -> dict[str, Any]:
    argv = [
        "quota", "should-run", "--goal-id", goal_id, "--agent-id", agent_id,
        "--dry-run", "--context-delivery", "off",
    ]
    if todo_id:
        argv.extend(["--todo-id", todo_id])
    return native_command(
        controller,
        argv,
        operator_inbox_urgency_projector=_scoped_inbox_projector(
            controller,
            goal_id,
            allowed_reply_routes=allowed_reply_routes,
        ),
    )


def _is_runnable_advancement_row(row: dict[str, Any], *, agent: str) -> bool:
    todo_id = row.get("todo_id")
    return (
        isinstance(todo_id, str)
        and bool(todo_id)
        and row.get("status") == "open"
        and row.get("task_class") == "advancement_task"
        and row.get("claimed_by") == agent
        and row.get("resume_ready") is not False
        and row.get("action_kind") != "generate_periodic_report"
        and not str(row.get("target_key") or "").startswith("cadence_")
    )


def _admits_selected_todo(guard: dict[str, Any], *, agent: str, expected_todo_id: str) -> bool:
    if guard.get("should_run") is not True:
        return False
    cadence = guard.get("automation_cadence_readback") or {}
    if (cadence.get("eligibility") or {}).get("eligible_now") is False:
        return False
    if guard.get("effective_action") != "normal_run":
        return False
    selected = guard.get("selected_todo") or {}
    return (
        selected.get("todo_id") == expected_todo_id
        and selected.get("task_class") == "advancement_task"
        and selected.get("claimed_by") == agent
    )


def advance_idle_session(service: Any, monitor: Any, actor: dict[str, Any]) -> dict[str, Any] | None:
    from ...extensions.lark.conversation_interaction import (
        authorized_continuation_reply_routes,
    )

    agent = actor["agent_id"]
    session = actor["session_id"]
    row = service.store.load_session(session) or {}
    reply_routes = authorized_continuation_reply_routes(row if isinstance(row, dict) else None)
    guard = _should_run_guard(
        service.controller,
        goal_id=actor["goal_id"],
        agent_id=agent,
        allowed_reply_routes=reply_routes,
    )
    if guard.get("should_run") is not True:
        return None
    cadence = guard.get("automation_cadence_readback") or {}
    if (cadence.get("eligibility") or {}).get("eligible_now") is False:
        return None
    action = guard.get("effective_action")
    if action == "lark_inbox_reply_due":
        if reply_routes:
            from ...extensions.lark.managed_inbox_steering import deliver_idle_mention

            for reply_route in reply_routes:
                delivered = deliver_idle_mention(service, actor, reply_route)
                if delivered is not None:
                    return delivered
        # All pending enrolled-route mentions were already delivered once (via live
        # steering or idle enqueue). Re-evaluate without reply preemption so Goal
        # advancement is never deadlocked while the native Turn inbox hook still
        # surfaces any remaining unacknowledged inbox items.
        guard = _should_run_guard(
            service.controller,
            goal_id=actor["goal_id"],
            agent_id=agent,
            allowed_reply_routes=(),
        )
        if guard.get("should_run") is not True:
            return None
        cadence = guard.get("automation_cadence_readback") or {}
        if (cadence.get("eligibility") or {}).get("eligible_now") is False:
            return None
        action = guard.get("effective_action")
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
    selected_todo_id = selected.get("todo_id")
    if (
        not isinstance(selected_todo_id, str)
        or not selected_todo_id
        or selected.get("task_class") != "advancement_task"
        or selected.get("claimed_by") != agent
    ):
        return None
    # Prefer the authoritative default selected_todo from quota admission. If it
    # already has a retained attempt at its current revision/state, check
    # remaining independent runnable agent Todos through explicit quota
    # admission (`--todo-id`) so independent admissible work is not starved
    # while never re-submitting an already-attempted revision.
    runnable_rows = [
        row for row in monitor.todos(actor) if _is_runnable_advancement_row(row, agent=agent)
    ]
    selected_row = next(
        (row for row in runnable_rows if row.get("todo_id") == selected_todo_id),
        None,
    )
    if selected_row is not None:
        operation = resolve_advancement_turn_id(service.store, actor, selected_row)
        if operation is not None:
            accepted, created = service.submit(
                session,
                agent_id=agent,
                operation_id=operation,
                todo_id=selected_row["todo_id"],
                _automatic=True,
            )
            return accepted if created else None

    fallback_rows = sorted(
        (row for row in runnable_rows if row.get("todo_id") != selected_todo_id),
        key=lambda row: (
            _PRIORITY_ORDER.get(str(row.get("priority") or ""), 99),
            str(row.get("created_at") or ""),
            str(row.get("todo_id") or ""),
        ),
    )
    for candidate in fallback_rows:
        candidate_id = str(candidate["todo_id"])
        candidate_op = resolve_advancement_turn_id(service.store, actor, candidate)
        if candidate_op is None:
            continue
        candidate_guard = _should_run_guard(
            service.controller,
            goal_id=actor["goal_id"],
            agent_id=agent,
            allowed_reply_routes=(),
            todo_id=candidate_id,
        )
        if not _admits_selected_todo(candidate_guard, agent=agent, expected_todo_id=candidate_id):
            continue
        accepted, created = service.submit(
            session,
            agent_id=agent,
            operation_id=candidate_op,
            todo_id=candidate_id,
            _automatic=True,
        )
        return accepted if created else None
    return None
