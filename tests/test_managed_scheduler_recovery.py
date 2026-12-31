"""Contention cannot turn one validated delivery into two."""
from contextlib import contextmanager
from copy import deepcopy
import json
from pathlib import Path

import pytest

from loopx.capabilities.native_chat import managed_progress as progress, steward_commands as commands
from loopx.capabilities.native_chat.managed_goal_continuation import advancement_turn_id
from loopx.capabilities.native_chat.managed_retry import choice_operation
from loopx.cli_commands import turn_run_once
from loopx.control_plane.scheduler import scheduler_hint
from loopx.control_plane.todos.quota_selection import StaleCanonicalQuotaSourceError
from loopx.control_plane.turn_driver.loop_controller import ValidatedTurnReceipt
from test_managed_displaced_progress import _active, _add_sibling, _select_task
from test_managed_progress_recovery import _managed_progress, steward as steward_fixture
from test_native_steward_turn_host import cli

steward = steward_fixture


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_paid_turn_does_not_read_next_frontier(steward, tmp_path, monkeypatch, provider):
    service, sid, actor, task, capture = _managed_progress(
        steward, tmp_path, monkeypatch, provider, checkpoint=True,
    )
    _, runtime, *_ = steward
    _, root = commands.native_goal_source(runtime, actor["goal_id"])
    index = root / "goals" / actor["goal_id"] / "runs" / "index.jsonl"
    spend = turn_run_once.spend_quota_slot
    collect = turn_run_once.collect_turn_status_payload
    paid, extra = [], []

    def debit(*args, **kwargs):
        result = spend(*args, **kwargs)
        if result.get("ok"):
            paid.append((capture.read_bytes(), index.read_bytes()))
            cli(runtime, "todo", "add", "--goal-id", actor["goal_id"], "--role", "agent",
                "--text", "Review independent signal.", "--claimed-by", actor["agent_id"],
                "--action-kind", "validate", "--continuation-policy", "same_agent_non_delivery", "--execute")
        return result

    def observe(*args, **kwargs):
        if paid:
            extra.append(True)
        return collect(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(turn_run_once, "spend_quota_slot", debit)
        patch.setattr(turn_run_once, "collect_turn_status_payload", observe)
        turn = _submit_progress(service, runtime, sid, actor, task)
    result = turn["response"]["native_loopx"]
    assert result["ok"] and result["status"] == "committed" and result["quota_slot_spend_count"] == 1
    assert paid == [(capture.read_bytes(), index.read_bytes())]
    assert not extra


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("checkpoint", [True, False])
def test_paid_turn_can_finish_a_legacy_scheduler_interruption(steward, tmp_path, monkeypatch, provider, checkpoint):
    service, sid, actor, task, capture = _managed_progress(
        steward, tmp_path, monkeypatch, provider, checkpoint=checkpoint,
    )
    store, runtime, *_ = steward
    registry, root = commands.native_goal_source(runtime, actor["goal_id"])
    index = root / "goals" / actor["goal_id"] / "runs" / "index.jsonl"
    project = scheduler_hint.turn_execution_phase
    attempts = []

    def interrupted(context):
        # A journal from an older runtime may already carry this failure
        # after exhausting the old post-debit status refresh.
        attempts.append(context)
        if len(attempts) == 1:
            raise StaleCanonicalQuotaSourceError("legacy scheduler snapshot invalidated")
        return project(context)

    monkeypatch.setattr(scheduler_hint, "turn_execution_phase", interrupted)
    choices = None
    if checkpoint:
        # The real automatic choice has no request.todo_id. Only the original
        # selection, not a second pick of the remaining sibling, can settle it.
        sibling = _add_sibling(runtime, actor)
        choices = _active(service, actor)
        assert set(choices) == {task, sibling}
        _select_task(monkeypatch, task)
        operation = choice_operation(choices)
    else:
        row = next(r for r in commands.native_agent_todos(runtime, actor) if r["todo_id"] == task)
        operation = advancement_turn_id(row)
    accepted, created = service.submit(
        sid, agent_id=actor["agent_id"], operation_id=operation, todo_id=None if choices else task,
        _automatic=True, _advancement_choices=choices,
    )
    assert created
    turn = runtime.wait_for_turn(session_id=sid, turn_id=accepted["turn_id"], timeout_sec=60)
    original = turn["response"]["native_loopx"]
    request = turn["loopx_request"]
    actor = request["actor"]
    path = progress.turn_journal_path(root, goal_id=actor["goal_id"], turn_key=original["resume_turn_key"])
    assert len(attempts) == 1
    before = (capture.read_bytes(), index.read_bytes())
    charges = [row for line in index.read_text().splitlines()
               if (row := json.loads(line)).get("classification") == "quota_slot_spent"]
    assert len(charges) == 1
    assert original["ok"] is False and original["error_code"] == StaleCanonicalQuotaSourceError.code
    assert original["journal_observation"]["recovery_decision"]["resume_from"] == "scheduler_apply"
    facts = progress._settlement_facts(service, turn, original, root)
    assert "lease" not in facts and "attempt" not in facts
    if not checkpoint:
        # A paid writeback can still owe a required vision checkpoint.
        assert not service.admit(request, progress_settlement=facts)["resume_progress"]
        assert not progress.settle_idle_progress(service, actor)
        assert progress.load_turn_journal(path)["status"] == "in_progress"
        assert before == (capture.read_bytes(), index.read_bytes())
        return
    assert service.admit(request, progress_settlement=facts)["resume_progress"]
    # Changing a choice key alone leaves the set of revision values intact.
    # Neither that nor a divergent/missing selection can prove this receipt.
    mismatches = []
    for change in ("different", "uninvoked", "missing", "removed", "malformed"):
        bad = deepcopy(turn)
        failed = bad["response"]["native_loopx"]
        source = bad["loopx_request"]
        if change == "different":
            failed["agent_selection"]["todo_id"] = sibling
        elif change == "uninvoked":
            failed["agent_selection"]["host_invoked"] = False
        elif change == "missing":
            del failed["agent_selection"]
        elif change == "removed":
            revisions = source["advancement_choices"]
            revisions["todo_unknown"] = revisions.pop(task)
        else:
            failed["agent_selection"] = None
        invalid = progress._settlement_facts(service, bad, failed, root)
        assert not service.admit(source, progress_settlement=invalid)["resume_progress"]
        mismatches.append(bad)
    with monkeypatch.context() as patch:
        patch.setattr(store, "previous_reply_turn", lambda *_: mismatches[0])
        assert not progress.settle_idle_progress(service, actor)
    assert progress.load_turn_journal(path)["status"] == "in_progress"
    assert len(attempts) == 1 and before == (capture.read_bytes(), index.read_bytes())
    for parent, key, value in (
        ("failure", "error_code", "unrelated"),
        ("failure", "journal_observation", {}),
        ("journal", "scheduler", {"completed": True}),
        ("journal", "effect_attempts", {"quota_spend": {"status": "prepared"}}),
        ("inspection", "recorded_effects", {}),
        ("inspection", "completed_phases", ["host_execute"]),
        ("inspection", "recovery_decision", {"action": "continue", "reinvoke_host": True}),
        ("spend_run", "agent_id", "foreign"),
        ("spend_run", "effect_ref", "foreign#quota_spend"),
        ("identity", "effect_id", "foreign"),
    ):
        invalid = deepcopy(facts)
        invalid[parent][key] = value
        assert not service.admit(request, progress_settlement=invalid)["resume_progress"]
    # The index still matches. Remove the debit artifact after admission:
    # only the locked Quota read can establish whether it still exists.
    debit = Path(charges[0]["json_path"])
    saved = debit.read_bytes()
    debit.unlink()
    try:
        with pytest.raises(ValueError):
            progress._resume(service, turn, facts, registry, root)
        assert not debit.exists() and len(attempts) == 1
        assert progress.load_turn_journal(path)["status"] == "in_progress"
    finally:
        debit.write_bytes(saved)
    assert progress.settle_idle_progress(service, actor)
    result = progress.recovered_progress(store, turn)
    assert result and result["replayed"] and not any(result["effects"].values())
    assert ValidatedTurnReceipt.from_execution(result, interrupted=original).turn_key == original["resume_turn_key"]
    for bad in mismatches:
        assert progress.recovered_progress(store, bad) is None
    # After a restart the Chat index can lag the durable receipt.
    with monkeypatch.context() as patch:
        patch.setattr(store, "events_after", lambda *_: [])
        recovered = progress.recovered_progress(store, turn, controller=runtime)
        for bad in mismatches:
            assert progress.recovered_progress(store, bad, controller=runtime) is None
    assert recovered and recovered["resume_turn_key"] == result["resume_turn_key"]
    assert len(attempts) == 2
    assert store.previous_reply_turn(sid)["response"]["native_loopx"] == original
    assert sum(m["message_id"] == "settled." + turn["turn_id"] for m in store.messages(sid)) == 1
    assert result["status"] == "committed" and result["quota_slot_spend_count"] == 1
    journal = progress.load_turn_journal(path)
    assert journal["host_attempt_count"] == 1 and journal["status"] == "committed"
    assert charges[0]["effect_ref"] == result["receipt"]["settlement_effect_id"] + "#quota_spend"
    assert not progress.settle_idle_progress(service, actor)
    assert before == (capture.read_bytes(), index.read_bytes())


def _submit_progress(service, runtime, sid, actor, task):
    row = next(r for r in commands.native_agent_todos(runtime, actor) if r["todo_id"] == task)
    submitted, created = service.submit(
        sid, agent_id=actor["agent_id"], operation_id=advancement_turn_id(row), todo_id=task, _automatic=True,
    )
    assert created
    return runtime.wait_for_turn(session_id=sid, turn_id=submitted["turn_id"], timeout_sec=60)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("target,conflicts,debit_race", [
    *((name, n, False) for name in ("index", "registry", "maintenance") for n in (1, 2)),
    pytest.param("index", 2, True, id="debit-conflict"),
])
def test_contended_writeback_rechecks_only_the_original_delivery(
    steward, tmp_path, monkeypatch, provider, target, conflicts, debit_race,
):
    from loopx import file_lock
    from loopx.control_plane.quota import execution_preparation

    service, sid, actor, task, capture = _managed_progress(steward, tmp_path, monkeypatch, provider, checkpoint=True)
    store, runtime, *_ = steward
    registry, root = commands.native_goal_source(runtime, actor["goal_id"])
    index = root / "goals" / actor["goal_id"] / "runs" / "index.jsonl"
    acquire = file_lock.exclusive_mutation_file_lock
    contested_path, operation = {
        "index": (index, "refresh-state"),
        "registry": (registry, "refresh-state-registry"),
        "maintenance": (execution_preparation.shadow_maintenance_lock_target(root, actor["goal_id"]),
                        "refresh-state-execution"),
    }[target]
    attempts = []

    @contextmanager
    def compete(path, **kwargs):
        if path == contested_path and kwargs.get("operation") == operation and (
            target == "index" or kwargs.get("timeout_seconds") == 0
        ):
            attempts.append(capture.read_bytes())
            if len(attempts) <= conflicts:
                with acquire(path, operation="peer"), acquire(path, **{**kwargs, "timeout_seconds": 0}):
                    pytest.fail("contended write entered")
        with acquire(path, **kwargs) as lock:
            yield lock

    with monkeypatch.context() as patch:
        owner = execution_preparation if target == "maintenance" else file_lock
        patch.setattr(owner, "exclusive_mutation_file_lock", compete)
        turn = _submit_progress(service, runtime, sid, actor, task)
    result = turn["response"]["native_loopx"]
    assert attempts == [capture.read_bytes()] * 2
    if conflicts == 2:
        assert result["error_code"] == "lock_acquire_timeout"
        request = turn["loopx_request"]
        actor = request["actor"]
        if debit_race:
            from loopx.control_plane.quota import spend_commit
            from loopx.control_plane.quota.error_codes import QuotaRunIndexConflict

            def reject(*args, **kwargs):
                raise QuotaRunIndexConflict("concurrent append", settlement_identity=kwargs["settlement_identity"])

            with monkeypatch.context() as patch:
                patch.setattr(spend_commit, "_quota_spend_commit_result", reject)
                assert progress.settle_idle_progress(service, actor)
            facts = progress._settlement_facts(service, turn, result, root)
            assert facts["writeback_confirmed"] and facts["pending_spend"]
            assert facts["journal"]["result_kind"] == "quota_spend_failed"
            for change in (
                {"journal_receipt": {**facts["journal_receipt"], "turn_key": "other"}},
                {"spend_refusal": {**facts["spend_refusal"], "error_code": "quota_exhausted"}},
                {"writeback_confirmed": False}, {"pending_spend": False}, {"later": []},
            ):
                assert not service.admit(request, progress_settlement={**facts, **change})["resume_progress"]
        assert progress.settle_idle_progress(service, actor)
        assert not progress.settle_idle_progress(service, actor)
        result = progress.recovered_progress(store, turn)
    assert result["status"] == "committed" and result["quota_slot_spend_count"] == 1
    assert capture.read_bytes() == attempts[0]
    effect = result["receipt"]["settlement_effect_id"]
    rows = [json.loads(line) for line in index.read_text().splitlines()]
    assert sum(row.get("effect_ref") == effect + "#quota_spend" for row in rows) == 1
    assert sum(row["classification"] != "quota_slot_spent" and (row.get("settlement_identity") or {}).get("effect_id")
               == effect for row in rows) == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("interrupted_phase", ["durable_writeback", "quota_spend", "scheduler_apply"])
def test_interrupted_recovery_resumes_only_outstanding_scheduler(
    steward, tmp_path, monkeypatch, provider, interrupted_phase,
):
    """VT-TURN-DRIVER-03: first or repeated contention must not pin a paid Turn."""
    from loopx.control_plane.quota import execution_preparation, spend_commit
    from loopx.file_lock import LockAcquireTimeoutError

    service, sid, actor, task, capture = _managed_progress(steward, tmp_path, monkeypatch, provider, checkpoint=True)
    store, runtime, *_ = steward
    _, root = commands.native_goal_source(runtime, actor["goal_id"])
    acquire = execution_preparation.exclusive_mutation_file_lock
    commit = spend_commit.effect_runtime_result

    def contended(path, **kwargs):
        if kwargs.get("operation") == "refresh-state-execution":
            raise LockAcquireTimeoutError(incident={}, incident_recorded=False, incident_channel="test")
        return acquire(path, **kwargs)

    def busy(method, request, **kwargs):
        if method == "quota.spend.commit" and request.get("execute") is True:
            raise LockAcquireTimeoutError(incident={}, incident_recorded=False, incident_channel="test")
        return commit(method, request, **kwargs)

    with monkeypatch.context() as patch:
        if interrupted_phase == "durable_writeback":
            patch.setattr(execution_preparation, "exclusive_mutation_file_lock", contended)
        elif interrupted_phase == "scheduler_apply":
            _contend_scheduler(patch)
        else:
            patch.setattr(spend_commit, "effect_runtime_result", busy)
        turn = _submit_progress(service, runtime, sid, actor, task)
    original, request = turn["response"]["native_loopx"], turn["loopx_request"]
    actor = request["actor"]
    assert original["error_code"] == "lock_acquire_timeout"
    assert original["journal_observation"]["recovery_decision"]["resume_from"] == interrupted_phase
    saved = capture.read_bytes()

    def stale(context):
        raise StaleCanonicalQuotaSourceError("legacy scheduler snapshot invalidated")

    with monkeypatch.context() as patch:
        patch.setattr(scheduler_hint, "turn_execution_phase", stale)
        with pytest.raises(ValueError):
            progress.settle_idle_progress(service, actor)
    facts = progress._settlement_facts(service, turn, original, root)
    assert facts["inspection"]["recovery_decision"]["resume_from"] == "scheduler_apply"
    assert facts["settled"] is True
    index = root / "goals" / actor["goal_id"] / "runs" / "index.jsonl"
    snapshot = index.read_bytes()
    assert [row["effect_ref"] for line in snapshot.splitlines()
            if (row := json.loads(line))["classification"] == "quota_slot_spent"] == [
        facts["identity"]["effect_id"] + "#quota_spend"]
    assert service.admit(request, progress_settlement=facts)["resume_progress"]
    assert not service.admit(request, progress_settlement={**facts, "settled": False})["resume_progress"]
    for group, field, value in (
        ("failure", "error_code", "unrelated"), ("spend_run", "effect_ref", "foreign#quota_spend"),
        ("journal", "effect_attempts", {"quota_spend": {"status": "prepared"}}),
    ):
        changed = deepcopy(facts)
        changed[group][field] = value
        assert not service.admit(request, progress_settlement=changed)["resume_progress"]
    if interrupted_phase == "scheduler_apply":
        changed = deepcopy(facts)
        changed["failure"]["journal_observation"]["recorded_effects"]["quota_spent"] = None
        assert not service.admit(request, progress_settlement=changed)["resume_progress"]
    assert progress.settle_idle_progress(service, actor)
    result = progress.recovered_progress(store, turn)
    assert result and result["replayed"] and not any(result["effects"].values())
    assert ValidatedTurnReceipt.from_execution(result, interrupted=original).turn_key == original["resume_turn_key"]
    if interrupted_phase == "scheduler_apply":
        bad = deepcopy(turn)
        bad["response"]["native_loopx"]["error_code"] = "unrelated"
        assert progress.recovered_progress(store, bad) is None
        with monkeypatch.context() as patch:
            patch.setattr(store, "events_after", lambda *_: [])
            assert progress.recovered_progress(store, turn, controller=runtime) == result
            assert progress.recovered_progress(store, bad, controller=runtime) is None
    assert not progress.settle_idle_progress(service, actor)
    assert (capture.read_bytes(), index.read_bytes()) == (saved, snapshot)


def _contend_scheduler(patch):
    from loopx.file_lock import LockAcquireTimeoutError

    def busy(context):
        raise LockAcquireTimeoutError(incident={}, incident_recorded=False, incident_channel="test")

    patch.setattr(scheduler_hint, "turn_execution_phase", busy)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_paid_selection_survives_an_independent_reply(steward, tmp_path, monkeypatch, provider):
    from loopx.control_plane.effect_program import SettlementIdentity

    service, sid, actor, task, capture = _managed_progress(steward, tmp_path, monkeypatch, provider, checkpoint=True)
    store, runtime, *_ = steward
    sibling = _add_sibling(runtime, actor)
    offered = _active(service, actor)
    with monkeypatch.context() as patch:
        _select_task(patch, task)
        _contend_scheduler(patch)
        first, created = service.submit(sid, agent_id=actor["agent_id"], operation_id=choice_operation(offered),
                                        _automatic=True, _advancement_choices=offered)
        assert created
        turn = runtime.wait_for_turn(session_id=sid, turn_id=first["turn_id"], timeout_sec=60)
    req = turn["loopx_request"]
    actor = req["actor"]
    failure = turn["response"]["native_loopx"]
    assert req["todo_id"] is None and failure["agent_selection"]["todo_id"] == task
    assert failure["journal_observation"]["recovery_decision"]["resume_from"] == "scheduler_apply"
    latest = _submit_progress(service, runtime, sid, actor, sibling)
    assert latest["response"]["native_loopx"]["ok"]
    _, root = commands.native_goal_source(runtime, actor["goal_id"])
    index = root / "goals" / actor["goal_id"] / "runs" / "index.jsonl"
    saved = capture.read_bytes(), index.read_bytes(), store.messages(sid)
    facts = progress._settlement_facts(service, turn, failure, root, later=[latest])
    assert service.admit(req, progress_settlement=facts)["resume_progress"]
    for key, value in (("_automatic_continuation", False), ("delivery", True), ("same_actor", False)):
        changed = deepcopy(facts)
        changed["later"][0][key] = value
        assert not service.admit(req, progress_settlement=changed)["resume_progress"]
    same = deepcopy(facts)
    row = same["later"][0]
    row["request"]["todo_id"] = row["receipt"]["lineage"]["todo_id"] = task
    row["receipt"]["settlement_effect_id"] = SettlementIdentity(
        actor["goal_id"], actor["agent_id"], task, row["request"]["turn_instance_id"],
    ).effect_id
    assert not service.admit(req, progress_settlement=same)["resume_progress"]
    for group, key, value in (
        ("failure", "agent_selection", {"todo_id": sibling, "host_invoked": True}),
        ("failure", "journal_observation", {}),
        ("spend_run", "effect_ref", "wrong#quota_spend"),
    ):
        bad = deepcopy(facts)
        bad[group][key] = value
        assert not service.admit(req, progress_settlement=bad)["resume_progress"]
    history = [latest, turn]
    assert not progress.settle_displaced_progress(service, actor, {**offered, task: "changed"}, history)
    assert progress.settle_displaced_progress(service, actor, offered, history)
    settled = progress.recovered_progress(store, turn)
    assert settled and settled["receipt"]["lineage"]["todo_id"] == task and not any(settled["effects"].values())
    assert not progress.settle_displaced_progress(service, actor, offered, history)
    assert store.previous_reply_turn(sid) == latest
    assert (capture.read_bytes(), index.read_bytes(), store.messages(sid)) == saved
