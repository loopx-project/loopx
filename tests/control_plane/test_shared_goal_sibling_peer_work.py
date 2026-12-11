"""Tests for O(1)-bounded shared-Goal sibling peer work projection and steering awareness."""

from __future__ import annotations

from pathlib import Path

from loopx.control_plane.goals import peer_coordination_digest_source as pcs
from loopx.extensions.lark.managed_inbox_steering import format_mention_steering_message


def test_single_agent_goal_returns_none_with_zero_overhead(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        "loopx.history.load_registry",
        lambda _path: {"goals": [{"id": "g1", "coordination": {"registered_agents": ["worker-a"]}}]},
    )
    result = pcs.project_shared_goal_sibling_peer_work(
        registry_path=tmp_path / "registry.json",
        runtime_root=tmp_path / "runtime",
        goal_id="g1",
        agent_id="worker-a",
    )
    assert result is None
    assert pcs.format_shared_goal_sibling_peer_work_guidance(result) == ""


def test_shared_goal_ranks_active_leased_and_highest_priority_sibling_work(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        "loopx.history.load_registry",
        lambda _path: {
            "goals": [{"id": "g1", "coordination": {"registered_agents": ["worker-a", "supervisor-b"]}}]
        },
    )
    monkeypatch.setattr(
        "loopx.control_plane.todos.list_readback.list_goal_todos",
        lambda **_kwargs: {
            "todos": [
                {
                    "todo_id": "todo_own",
                    "status": "open",
                    "done": False,
                    "priority": "P0",
                    "claimed_by": "worker-a",
                    "title": "Caller own task should be excluded",
                },
                {
                    "todo_id": "todo_done",
                    "status": "done",
                    "done": True,
                    "priority": "P0",
                    "claimed_by": "supervisor-b",
                    "title": "Done sibling task should be excluded",
                },
                {
                    "todo_id": "todo_sib_p1",
                    "status": "open",
                    "done": False,
                    "priority": "P1",
                    "claimed_by": "supervisor-b",
                    "title": "Unleased P1 sibling task in /Users/dev/private/repo",
                },
                {
                    "todo_id": "todo_sib_p0_leased",
                    "status": "open",
                    "done": False,
                    "priority": "P0",
                    "claimed_by": "supervisor-b",
                    "title": "Active leased P0 task",
                },
            ]
        },
    )
    monkeypatch.setattr(
        pcs,
        "_active_lease_todo_ids",
        lambda **_kwargs: {"todo_sib_p0_leased"},
    )
    projection = pcs.project_shared_goal_sibling_peer_work(
        registry_path=tmp_path / "registry.json",
        runtime_root=tmp_path / "runtime",
        goal_id="g1",
        agent_id="worker-a",
    )
    assert projection is not None
    assert projection["read_only"] is True
    assert projection["grants_authority"] is False
    assert projection["sibling_peer_count"] == 1
    assert [item["todo_id"] for item in projection["items"]] == [
        "todo_sib_p0_leased",
        "todo_sib_p1",
    ]
    assert projection["items"][0]["lease_active"] is True
    assert "/Users/dev/private/repo" not in projection["items"][1]["title"]
    assert "<path>" in projection["items"][1]["title"]

    guidance = pcs.format_shared_goal_sibling_peer_work_guidance(projection)
    assert len(guidance.encode("utf-8")) <= pcs.SHARED_GOAL_SIBLING_PEER_WORK_MAX_BYTES
    assert "todo_sib_p0_leased" in guidance
    assert "supervisor-b leased" in guidance

    steering_msg = format_mention_steering_message(
        {"message_id": "om_1", "content": "@Bot help with task", "attachment_count": 0},
        route="updates",
        registry_path=tmp_path / "registry.json",
        runtime_root=tmp_path / "runtime",
        goal_id="g1",
        agent_id="worker-a",
        agent_scoped=True,
        sibling_peer_work_guidance=guidance,
    )
    assert "Shared-Goal sibling peers own open Todos" in steering_msg
    assert "todo_sib_p0_leased" in steering_msg
    assert "@Bot help with task" in steering_msg


def test_many_agents_and_todos_stay_strictly_bounded_under_byte_cap(tmp_path: Path, monkeypatch) -> None:
    """Even with 50 sibling agents and 200 open Todos, rendered guidance stays <= 600 bytes."""
    agents = ["worker-0", *(f"peer-{idx:02d}" for idx in range(1, 51))]
    todos = [
        {
            "todo_id": f"todo_{idx:04d}",
            "status": "open",
            "done": False,
            "priority": f"P{idx % 4}",
            "claimed_by": f"peer-{(idx % 50) + 1:02d}",
            "title": f"Long sibling task title #{idx} " + ("x" * 120),
        }
        for idx in range(200)
    ]
    monkeypatch.setattr(
        "loopx.history.load_registry",
        lambda _path: {
            "goals": [{"id": "big-goal", "coordination": {"registered_agents": agents}}]
        },
    )
    monkeypatch.setattr(
        "loopx.control_plane.todos.list_readback.list_goal_todos",
        lambda **_kwargs: {"todos": todos},
    )
    monkeypatch.setattr(pcs, "_active_lease_todo_ids", lambda **_kwargs: {"todo_0004", "todo_0008"})

    projection = pcs.project_shared_goal_sibling_peer_work(
        registry_path=tmp_path / "registry.json",
        runtime_root=tmp_path / "runtime",
        goal_id="big-goal",
        agent_id="worker-0",
    )
    assert projection is not None
    assert projection["sibling_peer_count"] == 50
    assert projection["total_sibling_open_todos"] == 200
    assert len(projection["items"]) == pcs.SHARED_GOAL_SIBLING_PEER_WORK_MAX_ITEMS
    assert projection["omitted_count"] == 196
    # Active-leased items must rank first despite 200 open Todos.
    assert [item["todo_id"] for item in projection["items"][:2]] == ["todo_0004", "todo_0008"]

    guidance = pcs.format_shared_goal_sibling_peer_work_guidance(projection)
    assert len(guidance.encode("utf-8")) <= pcs.SHARED_GOAL_SIBLING_PEER_WORK_MAX_BYTES
    assert "more across 50 peers" in guidance
    assert "todo_0004" in guidance
