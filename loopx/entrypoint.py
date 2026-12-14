from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from . import __version__
from .control_plane.runtime.node_probe import node_typescript_flags, resolve_node_executable

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator


def pin_utf8_stdio() -> None:
    """Pin a LoopX-owned process's own stdio to UTF-8.

    Without this the process inherits the host locale codec - `cp936` on a
    zh-CN Windows host. Non-ASCII output then raises `UnicodeEncodeError`, and
    UTF-8 stdin is decoded with the locale codec. LoopX already pins UTF-8 for
    every text-mode file read/write and subprocess call (see
    `tests/test_loopx_text_io_utf8.py` and `tests/test_runtime_subprocess_utf8.py`);
    the streams of the processes LoopX starts - the shipped CLI and the bundled
    extension entrypoints that answer its JSON-over-stdio transport - are the
    remaining locale-dependent surface. A real console and a stream that is
    already UTF-8 are left untouched.

    Input and output keep separate error handling. `stdin` decodes strictly so
    a malformed request is rejected exactly like the `--metadata-json <file>`
    route instead of being silently repaired into valid JSON; `stdout`/`stderr`
    use `replace` so an unencodable character cannot abort an already-computed
    result.
    """

    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        if str(getattr(stream, "encoding", "") or "").lower().replace("_", "-") == "utf-8":
            continue
        errors = "strict" if stream is sys.stdin else "replace"
        try:
            reconfigure(encoding="utf-8", errors=errors)
        except (OSError, ValueError):
            continue


def _bound_option_present(argv: list[str], option: str) -> bool:
    for index, value in enumerate(argv):
        if value.startswith(f"{option}=") and value != f"{option}=":
            return True
        if value == option and index + 1 < len(argv):
            return bool(str(argv[index + 1]).strip())
    return False


def _option_value(argv: list[str], option: str) -> str:
    result = ""
    for index, value in enumerate(argv):
        if value.startswith(f"{option}="):
            result = value.split("=", 1)[1]
        if value == option and index + 1 < len(argv):
            result = argv[index + 1]
    return result


def _native_scheduler_followup_argv(raw_argv: list[str]) -> list[str] | None:
    """Select only generated, receipt-bound scheduler follow-up commands."""

    # The selected Python dispatcher owns the existing outer-controller guard.
    # Do not process-replace it before it can reject a model-visible write.
    if os.environ.get("LOOPX_KUNLUNCODE_OUTER_CONTROLLER") == "1":
        return None

    value_options = {"--format", "--registry", "--runtime-root", "--cli-bin"}
    positionals: list[str] = []
    skip_value = False
    for value in raw_argv:
        if skip_value:
            skip_value = False
            continue
        option = value.split("=", 1)[0]
        if option in value_options:
            skip_value = "=" not in value
            continue
        if value.startswith("-"):
            continue
        positionals.append(value)
        if len(positionals) == 2:
            break
    if positionals not in (
        ["quota", "scheduler-ack-current"],
        ["quota", "scheduler-fail-current"],
    ):
        return None
    if not _bound_option_present(raw_argv, "--scheduler-host-facts-chunk"):
        return None
    if not _bound_option_present(raw_argv, "--turn-instance-id"):
        return None
    node = resolve_node_executable()
    if node is None:
        raise RuntimeError("native scheduler follow-up requires Node.js 24.21.0 or newer")
    entry = (
        Path(__file__).resolve().parent
        / "control_plane"
        / "scheduler"
        / "heartbeat_followup_cli.ts"
    )
    if positionals[1] == "scheduler-ack-current" and (
        "--host-match-observed" in raw_argv
        and "--trae_app" not in raw_argv
        and "--antigravity_app" not in raw_argv
    ):
        # The bound hint predates the host update. Read the App again; only the
        # typed commit owner may decide whether that observation proves an ACK.
        from .upgrade import resolve_codex_app_automation_rrule

        observed = resolve_codex_app_automation_rrule(
            goal_id=_option_value(raw_argv, "--goal-id"),
            agent_id=_option_value(raw_argv, "--agent-id"),
        )
        raw_argv = [
            *raw_argv, "--app-automation-current-rrule",
            str(observed.get("rrule") or "") if observed.get("available") else "",
        ]
    return [
        node,
        "--no-warnings",
        "--experimental-strip-types",
        *node_typescript_flags(),
        str(entry),
        *raw_argv,
    ]


def _broken_pipe_exit_code() -> int:
    import signal

    sigpipe = getattr(signal, "SIGPIPE", None)
    return 128 + int(sigpipe) if sigpipe is not None else 1


class _StdoutBrokenPipeError(BrokenPipeError):
    """BrokenPipeError confirmed to originate from writing or flushing sys.stdout."""


class _StdoutStreamProxy:
    """Wrap sys.stdout (and its optional .buffer) so only stdout broken pipes are tagged."""

    __slots__ = ("_stream", "_buffer_proxy")

    def __init__(self, stream: object, *, wrap_buffer: bool = True) -> None:
        self._stream = stream
        raw_buffer = getattr(stream, "buffer", None) if wrap_buffer else None
        self._buffer_proxy = (
            _StdoutStreamProxy(raw_buffer, wrap_buffer=False)
            if raw_buffer is not None
            else None
        )

    @property
    def buffer(self) -> object:
        if self._buffer_proxy is not None:
            return self._buffer_proxy
        return getattr(self._stream, "buffer")

    def write(self, data: object) -> object:
        writer = getattr(self._stream, "write")
        try:
            return writer(data)
        except BrokenPipeError as exc:
            raise _StdoutBrokenPipeError(exc.errno, exc.strerror) from exc

    def writelines(self, lines: Iterable[object]) -> object:
        writer = getattr(self._stream, "writelines")
        iterator = iter(lines)
        source_exc: BaseException | None = None

        def _guarded_lines() -> Iterator[object]:
            nonlocal source_exc
            while True:
                try:
                    line = next(iterator)
                except StopIteration:
                    return
                except BrokenPipeError as exc:
                    source_exc = exc
                    raise
                yield line

        try:
            return writer(_guarded_lines())
        except BrokenPipeError as exc:
            if exc is source_exc:
                raise
            raise _StdoutBrokenPipeError(exc.errno, exc.strerror) from exc

    def flush(self) -> None:
        flusher = getattr(self._stream, "flush")
        try:
            flusher()
        except BrokenPipeError as exc:
            raise _StdoutBrokenPipeError(exc.errno, exc.strerror) from exc

    def __getattr__(self, name: str) -> object:
        return getattr(self._stream, name)


def _silence_broken_stdout(stream: object, *, redirect_fd: bool) -> None:
    """Redirect stdout's OS descriptor to devnull so interpreter shutdown stays quiet."""

    if not redirect_fd:
        return
    if stream is None or getattr(stream, "closed", False):
        return
    try:
        fileno = getattr(stream, "fileno", None)
        if not callable(fileno):
            return
        fd = fileno()
        if not isinstance(fd, int) or fd < 0:
            return
        devnull = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(devnull, fd)
        finally:
            os.close(devnull)
    except (AttributeError, OSError, ValueError):
        return


def _flush_stdout(stream: object) -> None:
    if stream is None or getattr(stream, "closed", False):
        return
    flush = getattr(stream, "flush", None)
    if callable(flush):
        flush()


def _dispatch_entrypoint(raw_argv: list[str], argv: list[str] | None) -> int:
    if raw_argv == ["--version"]:
        print(f"loopx {__version__}")
        return 0
    if argv is None and os.environ.get("LOOPX_BYOC_ZERO_EGRESS", "0") == "0":
        try:
            native_argv = _native_scheduler_followup_argv(raw_argv)
        except RuntimeError as exc:
            print(f"loopx runtime error: {exc}", file=sys.stderr)
            return 2
        if native_argv is not None:
            if os.name == "nt":
                # Windows execv does not propagate the replaced process's status.
                # Wait for the typed owner so rejected writes remain CLI failures.
                import subprocess

                from .extensions.process_runtime import no_console_creationflags
                return subprocess.call(native_argv, creationflags=no_console_creationflags())
            os.execv(native_argv[0], native_argv)

    from .cli_runtime import main as runtime_main

    return runtime_main(argv)


def main(argv: list[str] | None = None) -> int:
    """Keep the version path tiny, then load the selected CLI runtime."""

    raw_argv = sys.argv[1:] if argv is None else list(argv)
    redirect_fd = argv is None
    if argv is None:
        pin_utf8_stdio()
    original_stdout = sys.stdout
    proxy: _StdoutStreamProxy | None = None
    if (
        original_stdout is not None
        and not getattr(original_stdout, "closed", False)
        and not isinstance(original_stdout, _StdoutStreamProxy)
    ):
        proxy = _StdoutStreamProxy(original_stdout)
        setattr(sys, "stdout", proxy)
    try:
        try:
            code = _dispatch_entrypoint(raw_argv, argv)
        except SystemExit as exc:
            try:
                _flush_stdout(sys.stdout)
            except BrokenPipeError:
                _silence_broken_stdout(original_stdout, redirect_fd=redirect_fd)
                if exc.code in (0, None):
                    return _broken_pipe_exit_code()
            raise
        except _StdoutBrokenPipeError:
            _silence_broken_stdout(original_stdout, redirect_fd=redirect_fd)
            return _broken_pipe_exit_code()
        try:
            _flush_stdout(sys.stdout)
        except BrokenPipeError:
            _silence_broken_stdout(original_stdout, redirect_fd=redirect_fd)
            return _broken_pipe_exit_code() if code == 0 else code
        return code
    finally:
        if proxy is not None and sys.stdout is proxy:
            setattr(sys, "stdout", original_stdout)


if __name__ == "__main__":
    raise SystemExit(main())
