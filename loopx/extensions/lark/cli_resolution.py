"""Resolve the local lark-cli executable via TypeScript `@loopx/lark` without a login shell.

The resolved command is private runtime state. Public surfaces must use
``LarkCliResolution.public_snapshot`` so local filesystem paths never leak into
status payloads or diagnostics.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from ..ts_runtime import invoke_ts_module_export
from .cli_transport import CommandRunner

_TS_CLI_RUNNER_MODULE = "packages/loopx-lark/src/cli-runner.ts"
_DEFAULT_SYSTEM_DIRS = (
    Path("/opt/homebrew/bin"),
    Path("/usr/local/bin"),
    Path("/usr/bin"),
    Path("/bin"),
)


@dataclass(frozen=True)
class LarkCliResolution:
    command: str | None
    available: bool
    source: str
    version: str | None
    error_code: str | None

    def public_snapshot(self) -> dict[str, Any]:
        """Return the path-free subset allowed on public status surfaces."""
        return {
            "available": self.available,
            "source": self.source,
            "version": self.version,
            "error_code": self.error_code,
        }

    def subprocess_env(
        self,
        environ: Mapping[str, str] | None = None,
    ) -> dict[str, str]:
        env = dict(os.environ if environ is None else environ)
        if self.command:
            parent = str(Path(self.command).expanduser().parent)
            current = [part for part in env.get("PATH", "").split(os.pathsep) if part]
            env["PATH"] = os.pathsep.join([parent, *(part for part in current if part != parent)])
        return env


class LarkCliUnavailableError(ValueError):
    """A path-free, operator-actionable lark-cli availability error."""

    def __init__(self, error_code: str) -> None:
        messages = {
            "lark_cli_not_installed": "Install lark-cli, then restart the LoopX Chat service.",
            "lark_cli_not_executable": "The configured lark-cli command is not executable.",
            "lark_cli_start_failed": "lark-cli could not start. Restart LoopX after checking the installation.",
        }
        self.error_code = error_code
        super().__init__(messages.get(error_code, "lark-cli is unavailable."))


def _probe_version_with_runner(
    command: Path,
    *,
    environ: Mapping[str, str],
    subprocess_run: Callable[..., Any],
) -> str | None:
    env = LarkCliResolution(
        command=str(command),
        available=True,
        source="probe",
        version=None,
        error_code=None,
    ).subprocess_env(environ)
    try:
        completed = subprocess_run(
            [str(command), "--version"],
            capture_output=True,
            check=False,
            env=env,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if int(getattr(completed, "returncode", 1)) != 0:
        return None
    return cast(
        str | None,
        invoke_ts_module_export(
            _TS_CLI_RUNNER_MODULE,
            "cliResolutionRpcDispatch",
            {"op": "parse_version", "stdout": str(getattr(completed, "stdout", "") or "")},
        ),
    )


def resolve_lark_cli(
    *,
    explicit: str | None = None,
    target_cli_bin: str | None = None,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
    system_dirs: Sequence[Path] = _DEFAULT_SYSTEM_DIRS,
    subprocess_run: Callable[..., Any] = subprocess.run,
) -> LarkCliResolution:
    """Resolve lark-cli via canonical TypeScript `@loopx/lark` discovery."""
    env = dict(os.environ if environ is None else environ)
    use_custom_probe = subprocess_run is not subprocess.run
    raw = cast(
        dict[str, Any],
        invoke_ts_module_export(
            _TS_CLI_RUNNER_MODULE,
            "cliResolutionRpcDispatch",
            {
                "op": "resolve",
                "explicit": explicit,
                "targetCliBin": target_cli_bin,
                "env": env,
                "homeDir": str((home or Path.home()).expanduser()),
                "systemDirs": [str(d) for d in system_dirs],
                "probeVersion": not use_custom_probe,
            },
        ),
    )
    command = raw.get("command")
    version = raw.get("version")
    if use_custom_probe and raw.get("available") is True and isinstance(command, str):
        version = _probe_version_with_runner(
            Path(command), environ=env, subprocess_run=subprocess_run
        )
    return LarkCliResolution(
        command=str(command) if isinstance(command, str) else None,
        available=raw.get("available") is True,
        source=str(raw.get("source") or "missing"),
        version=str(version) if isinstance(version, str) else None,
        error_code=str(raw.get("error_code")) if isinstance(raw.get("error_code"), str) else None,
    )


def build_lark_command_runner(
    resolution: LarkCliResolution,
    *,
    environ: Mapping[str, str] | None = None,
    subprocess_run: Callable[..., Any] = subprocess.run,
) -> CommandRunner:
    """Build the dashboard runner with the resolved Node wrapper environment."""

    def run(
        args: list[str],
        cwd: Path | None = None,
        timeout: float | None = None,
        *,
        dispatch_guard=None,
    ) -> dict[str, Any]:
        if not resolution.available:
            raise LarkCliUnavailableError(resolution.error_code or "lark_cli_not_installed")
        env = resolution.subprocess_env(environ)
        invoked = Path(args[0]).expanduser() if args else None
        if invoked is not None and (invoked.is_absolute() or invoked.parent != Path(".")):
            parent = str(invoked.parent)
            current = [part for part in env.get("PATH", "").split(os.pathsep) if part]
            env["PATH"] = os.pathsep.join([parent, *(part for part in current if part != parent)])
        if dispatch_guard is not None:
            with dispatch_guard():
                process = subprocess.Popen(
                    args, cwd=str(cwd) if cwd else None, env=env, text=True, encoding="utf-8",
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                )
            with process:
                try:
                    stdout, stderr = process.communicate(timeout=timeout)
                except BaseException:
                    process.kill()
                    process.communicate()
                    raise
                completed = subprocess.CompletedProcess(args, process.returncode, stdout, stderr)
        else:
            completed = subprocess_run(
                args, cwd=str(cwd) if cwd else None, timeout=timeout,
                capture_output=True, env=env, text=True,
            )
        return {
            "returncode": completed.returncode,
            "stdout": completed.stdout,
            "stderr": completed.stderr,
            "timed_out": False,
        }

    run.dispatch_guard = True
    return run


def run_lark_command_with_dispatch_guard(runner, args, cwd, timeout, guard):
    """Keep the native authority fence through CLI spawn, never response IO."""
    if getattr(runner, "dispatch_guard", False) is True:
        return runner(args, cwd, timeout, dispatch_guard=guard)
    with (guard() if guard is not None else nullcontext()):
        return runner(args, cwd, timeout)
