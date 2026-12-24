from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]

CASES = [
    (
        "loopx.control_plane.collaboration.peer_host_route",
        [
            "loopx.agent_registry",
            "loopx.codex_app_thread_activity",
            "loopx.registry",
            "loopx.thread_agent_binding",
            "loopx.control_plane.collaboration.managed_peer_sessions",
        ],
        "resolve_peer_host_route",
        25,
    ),
    (
        "loopx.control_plane.agents.execution_facts",
        [
            "loopx.file_lock",
            "loopx.control_plane.collaboration.inbox",
            "loopx.control_plane.coordination.local_authority",
            "loopx.control_plane.turn_driver.lane_fence",
            "loopx.control_plane.work_items.task_lease",
            "loopx.control_plane.agents.management_projection",
        ],
        "collect_agent_execution_facts",
        15,
    ),
    (
        "loopx.control_plane.quota.slot_preview_workspace",
        [
            "loopx.control_plane.agents.workspace_guard",
            "loopx.control_plane.todos.contract",
            "loopx.control_plane.quota.ledger_readback",
            "loopx.control_plane.quota.settlement_workspace_causality",
            "loopx.control_plane.quota.slot_preview_settlement",
        ],
        "evaluate_delivery_workspace_preview",
        25,
    ),
]


def test_cp_peer_exec_slot_modules_defer_heavy_imports() -> None:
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


def test_cp_peer_exec_slot_lazy_getattr_exports_resolve() -> None:
    from loopx.control_plane.agents import execution_facts
    from loopx.control_plane.collaboration import peer_host_route
    from loopx.control_plane.quota import slot_preview_workspace

    assert callable(peer_host_route.find_registry_goal)
    assert isinstance(execution_facts._LANE_PRECEDENCE, tuple)
    assert callable(execution_facts.turn_lane_liveness)
    assert hasattr(slot_preview_workspace._ts_slot_preview_runtime, "effect_runtime_result")


def test_cp_peer_exec_slot_public_signatures_resolve_type_hints_at_runtime() -> None:
    probe = """
import json, typing
from loopx.control_plane.collaboration.peer_host_route import resolve_peer_host_route
from loopx.control_plane.quota.slot_preview_workspace import evaluate_delivery_workspace_preview

peer_hints = typing.get_type_hints(resolve_peer_host_route)
slot_hints = typing.get_type_hints(evaluate_delivery_workspace_preview)
print(json.dumps({
    "peer_count": len(peer_hints),
    "slot_count": len(slot_hints),
    "peer_has_observers": "observers" in peer_hints,
    "slot_has_identity": "settlement_identity" in slot_hints,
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
    assert data["peer_count"] == 9
    assert data["slot_count"] == 12
    assert data["peer_has_observers"] is True
    assert data["slot_has_identity"] is True
