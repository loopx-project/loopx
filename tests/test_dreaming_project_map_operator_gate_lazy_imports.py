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


def test_importing_dreaming_project_map_and_operator_gate_defers_heavy_modules() -> None:
    result = _run_fresh(
        """
import json, sys
from loopx import dreaming, operator_gate, project_map

forbidden = [
    "loopx.agent_registry",
    "loopx.authority",
    "loopx.feedback",
    "loopx.history",
    "loopx.paths",
    "loopx.registry",
    "loopx.runtime",
    "loopx.state_refresh",
    "loopx.control_plane.runtime.shared_runtime_material_projection",
    "loopx.control_plane.todos.mutation_api",
]
print(json.dumps({
    "dreaming_decisions": sorted(dreaming.DREAMING_PROPOSAL_DECISIONS),
    "map_classification": project_map.DEFAULT_PROJECT_MAP_CLASSIFICATION,
    "gate_decisions": sorted(operator_gate.OPERATOR_GATE_DECISIONS),
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}))
"""
    )
    assert result["dreaming_decisions"] == ["approve", "defer", "reject"]
    assert result["map_classification"] == "read_only_project_map"
    assert result["gate_decisions"] == ["approve", "defer", "reject"]
    assert result["loaded_forbidden"] == []


def test_dreaming_project_map_and_operator_gate_lazy_reexports_preserve_identity() -> None:
    from loopx import dreaming, history, operator_gate, paths, project_map

    assert dreaming.load_registry is history.load_registry
    assert dreaming.resolve_runtime_root is paths.resolve_runtime_root
    assert project_map.load_registry is history.load_registry
    assert project_map.resolve_runtime_root is paths.resolve_runtime_root
    assert operator_gate.load_registry is history.load_registry
    assert operator_gate.resolve_runtime_root is paths.resolve_runtime_root
    for mod in (dreaming, project_map, operator_gate):
        try:
            getattr(mod, "__nonexistent_lazy_symbol__")
        except AttributeError:
            pass
        else:
            raise AssertionError("unknown attribute must raise AttributeError")
