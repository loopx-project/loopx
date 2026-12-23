from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]

CASES = [
    (
        "loopx.extensions.lark.owner_attention",
        [
            "loopx.chat.store",
            "loopx.file_lock",
            "loopx.control_plane.coordination.local_authority",
            "loopx.control_plane.effect_runtime",
            "loopx.control_plane.todos.list_readback",
            "loopx.extensions.lark.goal_channel_transport",
            "loopx.extensions.lark.outbound",
        ],
        "LarkOwnerAttention",
    ),
    (
        "loopx.cli_commands.quota_action_selection",
        [
            "loopx.cli_commands.quota_context",
            "loopx.control_plane.quota.effective_action",
            "loopx.control_plane.quota.heartbeat_receipt",
            "loopx.control_plane.scheduler.execution_context",
            "loopx.control_plane.todos.contract",
            "loopx.control_plane.work_items.action_selection_contract",
        ],
        "reconcile_requested_quota_action_selection",
    ),
    (
        "loopx.extensions.lark.goal_topic_edit",
        [
            "loopx.agent_registry",
            "loopx.global_registry",
            "loopx.history",
            "loopx.registry",
            "loopx.control_plane.goals.configure_goal_service",
            "loopx.extensions.lark.goal_channel_contracts",
            "loopx.extensions.lark.goal_channel_targets",
        ],
        "resolve_existing_goal_topic",
    ),
]


def test_owner_quota_topic_modules_defer_heavy_imports() -> None:
    for module_name, forbidden, attr_name in CASES:
        probe = f"""
import importlib, json, sys
mod = importlib.import_module({module_name!r})
print(json.dumps({{
    "callable": callable(getattr(mod, {attr_name!r})),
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
        assert data["loopx_mods"] <= 15, f"{module_name} loaded {data['loopx_mods']} loopx modules"


def test_owner_quota_topic_lazy_getattr_exports_resolve() -> None:
    from loopx.cli_commands import quota_action_selection
    from loopx.extensions.lark import goal_topic_edit, owner_attention

    assert callable(owner_attention.list_goal_todos)
    assert callable(quota_action_selection.find_heartbeat_receipt)
    assert callable(goal_topic_edit.binding_for_goal)
