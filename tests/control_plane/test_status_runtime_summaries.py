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


def test_history_shares_only_equivalent_lifecycle_reads(monkeypatch: Any) -> None:
    from loopx import status
    from loopx.control_plane.work_items import lifecycle

    requests: list[dict[str, Any]] = []
    real = lifecycle.effect_runtime_result

    def record(method: str, params: dict[str, Any]) -> Any:
        requests.append(params)
        return real(method, params)

    monkeypatch.setattr(lifecycle, "effect_runtime_result", record)
    runs: list[dict[str, Any]] = [
        {"run_id": str(i), "classification": "ok", "detail_blob": "unused"} for i in range(64)
    ]
    runs.extend([
        {"classification": "ok", "project_map": {}},
        {"classification": "ok", "project_map": {"detail_blob": "unused"}},
        {"classification": "state_refreshed", "project_map": {}},
        {"run_id": "no-classification"},
    ])
    goal = {"id": "one", "status": "planned", "latest_runs": runs}

    def project() -> list[dict[str, Any]]:
        result = build_run_history(
            {"goals": [goal], "runs": runs},
            latest_run=lambda _: runs[0],
            goal_lifecycle_fields=status.goal_lifecycle_fields,
            subagent_activity_for_goal=lambda _: None,
            compact_run=status.compact_run,
            quota_status=lambda _: {},
        )
        rows = result["recent_runs"]
        assert result["goals"][0]["latest_runs"] == rows
        return rows

    rows = project()
    assert len(requests) <= 9  # One Goal and four distinct flag/phase pairs.
    assert [row["run_id"] for row in rows[:64]] == [str(i) for i in range(64)]
    assert [row["lifecycle_phase"] for row in rows[-4:]] == [
        "mapped", "mapped", "refreshed", "run_recorded",
    ]
    rows[0]["lifecycle_flags"].clear()
    assert rows[1]["lifecycle_flags"] == ["adapter_inspected"]
    requests.clear()
    assert project()[0]["lifecycle_flags"] == ["adapter_inspected"]
    assert any(item["operation"] == "run_flags" for item in requests)
    assert status.goal_lifecycle_fields(goal, {})["lifecycle_phase"] == "planned"
    assert status.goal_lifecycle_fields(goal, runs[-1])["lifecycle_phase"] == "run_recorded"
    assert status.run_lifecycle_phase(runs[-3]) == "mapped"
    assert "latest_runs" not in str(requests)
    assert "detail_blob" not in str(requests)


def test_bounded_history_batches_preserve_order_sparse_runs_and_recorded_nulls(monkeypatch: Any) -> None:
    from loopx import status
    from loopx.control_plane.runtime import run_compaction

    context = status.build_status_runtime_summary_context()
    rows: list[dict[str, Any]] = [
        {"run_id": str(i), "human_reward": {"decision": "approve"}} for i in range(33)
    ]
    rows.insert(1, {"run_id": "local", "classification": "ok"})
    rows.extend([
        rows[0],
        {"classification": "quota_monitor_poll", "lifecycle_flags": None, "lifecycle_phase": None},
        {"run_id": "large", "human_reward": {}, "detail": "例" * 180000},
        rows[0], rows[1], rows[0],
    ])
    expected = [status.compact_run(row) for row in rows]
    calls = []
    real = run_compaction.effect_runtime_projection_result

    def record(method: str, params: dict[str, Any]) -> Any:
        calls.append(len(params["runs"]) if "runs" in params else 1)
        return real(method, params)

    monkeypatch.setattr(run_compaction, "effect_runtime_projection_result", record)
    result = build_run_history(
        {"goals": [{"id": "one", "latest_runs": rows[:2]}], "runs": [*rows, rows[0]]},
        latest_run=lambda _: rows[2],
        goal_lifecycle_fields=lambda *_: {"lifecycle_phase": "registered", "lifecycle_flags": []},
        subagent_activity_for_goal=lambda _: None,
        compact_run=context.compact_run,
        compact_runs=context.compact_runs,
        quota_status=lambda _: {},
        recent_run_limit=len(rows),
    )
    assert calls == [2, 32, 3, 1, 2]
    assert result["goals"][0]["latest_runs"] == expected[:2]
    assert result["goals"][0]["latest_status_run"] == expected[2]
    assert result["recent_runs"] == expected
    assert result["recent_runs"][35]["lifecycle_flags"] is None
    assert result["recent_runs"][0]["lifecycle_flags"] is not result["recent_runs"][34]["lifecycle_flags"]


def test_invalid_run_batch_never_returns_a_partial_projection(monkeypatch: Any) -> None:
    import pytest

    from loopx.control_plane.runtime import run_compaction

    item = {"lifecycle_phase": "run_recorded", "lifecycle_flags": []}
    rows = [{"human_reward": {}}, {"operator_gate": {}}]
    for items in (None, [item], [item, item, item], [item, {}], [item, None]):
        monkeypatch.setattr(run_compaction, "_call_policy", lambda *_: {"items": items})
        with pytest.raises(RuntimeError, match="compact run"):
            run_compaction.project_run_fields(rows, ("run_recorded",))
