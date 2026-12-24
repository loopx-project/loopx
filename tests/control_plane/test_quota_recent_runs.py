from __future__ import annotations

from typing import Any

from loopx.control_plane.quota.recent_runs import (
    agent_delivery_history,
    build_monitor_debt_arbitration,
    consecutive_unchanged_monitor_observations,
    goal_latest_run,
    latest_unchanged_monitor_observation,
    recent_external_monitor_observation_unchanged,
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


def test_progress_window_counts_distinct_attributable_turns_only() -> None:
    row = dict(agent_id="agent-a", todo_id="todo_primary", delivery_outcome="outcome_progress")
    work = [{**row, "turn_instance_id": f"turn-{i}"} for i in range(3)]
    poll = {"classification": "quota_monitor_poll", "agent_id": "agent-a"}
    traffic = [{**work[0], "agent_id": "peer"}] * 12
    runs = [poll, work[0], *traffic, *work]
    anchor, progress = agent_delivery_history(runs, "agent-a")
    assert anchor is None
    assert progress == ["todo_primary"] * 3
    boundaries: list[dict[str, Any]] = [row, {**work[0], "delivery_outcome": "outcome_gap"},
                     {**work[0], "settlement_identity": {"turn_instance_id": "other"}}]
    for boundary in boundaries:
        assert agent_delivery_history([boundary, *work], "agent-a")[1] == []
    assert agent_delivery_history([{**work[0], "todo_id": "todo_other"}, *work], "agent-a")[1] == []


def test_agent_lane_history_survives_interleaved_peer_and_bookkeeping_traffic() -> None:
    goal_id = "goal-multi-agent"
    peer_traffic = [
        {"classification": "validated_progress", "agent_id": f"peer-{i % 4}", "todo_id": f"todo_peer_{i}",
         "delivery_outcome": "outcome_progress", "generated_at": f"2026-12-22T01:00:{i:02d}Z"}
        for i in range(14)
    ] + [
        {"classification": "quota_slot_spent", "agent_id": "agent-a", "generated_at": "2026-12-22T00:59:59Z"},
        {"classification": "quota_scheduler_ack", "agent_id": "agent-a", "generated_at": "2026-12-22T00:59:58Z"},
    ]
    delivery = {
        "classification": "validated_progress",
        "agent_id": "agent-a",
        "todo_id": "todo_primary",
        "turn_instance_id": "turn-1",
        "delivery_outcome": "outcome_progress",
        "generated_at": "2026-12-22T00:30:00Z",
    }
    anchor, progress = agent_delivery_history([*peer_traffic, delivery], "agent-a")
    assert anchor == {
        "todo_id": "todo_primary",
        "delivery_outcome": "outcome_progress",
        "generated_at": "2026-12-22T00:30:00Z",
    }
    assert progress == ["todo_primary"]

    unchanged_polls = [
        {
            "classification": "quota_monitor_poll",
            "agent_id": "agent-a",
            "todo_id": "todo_mon",
            "generated_at": f"2026-12-22T00:2{i}:00Z",
            "monitor_event": {
                "todo_id": "todo_mon",
                "target_key": "public:watch",
                "material_change": False,
                "monitor_mode": "due_monitor_observed_without_material_transition",
            },
        }
        for i in (2, 1)
    ]
    status = {"run_history": {"goals": [{"id": goal_id, "latest_runs": [*peer_traffic, *unchanged_polls, delivery]}]}}
    assert len(consecutive_unchanged_monitor_observations(status, goal_id=goal_id, agent_id="agent-a")) == 2
    assert build_monitor_debt_arbitration(status, goal_id=goal_id, agent_id="agent-a")["active"] is True
    assert latest_unchanged_monitor_observation(status, goal_id=goal_id, agent_id="agent-a") is not None
    assert recent_external_monitor_observation_unchanged(status, goal_id=goal_id, agent_id="agent-a") is not None

    # A newer work turn in the same agent lane resets latest/streak observations immediately.
    status_after_work = {
        "run_history": {"goals": [{"id": goal_id, "latest_runs": [*peer_traffic, delivery, *unchanged_polls]}]}
    }
    assert consecutive_unchanged_monitor_observations(status_after_work, goal_id=goal_id, agent_id="agent-a") == []
    assert build_monitor_debt_arbitration(status_after_work, goal_id=goal_id, agent_id="agent-a")["active"] is False
    assert latest_unchanged_monitor_observation(status_after_work, goal_id=goal_id, agent_id="agent-a") is None
    # External observation helper still sees the unchanged poll within the lane's work window,
    # unless a material poll occurred more recently in that lane.
    assert recent_external_monitor_observation_unchanged(status_after_work, goal_id=goal_id, agent_id="agent-a") is not None
    material_poll = {
        "classification": "quota_monitor_poll",
        "agent_id": "agent-a",
        "todo_id": "todo_mon",
        "generated_at": "2026-12-22T00:35:00Z",
        "monitor_event": {"todo_id": "todo_mon", "material_change": True},
    }
    status_after_material = {
        "run_history": {"goals": [{"id": goal_id, "latest_runs": [*peer_traffic, material_poll, *unchanged_polls]}]}
    }
    assert recent_external_monitor_observation_unchanged(status_after_material, goal_id=goal_id, agent_id="agent-a") is None


def test_typed_material_mode_wins_over_legacy_health_text() -> None:
    row: dict[str, object] = {
        "classification": "quota_monitor_poll",
        "agent_id": "agent-a",
        "health_check": "due monitor observation unchanged",
    }
    payload = {"run_history": {"goals": [{"id": "goal", "latest_runs": [row]}]}}
    assert latest_unchanged_monitor_observation(payload, goal_id="goal", agent_id="agent-a")
    row["monitor_event"] = {"monitor_mode": "due_monitor_material_transition"}
    assert latest_unchanged_monitor_observation(payload, goal_id="goal", agent_id="agent-a") is None
    row.pop("monitor_event")
    row.pop("agent_id")
    row["monitor_target"] = {"target_id": "dep", "agent_id": "agent-b"}
    assert latest_unchanged_monitor_observation(payload, goal_id="goal", agent_id="agent-a") is None
