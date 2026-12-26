"""Fail-closed regular-file and SQLite path I/O helpers for collaboration stores.

Centralizes symlink, hard-link, FIFO/device, TOCTOU, and bounded-size guards for
`loopx/control_plane/collaboration/*` without introducing cross-module imports
from unrelated subsystems.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path
import sqlite3
import stat

from ..runtime.file_paths import windows_extended_path

DEFAULT_COLLABORATION_MAX_BYTES = 16 * 1024 * 1024
MANAGER_CONTEXT_RECORD_MAX_BYTES = 128_000
SESSION_METADATA_MAX_BYTES = 2 * 1024 * 1024
_READ_CHUNK_BYTES = 64 * 1024
_REPARSE_POINT_ATTR = 0x400
_SQLITE_SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")


def _is_reparse_or_symlink(info: os.stat_result) -> bool:
    return bool(
        stat.S_ISLNK(info.st_mode)
        or (getattr(info, "st_file_attributes", 0) & _REPARSE_POINT_ATTR)
    )


def _strip_windows_prefix(raw: str) -> str:
    if raw.startswith("\\\\?\\UNC\\"):
        return "\\\\" + raw[8:]
    if raw.startswith("\\\\?\\"):
        return raw[4:]
    return raw


def _lexical_relative_parts(path: Path, anchor: Path) -> tuple[str, ...] | None:
    """Compute lexical path components from ``anchor`` to ``path`` without resolving symlinks."""
    raw_path = os.path.normpath(_strip_windows_prefix(os.path.abspath(os.fspath(path))))
    raw_anchor = os.path.normpath(_strip_windows_prefix(os.path.abspath(os.fspath(anchor))))
    if os.name == "nt":
        cmp_path = raw_path.lower()
        cmp_anchor = raw_anchor.lower()
    else:
        cmp_path = raw_path
        cmp_anchor = raw_anchor
    if cmp_path == cmp_anchor:
        return ()
    prefix = cmp_anchor if cmp_anchor.endswith(os.sep) else cmp_anchor + os.sep
    if not cmp_path.startswith(prefix):
        return None
    rel = raw_path[len(prefix):]
    return tuple(part for part in rel.split(os.sep) if part)


def reject_symlink_components(
    path: Path,
    *,
    anchor: Path | None = None,
    label: str = "collaboration path",
    require_directory_leaf: bool = False,
) -> None:
    """Reject symlink/reparse components from ``anchor`` (exclusive) down to ``path``."""
    if anchor is None:
        win_path = windows_extended_path(path)
        try:
            info = os.lstat(win_path)
        except FileNotFoundError:
            return
        if _is_reparse_or_symlink(info):
            raise OSError(errno.ELOOP, f"{label} must not be a symbolic link", str(path))
        if require_directory_leaf and not stat.S_ISDIR(info.st_mode):
            raise OSError(errno.ENOTDIR, f"{label} must be a regular directory", str(path))
        return

    parts = _lexical_relative_parts(path, anchor)
    if parts is None:
        reject_symlink_components(
            path,
            anchor=None,
            label=label,
            require_directory_leaf=require_directory_leaf,
        )
        return

    current = Path(_strip_windows_prefix(os.path.abspath(os.fspath(anchor))))
    last_index = len(parts) - 1
    for index, part in enumerate(parts):
        current = current / part
        win_current = windows_extended_path(current)
        try:
            info = os.lstat(win_current)
        except FileNotFoundError:
            return
        if _is_reparse_or_symlink(info):
            raise OSError(errno.ELOOP, f"{label} must not traverse a symbolic link", str(current))
        is_last = index == last_index
        if (not is_last or require_directory_leaf) and not stat.S_ISDIR(info.st_mode):
            raise OSError(errno.ENOTDIR, f"{label} must be a regular directory", str(current))


def assert_regular_directory(
    path: Path,
    *,
    allow_missing: bool = False,
    anchor: Path | None = None,
    label: str = "collaboration directory",
) -> bool:
    """Verify ``path`` is an existing regular directory (never a symlink/reparse point)."""
    if anchor is not None:
        reject_symlink_components(path, anchor=anchor, label=label, require_directory_leaf=True)
    win_path = windows_extended_path(path)
    try:
        info = os.lstat(win_path)
    except FileNotFoundError:
        if allow_missing:
            return False
        raise
    if _is_reparse_or_symlink(info):
        raise OSError(errno.ELOOP, f"{label} must not be a symbolic link", str(path))
    if not stat.S_ISDIR(info.st_mode):
        raise OSError(errno.ENOTDIR, f"{label} must be a regular directory", str(path))
    return True


def assert_regular_write_target(
    path: Path,
    *,
    anchor: Path | None = None,
    label: str = "collaboration file",
) -> None:
    """Fail closed before mutating or replacing ``path`` if unsafe."""
    if anchor is not None:
        reject_symlink_components(path.parent, anchor=anchor, label=label, require_directory_leaf=True)
    win_path = windows_extended_path(path)
    try:
        info = os.lstat(win_path)
    except FileNotFoundError:
        return
    if _is_reparse_or_symlink(info):
        raise OSError(errno.ELOOP, f"{label} must not be a symbolic link", str(path))
    if not stat.S_ISREG(info.st_mode):
        raise OSError(errno.EINVAL, f"{label} must be a regular file", str(path))
    if info.st_nlink != 1:
        raise OSError(errno.EMLINK, f"{label} must not be hard-linked", str(path))


def read_regular_file_bytes(
    path: Path,
    *,
    max_bytes: int = DEFAULT_COLLABORATION_MAX_BYTES,
    label: str = "collaboration file",
    anchor: Path | None = None,
    too_large_error: str | None = None,
) -> bytes:
    """Open and read a regular single-link file with O_NOFOLLOW, O_NONBLOCK, and a hard size cap."""
    if max_bytes < 0:
        raise ValueError("max_bytes must be non-negative")
    if anchor is not None:
        reject_symlink_components(path.parent, anchor=anchor, label=label, require_directory_leaf=True)

    win_path = windows_extended_path(path)
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
    )
    try:
        fd = os.open(win_path, flags)
    except FileNotFoundError:
        raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), str(path)) from None

    try:
        opened = os.fstat(fd)
        entry = os.lstat(win_path)
        if _is_reparse_or_symlink(entry):
            raise OSError(errno.ELOOP, f"{label} must not be a symbolic link", str(path))
        if not stat.S_ISREG(opened.st_mode):
            raise OSError(errno.EINVAL, f"{label} must be a regular file", str(path))
        if (entry.st_dev, entry.st_ino) != (opened.st_dev, opened.st_ino):
            raise OSError(errno.ELOOP, f"{label} changed while it was opened", str(path))
        if opened.st_nlink != 1 or entry.st_nlink != 1:
            raise OSError(errno.EMLINK, f"{label} must not be hard-linked", str(path))
        if opened.st_size > max_bytes:
            raise ValueError(too_large_error or f"{label} exceeds maximum size of {max_bytes} bytes")

        chunks: list[bytes] = []
        total = 0
        while True:
            remaining = (max_bytes - total) + 1
            chunk = os.read(fd, min(_READ_CHUNK_BYTES, remaining))
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ValueError(too_large_error or f"{label} exceeds maximum size of {max_bytes} bytes")
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def read_regular_file_text(
    path: Path,
    *,
    max_bytes: int = DEFAULT_COLLABORATION_MAX_BYTES,
    label: str = "collaboration file",
    anchor: Path | None = None,
    too_large_error: str | None = None,
) -> str:
    """Read a regular single-link UTF-8 file with fail-closed symlink/hard-link/size checks."""
    return read_regular_file_bytes(
        path,
        max_bytes=max_bytes,
        label=label,
        anchor=anchor,
        too_large_error=too_large_error,
    ).decode("utf-8")


def _assert_regular_single_link_file(path: Path, *, label: str) -> os.stat_result:
    win_path = windows_extended_path(path)
    info = os.lstat(win_path)
    if _is_reparse_or_symlink(info):
        raise OSError(errno.ELOOP, f"{label} must not be a symbolic link", str(path))
    if not stat.S_ISREG(info.st_mode):
        raise OSError(errno.EINVAL, f"{label} must be a regular file", str(path))
    if info.st_nlink != 1:
        raise OSError(errno.EMLINK, f"{label} must not be hard-linked", str(path))
    return info


def assert_regular_sqlite_sidecars(db_path: Path, *, label: str = "peer mailbox database") -> None:
    """Verify any existing SQLite -wal/-shm/-journal sidecars are regular single-link files."""
    for suffix in _SQLITE_SIDECAR_SUFFIXES:
        sidecar = Path(f"{os.fspath(db_path)}{suffix}")
        try:
            _assert_regular_single_link_file(sidecar, label=f"{label} sidecar")
        except FileNotFoundError:
            continue


def assert_regular_sqlite_database_and_sidecars(
    db_path: Path,
    *,
    anchor: Path | None = None,
    label: str = "peer mailbox database",
) -> os.stat_result:
    """Verify SQLite backing file and sidecars before opening a connection."""
    if anchor is not None:
        reject_symlink_components(db_path.parent, anchor=anchor, label=label, require_directory_leaf=True)
    db_stat = _assert_regular_single_link_file(db_path, label=label)
    assert_regular_sqlite_sidecars(db_path, label=label)
    return db_stat


def verify_opened_sqlite_database(
    db: sqlite3.Connection,
    db_path: Path,
    pre_open: os.stat_result,
    *,
    label: str = "peer mailbox database",
) -> None:
    """Cross-check the opened SQLite main backing file against pre-open (dev, ino) and sidecars."""
    post_open = _assert_regular_single_link_file(db_path, label=label)
    if (post_open.st_dev, post_open.st_ino) != (pre_open.st_dev, pre_open.st_ino):
        raise OSError(errno.ELOOP, f"{label} changed while it was opened", str(db_path))
    rows = db.execute("PRAGMA database_list").fetchall()
    main_file = next((row[2] for row in rows if len(row) >= 3 and row[1] == "main"), "")
    if isinstance(main_file, str) and main_file:
        actual = _assert_regular_single_link_file(Path(main_file), label=label)
        if (actual.st_dev, actual.st_ino) != (pre_open.st_dev, pre_open.st_ino):
            raise OSError(errno.ELOOP, f"{label} resolved to a different file", str(db_path))
    assert_regular_sqlite_sidecars(db_path, label=label)


def tighten_private_regular_file_mode(path: Path, *, mode: int = 0o600, label: str = "collaboration file") -> None:
    """Restrict POSIX permissions on a regular single-link file without following symlinks."""
    if os.name == "nt":
        return
    win_path = windows_extended_path(path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(win_path, flags)
    try:
        opened = os.fstat(fd)
        entry = os.lstat(win_path)
        if _is_reparse_or_symlink(entry):
            raise OSError(errno.ELOOP, f"{label} must not be a symbolic link", str(path))
        if not stat.S_ISREG(opened.st_mode):
            raise OSError(errno.EINVAL, f"{label} must be a regular file", str(path))
        if (entry.st_dev, entry.st_ino) != (opened.st_dev, opened.st_ino):
            raise OSError(errno.ELOOP, f"{label} changed while tightening permissions", str(path))
        if opened.st_nlink != 1 or entry.st_nlink != 1:
            raise OSError(errno.EMLINK, f"{label} must not be hard-linked", str(path))
        if stat.S_IMODE(opened.st_mode) != mode:
            os.fchmod(fd, mode)
    finally:
        os.close(fd)


def initialize_private_regular_json_file(
    path: Path,
    *,
    root: Path,
    write_initial: object,
    label: str = "collaboration file",
) -> None:
    """Validate an existing regular single-link JSON file or create it privately without following symlinks."""
    try:
        os.lstat(windows_extended_path(path))
    except FileNotFoundError:
        if callable(write_initial):
            write_initial()
    assert_regular_write_target(path, anchor=root, label=label)
    tighten_private_regular_file_mode(path, mode=0o600, label=label)


def assert_unlinked_action_store_root(raw_root: Path) -> Path:
    """Reject symlinked action-store root (and `chat/actions` parent) before resolving."""
    if raw_root.name == "actions" and raw_root.parent.name == "chat":
        reject_symlink_components(
            raw_root,
            anchor=raw_root.parent.parent,
            label="typed Chat action directory",
            require_directory_leaf=True,
        )
    else:
        reject_symlink_components(
            raw_root,
            label="typed Chat action directory",
            require_directory_leaf=True,
        )
    return raw_root.resolve()


def tighten_private_sqlite_modes(db_path: Path, *, label: str = "peer mailbox database") -> None:
    """Restrict POSIX permissions on a SQLite database and any present sidecars without following symlinks."""
    if os.name == "nt":
        return
    tighten_private_regular_file_mode(db_path, mode=0o600, label=label)
    for suffix in _SQLITE_SIDECAR_SUFFIXES:
        sidecar = Path(f"{os.fspath(db_path)}{suffix}")
        try:
            tighten_private_regular_file_mode(sidecar, mode=0o600, label=f"{label} sidecar")
        except FileNotFoundError:
            continue
