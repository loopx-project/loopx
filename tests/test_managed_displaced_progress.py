"""An unrelated automatic reply must not orphan an earlier prepared writeback."""
from copy import deepcopy
import json

import pytest

from loopx.capabilities.native_chat import managed_goal_continuation as continuation, managed_progress as progress
from loopx.capabilities.native_chat.steward_monitor_pump import pump_managed_session_monitors
from loopx.control_plane.effect_program import SettlementIdentity
from test_managed_progress_recovery import _check_recovered_view, _expired_turn, steward_fixture
from test_native_steward_turn_host import cli

steward = steward_fixture


def _add_sibling(runtime, actor):
    return cli(runtime, "todo", "add", "--goal-id", actor["goal_id"], "--role", "agent",
                "--text", "Independently check the next signal.", "--claimed-by", actor["agent_id"],
                "--action-kind", "validate", "--continuation-policy", "same_agent_non_delivery", "--execute")["todo_id"]


def _sibling(steward, tmp_path, monkeypatch, provider, *, automatic=True):
    service, first, failure, capture = _expired_turn(steward, tmp_path, monkeypatch, provider, automatic=True)
    store, runtime, *_ = steward
    actor, sid = first["loopx_request"]["actor"], first["session_id"]
    other = _add_sibling(runtime, actor)
    row = next(r for r in continuation.native_agent_todos(runtime, actor) if r["todo_id"] == other)
    accepted, created = service.submit(
        sid, agent_id=actor["agent_id"], operation_id=continuation.advancement_turn_id(row),
        todo_id=row["todo_id"], _automatic=automatic,
    )
    assert created
    latest = runtime.wait_for_turn(session_id=sid, turn_id=accepted["turn_id"], timeout_sec=45)
    assert latest["response"]["native_loopx"]["result_kind"] == "validated_progress"
    assert store.previous_reply_turn(sid)["turn_id"] == latest["turn_id"]
    return service, first, latest, actor, failure, capture


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_sibling_does_not_orphan_validated_progress(steward, tmp_path, monkeypatch, provider):
    service, first, latest, actor, failure, capture = _sibling(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    sid = first["session_id"]
    saved = capture.read_bytes()
    messages = store.messages(sid)
    pump_managed_session_monitors(runtime)
    recovered = progress.recovered_progress(store, first)
    assert recovered and recovered["status"] == "committed"
    assert recovered["resume_turn_key"] == failure["resume_turn_key"]
    assert recovered["effects"]["host_invoked"] is False
    assert recovered["effects"]["state_written"] and recovered["effects"]["quota_spent"]
    assert recovered["quota_slot_spend_count"] == 1
    assert capture.read_bytes() == saved
    assert store.messages(sid) == messages
    assert list(store.previous_reply_turns(sid))[:2] == [latest, first]
    assert not progress.settle_idle_progress(service, actor)
    events = store.events_after(sid, first["turn_id"], None)
    assert sum(e["kind"] == "native_loopx.result" and e["payload"].get("status") == "committed"
               for e in events) == 1
    _check_recovered_view(store, runtime, first, independent=True)
    _check_displaced_summary(store, runtime, first, messages, events, monkeypatch)
    assert store.previous_reply_turn(sid) == latest and store.messages(sid) == messages
    assert capture.read_bytes() == saved


def _check_displaced_summary(store, runtime, turn, messages, events, monkeypatch):
    from loopx.capabilities.native_chat.turn_feedback import project_native_turn_feedback

    sid, tid = turn["session_id"], turn["turn_id"]
    event = deepcopy(next(e for e in events if e["kind"] == "native_loopx.result"
                          and e["payload"].get("status") == "committed"))
    event["payload"]["summary"] = "Not an original answer."
    original = next(row for row in messages if row.get("message_id") == f"managed.{tid}.completed")
    reads = []
    load = progress.load_turn_journal

    def capture(path):
        reads.append(load(path))
        return reads[-1]

    def project(source=messages):
        answer, = project_native_turn_feedback([original], sid, source=source, store=store, controller=runtime)
        assert "Not an original answer." not in answer["text"]
        return answer

    def unexpected(*args, **kwargs):
        pytest.fail("the projector must reuse the existing history and skip already delivered answers")

    with monkeypatch.context() as patch:
        patch.setattr(store, "messages", unexpected)
        patch.setattr(store, "read_history_message", unexpected)
        patch.setattr(store, "events_after", lambda *args: [event])
        patch.setattr(progress, "load_turn_journal", unexpected)
        # No answer lookup for scheduling or when the separate delivery is on another page.
        assert progress.recovered_progress(store, turn, controller=runtime)
        settled = {"role": "agent", "origin": "native_loopx", "message_id": "settled." + tid, "turn_id": tid}
        assert "progress_summary" not in project([*messages, settled])
        patch.setattr(progress, "load_turn_journal", capture)
        assert project()["progress_summary"] == "Verified the original readiness signal."
        journal, = reads
        plan = journal["plan"]
        for changed in (
            None, {**journal, "status": "failed"}, {**journal, "turn_key": "other"},
            {**journal, "goal_id": "other"}, {**journal, "host": {"kind": "other"}},
            {**journal, "plan": {**plan, "goal_ref": {"goal_instance_id": "other"}}},
            {**journal, "receipt": {}},
            {**journal, "receipt": {**journal["receipt"], "settlement_effect_id": "other"}},
            {**journal, "host_result": {**journal["host_result"], "summary": "x" * 401}},
        ):
            patch.setattr(progress, "load_turn_journal", lambda path, candidate=changed: candidate)
            answer = project()
            assert answer["progress_recovered"] and "progress_summary" not in answer
        patch.setattr(progress, "load_turn_journal", unexpected)
        event["payload"]["receipt"] = {}
        assert project() == original


def _active(service, actor):
    rows = continuation.native_agent_todos(service.controller, actor)
    return {r["todo_id"]: continuation.advancement_turn_id(r) for r in rows}


def test_only_proven_unrelated_work_can_intervene(steward, tmp_path, monkeypatch):
    service, first, latest, actor, failure, capture = _sibling(steward, tmp_path, monkeypatch, "file")
    req, sid = first["loopx_request"], first["session_id"]
    _, root = continuation.native_goal_source(service.controller, actor["goal_id"])
    facts = progress._settlement_facts(service, first, failure, root, later=[latest])

    def allowed(basis):
        return service.admit(req, progress_settlement=basis)["resume_progress"]

    assert allowed(facts)
    sibling = facts["later"][0]
    for key, value in (
        ("_automatic_continuation", False), ("same_actor", False), ("delivery", True), ("session_id", "other"),
        ("other_work", True), ("created_at", first["created_at"]), ("choice", True),
        ("request", {**sibling["request"], "host": "other"}),
        ("receipt", {**sibling["receipt"], "settlement_effect_id": "other"}),
        ("receipt", {**sibling["receipt"], "lineage": {}}),
        ("execution", {**sibling["execution"], "status": "failed"}),
    ):
        assert not allowed({**facts, "later": [{**sibling, key: value}]}), key
    for other in ([], None, [sibling, sibling]):
        assert not allowed({**facts, "later": other})
    for group, field, value in (
        ("observed_effects", "recorded", True), ("observed_effects", "spend", "unknown"),
        ("writeback_attempt", "status", "committed"), ("prior", "_automatic_continuation", False),
    ):
        assert not allowed({**facts, group: {**facts[group], field: value}})
    # Same Todo, even with a consistent and distinct later effect identity.
    reply = deepcopy(sibling)
    reply["request"]["todo_id"] = req["todo_id"]
    reply["receipt"]["lineage"]["todo_id"] = req["todo_id"]
    reply["receipt"]["settlement_effect_id"] = SettlementIdentity(
        actor["goal_id"], actor["agent_id"], req["todo_id"], reply["request"]["turn_instance_id"],
    ).effect_id
    assert not allowed({**facts, "later": [reply]})

    # A choice containing the original Todo is safe only when a sibling won.
    offered = deepcopy(latest)
    offered["loopx_request"]["advancement_choices"] = _active(service, actor)
    other = offered["loopx_request"]["todo_id"]
    offered["loopx_request"]["todo_id"] = None
    for chosen, expected in ((other, True), (req["todo_id"], False), ("unoffered", False)):
        offered["response"]["native_loopx"]["agent_selection"] = {"todo_id": chosen}
        assert allowed({**facts, "later": [progress._intervening(service.store, offered, actor)]}) is expected

    # An observed window is not authority after a new reply, revocation or a changed revision.
    saved = capture.read_bytes()
    current = _active(service, actor)
    assert not progress.settle_displaced_progress(service, actor, current, [offered, first])
    assert not progress.settle_displaced_progress(service, actor, {req["todo_id"]: "new"}, [latest, first])
    service.store.update_session(sid, continue_goal=False)
    assert not progress.settle_displaced_progress(service, actor, current, [latest, first])
    assert progress.recovered_progress(service.store, first) is None
    assert capture.read_bytes() == saved


def test_manual_reply_is_a_boundary_even_with_an_automatic_looking_id(steward, tmp_path, monkeypatch):
    service, first, latest, actor, _, _ = _sibling(steward, tmp_path, monkeypatch, "sqlite", automatic=False)
    assert latest["_automatic_continuation"] is False
    assert not progress.settle_displaced_progress(service, actor, _active(service, actor), [latest, first])
    assert not progress.recovered_progress(service.store, first)


def test_displaced_publication_retry_uses_the_committed_journal(steward, tmp_path, monkeypatch):
    service, first, latest, actor, _, capture = _sibling(steward, tmp_path, monkeypatch, "sqlite")
    current = _active(service, actor)
    saved = capture.read_bytes()
    history = [latest, first]

    def unavailable(*args, **kwargs):
        raise OSError("publication interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(service.store, "append_event", unavailable)
        with pytest.raises(OSError, match="publication interrupted"):
            progress.settle_displaced_progress(service, actor, current, history)
    assert not progress.recovered_progress(service.store, first)
    assert progress.settle_displaced_progress(service, actor, _active(service, actor), history)
    replay = progress.recovered_progress(service.store, first)
    assert replay and replay["replayed"] and not any(replay["effects"].values())
    assert not progress.settle_displaced_progress(service, actor, current, history)
    assert capture.read_bytes() == saved
    assert service.store.previous_reply_turn(first["session_id"]) == latest


def _select_task(monkeypatch, todo_id):
    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter

    calls = []
    launch = CodexAppServerAdapter.start_native_task_turn

    def select(adapter, prompt, sink, policy, **kwargs):
        calls.append(policy["type"])
        if policy["type"] == "readOnly" and "Steward governance replan context" not in prompt:
            assert "action_portfolio" in prompt
            with adapter.session._launch_guard():
                return {"message": json.dumps({"todo_id": todo_id})}
        return launch(adapter, prompt, sink, policy, **kwargs)

    monkeypatch.setattr(CodexAppServerAdapter, "start_native_task_turn", select)
    return calls


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_recovered_sibling_preserves_the_selection_that_displaced_progress(steward, tmp_path, monkeypatch, provider):
    from loopx.capabilities.native_chat.managed_retry import choice_operation
    from loopx.capabilities.native_chat.steward_monitor_pump import clear_steward_monitor_check_hints
    from loopx.control_plane.effect_runtime import EffectRuntimeResponseAmbiguous
    from loopx.control_plane.quota import spend_commit

    service, first, failure, capture = _expired_turn(steward, tmp_path, monkeypatch, provider, automatic=True)
    store, runtime, *_ = steward
    actor, sid = first["loopx_request"]["actor"], first["session_id"]
    sibling = _add_sibling(runtime, actor)
    offered = _active(service, actor)
    assert set(offered) == {first["loopx_request"]["todo_id"], sibling}
    calls = _select_task(monkeypatch, sibling)
    commit = spend_commit.effect_runtime_result

    def lose_confirmation(method, request, **kwargs):
        if method != "quota.spend.commit" or request.get("execute") is not True:
            return commit(method, request, **kwargs)
        if request.get("operation") == "verify_committed":
            raise OSError("first readback unavailable")
        commit(method, request, **kwargs)
        raise EffectRuntimeResponseAmbiguous(method, timeout=10)

    with monkeypatch.context() as patch:
        patch.setattr(spend_commit, "effect_runtime_result", lose_confirmation)
        accepted, created = service.submit(sid, agent_id=actor["agent_id"], operation_id=choice_operation(offered),
                                           _automatic=True, _advancement_choices=offered)
        assert created
        latest = runtime.wait_for_turn(session_id=sid, turn_id=accepted["turn_id"], timeout_sec=45)
    original = latest["response"]["native_loopx"]
    assert original["ok"] is False and original["agent_selection"]["todo_id"] == sibling
    saved = capture.read_bytes()
    assert progress.settle_idle_progress(service, actor)
    confirmed = progress.recovered_progress(store, latest)
    assert confirmed and confirmed["receipt"]["lineage"]["todo_id"] == sibling
    assert not confirmed.get("agent_selection")
    clear_steward_monitor_check_hints(runtime, sid)
    pump_managed_session_monitors(runtime)
    result = progress.recovered_progress(store, first)
    assert result and result["resume_turn_key"] == failure["resume_turn_key"]
    assert calls == ["readOnly", "workspaceWrite"] and capture.read_bytes() == saved
    assert list(store.previous_reply_turns(sid))[:2] == [latest, first]
    _, root = continuation.native_goal_source(runtime, actor["goal_id"])
    index = root / "goals" / actor["goal_id"] / "runs" / "index.jsonl"
    charges = [row["effect_ref"] for line in index.read_text().splitlines()
               if (row := json.loads(line))["classification"] == "quota_slot_spent"]
    assert charges == [value["receipt"]["settlement_effect_id"] + "#quota_spend" for value in (confirmed, result)]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_automatic_choice_keeps_leased_sibling_out_until_release(steward, tmp_path, monkeypatch, provider):
    from test_native_steward_turn_host import managed_fixture

    service, session, owner, task, _, capture = managed_fixture(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    sid, agent = session["session_id"], owner["agent_id"]
    cli(runtime, "handoff-mode", "set", "--goal-id", owner["goal_id"], "--mode", "hard_lease")
    service.configure_continuation(sid, agent_id=agent, continue_goal=True)
    actor = service._request(sid, agent, "preview")["actor"]
    sibling = _add_sibling(runtime, actor)
    guard = continuation.check_continuation(service, actor, (), session=store.load_session(sid))[1]
    assert continuation.action_portfolio_requires_explicit_selection(guard)
    available = guard["selected_todo"]["todo_id"]
    (held,) = {task, sibling} - {available}
    target = ["--goal-id", owner["goal_id"], "--todo-id", held]
    lease = cli(runtime, "task-lease", "acquire", *target, "--owner", agent,
                "--idempotency-key", "managed-session.earlier")["lease"]
    before = capture.read_bytes()
    offered = []

    def observe(*args, **kwargs):
        offered.append(kwargs)
        return {}, False

    # Observe the actual handoff before any choice prompt can consume an attempt.
    with monkeypatch.context() as patch:
        patch.setattr(service, "submit", observe)
        for _ in range(2):
            assert continuation.advance_idle_session(service, actor) is None
        assert [row.get("todo_id") for row in offered] == [available, available]
        assert offered[0]["operation_id"] == offered[1]["operation_id"]
        assert all("_advancement_choices" not in row for row in offered)
        assert cli(runtime, "task-lease", "inspect", *target)["lease"] == lease
        released = cli(runtime, "task-lease", "release", *target, "--owner", agent,
            "--expected-version", str(lease["version"]), "--idempotency-key", lease["idempotency_key"])
        assert continuation.advance_idle_session(service, actor) is None
        choices = offered[-1]["_advancement_choices"]
        assert set(choices) == {task, sibling}
        assert continuation.current_advancement_choice(store, runtime, actor, choices, held, guard)
        # Recheck the offered revision when a different Turn takes it
        # between opening the choice and binding the selected work.
        cli(runtime, "task-lease", "acquire", *target, "--owner", agent,
            "--idempotency-key", "managed-session.later", "--expected-version", str(released["lease"]["version"]))
        assert not continuation.current_advancement_choice(store, runtime, actor, choices, held, guard)
        assert continuation.current_advancement_choice(store, runtime, actor, choices, available, guard)
    assert capture.read_bytes() == before

    # A real preparatory claim on the free sibling is still transferable.
    cli(runtime, "todo", "claim", "--goal-id", owner["goal_id"], "--todo-id", available,
        "--agent-id", agent, "--claimed-by", agent)
    turn = continuation.advance_idle_session(service, actor)
    assert turn and turn["loopx_request"]["todo_id"] == available
    done = runtime.wait_for_turn(session_id=sid, turn_id=turn["turn_id"], timeout_sec=45)
    result = done["response"]["native_loopx"]
    assert result["status"] == "committed" and result["quota_slot_spend_count"] == 1
    assert cli(runtime, "task-lease", "inspect", *target)["lease"]["idempotency_key"] == "managed-session.later"
