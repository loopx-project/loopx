from __future__ import annotations

from collections import deque
from collections.abc import Callable, Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
import errno
from functools import lru_cache
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import importlib
from typing import Any, Iterator, TextIO
from uuid import uuid4

from .control_plane.runtime.file_paths import windows_extended_path
from .control_plane.runtime.startup_timing import turn_cost

try:  # pragma: no cover - exercised on POSIX hosts in integration smokes.
    fcntl: Any = importlib.import_module("fcntl")
except ImportError:  # pragma: no cover
    fcntl = None

try:  # pragma: no cover - imported only on Windows hosts.
    msvcrt: Any = importlib.import_module("msvcrt")
except ImportError:  # pragma: no cover
    msvcrt = None


def write_bytes_atomic(
    path: Path,
    payload: bytes,
    *,
    mode: int | None = None,
    preserve_mode: bool = False,
    directory_mode: int | None = None,
    fsync_directory: bool = False,
    replace_retry_seconds: float = 0,
) -> None:
    """Replace one file with `payload` through a same-directory temp file.

    Kernel-owned owner of the temp-file/fsync/rename dance. Callers keep their
    own serialization, so on-disk bytes do not change; this only owns the temp
    file, the resulting file mode, the fsync policy and the atomic rename. The
    previous implementation existed in more than ten copies across the package.

    `mode=None` leaves the `mkstemp` mode (0600 narrowed by the process umask)
    untouched; an explicit `mode` is applied with chmod. `preserve_mode` keeps
    an existing destination's mode and wins over both.
    """
    destination = windows_extended_path(Path(path).expanduser())
    destination.parent.mkdir(parents=True, exist_ok=True, mode=directory_mode or 0o777)
    if preserve_mode and destination.exists():
        mode = destination.stat().st_mode & 0o777
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{destination.name}.",
        suffix=".tmp",
        dir=destination.parent,
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        if mode is not None:
            os.chmod(temporary, mode)
        deadline = time.monotonic() + replace_retry_seconds
        while True:
            try:
                os.replace(temporary, destination)
                break
            except OSError as error:
                remaining = deadline - time.monotonic()
                if (os.name != "nt" or getattr(error, "winerror", None) != 5
                        or remaining <= 0):
                    raise
                time.sleep(min(0.05, remaining))
        if fsync_directory and os.name == "posix":
            directory_fd = os.open(
                destination.parent,
                os.O_RDONLY | getattr(os, "O_DIRECTORY", 0),
            )
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        temporary.unlink(missing_ok=True)


def write_json_atomic(
    path: Path,
    payload: Mapping[str, Any],
    *,
    mode: int | None = None,
    preserve_mode: bool = False,
    directory_mode: int | None = None,
    fsync_directory: bool = False,
    replace_retry_seconds: float = 0,
    indent: int | None = 2,
    sort_keys: bool = False,
    separators: tuple[str, str] | None = None,
) -> None:
    """Serialize `payload` as UTF-8 JSON and write it atomically.

    Serialization stays a caller choice so each writer keeps byte-identical
    output: `indent=2` reproduces the pretty form, `indent=None` with
    `separators=(",", ":")` the compact form, and `sort_keys` the ordered
    form. A single trailing newline matches the existing private-state writers.
    """
    text = json.dumps(
        dict(payload),
        ensure_ascii=False,
        indent=indent if separators is None else None,
        sort_keys=sort_keys,
        separators=separators,
    )
    write_bytes_atomic(
        path,
        (text + "\n").encode("utf-8"),
        mode=mode,
        preserve_mode=preserve_mode,
        directory_mode=directory_mode,
        fsync_directory=fsync_directory,
        replace_retry_seconds=replace_retry_seconds,
    )


def _prepare_windows_lock(lock_file: TextIO) -> None:
    lock_file.seek(0, 2)
    if lock_file.tell() == 0:
        lock_file.write("0")
        lock_file.flush()
    lock_file.seek(0)


def _try_acquire_kernel_lock(lock_file: TextIO, *, shared: bool = False) -> bool:
    if fcntl is not None:
        try:
            mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
            fcntl.flock(lock_file.fileno(), mode | fcntl.LOCK_NB)
        except OSError as exc:
            if not _lock_is_busy(exc):
                raise
            return False
        return True
    if msvcrt is None:
        raise RuntimeError("no supported file-lock backend is available")

    _prepare_windows_lock(lock_file)
    try:
        msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError as exc:
        if not _lock_is_busy(exc):
            raise
        return False
    return True


def _release_kernel_lock(lock_file: TextIO) -> None:
    if fcntl is not None:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
    elif msvcrt is not None:
        lock_file.seek(0)
        msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)


LOCK_ACQUIRE_TIMEOUT_ERROR_CODE = "lock_acquire_timeout"
LOCK_HOLDER_SCHEMA_VERSION = "file_lock_holder_v0"
LOCK_INCIDENT_SCHEMA_VERSION = "file_lock_incident_v0"
_SAFE_LABEL_PATTERN = re.compile(r"[^A-Za-z0-9._:@-]+")


class LockAcquisitionPolicy(str, Enum):
    MUTATION = "mutation"
    MONITOR = "monitor"
    SINGLE_FLIGHT = "single_flight"


@dataclass(frozen=True, slots=True)
class LockPolicy:
    timeout_seconds: float
    poll_interval_seconds: float
    retry_mode: str


LOCK_POLICIES = {
    LockAcquisitionPolicy.MUTATION: LockPolicy(
        timeout_seconds=5.0,
        poll_interval_seconds=0.05,
        retry_mode="manual_after_holder_inspection",
    ),
    LockAcquisitionPolicy.MONITOR: LockPolicy(
        timeout_seconds=1.0,
        poll_interval_seconds=0.10,
        retry_mode="next_scheduled_poll_after_holder_inspection",
    ),
    LockAcquisitionPolicy.SINGLE_FLIGHT: LockPolicy(
        timeout_seconds=0.0,
        poll_interval_seconds=0.0,
        retry_mode="skip_duplicate_attempt",
    ),
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _safe_label(value: object, *, fallback: str) -> str:
    compact = _SAFE_LABEL_PATTERN.sub("_", str(value or "").strip()).strip("._-")
    return compact[:128] or fallback


def _policy(value: LockAcquisitionPolicy | str) -> LockAcquisitionPolicy:
    if isinstance(value, LockAcquisitionPolicy):
        return value
    return LockAcquisitionPolicy(str(value))


def _lock_path(path: Path) -> Path:
    return windows_extended_path(path.with_name(f"{path.name}.lock"))


def _open_lock_descriptor(path: Path, *, flags: int) -> int:
    no_follow = getattr(os, "O_NOFOLLOW", 0)
    if not no_follow and path.is_symlink():
        raise OSError(errno.ELOOP, "lock path must not be a symlink", str(path))
    descriptor = os.open(path, flags | no_follow, 0o600)
    try:
        descriptor_stat = os.fstat(descriptor)
        path_stat = os.lstat(path)
        if (
            not stat.S_ISREG(descriptor_stat.st_mode)
            or stat.S_ISLNK(path_stat.st_mode)
            or descriptor_stat.st_dev != path_stat.st_dev
            or descriptor_stat.st_ino != path_stat.st_ino
            or getattr(descriptor_stat, "st_nlink", 1) != 1
        ):
            raise OSError(errno.EINVAL, "lock path must be a regular file", str(path))
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def lock_holder_path(path: Path) -> Path:
    lock_path = _lock_path(path)
    if os.name == "nt":
        # Not ``*.json``: the sidecar persists beside state files, and state
        # directory scans must not read lock metadata as a state record.
        return lock_path.with_name(f"{lock_path.name}.holder")
    return lock_path


def _legacy_lock_holder_path(lock_path: Path) -> Path:
    return lock_path.with_name(f"{lock_path.name}.holder.json")


def lock_holder_paths(path: Path) -> tuple[Path, ...]:
    """Every holder record name, current first.

    Older Windows releases wrote ``*.lock.holder.json``. Readers still accept
    it because an older process may hold the lock during an upgrade; a newer
    holder removes it while it owns the kernel lock.
    """

    current = lock_holder_path(path)
    if os.name != "nt":
        return (current,)
    return (current, _legacy_lock_holder_path(_lock_path(path)))


def lock_incident_path(path: Path) -> Path:
    lock_path = _lock_path(path)
    return lock_path.with_name(f"{lock_path.name}.incidents.jsonl")


def _lock_id(path: Path) -> str:
    address = str(path.expanduser().resolve(strict=False))
    if os.name == "nt":
        # The address syntax must not create a second diagnostic lock identity.
        if address.startswith("\\\\?\\UNC\\"):
            address = "\\\\" + address[8:]
        elif address.startswith("\\\\?\\"):
            address = address[4:]
    return hashlib.sha256(address.encode("utf-8")).hexdigest()[:16]


def _identity(
    *,
    agent_id: str | None,
    operation: str | None,
    policy: LockAcquisitionPolicy,
) -> dict[str, object]:
    record: dict[str, object] = {
        "pid": os.getpid(),
        # A pid is only meaningful on the machine that wrote this record. Two
        # hosts sharing one runtime root can both read the holder, so the record
        # names its own machine and a reader never has to guess which host a pid
        # belongs to. The name is a sanitized label, not a path or a secret.
        "host": lock_holder_host_label(),
        "agent_id": _safe_label(
            agent_id or os.environ.get("LOOPX_AGENT_ID"),
            fallback="unknown",
        ),
        "operation": _safe_label(operation or policy.value, fallback=policy.value),
    }
    machine_id = lock_holder_machine_id()
    if machine_id is not None:
        record["machine_id"] = machine_id
    return record


def _holder_record(
    path: Path,
    *,
    agent_id: str | None,
    operation: str | None,
    policy: LockAcquisitionPolicy,
) -> dict[str, object]:
    return {
        "schema_version": LOCK_HOLDER_SCHEMA_VERSION,
        "lock_id": _lock_id(path),
        "policy": policy.value,
        **_identity(agent_id=agent_id, operation=operation, policy=policy),
        "acquired_at": _utc_now_iso(),
    }


def _write_holder_record(lock_file: TextIO, record: dict[str, object]) -> None:
    lock_file.seek(0)
    lock_file.truncate()
    json.dump(record, lock_file, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    lock_file.write("\n")
    lock_file.flush()
    os.fsync(lock_file.fileno())


def _write_holder_sidecar(holder_path: Path, record: dict[str, object]) -> None:
    holder_path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{holder_path.name}.",
        suffix=".tmp",
        dir=holder_path.parent,
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as holder_file:
            json.dump(
                record,
                holder_file,
                ensure_ascii=True,
                sort_keys=True,
                separators=(",", ":"),
            )
            holder_file.write("\n")
            holder_file.flush()
            os.fsync(holder_file.fileno())
        # A Windows reader may briefly deny DELETE sharing. Keep the old
        # complete diagnostic until atomic replacement succeeds; persistent
        # access denial still propagates within this bounded IO window.
        deadline = time.monotonic() + 0.5
        while True:
            try:
                os.replace(temporary_path, holder_path)
                break
            except OSError as error:
                remaining = deadline - time.monotonic()
                if (os.name != "nt" or getattr(error, "winerror", None) != 5
                        or remaining <= 0):
                    raise
                time.sleep(min(0.05, remaining))
    finally:
        temporary_path.unlink(missing_ok=True)


def _persist_holder_record(
    lock_file: TextIO,
    *,
    lock_path: Path,
    holder_path: Path,
    record: dict[str, object],
) -> None:
    if holder_path == lock_path:
        _write_holder_record(lock_file, record)
        return
    _write_holder_sidecar(holder_path, record)
    try:
        # Only a kernel-lock owner writes either name, so removing the legacy
        # record here cannot race its writer. A failure leaves it for the next
        # holder; readers prefer the most recently acquired record.
        _legacy_lock_holder_path(lock_path).unlink(missing_ok=True)
    except OSError:
        pass


def _mark_released(
    lock_file: TextIO,
    *,
    lock_path: Path,
    holder_path: Path,
    record: dict[str, object],
) -> None:
    released = {**record, "released_at": _utc_now_iso()}
    try:
        _persist_holder_record(
            lock_file,
            lock_path=lock_path,
            holder_path=holder_path,
            record=released,
        )
    except OSError:
        # Releasing the kernel lock is more important than refreshing advisory
        # metadata; a future holder overwrites the complete record.
        pass


_HOLDER_RECORD_FIELDS = frozenset(
    {
        "schema_version",
        "lock_id",
        "policy",
        "host",
        "machine_id",
        "pid",
        "agent_id",
        "operation",
        "acquired_at",
        "released_at",
    }
)


def _filter_holder_record(payload: object) -> dict[str, object]:
    if not isinstance(payload, dict):
        return {}
    return {key: payload[key] for key in _HOLDER_RECORD_FIELDS if key in payload}


def _read_latest_holder_record(path: Path) -> tuple[dict[str, object], bool]:
    """Return the most recently acquired holder record and whether any present
    record was unreadable. ``({}, False)`` means no record exists."""

    records: list[dict[str, object]] = []
    unreadable = False
    for holder_path in lock_holder_paths(path):
        try:
            text = holder_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            continue
        except (OSError, UnicodeDecodeError):
            unreadable = True
            continue
        try:
            record = _filter_holder_record(json.loads(text))
        except ValueError:
            record = {}
        if record:
            records.append(record)
        else:
            unreadable = True
    if not records:
        return {}, unreadable
    return max(records, key=lambda record: str(record.get("acquired_at") or "")), unreadable


def lock_holder_host_label() -> str:
    """The machine label a holder record carries; readers compare against it."""

    return _safe_label(socket.gethostname(), fallback="unknown")


@lru_cache(maxsize=1)
def lock_holder_machine_id() -> str | None:
    """Return a stable opaque machine identifier digest across DHCP hostname shifts."""

    raw_id = ""
    if sys.platform == "darwin":
        try:
            completed = subprocess.run(
                ["ioreg", "-rd1", "-c", "IOPlatformExpertDevice"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=2,
            )
            if completed.returncode == 0:
                match = re.search(r'"IOPlatformUUID"\s*=\s*"([^"]+)"', completed.stdout or "")
                if match:
                    raw_id = match.group(1).strip()
        except (OSError, subprocess.SubprocessError):
            raw_id = ""
    elif os.name == "nt":
        try:
            winreg = importlib.import_module("winreg")
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SOFTWARE\Microsoft\Cryptography",
            ) as key:
                value, _ = winreg.QueryValueEx(key, "MachineGuid")
                if isinstance(value, str):
                    raw_id = value.strip()
        except OSError:
            raw_id = ""
    else:
        for candidate in (Path("/etc/machine-id"), Path("/var/lib/dbus/machine-id")):
            try:
                text = candidate.read_text(encoding="utf-8", errors="ignore").strip()
            except OSError:
                continue
            if text:
                raw_id = text
                break
    if not raw_id:
        return None
    return hashlib.sha256(f"loopx-lock-machine-v1:{raw_id}".encode("utf-8")).hexdigest()[:24]


def lock_holder_matches_local_machine(record: Mapping[str, object]) -> bool:
    """Return whether a holder record was written by this local machine.

    Prefer the opaque ``machine_id`` digest when recorded so macOS DHCP
    hostname changes across reboots do not misclassify local crashed locks as
    ``foreign_host``. Legacy records without ``machine_id`` keep fail-closed
    hostname comparison.
    """

    record_mid = record.get("machine_id")
    if isinstance(record_mid, str) and record_mid:
        local_mid = lock_holder_machine_id()
        return bool(local_mid and record_mid == local_mid)
    return record.get("host") == lock_holder_host_label()


# Liveness of a lock's last holder, read from its record alone. The kernel lock
# is never probed: a probe would hold the lock for an instant, and a real
# single-flight acquisition racing that instant would be refused for nothing.
LOCK_HOLDER_LIVE = "live"
LOCK_HOLDER_RELEASED = "released"
LOCK_HOLDER_DEAD = "dead"
LOCK_HOLDER_FOREIGN_HOST = "foreign_host"
LOCK_HOLDER_UNREADABLE = "unreadable"
LOCK_HOLDER_ABSENT = "absent"
LOCK_HOLDER_LIVENESS_STATES = (
    LOCK_HOLDER_LIVE,
    LOCK_HOLDER_RELEASED,
    LOCK_HOLDER_DEAD,
    LOCK_HOLDER_FOREIGN_HOST,
    LOCK_HOLDER_UNREADABLE,
    LOCK_HOLDER_ABSENT,
)


def lock_holder_liveness(path: Path) -> tuple[str, dict[str, object]]:
    """Classify the last holder of one lock without touching the kernel lock.

    Returns the liveness state and the filtered holder record. ``released``
    means the holder wrote ``released_at`` on a clean exit; ``dead`` means the
    record names this machine and the pid is gone, which is what a crashed or
    killed holder leaves behind; ``foreign_host`` means the pid cannot be
    checked from here; ``unreadable`` means a lock file exists but carries no
    parseable record, for example mid-acquisition. Only ``live`` is evidence of
    a running holder, and even that is pid liveness, not the kernel lock: a
    reused pid can keep a crashed holder looking alive until the next holder
    overwrites the record.
    """

    record, unreadable = _read_latest_holder_record(path)
    if not record:
        return (LOCK_HOLDER_UNREADABLE if unreadable else LOCK_HOLDER_ABSENT), {}
    released_at = record.get("released_at")
    if isinstance(released_at, str) and released_at:
        return LOCK_HOLDER_RELEASED, record
    if not lock_holder_matches_local_machine(record):
        return LOCK_HOLDER_FOREIGN_HOST, record
    pid = record.get("pid")
    if isinstance(pid, bool) or not isinstance(pid, int):
        return LOCK_HOLDER_UNREADABLE, record
    return (LOCK_HOLDER_LIVE if process_is_alive(pid) else LOCK_HOLDER_DEAD), record


def _operator_action(
    holder: dict[str, object], *, retry_mode: str, kernel_fence: bool
) -> dict[str, object]:
    fence = "kernel lock" if kernel_fence else "mutation marker"
    return {
        "required": True,
        "action": "inspect_lock_holder",
        # The pid is only meaningful on this host: naming it stops an operator
        # from hunting for a process id that cannot exist on another machine.
        "holder_host": holder.get("host"),
        "holder_pid": holder.get("pid"),
        "retry_mode": retry_mode,
        "steps": [
            "Inspect the recorded holder host, PID and operation on that host.",
            "Confirm the process still holds the lock and is stalled before terminating it.",
            "Retry according to retry_mode after the holder exits.",
            "Do not delete the lock file; the kernel lock is authoritative.",
        ] if holder else [
            f"The {fence} was busy at the deadline; current holder unknown.",
            "Check for overlapping operations and retry according to retry_mode after contention clears.",
            "Do not delete the lock files.",
        ],
    }


def _append_incident(path: Path, record: dict[str, object]) -> bool:
    incident_path = lock_incident_path(path)
    incident_path.parent.mkdir(parents=True, exist_ok=True)
    encoded = (
        json.dumps(record, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
        + "\n"
    ).encode("utf-8")
    try:
        descriptor = _open_lock_descriptor(
            incident_path,
            flags=os.O_APPEND | os.O_CREAT | os.O_WRONLY,
        )
        try:
            os.write(descriptor, encoded)
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    except OSError:
        return False
    return True


class LockAcquireTimeoutError(TimeoutError):
    code = LOCK_ACQUIRE_TIMEOUT_ERROR_CODE

    def __init__(
        self,
        *,
        incident: dict[str, object],
        incident_recorded: bool,
        incident_channel: str,
    ) -> None:
        self.incident = incident
        self.incident_recorded = incident_recorded
        self.incident_channel = incident_channel
        raw_holder = incident.get("holder")
        holder: dict[str, object] = raw_holder if isinstance(raw_holder, dict) else {}
        detail = (
            f"recorded holder pid {holder['pid']}" if holder.get("pid")
            else "lock busy, current holder unknown"
        )
        super().__init__(f"file lock acquisition timed out ({detail})")

    def waited_for(self, operation: str) -> bool:
        """Identify the caller that timed out, independent of holder diagnostics."""
        waiter = self.incident.get("waiter")
        return isinstance(waiter, Mapping) and waiter.get("operation") == operation

    def to_payload(self) -> dict[str, object]:
        return {
            "error_code": self.code,
            "lock_timeout": self.incident,
            "incident_recorded": self.incident_recorded,
            "incident_channel": self.incident_channel,
            "operator_action": self.incident["operator_action"],
        }


def lock_timeout_error_fields(error: BaseException) -> dict[str, object]:
    if isinstance(error, LockAcquireTimeoutError):
        return error.to_payload()
    return {}


def _timeout_error(
    path: Path,
    *,
    kernel_fence: bool,
    policy: LockAcquisitionPolicy,
    timeout_seconds: float,
    waited_seconds: float,
    started_at: str,
    agent_id: str | None,
    operation: str | None,
) -> LockAcquireTimeoutError:
    state, last_holder = lock_holder_liveness(path)
    lock_id = _lock_id(path)
    holder: dict[str, object] = {}
    if kernel_fence and state == LOCK_HOLDER_LIVE and last_holder.get("lock_id") == lock_id:
        # A marker can belong to a reader that preserves the kernel record, or
        # to a contender still waiting for the kernel lock. Neither binds the
        # recorded PID to the fence we are waiting on.
        try:
            _effect_mutation_lock_path(path).lstat()
        except FileNotFoundError:
            holder = last_holder
        except OSError:
            pass
    waiter = {
        **_identity(agent_id=agent_id, operation=operation, policy=policy),
        "started_at": started_at,
        "timeout_seconds": round(timeout_seconds, 3),
        "waited_seconds": round(waited_seconds, 3),
    }
    action = _operator_action(holder, retry_mode=LOCK_POLICIES[policy].retry_mode, kernel_fence=kernel_fence)
    incident: dict[str, object] = {
        "schema_version": LOCK_INCIDENT_SCHEMA_VERSION,
        "error_code": LOCK_ACQUIRE_TIMEOUT_ERROR_CODE,
        "recorded_at": _utc_now_iso(),
        "lock_id": lock_id,
        "policy": policy.value,
        "holder": holder,
        "waiter": waiter,
        "operator_action": action,
    }
    if last_holder and not holder:
        incident["last_kernel_holder"] = last_holder
    recorded = _append_incident(path, incident)
    return LockAcquireTimeoutError(
        incident=incident,
        incident_recorded=recorded,
        incident_channel=lock_incident_path(path).name,
    )


def _lock_is_busy(error: OSError) -> bool:
    return isinstance(error, BlockingIOError) or error.errno in {
        errno.EACCES,
        errno.EAGAIN,
    }


@contextmanager
def exclusive_file_lock(
    path: Path,
    *,
    policy: LockAcquisitionPolicy | str = LockAcquisitionPolicy.MUTATION,
    timeout_seconds: float | None = None,
    poll_interval_seconds: float | None = None,
    agent_id: str | None = None,
    operation: str | None = None,
    continue_wait: Callable[[], bool] | None = None,
) -> Iterator[Path]:
    """Wait in finite intervals. Only a first-lock caller can opt into continued waiting."""

    selected_policy = _policy(policy)
    defaults = LOCK_POLICIES[selected_policy]
    timeout = defaults.timeout_seconds if timeout_seconds is None else max(0.0, timeout_seconds)
    poll_interval = (
        defaults.poll_interval_seconds
        if poll_interval_seconds is None
        else max(0.001, poll_interval_seconds)
    )
    lock_path = _lock_path(path)
    holder_path = lock_holder_path(path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = _open_lock_descriptor(
        lock_path,
        flags=os.O_CREAT | os.O_RDWR,
    )
    with os.fdopen(descriptor, "r+", encoding="utf-8") as lock_file:
        started = time.monotonic()
        started_at = _utc_now_iso()
        deadline = started + timeout
        while not _try_acquire_kernel_lock(lock_file):
            now = time.monotonic()
            if now >= deadline:
                if timeout_seconds is None and timeout > 0 and continue_wait and continue_wait():
                    if deadline == started + timeout:
                        logging.getLogger(__name__).info("Lock still busy for %s after %.1fs", operation, now - started)
                    deadline = time.monotonic() + timeout
                    continue
                raise _timeout_error(
                    path,
                    kernel_fence=True,
                    policy=selected_policy,
                    timeout_seconds=timeout,
                    waited_seconds=now - started,
                    started_at=started_at,
                    agent_id=agent_id,
                    operation=operation,
                ) from None
            with turn_cost("kernel_lock_poll"):
                time.sleep(min(poll_interval, max(0.0, deadline - now)))
        record = _holder_record(
            path,
            agent_id=agent_id,
            operation=operation,
            policy=selected_policy,
        )
        try:
            _persist_holder_record(
                lock_file,
                lock_path=lock_path,
                holder_path=holder_path,
                record=record,
            )
            yield lock_path
        finally:
            _mark_released(
                lock_file,
                lock_path=lock_path,
                holder_path=holder_path,
                record=record,
            )
            _release_kernel_lock(lock_file)


@contextmanager
def try_shared_file_lock(path: Path) -> Iterator[Path | None]:
    """Shared POSIX reader or conservative exclusive Windows fallback."""
    target = _lock_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor = _open_lock_descriptor(target, flags=os.O_CREAT | os.O_RDWR)
    with os.fdopen(descriptor, "r+", encoding="utf-8") as stream:
        if not _try_acquire_kernel_lock(stream, shared=True):
            yield None
            return
        try:
            yield target
        finally:
            _release_kernel_lock(stream)


@contextmanager
def try_exclusive_file_lock(
    path: Path,
    *,
    agent_id: str | None = None,
    operation: str | None = None,
    preserve_holder: bool = False,
) -> Iterator[Path | None]:
    """Try once to hold a sibling lock file for single-flight work.

    ``None`` means another process already owns the lock. Non-executing
    recovery can take the fence without overwriting the prior holder record.
    """
    with _try_exclusive_lock(
        path, agent_id=agent_id, operation=operation, preserve_holder=preserve_holder,
    ) as held:
        yield None if held is None else held[0]


@contextmanager
def try_posix_child_retained_file_lock(
    path: Path, *, operation: str,
) -> Iterator[int | None]:
    """Yield the POSIX lock descriptor for explicit inheritance by a supervisor.

    Only closing all copies releases the flock. The descriptor is not generally
    inheritable; pass it only to the child that owns this operation's cleanup.
    """
    if fcntl is None:
        raise RuntimeError("child-retained file locks require POSIX flock")
    with _try_exclusive_lock(path, operation=operation, release_by_close=True) as held:
        yield None if held is None else held[1]


@contextmanager
def _try_exclusive_lock(
    path: Path,
    *,
    agent_id: str | None = None,
    operation: str | None = None,
    preserve_holder: bool = False,
    release_by_close: bool = False,
) -> Iterator[tuple[Path, int] | None]:
    lock_path = _lock_path(path)
    holder_path = lock_holder_path(path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = _open_lock_descriptor(
        lock_path,
        flags=os.O_CREAT | os.O_RDWR,
    )
    with os.fdopen(descriptor, "r+", encoding="utf-8") as lock_file:
        if not _try_acquire_kernel_lock(lock_file):
            yield None
            return
        record = _holder_record(
            path,
            agent_id=agent_id,
            operation=operation,
            policy=LockAcquisitionPolicy.SINGLE_FLIGHT,
        )
        try:
            if not preserve_holder:
                _persist_holder_record(
                    lock_file,
                    lock_path=lock_path,
                    holder_path=holder_path,
                    record=record,
                )
            yield lock_path, lock_file.fileno()
        finally:
            if not preserve_holder:
                _mark_released(
                    lock_file,
                    lock_path=lock_path,
                    holder_path=holder_path,
                    record=record,
                )
            if not release_by_close:
                _release_kernel_lock(lock_file)


EFFECT_MUTATION_LOCK_SUFFIX = ".ts-effect.lock"
EFFECT_MUTATION_RECOVERY_SUFFIX = ".ts-recovery.sqlite"
EFFECT_MUTATION_INVALID_STALE_SECONDS = 10.0
EFFECT_MUTATION_TOKEN_MAX_LENGTH = 256
_EFFECT_MUTATION_INVALID_CLAIM_TOKEN = "__invalid_lock_reclaim__"
_COORD_BUSY = object()


def _effect_mutation_lock_path(path: Path) -> Path:
    return windows_extended_path(Path(f"{path}{EFFECT_MUTATION_LOCK_SUFFIX}"))


def _effect_mutation_coord_path(path: Path) -> Path:
    raw = str(path)
    if raw.endswith(EFFECT_MUTATION_LOCK_SUFFIX):
        raw = raw[: -len(EFFECT_MUTATION_LOCK_SUFFIX)]
    return windows_extended_path(Path(f"{raw}{EFFECT_MUTATION_RECOVERY_SUFFIX}"))


def _effect_claim_generation_scope(token: str) -> str:
    return f"claim:{hashlib.sha256(token.encode('utf-8')).hexdigest()}"


def _is_sqlite_busy_error(exc: sqlite3.Error) -> bool:
    code = getattr(exc, "sqlite_errorcode", None)
    return (isinstance(code, int) and (code & 0xFF) in (5, 6)) or any(w in str(exc).lower() for w in ("locked", "busy"))


def _read_gen(conn: sqlite3.Connection, scope: str) -> int:
    row = conn.execute("SELECT generation FROM lock_generations WHERE scope = ?", (scope,)).fetchone()
    return int(row[0]) if row is not None else 0


def _bump_gen(conn: sqlite3.Connection, scope: str) -> int:
    row = conn.execute(
        "INSERT INTO lock_generations(scope, generation) VALUES (?, 1) "
        "ON CONFLICT(scope) DO UPDATE SET generation = generation + 1 RETURNING generation",
        (scope,),
    ).fetchone()
    return int(row[0]) if row is not None else 1


def _with_effect_coordination_slot(
    path: Path, body: Callable[[sqlite3.Connection | None], Any],
    *, create_if_missing: bool = True, busy_timeout_ms: int = 0,
) -> Any:
    coord_path = _effect_mutation_coord_path(path)
    if not create_if_missing:
        try:
            os.lstat(coord_path)
        except FileNotFoundError:
            return body(None)
    else:
        try:
            os.close(os.open(coord_path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600))
        except FileExistsError:
            pass
    conn = sqlite3.connect(str(coord_path), timeout=0.0, isolation_level=None)
    in_txn = False
    try:
        conn.execute(f"PRAGMA busy_timeout = {max(0, int(busy_timeout_ms))}")
        try:
            conn.execute("PRAGMA synchronous = NORMAL")
            conn.execute("BEGIN EXCLUSIVE")
            in_txn = True
            conn.execute(
                "CREATE TABLE IF NOT EXISTS lock_generations "
                "(scope TEXT PRIMARY KEY, generation INTEGER NOT NULL CHECK (generation >= 0))"
            )
        except sqlite3.OperationalError as exc:
            if _is_sqlite_busy_error(exc):
                return _COORD_BUSY
            raise
        result = body(conn)
        conn.execute("COMMIT")
        in_txn = False
        return result
    except BaseException:
        if in_txn:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
        raise
    finally:
        conn.close()


def _may_complete_effect_publication(
    path: Path, descriptor: int, claim_scope: str | None = None,
) -> tuple[bool, int, int]:
    result = _with_effect_coordination_slot(
        path,
        lambda c: (_read_gen(c, "lock") if c else 0, _read_gen(c, claim_scope) if c and claim_scope else 0),
        create_if_missing=False,
    )
    if result is _COORD_BUSY:
        os.ftruncate(descriptor, 0)
        return (False, 0, 0)
    return (True, result[0], result[1])


def _cleanup_withdrawn_empty_effect_file(
    coord_target: Path, file_path: Path, identity: tuple[int, int, int, int] | None,
) -> None:
    if identity is None:
        return
    def _clean(_conn: sqlite3.Connection | None) -> None:
        try:
            info = file_path.stat()
            if info.st_size == 0 and _same_effect_file_identity(identity, _effect_file_identity_from_stat(info)):
                file_path.unlink(missing_ok=True)
        except OSError:
            pass
    try:
        _with_effect_coordination_slot(coord_target, _clean, create_if_missing=False, busy_timeout_ms=25)
    except (OSError, sqlite3.Error):
        pass


def _published_effect_mutation_lock_matches(
    path: Path, identity: tuple[int, int, int, int], owner_pid: int, token: str,
) -> bool:
    if not _same_effect_file_identity(identity, _effect_file_identity(path)):
        return False
    owner = _read_effect_mutation_owner(path)
    return (
        owner is not None and owner.get("pid") == owner_pid and owner.get("token") == token
        and _same_effect_file_identity(identity, _effect_file_identity(path))
    )


def _effect_mutation_claim_path(path: Path, token: str) -> Path:
    token_digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    return path.with_name(f"{path.name}.claim.{token_digest}")


def _effect_mutation_abandonment_path(path: Path, token: str) -> Path:
    token_digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    return path.with_name(f"{path.name}.abandoned.{token_digest}")


# A full volume can prevent both release and its abandonment notice. Retain
# only exact failed notices in the issuing process. Eviction fails closed.
_unpublished_abandonments: deque[tuple[Path, str, tuple[int, int, int, int]]] = deque(maxlen=128)


def _publish_effect_mutation_abandonment(
    path: Path, token: str, identity: tuple[int, int, int, int] | None,
) -> None:
    # The Python scope has ended, but a native writer can still have the
    # claim. Leave that claim authoritative and let a future acquirer try it.
    current = _effect_file_identity(path)
    if current is None or not _same_effect_file_identity(identity, current):
        return
    abandonment = _effect_mutation_abandonment_path(path, token)
    try:
        abandonment.touch(mode=0o600, exist_ok=False)
        if not _same_effect_file_identity(identity, _effect_file_identity(path)):
            abandonment.unlink(missing_ok=True)
    except OSError as exc:
        if exc.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)):
            _unpublished_abandonments.append((path, token, current))


def process_is_alive(pid: object) -> bool:
    """Probe a process without sending signals or console control events."""

    if isinstance(pid, bool) or not isinstance(pid, int) or not 0 < pid <= 0xFFFFFFFF:
        return False
    if os.name == "nt":
        # Windows signal 0 is CTRL_C_EVENT, not the side-effect-free POSIX
        # existence probe provided by kill(pid, 0).
        return _windows_process_is_alive(pid)
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, OverflowError):
        return False
    except PermissionError:
        return True
    except OSError as exc:
        return exc.errno == errno.EPERM
    return True


def _windows_process_is_alive(pid: int) -> bool:
    """Probe a Windows process without sending a console control event."""

    import ctypes
    from ctypes import wintypes

    synchronize = 0x00100000
    wait_timeout = 0x00000102
    error_access_denied = 5
    kernel32 = getattr(ctypes, "WinDLL")("kernel32", use_last_error=True)
    open_process = kernel32.OpenProcess
    open_process.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    open_process.restype = wintypes.HANDLE
    wait_for_single_object = kernel32.WaitForSingleObject
    wait_for_single_object.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    wait_for_single_object.restype = wintypes.DWORD
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = [wintypes.HANDLE]
    close_handle.restype = wintypes.BOOL

    handle = open_process(synchronize, False, pid)
    if not handle:
        return bool(getattr(ctypes, "get_last_error")() == error_access_denied)
    try:
        return bool(wait_for_single_object(handle, 0) == wait_timeout)
    finally:
        close_handle(handle)


def _effect_mutation_process_is_alive(pid: object) -> bool:
    return process_is_alive(pid)


def _read_effect_mutation_owner(path: Path) -> dict[str, object] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    pid = payload.get("pid")
    token = payload.get("token")
    if (
        isinstance(pid, bool)
        or not isinstance(pid, int)
        or pid <= 0
        or not isinstance(token, str)
        or not token
        or len(token) > EFFECT_MUTATION_TOKEN_MAX_LENGTH
        or not token.strip()
    ):
        return None
    return {"pid": pid, "token": token}


@dataclass(frozen=True)
class _EffectMutationClaim:
    path: Path
    identity: tuple[int, int, int, int]
    coord_target: Path
    token: str
    lock_generation: int = 0
    claim_generation: int = 0


def _effect_file_identity_from_stat(info: os.stat_result) -> tuple[int, int, int, int]:
    """Capture a replacement-resistant identity on POSIX and Windows."""

    return (
        int(getattr(info, "st_dev", 0)),
        int(getattr(info, "st_ino", 0)),
        int(getattr(info, "st_birthtime_ns", 0)),
        int(getattr(info, "st_ctime_ns", 0)),
    )


def _effect_file_identity_from_fd(descriptor: int) -> tuple[int, int, int, int]:
    return _effect_file_identity_from_stat(os.fstat(descriptor))


def _effect_file_identity(path: Path) -> tuple[int, int, int, int] | None:
    try:
        return _effect_file_identity_from_stat(path.stat())
    except OSError:
        return None


def _same_effect_file_identity(
    left: tuple[int, int, int, int] | None,
    right: tuple[int, int, int, int] | None,
) -> bool:
    if left is None or right is None:
        return False
    left_has_device_identity = left[:2] != (0, 0)
    right_has_device_identity = right[:2] != (0, 0)
    if left_has_device_identity != right_has_device_identity:
        return False
    if left_has_device_identity:
        if left[:2] != right[:2]:
            return False
        # A birth marker protects against rapid inode reuse when both stat
        # calls expose it. On POSIX/macOS it may be absent; in that case the
        # stable device/inode pair remains the best available identity and is
        # not invalidated by ordinary content writes (which change ctime).
        if left[2] or right[2]:
            return left[2] != 0 and right[2] != 0 and left[2] == right[2]
        return True
    # Without device/inode identity, prefer a birth marker, then creation time.
    # Two all-zero identities are ambiguous and must fail closed.
    if left[2] or right[2]:
        return left[2] != 0 and right[2] != 0 and left[2] == right[2]
    # Some Windows filesystems expose no device/inode or birth marker.  ctime
    # is the last available creation-like marker; two zero identities are not
    # safe to compare.
    return left[3] != 0 and right[3] != 0 and left[3] == right[3]


def _remove_created_effect_file(
    path: Path,
    identity: tuple[int, int, int, int] | None,
) -> None:
    if identity is None:
        return
    try:
        if _same_effect_file_identity(identity, _effect_file_identity(path)):
            path.unlink(missing_ok=True)
    except OSError:
        # The path was already retired or replaced; never remove an unknown file.
        pass


def _effect_mutation_claim_is_current(
    path: Path, claim: _EffectMutationClaim, conn: sqlite3.Connection | None,
) -> bool:
    if claim.path != _effect_mutation_claim_path(path, claim.token) or not _published_effect_mutation_lock_matches(
        claim.path, claim.identity, os.getpid(), claim.token,
    ):
        return False
    if conn is None:
        return claim.lock_generation == 0 and claim.claim_generation == 0
    return (
        _read_gen(conn, "lock") == claim.lock_generation
        and _read_gen(conn, _effect_claim_generation_scope(claim.token)) == claim.claim_generation
    )


def _remove_dead_effect_mutation_claim(coord_target: Path, path: Path, token: str) -> bool:
    scope = _effect_claim_generation_scope(token)
    def _retire(conn: sqlite3.Connection | None) -> bool:
        identity = _effect_file_identity(path)
        if identity is None:
            return False
        owner = _read_effect_mutation_owner(path)
        if owner is not None and _effect_mutation_process_is_alive(owner.get("pid")):
            return False
        if owner is None:
            try:
                if time.time() - path.stat().st_mtime < EFFECT_MUTATION_INVALID_STALE_SECONDS:
                    return False
            except OSError:
                return False
        if not _same_effect_file_identity(identity, _effect_file_identity(path)):
            return False
        if conn is not None:
            _bump_gen(conn, scope)
        _remove_created_effect_file(path, identity)
        return _effect_file_identity(path) is None
    return _with_effect_coordination_slot(coord_target, _retire, create_if_missing=True) is True


def _claim_effect_mutation_lock(path: Path, token: str) -> _EffectMutationClaim | None:
    if not token or len(token) > EFFECT_MUTATION_TOKEN_MAX_LENGTH or not token.strip():
        return None
    claim_path = _effect_mutation_claim_path(path, token)
    scope = _effect_claim_generation_scope(token)
    for _attempt in range(2):
        try:
            descriptor = os.open(claim_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            if not _remove_dead_effect_mutation_claim(path, claim_path, token):
                return None
            continue
        identity: tuple[int, int, int, int] | None = _effect_file_identity_from_fd(descriptor)
        published, lock_gen, claim_gen = False, 0, 0
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as claim_file:
                json.dump({"pid": os.getpid(), "token": token}, claim_file, separators=(",", ":"))
                claim_file.flush()
                os.fsync(claim_file.fileno())
                published, lock_gen, claim_gen = _may_complete_effect_publication(path, claim_file.fileno(), scope)
        except BaseException:
            _remove_created_effect_file(claim_path, identity)
            raise
        if not published:
            _cleanup_withdrawn_empty_effect_file(path, claim_path, identity)
            return None
        if identity is None or not _published_effect_mutation_lock_matches(claim_path, identity, os.getpid(), token):
            return None
        return _EffectMutationClaim(claim_path, identity, path, token, lock_gen, claim_gen)
    return None


def _release_effect_mutation_claim(claim: _EffectMutationClaim | Path, token: str | None = None) -> None:
    if isinstance(claim, _EffectMutationClaim):
        scope = _effect_claim_generation_scope(claim.token)
        def _remove(conn: sqlite3.Connection | None) -> None:
            if _same_effect_file_identity(claim.identity, _effect_file_identity(claim.path)):
                if conn is not None:
                    _bump_gen(conn, scope)
                claim.path.unlink(missing_ok=True)
        try:
            if _with_effect_coordination_slot(claim.coord_target, _remove, create_if_missing=False, busy_timeout_ms=100) is not _COORD_BUSY:
                return
        except (OSError, sqlite3.Error):
            pass
        _remove_created_effect_file(claim.path, claim.identity)
        return
    if not token:
        return
    identity = _effect_file_identity(claim)
    owner = _read_effect_mutation_owner(claim)
    if owner is None or owner.get("pid") != os.getpid() or owner.get("token") != token:
        return
    _remove_created_effect_file(claim, identity)


def _reclaim_stale_effect_mutation_lock(path: Path) -> bool:
    identity = _effect_file_identity(path)
    if identity is None:
        return False
    owner = _read_effect_mutation_owner(path)
    abandonment = _effect_mutation_abandonment_path(path, str(owner["token"])) if owner is not None else None
    try:
        abandoned = abandonment is not None and abandonment.is_file()
    except OSError:
        abandoned = False
    if not abandoned and owner is not None and owner["pid"] == os.getpid() and _unpublished_abandonments:
        abandoned = (path, str(owner["token"]), identity) in tuple(_unpublished_abandonments)
    if owner is not None and not abandoned and _effect_mutation_process_is_alive(owner.get("pid")):
        return False
    if owner is None:
        try:
            if time.time() - path.stat().st_mtime < EFFECT_MUTATION_INVALID_STALE_SECONDS:
                return False
        except OSError:
            return False
    claim = _claim_effect_mutation_lock(path, str(owner["token"]) if owner is not None else _EFFECT_MUTATION_INVALID_CLAIM_TOKEN)
    if claim is None:
        return False
    stale_path = path.with_name(f"{path.name}.stale.{uuid4()}")
    try:
        def _retire_lock(conn: sqlite3.Connection | None) -> bool:
            current = _read_effect_mutation_owner(path)
            if owner is not None and (current is None or current.get("token") != owner.get("token")):
                return False
            if current is not None and not abandoned and _effect_mutation_process_is_alive(current.get("pid")):
                return False
            if current is None:
                try:
                    if time.time() - path.stat().st_mtime < EFFECT_MUTATION_INVALID_STALE_SECONDS:
                        return False
                except OSError:
                    return False
            if not _same_effect_file_identity(identity, _effect_file_identity(path)) or not _effect_mutation_claim_is_current(path, claim, conn):
                return False
            if conn is not None:
                _bump_gen(conn, "lock")
            path.replace(stale_path)
            return True

        if _with_effect_coordination_slot(path, _retire_lock, create_if_missing=True) is not True:
            return False
    except FileNotFoundError:
        return False
    finally:
        _release_effect_mutation_claim(claim)
    stale_path.unlink(missing_ok=True)
    if abandoned and abandonment is not None:
        try:
            abandonment.unlink(missing_ok=True)
        except OSError:
            pass
    return True

def _release_effect_mutation_lock(path: Path, token: str, *, suppress_errors: bool = False) -> bool:
    claim: _EffectMutationClaim | None = None
    try:
        lock_identity = _effect_file_identity(path)
        if lock_identity is None:
            return False
        owner = _read_effect_mutation_owner(path)
        if owner is None or owner.get("token") != token:
            _release_effect_mutation_claim(_effect_mutation_claim_path(path, token), token)
            return False
        claim = _claim_effect_mutation_lock(path, token)
        if claim is None:
            return False
        active_claim = claim
        retired_path = path.with_name(f"{path.name}.released.{uuid4()}")
        retired_cleaned = False
        try:
            def _retire_owned(conn: sqlite3.Connection | None) -> bool:
                current = _read_effect_mutation_owner(path)
                if (
                    current is None or current.get("token") != token
                    or not _same_effect_file_identity(lock_identity, _effect_file_identity(path))
                    or not _effect_mutation_claim_is_current(path, active_claim, conn)
                ):
                    return False
                if conn is not None:
                    _bump_gen(conn, "lock")
                try:
                    path.replace(retired_path)
                except FileNotFoundError:
                    return False
                return True

            if _with_effect_coordination_slot(path, _retire_owned, create_if_missing=False, busy_timeout_ms=100) is not True:
                return False
            try:
                retired_path.unlink(missing_ok=True)
            except OSError:
                pass
            else:
                retired_cleaned = True
            return True
        finally:
            _release_effect_mutation_claim(claim)
            if not retired_cleaned:
                try:
                    retired_path.unlink(missing_ok=True)
                except OSError:
                    pass
    except (OSError, sqlite3.Error):
        if suppress_errors:
            return False
        raise
    finally:
        if claim is not None:
            _release_effect_mutation_claim(claim)


def release_cross_runtime_mutation_lock(path: Path, *, token: str) -> bool:
    """Safely abandon one token-owned TypeScript mutation lock.

    This recovery path is for a caller that still owns a long-lived lock but
    lost the managed-runtime response needed to close it. The token claim and
    file-identity checks make the operation race safely with an in-flight
    native closer: if that closer already owns the claim, this call returns
    ``False`` and leaves the lock untouched.
    """

    return _release_effect_mutation_lock(
        _effect_mutation_lock_path(path),
        token,
        suppress_errors=True,
    )


def cross_runtime_lock_witness(path: Path) -> dict[str, object]:
    """Internal handoff of a lock held by this process, never an Agent token.

    The native effect must claim and recheck it before using adapted facts.
    Its final save owns release; Python's later release is token-checked.
    """
    owner = _read_effect_mutation_owner(_effect_mutation_lock_path(path))
    if owner is None or owner.get("pid") != os.getpid():
        raise RuntimeError("checkpoint handoff requires the caller's held mutation lock")
    return {"target": str(path.resolve()), **owner}


class _MarkerBusy(Exception):
    """An expected miss during nonblocking acquisition."""


@contextmanager
def exclusive_mutation_file_lock(
    path: Path,
    *,
    policy: LockAcquisitionPolicy | str = LockAcquisitionPolicy.MUTATION,
    timeout_seconds: float | None = None,
    poll_interval_seconds: float | None = None,
    stale_probe_interval_seconds: float = 0.0,
    agent_id: str | None = None,
    operation: str | None = None,
    _probe: bool = False,
) -> Iterator[Path]:
    """Hold the existing TypeScript mutation marker and its token/claim protocol."""

    selected_policy = _policy(policy)
    defaults = LOCK_POLICIES[selected_policy]
    timeout = (
        defaults.timeout_seconds
        if timeout_seconds is None
        else max(0.0, timeout_seconds)
    )
    poll_interval = (
        defaults.poll_interval_seconds
        if poll_interval_seconds is None
        else max(0.001, poll_interval_seconds)
    )
    effect_lock_path = _effect_mutation_lock_path(path)
    effect_lock_path.parent.mkdir(parents=True, exist_ok=True)
    token = str(uuid4())
    started = time.monotonic()
    started_at = _utc_now_iso()
    deadline = started + timeout
    retried_reclaimed_lock = False
    contended = False
    next_stale_probe = started

    def _wait_or_timeout() -> None:
        now = time.monotonic()
        if now >= deadline:
            if _probe:
                raise _MarkerBusy from None
            raise _timeout_error(
                path, kernel_fence=False, policy=selected_policy, timeout_seconds=timeout,
                waited_seconds=now - started, started_at=started_at, agent_id=agent_id, operation=operation,
            ) from None
        with turn_cost("mutation_lock_poll"):
            time.sleep(min(poll_interval, max(0.0, deadline - now)))

    while True:
        try:
            descriptor = os.open(effect_lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except PermissionError:
            if not (contended and os.name == "nt") or time.monotonic() >= deadline:
                raise
            with turn_cost("mutation_lock_poll"):
                time.sleep(min(poll_interval, max(0.0, deadline - time.monotonic())))
            continue
        except FileExistsError:
            contended = True
            now = time.monotonic()
            if now >= min(next_stale_probe, deadline):
                next_stale_probe = now + stale_probe_interval_seconds
                if _reclaim_stale_effect_mutation_lock(effect_lock_path) and not retried_reclaimed_lock:
                    retried_reclaimed_lock = True
                    continue
            _wait_or_timeout()
            continue
        identity = _effect_file_identity_from_fd(descriptor)
        published = False
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as lock_file:
                json.dump({"pid": os.getpid(), "token": token}, lock_file, separators=(",", ":"))
                lock_file.flush()
                os.fsync(lock_file.fileno())
                published, _, _ = _may_complete_effect_publication(effect_lock_path, lock_file.fileno())
        except BaseException:
            _remove_created_effect_file(effect_lock_path, identity)
            raise
        if not published:
            _cleanup_withdrawn_empty_effect_file(effect_lock_path, effect_lock_path, identity)
        elif _published_effect_mutation_lock_matches(effect_lock_path, identity, os.getpid(), token):
            break
        else:
            _remove_created_effect_file(effect_lock_path, identity)
        _wait_or_timeout()

    try:
        yield effect_lock_path
    finally:
        # A transient cleanup error can strand the marker while its process is
        # still alive. Retry once for the marker this context created and let
        # the release operation recheck its token and claim before retiring it.
        released = _release_effect_mutation_lock(effect_lock_path, token, suppress_errors=True)
        if not released and _same_effect_file_identity(identity, _effect_file_identity(effect_lock_path)):
            released = _release_effect_mutation_lock(effect_lock_path, token, suppress_errors=True)
            if not released:
                _publish_effect_mutation_abandonment(effect_lock_path, token, identity)


@contextmanager
def try_execution_file_lock(
    path: Path, *, preserve_holder: bool = False, agent_id: str | None = None, operation: str | None = None,
) -> Iterator[Path | None]:
    """Take the TS execution marker before the kernel lock. Recovery preserves the executor record."""
    with ExitStack() as stack:
        try:
            stack.enter_context(exclusive_mutation_file_lock(
                path, policy=LockAcquisitionPolicy.SINGLE_FLIGHT, timeout_seconds=0,
                agent_id=agent_id, operation=operation, _probe=True,
            ))
            ownership = stack.enter_context(try_exclusive_file_lock(
                path, preserve_holder=preserve_holder, agent_id=agent_id, operation=operation,
            ))
        except (_MarkerBusy, LockAcquireTimeoutError):
            ownership = None
        if ownership is None:
            stack.close()
        yield ownership


@contextmanager
def exclusive_cross_runtime_file_lock(
    path: Path,
    *,
    policy: LockAcquisitionPolicy | str = LockAcquisitionPolicy.MUTATION,
    timeout_seconds: float | None = None,
    poll_interval_seconds: float | None = None,
    stale_probe_interval_seconds: float = 0.0,
    agent_id: str | None = None,
    operation: str | None = None,
    deadline: float | None = None,
) -> Iterator[Path]:
    """Source writers retain their existing order: mutation marker, then kernel."""
    def remaining() -> float | None:
        return timeout_seconds if deadline is None else max(0.0, deadline - time.monotonic())

    with exclusive_mutation_file_lock(
        path, policy=policy, timeout_seconds=remaining(),
        poll_interval_seconds=poll_interval_seconds, stale_probe_interval_seconds=stale_probe_interval_seconds,
        agent_id=agent_id, operation=operation,
    ):
        with exclusive_file_lock(
            path, policy=policy, timeout_seconds=remaining(),
            poll_interval_seconds=poll_interval_seconds, agent_id=agent_id, operation=operation,
        ) as lock_path:
            yield lock_path


@contextmanager
def exclusive_run_index_lock(
    path: Path, *, operation: str, pending_write: Callable[[], bool] | None = None,
) -> Iterator[Path]:
    """Goal indexes use kernel then marker, matching existing quota adapters.

    Native writers take only the marker, never the kernel lock. Python callers
    must enter here before any source lock; no index path may use the reverse
    order from exclusive_cross_runtime_file_lock. A native checkpoint effect
    claims the marker until append completes, including after caller exit.
    """
    def waiting_for_peer() -> bool:
        # Diagnostics can justify more waiting, never admission or takeover.
        # A parent may be synchronously waiting for this caller.
        state, record = lock_holder_liveness(path)
        pid = record.get("pid")
        if (state != LOCK_HOLDER_LIVE or record.get("lock_id") != _lock_id(path)
                or pid in (os.getpid(), os.getppid())):
            return False
        marker = _read_effect_mutation_owner(_effect_mutation_lock_path(path))
        return bool(marker and marker["pid"] == pid and pending_write and pending_write())

    with exclusive_file_lock(
        path, operation=operation, continue_wait=waiting_for_peer if pending_write else None,
    ) as lock_path:
        with exclusive_mutation_file_lock(path, operation=operation):
            yield lock_path
