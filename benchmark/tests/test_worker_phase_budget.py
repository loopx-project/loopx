"""A phase deadline stops dispatch without certifying the interrupted work."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import socket
import sys
import time
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from benchmark.runtime import worker
from benchmark.tests.test_shared_codex_runtime import worker_env
from loopx.global_registry import sync_project_registry_to_global
from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime
from tests.control_plane.host_process_fixture import write_python_host_fixture
from tests.control_plane import test_quota_settlement_cli as fixture


def _phase_worker(tmp_path, monkeypatch, *, work_seconds=1, independent=None,
                  output="identity"):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[2]))
    project, runtime, source = fixture._write_fixture(tmp_path)
    fixture._initialize_fixture_authority(project, runtime, provider="sqlite")
    assert sync_project_registry_to_global(
        registry_path=source, runtime_root_override=str(runtime), goal_id=fixture.GOAL_ID)["ok"]
    env = worker_env(project)
    skills = tmp_path / "skills"
    skills.mkdir()
    env.update(LOOPX_ITERATION_CONTEXT="resume", LOOPX_TASK_ENTRY="seeded-todo",
        LOOPX_TASK_STAGE="execute", LOOPX_SHARED_SKILLS=str(skills),
        LOOPX_RUNTIME_ROOT=str(runtime), LOOPX_REGISTRY=str(runtime / "registry.global.json"),
        LOOPX_GOAL_ID=fixture.GOAL_ID, LOOPX_AGENT_ID=fixture.AGENT_ID)
    env["LOOPX_CLI"] = str(write_python_host_fixture(tmp_path / "loopx-cli",
        f"#!{sys.executable}\nfrom loopx.cli import main\nraise SystemExit(main())\n"))
    state = project / json.loads(source.read_text())["goals"][0]["state_file"]
    clock = [1000.0]
    monkeypatch.setattr(worker, "time", SimpleNamespace(
        time=lambda: clock[0], time_ns=time.time_ns, monotonic=time.monotonic))
    monkeypatch.setattr(worker, "heartbeat_body", lambda *a, **kw: "synthetic work")
    env.update(LOOPX_PHASE_DEADLINE_EPOCH=str(1000 + work_seconds), LOOPX_EXECUTION_MODE="heartbeat")
    env.pop("LOOPX_CODEX_TURN_TIMEOUT_SEC", None)
    if independent is not None:
        env["LOOPX_CODEX_TURN_TIMEOUT_SEC"] = str(independent)
    Path(env["CODEX_BIN"]).write_text(f"#!{sys.executable}\n" + f"""
import json,os,pathlib,sys,time
pathlib.Path('pid').write_text(str(os.getpid()))
with pathlib.Path('native-starts').open('a') as marker: marker.write('native\\n')
if {output!r} != 'missing_identity':
    print(json.dumps({{'type':'thread.started','thread_id':'original-native'}}),flush=True)
    pathlib.Path('native-ready').write_text('ready', encoding='utf-8')
sys.stdin.read()
if {output!r} in ('auth_failure','capacity_failure'):
    code = 'invalid_api_key' if {output!r} == 'auth_failure' else 'model_at_capacity'
    print(json.dumps({{'type':'turn.failed','error':{{'code':code}}}}),flush=True)
    sys.exit(1)
if {output!r} == 'success':
    print(json.dumps({{'type':'turn.completed'}}),flush=True)
    sys.exit(0)
print('{{"type":',end='',flush=True)
if {output!r} == 'truncated_failure': sys.exit(1)
time.sleep(60)
""")
    original = worker.child_process

    @contextmanager
    def tracked(*args, **kwargs):
        with original(*args, **kwargs) as process:
            # Observe the actual owned child even when a deadline prevents the
            # synthetic interpreter from writing its first fixture marker.
            (project / "owned-pid").write_text(str(process.pid))
            yield process

    monkeypatch.setattr(worker, "child_process", tracked)
    return env, project, runtime, source, state, clock


def _receipt(env):
    paths = list(Path(env["LOOPX_WAKE_LOG_DIR"]).glob("*/receipt.json"))
    assert len(paths) == 1
    return json.loads(paths[0].read_text())


def _assert_reaped(project):
    # In-process fixtures observe the parent's child handle; subprocess CLI
    # fixtures report their own PID before executing any synthetic work.
    path = project / "owned-pid"
    if not path.exists():
        path = project / "pid"
    with pytest.raises(ProcessLookupError):
        os.kill(int(path.read_text()), 0)


def _listen_without_capture(monkeypatch):
    from benchmark.runtime.checkpoint_wake import CheckpointWake
    listeners = []
    def listen(self):
        # Exercise the real polling transport without requesting a capture or
        # weakening its checkpoint declaration/participant qualification.
        self.listener = self.stack.enter_context(socket.socket())
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(1)
        listeners.append(self.listener)
        return self
    monkeypatch.setattr(CheckpointWake, "__enter__", listen)
    return listeners


def test_heartbeat_can_use_a_positive_allowance_smaller_than_the_old_reserve(tmp_path, monkeypatch):
    env, project, *_ = _phase_worker(tmp_path, monkeypatch, work_seconds=140, output="success")
    deadline = env["LOOPX_PHASE_DEADLINE_EPOCH"]
    receipt = worker.run_once(env)
    assert receipt["host_invoked"] and receipt["ok"]
    assert not receipt.get("budget_exhausted")
    assert env["LOOPX_PHASE_DEADLINE_EPOCH"] == deadline
    assert (project / "native-starts").read_text().splitlines() == ["native"]
    _assert_reaped(project)


@pytest.mark.parametrize("listener", [False, True])
def test_started_phase_timeout_is_budget_stop_and_preserves_partial_output(tmp_path, monkeypatch, listener):
    env, project, _runtime, _source, state, _clock = _phase_worker(
        tmp_path, monkeypatch, work_seconds=3)
    if listener:
        _listen_without_capture(monkeypatch)
    before = state.read_bytes()
    receipt = worker.run_once(env)
    assert receipt.get("budget_exhausted") is True
    assert receipt["timed_out"] is True and receipt["ok"] is False
    assert receipt["host_invoked"] is True and "host_failure" not in receipt
    assert receipt["session"]["session_id"] == "original-native"
    assert state.read_bytes() == before  # No fabricated work completion or spend.
    stdout = next(Path(env["LOOPX_WAKE_LOG_DIR"]).glob("*/stdout.jsonl"))
    assert stdout.read_text().endswith('{"type":')
    _assert_reaped(project)


def test_preparation_and_admission_consume_original_phase_budget(tmp_path, monkeypatch):
    env, project, *_rest, clock = _phase_worker(tmp_path, monkeypatch)
    original = worker.child_process
    timeouts = []
    def prepare_body(*a, **kw):
        clock[0] += .2
        return "synthetic work"
    @contextmanager
    def admitted(*a, **kw):
        with original(*a, **kw) as process:
            # Native fixture startup is independent of this test's virtual
            # admission cost and the original .5s communication allowance.
            ready_deadline = time.monotonic() + 5
            while not (project / "native-ready").exists():
                assert process.poll() is None
                assert time.monotonic() < ready_deadline, "native fixture did not start"
                time.sleep(.01)
            clock[0] += .3
            communicate = process.communicate
            def wait(**kwargs):
                timeouts.append(kwargs["timeout"])
                return communicate(**kwargs)
            process.communicate = wait
            yield process
    monkeypatch.setattr(worker, "heartbeat_body", prepare_body)
    monkeypatch.setattr(worker, "child_process", admitted)
    original_deadline = env["LOOPX_PHASE_DEADLINE_EPOCH"]
    assert worker.run_once(env).get("budget_exhausted") is True
    assert timeouts == [pytest.approx(.5)]
    # Re-entry keeps the same absolute clock, without adding a fresh allowance.
    clock[0] = 1002
    assert worker.run_once(env)["host_invoked"] is False
    assert env["LOOPX_PHASE_DEADLINE_EPOCH"] == original_deadline
    assert (project / "native-starts").read_text().splitlines() == ["native"]
    _assert_reaped(project)


def test_independent_earlier_timeout_stays_unknown(tmp_path, monkeypatch):
    env, project, *_ = _phase_worker(tmp_path, monkeypatch, work_seconds=300, independent=.4)
    original = worker.child_process

    @contextmanager
    def started(*args, **kwargs):
        with original(*args, **kwargs) as process:
            # Qualify the independent communication timeout, as the adjacent
            # phase-budget test does, without timing cold interpreter startup.
            ready_deadline = time.monotonic() + 5
            while not (project / "native-ready").exists():
                assert process.poll() is None
                assert time.monotonic() < ready_deadline, "native fixture did not start"
                time.sleep(.01)
            yield process

    monkeypatch.setattr(worker, "child_process", started)
    receipt = worker.run_once(env)
    assert receipt["timed_out"] and not receipt["ok"]
    assert not receipt.get("budget_exhausted")
    assert receipt["host_failure"]["kind"] == "unknown"
    assert receipt["host_failure"]["retryable"] is False
    _assert_reaped(project)


@pytest.mark.parametrize("after_preparation", [False, True])
def test_exhausted_phase_never_starts_host(tmp_path, monkeypatch, after_preparation):
    env, project, *_rest, clock = _phase_worker(
        tmp_path, monkeypatch, work_seconds=1 if after_preparation else 0)
    if after_preparation:
        def prepare_body(*a, **kw):
            clock[0] += 2
            return "synthetic work"
        monkeypatch.setattr(worker, "heartbeat_body", prepare_body)
    receipt = worker.run_once(env)
    assert receipt.get("budget_exhausted") is True and receipt["ok"]
    assert receipt["host_invoked"] is False
    assert not (project / "native-starts").exists()


@pytest.mark.parametrize(("output", "failure", "retryable"), [
    ("auth_failure", "auth_failed", False),
    ("capacity_failure", "provider_capacity", True),
    ("truncated_failure", "unknown", False),
])
def test_phase_cap_does_not_hide_completed_failure(tmp_path, monkeypatch, output, failure, retryable):
    env, _project, *_ = _phase_worker(tmp_path, monkeypatch, work_seconds=30, output=output)
    receipt = worker.run_once(env)
    assert not receipt["ok"] and receipt["return_code"] == 1
    assert not receipt.get("budget_exhausted")
    assert receipt["host_failure"]["kind"] == failure
    assert receipt["host_failure"]["retryable"] is retryable


def test_host_success_before_phase_cap_is_ordinary_success(tmp_path, monkeypatch):
    env, _project, *_ = _phase_worker(tmp_path, monkeypatch, work_seconds=30, output="success")
    receipt = worker.run_once(env)
    assert receipt["ok"] and receipt["return_code"] == 0
    assert not receipt.get("budget_exhausted") and "host_failure" not in receipt


def test_budget_expiry_cannot_repair_missing_session_identity(tmp_path, monkeypatch):
    env, project, *_ = _phase_worker(tmp_path, monkeypatch, output="missing_identity")
    with pytest.raises(RuntimeError, match="session identity"):
        worker.run_once(env)
    assert not _receipt(env)["ok"] and "session identity" in _receipt(env)["error"]
    _assert_reaped(project)


def test_setup_timeout_is_not_a_phase_stop(tmp_path, monkeypatch):
    import subprocess
    env, project, *_ = _phase_worker(tmp_path, monkeypatch, work_seconds=1)
    def setup_failure(*a, **kw):
        raise subprocess.TimeoutExpired("renderer", .01)
    monkeypatch.setattr(worker, "heartbeat_body", setup_failure)
    receipt = worker.run_once(env)
    assert receipt["timed_out"] and not receipt.get("budget_exhausted")
    assert receipt["host_failure"]["kind"] == "unknown"
    assert not (project / "native-starts").exists()


def test_checkpoint_internal_timeout_is_not_reclassified_after_deadline(tmp_path, monkeypatch):
    import subprocess
    from benchmark.runtime import checkpoint_wake
    env, project, *_ = _phase_worker(tmp_path, monkeypatch, work_seconds=.5)
    listeners = _listen_without_capture(monkeypatch)
    original_select = checkpoint_wake.select.select
    injected = []
    clock = [0.0]
    monkeypatch.setattr(checkpoint_wake, "time", SimpleNamespace(
        monotonic=lambda: clock[0], time=time.time))
    def unrelated_timeout(read, write, errors, timeout=None):
        if listeners and read == [listeners[0]]:
            injected.append(True)
            clock[0] = 1  # Past this transport's .5s phase cap.
            raise subprocess.TimeoutExpired("independent transport", .01)
        return original_select(read, write, errors, timeout)
    monkeypatch.setattr(checkpoint_wake.select, "select", unrelated_timeout)
    try:
        receipt = worker.run_once(env)
    except RuntimeError as error:
        # A child interrupted before its first event also fails identity
        # confirmation. That stronger failure must not become a budget stop.
        assert "session identity" in str(error)
        receipt = _receipt(env)
    assert injected == [True]
    assert receipt["timed_out"] and not receipt.get("budget_exhausted")
    assert receipt["host_failure"]["kind"] == "unknown"
    if (project / "pid").exists():
        _assert_reaped(project)


def test_phase_stop_cli_replays_scheduler_stop_without_new_host(tmp_path, monkeypatch, capsys):
    from tests import test_external_scheduler_worker as scheduler_fixture
    scheduler = scheduler_fixture.worker
    env, project, *_ = _phase_worker(tmp_path, monkeypatch)
    # Real worker CLI/child and real scheduler transport. Only the renderer and
    # worker clock are synthetic; session binding/current admission remain real.
    entry = tmp_path / "phase_worker.py"
    entry.write_text("from types import SimpleNamespace\nimport time\n"
        "from benchmark.runtime import worker\n"
        "worker.time=SimpleNamespace(time=lambda:1000.0,time_ns=time.time_ns,monotonic=time.monotonic)\n"
        "worker.heartbeat_body=lambda *a,**kw:'synthetic work'\n"
        "raise SystemExit(worker.main())\n")
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    args, _ = scheduler_fixture._guarded_host(tmp_path / "scheduler")
    args.wake_cmd = shlex.join([sys.executable, str(entry)])
    args.wake_stop_exit_code = 75
    args.wake_timeout_seconds = None
    monkeypatch.setattr(scheduler, "run_quota_should_run",
        lambda *a, **kw: scheduler_fixture._hint_payload(should_run=True))
    assert scheduler.run_worker(args) == 0
    assert scheduler.run_worker(args) == 0
    assert (project / "native-starts").read_text().splitlines() == ["native"]
    receipt = _receipt(env)
    assert receipt.get("budget_exhausted") is True and receipt["ok"] is False
    assert "goal_complete=false" in capsys.readouterr().out
    _assert_reaped(project)


@pytest.mark.parametrize("listener", [False, True])
@pytest.mark.parametrize("independent", [None, 3])
def test_input_backpressure_obeys_selected_deadline(tmp_path, monkeypatch, listener, independent):
    env, project, *_ = _phase_worker(tmp_path, monkeypatch, work_seconds=6, independent=independent)
    monkeypatch.setattr(worker, "heartbeat_body", lambda *a, **kw: "x" * 262144)
    if listener:
        _listen_without_capture(monkeypatch)
    Path(env["CODEX_BIN"]).write_text(f"#!{sys.executable}\n" + """
import json,os,pathlib,sys,time
pathlib.Path('pid').write_text(str(os.getpid()))
print(json.dumps({'type':'thread.started','thread_id':'original-native'}),flush=True)
time.sleep(10)
pathlib.Path('late-input-read').write_text('reached')
sys.stdin.read()
time.sleep(60)
""")
    receipt = worker.run_once(env)
    _assert_reaped(project)
    assert receipt["timed_out"] and not receipt["ok"]
    assert receipt["session"]["session_id"] == "original-native"
    assert not (project / "late-input-read").exists()
    if independent is None:
        assert receipt.get("budget_exhausted") is True
        assert "host_failure" not in receipt
    else:
        assert not receipt.get("budget_exhausted")
        assert receipt["host_failure"]["kind"] == "unknown"


@pytest.mark.parametrize("early_failure", [False, True])
def test_checkpoint_large_input_delivers_utf8_eof_or_preserves_early_failure(
        tmp_path, monkeypatch, early_failure):
    import hashlib
    env, project, *_ = _phase_worker(tmp_path, monkeypatch, work_seconds=30)
    body = "完整输入\n" * 65536
    expected = hashlib.sha256(body.encode()).hexdigest()
    monkeypatch.setattr(worker, "heartbeat_body", lambda *a, **kw: body)
    _listen_without_capture(monkeypatch)
    Path(env["CODEX_BIN"]).write_text(f"#!{sys.executable}\n" + f"""
import hashlib,json,os,pathlib,sys
pathlib.Path('pid').write_text(str(os.getpid()))
print(json.dumps({{'type':'thread.started','thread_id':'original-native'}}),flush=True)
if {early_failure!r}:
    print(json.dumps({{'type':'turn.failed','error':{{'code':'invalid_api_key'}}}}),flush=True)
    sys.exit(1)
assert hashlib.sha256(sys.stdin.buffer.read()).hexdigest() == {expected!r}
print(json.dumps({{'type':'turn.completed'}}),flush=True)
""")
    receipt = worker.run_once(env)
    _assert_reaped(project)
    assert not receipt.get("budget_exhausted") and not receipt["timed_out"]
    if early_failure:
        assert not receipt["ok"] and receipt["return_code"] == 1
        assert receipt["host_failure"]["kind"] == "auth_failed"
    else:
        assert receipt["ok"] and receipt["return_code"] == 0
        assert "host_failure" not in receipt


def _run_turn_execute_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cli_payload: dict[str, object],
) -> tuple[dict[str, object], Path]:
    env, project, runtime, *_ = _phase_worker(tmp_path, monkeypatch, work_seconds=300)
    monkeypatch.setenv("LOOPX_EXECUTION_MODE", "turn")
    env.pop("LOOPX_PHASE_DEADLINE_EPOCH", None)
    env.update(
        LOOPX_EXECUTION_MODE="turn",
        LOOPX_TASK_STAGE="execute",
        LOOPX_TASK_ENTRY="loopx-planned",
        LOOPX_VALIDATION_COMMAND_JSON=json.dumps([sys.executable, "-c", "raise SystemExit(0)"]),
    )
    Path(env["LOOPX_CLI"]).write_text(
        f"#!{sys.executable}\n"
        f"import json, sys\n"
        f"print(json.dumps({cli_payload!r}))\n"
        f"raise SystemExit(0 if {bool(cli_payload.get('ok'))!r} else 1)\n",
        encoding="utf-8",
    )
    os.chmod(env["LOOPX_CLI"], 0o755)
    receipt = worker.run_once(env)
    return receipt, runtime / "benchmark-pending-turn.json"


@pytest.mark.parametrize(
    "error_code",
    ["goal_launch_not_allowed", "current_turn_selection_changed", "current_turn_work_changed"],
)
def test_turn_predispatch_superseded_rejection_retires_pending_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error_code: str,
) -> None:
    turn_key = "sha256:" + "a" * 64
    payload = {
        "ok": False,
        "schema_version": "loopx_turn_execution_v0",
        "mode": "run_once",
        "error_code": error_code,
        "error": f"first-party Host runtime rejected: {error_code}",
        "resume_turn_key": turn_key,
        "effects": {
            "host_invoked": False,
            "state_written": True,
            "quota_spent": False,
            "scheduler_acknowledged": False,
        },
        "journal_observation": {
            "scope": "original_turn",
            "status": "observed",
            "journal_consistent": True,
            "recorded_effects": {
                "host_invoked": False,
                "state_written": False,
                "quota_spent": False,
                "scheduler_acknowledged": False,
            },
        },
    }
    receipt, pending_path = _run_turn_execute_worker(tmp_path, monkeypatch, payload)
    assert receipt["ok"] is False
    assert receipt["pending_turn_retired_reason"] == error_code
    assert not pending_path.exists()


@pytest.mark.parametrize(
    "case",
    [
        "validation_failed",
        "host_invoked_true",
        "durable_writeback_recorded",
        "journal_missing",
        "journal_unavailable",
        "journal_available_false",
        "journal_inconsistent",
        "recorded_host_invoked_none",
        "recorded_state_written_none",
        "recorded_quota_spent_missing",
    ],
)
def test_turn_ordinary_or_postdispatch_failure_retains_pending_resume_turn_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str,
) -> None:
    turn_key = "sha256:" + "b" * 64
    recorded_effects: dict[str, object] = {
        "host_invoked": None if case == "recorded_host_invoked_none" else False,
        "state_written": None if case == "recorded_state_written_none" else (case == "durable_writeback_recorded"),
        "quota_spent": False,
        "scheduler_acknowledged": False,
    }
    if case == "recorded_quota_spent_missing":
        recorded_effects.pop("quota_spent")
    journal_obs: dict[str, object] | None
    if case == "journal_missing":
        journal_obs = None
    elif case == "journal_unavailable":
        journal_obs = {"scope": "original_turn", "status": "unavailable"}
    elif case == "journal_available_false":
        journal_obs = {
            "scope": "original_turn",
            "status": "observed",
            "available": False,
            "recorded_effects": recorded_effects,
        }
    else:
        journal_obs = {
            "scope": "original_turn",
            "status": "observed",
            "journal_consistent": case != "journal_inconsistent",
            "recorded_effects": recorded_effects,
        }
    payload: dict[str, object] = {
        "ok": False,
        "schema_version": "loopx_turn_execution_v0",
        "mode": "run_once",
        "status": "failed",
        "resume_turn_key": turn_key,
        "effects": {
            "host_invoked": case == "host_invoked_true",
            "state_written": False,
            "quota_spent": False,
            "scheduler_acknowledged": False,
        },
    }
    if journal_obs is not None:
        payload["journal_observation"] = journal_obs
    if case != "validation_failed":
        payload["error_code"] = "goal_launch_not_allowed"
    receipt, pending_path = _run_turn_execute_worker(tmp_path, monkeypatch, payload)
    assert receipt["ok"] is False
    assert "pending_turn_retired_reason" not in receipt
    assert pending_path.exists()
    assert json.loads(pending_path.read_text())["resume_turn_key"] == turn_key


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_turn_real_cli_predispatch_rejection_unavailable_vs_confirmed_zero_effect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    import runpy
    from loopx.control_plane.coordination.runtime_shadow import (
        build_todo_runtime_shadow_projection,
    )
    from loopx.control_plane.turn_driver.journal_store import turn_journal_path
    from tests.control_plane.canonical_authority_fixture import (
        advance_canonical_fixture_authority,
        initialize_canonical_source_fixture,
        read_fixture_todos,
    )

    src = Path(__file__).resolve().parents[2]
    fixture_mod = runpy.run_path(str(src / "examples/loopx-turn-codex-cli-e2e-smoke.py"))
    goal, agent = fixture_mod["GOAL_ID"], fixture_mod["AGENT_ID"]

    def setup_case(case_dir: Path) -> tuple[dict[str, str], Path, str]:
        project, runtime, _, registry = fixture_mod["_write_fixture"](case_dir, turn_count=2)
        state_path = project / ".codex" / "goals" / goal / "ACTIVE_GOAL_STATE.md"
        initialize_canonical_source_fixture(runtime, goal, state_path=state_path, provider=provider)
        # Failing host binary (auth_failed, zero durable state written).
        codex = write_python_host_fixture(
            case_dir / "fake-codex",
            f"#!{sys.executable}\nimport json, sys\n"
            "print(json.dumps({'type': 'turn.failed', 'error': {'code': 'invalid_api_key'}}), flush=True)\n"
            "raise SystemExit(1)\n",
        )
        cli = write_python_host_fixture(
            case_dir / "loopx",
            f"#!{sys.executable}\nfrom loopx.cli import main\nraise SystemExit(main())\n",
        )
        skills = case_dir / "skills"
        skills.mkdir()
        wake_logs = case_dir / "logs" / "wakes"
        env = worker_env(project) | {
            "HOME": str(case_dir / "isolated-home"),
            "PYTHONPATH": str(src),
            "LOOPX_CLI": str(cli),
            "LOOPX_GOAL_ID": goal,
            "LOOPX_AGENT_ID": agent,
            "LOOPX_REGISTRY": str(registry),
            "LOOPX_RUNTIME_ROOT": str(runtime),
            "LOOPX_EXECUTION_MODE": "turn",
            "LOOPX_TASK_ENTRY": "loopx-planned",
            "LOOPX_ITERATION_CONTEXT": "resume",
            "LOOPX_TASK_STAGE": "execute",
            "LOOPX_VALIDATION_COMMAND_JSON": json.dumps([sys.executable, "-c", "raise SystemExit(0)"]),
            "LOOPX_CODEX_HOME": str(case_dir / "codex-home"),
            "LOOPX_SHARED_SKILLS": str(skills),
            "LOOPX_WAKE_LOG_DIR": str(wake_logs),
            "LOOPX_CODEX_SANDBOX": "workspace-write",
            "CODEX_BIN": str(codex),
            "LOOPX_USAGE_PING": "0",
        }
        monkeypatch.setenv("HOME", env["HOME"])
        first = worker.run_once(env)
        assert first["ok"] is False
        pending = runtime / "benchmark-pending-turn.json"
        turn_key = json.loads(pending.read_text())["resume_turn_key"]
        # Mark the original Todo done in canonical authority so the next wake hits
        # a genuine real-CLI pre-dispatch goal_launch_not_allowed rejection.
        todos = read_fixture_todos(state_path)
        todos[0]["status"] = "done"
        advance_canonical_fixture_authority(
            runtime,
            goal,
            build_todo_runtime_shadow_projection(goal_id=goal, todos=todos, handoff_mode="soft_claim"),
            operation_id=f"done-todo-{case_dir.name}",
        )
        return env, runtime, turn_key

    # 1. Counterfactual: keep the original journal readable for plan loading, but simulate
    # an unavailable post-rejection journal readback in the real CLI boundary so the CLI
    # emits a real goal_launch_not_allowed rejection with status="unavailable".
    env_unavail, runtime_unavail, turn_key_unavail = setup_case(tmp_path / f"{provider}-unavailable")
    jpath_unavail = turn_journal_path(runtime_unavail, goal_id=goal, turn_key=turn_key_unavail)
    assert jpath_unavail.is_file(), f"expected original turn journal at {jpath_unavail}"
    write_python_host_fixture(
        Path(env_unavail["LOOPX_CLI"]),
        f"""#!{sys.executable}
from loopx.cli import main
from loopx.cli_commands import turn_run_once

def _unavailable_journal_readback(*args, **kwargs):
    raise OSError("injected journal readback unavailable")

turn_run_once.inspect_loopx_turn_journal = _unavailable_journal_readback
raise SystemExit(main())
""",
    )
    receipt_unavail = worker.run_once(env_unavail)
    assert receipt_unavail["ok"] is False
    assert receipt_unavail["turn_execution"]["error_code"] == "goal_launch_not_allowed"
    assert receipt_unavail["turn_execution"]["journal_observation"] == {
        "scope": "original_turn",
        "status": "unavailable",
    }
    assert "pending_turn_retired_reason" not in receipt_unavail
    pending_unavail = runtime_unavail / "benchmark-pending-turn.json"
    assert pending_unavail.exists()
    assert json.loads(pending_unavail.read_text())["resume_turn_key"] == turn_key_unavail

    # 2. Observed non-false counterfactual (real unmodified CLI): when the journal already
    # has host_attempt_count >= 1, recorded_effects.host_invoked is None (uncertain), so
    # worker must preserve pending.
    env_uncertain, runtime_uncertain, turn_key_uncertain = setup_case(
        tmp_path / f"{provider}-uncertain-observed"
    )
    receipt_uncertain = worker.run_once(env_uncertain)
    assert receipt_uncertain["ok"] is False
    assert receipt_uncertain["turn_execution"]["error_code"] == "goal_launch_not_allowed"
    assert receipt_uncertain["turn_execution"]["journal_observation"]["status"] == "observed"
    assert (
        receipt_uncertain["turn_execution"]["journal_observation"]["recorded_effects"][
            "host_invoked"
        ]
        is None
    )
    assert "pending_turn_retired_reason" not in receipt_uncertain
    pending_uncertain = runtime_uncertain / "benchmark-pending-turn.json"
    assert pending_uncertain.exists()
    assert json.loads(pending_uncertain.read_text())["resume_turn_key"] == turn_key_uncertain

    # 3. Confirmed zero-effect counterfactual: pre-attempt rejection via
    # FirstPartyHostGoalAdmission.require_current before host_attempt_count increments,
    # leaving recorded_effects == {False, False, False, False} on observed journal.
    env_zero, runtime_zero, turn_key_zero = setup_case(tmp_path / f"{provider}-zero-effect")
    jpath_zero = turn_journal_path(runtime_zero, goal_id=goal, turn_key=turn_key_zero)
    assert jpath_zero.is_file(), f"expected original turn journal at {jpath_zero}"
    payload = json.loads(jpath_zero.read_text(encoding="utf-8"))
    payload["completed_phases"] = []
    payload["host_attempt_count"] = 0
    payload["host_session_id"] = None
    payload["host_result"] = None
    payload.pop("host_failure", None)
    payload["effects"] = {
        "host_invoked": False,
        "state_written": False,
        "quota_spent": False,
        "scheduler_acknowledged": False,
    }
    jpath_zero.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    write_python_host_fixture(
        Path(env_zero["LOOPX_CLI"]),
        f"""#!{sys.executable}
from loopx.cli import main
from loopx.control_plane.goals.first_party_host_admission import (
    FirstPartyHostGoalAdmission,
    FirstPartyHostRuntimeRejected,
)

def _reject_before_attempt(self):
    raise FirstPartyHostRuntimeRejected("goal_launch_not_allowed")

FirstPartyHostGoalAdmission.require_current = _reject_before_attempt
raise SystemExit(main())
""",
    )
    receipt_zero = worker.run_once(env_zero)
    assert receipt_zero["ok"] is False
    assert receipt_zero["turn_execution"]["error_code"] == "goal_launch_not_allowed"
    assert receipt_zero["turn_execution"]["journal_observation"]["status"] == "observed"
    assert receipt_zero["turn_execution"]["journal_observation"]["recorded_effects"] == {
        "host_invoked": False,
        "state_written": False,
        "quota_spent": False,
        "scheduler_acknowledged": False,
    }
    assert receipt_zero.get("pending_turn_retired_reason") == "goal_launch_not_allowed"
    assert not (runtime_zero / "benchmark-pending-turn.json").exists()


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_turn_real_cli_predispatch_work_changed_retires_pending_unless_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    import runpy
    from tests.control_plane.canonical_authority_fixture import (
        initialize_canonical_source_fixture,
        read_fixture_todos,
    )

    src = Path(__file__).resolve().parents[2]
    fixture_mod = runpy.run_path(str(src / "examples/loopx-turn-codex-cli-e2e-smoke.py"))
    goal, agent = fixture_mod["GOAL_ID"], fixture_mod["AGENT_ID"]

    def setup_work_changed_case(case_dir: Path, *, inject_unavailable: bool) -> tuple[dict[str, str], Path]:
        project, runtime, _, registry = fixture_mod["_write_fixture"](case_dir, turn_count=2)
        state_path = project / ".codex" / "goals" / goal / "ACTIVE_GOAL_STATE.md"
        initialize_canonical_source_fixture(runtime, goal, state_path=state_path, provider=provider)
        todo_id = read_fixture_todos(state_path)[0]["todo_id"]
        codex_log = case_dir / "codex-invocations.log"
        codex = write_python_host_fixture(
            case_dir / "fake-codex",
            f"#!{sys.executable}\nfrom pathlib import Path\n"
            f"Path({str(codex_log)!r}).write_text('invoked')\n"
            "raise SystemExit(1)\n",
        )
        cli = write_python_host_fixture(
            case_dir / "loopx",
            f"""#!{sys.executable}
from contextlib import redirect_stdout
import io
from loopx.cli import main
from loopx.cli_commands import turn_run_once
from loopx.control_plane.turn_driver import codex_cli

orig_prepare = codex_cli.prepare_codex_cli_input
edited = False

def _mutate_todo_before_launch(request):
    global edited
    if not edited:
        edited = True
        with redirect_stdout(io.StringIO()):
            rc = main([
                "--registry", {str(registry)!r},
                "--runtime-root", {str(runtime)!r},
                "--format", "json",
                "todo", "update",
                "--goal-id", {goal!r},
                "--agent-id", {agent!r},
                "--todo-id", {todo_id!r},
                "--text", "[P0] Verify replacement work after planning.",
            ])
        assert rc == 0
    return orig_prepare(request)

codex_cli.prepare_codex_cli_input = _mutate_todo_before_launch
if {inject_unavailable!r}:
    def _unavailable_journal_readback(*args, **kwargs):
        raise OSError("injected journal readback unavailable")
    turn_run_once.inspect_loopx_turn_journal = _unavailable_journal_readback
raise SystemExit(main())
""",
        )
        skills = case_dir / "skills"
        skills.mkdir()
        env = worker_env(project) | {
            "HOME": str(case_dir / "isolated-home"),
            "PYTHONPATH": str(src),
            "LOOPX_CLI": str(cli),
            "LOOPX_GOAL_ID": goal,
            "LOOPX_AGENT_ID": agent,
            "LOOPX_REGISTRY": str(registry),
            "LOOPX_RUNTIME_ROOT": str(runtime),
            "LOOPX_EXECUTION_MODE": "turn",
            "LOOPX_TASK_ENTRY": "loopx-planned",
            "LOOPX_ITERATION_CONTEXT": "resume",
            "LOOPX_TASK_STAGE": "execute",
            "LOOPX_VALIDATION_COMMAND_JSON": json.dumps([sys.executable, "-c", "raise SystemExit(0)"]),
            "LOOPX_CODEX_HOME": str(case_dir / "codex-home"),
            "LOOPX_SHARED_SKILLS": str(skills),
            "LOOPX_WAKE_LOG_DIR": str(case_dir / "logs" / "wakes"),
            "LOOPX_CODEX_SANDBOX": "workspace-write",
            "CODEX_BIN": str(codex),
            "LOOPX_USAGE_PING": "0",
        }
        monkeypatch.setenv("HOME", env["HOME"])
        return env, runtime

    # 1. Real CLI observed current_turn_work_changed retires pending cleanly.
    env_obs, runtime_obs = setup_work_changed_case(tmp_path / f"{provider}-work-changed-observed", inject_unavailable=False)
    receipt_obs = worker.run_once(env_obs)
    assert receipt_obs["ok"] is False
    turn_obs = receipt_obs["turn_execution"]
    assert turn_obs["error_code"] == "current_turn_work_changed"
    assert turn_obs["journal_observation"]["status"] == "observed"
    assert turn_obs["journal_observation"]["completed_phases"] == []
    assert turn_obs["journal_observation"]["recorded_effects"]["state_written"] is False
    assert turn_obs["journal_observation"]["recorded_effects"]["quota_spent"] is False
    assert turn_obs["effects"]["host_invoked"] is False
    assert turn_obs["host_failure"]["kind"] == "contract_rejected"
    assert turn_obs["host_failure"]["attempt"] == 1
    assert receipt_obs.get("pending_turn_retired_reason") == "current_turn_work_changed"
    assert not (runtime_obs / "benchmark-pending-turn.json").exists()
    assert not (tmp_path / f"{provider}-work-changed-observed" / "codex-invocations.log").exists()

    # 2. Unavailable journal readback counterfactual preserves pending with resume_turn_key.
    env_unavail, runtime_unavail = setup_work_changed_case(tmp_path / f"{provider}-work-changed-unavailable", inject_unavailable=True)
    receipt_unavail = worker.run_once(env_unavail)
    assert receipt_unavail["ok"] is False
    turn_unavail = receipt_unavail["turn_execution"]
    assert turn_unavail["error_code"] == "current_turn_work_changed"
    assert turn_unavail["journal_observation"] == {"scope": "original_turn", "status": "unavailable"}
    assert "pending_turn_retired_reason" not in receipt_unavail
    pending_unavail = runtime_unavail / "benchmark-pending-turn.json"
    assert pending_unavail.exists()
    assert json.loads(pending_unavail.read_text())["resume_turn_key"] == turn_unavail["resume_turn_key"]
    assert not (tmp_path / f"{provider}-work-changed-unavailable" / "codex-invocations.log").exists()
