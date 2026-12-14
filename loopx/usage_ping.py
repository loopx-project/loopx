"""CLI host adapter. TypeScript owns telemetry policy, state, payloads and I/O."""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import __version__
from .control_plane.runtime.node_probe import (
    NODE_BIN_ENV_VAR,
    node_typescript_flags,
    resolve_node_executable,
)
from .paths import select_default_runtime_root

STATE_FILENAME = "usage-ping.json"
_MAX_STATE_HINT_BYTES = 1024 * 1024
_STATE_HINT_CHUNK_BYTES = 64 * 1024
# Scheduling hint only; keep aligned with the TypeScript notice revision.
_NOTICE_VERSION = 6
_ENTRY = Path(__file__).parent / "control_plane/runtime/usage_statistics_cli.ts"
_observation: ContextVar[dict[str, Any] | None] = ContextVar("usage_observation", default=None)


class UsageSettingsInputError(ValueError):
    """Typed input rejection from the existing TypeScript settings owner."""


class UsageSettingsUnavailable(RuntimeError):
    """Public-safe host failure; never carry child output or exception text."""

    def __init__(self, code: object = None, *, message: str | None = None) -> None:
        self.code = ("mutation_lock_timeout" if code == "mutation_lock_timeout"
                     else "usage_statistics_unavailable")
        super().__init__(message or (
            "Usage settings are busy. Wait for the current settings operation to finish, then retry."
            if self.code == "mutation_lock_timeout" else
            "Usage settings unavailable. Run loopx usage-ping status before retrying a change."
        ))

    def as_payload(self) -> dict[str, object]:
        return {"ok": False, "error": self.code, "message": str(self)}


def select_operation(args: Any) -> None:
    """Parser-owned operation names only; never scan argument values."""
    state = _observation.get()
    if state is None:
        return
    command = getattr(args, "command", "")
    operation = getattr(args, f"{command.replace('-', '_')}_command", "default")
    if command == "pr-review":
        operation = ("merge-readiness" if getattr(args, "check_merge_readiness", None)
                     else "check-result" if getattr(args, "check_result", None) else "default")
    state["operation"] = operation


def capture_result(payload: dict[str, Any]) -> None:
    """Project booleans from existing receipts, not output text or business content."""
    state = _observation.get()
    if state is None:
        return
    try:
        facts = {key: payload[key] for key in ('ok', 'ready', 'completed', 'changed', 'dry_run')
                 if isinstance(payload.get(key), bool)}
        if payload.get('schema_version') == 'loopx_turn_execution_v0':
            from .control_plane.turn_driver import loopx_turn_execution_committed
            facts['turn_committed'] = loopx_turn_execution_committed(payload)
        validation = payload.get('validation_receipt')
        if isinstance(validation, dict) and validation.get('passed') is True:
            facts['validation_passed'] = True
        state['result_facts'] = facts
    except Exception:
        state.pop('result_facts', None)  # Optional diagnostics cannot break output.


def capture_failure(error: BaseException) -> None:
    state = _observation.get()
    if state is None:
        return
    category = ('interrupted' if isinstance(error, KeyboardInterrupt)
                else 'invalid_input' if isinstance(error, SystemExit) and error.code == 2
                else 'timeout' if isinstance(error, (TimeoutError, subprocess.TimeoutExpired))
                else 'connection' if isinstance(error, ConnectionError)
                else 'permission' if isinstance(error, PermissionError)
                else 'not_found' if isinstance(error, FileNotFoundError)
                else 'invalid_input' if isinstance(error, ValueError)
                else 'command_failed')
    state['failure'] = category


def state_path(runtime_root: Path | None = None) -> Path:
    """Machine-local choice is deliberately independent of a Goal runtime root."""
    root = Path(runtime_root) if runtime_root is not None else select_default_runtime_root()
    return root / STATE_FILENAME


def install_channel() -> str:
    location = Path(__file__).resolve()
    parts = location.parts
    if "site-packages" in parts or "dist-packages" in parts:
        return "pip"
    if "releases" in parts:
        return "local_release"
    return "source" if (location.parent.parent / ".git").exists() else "unknown"


def _request(action: str, path: Path, **fields: Any) -> dict[str, Any]:
    return {"action": action, "path": str(path), "facts": {
        "version": __version__, "python": f"{sys.version_info.major}.{sys.version_info.minor}",
        "channel": install_channel(),
    }, **fields}


def _command() -> list[str]:
    node = (
        resolve_node_executable()
        if os.environ.get(NODE_BIN_ENV_VAR, "").strip(" \t")
        else shutil.which("node")
    )
    if node is None:
        raise UsageSettingsUnavailable(message="Usage settings require the supported Node.js runtime.")
    # Keep the Python sender's proxy behavior when moving I/O to Node. This
    # native flag is available in the repository's supported Node versions.
    return [
        node,
        "--no-warnings",
        "--use-env-proxy",
        "--experimental-strip-types",
        *node_typescript_flags(),
        str(_ENTRY),
    ]


def control(action: str, path: Path | None = None, **fields: Any) -> dict[str, Any]:
    from .extensions.process_runtime import no_console_creationflags

    if path is None:
        try:
            path = state_path()
        except ValueError:
            # Both default runtime roots hold state, or one is invalid. Collection
            # already stops there (begin() skips); report it without a traceback.
            raise UsageSettingsUnavailable(message=(
                "Usage settings unavailable: the default LoopX runtime route is ambiguous or "
                "invalid. Run loopx status for the route diagnosis, then retry."
            )) from None
    try:
        result = subprocess.run(_command(), input=json.dumps(_request(action, path, **fields)),
                                capture_output=True, text=True, encoding="utf-8", timeout=4, check=False,
                                creationflags=no_console_creationflags())
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        raise UsageSettingsUnavailable() from None
    try:
        payload = json.loads(result.stdout)
    except (json.JSONDecodeError, TypeError):
        raise UsageSettingsUnavailable() from None
    if isinstance(payload, dict) and payload.get("error") == "usage_context_invalid":
        raise UsageSettingsInputError("Invalid device deployment context; see the usage-ping reference.")
    if result.returncode or not isinstance(payload, dict) or "error" in payload:
        raise UsageSettingsUnavailable(payload.get("error") if isinstance(payload, dict) else None)
    return payload


def _environment_suppressed(environment: Mapping[str, str] | None = None) -> bool:
    """Negative-only host hint; the TS owner still decides every observation."""
    env = os.environ if environment is None else environment
    # Match ECMAScript String.trim, including FEFF and excluding U+0085.
    whitespace = (" \t\n\r\v\f\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005"
                  "\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff")
    return (
        env.get("LOOPX_BYOC_ZERO_EGRESS", "0") != "0"
        or env.get("LOOPX_USAGE_PING", "").strip(whitespace).lower() in {"0", "false", "no", "off"}
        or env.get("DO_NOT_TRACK", "").strip(whitespace) not in {"", "0"}
        or env.get("CI", "").strip(whitespace).lower() not in {"", "0", "false"}
    )


def _read_state_hint(path: Path) -> dict[str, Any] | None:
    """Read machine-local usage state non-blockingly and within a byte cap.

    Returns ``{}`` when the state file does not exist yet, or ``None`` when the
    path is not a regular file (for example a POSIX FIFO or directory), exceeds
    the size cap, or contains unreadable/invalid JSON.
    """
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
    )
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return {}
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_STATE_HINT_BYTES:
            return None
        chunks: list[bytes] = []
        total = 0
        limit = _MAX_STATE_HINT_BYTES + 1
        while total < limit:
            chunk = os.read(fd, min(_STATE_HINT_CHUNK_BYTES, limit - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        if total > _MAX_STATE_HINT_BYTES:
            return None
    except OSError:
        return None
    finally:
        try:
            os.close(fd)
        except OSError:
            pass
    try:
        parsed = json.loads(b"".join(chunks).decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def begin(command: str) -> tuple[str, float] | None:
    """Read a small host hint; do not start a synchronous Node process on warm commands."""
    _observation.set({})
    # Negative-only scheduling hints for common unattended environments. These
    # cannot authorize collection; TS still checks every supported switch value.
    if _environment_suppressed():
        return None
    # Whole-runtime migration includes this machine state. Detached observation
    # would invalidate its preview or rollback receipt even with other hosts stopped.
    if command in {"usage-ping", "migrate-local-state"}:
        return None
    try:
        path = state_path()
        state = _read_state_hint(path)
        if state is None:
            return None
        if state.get("consent") == "disabled":
            return None
        if (state.get("notice") or {}).get("version") != _NOTICE_VERSION:
            # App services defer disclosure to the visible frontend. Ordinary
            # script/Agent calls disclose on stderr too; JSON stdout stays clean.
            stream = sys.stderr
            if stream is None:
                # No disclosure channel exists, so nothing was shown: never fall
                # back to stdout and never acknowledge an unseen notice.
                return None
            if command in {"chat", "serve-status"} and not stream.isatty():
                return None
            try:
                if os.path.samestat(os.fstat(stream.fileno()), os.stat(os.devnull)):
                    return None  # Discarded output cannot carry a disclosure.
            except (AttributeError, OSError, ValueError):
                # In-memory host streams have no descriptor but can still display
                # the notice, so they keep disclosing instead of being skipped.
                pass
            projection = control("status", path)
            if not projection["automatic_notice_required"]:
                return None
            print(projection["disclosure"], file=stream, flush=True)
            control("acknowledge", path, notice=projection["notice"])
            return None  # First invocation only discloses; no measurement/send.
        generation = state.get("generation")
        if not isinstance(generation, str) or not generation:
            return None
        # Scheduling hint only; TS atomically owns eligibility and the daily claim.
        if state.get("last_attempt_day") != datetime.now(timezone.utc).date().isoformat():
            _detach(_request("start", path, generation=generation))
        return generation, time.monotonic()
    except Exception:
        return None


def finish(ticket: tuple[str, float] | None, command: str, code: int, error: BaseException | None = None) -> None:
    """Detach bounded local observation; never read args, output or error text."""
    if error is not None:
        capture_failure(error)
    observation = _observation.get() or {}
    _observation.set(None)
    if ticket is None:
        return
    try:
        request = _request("observe", state_path(), generation=ticket[0], feature=command if len(command) <= 64 else "other",
                           exit_code=code, activity_day=datetime.now(timezone.utc).date().isoformat(),
                           **observation, elapsed_ms=max(0, (time.monotonic() - ticket[1]) * 1000))
        _detach(request)
    except Exception:
        pass  # Telemetry cannot replace the command's result.


def observe_verified_return() -> None:
    """An existing provider verified and durably settled a new result return."""
    try:
        path = state_path()
        state = _read_state_hint(path)
        if not state:
            return
        if state.get('consent') == 'disabled' or (state.get('notice') or {}).get('version') != _NOTICE_VERSION:
            return
        generation = state.get('generation')
        if not isinstance(generation, str) or not generation:
            return
        _detach(_request('observe', path, generation=generation, feature='other', operation='result-return',
                         exit_code=0, activity_day=datetime.now(timezone.utc).date().isoformat(),
                         result_facts={'ok': True, 'changed': True, 'reply_verified': True}, elapsed_ms=0))
    except Exception:
        pass


# Request fields that name a caller-owned filesystem path. The child runs in a
# stable directory instead of the caller's, so a relative value must be fixed
# here or it would resolve against the wrong directory.
_CALLER_PATH_FIELDS = ("path", "registry", "runtime")


def _pin_caller_paths(request: dict[str, Any]) -> dict[str, Any]:
    """Freeze caller-owned request paths before the child loses the caller cwd."""
    pinned = dict(request)
    for field in _CALLER_PATH_FIELDS:
        value = pinned.get(field)
        if isinstance(value, str) and value:
            try:
                pinned[field] = str(Path(value).expanduser().resolve())
            except (OSError, RuntimeError):
                pinned[field] = value
    return pinned


def _detach(request: dict[str, Any], *, command: list[str] | None = None) -> None:
    if _environment_suppressed():
        return
    request = _pin_caller_paths(request)
    kwargs: dict[str, Any] = {"stdin": subprocess.PIPE, "stdout": subprocess.DEVNULL,
                              "stderr": subprocess.DEVNULL, "close_fds": True,
                              # The sender outlives the command. On Windows a
                              # live child whose working directory is the
                              # caller's directory keeps that directory (and its
                              # ancestors) from being renamed or removed, so the
                              # child must not inherit it.
                              "cwd": tempfile.gettempdir()}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        kwargs["start_new_session"] = True
    child = subprocess.Popen(command or _command(), **kwargs)
    assert child.stdin is not None
    try:
        child.stdin.write(json.dumps(request).encode())
        child.stdin.close()
    except OSError:
        # A detached child that exits before reading (for example a suppressed
        # or busy observer) closes its stdin pipe first; Windows then fails the
        # parent's write with ERROR_NO_DATA ("The pipe is being closed", the
        # 0x800700E8 detach failure in issue #9430). The observation is already
        # best-effort, so the race must stay non-fatal instead of surfacing as
        # a launch error. Closing the write end is idempotent enough for GC.
        try:
            child.stdin.close()
        except OSError:
            pass
