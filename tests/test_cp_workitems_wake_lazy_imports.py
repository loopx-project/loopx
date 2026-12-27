from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]

CASES = [
    (
        "loopx.control_plane.work_items.team_plan_adapter",
        [
            "loopx.agent_registry",
            "loopx.history",
            "loopx.file_lock",
            "loopx.registry",
            "loopx.state_refresh",
            "loopx.control_plane.effect_runtime",
            "loopx.control_plane.todos.provider_projection",
        ],
        "apply_team_plan",
    ),
    (
        "loopx.control_plane.collaboration.operation_wake",
        [
            "loopx.control_plane.collaboration.action_store",
            "loopx.control_plane.turn_driver.codex_cli",
            "loopx.control_plane.turn_driver.host_binding",
            "loopx.control_plane.operator_provider",
        ],
        "dispatch_confirmed_operation_wake",
    ),
    (
        "loopx.control_plane.work_items.context_readback",
        [
            "loopx.history",
            "loopx.control_plane.effect_runtime",
            "loopx.control_plane.goals.acceptance",
            "loopx.control_plane.goals.state_resolution",
            "loopx.control_plane.todos.list_readback",
        ],
        "attach_work_context",
    ),
]


def test_workitems_and_operation_wake_modules_defer_heavy_imports() -> None:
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
        assert data["loopx_mods"] <= 20, f"{module_name} loaded {data['loopx_mods']} loopx modules"


def test_workitems_and_operation_wake_lazy_getattr_and_monkeypatch(monkeypatch) -> None:
    from loopx.control_plane.collaboration import operation_wake
    from loopx.control_plane.work_items import context_readback, team_plan_adapter

    assert callable(team_plan_adapter.effect_runtime_result)
    assert callable(operation_wake.ChatActionStore)
    assert callable(context_readback.effect_runtime_result)

    sentinel = object()
    monkeypatch.setattr(team_plan_adapter, "effect_runtime_result", sentinel)
    assert team_plan_adapter._resolve("effect_runtime_result") is sentinel
    monkeypatch.setattr(context_readback, "effect_runtime_result", sentinel)
    assert context_readback._resolve("effect_runtime_result") is sentinel
