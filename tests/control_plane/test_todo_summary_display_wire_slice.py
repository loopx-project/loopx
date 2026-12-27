from __future__ import annotations

from loopx.control_plane import effect_runtime
from loopx.control_plane.todos import summary_item


def test_todo_summary_display_slices_source_to_declared_keys(monkeypatch) -> None:
    captured: list[dict[str, object]] = []

    def fake_rpc(method: str, params: dict[str, object], **kwargs):
        assert method == "todo.context.page"
        captured.append(params)
        if "summary_display_views" in params:
            return {"summary": [], "planning": [], "terminal": []}
        return {"items": []}

    monkeypatch.setattr(effect_runtime, "effect_runtime_result", fake_rpc)

    bloated = {
        "goal_acceptance_contract": {"criteria": ["x" * 4096]},
        "todo_succession_warning": {"items": ["y" * 4096]},
        "completed_without_successor_items": [{"todo_id": "todo_done", "text": "done"}],
        "recent_completed_advancement_items": [{"todo_id": "todo_recent", "text": "recent"}],
        "claim_scope": {"agent_id": "agent-a"},
        "claimed_by_others_items": [{"todo_id": "todo_other", "text": "other"}],
        "executable_backlog_items": [{"todo_id": "todo_exec", "text": "exec"}],
        "first_open_items": [{"todo_id": "todo_open", "text": "open task"}],
        "deferred_items": [{"todo_id": "todo_def", "text": "deferred task"}],
        "empty_list": [],
        "items": [],
    }

    summary_item.todo_summary_source_items(bloated)
    summary_item.todo_planning_source_items(bloated, include_terminal=True)
    summary_item.todo_source_display_views(bloated)

    assert len(captured) == 3
    forbidden = {
        "goal_acceptance_contract",
        "todo_succession_warning",
        "completed_without_successor_items",
        "recent_completed_advancement_items",
        "claim_scope",
        "claimed_by_others_items",
        "executable_backlog_items",
    }
    summary_record = captured[0]["summary_display"]["source"]["record"]
    assert set(summary_record.keys()) == {"first_open_items"}
    assert forbidden.isdisjoint(summary_record.keys())

    planning_record = captured[1]["summary_display"]["source"]["record"]
    assert set(planning_record.keys()) == {"deferred_items"}
    assert forbidden.isdisjoint(planning_record.keys())

    views_record = captured[2]["summary_display_views"]["source"]["record"]
    assert set(views_record.keys()) == {"first_open_items", "deferred_items"}
    assert forbidden.isdisjoint(views_record.keys())
