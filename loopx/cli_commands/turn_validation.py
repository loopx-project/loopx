"""Shared fail-closed CLI input and path validation for Turn subcommands."""

from __future__ import annotations

import os
from pathlib import Path
import stat

from ..paths import validate_goal_id_path_segment

MAX_TURN_REGISTRY_BYTES = 16 * 1024 * 1024


def require_turn_identifier(value: object, *, flag: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{flag} must be non-empty")
    if "\x00" in value or "\n" in value or "\r" in value:
        raise ValueError(f"{flag} must not contain control characters")
    if value != value.strip():
        raise ValueError(f"{flag} must not have leading or trailing whitespace")
    return value


def validate_turn_goal_id(value: object) -> str:
    return validate_goal_id_path_segment(
        require_turn_identifier(value, flag="--goal-id")
    )


def _stat_symlink_or_entry(
    path: Path, *, broken_message: str, access_message: str
) -> os.stat_result | None:
    try:
        lstat_info = path.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ValueError(access_message) from exc
    if not stat.S_ISLNK(lstat_info.st_mode):
        return lstat_info
    try:
        return path.stat()
    except OSError as exc:
        raise ValueError(broken_message) from exc


def _validate_ancestors(path: Path, *, flag: str) -> None:
    for parent in path.parents:
        parent_stat = _stat_symlink_or_entry(
            parent,
            broken_message=f"{flag} parent path must not be a broken symlink",
            access_message=f"{flag} parent path is not accessible",
        )
        if parent_stat is not None and not stat.S_ISDIR(parent_stat.st_mode):
            raise ValueError(f"{flag} parent path must be a directory")


def validate_turn_directory_path(path: Path, *, flag: str) -> Path:
    try:
        expanded = path.expanduser()
    except RuntimeError as exc:
        raise ValueError(f"{flag} home directory could not be resolved") from exc
    _validate_ancestors(expanded, flag=flag)
    target_stat = _stat_symlink_or_entry(
        expanded,
        broken_message=f"{flag} must not be a broken symlink",
        access_message=f"{flag} is not accessible",
    )
    if target_stat is not None and not stat.S_ISDIR(target_stat.st_mode):
        raise ValueError(f"{flag} must be a directory")
    return expanded


def validate_turn_file_path(path: Path, *, flag: str) -> Path:
    try:
        expanded = path.expanduser()
    except RuntimeError as exc:
        raise ValueError(f"{flag} home directory could not be resolved") from exc
    _validate_ancestors(expanded, flag=flag)
    target_stat = _stat_symlink_or_entry(
        expanded,
        broken_message=f"{flag} must not be a broken symlink",
        access_message=f"{flag} is not accessible",
    )
    if target_stat is not None:
        if stat.S_ISDIR(target_stat.st_mode):
            raise ValueError(f"{flag} must be a regular file, not a directory")
        if not stat.S_ISREG(target_stat.st_mode):
            raise ValueError(f"{flag} must be a regular file")
    return expanded


def validate_turn_runtime_root_arg(runtime_root_arg: str | None) -> str | None:
    if runtime_root_arg is None:
        return None
    if not isinstance(runtime_root_arg, str) or not runtime_root_arg.strip():
        raise ValueError("--runtime-root must be a non-empty directory path")
    if "\x00" in runtime_root_arg or "\n" in runtime_root_arg or "\r" in runtime_root_arg:
        raise ValueError("--runtime-root must not contain control characters")
    return str(validate_turn_directory_path(Path(runtime_root_arg), flag="--runtime-root"))


def read_bounded_regular_bytes(
    path: Path,
    *,
    flag: str,
    max_bytes: int = MAX_TURN_REGISTRY_BYTES,
) -> bytes:
    expanded = validate_turn_file_path(path, flag=flag)
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
    )
    fd = os.open(expanded, flags)
    try:
        file_stat = os.fstat(fd)
        if not stat.S_ISREG(file_stat.st_mode):
            raise ValueError(f"{flag} must be a regular file")
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            raw = handle.read(max_bytes + 1)
    finally:
        if fd >= 0:
            os.close(fd)
    if len(raw) > max_bytes:
        raise ValueError(f"{flag} exceeds maximum supported size")
    return raw


def public_safe_turn_error(exc: BaseException, *, default_os_message: str) -> str:
    if isinstance(exc, OSError):
        return default_os_message
    return str(exc)
