"""Content-free, stat-validated inbox index and bounded scan cache for Lark event inboxes."""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Collection, Mapping
import json
import os
from pathlib import Path
from threading import Lock
from typing import Any

from .private_json import write_private_json_atomic

INBOX_INDEX_SCHEMA_VERSION = "lark_event_inbox_index_v1"
INBOX_INDEX_FILENAME = "event-index.v1.cache"
_MEMORY_CACHE_MAX_ENTRIES = 65_536

_MEMORY_CACHE_LOCK = Lock()
_MEMORY_CACHE: OrderedDict[tuple[str, str, int, int], tuple[bool, dict[str, Any] | None]] = OrderedDict()

_SUMMARY_SCALAR_KEYS = (
    "event_id",
    "message_id",
    "create_time",
    "sender_type",
    "sender_id",
    "parent_id",
    "root_id",
    "thread_id",
    "attachment_count",
    "reply_context_verified",
    "reply_to_bot",
    "addressed_to_bot",
    "mentioned",
    "historical_context_only",
    "worker_co_addressed",
    "bot_loop_guarded",
    "bot_loop_guard_reason",
    "bot_loop_admitted",
    "bot_loop_admitted_recipient",
    "live_mention_received_at_ms",
)


def clear_inbox_index_memory_cache() -> None:
    """Clear the bounded in-process file summary cache (primarily for tests)."""
    with _MEMORY_CACHE_LOCK:
        _MEMORY_CACHE.clear()


def summarize_inbox_event(event: Mapping[str, Any]) -> dict[str, Any]:
    """Project one parsed event into a content-free summary for sorting and filtering."""
    summary: dict[str, Any] = {}
    for key in _SUMMARY_SCALAR_KEYS:
        if key in event:
            summary[key] = event[key]
    mentions = event.get("mentions")
    if isinstance(mentions, list):
        summary["mentions"] = mentions
    elif "mentioned" not in event:
        content = str(event.get("content") or "")
        if "@" in content:
            summary["needs_content_mention_check"] = True
    return summary


def _sidecar_path(inbox: Path) -> Path:
    return inbox / ".state" / INBOX_INDEX_FILENAME


def _load_sidecar_entries(inbox: Path) -> dict[str, tuple[int, int, bool, dict[str, Any] | None]]:
    path = _sidecar_path(inbox)
    try:
        if path.is_symlink() or not path.is_file():
            return {}
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return {}
    if not isinstance(raw, dict) or raw.get("schema_version") != INBOX_INDEX_SCHEMA_VERSION:
        return {}
    raw_entries = raw.get("entries")
    if not isinstance(raw_entries, dict):
        return {}
    parsed: dict[str, tuple[int, int, bool, dict[str, Any] | None]] = {}
    for name, item in raw_entries.items():
        if not isinstance(name, str) or not isinstance(item, list) or len(item) != 4:
            continue
        mtime_ns, size, valid, summary = item
        if (
            type(mtime_ns) is not int
            or type(size) is not int
            or type(valid) is not bool
            or (valid and not isinstance(summary, dict))
            or (not valid and summary is not None)
        ):
            continue
        if valid and (not isinstance(summary.get("message_id"), str) or not isinstance(summary.get("create_time"), str)):
            continue
        parsed[name] = (mtime_ns, size, valid, summary)
    return parsed


def _write_sidecar_entries(
    inbox: Path,
    entries: Mapping[str, tuple[int, int, bool, dict[str, Any] | None]],
) -> None:
    path = _sidecar_path(inbox)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(path.parent, 0o700)
        payload = {
            "schema_version": INBOX_INDEX_SCHEMA_VERSION,
            "entries": {
                name: [mtime_ns, size, valid, summary]
                for name, (mtime_ns, size, valid, summary) in entries.items()
            },
        }
        write_private_json_atomic(path, payload)
    except OSError:
        return


def _cache_get(key: tuple[str, str, int, int]) -> tuple[bool, dict[str, Any] | None] | None:
    with _MEMORY_CACHE_LOCK:
        hit = _MEMORY_CACHE.get(key)
        if hit is not None:
            _MEMORY_CACHE.move_to_end(key)
        return hit


def _cache_put(key: tuple[str, str, int, int], value: tuple[bool, dict[str, Any] | None]) -> None:
    with _MEMORY_CACHE_LOCK:
        _MEMORY_CACHE[key] = value
        _MEMORY_CACHE.move_to_end(key)
        while len(_MEMORY_CACHE) > _MEMORY_CACHE_MAX_ENTRIES:
            _MEMORY_CACHE.popitem(last=False)


def scan_inbox_summaries(
    inbox: Path,
    *,
    ignored_names: Collection[str],
    event_loader: Callable[[Path], dict[str, Any] | None],
    write_sidecar: bool = False,
) -> tuple[dict[str, tuple[dict[str, Any], Path]], int]:
    """Scan an inbox directory with stat-validated memory + optional sidecar summaries.

    Read-only callers pass ``write_sidecar=False`` so no files are ever created
    or mutated on read paths. Any new, modified, or removed file is immediately
    re-verified against live ``os.scandir`` stat metadata.
    """
    if not inbox.is_dir():
        return {}, 0
    ignored = frozenset(ignored_names)
    dir_entries: list[tuple[str, Path, int, int]] = []
    try:
        with os.scandir(inbox) as iterator:
            for entry in iterator:
                name = entry.name
                if not name.endswith(".json") or name in ignored:
                    continue
                try:
                    if not entry.is_file(follow_symlinks=True):
                        continue
                    stat_result = entry.stat(follow_symlinks=True)
                except OSError:
                    continue
                dir_entries.append((name, Path(entry.path), stat_result.st_mtime_ns, stat_result.st_size))
    except OSError:
        return {}, 0

    dir_entries.sort(key=lambda item: item[0])
    inbox_key = str(inbox.resolve())
    sidecar: dict[str, tuple[int, int, bool, dict[str, Any] | None]] | None = None
    sidecar_loaded = False
    fresh_sidecar_entries: dict[str, tuple[int, int, bool, dict[str, Any] | None]] = {}
    sidecar_dirty = False

    events: dict[str, tuple[dict[str, Any], Path]] = {}
    invalid_count = 0

    for name, path, mtime_ns, size in dir_entries:
        cache_key = (inbox_key, name, mtime_ns, size)
        cached = _cache_get(cache_key)
        if cached is not None:
            valid, summary = cached
            if write_sidecar:
                if not sidecar_loaded:
                    sidecar = _load_sidecar_entries(inbox)
                    sidecar_loaded = True
                assert sidecar is not None
                sc_entry = sidecar.get(name)
                if sc_entry is None or sc_entry[0] != mtime_ns or sc_entry[1] != size:
                    sidecar_dirty = True
                fresh_sidecar_entries[name] = (mtime_ns, size, valid, summary)
        else:
            if not sidecar_loaded:
                sidecar = _load_sidecar_entries(inbox)
                sidecar_loaded = True
            assert sidecar is not None
            sc_entry = sidecar.get(name)
            if sc_entry is not None and sc_entry[0] == mtime_ns and sc_entry[1] == size:
                valid, summary = sc_entry[2], sc_entry[3]
                _cache_put(cache_key, (valid, summary))
                if write_sidecar:
                    fresh_sidecar_entries[name] = sc_entry
            else:
                loaded = event_loader(path)
                if loaded is None:
                    valid, summary = False, None
                else:
                    valid, summary = True, summarize_inbox_event(loaded)
                _cache_put(cache_key, (valid, summary))
                if write_sidecar:
                    fresh_sidecar_entries[name] = (mtime_ns, size, valid, summary)
                    sidecar_dirty = True

        if not valid or summary is None:
            invalid_count += 1
            continue
        message_id = summary["message_id"]
        if message_id not in events:
            events[message_id] = (summary, path)

    if write_sidecar:
        if not sidecar_loaded:
            sidecar = _load_sidecar_entries(inbox)
        assert sidecar is not None
        if sidecar_dirty or len(sidecar) != len(fresh_sidecar_entries):
            _write_sidecar_entries(inbox, fresh_sidecar_entries)

    return events, invalid_count
