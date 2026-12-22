from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]

CASES = [
    (
        "loopx.capabilities.native_chat.managed_route",
        [
            "loopx.control_plane.effect_program",
            "loopx.control_plane.turn_driver.journal_store",
            "loopx.control_plane.turn_driver.loop_controller",
            "loopx.control_plane.turn_driver.replan_successor",
            "loopx.capabilities.native_chat.managed_history",
            "loopx.capabilities.native_chat.managed_retry",
            "loopx.capabilities.native_chat.steward_commands",
        ],
        "persisted_revisions",
    ),
    (
        "loopx.extensions.lark.return_files",
        [
            "loopx.file_lock",
            "loopx.chat.attachments",
            "loopx.extensions.ts_runtime",
            "loopx.extensions.lark.cli_resolution",
            "loopx.extensions.lark.inbox_reply",
            "loopx.extensions.lark.post_delivery",
            "loopx.control_plane.collaboration.inbox",
        ],
        "uploaded_result_files",
    ),
    (
        "loopx.cli_commands.support_control_supervisor",
        [
            "loopx.agent_registry",
            "loopx.history",
            "loopx.paths",
            "loopx.rollout_event_log",
            "loopx.status",
            "loopx.control_plane.agents.execution_facts",
            "loopx.control_plane.agents.supervisor",
        ],
        "handle_supervisor_control_command",
    ),
]


def test_route_files_and_supervisor_cli_defer_heavy_imports() -> None:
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


def test_route_files_and_supervisor_cli_lazy_getattr_exports_resolve() -> None:
    from loopx.capabilities.native_chat import managed_route
    from loopx.cli_commands import support_control_supervisor
    from loopx.extensions.lark import return_files

    assert isinstance(managed_route._LAST, str)
    assert callable(managed_route.managed_history)
    assert callable(return_files.attachment_reply)
    assert callable(support_control_supervisor.collect_status)
