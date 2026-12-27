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


def test_importing_registry_defers_policy_markdown_and_codec_modules() -> None:
    result = _run_fresh(
        """
import json, sys
from loopx import registry

sample = {"goals": [{"id": "demo-goal", "title": "Demo"}]}
found = registry.find_registry_goal(sample, "demo-goal")
goals = list(registry.registry_goals(sample))
forbidden = [
    "loopx.authority",
    "loopx.control_plane",
    "loopx.control_plane.goals.activation",
    "loopx.control_plane.goals.contract_health",
    "loopx.control_plane.projects.registry_codec",
    "loopx.execution_profile",
    "loopx.file_lock",
    "loopx.explore_graph",
    "loopx.orchestration",
    "loopx.presentation.markdown",
]
print(json.dumps({
    "found_id": found["id"] if found else None,
    "goal_count": len(goals),
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}))
"""
    )
    assert result["found_id"] == "demo-goal"
    assert result["goal_count"] == 1
    assert result["loaded_forbidden"] == []


def test_registry_lazy_wrappers_remain_callable(tmp_path: Path) -> None:
    from loopx import registry

    target = tmp_path / "reg.json"
    registry.atomic_write_json(target, {"goals": [{"id": "g1"}]})
    loaded = registry.load_registry(target)
    assert registry.find_registry_goal(loaded, "g1") == {"id": "g1"}
    assert "`demo`" in registry.markdown_code("demo")
