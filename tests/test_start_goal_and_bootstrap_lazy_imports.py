from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def _run_probe(code: str) -> dict[str, object]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO_ROOT)
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)


def test_starter_bootstrap_registration_defers_heavy_imports_and_matches_constants() -> None:
    probe = _run_probe(
        """
import argparse, json, sys
from loopx.cli_commands import start_goal, starter_bootstrap_registration as reg

parser = argparse.ArgumentParser()
sub = parser.add_subparsers(dest="command")
reg.register_starter_bootstrap_commands(sub)
loaded = sorted(
    name for name in (
        "loopx.bootstrap_command_pack",
        "loopx.project_prompt",
        "loopx.agent_onboarding",
        "loopx.host_loop_activation",
        "loopx.control_plane.effect_runtime",
        "loopx.cli_commands.start_goal_managed",
        "loopx.status",
    )
    if name in sys.modules
)
from loopx import bootstrap_command_pack, project_prompt
constants_match = (
    tuple(start_goal.START_GOAL_CAPABILITY_ROUTES)
    == tuple(bootstrap_command_pack.START_GOAL_CAPABILITY_ROUTES)
    and tuple(start_goal.START_GOAL_HOST_SURFACES)
    == tuple(bootstrap_command_pack.START_GOAL_HOST_SURFACES)
    and reg.DEFAULT_HANDOFF_ADAPTER_KIND == project_prompt.DEFAULT_HANDOFF_ADAPTER_KIND
    and reg.DEFAULT_HANDOFF_ADAPTER_STATUS == project_prompt.DEFAULT_HANDOFF_ADAPTER_STATUS
)
print(json.dumps({"loaded": loaded, "constants_match": constants_match}))
"""
    )
    assert probe["loaded"] == []
    assert probe["constants_match"] is True


def test_start_goal_managed_and_starter_bootstrap_import_defer_heavy_modules() -> None:
    probe = _run_probe(
        """
import json, sys
import loopx.cli_commands.start_goal_managed as managed
import loopx.cli_commands.starter_bootstrap as bootstrap_cli

loaded = sorted(
    name for name in (
        "loopx.bootstrap",
        "loopx.control_plane.effect_runtime",
        "loopx.control_plane.todos.mutation_api",
        "loopx.cli_commands.turn",
        "loopx.agent_onboarding",
        "loopx.bootstrap_command_pack",
        "loopx.host_loop_activation",
        "loopx.project_prompt",
    )
    if name in sys.modules
)
print(json.dumps({
    "loaded": loaded,
    "callables": callable(managed.execute_managed_start) and callable(bootstrap_cli.handle_starter_bootstrap_command),
}))
"""
    )
    assert probe["loaded"] == []
    assert probe["callables"] is True
