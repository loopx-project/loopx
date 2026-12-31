"""A busy quota index must not replay the work or create an unbounded retry."""
import json

import pytest

from loopx.capabilities.native_chat import managed_goal_continuation as continuation
from loopx.capabilities.native_chat import managed_progress, steward_commands
from loopx.control_plane.goals.source_session_registry_state import guard_path
from loopx.control_plane.quota import slot_accounting
from loopx.file_lock import exclusive_file_lock, exclusive_mutation_file_lock
from test_managed_progress_recovery import _managed_progress
from test_native_steward_private import finish, steward as steward_fixture

steward = steward_fixture


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("contention", ["once", "persistent", "mutation", "mutation_local", "after_commit", "other_lock", "publication", "publication_busy", "publication_race"])
def test_automatic_task_rechecks_only_an_unspent_original(steward, tmp_path, monkeypatch, provider, contention):
    service, sid, actor, tid, _ = _managed_progress(steward, tmp_path, monkeypatch, provider, checkpoint=True)
    _, runtime, *_ = steward
    actor = service._request(sid, actor["agent_id"], "preview")["actor"]
    registry, root = steward_commands.native_goal_source(runtime, actor["goal_id"])
    index = root / "goals" / actor["goal_id"] / "runs" / "index.jsonl"
    record = slot_accounting.record_quota_slot_spend_from_preview
    attempts = []

    mutation = contention in {"mutation", "mutation_local"}
    if contention == "mutation_local":
        from loopx.capabilities import turn_start

        attach = turn_start.attach_turn_start_effects

        def attach_local(payload, dispatch):
            if payload.get("error_code") != "mutation_lock_timeout":
                return attach(payload, dispatch)
            row = {"local_private_state_mutated": True, "external_writes_performed": False}
            attach(payload, {**dispatch, "registered_count": dispatch["registered_count"] + 1,
                             "results": [*dispatch["results"], row]})

        monkeypatch.setattr(turn_start, "attach_turn_start_effects", attach_local)

    def contend(preview, status, **kwargs):
        attempts.append(preview["effect_ref"])
        if contention in {"publication", "publication_busy", "publication_race"}:
            if len(attempts) <= (2 if contention != "publication" else 1):
                with exclusive_mutation_file_lock(guard_path(registry, actor["goal_id"]), operation="peer"):
                    return record(preview, status, **kwargs)
            if contention == "publication_race" and len(attempts) <= 6:
                from test_native_steward_turn_host import cli

                with monkeypatch.context() as patch:
                    patch.setattr(slot_accounting, "record_quota_slot_spend_from_preview", record)
                    assert cli(runtime, "quota", "spend-slot", "--execute", "--source", "controller",
                               "--goal-id", actor["goal_id"], "--agent-id", actor["agent_id"])["appended"]
            return record(preview, status, **kwargs)
        if mutation and len(attempts) == 1:
            from loopx.control_plane.effect_runtime import EffectRuntimeLockTimeout
            raise EffectRuntimeLockTimeout("busy", diagnostic_code="mutation_lock_timeout")
        if contention == "after_commit":
            record(preview, status, **kwargs)
        if len(attempts) == 1 or contention == "persistent":
            operation = "other" if contention == "other_lock" else "quota_spend_commit"
            with exclusive_file_lock(index, operation="peer"):
                with exclusive_file_lock(index, operation=operation, timeout_seconds=0):
                    pytest.fail("the peer still holds the run index")
        return record(preview, status, **kwargs)

    monkeypatch.setattr(slot_accounting, "record_quota_slot_spend_from_preview", contend)
    turn = finish(runtime, continuation.advance_idle_session(service, actor))
    result = turn["response"]["native_loopx"]
    rows = [json.loads(line) for line in index.read_text().splitlines()]
    work = [row for row in rows if row.get("todo_id") == tid and row.get("settlement_identity")
            and row["classification"] != "quota_slot_spent"]
    assert len(work) == 1
    identity = work[0]["settlement_identity"]
    ref = identity["effect_id"] + "#quota_spend"
    assert attempts == [ref] * (2 if contention in {"once", "persistent", "publication", "publication_busy", "publication_race"} else 1)
    charges = [row for row in rows if row.get("effect_ref") == ref]
    assert [row["settlement_identity"] for row in charges] == (
        [identity] if contention in {"once", "after_commit", "publication"} else [])
    journal = managed_progress.load_turn_journal(managed_progress.turn_journal_path(
        root, goal_id=actor["goal_id"], turn_key=result["resume_turn_key"],
    ))
    assert journal["host_attempt_count"] == 1 and journal["writeback"]["appended"]
    if contention in {"once", "publication"}:
        assert result["status"] == "committed" and result["result_kind"] == "validated_progress"
        assert result["quota_slot_spend_count"] == 1 and result["scheduler"]["completed"]
    else:
        assert result["error_code"] == ("mutation_lock_timeout" if mutation else "lock_acquire_timeout")

    if contention == "publication_race":
        for expected in (4, 6):
            assert managed_progress.settle_idle_progress(service, actor)
            assert len(attempts) == expected
            facts = managed_progress._settlement_facts(service, turn, result, root)
            assert facts["pending_spend"] and facts["spend_refusal"]["error_code"] == "index_digest_conflict"
            for change in (
                {"failure": {**facts["failure"], "error_code": None}},
                {"journal_receipt": {**facts["journal_receipt"], "lineage": {"todo_id": "other"}}},
                {"inspection": {**facts["inspection"], "last_recovery": None}},
                {"spend_refusal": {**facts["spend_refusal"], "error_code": "quota_exhausted"}},
                {"pending_spend": False}, {"writeback_confirmed": False}, {"later": []},
            ):
                assert not service.admit(turn["loopx_request"], progress_settlement={**facts, **change})["resume_progress"]
    if contention == "mutation_local":
        facts = managed_progress._settlement_facts(service, turn, result, root)
        failure = facts["failure"]
        dispatch = failure["turn_start_capability_hook_dispatch"]
        assert failure["effects"]["state_written"] is True

        def admitted(**changes):
            evidence = {**facts, "failure": {**failure, **changes}}
            return service.admit(turn["loopx_request"], progress_settlement=evidence)["resume_progress"]

        assert admitted()
        for invalid in (None, {**dispatch, "uncertain_local_effects": True},
                        {**dispatch, "results": [{"local_private_state_mutated": True, "external_writes_performed": True}]},
                        {**dispatch, "results": [{"local_private_state_mutated": True}]}):
            assert not admitted(turn_start_capability_hook_dispatch=invalid)
        for change in ({"state_written": None}, {"quota_spent": True}, {"host_invoked": True}):
            assert not admitted(effects={**failure["effects"], **change})
    if mutation or contention in {"publication_busy", "publication_race"}:
        assert managed_progress.settle_idle_progress(service, actor)
        assert not managed_progress.settle_idle_progress(service, actor)
        assert managed_progress.recovered_progress(service.store, turn, controller=runtime)
        rows = [json.loads(line) for line in index.read_text().splitlines()]
        assert [row["settlement_identity"] for row in rows if row.get("effect_ref") == ref] == [identity]
        expected = {"publication_race": 7, "publication_busy": 3}.get(contention, 2)
        assert attempts == [ref] * expected
        assert [row for row in rows if row.get("settlement_identity") == identity
                and row["classification"] != "quota_slot_spent"] == work


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_quota_resume_only_the_original_automatic_debit(steward, tmp_path, monkeypatch, provider):
    service, sid, actor, tid, capture = _managed_progress(steward, tmp_path, monkeypatch, provider, checkpoint=True)
    store, runtime, *_ = steward
    actor = service._request(sid, actor["agent_id"], "preview")["actor"]
    _, root = steward_commands.native_goal_source(runtime, actor["goal_id"])

    def interrupted(*args, **kwargs):
        raise ValueError("unspecified interruption")

    with monkeypatch.context() as patch:
        patch.setattr(slot_accounting, "record_quota_slot_spend_from_preview", interrupted)
        turn = finish(runtime, continuation.advance_idle_session(service, actor))
    request = turn["loopx_request"]
    result = turn["response"]["native_loopx"]
    saved = capture.read_bytes()
    assert not result["ok"] and "error_code" not in result
    facts = managed_progress._settlement_facts(service, turn, result, root)
    assert facts["pending_spend"] and not managed_progress.settle_idle_progress(service, actor)
    _, guard = continuation.check_continuation(service, actor, (), session=store.load_session(sid))
    debt = guard["unsettled_host_turn_recovery"]

    def admitted(recovery, **changes):
        evidence = {**facts, "unsettled_host_turn_recovery": recovery, **changes}
        return service.admit(request, progress_settlement=evidence)["resume_progress"]

    assert admitted(debt)
    for key in ("resume_turn_instance_id", "prior_turn_instance_id", "binding_id", "settlement_effect_id",
                "repair", "state", "binding_kind", "reason_code", "schema_version"):
        assert not admitted({**debt, key: "other"}), key
    assert not admitted({**debt, "missing_receipts": ["durable_writeback_receipt", "quota_spend_receipt"]})
    assert not admitted(debt, pending_spend=False)
    assert not admitted(debt, prior={**facts["prior"], "_automatic_continuation": False})
    assert not admitted(debt, inspection={**facts["inspection"], "last_recovery": {}})
    assert not admitted(debt, failure={**facts["failure"], "error_code": "runtime_error"})

    with exclusive_mutation_file_lock(store.turn_execution_lock_path(sid, turn["turn_id"]), timeout_seconds=0):
        assert continuation.advance_idle_session(service, actor) is None
        assert not managed_progress.recovered_progress(store, turn, controller=runtime)
    assert continuation.advance_idle_session(service, actor) is None
    assert managed_progress.recovered_progress(store, turn, controller=runtime)
    assert not managed_progress.settle_idle_progress(service, actor, lookup_debit=True)
    journal = managed_progress.load_turn_journal(managed_progress.turn_journal_path(
        root, goal_id=actor["goal_id"], turn_key=result["resume_turn_key"],
    ))
    assert journal["status"] == "committed" and journal["host_attempt_count"] == 1
    assert saved == capture.read_bytes()
    index = root / "goals" / actor["goal_id"] / "runs" / "index.jsonl"
    rows = [json.loads(line) for line in index.read_text().splitlines()]
    assert [row["classification"] for row in rows if row.get("settlement_identity") == facts["identity"]] == [
        "implementation", "quota_slot_spent"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_task_debit_survives_chat_and_unbound_choice(steward, tmp_path, monkeypatch, provider):
    from datetime import datetime, timezone

    from test_managed_displaced_progress import _add_sibling

    service, sid, actor, tid, capture = _managed_progress(steward, tmp_path, monkeypatch, provider, checkpoint=True)
    store, runtime, *_ = steward
    actor = service._request(sid, actor["agent_id"], "preview")["actor"]
    _, root = steward_commands.native_goal_source(runtime, actor["goal_id"])

    def interrupted(*args, **kwargs):
        raise ValueError("unspecified interruption")

    with monkeypatch.context() as patch:
        patch.setattr(slot_accounting, "record_quota_slot_spend_from_preview", interrupted)
        turn = finish(runtime, continuation.advance_idle_session(service, actor))
    result = turn["response"]["native_loopx"]
    saved = capture.read_bytes()
    assert not result["ok"] and "error_code" not in result
    _add_sibling(runtime, actor)
    reply, _ = store.create_turn(sid, client_turn_id="question", message="How is the work going?")
    store.update_turn(sid, reply["turn_id"], status="completed", completed_at=datetime.now(timezone.utc).isoformat())
    store.update_session(sid, active_turn_id=None)
    store.append_message(sid, role="agent", origin="web", turn_id=reply["turn_id"], text="I checked.")
    _, guard = continuation.check_continuation(service, actor, (), session=store.load_session(sid))
    assert guard["action_portfolio"]["selection_policy"]["requires_explicit_turn_binding"]
    assert not guard.get("unsettled_host_turn_recovery")
    latest = store.previous_reply_turn(sid)
    facts = managed_progress._settlement_facts(service, turn, result, root, later=[latest], lookup_debit=True)
    request = turn["loopx_request"]
    assert service.admit(request, progress_settlement=facts)["resume_progress"]
    row, = facts["later"]
    for change in ({"origin": "native_loopx"}, {"loopx_execution": True}, {"session_id": "another"},
                   {"status": "failed"}, {"delivery": True}, {"created_at": turn["created_at"]}, {"request": {}}):
        evidence = {**facts, "later": [{**row, **change}]}
        assert not service.admit(request, progress_settlement=evidence)["resume_progress"], change
    assert continuation.advance_idle_session(service, actor) is None
    assert managed_progress.recovered_progress(store, turn, controller=runtime)
    assert not managed_progress.settle_idle_progress(service, actor, lookup_debit=True)
    assert store.previous_reply_turn(sid) == latest
    assert saved == capture.read_bytes()
    journal = managed_progress.load_turn_journal(managed_progress.turn_journal_path(
        root, goal_id=actor["goal_id"], turn_key=result["resume_turn_key"],
    ))
    assert journal["status"] == "committed" and journal["host_attempt_count"] == 1
    identity = journal["plan"]["transaction"]["settlement_plan"]["identity"]
    index = root / "goals" / actor["goal_id"] / "runs" / "index.jsonl"
    rows = [json.loads(line) for line in index.read_text().splitlines()]
    assert [row["classification"] for row in rows if row.get("settlement_identity") == identity] == [
        "implementation", "quota_slot_spent"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("collision", ["once", "persistent", "after_commit"])
def test_review_debit_rechecks_the_original_obligation(steward, tmp_path, monkeypatch, provider, collision):
    from loopx.capabilities.native_chat import steward_turn_execution
    from test_managed_replan_refresh import _decision, _due_review, _review_prompt
    from test_native_steward_turn_host import cli

    _, runtime, *_ = steward
    service, sid, owner, capture = _due_review(steward, tmp_path, monkeypatch, provider)
    cli(runtime, "todo", "add", "--goal-id", owner["goal_id"], "--role", "agent",
        "--text", "Check the follow-up.", "--claimed-by", owner["agent_id"], "--action-kind", "validate", "--execute")
    service.configure_continuation(sid, agent_id=owner["agent_id"], continue_goal=True)
    actor = service._request(sid, owner["agent_id"], "preview")["actor"]
    registry, root = steward_commands.native_goal_source(runtime, actor["goal_id"])
    finalize = steward_turn_execution._finalize_candidate_and_build_result
    record = slot_accounting.record_quota_slot_spend_from_preview
    attempts = []

    def review(host, **kwargs):
        prompt = _review_prompt(capture).split("Steward governance replan context (data):\n", 1)[1]
        reply = _decision(json.JSONDecoder().raw_decode(prompt)[0])
        return finalize(host, **{**kwargs, "response": {"message": json.dumps(reply)}})

    def contend(preview, status, **kwargs):
        attempts.append(preview["effect_ref"])
        if collision == "after_commit":
            record(preview, status, **kwargs)
        if collision == "persistent" or len(attempts) == 1:
            with exclusive_mutation_file_lock(guard_path(registry, actor["goal_id"]), operation="peer"):
                return record(preview, status, **kwargs)
        return record(preview, status, **kwargs)

    monkeypatch.setattr(steward_turn_execution, "_finalize_candidate_and_build_result", review)
    monkeypatch.setattr(slot_accounting, "record_quota_slot_spend_from_preview", contend)
    turn = finish(runtime, continuation.advance_idle_session(service, actor))
    result = turn["response"]["native_loopx"]
    journal = managed_progress.load_turn_journal(managed_progress.turn_journal_path(
        root, goal_id=actor["goal_id"], turn_key=result["resume_turn_key"],
    ))
    identity = journal["plan"]["transaction"]["settlement_plan"]["identity"]
    assert identity["binding_kind"] == "autonomous_replan" and not identity.get("todo_id")
    assert journal["host_attempt_count"] == 1 and journal["writeback"]["appended"]
    assert attempts == [identity["effect_id"] + "#quota_spend"] * (1 if collision == "after_commit" else 2)
    if collision == "once":
        assert result["status"] == "committed" and result["quota_slot_spend_count"] == 1
    else:
        assert result["error_code"] == "lock_acquire_timeout"
    index = root / "goals" / actor["goal_id"] / "runs" / "index.jsonl"
    rows = [r["classification"] for r in map(json.loads, index.read_text().splitlines())
            if r.get("settlement_identity") == identity]
    assert rows == ["periodic_review"] + ([] if collision == "persistent" else ["quota_slot_spent"])
