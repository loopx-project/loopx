"""Decode the canonical JSONL Run index before projecting artifact availability."""
from __future__ import annotations

import hashlib
import json
import os
import threading
import weakref
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from .run_index_duplicates import index_identity


RunIndexSourceRevision = tuple[int, int, int, int, int]
_INDEX_BUFFER_BYTES = 1024 * 1024


@dataclass(frozen=True, slots=True, weakref_slot=True)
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
    retain_fields: tuple[str, ...] | None = None,
    previous: RunIndexSnapshot | None = None,
) -> RunIndexSnapshot:
    """Read stable source facts and merge existing index overlays in source order."""
    try:
        stream = path.open("rb", buffering=_INDEX_BUFFER_BYTES)
    except FileNotFoundError:
        return RunIndexSnapshot(records=[], raw_count=0, digest=None)

    records: list[dict[str, object]] = []
    positions: dict[tuple[str, str, str], int] = {}
    raw_count = 0
    invalid_count = 0
    undecodable_count = 0
    digest = hashlib.sha256()
    pending = bytearray()

    with stream:
        revision = _run_index_revision(os.fstat(stream.fileno())) if observe_source_revision else None
        rows_preserved = revision is not None
        # A peer may have appended between selection and launch. Reopen and
        # hash every byte as usual. Only a complete LF boundary permits
        # carrying the old strict decode into the very same overlay loop.
        prior = previous.source_revision if previous else None
        if (previous and prior and revision and 0 < prior[2] < revision[2]
                and retain_fields is None and not tolerate_undecodable and not skip_invalid_encoding):
            remaining = prior[2]
            chunk = b""
            while remaining and (chunk := stream.read(min(remaining, _INDEX_BUFFER_BYTES))):
                digest.update(chunk)
                remaining -= len(chunk)
            if not remaining and chunk.endswith(b"\n") and previous.digest == f"sha256:{digest.hexdigest()}":
                # Keep overlay updates private to the new revision.
                records = [row.copy() for row in previous.records]
                positions = {index_identity(row): i for i, row in enumerate(records)}
                raw_count, invalid_count = previous.raw_count, previous.invalid_count
                rows_preserved = previous.rows_preserved
            else:
                stream.seek(0)
                digest = hashlib.sha256()
        for encoded_line in stream:
            # File reads and large digest updates release the GIL. Batch both
            # so a busy worker need not reacquire it once per history row.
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
                # A write torn inside a multibyte character leaves bytes that
                # are not text. The caller asked to see the damage as a count.
                raw_count += 1
                invalid_count += 1
                if tolerate_undecodable:
                    undecodable_count += 1
                continue
            if not line.strip():
                continue
            raw_count += 1
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                invalid_count += 1
                continue
            if not isinstance(item, dict):
                invalid_count += 1
                continue

            key = index_identity(item)
            # A bare CR can expose a nested object as a separate legacy row.
            if rows_preserved and "\r" in line and (
                not line.endswith("\r\n") or line.count("\r") > 1
            ):
                rows_preserved = False
            # These are observations, never persisted index authority.
            item.pop("json_exists", None)
            item.pop("markdown_exists", None)
            if retain_fields is not None:
                # Identify before projecting. An omitted overlay field must
                # preserve the prior value, while explicit null replaces it.
                item = {name: item[name] for name in retain_fields if name in item}
            if key in positions:
                records[positions[key]].update(item)
            else:
                positions[key] = len(records)
                records.append(item)
        digest.update(pending)
        if revision is not None and revision != _run_index_revision(os.fstat(stream.fileno())):
            revision = None
    return RunIndexSnapshot(
        records=records,
        raw_count=raw_count,
        digest=f"sha256:{digest.hexdigest()}",
        invalid_count=invalid_count,
        undecodable_count=undecodable_count,
        source_revision=revision,
        rows_preserved=rows_preserved and revision is not None and len(records) == raw_count,
    )


class _StatusDecode:
    """Only concurrent strict readers can lend their raw input, never a decision."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.current: weakref.ReferenceType[RunIndexSnapshot] | None = None


@lru_cache(maxsize=32)
def _status_decode(path: Path, revision: RunIndexSourceRevision) -> _StatusDecode:
    return _StatusDecode()


def concurrent_status_index(path: Path, load: Callable[[], RunIndexSnapshot]) -> RunIndexSnapshot:
    revision = run_index_source_revision(path)
    if revision is None:
        return load()
    slot = _status_decode(path, revision)
    # Serialize only a cold decode of the same revision. Once published, each
    # borrower reopens and hashes the file independently, outside the lock.
    with slot.lock:
        snapshot = slot.current() if slot.current else None
        if snapshot is None:
            snapshot = load()
            if snapshot.source_revision == revision:
                slot.current = weakref.ref(snapshot)
            return snapshot
    if matches_run_index_source(path, revision, snapshot.digest):
        return snapshot
    return load()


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
        return saved if matches_run_index_source(path, saved.source_revision, saved.digest) else None


# Set only inside the isolated workspace reader. The existing Turn source
# reopens and hashes the complete index before lending a decode. No projected
# status, host observation, permission, artifact or retry decision is cached.
workspace_history_sources: ContextVar[dict[Path, TurnHistorySource] | None] = ContextVar(
    "workspace_history_sources", default=None,
)


def retain_workspace_source(sources: dict[Path, TurnHistorySource], path: Path, source: TurnHistorySource) -> None:
    # The source can already be retained and have grown on this read.
    sources.pop(path, None)
    entry = source.entry
    if entry is None or entry.snapshot.source_revision is None:
        return
    amount = entry.snapshot.source_revision[2]
    # Bound by encoded bytes and number of indexes. Oversize sources still read normally.
    if amount > 256 * 1024**2:
        return
    while sources and (len(sources) >= 32 or amount + sum(
        row.entry.snapshot.source_revision[2] for row in sources.values()
        if row.entry and row.entry.snapshot.source_revision
    ) > 256 * 1024**2):
        del sources[next(iter(sources))]
    sources[path] = source


def matches_run_index_source(
    path: Path, revision: RunIndexSourceRevision | None, digest: str | None,
) -> bool:
    """Reopen under current permissions and verify stable bytes, never stat alone."""
    if revision is None or digest is None:
        return False
    try:
        with path.open("rb") as stream:
            if _run_index_revision(os.fstat(stream.fileno())) != revision:
                return False
            actual = hashlib.file_digest(stream, "sha256").hexdigest()
            return (
                digest == f"sha256:{actual}"
                and _run_index_revision(os.fstat(stream.fileno())) == revision
                and run_index_source_revision(path) == revision
            )
    except FileNotFoundError:
        return False


turn_history_source: ContextVar[TurnHistorySource | None] = ContextVar("turn_history_source", default=None)


@contextmanager
def turn_history_scope(source: TurnHistorySource | None = None) -> Iterator[TurnHistorySource]:
    """Lend a verified index within one read phase and drop it before host work."""
    source = source or TurnHistorySource()
    token = turn_history_source.set(source)
    try:
        yield source
    finally:
        source.entry = None
        turn_history_source.reset(token)
