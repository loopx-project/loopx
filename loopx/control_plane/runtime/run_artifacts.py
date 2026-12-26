from __future__ import annotations

import errno
import os
import re
import stat
from pathlib import Path


def run_file_stem(generated_at: str) -> str:
    return re.sub(r"[^0-9A-Za-z-]+", "-", generated_at).strip("-")


def _run_artifact_candidates(
    runs_dir: Path,
    stem: str,
    suffix: str | None,
    index: int,
) -> tuple[Path, Path]:
    base_stem = f"{stem}-{suffix}" if suffix else stem
    actual_stem = base_stem if index == 1 else f"{base_stem}-{index}"
    return (
        runs_dir / f"{actual_stem}.json",
        runs_dir / f"{actual_stem}.md",
    )


def next_run_artifact_paths(
    runs_dir: Path,
    stem: str,
    suffix: str | None = None,
) -> tuple[Path, Path]:
    """Preview the next artifact pair without reserving it."""

    index = 1
    while True:
        candidate, markdown_candidate = _run_artifact_candidates(
            runs_dir,
            stem,
            suffix,
            index,
        )
        if not _markdown_name_occupied(candidate) and not _markdown_name_occupied(
            markdown_candidate
        ):
            return candidate, markdown_candidate
        index += 1


def _reparse_point(info: os.stat_result) -> bool:
    return bool(getattr(info, "st_file_attributes", 0) & 0x400)


def _markdown_name_occupied(path: Path) -> bool:
    """True when this Markdown name is already a directory entry.

    ``Path.exists`` follows symlinks, so a dangling symlink looks absent and
    ``Path.write_text`` would create the link target outside this directory.
    """

    try:
        os.lstat(path)
    except FileNotFoundError:
        return False
    return True


def create_exclusive_markdown(path: Path, text: str) -> None:
    """Create one new regular Markdown file without following a link.

    An existing directory entry, including a dangling symlink, raises
    ``OSError`` before a write. ``O_NOFOLLOW`` covers a symlink that appears
    after the ``lstat`` when the host provides it. The create mode matches
    ``Path.write_text`` (0o666 before umask).
    """

    try:
        existing = os.lstat(path)
    except FileNotFoundError:
        existing = None
    if existing is not None:
        linked = stat.S_ISLNK(existing.st_mode) or _reparse_point(existing)
        raise OSError(
            errno.ELOOP if linked else errno.EEXIST,
            "run markdown must be a new exclusive regular file",
            str(path),
        )
    no_follow = getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | no_follow, 0o666)
    try:
        info = os.fstat(descriptor)
        current = os.lstat(path)
        if (
            not stat.S_ISREG(info.st_mode)
            or stat.S_ISLNK(current.st_mode)
            or _reparse_point(current)
            or info.st_nlink != 1
            or current.st_nlink != 1
            or info.st_dev != current.st_dev
            or info.st_ino != current.st_ino
        ):
            raise OSError(
                errno.EINVAL,
                "run markdown must be a new exclusive regular file",
                str(path),
            )
        payload = text.encode("utf-8")
        offset = 0
        while offset < len(payload):
            written = os.write(descriptor, payload[offset:])
            if written <= 0:
                raise OSError(errno.EIO, "run markdown write failed", str(path))
            offset += written
    except BaseException:
        os.close(descriptor)
        raise
    os.close(descriptor)


def reserve_run_artifact_paths(
    runs_dir: Path,
    stem: str,
    suffix: str | None = None,
) -> tuple[Path, Path]:
    """Atomically reserve one JSON/Markdown artifact pair across processes.

    The JSON path is the reservation sentinel. Writers must call this only for
    an executing append, then replace the empty sentinel with the final JSON.
    A pre-existing Markdown directory entry, including a dangling symlink,
    also excludes the pair so a partial or linked artifact is never overwritten.
    """

    runs_dir.mkdir(parents=True, exist_ok=True)
    index = 1
    while True:
        candidate, markdown_candidate = _run_artifact_candidates(
            runs_dir,
            stem,
            suffix,
            index,
        )
        if _markdown_name_occupied(candidate) or _markdown_name_occupied(
            markdown_candidate
        ):
            index += 1
            continue
        try:
            fd = os.open(
                candidate,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0),
            )
        except (FileExistsError, OSError) as exc:
            if isinstance(exc, FileExistsError) or exc.errno in (errno.EEXIST, errno.ELOOP):
                index += 1
                continue
            raise
        else:
            os.close(fd)
            return candidate, markdown_candidate
