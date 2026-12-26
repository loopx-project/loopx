"""Decode the canonical JSONL Run index before projecting artifact availability."""
from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

from .run_index_duplicates import index_identity


RunIndexSourceRevision = tuple[int, int, int, int, int]
_INDEX_BUFFER_BYTES = 1024 * 1024


@dataclass(frozen=True, slots=True)
class RunIndexSnapshot:
    records: list[dict[str, object]]
    raw_count: int
    digest: str | None
    invalid_count: int = 0
    # Rows that are not text at all, so even their goal and kind are unknown.
    undecodable_count: int = 0
    source_revision: RunIndexSourceRevision | None = None
    # One record per source row in universal-newline order, without overlays.
    # Artifact presence is always observed separately.
    rows_preserved: bool = False


RunIndexObserver = Callable[[str, Path, RunIndexSourceRevision, RunIndexSnapshot], None]


def _run_index_revision(info: os.stat_result) -> RunIndexSourceRevision:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def run_index_source_revision(path: Path) -> RunIndexSourceRevision | None:
    """Identify a local index revision for reuse within the current read."""
    try:
        return _run_index_revision(path.stat())
    except OSError:
        return None


def read_run_index_snapshot(
    path: Path,
    *,
    tolerate_undecodable: bool,
    skip_invalid_encoding: bool,
    observe_source_revision: bool,
    include_archives: bool = False,
) -> RunIndexSnapshot:
    """Read stable source facts and merge existing index overlays in source order."""
    archive_lines: list[bytes] = []
    archived_line_digests: set[bytes] = set()
    if include_archives:
        from .log_cold_archive import iter_verified_cold_archive_lines, run_index_archive_dir

        for archived_line in iter_verified_cold_archive_lines(
            run_index_archive_dir(path), expected_source_kind="run_index"
        ):
            archive_lines.append(archived_line)
            archived_line_digests.add(hashlib.sha256(archived_line).digest())

    try:
        stream = path.open("rb", buffering=_INDEX_BUFFER_BYTES)
    except FileNotFoundError:
        if not archive_lines:
            return RunIndexSnapshot(records=[], raw_count=0, digest=None)
        stream = None

    records: list[dict[str, object]] = []
    positions: dict[tuple[str, str, str], int] = {}
    raw_count = 0
    invalid_count = 0
    undecodable_count = 0
    digest = hashlib.sha256()
    pending = bytearray()
    revision: RunIndexSourceRevision | None = None
    rows_preserved = False

    def consume_line(encoded_line: bytes, *, deduplicate_archive_overlap: bool = False) -> None:
        nonlocal raw_count, invalid_count, undecodable_count, rows_preserved
        if deduplicate_archive_overlap and archived_line_digests:
            line_for_hash = encoded_line if encoded_line.endswith(b"\n") else encoded_line + b"\n"
            if hashlib.sha256(line_for_hash).digest() in archived_line_digests:
                return
        if len(pending) + len(encoded_line) > _INDEX_BUFFER_BYTES:
            digest.update(pending)
            pending.clear()
        if len(encoded_line) > _INDEX_BUFFER_BYTES:
            digest.update(encoded_line)
        else:
            pending.extend(encoded_line)
        try:
            line = encoded_line.decode("utf-8")
        except UnicodeDecodeError:
            if not (tolerate_undecodable or skip_invalid_encoding):
                raise
            raw_count += 1
            invalid_count += 1
            if tolerate_undecodable:
                undecodable_count += 1
            return
        if not line.strip():
            return
        raw_count += 1
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            invalid_count += 1
            return
        if not isinstance(item, dict):
            invalid_count += 1
            return

        key = index_identity(item)
        if rows_preserved and "\r" in line and (
            not line.endswith("\r\n") or line.count("\r") > 1
        ):
            rows_preserved = False
        item.pop("json_exists", None)
        item.pop("markdown_exists", None)
        if key in positions:
            records[positions[key]].update(item)
        else:
            positions[key] = len(records)
            records.append(item)

    for archived_line in archive_lines:
        consume_line(archived_line)

    if stream is not None:
        with stream:
            revision = (
                _run_index_revision(os.fstat(stream.fileno()))
                if observe_source_revision and not include_archives
                else None
            )
            rows_preserved = revision is not None
            for encoded_line in stream:
                consume_line(encoded_line, deduplicate_archive_overlap=include_archives)
            if revision is not None and revision != _run_index_revision(os.fstat(stream.fileno())):
                revision = None
    digest.update(pending)
    return RunIndexSnapshot(
        records=records,
        raw_count=raw_count,
        digest=f"sha256:{digest.hexdigest()}",
        invalid_count=invalid_count,
        undecodable_count=undecodable_count,
        source_revision=revision,
        rows_preserved=rows_preserved and revision is not None and len(records) == raw_count,
    )


@dataclass(slots=True)
class TurnHistoryEntry:
    """Stable positions belong to exactly one strict decode, never a live decision."""

    path: Path
    snapshot: RunIndexSnapshot
    semantic_indexes: dict[str, object] = field(default_factory=dict)


@dataclass(slots=True)
class TurnHistorySource:
    entry: TurnHistoryEntry | None = None

    def verified(self, path: Path) -> RunIndexSnapshot | None:
        entry = self.entry
        if entry is None or entry.path != path:
            return None
        saved = entry.snapshot
        if saved.source_revision is None:
            return None
        # A stat hit alone is not authority. Reopen under current permissions,
        # verify the bytes and reject a revision change during verification.
        try:
            with path.open("rb") as stream:
                if _run_index_revision(os.fstat(stream.fileno())) != saved.source_revision:
                    return None
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
                if (saved.digest == f"sha256:{digest}"
                        and _run_index_revision(os.fstat(stream.fileno())) == saved.source_revision):
                    return saved
        except FileNotFoundError:
            pass
        return None


turn_history_source: ContextVar[TurnHistorySource | None] = ContextVar("turn_history_source", default=None)


@contextmanager
def turn_history_scope() -> Iterator[None]:
    source = TurnHistorySource()
    token = turn_history_source.set(source)
    try:
        yield
    finally:
        source.entry = None
        turn_history_source.reset(token)
