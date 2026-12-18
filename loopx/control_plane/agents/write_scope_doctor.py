"""Read-only doctor check flagging Goals whose empty write_scope downgrades autonomous implement Todos."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
import shlex

from ..coordination.local_authority import read_canonical_todos_if_promoted
from ..goals.activation import GoalActivationState, goal_activation_state
from ..projects.registry_codec import load_registry

WRITE_ACTION_KINDS: frozenset[str] = frozenset({"implement", "fix", "edit", "refactor"})
_MAX_REPORTED_GOALS = 6


def _goal_has_explicit_empty_write_scope(goal: Mapping[str, object]) -> bool:
    coordination = goal.get("coordination")
    if not isinstance(coordination, Mapping):
        return False
    write_scope = coordination.get("write_scope")
    return isinstance(write_scope, list) and len(write_scope) == 0


def _format_remediation_preview_command(
    *,
    registry_path: Path,
    runtime_root: Path,
    goal_id: str,
) -> str:
    return " ".join(
        [
            "loopx",
            "--registry",
            shlex.quote(str(registry_path.resolve())),
            "--runtime-root",
            shlex.quote(str(runtime_root.resolve())),
            "configure-goal",
            "--goal-id",
            shlex.quote(goal_id),
            "--write-scope",
            shlex.quote("<allowed-write-scope>"),
        ]
    )


def _inspect_open_implement_todos(runtime_root: Path, goal_id: str) -> tuple[int, bool]:
    try:
        snapshot = read_canonical_todos_if_promoted(
            runtime_root=runtime_root,
            goal_id=goal_id,
        )
    except Exception:
        return 0, False
    todos = snapshot.get("todos")
    if not isinstance(todos, list):
        return 0, False
    count = 0
    for row in todos:
        if not isinstance(row, Mapping):
            continue
        if str(row.get("role") or "").strip().lower() != "agent":
            continue
        if str(row.get("status") or "").strip().lower() != "open":
            continue
        if str(row.get("task_class") or "").strip().lower() != "advancement_task":
            continue
        if str(row.get("action_kind") or "").strip().lower() in WRITE_ACTION_KINDS:
            count += 1
    return count, True


def build_autonomous_write_scope_doctor_check(
    *,
    registry_path: Path | None,
    runtime_root: Path,
) -> dict[str, object] | None:
    """Detect active Goals where ``coordination.write_scope=[]`` silently downgrades autonomous implement Turns."""
    if registry_path is None:
        return None
    try:
        if not registry_path.is_file():
            return None
        registry = load_registry(registry_path)
    except Exception:
        return None
    goals = registry.get("goals") if isinstance(registry, Mapping) else None
    if not isinstance(goals, list) or not goals:
        return None
    downgraded: list[dict[str, object]] = []
    unreadable_goal_ids: list[str] = []
    for goal in goals:
        if not isinstance(goal, Mapping):
            continue
        goal_id = str(goal.get("id") or "").strip()
        if not goal_id:
            continue
        try:
            if goal_activation_state(goal) is not GoalActivationState.ACTIVE:
                continue
        except ValueError:
            unreadable_goal_ids.append(goal_id)
            continue
        status = str(goal.get("status") or "active").strip().lower()
        if status in {"completed", "archived", "retired", "closed"}:
            continue
        if not _goal_has_explicit_empty_write_scope(goal):
            continue
        implement_count, readable = _inspect_open_implement_todos(runtime_root, goal_id)
        if not readable:
            unreadable_goal_ids.append(goal_id)
            continue
        if implement_count > 0:
            downgraded.append(
                {
                    "goal_id": goal_id,
                    "open_implement_todo_count": implement_count,
                    "remediation_command": _format_remediation_preview_command(
                        registry_path=registry_path,
                        runtime_root=runtime_root,
                        goal_id=goal_id,
                    ),
                }
            )
    if not downgraded and not unreadable_goal_ids:
        return {
            "id": "autonomous_write_scope_guard",
            "required": False,
            "ok": True,
            "detail": "no active Goal has coordination.write_scope=[] blocking open autonomous implement Todos",
        }
    if not downgraded:
        visible_unreadable = unreadable_goal_ids[:_MAX_REPORTED_GOALS]
        return {
            "id": "autonomous_write_scope_guard",
            "required": False,
            "ok": False,
            "detail": (
                "could not read canonical Todos/activation state to verify autonomous write_scope for: "
                + ", ".join(visible_unreadable)
            ),
            "unreadable_goal_ids": visible_unreadable,
            "unreadable_goal_count": len(unreadable_goal_ids),
        }
    visible = downgraded[:_MAX_REPORTED_GOALS]
    summary = ", ".join(
        f"{item['goal_id']} ({item['open_implement_todo_count']} open implement todo(s))"
        for item in visible
    )
    first_cmd = str(visible[0]["remediation_command"])
    return {
        "id": "autonomous_write_scope_guard",
        "required": False,
        "ok": False,
        "detail": (
            f"coordination.write_scope=[] silently downgrades autonomous managed advancement to "
            f"read_only_advisory for: {summary}; remediate with: {first_cmd}"
        ),
        "affected_goals": visible,
        "affected_goal_count": len(downgraded),
        **(
            {
                "unreadable_goal_ids": unreadable_goal_ids[:_MAX_REPORTED_GOALS],
                "unreadable_goal_count": len(unreadable_goal_ids),
            }
            if unreadable_goal_ids
            else {}
        ),
    }
