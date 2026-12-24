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


def test_management_build_wire_slices_unconsumed_groups_and_row_prose(monkeypatch) -> None:
    rpc = projection.effect_runtime_result
    captured: list[dict[str, object]] = []

    def observe(method, params):
        captured.append(params)
        expected = rpc(method, {**params, "status_payload": status})
        actual = rpc(method, params)
        assert actual == expected
        return actual

    monkeypatch.setattr(projection, "effect_runtime_result", observe)
    big_prose = "长" * 4096
    titled_todo = {
        "todo_id": "todo_titled01",
        "status": "open",
        "claimed_by": "agent-a",
        "title": "Compact title",
        "text": big_prose,
        "priority": "P1",
        "evidence": big_prose,
        "note": big_prose,
        "validation_command": ["echo", big_prose],
        "resume_condition": {"blob": big_prose},
        "workspace_ref": {"kind": "worktree", "label": "wt-a", "extra": big_prose},
        "handoff_note": {"handoff_id": "ho-1", "evidence_refs": ["ev-1"], "summary": big_prose},
        "review_materials": [{"label": "doc-1", "path": "docs/a.md", "body": big_prose}],
    }
    status = {
        "run_history": {"goals": [{"id": "goal-a", "coordination": {"registered_agents": ["agent-a"]}}]},
        "attention_queue": {"items": [{
            "goal_id": "goal-a",
            "agent_todos": {
                "items": [titled_todo],
                "recent_completed_advancement_items": [{**titled_todo, "todo_id": "todo_done01", "status": "done"}],
                "completed_without_successor_items": [{**titled_todo, "todo_id": "todo_done02", "status": "done"}],
            },
        }]},
        "todo_index": {"items": [{**titled_todo, "goal_id": "goal-a", "role": "agent"}]},
    }
    projection.build_agent_management_projection(status)
    assert len(captured) == 1
    wire_json = json.dumps(captured[0]["status_payload"], ensure_ascii=False)
    assert big_prose not in wire_json
    wire_group = captured[0]["status_payload"]["attention_queue"]["items"][0]["agent_todos"]
    assert "recent_completed_advancement_items" not in wire_group
    assert "completed_without_successor_items" not in wire_group
    assert wire_group["items"][0]["evidence"] is True
    assert wire_group["items"][0]["note"] is True


def test_long_todo_chain_wire_slices_summary_to_consumed_fields(monkeypatch) -> None:
    from loopx.control_plane.goals.goal_frontier import long_todo_chain

    real_rpc = long_todo_chain.effect_runtime_result
    captured: list[dict[str, object]] = []
    huge_prose = "链" * 4096
    full_summary = {
        "current_agent_claimed_open_count": 16,
        "unclaimed_open_count": 2,
        "advancement_frontier_revision_index": None,
        "items": [{"todo_id": "todo_001", "text": huge_prose}],
        "backlog_items": [{"todo_id": "todo_001", "text": huge_prose}],
    }
    source_items = [
        {
            "todo_id": f"todo_{idx:03d}",
            "status": "open",
            "task_class": "advancement_task",
            "claimed_by": "agent-a",
            "priority": "P1",
        }
        for idx in range(16)
    ]

    def observe(method, params):
        captured.append(params)
        expected = real_rpc(method, {**params, "summary": full_summary})
        actual = real_rpc(method, params)
        assert actual == expected
        return actual

    monkeypatch.setattr(long_todo_chain, "effect_runtime_result", observe)
    obs, decision = long_todo_chain.evaluate_long_todo_chain(
        agent_todo_summary=full_summary,
        agent_counts={"open": 18},
        frontier_counts={
            "current_agent_claimed_advancement_count": 16,
            "unclaimed_advancement_count": 2,
        },
        agent_id="agent-a",
        agent_todo_source_items=source_items,
    )
    assert obs is not None and obs.trigger_count == 16
    assert decision is not None
    assert len(captured) == 1
    assert huge_prose not in json.dumps(captured[0], ensure_ascii=False)
    assert set(captured[0]["summary"].keys()) == {
        "current_agent_claimed_open_count",
        "unclaimed_open_count",
        "advancement_frontier_revision_index",
    }
