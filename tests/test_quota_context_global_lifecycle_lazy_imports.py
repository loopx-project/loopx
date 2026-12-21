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


def test_importing_quota_context_and_global_lifecycle_defers_heavy_modules() -> None:
    result = _run_fresh(
        """
import json, sys
from loopx.cli_commands import global_lifecycle, quota_context

forbidden = [
    "loopx.status",
    "loopx.turn_identity",
    "loopx.control_plane.coordination.local_authority",
    "loopx.control_plane.goals.lifecycle_board",
    "loopx.control_plane.projection_envelope_facts",
    "loopx.control_plane.quota.error_codes",
    "loopx.control_plane.runtime.status_projection_cache",
    "loopx.control_plane.scheduler.execution_context",
    "loopx.control_plane.scheduler.state",
    "loopx.presentation.public_safety",
    "loopx.cli_commands.quota_cache_freshness",
    "loopx.cli_commands.quota_request",
]
print(json.dumps({
    "command": global_lifecycle.COMMAND,
    "has_should_run": "should-run" in quota_context.QUOTA_SCHEDULER_COMMANDS,
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}))
"""
    )
    assert result["command"] == "/loopx-global-lifecycle"
    assert result["has_should_run"] is True
    assert result["loaded_forbidden"] == []


def test_quota_context_and_global_lifecycle_lazy_reexports_preserve_identity() -> None:
    from loopx import status
    from loopx.cli_commands import global_lifecycle, quota_context, summary_all_registration
    from loopx.control_plane.runtime import time as runtime_time

    assert global_lifecycle.COMMAND == f"/loopx-{summary_all_registration.GLOBAL_LIFECYCLE_SUBCOMMAND}"
    assert global_lifecycle.collect_status is status.collect_status
    assert global_lifecycle.now_utc_iso is runtime_time.now_utc_iso
    assert quota_context.collect_status is status.collect_status
    for mod in (global_lifecycle, quota_context):
        try:
            getattr(mod, "__nonexistent_lazy_symbol__")
        except AttributeError:
            pass
        else:
            raise AssertionError("unknown attribute must raise AttributeError")
