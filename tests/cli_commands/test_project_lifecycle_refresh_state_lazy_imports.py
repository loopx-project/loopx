from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_refresh_state_cli_registration_defers_heavy_runtime_modules() -> None:
    forbidden = [
        "loopx.state_refresh",
        "loopx.control_plane.effect_runtime",
        "loopx.control_plane.work_items.semantic_replan_writeback",
        "loopx.control_plane.work_items.progress_observation",
        "loopx.control_plane.work_items.repair_delta",
        "loopx.control_plane.quota.settlement",
        "loopx.control_plane.quota.cli_projection",
        "loopx.capabilities.explore.activation",
    ]
    script = (
        "import argparse, json, sys\n"
        "from loopx.cli_commands.project_lifecycle_refresh_state import register_refresh_state_command\n"
        "parser = argparse.ArgumentParser()\n"
        "sub = parser.add_subparsers(dest='command')\n"
        "register_refresh_state_command(sub, lambda _p: None)\n"
        f"forbidden = {forbidden!r}\n"
        "print(json.dumps([name for name in forbidden if name in sys.modules]))\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", script],
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT), "PYTHONSAFEPATH": "1"},
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(completed.stdout) == []


def test_refresh_cli_constants_reexport_parity() -> None:
    from loopx import state_refresh
    from loopx.cli_commands import project_lifecycle_refresh_state as refresh_cli
    from loopx.control_plane.work_items import (
        recommendation_source_io,
        refresh_cli_constants,
        repair_delta,
    )

    assert recommendation_source_io.DEFAULT_REFRESH_ACTION == refresh_cli_constants.DEFAULT_REFRESH_ACTION
    assert state_refresh.DEFAULT_REFRESH_CLASSIFICATION == refresh_cli_constants.DEFAULT_REFRESH_CLASSIFICATION
    assert repair_delta.REPAIR_DELTA_KIND_CHOICES is refresh_cli_constants.REPAIR_DELTA_KIND_CHOICES
    assert refresh_cli.refresh_state_run is state_refresh.refresh_state_run
