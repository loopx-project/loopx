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


def test_importing_starter_and_demo_defers_heavy_runtime_modules() -> None:
    result = _run_fresh(
        """
import json, sys
from loopx import demo
from loopx.cli_commands import starter

forbidden = [
    "loopx.bootstrap",
    "loopx.paths",
    "loopx.quota",
    "loopx.state_refresh",
    "loopx.status",
    "loopx.control_plane.todos.mutation_api",
    "loopx.control_plane.handoff.cross_runtime_impl_review",
    "loopx.cli_commands.starter_bootstrap",
    "loopx.cli_commands.starter_bootstrap_registration",
]
print(json.dumps({
    "demo_goal": demo.DEFAULT_DEMO_GOAL_ID,
    "starter_callable": callable(starter.handle_starter_command),
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}))
"""
    )
    assert result["demo_goal"] == "demo-goal"
    assert result["starter_callable"] is True
    assert result["loaded_forbidden"] == []


def test_starter_and_demo_lazy_reexports_preserve_identity() -> None:
    from loopx import bootstrap, demo, quota, status
    from loopx.cli_commands import starter, starter_bootstrap

    assert demo.bootstrap_project is bootstrap.bootstrap_project
    assert demo.collect_status is status.collect_status
    assert demo.build_quota_should_run is quota.build_quota_should_run
    assert starter.run_demo is demo.run_demo
    assert (
        starter.handle_starter_bootstrap_command
        is starter_bootstrap.handle_starter_bootstrap_command
    )
    for mod in (demo, starter):
        try:
            getattr(mod, "__nonexistent_starter_demo_symbol__")
        except AttributeError:
            pass
        else:
            raise AssertionError("unknown attribute must raise AttributeError")
