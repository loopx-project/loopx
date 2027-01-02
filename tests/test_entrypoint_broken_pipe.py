from __future__ import annotations

import io
import os
import signal
import subprocess
import sys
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


@pytest.mark.parametrize("stdout_closed", [False, True], ids=["stdout_open", "stdout_also_closed"])
def test_entrypoint_subprocess_does_not_swallow_separate_broken_pipe_even_when_stdout_closed(
    stdout_closed: bool,
) -> None:
    """Fail closed: writing to a separate broken OS pipe must surface even if stdout is disconnected."""

    code = (
        "import os, loopx.cli_runtime as cli_runtime, loopx.entrypoint as ep\n"
        "def fake_runtime_main(argv=None):\n"
        "    r_fd, w_fd = os.pipe()\n"
        "    os.close(r_fd)\n"
        "    try:\n"
        "        os.write(w_fd, b'internal payload')\n"
        "    finally:\n"
        "        os.close(w_fd)\n"
        "    return 0\n"
        "cli_runtime.main = fake_runtime_main\n"
        "raise SystemExit(ep.main())\n"
    )
    if stdout_closed:
        out_r, out_w = os.pipe()
        os.close(out_r)
        try:
            proc = subprocess.run(
                [sys.executable, "-c", code, "status"],
                stdout=out_w,
                stderr=subprocess.PIPE,
                text=True,
                env=_subprocess_env(),
                timeout=30,
            )
        finally:
            os.close(out_w)
    else:
        proc = subprocess.run(
            [sys.executable, "-c", code, "status"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=_subprocess_env(),
            timeout=30,
        )

    assert proc.returncode == 1
    assert "BrokenPipeError" in proc.stderr


@pytest.mark.parametrize("binary", [False, True], ids=["text_writelines", "buffer_writelines"])
@pytest.mark.parametrize("stdout_closed", [False, True], ids=["stdout_open", "stdout_also_closed"])
def test_entrypoint_subprocess_writelines_does_not_swallow_generator_broken_pipe(
    binary: bool,
    stdout_closed: bool,
) -> None:
    """Fail closed: a BrokenPipeError inside a writelines iterable must propagate even when stdout is closed."""

    yield_expr = "b'line\\n'" if binary else "'line\\n'"
    target_call = "sys.stdout.buffer.writelines(gen())" if binary else "sys.stdout.writelines(gen())"
    code = (
        "import os, sys, loopx.cli_runtime as cli_runtime, loopx.entrypoint as ep\n"
        "def fake_runtime_main(argv=None):\n"
        "    def gen():\n"
        "        r_fd, w_fd = os.pipe()\n"
        "        os.close(r_fd)\n"
        "        try:\n"
        "            os.write(w_fd, b'internal payload')\n"
        "        finally:\n"
        "            os.close(w_fd)\n"
        f"        yield {yield_expr}\n"
        f"    {target_call}\n"
        "    return 0\n"
        "cli_runtime.main = fake_runtime_main\n"
        "raise SystemExit(ep.main())\n"
    )
    if stdout_closed:
        out_r, out_w = os.pipe()
        os.close(out_r)
        try:
            proc = subprocess.run(
                [sys.executable, "-c", code, "status"],
                stdout=out_w,
                stderr=subprocess.PIPE,
                text=True,
                env=_subprocess_env(),
                timeout=30,
            )
        finally:
            os.close(out_w)
    else:
        proc = subprocess.run(
            [sys.executable, "-c", code, "status"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=_subprocess_env(),
            timeout=30,
        )

    assert proc.returncode == 1
    assert "BrokenPipeError" in proc.stderr


@pytest.mark.parametrize("stream_kind", ["text", "buffer"])
def test_entrypoint_subprocess_writelines_iterator_failure_after_first_line_is_not_swallowed(
    stream_kind: str,
) -> None:
    """Fail closed: a BrokenPipeError on a subsequent yield in writelines() must propagate untagged."""

    write_call = (
        "sys.stdout.writelines(gen())"
        if stream_kind == "text"
        else "sys.stdout.buffer.writelines(gen())"
    )
    first_item = "'ok\\n'" if stream_kind == "text" else "b'ok\\n'"
    code = (
        "import os, sys, loopx.cli_runtime as cli_runtime, loopx.entrypoint as ep\n"
        "def fake_runtime_main(argv=None):\n"
        "    def gen():\n"
        f"        yield {first_item}\n"
        "        r_fd, w_fd = os.pipe()\n"
        "        os.close(r_fd)\n"
        "        try:\n"
        "            os.write(w_fd, b'second item internal failure')\n"
        "        finally:\n"
        "            os.close(w_fd)\n"
        f"        yield {first_item}\n"
        f"    {write_call}\n"
        "    return 0\n"
        "cli_runtime.main = fake_runtime_main\n"
        "raise SystemExit(ep.main())\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code, "status"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=_subprocess_env(),
        timeout=30,
    )

    assert proc.returncode == 1
    assert "BrokenPipeError" in proc.stderr


@pytest.mark.parametrize("stream_kind", ["text", "buffer"])
def test_entrypoint_subprocess_writelines_confirmed_stdout_broken_pipe_exits_quietly(
    stream_kind: str,
) -> None:
    """Real stdout write failure during writelines() must still exit quietly with SIGPIPE status."""

    write_call = (
        "sys.stdout.writelines('x' * 65536 for _ in range(16))"
        if stream_kind == "text"
        else "sys.stdout.buffer.writelines(b'x' * 65536 for _ in range(16))"
    )
    code = (
        "import sys, loopx.cli_runtime as cli_runtime, loopx.entrypoint as ep\n"
        "def fake_runtime_main(argv=None):\n"
        f"    {write_call}\n"
        "    return 0\n"
        "cli_runtime.main = fake_runtime_main\n"
        "raise SystemExit(ep.main())\n"
    )
    out_r, out_w = os.pipe()
    os.close(out_r)
    try:
        proc = subprocess.run(
            [sys.executable, "-c", code, "status"],
            stdout=out_w,
            stderr=subprocess.PIPE,
            text=True,
            env=_subprocess_env(),
            timeout=30,
        )
    finally:
        os.close(out_w)

    assert proc.returncode == EXPECTED_SIGPIPE_EXIT
    assert proc.stderr == ""


def test_in_process_main_with_explicit_argv_never_redirects_os_fd(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class BrokenStream(io.StringIO):
        def fileno(self) -> int:
            # StringIO normally raises before a mistaken redirect can reach dup2.
            return 1

        def flush(self) -> None:
            raise BrokenPipeError(32, "Broken pipe")

    dup2_calls: list[tuple[int, int]] = []
    broken = BrokenStream()
    # Restore dup2 before pytest resumes output capture to report the call.
    with monkeypatch.context() as patch:
        patch.setattr(sys, "stdout", broken)
        patch.setattr(os, "dup2", lambda src, dst: dup2_calls.append((src, dst)))
        assert entrypoint.main(["--version"]) == EXPECTED_SIGPIPE_EXIT
        assert sys.stdout is broken
    assert dup2_calls == []


def test_in_process_internal_broken_pipe_propagates_and_restores_stdout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stream = io.StringIO()
    monkeypatch.setattr(sys, "stdout", stream)
    monkeypatch.setattr(
        entrypoint,
        "_dispatch_entrypoint",
        lambda raw_argv, argv: (_ for _ in ()).throw(
            BrokenPipeError(32, "internal transport closed")
        ),
    )

    with pytest.raises(BrokenPipeError, match="internal transport closed"):
        entrypoint.main(["status"])
    assert sys.stdout is stream


@pytest.mark.parametrize(
    "method",
    ["write", "writelines", "flush", "buffer_write", "buffer_writelines", "buffer_flush"],
)
def test_stdout_stream_proxy_tags_confirmed_stdout_broken_pipes(
    monkeypatch: pytest.MonkeyPatch,
    method: str,
) -> None:
    class BrokenBuffer:
        def write(self, data: bytes) -> int:
            if method == "buffer_write":
                raise BrokenPipeError(32, "stdout buffer broken")
            return len(data)

        def writelines(self, lines: object) -> None:
            for _ in lines:  # type: ignore[attr-defined]
                if method == "buffer_writelines":
                    raise BrokenPipeError(32, "stdout buffer writelines broken")

        def flush(self) -> None:
            if method == "buffer_flush":
                raise BrokenPipeError(32, "stdout buffer flush broken")

    class BrokenTextStream(io.StringIO):
        def __init__(self) -> None:
            super().__init__()
            self.buffer = BrokenBuffer()

        def write(self, s: str) -> int:
            if method == "write":
                raise BrokenPipeError(32, "stdout write broken")
            return super().write(s)

        def writelines(self, lines: object) -> None:
            for _ in lines:  # type: ignore[attr-defined]
                if method == "writelines":
                    raise BrokenPipeError(32, "stdout writelines broken")

        def flush(self) -> None:
            if method == "flush":
                raise BrokenPipeError(32, "stdout flush broken")
            super().flush()

    def dispatch(raw_argv: list[str], argv: list[str] | None) -> int:
        if method == "write":
            sys.stdout.write("hello")
        elif method == "writelines":
            sys.stdout.writelines(["hello\n"])
        elif method == "flush":
            sys.stdout.flush()
        elif method == "buffer_write":
            sys.stdout.buffer.write(b"hello")
        elif method == "buffer_writelines":
            sys.stdout.buffer.writelines([b"hello\n"])
        elif method == "buffer_flush":
            sys.stdout.buffer.flush()
        return 0

    stream = BrokenTextStream()
    monkeypatch.setattr(sys, "stdout", stream)
    monkeypatch.setattr(entrypoint, "_dispatch_entrypoint", dispatch)

    assert entrypoint.main(["status"]) == EXPECTED_SIGPIPE_EXIT
    assert sys.stdout is stream
