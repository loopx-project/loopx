from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]

CASES = [
    (
        "loopx.control_plane.quota.settlement_precedence",
        [
            "loopx.control_plane.agents.agent_scope",
            "loopx.control_plane.scheduler.external_evidence_observation",
            "loopx.control_plane.todos.quota_summary",
            "loopx.control_plane.work_items.execution_obligation",
            "loopx.control_plane.quota.selected_todo_projection",
            "loopx.control_plane.quota.stall_repair",
        ],
        "apply_settled_monitor_precedence",
        15,
    ),
    (
        "loopx.control_plane.goals.task_planning",
        [
            "loopx.agent_registry",
            "loopx.execution_profile",
            "loopx.history",
            "loopx.registry",
            "loopx.control_plane.todos.list_readback",
            "loopx.control_plane.goals.acceptance",
            "loopx.control_plane.goals.start_goal_todo_delta",
        ],
        "build_task_planning_packet",
        15,
    ),
    (
        "loopx.control_plane.todos.active_state_todos",
        [
            "loopx.control_plane.goals.active_state_metadata",
            "loopx.materials",
            "loopx.control_plane.todos.succession_warning",
            "loopx.control_plane.work_items.recommendation_source_io",
        ],
        "active_state_todo_fields",
        45,
    ),
]


def test_control_plane_core_modules_defer_heavy_imports() -> None:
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


def test_control_plane_core_lazy_getattr_exports_resolve() -> None:
    from loopx.control_plane.goals import task_planning
    from loopx.control_plane.quota import settlement_precedence
    from loopx.control_plane.todos import active_state_todos

    assert callable(settlement_precedence.selected_todo_projection)
    assert callable(task_planning.inspect_goal_acceptance)
    assert callable(active_state_todos.read_canonical_todos_if_promoted)


def test_active_state_todo_fields_resolves_canonical_type_hints_at_runtime() -> None:
    probe = """
import json, typing
from loopx.control_plane.coordination.local_authority import CanonicalTodoSnapshot
from loopx.control_plane.todos.active_state_todos import active_state_todo_fields
from loopx.control_plane.work_items.recommendation_source_io import RecommendationHistory

hints = typing.get_type_hints(active_state_todo_fields)
print(json.dumps({
    "count": len(hints),
    "snapshot_ok": CanonicalTodoSnapshot in getattr(hints["todo_snapshot"], "__args__", ()),
    "history_ok": RecommendationHistory in getattr(hints["recommendation_history"], "__args__", ()),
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
    assert data["count"] > 0
    assert data["snapshot_ok"] is True
    assert data["history_ok"] is True
