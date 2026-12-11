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


def test_unavailable_todo_provider_degrades_gracefully_for_idle_and_running_mention_delivery(
    tmp_path: Path, monkeypatch
) -> None:
    """Optional sibling guidance must omit itself rather than blocking admitted Lark mentions."""
    import json
    from unittest.mock import Mock

    from loopx.control_plane.coordination.local_authority import (
        LocalCoordinationAuthorityUnavailable,
    )
    from loopx.extensions.lark import managed_inbox_steering as steering
    from loopx.extensions.lark.event_inbox import ingest_lark_event_inbox

    # Setup a 2-agent shared Goal registry whose SQLite authority DB is missing/unavailable.
    project = tmp_path / "project"
    runtime = tmp_path / "runtime"
    cfg_dir = project / ".loopx" / "config"
    cfg_dir.mkdir(parents=True)
    registry_path = project / ".loopx" / "registry.json"
    state_file = project / ".codex" / "goals" / "shared-demo" / "ACTIVE_GOAL_STATE.md"
    state_file.parent.mkdir(parents=True)
    state_file.write_text("# Goal\n", encoding="utf-8")
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": "loopx_registry_v1",
                "goals": [
                    {
                        "id": "shared-demo",
                        "repo": str(project),
                        "state_file": str(state_file),
                        "status": "active",
                        "coordination": {
                            "agent_model": "peer_v1",
                            "registered_agents": ["worker-a", "supervisor-b"],
                            "storage_target": {
                                "schema_version": "loopx_new_goal_storage_target_v1",
                                "provider": "sqlite",
                                "handoff_mode": "hard_lease",
                            },
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    inbox_cfg = cfg_dir / "inbox.json"
    inbox_cfg.write_text(
        json.dumps(
            {
                "schema_version": "lark_event_inbox_config_v0",
                "enabled": True,
                "route_key": "updates",
                "inbox_dir": ".loopx/inbox/updates",
                "capture_scope": "configured_chat_all",
                "reply": {
                    "enabled": True,
                    "sender_profile": "bot-profile",
                    "sender_identity": "bot",
                    "bot_display_name": "Bot",
                    "bot_app_id": "cli_test",
                    "chat_id": "oc_updates",
                    "placement_policy": "source_context",
                },
            }
        ),
        encoding="utf-8",
    )
    assert (
        ingest_lark_event_inbox(
            project=project,
            config_path=inbox_cfg,
            events=[
                {
                    "schema_version": "lark_event_inbox_event_v0",
                    "event_id": "evt_idle_1",
                    "message_id": "om_idle_1",
                    "route_key": "updates",
                    "content": "@Bot idle mention during provider outage",
                    "mentions": [{"name": "Bot", "id": {"open_id": "cli_test"}}],
                }
            ],
            execute=True,
        )["accepted_count"]
        == 1
    )

    # Real unavailable SQLite provider (missing DB) degrades cleanly to None.
    assert (
        pcs.project_shared_goal_sibling_peer_work(
            registry_path=registry_path,
            runtime_root=runtime,
            goal_id="shared-demo",
            agent_id="worker-a",
        )
        is None
    )

    # Also verify explicit LocalCoordinationAuthorityUnavailable on both idle and running entrypoints.
    def _raise_unavailable(**_kwargs):
        raise LocalCoordinationAuthorityUnavailable(
            "local SQLite authority file is missing",
            code="local_authority_provider_missing",
            payload={"reason_code": "local_authority_provider_missing"},
        )

    monkeypatch.setattr("loopx.control_plane.todos.list_readback.list_goal_todos", _raise_unavailable)
    monkeypatch.setattr(
        steering,
        "_resolve_route_inbox",
        lambda _svc, _act, _route: (registry_path, runtime, {"control_plane": {}}, project, inbox_cfg),
    )
    monkeypatch.setattr(steering, "_resolve_lark_activation", lambda *_a, **_kw: {"ok": True})
    monkeypatch.setattr(steering, "emit_processing_feedback", lambda *_a, **_kw: None)
    monkeypatch.setattr(steering, "_record_managed_delivery_binding", lambda *_a, **_kw: None)

    actor = {
        "goal_id": "shared-demo",
        "agent_id": "worker-a",
        "session_id": "sid_1",
        "workspace_path": str(project),
    }

    # 1. Idle mention path still enqueues exactly once with optional guidance omitted.
    idle_service = Mock()
    idle_service.store.load_session.return_value = {
        "session_id": "sid_1",
        "goal_id": "shared-demo",
        "managed_agent_id": "worker-a",
        "continue_goal": True,
        "continuation_reply_route": "updates",
        "active_turn_id": None,
    }
    idle_service.store.queued_turns.return_value = []
    idle_service.store.turn_for_client.return_value = None
    idle_service.store.steering_receipt.return_value = None
    idle_service.controller.enqueue_turn.return_value = ({"turn_id": "t_idle_1", "origin": "lark"}, True)

    idle_delivered = steering.deliver_idle_mention(idle_service, actor, "updates")
    assert idle_delivered == {"turn_id": "t_idle_1", "origin": "lark"}
    assert idle_service.controller.enqueue_turn.call_count == 1
    idle_msg = idle_service.controller.enqueue_turn.call_args.kwargs["message"]
    assert "Shared-Goal sibling peers" not in idle_msg
    assert "@Bot idle mention during provider outage" in idle_msg

    # 2. Running session steering path still steers/enqueues without propagating provider error.
    from datetime import datetime, timedelta, timezone

    now_utc = datetime.now(timezone.utc)
    turn_started_iso = (now_utc - timedelta(seconds=15)).isoformat().replace("+00:00", "Z")
    live_event_iso = (now_utc - timedelta(seconds=2)).isoformat().replace("+00:00", "Z")
    live_event_ms = int((now_utc - timedelta(seconds=2)).timestamp() * 1000)
    assert (
        ingest_lark_event_inbox(
            project=project,
            config_path=inbox_cfg,
            events=[
                {
                    "schema_version": "lark_event_inbox_event_v0",
                    "event_id": "evt_live_1",
                    "message_id": "om_live_1",
                    "route_key": "updates",
                    "sender_type": "user",
                    "content": "@Bot running mention during provider outage",
                    "received_at": live_event_iso,
                    "created_at": live_event_iso,
                    "mentions": [{"name": "Bot", "id": {"open_id": "cli_test"}}],
                }
            ],
            live_received_at_ms=live_event_ms,
            execute=True,
        )["accepted_count"]
        == 1
    )
    run_service = Mock()
    run_session = {
        "session_id": "sid_1",
        "goal_id": "shared-demo",
        "managed_agent_id": "worker-a",
        "continue_goal": True,
        "continuation_reply_route": "updates",
        "active_turn_id": "t_running_1",
        "adapter_kind": "ark_managed_agent",
    }
    run_turn = {
        "turn_id": "t_running_1",
        "upstream_turn_id": "up_running_1",
        "status": "running",
        "created_at": turn_started_iso,
        "started_at": turn_started_iso,
        "loopx_request": {"work_kind": "native_turn", "actor": actor},
    }
    run_service.store.load_session.return_value = run_session
    run_service.store.load_turn.return_value = run_turn
    run_service.store.turn_for_client.return_value = None
    run_service.store.steering_receipt.return_value = None
    run_service.controller.adapters = {}
    run_service.controller.enqueue_turn.return_value = ({"turn_id": "t_live_q", "origin": "lark"}, True)

    observations: dict[str, tuple[str, float, object]] = {}
    steering.steer_running_inbox(
        run_service,
        run_session,
        run_turn,
        observations,
    )
    assert run_service.controller.enqueue_turn.call_count >= 1
    live_msgs = [call.kwargs["message"] for call in run_service.controller.enqueue_turn.call_args_list]
    assert any("@Bot running mention during provider outage" in msg for msg in live_msgs)
    assert all("Shared-Goal sibling peers" not in msg for msg in live_msgs)
