from __future__ import annotations

from loopx.control_plane.agents import agent_scope, agent_scope_frontier


def test_agent_scope_wire_slices_omit_unrelated_summary_fields(monkeypatch) -> None:
    captured: list[dict[str, object]] = []

    def fake_rpc(method: str, params: dict[str, object]) -> dict[str, object]:
        assert method == "agents.scope.evaluate"
        captured.append(params)
        action = params["action"]
        if action in {
            "deferred_resume_candidates",
            "monitor_blocked_resume_candidates",
            "blocking_handoff_gates",
            "route_continuation_replan_candidates",
        }:
            return {"result": []}
        return {"result": None}

    monkeypatch.setattr(agent_scope, "effect_runtime_projection_result", fake_rpc)
    monkeypatch.setattr(agent_scope_frontier, "effect_runtime_projection_result", fake_rpc)

    bloated_agent_summary: dict[str, object] = {
        "goal_acceptance_contract": {"criteria": ["x" * 1024]},
        "todo_succession_warning": {"items": ["y" * 1024]},
        "completed_without_successor_items": [{"todo_id": "todo_done"}],
        "recent_completed_advancement_items": [{"todo_id": "todo_recent"}],
        "claimed_open_items": [{"todo_id": "todo_open"}],
        "deferred_resume_candidates": [{"todo_id": "todo_def"}],
        "monitor_blocked_resume_candidates": [{"todo_id": "todo_mon"}],
        "handoff_gates": [{"todo_id": "todo_gate"}],
        "route_continuation_replan_candidates": [{"todo_id": "todo_route"}],
        "claim_scope": {"agent_id": "agent-a"},
        "executable_backlog_items": [{"todo_id": "todo_exec"}],
        "first_executable_items": [{"todo_id": "todo_first"}],
    }
    bloated_user_summary: dict[str, object] = {
        "unrelated_blob": "z" * 2048,
        "gate_open_items": [{"todo_id": "todo_user_gate"}],
        "other_agent_scoped_open_count": 1,
    }

    agent_scope_frontier._agent_scope_deferred_resume_candidates(bloated_agent_summary, agent_id="agent-a")
    agent_scope_frontier._agent_scope_monitor_blocked_resume_candidates(bloated_agent_summary, agent_id="agent-a")
    agent_scope_frontier.agent_scope_blocking_handoff_gates(bloated_agent_summary, agent_id="agent-a")
    agent_scope_frontier._agent_scope_route_continuation_replan_candidates(bloated_agent_summary, agent_id="agent-a")
    agent_scope._scoped_user_gate_fallback(
        bloated_user_summary,
        bloated_agent_summary,
        capability_gate={"runnable_candidates": [{"todo_id": "todo_cap"}]},
    )
    agent_scope._agent_scoped_user_todo_override(
        state="operator_gate",
        item={"todo_id": "todo_user_gate"},
        user_todo_summary=bloated_user_summary,
        agent_todo_summary=bloated_agent_summary,
        agent_identity={"agent_id": "agent-a"},
    )
    agent_scope._agent_lane_frontier_hint(
        goal_id="goal-a",
        agent_identity={"agent_id": "agent-a"},
        agent_todo_summary=bloated_agent_summary,
        agent_lane_next_action=None,
        agent_scope_frontier=None,
        work_lane_contract=None,
    )
    agent_scope._agent_scope_no_candidate_frontier(
        agent_identity={"agent_id": "agent-a"},
        agent_todo_summary=bloated_agent_summary,
        agent_lane_next_action=None,
        work_lane_contract=None,
        candidate_should_run=True,
    )

    assert len(captured) == 8
    forbidden = {
        "goal_acceptance_contract",
        "todo_succession_warning",
        "completed_without_successor_items",
        "recent_completed_advancement_items",
        "claimed_open_items",
    }
    for call in captured:
        summary = call["agent_todo_summary"]
        assert isinstance(summary, dict)
        assert forbidden.isdisjoint(summary.keys()), (call["action"], summary.keys())
        if "user_todo_summary" in call:
            assert "unrelated_blob" not in call["user_todo_summary"]

    by_action = {call["action"]: call for call in captured}
    assert set(by_action["deferred_resume_candidates"]["agent_todo_summary"]) == {"deferred_resume_candidates"}
    assert set(by_action["monitor_blocked_resume_candidates"]["agent_todo_summary"]) == {"monitor_blocked_resume_candidates"}
    assert set(by_action["blocking_handoff_gates"]["agent_todo_summary"]) == {"handoff_gates"}
    assert set(by_action["route_continuation_replan_candidates"]["agent_todo_summary"]) == {"route_continuation_replan_candidates"}
    assert "executable_backlog_items" not in by_action["scoped_user_gate_fallback"]["agent_todo_summary"]
