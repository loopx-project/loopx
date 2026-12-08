"""Stat-keyed bounded LRU cache for read-only run-index decoding.

Only ``include_artifact_status=False`` reads enter this cache, because artifact
availability (``json_exists`` / ``markdown_exists``) observes external files on
disk that can change without touching ``index.jsonl``. Callers always receive a
fresh list of shallow-copied record dicts so in-place mutations never corrupt
cached entries, and missing files or decode errors are never cached.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from threading import Lock

from .run_index_duplicates import index_identity

_MAX_CACHE_ENTRIES = 64
_StatIdentity = tuple[int, int, int, int]
_IndexCacheKey = tuple[str, int, int, int, int, bool, bool]


@dataclass(frozen=True, slots=True)
class DecodedIndexSnapshot:
    records: list[dict[str, object]]
    raw_count: int
    digest: str | None
    invalid_count: int = 0
    undecodable_count: int = 0


@dataclass(frozen=True, slots=True)
class _CachedIndexEntry:
    records: tuple[dict[str, object], ...]
    raw_count: int
    digest: str
    invalid_count: int
    undecodable_count: int


_CACHE_LOCK = Lock()
_CACHE: OrderedDict[_IndexCacheKey, _CachedIndexEntry] = OrderedDict()


def _stat_identity(info: os.stat_result) -> _StatIdentity:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def _resolved_path_key(path: Path) -> str:
    return os.fspath(path.expanduser().resolve(strict=False))


def _lookup_cached(key: _IndexCacheKey) -> DecodedIndexSnapshot | None:
    with _CACHE_LOCK:
        entry = _CACHE.get(key)
        if entry is None:
            return None
        _CACHE.move_to_end(key)
    return DecodedIndexSnapshot(
        records=[dict(record) for record in entry.records],
        raw_count=entry.raw_count,
        digest=entry.digest,
        invalid_count=entry.invalid_count,
        undecodable_count=entry.undecodable_count,
    )


def _store_cached(key: _IndexCacheKey, entry: _CachedIndexEntry) -> None:
    with _CACHE_LOCK:
        _CACHE[key] = entry
        _CACHE.move_to_end(key)
        while len(_CACHE) > _MAX_CACHE_ENTRIES:
            _CACHE.popitem(last=False)


def clear_index_snapshot_cache() -> None:
    """Clear all cached decoded run-index snapshots."""
    with _CACHE_LOCK:
        _CACHE.clear()


def load_decoded_index_snapshot(
    path: Path,
    *,
    use_cache: bool,
    tolerate_undecodable: bool = False,
    skip_invalid_encoding: bool = False,
) -> DecodedIndexSnapshot:
    """Decode ``index.jsonl`` with optional stat-validated LRU caching."""
    resolved_key: str | None = None
    if use_cache:
        try:
            current_stat = os.stat(path)
        except FileNotFoundError:
            return DecodedIndexSnapshot(records=[], raw_count=0, digest=None)
        except OSError:
            current_stat = None
        if current_stat is not None and stat.S_ISREG(current_stat.st_mode):
            resolved_key = _resolved_path_key(path)
            cache_key: _IndexCacheKey = (
                resolved_key,
                *_stat_identity(current_stat),
                tolerate_undecodable,
                skip_invalid_encoding,
            )
            cached = _lookup_cached(cache_key)
            if cached is not None:
                return cached

    try:
        stream = path.open("rb")
    except FileNotFoundError:
        return DecodedIndexSnapshot(records=[], raw_count=0, digest=None)

    records: list[dict[str, object]] = []
    positions: dict[tuple[str, str, str], int] = {}
    raw_count = 0
    invalid_count = 0
    undecodable_count = 0
    digest = hashlib.sha256()

    with stream:
        before_stat = os.fstat(stream.fileno()) if use_cache else None
        for encoded_line in stream:
            digest.update(encoded_line)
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
            # These are observations, never persisted index authority.
            item.pop("json_exists", None)
            item.pop("markdown_exists", None)
            if key in positions:
                records[positions[key]].update(item)
            else:
                positions[key] = len(records)
                records.append(item)

        digest_value = f"sha256:{digest.hexdigest()}"
        if (
            use_cache
            and invalid_count == 0
            and undecodable_count == 0
            and before_stat is not None
            and stat.S_ISREG(before_stat.st_mode)
        ):
            after_stat = os.fstat(stream.fileno())
            try:
                path_stat: os.stat_result | None = os.stat(path)
            except OSError:
                path_stat = None
            before_identity = _stat_identity(before_stat)
            if (
                path_stat is not None
                and _stat_identity(after_stat) == before_identity
                and _stat_identity(path_stat) == before_identity
            ):
                resolved_path = resolved_key or _resolved_path_key(path)
                store_key: _IndexCacheKey = (
                    resolved_path,
                    *before_identity,
                    tolerate_undecodable,
                    skip_invalid_encoding,
                )
                _store_cached(
                    store_key,
                    _CachedIndexEntry(
                        records=tuple(dict(record) for record in records),
                        raw_count=raw_count,
                        digest=digest_value,
                        invalid_count=invalid_count,
                        undecodable_count=undecodable_count,
                    ),
                )

    return DecodedIndexSnapshot(
        records=records,
        raw_count=raw_count,
        digest=digest_value,
        invalid_count=invalid_count,
        undecodable_count=undecodable_count,
    )
