"""Decode the canonical JSONL Run index before projecting artifact availability."""
from __future__ import annotations

import hashlib
import json
import os
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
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


def _verify_snapshot(path: Path, saved: RunIndexSnapshot) -> RunIndexSnapshot | None:
    if saved.source_revision is None or saved.digest is None:
        return None
    # A stat hit alone is not authority. Reopen under current permissions,
    # verify the bytes and reject a revision change during verification.
    try:
        with path.open("rb") as stream:
            if _run_index_revision(os.fstat(stream.fileno())) != saved.source_revision:
                return None
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
            if (
                saved.digest == f"sha256:{digest}"
                and _run_index_revision(os.fstat(stream.fileno())) == saved.source_revision
            ):
                return saved
    except OSError:
        pass
    return None


@dataclass(slots=True)
class TurnHistorySource:
    """One strict decode during task selection. Never store derived status or quota."""

    entry: tuple[Path, RunIndexSnapshot] | None = None

    def verified(self, path: Path) -> RunIndexSnapshot | None:
        entry = self.entry
        if entry is None or entry[0] != path:
            return None
        return _verify_snapshot(path, entry[1])


class VerifiedRunIndexStore:
    """Bounded, digest-verified decoded index store for long-lived read servers.

    Every lookup reopens the file under current permissions and verifies both
    its stat revision and complete SHA-256 digest before returning a cached
    decoded snapshot. Never stores derived status, quota, or artifact existence.
    """

    def __init__(self, *, max_entries: int = 32) -> None:
        self._max_entries = max(1, max_entries)
        self._lock = threading.Lock()
        self._entries: OrderedDict[tuple[Path, bool], RunIndexSnapshot] = OrderedDict()

    @staticmethod
    def _key(path: Path, *, tolerate_undecodable: bool) -> tuple[Path, bool]:
        return path.expanduser().resolve(strict=False), bool(tolerate_undecodable)

    def verified(
        self, path: Path, *, tolerate_undecodable: bool = False,
    ) -> RunIndexSnapshot | None:
        key = self._key(path, tolerate_undecodable=tolerate_undecodable)
        with self._lock:
            saved = self._entries.get(key)
        if saved is None:
            return None
        verified = _verify_snapshot(path, saved)
        with self._lock:
            current = self._entries.get(key)
            if verified is not None:
                if current is saved:
                    self._entries.move_to_end(key)
                return verified
            if current is saved:
                self._entries.pop(key, None)
        return None

    def remember(
        self, path: Path, snapshot: RunIndexSnapshot, *, tolerate_undecodable: bool = False,
    ) -> None:
        if snapshot.source_revision is None or snapshot.digest is None:
            return
        key = self._key(path, tolerate_undecodable=tolerate_undecodable)
        with self._lock:
            self._entries[key] = snapshot
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)


turn_history_source: ContextVar[TurnHistorySource | None] = ContextVar("turn_history_source", default=None)
status_run_index_store: ContextVar[VerifiedRunIndexStore | None] = ContextVar(
    "status_run_index_store", default=None,
)


@contextmanager
def turn_history_scope() -> Iterator[None]:
    source = TurnHistorySource()
    token = turn_history_source.set(source)
    try:
        yield
    finally:
        source.entry = None
        turn_history_source.reset(token)


@contextmanager
def status_run_index_scope(store: VerifiedRunIndexStore) -> Iterator[None]:
    token = status_run_index_store.set(store)
    try:
        yield
    finally:
        status_run_index_store.reset(token)


def load_verified_run_index_snapshot(
    path: Path,
    *,
    load_snapshot: Callable[..., RunIndexSnapshot],
    tolerate_undecodable: bool,
    observe_source_revision: bool,
    turn_source: TurnHistorySource | None,
) -> tuple[RunIndexSnapshot, bool]:
    """Load an index snapshot using any active turn or server digest-verified store."""
    index_store = status_run_index_store.get() if turn_source is None else None
    snapshot = (
        turn_source.verified(path)
        if turn_source is not None
        else index_store.verified(path, tolerate_undecodable=tolerate_undecodable)
        if index_store is not None
        else None
    )
    if snapshot is None:
        if turn_source is not None:
            turn_source.entry = None
        snapshot = load_snapshot(
            path,
            include_artifact_status=False,
            tolerate_undecodable=tolerate_undecodable,
            observe_source_revision=(
                observe_source_revision or turn_source is not None or index_store is not None
            ),
        )
        if turn_source is not None and snapshot.source_revision is not None:
            turn_source.entry = path, snapshot
        elif index_store is not None and snapshot.source_revision is not None:
            index_store.remember(path, snapshot, tolerate_undecodable=tolerate_undecodable)
    return snapshot, (turn_source is not None or index_store is not None)
