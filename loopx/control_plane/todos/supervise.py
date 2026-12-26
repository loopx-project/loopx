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


def _non_negative_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _extract_supervise_source_meta(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Derive true user-todo total/open/truncated metadata from a paged list snapshot."""
    user_summary = snapshot.get("user_todos")
    if not isinstance(user_summary, dict):
        return {}
    raw_items = user_summary.get("items")
    shown = len(raw_items) if isinstance(raw_items, list) else 0
    compaction = user_summary.get("payload_compaction")
    compacted_lanes = compaction.get("compacted_lanes") if isinstance(compaction, dict) else None
    compacted_items = compacted_lanes.get("items") if isinstance(compacted_lanes, dict) else None
    compacted_total = _non_negative_int(compacted_items.get("total")) if isinstance(compacted_items, dict) else None
    total_count = compacted_total if compacted_total is not None else _non_negative_int(user_summary.get("total_count"))
    source_total = total_count if total_count is not None else shown
    if source_total <= shown:
        return {}
    open_val = _non_negative_int(user_summary.get("open_count"))
    deferred_val = _non_negative_int(user_summary.get("deferred_count")) or 0
    if open_val is not None:
        source_open = open_val + deferred_val
    else:
        done_val = _non_negative_int(user_summary.get("done_count")) or 0
        source_open = max(0, source_total - done_val)
    return {
        "source_open_count": source_open,
        "source_total_count": source_total,
        "source_truncated": True,
    }


def _load_supervise_context(
    *,
    registry_path: Path,
    goal_id: str,
    runtime_root_arg: str | None = None,
    project: Path | None = None,
    state_file: Path | None = None,
) -> tuple[list[dict[str, Any]], list[str], dict[str, Any]]:
    goal, _project, _state_file, runtime_root, _source_registry = resolve_todo_read_source(
        registry_path=registry_path,
        goal_id=goal_id,
        runtime_root_arg=runtime_root_arg,
        project=project,
        state_file=state_file,
    )
    raw_agents = goal.get("agents")
    registered_agents = [str(a).strip() for a in raw_agents if isinstance(a, str) and str(a).strip()] if isinstance(raw_agents, list) else []
    canonical = read_canonical_todos_if_promoted(runtime_root=runtime_root, goal_id=goal_id)
    if isinstance(canonical, dict) and isinstance(canonical.get("todos"), list):
        todos = [dict(item) for item in canonical["todos"] if isinstance(item, dict)]
        source_meta: dict[str, Any] = {}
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
        source_meta = _extract_supervise_source_meta(snapshot)
    return todos, registered_agents, source_meta


def plan_goal_todo_supervise(
    *,
    registry_path: Path,
    goal_id: str,
    runtime_root_arg: str | None = None,
    project: Path | None = None,
    state_file: Path | None = None,
) -> dict[str, Any]:
    """Read active todos and delegate planning strictly to Core TS ``todo.supervise.plan``."""
    todos, _agents, source_meta = _load_supervise_context(
        registry_path=registry_path,
        goal_id=goal_id,
        runtime_root_arg=runtime_root_arg,
        project=project,
        state_file=state_file,
    )
    plan = effect_runtime_result(
        "todo.supervise.plan",
        {"goal_id": goal_id, "todos": todos, **source_meta},
    )
    return {
        "ok": True,
        "goal_id": goal_id,
        "executed": False,
        "plan": plan,
    }


def _compute_unblocked_ids(
    before_todos: list[dict[str, Any]],
    after_todos: list[dict[str, Any]],
    completed_ids: list[str],
    receipt_ids: list[str],
) -> list[str]:
    completed_set = set(completed_ids)
    completed_unblocks = {
        str(todo.get("unblocks_todo_id") or "").strip()
        for todo in before_todos
        if str(todo.get("todo_id") or "") in completed_set and str(todo.get("unblocks_todo_id") or "").strip()
    }
    before_status = {
        str(todo.get("todo_id")): str(todo.get("status") or "").strip().lower()
        for todo in before_todos
        if todo.get("todo_id")
    }
    resume_tokens = {f"todo_done:{cid}" for cid in completed_ids}
    out: list[str] = []

    def _add(todo_id: str) -> None:
        if todo_id and todo_id not in out:
            out.append(todo_id)

    for todo in after_todos:
        if str(todo.get("role") or "").strip().lower() != "agent":
            continue
        tid = str(todo.get("todo_id") or "").strip()
        if not tid:
            continue
        prev = before_status.get(tid)
        curr = str(todo.get("status") or "").strip().lower()
        if prev in {"blocked", "deferred"} and curr == "open":
            _add(tid)
            continue
        if prev in {"blocked", "deferred"} and curr in {"blocked", "deferred"}:
            resume_when = str(todo.get("resume_when") or "").strip()
            if resume_when in resume_tokens or tid in completed_unblocks:
                _add(tid)
    for tid in receipt_ids:
        _add(tid)
    return out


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
    before_todos, registered_agents, before_meta = _load_supervise_context(
        registry_path=registry_path,
        goal_id=goal_id,
        runtime_root_arg=runtime_root_arg,
        project=project,
        state_file=state_file,
    )
    raw_by_id = {str(todo["todo_id"]): todo for todo in before_todos if todo.get("todo_id")}
    plan = effect_runtime_result(
        "todo.supervise.plan",
        {"goal_id": goal_id, "todos": before_todos, **before_meta},
    )
    items_by_id = {
        str(item["todo_id"]): item
        for item in plan.get("items", [])
        if isinstance(item, dict) and item.get("todo_id")
    }
    direct_ids: list[str] = [str(todo_id) for todo_id in plan.get("direct_resolve_ids", [])]
    completed_ids: list[str] = []
    receipt_ids: list[str] = []
    failed_todos: list[dict[str, str]] = []

    for todo_id in direct_ids:
        raw_todo = raw_by_id.get(todo_id, {})
        item = items_by_id.get(todo_id, {})
        rec = item.get("supervise_recommendation") if isinstance(item.get("supervise_recommendation"), dict) else {}
        note = str(rec.get("note") or rec.get("summary") or "Completed via todo supervise").strip()
        resolved_actor = (
            actor_agent_id
            or str(raw_todo.get("bound_agent") or "").strip()
            or str(raw_todo.get("blocks_agent") or "").strip()
            or (registered_agents[0] if registered_agents else None)
            or None
        )
        try:
            result = complete_goal_todo(
                registry_path=registry_path,
                goal_id=goal_id,
                runtime_root_arg=runtime_root_arg,
                todo_id=todo_id,
                role="user",
                note=note,
                agent_id=resolved_actor,
                project=project,
                state_file=state_file,
            )
            if result.get("ok") is False:
                failed_todos.append({"todo_id": todo_id, "error": str(result.get("error") or "complete_failed")})
                continue
            completed_ids.append(todo_id)
            for key in ("generated_successor_todo_ids",):
                raw_ids = result.get(key)
                if isinstance(raw_ids, list):
                    receipt_ids.extend(str(x) for x in raw_ids if x)
            next_todos = result.get("next_todos")
            if isinstance(next_todos, list):
                for entry in next_todos:
                    if isinstance(entry, dict) and entry.get("todo_id"):
                        receipt_ids.append(str(entry["todo_id"]))
        except Exception as exc:  # noqa: BLE001 - report exact per-item failure without hiding partial progress
            failed_todos.append({"todo_id": todo_id, "error": str(exc)})

    if completed_ids:
        after_todos, _, after_meta = _load_supervise_context(
            registry_path=registry_path,
            goal_id=goal_id,
            runtime_root_arg=runtime_root_arg,
            project=project,
            state_file=state_file,
        )
        refreshed_plan = effect_runtime_result(
            "todo.supervise.plan",
            {"goal_id": goal_id, "todos": after_todos, **after_meta},
        )
        unblocked_ids = _compute_unblocked_ids(before_todos, after_todos, completed_ids, receipt_ids)
    else:
        refreshed_plan = plan
        unblocked_ids = []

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
