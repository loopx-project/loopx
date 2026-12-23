from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]

CASES = [
    (
        "loopx.capabilities.issue_fix.pr_monitor_materialization",
        [
            "loopx.control_plane.effect_runtime",
            "loopx.control_plane.coordination.local_authority",
            "loopx.control_plane.todos.mutation_api",
            "loopx.control_plane.todos.list_readback",
            "loopx.control_plane.work_items.task_lease",
        ],
        "materialize_issue_fix_grouped_monitors",
    ),
    (
        "loopx.capabilities.periodic_report.runtime_hooks",
        [
            "loopx.history",
            "loopx.paths",
            "loopx.registry",
            "loopx.control_plane.capability_hooks",
            "loopx.capabilities.periodic_report.goal_configuration",
            "loopx.capabilities.periodic_report.machine_defaults",
        ],
        "periodic_report_cadence_hooks",
    ),
    (
        "loopx.capabilities.turn_context",
        [
            "loopx.control_plane.capability_hooks",
            "loopx.control_plane.turn_driver.post_settlement",
            "loopx.control_plane.runtime.status_projection_cache",
            "loopx.capabilities.anti_entropy.turn_context",
            "loopx.capabilities.context_strategy",
            "loopx.capabilities.reward_memory.turn_hooks",
        ],
        "attach_turn_context",
    ),
]


def test_cap_prmon_rh_tc_modules_defer_heavy_imports() -> None:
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


def test_cap_prmon_rh_tc_lazy_getattr_exports_resolve() -> None:
    from loopx.capabilities import turn_context
    from loopx.capabilities.issue_fix import pr_monitor_materialization
    from loopx.capabilities.periodic_report import runtime_hooks

    assert callable(pr_monitor_materialization.add_goal_todo)
    assert callable(runtime_hooks.read_periodic_report_machine_defaults)
    assert callable(turn_context.dispatch_turn_context_hooks)
