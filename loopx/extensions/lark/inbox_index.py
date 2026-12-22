"""Disposable file metadata for the Lark inbox. Only ingest may save a snapshot."""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any, NamedTuple

from ...file_lock import write_json_atomic
from .identity_shapes import LARK_MESSAGE_ID_PATTERN

INBOX_INDEX_FILENAME = "event-index.v1.cache"


def _stamp(st: os.stat_result) -> str:
    # A restored or replaced file can retain both mtime and size.
    return f"{st.st_dev}:{st.st_ino}:{st.st_ctime_ns}:{st.st_mtime_ns}:{st.st_size}"


class _Entry(NamedTuple):
    stamp: str
    created: str
    ambient_attachments: int | None


class CaptureFiles:
    """Reuse verified canonical names, ordering keys and ambient attachment counts.

    Never cache errors, identities from legacy filenames, sender information,
    mention evidence, message content or a decision about pending work.
    """

    def __init__(self, inbox: Path, config_file: Path) -> None:
        self.inbox = inbox
        self.config_file = config_file
        self.cache = inbox / ".state" / INBOX_INDEX_FILENAME
        self.entries: dict[str, _Entry] = {}

    def _read(self) -> dict[str, Any]:
        try:
            if self.cache.parent.is_symlink() or self.cache.is_symlink():
                return {}
            payload = json.loads(self.cache.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return payload if isinstance(payload, dict) else {}

    @staticmethod
    def _ambient_count(event: Mapping[str, Any]) -> int | None:
        # A missing count always forces a live read. Never retain a grant,
        # reply, mention or a conclusion about whether a turn is due.
        if event.get("addressed_to_bot") is False and event.get("reply_to_bot") is False:
            return event["attachment_count"]
        return None

    def scan(
        self, load: Callable[[Path], Mapping[str, Any] | None],
    ) -> Iterator[tuple[Path, str, str] | None]:
        previous = self._read()
        try:
            with os.scandir(self.inbox) as stream:
                files = sorted((e for e in stream if e.name.endswith(".json")), key=lambda e: e.name)
        except FileNotFoundError:
            return
        for entry in files:
            path = self.inbox / entry.name
            if entry.name == "processed.json" or path == self.config_file:
                continue
            try:
                if not entry.is_file():
                    yield None
                    continue
                stamp = _stamp(entry.stat())
            except OSError:
                yield None
                continue
            mid = path.stem
            cached = previous.get(mid)
            if (
                isinstance(cached, list) and len(cached) == 3 and cached[0] == stamp
                and isinstance(cached[1], str) and len(cached[1]) <= 40
                and LARK_MESSAGE_ID_PATTERN.fullmatch(mid)
            ):
                created = cached[1]
                count = cached[2]
                if type(count) is not int or not 0 <= count <= 50:
                    count = None
            else:
                event = load(path)
                if event is None:
                    yield None
                    continue
                mid, created = event["message_id"], event["create_time"]
                count = self._ambient_count(event)
            if entry.name == f"{mid}.json":
                self.entries[mid] = _Entry(stamp, created, count)
            yield path, mid, created

    def unchanged(self, path: Path) -> bool:
        """Revalidate a canonical source before reusing its scan-time read."""
        entry = self.entries.get(path.stem)
        try:
            return entry is not None and entry.stamp == _stamp(path.stat())
        except OSError:
            return False

    def record_write(self, path: Path, event: Mapping[str, Any]) -> None:
        """Called under the existing writer lock, immediately after atomic capture."""
        try:
            self.entries[event["message_id"]] = _Entry(
                _stamp(path.stat()), event["create_time"], self._ambient_count(event),
            )
        except OSError:
            pass

    def save(self) -> None:
        try:
            if not self.cache.parent.is_symlink() and not self.cache.is_symlink():
                write_json_atomic(self.cache, self.entries, mode=0o600, directory_mode=0o700,
                                  fsync_directory=True, separators=(",", ":"))
        except (OSError, ValueError):
            pass  # A cache failure cannot invalidate a committed event.
