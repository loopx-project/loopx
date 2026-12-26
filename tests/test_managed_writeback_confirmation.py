"""A lost writeback reply is not permission to replay it."""
import json
from copy import deepcopy
from dataclasses import replace

import pytest

from loopx.capabilities.native_chat import managed_goal_continuation as continuation
from loopx.capabilities.native_chat import managed_progress as progress, steward_commands as commands
from loopx.cli_commands import turn_run_once as run, turn_settlement_probes as probes
from loopx.control_plane.effect_runtime import EffectRuntimeResponseAmbiguous
from loopx.control_plane.todos.quota_selection import StaleCanonicalQuotaSourceError
from test_managed_progress_recovery import _managed_progress
from test_native_steward_private import steward as steward_fixture

steward = steward_fixture


@pytest.mark.parametrize("phase", ["absent", "run", "receipt", "scheduler"])
@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_confirm_prepared_progress_writeback(steward, tmp_path, monkeypatch, phase, provider):
    interrupted = phase == "scheduler"
    confirmed = phase == "receipt" or interrupted
    service, sid, actor, tid, capture = _managed_progress(
        steward, tmp_path, monkeypatch, provider, checkpoint=interrupted,
    )
    store, runtime, *_ = steward
    goal = actor["goal_id"]
    _, root = commands.native_goal_source(runtime, goal)
    index = root / "goals" / goal / "runs" / "index.jsonl"
    refresh, append, read = run.refresh_state_run, run.append_turn_settlement_event, probes.read_original_settlement
    lost = []

    def lose():
        lost.append(phase)
        raise EffectRuntimeResponseAmbiguous("writeback", timeout=10)

    def before_run(*args, **kwargs):
        if not kwargs.get("dry_run"):
            lose()
        return refresh(*args, **kwargs)

    def at_receipt(*args, **kwargs):
        if kwargs.get("event_kind") == "refresh_state":
            if confirmed:
                append(*args, **kwargs)
            lose()
        return append(*args, **kwargs)

    def unavailable(*args, **kwargs):
        if lost:
            raise OSError("original readback unavailable")
        return read(*args, **kwargs)

    with monkeypatch.context() as patch:
        if phase == "absent":
            patch.setattr(run, "refresh_state_run", before_run)
        else:
            patch.setattr(run, "append_turn_settlement_event", at_receipt)
        patch.setattr(probes, "read_original_settlement", unavailable)
        row = next(r for r in commands.native_agent_todos(runtime, actor) if r["todo_id"] == tid)
        accepted, created = service.submit(
            sid, agent_id=actor["agent_id"], operation_id=continuation.advancement_turn_id(row),
            todo_id=tid, _automatic=True,
        )
        assert created
        turn = runtime.wait_for_turn(session_id=sid, turn_id=accepted["turn_id"], timeout_sec=45)
    actor = turn["loopx_request"]["actor"]
    failure = turn["response"]["native_loopx"]
    key = failure["resume_turn_key"]
    path = progress.turn_journal_path(root, goal_id=goal, turn_key=key)
    assert lost == [phase] and failure["ok"] is False
    assert progress.load_turn_journal(path)["status"] == "in_progress"
    host, original = capture.read_bytes(), path.read_bytes()

    def runs():
        return [json.loads(line) for line in index.read_text().splitlines()] if index.exists() else []

    def forbidden(*args, **kwargs):
        pytest.fail("confirmation must not repeat refresh or attachment delivery")

    monkeypatch.setattr(run, "refresh_state_run", forbidden)
    monkeypatch.setattr(run, "finish_turn_explore_delivery", forbidden)
    before = runs()
    assert [r["classification"] for r in before] == ([] if phase == "absent" else ["implementation"])
    if confirmed:
        request = turn["loopx_request"]
        facts = progress._settlement_facts(service, turn, failure, root)
        admission = service.admit(request, progress_settlement=facts)
        assert admission["resume_progress"] is True
        assert admission["confirm_writeback"] and "lease_key" not in admission
        for section, field, value in (
            ("prior", "_automatic_continuation", False),
            ("identity", "turn_instance_id", "another-turn"),
            ("journal", "host_result_kind", "validation_failed"),
            ("failure", "error_code", "unrelated"),
        ):
            altered = deepcopy(facts)
            altered[section][field] = value
            assert not service.admit(request, progress_settlement=altered)["resume_progress"]
        for field, value in (("effect_ref", "another-turn"), ("status", "aborted")):
            altered = deepcopy(facts)
            altered["journal"]["effect_attempts"]["durable_writeback"][field] = value
            assert not service.admit(request, progress_settlement=altered)["resume_progress"]
        altered = deepcopy(facts)
        altered["journal"]["effect_attempts"]["quota_spend"] = {"status": "prepared"}
        assert not service.admit(request, progress_settlement=altered)["resume_progress"]

        # The receipt disappears between managed admission and the Turn's locked probe.
        checks = []

        def changed(**kwargs):
            value = read(**kwargs)
            checks.append(value.pending_spend_for(kwargs["settlement_identity"]))
            return value if len(checks) == 1 else replace(value, writeback_event=None)

        with monkeypatch.context() as patch:
            patch.setattr(probes, "read_original_settlement", changed)
            with pytest.raises(ValueError, match="no confirmed receipt"):
                progress.settle_idle_progress(service, actor)
        assert len(checks) >= 2 and all(checks)
        assert runs() == before and path.read_bytes() == original

    if interrupted:
        # Confirmation reached the debit, then both scheduler reads lost their snapshot.
        read_decision = run.build_live_quota_should_run_decision

        def stale(status, **kwargs):
            if kwargs.get("route_source") == "loopx_turn_run_once":
                raise StaleCanonicalQuotaSourceError("scheduler snapshot invalidated")
            return read_decision(status, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(run, "build_live_quota_should_run_decision", stale)
            with pytest.raises(ValueError, match="no confirmed receipt"):
                progress.settle_idle_progress(service, actor)
        facts = progress._settlement_facts(service, turn, failure, root)
        assert facts["inspection"]["recovery_decision"]["resume_from"] == "scheduler_apply"
        assert facts["settled"] and runs()[-1]["classification"] == "quota_slot_spent"
        paid = index.read_bytes()
        for group, field, value in (
            ("prior", "_automatic_continuation", False),
            ("spend_run", "effect_ref", "foreign#quota_spend"),
            ("journal", "effect_attempts", {"quota_spend": {"status": "prepared"}}),
        ):
            altered = deepcopy(facts)
            altered[group][field] = value
            assert not service.admit(request, progress_settlement=altered)["resume_progress"]
        assert not service.admit(request, progress_settlement={**facts, "settled": False})["resume_progress"]

    assert progress.settle_idle_progress(service, actor) is confirmed
    assert not progress.settle_idle_progress(service, actor)
    if interrupted:
        assert index.read_bytes() == paid
    assert host == capture.read_bytes()
    if not confirmed:
        assert runs() == before and path.read_bytes() == original
        assert progress.recovered_progress(store, turn, controller=runtime) is None
        return

    saved = progress.load_turn_journal(path)
    assert saved["status"] == "committed" and saved["turn_key"] == key
    rows = runs()
    assert rows[:-1] == before and rows[-1]["classification"] == "quota_slot_spent"
    assert rows[-1]["effect_ref"] == saved["receipt"]["settlement_effect_id"] + "#quota_spend"
    assert progress.recovered_progress(store, turn, controller=runtime)["receipt"] == saved["receipt"]
