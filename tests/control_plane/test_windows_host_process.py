"""Real Windows descendant cleanup, including loss of the Python owner."""
from __future__ import annotations

import csv
import json
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

from loopx.control_plane.turn_driver import host_process_transport as transport

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Object transport")


def host_source(marker: Path, pid: Path, *, exit_leader: bool = False) -> str:
    child = (
        "import os,time;from pathlib import Path;"
        f"Path({str(pid)!r}).write_text(str(os.getpid()));"
        f"p=Path({str(marker)!r});"
        "\nwhile True:\n with p.open('a') as f:f.write('x');f.flush()\n time.sleep(.02)"
    )
    return (
        "import subprocess,sys,time;from pathlib import Path;"
        f"subprocess.Popen([sys.executable,'-c',{child!r}],stdin=subprocess.DEVNULL,"
        "stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,close_fds=True);"
        f"p=Path({str(marker)!r});"
        "\nwhile not p.exists():time.sleep(.01)\n"
        "print('started',flush=True)\n" + ("" if exit_leader else "time.sleep(60)")
    )


def clean_fixture_child(pid: Path) -> None:
    # Only a child this test actually launched and recorded; never enumerate processes.
    if pid.exists():
        try:
            os.kill(int(pid.read_text()), 9)
        except (ProcessLookupError, PermissionError, OSError):
            pass


@pytest.mark.parametrize("boundary", ["leader_exit", "timeout", "consumer_failure"])
def test_windows_real_host_descendants_stop_before_return(tmp_path: Path, boundary: str) -> None:
    marker, pid, record = (tmp_path / name for name in ("writes", "child.pid", "host.json"))
    environment = {**os.environ, transport.HOST_PROCESS_RECORD_ENV: str(record)}
    def consume(_text: str) -> None:
        if boundary == "consumer_failure":
            raise ValueError("consumer rejected")
    try:
        def run():
            return transport.run_host_process(
                [sys.executable, "-c", host_source(marker, pid, exit_leader=boundary == "leader_exit")],
                project=tmp_path, input_text="", timeout_seconds=2,
                environment=environment, on_stdout=consume,
            )
        if boundary == "consumer_failure":
            with pytest.raises(ValueError, match="consumer rejected"):
                run()
        else:
            result = run()
            assert result["outcome"] == ("exited" if boundary == "leader_exit" else "timeout")
        assert marker.exists(), "The real descendant must have executed"
        assert transport.execution_host_drain(record) == transport.HOST_PROCESS_DRAINED
        before = marker.read_bytes()
        time.sleep(.2)
        assert marker.read_bytes() == before, "A descendant continued writing after cleanup"
    finally:
        clean_fixture_child(pid)


def test_windows_cold_readback_after_owner_kill_sees_whole_job_exit(tmp_path: Path) -> None:
    marker, pid, record = (tmp_path / name for name in ("writes", "child.pid", "host.json"))
    argv = [sys.executable, "-c", host_source(marker, pid)]
    source = (
        "from pathlib import Path;from loopx.control_plane.turn_driver.host_process_transport "
        f"import run_host_process;run_host_process({argv!r},project=Path({str(tmp_path)!r}),"
        "input_text='',timeout_seconds=60)"
    )
    owner = subprocess.Popen([sys.executable, "-c", source],
        env={**os.environ, transport.HOST_PROCESS_RECORD_ENV: str(record)},
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 10
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(.02)
        assert marker.exists(), "Host never launched"
        assert transport.execution_host_drain(record) == transport.HOST_PROCESS_DRAINING
        owner.kill()
        owner.wait(timeout=5)
        deadline = time.monotonic() + 5
        while transport.execution_host_drain(record) != transport.HOST_PROCESS_DRAINED and time.monotonic() < deadline:
            time.sleep(.02)
        assert transport.execution_host_drain(record) == transport.HOST_PROCESS_DRAINED
        before = marker.read_bytes()
        time.sleep(.2)
        assert marker.read_bytes() == before
    finally:
        if owner.poll() is None:
            owner.kill()
            owner.wait(timeout=5)
        clean_fixture_child(pid)


def test_windows_legacy_finished_pid_does_not_prove_job_drain(tmp_path: Path) -> None:
    record = tmp_path / "old.json"
    from loopx.file_lock import lock_holder_host_label
    record.write_text(json.dumps({"schema_version": transport.HOST_PROCESS_RECORD_SCHEMA_VERSION,
        "host": lock_holder_host_label(), "supervises": "host", "supervision": "direct",
        "phase": "finished", "bridge_pid": 9999999, "process_group": None}))
    assert transport.execution_host_drain(record) == transport.HOST_PROCESS_UNSUPPORTED_PLATFORM


def test_windows_job_assignment_failure_launches_no_host(tmp_path: Path, monkeypatch) -> None:
    from loopx.control_plane.turn_driver.windows_host_job import WindowsHostJob
    marker = tmp_path / "must-not-execute"
    def deny(_self, _process):
        raise PermissionError("assignment rejected")
    monkeypatch.setattr(WindowsHostJob, "assign", deny)
    with pytest.raises(PermissionError, match="assignment rejected"):
        transport.run_host_process([sys.executable, "-c", f"from pathlib import Path;Path({str(marker)!r}).write_text('bad')"],
            project=tmp_path, input_text="", timeout_seconds=5)
    assert not marker.exists()


def test_windows_job_finish_failure_still_releases_launch_resources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.control_plane.turn_driver.host_bridge_transport import GuardedHostBridge
    from loopx.control_plane.turn_driver.windows_host_job import WindowsHostJob

    record_path = tmp_path / "record-target"
    record_path.mkdir()
    marker = tmp_path / "host-must-not-run"
    released = {"guard": False, "output": False}

    @contextmanager
    def launch_guard():
        try:
            yield
        finally:
            released["guard"] = True

    original_close_output = GuardedHostBridge.close_output

    def observe_close_output(self: GuardedHostBridge) -> None:
        original_close_output(self)
        released["output"] = self.output.closed

    original_finish = WindowsHostJob.finish

    def fail_after_job_cleanup(self: WindowsHostJob) -> None:
        original_finish(self)
        raise OSError("synthetic Job query failure")

    monkeypatch.setattr(GuardedHostBridge, "close_output", observe_close_output)
    monkeypatch.setattr(WindowsHostJob, "finish", fail_after_job_cleanup)

    environment = {**os.environ, transport.HOST_PROCESS_RECORD_ENV: str(record_path)}
    with pytest.raises(OSError, match="synthetic Job query failure"):
        transport.run_host_process(
            [
                sys.executable,
                "-c",
                f"from pathlib import Path;Path({str(marker)!r}).write_text('bad')",
            ],
            project=tmp_path,
            input_text="",
            timeout_seconds=5,
            environment=environment,
            launch_guard=launch_guard,
        )

    assert released == {"guard": True, "output": True}
    assert not marker.exists()


def _shared_job_members(name: str) -> set[int]:
    """Observe process identity, not only the Job's accounting counter."""
    import ctypes
    from ctypes import wintypes

    from loopx.control_plane.turn_driver.windows_host_job import _checked, _kernel

    class ProcessIds(ctypes.Structure):
        _fields_ = [
            ("assigned", wintypes.DWORD),
            ("returned", wintypes.DWORD),
            ("pids", ctypes.c_size_t * 64),
        ]

    handle = _checked(_kernel.OpenJobObjectW(0x0004, False, name))
    try:
        info = ProcessIds()
        # JobObjectBasicProcessIdList = 3; allow room for console hosts.
        _checked(_kernel.QueryInformationJobObject(handle, 3, ctypes.byref(info), ctypes.sizeof(info), None))
        assert info.assigned == info.returned <= len(info.pids), "Incomplete Job membership snapshot"
        return set(info.pids[:info.returned])
    finally:
        _checked(_kernel.CloseHandle(handle))


def _job_membership_matches(
    expected: set[int], actual: set[int], count: int | None, unexpected: dict[int, str],
) -> bool:
    # Windows can create a console host for each Node fixture process, even
    # when no visible window is requested. It is still a real Job member.
    extra = actual - expected
    if not expected <= actual or count != len(actual) or set(unexpected) != extra:
        return False
    if len(extra) > len(expected):
        return False
    for pid, listing in unexpected.items():
        try:
            rows = list(csv.reader(listing.splitlines(), strict=True))
            if len(rows) != 1 or len(rows[0]) < 2:
                return False
            if rows[0][0].casefold() != "conhost.exe" or int(rows[0][1]) != pid:
                return False
        except (csv.Error, ValueError):
            return False
    return True


@pytest.mark.parametrize(
    ("actual", "count", "unexpected", "matches"),
    [
        ({1}, 1, {}, True),
        ({1, 2}, 2, {2: '"conhost.exe","2","Console","2","7,116 K"'}, True),
        ({2}, 1, {2: '"conhost.exe","2"'}, False),
        ({1, 2}, 2, {2: '"node.exe","2"'}, False),
        ({1, 2}, 1, {2: '"conhost.exe","2"'}, False),
        ({1, 2}, 2, {2: '"conhost.exe","3"'}, False),
        ({1, 2}, 2, {2: "INFO: No tasks are running"}, False),
        ({1, 2, 3}, 3, {2: '"conhost.exe","2"', 3: '"conhost.exe","3"'}, False),
        ({1, 2}, 2, {}, False),
    ],
)
def test_shared_oar_job_membership_classifies_console_hosts(
    actual: set[int], count: int, unexpected: dict[int, str], matches: bool,
) -> None:
    assert _job_membership_matches({1}, actual, count, unexpected) is matches


def _job_membership_mismatch(name: str, expected: set[int]) -> str | None:
    from loopx.control_plane.turn_driver.windows_host_job import active_job_processes

    actual = _shared_job_members(name)
    count = active_job_processes(name)
    if actual == expected and count == len(expected):
        return None
    unexpected = {}
    for pid in sorted(actual - expected):
        try:
            result = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                capture_output=True, encoding="utf-8", errors="replace", timeout=3,
            )
            unexpected[pid] = result.stdout.strip() if result.returncode == 0 else ""
        except (OSError, subprocess.TimeoutExpired) as exc:
            unexpected[pid] = str(exc)
    detail = (
        f"expected={sorted(expected)}, actual={sorted(actual)}, "
        f"accounting_count={count}, unexpected_images={unexpected}"
    )
    print(detail, flush=True)
    return None if _job_membership_matches(expected, actual, count, unexpected) else detail


def test_shared_oar_job_lives_with_daemon_after_launcher_exits(tmp_path: Path) -> None:
    from loopx.control_plane.runtime.node_probe import probe_node
    from loopx.control_plane.turn_driver.windows_host_job import active_job_processes

    probe = probe_node()
    assert probe.ready and probe.executable, probe.failure_message
    ready, stop, marker, child_pid, host_pid, daemon_pid_file = (
        tmp_path / name for name in ("ready", "stop", "writes", "child.pid", "host.pid", "daemon.pid")
    )
    # Use the same executable as the real OAR daemon, not a Python interpreter
    # launcher that may introduce another process before the first request.
    # Each fixture role is one direct Node process with its own observed PID.
    fixture = tmp_path / "job-fixture.cjs"
    fixture.write_text(
        """const fs = require('node:fs');
const { spawn } = require('node:child_process');
const [role, ready, stop, marker, childPid, hostPid, daemonPid] = process.argv.slice(2);
function start(nextRole) {
    spawn(process.execPath, [__filename, nextRole, ready, stop, marker, childPid, hostPid, daemonPid],
          { stdio: 'ignore', windowsHide: true });
}
if (role === 'daemon') {
    fs.writeFileSync(daemonPid + '.tmp', String(process.pid));
    fs.renameSync(daemonPid + '.tmp', daemonPid);
    const wait = setInterval(() => {
        if (fs.existsSync(ready)) {
            clearInterval(wait);
            start('host');
            setInterval(() => { if (fs.existsSync(stop)) process.exit(0); }, 10);
        }
    }, 10);
} else if (role === 'host') {
    fs.writeFileSync(hostPid, String(process.pid));
    start('child');
    setInterval(() => {}, 1000);
} else if (role === 'child') {
    fs.writeFileSync(childPid, String(process.pid));
    fs.appendFileSync(marker, 'x');
    setInterval(() => fs.appendFileSync(marker, 'x'), 20);
} else {
    process.exit(2);
}
""",
        encoding="utf-8",
    )
    argv = [probe.executable, str(fixture), "daemon", *map(str, (
        ready, stop, marker, child_pid, host_pid, daemon_pid_file,
    ))]
    launcher_source = (
        "import json,subprocess;from loopx.hosts.oar_client import _OarDaemonContainment;"
        "from loopx.control_plane.turn_driver.windows_host_job import WindowsHostJob;"
        "job=WindowsHostJob();owner=_OarDaemonContainment(windows_job_factory=lambda:job);"
        f"daemon=subprocess.Popen({argv!r},"
        "stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,"
        "**owner.popen_kwargs());owner.attach(daemon);print(json.dumps([daemon.pid,job.name]))"
    )
    started = subprocess.run([sys.executable, "-c", launcher_source], check=True, capture_output=True,
                             encoding="utf-8", errors="replace", timeout=15)
    daemon_pid, name = json.loads(started.stdout)
    drained = False
    mismatches: list[str] = []
    try:
        deadline = time.monotonic() + 8
        while not daemon_pid_file.exists() and time.monotonic() < deadline:
            time.sleep(.02)
        assert daemon_pid_file.exists(), "Daemon did not survive launcher exit"
        assert int(daemon_pid_file.read_text()) == daemon_pid, "Launcher did not attach the actual Node process"
        initial = _job_membership_mismatch(name, {daemon_pid})
        if initial is not None:
            mismatches.append("after launcher exit: " + initial)
        ready.touch()
        deadline = time.monotonic() + 8
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(.02)
        assert marker.exists(), "Second client's work never executed"
        expected = {daemon_pid, int(host_pid.read_text()), int(child_pid.read_text())}
        assert len(expected) == 3
        running = _job_membership_mismatch(name, expected)
        if running is not None:
            mismatches.append("after second-client work: " + running)
        stop.touch()
        deadline = time.monotonic() + 5
        while active_job_processes(name) not in (0, None) and time.monotonic() < deadline:
            time.sleep(.02)
        assert active_job_processes(name) in (0, None), "Daemon exit left its descendants running"
        before = marker.read_bytes()
        time.sleep(.2)
        assert marker.read_bytes() == before, "A descendant escaped the Job and continued writing"
        drained = True
        # Do not let a count mismatch prevent exercising descendant cleanup.
        # Still fail qualification for missing fixture PIDs or unexpected members.
        assert not mismatches, "\n".join(mismatches)
    finally:
        stop.touch()
        if not drained:
            try:
                os.kill(daemon_pid, 9)
            except OSError:
                pass
            clean_fixture_child(host_pid)
            clean_fixture_child(child_pid)
