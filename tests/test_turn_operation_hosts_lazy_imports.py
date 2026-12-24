from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]

CASES = [
    (
        "loopx.control_plane.turn_driver.codex_operation_host",
        [
            "loopx.chat.agent",
            "loopx.extensions.codex_native_child",
            "loopx.hosts.codex_capabilities",
            "loopx.control_plane.turn_driver.managed_operation_host",
            "loopx.control_plane.turn_driver.codex_cli",
            "loopx.control_plane.turn_driver.codex_sessions",
        ],
        "run_codex_operation_host",
        65,
    ),
    (
        "loopx.control_plane.turn_driver.managed_operation_host",
        [
            "loopx.chat.actions",
            "loopx.control_plane.collaboration.action_store",
            "loopx.control_plane.collaboration.goal_instance_scope",
            "loopx.control_plane.collaboration.operation_delivery_journal",
            "loopx.control_plane.collaboration.operation_handoff",
            "loopx.control_plane.collaboration.operation_wake",
        ],
        "operation_tool_handler",
        65,
    ),
]


def test_turn_operation_hosts_defer_chat_and_collaboration_imports() -> None:
    for module_name, forbidden, fn_name, max_mods in CASES:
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
        assert data["loopx_mods"] <= max_mods, f"{module_name} loaded {data['loopx_mods']} loopx modules"


def test_turn_operation_hosts_lazy_getattr_exports_resolve() -> None:
    from loopx.control_plane.turn_driver import codex_operation_host, managed_operation_host

    assert hasattr(codex_operation_host.CodexChatAgentSession, "start")
    assert callable(managed_operation_host.ChatActionService)


def test_turn_operation_hosts_public_signatures_resolve_type_hints() -> None:
    probe = """
import json, typing
from loopx.control_plane.goals.first_party_host_admission import FirstPartyHostGoalAdmission
from loopx.control_plane.turn_driver.codex_operation_host import run_codex_operation_host
from loopx.control_plane.turn_driver.managed_operation_host import operation_tool_handler
from loopx.control_plane.turn_driver.operation_requests import BoundOperationRequest

codex_hints = typing.get_type_hints(run_codex_operation_host)
managed_hints = typing.get_type_hints(operation_tool_handler)
print(json.dumps({
    "codex_count": len(codex_hints),
    "managed_count": len(managed_hints),
    "codex_admission_ok": FirstPartyHostGoalAdmission in getattr(codex_hints["goal_admission"], "__args__", ()),
    "managed_admission_ok": FirstPartyHostGoalAdmission in getattr(managed_hints["goal_admission"], "__args__", ()),
    "managed_request_ok": BoundOperationRequest in getattr(managed_hints["frozen_request"], "__args__", ()),
}))
"""
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=True,
    )
    data = json.loads(proc.stdout.strip().splitlines()[-1])
    assert data["codex_count"] > 0 and data["managed_count"] > 0
    assert data["codex_admission_ok"] is True
    assert data["managed_admission_ok"] is True
    assert data["managed_request_ok"] is True
