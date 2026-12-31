from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]

FORBIDDEN_MODULES = [
    "loopx.chat.actions",
    "loopx.control_plane.collaboration.action_store",
    "loopx.control_plane.collaboration.operation_delivery_journal",
    "loopx.control_plane.effect_runtime",
    "loopx.extensions.lark.goal_channel",
    "loopx.extensions.lark.goal_channel_contracts",
    "loopx.extensions.lark.goal_channel_message_delivery",
    "loopx.extensions.lark.goal_channel_operation",
]


def test_goal_channel_operation_defers_chat_and_lark_imports() -> None:
    probe = f"""
import argparse, json, sys
from loopx.cli_commands import goal_channel_operation

parser = argparse.ArgumentParser(prog="loopx", add_help=False)
subparsers = parser.add_subparsers(dest="command")
goal_channel_operation.register_goal_channel_operation_commands(
    subparsers,
    lambda p: None,
    lambda p: None,
)
forbidden = {FORBIDDEN_MODULES!r}
print(json.dumps({{
    "leaked": [mod for mod in forbidden if mod in sys.modules],
    "loopx_mods": len([mod for mod in sys.modules if mod.startswith("loopx.")]),
    "callable": callable(goal_channel_operation.run_goal_channel_operation),
    "exports_in_dir": all(name in dir(goal_channel_operation) for name in (
        "ChatActionService",
        "ChatActionStore",
        "deliver_goal_channel_operation_card",
    )),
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
    assert data["leaked"] == [], f"goal_channel_operation eagerly loaded {data['leaked']}"
    assert data["loopx_mods"] <= 10, f"expected <=10 loopx modules, got {data['loopx_mods']}"
    assert data["exports_in_dir"] is True


def test_goal_channel_operation_lazy_getattr_exports_resolve() -> None:
    from loopx.cli_commands import goal_channel_operation

    assert callable(goal_channel_operation.deliver_goal_channel_operation_card)
    assert callable(goal_channel_operation.operation_packet)
