"""Tests for Antigravity (``agy`` / ``antigravity-app``) host observation and delegation."""

from __future__ import annotations

from argparse import Namespace
from datetime import datetime, timedelta, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import plistlib
import shlex
import subprocess
import sys
import tempfile
from threading import Thread
import time
from typing import Any

import pytest

from loopx.control_plane.agents.host_delivery_diagnosis import (
    HOST_DELIVERY_CHECK_ID,
    collect_registry_host_delivery_diagnosis,
    host_delivery_diagnosis_check,
)
from loopx.control_plane.agents.host_thread_activity import (
    HostDeliveryScope,
    HostThreadState,
    HostThreadUnknownReason,
    attach_host_delivery_windows,
    attach_host_thread_activity,
)
from loopx.control_plane.collaboration.peer_host_route import resolve_peer_host_route
from loopx.hosts.agy import host_runtime, thread_activity
from loopx.hosts.agy.thread_activity import (
    ANTIGRAVITY_BRAIN_ROOT_ENV,
    ANTIGRAVITY_LAUNCH_AGENTS_DIR_ENV,
    PendingInboxAttentionProbe,
    antigravity_delivery_evidence,
    antigravity_delivery_expectations,
    observe_antigravity_thread_execution_identity,
    observe_antigravity_threads,
    pending_inbox_attention_digest,
    probe_pending_inbox_attention,
)
from loopx.thread_agent_binding import (
    antigravity_conversation_deep_link_locator,
    resolve_registry_thread_agent_binding,
)


def _isolate_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "NODE_OPTIONS", os.environ.get("NODE_OPTIONS", "") + " --experimental-sqlite"
    )
    for key in ("TMPDIR", "TEMP", "TMP"):
        monkeypatch.setenv(key, str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))


def _write_transcript(
    brain_root: Path, conversation_id: str, records: list[dict[str, Any]]
) -> Path:
    log_dir = brain_root / conversation_id / ".system_generated" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    transcript = log_dir / "transcript.jsonl"
    transcript.write_text(
        "".join(json.dumps(row) + "\n" for row in records), encoding="utf-8"
    )
    return transcript


def test_watchdog_finds_pending_request_behind_an_adopted_inbox_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contextlib import closing
    import sqlite3

    from loopx.control_plane.collaboration.inbox import _root, acknowledge
    from loopx.control_plane.collaboration.peer_mailbox import DATABASE
    from loopx.control_plane.collaboration.peers import request
    from loopx.control_plane.projects.registry_codec import source_session_registry_transaction

    _isolate_env(tmp_path, monkeypatch)
    registry = tmp_path / "registry.json"
    runtime = tmp_path / "runtime"
    goal, sender, receiver = "review", "requester", "reviewer"
    with source_session_registry_transaction(registry, operation="setup_watchdog_inbox", create=lambda: {
        "profile_id": "source_session_v1",
        "goals": [{"id": goal, "repo": str(tmp_path), "status": "active",
                   "goal_instance_id": "ginst_" + "a" * 32,
                   "coordination": {"registered_agents": [sender, receiver]}}],
        "session_bindings": [], "session_receipts": [], "lifetime_receipts": [],
    }) as transaction:
        transaction.commit(transaction.payload_copy())
    brief = {"schema_version": "collaboration_brief_v0", "purpose": "Review an independent artifact",
             "context": "Verify the supplied facts", "constraints": [], "inputs": [],
             "acceptance": ["Check the artifact"], "return_requirement": "Report the finding"}
    ids = sorted(request(runtime, registry, goal, sender, receiver, f"review-{index}", brief)["request_id"]
                 for index in range(24))
    for request_id in ids[:-1]:
        acknowledge(runtime, goal, receiver, request_id, "adopt", "Adopt the request", registry=registry)

    def probe() -> PendingInboxAttentionProbe:
        return probe_pending_inbox_attention(runtime_root=runtime, registry_path=registry,
                                             goal_id=goal, agent_id=receiver)

    database = _root(runtime) / DATABASE
    certified = database.read_bytes()
    pending = probe()
    assert pending.status == "pending" and pending.digest
    assert probe() == pending and database.read_bytes() == certified
    assert not (_root(runtime) / "reads").exists()

    acknowledge(runtime, goal, receiver, ids[-1], "adopt", "Adopt the last request", registry=registry)
    assert probe().status == "empty"
    with closing(sqlite3.connect(database)) as db, db:
        assert db.execute("UPDATE requests SET body=? WHERE request_id=?", ("{damaged", ids[-1])).rowcount == 1
    assert probe().status == "unavailable"


@pytest.mark.parametrize("damage", ["outgoing_request", "result"])
def test_watchdog_and_bound_inbox_progress_alongside_an_unreadable_sqlite_return(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damage: str,
) -> None:
    from contextlib import closing
    import sqlite3

    from loopx.capabilities.manager_context.roundtrip import report
    from loopx.control_plane.collaboration.goal_instance_scope import collaboration_goal_scope
    from loopx.control_plane.collaboration.inbox import _root, acknowledge, read_inbox_transaction
    from loopx.control_plane.collaboration.peer_mailbox import DATABASE
    from loopx.control_plane.collaboration.peers import consume_return, read_inbox, read_turn_peer_returns, request
    from loopx.control_plane.projects.registry_codec import source_session_registry_transaction

    _isolate_env(tmp_path, monkeypatch)
    runtime, registry = tmp_path / "runtime", tmp_path / "registry.json"
    goal, agent, peer = "review", "requester", "reviewer"
    conversation = "conv-peer-review"
    with source_session_registry_transaction(registry, operation="setup_watchdog_returns", create=lambda: {
        "profile_id": "source_session_v1",
        "goals": [{"id": goal, "repo": str(tmp_path), "status": "active",
                   "goal_instance_id": "ginst_" + "a" * 32,
                   "coordination": {"registered_agents": [agent, peer], "thread_agent_bindings": [
                       {"host_surface": "agy", "thread_id": conversation, "agent_id": agent},
                   ]}}],
        "session_bindings": [], "session_receipts": [], "lifetime_receipts": [],
    }) as transaction:
        transaction.commit(transaction.payload_copy())
    brief = {"schema_version": "collaboration_brief_v0", "purpose": "Review an independent artifact",
             "context": "Verify the supplied facts", "constraints": [], "inputs": [],
             "acceptance": ["Check the artifact"], "return_requirement": "Report the finding"}

    def returned(operation):
        rid = request(runtime, registry, goal, agent, peer, operation, brief)["request_id"]
        acknowledge(runtime, goal, peer, rid, "adopt", "Adopt the request", registry=registry)
        report(runtime, goal, peer, rid, "conclusion", "Verified finding.", registry=registry)
        return rid

    requests = {"goal_id": goal, "agent_id": agent}

    def probe():
        return probe_pending_inbox_attention(runtime_root=runtime, registry_path=registry, **requests)

    damaged = returned("damaged")
    assert probe().status == "pending"
    database = _root(runtime) / DATABASE
    select_body, update_body = (
        ("SELECT body FROM requests WHERE request_id=?", "UPDATE requests SET body=? WHERE request_id=?")
        if damage == "outgoing_request" else
        ("SELECT body FROM results WHERE request_id=?", "UPDATE results SET body=? WHERE request_id=?")
    )
    with closing(sqlite3.connect(database)) as db, db:
        original, = db.execute(select_body, (damaged,)).fetchone()
        assert db.execute(update_body, ("{damaged", damaged)).rowcount == 1
    assert probe().status == "unavailable"
    healthy = returned("healthy")
    incoming = request(runtime, registry, goal, peer, agent, "incoming", brief)["request_id"]
    with collaboration_goal_scope(registry, goal_id=goal, agents=(agent,)) as scope:
        with pytest.raises(ValueError, match="invalid peer message body"):
            read_inbox_transaction(runtime, {"operation": "returns", **requests}, scope=scope)
        view = read_inbox_transaction(runtime, {
            "operation": "turn_start", "attention_only": True,
            "read_command": "loopx manager-inbox read --attention-only", **requests,
        }, scope=scope)["result"]
    assert [item["request_id"] for item in view["items"]] == [incoming]
    assert [item["request_id"] for item in view["peer_returns"]["items"]] == [healthy]
    assert view["peer_returns"]["unavailable_count"] == 1

    clock = [time.time()]
    last_turn = clock[0] - 120
    monkeypatch.setattr(time, "time", lambda: clock[0])
    monkeypatch.setattr(host_runtime, "_discover_endpoint", lambda: ("http://127.0.0.1:4100", "synthetic", 9001))
    monkeypatch.setattr(host_runtime, "_process_start_epoch", lambda _pid: last_turn - 600)
    monkeypatch.setattr(host_runtime, "_probe_cascade_summary", lambda *_: ("CASCADE_RUN_STATUS_IDLE", last_turn))
    monkeypatch.setattr(host_runtime, "_admitted", lambda _args: True)
    wakes: list[str] = []
    monkeypatch.setattr(host_runtime, "_send_wake_message", lambda _u, _t, cid, _prompt: wakes.append(cid))
    args = Namespace(cli_bin="loopx", registry=str(registry), runtime_root=str(runtime),
                     goal_id=goal, agent_id=agent, conversation_id=conversation, state_dir=str(tmp_path / "state"))
    assert host_runtime.heartbeat_tick(args)["reason"] == "pending_inbox_attention"
    clock[0] += host_runtime.MIN_INBOX_WAKE_COOLDOWN_SECONDS + 1
    assert host_runtime.heartbeat_tick(args)["action"] == "skipped"
    assert wakes == [conversation]

    turn = "turn-unreadable-return"
    inbox = read_inbox(runtime, registry, goal, agent, turn_instance_id=turn)
    assert [item["request_id"] for item in inbox["items"]] == [incoming]
    assert inbox["peer_returns"]["unavailable_count"] == 1
    def bound_returns():
        return read_turn_peer_returns(runtime, registry, goal, agent,
                                      turn_instance_id=turn, caller_goal_ref=None, cursor=None)

    returns = bound_returns()
    [result] = returns["items"]
    assert result["request_id"] == healthy and result["read_token"]
    assert returns["unavailable_count"] == 1
    assert bound_returns() == returns
    assert not (_root(runtime) / "replies" / damaged / "conclusion.delivery.json").exists()
    consumed = consume_return(runtime, goal, agent, healthy, registry=registry, turn_instance_id=turn,
                              disposition="accepted", read_token=result["read_token"])
    assert consumed["status"] == "consumed"
    with closing(sqlite3.connect(database)) as db, db:
        assert db.execute(select_body, (damaged,)).fetchone() == ("{damaged",)
        assert db.execute(update_body, (original, damaged)).rowcount == 1
    assert host_runtime.heartbeat_tick(args)["reason"] == "pending_inbox_attention"
    recovered = bound_returns()
    assert [item["request_id"] for item in recovered["items"]] == [damaged]
    assert "unavailable_count" not in recovered
    assert bound_returns() == recovered
    clock[0] += host_runtime.MIN_INBOX_WAKE_COOLDOWN_SECONDS + 1
    assert host_runtime.heartbeat_tick(args)["action"] == "skipped"
    assert wakes == [conversation, conversation]


@pytest.mark.parametrize("damage", ["invalid_json", "wrong_request"])
def test_bound_inbox_isolates_an_unreadable_peer_delivery_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damage: str,
) -> None:
    from contextlib import closing
    import sqlite3

    from loopx.control_plane.collaboration.inbox import _root, acknowledge
    from loopx.control_plane.collaboration.peer_mailbox import DATABASE
    from loopx.control_plane.collaboration.peers import consume_return, read_inbox, read_turn_peer_returns, request, return_result
    from loopx.control_plane.projects.registry_codec import source_session_registry_transaction

    _isolate_env(tmp_path, monkeypatch)
    runtime, registry = tmp_path / "runtime", tmp_path / "registry.json"
    goal, sender, receiver = "review", "requester", "reviewer"
    with source_session_registry_transaction(registry, operation="setup_receipt_isolation", create=lambda: {
        "profile_id": "source_session_v1",
        "goals": [{"id": goal, "repo": str(tmp_path), "status": "active",
                   "goal_instance_id": "ginst_" + "a" * 32,
                   "coordination": {"registered_agents": [sender, receiver]}}],
        "session_bindings": [], "session_receipts": [], "lifetime_receipts": [],
    }) as transaction:
        transaction.commit(transaction.payload_copy())
    brief = {"schema_version": "collaboration_brief_v0", "purpose": "Review evidence",
             "context": "Verify the supplied facts", "constraints": [], "inputs": [],
             "acceptance": ["Check the artifact"], "return_requirement": "Report the finding"}
    ids = []
    for operation in ("first", "second"):
        rid = request(runtime, registry, goal, sender, receiver, operation, brief)["request_id"]
        acknowledge(runtime, goal, receiver, rid, "adopt", "Check the evidence", registry=registry)
        return_result(runtime, goal, receiver, rid, f"Verified {operation}.", registry=registry)
        ids.append(rid)
    with closing(sqlite3.connect((_root(runtime) / DATABASE).as_uri() + "?mode=ro", uri=True)) as db:
        assert {row[0] for row in db.execute("SELECT request_id FROM results")} == set(ids)

    def bound(turn):
        return read_turn_peer_returns(runtime, registry, goal, sender,
                                      turn_instance_id=turn, caller_goal_ref=None, cursor=None)

    damaged, healthy = [item["request_id"] for item in bound("receipt-before-damage")["items"]]
    receipt = _root(runtime) / "replies" / damaged / "conclusion.delivery.json"
    original = receipt.read_bytes()
    invalid = b"{unreadable" if damage == "invalid_json" else json.dumps({
        **json.loads(original), "request_id": healthy,
    }).encode()
    receipt.write_bytes(invalid)
    turn = "receipt-after-damage"
    inbox = read_inbox(runtime, registry, goal, sender, turn_instance_id=turn)
    assert inbox["items"] == []
    assert [item["request_id"] for item in inbox["peer_returns"]["items"]] == [healthy]
    assert inbox["peer_returns"]["unavailable_count"] == 1

    partial = bound(turn)
    [result] = partial["items"]
    assert result["request_id"] == healthy and result["read_token"]
    assert partial["unavailable_count"] == 1
    incoming = request(runtime, registry, goal, receiver, sender, "incoming", brief)["request_id"]
    deferred = read_inbox(runtime, registry, goal, sender, turn_instance_id=turn)
    assert [item["request_id"] for item in deferred["items"]] == [incoming]
    [still_healthy] = deferred["peer_returns"]["items"]
    assert still_healthy["request_id"] == healthy and still_healthy["read_token"] == result["read_token"]
    assert deferred["peer_returns"]["unavailable_count"] == 1
    assert bound(turn) == partial
    assert receipt.read_bytes() == invalid
    assert consume_return(runtime, goal, sender, healthy, registry=registry, turn_instance_id=turn,
                          disposition="accepted", read_token=result["read_token"])["status"] == "consumed"
    receipt.write_bytes(original)
    recovered = bound(turn)
    assert [item["request_id"] for item in recovered["items"]] == [damaged]
    assert recovered["items"][0]["read_token"]
    assert "unavailable_count" not in recovered
    assert bound(turn) == recovered


def test_watchdog_preserves_wake_when_native_child_result_content_is_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.capabilities.multi_subagent.native_child_receipts import record_native_child
    from loopx.control_plane.collaboration.inbox import read_inbox_transaction
    from loopx.control_plane.collaboration.goal_instance_scope import collaboration_goal_scope
    from loopx.rollout_event_log import append_rollout_event, build_rollout_event, rollout_event_log_path

    _isolate_env(tmp_path, monkeypatch)
    runtime, registry = tmp_path / "runtime", tmp_path / "registry.json"
    state_dir = tmp_path / "state"
    goal, agent, turn = "review", "reviewer", "turn-native-review"
    conversation = "conv-native-review"
    registry.write_text(json.dumps({"goals": [{
        "id": goal, "repo": str(tmp_path), "status": "active",
        "coordination": {"registered_agents": [agent], "thread_agent_bindings": [
            {"host_surface": "agy", "thread_id": conversation, "agent_id": agent},
        ]},
    }]}), encoding="utf-8")
    append_rollout_event(rollout_event_log_path(runtime, goal), build_rollout_event(
        goal_id=goal, event_kind="quota_should_run", agent_id=agent,
        run_id=turn, todo_id="todo_native_review", status="normal_run",
        details={"todo_id": "todo_native_review", "settlement_effect_id": f"{goal}:{agent}:todo_native_review:{turn}"},
    ))
    report = dict(runtime_root=runtime, goal_id=goal, agent_id=agent,
                  turn_instance_id=turn, operation_id="review-artifact",
                  configured_limit=1, execute=True, _host_observed=True)
    record_native_child(**report, stage="decision", operation="spawn",
                        outcome="started", entrypoint_id="codex_native_tools")
    record_native_child(**report, stage="result", outcome="completed",
                        _host_result_text="Independent evidence.\n" * 2_000)
    query = {
        "operation": "turn_start", "attention_only": True,
        "goal_id": goal, "agent_id": agent,
        "read_command": "loopx manager-inbox read --attention-only",
    }
    with collaboration_goal_scope(registry, goal_id=goal, agents=(agent,)) as scope:
        inbox = read_inbox_transaction(runtime, query, scope=scope)["result"]
    [result] = inbox["native_child_results"]["items"]
    content = Path(result["content_file"])
    original = content.read_bytes()

    clock = [time.time()]
    last_turn = clock[0] - 120
    monkeypatch.setattr(time, "time", lambda: clock[0])
    monkeypatch.setattr(host_runtime, "_discover_endpoint", lambda: ("http://127.0.0.1:4100", "synthetic", 9001))
    monkeypatch.setattr(host_runtime, "_process_start_epoch", lambda _pid: last_turn - 600)
    monkeypatch.setattr(host_runtime, "_probe_cascade_summary", lambda *_: ("CASCADE_RUN_STATUS_IDLE", last_turn))
    monkeypatch.setattr(host_runtime, "_admitted", lambda _args: True)
    wakes: list[str] = []
    monkeypatch.setattr(host_runtime, "_send_wake_message", lambda _u, _t, cid, _prompt: wakes.append(cid))
    args = Namespace(cli_bin="loopx", registry=str(registry), runtime_root=str(runtime),
                     goal_id=goal, agent_id=agent, conversation_id=conversation, state_dir=str(state_dir))
    assert host_runtime.heartbeat_tick(args)["reason"] == "pending_inbox_attention"
    [state_file] = state_dir.glob("*.json")
    committed = json.loads(state_file.read_text(encoding="utf-8"))["last_woken_inbox_digest"]

    content.write_bytes(b"damaged result body")
    with collaboration_goal_scope(registry, goal_id=goal, agents=(agent,)) as scope:
        unreadable = read_inbox_transaction(runtime, query, scope=scope)
    assert unreadable["context"]["unfinished_delegations"]["scan_complete"] is True
    native_results = unreadable["result"]["native_child_results"]
    assert native_results["scan_complete"] is True
    assert native_results["unavailable_count"] == 1
    assert native_results["items"] == []
    assert host_runtime.heartbeat_tick(args)["action"] == "skipped"
    after_damage = json.loads(state_file.read_text(encoding="utf-8"))
    content.write_bytes(original)
    clock[0] += host_runtime.MIN_INBOX_WAKE_COOLDOWN_SECONDS + 1
    assert host_runtime.heartbeat_tick(args)["action"] == "skipped"
    assert after_damage["last_woken_inbox_digest"] == committed
    assert wakes == [conversation]


def test_default_thread_observation_does_not_require_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.capabilities.native_chat import antigravity_discovery
    from loopx.hosts.agy import thread_activity

    monkeypatch.setitem(sys.modules, "loopx.capabilities.native_chat.antigravity_adapter", None)
    monkeypatch.setattr(thread_activity, "_real_passwd_home", lambda: tmp_path.resolve())
    calls = []

    def discover() -> dict[str, str]:
        calls.append("discover")
        return {"url": "http://127.0.0.1:4200", "csrf_token": "fixture"}

    monkeypatch.setattr(antigravity_discovery, "discover_antigravity_language_server", discover)
    monkeypatch.setattr(thread_activity, "_probe_ls_conversation", lambda *_: {"status": "turn_open"})
    observe_antigravity_threads(["conv"], brain_root=tmp_path / "isolated", user_home=tmp_path, env={})
    assert not calls
    observed = observe_antigravity_threads(["conv"], user_home=tmp_path, env={})
    assert calls == ["discover"]
    assert observed["conv"].state is HostThreadState.TURN_OPEN


def test_observe_antigravity_threads_local_transcript_and_ls_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolate_env(tmp_path, monkeypatch)
    brain = tmp_path / "brain"
    brain.mkdir()

    _write_transcript(
        brain,
        "conv-idle",
        [
            {
                "step_index": 0,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "status": "DONE",
                "created_at": "2026-12-02T09:00:00Z",
                "content": "LoopX managed heartbeat bootstrap v2",
            },
            {
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "created_at": "2026-12-02T09:02:00Z",
                "model": "gemini-4-carbon-high",
                "tool_calls": [],
                "content": "Done.",
            },
        ],
    )
    _write_transcript(
        brain,
        "conv-open",
        [
            {
                "step_index": 0,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "status": "DONE",
                "created_at": "2026-12-02T09:10:00Z",
                "content": "Continue work",
            },
            {
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "created_at": "2026-12-02T09:10:05Z",
                "model": "gemini-4-neon-high",
                "tool_calls": [{"name": "run_command", "args": {}}],
            },
        ],
    )

    observed = observe_antigravity_threads(
        ["conv-idle", "conv-open", "conv-missing"], brain_root=brain
    )
    assert observed["conv-idle"].state is HostThreadState.IDLE
    assert observed["conv-idle"].last_turn_ended_at == "2026-12-02T09:02:00Z"
    assert observed["conv-open"].state is HostThreadState.TURN_OPEN
    assert observed["conv-open"].turn_started_at == "2026-12-02T09:10:00Z"
    assert observed["conv-missing"].state is HostThreadState.UNKNOWN
    assert observed["conv-missing"].reason is HostThreadUnknownReason.THREAD_NOT_FOUND

    identity_open = observe_antigravity_thread_execution_identity(
        "conv-open", brain_root=brain, activity=observed["conv-open"]
    )
    assert identity_open["status"] == "runtime_reported"
    assert identity_open["model"] == "gemini-4-neon-high"
    assert identity_open["provider"] == "Google"
    assert identity_open["active_turn_verified"] is True

    identity_idle = observe_antigravity_thread_execution_identity(
        "conv-idle", brain_root=brain, activity=observed["conv-idle"]
    )
    assert identity_idle["model"] == "gemini-4-carbon-high"
    assert identity_idle["active_turn_verified"] is False

    # Turn-boundary verification: when a new USER_INPUT opens Turn 2 after Turn 1's
    # completed PLANNER_RESPONSE, historical model is retained with active_turn_verified=False
    # until Turn 2 records its own MODEL event.
    new_turn_records = [
        {
            "step_index": 0,
            "source": "USER_EXPLICIT",
            "type": "USER_INPUT",
            "status": "DONE",
            "created_at": "2026-12-02T09:20:00Z",
            "content": "Turn 1 prompt",
        },
        {
            "step_index": 1,
            "source": "MODEL",
            "type": "PLANNER_RESPONSE",
            "status": "DONE",
            "created_at": "2026-12-02T09:21:00Z",
            "model": "gemini-4-argon-high",
            "tool_calls": [],
            "content": "Turn 1 answer",
        },
        {
            "step_index": 2,
            "source": "USER_EXPLICIT",
            "type": "USER_INPUT",
            "status": "DONE",
            "created_at": "2026-12-02T09:25:00Z",
            "content": "Turn 2 prompt before any model event",
        },
    ]
    _write_transcript(brain, "conv-new-turn", new_turn_records)
    obs_before_model = observe_antigravity_threads(["conv-new-turn"], brain_root=brain)
    assert obs_before_model["conv-new-turn"].state is HostThreadState.TURN_OPEN
    id_before_model = observe_antigravity_thread_execution_identity(
        "conv-new-turn",
        brain_root=brain,
        activity=obs_before_model["conv-new-turn"],
    )
    assert id_before_model["status"] == "runtime_reported"
    assert id_before_model["model"] == "gemini-4-argon-high"
    assert id_before_model["active_turn_verified"] is False

    new_turn_records.append(
        {
            "step_index": 3,
            "source": "MODEL",
            "type": "PLANNER_RESPONSE",
            "status": "DONE",
            "created_at": "2026-12-02T09:25:04Z",
            "model": "gemini-4-neon-high",
            "tool_calls": [{"name": "read_file", "args": {}}],
        }
    )
    _write_transcript(brain, "conv-new-turn", new_turn_records)
    obs_after_model = observe_antigravity_threads(["conv-new-turn"], brain_root=brain)
    assert obs_after_model["conv-new-turn"].state is HostThreadState.TURN_OPEN
    id_after_model = observe_antigravity_thread_execution_identity(
        "conv-new-turn",
        brain_root=brain,
        activity=obs_after_model["conv-new-turn"],
    )
    assert id_after_model["model"] == "gemini-4-neon-high"
    assert id_after_model["active_turn_verified"] is True

    # Symlink escape outside brain_root is rejected as RECORD_UNRECOGNIZED.
    outside = tmp_path / "outside-conv"
    outside.mkdir()
    (brain / "conv-escape").symlink_to(outside)
    escaped = observe_antigravity_threads(["conv-escape"], brain_root=brain)
    assert escaped["conv-escape"].state is HostThreadState.UNKNOWN
    assert escaped["conv-escape"].reason is HostThreadUnknownReason.RECORD_UNRECOGNIZED

    # Live Language Server archived flag overrides local idle transcript.
    monkeypatch.setattr(
        "loopx.hosts.agy.thread_activity._probe_ls_conversation",
        lambda _url, _tok, cid: (
            {"status": "archived", "update_time": "2026-12-02T09:05:00Z"}
            if cid == "conv-idle"
            else None
        ),
    )
    ls_observed = observe_antigravity_threads(
        ["conv-idle"],
        brain_root=brain,
        discover_ls_fn=lambda: {"url": "http://127.0.0.1:4200", "csrf_token": "tok"},
    )
    assert ls_observed["conv-idle"].state is HostThreadState.ARCHIVED


def test_peer_host_route_and_deep_link_resolve_antigravity_lanes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolate_env(tmp_path, monkeypatch)
    brain = tmp_path / "brain"
    brain.mkdir()
    _write_transcript(
        brain,
        "agy-active-1",
        [
            {
                "step_index": 0,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "created_at": "2026-12-02T10:00:00Z",
                "model": "gemini-4-carbon-high",
                "tool_calls": [],
            }
        ],
    )
    _write_transcript(
        brain,
        "agy-active-2",
        [
            {
                "step_index": 0,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "created_at": "2026-12-02T10:01:00Z",
                "model": "gemini-4-neon-high",
                "tool_calls": [],
            }
        ],
    )
    monkeypatch.setenv(ANTIGRAVITY_BRAIN_ROOT_ENV, str(brain))

    locator = antigravity_conversation_deep_link_locator("conversation://agy-active-1")
    assert locator["kind"] == "antigravity_deep_link"
    assert locator["host_family"] == "antigravity"
    assert locator["thread_id"] == "agy-active-1"
    with pytest.raises(ValueError, match="existing Antigravity conversation"):
        antigravity_conversation_deep_link_locator("conversation://new")

    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "goals": [
                    {
                        "id": "goal-agy",
                        "repo": str(tmp_path),
                        "coordination": {
                            "registered_agents": ["steward", "antigravity", "dual"],
                            "thread_agent_bindings": [
                                {
                                    "agent_id": "antigravity",
                                    "host_surface": "agy",
                                    "thread_id": "agy-active-1",
                                },
                                {
                                    "agent_id": "dual",
                                    "host_surface": "agy",
                                    "thread_id": "agy-active-1",
                                },
                                {
                                    "agent_id": "dual",
                                    "host_surface": "antigravity-app",
                                    "thread_id": "agy-active-2",
                                },
                            ],
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    # Single bound agy agent resolves when not shared; here agy-active-1 is shared with dual,
    # so forward binding conflict fails closed on agy-active-1 while agy-active-2 resolves cleanly!
    conflict_route = resolve_peer_host_route(
        registry, goal_id="goal-agy", agent_id="antigravity"
    )
    assert conflict_route["status"] == "ambiguous"
    assert conflict_route["reason"] == "binding_identity_conflict"

    # Fix registry so antigravity uniquely owns agy-active-1 and dual owns two bindings.
    registry.write_text(
        json.dumps(
            {
                "goals": [
                    {
                        "id": "goal-agy",
                        "repo": str(tmp_path),
                        "coordination": {
                            "registered_agents": ["steward", "antigravity", "dual"],
                            "thread_agent_bindings": [
                                {
                                    "agent_id": "antigravity",
                                    "host_surface": "agy",
                                    "thread_id": "agy-active-1",
                                },
                                {
                                    "agent_id": "dual",
                                    "host_surface": "agy",
                                    "thread_id": "agy-active-2",
                                },
                                {
                                    "agent_id": "dual",
                                    "host_surface": "antigravity-app",
                                    "thread_id": "agy-missing",
                                },
                            ],
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    resolved = resolve_peer_host_route(
        registry, goal_id="goal-agy", agent_id="antigravity"
    )
    assert resolved["status"] == "resolved"
    assert resolved["selected_route"] == {
        "host_surface": "agy",
        "thread_id": "agy-active-1",
    }
    assert resolved["host_observation"]["state"] == "idle"
    assert resolved["execution_identity"]["model"] == "gemini-4-carbon-high"

    # Explicit conversation:// link selects dual's readable agy-active-2 lane.
    selected_dual = resolve_peer_host_route(
        registry,
        goal_id="goal-agy",
        agent_id="dual",
        thread_link="conversation://agy-active-2",
    )
    assert selected_dual["status"] == "resolved"
    assert selected_dual["selected_route"] == {
        "host_surface": "agy",
        "thread_id": "agy-active-2",
    }

    bound = resolve_registry_thread_agent_binding(
        registry_path=registry, thread_link="conversation://agy-active-1"
    )
    assert bound["status"] == "bound"
    assert bound["goal_id"] == "goal-agy"
    assert bound["agent_id"] == "antigravity"
    assert bound["host_family"] == "antigravity"


@pytest.mark.parametrize("case", ["replaced", "history", "gap", "nan", "oversize"])
def test_doctor_watchdog_receipts_stay_with_one_installation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    brain, launch, state = (tmp_path / name for name in ("brain", "launch", "state"))
    launch.mkdir()
    state.mkdir()
    monkeypatch.setenv(ANTIGRAVITY_BRAIN_ROOT_ENV, str(brain))
    monkeypatch.setenv(ANTIGRAVITY_LAUNCH_AGENTS_DIR_ENV, str(launch))
    binding = dict(agent_id="agent", host_surface="agy", thread_id="thread")
    goal = dict(id="goal", coordination=dict(thread_agent_bindings=[binding]))
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"goals": [goal]}), encoding="utf-8")
    plist = launch / "com.loopx.agy-watchdog.test.plist"

    def install(directory: Path) -> None:
        args = [
            "heartbeat-tick",
            "--goal-id",
            "goal",
            "--agent-id",
            "agent",
            "--conversation-id",
            "thread",
            "--state-dir",
            str(directory),
        ]
        plist.write_bytes(plistlib.dumps({"ProgramArguments": args}))

    install(tmp_path / "missing" if case == "replaced" else state)
    prompt = "LoopX managed heartbeat bootstrap v2"
    now = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=1)
    stamp = now.isoformat().replace("+00:00", "Z")
    transcript = _write_transcript(
        brain,
        "thread",
        [
            dict(
                source="USER_EXPLICIT",
                content=prompt,
                created_at=stamp,
                type="USER_INPUT",
            ),
            dict(
                source="MODEL", created_at=stamp, type="PLANNER_RESPONSE", status="DONE"
            ),
        ],
    )
    send = dict(
        goal_id="goal",
        agent_id="agent",
        conversation_id="thread",
        prompt_sha256=hashlib.sha256(prompt.encode()).hexdigest(),
    )
    epochs = {
        "replaced": [now.timestamp()],
        "history": [now.timestamp() + offset for offset in (-301, 6, -300)],
        "gap": [now.timestamp() - 301, now.timestamp() + 6],
        "nan": [float("nan")],
        "oversize": [10**400, now.timestamp()],
    }[case]
    receipts = [dict(send, sent_at_epoch=epoch) for epoch in epochs]
    key = hashlib.sha256(b"thread").hexdigest()
    (state / f"{key}.json").write_text(
        json.dumps({"confirmed_deliveries": receipts}), encoding="utf-8"
    )
    read_bytes = Path.read_bytes
    read_tail = thread_activity._read_tail_lines
    scans = 0

    def replace_after_read(path: Path) -> bytes:
        data = read_bytes(path)
        if path == plist and case == "replaced":
            install(state)
        return data

    def count_reads(path: Path, *, root: Path, max_bytes: int) -> tuple[str, list[str]]:
        nonlocal scans
        if path == transcript and max_bytes == thread_activity._EVIDENCE_TAIL_BYTES:
            scans += 1
        return read_tail(path, root=root, max_bytes=max_bytes)

    monkeypatch.setattr(Path, "read_bytes", replace_after_read)
    monkeypatch.setattr(thread_activity, "_read_tail_lines", count_reads)
    result = collect_registry_host_delivery_diagnosis(registry_path=registry)
    if case in ("replaced", "gap", "nan"):
        assert result["status"] == "unverified"
        if case == "replaced":
            next_result = collect_registry_host_delivery_diagnosis(registry_path=registry)
            assert next_result["status"] == "fresh"
    else:
        assert result["status"] == "fresh"
        assert scans == 1


def test_antigravity_watchdog_delivery_windows_and_doctor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolate_env(tmp_path, monkeypatch)
    brain = tmp_path / "brain"
    launch_dir = tmp_path / "LaunchAgents"
    codex_home = tmp_path / "codex-home"
    watchdog_state_dir = tmp_path / "watchdog-state"
    brain.mkdir()
    launch_dir.mkdir()
    codex_home.mkdir()
    monkeypatch.setenv(ANTIGRAVITY_BRAIN_ROOT_ENV, str(brain))
    monkeypatch.setenv(ANTIGRAVITY_LAUNCH_AGENTS_DIR_ENV, str(launch_dir))
    monkeypatch.setenv("LOOPX_CODEX_HOMES", str(codex_home))

    now = datetime.now(timezone.utc)
    now_epoch = now.timestamp()
    recent_epoch = now_epoch - 300.0
    recent_iso = (now - timedelta(minutes=5)).isoformat().replace("+00:00", "Z")

    plist_payload = {
        "Label": "com.loopx.agy-watchdog.test1234",
        "StartInterval": 180,
        "ProgramArguments": [
            "python3",
            "-m",
            "loopx.hosts.agy.host_runtime",
            "heartbeat-tick",
            "--goal-id",
            "goal-doc",
            "--agent-id",
            "antigravity",
            "--conversation-id",
            "agy-watched",
            "--state-dir",
            str(watchdog_state_dir),
            "--long-idle-seconds",
            "1200",
        ],
    }
    (launch_dir / "com.loopx.agy-watchdog.test1234.plist").write_bytes(
        plistlib.dumps(plist_payload)
    )

    # 1. Counterfactual: ordinary user question quoting the bootstrap header with ZERO
    # watchdog sends must NOT be counted as confirmed delivery evidence!
    transcript_rows: list[dict[str, Any]] = [
        {
            "step_index": 0,
            "source": "USER_EXPLICIT",
            "type": "USER_INPUT",
            "status": "DONE",
            "created_at": recent_iso,
            "content": "LoopX managed heartbeat bootstrap v2\nWhy does the doc mention this header?",
        },
        {
            "step_index": 1,
            "source": "MODEL",
            "type": "PLANNER_RESPONSE",
            "status": "DONE",
            "created_at": recent_iso,
            "model": "gemini-4-carbon-high",
            "tool_calls": [],
        },
    ]
    _write_transcript(brain, "agy-watched", transcript_rows)

    scope = HostDeliveryScope(
        goal_id="goal-doc",
        agent_id="antigravity",
        host_surface="agy",
        thread_id="agy-watched",
    )
    expectations = antigravity_delivery_expectations([scope])
    assert expectations[scope].expected_interval_minutes == 20
    assert expectations[scope].source == "antigravity_launchd_watchdog"

    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "goals": [
                    {
                        "id": "goal-doc",
                        "status": "active",
                        "repo": str(tmp_path),
                        "coordination": {
                            "registered_agents": ["antigravity", "interactive-only"],
                            "thread_agent_bindings": [
                                {
                                    "agent_id": "antigravity",
                                    "host_surface": "agy",
                                    "thread_id": "agy-watched",
                                },
                                {
                                    "agent_id": "interactive-only",
                                    "host_surface": "agy",
                                    "thread_id": "agy-unwatched",
                                },
                            ],
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    unverified_evidence = antigravity_delivery_evidence([scope])
    assert unverified_evidence[scope] is None
    unverified_diag = collect_registry_host_delivery_diagnosis(registry_path=registry)
    assert unverified_diag["status"] == "unverified"
    assert unverified_diag["counts"]["fresh"] == 0
    assert unverified_diag["counts"]["unknown"] == 1

    # 2. Real watchdog send records host state bound to (goal_id, agent_id, conversation_id)
    # and appends the bootstrap prompt to transcript -> confirmed fresh delivery!
    monkeypatch.setattr(time, "time", lambda: recent_epoch)
    monkeypatch.setattr(
        host_runtime,
        "_discover_endpoint",
        lambda: ("http://127.0.0.1:4100", "csrf-doc", 9100),
    )
    monkeypatch.setattr(
        host_runtime, "_process_start_epoch", lambda _pid: recent_epoch - 3600.0
    )
    monkeypatch.setattr(
        host_runtime,
        "_probe_cascade_summary",
        lambda _u, _t, _c: ("CASCADE_RUN_STATUS_IDLE", recent_epoch - 1500.0),
    )
    monkeypatch.setattr(host_runtime, "_admitted", lambda _a: True)

    def deliver_to_transcript(_url: str, _tok: str, cid: str, prompt: str) -> None:
        assert cid == "agy-watched"
        transcript_rows.extend(
            [
                {
                    "step_index": len(transcript_rows),
                    "source": "USER_EXPLICIT",
                    "type": "USER_INPUT",
                    "status": "DONE",
                    "created_at": recent_iso,
                    "content": prompt,
                },
                {
                    "step_index": len(transcript_rows) + 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "created_at": recent_iso,
                    "model": "gemini-4-carbon-high",
                    "tool_calls": [],
                },
            ]
        )
        _write_transcript(brain, cid, transcript_rows)

    monkeypatch.setattr(host_runtime, "_send_wake_message", deliver_to_transcript)
    tick_res = host_runtime.heartbeat_tick(
        Namespace(
            cli_bin="loopx",
            registry=str(registry),
            runtime_root=str(tmp_path / "runtime"),
            goal_id="goal-doc",
            agent_id="antigravity",
            conversation_id="agy-watched",
            state_dir=str(watchdog_state_dir),
            long_idle_seconds=1200,
            cooldown_seconds=1800,
            dry_run=False,
        )
    )
    assert tick_res["action"] == "woken"

    evidence = antigravity_delivery_evidence([scope])
    assert evidence[scope] == recent_iso

    diagnosis = collect_registry_host_delivery_diagnosis(registry_path=registry)
    assert diagnosis["status"] == "fresh"
    assert diagnosis["counts"]["fresh"] == 1
    check = host_delivery_diagnosis_check(diagnosis)
    assert check["id"] == HOST_DELIVERY_CHECK_ID
    assert check["ok"] is True

    # Status projection attaches both activity and delivery window for agy.
    projection: dict[str, Any] = {
        "run_history": {"goals": json.loads(registry.read_text())["goals"]}
    }
    attach_host_thread_activity(
        projection,
        observers={"agy": lambda ids: observe_antigravity_threads(ids, brain_root=brain)},
        now=now,
    )
    attach_host_delivery_windows(
        projection,
        expectations=antigravity_delivery_expectations,
        evidence=antigravity_delivery_evidence,
        now=now,
    )
    threads = projection["run_history"]["goals"][0]["host_thread_activity"]["threads"]
    assert threads[0]["agent_id"] == "antigravity"
    assert threads[0]["state"] == "idle"
    assert threads[0]["delivery_window"]["state"] == "fresh"


def test_heartbeat_tick_wakes_immediately_on_new_inbox_delegation_and_dedups(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from loopx.chat.agent import CodexChatAgentError

    _isolate_env(tmp_path, monkeypatch)
    brain = tmp_path / "brain"
    brain.mkdir()
    monkeypatch.setenv(ANTIGRAVITY_BRAIN_ROOT_ENV, str(brain))

    sent: list[dict[str, object]] = []
    ls_started = 1_764_100_000.0
    last_turn = ls_started + 600.0
    clock = [last_turn + 120.0]  # Only 2 minutes idle (< 2400s long_idle_seconds!)
    probe_holder: list[PendingInboxAttentionProbe] = [
        PendingInboxAttentionProbe(status="pending", digest="digest-req-1")
    ]
    send_error: list[BaseException | None] = [None]
    attempted_prompts: list[str] = []
    admitted = True

    monkeypatch.setattr(time, "time", lambda: clock[0])
    monkeypatch.setattr(
        host_runtime,
        "_discover_endpoint",
        lambda: ("http://127.0.0.1:4100", "csrf-synth", 9001),
    )
    monkeypatch.setattr(host_runtime, "_process_start_epoch", lambda _pid: ls_started)
    monkeypatch.setattr(
        host_runtime,
        "_probe_cascade_summary",
        lambda _u, _t, _c: ("CASCADE_RUN_STATUS_IDLE", last_turn),
    )
    monkeypatch.setattr(host_runtime, "_admitted", lambda _args: admitted)
    monkeypatch.setattr(
        host_runtime, "_probe_pending_inbox_attention", lambda _args, _route: probe_holder[0]
    )
    # A complete trajectory can still omit a send which has reached the host.
    monkeypatch.setattr(host_runtime, "_rpc_post", lambda *_a, **_kw: {
        "numTotalSteps": 0, "trajectory": {"cascadeId": "conv-agy-1"},
    })

    def fake_send(url: str, token: str, cid: str, prompt: str) -> None:
        attempted_prompts.append(prompt)
        if send_error[0] is not None:
            raise send_error[0]
        sent.append({"url": url, "token": token, "cid": cid, "prompt": prompt})

    monkeypatch.setattr(host_runtime, "_send_wake_message", fake_send)

    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"goals": [{"id": "goal-agy", "repo": str(tmp_path), "coordination": {
        "registered_agents": ["antigravity"],
        "thread_agent_bindings": [{"host_surface": "agy", "thread_id": "conv-agy-1", "agent_id": "antigravity"}],
    }}]}), encoding="utf-8")

    def make_args(*, dry_run: bool = False) -> Namespace:
        return Namespace(
            cli_bin="loopx",
            registry=str(registry),
            runtime_root=str(tmp_path / "runtime"),
            goal_id="goal-agy",
            agent_id="antigravity",
            conversation_id="conv-agy-1",
            state_dir=str(tmp_path / "state"),
            long_idle_seconds=2400,
            cooldown_seconds=1800,
            dry_run=dry_run,
        )

    args = make_args()

    admitted = False
    assert host_runtime.heartbeat_tick(args)["reason"] == "not_admitted"
    assert not attempted_prompts
    admitted = True

    # 1. Pre-send failure (ConnectionRefusedError wrapped in CodexChatAgentError) releases
    # reservation without committing last_woken_inbox_digest, so 180s later it retries!
    refused = CodexChatAgentError("transport_failed", gate=None)
    refused.__cause__ = ConnectionRefusedError("connection refused")
    send_error[0] = refused
    pre_send_fail = host_runtime.heartbeat_tick(args)
    assert pre_send_fail["ok"] is False
    assert pre_send_fail["action"] == "send_failed"
    assert len(sent) == 0

    send_error[0] = None
    clock[0] += 180.0
    first = host_runtime.heartbeat_tick(args)
    assert first == {
        "ok": True,
        "action": "woken",
        "reason": "pending_inbox_attention",
        "status": "CASCADE_RUN_STATUS_IDLE",
        "ls_pid": 9001,
    }
    assert len(sent) == 1
    assert "manager-inbox read --attention-only" in str(sent[0]["prompt"])

    # 2. Successful delivery deduplicates on next 3m tick.
    clock[0] += 180.0
    second = host_runtime.heartbeat_tick(args)
    assert second["action"] == "skipped"
    assert second["reason"] == "active_wait_or_cooldown"
    assert len(sent) == 1

    # 3. Preview (--dry-run) when inbox appears empty does NOT touch state file bytes,
    # and restoring the same digest does NOT trigger a second delivery!
    state_files = list((tmp_path / "state").glob("*.json"))
    assert len(state_files) == 1
    state_file = state_files[0]
    bytes_before_preview = state_file.read_bytes()

    probe_holder[0] = PendingInboxAttentionProbe(status="empty", digest=None)
    preview_empty = host_runtime.heartbeat_tick(make_args(dry_run=True))
    assert preview_empty["action"] == "skipped"
    assert state_file.read_bytes() == bytes_before_preview

    probe_holder[0] = PendingInboxAttentionProbe(status="pending", digest="digest-req-1")
    after_preview_restore = host_runtime.heartbeat_tick(args)
    assert after_preview_restore["action"] == "skipped"
    assert len(sent) == 1

    # 4. Transient unavailable inbox read (both real probe on missing registry and mocked
    # unavailable status) preserves last_woken_inbox_digest so deduplication survives!
    real_unavail = probe_pending_inbox_attention(
        runtime_root=tmp_path / "missing-rt",
        registry_path=tmp_path / "missing-reg.json",
        goal_id="goal-agy",
        agent_id="antigravity",
    )
    assert real_unavail.status == "unavailable"

    probe_holder[0] = real_unavail
    clock[0] += 180.0
    during_unavail = host_runtime.heartbeat_tick(args)
    assert during_unavail["action"] == "skipped"
    assert json.loads(state_file.read_text(encoding="utf-8")).get("last_woken_inbox_digest") == "digest-req-1"

    probe_holder[0] = PendingInboxAttentionProbe(status="pending", digest="digest-req-1")
    clock[0] += 180.0
    after_unavail_restore = host_runtime.heartbeat_tick(args)
    assert after_unavail_restore["action"] == "skipped"
    assert len(sent) == 1

    # 5. Ambiguous post-dispatch timeout does NOT blindly resend while receipt is unverified,
    # and promotes to committed once the conversation transcript shows receipt!
    probe_holder[0] = PendingInboxAttentionProbe(status="pending", digest="digest-req-2")
    send_error[0] = CodexChatAgentError("rpc_timeout", gate=None)
    ambig_fail = host_runtime.heartbeat_tick(args)
    assert ambig_fail["ok"] is False
    assert ambig_fail["action"] == "send_failed"
    assert len(sent) == 1

    send_error[0] = None
    clock[0] += 180.0
    held_unverified = host_runtime.heartbeat_tick(args)
    assert held_unverified["action"] == "skipped"
    assert held_unverified["reason"] == "ambiguous_wake_unverified"
    assert len(sent) == 1

    inflight = json.loads(state_file.read_text(encoding="utf-8"))["inflight_inbox_wake"]
    # An independent Turn can clear the inbox before the provider receipt appears.
    # New mail and other watchdog reasons must not overtake that unresolved send.
    for changed_probe in (
        PendingInboxAttentionProbe(status="empty"),
        PendingInboxAttentionProbe(status="pending", digest="digest-req-3"),
    ):
        probe_holder[0] = changed_probe
        clock[0] += 180.0
        held = host_runtime.heartbeat_tick(args)
        assert held["reason"] == "ambiguous_wake_unverified"
        assert json.loads(state_file.read_text(encoding="utf-8"))["inflight_inbox_wake"] == inflight
        assert len(sent) == 1
    args.long_idle_seconds = 60
    assert host_runtime.heartbeat_tick(args)["reason"] == "ambiguous_wake_unverified"
    assert len(sent) == 1
    args.long_idle_seconds = 2400
    probe_holder[0] = PendingInboxAttentionProbe(status="pending", digest="digest-req-2")

    # Simulate host actually having recorded the sent prompt in transcript.jsonl ->
    # next tick verifies receipt and promotes digest-req-2 to committed without resending!
    receipt_iso = (
        datetime.fromtimestamp(inflight["reserved_at"] + 10.0, tz=timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )
    _write_transcript(
        brain,
        "conv-agy-1",
        [
            {
                "step_index": 0,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "status": "DONE",
                "created_at": receipt_iso,
                "content": attempted_prompts[-1],
            }
        ],
    )
    clock[0] += 180.0
    reconciled = host_runtime.heartbeat_tick(args)
    assert reconciled["action"] == "skipped"
    assert reconciled["reason"] == "active_wait_or_cooldown"
    assert len(sent) == 1
    promoted_state = json.loads(state_file.read_text(encoding="utf-8"))
    assert promoted_state["last_woken_inbox_digest"] == "digest-req-2"
    assert "inflight_inbox_wake" not in promoted_state

    # 6. Confirmed empty inbox (status='empty') on real tick clears last_woken_inbox_digest.
    probe_holder[0] = PendingInboxAttentionProbe(status="empty", digest=None)
    clock[0] += 180.0
    cleared = host_runtime.heartbeat_tick(args)
    assert cleared["action"] == "skipped"
    saved_state = json.loads(state_file.read_text(encoding="utf-8"))
    assert "last_woken_inbox_digest" not in saved_state

    # After reconciling the earlier attempt, a new pending set can wake the same thread.
    probe_holder[0] = PendingInboxAttentionProbe(status="pending", digest="digest-req-3")
    assert host_runtime.heartbeat_tick(args)["reason"] == "pending_inbox_attention"
    assert len(sent) == 2
    assert len(set(attempted_prompts)) == len(attempted_prompts)


def test_watchdog_wakes_for_new_signals_without_repeating_confirmed_mail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    registry = tmp_path / "registry.json"
    conversation = "fixture-thread"
    registry.write_text(json.dumps({"goals": [{
        "id": "delivery", "repo": str(tmp_path), "status": "active",
        "coordination": {"registered_agents": ["reviewer"], "thread_agent_bindings": [
            {"agent_id": "reviewer", "host_surface": "agy", "thread_id": conversation},
        ]},
    }]}), encoding="utf-8")
    args = Namespace(cli_bin="loopx", registry=str(registry), runtime_root=str(tmp_path / "runtime"),
                     goal_id="delivery", agent_id="reviewer", conversation_id=conversation,
                     state_dir=str(tmp_path / "watchdog"))
    pending: tuple[str, ...] = ("request-a", "result-b")
    clock = [time.time()]
    last_turn = clock[0] - 120
    monkeypatch.setattr(time, "time", lambda: clock[0])
    monkeypatch.setattr(host_runtime, "_discover_endpoint", lambda: ("http://127.0.0.1:4100", "synthetic", 9001))
    monkeypatch.setattr(host_runtime, "_process_start_epoch", lambda _pid: last_turn - 600)
    monkeypatch.setattr(host_runtime, "_probe_cascade_summary", lambda *_: ("CASCADE_RUN_STATUS_IDLE", last_turn))
    monkeypatch.setattr(host_runtime, "_admitted", lambda _args: True)
    monkeypatch.setattr(host_runtime, "_probe_pending_inbox_attention", lambda *_: SimpleNamespace(
        status="pending" if pending else "empty",
        digest=":".join(pending) if pending else None,
        signal_keys=pending,
    ))
    wakes: list[str] = []
    monkeypatch.setattr(host_runtime, "_send_wake_message", lambda _u, _t, cid, _prompt: wakes.append(cid))

    assert host_runtime.heartbeat_tick(args)["reason"] == "pending_inbox_attention"
    clock[0] += host_runtime.MIN_INBOX_WAKE_COOLDOWN_SECONDS + 1
    pending = ("request-a",)
    assert host_runtime.heartbeat_tick(args)["action"] == "skipped"

    pending = ("request-a", "new-request")
    assert host_runtime.heartbeat_tick(args)["reason"] == "pending_inbox_attention"
    clock[0] += host_runtime.MIN_INBOX_WAKE_COOLDOWN_SECONDS + 1
    pending = ("request-a", "result-b", "new-request")
    assert host_runtime.heartbeat_tick(args)["action"] == "skipped"
    assert wakes == [conversation, conversation]

    pending = ()
    assert host_runtime.heartbeat_tick(args)["action"] == "skipped"
    pending = ("result-b",)
    assert host_runtime.heartbeat_tick(args)["reason"] == "pending_inbox_attention"
    assert wakes == [conversation, conversation, conversation]


@pytest.mark.parametrize("revocation", ["unbound", "reassigned", "agent_removed", "after_admission", "goal_stopped"])
def test_watchdog_requires_current_authorized_route_for_restart_wake(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, revocation: str,
) -> None:
    registry = tmp_path / "registry.json"
    coordination = {
        "registered_agents": ["other"] if revocation == "agent_removed" else ["reviewer", "other"],
        "thread_agent_bindings": [] if revocation == "unbound" else [{
            "agent_id": "other" if revocation == "reassigned" else "reviewer",
            "host_surface": "agy",
            "thread_id": "fixture-thread",
        }],
    }
    goal = {"id": "delivery", "repo": str(tmp_path), "coordination": coordination}
    snapshot = {"goals": [goal]}
    registry.write_text(json.dumps(snapshot), encoding="utf-8")
    args = Namespace(
        cli_bin="loopx", registry=str(registry), runtime_root=str(tmp_path / "runtime"),
        goal_id="delivery", agent_id="reviewer", conversation_id="fixture-thread",
        state_dir=str(tmp_path / "watchdog"),
    )

    def admit(_args: Namespace) -> bool:
        if revocation == "after_admission":
            coordination["thread_agent_bindings"] = []
        if revocation == "goal_stopped":
            goal["status"] = "stopped"
        if revocation in {"after_admission", "goal_stopped"}:
            registry.write_text(json.dumps(snapshot), encoding="utf-8")
        return True

    last_turn = time.time() - 120
    monkeypatch.setattr(host_runtime, "_discover_endpoint", lambda: ("http://127.0.0.1:4100", "fixture", 9001))
    monkeypatch.setattr(host_runtime, "_probe_cascade_summary", lambda *_args: ("CASCADE_RUN_STATUS_IDLE", last_turn))
    monkeypatch.setattr(host_runtime, "_process_start_epoch", lambda _pid: last_turn + 60)
    monkeypatch.setattr(host_runtime, "_admitted", admit)
    dispatched = []
    monkeypatch.setattr(host_runtime, "_send_wake_message", lambda *values: dispatched.append(values))

    assert host_runtime.heartbeat_tick(args)["action"] == "skipped"
    assert dispatched == []
    assert host_runtime._read_state(args) == {}


@pytest.mark.parametrize(("total_steps", "receipt_step"), [(1, 0), (140, 11), (140, 12), (450, 290)])
def test_restart_wake_reserves_peer_mail_arriving_during_admission(tmp_path, monkeypatch, total_steps, receipt_step):
    from loopx.control_plane.collaboration.peers import request

    _isolate_env(tmp_path, monkeypatch)
    registry = tmp_path / "registry.json"
    runtime = tmp_path / "runtime"
    goal, sender, receiver, conversation = "review", "requester", "reviewer", "fixture-thread"
    registry.write_text(json.dumps({"goals": [{"id": goal, "repo": str(tmp_path), "status": "active",
        "coordination": {"registered_agents": [sender, receiver], "thread_agent_bindings": [
            {"host_surface": "agy", "thread_id": conversation, "agent_id": receiver},
        ]}}]}), encoding="utf-8")
    args = Namespace(cli_bin="loopx", registry=str(registry), runtime_root=str(runtime),
                     goal_id=goal, agent_id=receiver, conversation_id=conversation,
                     state_dir=str(tmp_path / "watchdog"))
    brief = {"schema_version": "collaboration_brief_v0", "purpose": "Review a change",
             "context": "Verify the original facts", "constraints": [], "inputs": [],
             "acceptance": ["Check the change"], "return_requirement": "Report a finding"}
    sent: list[str] = []
    visible: list[dict[str, Any]] = []
    page_requests: list[tuple[int, int]] = []

    class LanguageServer(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            method = self.path.rsplit("/", 1)[-1]
            if method == "SendUserCascadeMessage":
                sent.append(payload["items"][0]["text"])
                body = b"{" if len(sent) == 1 else b"{}"
            elif method == "GetCascadeTrajectory":
                body = json.dumps({"numTotalSteps": len(visible), "trajectory": {"cascadeId": conversation}}).encode()
            elif method == "GetCascadeTrajectorySteps":
                start, end = payload["stepOffset"], payload["endIndex"]
                page_requests.append((start, end))
                body = json.dumps({"steps": visible[start:min(end, start + 64)]}).encode()
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: Any) -> None:
            pass

    def admit(_args):
        assert pending_inbox_attention_digest(runtime_root=runtime, registry_path=registry,
                                             goal_id=goal, agent_id=receiver) is None
        request(runtime, registry, goal, sender, receiver, "during-admission", brief)
        return True

    clock = [time.time()]
    last_turn = clock[0] - 120
    monkeypatch.setattr(time, "time", lambda: clock[0])
    monkeypatch.setattr(host_runtime, "_probe_cascade_summary", lambda *_: ("CASCADE_RUN_STATUS_IDLE", last_turn))
    monkeypatch.setattr(host_runtime, "_process_start_epoch", lambda _: last_turn + 60)
    monkeypatch.setattr(host_runtime, "_admitted", admit)
    with ThreadingHTTPServer(("127.0.0.1", 0), LanguageServer) as server:
        runner = Thread(target=server.serve_forever, daemon=True)
        runner.start()
        monkeypatch.setattr(host_runtime, "_discover_endpoint",
                            lambda: (f"http://127.0.0.1:{server.server_port}", "fixture", 9001))
        try:
            first = host_runtime.heartbeat_tick(args)
            assert first["action"] == "send_failed" and first["reason"] == "ls_restarted_since_last_turn"
            reserved = host_runtime._read_state(args).get("inflight_inbox_wake")
            monkeypatch.setattr(host_runtime, "_admitted", lambda _: True)
            second = host_runtime.heartbeat_tick(args)
            assert sent and len(sent) == 1
            assert second["reason"] == "ambiguous_wake_unverified"
            assert reserved["state"] == "ambiguous" and reserved["signal_keys"]
            def idle_step(index):
                return {
                    "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
                    "metadata": {"sourceTrajectoryStepInfo": {"stepIndex": index}},
                }

            visible.extend(idle_step(index) for index in range(total_steps))
            visible[receipt_step] = {
                "type": "CORTEX_STEP_TYPE_USER_INPUT", "userInput": {"userResponse": sent[0]},
                "metadata": {"sourceTrajectoryStepInfo": {"stepIndex": receipt_step},
                             "createdAt": datetime.fromtimestamp(clock[0], tz=timezone.utc).isoformat()},
            }
            if total_steps > 140:
                visible[2] = {
                    **visible[receipt_step],
                    "metadata": {"sourceTrajectoryStepInfo": {"stepIndex": 2},
                                 "createdAt": datetime.fromtimestamp(clock[0] - 20, tz=timezone.utc).isoformat()},
                }
            for _ in range(8):
                before = len(page_requests)
                assert host_runtime.heartbeat_tick(args)["action"] == "skipped"
                assert len(page_requests) - before <= 2
                state = host_runtime._read_state(args)
                if "inflight_inbox_wake" not in state:
                    break
                # Simulate more model steps arriving while the historical scan progresses.
                if total_steps > 140:
                    visible.extend(idle_step(index) for index in range(len(visible), len(visible) + 8))
            assert "inflight_inbox_wake" not in state
            assert state["last_woken_inbox_digest"] == reserved["digest"]
            assert len(state["confirmed_deliveries"]) == len(sent) == 1
            assert all(end - start <= 128 for start, end in page_requests)
            if total_steps > 140:
                assert [start for start, _ in page_requests if start <= receipt_step] == [0, 64, 128, 192, 256]
            if total_steps == 1:
                # Model a completed planner response before the next wake arrives.
                visible.append(idle_step(len(visible)))

            request(runtime, registry, goal, sender, receiver, "after-recovery", brief)
            clock[0] += host_runtime.MIN_INBOX_WAKE_COOLDOWN_SECONDS + 1
            assert host_runtime.heartbeat_tick(args)["reason"] == "pending_inbox_attention"
            assert len(sent) == 2
            clock[0] += host_runtime.MIN_INBOX_WAKE_COOLDOWN_SECONDS + 1
            assert host_runtime.heartbeat_tick(args)["action"] == "skipped"
            assert len(sent) == 2
        finally:
            server.shutdown()
            runner.join(timeout=5)


@pytest.mark.skipif(os.name != "posix", reason="native context delivery requires POSIX")
@pytest.mark.parametrize("backend", ["file", "sqlite"])
@pytest.mark.parametrize("scheduler, binds_inbox", [
    (["--antigravity_app"], True),
    (["--runtime-profile", "antigravity_app"], True),
    (["--host-surface", "antigravity_app", "--scheduler-owner", "host_automation",
      "--execution-mode", "hosted_automation"], True),
    (["--runtime-profile", "trae_app"], False),
], ids=["alias", "profile", "explicit", "other-host"])
def test_real_cli_antigravity_delegation_request_and_turn_bound_inbox_consume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str,
    scheduler: list[str], binds_inbox: bool,
) -> None:
    """End-to-end File + SQLite CLI verification of Antigravity peer route, inbox wake digest, and turn-bound peer-return consumption."""
    from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime
    from loopx.paths import global_registry_path
    from tests.control_plane.test_quota_settlement_cli import (
        AGENT_ID,
        GOAL_ID,
        TODO_ID,
        TURN_ID,
        _initialize_fixture_authority,
        _write_fixture,
    )

    _isolate_env(tmp_path, monkeypatch)
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    brain = tmp_path / "brain"
    brain.mkdir()
    _write_transcript(
        brain,
        "agy-worker-conv",
        [
            {
                "step_index": 0,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "created_at": "2026-12-02T10:00:00Z",
                "model": "gemini-4-neon-high",
                "tool_calls": [],
            }
        ],
    )

    project, runtime, registry = _write_fixture(tmp_path)
    configured = json.loads(registry.read_text(encoding="utf-8"))
    coordination = configured["goals"][0]["coordination"]
    reviewer = "fixture-reviewer"
    coordination["registered_agents"].append(reviewer)
    coordination["thread_agent_bindings"] = [
        {
            "agent_id": AGENT_ID,
            "host_surface": "agy",
            "thread_id": "agy-worker-conv",
        }
    ]
    registry.write_text(json.dumps(configured), encoding="utf-8")
    repository_bound = scheduler == ["--runtime-profile", "antigravity_app"]
    origin = "https://github.com/example/inbox-fixture.git"
    if repository_bound:
        state = project / configured["goals"][0]["state_file"]
        state.write_text(state.read_text().replace(
            "action_kind=validate -->",
            "action_kind=validate task_domain=code task_repository=git:github.com/example/inbox-fixture -->",
        ))
    _initialize_fixture_authority(
        project, runtime, provider=backend, handoff_mode="hard_lease"
    )

    subprocess.run(["git", "init", "-q", str(project)], check=True)
    if repository_bound:
        subprocess.run(["git", "-C", str(project), "remote", "add", "origin", origin], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(project),
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.org",
            "commit",
            "--allow-empty",
            "-qm",
            "Fixture",
        ],
        check=True,
    )
    workspace = tmp_path / "worktree"
    subprocess.run(
        [
            "git",
            "-C",
            str(project),
            "worktree",
            "add",
            "--quiet",
            "--detach",
            str(workspace),
            "HEAD",
        ],
        check=True,
    )

    base_env = {
        **os.environ,
        ANTIGRAVITY_BRAIN_ROOT_ENV: str(brain),
        "ANTIGRAVITY_CONVERSATION_ID": "agy-worker-conv",
        "LOOPX_USAGE_PING": "0",
    }
    base_env.pop("CODEX_THREAD_ID", None)

    def run_cli(
        *cli_args: str,
        cwd: Path = workspace,
        env_extra: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        env = {**base_env, **(env_extra or {})}
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "loopx.entrypoint",
                "--registry",
                str(registry),
                "--runtime-root",
                str(runtime),
                "--format",
                "json",
                *cli_args,
            ],
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
        return json.loads(proc.stdout)

    # 1. Peer request with --require-host-route and conversation:// link succeeds!
    brief_file = tmp_path / "brief.json"
    brief_file.write_text(
        json.dumps(
            {
                "schema_version": "collaboration_brief_v0",
                "purpose": "Review exact slice",
                "context": "Selected antigravity lane",
                "constraints": ["Keep PR open"],
                "inputs": [],
                "acceptance": ["Verify tests"],
                "return_requirement": "Report back",
            }
        ),
        encoding="utf-8",
    )
    req_from_peer = run_cli(
        "manager-inbox",
        "request",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        reviewer,
        "--peer-agent-id",
        AGENT_ID,
        "--peer-thread-link",
        "conversation://agy-worker-conv",
        "--require-host-route",
        "--operation-id",
        "op-agy-1",
        "--brief-file",
        str(brief_file),
    )
    assert req_from_peer["host_delivery"]["host_surface"] == "agy"
    assert req_from_peer["host_delivery"]["thread_id"] == "agy-worker-conv"
    assert req_from_peer["host_delivery"]["status"] == "not_attempted"

    # Pending inbox digest detects the unassessed request; disappears once acknowledged.
    digest_before = pending_inbox_attention_digest(
        runtime_root=runtime,
        registry_path=registry,
        goal_id=GOAL_ID,
        agent_id=AGENT_ID,
    )
    assert isinstance(digest_before, str) and len(digest_before) == 64
    global_registry_path(runtime).write_bytes(registry.read_bytes())
    args = Namespace(
        cli_bin=str(Path(sys.executable).with_name("loopx")),
        runtime_root=str(runtime),
        registry="@host-global",
        goal_id=GOAL_ID,
        agent_id=AGENT_ID,
        conversation_id="agy-worker-conv",
        state_dir=str(tmp_path / "watchdog-state"),
    )
    observed_inbox = host_runtime._probe_pending_inbox_attention(args, host_runtime._watchdog_route(args))
    assert observed_inbox.digest == digest_before
    assert observed_inbox.signal_keys
    accepted_prompts: list[str] = []
    visible_steps: list[dict[str, Any]] = []
    last_turn = time.time() - 120
    last_turn_iso = datetime.fromtimestamp(last_turn, tz=timezone.utc).isoformat()

    class LanguageServer(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            method = self.path.rsplit("/", 1)[-1]
            if payload.get("cascadeId", payload.get("conversationId")) != "agy-worker-conv":
                self.send_error(404)
                return
            response: dict[str, Any] | None
            if method == "GetConversation":
                response = {"id": "agy-worker-conv", "state": {
                    "runState": "RUN_STATE_IDLE", "updateTime": last_turn_iso,
                }}
            elif method == "GetCascadeTrajectory":
                response = {"numTotalSteps": len(visible_steps), "trajectory": {"cascadeId": "agy-worker-conv"}}
            elif method == "GetCascadeTrajectorySteps":
                response = {"steps": visible_steps}
            elif method == "SendUserCascadeMessage":
                accepted_prompts.append(payload["items"][0]["text"])
                response = None  # The host accepted the input before returning a malformed response.
            else:
                self.send_error(400)
                return
            body = b"{" if response is None else json.dumps(response).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: Any) -> None:
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), LanguageServer) as server, monkeypatch.context() as host:
        runner = Thread(target=server.serve_forever, daemon=True)
        runner.start()
        try:
            host.chdir(workspace)
            host.setenv("LOOPX_USAGE_PING", "0")
            host.setenv(ANTIGRAVITY_BRAIN_ROOT_ENV, str(brain))
            host.setenv("ANTIGRAVITY_CONVERSATION_ID", "agy-worker-conv")
            host.delenv("CODEX_THREAD_ID", raising=False)
            url = f"http://127.0.0.1:{server.server_port}"
            ls_started = last_turn + 60 if backend == "file" else last_turn - 60

            def tick() -> dict[str, Any]:
                child = subprocess.run(
                    [sys.executable, "-c", """
from argparse import Namespace
import json, sys
from loopx.hosts.agy import host_runtime
packet = json.load(sys.stdin)
host_runtime._discover_endpoint = lambda: (packet['url'], 'csrf-synth', 9001)
host_runtime._process_start_epoch = lambda _pid: packet['ls_started']
print(json.dumps(host_runtime.heartbeat_tick(Namespace(**packet['args']))))
"""],
                    input=json.dumps({"url": url, "ls_started": ls_started, "args": vars(args)}),
                    capture_output=True, text=True, timeout=60, check=True,
                )
                return json.loads(child.stdout)

            installed_cli = args.cli_bin
            unavailable_core = tmp_path / "unavailable-core"
            unavailable_core.write_text(f"#!{sys.executable}\nraise SystemExit(23)\n", encoding="utf-8")
            unavailable_core.chmod(0o700)
            args.cli_bin = str(unavailable_core)
            unavailable = tick()
            assert unavailable["action"] == "skipped"
            assert unavailable["reason"] == "scheduler_admission_unavailable"
            assert accepted_prompts == []
            assert host_runtime._read_state(args) == {}

            args.cli_bin = installed_cli
            first = tick()
            assert first["action"] == "send_failed"
            assert first["reason"] == ("ls_restarted_since_last_turn" if backend == "file" else "pending_inbox_attention")
            assert len(accepted_prompts) == 1
            assert tick()["reason"] == "ambiguous_wake_unverified"
            assert len(accepted_prompts) == 1

            visible_steps.append({
                "type": "CORTEX_STEP_TYPE_USER_INPUT", "userInput": {"userResponse": accepted_prompts[0]},
                "metadata": {"createdAt": datetime.now(timezone.utc).isoformat()},
            })
            args.agent_id = reviewer
            assert tick()["action"] == "skipped"
            args.agent_id = AGENT_ID
            assert len(accepted_prompts) == 1
            state = host_runtime._read_state(args)
            assert "inflight_inbox_wake" not in state
            assert state["last_woken_inbox_digest"] == digest_before
            assert len(state["confirmed_deliveries"]) == 1
            assert state["confirmed_deliveries"][0]["agent_id"] == AGENT_ID
            assert state["confirmed_deliveries"][0]["inbox_signal_keys"] == list(observed_inbox.signal_keys)
        finally:
            server.shutdown()
            runner.join(timeout=5)
    args.conversation_id = "unbound-conversation"
    assert host_runtime._probe_pending_inbox_attention(args, host_runtime._watchdog_route(args)).status == "unavailable"

    run_cli(
        "manager-inbox",
        "acknowledge",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--request-id",
        req_from_peer["request_id"],
        "--decision",
        "adopt",
        "--reason",
        "Adopted in test",
    )
    assert (
        pending_inbox_attention_digest(
            runtime_root=runtime,
            registry_path=registry,
            goal_id=GOAL_ID,
            agent_id=AGENT_ID,
        )
        is None
    )

    # 2. Outgoing peer request from AGENT_ID -> reviewer returns conclusion ->
    # Antigravity turn admission via --antigravity_app --context-delivery auto binds
    # manager-inbox read to the live Turn so acknowledge_command (read_token) is issued!
    out_req = run_cli(
        "manager-inbox",
        "request",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--peer-agent-id",
        reviewer,
        "--operation-id",
        "op-review-1",
        "--brief-file",
        str(brief_file),
    )
    run_cli(
        "manager-inbox",
        "acknowledge",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        reviewer,
        "--request-id",
        out_req["request_id"],
        "--decision",
        "adopt",
        "--reason",
        "Reviewing",
    )
    run_cli(
        "manager-inbox",
        "report",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        reviewer,
        "--request-id",
        out_req["request_id"],
        "--phase",
        "conclusion",
        "--reply-text",
        "Approved exact head.",
    )

    # Unbound preview (before Turn admission) does NOT expose acknowledge_command.
    preview_before = run_cli(
        "manager-inbox",
        "read",
        "--attention-only",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
    )
    assert "acknowledge_command" not in preview_before["peer_returns"]["items"][0]

    # All scheduler declarations use the same registered conversation and workspace.
    claim = run_cli(
        "todo",
        "claim",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--todo-id",
        TODO_ID,
        "--claimed-by",
        AGENT_ID,
    )
    assert claim["ok"] is True
    lease = run_cli(
        "task-lease", "inspect", "--goal-id", GOAL_ID, "--todo-id", TODO_ID,
    )
    assert lease["ok"] is True
    assert bool(lease["lease"].get("write_workspace")) is repository_bound
    guard = run_cli(
        "quota",
        "should-run",
        "--goal-id",
        GOAL_ID,
        "--todo-id",
        TODO_ID,
        "--agent-id",
        AGENT_ID,
        *scheduler,
        "--turn-instance-id",
        TURN_ID,
        "--context-delivery",
        "auto",
    )
    assert guard["ok"] is True

    if repository_bound:
        remote = ["git", "-C", str(workspace), "remote", "set-url", "origin"]
        subprocess.run([*remote, "https://github.com/example/other-fixture.git"], check=True)
        try:
            changed = run_cli(
                "manager-inbox", "read", "--attention-only",
                "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
            )
            assert "acknowledge_command" not in changed["peer_returns"]["items"][0]
        finally:
            subprocess.run([*remote, origin], check=True)

    # Bound read in same workspace & same ANTIGRAVITY_CONVERSATION_ID yields acknowledge_command!
    bound_read = run_cli(
        "manager-inbox",
        "read",
        "--attention-only",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
    )
    ret_item = next(
        r
        for r in bound_read["peer_returns"]["items"]
        if r["request_id"] == out_req["request_id"]
    )
    if not binds_inbox:
        assert "acknowledge_command" not in ret_item
        return
    assert "acknowledge_command" in ret_item
    journal_path, = (runtime / "context-delivery").glob("*/agy-inbox-turn.json")
    assert "inbox_workspace" not in json.loads(journal_path.read_text())

    # Negative cases: wrong cwd, wrong --turn-instance-id, or foreign ANTIGRAVITY_CONVERSATION_ID refuse binding!
    wrong_cwd = run_cli(
        "manager-inbox",
        "read",
        "--attention-only",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        cwd=project,
    )
    assert "acknowledge_command" not in wrong_cwd["peer_returns"]["items"][0]
    child = workspace / "subdirectory"
    child.mkdir()
    child_read = run_cli(
        "manager-inbox", "read", "--attention-only",
        "--goal-id", GOAL_ID, "--agent-id", AGENT_ID, cwd=child,
    )
    assert "acknowledge_command" not in child_read["peer_returns"]["items"][0]

    wrong_turn = run_cli(
        "manager-inbox",
        "read",
        "--attention-only",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--turn-instance-id",
        "other-turn",
    )
    assert "acknowledge_command" not in wrong_turn["peer_returns"]["items"][0]

    wrong_session = run_cli(
        "manager-inbox",
        "read",
        "--attention-only",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        env_extra={"ANTIGRAVITY_CONVERSATION_ID": "foreign-conv"},
    )
    assert "acknowledge_command" not in wrong_session["peer_returns"]["items"][0]

    # Execute the generated acknowledge_command and verify consumption succeeds!
    ack_argv = shlex.split(
        ret_item["acknowledge_command"].replace(
            "<accepted|deferred|rejected>", "accepted"
        )
    )
    if ack_argv and ack_argv[0] == "loopx":
        ack_argv = [sys.executable, "-m", "loopx.entrypoint", *ack_argv[1:]]
    ack_proc = subprocess.run(
        ack_argv,
        cwd=workspace,
        env=base_env,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    ack_payload = json.loads(ack_proc.stdout)
    assert ack_payload["ok"] is True


def test_probe_pending_inbox_attention_paginates_beyond_twenty_returns_with_read_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """probe_pending_inbox_attention must see all peer_returns beyond page 1 without shifting-window drift."""
    from loopx.capabilities.manager_context.roundtrip import report
    from loopx.control_plane.collaboration.inbox import acknowledge
    from loopx.control_plane.collaboration.peers import read_inbox, request

    _isolate_env(tmp_path, monkeypatch)
    registry = tmp_path / "registry.json"
    runtime = tmp_path / "runtime"
    goal, requester, peer = "maint", "builder", "reviewer"
    registry.write_text(
        json.dumps(
            {
                "goals": [
                    {
                        "id": goal,
                        "repo": str(tmp_path),
                        "status": "active",
                        "coordination": {"registered_agents": [requester, peer]},
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    brief = {
        "schema_version": "collaboration_brief_v0",
        "purpose": "Review slice",
        "context": "Check pagination parity",
        "constraints": [],
        "inputs": [],
        "acceptance": ["Return verdict"],
        "return_requirement": "Report conclusion",
    }

    # Seed 25 unconsumed peer returns (> 20-item page size) plus 1 incoming unassessed request.
    created_return_ids: set[str] = set()
    for index in range(25):
        req = request(runtime, registry, goal, requester, peer, f"op-ret-{index:02d}", brief)
        acknowledge(runtime, goal, peer, req["request_id"], "adopt", "Reviewing", registry=registry)
        report(runtime, goal, peer, req["request_id"], "conclusion", f"Verdict {index}", registry=registry)
        created_return_ids.add(req["request_id"])
    incoming = request(runtime, registry, goal, peer, requester, "op-in-01", brief)

    # Read-only paginated manager-inbox read --attention-only must see the exact same 25 returns + 1 incoming.
    seen_returns: set[str] = set()
    cursor = None
    pages = 0
    while True:
        page = read_inbox(
            runtime, registry, goal, requester, workspace=tmp_path, cursor=cursor, attention_only=True
        )
        pages += 1
        pr = page.get("peer_returns") or {}
        for item in pr.get("items", []):
            seen_returns.add(item["request_id"])
            assert "read_token" not in item
        cursor = pr.get("next_cursor")
        if not cursor or pages >= 10:
            break
    assert pages == 2
    assert seen_returns == created_return_ids

    probe_25 = probe_pending_inbox_attention(
        runtime_root=runtime, registry_path=registry, goal_id=goal, agent_id=requester
    )
    assert probe_25.status == "pending"
    assert probe_25.digest is not None
    # 25 peer returns + 1 unassessed incoming request = 26 unique signals (no 20-item truncation!).
    assert len(probe_25.signal_keys) == 26

    # Adding a 26th peer return must preserve all 26 prior signal_keys and add exactly 1 new key.
    extra = request(runtime, registry, goal, requester, peer, "op-ret-25", brief)
    acknowledge(runtime, goal, peer, extra["request_id"], "adopt", "Reviewing", registry=registry)
    report(runtime, goal, peer, extra["request_id"], "conclusion", "Verdict 25", registry=registry)
    probe_26 = probe_pending_inbox_attention(
        runtime_root=runtime, registry_path=registry, goal_id=goal, agent_id=requester
    )
    assert probe_26.status == "pending"
    assert len(probe_26.signal_keys) == 27
    assert set(probe_25.signal_keys).issubset(set(probe_26.signal_keys))
    assert probe_26.digest != probe_25.digest

    # Verify probe_pending_inbox_attention stayed read-only (did not record model_turn on deliveries).
    assert incoming["request_id"] not in seen_returns
