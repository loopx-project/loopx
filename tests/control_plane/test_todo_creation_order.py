from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

STEPS = [f"step {number} of the export" for number in range(1, 7)]

# Runs the real CLI with only the Todo creation clock pinned, so several Todos
# can be created at distinct microseconds inside one millisecond.
_PINNED_CLOCK_CLI = (
    "import os, sys\n"
    "from loopx.control_plane.todos import provider_create\n"
    "pinned = os.environ.get('LOOPX_TEST_TODO_CREATED_AT')\n"
    "if pinned:\n"
    "    provider_create.now_local = lambda: pinned\n"
    "from loopx.entrypoint import main\n"
    "sys.argv[0] = 'loopx'\n"
    "raise SystemExit(main())\n"
)


def _loopx(runtime: Path, project: Path, *arguments: str, created_at: str | None = None) -> str:
    environment = {**os.environ, "LOOPX_USAGE_PING": "0"}
    if created_at is not None:
        environment["LOOPX_TEST_TODO_CREATED_AT"] = created_at
    result = subprocess.run(
        [sys.executable, "-c", _PINNED_CLOCK_CLI, "--runtime-root", str(runtime), *arguments],
        cwd=project, capture_output=True, text=True, timeout=120, env=environment,
    )
    assert result.returncode == 0, (arguments, result.stdout, result.stderr)
    return result.stdout


def _goal(tmp_path: Path, created_at: list[str | None]) -> tuple[Path, Path]:
    project, runtime = tmp_path / "project", tmp_path / "runtime"
    project.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    _loopx(runtime, project, "bootstrap", "--project", ".", "--goal-id", "order-goal",
           "--objective", "Ship an export", "--adapter-kind", "read_only_project_map_v0",
           "--adapter-status", "connected-read-only")
    _loopx(runtime, project, "register-agent", "--goal-id", "order-goal", "--agent-id", "dev-a",
           "--require-new", "--execute")
    for step, instant in zip(STEPS, created_at):
        _loopx(runtime, project, "todo", "add", "--goal-id", "order-goal", "--project", ".",
               "--role", "agent", "--claimed-by", "dev-a", "--task-class", "advancement_task",
               "--action-kind", "implement", "--text", f"[P1] {step}", "--execute", created_at=instant)
    return project, runtime


def _orders(project: Path, runtime: Path) -> tuple[list[str], list[str], str, list[str]]:
    listed = json.loads(_loopx(runtime, project, "--format", "json", "todo", "list", "--goal-id", "order-goal"))
    assert listed["source"] == "sqlite_v0"
    titles = [todo["title"] for todo in listed["todos"]]
    ids = [todo["todo_id"] for todo in listed["todos"]]

    quota = json.loads(_loopx(runtime, project, "--format", "json", "quota", "should-run",
                              "--goal-id", "order-goal", "--agent-id", "dev-a", "--runtime-profile", "codex_cli"))
    reader = subprocess.run(
        [sys.executable, *quota["first_read_command"].split()[1:]],
        cwd=project, capture_output=True, text=True, timeout=120,
        env={**os.environ, "LOOPX_USAGE_PING": "0"},
    )
    assert reader.returncode == 0, reader.stderr
    selected = re.search(r'quota_selected_todo_v0.{0,400}?\[P1\] (step \d of the export)', reader.stdout)
    assert selected is not None, reader.stdout[:2000]

    _loopx(runtime, project, "refresh-state", "--goal-id", "order-goal", "--project", ".")
    state = (project / ".loopx" / "goals" / "order-goal" / "ACTIVE_GOAL_STATE.md").read_text(encoding="utf-8")
    projected = sorted(STEPS, key=lambda step: state.index(f"[P1] {step}"))
    return titles, ids, selected.group(1), projected


def test_equal_priority_todos_keep_the_order_they_were_written(tmp_path: Path) -> None:
    # Canonical providers key Todos by a content-hash id. A planner's steps of
    # one priority must still be listed, recommended and projected in the order
    # they were written, not in id order.
    titles, _, selected, projected = _orders(*_goal(tmp_path, [None] * len(STEPS)))
    assert titles == STEPS
    assert selected == STEPS[0]
    assert projected == STEPS


def test_creation_order_keeps_microseconds_within_one_millisecond(tmp_path: Path) -> None:
    # The creation path stores microseconds. Distinct instants inside one
    # millisecond must order the same way for the list, quota and Markdown.
    instants = [f"2026-12-03T16:48:27.000{micro}+08:00" for micro in (100, 250, 400, 550, 700, 900)]
    titles, ids, selected, projected = _orders(*_goal(tmp_path, instants))
    by_title = dict(zip(titles, ids))
    creation_ids = [by_title[step] for step in STEPS]
    assert creation_ids != sorted(creation_ids), "fixture must use ids that disagree with creation order"
    assert titles == STEPS
    assert selected == STEPS[0]
    assert projected == STEPS
