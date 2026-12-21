from __future__ import annotations

from typing import Any

import loopx.control_plane.agents.agent_scope as agent_scope
import loopx.control_plane.agents.agent_scope_frontier as agent_scope_frontier


def _bloated_agent_todo_summary() -> dict[str, object]:
    return {
        "goal_acceptance_contract": {"blob": "x" * 20000},
        "todo_succession_warning": {"blob": "y" * 10000},
        "completed_without_successor_items": [{"text": "z" * 5000}],
        "recent_completed_advancement_items": [{"text": "w" * 5000}],
        "claimed_open_items": [{"text": "q" * 5000}],
        "claimed_by_others_items": [{"text": "r" * 5000}],
        "current_agent_claimed_advancement_count": 0,
        "current_agent_claimed_monitor_count": 1,
        "executable_backlog_items": [],
        "first_executable_items": [],
        "unclaimed_priority_open_items": [],
        "monitor_due_items": [],
        "monitor_open_items": [],
        "deferred_resume_candidates": [],
        "monitor_blocked_resume_candidates": [],
        "handoff_gates": [],
        "route_continuation_replan_candidates": [],
        "claim_scope": {"agent_id": "agent-a"},
    }


def test_frontier_candidate_helpers_strip_unused_summary_fields(monkeypatch) -> None:
    captured: list[tuple[str, dict[str, Any]]] = []

    def fake_projection(method: str, payload: dict[str, Any]) -> dict[str, object]:
        captured.append((method, payload))
        return {"result": []}

    monkeypatch.setattr(
        agent_scope_frontier, "effect_runtime_projection_result", fake_projection
    )
    summary = _bloated_agent_todo_summary()
    assert agent_scope_frontier._agent_scope_deferred_resume_candidates(summary, agent_id="agent-a") == []
    assert agent_scope_frontier._agent_scope_monitor_blocked_resume_candidates(summary, agent_id="agent-a") == []
    assert agent_scope_frontier.agent_scope_blocking_handoff_gates(summary, agent_id="agent-a") == []
    assert agent_scope_frontier._agent_scope_route_continuation_replan_candidates(summary, agent_id="agent-a") == []

    assert len(captured) == 4
    for method, payload in captured:
        assert method == "agents.scope.evaluate"
        sent_summary = payload["agent_todo_summary"]
        assert "goal_acceptance_contract" not in sent_summary
        assert "todo_succession_warning" not in sent_summary
        assert "completed_without_successor_items" not in sent_summary
        assert "recent_completed_advancement_items" not in sent_summary
        assert "claimed_open_items" not in sent_summary
        assert len(sent_summary) <= 3


def test_agent_scope_policy_helpers_strip_unused_summary_fields(monkeypatch) -> None:
    captured: list[dict[str, Any]] = []

    def fake_projection(_method: str, payload: dict[str, Any]) -> dict[str, object]:
        captured.append(payload)
        return {"result": None}

    monkeypatch.setattr(agent_scope, "effect_runtime_projection_result", fake_projection)
    summary = _bloated_agent_todo_summary()
    identity = {"agent_id": "agent-a"}
    user_summary = {"open_count": 1, "gate_open_items": []}

    agent_scope._scoped_user_gate_fallback(user_summary, summary)
    agent_scope._agent_scoped_user_todo_override(
        state="operator_gate",
        item={"operator_question": None, "missing_gates": [], "extra_huge_blob": "x" * 10000},
        user_todo_summary=user_summary,
        agent_todo_summary=summary,
        agent_identity=identity,
    )
    agent_scope._agent_lane_frontier_hint(
        goal_id="demo-goal",
        agent_identity=identity,
        agent_todo_summary=summary,
        agent_lane_next_action=None,
        agent_scope_frontier=None,
        work_lane_contract=None,
    )
    agent_scope._agent_scope_no_candidate_frontier(
        agent_identity=identity,
        agent_todo_summary=summary,
        agent_lane_next_action=None,
        work_lane_contract=None,
        candidate_should_run=True,
    )

    assert len(captured) == 4
    for payload in captured:
        sent_summary = payload["agent_todo_summary"]
        assert "goal_acceptance_contract" not in sent_summary
        assert "todo_succession_warning" not in sent_summary
        assert "completed_without_successor_items" not in sent_summary
        assert "recent_completed_advancement_items" not in sent_summary
        assert "claimed_open_items" not in sent_summary
        assert "claimed_by_others_items" not in sent_summary
    override_payload = next(p for p in captured if p["action"] == "agent_scoped_user_todo_override")
    assert "extra_huge_blob" not in override_payload["item"]
