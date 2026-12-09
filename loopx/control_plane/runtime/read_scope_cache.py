"""Opt-in request-scoped read cache for read-only Goal portfolio collection.

Active only while inside ``portfolio_read_cache_scope()``. Outside that scope
all lookups are no-ops, preserving fresh authoritative reads for mutations,
admissions, and standalone status/quota calls. Cached payloads are deep-copied
on store and read so caller mutations never pollute subsequent hits, and all
entries are discarded automatically on scope exit (zero cross-request
staleness).
"""

from __future__ import annotations

import copy
import json
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from threading import Lock
from typing import Any

CanonicalSnapshotCacheKey = tuple[
    str,
    str,
    bool,
    tuple[str, ...] | None,
    str | None,
]
SharedWorkSourceCacheKey = tuple[str, str]


class PortfolioReadCache:
    """Thread-safe request-scoped cache for read-only portfolio sub-reads."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._closed = False
        self._canonical_snapshots: dict[CanonicalSnapshotCacheKey, dict[str, Any]] = {}
        self._shared_work_sources: dict[SharedWorkSourceCacheKey, dict[str, Any]] = {}

    def get_canonical_snapshot(
        self, key: CanonicalSnapshotCacheKey
    ) -> dict[str, Any] | None:
        with self._lock:
            if self._closed:
                return None
            cached = self._canonical_snapshots.get(key)
        return copy.deepcopy(cached) if cached is not None else None

    def put_canonical_snapshot(
        self, key: CanonicalSnapshotCacheKey, value: dict[str, Any]
    ) -> None:
        stored = copy.deepcopy(value)
        with self._lock:
            if not self._closed:
                self._canonical_snapshots[key] = stored

    def get_shared_work_source(
        self, key: SharedWorkSourceCacheKey
    ) -> dict[str, Any] | None:
        with self._lock:
            if self._closed:
                return None
            cached = self._shared_work_sources.get(key)
        return copy.deepcopy(cached) if cached is not None else None

    def put_shared_work_source(
        self, key: SharedWorkSourceCacheKey, value: dict[str, Any]
    ) -> None:
        stored = copy.deepcopy(value)
        with self._lock:
            if not self._closed:
                self._shared_work_sources[key] = stored

    def clear(self) -> None:
        with self._lock:
            self._closed = True
            self._canonical_snapshots.clear()
            self._shared_work_sources.clear()


_ACTIVE_PORTFOLIO_READ_CACHE: ContextVar[PortfolioReadCache | None] = ContextVar(
    "loopx_portfolio_read_cache",
    default=None,
)


def active_portfolio_read_cache() -> PortfolioReadCache | None:
    """Return the active request-scoped portfolio read cache, or None."""
    return _ACTIVE_PORTFOLIO_READ_CACHE.get()


@contextmanager
def portfolio_read_cache_scope(*, isolated: bool = False) -> Iterator[None]:
    """Activate an opt-in read-only cache scope and discard it on exit."""
    if not isolated and _ACTIVE_PORTFOLIO_READ_CACHE.get() is not None:
        yield
        return
    cache = PortfolioReadCache()
    token = _ACTIVE_PORTFOLIO_READ_CACHE.set(cache)
    try:
        yield
    finally:
        _ACTIVE_PORTFOLIO_READ_CACHE.reset(token)
        cache.clear()


def canonical_snapshot_cache_key(
    *,
    runtime_root: str,
    goal_id: str,
    include_leases: bool,
    lease_todo_ids: set[str] | None,
    projection_readback: Mapping[str, Any] | None,
) -> CanonicalSnapshotCacheKey | None:
    """Build a deterministic cache key for ``read_canonical_snapshot``."""
    lease_ids_key: tuple[str, ...] | None = (
        None if lease_todo_ids is None else tuple(sorted(lease_todo_ids))
    )
    if projection_readback is None:
        projection_readback_key: str | None = None
    else:
        try:
            projection_readback_key = json.dumps(
                dict(projection_readback),
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
            )
        except (TypeError, ValueError):
            return None
    return (
        runtime_root,
        goal_id,
        bool(include_leases),
        lease_ids_key,
        projection_readback_key,
    )


def shared_work_source_cache_key(
    *,
    goal_id: str,
    runtime_root: Path,
) -> SharedWorkSourceCacheKey:
    """Build a deterministic cache key for ``goal.shared_goal_work_source.read``."""
    return (
        goal_id,
        str(runtime_root.expanduser().resolve(strict=False)),
    )
