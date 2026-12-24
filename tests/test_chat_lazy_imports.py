from __future__ import annotations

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
    import json

    return set(json.loads(proc.stdout))


def test_chat_facade_and_chat_endpoint_cli_defer_heavy_control_plane_imports() -> None:
    modules = _imported_after(
        "import loopx.chat\n"
        "import loopx.chat.server_defaults\n"
        "import loopx.cli_commands.support_control_chat\n"
        "import loopx.cli_commands.support_control_chat_endpoint\n"
    )
    deferred = {
        "loopx.control_plane.todos.mutation_api",
        "loopx.control_plane.coordination.local_authority",
        "loopx.control_plane.work_items.governed_transition_proposal",
        "loopx.chat.endpoints",
        "loopx.chat.store",
        "loopx.history",
        "loopx.state_refresh",
    }
    assert deferred.isdisjoint(modules), sorted(deferred & modules)


def test_chat_facade_preserves_lazy_attribute_exports() -> None:
    import loopx.chat as chat_mod

    assert callable(chat_mod.add_goal_todo)
    assert issubclass(chat_mod.LocalCoordinationAuthorityUnavailable, Exception)
    assert isinstance(chat_mod.STEWARD_TEAM_PLAN_PREVIEW_KIND, str)
