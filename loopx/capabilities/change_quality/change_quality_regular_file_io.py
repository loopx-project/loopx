"""Fail-closed regular-file I/O helpers for change-quality qualification."""

from __future__ import annotations

import json
import os
import stat
import tempfile
from pathlib import Path
from typing import Any, BinaryIO

DEFAULT_MAX_FILE_BYTES = 16 * 1024 * 1024
_READ_CHUNK_BYTES = 64 * 1024


def path_exists_or_symlink(path: Path) -> bool:
    """Return True if *path* exists as any filesystem entry, including dangling symlinks."""
    try:
        path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    return True


def lstat_regular_file(
    path: Path,
    *,
    allow_missing: bool = False,
    reject_hardlinks: bool = False,
    raise_on_invalid: bool = True,
) -> os.stat_result | None:
    """Return ``lstat`` metadata if *path* is a regular file (not a symlink or special file)."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        if allow_missing:
            return None
        if not raise_on_invalid:
            return None
        raise
    except NotADirectoryError:
        if allow_missing or not raise_on_invalid:
            return None
        raise
    except OSError:
        if not raise_on_invalid:
            return None
        raise

    if stat.S_ISLNK(info.st_mode):
        if not raise_on_invalid:
            return None
        raise ValueError(f"refusing symlink path: {path}")
    if not stat.S_ISREG(info.st_mode):
        if not raise_on_invalid:
            return None
        raise ValueError(f"refusing non-regular file path: {path}")
    if reject_hardlinks and info.st_nlink > 1:
        if not raise_on_invalid:
            return None
        raise ValueError(f"refusing hardlinked file path: {path}")
    return info


def reject_symlink_or_non_regular_if_exists(
    path: Path,
    *,
    reject_hardlinks: bool = False,
) -> None:
    """Fail closed if *path* already exists as a symlink, non-regular file, or disallowed hardlink."""
    lstat_regular_file(
        path,
        allow_missing=True,
        reject_hardlinks=reject_hardlinks,
        raise_on_invalid=True,
    )


def open_regular_binary_read(
    path: Path,
    *,
    reject_hardlinks: bool = False,
) -> BinaryIO:
    """Open *path* for binary reading without following symlinks or blocking on FIFOs."""
    lstat_info = lstat_regular_file(
        path,
        allow_missing=False,
        reject_hardlinks=reject_hardlinks,
        raise_on_invalid=True,
    )
    assert lstat_info is not None

    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
    )
    fd = os.open(path, flags)
    try:
        fstat_info = os.fstat(fd)
        if not stat.S_ISREG(fstat_info.st_mode):
            raise ValueError(f"refusing non-regular file path: {path}")
        if (
            fstat_info.st_dev != lstat_info.st_dev
            or fstat_info.st_ino != lstat_info.st_ino
        ):
            raise ValueError(f"file identity changed during open: {path}")
        if reject_hardlinks and fstat_info.st_nlink > 1:
            raise ValueError(f"refusing hardlinked file path: {path}")
    except BaseException:
        os.close(fd)
        raise
    return os.fdopen(fd, "rb")


def read_regular_bytes(
    path: Path,
    *,
    max_bytes: int | None = DEFAULT_MAX_FILE_BYTES,
    reject_hardlinks: bool = False,
) -> bytes:
    """Read bounded bytes from a regular file, rejecting symlinks, FIFOs, and oversize inputs."""
    chunks: list[bytes] = []
    total = 0
    with open_regular_binary_read(path, reject_hardlinks=reject_hardlinks) as handle:
        while True:
            if max_bytes is None:
                chunk = handle.read(_READ_CHUNK_BYTES)
            else:
                remaining = (max_bytes + 1) - total
                chunk = handle.read(min(_READ_CHUNK_BYTES, remaining))
            if not chunk:
                break
            total += len(chunk)
            if max_bytes is not None and total > max_bytes:
                raise ValueError(
                    f"file exceeds maximum allowed size ({max_bytes} bytes): {path}"
                )
            chunks.append(chunk)
    return b"".join(chunks)


def read_regular_text(
    path: Path,
    *,
    max_bytes: int | None = DEFAULT_MAX_FILE_BYTES,
    reject_hardlinks: bool = False,
    encoding: str = "utf-8",
) -> str:
    """Read bounded UTF-8 text from a regular file."""
    return read_regular_bytes(
        path,
        max_bytes=max_bytes,
        reject_hardlinks=reject_hardlinks,
    ).decode(encoding)


def read_regular_json(
    path: Path,
    *,
    max_bytes: int | None = DEFAULT_MAX_FILE_BYTES,
    reject_hardlinks: bool = False,
) -> Any:
    """Read and parse bounded JSON from a regular file."""
    return json.loads(
        read_regular_text(
            path,
            max_bytes=max_bytes,
            reject_hardlinks=reject_hardlinks,
        )
    )


def _fsync_directory(directory: Path) -> None:
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    try:
        dir_fd = os.open(directory, dir_flags)
    except OSError:
        return
    try:
        os.fsync(dir_fd)
    except OSError:
        return
    finally:
        os.close(dir_fd)


def atomic_write_regular_bytes(
    path: Path,
    payload: bytes,
    *,
    mode: int = 0o600,
    reject_existing_symlink: bool = True,
    reject_existing_hardlinks: bool = True,
    fsync_directory: bool = True,
) -> None:
    """Atomically write *payload* to *path* with restrictive permissions and fsync."""
    if reject_existing_symlink:
        reject_symlink_or_non_regular_if_exists(
            path,
            reject_hardlinks=reject_existing_hardlinks,
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    temporary_path = Path(temporary)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(descriptor, mode)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        if reject_existing_symlink:
            reject_symlink_or_non_regular_if_exists(
                path,
                reject_hardlinks=reject_existing_hardlinks,
            )
        os.replace(temporary_path, path)
        if fsync_directory:
            _fsync_directory(path.parent)
    finally:
        temporary_path.unlink(missing_ok=True)
