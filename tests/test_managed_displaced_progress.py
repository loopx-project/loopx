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


def _add_sibling(runtime, actor, *, priority=None):
    return cli(runtime, "todo", "add", "--goal-id", actor["goal_id"], "--role", "agent",
                *(["--priority", priority] if priority else []),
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


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_selected_wait_with_unknown_hook_effect_holds_only_that_choice(steward, tmp_path, monkeypatch, provider):
    import time
    from types import SimpleNamespace
    from loopx.capabilities import turn_start
    from loopx.capabilities.native_chat import managed_retry
    from loopx.control_plane.turn_driver.loop_controller import ScheduledTurnCheck, scheduled_turn_followups
    from test_native_steward_private import finish
    from test_native_steward_turn_host import managed_fixture

    service, row, owner, task, _, capture = managed_fixture(steward, tmp_path, monkeypatch, provider, candidate={
        "result_kind": "wait", "classification": "observation",
        "summary": "Waiting for a receipt.", "next_action": "Check for the receipt.",
    })
    store, runtime, *_ = steward
    sid, agent = row["session_id"], owner["agent_id"]
    service.configure_continuation(sid, agent_id=agent, continue_goal=True)
    actor = service._request(sid, agent, "preview")["actor"]
    sibling = _add_sibling(runtime, actor)
    guard = continuation.check_continuation(service, actor, (), session=store.load_session(sid))[1]
    chosen = guard["selected_todo"]["todo_id"]
    (other,) = {task, sibling} - {chosen}
    calls = _select_task(monkeypatch, chosen)
    attach = turn_start.attach_turn_start_effects
    known = {"local_private_state_mutated": True, "external_writes_performed": False}

    def mixed(payload, dispatch):
        attach(payload, {**dispatch, "registered_count": 2, "invoked_count": 2, "uncertain_local_effects": True,
                         "results": [known, {**known, "local_private_state_mutated": None}]})

    with monkeypatch.context() as patch:
        patch.setattr(turn_start, "attach_turn_start_effects", mixed)
        first = continuation.advance_idle_session(service, actor)
        done = finish(runtime, first)
    run = done["response"]["native_loopx"]
    assert run["agent_selection"]["todo_id"] == chosen
    assert run["result_kind"] == "wait"
    assert run["effects"]["state_written"] is True
    dispatch = run["turn_start_capability_hook_dispatch"]
    assert dispatch["uncertain_local_effects"] is True
    monkeypatch.setattr(managed_retry, "time", SimpleNamespace(time_ns=lambda: time.time_ns() + 61_000_000_000))
    session = store.load_session(sid)
    guard = continuation.check_continuation(service, actor, (), session=session)[1]
    quota = ("quota", "should-run", "--goal-id", actor["goal_id"], "--agent-id", agent, "--context-delivery", "off")
    native = cli(runtime, *quota, "--runtime-profile", "outer_controller", "--dry-run")
    heartbeat = cli(runtime, *quota, "--runtime-profile", "codex_app_heartbeat", "--turn-instance-id", "next-wake")
    proof = managed_retry.task_stop_observation(runtime, session, actor, done, run)

    def check(**changes):
        updated = {**run, "turn_start_capability_hook_dispatch": {**dispatch, **changes}}
        return ScheduledTurnCheck(updated, stop_observation=proof)

    # Keep the same closed journal and nomination. Selection alone can also explain a write.
    checks = [
        check(uncertain_local_effects=False, results=[known]),
        check(uncertain_local_effects=False, results=[{**known, "local_private_state_mutated": False}]),
        check(uncertain_local_effects=False),  # unknown row only
        check(results=[known]),  # explicit uncertainty only
        check(uncertain_local_effects=False, results=None),
        ScheduledTurnCheck({**run, "turn_start_capability_hook_dispatch": None}, stop_observation=proof),
        check(),
    ]
    # A hosted heartbeat is not the owner of an outer controller's retry.
    assert scheduled_turn_followups(heartbeat, checks, actor=actor) == []
    for decision in (guard, native):
        assert decision["selected_todo"]["todo_id"] == chosen
        assert scheduled_turn_followups(decision, checks, actor=actor) == (
            [{"resume_todo_id": chosen}] * 2 + [{"exclude_todo_id": chosen}] * 5
        )

    second = continuation.advance_idle_session(service, actor)
    assert second["loopx_request"]["todo_id"] == other
    other_run = finish(runtime, second)["response"]["native_loopx"]
    for result in (run, other_run):
        assert result["status"] == "stopped" and result["quota_slot_spend_count"] == 0
        assert result["receipt"]["commit_eligibility"]["writeback"] is False

    # The first stop must survive displacement in the persisted chat history.
    # Observe the independent stop before its own poll, then check that
    # only that task can resume once its first wait has elapsed.
    monkeypatch.setattr(managed_retry, "time", time)
    _, root = continuation.native_goal_source(runtime, actor["goal_id"])
    index = root / "goals" / actor["goal_id"] / "runs" / "index.jsonl"
    before = index.read_bytes() if index.exists() else b""
    saved = capture.read_bytes()
    for _ in range(2):
        assert continuation.advance_idle_session(service, actor) is None
    assert (index.read_bytes() if index.exists() else b"") == before
    assert calls == ["readOnly", "workspaceWrite", "workspaceWrite"]
    assert capture.read_bytes() == saved
    monkeypatch.setattr(managed_retry, "time", SimpleNamespace(time_ns=lambda: time.time_ns() + 61_000_000_000))
    resumed = continuation.advance_idle_session(service, actor)
    assert resumed["loopx_request"]["todo_id"] == other
    assert finish(runtime, resumed)["response"]["native_loopx"]["quota_slot_spend_count"] == 0
    assert store.load_turn(sid, done["turn_id"])["response"]["native_loopx"] == run
    assert (index.read_bytes() if index.exists() else b"") == before


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_unresolved_selected_launch_keeps_independent_work_available(steward, tmp_path, monkeypatch, provider):
    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter
    from loopx.control_plane.goals.first_party_host_admission import FirstPartyHostRuntimeRejected
    from test_native_steward_private import finish
    from test_native_steward_turn_host import managed_fixture

    service, row, owner, task, _, capture = managed_fixture(steward, tmp_path, monkeypatch, provider, candidate={
        "result_kind": "wait", "classification": "observation",
        "summary": "Waiting for a receipt.", "next_action": "Check for the receipt.",
    })
    store, runtime, *_ = steward
    sid, agent = row["session_id"], owner["agent_id"]
    service.configure_continuation(sid, agent_id=agent, continue_goal=True)
    actor = service._request(sid, agent, "preview")["actor"]
    sibling = _add_sibling(runtime, actor)
    calls = _select_task(monkeypatch, task)
    launch = CodexAppServerAdapter.start_native_task_turn

    def refuse(adapter, prompt, sink, policy, **kwargs):
        if policy["type"] == "readOnly":
            return launch(adapter, prompt, sink, policy, **kwargs)
        with adapter.session._launch_guard():
            raise FirstPartyHostRuntimeRejected("goal_authority_unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(CodexAppServerAdapter, "start_native_task_turn", refuse)
        first = finish(runtime, continuation.advance_idle_session(service, actor))
    run = first["response"]["native_loopx"]
    assert run["agent_selection"]["todo_id"] == task
    assert run["journal_observation"]["recovery_decision"]["reason"] == "host_outcome_unknown"
    assert run["error_code"] == "goal_authority_unavailable"
    second = continuation.advance_idle_session(service, actor)
    assert second and second["loopx_request"]["todo_id"] == sibling
    assert finish(runtime, second)["response"]["native_loopx"]["status"] == "stopped"
    before = capture.read_bytes()
    assert continuation.advance_idle_session(service, actor) is None
    assert calls == ["readOnly", "workspaceWrite"]
    assert capture.read_bytes() == before
    assert store.load_turn(sid, first["turn_id"])["response"]["native_loopx"] == run

    # Even without proof of a lost launch, a new admitted Turn can inspect the work.
    _expect_fresh_task(actor, first, task, runtime, capture, monkeypatch)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_committed_repair_does_not_exhaust_unselected_sibling(steward, tmp_path, monkeypatch, provider):
    from test_managed_progress_recovery import _managed_progress
    from test_native_steward_private import finish

    service, sid, owner, task, capture = _managed_progress(
        steward, tmp_path, monkeypatch, provider, kind="repair_required",
    )
    store, runtime, *_ = steward
    actor = service._request(sid, owner["agent_id"], "preview")["actor"]
    sibling = _add_sibling(runtime, actor)
    calls = _select_task(monkeypatch, sibling)
    first = finish(runtime, continuation.advance_idle_session(service, actor))
    repair = first["response"]["native_loopx"]
    assert repair["agent_selection"]["todo_id"] == sibling
    assert repair["result_kind"] == "repair_required" and repair["status"] == "committed"
    assert repair["quota_slot_spend_count"] == 1

    second = continuation.advance_idle_session(service, actor)
    assert second and second["loopx_request"]["todo_id"] == task
    other = finish(runtime, second)["response"]["native_loopx"]
    assert other["receipt"]["lineage"]["todo_id"] == task
    assert other["receipt"]["turn_key"] != repair["receipt"]["turn_key"]
    before = capture.read_bytes()
    assert continuation.advance_idle_session(service, actor) is None
    assert store.load_turn(sid, first["turn_id"])["response"]["native_loopx"] == repair
    assert calls == ["readOnly", "workspaceWrite", "workspaceWrite"]
    assert capture.read_bytes() == before

    _expect_fresh_task(actor, first, sibling, runtime, capture, monkeypatch)


def _expect_fresh_task(actor, first, task, runtime, capture, monkeypatch):
    import time
    from types import SimpleNamespace
    from loopx.capabilities.native_chat import managed_retry
    from loopx.capabilities.native_chat.steward_managed_mode import ManagedSessionTurn
    from test_native_steward_private import finish

    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter

    # Reconstruct the service. No manual submit, new task revision or retry of the old operation.
    service = ManagedSessionTurn(runtime)
    prompts = []
    launch = CodexAppServerAdapter.start_native_task_turn

    def observe(adapter, prompt, *args, **kwargs):
        prompts.append(prompt)
        return launch(adapter, prompt, *args, **kwargs)

    monkeypatch.setattr(CodexAppServerAdapter, "start_native_task_turn", observe)
    with monkeypatch.context() as patch:
        patch.setattr(managed_retry, "time", SimpleNamespace(time_ns=lambda: time.time_ns() + 3_600_000_000_000))
        fresh = continuation.advance_idle_session(service, actor)
    assert fresh and fresh["loopx_request"]["todo_id"] == task
    assert fresh["client_turn_id"] != first["client_turn_id"]
    done = finish(runtime, fresh)
    assert done["response"]["native_loopx"]["receipt"]["lineage"]["todo_id"] == task
    assert len(prompts) == 1 and "verify uncertain effects before repeating them" in prompts[0]
    original = service.store.load_turn(actor["session_id"], first["turn_id"])
    assert original["response"] == first["response"]
    saved = capture.read_bytes()
    assert continuation.advance_idle_session(service, actor) is None
    assert capture.read_bytes() == saved


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("repair", [False, True])
def test_reconciled_selection_returns_to_the_same_portfolio(steward, tmp_path, monkeypatch, provider, repair):
    import time
    from types import SimpleNamespace

    from loopx.capabilities.native_chat import managed_retry
    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter
    from loopx.capabilities.native_chat.steward_managed_mode import ManagedSessionTurn
    from loopx.control_plane.goals.first_party_host_admission import FirstPartyHostRuntimeRejected
    from test_managed_progress_recovery import _managed_progress
    from test_native_steward_private import finish

    service, sid, owner, task, _ = _managed_progress(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    actor = service._request(sid, owner["agent_id"], "preview")["actor"]
    sibling = _add_sibling(runtime, actor)
    with monkeypatch.context() as patch:
        _select_task(patch, task)
        launch = CodexAppServerAdapter.start_native_task_turn

        def interrupt(adapter, prompt, sink, policy, **kwargs):
            if policy["type"] == "readOnly":
                return launch(adapter, prompt, sink, policy, **kwargs)
            if repair:
                answer = launch(adapter, prompt, sink, policy, **kwargs)
                return {**answer, "message": json.dumps({**json.loads(answer["message"]), "result_kind": "repair_required"})}
            with adapter.session._launch_guard():
                raise FirstPartyHostRuntimeRejected("goal_authority_unavailable")

        patch.setattr(CodexAppServerAdapter, "start_native_task_turn", interrupt)
        first = finish(runtime, continuation.advance_idle_session(service, actor))
    original = first["response"]["native_loopx"]
    if repair:
        assert original["result_kind"] == "repair_required" and original["quota_slot_spend_count"] == 1
    else:
        assert original["journal_observation"]["recovery_decision"]["reason"] == "host_outcome_unknown"
    choices = first["loopx_request"]["advancement_choices"]
    assert set(choices) == {task, sibling}

    def advance():
        return continuation.advance_idle_session(ManagedSessionTurn(runtime), actor)

    other = advance()
    assert other and other["loopx_request"]["todo_id"] == sibling
    assert finish(runtime, other)["response"]["native_loopx"]["result_kind"] == "validated_progress"
    monkeypatch.setattr(managed_retry, "time", SimpleNamespace(time_ns=lambda: time.time_ns() + 3_600_000_000_000))
    recovery = advance()
    assert recovery and recovery["loopx_request"]["todo_id"] == task
    recovered = finish(runtime, recovery)["response"]["native_loopx"]
    assert recovered["result_kind"] == "validated_progress"
    assert recovered["quota_slot_spend_count"] == 1

    from loopx.capabilities.native_chat.managed_history import managed_history

    index = managed_history(store, sid, choices)
    row = store.load_session(sid)
    guard = continuation.check_continuation(service, actor, (), session=row)[1]

    def renewed():
        resume = set()
        managed_retry.held_choice_ids(store, row, actor, guard, choices, controller=runtime, index=index, renewed=resume)
        return resume

    # A discovery hit is insufficient. Re-read the bound request and verify the receipt in this gap.
    read = store.load_turn
    later = read(sid, recovery["turn_id"])
    for altered in (
        {**later, "created_at": first["created_at"]},
        {**later, "loopx_request": {**later["loopx_request"], "todo_id": sibling}},
        {**later, "response": {"native_loopx": {**recovered, "replayed": True}}},
    ):
        with monkeypatch.context() as patch:
            patch.setattr(store, "load_turn", lambda session, key: altered if key == later["turn_id"] else read(session, key))
            assert renewed() == {task}

    calls = _select_task(monkeypatch, sibling)
    next_turn = advance()
    assert next_turn and next_turn["loopx_request"].get("advancement_choices") == choices
    assert next_turn["client_turn_id"] != first["client_turn_id"]
    result = finish(runtime, next_turn)["response"]["native_loopx"]
    assert calls == ["readOnly", "workspaceWrite"]
    assert result["receipt"]["lineage"]["todo_id"] == sibling
    assert result["quota_slot_spend_count"] == 1
    assert result["receipt"]["turn_key"] != recovered["receipt"]["turn_key"]
    assert store.load_turn(sid, first["turn_id"])["response"] == first["response"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_bound_repair_uses_a_fresh_window(steward, tmp_path, monkeypatch, provider):
    from test_managed_progress_recovery import _managed_progress
    from test_native_steward_private import finish

    service, sid, owner, task, capture = _managed_progress(steward, tmp_path, monkeypatch, provider, kind="repair_required")
    _, runtime, *_ = steward
    actor = service._request(sid, owner["agent_id"], "preview")["actor"]
    first = finish(runtime, continuation.advance_idle_session(service, actor))
    result = first["response"]["native_loopx"]
    assert result["result_kind"] == "repair_required" and result["quota_slot_spend_count"] == 1
    assert continuation.advance_idle_session(service, actor) is None
    _expect_fresh_task(actor, first, task, runtime, capture, monkeypatch)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_due_repair_rejoins_selection_when_quota_suggests_a_sibling(steward, tmp_path, monkeypatch, provider):
    import time
    from types import SimpleNamespace
    from loopx.capabilities.native_chat import managed_retry
    from test_managed_progress_recovery import _managed_progress
    from test_native_steward_private import finish

    service, sid, owner, task, _ = _managed_progress(steward, tmp_path, monkeypatch, provider, kind="repair_required")
    store, runtime, *_ = steward
    actor = service._request(sid, owner["agent_id"], "preview")["actor"]
    first = finish(runtime, continuation.advance_idle_session(service, actor))
    repair = first["response"]["native_loopx"]
    assert repair["result_kind"] == "repair_required" and repair["quota_slot_spend_count"] == 1
    sibling = _add_sibling(runtime, actor, priority="P0")
    guard = continuation.check_continuation(service, actor, (), session=store.load_session(sid))[1]
    assert guard["selected_todo"]["todo_id"] == sibling
    monkeypatch.setattr(managed_retry, "time", SimpleNamespace(time_ns=lambda: time.time_ns() + 3_600_000_000_000))
    calls = _select_task(monkeypatch, sibling)
    offered = continuation.advance_idle_session(service, actor)
    result = finish(runtime, offered)["response"]["native_loopx"]
    assert set(offered["loopx_request"].get("advancement_choices", {})) == {task, sibling}
    assert calls == ["readOnly", "workspaceWrite"]
    assert result["receipt"]["lineage"]["todo_id"] == sibling
    assert result["quota_slot_spend_count"] == 1
    assert store.load_turn(sid, first["turn_id"])["response"]["native_loopx"] == repair


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_blocked_replan_resumes_without_charging_or_replaying(steward, tmp_path, monkeypatch, provider):
    from datetime import timedelta

    from loopx.control_plane.runtime import time as clock
    from test_native_steward_private import finish
    from test_native_steward_turn_host import managed_fixture

    def blocked(todo_id):
        return {
            "result_kind": "replan_required", "classification": "implementation",
            "summary": "The readiness check is blocked.", "next_action": "Check the dependency again.",
            "delivery_batch_scale": "implementation", "delivery_outcome": "outcome_gap",
            "vision_unchanged_reason": "The same check remains necessary.",
            "work_evidence": ["Checked the readiness source."], "validation_evidence": ["Dependency unavailable."],
            "progress_observation_json": json.dumps({
                "schema_version": "typed_progress_observation_v0", "result_class": "blocked",
                "work_item_id": todo_id, "blocker_id": "dependency", "evidence_ids": ["check:dependency"],
            }),
        }

    service, session, owner, task, _, capture = managed_fixture(
        steward, tmp_path, monkeypatch, provider, validator=False, candidate=blocked,
    )
    store, runtime, *_ = steward
    sid = session["session_id"]
    store.update_session(sid, continue_goal=True)
    actor = service._request(sid, owner["agent_id"], "preview")["actor"]
    first = finish(runtime, continuation.advance_idle_session(service, actor))
    result = first["response"]["native_loopx"]
    assert result["status"] == "committed" and result["result_kind"] == "replan_required"
    assert result["receipt"]["closeout_kind"] == "typed_blocked_writeback_no_spend"
    assert result["quota_slot_spend_count"] == 0
    assert continuation.advance_idle_session(service, actor) is None
    # Quota checks the receipt's five-minute wait again during launch.
    later = clock.now_utc() + timedelta(minutes=6)
    monkeypatch.setattr(clock, "now_utc", lambda: later)
    _expect_fresh_task(actor, first, task, runtime, capture, monkeypatch)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_first_wait_rechecks_when_preferred_sibling_has_unknown_effects(steward, tmp_path, monkeypatch, provider):
    import time
    from types import SimpleNamespace
    from loopx.capabilities.native_chat import managed_retry
    from loopx.control_plane.turn_driver import executor
    from test_managed_progress_recovery import _managed_progress
    from test_native_steward_private import finish

    service, sid, owner, preferred, capture = _managed_progress(steward, tmp_path, monkeypatch, provider, checkpoint=True)
    store, runtime, *_ = steward
    actor = service._request(sid, owner["agent_id"], "preview")["actor"]
    original = executor._write_journal

    def lose_reply(path, snapshot, **kwargs):
        if snapshot.get("host_result"):
            raise OSError("reply unavailable before checkpoint")
        return original(path, snapshot, **kwargs)

    def step():
        return finish(runtime, continuation.advance_idle_session(service, actor))

    with monkeypatch.context() as patch:
        patch.setattr(executor, "_write_journal", lose_reply)
        failed = step()
    unknown = failed["response"]["native_loopx"]
    assert unknown["journal_observation"]["recovery_decision"]["reason"] == "host_outcome_unknown"
    sibling = _add_sibling(runtime, actor, priority="P2")
    assert step()["response"]["native_loopx"]["receipt"]["lineage"]["todo_id"] == sibling
    with monkeypatch.context() as patch:
        _wait_then_review(patch, capture, [])
        stopped = step()
    wait = stopped["response"]["native_loopx"]
    assert wait["result_kind"] == "wait" and wait["quota_slot_spend_count"] == 0
    guard = continuation.check_continuation(service, actor, (), session=store.load_session(sid))[1]
    assert guard["selected_todo"]["todo_id"] == preferred
    assert continuation.advance_idle_session(service, actor) is None
    monkeypatch.setattr(managed_retry, "time", SimpleNamespace(time_ns=lambda: time.time_ns() + 65_000_000_000))
    resumed = step()
    assert resumed["loopx_request"]["todo_id"] == sibling
    result = resumed["response"]["native_loopx"]
    assert result["result_kind"] == "validated_progress" and result["quota_slot_spend_count"] == 1
    assert store.load_turn(sid, failed["turn_id"])["response"]["native_loopx"] == unknown
    assert store.load_turn(sid, stopped["turn_id"])["response"]["native_loopx"] == wait


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("reply,choose_sibling", [
    ("No result object", False),
    ({"result_kind": "wait", "classification": "observation",
      "summary": "Waiting for a receipt.", "next_action": "Check for the receipt."}, True),
    ({"result_kind": "wait", "classification": "external_signal", "summary": "Awaiting a receipt."}, False),
])
def test_due_bound_wait_returns_to_normal_selection(
    steward, tmp_path, monkeypatch, provider, reply, choose_sibling,
):
    import time
    from types import SimpleNamespace
    from loopx.capabilities.native_chat import managed_retry
    from test_native_steward_turn_host import finish, managed_fixture

    service, row, _, task, _, _ = managed_fixture(steward, tmp_path, monkeypatch, provider, candidate=reply)
    store, runtime, *_ = steward
    sid, agent = row["session_id"], row["managed_agent_id"]
    service.configure_continuation(sid, agent_id=agent, continue_goal=True)
    actor = service._request(sid, agent, "preview")["actor"]
    first = finish(runtime, continuation.advance_idle_session(service, actor))
    stopped = first["response"]["native_loopx"]
    assert stopped["result_kind"] == "wait" and stopped["quota_slot_spend_count"] == 0
    sibling = _add_sibling(runtime, actor, priority=None if choose_sibling else "P0")
    guard = continuation.check_continuation(service, actor, (), session=store.load_session(sid))[1]
    if not choose_sibling:
        assert guard["selected_todo"]["todo_id"] == sibling
    monkeypatch.setattr(managed_retry, "time", SimpleNamespace(time_ns=lambda: time.time_ns() + 3_600_000_000_000))
    # Quota preference nominates a candidate. The fresh choice binds execution.
    selected = sibling if choose_sibling else task
    calls = _select_task(monkeypatch, selected)
    offered = continuation.advance_idle_session(service, actor)
    request = offered["loopx_request"]
    result = finish(runtime, offered)["response"]["native_loopx"]
    assert set(request["advancement_choices"]) == {task, sibling}
    assert calls == ["readOnly", "workspaceWrite"]
    assert result["receipt"]["lineage"]["todo_id"] == selected
    assert result["quota_slot_spend_count"] == 0
    assert store.load_turn(sid, first["turn_id"])["response"]["native_loopx"] == stopped


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_committed_direct_progress_releases_timed_out_choice(steward, tmp_path, monkeypatch, provider):
    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter
    from test_managed_progress_recovery import _managed_progress
    from test_native_steward_private import finish

    service, sid, owner, task, _ = _managed_progress(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    actor = service._request(sid, owner["agent_id"], "preview")["actor"]
    sibling = _add_sibling(runtime, actor)
    with monkeypatch.context() as patch:
        _select_task(patch, task)
        launch = CodexAppServerAdapter.start_native_task_turn

        def timeout(adapter, prompt, sink, policy, **kwargs):
            if policy["type"] == "readOnly":
                return launch(adapter, prompt, sink, policy, **kwargs)
            with adapter.session._launch_guard():
                raise TimeoutError("Execution deadline elapsed.")

        patch.setattr(CodexAppServerAdapter, "start_native_task_turn", timeout)
        failed = finish(runtime, continuation.advance_idle_session(service, actor))
    original = failed["response"]["native_loopx"]
    assert original["host_failure"]["kind"] == "executor_timeout"
    assert original["quota_slot_spend_count"] == 0
    from loopx.capabilities.native_chat.managed_retry import held_choice_ids

    choices = failed["loopx_request"]["advancement_choices"]

    def held():
        row = store.load_session(sid)
        guard = continuation.check_continuation(service, actor, (), session=row)[1]
        return held_choice_ids(store, row, actor, guard, choices, controller=runtime)

    assert held() == {task}
    direct, created = service.submit(sid, agent_id=actor["agent_id"], operation_id="independent", todo_id=task)
    assert created
    advanced = finish(runtime, direct)["response"]["native_loopx"]
    assert advanced["result_kind"] == "validated_progress" and advanced["quota_slot_spend_count"] == 1
    assert not held()
    calls = _select_task(monkeypatch, sibling)
    next_turn = continuation.advance_idle_session(service, actor)
    result = finish(runtime, next_turn)["response"]["native_loopx"]
    assert set(next_turn["loopx_request"]["advancement_choices"]) == {task, sibling}
    assert calls == ["readOnly", "workspaceWrite"]
    assert result["receipt"]["lineage"]["todo_id"] == sibling
    assert store.load_turn(sid, failed["turn_id"])["response"]["native_loopx"] == original


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_bound_same_path_replan(steward, tmp_path, monkeypatch, provider):
    from test_managed_progress_recovery import _managed_progress
    from test_native_steward_private import finish

    service, sid, owner, task, _ = _managed_progress(
        steward, tmp_path, monkeypatch, provider, kind="replan_required",
    )
    _, runtime, *_ = steward
    actor = service._request(sid, owner["agent_id"], "preview")["actor"]
    first = finish(runtime, continuation.advance_idle_session(service, actor))
    result = first["response"]["native_loopx"]
    assert result["status"] == "committed" and result["result_kind"] == "replan_required"
    assert result["quota_slot_spend_count"] == 1
    assert result["effects"]["state_written"] and result["effects"]["quota_spent"]
    _, root = continuation.native_goal_source(runtime, actor["goal_id"])
    index = root / "goals" / actor["goal_id"] / "runs" / "index.jsonl"
    rows = [json.loads(line) for line in index.read_text().splitlines()]
    assert not any(row["classification"] == "replan_noop" for row in rows)
    assert [row["effect_ref"] for row in rows if row["classification"] == "quota_slot_spent"] == [
        result["receipt"]["settlement_effect_id"] + "#quota_spend",
    ]
    fresh = continuation.advance_idle_session(service, actor)
    assert fresh and fresh["loopx_request"]["todo_id"] == task
    assert fresh["client_turn_id"] == first["client_turn_id"] + ".progress.1"
    assert finish(runtime, fresh)["response"]["native_loopx"]["status"] == "committed"


def _wait_then_review(patch, capture, retained):
    from loopx.capabilities.native_chat import steward_turn_execution
    from test_managed_replan_refresh import _decision, _review_prompt

    finalize = steward_turn_execution._finalize_candidate_and_build_result

    def answer(host, **kwargs):
        if not retained:
            reply = {"result_kind": "wait", "classification": "observation",
                     "summary": "Awaiting a receipt.", "next_action": "Check the new receipt."}
        else:
            prompt = _review_prompt(capture)
            context, _ = json.JSONDecoder().raw_decode(prompt.split("Steward governance replan context (data):\n", 1)[1])
            reply = _decision(context)
            vision = json.loads(reply["agent_vision_json"])
            vision["todo_delta"] = [f"retain:{todo_id}" for todo_id in retained]
            reply["agent_vision_json"] = json.dumps(vision)
        return finalize(host, **{**kwargs, "response": {"message": json.dumps(reply)}})

    patch.setattr(steward_turn_execution, "_finalize_candidate_and_build_result", answer)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("checkpoint", [False, True])
def test_retained_wait_competes_after_an_intake_replan(steward, tmp_path, monkeypatch, provider, checkpoint):
    import time
    from types import SimpleNamespace
    from loopx.capabilities.native_chat import managed_retry
    from tests.capabilities.test_managed_turn_operator_inbox import _deliver
    from test_managed_progress_recovery import _managed_progress
    from test_native_steward_private import finish

    service, sid, owner, task, capture = _managed_progress(steward, tmp_path, monkeypatch, provider, checkpoint=checkpoint)
    store, runtime, *_ = steward
    actor = service._request(sid, owner["agent_id"], "preview")["actor"]

    def step():
        candidate = continuation.advance_idle_session(service, actor)
        if incoming:
            assert candidate["loopx_request"]["idle_delegation"]["frontier_revision"] == incoming["request_id"] + ":1"
        done = finish(runtime, candidate)
        assert done["status"] == "completed", done.get("error")
        return done["response"]["native_loopx"]

    incoming = None
    assert step()["result_kind"] == "validated_progress"
    with monkeypatch.context() as patch:
        retained = []
        _wait_then_review(patch, capture, retained)
        assert step()["result_kind"] == "wait"
        incoming = _deliver(runtime, actor)
        retained.append(task)
        review = step()
    assert review["result_kind"] == "replan_required" and review["quota_slot_spend_count"] == 1
    sibling = _add_sibling(runtime, actor, priority="P0")
    guard = continuation.check_continuation(service, actor, (), session=store.load_session(sid))[1]
    assert guard["selected_todo"]["todo_id"] == sibling
    monkeypatch.setattr(managed_retry, "time", SimpleNamespace(time_ns=lambda: time.time_ns() + 3_600_000_000_000))
    calls = _select_task(monkeypatch, task)
    offered = continuation.advance_idle_session(service, actor)
    assert set(offered["loopx_request"].get("advancement_choices", {})) == {task, sibling}
    resumed = finish(runtime, offered)["response"]["native_loopx"]
    assert calls == ["readOnly", "workspaceWrite"]
    assert resumed["receipt"]["lineage"]["todo_id"] == task
    assert resumed["quota_slot_spend_count"] == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_periodic_review_of_sibling_preserves_wait_backoff(steward, tmp_path, monkeypatch, provider):
    import time
    from types import SimpleNamespace
    from loopx.capabilities.native_chat import managed_retry
    from loopx.configure_goal import configure_goal
    from test_managed_progress_recovery import _managed_progress
    from test_native_steward_private import finish

    service, sid, owner, task, capture = _managed_progress(steward, tmp_path, monkeypatch, provider, checkpoint=True)
    runtime = steward[1]
    assert configure_goal(registry_path=runtime.registry_path, goal_id=owner["goal_id"],
                          execution_replan_after_turns=2, execute=True)["ok"]
    actor = service._request(sid, owner["agent_id"], "preview")["actor"]

    def step():
        return finish(runtime, continuation.advance_idle_session(service, actor))["response"]["native_loopx"]

    assert step()["result_kind"] == "validated_progress"
    with monkeypatch.context() as patch:
        _wait_then_review(patch, capture, [])
        for _ in range(2):
            stopped = step()
            assert stopped["result_kind"] == "wait" and stopped["quota_slot_spend_count"] == 0
            stopped_at = time.time_ns()
            clock = SimpleNamespace(time_ns=lambda now=stopped_at: now + 65_000_000_000)
            monkeypatch.setattr(managed_retry, "time", clock)

    sibling = _add_sibling(runtime, actor, priority="P1")
    assert step()["receipt"]["lineage"]["todo_id"] == sibling
    with monkeypatch.context() as patch:
        _wait_then_review(patch, capture, [task, sibling])
        assert step()["result_kind"] == "replan_required"

    # At 65 seconds the second wait is still cooling down. A selector
    # preferring the waiting task must not even be offered that choice.
    calls = _select_task(monkeypatch, task)
    result = step()
    assert calls == ["workspaceWrite"]
    assert result["receipt"]["lineage"]["todo_id"] == sibling
    assert result["result_kind"] == "validated_progress" and result["quota_slot_spend_count"] == 1

    # Once the existing window has elapsed, normal selection can choose the task again.
    monkeypatch.setattr(managed_retry, "time", SimpleNamespace(time_ns=lambda: stopped_at + 125_000_000_000))
    assert step()["receipt"]["lineage"]["todo_id"] == task
    assert calls == ["workspaceWrite", "readOnly", "workspaceWrite"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("changes", [1, 2])
def test_choice_refreshes_only_the_stale_read(steward, tmp_path, monkeypatch, provider, changes):
    from loopx.control_plane.todos import quota_summary
    from loopx.control_plane.todos.quota_selection import StaleCanonicalQuotaSourceError
    from test_managed_progress_recovery import _managed_progress
    from test_native_steward_private import finish

    service, sid, actor, task, _ = _managed_progress(steward, tmp_path, monkeypatch, provider, checkpoint=True)
    runtime = steward[1]
    actor = service._request(sid, actor["agent_id"], "preview")["actor"]
    _add_sibling(runtime, actor, priority="P0")
    calls = _select_task(monkeypatch, task)
    project = quota_summary.project_quota_wires
    conflicts = []

    def concurrent_update(requests, **kwargs):
        # Between snapshot and authority check inside the selector's launch guard.
        if not kwargs.get("authority_checks") or calls != ["readOnly"] or len(conflicts) >= changes:
            return project(requests, **kwargs)
        added = cli(runtime, "todo", "add", "--goal-id", actor["goal_id"], "--role", "agent",
                    "--text", f"Check independent source {len(conflicts)}.", "--claimed-by", actor["agent_id"],
                    "--action-kind", "validate", "--continuation-policy", "same_agent_non_delivery", "--execute")
        try:
            return project(requests, **kwargs)
        except StaleCanonicalQuotaSourceError:
            conflicts.append(added["todo_id"])
            raise

    monkeypatch.setattr(quota_summary, "project_quota_wires", concurrent_update)
    turn = finish(runtime, continuation.advance_idle_session(service, actor))
    result = turn["response"]["native_loopx"]
    assert len(set(conflicts)) == changes
    if changes == 2:
        assert calls == ["readOnly"]
        assert not result["ok"] and not result.get("quota_slot_spend_count")
        return
    assert calls == ["readOnly", "workspaceWrite"]
    assert result["ok"] and result["quota_slot_spend_count"] == 1
    assert result["receipt"]["lineage"]["todo_id"] == task


def test_managed_result_requests_evidence_once_and_derives_redundant_fields():
    from loopx.control_plane.quota.execution_prompt_rules import build_structured_result_schema_rules
    from loopx.control_plane.turn_driver.host_candidate import build_result, stopped_result_reason

    rules = build_structured_result_schema_rules(allow_completion=True, has_execution_profile=True)
    assert "- recommended_action:" not in rules and "- classification:" not in rules
    assert rules.index("work_evidence") < rules.index("- next_action:")
    request = {"turn_key": "turn", "turn_envelope": {"contract_capsule": {"execution_profile": {"id": "active"}}}}
    candidate = {"result_kind": "validated_progress", "next_action": "Repeat the check."}
    result = build_result(request, {**candidate, "work_evidence": ["The check passed."]})
    assert result["classification"] == "validated_progress"
    assert result["recommended_action"] == result["next_action"] == candidate["next_action"]
    receipt = {"turn_key": "turn"}
    for response, reason in [(None, "no_typed_host_result"), (candidate, "missing_host_execution_evidence"),
                             ({"result_kind": "progress_update"}, "unsupported_host_result_kind"),
                             ({"result_kind": "wait", "summary": "Paused.", "classification": "no_typed_host_result"}, "wait")]:
        host = build_result(request, response)
        assert host["result_kind"] == "wait"
        journal = {"status": "stopped", "result_kind": "wait", "receipt": receipt, "host_result": host}
        assert stopped_result_reason(journal, receipt) == reason
        assert stopped_result_reason(journal, {"turn_key": "other"}) is None


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("intake", ["none", "before", "after"])
def test_repeated_wait_offers_replan_for_due_peer_task(steward, tmp_path, monkeypatch, provider, intake):
    import time
    from types import SimpleNamespace
    from loopx.capabilities.native_chat import managed_retry
    from tests.capabilities.test_managed_turn_operator_inbox import _deliver
    from test_managed_progress_recovery import _managed_progress
    from test_native_steward_private import finish

    service, sid, owner, task, capture = _managed_progress(steward, tmp_path, monkeypatch, provider, checkpoint=True)
    _, runtime, *_ = steward
    actor = service._request(sid, owner["agent_id"], "preview")["actor"]
    first = finish(runtime, continuation.advance_idle_session(service, actor))
    assert first["response"]["native_loopx"]["result_kind"] == "validated_progress"
    retained = []
    with monkeypatch.context() as patch:
        _wait_then_review(patch, capture, retained)
        for _ in range(2):
            turn = finish(runtime, continuation.advance_idle_session(service, actor))
            assert turn["loopx_request"]["todo_id"] == task
            assert turn["response"]["native_loopx"]["result_kind"] == "wait"
            monkeypatch.setattr(managed_retry, "time", SimpleNamespace(time_ns=lambda: time.time_ns() + 65_000_000_000))

        if intake == "none":
            # No incoming work or due alternative. A held task must not
            # rebuild the entire Quota decision to rediscover itself.
            from unittest.mock import patch as observe

            with observe.object(continuation, "_should_run_guard", wraps=continuation._should_run_guard) as guard:
                assert continuation.advance_idle_session(service, actor) is None
                assert guard.call_count == 1

        sibling = _add_sibling(runtime, actor, priority="P1")
        retained.extend([sibling, task])
        cli(runtime, "todo", "update", "--goal-id", actor["goal_id"], "--todo-id", sibling, "--agent-id", actor["agent_id"],
            "--status", "deferred", "--resume-when", "resume_at:2025-01-01T00:00:00Z",
            "--reason", "Check after delivery.", "--execute")
        incoming = _deliver(runtime, actor) if intake == "before" else None
        offered = continuation.advance_idle_session(service, actor)
        assert offered
        if incoming:
            assert offered["loopx_request"]["idle_delegation"]["frontier_revision"] == incoming["request_id"] + ":1"
        else:
            assert offered["loopx_request"]["held_frontier_bypass"]
        assert not offered["loopx_request"].get("todo_id")
        assert any(t["todo_id"] == sibling and t["status"] == "deferred"
                   for t in continuation.native_agent_todos(runtime, actor))
        review = finish(runtime, offered)["response"]["native_loopx"]
        assert review["result_kind"] == "replan_required" and review["quota_slot_spend_count"] == 1, review
        if intake == "after":
            incoming = _deliver(runtime, actor)
            second = continuation.advance_idle_session(service, actor)
            assert second and second["loopx_request"]["idle_delegation"]["frontier_revision"] == incoming["request_id"] + ":1"
            review = finish(runtime, second)["response"]["native_loopx"]
            assert review["result_kind"] == "replan_required" and review["quota_slot_spend_count"] == 1, review
            cli(runtime, "manager-inbox", "read", "--goal-id", actor["goal_id"], "--agent-id", actor["agent_id"],
                "--request-id", incoming["request_id"])
    next_turn = continuation.advance_idle_session(service, actor)
    assert next_turn and next_turn["loopx_request"].get("todo_id") == sibling
    result = finish(runtime, next_turn)["response"]["native_loopx"]
    assert result["receipt"]["lineage"]["todo_id"] == sibling
    assert result["quota_slot_spend_count"] == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("changes", [1, 2])
def test_idle_choice_refreshes_all_offers_before_dispatch(steward, tmp_path, monkeypatch, provider, changes):
    from loopx.control_plane.todos.quota_selection import StaleCanonicalQuotaSourceError
    from test_managed_progress_recovery import _managed_progress
    from test_native_steward_private import finish

    service, sid, owner, task, capture = _managed_progress(steward, tmp_path, monkeypatch, provider, checkpoint=True)
    runtime = steward[1]
    actor = service._request(sid, owner["agent_id"], "preview")["actor"]
    sibling = _add_sibling(runtime, actor)
    for row in continuation.native_agent_todos(runtime, actor):
        turn, created = service.submit(
            sid, agent_id=actor["agent_id"], operation_id=continuation.advancement_turn_id(row),
            todo_id=row["todo_id"], _automatic=True,
        )
        assert created
        assert finish(runtime, turn)["response"]["native_loopx"]["result_kind"] == "validated_progress"

    before = capture.read_bytes()
    calls = _select_task(monkeypatch, sibling)
    bound = continuation._bound_continuation_decision
    reads, snapshots = [], []

    def observe(*args, **kwargs):
        snapshots.append(kwargs["snapshot_cache"])
        reads.append(kwargs["todo_id"])
        decision = bound(*args, **kwargs)
        # Interrupt the second real admission read, before the selector or worker runs.
        if len(reads) in (2, 4)[:changes]:
            raise StaleCanonicalQuotaSourceError("concurrent update")
        return decision

    monkeypatch.setattr(continuation, "_bound_continuation_decision", observe)
    offered = continuation.advance_idle_session(service, actor)
    assert reads[:2] == reads[2:] and set(reads) == {task, sibling}
    assert snapshots[0] is snapshots[1] and snapshots[2] is snapshots[3] and snapshots[1] is not snapshots[2]
    if changes == 2:
        assert offered is None and not calls and before == capture.read_bytes()
        return
    assert set(offered["loopx_request"]["advancement_choices"]) == {task, sibling}
    result = finish(runtime, offered)["response"]["native_loopx"]
    assert calls == ["readOnly", "workspaceWrite"]
    assert result["receipt"]["lineage"]["todo_id"] == sibling
    assert result["quota_slot_spend_count"] == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("changed", [False, True])
def test_choice_reuses_only_unchanged_history_until_work_launch(steward, tmp_path, monkeypatch, provider, changed):
    import loopx.history as history
    from loopx.cli_commands import turn_run_once
    from loopx.control_plane.runtime.run_index_source import turn_history_source
    from test_managed_progress_recovery import _managed_progress
    from test_native_steward_private import finish

    service, sid, actor, task, _ = _managed_progress(steward, tmp_path, monkeypatch, provider, checkpoint=True)
    runtime = steward[1]
    actor = service._request(sid, actor["agent_id"], "preview")["actor"]
    _add_sibling(runtime, actor, priority="P0")
    calls = _select_task(monkeypatch, task)
    index = runtime.coordination_runtime_root / "goals" / actor["goal_id"] / "runs/index.jsonl"
    index.parent.mkdir(parents=True, exist_ok=True)
    index.touch()
    decode, guard = history.read_run_index_snapshot, turn_run_once.current_turn_host_launch_decision
    reads, launches = [], []

    def observe(path, **kwargs):
        if path == index and not launches:
            reads.append(tuple(calls))
        return decode(path, **kwargs)

    def recheck(*args, **kwargs):
        if changed:
            with index.open("ab") as stream:
                stream.write(b"\n")
        decision = guard(*args, **kwargs)
        launches.append(turn_history_source.get())
        return decision

    monkeypatch.setattr(history, "read_run_index_snapshot", observe)
    monkeypatch.setattr(turn_run_once, "current_turn_host_launch_decision", recheck)
    result = finish(runtime, continuation.advance_idle_session(service, actor))["response"]["native_loopx"]
    assert calls == ["readOnly", "workspaceWrite"]
    assert result["receipt"]["lineage"]["todo_id"] == task
    assert result["ok"] and result["quota_slot_spend_count"] == 1
    # Independent preview, then one strict Turn decode across choice, lease and launch.
    assert reads == [(), ()] + ([tuple(calls)] if changed else [])
    assert len(launches) == 1 and launches[0].entry is None


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("failure", ["conflict", "untyped", "lost_reply"])
def test_choice_rechecks_a_raced_claim(steward, tmp_path, monkeypatch, provider, failure):
    from loopx.capabilities.native_chat import managed_retry, steward_commands
    from test_managed_progress_recovery import _managed_progress
    from test_native_steward_private import finish

    service, sid, actor, task, _ = _managed_progress(steward, tmp_path, monkeypatch, provider, checkpoint=True)
    runtime = steward[1]
    actor = service._request(sid, actor["agent_id"], "preview")["actor"]
    _add_sibling(runtime, actor, priority="P0")
    calls = _select_task(monkeypatch, task)
    command = steward_commands.native_command
    attempts = []

    def race(controller, argv, **kwargs):
        if kwargs.get("claim_expected_provider_revision") and not attempts:
            attempts.append(argv[-1])
            if failure == "lost_reply":
                command(controller, argv, **kwargs)
                raise ValueError("claim result unavailable")
            cli(runtime, "todo", "add", "--goal-id", actor["goal_id"], "--role", "agent",
                "--text", "Check an unrelated signal.", "--execute")
            if failure == "untyped":
                raise ValueError("claim result unavailable")
        return command(controller, argv, **kwargs)

    monkeypatch.setattr(steward_commands, "native_command", race)
    original = finish(runtime, continuation.advance_idle_session(service, actor))
    first = original["response"]["native_loopx"]
    assert attempts == ["todo-claim:native-turn:" + original["turn_id"]] and calls == ["readOnly"]
    assert first.get("error_code") == ("quota_canonical_source_changed" if failure == "conflict" else None)
    assert first["effects"] == dict(host_invoked=True, quota_spent=False, scheduler_acknowledged=False, state_written=False)
    monkeypatch.setattr(managed_retry, "timestamp_age_at_least", lambda *a, **kw: True)
    retry = continuation.advance_idle_session(service, actor)
    if failure == "lost_reply":
        assert retry is None and calls == ["readOnly"]
        return
    assert retry and retry["loopx_request"]["turn_instance_id"].endswith(".precommit-retry")
    result = finish(runtime, retry)["response"]["native_loopx"]
    assert calls == ["readOnly", "readOnly", "workspaceWrite"]
    assert result["ok"] and result["quota_slot_spend_count"] == 1
    assert result["receipt"]["lineage"]["todo_id"] == task


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_reviewed_failed_choice_opens_fresh_task_without_replaying_selection(steward, tmp_path, monkeypatch, provider):
    import time
    from types import SimpleNamespace
    from loopx.capabilities.native_chat import managed_retry
    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter
    from loopx.configure_goal import configure_goal
    from test_managed_progress_recovery import _managed_progress
    from test_native_steward_private import finish

    service, sid, owner, task, capture = _managed_progress(steward, tmp_path, monkeypatch, provider, checkpoint=True)
    store, runtime, *_ = steward
    assert configure_goal(registry_path=runtime.registry_path, goal_id=owner["goal_id"],
                          execution_replan_after_turns=2, execute=True)["ok"]
    actor = service._request(sid, owner["agent_id"], "preview")["actor"]

    def step():
        return finish(runtime, continuation.advance_idle_session(service, actor))

    assert step()["response"]["native_loopx"]["result_kind"] == "validated_progress"
    sibling = _add_sibling(runtime, actor)
    with monkeypatch.context() as patch:
        _select_task(patch, task)
        launch = CodexAppServerAdapter.start_native_task_turn

        def fail(adapter, prompt, sink, policy, **kwargs):
            if policy["type"] == "readOnly":
                return launch(adapter, prompt, sink, policy, **kwargs)
            with adapter.session._launch_guard():
                raise RuntimeError("unclassified worker failure")

        patch.setattr(CodexAppServerAdapter, "start_native_task_turn", fail)
        failed = step()
    original = failed["response"]["native_loopx"]
    assert original["host_failure"]["kind"] == "unknown" and original["quota_slot_spend_count"] == 0
    monkeypatch.setattr(managed_retry, "time", SimpleNamespace(time_ns=lambda: time.time_ns() + 120_000_000_000))
    assert step()["response"]["native_loopx"]["receipt"]["lineage"]["todo_id"] == sibling
    with monkeypatch.context() as patch:
        _wait_then_review(patch, capture, [task, sibling])
        assert step()["response"]["native_loopx"]["result_kind"] == "replan_required"

    calls = _select_task(monkeypatch, sibling)
    fresh = step()
    result = fresh["response"]["native_loopx"]
    assert fresh["loopx_request"]["todo_id"] == task
    assert calls == ["workspaceWrite"]
    assert result["receipt"]["lineage"]["todo_id"] == task
    assert result["status"] == "committed" and result["quota_slot_spend_count"] == 1
    assert store.load_turn(sid, failed["turn_id"])["response"]["native_loopx"] == original


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_owner_recheck_preserves_a_due_selected_wait(steward, tmp_path, monkeypatch, provider):
    import time
    from types import SimpleNamespace
    from loopx.capabilities.native_chat import managed_retry
    from test_managed_progress_recovery import _managed_progress
    from test_native_steward_private import finish

    service, sid, owner, task, capture = _managed_progress(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    agent = owner["agent_id"]
    actor = service._request(sid, agent, "preview")["actor"]
    sibling = _add_sibling(runtime, actor)
    guard = continuation.check_continuation(service, actor, (), session=store.load_session(sid))[1]
    chosen = guard["selected_todo"]["todo_id"]
    calls = _select_task(monkeypatch, chosen)
    with monkeypatch.context() as patch:
        _wait_then_review(patch, capture, [])
        first = finish(runtime, continuation.advance_idle_session(service, actor))
    assert set(first["loopx_request"]["advancement_choices"]) == {task, sibling}
    stopped = first["response"]["native_loopx"]
    assert stopped["result_kind"] == "wait" and stopped["quota_slot_spend_count"] == 0

    monkeypatch.setattr(managed_retry, "time", SimpleNamespace(time_ns=lambda: time.time_ns() + 3_600_000_000_000))
    wake = dict(agent_id=agent, operation_id="recheck-due", owner_wake=True)
    resumed, created = service.advance(sid, **wake)
    assert created and resumed["loopx_request"]["todo_id"] == chosen
    result = finish(runtime, resumed)["response"]["native_loopx"]
    assert result["result_kind"] == "validated_progress" and result["quota_slot_spend_count"] == 1
    previous, created = service.advance(sid, **wake)
    assert not created and previous["turn_id"] == resumed["turn_id"]
    assert calls == ["readOnly", "workspaceWrite", "workspaceWrite"]
    assert store.load_turn(sid, first["turn_id"])["response"]["native_loopx"] == stopped

    # Consuming the reservation must not keep the sibling out of future choices.
    other, = {task, sibling} - {chosen}
    calls = _select_task(monkeypatch, other)
    fresh = continuation.advance_idle_session(service, actor)
    assert fresh and set(fresh["loopx_request"]["advancement_choices"]) == {task, sibling}
    final = finish(runtime, fresh)["response"]["native_loopx"]
    assert final["receipt"]["lineage"]["todo_id"] == other
    assert calls == ["readOnly", "workspaceWrite"]
