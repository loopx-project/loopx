"""Wake original opted-in conversations using the existing Core admission and worker."""
from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from ...cli_commands.lark_inbox import build_lark_operator_inbox_urgency_projector
from .steward_commands import native_command, native_goal_source
from .steward_monitor_turns import (
    ADVANCEMENT_ADMISSION_RETRY_SUFFIX,
    ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX,
    advancement_turn_id,
    resolve_advancement_turn_id,
)
from .steward_turn_common import native_steward_client_id

MAX_MANAGED_PROGRESS_CONTINUATIONS = 8
ADVANCEMENT_PROGRESS_STEP_PREFIX = ".progress."
_INITIAL_ADVANCEMENT_SUFFIXES = (
    "",
    ADVANCEMENT_ADMISSION_RETRY_SUFFIX,
    ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX,
    ADVANCEMENT_ADMISSION_RETRY_SUFFIX + ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX,
    ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX + ADVANCEMENT_ADMISSION_RETRY_SUFFIX,
)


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
_NON_EXECUTABLE_SUMMARY_LANES = (
    "resume_blocked_items",
    "deferred_resume_candidates",
    "executor_excluded_self_deferred_resume_candidates",
    "current_agent_blocker_items",
    "blocker_items",
)


def _should_run_guard(
    controller: Any,
    *,
    goal_id: str,
    agent_id: str,
    allowed_reply_routes: Sequence[str],
) -> dict[str, Any]:
    return native_command(
        controller,
        [
            "quota", "should-run", "--goal-id", goal_id, "--agent-id", agent_id,
            "--dry-run", "--context-delivery", "off",
        ],
        operator_inbox_urgency_projector=_scoped_inbox_projector(
            controller,
            goal_id,
            allowed_reply_routes=allowed_reply_routes,
        ),
    )


def _excluded_summary_todo_ids(guard: dict[str, Any]) -> set[str]:
    summary = guard.get("agent_todo_summary")
    if not isinstance(summary, dict):
        return set()
    excluded: set[str] = set()
    for lane in _NON_EXECUTABLE_SUMMARY_LANES:
        items = summary.get(lane)
        if not isinstance(items, list):
            continue
        for item in items:
            if isinstance(item, dict):
                tid = item.get("todo_id")
                if isinstance(tid, str) and tid:
                    excluded.add(tid)
    return excluded


def _has_unsatisfied_dependency(row: dict[str, Any], todos_by_id: dict[str, dict[str, Any]]) -> bool:
    deps = row.get("depends_on")
    if not isinstance(deps, list) or not deps:
        return False
    for dep in deps:
        dep_id = dep if isinstance(dep, str) else (dep.get("todo_id") if isinstance(dep, dict) else None)
        if not isinstance(dep_id, str) or not dep_id:
            continue
        dep_row = todos_by_id.get(dep_id)
        if dep_row is not None and dep_row.get("status") != "done":
            return True
    return False


def _is_runnable_advancement_row(
    row: dict[str, Any],
    *,
    agent: str,
    excluded_ids: set[str],
    todos_by_id: dict[str, dict[str, Any]],
) -> bool:
    todo_id = row.get("todo_id")
    return (
        isinstance(todo_id, str)
        and bool(todo_id)
        and todo_id not in excluded_ids
        and row.get("status") == "open"
        and row.get("task_class") == "advancement_task"
        and row.get("claimed_by") == agent
        and row.get("resume_ready") is not False
        and row.get("action_kind") != "generate_periodic_report"
        and not str(row.get("target_key") or "").startswith("cadence_")
        and not _has_unsatisfied_dependency(row, todos_by_id)
    )


def _receipt_matches_todo_lineage(
    native: Mapping[str, Any],
    *,
    actor: Mapping[str, Any] | None,
    todo: Mapping[str, Any] | None,
) -> bool:
    receipt = native.get("receipt")
    if not isinstance(receipt, Mapping):
        return True
    if receipt.get("status") not in (None, "committed"):
        return False
    lineage = receipt.get("lineage")
    if not isinstance(lineage, Mapping):
        return True
    if actor is not None:
        if lineage.get("goal_id") and lineage.get("goal_id") != actor.get("goal_id"):
            return False
        if lineage.get("agent_id") and lineage.get("agent_id") != actor.get("agent_id"):
            return False
    if todo is not None and lineage.get("todo_id") and lineage.get("todo_id") != todo.get("todo_id"):
        return False
    return True


def _has_durable_progress_settlement(native: Mapping[str, Any]) -> bool:
    """Check either direct settlement or native replay of an already-settled progress Turn."""
    effects = native.get("effects")
    if not isinstance(effects, Mapping):
        return False
    if effects.get("state_written") is True and effects.get("quota_spent") is True:
        return True
    if native.get("replayed") is not True or native.get("dry_run") is True:
        return False
    if not (
        effects.get("host_invoked") is False
        and effects.get("state_written") is False
        and effects.get("quota_spent") is False
    ):
        return False
    journal_obs = native.get("journal_observation")
    if isinstance(journal_obs, Mapping):
        recorded = journal_obs.get("recorded_effects")
        if isinstance(recorded, Mapping):
            return recorded.get("state_written") is True and recorded.get("quota_spent") is True
    spend_count = native.get("quota_slot_spend_count")
    return bool(spend_count is True or (isinstance(spend_count, int) and spend_count >= 1))


def _is_committed_validated_progress(
    turn: Any,
    *,
    actor: Mapping[str, Any] | None = None,
    todo: Mapping[str, Any] | None = None,
) -> bool:
    """True only when a finished Turn committed quota-charged validated_progress (direct or replayed)."""
    if not isinstance(turn, dict) or turn.get("status") != "completed":
        return False
    response = turn.get("response")
    if not isinstance(response, dict):
        return False
    native = response.get("native_loopx")
    if not isinstance(native, dict):
        return False
    if native.get("status") != "committed" or native.get("result_kind") != "validated_progress":
        return False
    if not _receipt_matches_todo_lineage(native, actor=actor, todo=todo):
        return False
    return _has_durable_progress_settlement(native)


def _resolve_managed_advancement_operation_id(
    store: Any,
    actor: dict[str, Any],
    todo: dict[str, Any],
) -> str | None:
    """Resolve initial/retry advancement token or next bounded validated_progress step."""
    initial = resolve_advancement_turn_id(store, actor, todo)
    if initial is not None:
        return initial
    session_id = str(actor["session_id"])
    base = advancement_turn_id(todo)
    latest_initial: Any = None
    for suffix in _INITIAL_ADVANCEMENT_SUFFIXES:
        found = store.turn_for_client(session_id, native_steward_client_id(actor, base + suffix))
        if found is not None:
            latest_initial = found
    if not _is_committed_validated_progress(latest_initial, actor=actor, todo=todo):
        return None
    for step in range(1, MAX_MANAGED_PROGRESS_CONTINUATIONS + 1):
        candidate = f"{base}{ADVANCEMENT_PROGRESS_STEP_PREFIX}{step}"
        existing = store.turn_for_client(session_id, native_steward_client_id(actor, candidate))
        if existing is None:
            return candidate
        if not _is_committed_validated_progress(existing, actor=actor, todo=todo):
            return None
    return None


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
    # Try the quota-selected task first. A retained attempt on an unchanged
    # revision must not pin the employee or block independent runnable Todos.
    # Filter out non-executable/blocked rows surfaced by quota's summary or
    # unsatisfied dependencies; explicit submission then verifies full quota
    # admission with turn identity before any model runs.
    all_todos = list(monitor.todos(actor))
    todos_by_id = {
        str(row["todo_id"]): row
        for row in all_todos
        if isinstance(row, dict) and isinstance(row.get("todo_id"), str) and row.get("todo_id")
    }
    excluded_ids = _excluded_summary_todo_ids(guard)
    rows = [
        row
        for row in all_todos
        if _is_runnable_advancement_row(
            row,
            agent=agent,
            excluded_ids=excluded_ids,
            todos_by_id=todos_by_id,
        )
    ]
    rows.sort(
        key=lambda row: (
            row["todo_id"] != selected_todo_id,
            _PRIORITY_ORDER.get(str(row.get("priority") or ""), 99),
            str(row.get("created_at") or ""),
            str(row["todo_id"]),
        )
    )
    for todo in rows:
        operation = _resolve_managed_advancement_operation_id(service.store, actor, todo)
        if operation is None:
            continue
        accepted, created = service.submit(
            session,
            agent_id=agent,
            operation_id=operation,
            todo_id=todo["todo_id"],
            _automatic=True,
        )
        if created:
            return accepted
    return None
