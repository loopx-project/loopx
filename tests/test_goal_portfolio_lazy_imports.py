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


def test_importing_goal_portfolio_defers_heavy_runtime_modules() -> None:
    result = _run_fresh(
        """
import json, sys
from loopx import goal_portfolio

forbidden = [
    "loopx.agent_registry",
    "loopx.control_plane.effect_runtime",
    "loopx.control_plane.goals.activation",
    "loopx.control_plane.goals.contract_health",
    "loopx.control_plane.goals.goal_ref_validation",
    "loopx.control_plane.quota.decision_summary",
    "loopx.control_plane.quota.should_run",
    "loopx.control_plane.runtime.read_scope_cache",
    "loopx.global_todos",
    "loopx.history",
    "loopx.paths",
    "loopx.status",
]
print(json.dumps({
    "schema": goal_portfolio.GOAL_LIFECYCLE_READBACK_SCHEMA_VERSION,
    "verified_value": goal_portfolio.SourceQuality.VERIFIED.value,
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}))
"""
    )
    assert result["schema"] == "goal_lifecycle_readback_v0"
    assert result["verified_value"] == "verified"
    assert result["loaded_forbidden"] == []


def test_goal_portfolio_lazy_reexports_preserve_identity() -> None:
    from loopx import agent_registry, goal_portfolio, history, paths, status

    assert goal_portfolio.collect_status is status.collect_status
    assert goal_portfolio.decode_registry_snapshot is history.decode_registry_snapshot
    assert goal_portfolio.resolve_runtime_root is paths.resolve_runtime_root
    assert (
        goal_portfolio.registered_agent_ids_for_goal
        is agent_registry.registered_agent_ids_for_goal
    )
    try:
        getattr(goal_portfolio, "__nonexistent_goal_portfolio_symbol__")
    except AttributeError:
        pass
    else:
        raise AssertionError("unknown attribute must raise AttributeError")
