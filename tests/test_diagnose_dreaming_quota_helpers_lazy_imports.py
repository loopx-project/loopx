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


def test_importing_diagnose_dreaming_and_quota_helpers_defers_heavy_modules() -> None:
    result = _run_fresh(
        """
import json, sys
from loopx import diagnose
from loopx.cli_commands import (
    dreaming,
    quota_cache_freshness,
    quota_scheduler_followup,
)

forbidden = [
    "loopx.dreaming",
    "loopx.history",
    "loopx.paths",
    "loopx.project_prompt",
    "loopx.quota",
    "loopx.registry",
    "loopx.status",
    "loopx.upgrade",
    "loopx.capabilities.explore.composition_frontier",
    "loopx.capabilities.progress_review.context",
    "loopx.capabilities.repository_change_window",
    "loopx.control_plane.goals.orphaned_goal_state",
    "loopx.control_plane.quota.live_decision",
    "loopx.control_plane.quota.scheduler_ack",
    "loopx.control_plane.scheduler.execution_context",
]
print(json.dumps({
    "schema": diagnose.DIAGNOSIS_SCHEMA_VERSION,
    "dreaming_callable": callable(dreaming.handle_dreaming_command),
    "freshness_callable": callable(
        quota_cache_freshness.cached_goal_projection_miss_reason
    ),
    "followup_callable": callable(
        quota_scheduler_followup.build_scheduler_followup_payload
    ),
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}))
"""
    )
    assert result["schema"] == "loopx_agent_diagnosis_packet_v0"
    assert result["dreaming_callable"] is True
    assert result["freshness_callable"] is True
    assert result["followup_callable"] is True
    assert result["loaded_forbidden"] == []


def test_diagnose_dreaming_and_quota_helpers_lazy_reexports_preserve_identity() -> None:
    from loopx import diagnose, dreaming as dreaming_core, history, quota, status
    from loopx.cli_commands import (
        dreaming,
        quota_cache_freshness,
        quota_scheduler_followup,
    )

    assert diagnose.collect_status is status.collect_status
    assert diagnose.build_quota_should_run is quota.build_quota_should_run
    assert dreaming.build_dreaming_dry_run_proposal is dreaming_core.build_dreaming_dry_run_proposal
    assert quota_cache_freshness.goal_registry_digest is history.goal_registry_digest
    assert quota_scheduler_followup.record_quota_scheduler_ack is quota.record_quota_scheduler_ack
    for mod in (diagnose, dreaming, quota_cache_freshness, quota_scheduler_followup):
        try:
            getattr(mod, "__nonexistent_lazy_symbol__")
        except AttributeError:
            pass
        else:
            raise AssertionError("unknown attribute must raise AttributeError")
