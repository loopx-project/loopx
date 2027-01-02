"""Shared fail-closed local-state I/O primitives under a trusted root.

Centralizes dir_fd-pinned directory-chain validation, non-following bounded
regular-file opens/reads, leaf symlink/type checks, and dir_fd-pinned regular
unlinks so control-plane stores do not duplicate ad-hoc symlink guards or bare
POSIX open-flag checks.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import errno
import os
from pathlib import Path
import stat
import time
from typing import BinaryIO

from .file_paths import windows_extended_path

_WINDOWS_REPARSE_TAG_MASK = 0x400
_FALLBACK_OPEN_RETRIES = 3
_FALLBACK_OPEN_RETRY_SLEEP_SECONDS = 0.01


def _is_reparse_point(st: os.stat_result) -> bool:
    return stat.S_ISLNK(st.st_mode) or bool(
        getattr(st, "st_file_attributes", 0) & _WINDOWS_REPARSE_TAG_MASK
    )


def _relative_parts(root: Path, path: Path) -> tuple[Path, tuple[str, ...]]:
    root_path = windows_extended_path(Path(root).expanduser())
    target_path = windows_extended_path(Path(path).expanduser())
    if "\x00" in str(root_path) or "\x00" in str(target_path):
        raise ValueError("path contains a NUL byte")
    try:
        relative = target_path.relative_to(root_path)
    except ValueError as exc:
        raise ValueError("path escapes trusted root") from exc
    parts = relative.parts
    for part in parts:
        if part in {"", ".", ".."} or "\x00" in part:
            raise ValueError(f"invalid path component: {part!r}")
    return root_path, parts


def _supports_dir_fd_nofollow() -> bool:
    return (
        os.open in os.supports_dir_fd
        and hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "O_DIRECTORY")
    )


def _open_directory_chain_fd(
    root_path: Path,
    dir_parts: tuple[str, ...],
    *,
    create: bool,
    mode: int,
    missing_ok: bool,
) -> int | None:
    dir_flag = getattr(os, "O_DIRECTORY", 0)
    no_follow = getattr(os, "O_NOFOLLOW", 0)
    if create and not root_path.exists():
        root_path.mkdir(parents=True, exist_ok=True)
    try:
        parent_fd = os.open(root_path, os.O_RDONLY | dir_flag)
    except FileNotFoundError:
        if missing_ok:
            return None
        raise
    except NotADirectoryError as exc:
        raise ValueError("root path must be a directory") from exc
    try:
        for part in dir_parts:
            try:
                child_fd = os.open(
                    part,
                    os.O_RDONLY | dir_flag | no_follow,
                    dir_fd=parent_fd,
                )
            except FileNotFoundError:
                if create:
                    try:
                        os.mkdir(part, mode, dir_fd=parent_fd)
                    except FileExistsError:
                        pass
                    try:
                        child_fd = os.open(
                            part,
                            os.O_RDONLY | dir_flag | no_follow,
                            dir_fd=parent_fd,
                        )
                    except OSError as exc:
                        if exc.errno in {errno.ELOOP, errno.ENOTDIR}:
                            raise ValueError(
                                f"symlink or non-directory component is not allowed: {part}"
                            ) from exc
                        raise
                elif missing_ok:
                    os.close(parent_fd)
                    return None
                else:
                    raise
            except OSError as exc:
                if exc.errno in {errno.ELOOP, errno.ENOTDIR}:
                    raise ValueError(
                        f"symlink or non-directory component is not allowed: {part}"
                    ) from exc
                raise
            try:
                child_st = os.fstat(child_fd)
            except BaseException:
                os.close(child_fd)
                raise
            if _is_reparse_point(child_st) or not stat.S_ISDIR(child_st.st_mode):
                os.close(child_fd)
                raise ValueError(
                    f"symlink or non-directory component is not allowed: {part}"
                )
            os.close(parent_fd)
            parent_fd = child_fd
        return parent_fd
    except BaseException:
        os.close(parent_fd)
        raise


def ensure_unlinked_directory_chain(
    root: Path,
    directory: Path,
    *,
    create: bool = False,
    mode: int = 0o700,
) -> Path:
    """Validate (and optionally create) every directory under `root` without following symlinks."""
    root_path, parts = _relative_parts(root, directory)
    if _supports_dir_fd_nofollow():
        dir_fd = _open_directory_chain_fd(
            root_path,
            parts,
            create=create,
            mode=mode,
            missing_ok=not create,
        )
        if dir_fd is not None:
            os.close(dir_fd)
        return root_path.joinpath(*parts) if parts else root_path

    if create and not root_path.exists():
        root_path.mkdir(parents=True, exist_ok=True)
    elif not root_path.exists():
        return root_path.joinpath(*parts) if parts else root_path
    if not stat.S_ISDIR(os.stat(root_path).st_mode):
        raise ValueError("root path must be a directory")
    current = root_path
    for part in parts:
        current = current / part
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            if not create:
                return root_path.joinpath(*parts)
            try:
                os.mkdir(current, mode)
            except FileExistsError:
                pass
            st = os.lstat(current)
        if _is_reparse_point(st):
            raise ValueError(f"symlink directory component is not allowed: {part}")
        if not stat.S_ISDIR(st.st_mode):
            raise ValueError(f"non-directory component is not allowed: {part}")
    return current


def ensure_unlinked_regular_leaf(path: Path) -> None:
    """Fail closed if `path` exists as a live/dangling symlink, reparse point, or non-regular file."""
    target = windows_extended_path(Path(path).expanduser())
    try:
        st = os.lstat(target)
    except FileNotFoundError:
        return
    if _is_reparse_point(st):
        raise ValueError(f"symlink leaf is not allowed: {target.name}")
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"non-regular file is not allowed: {target.name}")


@contextmanager
def open_bounded_regular_file(
    root: Path,
    path: Path,
    *,
    missing_ok: bool = False,
) -> Iterator[tuple[BinaryIO, os.stat_result] | None]:
    """Open a regular file under `root` via dir_fd without following symlinks or blocking on FIFOs."""
    root_path, parts = _relative_parts(root, path)
    if not parts:
        raise ValueError("leaf path must be inside trusted root")
    dir_parts, leaf = parts[:-1], parts[-1]
    no_follow = getattr(os, "O_NOFOLLOW", 0)
    non_block = getattr(os, "O_NONBLOCK", 0)
    open_flags = os.O_RDONLY | non_block | no_follow

    if _supports_dir_fd_nofollow():
        parent_fd = _open_directory_chain_fd(
            root_path,
            dir_parts,
            create=False,
            mode=0o700,
            missing_ok=missing_ok,
        )
        if parent_fd is None:
            yield None
            return
        try:
            try:
                fd = os.open(leaf, open_flags, dir_fd=parent_fd)
            except FileNotFoundError:
                if missing_ok:
                    yield None
                    return
                raise
            except OSError as exc:
                if exc.errno == errno.ELOOP:
                    raise ValueError(f"symlink leaf is not allowed: {leaf}") from exc
                raise
        finally:
            os.close(parent_fd)
        try:
            st = os.fstat(fd)
            if _is_reparse_point(st):
                raise ValueError(f"symlink leaf is not allowed: {leaf}")
            if not stat.S_ISREG(st.st_mode):
                raise ValueError(f"file must be a regular file: {leaf}")
        except BaseException:
            os.close(fd)
            raise
    else:
        ensure_unlinked_directory_chain(root_path, root_path.joinpath(*dir_parts), create=False)
        target = root_path.joinpath(*parts)
        fd = -1
        st_result: os.stat_result | None = None
        for attempt in range(_FALLBACK_OPEN_RETRIES + 1):
            try:
                linfo = os.lstat(target)
            except FileNotFoundError:
                if missing_ok:
                    yield None
                    return
                raise
            if _is_reparse_point(linfo):
                raise ValueError(f"symlink leaf is not allowed: {leaf}")
            if not stat.S_ISREG(linfo.st_mode):
                raise ValueError(f"file must be a regular file: {leaf}")
            try:
                fd = os.open(target, open_flags)
            except FileNotFoundError:
                if missing_ok:
                    yield None
                    return
                raise
            except OSError as exc:
                if exc.errno == errno.ELOOP:
                    raise ValueError(f"symlink leaf is not allowed: {leaf}") from exc
                if (
                    os.name == "nt"
                    and (
                        isinstance(exc, PermissionError)
                        or exc.errno in {errno.EACCES, errno.EPERM}
                    )
                    and attempt < _FALLBACK_OPEN_RETRIES
                ):
                    time.sleep(_FALLBACK_OPEN_RETRY_SLEEP_SECONDS)
                    continue
                raise
            try:
                finfo = os.fstat(fd)
                if _is_reparse_point(finfo):
                    raise ValueError(f"symlink leaf is not allowed: {leaf}")
                if not stat.S_ISREG(finfo.st_mode):
                    raise ValueError(f"file must be a regular file: {leaf}")
            except BaseException:
                os.close(fd)
                raise
            if (linfo.st_dev, linfo.st_ino) != (0, 0) and (
                finfo.st_dev,
                finfo.st_ino,
            ) != (linfo.st_dev, linfo.st_ino):
                os.close(fd)
                fd = -1
                if attempt < _FALLBACK_OPEN_RETRIES:
                    time.sleep(_FALLBACK_OPEN_RETRY_SLEEP_SECONDS)
                    continue
                raise ValueError(f"file changed concurrently during open: {leaf}")
            st_result = finfo
            break
        assert st_result is not None
        st = st_result

    with os.fdopen(fd, "rb") as stream:
        yield (stream, st)


def read_bounded_regular_bytes(
    root: Path,
    path: Path,
    *,
    max_bytes: int,
    missing_ok: bool = False,
    verify_stable: bool = False,
) -> bytes | None:
    """Read at most `max_bytes` from a dir_fd-pinned regular file under `root`."""
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")
    with open_bounded_regular_file(root, path, missing_ok=missing_ok) as opened:
        if opened is None:
            return None
        stream, before = opened
        if before.st_size > max_bytes:
            raise ValueError(
                f"file exceeds maximum size ({before.st_size} > {max_bytes} bytes)"
            )
        raw = stream.read(max_bytes + 1)
        if len(raw) > max_bytes:
            raise ValueError(f"file exceeds maximum size ({max_bytes} bytes)")
        if verify_stable:
            after = os.fstat(stream.fileno())
            if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise ValueError("file changed during read")
        return bytes(raw)


def unlink_regular_under_root(root: Path, path: Path) -> bool:
    """Unlink a regular file under `root` via pinned dir_fd, refusing symlinks and directories."""
    root_path, parts = _relative_parts(root, path)
    if not parts:
        raise ValueError("leaf path must be inside trusted root")
    dir_parts, leaf = parts[:-1], parts[-1]

    if (
        _supports_dir_fd_nofollow()
        and os.unlink in os.supports_dir_fd
        and os.stat in os.supports_dir_fd
        and os.stat in os.supports_follow_symlinks
    ):
        parent_fd = _open_directory_chain_fd(
            root_path,
            dir_parts,
            create=False,
            mode=0o700,
            missing_ok=True,
        )
        if parent_fd is None:
            return False
        try:
            try:
                st = os.stat(leaf, dir_fd=parent_fd, follow_symlinks=False)
            except FileNotFoundError:
                return False
            if _is_reparse_point(st):
                raise ValueError(f"refusing to unlink symlink: {leaf}")
            if not stat.S_ISREG(st.st_mode):
                raise ValueError(f"refusing to unlink non-regular file: {leaf}")
            try:
                os.unlink(leaf, dir_fd=parent_fd)
            except FileNotFoundError:
                return False
            return True
        finally:
            os.close(parent_fd)

    ensure_unlinked_directory_chain(root_path, root_path.joinpath(*dir_parts), create=False)
    target = root_path.joinpath(*parts)
    ensure_unlinked_regular_leaf(target)
    try:
        os.unlink(target)
    except FileNotFoundError:
        return False
    return True
