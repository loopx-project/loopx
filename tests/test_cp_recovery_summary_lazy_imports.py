from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]

CASES = [
    (
        "loopx.control_plane.turn_driver.host_recovery",
        [
            "loopx.file_lock",
            "loopx.control_plane.quota.turn_envelope",
            "loopx.control_plane.goals.first_party_host_admission",
            "loopx.control_plane.turn_driver.recovery",
            "loopx.control_plane.turn_driver.host_process_transport",
        ],
        "prepare_host_invocation",
    ),
    (
        "loopx.control_plane.quota.decision_summary",
        [
            "loopx.state_projection",
            "loopx.control_plane.goals.contract_health",
            "loopx.control_plane.goals.goal_frontier",
            "loopx.control_plane.effect_runtime",
            "loopx.control_plane.work_items.work_lane",
        ],
        "quota_plan_items",
    ),
    (
        "loopx.control_plane.turn_driver.codex_role_continuity",
        [
            "loopx.codex_app_thread_activity",
            "loopx.hosts.codex_rollout_file",
            "loopx.registry",
            "loopx.control_plane.effect_runtime",
            "loopx.control_plane.projects.registry_codec",
            "loopx.control_plane.turn_driver.driver",
        ],
        "resolve_role_predecessor",
    ),
]


def test_recovery_summary_and_continuity_modules_defer_heavy_imports() -> None:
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


def test_recovery_summary_and_continuity_lazy_getattr_exports_resolve() -> None:
    from loopx.control_plane.quota import decision_summary
    from loopx.control_plane.turn_driver import codex_role_continuity, host_recovery

    assert callable(host_recovery.write_bytes_atomic)
    assert callable(decision_summary.effect_runtime_result)
    assert callable(codex_role_continuity.effect_runtime_result)
