"""Qualify an automatic start refusal against real Chat, Turn and Quota state."""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from loopx import codex_app_thread_activity
from loopx.capabilities.native_chat import managed_goal_continuation as continuation, managed_retry, steward_monitor_turns
from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter
from loopx.control_plane.goals.first_party_host_admission import FirstPartyHostRuntimeRejected
from test_managed_progress_recovery import _managed_progress
from test_native_steward_private import finish, steward as steward_fixture

steward = steward_fixture


def _start_count(capture):
    return sum(json.loads(line)["method"] == "turn/start" for line in capture.read_bytes().splitlines())


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("recorded_at", [0, 1, None])
def test_exited_worker_needs_an_unstarted_journal(steward, tmp_path, monkeypatch, provider, recorded_at):
    import time
    from types import SimpleNamespace

    from loopx.chat.runtime import WORKER_EXITED_CODE
    from loopx.control_plane.turn_driver import executor
    from loopx.managed_runtime.session_poll import idle_for_poll

    service, sid, owner, task, capture = _managed_progress(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    actor = service._request(sid, owner["agent_id"], "preview")["actor"]
    write, run = executor._write_journal, runtime._run_turn
    journals = []
    before = _start_count(capture)

    class Exit(BaseException):
        pass

    def interrupt(path, snapshot, **kwargs):
        if snapshot["host_attempt_count"] == 1:
            if len(journals) == recorded_at:
                write(path, snapshot, **kwargs)
            journals.append(path)
            raise Exit
        return write(path, snapshot, **kwargs)

    def worker(**kwargs):
        try:
            run(**kwargs)
        except Exit:
            pass

    def offer():
        return continuation.advance_idle_session(service, actor)

    def lose_worker():
        with monkeypatch.context() as fault:
            fault.setattr(runtime, "_run_turn", worker)
            fault.setattr(executor, "_write_journal", interrupt)
            tid = offer()["turn_id"]
            with runtime.lock:
                done = runtime.turn_done_events.get((sid, tid))
            assert done is None or done.wait(20)
        assert idle_for_poll(runtime, store.load_session(sid), {})
        prior = store.load_turn(sid, tid)
        assert prior["error_code"] == WORKER_EXITED_CODE and prior["response"] is None
        return prior

    prior = lose_worker()
    assert offer() is None
    now = time.time_ns() + 3_600_000_000_000
    monkeypatch.setattr(managed_retry, "time", SimpleNamespace(time_ns=lambda: now))
    op = prior["client_turn_id"].removeprefix("managed.")
    probe = managed_retry.quota_recovery_probe(service, actor, todo_id=task)
    for change in ({"_managed_source_thread_id": "other"}, {"_automatic_continuation": False},
                   {"execution_dispatch": "committed"}, {"upstream_turn_id": "started"}):
        assert probe(op, op, {**prior, **change}) is None
    events = store.recovery_events(sid, prior["turn_id"])
    with monkeypatch.context() as stop:
        stopped = [events[0], {**events[1], "kind": "turn.interrupt_requested"}, events[2]]
        stop.setattr(store, "recovery_events", lambda *args, **kwargs: stopped)
        assert probe(op, op, prior) is None
    with monkeypatch.context() as missing:
        missing.setattr(managed_retry, "_launch_keys", lambda *_: (None, None))
        assert offer() is None
    assert _start_count(capture) == before
    # An exit during recovery has its own journal and advances the same backoff.
    saved = {}
    for attempt, (suffix, seconds) in enumerate((("", 60), (".precommit-retry", 120), (".quota-retry.1", 240))):
        if attempt:
            prior = lose_worker()
        assert prior["client_turn_id"] == "managed." + op + suffix
        path = journals[attempt]
        saved[path] = path.read_bytes()
        assert json.loads(saved[path])["host_attempt_count"] == int(attempt == recorded_at)
        end = datetime.fromisoformat(prior["completed_at"].replace("Z", "+00:00"))
        due = int(end.timestamp() * 1000) + seconds * 1000
        now = (due - 1) * 1_000_000
        assert offer() is None
        now = due * 1_000_000
        if attempt == recorded_at:
            assert offer() is None and _start_count(capture) == before
            break
    else:
        retry = offer()
        assert retry and retry["loopx_request"]["todo_id"] == task
        assert retry["client_turn_id"] == "managed." + op + ".quota-retry.2"
        result = finish(runtime, retry)["response"]["native_loopx"]
        assert result["status"] == "committed" and result["quota_slot_spend_count"] == 1
        assert _start_count(capture) == before + 1
        following = offer()
        assert following["client_turn_id"] == "managed." + op + ".progress.1"
        assert finish(runtime, following)["status"] == "completed"
    assert all(path.read_bytes() == original for path, original in saved.items())



@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_ended_worker_before_native_context_recovers_once(steward, tmp_path, monkeypatch, provider):
    from loopx.chat.runtime import WORKER_EXITED_CODE
    from loopx.managed_runtime.session_poll import idle_for_poll

    service, sid, owner, task, capture = _managed_progress(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    actor = service._request(sid, owner["agent_id"], "preview")["actor"]

    before = _start_count(capture)
    with monkeypatch.context() as fault:
        # Exit inside the real execution fence, before native preparation.
        fault.setattr(runtime, "_run_started_turn", lambda **kwargs: False)
        tid = continuation.advance_idle_session(service, actor)["turn_id"]
        with runtime.lock:
            done = runtime.turn_done_events.get((sid, tid))
        assert done is None or done.wait(10)
    assert idle_for_poll(runtime, store.load_session(sid), {})
    prior = store.load_turn(sid, tid)
    assert prior["error_code"] == WORKER_EXITED_CODE and _start_count(capture) == before
    assert continuation.advance_idle_session(service, actor) is None
    monkeypatch.setattr(steward_monitor_turns, "ADVANCEMENT_PRECOMMIT_RETRY_COOLDOWN_SECONDS", 0)

    op = prior["client_turn_id"].removeprefix("managed.")
    probe = managed_retry.recovery_probe(service, actor, todo_id=task)
    assert probe(op, prior)
    for change in ({"upstream_turn_id": "started"}, {"first_event_at": prior["started_at"]},
                   {"_automatic_continuation": False}, {"response": {}}, {"execution_dispatch": "committed"}):
        assert not probe(op, {**prior, **change})
    events = store.recovery_events(sid, tid)
    for kind in ("turn.interrupt_requested", "agent.phase", "turn.started"):
        with monkeypatch.context() as extra:
            extra.setattr(store, "recovery_events", lambda *a, **k: [events[0], {"kind": kind}, events[-1]])
            assert not probe(op, prior)
    for journal in ("unknown", "zero_write"):
        with monkeypatch.context() as uncertain:
            uncertain.setattr(managed_retry, "_inspect_turn_native_journals", lambda *a, **k: journal)
            assert not probe(op, prior)

    retry = continuation.advance_idle_session(service, actor)
    assert retry["client_turn_id"] == prior["client_turn_id"] + ".admission-retry"
    result = finish(runtime, retry)["response"]["native_loopx"]
    assert result["status"] == "committed" and result["quota_slot_spend_count"] == 1
    assert managed_retry.retry_candidate(store, actor, op, prior, probe)[0] is None
    assert _start_count(capture) == before + 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("event_saved", [False, True])
@pytest.mark.parametrize("portfolio", [False, True])
def test_lost_chat_reply_advances_only_from_original_settlement(
    steward, tmp_path, monkeypatch, provider, event_saved, portfolio,
):
    from loopx.capabilities.native_chat import managed_progress
    from loopx.chat.runtime import WORKER_EXITED_CODE
    from loopx.managed_runtime import task_lease
    from test_native_steward_turn_host import cli
    from loopx.managed_runtime.session_poll import idle_for_poll

    store, runtime, *_ = steward
    service, sid, owner, task, capture = _managed_progress(steward, tmp_path, monkeypatch, provider, checkpoint=True)
    actor = service._request(sid, owner["agent_id"], "preview")["actor"]
    if portfolio:
        from test_managed_displaced_progress import _add_sibling, _select_task

        sibling = _add_sibling(runtime, actor)
        _select_task(monkeypatch, task)
    before = _start_count(capture)
    append = store.append_event
    run = runtime._run_turn
    committed = []

    class WorkerLost(BaseException):
        pass

    def exit_at_reply(session, turn_id, *, kind, **kwargs):
        if kind != "native_loopx.result":
            return append(session, turn_id, kind=kind, **kwargs)
        committed.append(kwargs["payload"])
        if event_saved:
            append(session, turn_id, kind=kind, **kwargs)
        raise WorkerLost

    def worker(**kwargs):
        try:
            run(**kwargs)
        except WorkerLost:
            pass

    lost_release = not event_saved and not portfolio
    with monkeypatch.context() as fault:
        # A worker can exit before either the lease release or the result event.
        if lost_release:
            fault.setattr(task_lease, "release_execution_lease", lambda *_: False)
        fault.setattr(store, "append_event", exit_at_reply)
        fault.setattr(runtime, "_run_turn", worker)
        tid = continuation.advance_idle_session(service, actor)["turn_id"]
        with runtime.lock:
            done = runtime.turn_done_events.get((sid, tid))
        assert done is None or done.wait(20)
    original, = committed
    assert original["status"] == "committed" and original["quota_slot_spend_count"] == 1
    assert idle_for_poll(runtime, store.load_session(sid), {})
    prior = store.load_turn(sid, tid)
    assert prior["error_code"] == WORKER_EXITED_CODE and prior["response"] is None
    events = store.recovery_events(sid, tid)
    assert sum(row["kind"] == "native_loopx.result" for row in events) == int(event_saved)

    def held():
        return cli(runtime, "task-lease", "inspect", "--goal-id", actor["goal_id"], "--todo-id", task)["active"]

    assert held() is lost_release

    def recover(**changes):
        return managed_progress.recovered_progress(store, {**prior, **changes}, controller=runtime)

    assert recover(loopx_request={**prior["loopx_request"], "todo_id": "other"}) is None
    assert recover(_automatic_continuation=False) is None
    if portfolio:
        request = prior["loopx_request"]
        offered = request["advancement_choices"]
        assert set(offered) == {task, sibling} and original["agent_selection"]["todo_id"] == task
        # Keeping the revision digest alone cannot authenticate another task.
        replaced = {sibling: offered[sibling], "todo_other": offered[task]}
        assert recover(loopx_request={**request, "advancement_choices": replaced}) is None
        changed = {**offered, sibling: "advancement." + "0" * 40}
        assert recover(loopx_request={**request, "advancement_choices": changed}) is None
        with monkeypatch.context() as mismatch:
            read_journal = managed_progress.load_turn_journal

            def wrong_selection(path):
                journal = read_journal(path)
                journal["plan"]["work_contract"]["action_selection_qualification"]["requested_todo_id"] = sibling
                return journal

            mismatch.setattr(managed_progress, "load_turn_journal", wrong_selection)
            assert recover() is None
        if event_saved:
            with monkeypatch.context() as mismatch:
                wrong = {**original, "agent_selection": {"host_invoked": True, "todo_id": sibling}}
                altered = [{**e, "payload": wrong} if e["kind"] == "native_loopx.result" else e for e in events]
                mismatch.setattr(store, "recovery_events", lambda *a, **k: altered)
                assert recover() is None
    with monkeypatch.context() as missing:
        missing.setattr(managed_progress, "find_loopx_turn_key_by_instance", lambda *a, **k: None)
        assert recover() is None
        assert continuation.advance_idle_session(service, actor) is None
    with monkeypatch.context() as conflict:
        kind = "native_loopx.result" if event_saved else "turn.interrupt_requested"
        changed = [dict(row) for row in events]
        changed[-2].update(kind=kind, payload={})
        conflict.setattr(store, "recovery_events", lambda *a, **k: changed)
        assert recover() is None
    # Keep both the indexed debit and its event. Neither alone establishes
    # that the original transaction finished with its artifacts intact.
    _, root = managed_progress.native_goal_source(runtime, actor["goal_id"])
    runs = root / "goals" / actor["goal_id"] / "runs"
    if not portfolio:
        # The original single task cannot yield paid progress without its
        # debit. A missing row must not trigger a scan of unrelated journals.
        index = runs / "index.jsonl"
        snapshot = index.read_bytes()
        kept = [line for line in snapshot.splitlines(keepends=True)
                if json.loads(line)["classification"] != "quota_slot_spent"]
        assert len(kept) == len(snapshot.splitlines()) - 1
        try:
            index.write_bytes(b"".join(kept))
            with monkeypatch.context() as unpaid:
                unpaid.setattr(managed_progress, "find_loopx_turn_key_by_instance",
                               lambda *a, **kw: pytest.fail("scanned journals without a debit"))
                assert recover() is None
        finally:
            index.write_bytes(snapshot)
    transaction, = (runs / ".transactions" / "quota-spend").glob("*.json")
    committed = transaction.read_bytes()
    record = json.loads(committed)
    assert record["status"] == "committed"
    markdown = Path(record["markdown_path"])
    for path, damaged in (
        (transaction, json.dumps({**record, "status": "prepared"}).encode()),
        (markdown, b"changed"),
    ):
        retained = path.read_bytes()
        path.write_bytes(damaged)
        try:
            assert recover() is None
            assert continuation.advance_idle_session(service, actor) is None
            assert path.read_bytes() == damaged
        finally:
            path.write_bytes(retained)
    with monkeypatch.context() as missing_spend:
        from dataclasses import replace
        from loopx.cli_commands import turn_settlement_probes as probes

        read = probes.read_original_settlement
        missing_spend.setattr(probes, "read_original_settlement", lambda **kw: replace(read(**kw), spend_run=None))
        assert recover() is None
        assert not managed_progress.release_settled_holds(service, actor, {task})
    assert held() is lost_release
    assert recover()["receipt"] == original["receipt"]
    assert _start_count(capture) == before + 1
    following = continuation.advance_idle_session(service, actor)
    assert following["client_turn_id"] == prior["client_turn_id"] + ".progress.1"
    if portfolio:
        assert following["loopx_request"]["advancement_choices"] == offered
    next_result = finish(runtime, following)["response"]["native_loopx"]
    assert next_result["receipt"]["settlement_effect_id"] != original["receipt"]["settlement_effect_id"]
    assert recover()["receipt"] == original["receipt"]
    assert not held()
    assert store.load_turn(sid, tid) == prior
    assert _start_count(capture) == before + 2


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_refused_managed_launch_requires_independent_idle_evidence(steward, tmp_path, monkeypatch, provider):
    service, sid, owner, task, capture = _managed_progress(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    actor = service._request(sid, owner["agent_id"], "preview")["actor"]

    def refuse(adapter, *args, **kwargs):
        with adapter.session._launch_guard():
            raise FirstPartyHostRuntimeRejected("stale_goal_authority")

    before = _start_count(capture)
    with monkeypatch.context() as patch:
        patch.setattr(CodexAppServerAdapter, "start_native_task_turn", refuse)
        refused = finish(runtime, continuation.advance_idle_session(service, actor))
    original = refused["response"]["native_loopx"]
    assert original.get("error_code") == "stale_goal_authority", sorted(original)
    assert original["journal_observation"]["recovery_decision"]["reason"] == "host_outcome_unknown"
    assert refused["loopx_request"]["todo_id"] == task
    assert _start_count(capture) == before
    assert continuation.advance_idle_session(service, actor) is None
    monkeypatch.setattr(steward_monitor_turns, "ADVANCEMENT_PRECOMMIT_RETRY_COOLDOWN_SECONDS", 0)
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
    assert _start_count(capture) == before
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
    assert _start_count(capture) == before + 1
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

    before = _start_count(capture)
    monkeypatch.setattr(FirstPartyHostGoalAdmission, "launch_lifetime", concurrent_launch)
    row = finish(runtime, continuation.advance_idle_session(service, actor))
    assert held.is_set()
    assert row["loopx_request"]["todo_id"] == task
    result = row["response"]["native_loopx"]
    assert result.get("status") == "committed", (result.get("error_code"), _start_count(capture) - before)
    assert result["quota_slot_spend_count"] == 1
    assert _start_count(capture) == before + 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("portfolio", [False, True])
def test_interrupted_bound_launch_gets_a_fresh_window(steward, tmp_path, monkeypatch, provider, portfolio):
    import time
    from types import SimpleNamespace

    from loopx.capabilities.native_chat.steward_managed_mode import ManagedSessionTurn
    from loopx.control_plane.turn_driver.journal_store import turn_journal_path

    service, sid, owner, task, capture = _managed_progress(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    actor = service._request(sid, owner["agent_id"], "preview")["actor"]
    first = finish(runtime, continuation.advance_idle_session(service, actor))
    assert first["response"]["native_loopx"]["result_kind"] == "validated_progress"

    def refuse(adapter, *args, **kwargs):
        with adapter.session._launch_guard():
            raise FirstPartyHostRuntimeRejected("goal_authority_unavailable")

    before = _start_count(capture)
    with monkeypatch.context() as patch:
        patch.setattr(CodexAppServerAdapter, "start_native_task_turn", refuse)
        failed = finish(runtime, continuation.advance_idle_session(service, actor))
    original = failed["response"]["native_loopx"]
    assert original["journal_observation"]["recovery_decision"]["reason"] == "host_outcome_unknown"
    assert original["effects"]["host_invoked"] is None and "receipt" not in original
    assert failed["client_turn_id"] == first["client_turn_id"] + ".progress.1"
    journal = turn_journal_path(runtime.coordination_runtime_root, goal_id=actor["goal_id"],
                                turn_key=original["resume_turn_key"])
    saved = journal.read_bytes()
    service = ManagedSessionTurn(runtime)
    assert continuation.advance_idle_session(service, actor) is None
    assert _start_count(capture) == before

    prompts = []
    launch = CodexAppServerAdapter.start_native_task_turn

    def observe(adapter, prompt, *args, **kwargs):
        prompts.append(prompt)
        return launch(adapter, prompt, *args, **kwargs)

    monkeypatch.setattr(CodexAppServerAdapter, "start_native_task_turn", observe)
    if portfolio:
        from test_managed_displaced_progress import _select_task
        from test_native_steward_turn_host import cli

        sibling = cli(runtime, "todo", "add", "--goal-id", actor["goal_id"], "--role", "agent",
                      "--text", "Inspect a separate signal.", "--claimed-by", actor["agent_id"], "--priority", "P0",
                      "--action-kind", "validate", "--continuation-policy", "same_agent_non_delivery", "--execute")["todo_id"]
        calls = _select_task(monkeypatch, task)
        with monkeypatch.context() as patch:
            patch.setattr(managed_retry, "time", SimpleNamespace(time_ns=lambda: time.time_ns() + 3_600_000_000_000))
            choice = continuation.advance_idle_session(service, actor)
            assert choice and set(choice["loopx_request"].get("advancement_choices", {})) == {task, sibling}
            selected = finish(runtime, choice)["response"]["native_loopx"]
        assert "receipt" in selected, selected.get("error_code")
        assert selected["receipt"]["lineage"]["todo_id"] == task
        assert calls == ["readOnly", "workspaceWrite"]
        assert len(prompts) == 1 and "verify uncertain effects before repeating them" in prompts[0]
        assert journal.read_bytes() == saved
        return

    with monkeypatch.context() as patch:
        patch.setattr(managed_retry, "time", SimpleNamespace(time_ns=lambda: time.time_ns() + 3_600_000_000_000))
        fresh = continuation.advance_idle_session(service, actor)
    assert fresh, continuation.continuation_status(runtime, store.load_session(sid))
    assert fresh["client_turn_id"] == first["client_turn_id"] + ".progress.2"
    assert fresh["loopx_request"]["todo_id"] == task
    done = finish(runtime, fresh)["response"]["native_loopx"]
    assert done["result_kind"] == "validated_progress" and done["quota_slot_spend_count"] == 1
    assert len(prompts) == 1 and "verify uncertain effects before repeating them" in prompts[0]
    later = continuation.advance_idle_session(ManagedSessionTurn(runtime), actor)
    assert later and later["client_turn_id"] == first["client_turn_id"] + ".progress.3"
    assert finish(runtime, later)["response"]["native_loopx"]["result_kind"] == "validated_progress"
    assert store.load_turn(sid, failed["turn_id"])["response"]["native_loopx"] == original
    assert journal.read_bytes() == saved


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("delayed", [False, True])
def test_wait_checkpoint_loss_reopens_only_after_confirmation(steward, tmp_path, monkeypatch, provider, delayed):
    import time
    from types import SimpleNamespace

    from loopx.capabilities.native_chat import managed_inbox_read, steward_commands
    from loopx.control_plane.effect_runtime import EffectRuntimeResponseAmbiguous
    from loopx.control_plane.turn_driver import turn_journal_runtime as bridge
    from test_managed_progress_recovery import _repair_failed_turn

    service, sid, owner, task, capture = _managed_progress(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    actor = service._request(sid, owner["agent_id"], "preview")["actor"]
    first = finish(runtime, continuation.advance_idle_session(service, actor))

    before = _start_count(capture)
    calls = []
    commit = bridge.effect_runtime_result

    def unavailable(**kwargs):
        raise OSError("inbox unavailable")

    def lose_reply(method, params, **kwargs):
        if (method == "turn_journal.write" and params["journal"]["completed_phases"] == ["host_execute", "typed_result"]
                and params["journal"]["host_result"]["result_kind"] == "wait"):
            calls.append(method)
            commit(method, params, **kwargs)
            raise EffectRuntimeResponseAmbiguous(method, timeout=10)
        if method == "turn_journal.confirm":
            calls.append(method)
            if delayed:
                raise OSError("confirmation unavailable")
        return commit(method, params, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(managed_inbox_read, "managed_inbox_read", unavailable)
        patch.setattr(bridge, "effect_runtime_result", lose_reply)
        second = finish(runtime, continuation.advance_idle_session(service, actor))
    assert calls == ["turn_journal.write", "turn_journal.confirm"]
    original = second["response"]["native_loopx"]
    stop = original
    if delayed:
        assert "receipt" not in original and original["ok"] is False
        assert continuation.advance_idle_session(service, actor) is None
        registry, root = steward_commands.native_goal_source(runtime, actor["goal_id"])
        stop = _repair_failed_turn(registry, root, second["loopx_request"], original)
    assert stop["status"] == "stopped" and stop["result_kind"] == "wait"
    assert not stop["effects"]["quota_spent"]
    assert continuation.advance_idle_session(service, actor) is None
    assert _start_count(capture) == before
    with monkeypatch.context() as patch:
        patch.setattr(managed_retry, "time", SimpleNamespace(time_ns=lambda: time.time_ns() + 3_600_000_000_000))
        fresh = continuation.advance_idle_session(service, actor)
    assert fresh and fresh["client_turn_id"] == first["client_turn_id"] + ".progress.2"
    assert fresh["loopx_request"]["todo_id"] == task
    done = finish(runtime, fresh)["response"]["native_loopx"]
    assert done["result_kind"] == "validated_progress" and done["quota_slot_spend_count"] == 1
    assert _start_count(capture) == before + 1
    assert store.load_turn(sid, second["turn_id"])["response"]["native_loopx"] == original


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("gap", ["unstarted_retry", "direct", "quota"])
def test_failed_worker_needs_its_own_window(steward, tmp_path, monkeypatch, provider, gap):
    import time
    from types import SimpleNamespace
    from unittest.mock import Mock

    from loopx.capabilities.native_chat import managed_route
    from loopx.control_plane.turn_driver.session_recovery import record_executor_cutover
    from loopx.hosts.errors import CodexChatAgentError
    from test_managed_replan_refresh import _decision

    service, sid, owner, task, _ = _managed_progress(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    actor = service._request(sid, owner["agent_id"], "preview")["actor"]
    first = finish(runtime, continuation.advance_idle_session(service, actor))
    assert task == first["loopx_request"]["todo_id"]
    base = first["client_turn_id"]
    launch = CodexAppServerAdapter.start_native_task_turn
    prompts = []

    def reply(adapter, prompt, *args, **kwargs):
        response = launch(adapter, prompt, *args, **kwargs)
        prompts.append(prompt)
        if len(prompts) == 1:
            if gap == "quota":
                raise CodexChatAgentError("Individual quota reached", error_code="quota_exhausted",
                                          failure_kind="quota_exhausted", gate=None)
            raise ValueError("answer lost after real work")
        if "Steward governance replan context (data):" in prompt:
            context, _ = json.JSONDecoder().raw_decode(prompt.split("Steward governance replan context (data):\n", 1)[1])
            answer = _decision(context)
            vision = json.loads(answer["agent_vision_json"])
            vision["todo_delta"] = [f"retain:{task}"]
            answer["agent_vision_json"] = json.dumps(vision)
            return {"message": json.dumps(answer)}
        return response

    monkeypatch.setattr(CodexAppServerAdapter, "start_native_task_turn", reply)
    failed = finish(runtime, continuation.advance_idle_session(service, actor))
    original = failed["response"]["native_loopx"]
    assert original["result_kind"] == "host_failure" and original["effects"]["host_invoked"]
    assert failed["client_turn_id"] == base + ".progress.1"
    if gap == "unstarted_retry":
        monkeypatch.setattr(steward_monitor_turns, "ADVANCEMENT_PRECOMMIT_RETRY_COOLDOWN_SECONDS", 0)
        with monkeypatch.context() as patch:
            patch.setattr(runtime, "_ensure_adapter_locked", Mock(side_effect=CodexChatAgentError(
                "Adapter unavailable", error_code="resume_failed", gate=None)))
            with pytest.raises(CodexChatAgentError):
                continuation.advance_idle_session(service, actor)
        retry = store.turn_for_client(sid, failed["client_turn_id"] + ".precommit-retry")
        assert retry["status"] == "failed" and len(prompts) == 1
    assert continuation.advance_idle_session(service, actor) is None
    if gap == "quota":
        monkeypatch.setattr(CodexAppServerAdapter, "quota_recovered", staticmethod(lambda **_: True))
        assert original["host_failure"]["kind"] == "quota_exhausted"
        assert continuation.continuation_status(runtime, store.load_session(sid))["state"] == "scheduled"
    else:
        record_executor_cutover(runtime.coordination_runtime_root, goal_id=actor["goal_id"], agent_id=actor["agent_id"],
                                from_executor="codex-app-server", to_executor="codex-app-server",
                                host="codex-app-server", explicit_replan=True, has_prior_work=True)
        pending = continuation.advance_idle_session(service, actor)
        assert pending, continuation.continuation_status(runtime, store.load_session(sid))
        review = finish(runtime, pending)
        assert managed_route._reviewed_work(runtime, actor, review) == {task}
    clock = SimpleNamespace(time_ns=lambda: time.time_ns() + 3_600_000_000_000, time=lambda: time.time() + 3600)
    monkeypatch.setattr(managed_retry, "time", clock)
    monkeypatch.setattr(continuation, "time", clock)
    if gap == "unstarted_retry":
        # Neither an extra dispatch event nor a contradictory journal permits reopening.
        with monkeypatch.context() as patch:
            patch.setattr(store, "recovery_events", lambda *_a, **_kw: [{"kind": "turn.started"}])
            assert continuation.advance_idle_session(service, actor) is None
        with monkeypatch.context() as patch:
            patch.setattr(managed_retry, "_attempt_journal", lambda *_: "unknown")
            assert continuation.advance_idle_session(service, actor) is None
    count = 1 if gap == "quota" else 2
    assert len(prompts) == count
    resumed = continuation.advance_idle_session(service, actor)
    assert resumed and resumed["client_turn_id"] == base + ".progress.2"
    done = finish(runtime, resumed)["response"]["native_loopx"]
    assert done["result_kind"] == "validated_progress" and done["quota_slot_spend_count"] == 1
    assert len(prompts) == count + 1 and "verify uncertain effects before repeating them" in prompts[-1]
    assert store.load_turn(sid, failed["turn_id"])["response"]["native_loopx"] == original
    successor = continuation.advance_idle_session(service, actor)
    assert successor and successor["client_turn_id"] == base + ".progress.3"
    assert finish(runtime, successor)["response"]["native_loopx"]["ok"] and len(prompts) == count + 2


def test_historical_window_does_not_follow_later_executor_rotations():
    stopped = {"loopx_request": {"host": "codex-app-server"}, "completed_at": "2026-01-01T12:00:00Z"}
    successor = {"loopx_request": {"host": "codex-app-server"}, "created_at": "2026-01-01T12:01:00Z"}
    current = {"last_activity_at": "2026-01-02T10:00:00Z", "agent_id": "agy-cli"}
    window = managed_retry._executor_window(current, stopped, successor)
    assert window["source"] == window["target"] == "codex-app-server"
    assert window["start"] == "2026-01-01T12:01:00.000000+00:00"


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_lock_before_first_host_attempt_needs_matching_fresh_nomination(steward, tmp_path, monkeypatch, provider):
    import time
    from types import SimpleNamespace

    from loopx.control_plane.turn_driver import executor
    from loopx.control_plane.turn_driver.journal_store import turn_journal_path
    from loopx.file_lock import LockAcquireTimeoutError

    service, sid, owner, task, capture = _managed_progress(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    actor = service._request(sid, owner["agent_id"], "preview")["actor"]
    first = finish(runtime, continuation.advance_idle_session(service, actor))
    assert first["response"]["native_loopx"]["result_kind"] == "validated_progress"
    before = _start_count(capture)
    write = executor._write_journal

    def contend(path, snapshot, **kwargs):
        if snapshot["host_attempt_count"] == 1:
            raise LockAcquireTimeoutError(incident={}, incident_recorded=False, incident_channel="fixture")
        return write(path, snapshot, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(executor, "_write_journal", contend)
        prior = finish(runtime, continuation.advance_idle_session(service, actor))
    result = prior["response"]["native_loopx"]
    assert result["error_code"] == "lock_acquire_timeout"
    assert result["journal_observation"]["recorded_effects"]["host_invoked"] is False
    journal = turn_journal_path(runtime.coordination_runtime_root, goal_id=actor["goal_id"],
                                turn_key=result["resume_turn_key"])
    saved = journal.read_bytes()
    assert json.loads(saved)["host_attempt_count"] == 0
    assert continuation.advance_idle_session(service, actor) is None

    read = continuation.task_stop_observation

    def uncertain(*args, **kwargs):
        facts = read(*args, **kwargs)
        if facts and facts.get("turn_key") == result["resume_turn_key"]:
            facts["inspection"]["recorded_effects"]["host_invoked"] = None
        return facts

    with monkeypatch.context() as clock:
        clock.setattr(managed_retry, "time", SimpleNamespace(time_ns=lambda: time.time_ns() + 3_600_000_000_000))
        with monkeypatch.context() as changed:
            changed.setattr(continuation, "task_stop_observation", uncertain)
            assert continuation.advance_idle_session(service, actor) is None
        assert _start_count(capture) == before
        fresh = continuation.advance_idle_session(service, actor)
    assert fresh and fresh["loopx_request"]["todo_id"] == task
    assert fresh["client_turn_id"] == first["client_turn_id"] + ".progress.2"
    done = finish(runtime, fresh)["response"]["native_loopx"]
    assert done["status"] == "committed" and done["quota_slot_spend_count"] == 1
    assert _start_count(capture) == before + 1 and journal.read_bytes() == saved
    assert store.load_turn(sid, prior["turn_id"])["response"]["native_loopx"] == result


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("failure", ["store", "lease", "change", "persistent"])
def test_managed_answer_rechecks_authority_before_discarding_it(steward, tmp_path, monkeypatch, provider, failure):
    from loopx.capabilities.native_chat.steward_managed_mode import ManagedSessionTurn
    from loopx.control_plane.work_items import task_lease_acquire_adapter as tasks
    from loopx.control_plane.effect_runtime import EffectRuntimeLockTimeout
    from loopx.file_lock import LockAcquireTimeoutError

    service, sid, owner, _, capture = _managed_progress(steward, tmp_path, monkeypatch, provider)
    _, runtime, *_ = steward
    actor = service._request(sid, owner["agent_id"], "preview")["actor"]
    admit = ManagedSessionTurn.admit
    inspect = tasks.inspect_native_task_lease
    returning = []
    leases = []

    def admission(self, request, **kwargs):
        if kwargs.get("returning"):
            returning.append(kwargs["turn"]["turn_id"])
            if len(returning) == 1 and failure == "store":
                raise EffectRuntimeLockTimeout("busy", diagnostic_code="mutation_lock_timeout")
        return admit(self, request, **kwargs)

    def lookup(*args, **kwargs):
        result = inspect(*args, **kwargs)
        if returning and len(leases) < 2:
            leases.append(result["lease"]["version"])
            if failure == "persistent" or (len(leases) == 1 and failure != "store"):
                raise LockAcquireTimeoutError(incident={"operator_action": {}}, incident_recorded=False, incident_channel="test")
            if failure == "change":
                return {**result, "lease": {**result["lease"], "version": leases[-1] + 1}}
        return result

    before = _start_count(capture)
    with monkeypatch.context() as fault:
        fault.setattr(ManagedSessionTurn, "admit", admission)
        fault.setattr(tasks, "inspect_native_task_lease", lookup)
        turn = finish(runtime, continuation.advance_idle_session(service, actor))
    result = turn["response"]["native_loopx"]
    assert returning[:2] == [turn["turn_id"]] * 2 and _start_count(capture) == before + 1
    if failure in ("change", "persistent"):
        assert len(returning) == 2 and not result["ok"]
        assert not result["effects"]["state_written"] and not result["effects"]["quota_spent"]
    else:
        assert result["status"] == "committed" and result["quota_slot_spend_count"] == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("checkpoint", [False, True])
def test_returned_progress_survives_lost_checkpoint_and_confirmation(steward, tmp_path, monkeypatch, provider, checkpoint):
    from loopx.capabilities.native_chat import managed_progress
    from loopx.control_plane.effect_runtime import EffectRuntimeResponseAmbiguous
    from loopx.control_plane.turn_driver import turn_journal_runtime as bridge
    from loopx.control_plane.turn_driver.journal_store import turn_journal_path

    service, sid, owner, task, capture = _managed_progress(steward, tmp_path, monkeypatch, provider, checkpoint=checkpoint)
    store, runtime, *_ = steward
    actor = service._request(sid, owner["agent_id"], "preview")["actor"]
    registry, root = managed_progress.native_goal_source(runtime, actor["goal_id"])
    commit, calls = bridge.effect_runtime_result, []

    def lose(method, params, **kwargs):
        if method == "turn_journal.write" and params["journal"]["completed_phases"] == ["host_execute", "typed_result"]:
            commit(method, params, **kwargs)
        elif method != "turn_journal.confirm":
            return commit(method, params, **kwargs)
        calls.append(method)
        raise EffectRuntimeResponseAmbiguous(method, timeout=45)

    with monkeypatch.context() as patch:
        patch.setattr(bridge, "effect_runtime_result", lose)
        turn = finish(runtime, continuation.advance_idle_session(service, actor))
    assert calls == ["turn_journal.write", "turn_journal.confirm"]
    failure = turn["response"]["native_loopx"]
    key = failure["resume_turn_key"]
    journal = turn_journal_path(root, goal_id=actor["goal_id"], turn_key=key)
    saved = json.loads(journal.read_bytes())
    assert saved["completed_phases"] == ["host_execute", "typed_result"]
    history = capture.read_bytes()
    request = turn["loopx_request"]
    facts = managed_progress._settlement_facts(service, turn, failure, root)
    assert facts and service.admit(request, progress_settlement=facts)["validate_progress"]
    for field, changed in (
        ("prior", {"_managed_source_thread_id": "other"}),
        ("todo", {"claimed_by": "other"}),
        ("todo", {"completion_validation_required": True}),
        ("lease", {"owner": "other"}),
        ("journal", {"host_result_kind": "validated_completion"}),
        ("inspection", {"completed_phases": ["host_execute"]}),
        ("observed_effects", {"recorded": True}),
    ):
        altered = {**facts, field: {**facts[field], **changed}}
        assert not service.admit(request, progress_settlement=altered)["resume_progress"]
    for changed in ({"validation_reason": "declared"}, {"writeback_attempt": {}}, {"later": [{}]}):
        assert not service.admit(request, progress_settlement={**facts, **changed})["resume_progress"]
    for mode in ("read_only", "workspace_write"):
        store.handoff_managed_session(
            store.load_session(sid), {"managed_permission_mode": mode}, before_publish=lambda: None,
        )
        assert service.admit(request, progress_settlement=facts)["resume_progress"] == (mode == "workspace_write")
    assert continuation.advance_idle_session(service, actor) is None
    result = json.loads(journal.read_bytes())
    assert result["status"] == "committed" and result["host_attempt_count"] == 1
    assert result["host_result"] == saved["host_result"]
    assert result["task_validation"]["validator_kind"] == "undeclared_progress_boundary"
    assert not managed_progress.settle_idle_progress(service, actor)
    assert store.load_turn(sid, turn["turn_id"])["response"]["native_loopx"] == failure
    assert capture.read_bytes() == history
    identity = saved["plan"]["transaction"]["settlement_plan"]["identity"]
    index = root / "goals" / actor["goal_id"] / "runs" / "index.jsonl"
    records = [json.loads(line) for line in index.read_text().splitlines()]
    assert sum(row.get("settlement_identity") == identity and row["classification"] == "quota_slot_spent"
               for row in records) == 1

    from loopx.cli_commands.turn_settlement_probes import read_original_settlement

    evidence = read_original_settlement(
        registry_path=registry, runtime_root=root, goal_ref=saved["plan"].get("goal_ref"),
        settlement_identity=managed_progress.SettlementIdentity(
            actor["goal_id"], actor["agent_id"], task, request["turn_instance_id"],
        ),
    )
    assert (evidence.replay_phase == managed_progress.ReceiptBoundReplayPhase.SETTLED) == checkpoint
    # A committed repair can outlive the Chat event that announced it.
    # Preserve the original failure and recover only from the original settlement.
    with monkeypatch.context() as patch:
        patch.setattr(store, "events_after", lambda *_: [])
        recovered = managed_progress.recovered_progress(store, turn, controller=runtime)
        if not checkpoint:
            assert recovered is None
            return
        assert recovered and recovered["receipt"] == result["receipt"] and recovered["replayed"]
        for override in ({"_automatic_continuation": False},
                         {"loopx_request": {**request, "todo_id": "another"}},
                         {"loopx_request": {**request, "turn_instance_id": "another"}}):
            assert not managed_progress.recovered_progress(store, {**turn, **override}, controller=runtime)
        observed = failure["journal_observation"]
        for change in ({"completed_phases": ["host_execute"]},
                       {"recovery_decision": {**observed["recovery_decision"], "reinvoke_host": True}},
                       {"recorded_effects": {**observed["recorded_effects"], "quota_spent": True}}):
            altered = {**failure, "journal_observation": {**observed, **change}}
            bad = {**turn, "response": {**turn["response"], "native_loopx": altered}}
            assert not managed_progress.recovered_progress(store, bad, controller=runtime)
    assert capture.read_bytes() == history and json.loads(journal.read_bytes()) == result
