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


def test_importing_sinks_ready_score_and_diagnostics_defers_heavy_modules() -> None:
    result = _run_fresh(
        """
import json, sys
from loopx.cli_commands import (
    project_lifecycle_sinks,
    ready_score,
    status_diagnostics,
)

forbidden = [
    "loopx.control_plane.coordination.local_authority",
    "loopx.control_plane.effect_runtime",
    "loopx.control_plane.handoff.project_agent_context",
    "loopx.control_plane.todos.quota_selection",
    "loopx.diagnose",
    "loopx.doctor",
    "loopx.extensions.lark.goal_channel_lifecycle",
    "loopx.extensions.runtime",
    "loopx.handoff_budget",
    "loopx.history",
    "loopx.paths",
    "loopx.quota",
    "loopx.ready_score",
    "loopx.review_packet",
    "loopx.status",
]
print(json.dumps({
    "sinks_callable": callable(project_lifecycle_sinks.lark_explore_graph_syncer),
    "ready_score_callable": callable(ready_score.handle_ready_score_command),
    "diagnose_callable": callable(status_diagnostics.handle_diagnose_command),
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}))
"""
    )
    assert result["sinks_callable"] is True
    assert result["ready_score_callable"] is True
    assert result["diagnose_callable"] is True
    assert result["loaded_forbidden"] == []


def test_sinks_ready_score_and_diagnostics_lazy_reexports_preserve_identity() -> None:
    from loopx import diagnose, doctor, history, ready_score as ready_score_core, status
    from loopx.cli_commands import (
        project_lifecycle_sinks,
        ready_score,
        status_diagnostics,
    )

    assert project_lifecycle_sinks.load_registry is history.load_registry
    assert ready_score.collect_doctor is doctor.collect_doctor
    assert ready_score.build_ready_score_report is ready_score_core.build_ready_score_report
    assert status_diagnostics.collect_diagnosis is diagnose.collect_diagnosis
    assert status_diagnostics.collect_status is status.collect_status
    for mod in (project_lifecycle_sinks, ready_score, status_diagnostics):
        try:
            getattr(mod, "__nonexistent_cli_lazy_symbol__")
        except AttributeError:
            pass
        else:
            raise AssertionError("unknown attribute must raise AttributeError")
