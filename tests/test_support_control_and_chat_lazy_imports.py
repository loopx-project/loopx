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


def test_support_control_import_defers_heavy_subsystems_and_matches_command_sets() -> None:
    probe = _run_probe(
        """
import json, sys
import loopx.cli_commands.support_control as support_control

loaded_on_import = sorted(
    name for name in (
        "loopx.dashboard_launcher",
        "loopx.runtime_activation",
        "loopx.heartbeat_prequota",
        "loopx.registry",
        "loopx.status_server",
        "loopx.cli_commands.support_control_backup",
        "loopx.cli_commands.support_control_chat",
        "loopx.cli_commands.support_control_chat_endpoint",
        "loopx.cli_commands.support_control_promotion",
        "loopx.cli_commands.support_control_supervisor",
        "loopx.cli_commands.support_control_update",
    )
    if name in sys.modules
)
from loopx.cli_commands.support_control_supervisor import SUPERVISOR_CONTROL_COMMANDS as canonical_sup
from loopx.cli_commands.support_control_update import UPDATE_CONTROL_COMMANDS as canonical_upd
print(json.dumps({
    "loaded_on_import": loaded_on_import,
    "supervisor_match": set(support_control.SUPERVISOR_CONTROL_COMMANDS) == set(canonical_sup),
    "update_match": set(support_control.UPDATE_CONTROL_COMMANDS) == set(canonical_upd),
}))
"""
    )
    assert probe["loaded_on_import"] == []
    assert probe["supervisor_match"] is True
    assert probe["update_match"] is True


def test_support_control_chat_import_and_options_defer_chat_endpoint_module() -> None:
    probe = _run_probe(
        """
import json, sys
import loopx.cli_commands.support_control_chat as chat_cli

loaded_on_import = sorted(
    name for name in (
        "loopx.cli_commands.support_control_chat_endpoint",
        "loopx.cli_commands.support_control_agent_runtime",
        "loopx.cli_commands.support_control_registry",
        "loopx.paths",
        "loopx.chat",
    )
    if name in sys.modules
)
print(json.dumps({"loaded_on_import": loaded_on_import, "has_fn": callable(chat_cli.chat_server_options)}))
"""
    )
    assert probe["loaded_on_import"] == []
    assert probe["has_fn"] is True
