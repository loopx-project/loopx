from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]

CASES = [
    (
        "loopx.hosts.dsh.native_operation",
        [
            "loopx.hosts.dsh.operation_connection",
            "loopx.control_plane.goals.first_party_host_admission",
            "loopx.control_plane.turn_driver.managed_operation_host",
            "loopx.control_plane.turn_driver.codex_sessions",
            "loopx.control_plane.turn_driver.operation_requests",
        ],
        "NativeDshOperationHost",
        120,
    ),
    (
        "loopx.chat.todo_creation",
        [
            "loopx.control_plane.collaboration.action_store",
            "loopx.chat.todo_action_create",
            "loopx.chat.todo_source",
        ],
        "ChatTodoCreationMixin",
        270,
    ),
    (
        "loopx.extensions.lark.private_steward_triage",
        [
            "loopx.capabilities.native_chat.steward_triage",
            "loopx.chat.store",
            "loopx.file_lock",
            "loopx.extensions.lark.card_callback",
            "loopx.extensions.lark.goal_channel_transport",
            "loopx.extensions.lark.ts_bridge",
            "loopx.extensions.lark.private_ingress",
        ],
        "capture_callback",
        15,
    ),
]


def test_dsh_todo_triage_modules_defer_heavy_imports() -> None:
    for module_name, forbidden, attr_name, max_mods in CASES:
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
        assert data["loopx_mods"] <= max_mods, f"{module_name} loaded {data['loopx_mods']} loopx modules"


def test_dsh_todo_triage_lazy_getattr_exports_resolve() -> None:
    from loopx.chat import todo_creation
    from loopx.extensions.lark import private_steward_triage
    from loopx.hosts.dsh import native_operation

    assert callable(native_operation.build_sdk_config)
    assert hasattr(native_operation.operations, "operation_tool_handler")
    assert callable(todo_creation.add_goal_todo)
    assert callable(private_steward_triage.verify_callback_card)
