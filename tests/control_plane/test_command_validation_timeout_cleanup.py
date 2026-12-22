from __future__ import annotations

import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest

from loopx.control_plane.turn_driver import command_validation as command_validation_module
from loopx.control_plane.turn_driver.command_validation import (
    build_loopx_turn_command_validator,
)


def test_command_validator_timeout_terminates_grandchild_process_group(tmp_path: Path) -> None:
    if os.name == "nt":
        pytest.skip("POSIX process-group cleanup test")

    pid_file = tmp_path / "grandchild.pid"
    script = tmp_path / "spawn_child.py"
    script.write_text(
        "import subprocess, sys, time\n"
        f"child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(pid_file)!r}, 'w', encoding='utf-8').write(str(child.pid))\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )

    validate = build_loopx_turn_command_validator(
        [sys.executable, str(script)],
        project=tmp_path,
        timeout_seconds=1.0,
    )
    receipt = validate({}, {})
    assert receipt["status"] == "inconclusive"
    assert receipt["recovery_kind"] == "repair_required"

    child_pid = int(pid_file.read_text(encoding="utf-8").strip())
    deadline = time.monotonic() + 2.0
    alive = True
    while time.monotonic() < deadline:
        try:
            os.kill(child_pid, 0)
        except ProcessLookupError:
            alive = False
            break
        time.sleep(0.05)
    assert alive is False, f"grandchild validator process {child_pid} leaked after timeout"


def test_command_validator_timeout_kills_redirected_sigterm_ignoring_group_worker(
    tmp_path: Path,
) -> None:
    if os.name == "nt":
        pytest.skip("POSIX process-group cleanup test")

    worker_pid_file = tmp_path / "worker.pid"
    worker_log = tmp_path / "worker.log"
    worker_script = tmp_path / "worker.py"
    worker_script.write_text(
        "import os, signal, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        f"open({str(worker_pid_file)!r}, 'w', encoding='utf-8').write(str(os.getpid()))\n"
        "deadline = time.monotonic() + 5.0\n"
        "while time.monotonic() < deadline:\n"
        f"    with open({str(worker_log)!r}, 'a', encoding='utf-8') as fh:\n"
        "        fh.write('tick\\n')\n"
        "        fh.flush()\n"
        "    time.sleep(0.03)\n",
        encoding="utf-8",
    )

    leader_script = tmp_path / "leader.py"
    leader_script.write_text(
        "import subprocess, sys, time\n"
        f"subprocess.Popen([sys.executable, {str(worker_script)!r}], "
        "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )

    bystander = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        validate = build_loopx_turn_command_validator(
            [sys.executable, str(leader_script)],
            project=tmp_path,
            timeout_seconds=1.0,
        )
        receipt = validate({}, {})
        assert receipt["status"] == "inconclusive"
        assert receipt["recovery_kind"] == "repair_required"

        size_at_return = worker_log.stat().st_size
        assert size_at_return > 0
        time.sleep(0.45)
        assert worker_log.stat().st_size == size_at_return, (
            "redirected same-group worker continued writing after validator timeout returned"
        )

        worker_pid = int(worker_pid_file.read_text(encoding="utf-8").strip())
        with pytest.raises(ProcessLookupError):
            os.kill(worker_pid, 0)

        assert bystander.poll() is None, "outside-group bystander process should remain alive"
    finally:
        if bystander.poll() is None:
            bystander.terminate()
            try:
                bystander.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                bystander.kill()
                bystander.wait(timeout=2.0)


def test_command_validator_timeout_escalates_before_reaping_without_procfs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if os.name == "nt":
        pytest.skip("POSIX process-group cleanup test")

    events: list[str] = []

    class FakeProc:
        pid = 424242
        returncode: int | None = None

        def communicate(self, timeout: float | None = None) -> tuple[str, str]:
            events.append("communicate")
            self.returncode = -signal.SIGKILL
            return "", ""

        def poll(self) -> int | None:
            return self.returncode

    monkeypatch.setattr(command_validation_module, "_PROC_ROOT", tmp_path / "missing-proc")
    monkeypatch.setattr(command_validation_module, "_KILLPG_GRACE_SECONDS", 0.05)
    monkeypatch.setattr(
        command_validation_module,
        "_terminate_validator_process_group",
        lambda proc, sig: events.append(f"killpg:{sig}:reaped={proc.returncode is not None}"),
    )

    command_validation_module._cleanup_timed_out_validator_process_group(FakeProc())  # type: ignore[arg-type]
    assert events == [
        f"killpg:{signal.SIGTERM}:reaped=False",
        f"killpg:{getattr(signal, 'SIGKILL', signal.SIGTERM)}:reaped=False",
        "communicate",
    ]
