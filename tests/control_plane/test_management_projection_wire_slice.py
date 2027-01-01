from __future__ import annotations

from copy import deepcopy
import json

from loopx.control_plane.agents import management_projection as projection


def test_management_wire_preserves_both_typescript_views(monkeypatch) -> None:
    rpc = projection.effect_runtime_result
    captured = {}

    def observe(method, params):
        captured[method.rsplit(".", 1)[1]] = params
        # Compare exactly the same timestamp, capability and execution inputs.
        expected = rpc(method, {**params, "status_payload": status})
        actual = rpc(method, params)
        assert actual == expected
        return actual

    monkeypatch.setattr(projection, "effect_runtime_result", observe)
    prose = "核" * 4096
    todo = {"todo_id": "todo_open", "status": "open", "claimed_by": "agent-a", "text": prose,
            "priority": "P0", "required_write_scopes": ["src"], "note": "retain this evidence"}
    legacy = {"index": 5, "claimed_by": "agent-b", "status": "done", "title": "old"}
    group = {
        "goal_acceptance_contract": {"blob": prose},
        "first_open_items": [todo],
        "backlog_items": [legacy],
    }
    status = {
        "run_history": {"goals": [{"id": "goal-a", "coordination": {"registered_agents": ["agent-a"]}}]},
        "attention_queue": {"items": [
            {"goal_id": "goal-a", "user_todos": {"items": [{"text": prose}]},
             "autonomous_replan_obligation": {"blob": prose}, "agent_todos": group,
             "project_asset": {"agent_todos": {"items": [{**legacy, "title": "new", "status": "open"}]},
                               "agent_lane_next_action": {**todo, "selected_by": "current"}}},
            {"goal_id": "missing", "todo_source": "unavailable", "agent_todos": group},
        ]},
        "todo_index": {"unavailable_goal_ids": ["held"], "items": [
            {**todo, "goal_id": "goal-b", "role": "agent"},
            {**todo, "goal_id": "held", "role": "agent"},
            {**todo, "goal_id": "user", "role": "user"},
            {**todo, "goal_id": "log", "role": "agent", "source": "rollout_event_log"},
        ]},
    }
    before = deepcopy(status)
    goals = projection.projected_agent_goals(status)
    assert set(goals) == {"goal-a", "goal-b"}
    assert goals["goal-a"]["agent-a"]["open_todo_ids"] == ["todo_open"]
    assert "agent-b" in goals["goal-a"]  # Equal indexes, distinct fallback identities.
    assert projection.build_agent_management_projection(status)["agents"]
    assert status == before
    for request in captured.values():
        row = request["status_payload"]["attention_queue"]["items"][0]
        assert "user_todos" not in row and "autonomous_replan_obligation" not in row
        assert "goal_acceptance_contract" not in row["agent_todos"]
    assert prose not in json.dumps(captured["goals"], ensure_ascii=False)
    assert prose in json.dumps(captured["build"], ensure_ascii=False)
