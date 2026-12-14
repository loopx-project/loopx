"""Thin persistent Keep-Alive Python client for LoopX's TS OarSessionHost daemon.

LoopX integration with @botiverse/oar.
- Launches and reuses the standalone Node 24 ``session_host_server.ts`` daemon
  over loopback NDJSON/TCP with persistent Keep-Alive connections.
- Supports both unary RPCs and live NDJSON streaming RPCs (``prompt_stream``)
  plus complete OAR session controls (``deliver``, ``steer_or_queue``,
  ``withdraw``, ``abort``, ``stop_task``, ``compact``, ``answer_question``,
  ``sync_goal``, ``session_telemetry``, ``read_records``).
- Exposes a process-wide shared ``default_oar_client()`` singleton and
  ``collect_oar_runtime_readiness()`` for ``loopx doctor``.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager, nullcontext, suppress
from dataclasses import dataclass
import errno
import hashlib
import inspect
import json
import logging
import os
from pathlib import Path
import secrets
import select
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from types import EllipsisType, TracebackType
import uuid
from typing import IO, TYPE_CHECKING, Protocol, TypedDict
import weakref

from ..control_plane.runtime.node_probe import (
    MINIMUM_NODE_VERSION_TEXT,
    NodeProbe,
    STARTUP_READY_TIMEOUT_SECONDS,
    node_typescript_flags,
    probe_node,
)
from ..control_plane.runtime.private_permissions import (
    protect_private_path,
    require_private_path,
)
from ..file_lock import exclusive_cross_runtime_file_lock

if TYPE_CHECKING:
    from .oar_deadline import OarTurnDeadline

_LOGGER = logging.getLogger(__name__)

OAR_HOST_INFO_SCHEMA = "loopx_oar_session_host_info_v0"
OAR_TERMINAL_SESSION_REJECTIONS = frozenset({
    "runtime_exited", "session_released", "session_not_found", "oar_session_not_found",
    "oar_session_unavailable", "oar_session_archived", "transport_lost", "disposed", "exited",
})
OAR_ENDED_SESSION_STATUS_CODES = frozenset({
    "oar_session_not_found", "session_not_found", "session_released",
    "oar_session_archived", "runtime_exited", "disposed", "exited",
})
OAR_EXECUTION_ENGINE_ENV = "LOOPX_EXECUTION_ENGINE"
OAR_LEGACY_ENGINE_REMOVED_CODE = "oar_legacy_engine_removed"
DEFAULT_RPC_TIMEOUT_SECONDS = 30.0
STARTUP_WAIT_SECONDS = 15.0
OAR_PROMPT_SOCKET_GRACE_SECONDS = 15.0
_MAX_RESPONSE_BYTES = 16 * 1024 * 1024
_MAX_STARTUP_STDERR_BYTES = 8 * 1024
_PRIVATE_HOST_ENV_KEYS = frozenset({
    "LOOPX_OAR_HOST_TOKEN", "LOOPX_WORKBENCH_HUB_TOKEN", "LOOPX_WORKBENCH_TOKEN",
    "LOOCHAT_HUB_TOKEN", "CALLI_HUB_TOKEN", "LOOCHAT_TOKEN", "CALLI_TOKEN",
})
_PRIVATE_HOST_ENV_PREFIXES = (
    "LOOPX_WORKBENCH_OAR_CORE_",
    "LOOCHAT_OAR_CORE_",
    "LOOPX_OAR_QUOTA_BRIDGE_",
)

StreamEventCallback = Callable[[dict[str, object]], None]


class OarHostError(RuntimeError):
    """Typed error returned by the LoopX OAR Session Host."""

    def __init__(
        self, code: str, message: str, *, failure_kind: str | None = None, recovery_kind: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.failure_kind = failure_kind
        self.recovery_kind = recovery_kind


def _rpc_timeout(limit: float, deadline: float | None) -> float:
    if deadline is None:
        return limit
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("OAR request deadline expired")
    return min(limit, remaining)


@contextmanager
def _rpc_lock(lock: threading.Lock, deadline: float | None) -> Iterator[None]:
    timeout = _rpc_timeout(float("inf"), deadline) if deadline is not None else -1
    if not lock.acquire(timeout=timeout):
        raise TimeoutError("OAR request timed out waiting for its transport")
    try:
        yield
    finally:
        lock.release()


@dataclass(frozen=True)
class OarHostEndpoint:
    host: str
    port: int
    auth_nonce: str
    pid: int
    fingerprint: str
    info_path: Path


def is_oar_root_event(event: Mapping[str, object], native_session_id: str | None) -> bool:
    """Match the root event lane used by OAR's promptAndWait result."""
    return (
        bool(native_session_id)
        and event.get("sessionId") == native_session_id
        and event.get("agentPath") == []
    )


def _bound_live_status(telemetry: dict[str, object], key: str) -> dict[str, object] | None:
    status = telemetry.get("status")
    if (telemetry.get("session_key") == key and isinstance(status, dict)
            and status.get("kind") in ("idle", "running") and status.get("released") is not True
            and telemetry.get("exited") is not True):
        return status
    return None


def oar_session_is_live(
    client: OarSessionClient, session_key: str, *,
    expected_model: str | None = None, expected_effort: str | None = None,
) -> bool:
    """Check a bound handle and its idle settings in a single status read."""
    try:
        telemetry = client.session_telemetry(session_key, status_only=True, timeout=5.0)
    except (OarHostError, OSError):
        return False
    status = _bound_live_status(telemetry, session_key)
    if status is None:
        return False
    # An active provider still owns its work. Only idle handles can be
    # replaced through normal resume to recover a changed selection.
    return status["kind"] == "running" or (
        (expected_model is None or telemetry.get("model") == expected_model)
        and (expected_effort is None or telemetry.get("effort") == expected_effort)
    )


def public_oar_status(telemetry: dict[str, object], key: str) -> dict[str, object]:
    """Return only user-facing status for the currently bound OAR stream."""
    status = _bound_live_status(telemetry, key)
    if status is None:
        raise ValueError("OAR session status unavailable")
    # Native status can include tool arguments, identifiers and failure text.
    # Publish only typed display values from the current session's projection.
    result: dict[str, object] = {"kind": status["kind"]}
    for field in ("model", "effort"):
        value = telemetry.get(field)
        if isinstance(value, str) and 0 < len(value) <= 160 and value.strip() and value.isprintable():
            result[field] = value
    phase = status.get("phase")
    if status["kind"] == "running":
        if phase in ("waiting_model", "thinking", "responding", "compacting"):
            result["phase"] = phase
        elif isinstance(phase, dict) and isinstance(phase.get("tool"), str):
            result["phase"] = "tool"
    outcome = status.get("lastTurnOutcome")
    if status["kind"] == "idle" and isinstance(outcome, dict) and outcome.get("kind") in ("completed", "aborted", "failed"):
        result["last_outcome"] = outcome["kind"]
    context = telemetry.get("context_usage")
    percent = context.get("percent") if isinstance(context, dict) else None
    if isinstance(percent, (int, float)) and not isinstance(percent, bool) and 0 <= percent <= 100:
        result["context_percent"] = percent
    persistence = telemetry.get("persistence")
    if isinstance(persistence, dict) and persistence.get("degraded") is True:
        result["persistence_degraded"] = True
        failed_count = persistence.get("failed_record_count")
        if type(failed_count) is int and failed_count > 0:
            result["failed_record_count"] = failed_count
    return result


def is_oar_session_ended_telemetry(telemetry: Mapping[str, object], key: str) -> bool:
    """Return True when telemetry positively reports a bound session as closed/released/exited."""
    if telemetry.get("session_key") != key:
        return False
    if telemetry.get("exited") is True:
        return True
    status = telemetry.get("status")
    if isinstance(status, str):
        return status in ("closed", "released", "exited")
    if isinstance(status, Mapping):
        return (
            status.get("released") is True
            or status.get("kind") in ("closed", "released", "exited")
        )
    return False


def public_oar_status_or_none(
    telemetry: dict[str, object], key: str,
) -> dict[str, object] | None:
    """Project live user-facing status, returning None when the bound session ended cleanly."""
    if is_oar_session_ended_telemetry(telemetry, key):
        return None
    return public_oar_status(telemetry, key)


def read_public_oar_status(
    client: OarSessionClient,
    session_key: str,
    *,
    timeout: float = 5.0,
) -> dict[str, object] | None:
    """Read live user-facing status for one bound OAR session, or None when released/exited."""
    try:
        telemetry = client.session_telemetry(session_key, status_only=True, timeout=timeout)
    except OarHostError as exc:
        if exc.code in OAR_ENDED_SESSION_STATUS_CODES:
            return None
        raise
    return public_oar_status_or_none(telemetry, session_key)


def legacy_execution_engine_env_error(
    environ: Mapping[str, str] | None = None,
) -> str | None:
    """Return a clear migration error if ``LOOPX_EXECUTION_ENGINE`` selects a retired/unsupported engine."""
    env = os.environ if environ is None else environ
    raw_value = env.get(OAR_EXECUTION_ENGINE_ENV)
    raw = raw_value.strip() if isinstance(raw_value, str) else ("" if raw_value is None else str(raw_value).strip())
    if not raw or raw.lower() == "oar":
        return None
    if raw.lower() == "legacy":
        return (
            f"{OAR_EXECUTION_ENGINE_ENV}=legacy has been removed; LoopX runs single-track on OAR. "
            f"Unset {OAR_EXECUTION_ENGINE_ENV} or set it to 'oar'."
        )
    return (
        f"Unsupported {OAR_EXECUTION_ENGINE_ENV}={raw!r}; LoopX runs single-track on OAR. "
        f"Unset {OAR_EXECUTION_ENGINE_ENV} or set it to 'oar'."
    )


def ensure_oar_execution_engine(environ: Mapping[str, str] | None = None) -> None:
    """Fail fast when a caller explicitly requests the retired legacy execution engine."""
    message = legacy_execution_engine_env_error(environ)
    if message is not None:
        raise OarHostError(
            OAR_LEGACY_ENGINE_REMOVED_CODE,
            message,
            failure_kind="contract_rejected",
        )


def oar_execution_engine_selected(environ: Mapping[str, str] | None = None) -> bool:
    """Validate ``LOOPX_EXECUTION_ENGINE`` and return True (OAR is the sole execution engine)."""
    ensure_oar_execution_engine(environ)
    return True


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _server_entrypoint() -> Path:
    return _repo_root() / "loopx" / "control_plane" / "oar" / "session_host_server.ts"


def oar_package_manifest_path() -> Path:
    """Match Node's preference for the wheel's adjacent dependency bundle."""
    embedded = _server_entrypoint().parent / "node_modules" / "@botiverse" / "oar" / "package.json"
    return embedded if embedded.is_file() else _repo_root() / "node_modules" / "@botiverse" / "oar" / "package.json"


def _read_package_json(path: Path) -> dict[str, object]:
    try:
        package = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return package if isinstance(package, dict) else {}


def _oar_dependency() -> tuple[str | None, str | None]:
    """Source checkouts must run the pinned adapter. Wheels ship their own bundle."""
    path = oar_package_manifest_path()
    raw = _read_package_json(path).get("version")
    version = raw if isinstance(raw, str) and raw else None
    root = _repo_root()
    if path == root / "node_modules" / "@botiverse" / "oar" / "package.json":
        deps = _read_package_json(root / "package.json").get("dependencies")
        pin = deps.get("@botiverse/oar") if isinstance(deps, dict) else None
        if not version or pin != version:
            return version, (
                f"@botiverse/oar {version or 'not installed'} does not match the checkout "
                f"({pin or 'missing pin'}). Run npm ci in the checkout before starting a session."
            )
    return version, None if version else "@botiverse/oar not installed"


_FINGERPRINT_CACHE_LOCK = threading.Lock()
_FINGERPRINT_CACHE: tuple[str, str, tuple[tuple[str, int, int, int, int], ...], str] | None = None
_FINGERPRINT_RACY_WINDOW_NS = 100_000_000


def _source_fingerprint() -> str:
    global _FINGERPRINT_CACHE
    root = _repo_root()
    root_key = os.path.normcase(os.fspath(root.resolve()))
    manifest_path = oar_package_manifest_path()
    manifest_key = os.fspath(manifest_path)
    control_plane_dir = root / "loopx" / "control_plane"
    sources: list[Path] = []
    for directory, subdirectories, filenames in os.walk(control_plane_dir):
        subdirectories[:] = [name for name in subdirectories if name != "node_modules"]
        # Node also caches the JSON contracts imported by the authority reducers.
        sources.extend(Path(directory) / name for name in filenames if name.endswith((".ts", ".json")))
    sources.extend(path for path in (root / "package.json", root / "package-lock.json", manifest_path,
                                     control_plane_dir / "runtime" / "private_permissions.py")
                   if path.is_file())
    ordered = sorted(sources)
    now_ns = time.time_ns()
    stat_entries: list[tuple[str, int, int, int, int]] = []
    racy = False
    for path in ordered:
        rel = path.relative_to(root).as_posix()
        st = path.stat()
        if abs(now_ns - st.st_mtime_ns) < _FINGERPRINT_RACY_WINDOW_NS or abs(now_ns - st.st_ctime_ns) < _FINGERPRINT_RACY_WINDOW_NS:
            racy = True
        stat_entries.append((rel, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns))
    stat_sig = tuple(stat_entries)
    if not racy:
        with _FINGERPRINT_CACHE_LOCK:
            cached = _FINGERPRINT_CACHE
            if cached is not None and cached[0] == root_key and cached[1] == manifest_key and cached[2] == stat_sig:
                return cached[3]
    digest = hashlib.sha256()
    # Older locators can refer to a daemon with different inherited storage.
    digest.update(b"loopx_oar_host_fingerprint_v2\0")
    digest.update(os.fsencode(root_key))
    digest.update(b"\0")
    for path, entry in zip(ordered, stat_entries, strict=True):
        digest.update(entry[0].encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    result = digest.hexdigest()
    if not racy:
        with _FINGERPRINT_CACHE_LOCK:
            _FINGERPRINT_CACHE = (root_key, manifest_key, stat_sig, result)
    return result


def _storage_path(override: Path | None, env_key: str) -> Path | None:
    if override is None:
        value = os.environ.get(env_key, "").strip()
        if not value:
            return None
        # The daemon runs from the package root, including for relative env paths.
        override = _repo_root() / value
    # Leave symlinks visible for the daemon's storage permission checks.
    return Path(os.path.abspath(override))


def _client_environment(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    # Each process-backed runtime belongs to the caller, independent of which
    # caller happened to start the shared daemon. Never lend host/hub authority.
    source = os.environ if environ is None else environ
    return {
        key: value
        for key, value in source.items()
        if (upper := key.upper()) not in _PRIVATE_HOST_ENV_KEYS
        and not upper.startswith(_PRIVATE_HOST_ENV_PREFIXES)
    }


def _daemon_environment(
    *,
    auth_nonce: str,
    idle_ms: int | None,
    allow_scripted_runtime: bool,
    sessions_db_path: Path | None,
    legacy_chat_sessions_dir: Path | None,
    environ: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Construct a sanitized base environment for the shared OAR Session Host daemon."""
    env = _client_environment(environ)
    env["LOOPX_OAR_HOST_TOKEN"] = auth_nonce
    if idle_ms is not None:
        env["LOOPX_OAR_HOST_IDLE_MS"] = str(idle_ms)
    if allow_scripted_runtime:
        env["LOOPX_OAR_ALLOW_SCRIPTED_RUNTIME"] = "1"
    env["LOOPX_OAR_SESSIONS_DB"] = str(sessions_db_path or "")
    env["LOOPX_OAR_LEGACY_CHAT_SESSIONS_DIR"] = str(legacy_chat_sessions_dir or "")
    return env


def _default_runtime_dir() -> Path:
    override = os.environ.get("LOOPX_OAR_HOST_DIR", "").strip()
    if override:
        return Path(override)
    getuid = getattr(os, "getuid", None)
    if callable(getuid):
        return Path(tempfile.gettempdir()) / f"loopx-oar-host-{getuid()}"
    owner_hash = hashlib.sha256(str(Path.home()).encode("utf-8")).hexdigest()[:12]
    return Path(tempfile.gettempdir()) / f"loopx-oar-host-{owner_hash}"


def _read_startup_stderr_tail(capture: IO[bytes], *, max_bytes: int = _MAX_STARTUP_STDERR_BYTES) -> str:
    """Read a bounded tail of the startup stderr capture file without raising."""
    try:
        capture.seek(0, os.SEEK_END)
        size = capture.tell()
        capture.seek(max(0, size - max_bytes))
        raw = capture.read(max_bytes)
    except (OSError, ValueError):
        return ""
    return raw.decode("utf-8", errors="replace").strip()


def _reap_exited_daemon_pid(pid: object) -> bool:
    """Non-blockingly reap an exited POSIX child daemon PID (matching effect_runtime.py)."""
    if os.name == "nt" or isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        return True
    except OSError as exc:
        return exc.errno == errno.ECHILD
    return False


def _ensure_private_runtime_dir(runtime_dir: Path) -> None:
    try:
        runtime_dir.lstat()
        existed = True
    except FileNotFoundError:
        existed = False
    except OSError as exc:
        raise OarHostError(
            "oar_runtime_dir_untrusted",
            f"Cannot inspect OAR runtime directory: {exc}",
        ) from exc
    if not existed:
        try:
            runtime_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            protect_private_path(runtime_dir, directory=True)
        except OSError as exc:
            raise OarHostError(
                "oar_runtime_dir_untrusted",
                f"Cannot create private OAR runtime directory: {exc}",
            ) from exc
    try:
        require_private_path(runtime_dir, directory=True)
    except OSError as exc:
        raise OarHostError(
            "oar_runtime_dir_untrusted",
            f"OAR runtime directory failed private ownership/permission check: {exc}",
        ) from exc


def _read_locator(info_path: Path, expected_fingerprint: str) -> OarHostEndpoint | None:
    try:
        require_private_path(info_path.parent, directory=True)
    except OSError as exc:
        raise OarHostError(
            "oar_runtime_dir_untrusted",
            f"OAR runtime directory failed private ownership/permission check: {exc}",
        ) from exc
    if sys.platform == "win32":
        # Windows lacks O_NOFOLLOW; verify leaf type, reparse points, link count,
        # and DACL ownership before opening the path.
        try:
            require_private_path(info_path)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise OarHostError(
                "oar_locator_untrusted",
                f"OAR locator path failed private ownership/symlink check: {exc}",
            ) from exc
    try:
        descriptor = os.open(info_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno in {errno.ELOOP, errno.EACCES, errno.EPERM}:
            raise OarHostError(
                "oar_locator_untrusted",
                f"OAR locator path failed private ownership/symlink check: {exc}",
            ) from exc
        return None
    try:
        with os.fdopen(descriptor, "rb") as handle:
            require_private_path(info_path, descriptor=handle.fileno())
            raw_text = handle.read().decode("utf-8")
    except OSError as exc:
        raise OarHostError(
            "oar_locator_untrusted",
            f"OAR locator failed private ownership/permission check: {exc}",
        ) from exc
    except UnicodeError:
        return None
    try:
        raw = json.loads(raw_text)
    except json.JSONDecodeError:
        return None
    if not isinstance(raw, dict):
        return None
    host = raw.get("host")
    port = raw.get("port")
    token = raw.get("token")
    pid = raw.get("pid")
    if (
        raw.get("schema_version") != OAR_HOST_INFO_SCHEMA
        or raw.get("fingerprint") != expected_fingerprint
        or not isinstance(host, str) or host not in {"127.0.0.1", "localhost", "::1"}
        or isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535)
        or not isinstance(token, str) or not token.strip()
        or isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0
    ):
        return None
    return OarHostEndpoint(
        host=host, port=port, auth_nonce=token, pid=pid, fingerprint=expected_fingerprint, info_path=info_path,
    )


def _socket_alive(sock: socket.socket) -> bool:
    try:
        readable, _, errored = select.select([sock], [], [sock], 0.0)
        return not readable and not errored
    except (OSError, ValueError):
        return False


def _close_quietly(sock: socket.socket | None) -> None:
    if sock is None:
        return
    try:
        sock.close()
    except OSError:
        pass


def _decode_error(decoded: dict[str, object]) -> OarHostError:
    raw_err = decoded.get("error")
    err: dict[str, object] = raw_err if isinstance(raw_err, dict) else {}
    code = str(err.get("code") or "oar_host_error")
    message = str(err.get("message") or "OAR Session Host request failed")
    failure_kind: str | None = None
    if code in {"oar_session_not_found", "oar_resume_cwd_mismatch"}:
        failure_kind = "session_missing"
    elif code in {
        "oar_unsupported_session_option",
        "oar_model_confirmation_failed",
        "invalid_request",
        "oar_unknown_runtime",
        "oar_runtime_unavailable",
        "oar_dsh_output_token_limit_unsupported",
    }:
        failure_kind = "contract_rejected"
    elif code == "transport_lost":
        failure_kind = "transport_lost"
    return OarHostError(code, message, failure_kind=failure_kind)


def _decode_result(decoded: object) -> dict[str, object]:
    if not isinstance(decoded, dict):
        raise OarHostError("invalid_response", "OAR Session Host returned non-object frame")
    if decoded.get("ok") is not True:
        raise _decode_error(decoded)
    result = decoded.get("result")
    if not isinstance(result, dict):
        raise OarHostError("invalid_response", "OAR Session Host returned non-object result")
    return result


class _WindowsJobHandle(Protocol):
    name: str

    def assign(self, process: subprocess.Popen[bytes]) -> None: ...

    def transfer_lifetime_to(self, process: subprocess.Popen[bytes]) -> None: ...

    def __exit__(self, *exc: object) -> None: ...


class _DaemonPopenOptions(TypedDict, total=False):
    start_new_session: bool
    creationflags: int


class _OarDaemonContainment:
    """Cross-platform process-tree containment for the spawned OarSessionHost daemon.

    - On Windows (``nt``): assigns the Node daemon process to a non-inherited,
      non-breakaway ``WindowsHostJob`` (``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE``)
      immediately after spawn. The daemon keeps the Job alive across client exits;
      the kernel disposes its remaining children when the daemon exits.
    - On POSIX: starts the daemon in its own process group (``start_new_session``)
      and retains the ``Popen`` handle so exited children are reaped without PID
      reuse hazards and failed/timed-out shutdown falls back to ``SIGTERM`` ->
      ``SIGKILL`` on the verified live process group.
    """

    def __init__(
        self,
        *,
        platform_name: str | None = None,
        windows_job_factory: Callable[[], _WindowsJobHandle] | None = None,
    ) -> None:
        self._platform_name = os.name if platform_name is None else platform_name
        self._windows_job_factory = windows_job_factory
        self._lock = threading.Lock()
        self._daemon: subprocess.Popen[bytes] | None = None
        self._retired_daemons: list[subprocess.Popen[bytes]] = []

    @property
    def mode(self) -> str:
        return "windows_job_object" if self._platform_name == "nt" else "posix_process_group"

    def popen_kwargs(self) -> _DaemonPopenOptions:
        if self._platform_name == "nt":
            create_no_window = int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
            create_new_group = int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200))
            return {"creationflags": create_no_window | create_new_group}
        return {"start_new_session": True}

    def _create_windows_job(self) -> _WindowsJobHandle:
        if self._windows_job_factory is not None:
            return self._windows_job_factory()
        from ..control_plane.turn_driver.windows_host_job import WindowsHostJob

        return WindowsHostJob()  # type: ignore[no-untyped-call]

    def _reap_retired_locked(self) -> None:
        still_running: list[subprocess.Popen[bytes]] = []
        for proc in self._retired_daemons:
            try:
                if proc.poll() is None:
                    still_running.append(proc)
            except OSError:
                pass
        self._retired_daemons = still_running[-16:]

    def reap_exited(self) -> None:
        """Reap any directly spawned daemon child that has already exited."""
        with self._lock:
            self._reap_retired_locked()
            if self._daemon is not None:
                try:
                    if self._daemon.poll() is not None:
                        self._daemon = None
                except OSError:
                    self._daemon = None

    def attach(self, proc: subprocess.Popen[bytes]) -> None:
        with self._lock:
            self._release_locked(terminate=False)
            if self._platform_name == "nt":
                job = self._create_windows_job()
                try:
                    job.assign(proc)
                    job.transfer_lifetime_to(proc)
                except BaseException:
                    try:
                        job.__exit__(None, None, None)
                    except Exception:
                        pass
                    raise
            self._daemon = proc

    def terminate_and_close(self, *, graceful: bool = False) -> None:
        with self._lock:
            self._release_locked(terminate=True, graceful=graceful)

    @staticmethod
    def _signal_posix_process_group(proc: subprocess.Popen[bytes], sig: signal.Signals) -> None:
        # Only signal while the parent still holds an unreaped Popen handle so
        # the OS cannot have recycled proc.pid into an unrelated process group.
        if proc.poll() is not None:
            return
        try:
            pgid = os.getpgid(proc.pid)
        except (OSError, ProcessLookupError):
            return
        try:
            if pgid == proc.pid:
                os.killpg(pgid, sig)
            elif sig == signal.SIGKILL:
                proc.kill()
            else:
                proc.terminate()
        except (OSError, ProcessLookupError):
            pass

    @classmethod
    def _terminate_posix_daemon(cls, daemon: subprocess.Popen[bytes], *, graceful: bool) -> None:
        if daemon.poll() is not None:
            return
        if graceful:
            try:
                daemon.wait(timeout=5)
                return
            except subprocess.TimeoutExpired:
                pass
        cls._signal_posix_process_group(daemon, signal.SIGTERM)
        try:
            daemon.wait(timeout=5)
            return
        except subprocess.TimeoutExpired:
            pass
        cls._signal_posix_process_group(daemon, signal.SIGKILL)
        with suppress(OSError, subprocess.TimeoutExpired):
            daemon.wait(timeout=5)

    def _release_locked(self, *, terminate: bool, graceful: bool = False) -> None:
        self._reap_retired_locked()
        daemon = self._daemon
        self._daemon = None
        if daemon is None:
            return
        if not terminate:
            try:
                if daemon.poll() is None:
                    self._retired_daemons.append(daemon)
            except OSError:
                pass
            return
        if self._platform_name == "nt":
            if daemon.poll() is None:
                if graceful:
                    try:
                        daemon.wait(timeout=5)
                        return
                    except subprocess.TimeoutExpired:
                        pass
                daemon.kill()
                daemon.wait(timeout=5)
            return
        self._terminate_posix_daemon(daemon, graceful=graceful)


class _TransportState:
    """Mutable socket references closed by ``close_transport()`` or ``weakref.finalize``."""

    def __init__(self, lock: threading.Lock, control_lock: threading.Lock) -> None:
        self.lock = lock
        self.control_lock = control_lock
        self.sock: socket.socket | None = None
        self.buf = bytearray()
        self.control_sock: socket.socket | None = None
        self.control_buf = bytearray()

    def close(self) -> None:
        with self.lock:
            _close_quietly(self.sock)
            self.sock = None
            self.buf.clear()
        with self.control_lock:
            _close_quietly(self.control_sock)
            self.control_sock = None
            self.control_buf.clear()


class OarSessionClient:
    """Thread-safe persistent Keep-Alive client for ``session_host_server.ts``."""

    def __init__(
        self,
        *,
        runtime_dir: Path | None = None,
        idle_ms: int | None = None,
        timeout_seconds: float = DEFAULT_RPC_TIMEOUT_SECONDS,
        allow_scripted_runtime: bool = False,
        sessions_db_path: Path | None = None,
        legacy_chat_sessions_dir: Path | None = None,
        _platform_name: str | None = None,
        _windows_job_factory: Callable[[], _WindowsJobHandle] | None = None,
    ) -> None:
        self._runtime_dir = runtime_dir or _default_runtime_dir()
        self._idle_ms = idle_ms
        self._timeout = timeout_seconds
        self._allow_scripted_runtime = allow_scripted_runtime
        self._sessions_db_path = _storage_path(sessions_db_path, "LOOPX_OAR_SESSIONS_DB")
        self._legacy_chat_sessions_dir = _storage_path(
            legacy_chat_sessions_dir, "LOOPX_OAR_LEGACY_CHAT_SESSIONS_DIR"
        )
        self._containment = _OarDaemonContainment(
            platform_name=_platform_name,
            windows_job_factory=_windows_job_factory,
        )
        self._endpoint_lock = threading.Lock()
        self._lock = threading.Lock()
        self._control_lock = threading.Lock()
        self._endpoint: OarHostEndpoint | None = None
        self._transport = _TransportState(self._lock, self._control_lock)
        # Use weakref.finalize on the detached socket container instead of
        # atexit.register(self.close_transport) so client instances can be GC'd.
        self._finalizer = weakref.finalize(self, self._transport.close)

    @property
    def _sock(self) -> socket.socket | None:
        return self._transport.sock

    @_sock.setter
    def _sock(self, value: socket.socket | None) -> None:
        self._transport.sock = value

    @property
    def _buf(self) -> bytearray:
        return self._transport.buf

    @property
    def _control_sock(self) -> socket.socket | None:
        return self._transport.control_sock

    @_control_sock.setter
    def _control_sock(self, value: socket.socket | None) -> None:
        self._transport.control_sock = value

    @property
    def _control_buf(self) -> bytearray:
        return self._transport.control_buf

    def close_transport(self) -> None:
        self._transport.close()
        with self._endpoint_lock:
            self._endpoint = None
        self._containment.reap_exited()

    def _invalidate_endpoint(self, expected: OarHostEndpoint | None = None) -> None:
        with self._endpoint_lock:
            if expected is None or self._endpoint == expected:
                self._endpoint = None

    def _get_or_start_endpoint(
        self, *, force_refresh: bool = False, deadline: float | None = None,
    ) -> OarHostEndpoint:
        with _rpc_lock(self._endpoint_lock, deadline):
            if not force_refresh and self._endpoint is not None:
                return self._endpoint
            endpoint = self._ensure_daemon(deadline=deadline) if deadline is not None else self._ensure_daemon()
            self._endpoint = endpoint
            return endpoint

    def _ensure_daemon(self, *, deadline: float | None = None) -> OarHostEndpoint:
        self._containment.reap_exited()
        _, error = _oar_dependency()
        if error:
            raise OarHostError("oar_host_unavailable", error, failure_kind="contract_rejected")
        fingerprint = _source_fingerprint()
        _ensure_private_runtime_dir(self._runtime_dir)
        suffix = "-scripted" if self._allow_scripted_runtime else ""
        if self._sessions_db_path is not None:
            db_hash = hashlib.sha256(
                os.fsencode(os.fspath(self._sessions_db_path))
            ).hexdigest()[:10]
            suffix = f"{suffix}-db-{db_hash}"
        if self._legacy_chat_sessions_dir is not None:
            legacy_hash = hashlib.sha256(
                os.fsencode(os.fspath(self._legacy_chat_sessions_dir))
            ).hexdigest()[:8]
            suffix = f"{suffix}-lg-{legacy_hash}"
        info_path = self._runtime_dir / f"oar-host-{fingerprint[:16]}{suffix}.json"

        existing = _read_locator(info_path, fingerprint)
        if existing is not None:
            try:
                self._ping_endpoint(existing, deadline)
                return existing
            except OSError:
                _reap_exited_daemon_pid(existing.pid)

        startup_lock_target = info_path.with_name(f"{info_path.name}.startup")
        with exclusive_cross_runtime_file_lock(
            startup_lock_target,
            timeout_seconds=_rpc_timeout(STARTUP_WAIT_SECONDS + 5.0, deadline),
            operation="oar_host_startup",
        ):
            # Re-verify inside the cross-process startup lock so concurrent
            # clients reuse the daemon started by whichever client won first.
            existing = _read_locator(info_path, fingerprint)
            if existing is not None:
                try:
                    self._ping_endpoint(existing, deadline)
                    return existing
                except OSError:
                    _reap_exited_daemon_pid(existing.pid)

            probe: NodeProbe = probe_node(timeout=_rpc_timeout(STARTUP_READY_TIMEOUT_SECONDS, deadline))
            if deadline is not None:
                _rpc_timeout(STARTUP_WAIT_SECONDS, deadline)
            if not probe.ready or not probe.executable:
                raise OarHostError(
                    probe.diagnostic_code or "node_unavailable",
                    probe.failure_message,
                    failure_kind="contract_rejected",
                )

            auth_nonce = secrets.token_hex(24)
            env = _daemon_environment(
                auth_nonce=auth_nonce,
                idle_ms=self._idle_ms,
                allow_scripted_runtime=self._allow_scripted_runtime,
                sessions_db_path=self._sessions_db_path,
                legacy_chat_sessions_dir=self._legacy_chat_sessions_dir,
            )

            cmd = [
                probe.executable, "--no-warnings", "--experimental-sqlite", "--experimental-strip-types",
                *node_typescript_flags(), str(_server_entrypoint()),
                "--info", str(info_path), "--fingerprint", fingerprint,
            ]
            if sys.platform == "win32":
                cmd.extend(["--python", sys.executable])
            # Capture startup stderr in an unlinked TemporaryFile so the daemon
            # never deadlocks on a full pipe and never hits EPIPE after startup
            # when the client closes its handle.
            with tempfile.TemporaryFile() as startup_stderr:
                proc = subprocess.Popen(
                    cmd, cwd=tempfile.gettempdir(), env=env,
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=startup_stderr,
                    close_fds=True, **self._containment.popen_kwargs(),
                )
                try:
                    self._containment.attach(proc)
                except BaseException:
                    proc.kill()
                    with suppress(OSError, subprocess.TimeoutExpired):
                        proc.wait(timeout=5)
                    raise

                startup_deadline = time.monotonic() + STARTUP_WAIT_SECONDS
                if deadline is not None:
                    startup_deadline = min(startup_deadline, deadline)
                while time.monotonic() < startup_deadline:
                    if proc.poll() is not None:
                        stderr_text = _read_startup_stderr_tail(startup_stderr)
                        self._containment.terminate_and_close()
                        raise OarHostError(
                            "oar_host_startup_failed",
                            f"OAR Session Host exited during startup (code={proc.returncode}): {stderr_text[-300:]}",
                            failure_kind="transport_lost",
                        )
                    endpoint = _read_locator(info_path, fingerprint)
                    if endpoint is not None and endpoint.auth_nonce == auth_nonce:
                        try:
                            self._ping_endpoint(endpoint, startup_deadline)
                        except OSError:
                            time.sleep(max(0.0, min(0.025, startup_deadline - time.monotonic())))
                            continue
                        return endpoint
                    time.sleep(max(0.0, min(0.025, startup_deadline - time.monotonic())))

                stderr_text = _read_startup_stderr_tail(startup_stderr)
                self._containment.terminate_and_close()
                detail = "Timed out waiting for OAR Session Host locator"
                if stderr_text:
                    detail = f"{detail}: {stderr_text[-300:]}"
                raise OarHostError(
                    "oar_host_startup_timeout",
                    detail,
                    failure_kind="executor_timeout",
                )

    def _ping_endpoint(self, endpoint: OarHostEndpoint, deadline: float | None = None) -> None:
        with socket.create_connection((endpoint.host, endpoint.port), timeout=_rpc_timeout(2.0, deadline)) as conn:
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            frame = json.dumps({
                "request_id": uuid.uuid4().hex,
                "token": endpoint.auth_nonce,
                "method": "oar.health",
                "params": {},
                "keep_alive": False,
            }) + "\n"
            conn.sendall(frame.encode("utf-8"))
            chunks = bytearray()
            while b"\n" not in chunks:
                conn.settimeout(_rpc_timeout(2.0, deadline))
                part = conn.recv(4096)
                if not part:
                    break
                chunks.extend(part)
                if len(chunks) > 65536:
                    raise OSError("health response too large")
            if not chunks:
                raise OSError("empty health response")
            decoded = json.loads(bytes(chunks.split(b"\n", 1)[0]).decode("utf-8"))
            if not isinstance(decoded, dict) or decoded.get("ok") is not True:
                raise OSError("unhealthy OAR Session Host response")

    @staticmethod
    def _read_line_from(sock: socket.socket, buf: bytearray, timeout: float, deadline: float | None) -> bytes:
        scan_offset = 0
        while True:
            nl = buf.find(b"\n", scan_offset)
            if nl >= 0:
                if nl > _MAX_RESPONSE_BYTES:
                    del buf[: nl + 1]
                    raise OarHostError(
                        "response_too_large",
                        "OAR Session Host response exceeded byte limit",
                        failure_kind="transport_lost",
                    )
                line = bytes(buf[:nl])
                del buf[: nl + 1]
                return line
            if len(buf) > _MAX_RESPONSE_BYTES:
                buf.clear()
                raise OarHostError(
                    "response_too_large",
                    "OAR Session Host response exceeded byte limit",
                    failure_kind="transport_lost",
                )
            scan_offset = len(buf)
            sock.settimeout(_rpc_timeout(timeout, deadline))
            chunk = sock.recv(65536)
            if not chunk:
                raise OSError("OAR Session Host closed connection")
            buf.extend(chunk)

    def _open_dedicated_socket(self, timeout: float) -> tuple[OarHostEndpoint, socket.socket]:
        deadline = time.monotonic() + timeout
        endpoint = self._get_or_start_endpoint(deadline=deadline)
        try:
            sock = socket.create_connection((endpoint.host, endpoint.port), timeout=_rpc_timeout(timeout, deadline))
        except OSError:
            endpoint = self._get_or_start_endpoint(force_refresh=True, deadline=deadline)
            sock = socket.create_connection((endpoint.host, endpoint.port), timeout=_rpc_timeout(timeout, deadline))
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.settimeout(timeout)
        return endpoint, sock

    def _exchange(
        self,
        method: str,
        params: dict[str, object] | None,
        *,
        timeout: float | None,
        control_channel: bool,
        existing_host_only: bool = False,
        launch_guard: Callable[[], AbstractContextManager[object]] | None = None,
    ) -> dict[str, object]:
        req_timeout = self._timeout if timeout is None else timeout
        deadline = time.monotonic() + req_timeout
        keep_alive = method != "oar.shutdown"
        lock = self._control_lock if control_channel else self._lock
        if existing_host_only:
            with _rpc_lock(self._endpoint_lock, deadline):
                endpoint = self._endpoint
            if endpoint is None:
                raise OarHostError("oar_host_unavailable", "No OAR host is attached to this client")
        else:
            endpoint = self._get_or_start_endpoint(deadline=deadline)

        with _rpc_lock(lock, deadline):
            sock = self._control_sock if control_channel else self._sock
            buf = self._control_buf if control_channel else self._buf

            if sock is not None and not _socket_alive(sock):
                _close_quietly(sock)
                sock = None
                buf.clear()

            if sock is None:
                try:
                    sock = socket.create_connection((endpoint.host, endpoint.port), timeout=_rpc_timeout(req_timeout, deadline))
                except OSError:
                    if existing_host_only:
                        raise
                    endpoint = self._get_or_start_endpoint(force_refresh=True, deadline=deadline)
                    sock = socket.create_connection((endpoint.host, endpoint.port), timeout=_rpc_timeout(req_timeout, deadline))
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                buf.clear()
                if control_channel:
                    self._control_sock = sock
                else:
                    self._sock = sock

            sock.settimeout(req_timeout)
            request_id = uuid.uuid4().hex
            payload = {
                "request_id": request_id,
                "token": endpoint.auth_nonce,
                "method": method,
                "params": params or {},
                "keep_alive": keep_alive,
            }
            wire = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
            try:
                with launch_guard() if launch_guard is not None else nullcontext():
                    sock.settimeout(_rpc_timeout(req_timeout, deadline))
                    sock.sendall(wire)
                line = self._read_line_from(sock, buf, req_timeout, deadline)
            except Exception:
                _close_quietly(sock)
                buf.clear()
                if control_channel:
                    self._control_sock = None
                else:
                    self._sock = None
                if method == "oar.shutdown":
                    self._invalidate_endpoint(endpoint)
                raise

            decoded = json.loads(line.decode("utf-8"))
            if isinstance(decoded, dict):
                reply_id = decoded.get("request_id")
                if reply_id is not None and reply_id != request_id:
                    _close_quietly(sock)
                    buf.clear()
                    if control_channel:
                        self._control_sock = None
                    else:
                        self._sock = None
                    raise OarHostError(
                        "invalid_response",
                        f"OAR Session Host request_id mismatch: expected {request_id}, got {reply_id}",
                        failure_kind="transport_lost",
                    )

            try:
                result = _decode_result(decoded)
            except OarHostError as exc:
                if exc.code == "unauthorized":
                    _close_quietly(sock)
                    buf.clear()
                    if control_channel:
                        self._control_sock = None
                    else:
                        self._sock = None
                    self._invalidate_endpoint(endpoint)
                raise

            if not keep_alive:
                _close_quietly(sock)
                buf.clear()
                if control_channel:
                    self._control_sock = None
                else:
                    self._sock = None

        if method == "oar.shutdown":
            with self._control_lock:
                _close_quietly(self._control_sock)
                self._control_sock = None
                self._control_buf.clear()
            self._invalidate_endpoint(endpoint)

        return result

    def call(
        self,
        method: str,
        params: dict[str, object] | None = None,
        *,
        timeout: float | None = None,
        launch_guard: Callable[[], AbstractContextManager[object]] | None = None,
    ) -> dict[str, object]:
        return self._exchange(
            method,
            params,
            timeout=timeout,
            control_channel=False,
            launch_guard=launch_guard,
        )

    def _timed_cleanup(self, method: str, params: dict[str, object], timeout: float) -> dict[str, object]:
        # Abort/close must reach the current daemon even when its shared
        # control channel is blocked by an unrelated session.
        deadline = time.monotonic() + timeout
        with _rpc_lock(self._endpoint_lock, deadline):
            endpoint = self._endpoint
        if endpoint is None:
            raise OarHostError("oar_host_unavailable", "No OAR host is attached to this client")
        with socket.create_connection(
            (endpoint.host, endpoint.port), timeout=_rpc_timeout(timeout, deadline),
        ) as sock:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            frame = {"request_id": uuid.uuid4().hex, "token": endpoint.auth_nonce,
                     "method": method, "params": params, "keep_alive": False}
            sock.settimeout(_rpc_timeout(timeout, deadline))
            sock.sendall((json.dumps(frame, separators=(",", ":")) + "\n").encode())
            response = json.loads(self._read_line_from(sock, bytearray(), timeout, deadline))
        return _decode_result(response)

    def _call_control(
        self,
        method: str,
        params: dict[str, object] | None = None,
        *,
        timeout: float | None = None,
    ) -> dict[str, object]:
        """Send live control RPCs on a dedicated socket independent of in-flight prompts."""
        return self._exchange(method, params, timeout=timeout, control_channel=True)

    def prompt_stream(
        self,
        params: dict[str, object] | Callable[[], dict[str, object]],
        *,
        on_event: StreamEventCallback | None = None,
        timeout: float | None | EllipsisType = ...,
        idle_timeout: float | None = None,
        launch_guard: Callable[[], AbstractContextManager[object]] | None = None,
        connect_timeout: float | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, object]:
        """Run ``oar.prompt_stream`` on a dedicated connection so concurrent ``abort``
        calls on the shared Keep-Alive transport never block behind an active turn.

        When ``params`` is a callable, it is evaluated inside ``launch_guard`` right
        before writing the prompt to the socket so prefetched context freshness
        checks run immediately before dispatch.

        When ``idle_timeout`` is supplied, it is enforced against the timestamp of
        the most recent streamed event (inactivity timeout) independently of the
        absolute ``timeout`` limit. Explicit None disables the absolute limit.
        An omitted timeout uses the client default when there is no idle limit.
        """
        if isinstance(timeout, EllipsisType):
            timeout = self._timeout if idle_timeout is None else None
        now_start = time.monotonic()
        hard_deadline = now_start + timeout if timeout is not None else None
        pre_dispatch_deadline = (
            now_start + connect_timeout if connect_timeout is not None else hard_deadline
        )
        try:
            if pre_dispatch_deadline is None:
                open_timeout = self._timeout
            else:
                limit = connect_timeout if connect_timeout is not None else (
                    timeout if timeout is not None else self._timeout
                )
                open_timeout = _rpc_timeout(limit, pre_dispatch_deadline)
            endpoint, sock = self._open_dedicated_socket(open_timeout)
        except TimeoutError as exc:
            raise OarHostError("oar_prompt_timeout", "OAR prompt connection timed out", failure_kind="executor_timeout") from exc
        buf = bytearray()
        dispatched_target: tuple[str, str] | None = None
        timed_out = False
        try:
            with launch_guard() if launch_guard is not None else nullcontext():
                if pre_dispatch_deadline is not None:
                    _rpc_timeout(self._timeout, pre_dispatch_deadline)
                resolved_params = params() if callable(params) else params
                # The host accepts both spellings and gives snake_case precedence.
                # Allocate the same fence here that the host would otherwise generate
                # privately, so an expired reader can cancel only its own native turn.
                wire_turn = resolved_params.get("turn_id", resolved_params.get("turnId"))
                if wire_turn is None or (isinstance(wire_turn, str) and not wire_turn.strip()):
                    wire_turn = f"oar-turn-{uuid.uuid4().hex[:12]}"
                    resolved_params = {**resolved_params, "turn_id": wire_turn}
                turn_id = wire_turn.strip() if isinstance(wire_turn, str) else None
                wire_session = resolved_params.get("session_key", resolved_params.get("sessionKey"))
                session_key = wire_session if isinstance(wire_session, str) else ""
                request_id = uuid.uuid4().hex
                payload = {
                    "request_id": request_id,
                    "token": endpoint.auth_nonce,
                    "method": "oar.prompt_stream",
                    "params": resolved_params,
                    "keep_alive": False,
                }
                wire = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
                if pre_dispatch_deadline is not None:
                    sock.settimeout(_rpc_timeout(self._timeout, pre_dispatch_deadline))
                if session_key and turn_id:
                    dispatched_target = (session_key, turn_id)
                sock.sendall(wire)
            now = time.monotonic()
            idle_deadline = (now + idle_timeout) if idle_timeout is not None else None
            scan_offset = 0
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise OarHostError(
                        "oar_abort_unconfirmed",
                        "OAR guarded turn cancellation was not confirmed",
                        failure_kind="transport_lost",
                    )
                now = time.monotonic()
                nl = buf.find(b"\n", scan_offset)
                hard_expired = hard_deadline is not None and now >= hard_deadline
                idle_expired = nl < 0 and idle_deadline is not None and now >= idle_deadline
                if hard_expired or idle_expired:
                    timed_out = True
                    if hard_expired:
                        raise OarHostError(
                            "oar_prompt_timeout", "OAR prompt timed out waiting for turn completion",
                            failure_kind="executor_timeout",
                        )
                    raise OarHostError(
                        "oar_idle_timeout", "OAR prompt stopped producing activity",
                        failure_kind="executor_timeout",
                    )
                if nl < 0:
                    if len(buf) > _MAX_RESPONSE_BYTES:
                        buf.clear()
                        raise OarHostError(
                            "response_too_large",
                            "OAR Session Host stream exceeded byte limit",
                            failure_kind="transport_lost",
                        )
                    scan_offset = len(buf)
                    deadlines = [d for d in (hard_deadline, idle_deadline) if d is not None]
                    remaining = min(deadlines) - now if deadlines else 0.25
                    sock.settimeout(min(0.25, remaining))
                    try:
                        chunk = sock.recv(65536)
                    except TimeoutError:
                        continue
                    if not chunk:
                        raise OarHostError(
                            "oar_stream_closed",
                            "OAR Session Host closed stream before turn finished",
                            failure_kind="transport_lost",
                        )
                    buf.extend(chunk)
                    continue
                if nl > _MAX_RESPONSE_BYTES:
                    del buf[: nl + 1]
                    raise OarHostError(
                        "response_too_large",
                        "OAR Session Host stream exceeded byte limit",
                        failure_kind="transport_lost",
                    )
                raw_line = bytes(buf[:nl])
                del buf[: nl + 1]
                scan_offset = 0
                decoded = json.loads(raw_line.decode("utf-8"))
                if not isinstance(decoded, dict):
                    raise OarHostError("invalid_response", "OAR Session Host returned non-object frame")
                reply_id = decoded.get("request_id")
                if reply_id is not None and reply_id != request_id:
                    raise OarHostError(
                        "invalid_response",
                        f"OAR Session Host stream request_id mismatch: expected {request_id}, got {reply_id}",
                        failure_kind="transport_lost",
                    )
                if decoded.get("stream") is True:
                    if idle_timeout is not None:
                        idle_deadline = time.monotonic() + idle_timeout
                    event = decoded.get("event")
                    if on_event is not None and isinstance(event, dict):
                        on_event(event)
                    continue
                try:
                    return _decode_result(decoded)
                except OarHostError as exc:
                    if exc.code == "unauthorized":
                        self._invalidate_endpoint(endpoint)
                    raise
        except TimeoutError as exc:
            timed_out = True
            raise OarHostError(
                "oar_prompt_timeout",
                "OAR prompt timed out waiting for turn completion",
                failure_kind="executor_timeout",
            ) from exc
        except OarHostError as exc:
            if timed_out and dispatched_target is not None:
                _close_quietly(sock)
                session_key, turn_id = dispatched_target
                dispatched_target = None
                self._confirm_timed_out_turn_stopped(session_key, turn_id, timeout_error=exc)
            raise
        finally:
            _close_quietly(sock)
            if timed_out and dispatched_target is not None:
                session_key, turn_id = dispatched_target
                self._confirm_timed_out_turn_stopped(session_key, turn_id)

    def _cleanup_status_telemetry(self, session_key: str, *, timeout: float) -> dict[str, object]:
        telemetry_attr = getattr(self, "session_telemetry", None)
        if getattr(telemetry_attr, "__func__", None) is not OarSessionClient.session_telemetry and callable(telemetry_attr):
            return telemetry_attr(session_key, status_only=True, timeout=timeout)
        return self._timed_cleanup(
            "oar.session_telemetry",
            {"session_key": session_key, "status_only": True},
            timeout,
        )

    def _confirm_timed_out_turn_stopped(
        self,
        session_key: str,
        turn_id: str,
        *,
        timeout_error: BaseException | None = None,
    ) -> None:
        """Confirm fenced cancellation or terminal idle state for an expired stream."""
        abort_accepted = False
        abort_reason = "abort_unconfirmed"
        try:
            reply = self.abort(session_key, expected_turn_id=turn_id, timeout=0.5)
        except OarHostError as exc:
            if exc.code == "oar_turn_mismatch" or exc.code in OAR_TERMINAL_SESSION_REJECTIONS:
                return
            abort_reason = exc.code or "abort_rpc_failed"
        except (TimeoutError, OSError) as exc:
            abort_reason = type(exc).__name__
        else:
            outcome = reply.get("outcome") if isinstance(reply, dict) else None
            if isinstance(outcome, dict) and outcome.get("kind") == "accepted":
                abort_accepted = True
            else:
                abort_reason = (
                    str(outcome.get("code") or outcome.get("kind"))
                    if isinstance(outcome, dict)
                    else "invalid_abort_response"
                )
        poll_deadline = time.monotonic() + (0.5 if abort_accepted else 0.0)
        while True:
            try:
                telemetry = self._cleanup_status_telemetry(session_key, timeout=0.25)
            except OarHostError as exc:
                if exc.code in OAR_TERMINAL_SESSION_REJECTIONS or abort_accepted:
                    return
                break
            except (TimeoutError, OSError):
                if abort_accepted:
                    return
                break
            live_status = _bound_live_status(telemetry, session_key)
            if live_status is None:
                if telemetry.get("exited") is True:
                    return
                break
            if live_status.get("kind") == "idle":
                return
            if not abort_accepted or time.monotonic() >= poll_deadline:
                break
            time.sleep(0.01)
        unconfirmed = OarHostError(
            "oar_abort_unconfirmed",
            f"OAR did not confirm cancellation of timed-out turn '{turn_id}' ({abort_reason})",
            failure_kind="transport_lost",
        )
        if timeout_error is not None:
            raise unconfirmed from timeout_error
        raise unconfirmed

    def run_guarded_turn(
        self, session_key: str, prompt_params: dict[str, object] | Callable[[], dict[str, object]], *,
        turn_id: str | None = None, deadline: OarTurnDeadline | None = None,
        on_event: StreamEventCallback | None = None, idle_timeout: float | None = None,
        launch_guard: Callable[[], AbstractContextManager[object]] | None = None,
        check_running: Callable[[], None] | None = None, check_interval: float = 0.25,
        abort_retry_timeout: float = 5.0, abort_rpc_timeout: float = 5.0,
        socket_grace_seconds: float = OAR_PROMPT_SOCKET_GRACE_SECONDS, watcher_name: str = "loopx-oar-turn-watch",
    ) -> dict[str, object]:
        """Run one streaming OAR turn with fenced pre-allocated ``turn_id`` abort watching."""
        return run_guarded_oar_turn(
            self, session_key, prompt_params, turn_id=turn_id, deadline=deadline, on_event=on_event,
            idle_timeout=idle_timeout, launch_guard=launch_guard, check_running=check_running,
            check_interval=check_interval, abort_retry_timeout=abort_retry_timeout,
            abort_rpc_timeout=abort_rpc_timeout, socket_grace_seconds=socket_grace_seconds, watcher_name=watcher_name,
        )

    def health(self) -> dict[str, object]:
        return self._call_control("oar.health")

    def list_runtimes(self) -> dict[str, object]:
        return self.call("oar.list_runtimes")

    def list_sessions(self) -> dict[str, object]:
        return self.call("oar.list_sessions")

    def list_persisted_sessions(
        self,
        *,
        limit: int = 100,
        status: str | None = None,
    ) -> dict[str, object]:
        params: dict[str, object] = {"limit": limit}
        if status is not None:
            params["status"] = status
        return self._call_control("oar.list_persisted_sessions", params)

    def read_persisted_session(
        self,
        session_key: str,
        *,
        after_seq: int = -1,
        limit: int = 500,
        legacy_offset: int | None = None,
        legacy_chat_sessions_dir: str | None = None,
    ) -> dict[str, object]:
        """Read SQLite events and the first page of legacy messages.

        Follow next_legacy_offset as legacy_offset for JSONL messages, or
        next_after_seq as after_seq for native events. Each continuation returns
        only its own history. A null cursor marks the end of that history.
        """
        params: dict[str, object] = {
            "session_key": session_key,
            "after_seq": after_seq,
            "limit": limit,
        }
        if legacy_offset is not None:
            params["legacy_offset"] = legacy_offset
        if legacy_chat_sessions_dir is not None:
            params["legacy_chat_sessions_dir"] = legacy_chat_sessions_dir
        return self._call_control("oar.read_persisted_session", params)

    def probe_runtime(
        self,
        runtime_id: str,
        *,
        cwd: str | None = None,
        include_models: bool = False,
        executable_path: str | None = None,
        timeout: float | None = None,
        client_environment: Mapping[str, str] | None = None,
    ) -> dict[str, object]:
        params: dict[str, object] = {"runtime_id": runtime_id, "include_models": include_models,
                                     "clientEnvironment": _client_environment(client_environment)}
        if cwd is not None:
            params["cwd"] = cwd
        if executable_path is not None:
            params["executable_path"] = executable_path
        return self.call("oar.probe_runtime", params, timeout=timeout)

    def probe_all_runtimes(
        self,
        *,
        runtime_ids: list[str] | None = None,
        cwd: str | None = None,
        include_models: bool = False,
        timeout: float | None = 60.0,
    ) -> dict[str, object]:
        params: dict[str, object] = {"include_models": include_models, "clientEnvironment": _client_environment()}
        if runtime_ids is not None:
            params["runtime_ids"] = runtime_ids
        if cwd is not None:
            params["cwd"] = cwd
        return self.call("oar.probe_all_runtimes", params, timeout=timeout)

    def open_session(
        self, params: dict[str, object], *, timeout: float | None = 65.0,
        client_environment: Mapping[str, str] | None = None,
    ) -> dict[str, object]:
        ensure_oar_execution_engine()
        if client_environment is not None:
            ensure_oar_execution_engine(client_environment)
        if not params.get("workbenchEnvironment") and not params.get("workbench_environment"):
            params = {**params, "clientEnvironment": _client_environment(client_environment)}
        return self.call("oar.open_session", params, timeout=timeout)

    def prompt(
        self,
        params: dict[str, object],
        *,
        timeout: float | None = None,
        launch_guard: Callable[[], AbstractContextManager[object]] | None = None,
    ) -> dict[str, object]:
        return self.call("oar.prompt", params, timeout=timeout, launch_guard=launch_guard)

    def deliver(
        self,
        session_key: str,
        text: str,
        *,
        input_id: str | None = None,
        when: str | None = None,
    ) -> dict[str, object]:
        params: dict[str, object] = {"session_key": session_key, "input": text}
        if input_id is not None:
            params["input_id"] = input_id
        if when is not None:
            params["when"] = when
        return self.call("oar.deliver", params)

    def steer_or_queue(
        self,
        session_key: str,
        text: str,
        *,
        input_id: str | None = None,
        expected_turn_id: str | None = None,
        require_steer: bool = False,
        images: list[dict[str, str]] | None = None,
    ) -> dict[str, object]:
        # Older hosts require a string. A structured input fails closed there
        # instead of acknowledging only the caption and dropping the images.
        params: dict[str, object] = {"session_key": session_key,
            "input": {"input": text, "images": images} if images else text}
        if input_id is not None:
            params["input_id"] = input_id
        if expected_turn_id is not None:
            params["expected_turn_id"] = expected_turn_id
        if require_steer:
            params["require_steer"] = True
        return self._call_control("oar.steer_or_queue", params)

    def withdraw(self, session_key: str, input_id: str) -> dict[str, object]:
        return self.call("oar.withdraw", {"session_key": session_key, "input_id": input_id})

    def abort(
        self, session_key: str, *, expected_turn_id: str | None = None, timeout: float | None = None,
    ) -> dict[str, object]:
        params: dict[str, object] = {"session_key": session_key}
        if expected_turn_id is not None:
            params["expected_turn_id"] = expected_turn_id
        if timeout is not None:
            return self._timed_cleanup("oar.abort", params, timeout)
        return self._call_control("oar.abort", params)

    def answer_question(self, session_key: str, request_id: str, answer: dict[str, object]) -> dict[str, object]:
        return self._call_control(
            "oar.answer_question", {"session_key": session_key, "request_id": request_id, "answer": answer},
        )

    def stop_task(self, session_key: str, task_id: str) -> dict[str, object]:
        return self._call_control("oar.stop_task", {"session_key": session_key, "task_id": task_id})

    def compact(self, session_key: str, *, timeout_ms: int | None = None) -> dict[str, object]:
        params: dict[str, object] = {"session_key": session_key}
        socket_timeout = 60.0
        if timeout_ms is not None:
            params["timeout_ms"] = timeout_ms
            socket_timeout = max(60.0, timeout_ms / 1000.0 + 15.0)
        return self.call("oar.compact", params, timeout=socket_timeout)

    def session_telemetry(
        self, session_key: str, *, status_only: bool = False, timeout: float | None = None,
    ) -> dict[str, object]:
        return self._exchange("oar.session_telemetry", {"session_key": session_key, "status_only": status_only},
                              timeout=timeout, control_channel=True, existing_host_only=status_only)

    def read_records(
        self, session_key: str, *, after_seq: int = -1, limit: int = 500,
        include_view: bool = False, include_conversation: bool = False, include_tasks: bool = False,
    ) -> dict[str, object]:
        return self._call_control(
            "oar.read_records",
            {
                "session_key": session_key, "after_seq": after_seq, "limit": limit,
                "include_view": include_view, "include_conversation": include_conversation,
                "include_tasks": include_tasks,
            },
        )

    def sync_goal(
        self,
        session_key: str,
        objective: str,
        *,
        status: str | None = None,
        token_budget: int | None = None,
    ) -> dict[str, object]:
        params: dict[str, object] = {"session_key": session_key, "objective": objective}
        if status is not None:
            params["status"] = status
        if token_budget is not None:
            params["token_budget"] = token_budget
        return self._call_control("oar.sync_goal", params)

    def close_session(
        self, session_key: str, *, existing_host_only: bool = False, timeout: float | None = None,
    ) -> dict[str, object]:
        if timeout is not None:
            return self._timed_cleanup("oar.close_session", {"session_key": session_key}, timeout)
        return self._exchange("oar.close_session", {"session_key": session_key},
                              timeout=None, control_channel=True, existing_host_only=existing_host_only)

    def shutdown(self) -> dict[str, object]:
        graceful = False
        try:
            result = self._call_control("oar.shutdown")
            graceful = True
            return result
        finally:
            self._containment.terminate_and_close(graceful=graceful)

    def terminate_contained_processes(self) -> None:
        """Force-terminate any daemon process tree owned by this client."""
        self.close_transport()
        self._containment.terminate_and_close()


def _call_abort_with_fence(
    client: object,
    session_key: str,
    *,
    expected_turn_id: str,
    timeout: float,
) -> dict[str, object]:
    if isinstance(client, OarSessionClient):
        return client.abort(session_key, expected_turn_id=expected_turn_id, timeout=timeout)
    abort_fn = getattr(client, "abort")
    kwargs: dict[str, object] = {}
    try:
        params = inspect.signature(abort_fn).parameters
        has_var_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
        if has_var_kw or "expected_turn_id" in params:
            kwargs["expected_turn_id"] = expected_turn_id
        if has_var_kw or "timeout" in params:
            kwargs["timeout"] = timeout
    except (TypeError, ValueError):
        pass
    reply = abort_fn(session_key, **kwargs)
    return reply if isinstance(reply, dict) else {}


def abort_streaming_oar_turn(
    client: object, session_key: str, turn_id: str, stream_done: threading.Event,
    *, retry_timeout: float = 5.0, rpc_timeout: float = 5.0,
) -> None:
    """Cancel only this dispatch; its control frame may arrive ahead of its prompt."""
    deadline = time.monotonic() + max(0.1, retry_timeout)
    reason = "no_active_turn"
    while not stream_done.is_set():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            reply = _call_abort_with_fence(
                client, session_key, expected_turn_id=turn_id, timeout=min(max(0.25, rpc_timeout), remaining),
            )
        except OarHostError as exc:
            if exc.code == "oar_turn_mismatch" or exc.code in OAR_TERMINAL_SESSION_REJECTIONS:
                return
            raise
        outcome = reply.get("outcome")
        if isinstance(outcome, dict) and outcome.get("kind") == "accepted":
            return
        if not isinstance(outcome, dict) or outcome.get("code") != "no_active_turn":
            reason = str(outcome.get("code") or outcome.get("kind")) if isinstance(outcome, dict) else "invalid response"
            break
        stream_done.wait(min(0.025, remaining))
    if not stream_done.is_set():
        raise OarHostError("oar_abort_unconfirmed", f"OAR did not confirm cancellation of turn '{turn_id}' ({reason})",
                           failure_kind="transport_lost")


def _resolve_guarded_turn_id(
    prompt_params: dict[str, object] | Callable[[], dict[str, object]],
    explicit_turn_id: str | None,
) -> str:
    if isinstance(explicit_turn_id, str) and explicit_turn_id.strip():
        return explicit_turn_id.strip()
    if isinstance(prompt_params, dict):
        wire_turn = prompt_params.get("turn_id", prompt_params.get("turnId"))
        if isinstance(wire_turn, str) and wire_turn.strip():
            return wire_turn.strip()
    return f"oar-turn-{uuid.uuid4().hex[:12]}"


def _inject_turn_id(payload: dict[str, object], turn_id: str) -> dict[str, object]:
    wire_turn = payload.get("turn_id", payload.get("turnId"))
    if isinstance(wire_turn, str) and wire_turn.strip() == turn_id:
        if "turn_id" in payload:
            return payload
        return {**payload, "turn_id": turn_id}
    return {**payload, "turn_id": turn_id}


def run_guarded_oar_turn(
    client: object,
    session_key: str,
    prompt_params: dict[str, object] | Callable[[], dict[str, object]],
    *,
    turn_id: str | None = None,
    deadline: OarTurnDeadline | None = None,
    on_event: StreamEventCallback | None = None,
    idle_timeout: float | None = None,
    launch_guard: Callable[[], AbstractContextManager[object]] | None = None,
    check_running: Callable[[], None] | None = None,
    check_interval: float = 0.25,
    abort_retry_timeout: float = 5.0,
    abort_rpc_timeout: float = 5.0,
    socket_grace_seconds: float = OAR_PROMPT_SOCKET_GRACE_SECONDS,
    watcher_name: str = "loopx-oar-turn-watch",
) -> dict[str, object]:
    """Execute one guarded streaming OAR turn on ``OarSessionClient`` or a test double."""
    allocated_turn_id = _resolve_guarded_turn_id(prompt_params, turn_id)
    has_deadline = deadline is not None and deadline.expires_at is not None
    connect_timeout = deadline.remaining() if has_deadline and deadline is not None else None
    stream_timeout = (
        deadline.stream_timeout(grace_seconds=socket_grace_seconds)
        if has_deadline and deadline is not None
        else None
    )

    if callable(prompt_params) or has_deadline:
        def _prepare_payload() -> dict[str, object]:
            base = prompt_params() if callable(prompt_params) else dict(prompt_params)
            resolved = (
                deadline.prompt_params(base)
                if has_deadline and deadline is not None and "timeoutMs" not in base
                else dict(base)
            )
            return _inject_turn_id(resolved, allocated_turn_id)

        stream_params: dict[str, object] | Callable[[], dict[str, object]] = _prepare_payload
    else:
        stream_params = _inject_turn_id(dict(prompt_params), allocated_turn_id)

    state_lock = threading.Lock()
    dispatch_state = "pending"
    stream_done = threading.Event()
    stop_watch = threading.Event()
    cancel_event = threading.Event()
    admission_error: list[BaseException] = []
    abort_error: list[BaseException] = []
    is_real_client = isinstance(client, OarSessionClient)

    def _abort_active_turn() -> None:
        try:
            abort_streaming_oar_turn(
                client, session_key, allocated_turn_id, stream_done,
                retry_timeout=abort_retry_timeout, rpc_timeout=abort_rpc_timeout,
            )
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("OAR guarded turn abort failed for session=%s turn=%s: %s", session_key, allocated_turn_id, exc)
            abort_error.append(exc)
            cancel_event.set()

    def _watch_running() -> None:
        interval = max(0.01, float(check_interval))
        while not stop_watch.wait(interval):
            if check_running is None:
                return
            try:
                check_running()
            except BaseException as exc:  # noqa: BLE001
                with state_lock:
                    if not admission_error:
                        admission_error.append(exc)
                wait_deadline = time.monotonic() + (5.0 if is_real_client else 0.05)
                while not stream_done.is_set():
                    with state_lock:
                        state = dispatch_state
                    if state == "aborted_before_send":
                        return
                    if state != "pending":
                        break
                    if not is_real_client and time.monotonic() >= wait_deadline:
                        break
                    stream_done.wait(0.01)
                if stream_done.is_set():
                    return
                _abort_active_turn()
                return

    effective_launch_guard: Callable[[], AbstractContextManager[object]] | None = launch_guard
    if check_running is not None:
        @contextmanager
        def _guarded_dispatch() -> Iterator[None]:
            nonlocal dispatch_state
            guard_cm = launch_guard() if launch_guard is not None else nullcontext()
            try:
                guard_cm.__enter__()
            except BaseException:
                with state_lock:
                    dispatch_state = "aborted_before_send"
                raise
            exc_info: tuple[type[BaseException] | None, BaseException | None, TracebackType | None] = (
                None,
                None,
                None,
            )
            try:
                with state_lock:
                    if admission_error:
                        dispatch_state = "aborted_before_send"
                        raise admission_error[0]
                    dispatch_state = "sending"
                # When an owning launch_guard is supplied, entering it already
                # validates Goal admission while holding the non-reentrant
                # registry lock; calling check_running() inside that fence
                # self-deadlocks on the same file lock.
                if launch_guard is None:
                    try:
                        check_running()
                    except BaseException as exc:  # noqa: BLE001
                        with state_lock:
                            if not admission_error:
                                admission_error.append(exc)
                            dispatch_state = "aborted_before_send"
                        raise
                yield
                with state_lock:
                    dispatch_state = "sent"
            except BaseException:
                exc_info = sys.exc_info()
                raise
            finally:
                guard_cm.__exit__(*exc_info)

        effective_launch_guard = _guarded_dispatch

    watcher: threading.Thread | None = None
    if check_running is not None:
        watcher = threading.Thread(target=_watch_running, name=watcher_name, daemon=True)
        watcher.start()

    stream_kwargs: dict[str, object] = {"timeout": stream_timeout}
    if on_event is not None:
        stream_kwargs["on_event"] = on_event
    if idle_timeout is not None:
        stream_kwargs["idle_timeout"] = idle_timeout
    if effective_launch_guard is not None:
        stream_kwargs["launch_guard"] = effective_launch_guard
    if is_real_client:
        if connect_timeout is not None:
            stream_kwargs["connect_timeout"] = connect_timeout
        if check_running is not None:
            stream_kwargs["cancel_event"] = cancel_event

    prompt_result: dict[str, object] | None = None
    stream_exc: BaseException | None = None
    try:
        prompt_stream_fn = getattr(client, "prompt_stream")
        prompt_result = prompt_stream_fn(stream_params, **stream_kwargs)
    except BaseException as exc:  # noqa: BLE001
        stream_exc = exc
    finally:
        stream_done.set()
        stop_watch.set()
        if watcher is not None:
            watcher.join(timeout=max(2.0, abort_retry_timeout + 1.0))

    if abort_error:
        cause = abort_error[0]
        if isinstance(cause, OarHostError) and cause.code == "oar_abort_unconfirmed":
            raise cause
        raise OarHostError(
            "oar_abort_unconfirmed",
            f"OAR could not confirm cancellation of turn '{allocated_turn_id}': {cause}",
            failure_kind="transport_lost",
        ) from cause
    if admission_error:
        if stream_exc is not None and stream_exc is not admission_error[0]:
            raise admission_error[0] from stream_exc
        raise admission_error[0]
    if stream_exc is not None:
        raise stream_exc
    if check_running is not None:
        check_running()
    assert prompt_result is not None
    return prompt_result


_DEFAULT_CLIENT_LOCK = threading.Lock()
_DEFAULT_CLIENT: OarSessionClient | None = None


def default_oar_client() -> OarSessionClient:
    """Return the process-wide persistent Keep-Alive OAR client."""
    ensure_oar_execution_engine()
    global _DEFAULT_CLIENT
    with _DEFAULT_CLIENT_LOCK:
        if _DEFAULT_CLIENT is None:
            _DEFAULT_CLIENT = OarSessionClient()
        return _DEFAULT_CLIENT


def collect_oar_runtime_readiness() -> dict[str, object]:
    """Non-throwing readiness summary for ``loopx doctor`` and diagnostics."""
    probe = probe_node()
    return oar_runtime_readiness(node_ready=probe.ready, node_status=probe.status, version=probe.version)


def oar_runtime_readiness(*, node_ready: bool, node_status: str, version: str | None) -> dict[str, object]:
    """Use the caller's Node observation so doctor only probes the runtime once."""
    oar_version, dependency_error = _oar_dependency()
    legacy_error = legacy_execution_engine_env_error()
    ready = node_ready and dependency_error is None and legacy_error is None
    result: dict[str, object] = {
        "schema_version": "loopx_oar_readiness_v0",
        "ready": ready,
        "engine_selected": True,
        "node_status": node_status,
        "detected_node_version": version,
        "minimum_node_version": MINIMUM_NODE_VERSION_TEXT,
        "oar_package_installed": oar_version is not None,
        "oar_version": oar_version,
        "process_containment": (
            "windows_job_object" if os.name == "nt" else "posix_process_group"
        ),
    }
    if dependency_error is not None:
        result["oar_dependency_error"] = dependency_error
    if legacy_error is not None:
        result["legacy_engine_error"] = legacy_error
    return result
