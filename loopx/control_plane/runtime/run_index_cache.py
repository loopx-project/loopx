"""Stat-validated incremental read cache for Goal ``runs/index.jsonl`` logs.

Invariants guaranteeing semantic equivalence with a full disk read:
1. Exact hit requires identical ``(st_dev, st_ino, st_size, st_mtime_ns, st_ctime_ns)``
   AND that ``st_mtime_ns`` is outside the racy-stat window (50 ms) so rapid
   same-size in-place overwrites within a single filesystem timestamp tick never
   serve stale data.
2. Append-only incremental read requires identical ``(st_dev, st_ino)``, strictly
   greater ``st_size``, ``ends_with_newline=True`` on the cached prefix, AND an
   exact byte comparison of the cached suffix window (up to 128 bytes ending at
   the previous EOF) on the same open file descriptor before updating a copy of
   the running SHA-256 hasher and decoding only the newly appended lines.
3. Any truncation, atomic replacement (inode change), in-place prefix rewrite,
   or non-newline-terminated prefix falls back to a clean full reload from byte 0.
4. Cached record mappings are never returned directly to mutating callers; callers
   either shallow-copy all records (``load_index_snapshot``) or shallow-copy only
   the bounded selected output records (``collect_history``).
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import threading
import time
from collections import OrderedDict
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from .run_index_duplicates import index_identity
from .time import chronology_key

_MAX_CACHE_ENTRIES = 64
_TAIL_VERIFY_BYTES = 128
_RACY_MTIME_WINDOW_NS = 50_000_000

_StatSignature = tuple[int, int, int, int, int]
_CacheKey = tuple[str, bool, bool]


@dataclass
class CachedRunIndex:
    """Immutable decoded snapshot of one ``runs/index.jsonl`` file at ``stat_sig``."""

    stat_sig: _StatSignature
    size: int
    tail_bytes: bytes
    ends_with_newline: bool
    sha256_state: object
    digest: str
    records: list[dict[str, object]]
    positions: dict[tuple[str, str, str], int]
    raw_count: int
    invalid_count: int
    undecodable_count: int
    _sorted_indices: list[int] | None = field(default=None, repr=False)
    _goal_sorted_runs: dict[str, list[dict[str, object]]] = field(default_factory=dict, repr=False)

    def sorted_indices(self) -> list[int]:
        if self._sorted_indices is None:
            self._sorted_indices = [
                idx
                for idx, _ in sorted(
                    enumerate(self.records),
                    key=lambda item: (*chronology_key(item[1].get("generated_at")), item[0]),
                    reverse=True,
                )
            ]
        return self._sorted_indices

    def sorted_runs_for_goal(self, goal_id: str) -> list[dict[str, object]]:
        """Return newest-first runs with ``goal_id`` normalized (read-only cached rows)."""
        cached = self._goal_sorted_runs.get(goal_id)
        if cached is not None:
            return cached
        indices = self.sorted_indices()
        rows: list[dict[str, object]] = []
        for idx in indices:
            record = self.records[idx]
            existing_goal = record.get("goal_id")
            normalized_goal = str(existing_goal or goal_id)
            if existing_goal == normalized_goal and isinstance(existing_goal, str) and existing_goal:
                rows.append(record)
            else:
                copied = dict(record)
                copied["goal_id"] = normalized_goal
                rows.append(copied)
        self._goal_sorted_runs[goal_id] = rows
        return rows


def clone_selected_run_refs(
    *,
    latest_runs: list[dict[str, object]],
    recent_runs: list[dict[str, object]],
    status_run: dict[str, object] | None,
    semantic_history: dict[str, object],
    owned_ids: set[int],
) -> tuple[list[dict[str, object]], list[dict[str, object]], dict[str, object] | None, dict[str, object]]:
    """Shallow-copy only cached run dicts referenced by the bounded history output.

    Preserves object identity across ``latest_runs``, ``recent_runs``,
    ``status_run``, and ``semantic_history`` so ``_observe_run_artifacts`` updates
    all projections consistently while leaving ``CachedRunIndex`` untouched.
    """
    clones: dict[int, dict[str, object]] = {}

    def clone_row(row: dict[str, object]) -> dict[str, object]:
        row_id = id(row)
        if row_id not in owned_ids:
            return row
        cloned = clones.get(row_id)
        if cloned is None:
            cloned = dict(row)
            clones[row_id] = cloned
        return cloned

    cloned_latest = [clone_row(row) for row in latest_runs]
    cloned_recent = [clone_row(row) for row in recent_runs]
    cloned_status = clone_row(status_run) if status_run is not None else None

    cloned_semantic = dict(semantic_history)
    latest_correction = cloned_semantic.get("latest_owner_correction_run")
    if isinstance(latest_correction, dict):
        cloned_semantic["latest_owner_correction_run"] = clone_row(latest_correction)
    raw_retries = cloned_semantic.get("active_blocked_retry_runs")
    if isinstance(raw_retries, list):
        cloned_semantic["active_blocked_retry_runs"] = [
            clone_row(row) if isinstance(row, dict) else row for row in raw_retries
        ]
    raw_contexts = cloned_semantic.get("agent_contexts")
    if isinstance(raw_contexts, list):
        cloned_contexts: list[object] = []
        for ctx in raw_contexts:
            if not isinstance(ctx, dict):
                cloned_contexts.append(ctx)
                continue
            copied_ctx = dict(ctx)
            for key, value in copied_ctx.items():
                if key.endswith("_run") and isinstance(value, dict):
                    copied_ctx[key] = clone_row(value)
            cloned_contexts.append(copied_ctx)
        cloned_semantic["agent_contexts"] = cloned_contexts

    return cloned_latest, cloned_recent, cloned_status, cloned_semantic


_CACHE_LOCK = threading.RLock()
_CACHE: OrderedDict[_CacheKey, CachedRunIndex] = OrderedDict()


def clear_run_index_cache() -> None:
    """Clear all cached run-index entries (primarily for isolated tests)."""
    with _CACHE_LOCK:
        _CACHE.clear()


def _stat_signature(st: os.stat_result) -> _StatSignature:
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def _decode_lines_into(
    lines: Iterable[bytes],
    *,
    records: list[dict[str, object]],
    positions: dict[tuple[str, str, str], int],
    raw_count: int,
    invalid_count: int,
    undecodable_count: int,
    hasher: object,
    tolerate_undecodable: bool,
    skip_invalid_encoding: bool,
    copy_on_update: bool,
) -> tuple[int, int, int]:
    update_digest = getattr(hasher, "update")
    for encoded_line in lines:
        update_digest(encoded_line)
        try:
            line = encoded_line.decode("utf-8")
        except UnicodeDecodeError:
            if not (tolerate_undecodable or skip_invalid_encoding):
                raise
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
        item.pop("json_exists", None)
        item.pop("markdown_exists", None)
        if key in positions:
            pos = positions[key]
            if copy_on_update:
                merged = dict(records[pos])
                merged.update(item)
                records[pos] = merged
            else:
                records[pos].update(item)
        else:
            positions[key] = len(records)
            records.append(item)
    return raw_count, invalid_count, undecodable_count


def _read_tail_bytes(stream: object, size: int) -> bytes:
    if size <= 0:
        return b""
    tail_len = min(_TAIL_VERIFY_BYTES, size)
    seek = getattr(stream, "seek")
    read = getattr(stream, "read")
    seek(size - tail_len)
    data = read(tail_len)
    return bytes(data) if isinstance(data, (bytes, bytearray)) else b""


def load_cached_run_index(
    path: Path,
    *,
    tolerate_undecodable: bool = False,
    skip_invalid_encoding: bool = False,
) -> CachedRunIndex | None:
    """Load and cache one ``runs/index.jsonl`` file with stat + tail verification.

    Returns ``None`` when the file does not exist.
    """
    try:
        resolved = os.path.realpath(path)
        st = os.stat(resolved)
    except FileNotFoundError:
        return None
    except OSError:
        resolved = str(path)
        st = None

    cache_key: _CacheKey = (resolved, tolerate_undecodable, skip_invalid_encoding)
    now_ns = time.time_ns()

    cached: CachedRunIndex | None = None
    with _CACHE_LOCK:
        cached = _CACHE.get(cache_key)
        if (
            cached is not None
            and st is not None
            and _stat_signature(st) == cached.stat_sig
            and abs(now_ns - st.st_mtime_ns) >= _RACY_MTIME_WINDOW_NS
        ):
            _CACHE.move_to_end(cache_key)
            return cached

    try:
        stream = path.open("rb")
    except FileNotFoundError:
        with _CACHE_LOCK:
            _CACHE.pop(cache_key, None)
        return None

    with stream:
        fd_stat = os.fstat(stream.fileno())
        fd_sig = _stat_signature(fd_stat)
        fd_size = fd_stat.st_size

        if (
            cached is not None
            and fd_sig == cached.stat_sig
            and abs(now_ns - fd_stat.st_mtime_ns) >= _RACY_MTIME_WINDOW_NS
        ):
            return cached

        # Verified append-only growth on the same inode.
        if (
            cached is not None
            and cached.ends_with_newline
            and fd_stat.st_dev == cached.stat_sig[0]
            and fd_stat.st_ino == cached.stat_sig[1]
            and fd_size > cached.size
            and cached.size > 0
        ):
            observed_tail = _read_tail_bytes(stream, cached.size)
            if observed_tail == cached.tail_bytes:
                stream.seek(cached.size)
                appended_bytes = stream.read()
                if appended_bytes:
                    new_hasher = getattr(cached.sha256_state, "copy")()
                    new_records = list(cached.records)
                    new_positions = dict(cached.positions)
                    raw_count, invalid_count, undecodable_count = _decode_lines_into(
                        io.BytesIO(appended_bytes),
                        records=new_records,
                        positions=new_positions,
                        raw_count=cached.raw_count,
                        invalid_count=cached.invalid_count,
                        undecodable_count=cached.undecodable_count,
                        hasher=new_hasher,
                        tolerate_undecodable=tolerate_undecodable,
                        skip_invalid_encoding=skip_invalid_encoding,
                        copy_on_update=True,
                    )
                    new_size = cached.size + len(appended_bytes)
                    combined_tail = (cached.tail_bytes + appended_bytes)[-_TAIL_VERIFY_BYTES:]
                    updated_sig = (
                        fd_stat.st_dev,
                        fd_stat.st_ino,
                        new_size,
                        fd_stat.st_mtime_ns,
                        fd_stat.st_ctime_ns,
                    )
                    entry = CachedRunIndex(
                        stat_sig=updated_sig,
                        size=new_size,
                        tail_bytes=combined_tail,
                        ends_with_newline=appended_bytes.endswith(b"\n"),
                        sha256_state=new_hasher,
                        digest=f"sha256:{getattr(new_hasher, 'hexdigest')()}",
                        records=new_records,
                        positions=new_positions,
                        raw_count=raw_count,
                        invalid_count=invalid_count,
                        undecodable_count=undecodable_count,
                    )
                    with _CACHE_LOCK:
                        _CACHE[cache_key] = entry
                        _CACHE.move_to_end(cache_key)
                        while len(_CACHE) > _MAX_CACHE_ENTRIES:
                            _CACHE.popitem(last=False)
                    return entry

        # Clean full reload from offset 0.
        stream.seek(0)
        raw_bytes = stream.read()
        hasher = hashlib.sha256()
        records: list[dict[str, object]] = []
        positions: dict[tuple[str, str, str], int] = {}
        raw_count, invalid_count, undecodable_count = _decode_lines_into(
            io.BytesIO(raw_bytes),
            records=records,
            positions=positions,
            raw_count=0,
            invalid_count=0,
            undecodable_count=0,
            hasher=hasher,
            tolerate_undecodable=tolerate_undecodable,
            skip_invalid_encoding=skip_invalid_encoding,
            copy_on_update=False,
        )
        actual_size = len(raw_bytes)
        entry = CachedRunIndex(
            stat_sig=(
                fd_stat.st_dev,
                fd_stat.st_ino,
                actual_size,
                fd_stat.st_mtime_ns,
                fd_stat.st_ctime_ns,
            ),
            size=actual_size,
            tail_bytes=raw_bytes[-_TAIL_VERIFY_BYTES:] if actual_size > 0 else b"",
            ends_with_newline=raw_bytes.endswith(b"\n"),
            sha256_state=hasher,
            digest=f"sha256:{hasher.hexdigest()}",
            records=records,
            positions=positions,
            raw_count=raw_count,
            invalid_count=invalid_count,
            undecodable_count=undecodable_count,
        )
        with _CACHE_LOCK:
            _CACHE[cache_key] = entry
            _CACHE.move_to_end(cache_key)
            while len(_CACHE) > _MAX_CACHE_ENTRIES:
                _CACHE.popitem(last=False)
        return entry
