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
    args.wake_timeout_seconds = 15.0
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


def test_turn_replan_direct_receipt_without_pending_consumer_launches_once_and_holds(
    tmp_path, monkeypatch
):
    import shlex
    import sys
    from tests.test_external_scheduler_worker import _args

    runtime_root = tmp_path / "runtime"
    turn_key = "sha256:" + "c" * 64
    wrapped_bytes = _write_uncommitted_replan_validation_artifacts(runtime_root, turn_key=turn_key)
    (runtime_root / "benchmark-pending-turn.json").unlink()
    direct_payload = json.loads(wrapped_bytes.decode("utf-8"))["turn_execution"]
    invocations_file = tmp_path / "direct_invocations.jsonl"
    direct_script = tmp_path / "direct_turn_wake.py"
    direct_script.write_text(
        "import json, pathlib, sys\n"
        f"log = pathlib.Path({str(invocations_file)!r})\n"
        "with log.open('a', encoding='utf-8') as f:\n"
        "    f.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        f"print(json.dumps({direct_payload!r}))\n"
        "raise SystemExit(1)\n",
        encoding="utf-8",
    )
    args = _args(
        fake_cli=tmp_path / "unused",
        state_file=tmp_path / "state.json",
        wake_cmd=shlex.join([sys.executable, str(direct_script), "--execute"]),
    )
    args.runtime_root = str(runtime_root)
    args.wake_timeout_seconds = 15.0
    args.once = False
    observed_statuses: list[str] = []
    monkeypatch.setattr(worker, "run_quota_should_run", lambda *_a, **_kw: _replan(runtime_root))
    monkeypatch.setattr(
        worker,
        "_observe_worker_replan",
        lambda _p, _a, _att, status: observed_statuses.append(status) if status else None,
    )
    assert worker.run_worker(args, sleep=lambda _s: None) == 2
    recorded = [json.loads(line) for line in invocations_file.read_text(encoding="utf-8").splitlines()]
    assert recorded == [["--execute"]]
    assert observed_statuses == ["replan_outcome_unknown", "replan_outcome_unknown"]


def test_turn_replan_wrapped_worker_subprocess_delivers_resume_turn_key_and_retry_flag(
    tmp_path, monkeypatch
):
    import os
    import shlex
    import sys
    from tests.test_external_scheduler_worker import _args

    repo_root = Path(__file__).resolve().parents[1]
    runtime_root = tmp_path / "runtime"
    project = tmp_path / "project"
    skills = tmp_path / "skills"
    wake_logs = tmp_path / "wakes"
    codex_home = tmp_path / "codex-home"
    for d in (runtime_root, project, skills, wake_logs, codex_home):
        d.mkdir(parents=True, exist_ok=True)
    task_doc = tmp_path / "task.md"
    task_doc.write_text("Task\n", encoding="utf-8")
    codex_bin = tmp_path / "fake-codex"
    codex_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    codex_bin.chmod(0o755)

    turn_key = "sha256:" + "d" * 64
    wrapped_bytes = _write_uncommitted_replan_validation_artifacts(runtime_root, turn_key=turn_key)
    (runtime_root / "benchmark-pending-turn.json").unlink()
    failed_turn_exec = json.loads(wrapped_bytes.decode("utf-8"))["turn_execution"]
    committed_turn_exec = {
        "ok": True,
        "schema_version": "loopx_turn_execution_v0",
        "status": "committed",
        "result_kind": "replan_required",
        "quota_slot_spend_count": 1,
        "effects": {
            "host_invoked": True,
            "state_written": True,
            "quota_spent": True,
            "scheduler_acknowledged": False,
        },
    }
    cli_calls_path = tmp_path / "cli_calls.jsonl"
    fake_loopx = tmp_path / "fake_loopx.py"
    fake_loopx.write_text(
        "#!/usr/bin/env python3\n"
        "import json, pathlib, sys\n"
        f"calls_file = pathlib.Path({str(cli_calls_path)!r})\n"
        "existing = calls_file.read_text(encoding='utf-8').splitlines() if calls_file.exists() else []\n"
        "with calls_file.open('a', encoding='utf-8') as f:\n"
        "    f.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "if len(existing) == 0:\n"
        f"    print(json.dumps({failed_turn_exec!r}))\n"
        "    raise SystemExit(1)\n"
        f"print(json.dumps({committed_turn_exec!r}))\n"
        "raise SystemExit(0)\n",
        encoding="utf-8",
    )
    fake_loopx.chmod(0o755)

    worker_env = {
        **os.environ,
        "PYTHONPATH": str(repo_root),
        "LOOPX_EXECUTION_MODE": "turn",
        "LOOPX_ITERATION_CONTEXT": "resume",
        "LOOPX_TASK_ENTRY": "loopx-planned",
        "LOOPX_CODEX_SANDBOX": "workspace-write",
        "MODEL_NAME": "gpt-5.4",
        "REASONING_EFFORT": "high",
        "OPENAI_BASE_URL": "http://127.0.0.1:9/v1",
        "OPENAI_API_KEY": "fixture-key",
        "CODEX_BIN": str(codex_bin),
        "LOOPX_CODEX_HOME": str(codex_home),
        "LOOPX_PROJECT": str(project),
        "LOOPX_SHARED_SKILLS": str(skills),
        "LOOPX_RUNTIME_ROOT": str(runtime_root),
        "LOOPX_REGISTRY": str(tmp_path / "registry.json"),
        "LOOPX_GOAL_ID": "goal",
        "LOOPX_AGENT_ID": "agent",
        "LOOPX_TASK_DOC": str(task_doc),
        "LOOPX_WAKE_LOG_DIR": str(wake_logs),
        "LOOPX_CLI": str(fake_loopx),
        "LOOPX_VALIDATION_COMMAND_JSON": json.dumps(["/bin/true"]),
    }
    for k, v in worker_env.items():
        monkeypatch.setenv(k, v)

    args = _args(
        fake_cli=fake_loopx,
        state_file=tmp_path / "state.json",
        wake_cmd=shlex.join([sys.executable, "-m", "benchmark.runtime.worker"]),
    )
    args.runtime_root = str(runtime_root)
    args.wake_timeout_seconds = 15.0
    args.once = False

    def quota(*_a, **_kw):
        recorded_now = cli_calls_path.read_text(encoding="utf-8").splitlines() if cli_calls_path.exists() else []
        if len(recorded_now) >= 2:
            return _hint_payload(should_run=False, local_scheduler_directive="stop")
        return _replan(runtime_root)

    monkeypatch.setattr(worker, "run_quota_should_run", quota)
    assert worker.run_worker(args, sleep=lambda _s: None) == 0
    cli_calls = [json.loads(line) for line in cli_calls_path.read_text(encoding="utf-8").splitlines()]
    assert len(cli_calls) == 2
    assert "--turn-instance-id" in cli_calls[0]
    assert "--resume-turn-key" not in cli_calls[0]
    resume_idx = cli_calls[1].index("--resume-turn-key")
    assert cli_calls[1][resume_idx + 1] == turn_key
    assert "--retry-failed-turn" in cli_calls[1]
    assert not (runtime_root / "benchmark-pending-turn.json").exists()


def _write_uncommitted_replan_host_failure_artifacts(
    runtime_root: Path,
    *,
    failure_kind: str = "provider_overloaded",
    attempt: int = 1,
    reason: str = "codex_cli_provider_overloaded",
    budget_exhausted: bool = False,
    goal_id: str = "goal",
    agent_id: str = "agent",
    obligation_id: str = "replan-1111111111111111",
    turn_key: str = "sha256:" + "e" * 64,
) -> bytes:
    from loopx.control_plane.turn_driver.host_failure import build_host_failure_record
    from loopx.control_plane.turn_driver.journal_store import turn_journal_path

    host_failure = build_host_failure_record(failure_kind, attempt=attempt)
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
        "result_kind": "host_failure",
        "completed_phases": [],
        "failed_phase": "host_execute",
        "status": "failed",
        "next_phase": "host_execute",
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
                "result_kind": "host_failure",
                "host_attempt_count": attempt,
                "host_failure": host_failure,
                "completed_phases": [],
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
            **({"budget_exhausted": True} if budget_exhausted else {}),
            "turn_instance_id": "wake-1",
            "return_code": 1,
            "turn_execution": {
                "ok": False,
                "schema_version": "loopx_turn_execution_v0",
                "status": "failed",
                "result_kind": "host_failure",
                "reason": reason,
                "host_failure": host_failure,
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


@pytest.mark.parametrize(
    ("failure_kind", "expected_first_backoff", "max_calls"),
    [
        ("provider_overloaded", 30, 3),
        ("rate_limited", 60, 3),
        ("transport_lost", 15, 3),
        ("executor_timeout", 15, 2),
    ],
)
@pytest.mark.parametrize("recover", [True, False])
def test_turn_replan_retryable_pre_writeback_host_failure_resumes_original_turn_journal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure_kind: str,
    expected_first_backoff: int,
    max_calls: int,
    recover: bool,
) -> None:
    from loopx.extensions.process_runtime import CappedProcessResult
    from tests.test_external_scheduler_worker import _args

    runtime_root = tmp_path / "runtime"
    args = _args(fake_cli=tmp_path / "unused", state_file=tmp_path / "state.json", wake_cmd="unused")
    args.runtime_root = str(runtime_root)
    args.wake_timeout_seconds = 15.0
    args.once = False
    args.error_backoff_seconds = 15
    calls: list[int] = []
    observed_statuses: list[str] = []
    delays: list[float] = []
    now = [1000.0]

    def sleep(seconds: float) -> None:
        delays.append(seconds)
        now[0] += seconds

    def fake_wake(*_a, **_kw):
        calls.append(1)
        call_no = len(calls)
        if recover and call_no >= 2:
            (runtime_root / "benchmark-pending-turn.json").unlink(missing_ok=True)
            return CappedProcessResult(returncode=0, stdout=b'{"mode":"turn","ok":true,"timed_out":false}', failure_kind=None)
        stdout = _write_uncommitted_replan_host_failure_artifacts(
            runtime_root,
            failure_kind=failure_kind,
            attempt=call_no,
        )
        return CappedProcessResult(returncode=1, stdout=stdout, failure_kind=None)

    def quota(*_a, **_kw):
        if recover and len(calls) >= 2:
            return _hint_payload(should_run=False, local_scheduler_directive="stop")
        return _replan(runtime_root)

    monkeypatch.setattr(worker, "_run_wake", fake_wake)
    monkeypatch.setattr(worker, "run_quota_should_run", quota)
    monkeypatch.setattr(
        worker,
        "_observe_worker_replan",
        lambda _p, _a, _att, status: observed_statuses.append(status) if status else None,
    )
    rc = worker.run_worker(args, sleep=sleep, clock=lambda: now[0])
    state = json.loads(Path(args.state_file).read_text())
    assert len(state["replan_attempts"]) == 1
    attempt = state["replan_attempts"][0]
    assert attempt["obligation_id"] == "replan-1111111111111111"
    if recover:
        assert rc == 0
        assert len(calls) == 2
        assert attempt["status"] == "returned"
        assert "resume_turn_key" not in attempt
        assert "not_before" not in attempt
        assert observed_statuses == []
        assert delays == [expected_first_backoff]
    else:
        assert rc == 2
        assert len(calls) == max_calls
        assert attempt["status"] == "unknown"
        assert "resume_turn_key" not in attempt
        assert "not_before" not in attempt
        assert observed_statuses == ["replan_outcome_unknown", "replan_outcome_unknown"]


def test_turn_replan_retryable_host_failure_preserves_backoff_deadline_across_restart(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.extensions.process_runtime import CappedProcessResult
    from tests.test_external_scheduler_worker import _args

    runtime_root = tmp_path / "runtime"
    state_file = tmp_path / "state.json"
    args = _args(fake_cli=tmp_path / "unused", state_file=state_file, wake_cmd="unused")
    args.runtime_root = str(runtime_root)
    args.wake_timeout_seconds = 15.0
    args.error_backoff_seconds = 15
    calls: list[int] = []
    now = [1000.0]
    delays: list[float] = []

    def sleep(seconds: float) -> None:
        delays.append(seconds)
        now[0] += seconds

    def fake_wake(*_a, **_kw):
        calls.append(1)
        if len(calls) >= 2:
            (runtime_root / "benchmark-pending-turn.json").unlink(missing_ok=True)
            return CappedProcessResult(returncode=0, stdout=b'{"mode":"turn","ok":true,"timed_out":false}', failure_kind=None)
        stdout = _write_uncommitted_replan_host_failure_artifacts(
            runtime_root,
            failure_kind="provider_overloaded",
            attempt=1,
        )
        return CappedProcessResult(returncode=1, stdout=stdout, failure_kind=None)

    def quota(*_a, **_kw):
        if len(calls) >= 2:
            return _hint_payload(should_run=False, local_scheduler_directive="stop")
        return _replan(runtime_root)

    monkeypatch.setattr(worker, "_run_wake", fake_wake)
    monkeypatch.setattr(worker, "run_quota_should_run", quota)

    # 1. Process 1 fails on provider_overloaded (30s backoff) and exits before waiting (--once):
    args.once = True
    assert worker.run_worker(args, sleep=sleep, clock=lambda: now[0]) == 1
    assert len(calls) == 1
    assert delays == []
    saved = json.loads(state_file.read_text(encoding="utf-8"))
    assert saved["replan_attempts"][0]["not_before"] == 1030.0

    # 2. Restarting immediately with --once at t=1000.0 refuses early dispatch:
    assert worker.run_worker(args, sleep=sleep, clock=lambda: now[0]) == 2
    assert len(calls) == 1
    assert delays == []

    # 3. Stop directive at t=1005.0 still exits 0 immediately without waiting on not_before:
    now[0] = 1005.0
    monkeypatch.setattr(
        worker,
        "run_quota_should_run",
        lambda *_a, **_kw: _hint_payload(should_run=False, local_scheduler_directive="stop"),
    )
    args.once = False
    assert worker.run_worker(args, sleep=sleep, clock=lambda: now[0]) == 0
    assert len(calls) == 1
    assert delays == []

    # 4. Restarting continuous worker at t=1010.0 waits remaining 20s before resuming original Turn:
    now[0] = 1010.0
    monkeypatch.setattr(worker, "run_quota_should_run", quota)
    assert worker.run_worker(args, sleep=sleep, clock=lambda: now[0]) == 0
    assert len(calls) == 2
    assert delays == [20.0]
    assert now[0] == 1030.0
    final_state = json.loads(state_file.read_text(encoding="utf-8"))
    assert final_state["replan_attempts"][0]["status"] == "returned"
    assert "not_before" not in final_state["replan_attempts"][0]
    assert "resume_turn_key" not in final_state["replan_attempts"][0]


def test_turn_replan_restart_during_backoff_still_fails_closed_on_tampered_journal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.control_plane.turn_driver.journal_store import turn_journal_path
    from loopx.extensions.process_runtime import CappedProcessResult
    from tests.test_external_scheduler_worker import _args

    runtime_root = tmp_path / "runtime"
    state_file = tmp_path / "state.json"
    turn_key = "sha256:" + "f" * 64
    args = _args(fake_cli=tmp_path / "unused", state_file=state_file, wake_cmd="unused")
    args.runtime_root = str(runtime_root)
    args.once = True
    now = [1000.0]
    delays: list[float] = []

    def first_wake(*_a, **_kw):
        stdout = _write_uncommitted_replan_host_failure_artifacts(
            runtime_root,
            failure_kind="provider_overloaded",
            attempt=1,
            turn_key=turn_key,
        )
        return CappedProcessResult(returncode=1, stdout=stdout, failure_kind=None)

    monkeypatch.setattr(worker, "_run_wake", first_wake)
    monkeypatch.setattr(worker, "run_quota_should_run", lambda *_a, **_kw: _replan(runtime_root))
    assert worker.run_worker(args, sleep=delays.append, clock=lambda: now[0]) == 1

    # Exhaust retry budget in the persisted Turn journal before backoff expires:
    jpath = turn_journal_path(runtime_root, goal_id="goal", turn_key=turn_key)
    journal = json.loads(jpath.read_text(encoding="utf-8"))
    journal["host_attempt_count"] = 3
    journal["host_failure"]["attempt"] = 3
    jpath.write_text(json.dumps(journal), encoding="utf-8")

    args.once = False
    assert worker.run_worker(args, sleep=delays.append, clock=lambda: now[0]) == 2
    assert delays == []


@pytest.mark.parametrize(
    ("failure_kind", "reason", "budget_exhausted"),
    [
        ("unknown", "codex_cli_unknown", False),
        ("provider_overloaded", "codex_cli_stop_unconfirmed", False),
        ("auth_failed", "codex_cli_auth_failed", False),
        ("quota_exhausted", "codex_cli_quota_exhausted", False),
        ("output_budget_exhausted", "codex_cli_output_budget_exhausted", False),
        ("executor_timeout", "codex_cli_timeout", True),
    ],
)
def test_turn_replan_non_retryable_or_unconfirmed_host_failure_fails_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure_kind: str,
    reason: str,
    budget_exhausted: bool,
) -> None:
    from loopx.extensions.process_runtime import CappedProcessResult
    from tests.test_external_scheduler_worker import _args

    runtime_root = tmp_path / "runtime"
    args = _args(fake_cli=tmp_path / "unused", state_file=tmp_path / "state.json", wake_cmd="unused")
    args.runtime_root = str(runtime_root)
    args.wake_timeout_seconds = 15.0
    args.once = False
    args.error_backoff_seconds = 15
    calls: list[int] = []
    observed_statuses: list[str] = []

    def fake_wake(*_a, **_kw):
        calls.append(1)
        stdout = _write_uncommitted_replan_host_failure_artifacts(
            runtime_root,
            failure_kind=failure_kind,
            attempt=1,
            reason=reason,
            budget_exhausted=budget_exhausted,
        )
        return CappedProcessResult(returncode=1, stdout=stdout, failure_kind=None)

    monkeypatch.setattr(worker, "_run_wake", fake_wake)
    monkeypatch.setattr(worker, "run_quota_should_run", lambda *_a, **_kw: _replan(runtime_root))
    monkeypatch.setattr(
        worker,
        "_observe_worker_replan",
        lambda _p, _a, _att, status: observed_statuses.append(status) if status else None,
    )
    assert worker.run_worker(args, sleep=lambda _s: None) == 2
    assert len(calls) == 1
    assert observed_statuses == ["replan_outcome_unknown", "replan_outcome_unknown"]


def test_builtin_host_error_transports_quota_reset_seconds_through_executor() -> None:
    from loopx.control_plane.turn_driver.executor import _run_host_runner
    from loopx.control_plane.turn_driver.host_failure import BuiltInHostError, failure_quota_reset_seconds

    hint = failure_quota_reset_seconds(
        {"failure_kind": "quota_exhausted"},
        reason="Usage limit exceeded; resets in 20m",
        failure_kind="quota_exhausted",
    )
    assert hint == 1200

    def failing_runner(_req):
        raise BuiltInHostError(
            "codex_cli_quota_exhausted",
            failure_kind="quota_exhausted",
            quota_reset_seconds=hint,
        )

    obs = _run_host_runner({}, runner=failing_runner)
    assert obs["ok"] is False
    assert obs["failure_kind"] == "quota_exhausted"
    assert obs["quota_reset_seconds"] == 1200


@pytest.mark.parametrize(
    ("failure_kind", "attempt", "quota_reset_seconds", "quota_spent", "expected_backoff"),
    [
        ("quota_exhausted", 1, 1200, False, 1200),
        ("quota_exhausted", 1, 5, False, 600),
        ("quota_exhausted", 2, None, False, 1200),
        ("rate_limited", 1, None, False, 60),
        ("rate_limited", 3, None, False, None),
        ("unknown", 1, None, False, None),
        ("quota_exhausted", 1, 1200, True, None),
    ],
)
def test_turn_work_host_failure_backoff_reuses_ts_quota_cooldown_and_guards(
    failure_kind: str,
    attempt: int,
    quota_reset_seconds: int | None,
    quota_spent: bool,
    expected_backoff: int | None,
) -> None:
    from loopx.control_plane.turn_driver.host_failure import build_host_failure_record
    from loopx.extensions.process_runtime import CappedProcessResult

    turn_exec: dict[str, object] = {
        "ok": False,
        "schema_version": "loopx_turn_execution_v0",
        "status": "failed",
        "result_kind": "host_failure",
        "reason": f"codex_cli_{failure_kind}",
        "quota_slot_spend_count": 1 if quota_spent else 0,
        "host_failure": build_host_failure_record(failure_kind, attempt=attempt),
        "effects": {
            "host_invoked": True,
            "state_written": False,
            "quota_spent": quota_spent,
            "scheduler_acknowledged": False,
        },
    }
    if quota_reset_seconds is not None:
        turn_exec["quota_reset_seconds"] = quota_reset_seconds
    stdout = json.dumps(
        {
            "mode": "turn",
            "ok": False,
            "timed_out": False,
            "turn_execution": turn_exec,
        }
    ).encode("utf-8")
    result = CappedProcessResult(returncode=1, stdout=stdout, failure_kind=None)
    assert worker._turn_work_host_failure_backoff(result) == expected_backoff


@pytest.mark.parametrize(
    ("failure_kind", "quota_reset_seconds", "expected_total_wait"),
    [
        ("quota_exhausted", 1200, 1200.0),
        ("rate_limited", None, 60.0),
    ],
)
def test_turn_work_host_failure_preserves_cooldown_across_restart_and_isolates_other_work(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure_kind: str,
    quota_reset_seconds: int | None,
    expected_total_wait: float,
) -> None:
    from loopx.control_plane.turn_driver.host_failure import build_host_failure_record
    from loopx.extensions.process_runtime import CappedProcessResult
    from tests.test_external_scheduler_worker import _args

    runtime_root = tmp_path / "runtime"
    state_file = tmp_path / "state.json"
    args = _args(fake_cli=tmp_path / "unused", state_file=state_file, wake_cmd="unused")
    args.runtime_root = str(runtime_root)
    args.error_backoff_seconds = 15

    now = [1000.0]
    delays: list[float] = []
    wake_times: list[float] = []

    def sleep(seconds: float) -> None:
        delays.append(seconds)
        now[0] += seconds

    def _work_payload(todo_id: str) -> dict[str, object]:
        return {
            **_hint_payload(should_run=True),
            "effective_action": "normal_run",
            "goal_id": "goal",
            "runtime_root": str(runtime_root),
            "agent_identity": {"agent_id": "agent"},
            "selected_todo": {"todo_id": todo_id},
        }

    turn_exec: dict[str, object] = {
        "ok": False,
        "schema_version": "loopx_turn_execution_v0",
        "status": "failed",
        "result_kind": "host_failure",
        "reason": f"codex_cli_{failure_kind}",
        "quota_slot_spend_count": 0,
        "host_failure": build_host_failure_record(failure_kind, attempt=1),
        "effects": {
            "host_invoked": True,
            "state_written": False,
            "quota_spent": False,
            "scheduler_acknowledged": False,
        },
    }
    if quota_reset_seconds is not None:
        turn_exec["quota_reset_seconds"] = quota_reset_seconds
    fail_stdout = json.dumps(
        {"mode": "turn", "ok": False, "timed_out": False, "turn_execution": turn_exec}
    ).encode("utf-8")

    # 1. Process 1 fails on ordinary mode=turn work and is interrupted after 1s (simulated via --once).
    def first_wake(*_a, **_kw):
        wake_times.append(now[0])
        return CappedProcessResult(returncode=1, stdout=fail_stdout, failure_kind=None)

    monkeypatch.setattr(worker, "_run_wake", first_wake)
    monkeypatch.setattr(worker, "run_quota_should_run", lambda *_a, **_kw: _work_payload("todo-a"))
    args.once = True
    assert worker.run_worker(args, sleep=sleep, clock=lambda: now[0]) == 1
    assert wake_times == [1000.0]
    saved = json.loads(state_file.read_text(encoding="utf-8"))
    assert saved["turn_work_backoff"]["not_before"] == 1000.0 + expected_total_wait
    assert saved["turn_work_backoff"]["work_identity"]["todo_id"] == "todo-a"

    # 2. Restarting 1s later for the SAME work refuses early dispatch under --once (remaining 1199s / 59s).
    now[0] = 1001.0
    assert worker.run_worker(args, sleep=sleep, clock=lambda: now[0]) == 2
    assert wake_times == [1000.0]

    # 3. Stop directive while cooldown is active exits 0 immediately without waiting.
    monkeypatch.setattr(
        worker,
        "run_quota_should_run",
        lambda *_a, **_kw: _hint_payload(should_run=False, local_scheduler_directive="stop"),
    )
    args.once = False
    assert worker.run_worker(args, sleep=sleep, clock=lambda: now[0]) == 0
    assert delays == []

    # 4. Different work (todo-b) is NOT blocked by todo-a's cooldown.
    other_wakes: list[float] = []

    def ok_wake(*_a, **_kw):
        other_wakes.append(now[0])
        return CappedProcessResult(returncode=0, stdout=b'{"mode":"turn","ok":true,"timed_out":false}', failure_kind=None)

    monkeypatch.setattr(worker, "_run_wake", ok_wake)
    monkeypatch.setattr(worker, "run_quota_should_run", lambda *_a, **_kw: _work_payload("todo-b"))
    args.once = True
    assert worker.run_worker(args, sleep=sleep, clock=lambda: now[0]) == 0
    assert other_wakes == [1001.0]
    assert json.loads(state_file.read_text())["turn_work_backoff"] == saved["turn_work_backoff"]

    # 5. Restarting continuous worker at t=1001.0 for todo-a waits remaining time until t=1000+expected_total_wait.
    def recover_wake(*_a, **_kw):
        wake_times.append(now[0])
        return CappedProcessResult(returncode=0, stdout=b'{"mode":"turn","ok":true,"timed_out":false}', failure_kind=None)

    def quota_recover(*_a, **_kw):
        if len(wake_times) >= 2:
            return _hint_payload(should_run=False, local_scheduler_directive="stop")
        return _work_payload("todo-a")

    monkeypatch.setattr(worker, "_run_wake", recover_wake)
    monkeypatch.setattr(worker, "run_quota_should_run", quota_recover)
    args.once = False
    assert worker.run_worker(args, sleep=sleep, clock=lambda: now[0]) == 0
    assert wake_times == [1000.0, 1000.0 + expected_total_wait]
    assert sum(delays) == pytest.approx(expected_total_wait - 1.0)
    final_state = json.loads(state_file.read_text(encoding="utf-8"))
    assert "turn_work_backoff" not in final_state


@pytest.mark.parametrize("mismatch", [
    None, "pending", "effect", "obligation", "attempt", "replayed", "missing", "prior", "wake", "boolean",
])
def test_quota_replan_keeps_only_original_settlement_locator(tmp_path, monkeypatch, mismatch):
    from loopx.control_plane.turn_driver.journal_store import turn_journal_path
    from loopx.extensions.process_runtime import CappedProcessResult
    from tests.test_external_scheduler_worker import _args

    root = tmp_path / "runtime"
    args = _args(fake_cli=tmp_path / "unused", state_file=tmp_path / "state.json", wake_cmd="unused")
    args.runtime_root = str(root)
    payload = _replan(root)
    obligation = payload["autonomous_replan_obligation"]["obligation_id"]
    identity = worker.SettlementIdentity("goal", "agent", None, "wake-1", obligation)
    data = json.loads(_write_uncommitted_replan_host_failure_artifacts(
        root, failure_kind="quota_exhausted", reason="codex_cli_quota_exhausted",
    ))
    turn = data["turn_execution"]
    turn.update(replayed=mismatch == "replayed", dry_run=False)
    path = turn_journal_path(root, goal_id="goal", turn_key=turn["resume_turn_key"])
    journal = json.loads(path.read_bytes())
    turn["receipt"]["settlement_effect_id"] = identity.effect_id
    journal["receipt"] = deepcopy(turn["receipt"])
    original = identity.as_dict()
    journal["plan"] = {"transaction": {"turn_instance_id": "wake-1", "settlement_plan": {"identity": original}}}
    if mismatch == "pending":
        pending = root / "benchmark-pending-turn.json"
        pending.write_text(json.dumps({**json.loads(pending.read_bytes()), "turn_instance_id": "other"}))
    elif mismatch == "effect":
        turn["receipt"]["settlement_effect_id"] = "other"
    elif mismatch == "obligation":
        original["replan_obligation_id"] = "replan-2222222222222222"
    elif mismatch == "attempt":
        journal["host_attempt_count"] = 2
    elif mismatch == "wake":
        data["turn_instance_id"] = "other"
    elif mismatch == "boolean":
        journal["host_attempt_count"] = True
    elif mismatch == "prior":
        prior = worker.SettlementIdentity("goal", "agent", None, "wake-2", obligation).as_dict()
        payload["heartbeat_receipt"] = {"settlement_identity": prior}
    if mismatch == "missing":
        path.unlink()
    else:
        path.write_text(json.dumps(journal))

    wakes = []

    def wake(*args, **kwargs):
        wakes.append(True)
        return CappedProcessResult(returncode=1, stdout=json.dumps(data).encode(), failure_kind=None)

    monkeypatch.setattr(worker, "_run_wake", wake)
    monkeypatch.setattr(worker, "run_quota_should_run", lambda *a, **kw: payload)
    monkeypatch.setattr(worker, "_observe_worker_replan", lambda *a: None)
    monkeypatch.setattr(worker, "read_heartbeat_settlement", lambda *a, **kw: None)
    assert worker.run_worker(args) == 1
    saved, = worker._load_state(Path(args.state_file))["replan_attempts"]
    assert saved["status"] == "unknown" and "resume_turn_key" not in saved
    assert saved.get("settlement_identity") == (
        prior if mismatch == "prior" else identity.as_dict() if mismatch is None else None
    )
    assert worker.run_worker(args) == 2
    assert wakes == [True]
