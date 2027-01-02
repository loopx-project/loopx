"""The plain control shares the work deadline even when preparation is slow."""
from contextlib import contextmanager
import subprocess
import time
from types import SimpleNamespace

import pytest

from benchmark.runtime import worker
from benchmark.tests.test_shared_codex_runtime import worker_env


@pytest.mark.parametrize("prepare,admit,cap,wait,phase_stop", [
    (10, 0, None, None, True),  # already spent during preparation
    (3, 7, None, None, True),   # expires immediately before launch
    (3, 8, 2, None, True),
    (3, 1, None, 6, True),
    (3, 1, 6, 6, True),
    (3, 1, 2, 2, False),
])
def test_plain_dispatch_and_timeout(tmp_path, monkeypatch, prepare, admit, cap, wait, phase_stop):
    env = worker_env(tmp_path)
    env["LOOPX_PHASE_DEADLINE_EPOCH"] = str(1010 + worker.PHASE_WORK_RESERVE_SECONDS)
    env.pop("LOOPX_CODEX_TURN_TIMEOUT_SEC", None)
    if cap is not None:
        env["LOOPX_CODEX_TURN_TIMEOUT_SEC"] = str(cap)
    clock = [1000]
    monkeypatch.setattr(worker, "time", SimpleNamespace(
        time=lambda: clock[0], time_ns=time.time_ns, monotonic=time.monotonic))
    original_prepare = worker.prepare_codex_home
    original_child = worker.child_process
    waits = []

    def prepare_home(*args, **kwargs):
        original_prepare(*args, **kwargs)
        clock[0] += prepare

    @contextmanager
    def child(*args, **kwargs):
        clock[0] += admit
        with original_child(*args, **kwargs) as process:
            def timeout(*, input, timeout):
                waits.append(timeout)
                raise subprocess.TimeoutExpired(process.args, timeout)
            monkeypatch.setattr(process, "communicate", timeout)
            yield process

    monkeypatch.setattr(worker, "prepare_codex_home", prepare_home)
    monkeypatch.setattr(worker, "child_process", child)
    receipt = worker.run_once(env)
    assert waits == ([] if wait is None else [wait])
    assert receipt.get("budget_exhausted", False) is phase_stop
    assert receipt["timed_out"] is (wait is not None)
    assert receipt["ok"] is (wait is None)
    if wait is None:
        assert receipt["host_invoked"] is False
    assert "turn_instance_id" not in receipt
