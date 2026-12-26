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


def test_importing_bootstrap_defers_heavy_runtime_modules() -> None:
    result = _run_fresh(
        """
import json, sys
from loopx import bootstrap

forbidden = [
    "loopx.execution_profile",
    "loopx.file_lock",
    "loopx.global_registry",
    "loopx.install_contract",
    "loopx.orchestration",
    "loopx.paths",
    "loopx.registry",
    "loopx.registry_writability",
    "loopx.capabilities.machine_configuration.goal_storage",
    "loopx.control_plane.coordination.legacy_writer_fence",
    "loopx.control_plane.coordination.local_authority",
    "loopx.control_plane.coordination.new_goal_storage_transport",
    "loopx.control_plane.projects.registry_codec",
]
print(json.dumps({
    "domain": bootstrap.DEFAULT_DOMAIN,
    "callable": callable(bootstrap.bootstrap_project),
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}))
"""
    )
    assert result["domain"] == "project-goal-control-plane"
    assert result["callable"] is True
    assert result["loaded_forbidden"] == []


def test_bootstrap_lazy_reexports_preserve_identity() -> None:
    from loopx import bootstrap, orchestration, paths, registry
    from loopx.control_plane.projects import identity

    assert bootstrap.GoalCreationConflictError is identity.GoalCreationConflictError
    assert bootstrap.default_goal_id is identity.default_goal_id
    assert bootstrap.find_registry_goal is registry.find_registry_goal
    assert bootstrap.resolve_runtime_root is paths.resolve_runtime_root
    assert bootstrap.DEFAULT_ORCHESTRATION_MODE == orchestration.DEFAULT_ORCHESTRATION_MODE
    try:
        getattr(bootstrap, "__nonexistent_bootstrap_symbol__")
    except AttributeError:
        pass
    else:
        raise AssertionError("unknown attribute must raise AttributeError")
