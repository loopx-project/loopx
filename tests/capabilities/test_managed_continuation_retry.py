"""A shared Goal launch may wait for a sibling. A lost start reply is never a retry permit."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest

from loopx import codex_app_thread_activity
from loopx.capabilities.native_chat import managed_goal_continuation as continuation, managed_retry
from loopx.capabilities.native_chat.managed_session_poll import launching_resources
from loopx.capabilities.native_chat import steward_monitor_pump as pump
from loopx.hosts.codex_rollout_file import codex_thread_idle_during


@pytest.mark.parametrize("terminal", ["task_complete", "task_completed"])
def test_codex_idle_requires_original_rollout_no_start_in_failure_window(tmp_path, monkeypatch, terminal):
    path = tmp_path / "native.jsonl"
    thread = "native"
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(codex_app_thread_activity, "indexed_active_codex_rollout", lambda *_: path)

    def record(seconds, kind, **fields):
        header = kind == "session_meta"
        return json.dumps({"timestamp": (now + timedelta(seconds=seconds)).isoformat(),
                           "type": kind if header else "event_msg",
                           "payload": {"type": kind, **fields}}) + "\n"

    def idle(lines):
        path.write_text("".join(lines))
        return codex_thread_idle_during(tmp_path, thread_id=thread, started_at=now, completed_at=now + timedelta(seconds=3))

    header = record(-10, "session_meta", id=thread)
    start, end = record(-8, "task_started", turn_id="old"), record(-5, terminal, turn_id="old")
    past = [header, start, end]
    later = [record(4, "task_started", turn_id="next"), record(5, terminal, turn_id="next")]
    assert idle(past)
    assert idle(past + later)
    for records in (
        [], [header], [header, start], [header, end], [header, start, record(-5, terminal, turn_id="other")],
        [record(-10, "session_meta", id="other"), start, end], past + [record(-6, "info")],
        past + [record(0, "task_started", turn_id="lost")], past + [record(3, "agent_message")],
        past + [later[0]], past + [record(1, "task_started", turn_id="next"), later[1]],
    ):
        assert not idle(records)
    with pytest.raises(ValueError, match="incomplete"):
        idle(past + ["{"])


def test_long_codex_session_checks_the_whole_failure_window(tmp_path, monkeypatch):
    path = tmp_path / "long.jsonl"
    monkeypatch.setattr(codex_app_thread_activity, "indexed_active_codex_rollout", lambda *_: path)
    now = datetime.now(timezone.utc)

    def record(offset, kind, **payload):
        return json.dumps({"timestamp": (now + timedelta(seconds=offset)).isoformat(),
                           "type": kind, "payload": payload}) + "\n"

    with path.open("w") as stream:
        stream.write(record(-4, "session_meta", id="long"))
        stream.write(record(-3, "event_msg", type="task_started", turn_id="previous"))
        chunk = record(-2, "response_item", text="a" * (1 << 20))
        for _ in range(32):
            stream.write(chunk)
        stream.write(record(-1, "event_msg", type="task_complete", turn_id="previous"))

    def idle():
        return codex_thread_idle_during(tmp_path, thread_id="long", started_at=now,
                                        completed_at=now + timedelta(seconds=3))

    assert idle()
    with path.open("a") as stream:
        stream.write(record(1, "event_msg", type="task_started", turn_id="unconfirmed"))
        stream.write(record(4, "event_msg", type="task_complete", turn_id="unconfirmed"))
    assert not idle()


def _managed_poll(monkeypatch, members):
    store = Mock()
    rows = [{"goal_id": goal, "session_id": sid, "continue_goal": True, "managed_agent_id": "worker"}
            for goal, sid in members]
    store.list_sessions.return_value = rows
    store.load_session.side_effect = lambda sid: next(row for row in rows if row["session_id"] == sid)
    store.queued_turns.return_value = []
    runtime = SimpleNamespace(store=store, _managed_continuation_checks={})
    from loopx.capabilities.native_chat import steward_managed_mode
    from loopx.extensions.lark import managed_inbox_steering

    monkeypatch.setattr(managed_inbox_steering, "reconcile_pending_managed_inbox_deliveries", lambda *a, **kw: None)
    monkeypatch.setattr(managed_inbox_steering, "steer_running_inbox", lambda *a, **kw: None)
    service = Mock()
    service._request.side_effect = lambda sid, *_: {"actor": {"session_id": sid}}
    monkeypatch.setattr(steward_managed_mode, "ManagedSessionTurn", lambda _: service)
    monkeypatch.setattr(pump, "native_goal_periodic_report_config", lambda *_: {})
    monkeypatch.setattr(continuation, "advance_idle_session", lambda _s, actor: actor)
    monkeypatch.setattr(pump, "native_agent_todos", lambda *_: [])
    return runtime, rows


def test_only_shared_launch_resources_stagger(monkeypatch, tmp_path):
    runtime, rows = _managed_poll(monkeypatch, [("one", "a"), ("one", "b"), ("two", "c")])
    first, second, alias = (tmp_path / name for name in ("a", "b", "alias"))
    first.mkdir()
    second.mkdir()
    alias.symlink_to(first, target_is_directory=True)
    private = {row["session_id"]: dict(row, managed_worktree=str(path))
               for row, path in zip(rows, (first, second, alias), strict=True)}
    runtime.store.load_session.side_effect = private.__getitem__
    # A slow model on A does not consume B's startup window. The same
    # directory reached under another Goal is still shared.
    assert [t["session_id"] for t in pump.pump_managed_session_monitors(runtime)] == ["a", "b"]
    rows[0]["active_turn_id"] = "starting"
    runtime.store.load_turn.return_value = {"origin": "native_loopx", "status": "starting",
                                            "created_at": datetime.now(timezone.utc).isoformat()}
    assert not pump.pump_managed_session_monitors(runtime)
    runtime.store.load_turn.return_value["upstream_turn_id"] = "connected"
    assert pump.pump_managed_session_monitors(runtime) == [{"session_id": "c"}]


def test_stagger_unknown_directory_until_start_and_leave_other_goals_alone(monkeypatch):
    runtime, rows = _managed_poll(monkeypatch, [("first", "a"), ("first", "b"), ("second", "c")])
    store, now = runtime.store, datetime.now(timezone.utc)
    assert [t["session_id"] for t in pump.pump_managed_session_monitors(runtime)] == ["a", "c"]
    assert continuation.continuation_status(runtime, rows[1])["state"] == "checking"
    rows[0]["active_turn_id"] = "accepted"
    starting = {"status": "running", "origin": "native_loopx", "created_at": now.isoformat()}
    store.load_turn.return_value = starting
    assert launching_resources(store, rows, hold_seconds=120) == {"goal:first"}
    for fields in ({"upstream_turn_id": "launched"}, {"status": "completed"}, {"origin": "web"},
                   {"created_at": (now - timedelta(minutes=3)).isoformat()}):
        store.load_turn.return_value = {**starting, **fields}
        assert not launching_resources(store, rows, hold_seconds=120)


def test_a_fast_worker_cannot_retake_each_slot_from_waiting_siblings(monkeypatch):
    runtime, _ = _managed_poll(monkeypatch, [("shared", sid) for sid in "abc"])
    for expected in "abca":
        assert pump.pump_managed_session_monitors(runtime) == [{"session_id": expected}]
        # A quick, successful completion wakes this session before the next pass.
        runtime._steward_monitor_next_check.pop("session." + expected)


def test_deferred_order_survives_the_minute_boundary_and_fast_rewake(monkeypatch):
    runtime, rows = _managed_poll(monkeypatch, [("shared", sid) for sid in "abc"])
    clock = [0.0]
    monkeypatch.setattr(pump, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    runtime.store.load_turn.return_value = {
        "status": "starting", "origin": "native_loopx", "created_at": datetime.now(timezone.utc).isoformat(),
    }
    finished = {"status": "completed", "client_turn_id": "managed.advancement.example",
                "_automatic_continuation": True, "response": {"native_loopx": {
                    "status": "committed", "result_kind": "validated_progress", "replayed": False}}}
    tick = pump.pump_managed_session_monitors
    assert tick(runtime) == [{"session_id": "a"}]
    for index, sid in enumerate("abc"):
        rows[index]["active_turn_id"] = "launch"
        clock[0] += 3
        assert not tick(runtime)
        rows[index].pop("active_turn_id")
        pump.wake_managed_continuation(runtime, sid, finished)
        clock[0] += 54
        assert tick(runtime) == [{"session_id": "bca"[index]}]


@pytest.mark.parametrize("outcome", ["launch", "scheduled", "failed", "paused", "queued", "backoff"])
def test_deferred_sibling_uses_first_free_tick_without_repeating_other_lanes(monkeypatch, outcome):
    runtime, rows = _managed_poll(monkeypatch, [("shared", sid) for sid in ("first", "second")])
    store = runtime.store
    clock = [100.0]
    monkeypatch.setattr(pump, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    reports, watches = Mock(return_value={}), Mock(return_value=[])
    monkeypatch.setattr(pump, "native_goal_periodic_report_config", reports)
    monkeypatch.setattr(pump, "native_agent_todos", watches)
    attempts = []

    def advance(_, actor):
        sid = actor["session_id"]
        attempts.append(sid)
        if sid == "second":
            if outcome == "failed":
                raise ValueError("admission changed")
            if outcome == "scheduled":
                continuation.record_check(runtime, sid, "scheduled", next_eligible_at_ms=43200000)
                return None
        return actor

    monkeypatch.setattr(continuation, "advance_idle_session", advance)
    tick = pump.pump_managed_session_monitors
    future = int(datetime.now(timezone.utc).timestamp() * 1000) + 43200000
    if outcome == "scheduled":
        continuation.record_check(runtime, "second", "scheduled", next_eligible_at_ms=future)
    assert tick(runtime) == [{"session_id": "first"}]
    if outcome == "scheduled":
        assert continuation.continuation_status(runtime, rows[1])["next_eligible_at_ms"] == future
    rows[0]["active_turn_id"] = "accepted"
    turn = {"status": "starting", "origin": "native_loopx", "created_at": datetime.now(timezone.utc).isoformat()}
    store.load_turn.return_value = turn
    clock[0] += 1
    assert not tick(runtime) and not tick(runtime) and attempts == ["first"]
    turn.update(status="running", upstream_turn_id="started")
    if outcome == "paused":
        rows[1]["continue_goal"] = False
    if outcome == "queued":
        store.queued_turns.return_value = ["user request"]
    if outcome == "backoff":
        runtime._steward_monitor_next_check["failure.continuation.session.second"] = 180.0
    clock[0] += 1
    assert tick(runtime) == ([{"session_id": "second"}] if outcome == "launch" else [])
    assert not tick(runtime)
    assert attempts == (["first", "second"] if outcome in ("launch", "scheduled", "failed") else ["first"])
    assert reports.call_count == 2 and watches.call_count == 1
    if outcome == "scheduled":
        assert continuation.continuation_status(runtime, rows[1])["next_eligible_at_ms"] == 43200000
    if outcome in ("failed", "backoff"):
        due = runtime._steward_monitor_next_check["failure.continuation.session.second"]
        original = attempts.copy()
        assert due > 160.0
        for clock[0] in (160.0, due - .1):
            assert not tick(runtime) and attempts == original
        clock[0] = due
        tick(runtime)
        assert attempts == [*original, "second"]
        assert not tick(runtime) and attempts == [*original, "second"]
        assert reports.call_count == 3 and watches.call_count == 2


@pytest.mark.parametrize("operation", ["advancement.choice.digest", "replan.digest"])
@pytest.mark.parametrize("code", ["lock_acquire_timeout", "quota_canonical_source_changed"])
def test_retry_never_rebinds_original_request_or_bypasses_missing_evidence(monkeypatch, operation, code, tmp_path):
    actor = {"schema_version": "loopx_managed_session_actor_v0",
             "session_id": "original", "agent_id": "worker", "goal_id": "goal"}
    request = {"actor": actor, "turn_instance_id": "managed-session." + operation, "todo_id": None}
    choices = {"todo_a": "first", "todo_b": "second"} if operation.startswith("advancement") else None
    native = {"ok": False, "error_code": code, "effects": {
        "host_invoked": False, "state_written": False, "quota_spent": False, "scheduler_acknowledged": False,
    }}
    prior = {"turn_id": "one", "session_id": "original", "origin": "native_loopx", "_automatic_continuation": True,
             "status": "completed", "client_turn_id": "managed." + operation,
             "loopx_request": {**request, **({"advancement_choices": choices} if choices else {})},
             "response": {"native_loopx": native}, "completed_at": "2020-01-01T00:00:00Z"}
    events = [{"kind": "turn.queued"}, {"kind": "agent.phase", "payload": {"phase": "manager_context"}},
              {"kind": "manager.context"}, {"kind": "native_loopx.result", "payload": native},
              {"kind": "turn.completed", "payload": {"response": prior["response"]}}]
    events = [{**e, "sequence": i, "event_id": str(i)} for i, e in enumerate(events, 1)]
    service, store = Mock(), Mock()
    service.store = store
    service._request.side_effect = lambda *a: dict(request)
    service.admit.return_value = {"retry_allowed": True}
    store.turn_for_client.return_value = None
    monkeypatch.setattr(managed_retry, "native_goal_source", lambda *a: (None, tmp_path))
    monkeypatch.setattr(managed_retry, "_inspect_turn_native_journals", lambda *a, **kw: "absent")
    probe = managed_retry.recovery_probe(service, actor, choices=choices)
    for history in (events[:-1], events[:-1] + [{**events[-1], "payload": {}}],
                    events + [{"kind": "turn.started"}], events[:3] + [
            {"kind": "native_loopx.result", "payload": {}}, events[-1]]):
        store.recovery_events.return_value = history
        assert not probe(operation, prior)
    store.recovery_events.return_value = events
    assert not probe(operation, {**prior, "loopx_request": {}})
    assert not probe(operation, {**prior, "completed_at": None})
    dispatch = {"schema_version": "loopx_turn_start_capability_hook_dispatch_v1", "phase": "turn_start",
                "invoked_count": 1, "registered_count": 1, "failures": []}
    observation = {"external_writes_performed": False, "local_private_state_mutated": False}
    native["turn_start_capability_hook_dispatch"] = dispatch
    for effect in ({}, {**observation, "external_writes_performed": True},
                   {**observation, "local_private_state_mutated": True}):
        dispatch["results"] = [effect]
        assert not probe(operation, prior)
    dispatch["results"] = [observation]
    native["settlement_result"] = {"ok": True}
    assert not probe(operation, prior)
    del native["settlement_result"]
    prior["response"]["steward_owner_report_queued"] = True
    assert not probe(operation, prior)
    del prior["response"]["steward_owner_report_queued"]
    service.admit.assert_not_called()
    retry, _ = managed_retry.retry_candidate(store, actor, operation, prior, probe)
    assert retry == operation + ".precommit-retry"
    if choices:
        assert continuation._next_advancement(store=Mock(turn_for_client=lambda sid, client: prior
            if client == prior["client_turn_id"] else None), actor=actor, base=operation,
            todo_ids=set(choices), decision_for=lambda *_: None, recover=probe) == retry
    existing = {**prior, "client_turn_id": "managed." + retry,
                "loopx_request": {**prior["loopx_request"], "turn_instance_id": "managed-session." + retry}}
    store.turn_for_client.return_value = {**existing, "session_id": "foreign"}
    with pytest.raises(ValueError, match="different"):
        managed_retry.retry_candidate(store, actor, operation, prior, probe)
    store.turn_for_client.return_value = existing
    with pytest.raises(ValueError, match="exhausted"):
        managed_retry.retry_candidate(store, actor, operation, prior, probe)
    assert managed_retry.retry_candidate(store, actor, retry, existing, probe)[0] is None

    # A rejected automatic review is observable, never another startup.
    # Other work and uncertain dispatches still exhaust the retry.
    for kind in ("validation_failed", "writeback_failed", "host_failure"):
        observed = {**existing, "response": {"native_loopx": {"ok": False, "result_kind": kind}}}
        store.turn_for_client.return_value = observed
        if not choices and kind != "host_failure":
            assert managed_retry.retry_candidate(store, actor, operation, prior, probe) == (None, observed)
            store.turn_for_client.return_value = {**observed, "_automatic_continuation": False}
        with pytest.raises(ValueError, match="exhausted"):
            managed_retry.retry_candidate(store, actor, operation, prior, probe)


@pytest.mark.parametrize("damage", ["truncated", "missing", "phase", "activity", "sequence", "trailing", "torn_tail"])
def test_retention_cannot_repair_a_malformed_selection(tmp_path, damage):
    from loopx.chat.store import CHAT_TURN_SCHEMA_VERSION, ChatSessionStore

    failure = {"ok": False, "resume_turn_key": "original"}
    turn = {"schema_version": CHAT_TURN_SCHEMA_VERSION, "session_id": "s", "turn_id": "t", "status": "completed",
            "completed_at": "2020-01-01T00:00:00Z", "response": {"native_loopx": failure}}
    path = tmp_path / "chat/sessions/s/turns/t.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(turn))
    events = [
        {"sequence": 1, "event_id": "1", "kind": "turn.queued"},
        {"sequence": 2, "event_id": "2", "kind": "agent.phase", "payload": {"phase": "manager_context"}},
        {"sequence": 3, "event_id": "3", "kind": "manager.context"},
        {"sequence": 4, "event_id": "4", "kind": "native_loopx.result", "payload": failure},
        {"sequence": 5, "event_id": "5", "kind": "turn.completed", "payload": {"response": turn["response"]}},
    ]
    lines = [json.dumps(e) for e in events]
    if damage == "sequence":
        lines[1] = json.dumps({**events[1], "sequence": 77, "event_id": "77"})
    elif damage == "truncated":
        lines[1] = '{"sequence":'
    elif damage == "missing":
        del lines[1]
    elif damage == "phase":
        lines[1] = json.dumps({**events[1], "payload": {"phase": "work"}})
    elif damage == "activity":
        lines[1] = json.dumps({**events[1], "kind": "turn.activity"})
    else:
        lines.append('{"sequence":' if damage == "torn_tail" else json.dumps(
            {"sequence": 6, "event_id": "6", "kind": "assistant.delta", "payload": {"text": "extra"}}))
    log = path.with_name("t.events.jsonl")
    original = "\n".join(lines) + "\n"
    log.write_text(original)
    store = ChatSessionStore(tmp_path)
    assert store.compact_completed_events() == 0
    assert log.read_text() == original
    assert "event_compaction_revision" not in json.loads(path.read_text())
    restarted = ChatSessionStore(tmp_path)
    assert not managed_retry._only_selection_or_preparation(restarted.recovery_events("s", "t"), failure)
    assert not managed_retry._settled_selection_events(
        restarted, turn, failure, following=None, actor={}, choices={}, root=tmp_path,
    )


def test_only_matching_failed_preparations_can_yield_to_later_settled_work(tmp_path, monkeypatch):
    from loopx.capabilities.native_chat import managed_worktree

    sid, base, tid = "original", "advancement.current", "cart"
    owner = {"schema_version": "loopx_managed_session_actor_v0", "goal_id": "goal", "agent_id": "worker",
             "session_id": sid, "goal_instance_id": "first", "workspace_path": str(tmp_path)}
    actor = {**owner, "workspace_path": str(tmp_path / "checkout")}
    request = {"todo_id": tid, "operation": "native_turn", "work_kind": "native_turn",
               "host": "codex-app-server", "actor": owner}
    common = {"session_id": sid, "origin": "native_loopx", "loopx_execution": True}

    def preparation(key, minute):
        return {**common, "client_turn_id": "managed." + key, "_automatic_continuation": True,
                "loopx_request": {**request, "turn_instance_id": "managed-session." + key},
                "status": "failed", "delta_count": 0, "error_code": "resume_failed",
                "created_at": f"2026-01-01T10:0{minute}:00Z", "completed_at": f"2026-01-01T10:0{minute}:01Z"}

    first = preparation(base, 0)
    retry = preparation(base + ".precommit-retry", 1)
    progress = {"ok": True, "result_kind": "validated_progress", "status": "committed",
                "replayed": False, "dry_run": False}
    direct = {**common, "client_turn_id": "managed.direct", "_automatic_continuation": False,
              "loopx_request": {**request, "turn_instance_id": "managed-session.direct", "actor": actor},
              "status": "completed", "response": {"native_loopx": progress},
              "created_at": "2026-01-01T10:02:00Z", "completed_at": "2026-01-01T10:02:01Z"}
    row = {"session_id": sid, "managed_workspace_path": owner["workspace_path"], "continue_goal": True,
           "last_activity_at": direct["completed_at"], "managed_worktree": actor["workspace_path"]}
    store = SimpleNamespace(load_session=lambda _: row, previous_reply_turn=lambda *a, **kw: direct)
    monkeypatch.setattr(managed_worktree, "observed_worktree", lambda *_: tmp_path / "checkout")

    def lookup(start=first, last=retry):
        return managed_retry.progress_after_failed_start(store, actor, tid, base, start, last, None)

    assert lookup() == progress
    assert lookup(last=first) is None
    for patch in ({"first_event_at": first["created_at"]}, {"upstream_turn_id": "started"}, {"delta_count": 1},
                  {"status": "interrupted"}, {"client_turn_id": "managed.different"}, {"session_id": "foreign"},
                  {"response": {}}, {"_automatic_continuation": False}, {"completed_at": None},
                  {"error_code": "runtime_error", "error": "the original portfolio changed beyond the prepared steward creation"}):
        assert lookup(start={**first, **patch}) is None
        assert lookup(last={**retry, **patch}) is None
    for patch in ({"actor": {**owner, "goal_instance_id": "other"}}, {"host": "another"}, {"todo_id": "other"},
                  {"advancement_choices": {}}, {"creation_request": {}}, {"registered_watch": {}}):
        def changed(turn):
            return {**turn, "loopx_request": {**turn["loopx_request"], **patch}}

        assert lookup(changed(first), changed(retry)) is None
        assert lookup(first, changed(retry)) is None
    row["continue_goal"] = False
    assert lookup() is None
    row["continue_goal"] = True
    monkeypatch.setattr(managed_worktree, "observed_worktree", lambda *_: tmp_path / "unregistered")
    assert lookup() is None
    # This locator never grants execution. An incomplete settlement can't even trigger a Quota read.
    calls = []
    store.turn_for_client = lambda _, key: {t["client_turn_id"]: t for t in (first, retry)}.get(key)
    monkeypatch.setattr(managed_worktree, "observed_worktree", lambda *_: tmp_path / "checkout")
    progress["receipt"] = {"lineage": {"goal_id": "goal", "agent_id": "worker", "todo_id": tid}}
    assert continuation._next_advancement(store, actor, base=base, todo_ids={tid},
                                          decision_for=lambda *args: calls.append(args)) is None
    assert not calls


def test_only_a_later_direct_turn_on_this_waited_todo_can_supply_progress(tmp_path, monkeypatch):
    from loopx.chat.store import ChatSessionStore

    actor = {"schema_version": "loopx_managed_session_actor_v0", "goal_id": "goal",
             "agent_id": "worker", "session_id": "original", "goal_instance_id": "first"}
    request = {"operation": "native_turn", "work_kind": "native_turn", "host": "codex-app-server",
               "actor": actor, "todo_id": "todo_a"}
    turn = {"session_id": "original", "origin": "native_loopx", "status": "completed", "loopx_execution": True}
    effects = {"quota_spent": False, "state_written": False, "scheduler_acknowledged": False}
    stopped = {"ok": True, "result_kind": "wait", "status": "stopped", "effects": effects, "replayed": False}
    wait = {**turn, "turn_id": "first", "completed_at": "2026-01-01T10:00:00Z",
            "loopx_request": request, "response": {"native_loopx": stopped}}
    progress = {"ok": True, "result_kind": "validated_progress", "status": "committed",
                "replayed": False, "dry_run": False}
    saved = {**request, "turn_instance_id": "managed-session.direct"}
    direct = {**turn, "turn_id": "second", "client_turn_id": "managed.direct", "loopx_request": saved,
              "created_at": "2026-01-01T10:01:00Z", "completed_at": "2026-01-01T10:02:00Z",
              "response": {"native_loopx": progress}}
    store = ChatSessionStore(tmp_path, startup_maintenance=False)
    session = {"last_activity_at": direct["completed_at"], "continue_goal": True}
    monkeypatch.setattr(store, "load_session", lambda sid: session)
    answer = dict(direct)
    monkeypatch.setattr(store, "load_turn", lambda sid, tid: answer if tid == answer["turn_id"] else None)
    messages = store._session_dir("original") / "messages.jsonl"
    messages.parent.mkdir(exist_ok=True)
    note = b'{"role":"agent","turn_id":"second","text":"wait"}\n'
    after = b'{"role":"user","turn_id":"third"}\n'
    messages.write_bytes(b"x" * 600_000 + b"\n" + note)

    def located(prior=wait, next_turn=None):
        return continuation._progress_after_wait(store, actor, "todo_a", prior, next_turn)

    # The journal is a bounded record locator. It cannot qualify an incomplete settlement.
    assert located() == progress
    # The operation token is caller-chosen, including later progress suffixes.
    step = 12
    token = f"advancement.manual.progress.{step}"
    answer.update(client_turn_id="managed." + token, _automatic_continuation=False,
                  loopx_request={**saved, "turn_instance_id": "managed-session." + token})
    assert located() == progress
    assert continuation.should_wake_managed_continuation(answer)
    answer["_automatic_continuation"] = True
    assert located() is None
    # A newly settled step wakes Quota for admission, never for manual credit.
    assert continuation.should_wake_managed_continuation(answer)
    del answer["_automatic_continuation"]
    assert located() is None
    assert not continuation.should_wake_managed_continuation(answer)
    answer.update(direct)
    assert continuation.resolve_validated_progress_continuation_step(
        prior_executions=[progress], lineage={**actor, "todo_id": "todo_a"}, max_turns=2,
    ) is None
    for changes in (
        {"turn_id": "different"}, {"session_id": "other"}, {"origin": "web"}, {"status": "running"},
        {"_automatic_continuation": True}, {"_automatic_continuation": 0},
        {"loopx_execution": False}, {"created_at": wait["completed_at"]}, {"completed_at": "unknown"},
        {"client_turn_id": "managed.advancement.other",
         "loopx_request": {**saved, "turn_instance_id": "managed-session.advancement.other"}},
        *({"loopx_request": {**saved, **fields}} for fields in (
            {"todo_id": "todo_b"}, {"actor": {**actor, "goal_instance_id": "second"}},
            {"actor": {**actor, "agent_id": "peer"}}, {"work_kind": "report"},
            {"host": "other"}, {"advancement_choices": {}}, {"registered_watch": {}},
            {"creation_request": {}}, {"turn_instance_id": "managed-session.mismatch"},
        )),
        *({"response": {"native_loopx": {**progress, **fields}}} for fields in (
            {"result_kind": "wait"}, {"status": "stopped"}, {"replayed": True}, {"ok": False}, {"dry_run": True},
        )),
    ):
        answer.update(changes)
        assert located() is None
        answer.clear()
        answer.update(direct)
    for field in effects:
        prior = {**stopped, "effects": {**effects, field: True}}
        assert located({**wait, "response": {"native_loopx": prior}}) is None
    session["continue_goal"] = False
    assert located() is None
    session.update(continue_goal=True, active_turn_id="busy")
    assert located() is None
    session.update(active_turn_id=None, last_activity_at="2026-01-01T10:04:00Z")
    assert located() is None
    following = {"turn_id": "third", "created_at": "2026-01-01T10:03:00Z"}
    assert located(next_turn=following) is None
    messages.write_bytes(note + after)
    assert located(next_turn=following) == progress
    assert located(next_turn={**following, "created_at": direct["completed_at"]}) is None
    for data in (note[:-1], after, note + b"{\n", b'{"role":"agent","turn_id":"second","text":"' + b"x" * 600_000 + b'"}\n'):
        messages.write_bytes(data)
        assert store.previous_reply_turn("original") is None


@pytest.mark.parametrize("action", ["normal_run", "autonomous_replan_required"])
def test_cold_codex_writer_wait_preserves_first_operation_and_rechecks_quota(tmp_path, monkeypatch, action):
    fcntl = pytest.importorskip("fcntl")
    sid = "receiver"
    thread = str(UUID(int=1))
    row = {"session_id": sid, "agent_id": "codex", "adapter_kind": "codex_app_server",
           "upstream_thread_id": thread, "codex_home": str(tmp_path), "continue_goal": True}
    actor = {"session_id": sid, "agent_id": "editor", "goal_id": "book"}
    todo = {"todo_id": "chapter", "task_class": "advancement_task", "status": "open",
            "claimed_by": "editor", "created_at": "2026-01-01T00:00:00Z"}
    guard = {"effective_action": action, "should_run": True, "selected_todo": todo,
             "replan_action_packet": {"obligation_id": "next"}}
    service = Mock(controller=SimpleNamespace(adapters={}, _managed_continuation_checks={}))
    service.store.load_session.return_value = row
    service.store.turn_for_client.return_value = None
    service.submit.return_value = ({"turn_id": "one"}, True)
    monkeypatch.setattr(continuation, "_should_run_guard", lambda *_a, **_k: guard)
    monkeypatch.setattr(continuation, "native_agent_todos", lambda *_: [todo])
    path = tmp_path / "thread-writer-locks" / (thread + ".lock")
    path.parent.mkdir()
    with path.open("xb") as owner:
        fcntl.flock(owner, fcntl.LOCK_EX)
        for _ in range(3):
            assert continuation.advance_idle_session(service, actor) is None
            check = continuation.continuation_status(service.controller, row)
            assert (check["state"], check["reason"]) == ("waiting", "session_busy")
        service.submit.assert_not_called()
        assert path.stat().st_ino == os.fstat(owner.fileno()).st_ino
    guard["should_run"] = False
    assert continuation.advance_idle_session(service, actor) is None
    service.submit.assert_not_called()
    guard["should_run"] = True
    assert continuation.advance_idle_session(service, actor) == {"turn_id": "one"}
    service.submit.assert_called_once()
    assert service.submit.call_args.args[0] == sid
    assert service.submit.call_args.kwargs["_automatic"]
    assert "retry" not in service.submit.call_args.kwargs["operation_id"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX writer contention probe")
@pytest.mark.parametrize("nonblock", [None, 0])
def test_cold_writer_skips_open_without_nonblocking_support(tmp_path, monkeypatch, nonblock):
    thread = str(UUID(int=1))
    (tmp_path / "thread-writer-locks").mkdir()
    row = {"adapter_kind": "codex_app_server", "upstream_thread_id": thread, "codex_home": str(tmp_path)}
    if nonblock is None:
        monkeypatch.delattr(os, "O_NONBLOCK", raising=False)
    else:
        monkeypatch.setattr(os, "O_NONBLOCK", nonblock, raising=False)
    with monkeypatch.context() as probe:
        probe.setattr(os, "open", Mock(side_effect=AssertionError("a blocking open could hang on a FIFO")))
        assert not continuation.cold_writer_busy(SimpleNamespace(), row)


@pytest.mark.parametrize("legacy", [True, False])
def test_native_preparation_requires_a_complete_original_trace(legacy):
    from loopx.capabilities.native_chat import managed_retry as retry

    result = {"ok": False, "status": "failed", "result_kind": "host_failure", "error_code": "input_too_large"}
    prior = {"loopx_request": {"host": "oar"}, "upstream_turn_id": "launch", "delta_count": 0}
    prefix = [("turn.queued", {})]
    if legacy:
        prefix.extend([("agent.phase", {"phase": "manager_context"}), ("manager.context", {})])
    else:
        prefix.append(("agent.phase", {"phase": "native_loopx_preparation"}))

    def events(*tail):
        return [dict(sequence=i, event_id=str(i), kind=k, payload=v)
                for i, (k, v) in enumerate([*prefix, *tail], 1)]

    stopped = events(("turn.interrupt_requested", {}), ("native_loopx.result", result), ("turn.interrupted", {}))
    assert retry._only_selection_or_preparation(stopped, result, interrupted=True)
    launched = events(("turn.started", {"upstream_turn_id": "launch"}), ("agent.phase", {"label": "正在连接 OAR"}),
                      ("native_loopx.result", result), ("turn.completed", {}))
    assert retry._oar_prestart_input_refusal(prior, launched, result)
    assert not retry._only_selection_or_preparation(launched, result)
    assert not retry._oar_prestart_input_refusal({**prior, "upstream_turn_id": "other"}, launched, result)
    for history in (stopped, launched):
        for damaged in (history[:1] + history[2:], [*history[:1], {**history[1], "payload": {"phase": "run"}}, *history[2:]],
                        [*history[:-1], {**history[-1], "step_outcomes": []}]):
            assert not retry._only_selection_or_preparation(damaged, result, interrupted=True)
            assert not retry._oar_launch_events(prior, damaged, result)
