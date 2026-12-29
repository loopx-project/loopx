"""Recover one automatic review from the last durable phase."""
import json

import pytest

from loopx.capabilities.native_chat import managed_goal_continuation as continuation
from loopx.capabilities.native_chat.managed_progress import settle_interrupted_review
from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter
from loopx.chat import event_cache
from loopx.control_plane.effect_runtime import EffectRuntimeResponseAmbiguous
from loopx.control_plane.turn_driver import executor
from loopx.control_plane.turn_driver.journal_store import load_turn_journal, turn_journal_path
from test_managed_replan_refresh import _decision, _due_review, cli, steward as steward_fixture

steward = steward_fixture


def _automatic_review(steward, tmp_path, monkeypatch, provider, *, corrections=0, missing_proof=False):
    store, runtime, *_ = steward
    service, sid, owner, _ = _due_review(steward, tmp_path, monkeypatch, provider)
    agent, goal = owner["agent_id"], owner["goal_id"]
    followup = cli(
        runtime, "todo", "add", "--goal-id", goal, "--role", "agent", "--text", "Check the follow-up.",
        "--claimed-by", agent, "--action-kind", "validate", "--execute",
    )["todo_id"]
    service.configure_continuation(sid, agent_id=agent, continue_goal=True)
    actor = service._request(sid, agent, "preview")["actor"]
    send = CodexAppServerAdapter.start_native_task_turn
    calls, decision = [], {}

    def answer(adapter, prompt, sink, policy, **kwargs):
        calls.append(policy["type"])
        if missing_proof and len(calls) > corrections:
            kwargs.pop("on_task_completed", None)
        send(adapter, prompt, sink, policy, **kwargs)
        # Only format corrections reuse a reply. A fresh review must read its own evidence.
        if len(calls) == 1 or len(calls) > 1 + corrections:
            decision.clear()
            data = prompt.split("Steward governance replan context (data):\n", 1)[1]
            decision.update(_decision(json.JSONDecoder().raw_decode(data)[0]))
        vision = json.loads(decision["agent_vision_json"])
        vision.setdefault("todo_delta", []).append(f"retain:{followup}")
        if len(calls) <= corrections:
            vision["stride_decision"]["explore_review"] = {
                "revision": "a" * 45, "disposition": "deferred", "considered_refs": [], "reason": "Check later.",
            }
        return {"message": json.dumps({**decision, "agent_vision_json": json.dumps(vision)})}

    monkeypatch.setattr(CodexAppServerAdapter, "start_native_task_turn", answer)
    return service, sid, actor, calls


def _change_registry_before_write(patch, runtime, goal, *, pending=False):
    from loopx.authority import register_authority_source
    from loopx.control_plane.goals.first_party_host_admission import FirstPartyHostGoalAdmission

    lifetime = FirstPartyHostGoalAdmission.running_lifetime

    def publish_material(admission, *, operation):
        if operation == "turn_settlement_prepare":
            register_authority_source(
                registry_path=runtime.registry_path, goal_id=goal, source_id="candidate", source_ref=None,
                source_kind="doc", role="proposed_design", freshness="current", owner_status="proposed",
                gate_status="owner_review_pending" if pending else "registered", boundary="private_redacted", revision="1",
                conflict_rule=None, topic="draft", dry_run=False,
            )
        return lifetime(admission, operation=operation)

    patch.setattr(FirstPartyHostGoalAdmission, "running_lifetime", publish_material)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_new_pending_document_does_not_interrupt_review(steward, tmp_path, monkeypatch, provider):
    from test_native_steward_private import finish

    _, runtime, *_ = steward
    service, sid, actor, calls = _automatic_review(steward, tmp_path, monkeypatch, provider)
    _change_registry_before_write(monkeypatch, runtime, actor["goal_id"], pending=True)
    result = finish(runtime, continuation.advance_idle_session(service, actor))["response"]["native_loopx"]
    assert '"candidate"' in runtime.registry_path.read_text()
    assert calls == ["readOnly"] and result["status"] == "committed" and result["quota_slot_spend_count"] == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("pending", [True, False])
def test_registry_change_after_selection_preserves_original_answer(steward, tmp_path, monkeypatch, provider, pending):
    from loopx.capabilities.native_chat import managed_progress as progress
    from loopx.capabilities.native_chat.managed_retry import choice_operation
    from test_managed_displaced_progress import _active, _add_sibling, _select_task
    from test_managed_progress_recovery import _managed_progress
    from test_native_steward_private import finish

    store, runtime, *_ = steward
    service, sid, actor, tid, capture = _managed_progress(steward, tmp_path, monkeypatch, provider)
    root, goal = runtime.coordination_runtime_root, actor["goal_id"]
    sibling = _add_sibling(runtime, actor)
    choices = _active(service, actor)
    calls = _select_task(monkeypatch, tid)
    with monkeypatch.context() as patch:
        _change_registry_before_write(patch, runtime, goal, pending=pending)
        accepted, created = service.submit(sid, agent_id=actor["agent_id"], operation_id=choice_operation(choices),
                                           _automatic=True, _advancement_choices=choices)
        assert created
        turn = finish(runtime, accepted)
    outcome, request = turn["response"]["native_loopx"], turn["loopx_request"]
    assert outcome["agent_selection"]["todo_id"] == tid
    if pending:
        assert '"candidate"' in runtime.registry_path.read_text()
        assert calls == ["readOnly", "workspaceWrite"]
        assert outcome["status"] == "committed" and outcome["quota_slot_spend_count"] == 1
        assert not progress.settle_idle_progress(service, request["actor"])
        return
    failure = outcome
    assert failure["error_code"] == "stale_goal_authority"
    facts = progress._settlement_facts(service, turn, failure, root)
    assert facts["lease"]["status"] == "released" and facts["writeback_attempt"] is None
    for key, patch in (("failure", {"agent_selection": {"host_invoked": True, "todo_id": sibling}}),
                       ("lease", {"lease_epoch": facts["lease"]["lease_epoch"] + 1}),
                       ("todo", {"content_revision": "sha256:" + "0" * 64}),
                       ("observed_effects", {"recorded": True}), ("failure", {"replayed": False})):
        altered = {**facts, key: {**facts[key], **patch}}
        assert not service.admit(request, progress_settlement=altered)["resume_progress"]
    saved = capture.read_bytes()
    assert progress.settle_idle_progress(service, request["actor"])
    assert not progress.settle_idle_progress(service, request["actor"])
    result = progress.recovered_progress(store, turn)
    assert result and result["receipt"]["lineage"]["todo_id"] == tid
    assert result["resume_turn_key"] == failure["resume_turn_key"]
    assert calls == ["readOnly", "workspaceWrite"] and capture.read_bytes() == saved
    index = root / "goals" / goal / "runs" / "index.jsonl"
    rows = [r for r in map(json.loads, index.read_text().splitlines()) if r.get("settlement_identity") == facts["identity"]]
    assert len(rows) == 2 and rows[-1]["classification"] == "quota_slot_spent"


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("error,corrections", [
    ("lock_acquire_timeout", 0), ("stale_goal_authority", 0), ("stale_goal_authority", 1),
])
@pytest.mark.parametrize("changed", [False, True])
def test_interrupted_review_finishes_original_write_once(
    steward, tmp_path, monkeypatch, provider, error, corrections, changed,
):
    from loopx.capabilities.native_chat.managed_route import _reviewed_work
    from loopx.capabilities.native_chat import managed_progress as progress
    from loopx.cli_commands import turn_run_once
    from loopx.file_lock import exclusive_file_lock
    from test_native_steward_private import finish

    store, runtime, *_ = steward
    service, sid, actor, calls = _automatic_review(steward, tmp_path, monkeypatch, provider, corrections=corrections)
    root, goal = runtime.coordination_runtime_root, actor["goal_id"]
    index = root / "goals" / goal / "runs" / "index.jsonl"
    refresh = turn_run_once.refresh_turn_candidate

    def contend(result, **kwargs):
        if kwargs["dry_run"]:
            return refresh(result, **kwargs)
        with exclusive_file_lock(index, operation="peer"), exclusive_file_lock(index, operation="write", timeout_seconds=0):
            pytest.fail("concurrent writer admitted")

    with monkeypatch.context() as patch:
        if error == "lock_acquire_timeout":
            patch.setattr(turn_run_once, "refresh_turn_candidate", contend)
        else:
            _change_registry_before_write(patch, runtime, goal)
        turn = finish(runtime, continuation.advance_idle_session(service, actor))
    failure = turn["response"]["native_loopx"]
    assert failure["error_code"] == error
    path = turn_journal_path(root, goal_id=goal, turn_key=failure["resume_turn_key"])
    original = load_turn_journal(path)
    assert original["task_validation"]["ok"] and original["status"] == "in_progress"
    if changed:
        due = cli(runtime, "todo", "add", "--goal-id", goal, "--role", "agent", "--text", "Review a new dependency.",
                  "--claimed-by", actor["agent_id"], "--action-kind", "validate", "--status", "deferred",
                  "--resume-when", "resume_at:2000-01-01T00:00:00Z", "--execute")["todo_id"]
    guard = continuation.check_continuation(service, actor, (), session=store.load_session(sid))[1]
    packet = guard["replan_action_packet"]
    facts = progress._settlement_facts(service, turn, failure, root, review=packet)
    assert (facts["writeback_attempt"] is None) == (error == "stale_goal_authority")
    if changed:
        assert facts["current_context"] != facts["context"] and facts["current_obligation"] == facts["obligation"]
        assert not service.admit(turn["loopx_request"], progress_settlement=facts)["resume_progress"]
        from loopx.capabilities.native_chat.managed_retry import _journal_observation
        from loopx.control_plane.turn_driver.loop_controller import ScheduledTurnCheck, scheduled_turn_followups

        proof = _journal_observation(runtime, actor, turn, failure, review=True)
        checks = [ScheduledTurnCheck(failure, review_observation={**proof, **change}) for change in (
            {"pending_writeback": False}, {"observed_effects": {**proof["observed_effects"], "recorded": True}},
            {"cited": facts["current_context"]}, {"request_instance": "other"}, {"host_failure": {}},
            {"journal_result_kind": "wait"}, {"route": {**proof["route"], "selected_todo": {}}},
        )]
        checks.append(ScheduledTurnCheck({**failure, "effects": {**failure["effects"], "quota_spent": True}},
                                         review_observation=proof))
        assert not any(scheduled_turn_followups(guard, checks, actor=actor, obligation=facts["obligation"], wait_count=1))
        updated = finish(runtime, continuation.advance_idle_session(service, actor))
        answer = updated["response"]["native_loopx"]
        assert answer["ok"] and updated["client_turn_id"] == turn["client_turn_id"] + ".review.1"
        assert calls == ["readOnly"] * (2 + corrections) and load_turn_journal(path) == original
        assert due in _reviewed_work(runtime, actor, updated)
        rows = [r for r in map(json.loads, index.read_text().splitlines())
                if (r.get("settlement_identity") or {}).get("replan_obligation_id") == facts["obligation"]]
        assert len(rows) == 2 and rows[-1]["classification"] == "quota_slot_spent"
        assert all(r["settlement_identity"] != facts["identity"] for r in rows)
        return
    assert not _reviewed_work(runtime, actor, turn)
    if error == "stale_goal_authority":
        for change in ({"effects": {**failure["effects"], "quota_spent": True}}, {"replayed": False},
                       {"turn_start_capability_hook_dispatch": None}, {"agent_selection": {}}):
            altered = {**facts, "failure": {**facts["failure"], **change}}
            assert not service.admit(turn["loopx_request"], progress_settlement=altered)["resume_progress"]
    for change in ({"current_context": "stale"}, {"current_obligation": "different"}, {"pending_writeback": False},
                   {"writeback_attempt": {"status": "prepared", "effect_ref": "other"}},
                   {"inspection": {**facts["inspection"], "recorded_effects": {}}},
                   {"failure": {**facts["failure"], "error_code": "goal_stopped"}},
                   {"observed_effects": {**facts["observed_effects"], "recorded": True}},
                   {"observed_effects": {}}, {"later": []}):
        assert not service.admit(turn["loopx_request"], progress_settlement={**facts, **change})["resume_progress"]
    assert continuation.advance_idle_session(service, actor) is None
    saved = load_turn_journal(path)
    assert saved["status"] == "committed" and saved["scheduler"]["completed"]
    assert saved["host_result"] == original["host_result"] and saved["host_attempt_count"] == 1
    assert not settle_interrupted_review(service, actor, packet, restarted=False)
    assert calls == ["readOnly"] * (1 + corrections)
    identity = original["plan"]["transaction"]["settlement_plan"]["identity"]
    rows = [r for r in map(json.loads, index.read_text().splitlines()) if r.get("settlement_identity") == identity]
    assert len(rows) == 2 and rows[-1]["classification"] == "quota_slot_spent"
    retained, = saved["host_result"]["agent_vision"]["todo_delta"]
    assert _reviewed_work(runtime, actor, turn) == {retained.removeprefix("retain:")}


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("corrections,missing_proof", [(0, False), (1, False), (3, False), (1, True)])
def test_restart_finishes_original_review_only_with_matching_invocation(
    steward, tmp_path, monkeypatch, provider, corrections, missing_proof,
):
    store, runtime, *_ = steward
    service, sid, actor, calls = _automatic_review(
        steward, tmp_path, monkeypatch, provider, corrections=corrections, missing_proof=missing_proof,
    )
    agent, goal = actor["agent_id"], actor["goal_id"]

    def interrupt(*args, **kwargs):
        raise RuntimeError("Worker exited before validation")

    append = store.append_event

    def simulate_restart(session, tid, *, kind, **kwargs):
        # A dead worker cannot publish the exception handler's synthetic failure receipt.
        if kind == "native_loopx.result":
            runtime._fail_turn(session, tid, "server_restarted", "Worker exited", status="failed")
            raise RuntimeError("Worker stopped")
        return append(session, tid, kind=kind, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(executor, "_task_validation_stage", interrupt)
        patch.setattr(store, "append_event", simulate_restart)
        turn = continuation.advance_idle_session(service, actor)
        tid = turn["turn_id"]
        assert runtime.wait_for_turn(session_id=sid, turn_id=tid, timeout_sec=60)["error_code"] == "server_restarted"
    marker = store.native_result(sid, tid)
    assert calls == ["readOnly"] * (1 + corrections)
    if missing_proof:
        assert not marker
        assert continuation.advance_idle_session(service, actor) is None
        assert not store.native_result(sid, tid) and calls == ["readOnly"] * (1 + corrections)
        return
    assert marker["upstream_turn_id"] == store.load_turn(sid, tid)["upstream_turn_id"]
    path = turn_journal_path(runtime.coordination_runtime_root, goal_id=goal, turn_key=marker["turn_key"])
    original = load_turn_journal(path)
    assert set(marker) == {"session_id", "turn_id", "upstream_thread_id", "upstream_turn_id", "turn_key"}
    link = store._session_dir(sid) / "native-results" / "alias.json"
    link.symlink_to(tid + ".json")
    assert not store.native_result(sid, "alias")
    assert original["status"] == "in_progress"
    admit = service.admit
    observed = []

    def capture(req, **kwargs):
        if facts := kwargs.get("progress_settlement"):
            observed.append(facts)
        return admit(req, **kwargs)

    monkeypatch.setattr(service, "admit", capture)
    with monkeypatch.context() as patch:
        patch.setattr(store, "native_result", lambda *_: {**marker, "upstream_thread_id": "different"})
        assert continuation.advance_idle_session(service, actor) is None
        assert load_turn_journal(path) == original
    stale = observed[0]
    request = store.load_turn(sid, tid)["loopx_request"]
    for changed in ({"current_context": "stale"}, {"current_obligation": "different"},
                    {"journal": {**stale["journal"], "host_attempt_count": 2}},
                    {"prior": {**stale["prior"], "error_code": "resume_failed"}},
                    {"prior": {**stale["prior"], "interrupt_requested": True}},
                    {"invocation": {**marker, "upstream_turn_id": "other"}}):
        facts = {**stale, "invocation": marker, **changed}
        assert not admit(request, progress_settlement=facts)["resume_progress"]
    transact = event_cache.chat_store_transact
    lost = []

    def lose_first_result_ack(root, op, params, **kwargs):
        response = transact(root, op, params, **kwargs)
        if op == "event.append_batch" and params["turn_id"] == tid:
            for event in params["events"]:
                if event["kind"] == "native_loopx.result":
                    lost.append(event["_append_id"])
                    if len(lost) == 1:
                        raise EffectRuntimeResponseAmbiguous("chat.store.transact", timeout=10)
        return response

    with monkeypatch.context() as patch:
        patch.setattr(event_cache, "chat_store_transact", lose_first_result_ack)
        assert continuation.advance_idle_session(service, actor) is None
    assert lost and len(set(lost)) == 1
    assert service.inspect(sid, agent_id=agent)["continuation"]["state"] == "checking"
    result = load_turn_journal(path)
    assert result["status"] == "committed" and result["result_kind"] == "replan_required"
    events = store.recovery_events(sid, tid)
    receipt, = [event["payload"] for event in events if event["kind"] == "native_loopx.result"]
    assert receipt["quota_slot_spend_count"] == 1 and receipt["effects"]["quota_spent"]
    assert not receipt["effects"]["host_invoked"]
    facts = observed[-1]
    assert result["receipt"]["turn_key"] == marker["turn_key"]
    assert observed[0]["invocation"]["upstream_thread_id"] == "different"
    packet = {"obligation_id": facts["obligation"], "stride_control": {"reference_context_id": facts["context"]}}
    assert not settle_interrupted_review(service, actor, packet)
    assert load_turn_journal(path) == result
    assert result["host_attempt_count"] == 1 and calls == ["readOnly"] * (1 + corrections)


def test_lost_ack_requires_one_matching_committed_result():
    from unittest.mock import Mock

    from loopx.capabilities.native_chat.steward_turn_common import append_native_result

    result = {"ok": True, "status": "committed", "resume_turn_key": "original"}
    for rows in ([], [result, result], [{**result, "resume_turn_key": "different"}]):
        store = Mock()
        store.append_event.side_effect = EffectRuntimeResponseAmbiguous("chat.store.transact", timeout=10)
        store.events_after.return_value = [{"kind": "native_loopx.result", "payload": row} for row in rows]
        with pytest.raises(EffectRuntimeResponseAmbiguous):
            append_native_result(store, "session", "turn", result)
        store.append_event.assert_called_once()
        store.events_after.assert_called_once_with("session", "turn", None)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("review", [False, True])
def test_automatic_settlement_before_debit_prepare(steward, tmp_path, monkeypatch, provider, review):
    from loopx.capabilities.native_chat import managed_progress as progress, steward_commands as commands
    from loopx.control_plane.goals.first_party_host_admission import (
        FirstPartyHostGoalAdmission, FirstPartyHostRuntimeRejected,
    )
    from test_managed_progress_recovery import _managed_progress
    from test_native_steward_private import finish

    store, runtime, *_ = steward
    if review:
        service, sid, actor, calls = _automatic_review(steward, tmp_path, monkeypatch, provider)
    else:
        service, sid, actor, tid, capture = _managed_progress(steward, tmp_path, monkeypatch, provider)
    lifetime = FirstPartyHostGoalAdmission.running_lifetime
    prepares = []

    def unavailable(admission, *, operation):
        if operation == "turn_settlement_prepare":
            prepares.append(operation)
            if len(prepares) == 2:
                raise FirstPartyHostRuntimeRejected("goal_authority_unavailable")
        return lifetime(admission, operation=operation)

    with monkeypatch.context() as patch:
        patch.setattr(FirstPartyHostGoalAdmission, "running_lifetime", unavailable)
        accepted = continuation.advance_idle_session(service, actor) if review else service.submit(
            sid, agent_id=actor["agent_id"], operation_id="pre-debit", todo_id=tid, _automatic=True,
        )[0]
        turn = finish(runtime, accepted)
    failure = turn["response"]["native_loopx"]
    assert failure["error_code"] == "goal_authority_unavailable"
    assert failure["journal_observation"]["recorded_effects"]["quota_spent"] is False
    _, root = commands.native_goal_source(runtime, actor["goal_id"])
    request = turn["loopx_request"]
    actor = request["actor"]
    facts = progress._settlement_facts(service, turn, failure, root)
    assert service.admit(request, progress_settlement=facts)["resume_progress"]
    assert facts["attempt"] is None and facts["pending_spend"] and facts["writeback_confirmed"]
    for change in ({"attempt": {"status": "prepared"}}, {"pending_spend": False}, {"writeback_confirmed": False},
                   {"spend_run": {"classification": "quota_slot_spent"}}, {"later": []},
                   {"prior": {**facts["prior"], "_automatic_continuation": False}},
                   {"failure": {**facts["failure"], "effects": {**failure["effects"], "quota_spent": None}}},
                   {"inspection": {**facts["inspection"], "recorded_effects": {}}}):
        assert not service.admit(request, progress_settlement={**facts, **change})["resume_progress"]
    saved = None if review else capture.read_bytes()
    assert progress.settle_idle_progress(service, actor)
    assert not progress.settle_idle_progress(service, actor)
    journal = load_turn_journal(turn_journal_path(root, goal_id=actor["goal_id"], turn_key=failure["resume_turn_key"]))
    assert journal["status"] == "committed" and journal["host_attempt_count"] == 1
    if review:
        from loopx.capabilities.native_chat.managed_route import _reviewed_work
        assert calls == ["readOnly"]
        retained, = journal["host_result"]["agent_vision"]["todo_delta"]
        assert _reviewed_work(runtime, actor, turn) == {retained.removeprefix("retain:")}
    else:
        assert capture.read_bytes() == saved
        recovered = progress.recovered_progress(store, turn)
        assert recovered and recovered["resume_turn_key"] == failure["resume_turn_key"]
    index = root / "goals" / actor["goal_id"] / "runs" / "index.jsonl"
    rows = [r for r in map(json.loads, index.read_text().splitlines()) if r.get("settlement_identity") == facts["identity"]]
    assert len(rows) == 2 and rows[-1]["classification"] == "quota_slot_spent"
