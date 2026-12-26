"""Fail-closed regular-file I/O helpers local to control_plane.runtime."""

from __future__ import annotations

import errno
import io
import os
import stat
import uuid
from pathlib import Path
from typing import BinaryIO, cast


def _is_reparse_point(info: os.stat_result) -> bool:
    return bool(getattr(info, "st_file_attributes", 0) & 0x400)


def path_present(path: Path) -> bool:
    """Return True for any existing directory entry, including dangling symlinks."""
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    return True


def open_regular_binary_read(
    path: Path,
    *,
    buffering: int = -1,
    require_single_link: bool = False,
) -> io.BufferedReader:
    """Open a regular file read-only without following symlinks or blocking on FIFOs."""
    if buffering == 0:
        raise ValueError("buffering must be non-zero for buffered regular reads")
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
    )
    descriptor = os.open(path, flags)
    try:
        opened = os.fstat(descriptor)
        entry = os.lstat(path)
        if stat.S_ISLNK(entry.st_mode) or _is_reparse_point(entry):
            raise OSError(errno.ELOOP, "runtime file must not be a symlink", str(path))
        if not stat.S_ISREG(opened.st_mode) or not stat.S_ISREG(entry.st_mode):
            raise OSError(errno.EINVAL, "runtime file must be a regular file", str(path))
        if (opened.st_dev, opened.st_ino) != (entry.st_dev, entry.st_ino):
            raise OSError(errno.EINVAL, "runtime file changed while opening", str(path))
        if require_single_link and (opened.st_nlink != 1 or entry.st_nlink != 1):
            raise OSError(errno.EINVAL, "runtime file must not be hard-linked", str(path))
    except BaseException:
        os.close(descriptor)
        raise
    try:
        return cast(io.BufferedReader, os.fdopen(descriptor, "rb", buffering=buffering))
    except BaseException:
        os.close(descriptor)
        raise


def read_regular_bytes(
    path: Path,
    *,
    max_bytes: int,
    require_single_link: bool = False,
) -> bytes:
    """Read a bounded regular file without following symlinks or blocking on FIFOs."""
    if max_bytes < 0:
        raise ValueError("max_bytes must be non-negative")
    with open_regular_binary_read(
        path,
        require_single_link=require_single_link,
    ) as stream:
        info = os.fstat(stream.fileno())
        if info.st_size > max_bytes:
            raise OSError(
                errno.EFBIG,
                f"runtime file exceeds maximum size ({max_bytes} bytes)",
                str(path),
            )
        data = stream.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise OSError(
            errno.EFBIG,
            f"runtime file exceeds maximum size ({max_bytes} bytes)",
            str(path),
        )
    return data


def read_regular_text(
    path: Path,
    *,
    max_bytes: int,
    encoding: str = "utf-8",
    require_single_link: bool = False,
) -> str:
    """Read a bounded UTF-8 regular file without following symlinks."""
    return read_regular_bytes(
        path,
        max_bytes=max_bytes,
        require_single_link=require_single_link,
    ).decode(encoding)


def reject_unsafe_write_target(
    path: Path,
    *,
    allow_missing: bool = True,
    require_single_link: bool = True,
) -> None:
    """Fail closed if a write/replace target is a symlink, non-regular file, or hard link."""
    try:
        entry = os.lstat(path)
    except FileNotFoundError:
        if allow_missing:
            return
        raise
    if stat.S_ISLNK(entry.st_mode) or _is_reparse_point(entry):
        raise OSError(errno.ELOOP, "runtime write target must not be a symlink", str(path))
    if not stat.S_ISREG(entry.st_mode):
        raise OSError(errno.EINVAL, "runtime write target must be a regular file", str(path))
    if require_single_link and entry.st_nlink != 1:
        raise OSError(errno.EINVAL, "runtime write target must not be hard-linked", str(path))


def open_exclusive_regular_write(
    path: Path,
    *,
    mode: int = 0o600,
) -> BinaryIO:
    """Exclusively create one new regular file without following symlinks."""
    try:
        existing = os.lstat(path)
    except FileNotFoundError:
        existing = None
    if existing is not None:
        if stat.S_ISLNK(existing.st_mode) or _is_reparse_point(existing):
            raise OSError(errno.ELOOP, "runtime file must not be a symlink", str(path))
        raise FileExistsError(errno.EEXIST, "runtime file already exists", str(path))

    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_BINARY", 0)
    )
    descriptor = os.open(path, flags, mode)
    try:
        opened = os.fstat(descriptor)
        current = os.lstat(path)
        if (
            not stat.S_ISREG(opened.st_mode)
            or stat.S_ISLNK(current.st_mode)
            or _is_reparse_point(current)
            or opened.st_nlink != 1
            or current.st_nlink != 1
            or (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino)
        ):
            raise OSError(errno.EINVAL, "runtime file must be a new regular file", str(path))
    except BaseException:
        os.close(descriptor)
        raise
    try:
        return os.fdopen(descriptor, "wb")
    except BaseException:
        os.close(descriptor)
        raise


def atomic_write_regular_bytes(
    path: Path,
    payload: bytes,
    *,
    mode: int = 0o600,
    require_single_link: bool = True,
) -> None:
    """Atomically write bytes to a regular file, rejecting symlinks and hard links."""
    path.parent.mkdir(parents=True, exist_ok=True)
    reject_unsafe_write_target(
        path,
        allow_missing=True,
        require_single_link=require_single_link,
    )
    temp_path = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        with open_exclusive_regular_write(temp_path, mode=mode) as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        reject_unsafe_write_target(
            path,
            allow_missing=True,
            require_single_link=require_single_link,
        )
        os.replace(temp_path, path)
    finally:
        try:
            os.unlink(temp_path)
        except FileNotFoundError:
            pass
