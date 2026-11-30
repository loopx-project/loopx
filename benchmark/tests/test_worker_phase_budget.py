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


def _frozen_postcondition_harness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    import runpy
    import subprocess
    from benchmark.runtime.scheduler import worker_command
    from tests.control_plane.canonical_authority_fixture import initialize_canonical_source_fixture

    src = Path(__file__).resolve().parents[2]
    fixture_mod = runpy.run_path(str(src / "examples/loopx-turn-codex-cli-e2e-smoke.py"))
    project, runtime, _, registry = fixture_mod["_write_fixture"](tmp_path, turn_count=2)
    goal, agent = fixture_mod["GOAL_ID"], fixture_mod["AGENT_ID"]
    initialize_canonical_source_fixture(
        runtime, goal, state_path=project / ".codex" / "goals" / goal / "ACTIVE_GOAL_STATE.md",
        provider="sqlite", handoff_mode="hard_lease",
    )
    codex = fixture_mod["_write_fake_codex"](tmp_path)
    skills = tmp_path / "skills"
    skills.mkdir()
    workspace_marker = project / fixture_mod["MARKER_NAME"]
    cli = write_python_host_fixture(
        tmp_path / "loopx",
        f"#!{sys.executable}\nfrom loopx.cli import main\nraise SystemExit(main())\n",
    )
    validator = fixture_mod["_validator_command"](fixture_mod["_marker_value"](2))
    wake_logs = tmp_path / "logs" / "wakes"
    env = worker_env(project) | {
        "HOME": str(tmp_path / "isolated-home"),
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
        "LOOPX_VALIDATION_COMMAND_JSON": json.dumps(validator),
        "LOOPX_CODEX_HOME": str(tmp_path / "codex-home"),
        "LOOPX_SHARED_SKILLS": str(skills),
        "LOOPX_WAKE_LOG_DIR": str(wake_logs),
        "LOOPX_CODEX_SANDBOX": "workspace-write",
        "CODEX_BIN": str(codex),
        "LOOPX_USAGE_PING": "0",
    }
    monkeypatch.setenv("HOME", env["HOME"])
    command = worker_command(
        env, python=sys.executable, source=str(src), state_file=str(tmp_path / "scheduler.json"), host_timeout=90,
    ) + ["--once"]

    def tick() -> tuple[int, dict[str, object], str]:
        proc = subprocess.run(
            command, cwd=project, env=env, capture_output=True, text=True, timeout=120,
        )
        receipt = json.loads(sorted(wake_logs.glob("*/receipt.json"))[-1].read_text())
        return proc.returncode, receipt, proc.stdout

    return fixture_mod, runtime, workspace_marker, tick


@pytest.mark.parametrize("with_phase_deadline", [False, True], ids=["no_deadline", "with_600s_deadline"])
def test_turn_frozen_task_postcondition_pauses_without_spin_and_commits_on_repair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, with_phase_deadline: bool,
):
    # (a) & (c): unchanged bad artifact pauses cleanly on 2nd failure (exit 75 -> scheduler 0)
    # while preserving pending resume_turn_key and WITHOUT setting budget_exhausted even when
    # >500s remain in LOOPX_PHASE_DEADLINE_EPOCH; repairing after 2nd failure commits the original
    # Turn on 3rd wake with host_invoked=False.
    import time as _time

    if with_phase_deadline:
        monkeypatch.setenv("LOOPX_PHASE_DEADLINE_EPOCH", str(_time.time() + 600.0))
    else:
        monkeypatch.delenv("LOOPX_PHASE_DEADLINE_EPOCH", raising=False)
    fixture_mod, runtime, workspace_marker, tick = _frozen_postcondition_harness(
        tmp_path / "pause-then-repair", monkeypatch,
    )
    pending = runtime / "benchmark-pending-turn.json"
    sched_rc_1, first, _ = tick()
    assert sched_rc_1 == 1
    assert first["ok"] is False, first
    assert first["turn_execution"]["effects"]["host_invoked"] is True
    assert first["turn_execution"]["validation_stage"] == "task_postcondition"
    assert first["turn_execution"]["validation"]["status"] == "failed"
    assert workspace_marker.read_text() == fixture_mod["_marker_value"](1)
    original_turn_key = first["turn_execution"]["resume_turn_key"]
    assert json.loads(pending.read_text())["resume_turn_key"] == original_turn_key

    sched_rc_2, second, out_2 = tick()
    assert sched_rc_2 == 0
    assert "status=wake_requested_stop wake_rc=75" in out_2
    assert second["ok"] is False, second
    assert second["return_code"] == 1
    assert second["frozen_postcondition_paused"] is True
    assert not second.get("budget_exhausted")
    assert not second.get("timed_out")
    assert second["turn_execution"]["effects"]["host_invoked"] is False
    assert second["turn_execution"]["validation_stage"] == "task_postcondition"
    assert second["turn_execution"]["validation"]["status"] == "failed"
    assert "pending_turn_retired_reason" not in second
    pending_payload = json.loads(pending.read_text())
    assert pending_payload["resume_turn_key"] == original_turn_key
    assert pending_payload["frozen_postcondition_failures"] == 1

    # Repair the workspace artifact after the pause and resume on wake #3.
    workspace_marker.write_text(fixture_mod["_marker_value"](2), encoding="utf-8")
    sched_rc_3, third, _ = tick()
    assert sched_rc_3 == 0
    assert third["ok"] is True, third
    assert third["turn_execution"]["status"] == "committed"
    assert third["turn_execution"]["resume_turn_key"] == original_turn_key
    assert third["turn_execution"]["journal_ref"] == first["turn_execution"]["journal_ref"]
    assert third["turn_execution"]["effects"]["host_invoked"] is False
    assert not pending.exists()

    # (b): repairing before 2nd wake commits the original Turn immediately without reinvoking host.
    fixture_mod_b, runtime_b, marker_b, tick_b = _frozen_postcondition_harness(
        tmp_path / "repair-before-second", monkeypatch,
    )
    pending_b = runtime_b / "benchmark-pending-turn.json"
    _, b_first, _ = tick_b()
    assert b_first["ok"] is False
    b_turn_key = b_first["turn_execution"]["resume_turn_key"]
    marker_b.write_text(fixture_mod_b["_marker_value"](2), encoding="utf-8")
    b_rc_2, b_second, _ = tick_b()
    assert b_rc_2 == 0
    assert b_second["ok"] is True, b_second
    assert b_second["turn_execution"]["status"] == "committed"
    assert b_second["turn_execution"]["resume_turn_key"] == b_turn_key
    assert b_second["turn_execution"]["effects"]["host_invoked"] is False
    assert not pending_b.exists()


def test_turn_retires_frozen_task_postcondition_when_recovery_cannot_continue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    from benchmark.runtime.codex import Execution

    project = tmp_path / "project"
    runtime = tmp_path / "runtime"
    registry = tmp_path / "registry.json"
    project.mkdir()
    runtime.mkdir()
    registry.write_text("{}", encoding="utf-8")
    validator = [sys.executable, "-c", "raise SystemExit(0)"]
    pending = runtime / "benchmark-pending-turn.json"
    pending.write_text(
        json.dumps({
            "resume_turn_key": "sha256:frozen-post",
            "turn_instance_id": "turn-post",
            "validation_argv_sha256": Execution(
                mode="turn", context="resume", validation_command=validator, task_entry="loopx-planned",
            ).validation_receipt()["validation_argv_sha256"],
        }),
        encoding="utf-8",
    )
    cli = write_python_host_fixture(
        tmp_path / "loopx-post-blocked",
        f"""#!{sys.executable}
import json, sys
if "turn" in sys.argv and "run-once" in sys.argv:
    print(json.dumps({{
        "ok": False,
        "status": "failed",
        "result_kind": "validation_failed",
        "validation_stage": "task_postcondition",
        "validation": {{"status": "failed"}},
        "resume_turn_key": "sha256:frozen-post",
        "effects": {{"host_invoked": False, "state_written": False, "quota_spent": False, "scheduler_acknowledged": False}},
        "journal_observation": {{
            "scope": "original_turn",
            "status": "observed",
            "recovery_decision": {{"action": "blocked", "can_continue": False}},
        }},
    }}))
    raise SystemExit(1)
print(json.dumps({{"ok": True, "turn_instance_id": "turn-post"}}))
""",
    )
    wake_logs = tmp_path / "logs" / "wakes"
    skills = tmp_path / "skills"
    skills.mkdir()
    env = worker_env(project) | {
        "HOME": str(tmp_path / "isolated-home"),
        "LOOPX_CLI": str(cli),
        "LOOPX_GOAL_ID": "goal-post",
        "LOOPX_AGENT_ID": "agent-post",
        "LOOPX_REGISTRY": str(registry),
        "LOOPX_RUNTIME_ROOT": str(runtime),
        "LOOPX_EXECUTION_MODE": "turn",
        "LOOPX_TASK_ENTRY": "loopx-planned",
        "LOOPX_ITERATION_CONTEXT": "resume",
        "LOOPX_TASK_STAGE": "execute",
        "LOOPX_VALIDATION_COMMAND_JSON": json.dumps(validator),
        "LOOPX_CODEX_HOME": str(tmp_path / "codex-home"),
        "LOOPX_SHARED_SKILLS": str(skills),
        "LOOPX_CODEX_SANDBOX": "workspace-write",
        "LOOPX_WAKE_LOG_DIR": str(wake_logs),
        "LOOPX_USAGE_PING": "0",
    }
    monkeypatch.setenv("HOME", env["HOME"])
    receipt = worker.run_once(env)
    assert receipt["ok"] is False, receipt
    assert receipt.get("pending_turn_retired_reason") == "frozen_task_postcondition_failed"
    assert not receipt.get("budget_exhausted")
    assert not pending.exists()


def _write_lease_releasing_codex(root: Path, *, marker_name: str, marker_prefix: str, registry: Path, runtime: Path, goal: str, todo_id: str, agent: str) -> Path:
    return write_python_host_fixture(
        root / "release-codex",
        f"""#!{sys.executable}
import json, pathlib, re, sys
from loopx.control_plane.work_items.task_lease import acquire_task_lease, release_task_lease

args = sys.argv[1:]
prompt = sys.stdin.read()
turn_key = re.search(r'"turn_key":"([^"]+)"', prompt).group(1)
marker = pathlib.Path({marker_name!r})
turn_number = 1
if marker.is_file():
    match = re.fullmatch(re.escape({marker_prefix!r}) + r"([1-9][0-9]*)", marker.read_text(encoding="utf-8").strip())
    if match is None:
        raise SystemExit("unexpected marker value")
    turn_number = int(match.group(1)) + 1
marker.write_text({marker_prefix!r} + str(turn_number), encoding="utf-8")
if turn_number == 1:
    release_task_lease(
        registry_path=pathlib.Path({str(registry)!r}),
        runtime_root=pathlib.Path({str(runtime)!r}),
        goal_id={goal!r}, todo_id={todo_id!r}, owner={agent!r}, idempotency_key="lease-frozen-wb",
        expected_version=1,
    )
    acquire_task_lease(
        registry_path=pathlib.Path({str(registry)!r}),
        runtime_root=pathlib.Path({str(runtime)!r}),
        goal_id={goal!r}, todo_id={todo_id!r}, owner={agent!r},
        idempotency_key="lease-frozen-wb-epoch2", write_scopes=["docs/**"], ttl_seconds=120,
    )
print(json.dumps({{"type": "thread.started", "thread_id": "session-fixture-0001"}}), flush=True)
output_path = pathlib.Path(args[args.index("--output-last-message") + 1])
output_path.write_text(json.dumps({{
    "schema_version": "loopx_turn_result_v0", "turn_key": turn_key,
    "result_kind": "validated_progress", "completed_phases": ["host_execute", "typed_result"],
    "classification": f"real_cli_e2e_step_{{turn_number}}_progress",
    "recommended_action": f"Advance the marker to step {{turn_number + 1}}.",
    "next_action": f"Run the independently validated step {{turn_number + 1}} Turn.",
    "delivery_batch_scale": "single_surface", "delivery_outcome": "outcome_progress",
    "vision_unchanged_reason": "The fixture objective remains unchanged.",
    "summary": f"The isolated public marker reached step {{turn_number}}.",
    "work_evidence": ["artifact:turn-e2e-marker"], "validation_evidence": ["check:marker-file-readback"],
}}), encoding="utf-8")
""",
    )


def test_turn_retires_frozen_writeback_failed_pending_turn(tmp_path, monkeypatch):
    import runpy
    import subprocess
    from benchmark.runtime.scheduler import worker_command
    from loopx.control_plane.work_items.task_lease import acquire_task_lease
    from tests.control_plane.canonical_authority_fixture import initialize_canonical_source_fixture

    src = Path(__file__).resolve().parents[2]
    fixture_mod = runpy.run_path(str(src / "examples/loopx-turn-codex-cli-e2e-smoke.py"))
    project, runtime, _, registry = fixture_mod["_write_fixture"](tmp_path, turn_count=2)
    reg_payload = json.loads(registry.read_text(encoding="utf-8"))
    reg_payload["goals"][0]["coordination"]["handoff_mode"] = "hard_lease"
    registry.write_text(json.dumps(reg_payload, indent=2, sort_keys=True), encoding="utf-8")
    goal, agent, todo_id = fixture_mod["GOAL_ID"], fixture_mod["AGENT_ID"], fixture_mod["TODO_ID"]
    initialize_canonical_source_fixture(
        runtime, goal, state_path=project / ".codex" / "goals" / goal / "ACTIVE_GOAL_STATE.md",
        provider="sqlite", handoff_mode="hard_lease",
    )
    acquired = acquire_task_lease(
        registry_path=registry, runtime_root=runtime, goal_id=goal, todo_id=todo_id,
        owner=agent, idempotency_key="lease-frozen-wb", write_scopes=["docs/**"], ttl_seconds=120,
    )
    assert acquired["ok"] is True
    codex = _write_lease_releasing_codex(
        tmp_path, marker_name=fixture_mod["MARKER_NAME"], marker_prefix=fixture_mod["MARKER_PREFIX"],
        registry=registry, runtime=runtime, goal=goal, todo_id=todo_id, agent=agent,
    )
    skills = tmp_path / "skills"
    skills.mkdir()
    workspace_marker = project / fixture_mod["MARKER_NAME"]
    cli = write_python_host_fixture(
        tmp_path / "loopx",
        f"#!{sys.executable}\nfrom loopx.cli import main\nraise SystemExit(main())\n",
    )
    validator = [
        sys.executable, "-c",
        (
            "import json,pathlib,sys; json.load(sys.stdin); "
            f"p=pathlib.Path({fixture_mod['MARKER_NAME']!r}); "
            f"raise SystemExit(0 if p.is_file() and p.read_text(encoding='utf-8').startswith({fixture_mod['MARKER_PREFIX']!r}) else 9)"
        ),
    ]
    wake_logs = tmp_path / "logs" / "wakes"
    env = worker_env(project) | {
        "HOME": str(tmp_path / "isolated-home"), "PYTHONPATH": str(src),
        "LOOPX_CLI": str(cli), "LOOPX_GOAL_ID": goal, "LOOPX_AGENT_ID": agent,
        "LOOPX_REGISTRY": str(registry), "LOOPX_RUNTIME_ROOT": str(runtime),
        "LOOPX_EXECUTION_MODE": "turn", "LOOPX_TASK_ENTRY": "loopx-planned",
        "LOOPX_ITERATION_CONTEXT": "resume", "LOOPX_TASK_STAGE": "execute",
        "LOOPX_VALIDATION_COMMAND_JSON": json.dumps(validator),
        "LOOPX_CODEX_HOME": str(tmp_path / "codex-home"), "LOOPX_SHARED_SKILLS": str(skills),
        "LOOPX_WAKE_LOG_DIR": str(wake_logs), "LOOPX_CODEX_SANDBOX": "workspace-write",
        "CODEX_BIN": str(codex), "LOOPX_USAGE_PING": "0",
    }
    monkeypatch.setenv("HOME", env["HOME"])
    command = worker_command(
        env, python=sys.executable, source=str(src), state_file=str(tmp_path / "scheduler.json"), host_timeout=90,
    ) + ["--once"]

    def tick():
        subprocess.run(command, cwd=project, env=env, capture_output=True, timeout=120)
        return json.loads(sorted(wake_logs.glob("*/receipt.json"))[-1].read_text())

    pending = runtime / "benchmark-pending-turn.json"
    first = tick()
    assert first["ok"] is False, first
    assert first["turn_execution"]["error_code"] == "refresh_task_lease_unavailable"
    assert first["turn_execution"]["journal_observation"]["recorded_effects"]["host_invoked"] is True
    assert workspace_marker.read_text() == fixture_mod["_marker_value"](1)
    assert json.loads(pending.read_text())["resume_turn_key"] == first["turn_execution"]["resume_turn_key"]

    second = tick()
    assert second["ok"] is False, second
    assert second["turn_execution"]["error_code"] == "refresh_task_lease_unavailable"
    assert second["turn_execution"]["journal_observation"]["recovery_decision"]["resume_from"] == "durable_writeback"
    assert second["turn_execution"]["journal_observation"]["recovery_decision"]["reinvoke_host"] is False
    assert second.get("pending_turn_retired_reason") == "frozen_writeback_failed"
    assert not pending.exists()

    third = tick()
    assert third["ok"] is True, third
    assert third["turn_execution"]["status"] == "committed"
    assert third["turn_execution"]["effects"]["host_invoked"] is True
    assert third["turn_id"] != first["turn_id"]
    assert workspace_marker.read_text() == fixture_mod["_marker_value"](2)
    assert not pending.exists()


def test_turn_retires_settled_frozen_writeback_failed_pending_turn(tmp_path, monkeypatch):
    from benchmark.runtime.codex import Execution

    project = tmp_path / "project"
    runtime = tmp_path / "runtime"
    registry = tmp_path / "registry.json"
    project.mkdir()
    runtime.mkdir()
    registry.write_text("{}", encoding="utf-8")
    validator = [sys.executable, "-c", "raise SystemExit(0)"]
    pending = runtime / "benchmark-pending-turn.json"
    pending.write_text(
        json.dumps({
            "resume_turn_key": "sha256:frozen-wb",
            "turn_instance_id": "turn-wb",
            "validation_argv_sha256": Execution(
                mode="turn", context="resume", validation_command=validator, task_entry="loopx-planned",
            ).validation_receipt()["validation_argv_sha256"],
        }),
        encoding="utf-8",
    )
    cli = write_python_host_fixture(
        tmp_path / "loopx-wb",
        f"""#!{sys.executable}
import json, sys
if "turn" in sys.argv and "run-once" in sys.argv:
    print(json.dumps({{
        "ok": False,
        "status": "failed",
        "result_kind": "writeback_failed",
        "resume_turn_key": "sha256:frozen-wb",
        "effects": {{"host_invoked": False, "state_written": False, "quota_spent": False, "scheduler_acknowledged": False}},
    }}))
    raise SystemExit(1)
print(json.dumps({{"ok": True, "turn_instance_id": "turn-wb"}}))
""",
    )
    wake_logs = tmp_path / "logs" / "wakes"
    skills = tmp_path / "skills"
    skills.mkdir()
    env = worker_env(project) | {
        "HOME": str(tmp_path / "isolated-home"),
        "LOOPX_CLI": str(cli),
        "LOOPX_GOAL_ID": "goal-wb",
        "LOOPX_AGENT_ID": "agent-wb",
        "LOOPX_REGISTRY": str(registry),
        "LOOPX_RUNTIME_ROOT": str(runtime),
        "LOOPX_EXECUTION_MODE": "turn",
        "LOOPX_TASK_ENTRY": "loopx-planned",
        "LOOPX_ITERATION_CONTEXT": "resume",
        "LOOPX_TASK_STAGE": "execute",
        "LOOPX_VALIDATION_COMMAND_JSON": json.dumps([sys.executable, "-c", "raise SystemExit(0)"]),
        "LOOPX_CODEX_HOME": str(tmp_path / "codex-home"),
        "LOOPX_SHARED_SKILLS": str(skills),
        "LOOPX_CODEX_SANDBOX": "workspace-write",
        "LOOPX_WAKE_LOG_DIR": str(wake_logs),
        "LOOPX_USAGE_PING": "0",
    }
    monkeypatch.setenv("HOME", env["HOME"])
    receipt = worker.run_once(env)
    assert receipt["ok"] is False, receipt
    assert receipt.get("pending_turn_retired_reason") == "frozen_writeback_failed"
    assert not pending.exists()
