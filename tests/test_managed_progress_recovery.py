"""A retired task lease must not turn accepted evidence into a second model call."""
from copy import deepcopy
from datetime import datetime, timezone
import time

import pytest

from loopx.capabilities.native_chat import managed_progress as progress, steward_commands as commands
from loopx.capabilities.native_chat.steward_monitor_pump import pump_managed_session_monitors
from loopx.control_plane.quota import execution_preparation
from loopx.control_plane.work_items.task_lease import lease_expires_at
from test_native_steward_private import steward as steward_fixture
from test_native_steward_turn_host import cli, managed_fixture

steward = steward_fixture


def _expired_turn(steward, tmp_path, monkeypatch, provider):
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
