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


def test_importing_turn_managed_step_defers_heavy_runtime_modules() -> None:
    result = _run_fresh(
        """
import argparse, json, sys
from pathlib import Path
from loopx.cli_commands import turn_managed_step

ignored = turn_managed_step.handle_turn_managed_step(
    argparse.Namespace(turn_command="plan"),
    registry_path=Path("registry.json"),
    runtime_root_arg=None,
    output_format=lambda _args: "json",
    print_payload=lambda *_args: None,
)
forbidden = [
    "loopx.cli_commands.turn_decision",
    "loopx.cli_commands.turn_rendering",
    "loopx.control_plane.turn_driver.managed_step",
    "loopx.control_plane.turn_driver.journal_store",
    "loopx.control_plane.runtime.runtime_projection_route",
    "loopx.control_plane.runtime.status_projection_cache",
    "loopx.history",
]
print(json.dumps({
    "ignored": ignored,
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}))
"""
    )
    assert result["ignored"] is None
    assert result["loaded_forbidden"] == []
