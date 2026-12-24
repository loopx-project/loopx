"""Bounded snapshots for read-only history transport.

Short-lived, server-local pages do not own Todo or Goal state.
"""
from collections import OrderedDict
import json
from secrets import token_urlsafe
from threading import Lock
from time import monotonic


class CompletedTodoPages:
    page_size = 40
    max_snapshots = 8
    ttl_seconds = 300
    max_cache_bytes = 16 * 1024 * 1024

    def __init__(self) -> None:
        self._snapshots = OrderedDict()
        self._lock = Lock()

    def page(self, *, scope, cursor, load):
        # A slow source must not hold up unrelated cached pages.
        if not cursor:
            rows = load()
            size = len(json.dumps(rows, ensure_ascii=False).encode("utf-8"))
            if size > self.max_cache_bytes:
                raise ValueError("history_snapshot_too_large")
        with self._lock:
            now = monotonic()
            for key, (created, _, _, _) in list(self._snapshots.items()):
                if now - created >= self.ttl_seconds:
                    del self._snapshots[key]
            if cursor:
                try:
                    key, raw_offset = cursor.split(":")
                    offset = int(raw_offset)
                    _, saved_scope, rows, _ = self._snapshots[key]
                    if saved_scope != scope or offset < 0 or offset % self.page_size or offset >= len(rows):
                        raise ValueError()
                except (ValueError, KeyError):
                    raise ValueError("history_cursor_expired") from None
            else:
                key, offset = token_urlsafe(18), 0
                while self._snapshots and (len(self._snapshots) >= self.max_snapshots or sum(snapshot[3] for snapshot in self._snapshots.values()) + size > self.max_cache_bytes):
                    self._snapshots.popitem(last=False)
                self._snapshots[key] = (now, scope, rows, size)
            end = offset + self.page_size
            return {
                "ok": True,
                "items": rows[offset:end],
                "total": len(rows),
                "next_cursor": f"{key}:{end}" if end < len(rows) else None,
            }
