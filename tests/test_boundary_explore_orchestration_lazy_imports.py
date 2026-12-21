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


def test_importing_boundary_explore_and_orchestration_defers_heavy_modules() -> None:
    result = _run_fresh(
        """
import json, sys
from loopx import boundary_authority, explore_graph, orchestration

forbidden = [
    "loopx.control_plane.runtime.time",
    "loopx.control_plane.todos.contract",
    "loopx.public_safe_text",
    "loopx.control_plane.effect_runtime",
    "loopx.agent_registry",
]
print(json.dumps({
    "schema": boundary_authority.CHECKPOINTED_BOUNDARY_AUTHORITY_SCHEMA_VERSION,
    "explore_callable": callable(explore_graph.compact_explore_graph_policy),
    "orch_mode": orchestration.DEFAULT_ORCHESTRATION_MODE,
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}))
"""
    )
    assert result["schema"] == "checkpointed_boundary_authority_v0"
    assert result["explore_callable"] is True
    assert result["orch_mode"] == "default"
    assert result["loaded_forbidden"] == []


def test_boundary_explore_and_orchestration_lazy_wrappers_remain_compatible() -> None:
    from loopx import boundary_authority, orchestration, public_safe_text

    assert boundary_authority.TEXT_OWNER_CATEGORIES == public_safe_text.TEXT_OWNER_CATEGORIES
    assert orchestration.normalize_registered_agents(["peer-a"]) == ["peer-a"]
