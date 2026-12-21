from __future__ import annotations

from loopx.control_plane.quota.recent_runs import (
    agent_delivery_history,
    goal_latest_run,
)


def test_goal_latest_run_returns_first_compact_run() -> None:
    assert goal_latest_run({}) == {}
    assert goal_latest_run({"latest_runs": []}) == {}
    assert goal_latest_run(
        {
            "latest_runs": [
                {"generated_at": "2026-08-08T00:00:00+00:00"},
                {"generated_at": "2026-08-07T00:00:00+00:00"},
            ]
        }
    ) == {"generated_at": "2026-08-08T00:00:00+00:00"}


def test_latest_delivery_ignores_controller_and_peer_rows() -> None:
    anchor, _ = agent_delivery_history(
        [
            {
                "classification": "quota_scheduler_ack",
                "agent_id": "codex-main",
            },
            {
                "classification": "peer_progress",
                "agent_id": "codex-peer",
                "todo_id": "todo_peer001",
                "delivery_outcome": "outcome_progress",
            },
            {
                "classification": "bounded_progress",
                "agent_id": "codex-main",
                "todo_id": "todo_current001",
                "delivery_outcome": "outcome_progress",
            },
        ],
        agent_id="codex-main",
    )

    assert anchor == {
        "todo_id": "todo_current001",
        "delivery_outcome": "outcome_progress",
        "generated_at": None,
    }


def test_newer_unbound_same_agent_work_breaks_continuity() -> None:
    anchor, _ = agent_delivery_history(
        [
            {
                "classification": "unbound_material_work",
                "agent_id": "codex-main",
                "delivery_outcome": "outcome_progress",
            },
            {
                "classification": "bounded_progress",
                "agent_id": "codex-main",
                "todo_id": "todo_current001",
                "delivery_outcome": "outcome_progress",
            },
        ],
        agent_id="codex-main",
    )

    assert anchor is None


def test_progress_window_counts_distinct_attributable_turns_only():
    row = dict(agent_id="agent-a", todo_id="todo_primary", delivery_outcome="outcome_progress")
    work = [{**row, "turn_instance_id": f"turn-{i}"} for i in range(3)]
    poll = {"classification": "quota_monitor_poll", "agent_id": "agent-a"}
    traffic = [{**work[0], "agent_id": "peer"}] * 12
    runs = [poll, work[0], *traffic, *work]
    anchor, progress = agent_delivery_history(runs, "agent-a")
    assert anchor is None
    assert progress == ["todo_primary"] * 3
    for boundary in [row, {**work[0], "delivery_outcome": "outcome_gap"},
                     {**work[0], "settlement_identity": {"turn_instance_id": "other"}}]:
        assert agent_delivery_history([boundary, *work], "agent-a")[1] == []
    assert agent_delivery_history([{**work[0], "todo_id": "todo_other"}, *work], "agent-a")[1] == []
