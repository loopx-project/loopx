from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]

CASES = [
    (
        "loopx.cli_commands.starter_bootstrap",
        [
            "loopx.agent_onboarding",
            "loopx.bootstrap_command_pack",
            "loopx.host_loop_activation",
            "loopx.project_prompt",
            "loopx.cli_commands.start_goal",
        ],
        "handle_starter_bootstrap_command",
    ),
    (
        "loopx.cli_commands.refresh_recovery",
        [
            "loopx.agent_registry",
            "loopx.control_plane.agents.delivery_workspace",
            "loopx.control_plane.agents.workspace_guard",
            "loopx.control_plane.coordination.local_authority",
            "loopx.control_plane.quota.settlement",
            "loopx.history",
            "loopx.paths",
        ],
        "attach_refresh_settlement_recovery",
    ),
    (
        "loopx.cli_commands.turn_replay",
        [
            "loopx.control_plane.quota.error_codes",
            "loopx.control_plane.quota.heartbeat_receipt",
            "loopx.control_plane.turn_driver.recovery",
            "loopx.turn_identity",
        ],
        "read_cli_start_replay",
    ),
]


def test_bootstrap_recovery_replay_modules_defer_heavy_imports() -> None:
    for module_name, forbidden, fn_name in CASES:
        probe = f"""
import importlib, json, sys
mod = importlib.import_module({module_name!r})
print(json.dumps({{
    "callable": callable(getattr(mod, {fn_name!r})),
    "leaked": [item for item in {forbidden!r} if item in sys.modules],
    "loopx_mods": len([item for item in sys.modules if item.startswith("loopx.")]),
}}))
"""
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout.strip().splitlines()[-1])
        assert data["callable"] is True
        assert data["leaked"] == [], f"{module_name} eagerly loaded {data['leaked']}"
        assert data["loopx_mods"] <= 10, f"{module_name} loaded {data['loopx_mods']} loopx modules"


def test_bootstrap_recovery_replay_lazy_getattr_and_monkeypatch(monkeypatch) -> None:
    from loopx.cli_commands import refresh_recovery, starter_bootstrap, turn_replay

    assert callable(starter_bootstrap.build_agent_onboarding_packet)
    assert callable(refresh_recovery.read_heartbeat_settlement)
    assert callable(turn_replay.find_heartbeat_receipt)

    sentinel = object()
    monkeypatch.setattr(refresh_recovery, "read_heartbeat_settlement", sentinel)
    assert refresh_recovery._resolve("read_heartbeat_settlement") is sentinel
