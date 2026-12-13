"""Managed settlement must not turn accepted evidence into another model call or debit."""
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import json
from datetime import datetime, timezone
import time

import pytest

from loopx.capabilities.native_chat import managed_progress as progress, steward_commands as commands
from loopx.capabilities.native_chat.steward_monitor_pump import pump_managed_session_monitors
from loopx.cli_commands import turn_settlement_probes as probes
from loopx.control_plane.effect_program import SettlementIdentity
from loopx.control_plane.effect_runtime import EffectRuntimeResponseAmbiguous
from loopx.control_plane.quota import execution_preparation, spend_commit
from loopx.control_plane.work_items.task_lease import lease_expires_at
from test_native_steward_private import steward as steward_fixture
from test_native_steward_turn_host import cli, managed_fixture

steward = steward_fixture


def _managed_progress(steward, tmp_path, monkeypatch, provider):
    candidate = {
        "result_kind": "validated_progress", "classification": "implementation",
        "summary": "Verified the original readiness signal.",
        "next_action": "Continue with the second readiness signal.",
        "delivery_batch_scale": "implementation", "delivery_outcome": "outcome_progress",
        "path_delta_mode": "unchanged",
        "vision_unchanged_reason": "The existing goal and its acceptance criteria still apply.",
        "work_evidence": ["managed-source.txt contains the original readiness signal."],
        "validation_evidence": ["The original readiness file was checked."],
    }
    service, session, actor, tid, _, capture = managed_fixture(
        steward, tmp_path, monkeypatch, provider, validator=False, candidate=candidate,
    )
    sid = session["session_id"]
    store, runtime, *_ = steward
    cli(runtime, "configure-goal", "--goal-id", actor["goal_id"], "--write-scope", "**",
        "--boundary-authority-scope", "**", "--boundary-authority-source", "owner-approved-exercise",
        "--boundary-authority-decision-id", "fixture-workspace", "--execute")
    store.update_session(sid, continue_goal=True)
    return service, sid, actor, tid, capture


def _expired_turn(steward, tmp_path, monkeypatch, provider):
    service, sid, actor, tid, capture = _managed_progress(steward, tmp_path, monkeypatch, provider)
    _, runtime, *_ = steward
    native = commands.native_command
    guard = execution_preparation._hard_lease_execution_bound

    def short_lease(owner, argv, **kwargs):
        if argv[:2] in (["task-lease", "acquire"], ["task-lease", "transfer"]):
            assert "--ttl-seconds" not in argv
            argv = [*argv, "--ttl-seconds", "6"]
        return native(owner, argv, **kwargs)

    def expire_before_writeback(**kwargs):
        expires = lease_expires_at(kwargs["snapshot"]["leases"][0])
        remaining = (expires - datetime.now(timezone.utc)).total_seconds()
        assert remaining <= 6
        if remaining > 0:
            time.sleep(remaining + 0.05)
        return guard(**kwargs)

    # Keep the native generation, clock and CAS, including the real refusal at writeback.
    with monkeypatch.context() as patch:
        patch.setattr(commands, "native_command", short_lease)
        patch.setattr(execution_preparation, "_hard_lease_execution_bound", expire_before_writeback)
        accepted, created = service.submit(sid, agent_id=actor["agent_id"], operation_id="lease-test", todo_id=tid)
        assert created
        turn = runtime.wait_for_turn(session_id=sid, turn_id=accepted["turn_id"], timeout_sec=45)
    failure = turn["response"]["native_loopx"]
    assert failure["error_code"] == "refresh_task_lease_unavailable"
    return service, turn, failure, capture


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_expired_validated_writeback_resumes_once_in_original_turn(steward, tmp_path, monkeypatch, provider):
    service, turn, failure, capture = _expired_turn(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    saved = capture.read_bytes()
    req = turn["loopx_request"]
    actor, sid = req["actor"], turn["session_id"]
    _, root = commands.native_goal_source(runtime, actor["goal_id"])
    facts = progress._settlement_facts(service, turn, failure, root)
    assert service.admit(req, progress_settlement=facts)["resume_progress"]
    for group, key, invalid in (
        ("todo", "content_revision", "sha256:" + "a" * 64),
        ("todo", "claimed_by", "other"),
        ("todo", "completion_validation_required", True),
        ("lease", "lease_epoch", facts["lease"]["lease_epoch"] + 1),
        ("lease", "version", facts["lease"]["version"] + 1),
        ("lease", "idempotency_key", "another-run"),
        ("journal", "host_attempt_count", 2),
        ("journal", "result_kind", "validated_completion"),
        ("inspection", "recovery_decision", {"action": "continue", "reinvoke_host": True}),
    ):
        changed = deepcopy(facts)
        changed[group][key] = invalid
        assert not service.admit(req, progress_settlement=changed)["resume_progress"], (group, key)

    # Another writer can race admission. Never adopt an unexpected retired generation.
    stale = {**deepcopy(facts), **service.admit(req, progress_settlement=facts)}
    stale["lease"]["version"] -= 1
    registry, _ = commands.native_goal_source(runtime, actor["goal_id"])
    with pytest.raises(ValueError, match="original task lease changed"):
        progress._resume(service, turn, stale, registry, root)

    store.update_session(sid, continue_goal=False)
    assert not progress.settle_idle_progress(service, actor)
    store.update_session(sid, continue_goal=True)
    assert not progress.recovered_progress(store, turn)
    # The command can stop after checkout of the recovery lease. Only the
    # attempt bound to this Turn and this unchanged source can be continued.
    from loopx.cli_commands import turn as native_turn
    with monkeypatch.context() as patch:
        def interrupted(*args, **kwargs):
            raise OSError("settlement interrupted")
        patch.setattr(native_turn, "handle_turn_command", interrupted)
        with pytest.raises(OSError, match="settlement interrupted"):
            progress.settle_idle_progress(service, actor)
    retry = progress._settlement_facts(service, turn, failure, root)
    assert retry["lease"]["version"] > facts["lease"]["version"]
    assert service.admit(req, progress_settlement=retry)["resume_progress"]
    retry["lease"]["idempotency_key"] = "another-operation"
    assert not service.admit(req, progress_settlement=retry)["resume_progress"]
    if provider == "sqlite":
        # Simulate losing publication after commit. The next tick must use the receipt.
        with monkeypatch.context() as patch:
            def unavailable(*args, **kwargs):
                raise OSError("publication interrupted")
            patch.setattr(store, "append_event", unavailable)
            with pytest.raises(OSError, match="publication interrupted"):
                progress.settle_idle_progress(service, actor)
        assert not progress.recovered_progress(store, turn)

    pump_managed_session_monitors(runtime)
    result = progress.recovered_progress(store, turn)
    assert result and result["status"] == "committed"
    assert result["resume_turn_key"] == failure["resume_turn_key"]
    replay = provider == "sqlite"
    assert result.get("replayed", False) is replay
    assert result["effects"]["host_invoked"] is False
    assert result["effects"]["state_written"] is not replay
    assert result["effects"]["quota_spent"] is not replay
    messages = store.messages(sid)
    assert sum(row["message_id"] == "settled." + turn["turn_id"] for row in messages) == 1
    assert result["quota_slot_spend_count"] == 1
    assert not progress.settle_idle_progress(service, actor)
    original = store.previous_reply_turn(sid)
    assert original["response"]["native_loopx"] == failure
    events = store.events_after(sid, turn["turn_id"], None)
    assert sum(e["kind"] == "native_loopx.result" and e["payload"].get("status") == "committed"
               for e in events) == 1
    assert capture.read_bytes() == saved


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_progress_rechecks_current_todo_under_the_writeback_lock(steward, tmp_path, monkeypatch, provider):
    service, original, failure, capture = _expired_turn(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    saved = capture.read_bytes()
    req = original["loopx_request"]
    actor = req["actor"]
    _, root = commands.native_goal_source(runtime, actor["goal_id"])
    resume = progress._resume

    def edit_then_resume(service, turn, facts, registry, root):
        # Admission and acquisition are both valid. The Todo itself has changed.
        cli(runtime, "todo", "update", "--goal-id", actor["goal_id"], "--todo-id", facts["identity"]["todo_id"],
            "--agent-id", actor["agent_id"], "--update-operation-id", "revise-before-refresh",
            "--text", "Validate the replacement source instead.")
        return resume(service, turn, facts, registry, root)

    with monkeypatch.context() as patch:
        patch.setattr(progress, "_resume", edit_then_resume)
        with pytest.raises(ValueError, match="no confirmed receipt"):
            progress.settle_idle_progress(service, actor)
    assert not progress.settle_idle_progress(service, actor)
    assert not progress.recovered_progress(store, original)
    observed = progress._settlement_facts(service, original, failure, root)
    assert observed["todo"]["content_revision"] != observed["admitted"]["content_revision"]
    inspection = observed["inspection"]
    assert inspection["journal_status"] == "in_progress"
    assert not inspection["recorded_effects"]["quota_spent"]
    assert capture.read_bytes() == saved


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("loss", ["reply", "reply-and-probe", "unconfirmed"])
def test_lost_spend_response_uses_original_quota_run(steward, tmp_path, monkeypatch, provider, loss):
    service, sid, actor, tid, capture = _managed_progress(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    registry, root = commands.native_goal_source(runtime, actor["goal_id"])
    index = root / "goals" / actor["goal_id"] / "runs" / "index.jsonl"
    attempts = []
    commit, probe = spend_commit.effect_runtime_result, probes.read_original_settlement
    verifications = []

    def lose_response(method, request, **kwargs):
        if method != "quota.spend.commit" or request.get("execute") is not True:
            return commit(method, request, **kwargs)
        if request.get("operation") == "verify_committed":
            verifications.append(method)
            if loss == "reply-and-probe":
                raise OSError("readback temporarily unavailable")
            return commit(method, request, **kwargs)
        attempts.append(method)
        if loss != "unconfirmed":
            commit(method, request, **kwargs)
        raise EffectRuntimeResponseAmbiguous(method, timeout=10)

    def charges():
        return [row for line in index.read_text().splitlines()
                if (row := json.loads(line))["classification"] == "quota_slot_spent"]

    monkeypatch.setattr(spend_commit, "effect_runtime_result", lose_response)
    accepted, created = service.submit(sid, agent_id=actor["agent_id"], operation_id="lost-response", todo_id=tid)
    assert created
    turn = runtime.wait_for_turn(session_id=sid, turn_id=accepted["turn_id"], timeout_sec=45)
    original = turn["response"]["native_loopx"]
    assert attempts == verifications == ["quota.spend.commit"]
    saved = capture.read_bytes()
    req = turn["loopx_request"]
    actor = req["actor"]
    key = original["resume_turn_key"]
    path = progress.turn_journal_path(root, goal_id=actor["goal_id"], turn_key=key)
    if loss == "reply":
        assert original["ok"] and original["status"] == "committed"
        assert not progress.settle_idle_progress(service, actor)
        result = original
    else:
        assert original["ok"] is False
        assert original["journal_observation"]["recovery_decision"]["resume_from"] == "quota_spend"
        ref = progress.load_turn_journal(path)["effect_attempts"]["quota_spend"]["effect_ref"]
        if loss == "unconfirmed":
            assert not progress.settle_idle_progress(service, actor)
            assert not progress.recovered_progress(store, turn)
            assert progress.load_turn_journal(path)["status"] == "in_progress"
            assert attempts == ["quota.spend.commit"] and not charges() and saved == capture.read_bytes()
            return
        assert [row["effect_ref"] for row in charges()] == [ref]
        facts = progress._settlement_facts(service, turn, original, root)
        assert service.admit(req, progress_settlement=facts)["resume_progress"]
        assert "lease" not in facts
        for group, key_name, invalid in (
            ("spend_run", "effect_ref", "foreign-effect"),
            ("spend_run", "agent_id", "someone-else"),
            ("attempt", "status", "aborted"),
            ("attempt", "effect_ref", "foreign-effect"),
            ("failure", "journal_observation", {}),
            ("inspection", "recorded_effects", {"host_invoked": True, "state_written": False}),
            ("identity", "turn_instance_id", "another-turn"),
        ):
            changed = deepcopy(facts)
            changed[group][key_name] = invalid
            assert not service.admit(req, progress_settlement=changed)["resume_progress"], (group, key_name)
        store.update_session(sid, continue_goal=False)
        assert not progress.settle_idle_progress(service, actor)
        store.update_session(sid, continue_goal=True)
        # The run disappears between eligibility and resume. An ordinary
        # resume could reissue an absent effect. Chat has no such authority.
        with monkeypatch.context() as patch:
            patch.setattr(probes, "read_original_settlement",
                          lambda **kw: replace(probe(**kw), spend_run=None, spend_event=None))
            with pytest.raises(ValueError, match="no confirmed receipt"):
                progress._resume(service, turn, facts, registry, root)
        assert progress.load_turn_journal(path)["status"] == "in_progress"
        # An index match must not bless a debit whose committed artifacts are
        # missing or no longer agree with the transaction. The account owner
        # must check again under the original Turn, even after admission.
        debit = Path(charges()[0]["json_path"])
        payload = debit.read_bytes()
        debit.unlink()
        try:
            with pytest.raises(ValueError, match="no confirmed receipt"):
                progress._resume(service, turn, facts, registry, root)
            assert not debit.exists()
        finally:
            debit.write_bytes(payload)
        assert progress.load_turn_journal(path)["status"] == "in_progress"
        # A valid debit alone does not prove delivery. Remove only this
        # Turn's writeback between initial admission and the locked recheck.
        prior = probe(
            runtime_root=root, registry_path=registry, goal_ref=progress.load_turn_journal(path)["plan"].get("goal_ref"),
            settlement_identity=SettlementIdentity(actor["goal_id"], actor["agent_id"], tid, req["turn_instance_id"]),
        )
        assert prior.delivery.failure is None
        for artifact, record in (
            (index, prior.writeback_run),
            (index.parent.parent / "rollout-event-log.jsonl", prior.writeback_event),
        ):
            snapshot = artifact.read_bytes()
            lines = snapshot.splitlines(keepends=True)
            kept = [line for line in lines if json.loads(line) != record]
            assert len(kept) == len(lines) - 1
            artifact.write_bytes(b"".join(kept))
            try:
                missing = progress._settlement_facts(service, turn, original, root)
                assert not service.admit(req, progress_settlement=missing)["resume_progress"]
                with pytest.raises(ValueError, match="no confirmed receipt"):
                    progress._resume(service, turn, facts, registry, root)
                assert progress.load_turn_journal(path)["status"] == "in_progress"
                assert not progress.recovered_progress(store, turn)
            finally:
                artifact.write_bytes(snapshot)
        assert progress.settle_idle_progress(service, actor)
        result = progress.recovered_progress(store, turn)
        assert result and result["replayed"] and not any(result["effects"].values())
        assert not progress.settle_idle_progress(service, actor)
        assert sum(m["message_id"] == "settled." + turn["turn_id"] for m in store.messages(sid)) == 1
        assert store.previous_reply_turn(sid)["response"]["native_loopx"] == original
    assert result["resume_turn_key"] == key
    assert result["status"] == "committed" and result["quota_slot_spend_count"] == 1
    journal = progress.load_turn_journal(path)
    assert journal["host_attempt_count"] == 1 and journal["status"] == "committed"
    assert [row["effect_ref"] for row in charges()] == [result["receipt"]["settlement_effect_id"] + "#quota_spend"]
    assert attempts == verifications == ["quota.spend.commit"] and saved == capture.read_bytes()
