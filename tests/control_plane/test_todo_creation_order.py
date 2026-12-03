from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

STEPS = [f"step {number} of the export" for number in range(1, 7)]


def _loopx(runtime: Path, project: Path, *arguments: str) -> str:
    result = subprocess.run(
        [sys.executable, "-m", "loopx.entrypoint", "--runtime-root", str(runtime), *arguments],
        cwd=project, capture_output=True, text=True, timeout=120,
        env={**os.environ, "LOOPX_USAGE_PING": "0"},
    )
    assert result.returncode == 0, (arguments, result.stdout, result.stderr)
    return result.stdout


def test_equal_priority_todos_keep_the_order_they_were_written(tmp_path: Path) -> None:
    # Canonical providers key Todos by a content-hash id. A planner's steps of
    # one priority must still be listed, recommended and projected in the order
    # they were written, not in id order.
    project, runtime = tmp_path / "project", tmp_path / "runtime"
    project.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    _loopx(runtime, project, "bootstrap", "--project", ".", "--goal-id", "order-goal",
           "--objective", "Ship an export", "--adapter-kind", "read_only_project_map_v0",
           "--adapter-status", "connected-read-only")
    _loopx(runtime, project, "register-agent", "--goal-id", "order-goal", "--agent-id", "dev-a",
           "--require-new", "--execute")
    for step in STEPS:
        _loopx(runtime, project, "todo", "add", "--goal-id", "order-goal", "--project", ".",
               "--role", "agent", "--claimed-by", "dev-a", "--task-class", "advancement_task",
               "--action-kind", "implement", "--text", f"[P1] {step}", "--execute")

    listed = json.loads(_loopx(runtime, project, "--format", "json", "todo", "list", "--goal-id", "order-goal"))
    assert listed["source"] == "sqlite_v0"
    assert [todo["title"] for todo in listed["todos"]] == STEPS

    _loopx(runtime, project, "refresh-state", "--goal-id", "order-goal", "--project", ".")
    state = (project / ".loopx" / "goals" / "order-goal" / "ACTIVE_GOAL_STATE.md").read_text(encoding="utf-8")
    assert [state.index(f"[P1] {step}") for step in STEPS] == sorted(state.index(f"[P1] {step}") for step in STEPS)
