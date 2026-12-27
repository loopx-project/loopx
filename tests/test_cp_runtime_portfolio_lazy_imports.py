from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]

CASES = [
    (
        "loopx.control_plane.runtime.status_projection_cache",
        [
            "loopx.history",
            "loopx.paths",
            "loopx.control_plane.effect_runtime",
            "loopx.control_plane.projection_envelope_facts",
            "loopx.control_plane.todos.contract",
        ],
        "load_status_projection_cache",
    ),
    (
        "loopx.control_plane.runtime.runtime_projection_writer",
        [
            "loopx.file_lock",
            "loopx.history",
            "loopx.control_plane.runtime.run_artifacts",
            "loopx.control_plane.runtime.run_index_duplicates",
        ],
        "has_complete_runtime_projection",
    ),
    (
        "loopx.control_plane.work_items.action_portfolio",
        [
            "loopx.control_plane.effect_runtime",
            "loopx.control_plane.goals.goal_vision_policy",
            "loopx.control_plane.todos.contract",
            "loopx.control_plane.work_items.planning_inventory",
        ],
        "build_quota_planning_packet",
    ),
]


def test_runtime_and_portfolio_modules_defer_heavy_imports() -> None:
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
        assert data["loopx_mods"] <= 15, f"{module_name} loaded {data['loopx_mods']} loopx modules"


def test_runtime_and_portfolio_lazy_getattr_exports_resolve() -> None:
    from loopx.control_plane.runtime import runtime_projection_writer, status_projection_cache
    from loopx.control_plane.work_items import action_portfolio

    assert callable(status_projection_cache.load_registry)
    assert callable(runtime_projection_writer.exclusive_run_index_lock)
    assert callable(action_portfolio.effect_runtime_result)
