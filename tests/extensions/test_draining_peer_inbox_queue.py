from __future__ import annotations

import json
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from loopx.capabilities.native_chat.steward_managed_mode import (
    ManagedSessionTurn,
    registered_managed_session_identity,
)
from loopx.capabilities.native_chat.steward_monitor_pump import pump_managed_session_monitors
from loopx.capabilities.native_chat.turn_release import QueueClaimGate
from loopx.chat.runtime import ChatRuntimeController
from loopx.chat.store import ChatSessionStore
from loopx.extensions.lark import managed_inbox_steering as steering_mod
from loopx.extensions.lark.event_inbox import ingest_lark_event_inbox


def _setup_enrolled_session(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    adapter_kind: str,
    goal_id: str,
    agent_id: str,
) -> tuple[Path, Path, Path, ChatSessionStore, dict[str, Any], dict[str, Any], str]:
    fake_home = tmp_path / "home"
    fake_home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOOPX_RUNTIME_ROOT", str(runtime_root))
    project = tmp_path / "repo"
    project.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    (project / ".gitignore").write_text(".loopx/\n", encoding="utf-8")
    inbox_dir = project / ".loopx" / "inbox" / "primary"
    inbox_dir.mkdir(parents=True, exist_ok=True)
    inbox_cfg = project / ".loopx" / "config" / "primary.json"
    inbox_cfg.parent.mkdir(parents=True, exist_ok=True)
    inbox_cfg.write_text(
        json.dumps(
            {
                "schema_version": "lark_event_inbox_config_v0",
                "enabled": True,
                "inbox_dir": ".loopx/inbox/primary",
                "capture_scope": "configured_chat_all",
                "material_review": {"enabled": True, "drain_limit": 20},
                "reply": {
                    "enabled": True,
                    "sender_identity": "bot",
                    "sender_profile": "synthetic-bot",
                    "chat_id": "oc_drainpeer00001",
                    "bot_app_id": "cli_drainpeer001",
                    "bot_open_id": "ou_drainpeer0001",
                    "bot_display_name": "SyntheticBot",
                },
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    collector_cfg = project / ".loopx" / "config" / "collector.json"
    collector_cfg.write_text(
        json.dumps(
            {
                "schema_version": "lark_event_collector_config_v1",
                "enabled": True,
                "service_name": "loopx-drain-peer-test",
                "profile": "synthetic-bot",
                "supervisor": "systemd",
                "routes": [
                    {
                        "route_key": "primary-route",
                        "chat_id": "oc_drainpeer00001",
                        "event_inbox_config": ".loopx/config/primary.json",
                    }
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    registry_path = project / ".loopx" / "registry.json"
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "common_runtime_root": str(runtime_root),
                "goals": [
                    {
                        "id": goal_id,
                        "goal_instance_id": f"ginst-{goal_id}",
                        "name": "Draining Peer Inbox Test",
                        "repo": str(project.resolve()),
                        "status": "active",
                        "registered_agents": [agent_id],
                        "control_plane": {
                            "lark_event_inbox": {
                                "enabled": True,
                                "config_path": ".loopx/config/collector.json",
                            }
                        },
                    }
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    identity = registered_managed_session_identity(
        registry_path=registry_path,
        goal_id=goal_id,
        agent_id=agent_id,
        workspace=project,
    )
    store = ChatSessionStore(runtime_root)
    session = store.create_session(
        goal_id=goal_id,
        goal_instance_id=identity["goal_instance_id"],
        managed_agent_id=agent_id,
        managed_workspace_path=str(project.resolve()),
        agent_id="pi" if adapter_kind == "oar_runtime" else "codex",
        executor_endpoint_id="pi" if adapter_kind == "oar_runtime" else "codex",
        adapter_kind=adapter_kind,
        upstream_thread_id="sesn-drain-peer-1",
        upstream_mode="default",
        channel_id=identity["channel_id"],
    )
    sid = session["session_id"]
    setup_controller = ChatRuntimeController(
        store=store,
        registry_path=registry_path,
        codex_bin="codex",
    )
    try:
        ManagedSessionTurn(setup_controller).configure_continuation(
            sid,
            agent_id=agent_id,
            continue_goal=True,
            reply_routes=["primary-route"],
        )
    finally:
        setup_controller.close()
    turn = store.accept_managed_turn(
        sid,
        client_turn_id="managed.advancement.choice.drain1",
        message="Continue autonomous work.",
        origin="native_loopx",
        loopx_execution=True,
        loopx_request={
            "operation": "native_turn",
            "host": "oar" if adapter_kind == "oar_runtime" else "codex-app-server",
            "actor": {
                "schema_version": "loopx_managed_session_actor_v0",
                "goal_id": goal_id,
                "goal_instance_id": identity["goal_instance_id"],
                "session_id": sid,
                "agent_id": agent_id,
                "workspace_path": str(project.resolve()),
            },
            "turn_instance_id": "managed-session.advancement.choice.drain1",
            "work_kind": "native_turn",
            "todo_id": None,
            "validation_command": None,
        },
    ).turn
    started_at = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat().replace("+00:00", "Z")
    store.update_turn(
        sid,
        turn["turn_id"],
        expected_statuses={"queued", "starting", "running"},
        status="running",
        started_at=started_at,
        upstream_turn_id="oar:sesn-drain-peer-1:evt-u-1",
    )
    session = store.load_session(sid)
    assert session is not None
    turn = store.load_turn(sid, turn["turn_id"])
    assert turn is not None
    return project, runtime_root, registry_path, store, session, turn, str(inbox_cfg)


class _QueueOnlyAdapter:
    def capabilities(self) -> dict[str, bool]:
        return {"steering": False}

    def close_session(self) -> None:
        return None

    def detach_for_shutdown(self) -> None:
        return None


def test_successor_worker_queues_oar_mention_while_draining_peer_holds_session_owner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When a retiring generation holds QueueClaimGate for an OAR session, successor still queues @mentions."""
    project, runtime_root, registry_path, store, session, _turn, inbox_cfg = _setup_enrolled_session(
        tmp_path,
        monkeypatch,
        adapter_kind="oar_runtime",
        goal_id="goal-drain-oar",
        agent_id="worker-oar",
    )
    sid = session["session_id"]
    now_ms = int(time.time() * 1000) - 500
    ingest_lark_event_inbox(
        project=project,
        config_path=inbox_cfg,
        events=[
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": "evt_drain_mention_1",
                "message_id": "om_drain_mention_001",
                "create_time": str(now_ms),
                "sender_type": "user",
                "sender_id": "ou_owner_drain001",
                "content": "@SyntheticBot why did this queue?",
                "route_key": "primary-route",
                "attachment_count": 0,
                "mentions": [{"id": {"open_id": "ou_drainpeer0001"}, "name": "SyntheticBot"}],
            }
        ],
        live_received_at_ms=now_ms,
        execute=True,
    )

    received_calls: list[str] = []
    processing_calls: list[str] = []
    queued_replies: list[str] = []
    monkeypatch.setattr(steering_mod, "_resolve_lark_activation", lambda *_a, **_kw: {"enabled": True})
    monkeypatch.setattr(
        steering_mod,
        "emit_received_feedback",
        lambda **kw: received_calls.append(str(kw["event"]["message_id"])),
    )
    monkeypatch.setattr(
        steering_mod,
        "emit_processing_feedback",
        lambda **kw: processing_calls.append(str(kw["message_id"])),
    )
    monkeypatch.setattr(
        steering_mod,
        "deliver_lark_markdown_reply",
        lambda **kw: queued_replies.append(str(kw["message_id"])),
    )

    retiring_gate = QueueClaimGate()
    successor_gate = QueueClaimGate()
    successor = ChatRuntimeController(
        store=store,
        registry_path=registry_path,
        codex_bin="codex",
    )
    successor.queue_claims = successor_gate
    successor.adapters[sid] = _QueueOnlyAdapter()
    resume_calls: list[str] = []
    monkeypatch.setattr(
        successor,
        "resume_session_queue",
        lambda **kw: resume_calls.append(str(kw["session_id"])),
    )
    try:
        # Simulate the retiring worker generation holding session_owner while draining its active Turn.
        with retiring_gate.session(store.root, sid) as held:
            assert held is True
            pump_managed_session_monitors(successor)
            # Second tick must be idempotent (no duplicate queued turn or receipt).
            pump_managed_session_monitors(successor)

            queued = store.queued_turns(sid)
            assert len(queued) == 1
            assert queued[0]["origin"] == "lark"
            assert "om_drain_mention_001" in queued[0]["message"]
            assert received_calls == ["om_drain_mention_001"]
            assert processing_calls == ["om_drain_mention_001"]
            assert queued_replies == ["om_drain_mention_001"]
            assert resume_calls == [sid]
    finally:
        successor.close()


def test_only_retiring_worker_steers_live_codex_inbox(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the owner writes the original Lark message, event and receipt."""
    import socket
    import threading
    from types import SimpleNamespace
    from unittest.mock import Mock

    from loopx.capabilities.native_chat.managed_session_poll import poll_retiring_inbox
    from loopx.chat.runtime import CodexAppServerAdapter
    from loopx.hosts import chat_generation

    project, runtime_root, registry_path, store, session, _turn, inbox_cfg = _setup_enrolled_session(
        tmp_path,
        monkeypatch,
        adapter_kind="codex_app_server",
        goal_id="goal-drain-codex",
        agent_id="worker-codex",
    )
    sid = session["session_id"]
    now_ms = int(time.time() * 1000) - 500
    ingest_lark_event_inbox(
        project=project,
        config_path=inbox_cfg,
        events=[
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": "evt_drain_codex_1",
                "message_id": "om_drain_codex_001",
                "create_time": str(now_ms),
                "sender_type": "user",
                "sender_id": "ou_owner_drain001",
                "content": "@SyntheticBot steer live codex turn",
                "route_key": "primary-route",
                "attachment_count": 0,
                "mentions": [{"id": {"open_id": "ou_drainpeer0001"}, "name": "SyntheticBot"}],
            }
        ],
        live_received_at_ms=now_ms,
        execute=True,
    )

    feedback_calls: list[str] = []
    monkeypatch.setattr(steering_mod, "_resolve_lark_activation", lambda *_a, **_kw: {"enabled": True})
    monkeypatch.setattr(steering_mod, "emit_received_feedback", lambda **kw: feedback_calls.append("received"))
    monkeypatch.setattr(steering_mod, "emit_processing_feedback", lambda **kw: feedback_calls.append("processing"))

    retiring_gate = QueueClaimGate()
    successor_gate = QueueClaimGate()
    successor = ChatRuntimeController(
        store=store,
        registry_path=registry_path,
        codex_bin="codex",
    )
    successor.queue_claims = successor_gate
    steer_calls: list[str] = []
    monkeypatch.setattr(
        successor,
        "steer_active_turn",
        lambda **kw: steer_calls.append(str(kw["session_id"])),
    )
    try:
        with retiring_gate.session(store.root, sid) as held:
            assert held is True
            pump_managed_session_monitors(successor)

            assert store.queued_turns(sid) == []
            assert steer_calls == []
            assert feedback_calls == []
            # Observations cache stays clean so release triggers immediate steering on the next tick.
            obs = getattr(successor, "_managed_inbox_live_observations", {})
            assert sid not in obs

            owner = ChatRuntimeController(store=store, registry_path=registry_path, codex_bin="codex")
            owner.queue_claims = retiring_gate
            adapter = Mock(spec=CodexAppServerAdapter)
            adapter.upstream_thread_id = session["upstream_thread_id"]
            adapter.healthcheck.return_value = True
            adapter.steer_turn.return_value = {"landed": "steered"}
            owner.adapters[sid] = adapter
            tid = _turn["turn_id"]
            owner.turn_done_events[sid, tid] = threading.Event()
            received = threading.Event()
            finished = threading.Event()
            release = threading.Event()

            def reply(**kw):
                feedback_calls.append(kw["message_id"])
                received.set()
                release.wait(5)
                finished.set()

            monkeypatch.setattr(steering_mod, "deliver_lark_markdown_reply", reply)
            monkeypatch.setattr(chat_generation, "_stop_background", lambda _, stopped: stopped.set())
            server = SimpleNamespace(runtime_controller=owner, runtime_identity={})
            control, worker = socket.socketpair()
            control.settimeout(2)
            thread = threading.Thread(target=chat_generation.serve_generation,
                                      args=(server, worker.detach(), lambda: None), daemon=True)
            thread.start()

            def command(op):
                control.sendall(op)
                return chat_generation.receive(control)

            try:
                assert chat_generation.receive(control)["protocol"] == 1
                # A snapshot of a different turn must not consume the mention.
                poll_retiring_inbox(owner, ((sid, "another"),), {})
                adapter.upstream_thread_id = "another-thread"
                poll_retiring_inbox(owner, ((sid, tid),), {})
                assert not adapter.steer_turn.called and not feedback_calls
                adapter.upstream_thread_id = session["upstream_thread_id"]
                command(b"A")
                state = command(b"D")
                deadline = time.monotonic() + 3
                while not state["background_stopped"]:
                    assert time.monotonic() < deadline
                    state = command(b"S")
                assert command(b"R")["owned"] == [sid]
                assert received.wait(3)
                # A slow external reply cannot block the listener's control channel.
                assert command(b"S")["busy"]
                pump_managed_session_monitors(successor)
                release.set()
                assert finished.wait(3)
                # Force a fresh scan, bypassing the transient observation cache.
                poll_retiring_inbox(owner, ((sid, tid),), {})
                adapter.steer_turn.assert_called_once()
                message, upstream, _ = adapter.steer_turn.call_args.args
                assert "om_drain_codex_001" in message and upstream == _turn["upstream_turn_id"]
                assert not steer_calls and not store.queued_turns(sid)
                assert feedback_calls == ["received", "processing", "om_drain_codex_001"]
                event, = [e["payload"] for e in store.events_after(sid, tid, None) if e["kind"] == "turn.steered"]
                user, = [m for m in store.messages(sid) if m.get("message_id") == event["message_id"]]
                assert user["origin"] == event["origin"] == "lark"
                receipt = store.steering_receipt(sid, event["client_ingress_id"])
                assert receipt["status"] == "delivered" and receipt["active_turn_id"] == tid
            finally:
                release.set()
                control.close()
                thread.join(3)
                owner.turn_done_events.clear()
                owner.close()
    finally:
        successor.close()


def test_successor_worker_rejects_enqueue_when_paused_mid_processing_feedback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pausing continuation while emit_processing_feedback is in flight must prevent enqueueing and clean up feedback."""
    import threading

    project, runtime_root, registry_path, store, session, _turn, inbox_cfg = _setup_enrolled_session(
        tmp_path,
        monkeypatch,
        adapter_kind="oar_runtime",
        goal_id="goal-drain-pause-race",
        agent_id="worker-oar-race",
    )
    sid = session["session_id"]
    now_ms = int(time.time() * 1000) - 500
    ingest_lark_event_inbox(
        project=project,
        config_path=inbox_cfg,
        events=[
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": "evt_drain_race_1",
                "message_id": "om_drain_race_001",
                "create_time": str(now_ms),
                "sender_type": "user",
                "sender_id": "ou_owner_drain001",
                "content": "@SyntheticBot message arriving during pause race",
                "route_key": "primary-route",
                "attachment_count": 0,
                "mentions": [{"id": {"open_id": "ou_drainpeer0001"}, "name": "SyntheticBot"}],
            }
        ],
        live_received_at_ms=now_ms,
        execute=True,
    )

    queued_replies: list[str] = []
    finalized_calls: list[str] = []
    in_feedback = threading.Event()
    pause_done = threading.Event()

    monkeypatch.setattr(steering_mod, "_resolve_lark_activation", lambda *_a, **_kw: {"enabled": True})
    monkeypatch.setattr(steering_mod, "emit_received_feedback", lambda **kw: None)

    def _pausing_processing_feedback(**kw: Any) -> None:
        in_feedback.set()
        assert pause_done.wait(timeout=10.0), "concurrent pause did not complete"

    monkeypatch.setattr(steering_mod, "emit_processing_feedback", _pausing_processing_feedback)
    monkeypatch.setattr(
        steering_mod,
        "finalize_feedback",
        lambda **kw: finalized_calls.append(str(kw["message_id"])),
    )
    monkeypatch.setattr(
        steering_mod,
        "deliver_lark_markdown_reply",
        lambda **kw: queued_replies.append(str(kw["message_id"])),
    )

    retiring_gate = QueueClaimGate()
    successor_gate = QueueClaimGate()
    successor = ChatRuntimeController(
        store=store,
        registry_path=registry_path,
        codex_bin="codex",
    )
    successor.queue_claims = successor_gate
    successor.adapters[sid] = _QueueOnlyAdapter()

    pause_result: dict[str, Any] = {}

    def _pause_from_other_thread() -> None:
        assert in_feedback.wait(timeout=10.0)
        pauser = ChatRuntimeController(store=store, registry_path=registry_path, codex_bin="codex")
        try:
            res = ManagedSessionTurn(pauser).configure_continuation(
                sid,
                agent_id="worker-oar-race",
                continue_goal=False,
            )
            pause_result["res"] = res
            # Before feedback returns: continuation is paused, routes are empty, queue is empty.
            snap = store.load_session(sid) or {}
            assert snap.get("continue_goal") is False
            assert not (snap.get("continuation_reply_routes") or [])
            assert store.queued_turns(sid) == []
        finally:
            pauser.close()
            pause_done.set()

    pauser_thread = threading.Thread(target=_pause_from_other_thread, daemon=True)
    pauser_thread.start()
    try:
        with retiring_gate.session(store.root, sid) as held:
            assert held is True
            pump_managed_session_monitors(successor)
            pauser_thread.join(timeout=10.0)
            assert not pauser_thread.is_alive()
            assert pause_result["res"]["continue_goal"] is False

            # Zero queued turn, zero queued reply, and processing reaction was cleaned up.
            assert store.queued_turns(sid) == []
            assert queued_replies == []
            assert finalized_calls == ["om_drain_race_001"]

            # Subsequent poll while paused also produces zero queued turns.
            getattr(successor, "_managed_inbox_live_observations", {}).clear()
            pump_managed_session_monitors(successor)
            assert store.queued_turns(sid) == []
            assert queued_replies == []
    finally:
        successor.close()


def test_successor_worker_idempotent_rescan_with_real_queue_thread(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With real resume_session_queue active, clearing observations and rescanning never duplicates turns or receipts."""
    project, runtime_root, registry_path, store, session, _turn, inbox_cfg = _setup_enrolled_session(
        tmp_path,
        monkeypatch,
        adapter_kind="oar_runtime",
        goal_id="goal-drain-real-q",
        agent_id="worker-oar-real-q",
    )
    sid = session["session_id"]
    now_ms = int(time.time() * 1000) - 500
    ingest_lark_event_inbox(
        project=project,
        config_path=inbox_cfg,
        events=[
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": "evt_drain_realq_1",
                "message_id": "om_drain_realq_001",
                "create_time": str(now_ms),
                "sender_type": "user",
                "sender_id": "ou_owner_drain001",
                "content": "@SyntheticBot real queue thread check",
                "route_key": "primary-route",
                "attachment_count": 0,
                "mentions": [{"id": {"open_id": "ou_drainpeer0001"}, "name": "SyntheticBot"}],
            }
        ],
        live_received_at_ms=now_ms,
        execute=True,
    )

    queued_replies: list[str] = []
    monkeypatch.setattr(steering_mod, "_resolve_lark_activation", lambda *_a, **_kw: {"enabled": True})
    monkeypatch.setattr(steering_mod, "emit_received_feedback", lambda **kw: None)
    monkeypatch.setattr(steering_mod, "emit_processing_feedback", lambda **kw: None)
    monkeypatch.setattr(
        steering_mod,
        "deliver_lark_markdown_reply",
        lambda **kw: queued_replies.append(str(kw["message_id"])),
    )

    retiring_gate = QueueClaimGate()
    successor_gate = QueueClaimGate()
    successor = ChatRuntimeController(
        store=store,
        registry_path=registry_path,
        codex_bin="codex",
    )
    successor.queue_claims = successor_gate
    successor.adapters[sid] = _QueueOnlyAdapter()
    try:
        with retiring_gate.session(store.root, sid) as held:
            assert held is True
            pump_managed_session_monitors(successor)
            assert len(store.queued_turns(sid)) == 1
            assert queued_replies == ["om_drain_realq_001"]

            # Clearing observations and rescanning must stay strictly idempotent.
            getattr(successor, "_managed_inbox_live_observations", {}).clear()
            pump_managed_session_monitors(successor)
            assert len(store.queued_turns(sid)) == 1
            assert queued_replies == ["om_drain_realq_001"]
    finally:
        successor.close()
