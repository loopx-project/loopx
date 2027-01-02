"""Fail-closed regular-file I/O helpers for control-plane Todo modules."""

from __future__ import annotations

import errno
import io
import json
import os
import stat
from pathlib import Path
from typing import Any

DEFAULT_TODO_STATE_MAX_BYTES = 16 * 1024 * 1024
DEFAULT_TODO_JSON_MAX_BYTES = 2 * 1024 * 1024

_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_O_BINARY = getattr(os, "O_BINARY", 0)
_ESTALE = getattr(errno, "ESTALE", errno.EINVAL)
_REPARSE_POINT_FLAG = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)


def _is_symlink_or_reparse_point(entry: os.stat_result) -> bool:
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
    if _is_symlink_or_reparse_point(entry):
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
        if _is_symlink_or_reparse_point(after):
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
    max_bytes: int = DEFAULT_TODO_STATE_MAX_BYTES,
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
    max_bytes: int = DEFAULT_TODO_STATE_MAX_BYTES,
    encoding: str = "utf-8",
    require_single_link: bool = False,
) -> str:
    """Read bounded UTF-8 text from a verified regular file preserving line endings."""
    return read_regular_bytes(
        path,
        max_bytes=max_bytes,
        require_single_link=require_single_link,
    ).decode(encoding)


def read_regular_json_object(
    path: Path,
    *,
    max_bytes: int = DEFAULT_TODO_JSON_MAX_BYTES,
    require_single_link: bool = False,
) -> dict[str, Any]:
    """Read and decode a bounded JSON object from a verified regular file."""
    raw = read_regular_text(
        path,
        max_bytes=max_bytes,
        require_single_link=require_single_link,
    )
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError("JSON root must be an object")
    return payload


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
        if _is_symlink_or_reparse_point(existing):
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
        if _is_symlink_or_reparse_point(entry):
            raise OSError(errno.ELOOP, "refusing to write symlink", str(path))
        if (opened.st_dev, opened.st_ino) != (entry.st_dev, entry.st_ino):
            raise OSError(_ESTALE, "file identity changed while opening", str(path))
        return os.fdopen(fd, "wb")
    except BaseException:
        os.close(fd)
        raise


__all__ = [
    "DEFAULT_TODO_JSON_MAX_BYTES",
    "DEFAULT_TODO_STATE_MAX_BYTES",
    "open_exclusive_regular_write",
    "open_regular_binary_read",
    "read_regular_bytes",
    "read_regular_json_object",
    "read_regular_text",
]
