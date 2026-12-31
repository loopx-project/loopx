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


def test_importing_agent_onboarding_defers_heavy_runtime_modules() -> None:
    result = _run_fresh(
        """
import json, sys
from loopx import agent_onboarding

forbidden = [
    "loopx.agent_registry",
    "loopx.bootstrap_command_pack",
    "loopx.capabilities.change_quality.policy",
    "loopx.history",
    "loopx.host_loop_activation",
    "loopx.hosts.kiro_cli",
    "loopx.project_prompt",
    "loopx.registry",
    "loopx.skill_install_readback",
]
print(json.dumps({
    "change_quality_skill": agent_onboarding.CHANGE_QUALITY_SKILL_ID,
    "callable": callable(agent_onboarding.build_agent_onboarding_packet),
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}))
"""
    )
    assert result["change_quality_skill"] == "loopx-change-quality"
    assert result["callable"] is True
    assert result["loaded_forbidden"] == []


def test_agent_onboarding_lazy_reexports_preserve_identity() -> None:
    from loopx import agent_onboarding, history, host_loop_activation, project_prompt, registry

    assert agent_onboarding.load_registry is history.load_registry
    assert agent_onboarding.registry_goals is registry.registry_goals
    assert agent_onboarding.host_command is project_prompt.host_command
    assert (
        agent_onboarding.build_host_loop_activation_packet
        is host_loop_activation.build_host_loop_activation_packet
    )
    try:
        getattr(agent_onboarding, "__nonexistent_onboarding_symbol__")
    except AttributeError:
        pass
    else:
        raise AssertionError("unknown attribute must raise AttributeError")
