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


def test_importing_todo_settlement_defers_heavy_runtime_modules() -> None:
    result = _run_fresh(
        """
import json, sys
import loopx.cli_commands.todo_settlement as todo_settlement

forbidden = [
    "loopx.history",
    "loopx.registry",
    "loopx.paths",
    "loopx.cli_commands.post_writeback",
    "loopx.control_plane.quota.settlement",
    "loopx.control_plane.agents.capability_gate",
    "loopx.control_plane.agents.workspace_guard",
    "loopx.control_plane.coordination.local_authority",
    "loopx.control_plane.turn_driver.journal_store",
    "loopx.control_plane.work_items.semantic_replan_writeback",
    "loopx.capabilities.todo_replan_cadence.machine_defaults",
]
print(json.dumps({
    "callable": callable(todo_settlement._todo_settlement_plan),
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}))
"""
    )
    assert result["callable"] is True
    assert result["loaded_forbidden"] == []


def test_todo_settlement_lazy_reexport_and_unknown_attr() -> None:
    from loopx.cli_commands import todo_settlement
    from loopx.control_plane.quota import settlement as quota_settlement

    assert todo_settlement.read_heartbeat_settlement is quota_settlement.read_heartbeat_settlement
    try:
        getattr(todo_settlement, "__nonexistent_lazy_settlement_symbol__")
    except AttributeError:
        pass
    else:
        raise AssertionError("unknown attribute must raise AttributeError")
