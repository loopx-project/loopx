from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]


def _imported_after(code: str) -> set[str]:
    script = (
        "import json, sys\n"
        f"sys.path.insert(0, {str(REPO_ROOT)!r})\n"
        f"{code}\n"
        "print(json.dumps(sorted(sys.modules)))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-I", "-c", script],
        capture_output=True,
        text=True,
        check=True,
    )
    return set(json.loads(proc.stdout))


def test_supervisor_and_todo_recovery_cli_defer_heavy_runtime_imports() -> None:
    modules = _imported_after(
        "import loopx.cli_commands.support_control_supervisor\n"
        "import loopx.cli_commands.todo_recovery\n"
    )
    deferred = {
        "loopx.agent_registry",
        "loopx.control_plane.agents.execution_facts",
        "loopx.control_plane.agents.management_projection",
        "loopx.control_plane.agents.supervisor",
        "loopx.control_plane.agents.supervisor_events",
        "loopx.control_plane.coordination.local_authority",
        "loopx.control_plane.todos.mutation_api",
        "loopx.history",
        "loopx.status",
    }
    assert deferred.isdisjoint(modules), sorted(deferred & modules)


def test_supervisor_cli_preserves_lazy_collect_agent_execution_facts_export() -> None:
    from loopx.cli_commands import support_control_supervisor

    assert callable(support_control_supervisor.collect_agent_execution_facts)
