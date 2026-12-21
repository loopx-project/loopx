from __future__ import annotations

from typing import Any

import loopx.control_plane.agents.management_projection as management_projection
import loopx.control_plane.agents.supervisor as supervisor
import loopx.control_plane.goals.goal_frontier.long_todo_chain as long_todo_chain


def test_long_todo_chain_projects_only_required_summary_keys(monkeypatch) -> None:
    captured: list[dict[str, Any]] = []

    def fake_rpc(_method: str, payload: dict[str, Any]) -> dict[str, object]:
        captured.append(payload)
        return {"observation": None, "decision": None}

    monkeypatch.setattr(long_todo_chain, "effect_runtime_result", fake_rpc)
    summary = {
        "current_agent_claimed_open_count": 2,
        "unclaimed_open_count": 1,
        "advancement_frontier_revision_index": {"global": {"complete": True}},
        "goal_acceptance_contract": {"blob": "x" * 20000},
        "claimed_open_items": [{"text": "y" * 5000}],
    }
    long_todo_chain.evaluate_long_todo_chain(
        agent_todo_summary=summary,
        agent_counts={"open": 3},
        frontier_counts={"current_agent_claimed_advancement_count": 2, "unclaimed_advancement_count": 1},
        agent_id="agent-a",
    )
    assert len(captured) == 1
    sent_summary = captured[0]["summary"]
    assert set(sent_summary.keys()) == {
        "current_agent_claimed_open_count",
        "unclaimed_open_count",
        "advancement_frontier_revision_index",
    }


def test_management_projection_strips_non_todo_attention_queue_bloat() -> None:
    status_payload = {
        "run_history": {"goals": [{"id": "g1", "coordination": {"registered_agents": ["agent-a"]}}]},
        "attention_queue": {
            "items": [
                {
                    "goal_id": "g1",
                    "todo_source": "canonical",
                    "latest_runs": [{"blob": "x" * 10000}],
                    "user_todos": {"blob": "y" * 10000},
                    "agent_todos": {
                        "goal_acceptance_contract": {"blob": "z" * 20000},
                        "todo_succession_warning": {"blob": "w" * 10000},
                        "claimed_open_items": [{"todo_id": "todo_1", "claimed_by": "agent-a"}],
                    },
                    "project_asset": {
                        "latest_runs": [{"blob": "q" * 10000}],
                        "agent_todos": {
                            "goal_acceptance_contract": {"blob": "r" * 20000},
                            "backlog_items": [{"todo_id": "todo_2"}],
                        },
                    },
                }
            ]
        },
    }
    sliced = management_projection._status_projection_input(status_payload)
    item = sliced["attention_queue"]["items"][0]
    assert "latest_runs" not in item
    assert "user_todos" not in item
    assert "goal_acceptance_contract" not in item["agent_todos"]
    assert "todo_succession_warning" not in item["agent_todos"]
    assert item["agent_todos"]["claimed_open_items"] == [{"todo_id": "todo_1", "claimed_by": "agent-a"}]
    assert "latest_runs" not in item["project_asset"]
    assert "goal_acceptance_contract" not in item["project_asset"]["agent_todos"]
    assert item["project_asset"]["agent_todos"]["backlog_items"] == [{"todo_id": "todo_2"}]


def test_supervisor_slices_goal_and_attention_queue_bloat(monkeypatch) -> None:
    captured: list[dict[str, Any]] = []

    def fake_rpc(_method: str, payload: dict[str, Any]) -> dict[str, object]:
        captured.append(payload)
        return {"result": None}

    monkeypatch.setattr(supervisor, "effect_runtime_result", fake_rpc)
    supervisor.peer_supervisor_for_goal(
        {
            "id": "g1",
            "objective": "x" * 10000,
            "coordination": {
                "supervisor": {"agent_id": "sup-1", "supervised_agents": ["w-1"]},
                "registered_agents": ["sup-1", "w-1"],
                "extra_large_blob": "y" * 10000,
            },
        }
    )
    assert captured[0]["goal"] == {
        "coordination": {
            "supervisor": {"agent_id": "sup-1", "supervised_agents": ["w-1"]},
            "registered_agents": ["sup-1", "w-1"],
        }
    }

    sliced = supervisor._status_slice(
        {
            "ok": True,
            "attention_queue": {
                "items": [
                    {
                        "goal_id": "g1",
                        "status": "active",
                        "waiting_on": "codex",
                        "severity": "normal",
                        "recommended_action": "continue",
                        "agent_todos": {"blob": "z" * 50000},
                        "user_todos": {"open": 2, "open_count": 2, "items": [{"text": "big"}]},
                        "project_asset": {
                            "agent_todos": {"blob": "q" * 50000},
                            "user_todos": {"open": 1, "items": [{"text": "big2"}]},
                        },
                    }
                ]
            },
        }
    )
    item = sliced["attention_queue"]["items"][0]
    assert "agent_todos" not in item
    assert item["user_todos"] == {"open": 2, "open_count": 2}
    assert item["project_asset"] == {"user_todos": {"open": 1}}
