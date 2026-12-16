from __future__ import annotations

from typing import Any

from loopx.control_plane.goals.goal_frontier import (
    derive_goal_frontier_replan_obligation_from_summaries,
)
from loopx.control_plane.todos.quota_summary import select_quota_todo_summaries_with_terminal


def _monitor_only_agent_summary(agent_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    monitor = {
        "todo_id": "todo_mon_1",
        "role": "agent",
        "status": "open",
        "priority": "P2",
        "task_class": "continuous_monitor",
        "action_kind": "monitor",
        "claimed_by": agent_id,
        "text": "[P2] Watch queue.",
    }
    return (
        {
            "open_count": 1,
            "monitor_open_items": [monitor],
            "monitor_due_count": 0,
            "monitor_schedule_gap_count": 0,
            "executable_backlog_items": [],
            "current_agent_claimed_open_count": 1,
            "current_agent_claimed_advancement_count": 0,
            "current_agent_claimed_monitor_count": 1,
        },
        [monitor],
    )


def test_passive_periodic_report_reading_queue_does_not_suppress_monitor_frontier_replan() -> None:
    agent_id = "agent-worker"
    # Use 18 periodic report reading-queue items (>16 display slice) to verify untruncated TS projection.
    user_items = [
        {
            "index": index + 1,
            "todo_id": f"todo_report_{index:02d}",
            "role": "user",
            "status": "open",
            "priority": "P1",
            "task_class": "user_action",
            "action_kind": "review_periodic_report",
            "bound_agent": agent_id,
            "text": f"[P1] Periodic report #{index + 1}",
        }
        for index in range(18)
    ]
    agent_summary, agent_items = _monitor_only_agent_summary(agent_id)
    user_summary, scoped_agent_summary, _ = select_quota_todo_summaries_with_terminal(
        {"open_count": len(user_items), "items": user_items},
        {"open_count": len(agent_items), "items": agent_items},
        agent_identity={"agent_id": agent_id, "registered_agents": [agent_id]},
    )
    assert user_summary is not None
    assert user_summary["open_count"] == 18
    assert user_summary.get("periodic_report_review_open_count") == 18

    obligation = derive_goal_frontier_replan_obligation_from_summaries(
        user_todo_summary=user_summary,
        agent_todo_summary=scoped_agent_summary,
        work_lane_contract={"lane": "continuous_monitor", "must_attempt_work": False},
        agent_id=agent_id,
        existing_replan_obligation=None,
        agent_todo_source_items=agent_items,
    )
    assert obligation is not None
    assert obligation["required"] is True
    assert any(t.get("kind") == "frontier_exhausted_monitor_lane" for t in (obligation.get("triggers") or []))


def test_non_report_user_action_still_owns_empty_frontier() -> None:
    agent_id = "agent-worker"
    user_items = [
        {
            "index": 1,
            "todo_id": "todo_report_01",
            "role": "user",
            "status": "open",
            "priority": "P1",
            "task_class": "user_action",
            "action_kind": "review_periodic_report",
            "bound_agent": agent_id,
            "text": "[P1] Periodic report #1",
        },
        {
            "index": 2,
            "todo_id": "todo_real_user_action",
            "role": "user",
            "status": "open",
            "priority": "P1",
            "task_class": "user_action",
            "action_kind": "review_release",
            "bound_agent": agent_id,
            "text": "[P1] Confirm release checklist",
        },
    ]
    _, agent_items = _monitor_only_agent_summary(agent_id)
    user_summary, scoped_agent_summary, _ = select_quota_todo_summaries_with_terminal(
        {"open_count": len(user_items), "items": user_items},
        {"open_count": len(agent_items), "items": agent_items},
        agent_identity={"agent_id": agent_id, "registered_agents": [agent_id]},
    )
    assert user_summary is not None
    assert user_summary["open_count"] == 2
    assert user_summary.get("periodic_report_review_open_count") == 1

    obligation = derive_goal_frontier_replan_obligation_from_summaries(
        user_todo_summary=user_summary,
        agent_todo_summary=scoped_agent_summary,
        work_lane_contract={"lane": "continuous_monitor", "must_attempt_work": False},
        agent_id=agent_id,
        existing_replan_obligation=None,
        agent_todo_source_items=agent_items,
    )
    assert obligation is None
