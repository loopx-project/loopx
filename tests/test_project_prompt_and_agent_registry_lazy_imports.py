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


def test_importing_project_prompt_and_agent_registry_defers_heavy_modules() -> None:
    result = _run_fresh(
        """
import json, sys
from loopx import agent_registry, project_prompt

forbidden = [
    "loopx.command_invocation",
    "loopx.control_plane.projects.identity",
    "loopx.control_plane.projects.registry_codec",
    "loopx.paths",
    "loopx.control_plane.progress_scope",
    "loopx.control_plane.scheduler.execution_context",
    "loopx.control_plane.todos.contract",
    "loopx.install_contract",
]
print(json.dumps({
    "empty_agents": agent_registry.normalize_registered_agents(None),
    "has_default_objective": bool(project_prompt.DEFAULT_HANDOFF_OBJECTIVE),
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}))
"""
    )
    assert result["empty_agents"] == []
    assert result["has_default_objective"] is True
    assert result["loaded_forbidden"] == []


def test_project_prompt_and_agent_registry_lazy_exports_remain_compatible() -> None:
    from loopx import agent_registry, install_contract, project_prompt

    assert project_prompt.install_contract is install_contract
    assert agent_registry.normalize_registered_agents(["peer-a", "peer-b"]) == ["peer-a", "peer-b"]
    try:
        getattr(project_prompt, "__nonexistent_lazy_prompt_symbol__")
    except AttributeError:
        pass
    else:
        raise AssertionError("unknown attribute must raise AttributeError")
