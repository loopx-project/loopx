from __future__ import annotations

from typing import Any

import loopx.control_plane.todos.summary_item as summary_item


def _bloated_todo_summary() -> dict[str, Any]:
    return {
        "goal_acceptance_contract": {"blob": "x" * 20000},
        "todo_succession_warning": {"blob": "y" * 10000},
        "completed_without_successor_items": [{"todo_id": "todo_done", "text": "z" * 5000}],
        "recent_completed_advancement_items": [{"todo_id": "todo_recent", "text": "w" * 5000}],
        "claim_scope": {"agent_id": "agent-a", "blob": "q" * 5000},
        "claimed_open_items": [
            {"todo_id": "todo_open_1", "text": "Deliver verified smoke suite", "status": "open", "done": False}
        ],
        "deferred_items": [
            {"todo_id": "todo_def_1", "text": "Resume after benchmark window", "status": "deferred", "done": False}
        ],
        "monitor_open_items": [
            {"todo_id": "todo_mon_1", "text": "Watch release checks", "status": "open", "done": False}
        ],
    }


def test_todo_planning_and_summary_source_items_slice_wire_sources(monkeypatch) -> None:
    captured: list[dict[str, Any]] = []

    def fake_project(request: dict[str, Any]) -> list[dict[str, Any]]:
        captured.append(request)
        return []

    monkeypatch.setattr(summary_item, "_project", fake_project)
    summary = _bloated_todo_summary()

    summary_item.todo_planning_source_items(summary, include_terminal=False)
    summary_item.todo_summary_source_items(summary)

    assert len(captured) == 2
    planning_record = captured[0]["source"]["record"]
    assert set(planning_record.keys()) == {"deferred_items", "monitor_open_items"}
    assert "goal_acceptance_contract" not in planning_record
    assert "claimed_open_items" not in planning_record

    summary_record = captured[1]["source"]["record"]
    assert set(summary_record.keys()) == {"claimed_open_items", "monitor_open_items"}
    assert "goal_acceptance_contract" not in summary_record
    assert "deferred_items" not in summary_record


def test_todo_source_display_views_strips_unconsumed_bloat_and_preserves_live_parity() -> None:
    summary = _bloated_todo_summary()
    views = summary_item.todo_source_display_views(summary)
    assert {row.get("todo_id") for row in views["summary"]} == {"todo_open_1", "todo_mon_1"}
    assert {row.get("todo_id") for row in views["planning"]} == {"todo_def_1", "todo_mon_1"}
    assert {row.get("todo_id") for row in views["terminal"]} == {"todo_def_1", "todo_mon_1"}
