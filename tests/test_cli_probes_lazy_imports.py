from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]

CASES = [
    (
        "loopx.cli_commands.shared_goal_alignment",
        [
            "loopx.control_plane.coordination.local_authority",
            "loopx.control_plane.effect_runtime",
            "loopx.control_plane.goals.goal_frontier",
            "loopx.control_plane.todos.contract",
            "loopx.control_plane.todos.path_resolution",
        ],
        "project_shared_goal_alignment",
    ),
    (
        "loopx.cli_commands.turn_settlement_probes",
        [
            "loopx.cli_rollout",
            "loopx.control_plane.quota.settlement",
            "loopx.control_plane.todos.durable_completion",
            "loopx.control_plane.todos.path_resolution",
        ],
        "resolve_turn_settlement_identity",
    ),
    (
        "loopx.cli_commands.quota_monitor_poll",
        [
            "loopx.control_plane.agents.agent_scope_frontier",
            "loopx.control_plane.coordination.local_authority",
            "loopx.control_plane.capability_hooks",
            "loopx.control_plane.goals.goal_vision_wait",
            "loopx.control_plane.quota.effective_action",
            "loopx.control_plane.quota.heartbeat_receipt",
            "loopx.control_plane.scheduler.arbitration",
        ],
        "record_quota_monitor_poll_for_cli",
    ),
]


def test_cli_probes_modules_defer_heavy_runtime_imports() -> None:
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


def test_cli_probes_lazy_getattr_exports_resolve() -> None:
    from loopx.cli_commands import quota_monitor_poll, shared_goal_alignment, turn_settlement_probes

    assert callable(shared_goal_alignment.effect_runtime_result)
    assert callable(turn_settlement_probes.read_heartbeat_settlement)
    assert callable(quota_monitor_poll.find_heartbeat_receipt)
