from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]


def _run_fresh(code: str) -> dict[str, object]:
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"LOOPX_RUNTIME_ROOT", "CODEX_HOME"}
    }
    env["PYTHONPATH"] = str(REPO_ROOT)
    env["PYTHONSAFEPATH"] = "1"
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_importing_todos_facade_loads_zero_control_plane_submodules() -> None:
    result = _run_fresh(
        """
import json, sys
import loopx.todos as todos

forbidden = [
    "loopx.control_plane.todos.mutation_api",
    "loopx.control_plane.todos.list_readback",
    "loopx.control_plane.todos.completed_archive",
    "loopx.control_plane.todos.active_state_editing",
    "loopx.control_plane.todos.path_resolution",
    "loopx.history",
]
print(json.dumps({
    "has_exports": len(todos._EXPORTS) >= 50,
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}))
"""
    )
    assert result["has_exports"] is True
    assert result["loaded_forbidden"] == []


def test_todos_facade_lazy_exports_preserve_exact_identity() -> None:
    from loopx import todos
    from loopx.control_plane.todos import (
        active_state_editing,
        completed_archive,
        list_readback,
        mutation_api,
        path_resolution,
    )

    assert todos.add_goal_todo is mutation_api.add_goal_todo
    assert todos.update_goal_todo is mutation_api.update_goal_todo
    assert todos.complete_goal_todo is mutation_api.complete_goal_todo
    assert todos.supersede_goal_todo is mutation_api.supersede_goal_todo
    assert todos.archive_completed_todos is mutation_api.archive_completed_todos
    assert todos.list_goal_todos is list_readback.list_goal_todos
    assert todos.section_bounds is active_state_editing.section_bounds
    assert todos.todo_blocks is active_state_editing.todo_blocks
    assert todos.resolve_todo_state is path_resolution.resolve_todo_state
    assert todos.resolve_todo_state_path is path_resolution.resolve_todo_state_path
    assert (
        todos.ARCHIVE_COMPLETED_DEFAULT_MAX_ACTIVE_DONE
        == completed_archive.ARCHIVE_COMPLETED_DEFAULT_MAX_ACTIVE_DONE
    )
