#!/usr/bin/env python3
"""Public-safe black-box smoke for per-turn & replan blocked/deferred Todo backlog hygiene."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from loopx.control_plane.todos.backlog_hygiene_adapter import (  # noqa: E402
    triage_todo_backlog_hygiene,
)


def main() -> int:
    sample_backlog = [
        {
            "todo_id": "todo_open_anchor",
            "status": "open",
            "claimed_by": "builder-a",
            "priority": "P0",
        },
        {
            "todo_id": "todo_done_anchor",
            "status": "done",
            "claimed_by": "builder-a",
            "priority": "P1",
        },
        {
            "todo_id": "todo_zombie_unclaimed",
            "status": "blocked",
            "claimed_by": None,
            "priority": "P1",
            "reason": "",
            "updated_at": "2026-12-04T00:00:00Z",
        },
        {
            "todo_id": "todo_overdue_self_ready",
            "status": "deferred",
            "claimed_by": "builder-a",
            "priority": "P1",
            "resume_when": "resume_at:2026-12-05T12:00:00Z",
            "resume_ready": True,
            "updated_at": "2026-12-05T11:00:00Z",
        },
        {
            "todo_id": "todo_orphaned_other_ready",
            "status": "deferred",
            "claimed_by": "ops-worker",
            "priority": "P1",
            "resume_when": "resume_at:2026-11-19T00:00:00Z",
            "resume_ready": True,
            "updated_at": "2026-11-18T00:00:00Z",
        },
        {
            "todo_id": "todo_stale_done_dep",
            "status": "deferred",
            "claimed_by": "builder-a",
            "priority": "P1",
            "resume_when": "todo_done:todo_done_anchor",
            "resume_ready": False,
        },
        {
            "todo_id": "todo_cycle_1",
            "status": "deferred",
            "claimed_by": "builder-b",
            "priority": "P2",
            "resume_when": "todo_done:todo_cycle_2",
            "resume_ready": False,
        },
        {
            "todo_id": "todo_cycle_2",
            "status": "deferred",
            "claimed_by": "builder-b",
            "priority": "P2",
            "resume_when": "todo_done:todo_cycle_1",
            "resume_ready": False,
        },
        {
            "todo_id": "todo_healthy_wait",
            "status": "deferred",
            "claimed_by": "builder-a",
            "priority": "P2",
            "resume_when": "resume_at:2026-12-10T12:00:00Z",
            "resume_ready": False,
        },
    ]

    report = triage_todo_backlog_hygiene(
        sample_backlog,
        observed_at="2026-12-07T10:00:00Z",
        agent_id="builder-a",
    )
    assert report["schema_version"] == "todo_backlog_hygiene_v0", report
    assert report["totals"]["requires_replan_triage"] is True, report
    assert report["totals"]["healthy_waiting_count"] == 1, report
    assert report["counts_by_finding"]["unclaimed_unexplained_blocked"] == 1
    assert report["counts_by_finding"]["current_agent_overdue_ready_deferred"] == 1
    assert report["counts_by_finding"]["orphaned_other_agent_ready_deferred"] == 1
    assert report["counts_by_finding"]["stale_unsatisfied_done_dependency"] == 1
    assert report["counts_by_finding"]["dependency_cycle_deferred"] == 2

    print(
        json.dumps(
            {
                "ok": True,
                "actionable_hygiene_count": report["totals"]["actionable_hygiene_count"],
                "high_severity_count": report["totals"]["high_severity_count"],
                "healthy_waiting_count": report["totals"]["healthy_waiting_count"],
                "summary_digest": report["summary_digest"],
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
