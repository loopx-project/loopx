"""Revision-bound chat replay snapshots and event stream mixin for ``ChatSessionStore``."""
from __future__ import annotations

from bisect import bisect_right
from contextlib import suppress
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import threading
from typing import TYPE_CHECKING, Any, Protocol
import uuid

from ..file_lock import exclusive_file_lock
from .journal import CompactedEventAppends, decode_chat_event_journal

EventKey = tuple[str, str]
EventFileRevision = tuple[int, int, int, int]
EventRevision = EventFileRevision | None
EventRows = list[dict[str, Any]]

# These bound terminal retention, not active history or peak decoding memory.
MAX_COMPACTED_STEP_OUTCOMES = 80
TERMINAL_CACHE_MAX_TURNS = 8
TERMINAL_CACHE_MAX_ROWS = 4096
TERMINAL_CACHE_MAX_ENCODED_BYTES = 2 * 1024 * 1024


def _event_revision_from_stat(stat: os.stat_result) -> EventFileRevision:
    return stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _read_event_bytes(path: Path) -> tuple[bytes, EventRevision]:
    try:
        with path.open("rb") as stream:
            before = _event_revision_from_stat(os.fstat(stream.fileno()))
            raw_bytes = stream.read()
            after = _event_revision_from_stat(os.fstat(stream.fileno()))
    except FileNotFoundError:
        return b"", None
    if before != after or len(raw_bytes) != before[1]:
        raise OSError("Chat event journal changed while reading")
    return raw_bytes, before


def _read_event_snapshot(
    path: Path, *, strict: bool = False,
) -> tuple[EventRows, EventRevision, CompactedEventAppends | None]:
    raw_bytes, revision = _read_event_bytes(path)
    rows, compacted = decode_chat_event_journal(raw_bytes.split(b"\n"), strict=strict)
    return rows, revision, compacted


def _read_compactable_event_rows(path: Path) -> tuple[EventRows, EventRevision, CompactedEventAppends | None]:
    rows, revision, compacted = _read_event_snapshot(path, strict=True)
    previous_sequence = 0
    for row in rows:
        sequence = row.get("sequence")
        kind = row.get("kind")
        if type(sequence) is not int or sequence <= previous_sequence or not isinstance(kind, str) or not kind:
            raise ValueError("invalid Chat event order or kind")
        previous_sequence = sequence
    return rows, revision, compacted


def _durable_by_append_id(
    rows: EventRows, compacted: CompactedEventAppends | None,
) -> dict[str, dict[str, Any]]:
    receipts = {
        append_id: {"event_id": str(sequence), "sequence": sequence}
        for append_id, sequence in compacted.sequences.items()
    } if compacted is not None else {}
    receipts.update((row["_append_id"], row) for row in rows if isinstance(row.get("_append_id"), str))
    return receipts


def _compacted_rows(rows: EventRows, replay_only: set[str], terminal: set[str]) -> EventRows:
    from ..presentation.codex_activity import terminal_step_outcome

    outcomes: dict[str, dict[str, Any]] = {}
    retained: EventRows = []
    for row in rows:
        kind = row.get("kind")
        if kind == "agent.phase":
            payload = row.get("payload")
            step = terminal_step_outcome(payload.get("step")) if isinstance(payload, dict) else None
            if step is not None:
                outcomes.pop(step["id"], None)
                outcomes[step["id"]] = step
                if len(outcomes) > MAX_COMPACTED_STEP_OUTCOMES:
                    del outcomes[next(iter(outcomes))]
        if kind in replay_only:
            continue
        if kind in terminal and outcomes:
            # Completion retries compare the original payload, so keep the checkpoint beside it.
            row = {**row, "step_outcomes": list(outcomes.values())}
        retained.append(row)
    return retained


class ChatEventCache:
    def __init__(self, lock: threading.RLock) -> None:
        self._lock = lock
        self._entries: dict[EventKey, tuple[EventRevision, EventRows, CompactedEventAppends | None]] = {}
        self._finished: dict[EventKey, tuple[int, int]] = {}

    def get(self, key: EventKey, revision: EventRevision) -> tuple[EventRows, CompactedEventAppends | None] | None:
        with self._lock:
            entry = self._entries.get(key)
            return (entry[1], entry[2]) if entry is not None and entry[0] == revision else None

    def put(
        self, key: EventKey, revision: EventRevision, rows: EventRows, compacted: CompactedEventAppends | None = None,
    ) -> None:
        with self._lock:
            self._finished.pop(key, None)
            self._entries[key] = (revision, rows, compacted)

    def drop(self, key: EventKey) -> None:
        with self._lock:
            self._entries.pop(key, None)
            self._finished.pop(key, None)

    def retain_terminal(self, key: EventKey, rows: EventRows) -> None:
        with self._lock:
            entry = self._entries.get(key)
            # An append or compaction can replace a snapshot while it is replayed.
            if entry is None or entry[1] is not rows:
                return
            revision = entry[0]
            self._finished.pop(key, None)
            self._finished[key] = (len(rows), revision[1] if revision else 0)
            while (
                len(self._finished) > TERMINAL_CACHE_MAX_TURNS
                or sum(weight[0] for weight in self._finished.values()) > TERMINAL_CACHE_MAX_ROWS
                or sum(weight[1] for weight in self._finished.values()) > TERMINAL_CACHE_MAX_ENCODED_BYTES
            ):
                self.drop(next(iter(self._finished)))


class ChatEventStreamMixin:
    if TYPE_CHECKING:
        sessions_root: Path
        _event_lock: threading.RLock
        _event_cache: ChatEventCache
        _event_pending: dict[EventKey, list[tuple[dict[str, Any], str]]]

        def _event_path(self, session_id: str, turn_id: str) -> Path: ...
        def _event_flush_lock(self, key: EventKey) -> threading.Lock: ...

    def _event_rows_locked(
        self, session_id: str, turn_id: str,
    ) -> tuple[EventRows, EventRevision, CompactedEventAppends | None]:
        key = (session_id, turn_id)
        path = self._event_path(session_id, turn_id)
        revision = self._event_revision(path)
        cached = self._event_cache.get(key, revision)
        if cached is not None:
            rows, compacted = cached
            return rows, revision, compacted
        rows, revision, compacted = _read_event_snapshot(path)
        if revision is not None:
            self._event_cache.put(key, revision, rows, compacted)
        return rows, revision, compacted

    @staticmethod
    def _event_revision(path: Path) -> EventRevision:
        try:
            return _event_revision_from_stat(path.stat())
        except OSError:
            return None

    def append_event(
        self,
        session_id: str,
        turn_id: str,
        *,
        kind: str,
        payload: dict[str, Any],
        buffered: bool = False,
    ) -> dict[str, Any]:
        from .. import chat_store as _store

        key = (session_id, turn_id)
        event = {
            "schema_version": _store.CHAT_EVENT_SCHEMA_VERSION,
            "kind": str(kind),
            "created_at": _store.utc_now(),
            "payload": payload,
        }
        with self._event_lock:
            self._event_pending.setdefault(key, []).append((event, uuid.uuid4().hex))
        if not buffered:
            self.flush_events(session_id, turn_id)
        return event

    def flush_events(self, session_id: str, turn_id: str, *, require_clean_source: bool = False) -> int:
        """Persist queued events in one ordered append and one data fsync."""
        from .. import chat_store as _store

        key = (session_id, turn_id)
        path = self._event_path(session_id, turn_id)
        flush_lock = self._event_flush_lock(key)
        flushed = 0
        with flush_lock:
            while True:
                with self._event_lock:
                    pending = self._event_pending.pop(key, [])
                if not pending:
                    return flushed
                try:
                    with exclusive_file_lock(path, agent_id="loopx-chat", operation="append_chat_events"):
                        append_started = False
                        try:
                            uncertain = any("sequence" in event for event, _ in pending)
                            if require_clean_source:
                                rows, source_revision, compacted = _read_compactable_event_rows(path)
                            elif uncertain:
                                rows, source_revision, compacted = _read_event_snapshot(path)
                            else:
                                rows, source_revision, compacted = self._event_rows_locked(session_id, turn_id)
                            # A failed append may already have persisted all or part of
                            # its batch. Match only this store's stable append ids; two
                            # otherwise identical events are still separate writes.
                            durable = _durable_by_append_id(rows, compacted) if uncertain else {}
                            # Allocate after the last persisted sequence under the same
                            # file lock. Compaction may leave gaps; another writer may
                            # have appended after a partial failed batch.
                            sequence = int(rows[-1].get("sequence") or 0) if rows else 0
                            if compacted is not None:
                                sequence = max(sequence, compacted.through)
                            to_append: EventRows = []
                            for event, append_id in pending:
                                committed = durable.get(append_id)
                                if committed is not None:
                                    event["event_id"] = committed["event_id"]
                                    event["sequence"] = committed["sequence"]
                                    continue
                                sequence += 1
                                event["event_id"] = str(sequence)
                                event["sequence"] = sequence
                                to_append.append({**event, "_append_id": append_id})
                            append_started = True
                            written_revision = _store._append_jsonl_rows(path, to_append, expected_revision=source_revision)
                            if (
                                written_revision is not None
                                and source_revision == _event_revision_from_stat(written_revision[0])
                                and not any(event["kind"] in _store.TERMINAL_EVENT_KINDS for event, _ in pending)
                            ):
                                self._event_cache.put(
                                    key, _event_revision_from_stat(written_revision[1]), [*rows, *to_append], compacted,
                                )
                            else:
                                self._event_cache.drop(key)
                        except Exception as exc:
                            if not append_started or isinstance(exc, _store.ChatJournalRevisionChanged):
                                raise
                            # Confirm visible writes before releasing the file lock:
                            # another store may compact old events before our retry.
                            try:
                                observed, _, receipts = _read_event_snapshot(path)
                                written = _durable_by_append_id(observed, receipts)
                            except (OSError, ValueError):
                                pass  # Keep all uncertain events for a later retry.
                            else:
                                remaining = []
                                for event, append_id in pending:
                                    committed = written.get(append_id)
                                    if committed is None:
                                        remaining.append((event, append_id))
                                    else:
                                        event["event_id"] = committed["event_id"]
                                        event["sequence"] = committed["sequence"]
                                pending = remaining
                            raise
                except Exception:
                    self._event_cache.drop(key)
                    with self._event_lock:
                        later = self._event_pending.get(key, [])
                        if pending or later:
                            self._event_pending[key] = [*pending, *later]
                        else:
                            self._event_pending.pop(key, None)
                    raise
                flushed += len(pending)

    def events_after(
        self, session_id: str, turn_id: str, event_id: str | None, *, terminal_kind: str | None = None,
        awaiting_terminal: bool = False,
    ) -> EventRows:
        """Read the suffix; a pending reader may recover the verified terminal covered by its cursor."""
        from .. import chat_store as _store

        try:
            after = int(event_id or 0)
        except ValueError:
            after = 0
        self.flush_events(session_id, turn_id)
        key = (session_id, turn_id)
        path = self._event_path(session_id, turn_id)
        revision = self._event_revision(path)
        cached = self._event_cache.get(key, revision)
        if cached is None:
            with exclusive_file_lock(path, agent_id="loopx-chat", operation="read_chat_events"):
                try:
                    rows, _, compacted = self._event_rows_locked(session_id, turn_id)
                except (OSError, ValueError):
                    self._event_cache.drop(key)
                    return []
        else:
            rows, compacted = cached
        # Relies on the sequence ordering maintained by flush_events and compaction;
        # gaps are valid, but inserting or rewriting rows must preserve that order.
        start = bisect_right(rows, after, key=lambda row: int(row.get("sequence") or 0))
        recovered = None
        if compacted is not None or (rows and rows[-1].get("kind") in _store.TERMINAL_EVENT_KINDS):
            self._event_cache.retain_terminal(key, rows)
        if rows and after > 0 and terminal_kind in _store.TERMINAL_EVENT_KINDS and (
            awaiting_terminal or after > int(rows[-1]["sequence"])
        ):
            # A restored terminal can be behind the cursor even when later diagnostics are ahead of it.
            terminal_index = next(
                (i for i in reversed(range(len(rows))) if rows[i].get("kind") in _store.TERMINAL_EVENT_KINDS), None
            )
            if terminal_index is not None and terminal_index < start:
                end = rows[terminal_index]
                if (end.get("kind") == terminal_kind and end.get("event_id") == str(end.get("sequence"))
                        and isinstance(end.get("payload"), dict)):
                    recovered = {**end, "replay_after": event_id}
        result = [recovered] if recovered is not None else rows[start:]
        return [
            {field: value for field, value in row.items() if field != "_append_id"}
            for row in result
        ]

    def compact_completed_events(self, *, older_than_hours: float = 24.0) -> int:
        """Drop replay-only deltas after the durable final message is old enough."""
        from .. import chat_store as _store

        cutoff = datetime.now(timezone.utc) - timedelta(hours=max(0.0, older_than_hours))
        compacted = 0
        try:
            session_entries = list(os.scandir(self.sessions_root))
        except OSError:
            return 0
        for session_entry in session_entries:
            if not session_entry.is_dir(follow_symlinks=False):
                continue
            session_id = session_entry.name
            turns_dir = Path(session_entry.path) / "turns"
            try:
                entries = list(os.scandir(turns_dir))
            except OSError:
                continue
            event_revisions: dict[str, EventRevision] = {}
            turn_entries: list[tuple[Path, int]] = []
            for entry in entries:
                name = entry.name
                if name.endswith(".events.jsonl"):
                    with suppress(OSError):
                        event_revisions[name[: -len(".events.jsonl")]] = _event_revision_from_stat(
                            entry.stat(follow_symlinks=False)
                        )
                elif name.endswith(".json"):
                    with suppress(OSError):
                        st = entry.stat(follow_symlinks=False)
                        turn_entries.append((Path(entry.path), st.st_size))
            for turn_path, turn_size in turn_entries:
                turn_id = turn_path.stem
                with self._event_lock:
                    has_pending = bool(self._event_pending.get((session_id, turn_id)))
                if not has_pending and _turn_already_compacted_for_revision(
                    turn_path, turn_size, event_revisions.get(turn_id)
                ):
                    continue
                turn = _store._read_json(turn_path)
                if turn.get("status") not in _store.TERMINAL_TURN_STATES:
                    continue
                completed = _store._instant(turn.get("completed_at"))
                if completed is None or completed > cutoff:
                    continue
                request = turn.get("loopx_request")
                if (
                    turn.get("status") == "failed"
                    and turn.get("origin") == "native_loopx"
                    and turn.get("loopx_execution") is True
                    and isinstance(request, dict)
                    and request.get("work_kind") == "monitor"
                ):
                    # Monitor recovery needs the original sequence and phase evidence.
                    continue
                try:
                    # Maintenance must not repair a damaged append tail.
                    self.flush_events(session_id, turn_id, require_clean_source=True)
                except (OSError, ValueError):
                    continue
                event_path = turn_path.with_name(f"{turn_id}.events.jsonl")
                revision = self._event_revision(event_path)
                if turn.get("event_compaction_revision") == list(revision or ()):
                    continue
                with exclusive_file_lock(event_path, agent_id="loopx-chat", operation="compact_chat_events"):
                    try:
                        rows, revision, receipts = _read_compactable_event_rows(event_path)
                    except (OSError, ValueError):
                        continue
                    retained = _compacted_rows(rows, _store.REPLAY_ONLY_EVENT_KINDS, _store.TERMINAL_EVENT_KINDS)
                    sequences = dict(receipts.sequences) if receipts is not None else {}
                    for row in rows:
                        if row["kind"] in _store.REPLAY_ONLY_EVENT_KINDS and isinstance(
                            append_id := row.get("_append_id"), str,
                        ):
                            sequences[append_id] = row["sequence"]
                    self._event_cache.drop((session_id, turn_id))
                    if len(retained) != len(rows):
                        through = max(rows[-1]["sequence"], receipts.through if receipts is not None else 0)
                        record = CompactedEventAppends(through, sequences).record()
                        try:
                            revision = _store._replace_jsonl(event_path, [record, *retained], expected_revision=revision)
                        except _store.ChatJournalRevisionChanged:
                            continue
                        compacted += 1
                        if revision is None:
                            continue
                with exclusive_file_lock(turn_path, agent_id="loopx-chat", operation="mark_chat_events_compacted"):
                    current = _store._read_json(turn_path)
                    if current.get("status") in _store.TERMINAL_TURN_STATES:
                        current["event_compaction_revision"] = list(revision or ())
                        _store._atomic_write_json(turn_path, current, preserve_mode=True)
        return compacted

    def start_background_compaction(self) -> None:
        """Run startup replay-delta compaction off the critical HTTP readiness path."""

        def _worker() -> None:
            with suppress(OSError):
                self.compact_completed_events()

        threading.Thread(
            target=_worker,
            name="loopx-chat-startup-compaction",
            daemon=True,
        ).start()


class _RecoverableTurnStore(Protocol):
    sessions_root: Path

    def finalize_turn_completion(self, session_id: str, turn_id: str) -> object: ...


def recover_completing_turns(store: _RecoverableTurnStore) -> None:
    """Finalize interrupted ``completing`` turns while skipping terminal payloads."""
    from .. import chat_store as _store

    try:
        session_entries = list(os.scandir(store.sessions_root))
    except OSError:
        return
    for session_entry in session_entries:
        if not session_entry.is_dir(follow_symlinks=False):
            continue
        turns_dir = Path(session_entry.path) / "turns"
        try:
            turn_entries = list(os.scandir(turns_dir))
        except OSError:
            continue
        for turn_entry in turn_entries:
            if not turn_entry.name.endswith(".json") or turn_entry.name.endswith(".events.jsonl"):
                continue
            path = Path(turn_entry.path)
            peeked = peek_turn_status(path)
            if peeked is not None and peeked != "completing":
                continue
            turn = _store._read_json(path)
            if (
                turn.get("schema_version") == _store.CHAT_TURN_SCHEMA_VERSION
                and turn.get("status") == "completing"
            ):
                store.finalize_turn_completion(str(turn["session_id"]), str(turn["turn_id"]))


def _json_string_end(text: str, quote_index: int) -> int:
    index = quote_index + 1
    length = len(text)
    while index < length:
        char = text[index]
        if char == "\\":
            index += 2
        elif char == '"':
            return index + 1
        else:
            index += 1
    return -1


def peek_turn_status(path: Path, *, max_bytes: int = 1024) -> str | None:
    """Decode top-level ``status`` from the JSON prefix without reading multi-MB attachments."""
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return None
    try:
        raw = os.read(fd, max_bytes)
    except OSError:
        return None
    finally:
        with suppress(OSError):
            os.close(fd)
    text = raw.decode("utf-8", errors="ignore")
    length = len(text)
    index = 0
    while index < length and text[index] in " \t\r\n":
        index += 1
    if index >= length or text[index] != "{":
        return None
    index += 1
    while index < length:
        while index < length and text[index] in " \t\r\n":
            index += 1
        if index >= length or text[index] != '"':
            return None
        key_end = _json_string_end(text, index)
        if key_end < 0:
            return None
        try:
            key = json.loads(text[index:key_end])
        except json.JSONDecodeError:
            return None
        index = key_end
        while index < length and text[index] in " \t\r\n":
            index += 1
        if index >= length or text[index] != ":":
            return None
        index += 1
        while index < length and text[index] in " \t\r\n":
            index += 1
        if index >= length:
            return None
        char = text[index]
        if char == '"':
            val_end = _json_string_end(text, index)
            if val_end < 0:
                return None
            try:
                value = json.loads(text[index:val_end])
            except json.JSONDecodeError:
                return None
            index = val_end
            if key == "status" and isinstance(value, str):
                while index < length and text[index] in " \t\r\n":
                    index += 1
                return value if index < length and text[index] in ",}" else None
        elif text.startswith("null", index) or text.startswith("true", index):
            index += 4
        elif text.startswith("false", index):
            index += 5
        elif char in "-0123456789":
            while index < length and text[index] in "-+0123456789.eE":
                index += 1
            if index >= length:
                return None
        else:
            return None
        while index < length and text[index] in " \t\r\n":
            index += 1
        if index < length and text[index] == ",":
            index += 1
        else:
            return None
    return None


def _turn_already_compacted_for_revision(
    turn_path: Path, turn_size: int, revision: EventRevision
) -> bool:
    """Fast tail check matching compact top-level ``event_compaction_revision``."""
    # A legacy marker omits change time and must be verified again.
    rev_text = ",".join(str(field) for field in revision or ())
    expected_suffix = f',"event_compaction_revision":[{rev_text}]}}'.encode("ascii")
    if turn_size < len(expected_suffix) + 2:
        return False
    read_len = min(turn_size, max(128, len(expected_suffix) + 16))
    try:
        fd = os.open(turn_path, os.O_RDONLY)
    except OSError:
        return False
    try:
        os.lseek(fd, max(0, turn_size - read_len), os.SEEK_SET)
        tail = os.read(fd, read_len)
    except OSError:
        return False
    finally:
        with suppress(OSError):
            os.close(fd)
    return tail.rstrip().endswith(expected_suffix)
