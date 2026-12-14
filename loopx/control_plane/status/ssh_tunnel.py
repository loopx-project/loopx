"""Ensure an SSH-tunneled LoopX status source is reachable.

The personal-workspace source switcher lets an owner point at a configured
SSH host that runs LoopX on its remote loopback. This module automatically
opens the local tunnel and starts the remote status service when missing, so
switching sources in the app does not require manual ssh commands.
"""

from __future__ import annotations

from pathlib import Path
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

from .ssh_host_catalog import configured_ssh_host_aliases


REMOTE_STATUS_PORT = 8766
_MIN_TUNNEL_PORT = 1024
_MAX_TUNNEL_PORT = 65535
_DEFAULT_WAIT_SECONDS = 12.0
_MAX_ERROR_DETAIL_CHARS = 240

# Fixed remote bootstrap: resolve the loopx binary and start a loopback
# status server. Only the (already validated) SSH alias is interpolated as an
# ssh argv; this script is never built from user text.
_REMOTE_STATUS_PROBE = (
    "if command -v curl >/dev/null 2>&1; then "
    "curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8766/status.json; "
    "elif command -v python3 >/dev/null 2>&1; then "
    "python3 -c \"import urllib.request; "
    "r = urllib.request.urlopen('http://127.0.0.1:8766/status.json', timeout=3); "
    "print(r.status)\" 2>/dev/null; "
    "else "
    "echo 'remote status probe requires curl or python3' >&2; exit 127; "
    "fi"
)

_REMOTE_BOOTSTRAP = (
    "bin=\"$HOME/.local/bin/loopx\"; "
    "[ -x \"$bin\" ] || bin=\"$(command -v loopx || true)\"; "
    "[ -n \"$bin\" ] || { echo 'loopx not found on remote' >&2; exit 127; }; "
    "nohup \"$bin\" "
    "serve-status --global-registry --host 127.0.0.1 --port 8766 --limit 80 "
    "</dev/null >/tmp/loopx-serve-status.log 2>&1 &"
)


class SshTunnelError(ValueError):
    """Structured error raised when opening or bootstrapping an SSH status source fails."""

    def __init__(self, message: str, *, status_code: int = 502) -> None:
        super().__init__(message)
        self.status_code = status_code


def _summarize_stderr(raw: object) -> str:
    if isinstance(raw, bytes):
        text = raw.decode("utf-8", errors="replace")
    elif isinstance(raw, str):
        text = raw
    else:
        return ""
    lines = [" ".join(line.split()) for line in text.splitlines() if line.strip()]
    if not lines:
        return ""
    summary = lines[-1]
    if len(summary) > _MAX_ERROR_DETAIL_CHARS:
        return summary[: _MAX_ERROR_DETAIL_CHARS - 3].rstrip() + "..."
    return summary


def _loopback_status_ok(port: int, *, timeout: float = 8.0) -> bool:
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/status.json", timeout=timeout
        ) as response:
            return response.status == 200
    except (OSError, urllib.error.URLError):
        return False


def _loopback_port_listening(port: int, *, timeout: float = 0.2) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def _wait_for_loopback_status(port: int, *, wait_seconds: float) -> bool:
    deadline = time.monotonic() + max(0.0, wait_seconds)
    interval = (
        min(0.25, max(0.005, wait_seconds / 10.0)) if wait_seconds > 0 else 0.0
    )
    while True:
        if _loopback_status_ok(port):
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(interval, remaining))


def _wait_for_remote_status(
    alias: str, *, deadline: float, wait_seconds: float
) -> bool:
    interval = (
        min(0.25, max(0.005, wait_seconds / 10.0)) if wait_seconds > 0 else 0.0
    )
    while True:
        remaining = deadline - time.monotonic()
        probe_timeout = min(5.0, max(0.5, remaining)) if remaining > 0 else 0.5
        if _remote_status_ok(alias, timeout=probe_timeout):
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(interval, remaining))


def _remote_status_ok(alias: str, *, timeout: float = 5.0) -> bool:
    try:
        result = subprocess.run(
            [
                "ssh",
                "-o",
                "ConnectTimeout=3",
                alias,
                _REMOTE_STATUS_PROBE,
            ],
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    if result.returncode == 127:
        detail = _summarize_stderr(result.stderr) or "neither curl nor python3 is available"
        raise SshTunnelError(
            f"Unable to probe remote LoopX status server on '{alias}': {detail}.",
            status_code=502,
        )
    return result.returncode == 0 and result.stdout.strip().endswith("200")


def _start_remote_status(alias: str) -> None:
    try:
        subprocess.run(
            ["ssh", "-o", "ConnectTimeout=5", alias, _REMOTE_BOOTSTRAP],
            check=True,
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            timeout=25,
        )
    except subprocess.CalledProcessError as exc:
        detail = _summarize_stderr(exc.stderr) or _summarize_stderr(exc.stdout)
        if exc.returncode == 127 or "loopx not found on remote" in detail.lower():
            raise SshTunnelError(
                f"LoopX is not installed on SSH host '{alias}' (loopx not found on remote).",
                status_code=502,
            ) from exc
        suffix = f": {detail}" if detail else f" (exit status {exc.returncode})"
        raise SshTunnelError(
            f"Failed to start remote LoopX status server on '{alias}'{suffix}",
            status_code=502,
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise SshTunnelError(
            f"Timed out starting remote LoopX status server on '{alias}'.",
            status_code=504,
        ) from exc
    except OSError as exc:
        raise SshTunnelError(
            f"Unable to run ssh for '{alias}': {exc}",
            status_code=502,
        ) from exc


def _open_local_tunnel(alias: str, local_port: int) -> None:
    # Redirect stdio away from pipes so `ssh -f` does not hang waiting for a
    # backgrounded child to close inherited pipe descriptors.
    with tempfile.TemporaryFile(mode="w+b") as stderr_file:
        try:
            subprocess.run(
                [
                    "ssh",
                    "-f",
                    "-N",
                    "-o",
                    "ExitOnForwardFailure=yes",
                    "-o",
                    "ServerAliveInterval=30",
                    "-L",
                    f"{local_port}:127.0.0.1:{REMOTE_STATUS_PORT}",
                    alias,
                ],
                check=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=stderr_file,
                timeout=30,
            )
        except subprocess.CalledProcessError as exc:
            stderr_file.seek(0)
            detail = _summarize_stderr(stderr_file.read(4096)) or _summarize_stderr(
                exc.stderr
            )
            suffix = f": {detail}" if detail else f" (exit status {exc.returncode})"
            raise SshTunnelError(
                f"Failed to open SSH tunnel on 127.0.0.1:{local_port} for '{alias}'{suffix}",
                status_code=502,
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise SshTunnelError(
                f"Timed out opening SSH tunnel on 127.0.0.1:{local_port} for '{alias}'.",
                status_code=504,
            ) from exc
        except OSError as exc:
            raise SshTunnelError(
                f"Unable to run ssh tunnel for '{alias}': {exc}",
                status_code=502,
            ) from exc


def ensure_ssh_source(
    alias: str,
    local_port: int,
    *,
    ssh_config_path: Path | None = None,
    wait_seconds: float = _DEFAULT_WAIT_SECONDS,
) -> dict[str, object]:
    """Open the tunnel and remote status service for a configured SSH host."""
    if not isinstance(alias, str) or not alias:
        raise ValueError("host alias is required")
    aliases = configured_ssh_host_aliases(ssh_config_path)
    if alias not in aliases:
        raise ValueError(f"unknown SSH host alias: {alias}")
    if (
        isinstance(local_port, bool)
        or not isinstance(local_port, int)
        or not (_MIN_TUNNEL_PORT <= local_port <= _MAX_TUNNEL_PORT)
    ):
        raise ValueError("local tunnel port must be an integer in 1024..65535")

    tunnel_required = not _loopback_status_ok(local_port)
    remote_started = False
    if tunnel_required:
        # Verify or launch the remote status server before binding a local
        # tunnel so missing remote LoopX installs, immediate startup exits, or
        # SSH failures never leave an orphaned local port forward occupying
        # `local_port`.
        wait_deadline: float | None = None
        if not _remote_status_ok(alias):
            _start_remote_status(alias)
            remote_started = True
            wait_deadline = time.monotonic() + max(0.0, wait_seconds)
            if not _wait_for_remote_status(
                alias, deadline=wait_deadline, wait_seconds=wait_seconds
            ):
                raise SshTunnelError(
                    f"Remote LoopX status server on '{alias}' did not become reachable after startup.",
                    status_code=502,
                )

        tunnel_error: SshTunnelError | None = None
        try:
            _open_local_tunnel(alias, local_port)
        except SshTunnelError as exc:
            if not (remote_started and _loopback_port_listening(local_port)):
                raise
            tunnel_error = exc

        remaining_wait = (
            max(0.0, wait_deadline - time.monotonic())
            if wait_deadline is not None
            else wait_seconds
        )
        if not _wait_for_loopback_status(local_port, wait_seconds=remaining_wait):
            if tunnel_error is not None:
                raise tunnel_error
            raise SshTunnelError(
                f"SSH tunnel source is not reachable: http://127.0.0.1:{local_port}/status.json",
                status_code=502,
            )

    return {
        "ok": True,
        "status_url": f"http://127.0.0.1:{local_port}/status.json",
        "tunnel_required": tunnel_required,
        "remote_started": remote_started,
    }
