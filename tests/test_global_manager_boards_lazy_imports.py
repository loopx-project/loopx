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


def test_importing_global_manager_boards_defers_heavy_runtime_modules() -> None:
    result = _run_fresh(
        """
import json, sys
from loopx import global_risks, global_todos, summary_all

forbidden = [
    "loopx.control_plane.effect_runtime",
    "loopx.control_plane.goals.contract_health",
    "loopx.control_plane.goals.path_resolution",
    "loopx.control_plane.projection_envelope_facts",
    "loopx.control_plane.quota.error_codes",
    "loopx.control_plane.quota.host_poll_receipts",
    "loopx.control_plane.runtime.time",
    "loopx.control_plane.todos.decision_scope",
    "loopx.control_plane.todos.user_gate",
    "loopx.history",
    "loopx.presentation.public_safety",
    "loopx.quota",
    "loopx.status",
]
print(json.dumps({
    "summary_cmd": summary_all.COMMAND,
    "todos_cmd": global_todos.COMMAND,
    "risks_cmd": global_risks.COMMAND,
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}))
"""
    )
    assert result["summary_cmd"] == "/loopx-global-summary"
    assert result["todos_cmd"] == "/loopx-global-todos"
    assert result["risks_cmd"] == "/loopx-global-risks"
    assert result["loaded_forbidden"] == []


def test_global_manager_boards_lazy_reexports_preserve_identity() -> None:
    from loopx import global_risks, global_todos, history, quota, status, summary_all
    from loopx.presentation import public_safety

    assert summary_all.collect_status is status.collect_status
    assert summary_all.build_quota_should_run is quota.build_quota_should_run
    assert summary_all.BOUNDARY == public_safety.public_safe_boundary()
    assert global_todos.collect_status is status.collect_status
    assert global_todos.build_quota_should_run is quota.build_quota_should_run
    assert global_risks.collect_status is status.collect_status
    assert global_risks.load_registry is history.load_registry
    for mod in (summary_all, global_todos, global_risks):
        try:
            getattr(mod, "__nonexistent_global_board_symbol__")
        except AttributeError:
            pass
        else:
            raise AssertionError("unknown attribute must raise AttributeError")
