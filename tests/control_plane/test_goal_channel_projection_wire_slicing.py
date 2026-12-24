from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import loopx.control_plane.goals.goal_channel_projection as projection


def test_project_status_item_shrinks_bloat_while_preserving_raw_key_and_private_signals(
    tmp_path: Path,
) -> None:
    bloated_status_item: dict[str, Any] = {
        "display_name": "Demo Goal",
        "domain": "engineering",
        "status": "active",
        "waiting_on": "codex",
        "recommended_action": "Run bounded verifier",
        "agent_todos": {
            "goal_acceptance_contract": {"blob": "x" * 20000},
            "claimed_open_items": [
                {"todo_id": f"todo_{idx}", "text": "y" * 500} for idx in range(40)
            ],
            "secret_debug_blob": "z" * 4000,
        },
        "user_todos": {
            "items": [{"todo_id": f"u_{idx}", "text": "w" * 500} for idx in range(20)],
            "nested_private": "/" + "private/demo/notes.md",
        },
        "project_asset": {
            "display_name": "Demo Goal",
            "next_action": "Continue verification",
            "agent_todos": {
                "first_open_items": [
                    {"todo_id": "todo_1", "title": "Run smoke checks", "status": "open", "priority": "P1"}
                ],
                "backlog_items": [
                    {"todo_id": f"b_{idx}", "text": "q" * 500} for idx in range(30)
                ],
                "goal_acceptance_contract": {"blob": "r" * 15000},
            },
            "user_todos": {
                "first_open_items": [
                    {"todo_id": "u_1", "title": "Approve release", "status": "open", "task_class": "user_gate"}
                ],
                "items": [{"todo_id": f"u_extra_{idx}", "text": "p" * 500} for idx in range(20)],
            },
        },
    }

    raw_size = len(json.dumps(bloated_status_item))
    sliced = projection._project_status_item(bloated_status_item)
    sliced_size = len(json.dumps(sliced))
    assert sliced_size < raw_size // 5, (raw_size, sliced_size)

    direct = projection._call_policy(
        "build_goal_channel_projection",
        goal_id="demo-goal",
        status_item=bloated_status_item,
        status_payload={},
        quota_payload={},
        run_history_goal={},
        review_packet={},
        artifacts=[],
        active_leases=[],
        generated_at="2026-12-21T00:00:00Z",
        observation={"status": "loaded", "entries": []},
        coordination_authority={},
    )
    projected = projection.build_goal_channel_projection(
        goal_id="demo-goal",
        status_item=bloated_status_item,
        generated_at="2026-12-21T00:00:00Z",
        runtime_root=tmp_path,
    )
    assert isinstance(direct, dict)
    assert projected["display_name"] == direct["display_name"]
    assert projected["agent_todos"] == direct["agent_todos"]
    assert projected["user_todos"] == direct["user_todos"]
    assert projected["open_gates"] == direct["open_gates"]
    direct_raw_warnings = [
        w for w in direct.get("source_warnings", []) if w.get("kind") == "raw_or_private_material_omitted"
    ]
    proj_raw_warnings = [
        w for w in projected.get("source_warnings", []) if w.get("kind") == "raw_or_private_material_omitted"
    ]
    assert proj_raw_warnings == direct_raw_warnings
    assert len(proj_raw_warnings) == 1
    assert "secret_debug_blob" in proj_raw_warnings[0]["key_names"]
    assert "nested_private" in proj_raw_warnings[0]["key_names"]


@pytest.mark.parametrize(
    ("user_todos_payload", "expected_title"),
    [
        (
            {
                "open_count": 1,
                "first_open_items": (
                    {"title": "Approve release", "status": "open", "task_class": "user_gate"},
                ),
            },
            "Approve release",
        ),
        (
            {
                "open_count": 1,
                "first_open_items": [
                    {"title": "Approve release", "status": "open", "task_class": "user_gate"},
                ],
            },
            "Approve release",
        ),
        (
            {
                "open_count": 2,
                "first_open_items": (
                    {"title": "Approve release", "status": "open", "task_class": "user_gate"},
                ),
                "items": [
                    {"title": "Secondary fallback", "status": "open", "task_class": "user_action"},
                ],
            },
            "Approve release",
        ),
        (
            {
                "open_count": 1,
                "first_open_items": (),
                "items": (
                    {"title": "Fallback gate", "status": "open", "task_class": "user_gate"},
                ),
            },
            "Fallback gate",
        ),
    ],
)
def test_goal_channel_projection_preserves_tuple_backed_user_gates(
    tmp_path: Path,
    user_todos_payload: dict[str, object],
    expected_title: str,
) -> None:
    status_item = {
        "display_name": "Release Goal",
        "status": "blocked",
        "waiting_on": "user",
        "project_asset": {"user_todos": user_todos_payload},
    }
    projected = projection.build_goal_channel_projection(
        goal_id="demo-goal",
        status_item=status_item,
        generated_at="2026-12-21T00:00:00Z",
        runtime_root=tmp_path,
    )
    user_todos = projected["user_todos"]
    assert isinstance(user_todos, list) and len(user_todos) == 1
    assert user_todos[0]["title"] == expected_title
    assert user_todos[0]["status"] == "open"
    assert user_todos[0]["task_class"] == "user_gate"
    assert projected["decision_frame"]["user_action_required"] is True
