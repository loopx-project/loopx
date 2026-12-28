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
        if len(calls) == 1:
            data = prompt.split("Steward governance replan context (data):\n", 1)[1]
            decision.update(_decision(json.JSONDecoder().raw_decode(data)[0]))
        vision = json.loads(decision["agent_vision_json"])
        vision["todo_delta"] = [f"retain:{followup}"]
        if len(calls) <= corrections:
            vision["stride_decision"]["explore_review"] = {
                "revision": "a" * 45, "disposition": "deferred", "considered_refs": [], "reason": "Check later.",
            }
        return {"message": json.dumps({**decision, "agent_vision_json": json.dumps(vision)})}

    monkeypatch.setattr(CodexAppServerAdapter, "start_native_task_turn", answer)
    return service, sid, actor, calls


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("error,corrections", [
    ("lock_acquire_timeout", 0), ("stale_goal_authority", 0), ("stale_goal_authority", 1),
])
def test_interrupted_review_finishes_original_write_once(steward, tmp_path, monkeypatch, provider, error, corrections):
    from loopx.authority import register_authority_source
    from loopx.capabilities.native_chat.managed_route import _reviewed_work
    from loopx.control_plane.goals.first_party_host_admission import FirstPartyHostGoalAdmission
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

    lifetime = FirstPartyHostGoalAdmission.running_lifetime

    def publish_material(admission, *, operation):
        if operation == "turn_settlement_prepare":
            register_authority_source(
                registry_path=runtime.registry_path, goal_id=goal, source_id="candidate", source_ref=None,
                source_kind="doc", role="proposed_design", freshness="current", owner_status="proposed",
                gate_status="owner_review_pending", boundary="private_redacted", revision="1",
                conflict_rule=None, topic="draft", dry_run=False,
            )
        return lifetime(admission, operation=operation)

    with monkeypatch.context() as patch:
        if error == "lock_acquire_timeout":
            patch.setattr(turn_run_once, "refresh_turn_candidate", contend)
        else:
            patch.setattr(FirstPartyHostGoalAdmission, "running_lifetime", publish_material)
        turn = finish(runtime, continuation.advance_idle_session(service, actor))
    failure = turn["response"]["native_loopx"]
    assert failure["error_code"] == error
    path = turn_journal_path(root, goal_id=goal, turn_key=failure["resume_turn_key"])
    original = load_turn_journal(path)
    assert original["task_validation"]["ok"] and original["status"] == "in_progress"
    guard = continuation.check_continuation(service, actor, (), session=store.load_session(sid))[1]
    packet = guard["replan_action_packet"]
    facts = progress._settlement_facts(service, turn, failure, root, review=packet)
    assert (facts["writeback_attempt"] is None) == (error == "stale_goal_authority")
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
