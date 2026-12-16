from __future__ import annotations

import json
from typing import Any

import pytest

from loopx.capabilities.periodic_report.review import report_review_inventory
from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
from loopx.control_plane.goals.goal_frontier import (
    derive_goal_frontier_replan_obligation_from_summaries,
)
from loopx.control_plane.todos.list_readback import list_goal_todos
from loopx.control_plane.todos.mutation_api import add_goal_todo
from loopx.control_plane.todos.quota_summary import select_quota_todo_summaries_with_terminal
from tests.control_plane.canonical_authority_fixture import (
    initialize_canonical_authority,
    isolate_sqlite_runtime,
)


def _bound_report_ref(index: int) -> str:
    return f"periodic-report-review:r{index + 1:064x}"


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
    # Use 18 validly bound periodic report items (>16 display slice) to verify untruncated TS projection.
    user_items = [
        {
            "index": index + 1,
            "todo_id": f"todo_report_{index:02d}",
            "role": "user",
            "status": "open",
            "priority": "P1",
            "task_class": "user_action",
            "action_kind": "review_periodic_report",
            "capability_binding_ref": _bound_report_ref(index),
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
            "capability_binding_ref": _bound_report_ref(0),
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


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_unbound_same_action_kind_user_action_preserves_frontier_ownership_across_backends(
    tmp_path, monkeypatch, provider: str
) -> None:
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    runtime, state, registry = tmp_path / "runtime", tmp_path / "state.md", tmp_path / "registry.json"
    state.write_text("# Research\n\n## User Todo\n\n## Agent Todo\n", encoding="utf-8")
    registry.write_text(
        json.dumps(
            {
                "common_runtime_root": str(runtime),
                "goals": [
                    {
                        "id": "research",
                        "status": "active",
                        "goal_instance_id": "review-instance",
                        "domain": "research",
                        "adapter": {"kind": "generic"},
                        "repo": str(tmp_path),
                        "state_file": state.name,
                        "coordination": {"registered_agents": ["researcher"]},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    initialize_canonical_authority(
        runtime,
        "research",
        build_todo_runtime_shadow_projection(goal_id="research", handoff_mode="soft_claim", todos=[]),
        state_path=state,
        provider=provider,
    )
    added = add_goal_todo(
        registry_path=registry,
        runtime_root_arg=str(runtime),
        goal_id="research",
        role="user",
        task_class="user_action",
        action_kind="review_periodic_report",
        bound_agent="researcher",
        text="[P1] Manual user review without report binding",
        agent_id="researcher",
    )
    assert added["ok"], added
    assert report_review_inventory(registry_path=registry, runtime_root=runtime, goal_id="research") == []
    listed = list_goal_todos(
        registry_path=registry,
        runtime_root_arg=str(runtime),
        goal_id="research",
        role="user",
        status="open",
    )
    user_items = listed["todos"]
    assert len(user_items) == 1

    _, agent_items = _monitor_only_agent_summary("researcher")
    user_summary, scoped_agent_summary, _ = select_quota_todo_summaries_with_terminal(
        {"open_count": len(user_items), "items": user_items},
        {"open_count": len(agent_items), "items": agent_items},
        agent_identity={"agent_id": "researcher", "registered_agents": ["researcher"]},
    )
    assert user_summary is not None
    assert user_summary["open_count"] == 1
    assert "periodic_report_review_open_count" not in user_summary

    for summary_variant in (user_summary, {**user_summary, "periodic_report_review_open_count": 0}):
        obligation = derive_goal_frontier_replan_obligation_from_summaries(
            user_todo_summary=summary_variant,
            agent_todo_summary=scoped_agent_summary,
            work_lane_contract={"lane": "continuous_monitor", "must_attempt_work": False},
            agent_id="researcher",
            existing_replan_obligation=None,
            agent_todo_source_items=agent_items,
        )
        assert obligation is None


@pytest.mark.parametrize(
    "bad_binding",
    [
        None,
        "periodic-report-review:r1234",
        "periodic-report-review:r" + "g" * 64,
        "other-capability:r" + "a" * 64,
    ],
)
def test_malformed_or_missing_binding_after_18_bound_reports_preserves_frontier_ownership(
    bad_binding: str | None,
) -> None:
    agent_id = "agent-worker"
    user_items: list[dict[str, Any]] = [
        {
            "index": index + 1,
            "todo_id": f"todo_report_{index:02d}",
            "role": "user",
            "status": "open",
            "priority": "P1",
            "task_class": "user_action",
            "action_kind": "review_periodic_report",
            "capability_binding_ref": _bound_report_ref(index),
            "bound_agent": agent_id,
            "text": f"[P1] Periodic report #{index + 1}",
        }
        for index in range(18)
    ]
    trailing_action: dict[str, Any] = {
        "index": 19,
        "todo_id": "todo_trailing_same_kind",
        "role": "user",
        "status": "open",
        "priority": "P1",
        "task_class": "user_action",
        "action_kind": "review_periodic_report",
        "bound_agent": agent_id,
        "text": "[P1] Trailing user action after 18 bound reports",
    }
    if bad_binding is not None:
        trailing_action["capability_binding_ref"] = bad_binding
    user_items.append(trailing_action)

    _, agent_items = _monitor_only_agent_summary(agent_id)
    user_summary, scoped_agent_summary, _ = select_quota_todo_summaries_with_terminal(
        {"open_count": len(user_items), "items": user_items},
        {"open_count": len(agent_items), "items": agent_items},
        agent_identity={"agent_id": agent_id, "registered_agents": [agent_id]},
    )
    assert user_summary is not None
    assert user_summary["open_count"] == 19
    assert user_summary.get("periodic_report_review_open_count") == 18

    obligation = derive_goal_frontier_replan_obligation_from_summaries(
        user_todo_summary=user_summary,
        agent_todo_summary=scoped_agent_summary,
        work_lane_contract={"lane": "continuous_monitor", "must_attempt_work": False},
        agent_id=agent_id,
        existing_replan_obligation=None,
        agent_todo_source_items=agent_items,
    )
    assert obligation is None


def test_fallback_without_count_requires_valid_binding() -> None:
    agent_id = "agent-worker"
    _, agent_items = _monitor_only_agent_summary(agent_id)
    _, scoped_agent_summary, _ = select_quota_todo_summaries_with_terminal(
        {"open_count": 0, "items": []},
        {"open_count": len(agent_items), "items": agent_items},
        agent_identity={"agent_id": agent_id, "registered_agents": [agent_id]},
    )
    unbound_summary = {
        "open_count": 1,
        "gate_open_items": [],
        "user_action_items": [
            {
                "todo_id": "todo_unbound_01",
                "role": "user",
                "status": "open",
                "task_class": "user_action",
                "action_kind": "review_periodic_report",
            }
        ],
    }
    assert (
        derive_goal_frontier_replan_obligation_from_summaries(
            user_todo_summary=unbound_summary,
            agent_todo_summary=scoped_agent_summary,
            work_lane_contract={"lane": "continuous_monitor", "must_attempt_work": False},
            agent_id=agent_id,
            existing_replan_obligation=None,
            agent_todo_source_items=agent_items,
        )
        is None
    )

    bound_summary = {
        "open_count": 1,
        "gate_open_items": [],
        "user_action_items": [
            {
                "todo_id": "todo_bound_01",
                "role": "user",
                "status": "open",
                "task_class": "user_action",
                "action_kind": "review_periodic_report",
                "capability_binding_ref": _bound_report_ref(0),
            }
        ],
    }
    obligation = derive_goal_frontier_replan_obligation_from_summaries(
        user_todo_summary=bound_summary,
        agent_todo_summary=scoped_agent_summary,
        work_lane_contract={"lane": "continuous_monitor", "must_attempt_work": False},
        agent_id=agent_id,
        existing_replan_obligation=None,
        agent_todo_source_items=agent_items,
    )
    assert obligation is not None and obligation["required"] is True


def test_frontier_counts_only_trust_complete_report_evidence(monkeypatch: pytest.MonkeyPatch) -> None:
    from loopx.control_plane.goals.goal_frontier.projection import frontier_user_open_count
    from loopx.control_plane.todos import quota_selection

    row = {"role": "user", "todo_id": "a", "status": "open", "task_class": "user_action",
           "action_kind": "review_periodic_report", "capability_binding_ref": _bound_report_ref(1)}
    legacy = {"open_count": 1, "gate_open_items": [], "user_action_items": [row]}
    assert frontier_user_open_count(legacy) == 0
    assert frontier_user_open_count({**legacy, "user_action_items": [{**row, "role": "USER"}]}) == 1
    assert frontier_user_open_count({**legacy, "user_action_items": [{**row, "done": True}]}) == 1

    def unexpected(*args: Any, **kwargs: Any) -> None:
        pytest.fail("complete counts, gates and truncated lists should never replay selection")

    monkeypatch.setattr(quota_selection, "project_quota_planning", unexpected)
    assert frontier_user_open_count({**legacy, "open_count": 2}) == 2
    assert frontier_user_open_count({**legacy, "gate_open_items": [{"role": "user"}]}) == 1
    for value, expected in [(1, 0), (0, 1), (2, 1), (True, 1), (-1, 1)]:
        assert frontier_user_open_count({**legacy, "periodic_report_review_open_count": value}) == expected
