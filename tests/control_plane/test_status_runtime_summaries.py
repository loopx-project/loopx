from __future__ import annotations

from typing import Any

from loopx.control_plane.runtime.run_history import build_run_history


def _history() -> dict[str, Any]:
    return {
        "goals": [],
        "runs": [
            {
                "goal_id": "goal-one",
                "generated_at": f"2026-01-01T00:00:0{index}Z",
                "classification": "state_refreshed",
            }
            for index in range(3)
        ],
    }


def _build(*, display_limit: int, recent_run_limit: int | None = None) -> dict[str, Any]:
    return build_run_history(
        _history(),
        latest_run=lambda _goal: None,
        goal_lifecycle_fields=lambda _goal, _run: {
            "lifecycle_phase": "registered",
            "lifecycle_flags": [],
        },
        subagent_activity_for_goal=lambda _goal: None,
        compact_run=lambda run: dict(run),
        quota_status=lambda _goal: {},
        display_limit=display_limit,
        recent_run_limit=recent_run_limit,
    )


def test_recent_run_limit_is_separate_from_display_limit() -> None:
    default = _build(display_limit=1)
    extended = _build(display_limit=1, recent_run_limit=3)

    assert len(default["recent_runs"]) == 1
    assert len(extended["recent_runs"]) == 3


def test_goal_subagent_configuration_projection_is_explicitly_opt_in() -> None:
    history = _history()
    history["goals"] = [
        {
            "id": "goal-one",
            "registry_member": True,
            "spawn_policy": {
                "mode": "multi_subagent",
                "allowed": True,
                "max_children": 2,
            },
        }
    ]

    base = build_run_history(
        history,
        latest_run=lambda _goal: None,
        goal_lifecycle_fields=lambda _goal, _run: {
            "lifecycle_phase": "registered",
            "lifecycle_flags": [],
        },
        subagent_activity_for_goal=lambda _goal: None,
        compact_run=lambda run: dict(run),
        quota_status=lambda _goal: {},
    )
    disabled = build_run_history(
        history,
        latest_run=lambda _goal: None,
        goal_lifecycle_fields=lambda _goal, _run: {
            "lifecycle_phase": "registered",
            "lifecycle_flags": [],
        },
        subagent_activity_for_goal=lambda _goal: None,
        compact_run=lambda run: dict(run),
        quota_status=lambda _goal: {},
        include_goal_subagent_configuration=False,
    )
    enabled = build_run_history(
        history,
        latest_run=lambda _goal: None,
        goal_lifecycle_fields=lambda _goal, _run: {
            "lifecycle_phase": "registered",
            "lifecycle_flags": [],
        },
        subagent_activity_for_goal=lambda _goal: None,
        compact_run=lambda run: dict(run),
        quota_status=lambda _goal: {},
        include_goal_subagent_configuration=True,
    )

    assert "spawn_policy" not in base["goals"][0]
    assert "spawn_policy" not in disabled["goals"][0]
    assert enabled["goals"][0]["spawn_policy"] == {
        "mode": "multi_subagent",
        "spawn_allowed": True,
        "max_children": 2,
    }


def test_build_run_history_preserves_agent_lane_context_beyond_display_limit() -> None:
    peer_runs = [
        {
            "goal_id": "goal-one",
            "agent_id": f"peer-{idx % 3}",
            "generated_at": f"2026-01-01T00:00:{20 - idx:02d}Z",
            "classification": "validated_progress",
            "delivery_outcome": "outcome_progress",
        }
        for idx in range(12)
    ]
    agent_run = {
        "goal_id": "goal-one",
        "agent_id": "agent-a",
        "todo_id": "todo_primary",
        "generated_at": "2026-01-01T00:00:01Z",
        "classification": "validated_progress",
        "delivery_outcome": "outcome_progress",
    }
    history = {
        "goals": [{"id": "goal-one", "latest_runs": [*peer_runs, agent_run]}],
        "runs": [],
    }
    calls: list[object] = []

    def compact(run: dict[str, Any]) -> dict[str, Any]:
        calls.append(run)
        return dict(run)

    def project(agent: str | None) -> dict[str, Any]:
        return build_run_history(
            history,
            latest_run=lambda _goal: None,
            goal_lifecycle_fields=lambda _goal, _run: {"lifecycle_phase": "registered", "lifecycle_flags": []},
            subagent_activity_for_goal=lambda _goal: None,
            compact_run=compact,
            quota_status=lambda _goal: {},
            display_limit=10,
            agent_lane_id=agent,
        )

    unscoped = project(None)
    assert len(calls) == 10
    calls.clear()
    scoped = project("agent-a")
    assert len(calls) == 11
    assert len(unscoped["goals"][0]["latest_runs"]) == 10
    assert all(row.get("agent_id") != "agent-a" for row in unscoped["goals"][0]["latest_runs"])
    assert len(scoped["goals"][0]["latest_runs"]) == 11
    assert scoped["goals"][0]["latest_runs"][-1]["todo_id"] == "todo_primary"


def test_compact_quota_monitor_event_keeps_only_bounded_scalar_fields() -> None:
    from loopx.control_plane.runtime.run_compaction import compact_quota_monitor_event

    compacted = compact_quota_monitor_event(
        {
            "classification": "quota_monitor_poll",
            "monitor_event": {
                "todo_id": " todo_mon_1 ",
                "target_key": "public:watch",
                "material_change": False,
                "monitor_mode": "due_monitor_observed_without_material_transition",
                "before": {"huge": "payload"},
                "todo_writeback": {"secret": "omit"},
                "notes": "freeform text must not pass",
            },
        }
    )
    assert compacted == {
        "todo_id": "todo_mon_1",
        "material_change": False,
        "monitor_mode": "due_monitor_observed_without_material_transition",
    }
    assert compact_quota_monitor_event({"monitor_event": {"before": {"only": "nested"}}}) is None
    assert compact_quota_monitor_event({
        "classification": "quota_monitor_poll",
        "todo_id": "todo_mon_1",
        "material_change": True,
        "monitor_event": {"material_change": False, "monitor_mode": "x" * 1000},
    }) == {"todo_id": "todo_mon_1", "material_change": True}
