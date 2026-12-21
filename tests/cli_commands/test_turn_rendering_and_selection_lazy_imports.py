from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]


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


def test_importing_turn_rendering_and_selection_defers_heavy_modules() -> None:
    result = _run_fresh(
        """
import argparse, json, sys
from loopx.cli_commands import turn_rendering, turn_selection

requested, binding = turn_selection.resolve_turn_resume_session_binding(
    argparse.Namespace(resume_goal_id=None, resume_agent_id=None, resume_todo_id=None)
)
forbidden = [
    "loopx.control_plane.effect_runtime",
    "loopx.control_plane.quota.effective_action",
    "loopx.control_plane.runtime.effect_client_errors",
    "loopx.control_plane.turn_driver",
    "loopx.control_plane.turn_driver.host_binding",
    "loopx.control_plane.turn_driver.host_failure",
    "loopx.presentation.renderers.turn_envelope_markdown",
    "loopx.history",
]
print(json.dumps({
    "requested": requested,
    "binding": binding,
    "render_callable": callable(turn_rendering.render_loopx_turn_execution_markdown),
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}))
"""
    )
    assert result["requested"] is False
    assert result["binding"] is None
    assert result["render_callable"] is True
    assert result["loaded_forbidden"] == []
