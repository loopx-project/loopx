"""Revision-bound chat replay cache and event stream mixin backed by TypeScript storage."""
from __future__ import annotations

from bisect import bisect_right
from contextlib import contextmanager, suppress
import json
import os
from pathlib import Path
import threading
from typing import TYPE_CHECKING, Any, Iterator, Protocol
import uuid

from ..control_plane.effect_runtime import effect_runtime_request_scope
from ..file_lock import exclusive_cross_runtime_file_lock
from .ingress_common import chat_store_transact, store_cache_dropper, track_held_chat_lock

EventKey = tuple[str, str]
EventRevision = tuple[int, int, int] | None
EventRows = list[dict[str, Any]]

MAX_COMPACTED_STEP_OUTCOMES = 80
TERMINAL_CACHE_MAX_TURNS = 8
TERMINAL_CACHE_MAX_ROWS = 4096
TERMINAL_CACHE_MAX_ENCODED_BYTES = 2 * 1024 * 1024


def _compacted_rows(rows: EventRows, replay_only: set[str], terminal: set[str]) -> EventRows:
    raw = chat_store_transact(
        Path("."), "event.compact_rows",
        {"rows": rows, "replay_only": sorted(replay_only), "terminal": sorted(terminal)},
    ).get("rows")
    return raw if isinstance(raw, list) else []


class ChatEventCache:
    def __init__(self, lock: threading.RLock) -> None:
        self._lock = lock
        self._entries: dict[EventKey, tuple[EventRevision, EventRows]] = {}
        self._finished: dict[EventKey, tuple[int, int]] = {}

    def get(self, key: EventKey, revision: EventRevision) -> EventRows | None:
        with self._lock:
            entry = self._entries.get(key)
            return entry[1] if entry is not None and entry[0] == revision else None

    def put(self, key: EventKey, revision: EventRevision, rows: EventRows) -> None:
        with self._lock:
            self._finished.pop(key, None)
            self._entries[key] = (revision, rows)

    def drop(self, key: EventKey) -> None:
        with self._lock:
            self._entries.pop(key, None)
            self._finished.pop(key, None)

    def retain_terminal(self, key: EventKey, rows: EventRows) -> None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None or entry[1] is not rows:
                return
            self._finished.pop(key, None)
            self._finished[key] = (len(rows), entry[0][1] if entry[0] else 0)
            while (len(self._finished) > TERMINAL_CACHE_MAX_TURNS
                   or sum(w[0] for w in self._finished.values()) > TERMINAL_CACHE_MAX_ROWS
                   or sum(w[1] for w in self._finished.values()) > TERMINAL_CACHE_MAX_ENCODED_BYTES):
                self.drop(next(iter(self._finished)))


class ChatEventStreamMixin:
    if TYPE_CHECKING:
        root: Path
        sessions_root: Path
        _event_lock: threading.RLock
        _event_cache: ChatEventCache
        _event_pending: dict[EventKey, list[tuple[dict[str, Any], str]]]

        def _event_path(self, session_id: str, turn_id: str) -> Path: ...
        def _event_flush_lock(self, key: EventKey) -> threading.Lock: ...

    def _event_rows_locked(self, session_id: str, turn_id: str) -> EventRows:
        from . import store as _store

        key, path = (session_id, turn_id), self._event_path(session_id, turn_id)
        revision = self._event_revision(path)
        if (rows := self._event_cache.get(key, revision)) is None:
            rows = _store._read_jsonl(path)
            self._event_cache.put(key, revision, rows)
        return rows

    @staticmethod
    def _event_revision(path: Path) -> EventRevision:
        try:
            st = path.stat()
        except OSError:
            return None
        return st.st_ino, st.st_size, st.st_mtime_ns

    def append_completed_response_events(
        self, session_id: str, turn_id: str, *, response: dict[str, Any],
        terminal_metadata: dict[str, Any] | None = None, idempotent: bool = False,
    ) -> None:
        """Emit the canonical structured-response events via the TypeScript store."""
        self.flush_events(session_id, turn_id)
        chat_store_transact(
            self.root.parent, "event.append_completed_response",
            {"session_id": session_id, "turn_id": turn_id, "response": response,
             "terminal_metadata": terminal_metadata, "idempotent": idempotent},
            number_source=response, drop_cache=store_cache_dropper(self),
        )
        self._event_cache.drop((session_id, turn_id))

    def append_event(
        self, session_id: str, turn_id: str, *, kind: str, payload: dict[str, Any], buffered: bool = False,
    ) -> dict[str, Any]:
        from . import store as _store

        event = {"schema_version": _store.CHAT_EVENT_SCHEMA_VERSION, "kind": str(kind),
                 "created_at": _store.utc_now(), "payload": payload}
        with self._event_lock:
            self._event_pending.setdefault((session_id, turn_id), []).append((event, uuid.uuid4().hex))
        if not buffered:
            self.flush_events(session_id, turn_id)
        return event

    def _flush_pending_events_under_lock(self, session_id: str, turn_id: str, *, defer_if_busy: bool = False) -> int:
        key, path = (session_id, turn_id), self._event_path(session_id, turn_id)
        flushed = 0
        while True:
            with self._event_lock:
                pending = self._event_pending.pop(key, [])
            if not pending:
                return flushed
            wire = [{**ev, "_append_id": aid} for ev, aid in pending]
            try:
                resp = chat_store_transact(
                    self.root.parent, "event.append_batch",
                    {"session_id": session_id, "turn_id": turn_id, "events": wire, "defer_if_busy": defer_if_busy},
                    held_lock_paths=(path,), number_source={"events": wire},
                )
            except Exception:
                self._event_cache.drop(key)
                with self._event_lock:
                    later = self._event_pending.get(key, [])
                    self._event_pending[key] = [*pending, *later]
                raise
            committed = resp.get("events")
            if isinstance(committed, list):
                by_id = {r["_append_id"]: r for r in committed if isinstance(r, dict) and isinstance(r.get("_append_id"), str)}
                for ev, aid in pending:
                    if (row := by_id.get(aid)) is not None:
                        ev["event_id"], ev["sequence"] = row["event_id"], row["sequence"]
            self._event_cache.drop(key)
            raw_appended = resp.get("appended_count")
            flushed += int(raw_appended) if type(raw_appended) is int else len(pending)

    def flush_events(self, session_id: str, turn_id: str, *, defer_if_busy: bool = False) -> int:
        """Persist queued events in one ordered TypeScript append transaction."""
        key = (session_id, turn_id)
        with self._event_flush_lock(key):
            with self._event_lock:
                if not self._event_pending.get(key):
                    return 0
            return self._flush_pending_events_under_lock(session_id, turn_id, defer_if_busy=defer_if_busy)

    @contextmanager
    def locked_turn_events(self, session_id: str, turn_id: str) -> Iterator[Path]:
        """Hold event flush and cross-runtime file locks across flush, archive copy, and live removal."""
        key, path = (session_id, turn_id), self._event_path(session_id, turn_id)
        with (self._event_flush_lock(key),
              exclusive_cross_runtime_file_lock(path, agent_id="loopx-chat", operation="append_chat_events"),
              track_held_chat_lock(path)):
            self._flush_pending_events_under_lock(session_id, turn_id)
            yield path

    def events_after(
        self, session_id: str, turn_id: str, event_id: str | None, *,
        terminal_kind: str | None = None, awaiting_terminal: bool = False,
    ) -> EventRows:
        """Read the suffix; a pending reader may recover the verified terminal covered by its cursor."""
        from . import store as _store

        try:
            after = int(event_id or 0)
        except ValueError:
            after = 0
        self.flush_events(session_id, turn_id)
        key, path = (session_id, turn_id), self._event_path(session_id, turn_id)
        if (rows := self._event_cache.get(key, self._event_revision(path))) is None:
            with exclusive_cross_runtime_file_lock(path, agent_id="loopx-chat", operation="read_chat_events"):
                rows = self._event_rows_locked(session_id, turn_id)
        start = bisect_right(rows, after, key=lambda row: int(row.get("sequence") or 0))
        if rows and rows[-1].get("kind") in _store.TERMINAL_EVENT_KINDS:
            self._event_cache.retain_terminal(key, rows)
        recovered = None
        if (rows and after > 0 and terminal_kind in _store.TERMINAL_EVENT_KINDS
                and (awaiting_terminal or after > int(rows[-1]["sequence"]))):
            idx = next((i for i in reversed(range(len(rows))) if rows[i].get("kind") in _store.TERMINAL_EVENT_KINDS), None)
            if idx is not None and idx < start:
                end = rows[idx]
                if end.get("kind") == terminal_kind and end.get("event_id") == str(end.get("sequence")) and isinstance(end.get("payload"), dict):
                    recovered = {**end, "replay_after": event_id}
        result = [recovered] if recovered is not None else rows[start:]
        return [{k: v for k, v in row.items() if k != "_append_id"} for row in result]

    def recovery_events(self, session_id: str, turn_id: str, *, compaction_revision: object = None) -> EventRows:
        """Read complete evidence. A tolerant replay snapshot cannot authorize recovery."""
        from . import store as _store

        try:
            with self.locked_turn_events(session_id, turn_id) as path:
                rev = self._event_revision(path)
                if rev is None or compaction_revision is not None and compaction_revision != list(rev):
                    return []
                return _store._read_jsonl(path, raise_on_error=True, strict=True)
        except (OSError, ValueError):
            return []

    @effect_runtime_request_scope()
    def compact_completed_events(self, *, older_than_hours: float = 24.0) -> int:
        """Drop replay-only deltas directly in the TypeScript store."""
        with self._event_lock:
            pending_keys = list(self._event_pending)
        for sid, tid in pending_keys:
            self.flush_events(sid, tid)
        params: dict[str, object] = {"older_than_hours": float(older_than_hours), "page_size": 128}
        total = 0
        previous: tuple[bytes, ...] = ()
        while True:
            page = chat_store_transact(
                self.root.parent, "event.compact_completed", params, drop_cache=store_cache_dropper(self),
            )
            count = page.get("compacted")
            if type(count) is not int or count < 0:
                raise ValueError("invalid compaction result")
            total += count
            cursor = page.get("next_after")
            if cursor is None:
                return total
            if not isinstance(cursor, list) or len(cursor) != 2 or not all(isinstance(x, str) for x in cursor):
                raise ValueError("invalid compaction cursor")
            # Match the store's JavaScript string ordering, including non-BMP names.
            position = tuple(x.encode("utf-16-be") for x in cursor)
            if position <= previous:
                raise ValueError("compaction cursor did not advance")
            previous = position
            params = {**params, "after": cursor}

    def start_background_compaction(self) -> None:
        """Run startup replay-delta compaction off the critical HTTP readiness path."""
        threading.Thread(
            target=lambda: self._compact_quietly(), name="loopx-chat-startup-compaction", daemon=True,
        ).start()

    def _compact_quietly(self) -> None:
        with suppress(OSError):
            self.compact_completed_events()


class _RecoverableTurnStore(Protocol):
    root: Path
    def finalize_turn_completion(self, session_id: str, turn_id: str) -> object: ...


def recover_completing_turns(store: _RecoverableTurnStore) -> None:
    """Finalize interrupted ``completing`` turns discovered by TypeScript."""
    items = chat_store_transact(store.root.parent, "event.list_completing", {}).get("completing")
    if isinstance(items, list):
        for entry in items:
            if isinstance(entry, dict):
                store.finalize_turn_completion(str(entry["session_id"]), str(entry["turn_id"]))


def peek_turn_status(path: Path, *, max_bytes: int = 1024) -> str | None:
    """Decode top-level ``status`` from the JSON prefix without reading multi-MB attachments."""
    try:
        fd = os.open(path, os.O_RDONLY)
        try:
            raw = os.read(fd, max_bytes)
        finally:
            os.close(fd)
    except OSError:
        return None
    text, dec = raw.decode("utf-8", errors="ignore"), json.JSONDecoder()

    def skip(i: int) -> int:
        return len(text) - len(text[i:].lstrip(" \t\r\n"))

    idx = skip(0)
    if idx >= len(text) or text[idx] != "{":
        return None
    idx += 1
    while (idx := skip(idx)) < len(text) and text[idx] == '"':
        try:
            key, idx = dec.raw_decode(text, idx)
            if (idx := skip(idx)) >= len(text) or text[idx] != ":":
                return None
            val, idx = dec.raw_decode(text, skip(idx + 1))
        except json.JSONDecodeError:
            return None
        idx = skip(idx)
        if key == "status" and isinstance(val, str):
            return val if idx < len(text) and text[idx] in ",}" else None
        if idx >= len(text) or text[idx] != ",":
            return None
        idx += 1
    return None
