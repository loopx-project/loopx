"""Thin transport glue for Core-owned Goal User Todo supervision.

All lane classification, fail-closed safety checks, blocking analysis, and
ordering live in ``loopx/control_plane/todos/supervise_plan.ts`` via the
``todo.supervise.plan`` effect runtime handler.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..coordination.local_authority import read_canonical_todos_if_promoted
from ..effect_runtime import effect_runtime_result
from .list_readback import list_goal_todos, resolve_todo_read_source
from .mutation_api import complete_goal_todo


def _extract_todos(payload: dict[str, Any]) -> list[dict[str, Any]]:
    rows = payload.get("todos")
    if isinstance(rows, list):
        return [dict(item) for item in rows if isinstance(item, dict)]
    collected: list[dict[str, Any]] = []
    for key in ("user_todos", "agent_todos"):
        group = payload.get(key)
        if isinstance(group, dict) and isinstance(group.get("items"), list):
            collected.extend(dict(item) for item in group["items"] if isinstance(item, dict))
    return collected


def plan_goal_todo_supervise(
    *,
    registry_path: Path,
    goal_id: str,
    runtime_root_arg: str | None = None,
    project: Path | None = None,
    state_file: Path | None = None,
) -> dict[str, Any]:
    """Read active todos and delegate planning strictly to Core TS ``todo.supervise.plan``."""
    _goal, _project, _state_file, runtime_root, _source_registry = resolve_todo_read_source(
        registry_path=registry_path,
        goal_id=goal_id,
        runtime_root_arg=runtime_root_arg,
        project=project,
        state_file=state_file,
    )
    canonical = read_canonical_todos_if_promoted(runtime_root=runtime_root, goal_id=goal_id)
    if isinstance(canonical, dict) and isinstance(canonical.get("todos"), list):
        todos = [dict(item) for item in canonical["todos"] if isinstance(item, dict)]
    else:
        snapshot = list_goal_todos(
            registry_path=registry_path,
            goal_id=goal_id,
            limit=500,
            full_text=True,
            include_archived=False,
            include_acceptance=False,
            include_rollout_events=False,
            project=project,
            state_file=state_file,
            runtime_root_arg=runtime_root_arg,
        )
        todos = _extract_todos(snapshot)
    plan = effect_runtime_result(
        "todo.supervise.plan",
        {"goal_id": goal_id, "todos": todos},
    )
    return {
        "ok": True,
        "goal_id": goal_id,
        "executed": False,
        "plan": plan,
    }


def _extract_unblocked_ids(receipt: dict[str, Any]) -> list[str]:
    found: list[str] = []
    for key in ("unblocked_todo_ids", "resumed_todo_ids"):
        raw = receipt.get(key)
        if isinstance(raw, list):
            found.extend(str(item) for item in raw if item)
    for key in ("resumed_todos", "unblocked_todos"):
        raw = receipt.get(key)
        if isinstance(raw, list):
            for entry in raw:
                if isinstance(entry, dict) and entry.get("todo_id"):
                    found.append(str(entry["todo_id"]))
                elif isinstance(entry, str) and entry:
                    found.append(entry)
    return found


def execute_goal_todo_supervise(
    *,
    registry_path: Path,
    goal_id: str,
    runtime_root_arg: str | None = None,
    project: Path | None = None,
    state_file: Path | None = None,
    actor_agent_id: str | None = None,
) -> dict[str, Any]:
    """Execute ONLY Core-approved ``direct_resolve_ids`` via canonical ``complete_goal_todo``."""
    preview = plan_goal_todo_supervise(
        registry_path=registry_path,
        goal_id=goal_id,
        runtime_root_arg=runtime_root_arg,
        project=project,
        state_file=state_file,
    )
    plan = preview["plan"]
    items_by_id = {
        str(item["todo_id"]): item
        for item in plan.get("items", [])
        if isinstance(item, dict) and item.get("todo_id")
    }
    direct_ids: list[str] = [str(todo_id) for todo_id in plan.get("direct_resolve_ids", [])]
    completed_ids: list[str] = []
    unblocked_ids: list[str] = []
    failed_todos: list[dict[str, str]] = []

    for todo_id in direct_ids:
        item = items_by_id.get(todo_id, {})
        rec = item.get("supervise_recommendation") if isinstance(item.get("supervise_recommendation"), dict) else {}
        note = str(rec.get("note") or rec.get("summary") or "Completed via todo supervise").strip()
        try:
            result = complete_goal_todo(
                registry_path=registry_path,
                goal_id=goal_id,
                runtime_root_arg=runtime_root_arg,
                todo_id=todo_id,
                role="user",
                note=note,
                agent_id=actor_agent_id,
                project=project,
                state_file=state_file,
            )
            if result.get("ok") is False:
                failed_todos.append({"todo_id": todo_id, "error": str(result.get("error") or "complete_failed")})
                continue
            completed_ids.append(todo_id)
            for uid in _extract_unblocked_ids(result):
                if uid not in unblocked_ids:
                    unblocked_ids.append(uid)
        except Exception as exc:  # noqa: BLE001 - report exact per-item failure without hiding partial progress
            failed_todos.append({"todo_id": todo_id, "error": str(exc)})

    refreshed_plan = (
        plan_goal_todo_supervise(
            registry_path=registry_path,
            goal_id=goal_id,
            runtime_root_arg=runtime_root_arg,
            project=project,
            state_file=state_file,
        )["plan"]
        if completed_ids
        else plan
    )
    return {
        "ok": len(failed_todos) == 0,
        "goal_id": goal_id,
        "executed": True,
        "completed_todo_ids": completed_ids,
        "unblocked_todo_ids": unblocked_ids,
        "failed_todos": failed_todos,
        "agent_supervise_ids": list(refreshed_plan.get("agent_supervise_ids", [])),
        "hard_gate_hold_ids": list(refreshed_plan.get("hard_gate_hold_ids", [])),
        "deferred_or_blocked_ids": list(refreshed_plan.get("deferred_or_blocked_ids", [])),
        "plan": refreshed_plan,
    }


def render_todo_supervise_markdown(payload: dict[str, Any]) -> str:
    plan = payload.get("plan") if isinstance(payload.get("plan"), dict) else {}
    lines = [
        f"# Todo Supervise Plan (`{payload.get('goal_id')}`)",
        "",
        f"- executed: `{bool(payload.get('executed'))}`",
        f"- open_count: `{plan.get('open_count', 0)}`",
        f"- blocking_count: `{plan.get('blocking_count', 0)}`",
        f"- direct_resolve_ids: `{plan.get('direct_resolve_ids', [])}`",
        f"- agent_supervise_ids: `{plan.get('agent_supervise_ids', [])}`",
        f"- hard_gate_hold_ids: `{plan.get('hard_gate_hold_ids', [])}`",
        f"- deferred_or_blocked_ids: `{plan.get('deferred_or_blocked_ids', [])}`",
    ]
    if payload.get("executed"):
        lines.append(f"- completed_todo_ids: `{payload.get('completed_todo_ids', [])}`")
        lines.append(f"- unblocked_todo_ids: `{payload.get('unblocked_todo_ids', [])}`")
        if payload.get("failed_todos"):
            lines.append(f"- failed_todos: `{payload.get('failed_todos')}`")
    return "\n".join(lines)
