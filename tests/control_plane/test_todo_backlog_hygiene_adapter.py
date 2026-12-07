"""Tests for the thin Python adapter over loopx/control_plane/todos/backlog_hygiene.ts."""

from __future__ import annotations

import pytest

from loopx.control_plane.todos.backlog_hygiene_adapter import (
    TodoBacklogHygieneTransportError,
    triage_todo_backlog_hygiene,
)


def test_triage_todo_backlog_hygiene_adapter_roundtrip() -> None:
    report = triage_todo_backlog_hygiene(
        [
            {
                "todo_id": "todo_zombie_a",
                "status": "blocked",
                "claimed_by": None,
                "reason": "",
            },
            {
                "todo_id": "todo_overdue_b",
                "status": "deferred",
                "claimed_by": "agent-other",
                "resume_when": "resume_at:2026-11-20T00:00:00Z",
                "resume_ready": True,
            },
            {
                "todo_id": "todo_healthy_c",
                "status": "deferred",
                "claimed_by": "agent-self",
                "resume_when": "resume_at:2026-12-20T00:00:00Z",
                "resume_ready": False,
            },
        ],
        observed_at="2026-12-07T10:00:00Z",
        agent_id="agent-self",
    )

    assert report["schema_version"] == "todo_backlog_hygiene_v0"
    assert report["totals"]["blocked_count"] == 1
    assert report["totals"]["deferred_count"] == 2
    assert report["totals"]["healthy_waiting_count"] == 1
    assert report["totals"]["high_severity_count"] == 2
    assert report["totals"]["requires_replan_triage"] is True
    assert len(report["summary_digest"]) == 64


def test_triage_todo_backlog_hygiene_adapter_rejects_invalid_timestamp() -> None:
    with pytest.raises(TodoBacklogHygieneTransportError, match="observed_at"):
        triage_todo_backlog_hygiene([], observed_at="not-a-timestamp")
