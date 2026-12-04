"""Transport retry must continue one replan, never authorize a replacement."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from tests.test_external_scheduler_worker import _guarded_host, _hint_payload, worker


def _replan(tmp_path):
    return {**_hint_payload(should_run=True),
            "effective_action": "autonomous_replan_required", "goal_id": "goal",
            "agent_identity": {"agent_id": "agent"}, "runtime_root": str(tmp_path),
            "autonomous_replan_obligation": {"required": True, "obligation_id": "replan-1111111111111111"}}


@pytest.mark.parametrize("recover_at,expected_calls,rc", [(2, 2, 0), (None, 3, 2)])
def test_bound_replan_retries_original_host_with_one_semantic_attempt(tmp_path, monkeypatch, recover_at, expected_calls, rc):
    args, count = _guarded_host(tmp_path, kind="provider_capacity", recover_at=recover_at)
    now, delays = [1000.0], []
    def sleep(seconds):
        delays.append(seconds)
        now[0] += seconds
    def quota(*a, **kw):
        if recover_at and count.exists() and int(count.read_text()) >= recover_at:
            return _hint_payload(should_run=False, local_scheduler_directive="stop")
        return _replan(tmp_path)
    monkeypatch.setattr(worker, "run_quota_should_run", quota)
    assert worker.run_worker(args, sleep=sleep, clock=lambda: now[0]) == rc
    assert count.read_text() == str(expected_calls)
    assert delays == ([30.0] if recover_at else [30.0, 60.0])
    state = json.loads(Path(args.state_file).read_text())
    assert len(state["replan_attempts"]) == 1
    attempt = state["replan_attempts"][0]
    assert attempt["obligation_id"] == "replan-1111111111111111"
    assert attempt["status"] == ("returned" if recover_at else "unknown")
    if recover_at:
        assert "host_attempt" not in state
        # Transport success is not semantic acknowledgement. The unchanged
        # obligation must still pause instead of starting a third conversation.
        monkeypatch.setattr(worker, "run_quota_should_run", lambda *a, **kw: _replan(tmp_path))
        assert worker.run_worker(args, sleep=sleep, clock=lambda: now[0]) == 0
    else:
        assert state["host_attempt"]["attempt"] == 3
        assert worker.run_worker(args, sleep=sleep, clock=lambda: now[0]) == 2
    assert count.read_text() == str(expected_calls)


@pytest.mark.parametrize("change", ["unchanged", "legacy", "other_obligation", "normal_work", "other_lifetime",
                                    "ambiguous", "started", "disabled", "stopped"])
def test_restart_keeps_replan_binding_and_existing_holds(tmp_path, monkeypatch, change):
    args, count = _guarded_host(tmp_path, kind="provider_capacity", recover_at=2)
    args.once = True
    payload = _replan(tmp_path)
    monkeypatch.setattr(worker, "run_quota_should_run", lambda *a, **kw: payload)
    assert worker.run_worker(args, clock=lambda: 1000.0) == 1
    state_path = Path(args.state_file)
    state = json.loads(state_path.read_text())
    assert state["host_attempt"]["replan_obligation_id"] == "replan-1111111111111111"
    if change == "legacy":
        state["host_attempt"].pop("replan_obligation_id")
    elif change == "other_obligation":
        payload["autonomous_replan_obligation"]["obligation_id"] = "replan-2222222222222222"
    elif change == "normal_work":
        payload["effective_action"] = "normal_run"
    elif change == "other_lifetime":
        payload["goal_ref"] = {"goal_id": "goal", "goal_instance_id": "new-lifetime"}
    elif change == "ambiguous":
        another = deepcopy(state["replan_attempts"][0])
        another["obligation_id"] = "replan-3333333333333333"
        state["replan_attempts"].append(another)
    elif change == "started":
        state["replan_attempts"][0]["status"] = "started"
    elif change == "disabled":
        args.wake_host_failure = False
    elif change == "stopped":
        payload = _hint_payload(should_run=False, local_scheduler_directive="stop")
    state_path.write_text(json.dumps(state))
    rc = worker.run_worker(args, clock=lambda: 1031.0)
    assert rc == (0 if change in {"unchanged", "stopped"} else 2)
    assert count.read_text() == ("2" if change == "unchanged" else "1")
    after = json.loads(state_path.read_text())
    assert len(after["replan_attempts"]) == len(state["replan_attempts"])
    if change != "unchanged":
        assert after["host_attempt"]["attempt"] == 1
        assert after["replan_attempts"] == state["replan_attempts"]


def _write_uncommitted_replan_validation_artifacts(
    runtime_root: Path,
    *,
    goal_id: str = "goal",
    agent_id: str = "agent",
    obligation_id: str = "replan-1111111111111111",
    turn_key: str = "sha256:" + "a" * 64,
    validation_stage: str = "task_postcondition",
) -> bytes:
    from loopx.control_plane.turn_driver.journal_store import turn_journal_path

    receipt = {
        "ok": True,
        "schema_version": "loopx_turn_receipt_validation_v0",
        "turn_key": turn_key,
        "lineage": {
            "goal_id": goal_id,
            "agent_id": agent_id,
            "todo_id": "",
            "replan_obligation_id": obligation_id,
        },
        "settlement_effect_id": f"{goal_id}:{agent_id}:autonomous_replan:{obligation_id}:wake-1",
        "result_kind": "validation_failed",
        "completed_phases": ["host_execute", "typed_result"],
        "failed_phase": "validation",
        "status": "failed",
        "next_phase": "validation",
        "commit_eligibility": {"writeback": False, "quota_spend": False, "scheduler_ack": False},
        "errors": [],
    }
    journal_path = turn_journal_path(runtime_root, goal_id=goal_id, turn_key=turn_key)
    journal_path.parent.mkdir(parents=True, exist_ok=True)
    journal_path.write_text(
        json.dumps(
            {
                "schema_version": "loopx_turn_journal_v0",
                "goal_id": goal_id,
                "turn_key": turn_key,
                "status": "failed",
                "result_kind": "validation_failed",
                "validation_stage": validation_stage,
                "completed_phases": ["host_execute", "typed_result"],
                "receipt": receipt,
            }
        ),
        encoding="utf-8",
    )
    (runtime_root / "benchmark-pending-turn.json").write_text(
        json.dumps({"turn_instance_id": "wake-1", "resume_turn_key": turn_key}),
        encoding="utf-8",
    )
    return json.dumps(
        {
            "turn_id": "wake-1",
            "mode": "turn",
            "stage": "execute",
            "ok": False,
            "timed_out": False,
            "turn_instance_id": "wake-1",
            "return_code": 1,
            "turn_execution": {
                "ok": False,
                "schema_version": "loopx_turn_execution_v0",
                "status": "failed",
                "result_kind": "validation_failed",
                "validation_stage": validation_stage,
                "resume_turn_key": turn_key,
                "quota_slot_spend_count": 0,
                "effects": {
                    "host_invoked": True,
                    "state_written": False,
                    "quota_spent": False,
                    "scheduler_acknowledged": False,
                },
                "receipt": receipt,
            },
        }
    ).encode("utf-8")


@pytest.mark.parametrize("validation_stage", ["host_result_contract", "task_postcondition"])
@pytest.mark.parametrize("recover_at,expected_calls,rc", [(2, 2, 0), (None, 3, 2)])
def test_turn_replan_pre_writeback_validation_failure_resumes_original_turn_journal(
    tmp_path, monkeypatch, validation_stage, recover_at, expected_calls, rc
):
    from loopx.extensions.process_runtime import CappedProcessResult
    from tests.test_external_scheduler_worker import _args

    runtime_root = tmp_path / "runtime"
    args = _args(fake_cli=tmp_path / "unused", state_file=tmp_path / "state.json", wake_cmd="unused")
    args.runtime_root = str(runtime_root)
    args.once = False
    args.error_backoff_seconds = 15
    calls: list[int] = []
    observed_statuses: list[str] = []
    delays: list[float] = []

    def fake_wake(*_a, **_kw):
        calls.append(1)
        if recover_at and len(calls) >= recover_at:
            (runtime_root / "benchmark-pending-turn.json").unlink(missing_ok=True)
            return CappedProcessResult(returncode=0, stdout=b'{"mode":"turn","ok":true,"timed_out":false}', failure_kind=None)
        stdout = _write_uncommitted_replan_validation_artifacts(
            runtime_root, validation_stage=validation_stage
        )
        return CappedProcessResult(returncode=1, stdout=stdout, failure_kind=None)

    def quota(*_a, **_kw):
        if recover_at and len(calls) >= recover_at:
            return _hint_payload(should_run=False, local_scheduler_directive="stop")
        return _replan(runtime_root)

    monkeypatch.setattr(worker, "_run_wake", fake_wake)
    monkeypatch.setattr(worker, "run_quota_should_run", quota)
    monkeypatch.setattr(
        worker,
        "_observe_worker_replan",
        lambda _p, _a, _att, status: observed_statuses.append(status) if status else None,
    )
    assert worker.run_worker(args, sleep=delays.append) == rc
    assert len(calls) == expected_calls
    state = json.loads(Path(args.state_file).read_text())
    assert len(state["replan_attempts"]) == 1
    attempt = state["replan_attempts"][0]
    assert attempt["obligation_id"] == "replan-1111111111111111"
    if recover_at:
        assert attempt["status"] == "returned"
        assert "resume_turn_key" not in attempt
        assert observed_statuses == []
        assert delays == [15]
        monkeypatch.setattr(worker, "run_quota_should_run", lambda *_a, **_kw: _replan(runtime_root))
        assert worker.run_worker(args, sleep=delays.append) == 0
        assert len(calls) == expected_calls
    else:
        assert attempt["status"] == "unknown"
        assert attempt["validation_retries"] == 2
        assert "resume_turn_key" not in attempt
        assert observed_statuses == ["replan_outcome_unknown", "replan_outcome_unknown"]


@pytest.mark.parametrize(
    "tamper",
    ["missing_pending_file", "mismatched_pending_key", "journal_writeback_recorded", "other_obligation", "bad_retry_count"],
)
def test_turn_replan_validation_retry_fails_closed_when_proof_changes(tmp_path, monkeypatch, tamper):
    from loopx.control_plane.turn_driver.journal_store import turn_journal_path
    from loopx.extensions.process_runtime import CappedProcessResult
    from tests.test_external_scheduler_worker import _args

    runtime_root = tmp_path / "runtime"
    turn_key = "sha256:" + "a" * 64
    args = _args(fake_cli=tmp_path / "unused", state_file=tmp_path / "state.json", wake_cmd="unused")
    args.runtime_root = str(runtime_root)
    args.once = True
    calls: list[int] = []
    payload = _replan(runtime_root)

    def first_wake(*_a, **_kw):
        calls.append(1)
        stdout = _write_uncommitted_replan_validation_artifacts(runtime_root, turn_key=turn_key)
        return CappedProcessResult(returncode=1, stdout=stdout, failure_kind=None)

    monkeypatch.setattr(worker, "_run_wake", first_wake)
    monkeypatch.setattr(worker, "run_quota_should_run", lambda *_a, **_kw: deepcopy(payload))
    assert worker.run_worker(args) == 1
    assert len(calls) == 1

    if tamper == "missing_pending_file":
        (runtime_root / "benchmark-pending-turn.json").unlink()
    elif tamper == "mismatched_pending_key":
        (runtime_root / "benchmark-pending-turn.json").write_text(
            json.dumps({"turn_instance_id": "wake-1", "resume_turn_key": "sha256:" + "b" * 64}),
            encoding="utf-8",
        )
    elif tamper == "journal_writeback_recorded":
        jpath = turn_journal_path(runtime_root, goal_id="goal", turn_key=turn_key)
        journal = json.loads(jpath.read_text(encoding="utf-8"))
        journal["completed_phases"] = ["host_execute", "typed_result", "validation", "durable_writeback"]
        jpath.write_text(json.dumps(journal), encoding="utf-8")
    elif tamper == "other_obligation":
        payload["autonomous_replan_obligation"]["obligation_id"] = "replan-2222222222222222"
    elif tamper == "bad_retry_count":
        state = json.loads(Path(args.state_file).read_text(encoding="utf-8"))
        state["replan_attempts"][0]["validation_retries"] = 99
        Path(args.state_file).write_text(json.dumps(state), encoding="utf-8")

    assert worker.run_worker(args) == 2
    assert len(calls) == 1
