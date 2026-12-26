"""Fail-closed regular-file I/O helpers for LoopX host modules."""

from __future__ import annotations

import errno
import io
import json
import os
import stat
import tempfile
from pathlib import Path
from typing import Any

DEFAULT_HOST_FILE_MAX_BYTES = 16 * 1024 * 1024

_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_O_BINARY = getattr(os, "O_BINARY", 0)
_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_ESTALE = getattr(errno, "ESTALE", errno.EINVAL)
_REPARSE_POINT_FLAG = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)


def is_symlink_or_reparse_point(entry: os.stat_result) -> bool:
    if stat.S_ISLNK(entry.st_mode):
        return True
    file_attributes = getattr(entry, "st_file_attributes", 0)
    return bool(_REPARSE_POINT_FLAG and (file_attributes & _REPARSE_POINT_FLAG))


def open_regular_binary_read(
    path: Path,
    *,
    require_single_link: bool = False,
) -> io.BufferedReader:
    """Open a regular file read-only without following symlinks or blocking on FIFOs."""
    entry = os.lstat(path)
    if is_symlink_or_reparse_point(entry):
        raise OSError(errno.ELOOP, "refusing to read symlink", str(path))
    if not stat.S_ISREG(entry.st_mode):
        raise OSError(errno.EINVAL, "refusing to read non-regular file", str(path))
    if require_single_link and entry.st_nlink > 1:
        raise OSError(errno.EMLINK, "refusing to read hard-linked file", str(path))

    fd = os.open(path, os.O_RDONLY | _O_NOFOLLOW | _O_NONBLOCK | _O_BINARY)
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode):
            raise OSError(errno.EINVAL, "refusing to read non-regular file", str(path))
        if require_single_link and opened.st_nlink > 1:
            raise OSError(errno.EMLINK, "refusing to read hard-linked file", str(path))
        after = os.lstat(path)
        if is_symlink_or_reparse_point(after):
            raise OSError(errno.ELOOP, "refusing to read symlink", str(path))
        if (opened.st_dev, opened.st_ino) != (entry.st_dev, entry.st_ino) or (
            opened.st_dev,
            opened.st_ino,
        ) != (after.st_dev, after.st_ino):
            raise OSError(_ESTALE, "file identity changed while opening", str(path))
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def read_regular_bytes(
    path: Path,
    *,
    max_bytes: int = DEFAULT_HOST_FILE_MAX_BYTES,
    require_single_link: bool = False,
) -> bytes:
    """Read bounded bytes from a verified regular file."""
    if max_bytes < 0:
        raise ValueError("max_bytes must be non-negative")
    with open_regular_binary_read(path, require_single_link=require_single_link) as stream:
        opened = os.fstat(stream.fileno())
        if opened.st_size > max_bytes:
            raise OSError(
                errno.EFBIG,
                f"file exceeds maximum size of {max_bytes} bytes",
                str(path),
            )
        data = stream.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise OSError(
            errno.EFBIG,
            f"file exceeds maximum size of {max_bytes} bytes",
            str(path),
        )
    return data


def read_regular_text(
    path: Path,
    *,
    max_bytes: int = DEFAULT_HOST_FILE_MAX_BYTES,
    encoding: str = "utf-8",
    require_single_link: bool = False,
) -> str:
    """Read bounded UTF-8 text from a verified regular file."""
    return read_regular_bytes(
        path,
        max_bytes=max_bytes,
        require_single_link=require_single_link,
    ).decode(encoding)


def read_regular_json(
    path: Path,
    *,
    max_bytes: int = DEFAULT_HOST_FILE_MAX_BYTES,
    require_single_link: bool = False,
) -> Any:
    """Read and parse bounded JSON from a verified regular file."""
    return json.loads(
        read_regular_text(
            path,
            max_bytes=max_bytes,
            require_single_link=require_single_link,
        )
    )


def open_exclusive_regular_write(
    path: Path,
    *,
    mode: int = 0o600,
) -> io.BufferedWriter:
    """Atomically create a new single-link regular file without following symlinks."""
    try:
        existing = os.lstat(path)
    except FileNotFoundError:
        existing = None
    if existing is not None:
        if is_symlink_or_reparse_point(existing):
            raise OSError(errno.ELOOP, "refusing to write symlink", str(path))
        raise FileExistsError(errno.EEXIST, "file already exists", str(path))

    fd = os.open(
        path,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW | _O_BINARY,
        mode,
    )
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode):
            raise OSError(errno.EINVAL, "created target is not a regular file", str(path))
        if opened.st_nlink != 1:
            raise OSError(errno.EMLINK, "refusing to write hard-linked file", str(path))
        entry = os.lstat(path)
        if is_symlink_or_reparse_point(entry):
            raise OSError(errno.ELOOP, "refusing to write symlink", str(path))
        if (opened.st_dev, opened.st_ino) != (entry.st_dev, entry.st_ino):
            raise OSError(_ESTALE, "file identity changed while opening", str(path))
        return os.fdopen(fd, "wb")
    except BaseException:
        os.close(fd)
        raise


def atomic_write_regular_bytes(
    path: Path,
    data: bytes,
    *,
    mode: int | None = None,
    default_mode: int = 0o600,
    preserve_existing_mode: bool = False,
    reject_existing_symlink: bool = True,
    fsync_directory: bool = True,
) -> None:
    """Atomically replace a regular file via mkstemp + fchmod-before-write + fsync."""
    existing_mode: int | None = None
    try:
        existing = os.lstat(path)
    except FileNotFoundError:
        existing = None
    if existing is not None:
        if reject_existing_symlink and is_symlink_or_reparse_point(existing):
            raise OSError(errno.ELOOP, "refusing to replace symlink target", str(path))
        if preserve_existing_mode and stat.S_ISREG(existing.st_mode):
            existing_mode = stat.S_IMODE(existing.st_mode)

    target_mode = mode if mode is not None else (
        existing_mode if existing_mode is not None else default_mode
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=path.parent,
    )
    temporary = Path(temporary_name)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(descriptor, target_mode)
        with os.fdopen(descriptor, "wb") as handle:
            if not hasattr(os, "fchmod"):
                os.chmod(temporary, target_mode)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        if fsync_directory and os.name == "posix":
            directory_fd = os.open(path.parent, os.O_RDONLY | _O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        temporary.unlink(missing_ok=True)


__all__ = [
    "DEFAULT_HOST_FILE_MAX_BYTES",
    "atomic_write_regular_bytes",
    "is_symlink_or_reparse_point",
    "open_exclusive_regular_write",
    "open_regular_binary_read",
    "read_regular_bytes",
    "read_regular_json",
    "read_regular_text",
]
