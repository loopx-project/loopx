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



def _turn_phase_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    work_seconds: float,
    independent: float | None = None,
    cli_payload: dict[str, object],
    cli_advance_clock_seconds: float = 0.0,
) -> tuple[dict[str, str], list[float]]:
    skills = tmp_path / "skills"
    skills.mkdir(exist_ok=True)
    runtime = tmp_path / "runtime"
    runtime.mkdir(exist_ok=True)
    wake_logs = tmp_path / "wakes"
    wake_logs.mkdir(exist_ok=True)
    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    task_doc = tmp_path / "task.md"
    task_doc.write_text("synthetic turn work\n", encoding="utf-8")
    clock = [1000.0]
    monotonic_clock = [500.0]
    monkeypatch.setattr(
        worker,
        "time",
        SimpleNamespace(
            time=lambda: clock[0],
            time_ns=time.time_ns,
            monotonic=lambda: monotonic_clock[0],
        ),
    )
    cli = tmp_path / "turn-loopx-cli"
    cli.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        f"print(json.dumps({cli_payload!r}))\n"
        "sys.exit(1)\n",
        encoding="utf-8",
    )
    cli.chmod(0o755)
    if cli_advance_clock_seconds:
        original = worker.native_child_process

        @contextmanager
        def advancing(*args, **kwargs):
            with original(*args, **kwargs) as process:
                clock[0] += cli_advance_clock_seconds
                monotonic_clock[0] += cli_advance_clock_seconds
                yield process

        monkeypatch.setattr(worker, "native_child_process", advancing)

    env = worker_env(project)
    env.update(
        LOOPX_EXECUTION_MODE="turn",
        LOOPX_ITERATION_CONTEXT="resume",
        LOOPX_TASK_ENTRY="loopx-planned",
        LOOPX_TASK_STAGE="execute",
        LOOPX_CONTEXT_DELIVERY="off",
        LOOPX_SHARED_SKILLS=str(skills),
        LOOPX_RUNTIME_ROOT=str(runtime),
        LOOPX_REGISTRY=str(tmp_path / "registry.json"),
        LOOPX_GOAL_ID="goal-turn-budget",
        LOOPX_AGENT_ID="agent-turn-budget",
        LOOPX_TASK_DOC=str(task_doc),
        LOOPX_WAKE_LOG_DIR=str(wake_logs),
        LOOPX_CLI=str(cli),
        LOOPX_VALIDATION_COMMAND_JSON=json.dumps(["python", "validator.py"]),
        LOOPX_PHASE_DEADLINE_EPOCH=str(1000.0 + 160.0 + work_seconds),
    )
    env.pop("LOOPX_CODEX_TURN_TIMEOUT_SEC", None)
    if independent is not None:
        env["LOOPX_CODEX_TURN_TIMEOUT_SEC"] = str(independent)
    return env, clock


def _timeout_host_failure() -> dict[str, object]:
    from loopx.control_plane.turn_driver.host_failure import build_host_failure_record

    return build_host_failure_record("executor_timeout", attempt=1)


def _turn_timeout_execution() -> dict[str, object]:
    return {
        "ok": False,
        "replayed": False,
        "effects": {"host_invoked": True},
        "result_kind": "host_failure",
        "reason": "codex_cli_timeout",
        "host_failure": _timeout_host_failure(),
        "quota_slot_spend_count": 0,
    }


def _run_turn_scheduler_phase_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cli_payload: dict[str, object],
    *, work_seconds: float, cli_advance_clock_seconds: float, second_tick: bool = False,
) -> tuple[int, dict[str, object], list[str], int | None]:
    from tests import test_external_scheduler_worker as scheduler_fixture

    tmp_path.mkdir(parents=True, exist_ok=True)
    scheduler = scheduler_fixture.worker
    env, _clock = _turn_phase_env(
        tmp_path, monkeypatch, work_seconds=work_seconds, cli_payload=cli_payload,
    )
    repo_root = str(Path(__file__).resolve().parents[2])
    entry = tmp_path / "turn_phase_worker.py"
    entry.write_text(
        "import os, sys, time\n"
        f"sys.path.insert(0, {repo_root!r})\n"
        "from contextlib import contextmanager\n"
        "from types import SimpleNamespace\n"
        "from benchmark.runtime import worker\n"
        f"deadline = float({env['LOOPX_PHASE_DEADLINE_EPOCH']!r})\n"
        f"clock = [deadline - {160.0 + work_seconds!r}]\n"
        "worker.time = SimpleNamespace(time=lambda: clock[0], time_ns=time.time_ns, monotonic=time.monotonic)\n"
        "orig = worker.native_child_process\n"
        "@contextmanager\n"
        "def advancing(*a, **kw):\n"
        "    with orig(*a, **kw) as proc:\n"
        "        yield proc\n"
        f"        clock[0] += {cli_advance_clock_seconds!r}\n"
        "worker.native_child_process = advancing\n"
        "raise SystemExit(worker.main())\n",
        encoding="utf-8",
    )
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    args, _ = scheduler_fixture._guarded_host(tmp_path / "scheduler")
    args.goal_id = env["LOOPX_GOAL_ID"]
    args.agent_id = env["LOOPX_AGENT_ID"]
    args.wake_cmd = shlex.join([sys.executable, str(entry)])
    args.wake_stop_exit_code = 75
    args.wake_timeout_seconds = None
    args.once = True
    replan_hint = scheduler_fixture._hint_payload(should_run=True) | {
        "goal_ref": {"goal_id": env["LOOPX_GOAL_ID"], "goal_instance_id": "ginst_" + "a" * 32},
        "agent_identity": {"agent_id": env["LOOPX_AGENT_ID"]},
        "effective_action": "autonomous_replan_required",
        "autonomous_replan_obligation": {
            "schema_version": "autonomous_replan_obligation_v0",
            "required": True,
            "agent_id": env["LOOPX_AGENT_ID"],
            "obligation_id": "replan-" + "1" * 16,
        },
        "runtime_root": env["LOOPX_RUNTIME_ROOT"],
    }
    observed_statuses: list[str] = []
    monkeypatch.setattr(scheduler, "run_quota_should_run", lambda *a, **kw: replan_hint)
    monkeypatch.setattr(
        scheduler,
        "_observe_worker_replan",
        lambda _p, _a, _att, status: observed_statuses.append(status) if status else None,
    )
    rc = scheduler.run_worker(args)
    rc2 = scheduler.run_worker(args) if second_tick else None
    return rc, _receipt(env), observed_statuses, rc2


def test_turn_confirmed_phase_timeout_sets_budget_exhausted_and_stops_scheduler_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
):
    payload = _turn_timeout_execution()
    direct_dir = tmp_path / "direct"
    direct_dir.mkdir()
    env, _clock = _turn_phase_env(
        direct_dir,
        monkeypatch,
        work_seconds=30.0,
        cli_payload=payload,
        # Core gives part of the requested timeout to closeout, so the
        # supervised Host can time out before the worker's wall clock cap.
        cli_advance_clock_seconds=25.5,
    )
    monkeypatch.setattr(worker, "os", SimpleNamespace(**(vars(os) | {"environ": env})))
    assert worker.main([]) == 75
    direct_receipt = _receipt(env)
    assert direct_receipt["ok"] is False
    assert direct_receipt["budget_exhausted"] is True

    rc, sched_receipt, observed_statuses, _ = _run_turn_scheduler_phase_timeout(
        tmp_path / "sched",
        monkeypatch,
        payload,
        work_seconds=30.0,
        cli_advance_clock_seconds=25.5,
    )
    assert rc == 0
    assert observed_statuses == []
    assert sched_receipt["budget_exhausted"] is True
    assert sched_receipt["ok"] is False
    out = capsys.readouterr().out
    assert "status=wake_requested_stop wake_rc=75" in out
    assert "replan_outcome_unknown" not in out


def test_turn_stop_unconfirmed_at_deadline_preserves_failure_and_replan_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
):
    payload = {
        "ok": False,
        "result_kind": "host_failure",
        "reason": "codex_cli_stop_unconfirmed",
        "quota_slot_spend_count": 0,
    }
    direct_dir = tmp_path / "direct"
    direct_dir.mkdir()
    env, _clock = _turn_phase_env(
        direct_dir,
        monkeypatch,
        work_seconds=30.0,
        cli_payload=payload,
        cli_advance_clock_seconds=29.5,
    )
    monkeypatch.setattr(worker, "os", SimpleNamespace(**(vars(os) | {"environ": env})))
    assert worker.main([]) == 1
    direct_receipt = _receipt(env)
    assert direct_receipt["ok"] is False
    assert not direct_receipt.get("budget_exhausted")

    rc, sched_receipt, observed_statuses, rc2 = _run_turn_scheduler_phase_timeout(
        tmp_path / "sched",
        monkeypatch,
        payload,
        work_seconds=30.0,
        cli_advance_clock_seconds=29.5,
        second_tick=True,
    )
    assert rc == 1
    assert rc2 == 2
    assert observed_statuses == ["replan_outcome_unknown"]
    assert sched_receipt["ok"] is False
    assert not sched_receipt.get("budget_exhausted")
    assert "status=host_failure_hold kind=unknown attempt=1 next=original_host_recovery" in capsys.readouterr().out


@pytest.mark.parametrize(
    "cli_payload",
    [
        {
            "ok": False,
            "replayed": False,
            "effects": {"host_invoked": True},
            "result_kind": "host_failure",
            "reason": "codex_cli_timeout",
            "host_failure": {"kind": "timeout"},
        },
        {
            "ok": False,
            "replayed": False,
            "effects": {"host_invoked": True},
            "result_kind": "host_failure",
            "reason": "other_reason",
            "host_failure": {"kind": "timeout"},
        },
        {
            "ok": False,
            "replayed": False,
            "effects": {"host_invoked": True},
            "result_kind": "host_failure",
            "reason": "codex_cli_timeout",
        },
    ],
    ids=["invalid_kind_timeout_with_reason", "invalid_kind_timeout_other_reason", "missing_host_failure"],
)
def test_turn_unregistered_or_invalid_host_failure_exits_1_without_budget_exhausted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cli_payload: dict[str, object],
):
    env, _clock = _turn_phase_env(
        tmp_path,
        monkeypatch,
        work_seconds=30.0,
        cli_payload=cli_payload,
        cli_advance_clock_seconds=29.5,
    )
    monkeypatch.setattr(worker, "os", SimpleNamespace(**(vars(os) | {"environ": env})))
    assert worker.main([]) == 1
    receipt = _receipt(env)
    assert receipt["ok"] is False
    assert not receipt.get("budget_exhausted")


@pytest.mark.parametrize("execution_fields", [
    {"replayed": True},
    {"effects": {"host_invoked": False}},
    {"effects": None},
])
def test_turn_timeout_needs_evidence_of_current_host_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, execution_fields: dict[str, object],
):
    env, _clock = _turn_phase_env(
        tmp_path,
        monkeypatch,
        work_seconds=60.0,
        cli_payload=_turn_timeout_execution() | execution_fields,
        cli_advance_clock_seconds=60.0,
    )
    monkeypatch.setattr(worker, "os", SimpleNamespace(**(vars(os) | {"environ": env})))
    assert worker.main([]) == 1
    receipt = _receipt(env)
    assert receipt["ok"] is False
    assert not receipt.get("budget_exhausted")


def test_turn_independent_earlier_timeout_does_not_set_budget_exhausted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    env, _clock = _turn_phase_env(
        tmp_path,
        monkeypatch,
        work_seconds=300.0,
        independent=10.0,
        cli_payload=_turn_timeout_execution(),
        cli_advance_clock_seconds=10.0,
    )
    monkeypatch.setattr(worker, "os", SimpleNamespace(**(vars(os) | {"environ": env})))
    rc = worker.main([])
    assert rc == 1
    receipt = _receipt(env)
    assert not receipt.get("budget_exhausted")


@pytest.mark.parametrize(
    "cli_payload",
    [
        {
            "ok": False,
            "result_kind": "host_failure",
            "reason": "auth_failed",
            "host_failure": {"kind": "auth_failed"},
        },
        {
            "ok": False,
            "result_kind": "host_failure",
            "reason": "codex_cli_stop_unconfirmed",
            "quota_slot_spend_count": 0,
        },
        {
            "ok": False,
            "result_kind": "validation_failed",
            "reason": "validation_failed",
            "resume_turn_key": "sha256:" + "c" * 64,
        },
    ],
    ids=["auth_failed", "early_stop_unconfirmed", "validation_failed"],
)
def test_turn_early_non_budget_failures_exit_1_without_budget_exhausted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cli_payload: dict[str, object]
):
    env, _clock = _turn_phase_env(
        tmp_path,
        monkeypatch,
        work_seconds=100.0,
        cli_payload=cli_payload,
        cli_advance_clock_seconds=0.5,
    )
    monkeypatch.setattr(worker, "os", SimpleNamespace(**(vars(os) | {"environ": env})))
    rc = worker.main([])
    assert rc == 1
    receipt = _receipt(env)
    assert not receipt.get("budget_exhausted")


def _set_unspawned_marker_cli(env: dict[str, str], marker: Path) -> None:
    Path(env["LOOPX_CLI"]).write_text(
        f"#!{sys.executable}\n"
        f"import pathlib; pathlib.Path({str(marker)!r}).write_text('ran')\n"
        "raise SystemExit(1)\n",
        encoding="utf-8",
    )


def test_turn_fresh_wake_exhausting_phase_budget_during_pending_turn_unlinks_and_exits_75(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    marker = tmp_path / "child-ran"
    env, clock = _turn_phase_env(
        tmp_path,
        monkeypatch,
        work_seconds=1.25,
        cli_payload={"ok": False, "result_kind": "host_failure", "reason": "should_not_run"},
    )
    _set_unspawned_marker_cli(env, marker)
    orig_pending_turn = worker.pending_turn

    def slow_pending_turn(*args, **kwargs):
        result = orig_pending_turn(*args, **kwargs)
        clock[0] += 0.75
        return result

    monkeypatch.setattr(worker, "pending_turn", slow_pending_turn)
    monkeypatch.setattr(worker, "os", SimpleNamespace(**(vars(os) | {"environ": env})))
    assert worker.main([]) == 75
    receipt = _receipt(env)
    assert receipt["ok"] is True
    assert receipt["budget_exhausted"] is True
    assert receipt["host_invoked"] is False
    assert "turn_instance_id" not in receipt
    assert not marker.exists()
    assert not (Path(env["LOOPX_RUNTIME_ROOT"]) / "benchmark-pending-turn.json").exists()


def test_turn_existing_pending_exhausting_phase_budget_during_pending_turn_preserves_and_exits_75(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    marker = tmp_path / "child-ran"
    prior_turn_id = "prior-turn-instance-1"
    prior_resume_key = "sha256:" + "e" * 64
    env, clock = _turn_phase_env(
        tmp_path,
        monkeypatch,
        work_seconds=1.25,
        cli_payload={"ok": False, "result_kind": "host_failure", "reason": "should_not_run"},
    )
    _set_unspawned_marker_cli(env, marker)
    pending_path = Path(env["LOOPX_RUNTIME_ROOT"]) / "benchmark-pending-turn.json"
    execution = worker.Execution(
        mode="turn",
        context="resume",
        sandbox=env.get("LOOPX_CODEX_SANDBOX", "danger-full-access"),
        validation_command=json.loads(env["LOOPX_VALIDATION_COMMAND_JSON"]),
    )
    prior_pending = {
        "turn_instance_id": prior_turn_id,
        "resume_turn_key": prior_resume_key,
        **execution.validation_receipt(),
    }
    pending_path.write_text(json.dumps(prior_pending), encoding="utf-8")
    orig_pending_turn = worker.pending_turn

    def slow_pending_turn(*args, **kwargs):
        result = orig_pending_turn(*args, **kwargs)
        clock[0] += 0.75
        return result

    monkeypatch.setattr(worker, "pending_turn", slow_pending_turn)
    monkeypatch.setattr(worker, "os", SimpleNamespace(**(vars(os) | {"environ": env})))
    assert worker.main([]) == 75
    receipt = _receipt(env)
    assert receipt["ok"] is True
    assert receipt["budget_exhausted"] is True
    assert receipt["host_invoked"] is False
    assert receipt["turn_instance_id"] == prior_turn_id
    assert not marker.exists()
    assert pending_path.exists()
    saved = json.loads(pending_path.read_text(encoding="utf-8"))
    assert saved["turn_instance_id"] == prior_turn_id
    assert saved["resume_turn_key"] == prior_resume_key


def test_turn_before_popen_guard_rolls_back_new_pending_without_spawning_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    marker = tmp_path / "child-ran"
    env, clock = _turn_phase_env(
        tmp_path,
        monkeypatch,
        work_seconds=1.25,
        cli_payload={"ok": False, "result_kind": "host_failure", "reason": "should_not_run"},
    )
    _set_unspawned_marker_cli(env, marker)
    orig_child = worker.child_process

    @contextmanager
    def slow_pre_popen(*args, **kwargs):
        clock[0] += 0.75
        with orig_child(*args, **kwargs) as proc:
            yield proc

    monkeypatch.setattr(worker, "child_process", slow_pre_popen)
    monkeypatch.setattr(worker, "os", SimpleNamespace(**(vars(os) | {"environ": env})))
    assert worker.main([]) == 75
    receipt = _receipt(env)
    assert receipt["ok"] is True
    assert receipt["budget_exhausted"] is True
    assert receipt["host_invoked"] is False
    assert "turn_instance_id" not in receipt
    assert not marker.exists()
    assert not (Path(env["LOOPX_RUNTIME_ROOT"]) / "benchmark-pending-turn.json").exists()


def test_turn_reduced_post_pending_budget_rebuilds_timeout_and_preserves_stop_unconfirmed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    turn_key = "sha256:" + "f" * 64
    argv_log = tmp_path / "cli-argv.json"
    payload = {
        "ok": False,
        "result_kind": "host_failure",
        "reason": "codex_cli_stop_unconfirmed",
        "resume_turn_key": turn_key,
        "quota_slot_spend_count": 0,
    }
    env, clock = _turn_phase_env(
        tmp_path,
        monkeypatch,
        work_seconds=2.50,
        cli_payload=payload,
    )
    Path(env["LOOPX_CLI"]).write_text(
        f"#!{sys.executable}\n"
        f"import json, pathlib, sys\n"
        f"pathlib.Path({str(argv_log)!r}).write_text(json.dumps(sys.argv[1:]))\n"
        f"print(json.dumps({payload!r}))\n"
        "sys.exit(1)\n",
        encoding="utf-8",
    )
    orig_pending_turn = worker.pending_turn

    def slow_pending_turn(*args, **kwargs):
        result = orig_pending_turn(*args, **kwargs)
        clock[0] += 1.25
        return result

    orig_child = worker.native_child_process

    @contextmanager
    def slow_child(*args, **kwargs):
        with orig_child(*args, **kwargs) as proc:
            clock[0] += 1.50
            yield proc

    monkeypatch.setattr(worker, "pending_turn", slow_pending_turn)
    monkeypatch.setattr(worker, "native_child_process", slow_child)
    monkeypatch.setattr(worker, "os", SimpleNamespace(**(vars(os) | {"environ": env})))
    assert worker.main([]) == 1
    receipt = _receipt(env)
    assert receipt["ok"] is False
    assert not receipt.get("budget_exhausted")
    assert not receipt.get("timed_out")
    assert receipt["turn_execution"]["reason"] == "codex_cli_stop_unconfirmed"
    recorded_argv = json.loads(argv_log.read_text(encoding="utf-8"))
    timeout_arg = float(recorded_argv[recorded_argv.index("--timeout-seconds") + 1])
    assert timeout_arg == pytest.approx(1.25, abs=0.05)
    pending_path = Path(env["LOOPX_RUNTIME_ROOT"]) / "benchmark-pending-turn.json"
    assert json.loads(pending_path.read_text(encoding="utf-8"))["resume_turn_key"] == turn_key


def test_turn_positive_shrink_reclamps_real_cli_timeout_before_popen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    import runpy

    from tests.control_plane.canonical_authority_fixture import (
        initialize_canonical_source_fixture,
    )

    src = Path(__file__).resolve().parents[2]
    fixture_mod = runpy.run_path(str(src / "examples/loopx-turn-codex-cli-e2e-smoke.py"))
    project, runtime, _, registry = fixture_mod["_write_fixture"](tmp_path, turn_count=2)
    goal, agent = fixture_mod["GOAL_ID"], fixture_mod["AGENT_ID"]
    state_path = project / ".codex" / "goals" / goal / "ACTIVE_GOAL_STATE.md"
    initialize_canonical_source_fixture(runtime, goal, state_path=state_path, provider="sqlite")
    isolate_sqlite_runtime(tmp_path, monkeypatch)

    done_marker = tmp_path / "codex-finished"
    codex = write_python_host_fixture(
        tmp_path / "slow-codex",
        f"""#!{sys.executable}
import json, os, pathlib, re, sys, threading, time
args = sys.argv[1:]
if "--version" in args:
    print("codex-cli 0.169.1", flush=True)
    raise SystemExit(0)
if "app-server" in args and "--help" in args:
    print("Usage: codex app-server [OPTIONS]", flush=True)
    raise SystemExit(0)

def _send(payload):
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\\n")
    sys.stdout.flush()

def _sandbox_readback(cwd_val):
    for entry in args:
        if 'sandbox_mode="read-only"' in entry:
            return {{"type": "readOnly"}}
        if 'sandbox_mode="workspace-write"' in entry:
            return {{"type": "workspaceWrite", "writableRoots": [cwd_val]}}
        if "permissions.loopx_" in entry:
            return {{"type": "readOnly"}}
    return {{"type": "dangerFullAccess"}}

thread_id = "thr-shrink"
prompt = ""
turn_started = False
for raw_line in sys.stdin:
    line = raw_line.strip()
    if not line:
        continue
    msg = json.loads(line)
    method = msg.get("method")
    req_id = msg.get("id")
    params = msg.get("params") or {{}}
    if method == "initialize":
        _send({{"id": req_id, "result": {{"userAgent": "codex-cli/0.169.1"}}}})
    elif method == "initialized":
        continue
    elif method in ("thread/start", "thread/resume"):
        cwd_val = params.get("cwd") or os.getcwd()
        cfg = params.get("config") or {{}}
        effort = cfg.get("model_reasoning_effort")
        thread_id = params.get("threadId") or "thr-shrink"
        reply = {{
            "thread": {{"id": thread_id, "cwd": cwd_val, "turns": []}},
            "model": params.get("model") or "fixture-model",
            "approvalPolicy": "never",
            "sandbox": _sandbox_readback(cwd_val),
        }}
        if effort:
            reply["reasoningEffort"] = effort
        _send({{"id": req_id, "result": reply}})
    elif method == "thread/settings/update":
        effort = params.get("reasoningEffort") or params.get("effort")
        _send({{"id": req_id, "result": {{}}}})
        _send({{"method": "thread/settings/updated", "params": {{"threadId": thread_id, "threadSettings": {{"reasoningEffort": effort}}}}}})
    elif method == "thread/name/set":
        _send({{"id": req_id, "result": {{}}}})
    elif method == "turn/start":
        prompt = "".join(part.get("text", "") for part in (params.get("input") or []) if isinstance(part, dict))
        _send({{"id": req_id, "result": {{"turn": {{"id": "turn-1", "status": "inProgress", "items": [], "error": None}}}}}})
        _send({{"method": "turn/started", "params": {{"threadId": thread_id, "turn": {{"id": "turn-1", "status": "inProgress", "items": [], "error": None}}}}}})
        turn_started = True
        break
    elif req_id is not None:
        _send({{"id": req_id, "result": {{}}}})

if not turn_started:
    raise SystemExit(0)

interrupted = threading.Event()
def _control_reader():
    try:
        for raw in sys.stdin:
            text = raw.strip()
            if not text:
                continue
            try:
                ctrl = json.loads(text)
            except Exception:
                continue
            if ctrl.get("method") == "turn/interrupt":
                if ctrl.get("id") is not None:
                    _send({{"id": ctrl["id"], "result": {{}}}})
                interrupted.set()
                return
    finally:
        interrupted.set()

threading.Thread(target=_control_reader, daemon=True).start()

turn_key = re.search(r'"turn_key":"([^"]+)"', prompt).group(1)
if interrupted.wait(5.5):
    _send({{
        "method": "turn/completed",
        "params": {{"threadId": thread_id, "turn": {{"id": "turn-1", "status": "interrupted", "items": [], "error": None}}}},
    }})
    time.sleep(0.05)
    raise SystemExit(0)
pathlib.Path({str(done_marker)!r}).write_text("completed")
result = {{
    "schema_version": "loopx_turn_result_v0",
    "turn_key": turn_key,
    "result_kind": "validated_progress",
    "completed_phases": ["host_execute", "typed_result"],
    "classification": "shrink_reclamp_fixture",
    "recommended_action": "Continue.",
    "next_action": "Continue.",
    "delivery_batch_scale": "single_surface",
    "delivery_outcome": "outcome_progress",
    "vision_unchanged_reason": "Unchanged.",
    "summary": "Should not run past 1s reclamped timeout.",
    "work_evidence": ["artifact:shrink"],
    "validation_evidence": ["check:shrink"],
}}
_send({{
    "method": "item/completed",
    "params": {{
        "threadId": thread_id,
        "turnId": "turn-1",
        "item": {{"id": "msg-1", "type": "agentMessage", "phase": "final_answer", "text": json.dumps(result, ensure_ascii=False)}},
    }},
}})
_send({{
    "method": "turn/completed",
    "params": {{"threadId": thread_id, "turn": {{"id": "turn-1", "status": "completed", "items": [], "error": None}}}},
}})
interrupted.wait(5)
""",
    )
    cli = write_python_host_fixture(
        tmp_path / "loopx",
        f"#!{sys.executable}\nfrom loopx.cli import main\nraise SystemExit(main())\n",
    )
    skills = tmp_path / "skills"
    skills.mkdir()
    wake_logs = tmp_path / "logs" / "wakes"
    clock = [1000.0]
    monotonic_clock = [500.0]
    monkeypatch.setattr(
        worker,
        "time",
        SimpleNamespace(
            time=lambda: clock[0],
            time_ns=time.time_ns,
            monotonic=lambda: monotonic_clock[0],
        ),
    )
    popen_commands: list[list[str]] = []
    orig_popen = worker.subprocess.Popen

    def spy_popen(cmd, *args, **kwargs):
        if (
            isinstance(cmd, (list, tuple))
            and cmd
            and str(cmd[0]) != "ioreg"
            and not (
                Path(str(cmd[0])).name == "node"
                and (
                    list(cmd[1:]) == ["--version"]
                    or any("effect_runtime_server.ts" in str(arg) for arg in cmd[1:])
                )
            )
        ):
            popen_commands.append(list(cmd))
        return orig_popen(cmd, *args, **kwargs)

    monkeypatch.setattr(worker.subprocess, "Popen", spy_popen)
    orig_child = worker.child_process

    @contextmanager
    def shrink_before_popen(*args, **kwargs):
        clock[0] += 20.0
        monotonic_clock[0] += 20.0
        with orig_child(*args, **kwargs) as proc:
            yield proc

    monkeypatch.setattr(worker, "child_process", shrink_before_popen)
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
        "LOOPX_CONTEXT_DELIVERY": "off",
        "LOOPX_VALIDATION_COMMAND_JSON": json.dumps([sys.executable, "-c", "raise SystemExit(0)"]),
        "LOOPX_CODEX_HOME": str(tmp_path / "codex-home"),
        "LOOPX_SHARED_SKILLS": str(skills),
        "LOOPX_WAKE_LOG_DIR": str(wake_logs),
        "LOOPX_CODEX_SANDBOX": "workspace-write",
        "CODEX_BIN": str(codex),
        "LOOPX_USAGE_PING": "0",
        "LOOPX_PHASE_DEADLINE_EPOCH": str(1000.0 + 160.0 + 24.0),
    }
    monkeypatch.setenv("HOME", env["HOME"])
    monkeypatch.setattr(worker, "os", SimpleNamespace(**(vars(os) | {"environ": env})))
    rc = worker.main([])
    assert len(popen_commands) == 1
    recorded_argv = popen_commands[0]
    timeout_arg = float(recorded_argv[recorded_argv.index("--timeout-seconds") + 1])
    assert timeout_arg == pytest.approx(4.0, abs=0.05)
    assert not done_marker.exists()
    receipt = _receipt(env)
    assert receipt["ok"] is False
    assert receipt["turn_execution"]["result_kind"] == "host_failure"
    reason = receipt["turn_execution"]["reason"]
    assert reason in {"codex_cli_timeout", "codex_cli_stop_unconfirmed"}
    if reason == "codex_cli_timeout":
        assert receipt.get("budget_exhausted") is True
        assert rc == 75
    else:
        assert not receipt.get("budget_exhausted")
        assert rc == 1
    pending_path = runtime / "benchmark-pending-turn.json"
    assert pending_path.exists()
    assert json.loads(pending_path.read_text(encoding="utf-8")).get("resume_turn_key") == (
        receipt["turn_execution"]["resume_turn_key"]
    )


def test_turn_positive_shrink_flips_phase_selected_timeout_and_sets_budget_exhausted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    payload = _turn_timeout_execution()
    env, clock = _turn_phase_env(
        tmp_path,
        monkeypatch,
        work_seconds=24.0,
        independent=15.0,
        cli_payload=payload,
    )
    popen_commands: list[list[str]] = []
    orig_popen = worker.subprocess.Popen

    def spy_popen(cmd, *args, **kwargs):
        if (
            isinstance(cmd, (list, tuple))
            and cmd
            and str(cmd[0]) != "ioreg"
            and not (
                Path(str(cmd[0])).name == "node"
                and (
                    list(cmd[1:]) == ["--version"]
                    or any("effect_runtime_server.ts" in str(arg) for arg in cmd[1:])
                )
            )
        ):
            popen_commands.append(list(cmd))
        return orig_popen(cmd, *args, **kwargs)

    monkeypatch.setattr(worker.subprocess, "Popen", spy_popen)
    orig_child = worker.child_process

    @contextmanager
    def shrink_before_popen(*args, **kwargs):
        clock[0] += 20.0
        with orig_child(*args, **kwargs) as proc:
            yield proc

    orig_native = worker.native_child_process

    @contextmanager
    def run_to_deadline(*args, **kwargs):
        with orig_native(*args, **kwargs) as proc:
            clock[0] += 4.0
            yield proc

    monkeypatch.setattr(worker, "child_process", shrink_before_popen)
    monkeypatch.setattr(worker, "native_child_process", run_to_deadline)
    monkeypatch.setattr(worker, "os", SimpleNamespace(**(vars(os) | {"environ": env})))
    assert worker.main([]) == 75
    assert len(popen_commands) == 1
    recorded_argv = popen_commands[0]
    timeout_arg = float(recorded_argv[recorded_argv.index("--timeout-seconds") + 1])
    assert timeout_arg == pytest.approx(4.0, abs=0.05)
    receipt = _receipt(env)
    assert receipt["ok"] is False
    assert receipt["budget_exhausted"] is True


@pytest.mark.parametrize("existing_pending", [False, True], ids=["fresh", "existing_pending"])
def test_turn_entry_subsecond_phase_budget_exits_75_and_preserves_existing_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, existing_pending: bool,
):
    marker = tmp_path / "child-ran"
    env, _clock = _turn_phase_env(
        tmp_path,
        monkeypatch,
        work_seconds=0.05,
        cli_payload={"ok": False, "result_kind": "host_failure", "reason": "should_not_run"},
    )
    _set_unspawned_marker_cli(env, marker)
    pending_path = Path(env["LOOPX_RUNTIME_ROOT"]) / "benchmark-pending-turn.json"
    prior_turn_id = "prior-entry-turn-1"
    prior_resume_key = "sha256:" + "d" * 64
    if existing_pending:
        execution = worker.Execution(
            mode="turn",
            context="resume",
            sandbox=env.get("LOOPX_CODEX_SANDBOX", "danger-full-access"),
            validation_command=json.loads(env["LOOPX_VALIDATION_COMMAND_JSON"]),
        )
        pending_path.write_text(
            json.dumps(
                {
                    "turn_instance_id": prior_turn_id,
                    "resume_turn_key": prior_resume_key,
                    **execution.validation_receipt(),
                }
            ),
            encoding="utf-8",
        )
    monkeypatch.setattr(worker, "os", SimpleNamespace(**(vars(os) | {"environ": env})))
    assert worker.main([]) == 75
    receipt = _receipt(env)
    assert receipt["ok"] is True
    assert receipt["budget_exhausted"] is True
    assert receipt["host_invoked"] is False
    assert not marker.exists()
    if existing_pending:
        assert pending_path.exists()
        saved = json.loads(pending_path.read_text(encoding="utf-8"))
        assert saved["turn_instance_id"] == prior_turn_id
        assert saved["resume_turn_key"] == prior_resume_key
    else:
        assert not pending_path.exists()


@pytest.mark.parametrize("authority_provider", ["file", "sqlite"])
@pytest.mark.parametrize("existing_pending", [False, True], ids=["fresh", "existing_pending"])
def test_turn_subsecond_shrink_below_native_floor_aborts_before_popen_and_preserves_pending(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    authority_provider: str,
    existing_pending: bool,
):
    import runpy

    from tests.control_plane.canonical_authority_fixture import (
        initialize_canonical_source_fixture,
    )

    src = Path(__file__).resolve().parents[2]
    fixture_mod = runpy.run_path(str(src / "examples/loopx-turn-codex-cli-e2e-smoke.py"))
    project, runtime, _, registry = fixture_mod["_write_fixture"](tmp_path, turn_count=2)
    goal, agent = fixture_mod["GOAL_ID"], fixture_mod["AGENT_ID"]
    state_path = project / ".codex" / "goals" / goal / "ACTIVE_GOAL_STATE.md"
    initialize_canonical_source_fixture(
        runtime, goal, state_path=state_path, provider=authority_provider
    )
    if authority_provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)

    committed_marker = tmp_path / "fast-codex-ran"
    codex = write_python_host_fixture(
        tmp_path / "fast-codex",
        f"""#!{sys.executable}
import json, pathlib, re, sys, time
args = sys.argv[1:]
prompt = sys.stdin.read()
turn_key = re.search(r'"turn_key":"([^"]+)"', prompt).group(1)
print(json.dumps({{"type": "thread.started", "thread_id": "thr-subsec"}}), flush=True)
time.sleep(0.26)
pathlib.Path({str(committed_marker)!r}).write_text("committed")
out_path = pathlib.Path(args[args.index("--output-last-message") + 1])
out_path.write_text(json.dumps({{
    "schema_version": "loopx_turn_result_v0",
    "turn_key": turn_key,
    "result_kind": "validated_progress",
    "completed_phases": ["host_execute", "typed_result"],
    "classification": "subsecond_floor_fixture",
    "recommended_action": "Continue.",
    "next_action": "Continue.",
    "delivery_batch_scale": "single_surface",
    "delivery_outcome": "outcome_progress",
    "vision_unchanged_reason": "Unchanged.",
    "summary": "Fast Turn must not run when remaining work is 50 ms below 1s native floor.",
    "work_evidence": ["artifact:subsec"],
    "validation_evidence": ["check:subsec"],
}}), encoding="utf-8")
""",
    )
    cli = write_python_host_fixture(
        tmp_path / "loopx",
        f"#!{sys.executable}\nfrom loopx.cli import main\nraise SystemExit(main())\n",
    )
    skills = tmp_path / "skills"
    skills.mkdir()
    wake_logs = tmp_path / "logs" / "wakes"
    validation_cmd = [sys.executable, "-c", "raise SystemExit(0)"]
    pending_path = runtime / "benchmark-pending-turn.json"
    prior_turn_id = "prior-subsec-turn-1"
    prior_resume_key = "sha256:" + "a" * 64
    if existing_pending:
        execution = worker.Execution(
            mode="turn",
            context="resume",
            sandbox="workspace-write",
            validation_command=validation_cmd,
        )
        pending_path.write_text(
            json.dumps(
                {
                    "turn_instance_id": prior_turn_id,
                    "resume_turn_key": prior_resume_key,
                    **execution.validation_receipt(),
                }
            ),
            encoding="utf-8",
        )

    clock = [1000.0]
    monotonic_clock = [500.0]
    monkeypatch.setattr(
        worker,
        "time",
        SimpleNamespace(
            time=lambda: clock[0],
            time_ns=time.time_ns,
            monotonic=lambda: monotonic_clock[0],
        ),
    )
    popen_commands: list[list[str]] = []
    orig_popen = worker.subprocess.Popen

    def spy_popen(cmd, *args, **kwargs):
        if (
            isinstance(cmd, (list, tuple))
            and cmd
            and str(cmd[0]) != "ioreg"
            and not (
                Path(str(cmd[0])).name == "node"
                and (
                    list(cmd[1:]) == ["--version"]
                    or any("effect_runtime_server.ts" in str(arg) for arg in cmd[1:])
                )
            )
        ):
            popen_commands.append(list(cmd))
        return orig_popen(cmd, *args, **kwargs)

    monkeypatch.setattr(worker.subprocess, "Popen", spy_popen)
    orig_child = worker.child_process

    @contextmanager
    def shrink_to_50ms_before_popen(*args, **kwargs):
        clock[0] += 23.95
        monotonic_clock[0] += 23.95
        with orig_child(*args, **kwargs) as proc:
            yield proc

    monkeypatch.setattr(worker, "child_process", shrink_to_50ms_before_popen)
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
        "LOOPX_CONTEXT_DELIVERY": "off",
        "LOOPX_VALIDATION_COMMAND_JSON": json.dumps(validation_cmd),
        "LOOPX_CODEX_HOME": str(tmp_path / "codex-home"),
        "LOOPX_SHARED_SKILLS": str(skills),
        "LOOPX_WAKE_LOG_DIR": str(wake_logs),
        "LOOPX_CODEX_SANDBOX": "workspace-write",
        "CODEX_BIN": str(codex),
        "LOOPX_USAGE_PING": "0",
        "LOOPX_PHASE_DEADLINE_EPOCH": str(1000.0 + 160.0 + 24.0),
    }
    monkeypatch.setenv("HOME", env["HOME"])
    monkeypatch.setattr(worker, "os", SimpleNamespace(**(vars(os) | {"environ": env})))
    rc = worker.main([])
    assert rc == 75
    assert len(popen_commands) == 0
    assert not committed_marker.exists()
    receipt = _receipt(env)
    assert receipt["ok"] is True
    assert receipt["budget_exhausted"] is True
    assert receipt["host_invoked"] is False
    if existing_pending:
        assert receipt["turn_instance_id"] == prior_turn_id
        assert pending_path.exists()
        saved = json.loads(pending_path.read_text(encoding="utf-8"))
        assert saved["turn_instance_id"] == prior_turn_id
        assert saved["resume_turn_key"] == prior_resume_key
    else:
        assert "turn_instance_id" not in receipt
        assert not pending_path.exists()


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


def _write_lease_releasing_codex(root: Path, *, marker_name: str, marker_prefix: str, registry: Path, runtime: Path, goal: str, todo_id: str, agent: str, lease: dict, claim: list[str]) -> Path:
    return write_python_host_fixture(
        root / "release-codex",
        f"""#!{sys.executable}
import json, os, pathlib, re, subprocess, sys, threading
from loopx.control_plane.work_items.task_lease import release_task_lease

args = sys.argv[1:]
if "--version" in args:
    print("codex-cli 0.169.1", flush=True)
    raise SystemExit(0)
if "app-server" in args and "--help" in args:
    print("Usage: codex app-server [OPTIONS]", flush=True)
    raise SystemExit(0)

def _send(payload):
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\\n")
    sys.stdout.flush()

def _sandbox_readback(cwd_val):
    for entry in args:
        if 'sandbox_mode="read-only"' in entry:
            return {{"type": "readOnly"}}
        if 'sandbox_mode="workspace-write"' in entry:
            return {{"type": "workspaceWrite", "writableRoots": [cwd_val]}}
        if "permissions.loopx_" in entry:
            return {{"type": "readOnly"}}
    return {{"type": "dangerFullAccess"}}

thread_id = "session-fixture-0001"
prompt = ""
turn_started = False
for raw_line in sys.stdin:
    line = raw_line.strip()
    if not line:
        continue
    msg = json.loads(line)
    method = msg.get("method")
    req_id = msg.get("id")
    params = msg.get("params") or {{}}
    if method == "initialize":
        _send({{"id": req_id, "result": {{"userAgent": "codex-cli/0.169.1"}}}})
    elif method == "initialized":
        continue
    elif method in ("thread/start", "thread/resume"):
        cwd_val = params.get("cwd") or os.getcwd()
        cfg = params.get("config") or {{}}
        effort = cfg.get("model_reasoning_effort")
        thread_id = params.get("threadId") or "session-fixture-0001"
        reply = {{
            "thread": {{"id": thread_id, "cwd": cwd_val, "turns": []}},
            "model": params.get("model") or "fixture-model",
            "approvalPolicy": "never",
            "sandbox": _sandbox_readback(cwd_val),
        }}
        if effort:
            reply["reasoningEffort"] = effort
        _send({{"id": req_id, "result": reply}})
    elif method == "thread/settings/update":
        effort = params.get("reasoningEffort") or params.get("effort")
        _send({{"id": req_id, "result": {{}}}})
        _send({{"method": "thread/settings/updated", "params": {{"threadId": thread_id, "threadSettings": {{"reasoningEffort": effort}}}}}})
    elif method == "thread/name/set":
        _send({{"id": req_id, "result": {{}}}})
    elif method == "turn/start":
        prompt = "".join(part.get("text", "") for part in (params.get("input") or []) if isinstance(part, dict))
        _send({{"id": req_id, "result": {{"turn": {{"id": "turn-1", "status": "inProgress", "items": [], "error": None}}}}}})
        _send({{"method": "turn/started", "params": {{"threadId": thread_id, "turn": {{"id": "turn-1", "status": "inProgress", "items": [], "error": None}}}}}})
        turn_started = True
        break
    elif req_id is not None:
        _send({{"id": req_id, "result": {{}}}})

if not turn_started:
    raise SystemExit(0)

interrupted = threading.Event()
def _control_reader():
    try:
        for raw in sys.stdin:
            text = raw.strip()
            if not text:
                continue
            try:
                ctrl = json.loads(text)
            except Exception:
                continue
            if ctrl.get("method") == "turn/interrupt":
                if ctrl.get("id") is not None:
                    _send({{"id": ctrl["id"], "result": {{}}}})
                interrupted.set()
                return
    finally:
        interrupted.set()

threading.Thread(target=_control_reader, daemon=True).start()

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
    released = release_task_lease(
        registry_path=pathlib.Path({str(registry)!r}),
        runtime_root=pathlib.Path({str(runtime)!r}),
        goal_id={goal!r}, todo_id={todo_id!r}, owner={agent!r}, idempotency_key={lease["idempotency_key"]!r},
        expected_version={lease["version"]!r},
    )
    assert released["ok"] is True, released
    claimed = subprocess.check_output([*{claim!r}, "second-epoch"])
    assert json.loads(claimed)["ok"] is True
result = {{
    "schema_version": "loopx_turn_result_v0", "turn_key": turn_key,
    "result_kind": "validated_progress", "completed_phases": ["host_execute", "typed_result"],
    "classification": f"real_cli_e2e_step_{{turn_number}}_progress",
    "recommended_action": f"Advance the marker to step {{turn_number + 1}}.",
    "next_action": f"Run the independently validated step {{turn_number + 1}} Turn.",
    "delivery_batch_scale": "single_surface", "delivery_outcome": "outcome_progress",
    "vision_unchanged_reason": "The fixture objective remains unchanged.",
    "summary": f"The isolated public marker reached step {{turn_number}}.",
    "work_evidence": ["artifact:turn-e2e-marker"], "validation_evidence": ["check:marker-file-readback"],
}}
_send({{
    "method": "item/completed",
    "params": {{
        "threadId": thread_id,
        "turnId": "turn-1",
        "item": {{"id": "msg-1", "type": "agentMessage", "phase": "final_answer", "text": json.dumps(result, ensure_ascii=False)}},
    }},
}})
_send({{
    "method": "turn/completed",
    "params": {{"threadId": thread_id, "turn": {{"id": "turn-1", "status": "completed", "items": [], "error": None}}}},
}})
interrupted.wait(5)
""",
    )


def test_turn_retires_frozen_writeback_failed_pending_turn(tmp_path, monkeypatch):
    def settings(project, validator):
        return worker_env(project) | {
            "LOOPX_EXECUTION_MODE": "turn", "LOOPX_TASK_ENTRY": "loopx-planned",
            "LOOPX_ITERATION_CONTEXT": "resume", "LOOPX_TASK_STAGE": "execute",
            "LOOPX_VALIDATION_COMMAND_JSON": json.dumps(validator),
        }

    _assert_frozen_writeback_rotation(tmp_path, monkeypatch, settings)


def _assert_frozen_writeback_rotation(tmp_path, monkeypatch, settings):
    import runpy
    import subprocess
    from benchmark.runtime.scheduler import worker_command
    from loopx.control_plane.work_items.task_lease import inspect_task_lease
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
    # Rotate an ordinary Todo claim during dispatch. An explicit execution
    # lease would refuse a new Turn before the host could run.
    claim = [
        sys.executable, "-m", "loopx.entrypoint", "--format", "json", "--registry", str(registry),
        "--runtime-root", str(runtime), "todo", "claim", "--goal-id", goal, "--todo-id", todo_id,
        "--agent-id", agent, "--claimed-by", agent, "--claim-operation-id",
    ]
    acquired = json.loads(subprocess.check_output([*claim, "first-epoch"], cwd=src))
    assert acquired["ok"] is True
    state = inspect_task_lease(registry_path=registry, runtime_root=runtime, goal_id=goal, todo_id=todo_id)
    assert state["active"] is True and state["lease"]["owner"] == agent
    codex = _write_lease_releasing_codex(
        tmp_path, marker_name=fixture_mod["MARKER_NAME"], marker_prefix=fixture_mod["MARKER_PREFIX"],
        registry=registry, runtime=runtime, goal=goal, todo_id=todo_id, agent=agent, lease=state["lease"], claim=claim,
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
    env = settings(project, validator) | {
        "HOME": str(tmp_path / "isolated-home"), "PYTHONPATH": str(src),
        "LOOPX_CLI": str(cli), "LOOPX_GOAL_ID": goal, "LOOPX_AGENT_ID": agent,
        "LOOPX_REGISTRY": str(registry), "LOOPX_RUNTIME_ROOT": str(runtime),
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

    # Retiring a stale worker key does not settle the original host effects.
    third = tick()
    assert third["turn_id"] != first["turn_id"]
    assert third["ok"] is False, third
    execution = third["turn_execution"]
    recovery = execution["unsettled_host_turn_recovery"]
    assert recovery["repair"] == "resume_prior_turn"
    assert recovery["prior_turn_instance_id"] == first["turn_id"]
    assert recovery["binding_id"] == todo_id
    assert "durable_writeback_receipt" in recovery["missing_receipts"]
    assert execution["effects"]["host_invoked"] is False
    assert execution["effects"]["quota_spent"] is False
    assert workspace_marker.read_text() == fixture_mod["_marker_value"](1)
    assert json.loads(pending.read_text())["turn_instance_id"] == third["turn_id"]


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
        "conflicting_writeback",
        "unknown_host_start",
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
    if case == "conflicting_writeback":
        recorded_effects["durable_writeback"] = True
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
    if case == "unknown_host_start":
        recorded_effects["host_invoked"] = None
        journal_obs.update(journal_status="in_progress", completed_phases=[], recovery_decision={
            "action": "blocked", "reason": "host_outcome_unknown", "resume_from": "host_execute",
            "can_continue": False, "reinvoke_host": False,
        })
        payload["host_failure"] = {"kind": "contract_rejected", "attempt": 1}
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
    assert not receipt_unavail.get("frozen_predispatch_paused")
    pending_unavail = runtime_unavail / "benchmark-pending-turn.json"
    assert pending_unavail.exists()
    assert json.loads(pending_unavail.read_text())["resume_turn_key"] == turn_key_unavail

    # 2. Observed non-false counterfactual (real unmodified CLI): when the journal already
    # has host_attempt_count >= 1, recorded_effects.host_invoked is None (uncertain), so
    # worker must preserve pending while signaling frozen_predispatch_paused (exit 75)
    # so unattended external schedulers stop instead of spinning endlessly.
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
    assert receipt_uncertain["frozen_predispatch_paused"] is True
    pending_uncertain = runtime_uncertain / "benchmark-pending-turn.json"
    assert pending_uncertain.exists()
    pending_uncertain_payload = json.loads(pending_uncertain.read_text())
    assert pending_uncertain_payload["resume_turn_key"] == turn_key_uncertain
    assert not receipt_uncertain.get("budget_exhausted")
    from benchmark.runtime.scheduler import WAKE_STOP_EXIT_CODE

    monkeypatch.setattr(sys, "argv", ["worker"])
    for key, val in env_uncertain.items():
        monkeypatch.setenv(key, val)
    assert worker.main() == WAKE_STOP_EXIT_CODE

    assert json.loads(pending_uncertain.read_text()) == pending_uncertain_payload

    # 2b. Sibling selection-changed counterfactual: when another open Todo becomes
    # runnable after attempt 1, `build_turn_error_payload(..., execution_started=True)`
    # emits `error_code="current_turn_selection_changed"` with `effects.host_invoked=None`;
    # worker must likewise pause with `frozen_predispatch_paused=True` (exit 75).
    state_uncertain = (
        Path(env_uncertain["LOOPX_PROJECT"])
        / ".codex"
        / "goals"
        / goal
        / "ACTIVE_GOAL_STATE.md"
    )
    sel_todos = read_fixture_todos(state_uncertain)
    sel_todos[0]["status"] = "deferred"
    sel_todos[0]["resume_when"] = "todo_done:todo_sibling_open_000000002"
    sel_todos.append(
        {
            **sel_todos[0],
            "todo_id": "todo_sibling_open_000000002",
            "status": "open",
            "resume_when": None,
            "title": "Sibling runnable task",
            "text": "[P1] Sibling runnable task",
        }
    )
    advance_canonical_fixture_authority(
        runtime_uncertain,
        goal,
        build_todo_runtime_shadow_projection(
            goal_id=goal, todos=sel_todos, handoff_mode="soft_claim"
        ),
        operation_id=f"selection-changed-{provider}",
    )
    receipt_sel_changed = worker.run_once(env_uncertain)
    assert receipt_sel_changed["ok"] is False
    assert receipt_sel_changed["turn_execution"]["error_code"] in {
        "goal_launch_not_allowed",
        "current_turn_selection_changed",
    }
    assert receipt_sel_changed["frozen_predispatch_paused"] is True
    assert worker.main() == WAKE_STOP_EXIT_CODE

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
