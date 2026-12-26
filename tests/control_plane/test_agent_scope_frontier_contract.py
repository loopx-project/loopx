"""A frontier owns one action slot; quota actions cannot overwrite its domain."""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys

import pytest
from canonical_authority_fixture import advance_canonical_fixture_authority, read_fixture_todos
from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection

from examples.control_plane.quota_plan_fixtures import (
    SCOPED_AGENT_ID,
    write_cli_fixture,
)
from loopx.control_plane.agents.agent_scope_frontier import (
    AgentScopeFrontierAction,
    build_agent_scope_frontier_payload,
)
from loopx.control_plane.testing.quota_fixtures import (
    quota_status_payload,
    quota_todo_item,
)
from loopx.control_plane.testing.model_tool_behavior import QuotaToolContext
from loopx.control_plane.work_items.goal_route_hint import build_goal_route_hint
from loopx.quota import build_quota_should_run, render_quota_should_run_markdown


def _frontier(action=AgentScopeFrontierAction.AGENT_SCOPE_WAIT, *, extra_fields=None):
    return build_agent_scope_frontier_payload(
        agent_id="frontier-fixture",
        action=action,
        quiet_noop_allowed=True,
        spend_policy="no spend while waiting",
        reason="no runnable candidate",
        recommended_action="wait for the prerequisite",
        candidate_counts={},
        extra_fields=extra_fields,
    )


@pytest.mark.parametrize("action", list(AgentScopeFrontierAction))
def test_frontier_has_one_canonical_action_slot(action):
    payload = _frontier(action)
    assert payload["schema_version"] == "agent_scope_frontier_v1"
    assert payload["action"] == action.value
    assert "effective_action" not in payload


@pytest.mark.parametrize(
    "extra",
    [
        {"action": "normal_run"},
        {"effective_action": "normal_run"},
        {"schema_version": "agent_scope_frontier_v0"},
        {"action": None},
        {"effective_action": "agent_scope_wait"},
        {"schema_version": "agent_scope_frontier_v1"},
    ],
)
def test_extra_fields_cannot_replace_the_frontier_domain(extra):
    with pytest.raises(ValueError, match="frontier.*reserved"):
        _frontier(extra_fields=extra)


def test_frontier_keeps_bounded_candidate_context():
    payload = _frontier(extra_fields={"priority_preemption": True})
    assert payload["priority_preemption"] is True


@pytest.mark.parametrize(
    "frontier, expected",
    [
        (
            {
                "schema_version": "agent_scope_frontier_v0",
                "effective_action": "agent_scope_wait",
            },
            "agent_scope_wait",
        ),
        (
            {
                "schema_version": "agent_scope_frontier_v0",
                "action": "agent_scope_wait",
                "effective_action": "agent_scope_wait",
            },
            "agent_scope_wait",
        ),
        (
            {
                "schema_version": "agent_scope_frontier_v1",
                "action": "successor_replan_required",
            },
            "successor_replan_required",
        ),
        (
            {
                "schema_version": "agent_scope_frontier_v1",
                "action": "successor_replan_required",
                "effective_action": "agent_scope_wait",
            },
            "successor_replan_required",
        ),
    ],
)
def test_goal_route_reads_canonical_action_first_and_legacy_as_fallback(
    frontier, expected
):
    hint = build_goal_route_hint(
        agent_identity={"agent_id": "frontier-fixture"},
        agent_todo_summary={},
        agent_lane_next_action=None,
        agent_scope_frontier=frontier,
        agent_lane_frontier_hint=None,
        active_state_next_action="Preserve the goal route.",
        latest_run_recommended_action=None,
        selected_recommended_action="Wait.",
    )
    assert hint["route_decision"] == expected
    assert hint["preserves_goal_next_action"] is True
    assert hint["goal_next_action_mutation"] == "none"


def test_live_should_run_and_markdown_use_the_v1_frontier():
    status = quota_status_payload(
        goal_id="frontier-fixture",
        status="active",
        recommended_action="Complete the claimed prerequisite.",
        coordination={
            "agent_model": "peer_v1",
            "registered_agents": ["current-agent", "other-agent"],
        },
        agent_todo_items=[
            quota_todo_item(
                todo_id="todo_prerequisite",
                title="Complete the claimed prerequisite.",
                claimed_by="other-agent",
            )
        ],
    )
    guard = build_quota_should_run(
        status, goal_id="frontier-fixture", agent_id="current-agent"
    )
    frontier = guard["agent_scope_frontier"]
    assert frontier["schema_version"] == "agent_scope_frontier_v1"
    assert frontier["action"] == "reassignment_required"
    assert "effective_action" not in frontier
    assert guard["effective_action"] == "reassignment_required"
    assert guard["decision"] == "reassignment_required"
    assert guard["should_run"] is False
    assert guard["normal_delivery_allowed"] is False
    assert guard["goal_route_hint"]["route_decision"] == "reassignment_required"
    assert (
        "agent_scope_frontier: action=reassignment_required"
        in render_quota_should_run_markdown(guard)
    )


def test_cli_should_run_reads_disposable_state_and_emits_v1(tmp_path):
    registry, runtime, project = write_cli_fixture(tmp_path, scoped_agents=True)
    state = project / ".codex/goals/half-speed/ACTIVE_GOAL_STATE.md"
    with state.open("a", encoding="utf-8") as stream:
        stream.write(
            "\n"
            "- [ ] [P0] Complete the claimed prerequisite.\n"
            "  <!-- loopx:todo todo_id=todo_prerequisite status=open "
            "task_class=advancement_task claimed_by=codex-main-control -->\n"
        )
    advance_canonical_fixture_authority(runtime, "half-speed",
        build_todo_runtime_shadow_projection(goal_id="half-speed", todos=read_fixture_todos(state),
                                             handoff_mode="soft_claim"),
        operation_id="source-prerequisite-fixture")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime),
            "--format",
            "json",
            "quota",
            "should-run",
            "--goal-id",
            "half-speed",
            "--agent-id",
            SCOPED_AGENT_ID,
            "--runtime-profile",
            "outer_controller",
        ],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        check=True,
    )
    guard = QuotaToolContext.from_output(result.stdout).packet
    assert guard["effective_action"] == "reassignment_required"
    assert guard["should_run"] is False
    assert guard["agent_scope_frontier"]["schema_version"] == "agent_scope_frontier_v1"
    assert guard["agent_scope_frontier"]["action"] == "reassignment_required"
    assert "effective_action" not in guard["agent_scope_frontier"]


def test_agent_scope_reexports_all_frontier_helpers_by_identity():
    from loopx.control_plane.agents import agent_scope, agent_scope_frontier

    moved_symbols = (
        "AGENT_LANE_FRONTIER_HINT_SCHEMA_VERSION",
        "AgentLaneFrontierHintDecision",
        "AgentScopeFrontierAction",
        "_agent_identity_has_scoped_lane",
        "_agent_scope_deferred_resume_candidates",
        "_agent_scope_monitor_blocked_resume_candidates",
        "_agent_scope_route_continuation_replan_candidates",
        "_dict_items",
        "_mapping_for_wire",
        "_selectable_unclaimed_advancement_count",
        "agent_scope_blocking_handoff_gates",
        "agent_scope_count_advancement_items",
        "agent_scope_item_claimed_by",
        "agent_scope_item_claimed_by_agent_or_unclaimed",
        "agent_scope_item_excluded_agents",
        "agent_scope_item_matches_agent_or_unclaimed",
    )
    for name in moved_symbols:
        assert getattr(agent_scope, name) is getattr(agent_scope_frontier, name)


def test_frontier_item_scope_and_advancement_counting_parity():
    from loopx.control_plane.agents import agent_scope, agent_scope_frontier

    items = [
        {
            "todo_id": "todo_own_open",
            "status": "open",
            "done": False,
            "task_class": "advancement_task",
            "claimed_by": "peer-a",
            "text": "Advance own item.",
        },
        {
            "todo_id": "todo_unclaimed_open",
            "status": "open",
            "done": False,
            "task_class": "advancement_task",
            "text": "Advance unclaimed item.",
        },
        {
            "todo_id": "todo_excluded",
            "status": "open",
            "done": False,
            "task_class": "advancement_task",
            "excluded_agents": ["peer-a"],
            "text": "Handoff excluding peer-a.",
        },
        {
            "todo_id": "todo_monitor",
            "status": "open",
            "done": False,
            "task_class": "continuous_monitor",
            "text": "Monitor PR status.",
        },
        {
            "todo_id": "todo_done",
            "status": "done",
            "done": True,
            "task_class": "advancement_task",
            "claimed_by": "peer-a",
            "text": "Finished item.",
        },
    ]
    for module in (agent_scope_frontier, agent_scope):
        assert module.agent_scope_count_advancement_items(None) == 0
        assert module.agent_scope_count_advancement_items(items, claimed_by="peer-a") == 1
        assert module.agent_scope_count_advancement_items(items, claimed_by="__unclaimed__") == 2
        assert module.agent_scope_item_matches_agent_or_unclaimed(items[0], agent_id="peer-a") is True
        assert module.agent_scope_item_matches_agent_or_unclaimed(items[2], agent_id="peer-a") is False
        assert module.agent_scope_item_matches_agent_or_unclaimed(items[2], agent_id=None) is True
        assert module._selectable_unclaimed_advancement_count(
            {"executable_backlog_items": items}
        ) == 2
        assert module._selectable_unclaimed_advancement_count(
            {"unclaimed_priority_open_items": [items[1]]}
        ) == 1


def test_frontier_hint_precedence_and_negative_cases():
    from loopx.control_plane.agents import agent_scope

    identity = {"agent_id": "peer-a", "agent_model": "peer_v1"}
    assert agent_scope._agent_lane_frontier_hint(
        goal_id="g1",
        agent_identity=identity,
        agent_todo_summary={},
        agent_lane_next_action=None,
        agent_scope_frontier={
            "action": "successor_replan_required",
            "dependency_cycle_candidates": [{"todo_id": "todo_cycle1"}],
        },
        work_lane_contract=None,
    ) is None

    cleared_hint = agent_scope._agent_lane_frontier_hint(
        goal_id="g1",
        agent_identity=identity,
        agent_todo_summary={},
        agent_lane_next_action=None,
        agent_scope_frontier={
            "action": "successor_replan_required",
            "cleared_without_successor_handoff_gates": [{"todo_id": "todo_cleared1"}],
            "deferred_resume_candidates": [{"todo_id": "todo_deferred1"}],
        },
        work_lane_contract=None,
    )
    assert cleared_hint is not None
    assert cleared_hint["decision"] == "record_no_followup"
    assert cleared_hint["target_todo_id"] == "todo_cleared1"

    wait_hint = agent_scope._agent_lane_frontier_hint(
        goal_id="g1",
        agent_identity=identity,
        agent_todo_summary={},
        agent_lane_next_action=None,
        agent_scope_frontier={
            "action": "agent_scope_wait",
            "blocked_todo_wait_candidates": [{"todo_id": "todo_blocked1"}],
            "other_agent_claimed_items": [{"todo_id": "todo_other1"}],
        },
        work_lane_contract=None,
    )
    assert wait_hint is not None
    assert wait_hint["decision"] == "quiet_noop_blocker"
    assert wait_hint["reason_code"] == "current_agent_blocker"
    assert wait_hint["target_todo_id"] == "todo_blocked1"

    empty_wait_hint = agent_scope._agent_lane_frontier_hint(
        goal_id="g1",
        agent_identity=identity,
        agent_todo_summary={},
        agent_lane_next_action=None,
        agent_scope_frontier={"action": "agent_scope_wait"},
        work_lane_contract=None,
    )
    assert empty_wait_hint is not None
    assert empty_wait_hint["decision"] == "add_next_advancement"
    assert empty_wait_hint["reason_code"] == "no_current_agent_advancement_todo"

    assert agent_scope._agent_lane_frontier_hint(
        goal_id="g1",
        agent_identity=None,
        agent_todo_summary={},
        agent_lane_next_action=None,
        agent_scope_frontier=None,
        work_lane_contract=None,
    ) is None

    claim_hint = agent_scope._agent_lane_frontier_hint(
        goal_id="g1",
        agent_identity=identity,
        agent_todo_summary={},
        agent_lane_next_action={
            "todo_id": "todo_unowned1",
            "selected_by": "unclaimed_todo",
        },
        agent_scope_frontier=None,
        work_lane_contract=None,
    )
    assert claim_hint is not None
    assert claim_hint["decision"] == "claim_unowned_in_scope"
    assert claim_hint["target_todo_id"] == "todo_unowned1"
    assert "todo claim --goal-id g1 --todo-id todo_unowned1" in str(claim_hint["next_cli_action"])

    monitor_only_hint = agent_scope._agent_lane_frontier_hint(
        goal_id="g1",
        agent_identity=identity,
        agent_todo_summary={
            "current_agent_claimed_advancement_count": 0,
            "current_agent_claimed_monitor_count": 1,
            "executable_backlog_items": [],
        },
        agent_lane_next_action=None,
        agent_scope_frontier=None,
        work_lane_contract={"lane": "continuous_monitor"},
    )
    assert monitor_only_hint is not None
    assert monitor_only_hint["reason_code"] == "only_current_agent_monitor_work_remains"
    assert monitor_only_hint["quiet_noop_allowed"] is True


def test_frontier_candidate_selectors_and_handoff_gates_parity():
    from loopx.control_plane.agents import agent_scope, agent_scope_frontier

    summary = {
        "deferred_resume_candidates": [
            {
                "todo_id": "todo_ready_1",
                "index": 2,
                "status": "deferred",
                "done": False,
                "resume_ready": True,
                "claimed_by": "peer-a",
                "text": "  [P0] Ready deferred item  ",
            },
            {
                "todo_id": "todo_ready_1",
                "index": 2,
                "status": "deferred",
                "done": False,
                "resume_ready": True,
                "claimed_by": "peer-a",
                "text": "  [P0] Ready deferred item  ",
            },
            {
                "todo_id": "todo_excluded_deferred",
                "index": 1,
                "status": "deferred",
                "done": False,
                "resume_ready": True,
                "excluded_agents": ["peer-a"],
                "text": "[P0] Excluded deferred item",
            },
        ],
        "current_agent_monitor_blocked_resume_candidates": [
            {
                "todo_id": "todo_mon_blocked",
                "index": 1,
                "status": "deferred",
                "done": False,
                "task_class": "advancement_task",
                "resume_ready": False,
                "blocking_monitor_todo_id": "todo_mon_1",
                "text": "Blocked by monitor",
            },
        ],
        "handoff_gates": [
            {
                "todo_id": "todo_gate_1",
                "index": 1,
                "gate_state": "blocking",
                "excluded_agents": ["peer-a"],
                "claimed_by": "peer-b",
                "text": "  Peer B gate  ",
            },
            {
                "todo_id": "todo_gate_cleared",
                "index": 2,
                "gate_state": "cleared_without_successor",
                "excluded_agents": ["peer-a"],
                "text": "Cleared gate",
            },
        ],
        "route_continuation_replan_candidates": [
            {
                "todo_id": "todo_route_1",
                "index": 1,
                "route_id": "route-a",
                "route_continuation_reason": "stale_handoff",
                "text": "Continue route A",
            },
            {
                "todo_id": "todo_route_ignored",
                "index": 2,
                "route_continuation_replan_required": False,
                "text": "Not required",
            },
        ],
    }

    for module in (agent_scope_frontier, agent_scope):
        deferred = module._agent_scope_deferred_resume_candidates(summary, agent_id="peer-a")
        assert [item["todo_id"] for item in deferred] == ["todo_ready_1"]

        mon_blocked = module._agent_scope_monitor_blocked_resume_candidates(summary, agent_id="peer-a")
        assert [item["todo_id"] for item in mon_blocked] == ["todo_mon_blocked"]
        assert mon_blocked[0]["blocking_monitor_todo_id"] == "todo_mon_1"
        assert module._agent_scope_monitor_blocked_resume_candidates(None, agent_id="peer-a") == []

        blocking_gates = module.agent_scope_blocking_handoff_gates(summary, agent_id="peer-a")
        assert [item["todo_id"] for item in blocking_gates] == ["todo_gate_1"]
        assert blocking_gates[0]["text"] == "Peer B gate"
        assert module.agent_scope_blocking_handoff_gates(summary, agent_id=None) == []

        route_candidates = module._agent_scope_route_continuation_replan_candidates(summary, agent_id="peer-a")
        assert [item["todo_id"] for item in route_candidates] == ["todo_route_1"]
        assert route_candidates[0]["route_continuation_replan_required"] is True
        assert route_candidates[0]["route_id"] == "route-a"


def test_goal_route_hint_accepts_list_tuple_and_set_handoff_exclusions_without_mutation():
    import copy

    results: list[dict] = []
    for container in (["a"], ("a",), {"a"}, frozenset({"a"})):
        summary = {
            "handoff_gates": [
                {
                    "todo_id": "todo_handoff_blocked",
                    "gate_state": "blocking",
                    "excluded_agents": container,
                    "text": "Handoff blocked for agent a",
                }
            ]
        }
        before = copy.deepcopy(summary)
        hint = build_goal_route_hint(
            agent_identity={"agent_id": "a"},
            agent_todo_summary=summary,
            agent_lane_next_action=None,
            agent_scope_frontier=None,
            agent_lane_frontier_hint=None,
            active_state_next_action=None,
            latest_run_recommended_action=None,
            selected_recommended_action=None,
        )
        assert hint is not None
        assert summary == before
        assert hint["route_decision"] == "wait_or_reassign_other_agent_lane"
        assert hint["counts"]["blocking_handoff_gate_count"] == 1
        assert [gate["todo_id"] for gate in hint["blocking_handoff_gates"]] == [
            "todo_handoff_blocked"
        ]
        results.append(hint)
    for result in results[1:]:
        assert result == results[0]
