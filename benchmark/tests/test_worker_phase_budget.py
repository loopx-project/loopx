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
    assert worker.main() == 75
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
    assert worker.main() == 1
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
    assert worker.main() == 1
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
    assert worker.main() == 1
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
    rc = worker.main()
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
    rc = worker.main()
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
    assert worker.main() == 75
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
    assert worker.main() == 75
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
    assert worker.main() == 75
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
    assert worker.main() == 1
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
import json, pathlib, re, sys, time
args = sys.argv[1:]
prompt = sys.stdin.read()
turn_key = re.search(r'"turn_key":"([^"]+)"', prompt).group(1)
print(json.dumps({{"type": "thread.started", "thread_id": "thr-shrink"}}), flush=True)
time.sleep(5.5)
pathlib.Path({str(done_marker)!r}).write_text("completed")
out_path = pathlib.Path(args[args.index("--output-last-message") + 1])
out_path.write_text(json.dumps({{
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
    rc = worker.main()
    assert rc == 1
    assert len(popen_commands) == 1
    recorded_argv = popen_commands[0]
    timeout_arg = float(recorded_argv[recorded_argv.index("--timeout-seconds") + 1])
    assert timeout_arg == pytest.approx(4.0, abs=0.05)
    assert not done_marker.exists()
    receipt = _receipt(env)
    assert receipt["ok"] is False
    assert not receipt.get("budget_exhausted")
    assert receipt["turn_execution"]["result_kind"] == "host_failure"
    assert receipt["turn_execution"]["reason"] in {"codex_cli_timeout", "codex_cli_stop_unconfirmed"}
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
    assert worker.main() == 75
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
    assert worker.main() == 75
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
    rc = worker.main()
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
