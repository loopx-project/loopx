from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from loopx.control_plane.runtime.public_safety import public_safe_compact_text
from loopx.control_plane.todos import todo_index


def test_build_todo_index_projects_handoff_context_only_for_surviving_rows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured_counts: list[int] = []
    orig_project = todo_index.project_handoff_context

    def spy_project(sources: list[dict[str, Any]], *, index_labels: Any = None) -> list[dict[str, Any]]:
        captured_counts.append(len(sources))
        return orig_project(sources, index_labels=index_labels)

    monkeypatch.setattr(todo_index, "project_handoff_context", spy_project)

    queue = {
        "items": [
            {
                "goal_id": "goal-alpha",
                "todo_source": "sqlite_v0",
                "agent_todos": {
                    "items": [
                        {
                            "todo_id": "todo_000000000000000000000001",
                            "role": "agent",
                            "status": "open",
                            "done": False,
                            "index": 0,
                            "title": "Active task",
                            "text": "[P1] Active task",
                            "claimed_by": "agent-a",
                        }
                    ]
                },
            }
        ]
    }
    history = {"goals": [{"id": "goal-alpha"}]}
    events = [
        # 5 events referencing the already-indexed status row (should NOT enter project_handoff_context)
        *[
            {
                "goal_id": "goal-alpha",
                "todo_id": "todo_000000000000000000000001",
                "event_kind": f"todo_update_{i}",
                "status": "open",
                "recorded_at": f"2026-12-20T01:0{i}:00Z",
                "summary": f"update {i}",
            }
            for i in range(5)
        ],
        # 3 events for one event-only todo (only the first inserted row enters project_handoff_context)
        {
            "goal_id": "goal-alpha",
            "todo_id": "todo_000000000000000000000002",
            "event_kind": "todo_add",
            "status": "open",
            "recorded_at": "2026-12-20T02:00:00Z",
            "summary": "added",
            "handoff": {"summary": "initial handoff"},
        },
        {
            "goal_id": "goal-alpha",
            "todo_id": "todo_000000000000000000000002",
            "event_kind": "todo_claim",
            "status": "open",
            "recorded_at": "2026-12-20T02:01:00Z",
            "agent_id": "agent-b",
            "summary": "claimed",
        },
        {
            "goal_id": "goal-alpha",
            "todo_id": "todo_000000000000000000000002",
            "event_kind": "todo_complete",
            "status": "done",
            "recorded_at": "2026-12-20T02:02:00Z",
            "agent_id": "agent-b",
            "summary": "completed",
        },
    ]

    result = todo_index.build_todo_index(
        queue=queue,
        history=history,
        runtime_root=tmp_path,
        public_safe_compact_text=public_safe_compact_text,
        events_for_goal=lambda _gid, *, limit: events[:limit],
    )

    # Only 2 surviving rows (1 status row + 1 newly inserted event-only row), not 1 + 8 = 9.
    assert captured_counts == [2]
    assert result["total_count"] == 2
    assert result["rollout_event_count"] == 8
    by_id = {row["todo_id"]: row for row in result["items"]}
    assert by_id["todo_000000000000000000000001"]["event_count"] == 5
    assert by_id["todo_000000000000000000000002"]["event_count"] == 3
    assert by_id["todo_000000000000000000000002"]["done"] is True
    assert by_id["todo_000000000000000000000002"]["agent_id"] == "agent-b"
    assert by_id["todo_000000000000000000000002"]["event_kinds"] == [
        "todo_add",
        "todo_claim",
        "todo_complete",
    ]
    assert "handoff_note" in by_id["todo_000000000000000000000002"]


def test_status_index_labels_avoids_redundant_title_compaction() -> None:
    calls: list[object] = []

    def spy_compact(value: object, *, limit: int) -> str:
        calls.append((value, limit))
        return str(value or "").strip()[:limit]

    labels = todo_index._status_index_labels(
        goal_id="g1",
        role="agent",
        todo={"title": "Clean title", "text": "[P1] Clean title"},
        source="attention_queue",
        public_safe_compact_text=spy_compact,
    )
    assert labels is not None
    assert labels["title"] == "Clean title"
    assert labels["text"] == "Clean title"
    assert len(calls) == 1
