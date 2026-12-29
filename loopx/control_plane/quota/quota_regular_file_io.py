"""Fail-closed regular-file I/O primitives for Quota and Heartbeat Python adapters.

Closes symlink/dangling-symlink redirection, hard-link aliasing, non-regular
file blocking (FIFO/device/directory), TOCTOU inode swaps, and unbounded reads
while staying stdlib-only and portable across POSIX and Windows.
"""

from __future__ import annotations

import errno
import hashlib
import os
from pathlib import Path
import stat
from typing import Literal, overload

_READ_CHUNK_BYTES = 64 * 1024


def _open_no_follow_flags() -> int:
    return (
        getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
    )


def _reject_stat(
    st: os.stat_result,
    *,
    path: Path,
    label: str,
    allow_hard_links: bool,
    max_bytes: int | None,
) -> None:
    if stat.S_ISLNK(st.st_mode):
        raise OSError(errno.ELOOP, f"{label} must not be a symbolic link", str(path))
    if not stat.S_ISREG(st.st_mode):
        raise OSError(errno.EINVAL, f"{label} is not a regular file", str(path))
    if not allow_hard_links and os.name == "posix" and st.st_nlink > 1:
        raise OSError(errno.EMLINK, f"{label} must not be a hard link", str(path))
    if max_bytes is not None and st.st_size > max_bytes:
        raise OSError(
            errno.EFBIG,
            f"{label} exceeds maximum byte budget ({max_bytes})",
            str(path),
        )


def _same_inode(left: os.stat_result, right: os.stat_result) -> bool:
    if (left.st_dev == 0 and left.st_ino == 0) or (
        right.st_dev == 0 and right.st_ino == 0
    ):
        return True
    return left.st_dev == right.st_dev and left.st_ino == right.st_ino


def _open_verified_regular_file(
    path: Path,
    *,
    max_bytes: int | None,
    label: str,
    allow_hard_links: bool,
    missing_ok: bool,
) -> tuple[int, os.stat_result] | None:
    try:
        linked = os.lstat(path)
    except FileNotFoundError:
        if missing_ok:
            return None
        raise
    _reject_stat(
        linked,
        path=path,
        label=label,
        allow_hard_links=allow_hard_links,
        max_bytes=max_bytes,
    )

    flags = os.O_RDONLY | _open_no_follow_flags()
    try:
        descriptor = os.open(path, flags)
    except FileNotFoundError:
        if missing_ok:
            return None
        raise
    except OSError as exc:
        if exc.errno in {errno.ELOOP, getattr(errno, "EMLINK", errno.ELOOP)}:
            raise OSError(
                errno.ELOOP, f"{label} must not be a symbolic link", str(path)
            ) from exc
        raise

    try:
        before = os.fstat(descriptor)
        _reject_stat(
            before,
            path=path,
            label=label,
            allow_hard_links=allow_hard_links,
            max_bytes=max_bytes,
        )
        if not _same_inode(linked, before):
            raise OSError(errno.EIO, f"{label} changed before it was read", str(path))
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor, before


def _read_regular_file_bytes_impl(
    path: Path,
    *,
    max_bytes: int,
    label: str,
    allow_hard_links: bool,
    missing_ok: bool,
) -> bytes | None:
    if max_bytes < 0:
        raise ValueError("max_bytes must be non-negative")
    opened = _open_verified_regular_file(
        path,
        max_bytes=max_bytes,
        label=label,
        allow_hard_links=allow_hard_links,
        missing_ok=missing_ok,
    )
    if opened is None:
        return None
    descriptor, before = opened
    with os.fdopen(descriptor, "rb") as handle:
        chunks: list[bytes] = []
        total = 0
        limit = max_bytes + 1
        while total < limit:
            chunk = handle.read(min(_READ_CHUNK_BYTES, limit - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        if total > max_bytes:
            raise OSError(
                errno.EFBIG,
                f"{label} exceeds maximum byte budget ({max_bytes})",
                str(path),
            )
        after = os.fstat(handle.fileno())
        _reject_stat(
            after,
            path=path,
            label=label,
            allow_hard_links=allow_hard_links,
            max_bytes=max_bytes,
        )
        if not _same_inode(before, after):
            raise OSError(errno.EIO, f"{label} changed while it was read", str(path))
        return b"".join(chunks)


@overload
def read_regular_file_bytes(
    path: Path,
    *,
    max_bytes: int,
    label: str,
    allow_hard_links: bool = False,
    missing_ok: Literal[False] = False,
) -> bytes: ...


@overload
def read_regular_file_bytes(
    path: Path,
    *,
    max_bytes: int,
    label: str,
    allow_hard_links: bool = False,
    missing_ok: Literal[True],
) -> bytes | None: ...


def read_regular_file_bytes(
    path: Path,
    *,
    max_bytes: int,
    label: str,
    allow_hard_links: bool = False,
    missing_ok: bool = False,
) -> bytes | None:
    """Read one bounded regular file without following symlinks or blocking on FIFOs."""

    return _read_regular_file_bytes_impl(
        path,
        max_bytes=max_bytes,
        label=label,
        allow_hard_links=allow_hard_links,
        missing_ok=missing_ok,
    )


@overload
def read_regular_file_text(
    path: Path,
    *,
    max_bytes: int,
    label: str,
    encoding: str = "utf-8",
    allow_hard_links: bool = False,
    missing_ok: Literal[False] = False,
) -> str: ...


@overload
def read_regular_file_text(
    path: Path,
    *,
    max_bytes: int,
    label: str,
    encoding: str = "utf-8",
    allow_hard_links: bool = False,
    missing_ok: Literal[True],
) -> str | None: ...


def read_regular_file_text(
    path: Path,
    *,
    max_bytes: int,
    label: str,
    encoding: str = "utf-8",
    allow_hard_links: bool = False,
    missing_ok: bool = False,
) -> str | None:
    """Read one bounded regular text file with fail-closed regular-file guards."""

    raw = _read_regular_file_bytes_impl(
        path,
        max_bytes=max_bytes,
        label=label,
        allow_hard_links=allow_hard_links,
        missing_ok=missing_ok,
    )
    if raw is None:
        return None
    return raw.decode(encoding)


def hash_regular_file_sha256(
    path: Path,
    *,
    label: str,
    allow_hard_links: bool = False,
    missing_ok: bool = False,
) -> str | None:
    """Stream-hash one regular file without following symlinks or blocking on FIFOs."""

    opened = _open_verified_regular_file(
        path,
        max_bytes=None,
        label=label,
        allow_hard_links=allow_hard_links,
        missing_ok=missing_ok,
    )
    if opened is None:
        return None
    descriptor, before = opened
    with os.fdopen(descriptor, "rb") as handle:
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
        after = os.fstat(handle.fileno())
        _reject_stat(
            after,
            path=path,
            label=label,
            allow_hard_links=allow_hard_links,
            max_bytes=None,
        )
        if not _same_inode(before, after):
            raise OSError(errno.EIO, f"{label} changed while it was hashed", str(path))
        return digest
