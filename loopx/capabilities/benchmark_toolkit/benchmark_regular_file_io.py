"""Fail-closed regular-file I/O helpers for benchmark-toolkit modules.

Stdlib-only helpers rejecting symlinks, FIFOs, device nodes, directories,
optional multi-link hard links, and TOCTOU swaps using ``lstat`` +
``O_NOFOLLOW`` + ``O_NONBLOCK`` + ``fstat``/``lstat`` ``(st_dev, st_ino)``
verification. POSIX-only flags and ``os.fchmod`` are accessed defensively via
``getattr`` / ``hasattr`` for cross-platform portability.
"""

from __future__ import annotations

from collections.abc import Callable
import errno
import io
import json
import os
from pathlib import Path
import stat
import tempfile
from typing import Any, TextIO


def _fsync_directory(directory: Path) -> None:
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    try:
        dir_fd = os.open(directory, flags)
    except OSError:
        return
    try:
        os.fsync(dir_fd)
    except OSError:
        return
    finally:
        os.close(dir_fd)


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    written = 0
    total = len(data)
    while written < total:
        chunk = os.write(fd, view[written:])
        if chunk <= 0:
            raise OSError(errno.EIO, "Short write while writing regular file")
        written += chunk


def reject_symlink_or_non_regular_if_exists(
    path: Path,
    *,
    reject_hardlinks: bool = False,
) -> os.stat_result | None:
    """Validate an existing path with ``lstat``; return ``None`` if absent."""
    try:
        entry = os.lstat(path)
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(entry.st_mode):
        raise OSError(errno.ELOOP, "Refusing to access symbolic link", str(path))
    if not stat.S_ISREG(entry.st_mode):
        raise OSError(errno.EINVAL, "Path is not a regular file", str(path))
    if reject_hardlinks and entry.st_nlink > 1:
        raise OSError(errno.EMLINK, "Refusing to access hard-linked file", str(path))
    return entry


def open_regular_binary_read(
    path: Path,
    *,
    reject_hardlinks: bool = True,
) -> io.BufferedReader:
    """Open an existing regular file for binary reading without following symlinks."""
    entry = os.lstat(path)
    if stat.S_ISLNK(entry.st_mode):
        raise OSError(errno.ELOOP, "Refusing to read symbolic link", str(path))
    if not stat.S_ISREG(entry.st_mode):
        raise OSError(errno.EINVAL, "Path is not a regular file", str(path))
    if reject_hardlinks and entry.st_nlink > 1:
        raise OSError(errno.EMLINK, "Refusing to read hard-linked file", str(path))

    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
    )
    fd = os.open(path, flags)
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode):
            raise OSError(errno.EINVAL, "Opened descriptor is not a regular file", str(path))
        if reject_hardlinks and opened.st_nlink > 1:
            raise OSError(errno.EMLINK, "Refusing to read hard-linked file", str(path))
        if (entry.st_dev, entry.st_ino) != (opened.st_dev, opened.st_ino):
            raise OSError(errno.ELOOP, "Path changed while opening regular file", str(path))
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def open_regular_text_read(
    path: Path,
    *,
    encoding: str = "utf-8",
    errors: str = "strict",
    reject_hardlinks: bool = True,
) -> TextIO:
    """Open an existing regular file for text reading without following symlinks."""
    raw = open_regular_binary_read(path, reject_hardlinks=reject_hardlinks)
    try:
        return io.TextIOWrapper(raw, encoding=encoding, errors=errors)
    except BaseException:
        raw.close()
        raise


def read_regular_bytes(
    path: Path,
    *,
    max_bytes: int | None = None,
    reject_hardlinks: bool = True,
) -> bytes:
    """Read bytes from an existing regular file with optional upper size bound."""
    with open_regular_binary_read(path, reject_hardlinks=reject_hardlinks) as handle:
        if max_bytes is not None:
            opened = os.fstat(handle.fileno())
            if opened.st_size > max_bytes:
                raise OSError(
                    errno.EFBIG,
                    f"Regular file exceeds maximum size ({max_bytes} bytes)",
                    str(path),
                )
            data = handle.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise OSError(
                    errno.EFBIG,
                    f"Regular file exceeds maximum size ({max_bytes} bytes)",
                    str(path),
                )
            return data
        return handle.read()


def read_regular_text(
    path: Path,
    *,
    encoding: str = "utf-8",
    errors: str = "strict",
    max_bytes: int | None = None,
    reject_hardlinks: bool = True,
) -> str:
    """Read decoded text from an existing regular file."""
    return read_regular_bytes(
        path,
        max_bytes=max_bytes,
        reject_hardlinks=reject_hardlinks,
    ).decode(encoding, errors=errors)


def read_regular_json(
    path: Path,
    *,
    encoding: str = "utf-8",
    max_bytes: int | None = None,
    reject_hardlinks: bool = True,
) -> Any:
    """Read and parse JSON from an existing regular file."""
    return json.loads(
        read_regular_text(
            path,
            encoding=encoding,
            max_bytes=max_bytes,
            reject_hardlinks=reject_hardlinks,
        )
    )


def open_exclusive_regular_write(path: Path, *, mode: int = 0o600) -> int:
    """Exclusively create a new regular file without following symlinks."""
    flags = (
        os.O_CREAT
        | os.O_EXCL
        | os.O_WRONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
    )
    fd = os.open(path, flags, mode)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, mode)
        return fd
    except BaseException:
        os.close(fd)
        raise


def open_regular_text_write_truncate(
    path: Path,
    *,
    encoding: str = "utf-8",
    mode: int = 0o600,
    reject_hardlinks: bool = False,
) -> TextIO:
    """Open or create a regular file for truncated text writing without following symlinks."""
    path.parent.mkdir(parents=True, exist_ok=True)
    reject_symlink_or_non_regular_if_exists(path, reject_hardlinks=reject_hardlinks)
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_TRUNC
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
    )
    fd = os.open(path, flags, mode)
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode):
            raise OSError(errno.EINVAL, "Opened descriptor is not a regular file", str(path))
        if reject_hardlinks and opened.st_nlink > 1:
            raise OSError(errno.EMLINK, "Refusing to write hard-linked file", str(path))
        entry = os.lstat(path)
        if stat.S_ISLNK(entry.st_mode):
            raise OSError(errno.ELOOP, "Refusing to write symbolic link", str(path))
        if (entry.st_dev, entry.st_ino) != (opened.st_dev, opened.st_ino):
            raise OSError(errno.ELOOP, "Path changed while opening file for write", str(path))
        if hasattr(os, "fchmod"):
            os.fchmod(fd, mode)
        return os.fdopen(fd, "w", encoding=encoding)
    except BaseException:
        os.close(fd)
        raise


def atomic_write_regular_bytes(
    path: Path,
    data: bytes,
    *,
    mode: int = 0o600,
    reject_existing_symlink: bool = True,
    reject_existing_hardlinks: bool = False,
    fsync_directory: bool = True,
    replace_fn: Callable[[Path, Path], None] | None = None,
) -> None:
    """Atomically write bytes to ``path`` with unique temp file and mode applied before write."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if reject_existing_symlink:
        reject_symlink_or_non_regular_if_exists(
            path,
            reject_hardlinks=reject_existing_hardlinks,
        )

    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    temporary_path = Path(temporary_name)
    closed = False
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, mode)
        _write_all(fd, data)
        os.fsync(fd)
        os.close(fd)
        closed = True
        if reject_existing_symlink:
            reject_symlink_or_non_regular_if_exists(
                path,
                reject_hardlinks=reject_existing_hardlinks,
            )
        if replace_fn is not None:
            replace_fn(temporary_path, path)
        else:
            os.replace(temporary_path, path)
    except BaseException:
        if not closed:
            os.close(fd)
        temporary_path.unlink(missing_ok=True)
        raise

    if fsync_directory:
        _fsync_directory(path.parent)
