from __future__ import annotations

import io
import os
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from loopx import entrypoint

REPO_ROOT = Path(__file__).resolve().parents[1]
EXPECTED_SIGPIPE_EXIT = (
    128 + int(signal.SIGPIPE) if hasattr(signal, "SIGPIPE") else 1
)


def _subprocess_env() -> dict[str, str]:
    env = dict(os.environ)
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        f"{REPO_ROOT}{os.pathsep}{existing}" if existing else str(REPO_ROOT)
    )
    env["LOOPX_USAGE_PING"] = "0"
    return env


@pytest.mark.parametrize(
    "cli_args",
    [
        ["--version"],
        ["--help"],
        ["--format", "json", "commands"],
    ],
    ids=["version_buffered", "help_system_exit", "commands_json_payload"],
)
def test_entrypoint_subprocess_exits_quietly_on_closed_stdout_pipe(
    cli_args: list[str],
) -> None:
    read_fd, write_fd = os.pipe()
    os.close(read_fd)
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "loopx.entrypoint", *cli_args],
            stdout=write_fd,
            stderr=subprocess.PIPE,
            text=True,
            env=_subprocess_env(),
            timeout=30,
        )
    finally:
        os.close(write_fd)

    assert proc.returncode == EXPECTED_SIGPIPE_EXIT
    assert proc.stderr == ""


def test_entrypoint_subprocess_large_flushed_stdout_truncated_by_reader() -> None:
    """Reproduce `loopx ... | head -c 100` where flushed stdout exceeds pipe capacity."""

    code = (
        "import loopx.entrypoint as ep\n"
        "def fake_dispatch(raw_argv, argv):\n"
        "    print('x' * 512000, flush=True)\n"
        "    return 0\n"
        "ep._dispatch_entrypoint = fake_dispatch\n"
        "raise SystemExit(ep.main())\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", code],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_subprocess_env(),
    )
    assert proc.stdout is not None
    assert proc.stderr is not None
    prefix = proc.stdout.read(100)
    proc.stdout.close()
    stderr_bytes = proc.stderr.read()
    proc.stderr.close()
    returncode = proc.wait(timeout=30)

    assert prefix == b"x" * 100
    assert returncode == EXPECTED_SIGPIPE_EXIT
    assert stderr_bytes == b""


@pytest.mark.parametrize("via_system_exit", [False, True], ids=["return_code", "system_exit"])
def test_entrypoint_subprocess_preserves_nonzero_exit_code_when_stdout_pipe_breaks(
    via_system_exit: bool,
) -> None:
    """A failing command with buffered stdout must keep its real error exit code without shutdown noise."""

    body = (
        "    print('partial stdout before failure')\n"
        "    raise SystemExit(2)\n"
        if via_system_exit
        else "    print('partial stdout before failure')\n    return 2\n"
    )
    code = (
        "import loopx.entrypoint as ep\n"
        "def fake_dispatch(raw_argv, argv):\n"
        f"{body}"
        "ep._dispatch_entrypoint = fake_dispatch\n"
        "raise SystemExit(ep.main())\n"
    )
    read_fd, write_fd = os.pipe()
    os.close(read_fd)
    try:
        proc = subprocess.run(
            [sys.executable, "-c", code],
            stdout=write_fd,
            stderr=subprocess.PIPE,
            text=True,
            env=_subprocess_env(),
            timeout=30,
        )
    finally:
        os.close(write_fd)

    assert proc.returncode == 2
    assert proc.stderr == ""


@pytest.mark.parametrize("stdout_kind", ["live_pipe", "regular_file"])
def test_entrypoint_subprocess_does_not_swallow_internal_broken_pipe_when_stdout_is_healthy(
    stdout_kind: str,
    tmp_path: Path,
) -> None:
    """Fail closed: internal pipe/socket BrokenPipeError must still propagate when stdout is healthy."""

    code = (
        "import loopx.entrypoint as ep\n"
        "def fake_dispatch(raw_argv, argv):\n"
        "    raise BrokenPipeError(32, 'internal socket broken')\n"
        "ep._dispatch_entrypoint = fake_dispatch\n"
        "raise SystemExit(ep.main())\n"
    )
    if stdout_kind == "live_pipe":
        proc = subprocess.run(
            [sys.executable, "-c", code],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=_subprocess_env(),
            timeout=30,
        )
    else:
        out_file = tmp_path / "stdout.txt"
        with out_file.open("w", encoding="utf-8") as handle:
            proc = subprocess.run(
                [sys.executable, "-c", code],
                stdout=handle,
                stderr=subprocess.PIPE,
                text=True,
                env=_subprocess_env(),
                timeout=30,
            )

    assert proc.returncode == 1
    assert "BrokenPipeError" in proc.stderr
    assert "internal socket broken" in proc.stderr


def test_in_process_main_with_explicit_argv_never_redirects_os_fd(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class BrokenStream(io.StringIO):
        def flush(self) -> None:
            raise BrokenPipeError(32, "Broken pipe")

    dup2_calls: list[tuple[int, int]] = []
    monkeypatch.setattr(sys, "stdout", BrokenStream())
    monkeypatch.setattr(os, "dup2", lambda src, dst: dup2_calls.append((src, dst)))

    code = entrypoint.main(["--version"])
    assert code == EXPECTED_SIGPIPE_EXIT
    assert dup2_calls == []


def test_in_process_internal_broken_pipe_propagates_with_healthy_stdout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    monkeypatch.setattr(
        entrypoint,
        "_dispatch_entrypoint",
        lambda raw_argv, argv: (_ for _ in ()).throw(
            BrokenPipeError(32, "internal transport closed")
        ),
    )

    with pytest.raises(BrokenPipeError, match="internal transport closed"):
        entrypoint.main(["status"])


def test_stdout_is_broken_pipe_classifies_streams_accurately(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Closed-reader OS pipe -> True (POSIX poll detects POLLERR/POLLHUP)
    if hasattr(os, "pipe"):
        read_fd, write_fd = os.pipe()
        os.close(read_fd)
        broken_writer = os.fdopen(write_fd, "w", encoding="utf-8")
        try:
            monkeypatch.setattr(sys, "stdout", broken_writer)
            assert entrypoint._stdout_is_broken_pipe() is True
        finally:
            devnull = os.open(os.devnull, os.O_WRONLY)
            try:
                os.dup2(devnull, broken_writer.fileno())
            finally:
                os.close(devnull)
            broken_writer.close()

        # 2. Healthy open OS pipe -> False
        read_fd2, write_fd2 = os.pipe()
        healthy_writer = os.fdopen(write_fd2, "w", encoding="utf-8")
        try:
            monkeypatch.setattr(sys, "stdout", healthy_writer)
            assert entrypoint._stdout_is_broken_pipe() is False
        finally:
            healthy_writer.close()
            os.close(read_fd2)

    # 3. Regular file -> False
    with tempfile.TemporaryFile("w", encoding="utf-8") as regular_file:
        monkeypatch.setattr(sys, "stdout", regular_file)
        assert entrypoint._stdout_is_broken_pipe() is False

    # 4. Closed stream -> False
    closed = io.StringIO()
    closed.close()
    monkeypatch.setattr(sys, "stdout", closed)
    assert entrypoint._stdout_is_broken_pipe() is False

    # 5. Non-fileno healthy stream -> False
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    assert entrypoint._stdout_is_broken_pipe() is False

    # 6. Non-fileno broken stream -> True
    class BrokenFlushStream(io.StringIO):
        def flush(self) -> None:
            raise BrokenPipeError(32, "Broken pipe")

    monkeypatch.setattr(sys, "stdout", BrokenFlushStream())
    assert entrypoint._stdout_is_broken_pipe() is True
