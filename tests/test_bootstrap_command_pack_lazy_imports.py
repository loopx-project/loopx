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


def test_importing_bootstrap_command_pack_defers_heavy_runtime_modules() -> None:
    result = _run_fresh(
        """
import json, sys
from loopx import bootstrap_command_pack

forbidden = [
    "loopx.history",
    "loopx.host_loop_activation",
    "loopx.slash_commands",
    "loopx.project_prompt",
    "loopx.project_alias",
    "loopx.registry",
    "loopx.paths",
    "loopx.agent_registry",
    "loopx.thread_agent_binding",
    "loopx.presentation.renderers.start_goal_markdown",
    "loopx.control_plane.goals.start_contract",
    "loopx.control_plane.goals.orphaned_goal_state",
]
print(json.dumps({
    "callable": callable(bootstrap_command_pack.build_loopx_bootstrap_command_pack),
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}))
"""
    )
    assert result["callable"] is True
    assert result["loaded_forbidden"] == []


def test_bootstrap_command_pack_lazy_reexports_preserve_identity() -> None:
    from loopx import bootstrap_command_pack
    from loopx.presentation.renderers import start_goal_markdown

    assert bootstrap_command_pack.CANONICAL_SLASH_COMMAND == start_goal_markdown.CANONICAL_SLASH_COMMAND
    assert (
        bootstrap_command_pack.render_loopx_bootstrap_command_pack_markdown
        is start_goal_markdown.render_loopx_bootstrap_command_pack_markdown
    )
    try:
        getattr(bootstrap_command_pack, "__nonexistent_bootstrap_symbol__")
    except AttributeError:
        pass
    else:
        raise AssertionError("unknown attribute must raise AttributeError")
