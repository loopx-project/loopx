from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]

CASES = [
    (
        "loopx.control_plane.goals.start_goal_todo_delta",
        [
            "loopx.control_plane.coordination.local_authority",
            "loopx.history",
            "loopx.paths",
            "loopx.project_prompt",
            "loopx.registry",
            "loopx.control_plane.goals.acceptance",
        ],
        "todo_authoring_steps",
    ),
    (
        "loopx.control_plane.quota.spend_commit",
        [
            "loopx.file_lock",
            "loopx.control_plane.coordination.shadow_management",
            "loopx.control_plane.effect_runtime",
            "loopx.control_plane.quota.accounting_admission",
            "loopx.control_plane.quota.decision_summary",
            "loopx.control_plane.quota.spend_sources",
        ],
        "build_quota_slot_spend_event",
    ),
    (
        "loopx.control_plane.goals.goal_amendment_runtime",
        [
            "loopx.agent_registry",
            "loopx.control_plane.projects.registry_codec",
            "loopx.control_plane.quota.accounting_admission",
            "loopx.control_plane.coordination.local_authority",
            "loopx.control_plane.effect_runtime",
            "loopx.control_plane.status.autonomous_replan_projection",
        ],
        "execute_goal_amendment",
    ),
]


def test_goals_and_spend_commit_modules_defer_heavy_imports() -> None:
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


def test_goals_and_spend_commit_lazy_getattr_and_monkeypatch(monkeypatch) -> None:
    from loopx.control_plane.goals import goal_amendment_runtime, start_goal_todo_delta
    from loopx.control_plane.quota import spend_commit

    assert callable(start_goal_todo_delta.load_registry)
    assert callable(spend_commit.effect_runtime_result)
    assert callable(goal_amendment_runtime.effect_runtime_result)

    sentinel = object()
    monkeypatch.setattr(spend_commit, "effect_runtime_result", sentinel)
    assert spend_commit._resolve("effect_runtime_result") is sentinel
    monkeypatch.setattr(goal_amendment_runtime, "now_utc_iso", sentinel)
    assert goal_amendment_runtime._resolve("now_utc_iso") is sentinel
