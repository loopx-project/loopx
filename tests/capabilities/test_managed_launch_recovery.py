"""Qualify an automatic start refusal against real Chat, Turn and Quota state."""
from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest

from loopx import codex_app_thread_activity
from loopx.capabilities.native_chat import managed_goal_continuation as continuation, managed_retry
from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter
from loopx.control_plane.goals.first_party_host_admission import FirstPartyHostRuntimeRejected
from test_managed_progress_recovery import _managed_progress
from test_native_steward_private import finish, steward as steward_fixture

steward = steward_fixture


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_refused_managed_launch_requires_independent_idle_evidence(steward, tmp_path, monkeypatch, provider):
    service, sid, owner, task, capture = _managed_progress(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    actor = service._request(sid, owner["agent_id"], "preview")["actor"]

    def refuse(adapter, *args, **kwargs):
        with adapter.session._launch_guard():
            raise FirstPartyHostRuntimeRejected("stale_goal_authority")

    def starts():
        return sum(json.loads(line)["method"] == "turn/start" for line in capture.read_bytes().splitlines())

    before = starts()
    with monkeypatch.context() as patch:
        patch.setattr(CodexAppServerAdapter, "start_native_task_turn", refuse)
        refused = finish(runtime, continuation.advance_idle_session(service, actor))
    original = refused["response"]["native_loopx"]
    assert original.get("error_code") == "stale_goal_authority", sorted(original)
    assert original["journal_observation"]["recovery_decision"]["reason"] == "host_outcome_unknown"
    assert refused["loopx_request"]["todo_id"] == task
    assert starts() == before
    assert continuation.advance_idle_session(service, actor) is None
    monkeypatch.setattr(managed_retry, "ADVANCEMENT_PRECOMMIT_RETRY_COOLDOWN_SECONDS", 0)
    session = store.load_session(sid)
    thread = session["upstream_thread_id"]
    trace = tmp_path / "observations.jsonl"
    monkeypatch.setattr(codex_app_thread_activity, "indexed_active_codex_rollout",
                        lambda home, selected: trace if selected == thread else None)
    start = datetime.fromisoformat(refused["created_at"])

    def record(seconds, kind, **fields):
        return json.dumps({"timestamp": (start + timedelta(seconds=seconds)).isoformat(),
                           "type": "session_meta" if kind == "session_meta" else "event_msg",
                           "payload": {"type": kind, **fields}}) + "\n"

    history = (record(-10, "session_meta", id=thread) + record(-5, "task_started", turn_id="old")
               + record(-3, "task_complete", turn_id="old"))
    trace.write_text(history + record(0, "task_started", turn_id="lost"))
    assert continuation.advance_idle_session(service, actor) is None
    assert starts() == before
    trace.write_text(history)
    operation = refused["client_turn_id"].removeprefix("managed.")
    probe = managed_retry.recovery_probe(service, actor, todo_id=task)
    assert probe(operation, refused)
    prepared = refused["native_context_preparation"]
    for change in ({"source_thread_id": "other"}, {"planned_method": "thread/fork"}, {"planned_method": "thread/start"}):
        assert not probe(operation, {**refused, "native_context_preparation": {**prepared, **change}})
    warm = {k: v for k, v in refused.items() if k != "native_context_preparation"}
    with monkeypatch.context() as patch:
        adjacent = {"native_context_preparation": prepared, "upstream_turn_id": "old", "status": "completed"}
        patch.setattr(store, "previous_reply_turn", lambda *a, **kw: adjacent)
        assert probe(operation, warm)
        adjacent["upstream_turn_id"] = "unrelated"
        assert not probe(operation, warm)
        adjacent.clear()
        assert not probe(operation, warm)
    assert not probe(operation, {**refused, "_automatic_continuation": False})
    with monkeypatch.context() as patch:
        from loopx.control_plane.turn_driver import journal_store

        load = journal_store.load_turn_journal
        for change in ({"host_attempt_usage": {"1": {}}}, {"host_result": {}}, {"host_attempt_count": 2}):
            patch.setattr(journal_store, "load_turn_journal", lambda path, delta=change: {**load(path), **delta})
            assert not probe(operation, refused)
    retry = continuation.advance_idle_session(service, actor)
    assert retry, continuation.continuation_status(runtime, store.load_session(sid))
    assert retry["client_turn_id"] == refused["client_turn_id"] + ".precommit-retry"
    recovered = finish(runtime, retry)["response"]["native_loopx"]
    assert recovered["status"] == "committed" and recovered["quota_slot_spend_count"] == 1
    assert managed_retry.retry_candidate(store, actor, operation, refused, probe)[0] is None
    assert starts() == before + 1
    assert store.load_turn(sid, refused["turn_id"])["response"]["native_loopx"] == original


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_managed_launch_waits_for_local_peer(steward, tmp_path, monkeypatch, provider):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import contextmanager
    from dataclasses import replace
    from threading import Event

    from loopx.file_lock import LOCK_POLICIES, LockAcquisitionPolicy

    from loopx.control_plane.goals.first_party_host_admission import FirstPartyHostGoalAdmission

    service, sid, owner, task, capture = _managed_progress(steward, tmp_path, monkeypatch, provider)
    _, runtime, *_ = steward
    actor = service._request(sid, owner["agent_id"], "preview")["actor"]
    launch = FirstPartyHostGoalAdmission.launch_lifetime
    held, release = Event(), Event()

    def peer(admission):
        with launch(admission, operation="fixture_concurrent_dispatch"):
            held.set()
            release.wait(0.3)

    @contextmanager
    def concurrent_launch(admission, *, operation):
        if operation != "native_conversation_turn_launch":
            with launch(admission, operation=operation):
                yield
            return
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(peer, admission)
            try:
                assert held.wait(3)
                # Compress the mutation deadline only for this overlap.
                policy = LockAcquisitionPolicy.MUTATION
                with monkeypatch.context() as patch:
                    patch.setitem(LOCK_POLICIES, policy, replace(LOCK_POLICIES[policy], timeout_seconds=0.05))
                    with launch(admission, operation=operation):
                        yield
            finally:
                release.set()
                future.result(timeout=3)

    def starts():
        return sum(json.loads(line)["method"] == "turn/start" for line in capture.read_bytes().splitlines())

    before = starts()
    monkeypatch.setattr(FirstPartyHostGoalAdmission, "launch_lifetime", concurrent_launch)
    row = finish(runtime, continuation.advance_idle_session(service, actor))
    assert held.is_set()
    assert row["loopx_request"]["todo_id"] == task
    result = row["response"]["native_loopx"]
    assert result.get("status") == "committed", (result.get("error_code"), starts() - before)
    assert result["quota_slot_spend_count"] == 1
    assert starts() == before + 1
