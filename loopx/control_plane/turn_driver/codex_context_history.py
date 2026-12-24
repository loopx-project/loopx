"""Bounded IO observations and replay verification for native-selected Codex history.

SessionStart(resume) is emitted after native history reconstruction. Reuse still
assumes the qualified native host replays its selected append-only source. Bind
that source to the current baseline's reader interval, verify every completed
read and reject unknown/lossy replay tails.

This is not a scan of model inputs or a certificate from a session ID/journal.
"""
from __future__ import annotations

import codecs
from collections.abc import Hashable, Iterator, Mapping, Sequence
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from typing import BinaryIO, NoReturn, cast

_IO_CHUNK_BYTES = 64 * 1024
# Bound one decoded protocol record, not the history or the replay interval.
_MAX_RECORD_BYTES = 16 * 1024 * 1024
_MAX_HEADER_FIELD_BYTES = 16 * 1024
_MAX_PRIMITIVE_BYTES = 1024
_MAX_SKIP_DEPTH = 256
_MAX_SELECTED_REPLAY_READS = 32
_MAX_COMPLETE_REREADS = 32

_JSON_WS_STOP = re.compile(rb"[^ \t\r\n]")
_JSON_STR_SPAN = re.compile(
    rb'(?:[^"\\\x00-\x1f]+|\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4})){1,64}'
)
_JSON_DIGITS = re.compile(rb"[0-9]+")
_JSON_PRIMITIVE_STOP = frozenset(b" \t\r\n,}]")
_JSON_TOKEN_STOP = re.compile(rb"[ \t\r\n,\}\]]")

_PREFIX_PAYLOAD_SPEC: dict[str, object] = {
    "type": None,
    "call_id": None,
    "name": None,
    "turn_id": None,
    "item": {"type": None, "id": None, "exit_code": None},
    "internal_chat_message_metadata_passthrough": {"turn_id": None},
}
_PREFIX_RECORD_SPEC: dict[str, object] = {"type": None, "payload": _PREFIX_PAYLOAD_SPEC}

JsonScalar = str | int | float | bool | None
JsonSmallValue = JsonScalar | dict[object, object] | list[object]

# Compatibility profile of the native rollout, not a shared control vocabulary.
# Unknown record types fall back to full until their replay semantics qualify.
_APPEND_RECORDS = {"response_item", "turn_context", "world_state", "token_usage_record"}
_APPEND_EVENTS = {
    "task_started", "task_complete", "item_completed", "token_count",
    "thread_settings_applied", "exec_command_begin", "exec_command_end",
    "agent_message", "agent_reasoning", "agent_reasoning_raw_content",
    "agent_reasoning_section_break", "agent_reasoning_raw_content_delta",
    "agent_reasoning_delta", "agent_message_delta", "hook_started",
    "hook_completed", "warning", "error", "stream_error", "turn_aborted",
    "terminal_interaction", "background_event",
}
_SHELL_OUTPUT = re.compile(
    r"\AChunk ID: [^\r\n]+\nWall time: [0-9.]+ seconds\n"
    r"Process exited with code 0\n(?:Original token count: [0-9]+\n)?Output:\n(.*)\Z",
    re.DOTALL,
)
_REPLAY_ERRORS = (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError)
_SOURCE_IDENTITY_FIELDS = (
    "path", "device", "inode", "metadata_sha256", "model", "permission_mode",
)
_QUALIFIED_WRITER_VERSIONS = (
    "0.153.4", "0.162.1", "0.163.0-alpha.11.1", "0.163.0-alpha.11.2",
    "0.166.0-alpha.5.1", "0.167.0-alpha.3.2", "0.169.0-alpha.11.1", "0.171.0-alpha.13", "0.172.0",
)


def _digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _reject_json_constant(token: str) -> NoReturn:
    raise ValueError(f"unsupported JSON constant: {token}")


class _JsonSliceCursor:
    """Chunked JSON validator and header extractor for oversized Turn-prefix records."""

    def __init__(self, stream: BinaryIO, start: int, stop: int) -> None:
        stream.seek(start)
        self._stream = stream
        self._cursor = start
        self._stop = stop
        self._buf = b""
        self._pos = 0

    def _ensure(self, n: int = 1) -> bool:
        while len(self._buf) - self._pos < n and self._cursor < self._stop:
            chunk = self._stream.read(min(_IO_CHUNK_BYTES, self._stop - self._cursor))
            if not chunk:
                raise ValueError("native reader interval was truncated")
            self._cursor += len(chunk)
            self._buf = self._buf[self._pos :] + chunk
            self._pos = 0
        return len(self._buf) - self._pos >= n

    def _peek_byte(self) -> int | None:
        if self._pos >= len(self._buf) and not self._ensure(1):
            return None
        return self._buf[self._pos]

    def _consume_digits(self) -> bool:
        matched = False
        while True:
            if self._pos >= len(self._buf) and not self._ensure(1):
                return matched
            match = _JSON_DIGITS.match(self._buf, self._pos)
            if match is None:
                return matched
            matched = True
            self._pos = match.end()

    def skip_ws(self) -> int | None:
        while True:
            if self._pos >= len(self._buf) and not self._ensure(1):
                return None
            match = _JSON_WS_STOP.search(self._buf, self._pos)
            if match is not None:
                self._pos = match.start()
                return self._buf[self._pos]
            self._pos = len(self._buf)

    def consume_byte(self, expected: int) -> None:
        if not self._ensure(1) or self._buf[self._pos] != expected:
            raise ValueError("malformed native JSON record")
        self._pos += 1

    def scan_string(
        self, *, capture_limit: int | None = None, allow_long_key: bool = False
    ) -> str:
        self.consume_byte(0x22)
        decoder = codecs.getincrementaldecoder("utf-8")("strict")
        raw: bytearray | None = bytearray(b'"') if capture_limit is not None else None

        def _append_raw(data: bytes) -> bytearray | None:
            if raw is None or capture_limit is None:
                return None
            if len(raw) + len(data) > capture_limit:
                if not allow_long_key:
                    raise ValueError("oversized JSON header field")
                return None
            raw.extend(data)
            return raw

        while True:
            if self._pos >= len(self._buf) and not self._ensure(1):
                raise ValueError("unterminated JSON string")
            match = _JSON_STR_SPAN.match(self._buf, self._pos)
            if match is not None:
                seg = self._buf[self._pos : match.end()]
                decoder.decode(seg, final=False)
                raw = _append_raw(seg)
                self._pos = match.end()
                continue
            ch = self._buf[self._pos]
            if ch == 0x22:
                decoder.decode(b"", final=True)
                self._pos += 1
                raw = _append_raw(b'"')
                return "" if raw is None else str(json.loads(bytes(raw)))
            if ch == 0x5C and len(self._buf) - self._pos < 6 and self._cursor < self._stop:
                before = len(self._buf) - self._pos
                self._ensure(6)
                if len(self._buf) - self._pos > before:
                    continue
            raise ValueError("invalid JSON string")

    def read_primitive(self) -> JsonScalar:
        raw = bytearray()
        while True:
            if self._pos >= len(self._buf) and not self._ensure(1):
                break
            match = _JSON_TOKEN_STOP.search(self._buf, self._pos)
            end = len(self._buf) if match is None else match.start()
            seg = self._buf[self._pos : end]
            if len(raw) + len(seg) > _MAX_PRIMITIVE_BYTES:
                raise ValueError("oversized JSON primitive")
            raw.extend(seg)
            self._pos = end
            if match is not None:
                break
        if not raw:
            raise ValueError("expected JSON value")
        return cast(JsonScalar, json.loads(bytes(raw), parse_constant=_reject_json_constant))

    def skip_primitive(self) -> None:
        """Validate and skip a JSON literal or number in O(1) memory."""
        ch = self._peek_byte()
        if ch is None:
            raise ValueError("expected JSON value")
        if ch in {0x74, 0x66, 0x6E}:
            literal = b"true" if ch == 0x74 else b"false" if ch == 0x66 else b"null"
            if not self._ensure(len(literal)) or self._buf[self._pos : self._pos + len(literal)] != literal:
                raise ValueError("invalid JSON literal")
            self._pos += len(literal)
        else:
            if ch == 0x2D:
                self._pos += 1
                ch = self._peek_byte()
                if ch is None:
                    raise ValueError("invalid JSON number")
            if ch == 0x30:
                self._pos += 1
            elif 0x31 <= ch <= 0x39:
                self._pos += 1
                self._consume_digits()
            else:
                raise ValueError("invalid JSON number")
            if self._peek_byte() == 0x2E:
                self._pos += 1
                if not self._consume_digits():
                    raise ValueError("invalid JSON number")
            if self._peek_byte() in {0x65, 0x45}:
                self._pos += 1
                if self._peek_byte() in {0x2B, 0x2D}:
                    self._pos += 1
                if not self._consume_digits():
                    raise ValueError("invalid JSON number")
        nxt = self._peek_byte()
        if nxt is not None and nxt not in _JSON_PRIMITIVE_STOP:
            raise ValueError("invalid JSON primitive")

    def skip_value(self) -> None:
        stack: list[bool] = []  # True = object, False = array
        state = 0  # 0=val, 1=val|arr_end, 2=arr_sep, 3=key|obj_end, 4=key, 5=colon, 6=obj_sep
        while True:
            ch = self.skip_ws()
            if ch is None:
                raise ValueError("unexpected EOF in JSON value")
            if state in {3, 6}:
                if ch == 0x7D:
                    self._pos += 1
                    stack.pop()
                    if not stack:
                        return
                    state = 6 if stack[-1] else 2
                    continue
                if state == 6:
                    if ch != 0x2C:
                        raise ValueError("expected comma or end of JSON object")
                    self._pos += 1
                    state = 4
                    continue
                state = 4
            if state == 4:
                self.scan_string()
                state = 5
                continue
            if state == 5:
                if ch != 0x3A:
                    raise ValueError("expected colon in JSON object")
                self._pos += 1
                state = 0
                continue
            if state == 2:
                if ch == 0x5D:
                    self._pos += 1
                    stack.pop()
                    if not stack:
                        return
                    state = 6 if stack[-1] else 2
                    continue
                if ch != 0x2C:
                    raise ValueError("expected comma or end of JSON array")
                self._pos += 1
                state = 0
                continue
            if state == 1 and ch == 0x5D:
                self._pos += 1
                stack.pop()
                if not stack:
                    return
                state = 6 if stack[-1] else 2
                continue
            if ch in {0x7B, 0x5B}:
                if len(stack) >= _MAX_SKIP_DEPTH:
                    raise RecursionError("JSON nesting too deep")
                self._pos += 1
                is_obj = ch == 0x7B
                stack.append(is_obj)
                state = 3 if is_obj else 1
            elif ch == 0x22:
                self.scan_string()
                if not stack:
                    return
                state = 6 if stack[-1] else 2
            else:
                self.skip_primitive()
                if not stack:
                    return
                state = 6 if stack[-1] else 2

    def read_small_value(self) -> JsonSmallValue:
        ch = self.skip_ws()
        if ch is None:
            raise ValueError("unexpected EOF in JSON value")
        if ch == 0x22:
            return self.scan_string(capture_limit=_MAX_HEADER_FIELD_BYTES)
        if ch == 0x7B:
            self.skip_value()
            return {}
        if ch == 0x5B:
            self.skip_value()
            return []
        return self.read_primitive()


def _scan_selected_object(
    cursor: _JsonSliceCursor, spec: Mapping[str, object]
) -> dict[str, object]:
    cursor.consume_byte(0x7B)
    result: dict[str, object] = {}
    ch = cursor.skip_ws()
    if ch == 0x7D:
        cursor._pos += 1
        return result
    while True:
        if ch != 0x22:
            raise ValueError("expected JSON object key")
        key = cursor.scan_string(capture_limit=128, allow_long_key=True)
        if cursor.skip_ws() != 0x3A:
            raise ValueError("expected colon in JSON object")
        cursor._pos += 1
        if key not in spec:
            cursor.skip_value()
        elif isinstance(spec[key], Mapping) and cursor.skip_ws() == 0x7B:
            result[key] = _scan_selected_object(cursor, cast(Mapping[str, object], spec[key]))
        else:
            result[key] = cursor.read_small_value()
        ch = cursor.skip_ws()
        if ch == 0x7D:
            cursor._pos += 1
            return result
        if ch != 0x2C:
            raise ValueError("expected comma or end of JSON object")
        cursor._pos += 1
        ch = cursor.skip_ws()


def _scan_turn_prefix_record(stream: BinaryIO, start: int, stop: int) -> dict[str, object]:
    """Decode only Turn/parent metadata from a large earlier record in O(chunk) memory."""
    cursor = _JsonSliceCursor(stream, start, stop)
    if cursor.skip_ws() != 0x7B:
        raise ValueError("native replay record must be a JSON object")
    record = _scan_selected_object(cursor, _PREFIX_RECORD_SPEC)
    if cursor.skip_ws() is not None:
        raise ValueError("trailing data in native replay record")
    return record


def _mapping_field(record: Mapping[str, object], key: str) -> Mapping[str, object]:
    """Match ``dict.get(key, {}).get(...)`` semantics cleanly for typed mappings."""
    if key not in record:
        return {}
    value = record[key]
    if isinstance(value, Mapping):
        return cast(Mapping[str, object], value)
    raise AttributeError(f"{key} must be a mapping")


def _records(stream: BinaryIO, start: int, end: int) -> Iterator[tuple[int, dict[str, object]]]:
    stream.seek(start)
    while stream.tell() < end:
        offset = stream.tell()
        raw = stream.readline(min(_MAX_RECORD_BYTES + 1, end - offset))
        if len(raw) > _MAX_RECORD_BYTES or not raw.endswith(b"\n"):
            raise ValueError("incomplete or unsupported native replay record")
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise TypeError("native replay record must be a JSON object")
        yield offset, cast(dict[str, object], parsed)


def _region_digest(stream: BinaryIO, start: int, end: int) -> str:
    digest = hashlib.sha256()
    stream.seek(start)
    remaining = end - start
    while remaining:
        chunk = stream.read(min(_IO_CHUNK_BYTES, remaining))
        if not chunk:
            raise ValueError("native reader interval was truncated")
        digest.update(chunk)
        remaining -= len(chunk)
    return digest.hexdigest()


def _turn_boundary(record: Mapping[str, object]) -> bool:
    return (
        record.get("type") == "event_msg"
        and _mapping_field(record, "payload").get("type") == "task_started"
    )


def _read_pages(output: object) -> list[dict[str, object]]:
    from .codex_context import _context_pages

    # Native exec_command result envelope, not a prose classifier.
    if isinstance(output, str) and (match := _SHELL_OUTPUT.fullmatch(output)):
        output = match[1]
    if isinstance(output, list):
        return [
            page
            for item in output
            if isinstance(item, dict) and item.get("type") == "input_text"
            for page in _read_pages(item.get("text"))
        ]
    return cast(list[dict[str, object]], _context_pages(output))


def _covers_bytes(ranges: list[tuple[int, int]], total: int) -> bool:
    cursor = 0
    for start, stop in sorted(ranges):
        if start > cursor:
            return False
        cursor = max(cursor, stop)
    return cursor == total


def _same_replay_source(anchor: Mapping[str, object], snapshot: Mapping[str, object]) -> bool:
    return all(anchor.get(k) == snapshot.get(k) for k in _SOURCE_IDENTITY_FIELDS)


def _matching_replay_interval(
    anchor: Mapping[str, object], snapshot: Mapping[str, object], stream: BinaryIO
) -> bool:
    start, end = anchor.get("reader_start"), anchor.get("observed_bytes")
    observed = snapshot["observed_bytes"]
    return (
        _same_replay_source(anchor, snapshot)
        and type(start) is int
        and type(end) is int
        and isinstance(observed, int)
        and 0 < start <= end <= observed
        and _region_digest(stream, start, end) == anchor.get("reader_sha256")
    )


def _read_receipt(
    offset: int, digest: str, pages: Sequence[Mapping[str, object]]
) -> dict[str, object]:
    return {
        "native_offset": offset,
        "native_sha256": digest,
        "pages_sha256": _digest([dict(page) for page in pages]),
    }


def _matching_resume_session(
    state: Mapping[str, object], event: Mapping[str, object], anchor: object
) -> bool:
    return (
        event.get("source") == "resume"
        and isinstance(anchor, dict)
        and state.get("session_id") == event.get("session_id")
        and state.get("cwd") == event.get("cwd")
    )


def _verified_replay_capture(
    anchor: Mapping[str, object], snapshot: Mapping[str, object], stream: BinaryIO
) -> tuple[Path, bytes, dict[str, object]] | None:
    from .decision_capture import read_context_capture_file

    reference = anchor.get("read_source")
    if not isinstance(reference, Mapping) or not _matching_replay_interval(anchor, snapshot, stream):
        return None
    ref_path, ref_sha = reference["path"], reference["sha256"]
    if not isinstance(ref_path, str) or not isinstance(ref_sha, str):
        raise TypeError("read_source path and sha256 must be strings")
    path, body, payload = read_context_capture_file(ref_path, ref_sha, private=True)
    return path, body, payload


def _emission_pages(payload: Mapping[str, object]) -> Iterator[list[dict[str, object]]]:
    output = payload.get("output")
    if payload["type"] == "custom_tool_call_output" and isinstance(output, list):
        for item in output:
            if isinstance(item, dict) and item.get("type") == "input_text":
                yield _read_pages(item.get("text"))
    else:
        yield _read_pages(output)


def _append_only(record: Mapping[str, object], event: Mapping[str, object]) -> bool:
    kind = record.get("type")
    payload = _mapping_field(record, "payload")
    if kind == "event_msg":
        if payload.get("type") not in _APPEND_EVENTS:
            return False
        if payload.get("type") == "thread_settings_applied" and payload.get("history_mode") not in (None, "paginated"):
            return False
    elif kind not in _APPEND_RECORDS:
        return False
    return kind != "turn_context" or (
        payload.get("cwd") == event["cwd"] and payload.get("model") == event["model"]
    )


def _replayed_output_groups(
    anchor: Mapping[str, object],
    snapshot: Mapping[str, object],
    stream: BinaryIO,
    event: Mapping[str, object],
    reads: Sequence[Mapping[str, object]],
) -> Iterator[tuple[int, str, list[dict[str, object]]]]:
    call_offsets: dict[int, str] = {}
    for read in reads:
        offset, digest = read["native_offset"], read["native_sha256"]
        if not isinstance(offset, int) or not isinstance(digest, str):
            raise TypeError("native read receipt must carry int offset and str digest")
        if call_offsets.setdefault(offset, digest) != digest:
            raise ValueError("native replay call changed between observations")
    reader_start, observed_bytes = anchor["reader_start"], snapshot["observed_bytes"]
    if not isinstance(reader_start, int) or not isinstance(observed_bytes, int):
        raise TypeError("replay bounds must be integers")
    native_calls: dict[Hashable, tuple[int, str]] = {}
    closed_calls: set[Hashable] = set()
    for offset, record in _records(stream, reader_start, observed_bytes):
        if not _append_only(record, event):
            raise ValueError("unsupported native replay continuation")
        raw_payload = record["payload"]
        if not isinstance(raw_payload, Mapping):
            raise TypeError("native replay payload must be a mapping")
        payload = cast(Mapping[str, object], raw_payload)
        if _turn_boundary(record):
            native_calls.clear()
            closed_calls.clear()
        if record["type"] != "response_item":
            continue
        kind, call = payload.get("type"), payload.get("call_id")
        if kind in {"function_call", "custom_tool_call"}:
            if not isinstance(call, Hashable):
                raise TypeError("native tool call_id must be hashable")
            native_calls.pop(call, None)
            closed_calls.discard(call)
            if offset in call_offsets and call_offsets[offset] == _digest(record):
                native_calls[call] = offset, str(kind)
        elif kind in {"function_call_output", "custom_tool_call_output"}:
            if not isinstance(call, Hashable):
                raise TypeError("native tool call_id must be hashable")
            opened = native_calls.pop(call, None)
            if opened is None:
                if call in closed_calls:
                    raise ValueError("duplicate native tool output without a new call")
                if (
                    kind != "function_call_output"
                    or offset not in call_offsets
                    or call_offsets[offset] != _digest(record)
                ):
                    continue
                call_offset = offset
            else:
                call_offset, call_kind = opened
                if kind != call_kind + "_output" or call_offset not in call_offsets:
                    continue
            closed_calls.add(call)
            for group in _emission_pages(payload):
                if group:
                    yield call_offset, _digest(group), group


def _matches(
    anchor: Mapping[str, object],
    snapshot: Mapping[str, object],
    stream: BinaryIO,
    event: Mapping[str, object],
) -> bool:
    from .decision_capture import capture_page_range

    reads, rereads = anchor.get("reads"), anchor.get("rereads", [])
    if not isinstance(reads, list) or not reads or not isinstance(rereads, list):
        return False
    verified = _verified_replay_capture(anchor, snapshot, stream)
    if verified is None:
        return False
    _, body, _ = verified
    read_source = anchor["read_source"]
    if not isinstance(read_source, Mapping):
        raise TypeError("read_source must be a mapping")
    reference_sha = str(read_source["sha256"])
    all_reads = cast(list[Mapping[str, object]], [*reads, *rereads])
    required = {(read["native_offset"], read["pages_sha256"]) for read in all_reads}
    ranges: list[tuple[int, int]] = []
    for offset, digest, group in _replayed_output_groups(anchor, snapshot, stream, event, all_reads):
        if (offset, digest) not in required:
            continue
        for page in group:
            span = capture_page_range(page, raw=body, digest=reference_sha)
            if span is None:
                return False
            ranges.append(span)
    return _covers_bytes(ranges, len(body))


def _int_value(value: object, *, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{field_name} must be an int")
    return value


def _reader_slices(stream: BinaryIO, end: int) -> Iterator[tuple[int, int, bytes | None]]:
    """Walk backwards from ``end`` one chunk at a time, sharing in-chunk line slices."""
    if end <= 0:
        return
    stream.seek(end - 1)
    if stream.read(1) != b"\n":
        raise ValueError("incomplete native reader record")
    line_end = end
    cursor = end - 1
    chunk = b""
    chunk_end = 0
    while cursor > 0:
        chunk_start = max(0, cursor - _IO_CHUNK_BYTES)
        stream.seek(chunk_start)
        chunk = stream.read(cursor - chunk_start)
        if len(chunk) != cursor - chunk_start:
            raise ValueError("native reader interval was truncated")
        chunk_end = chunk_start + len(chunk)
        pos = len(chunk)
        while True:
            split = chunk.rfind(b"\n", 0, pos)
            if split < 0:
                break
            line_start = chunk_start + split + 1
            if line_end > line_start:
                raw_slice: bytes | None = None
                if line_end <= chunk_end:
                    raw_slice = chunk[line_start - chunk_start : line_end - chunk_start]
                elif line_end == end and cursor == end - 1:
                    raw_slice = chunk[line_start - chunk_start :] + b"\n"
                yield line_start, line_end, raw_slice
            line_end = line_start
            pos = split
        cursor = chunk_start
    if line_end > 0:
        yield 0, line_end, chunk[:line_end] if line_end <= chunk_end else None


def _reader_spans(stream: BinaryIO, end: int) -> Iterator[tuple[int, int]]:
    for start, stop, _ in _reader_slices(stream, end):
        yield start, stop


def _native_reader(
    stream: BinaryIO, end: int, event: Mapping[str, object]
) -> tuple[int, str] | None:
    """Bind a hook to its own call, or to a single open native Code Mode call."""
    reader = event["tool_use_id"]
    completed = False
    closed_parents: set[str] = set()
    parent: tuple[int, str] | None = None
    for offset, stop, raw_slice in _reader_slices(stream, end):
        raw_len = stop - offset - 1
        if raw_len > _MAX_RECORD_BYTES:
            if parent is None:
                raise ValueError("unsupported native reader record")
            record = _scan_turn_prefix_record(stream, offset, stop - 1)
        else:
            if raw_slice is None:
                stream.seek(offset)
                raw_slice = stream.read(stop - offset)
            parsed = json.loads(raw_slice)
            if not isinstance(parsed, dict):
                raise TypeError("native replay record must be a JSON object")
            record = cast(dict[str, object], parsed)
        if _turn_boundary(record):
            break
        raw_payload = record["payload"]
        if not isinstance(raw_payload, Mapping):
            raise TypeError("native replay payload must be a mapping")
        payload = cast(Mapping[str, object], raw_payload)
        kind = payload.get("type")
        if record.get("type") == "event_msg" and kind == "item_completed":
            item = _mapping_field(payload, "item")
            if item.get("type") == "CommandExecution" and item.get("id") == reader:
                if item.get("exit_code") != 0 or payload.get("turn_id") != event.get("turn_id"):
                    return None
                completed = True
        if record.get("type") != "response_item":
            continue
        call = payload.get("call_id")
        if not isinstance(call, str) or not call:
            continue
        if call == reader and kind in {"function_call", "function_call_output"}:
            return None if raw_len > _MAX_RECORD_BYTES else (offset, _digest(record))
        if kind == "custom_tool_call_output":
            closed_parents.add(call)
        if kind != "custom_tool_call" or payload.get("name") != "exec" or call in closed_parents:
            continue
        if not completed or parent is not None or not isinstance(event.get("turn_id"), str):
            return None
        metadata = payload.get("internal_chat_message_metadata_passthrough") or {}
        if not isinstance(metadata, Mapping) or metadata.get("turn_id") not in (None, event["turn_id"]):
            return None
        parent = offset, _digest(record)
    return parent


def _replayed_selection_sections(
    anchor: Mapping[str, object],
    snapshot: Mapping[str, object],
    stream: BinaryIO,
    event: Mapping[str, object],
) -> dict[str, str]:
    selections = anchor.get("selections")
    if (
        not isinstance(selections, dict)
        or not selections
        or _verified_replay_capture(anchor, snapshot, stream) is None
    ):
        return {}
    reads: list[Mapping[str, object]] = [
        cast(Mapping[str, object], read)
        for selection in selections.values()
        if isinstance(selection, Mapping)
        for read in cast(Sequence[object], selection["reads"])
        if isinstance(read, Mapping)
    ]
    outputs = {
        (offset, digest)
        for offset, digest, _ in _replayed_output_groups(anchor, snapshot, stream, event, reads)
    }
    retained: dict[str, str] = {}
    for selection in selections.values():
        if not isinstance(selection, Mapping):
            continue
        ranges = [
            (_int_value(read["start"], field_name="start"), _int_value(read["end"], field_name="end"))
            for read in cast(Sequence[Mapping[str, object]], selection["reads"])
            if (read["native_offset"], read["pages_sha256"]) in outputs
        ]
        total_bytes = selection["total_bytes"]
        if isinstance(total_bytes, int) and _covers_bytes(ranges, total_bytes):
            sections = selection["sections"]
            if isinstance(sections, Mapping):
                retained.update({str(k): str(v) for k, v in sections.items()})
    return retained


@contextmanager
def _snapshot(
    event: Mapping[str, object],
    *,
    additional_writer_versions: tuple[str, ...] = (),
    allow_wake_workdir: bool = False,
    wake_scope_end: int | None = None,
) -> Iterator[tuple[dict[str, object], BinaryIO]]:
    path = Path(str(event.get("transcript_path") or ""))
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise ValueError("native replay source must be physical and absolute")
    # Inspect the opened descriptor before reading so a FIFO cannot block under lock.
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_ino != path.lstat().st_ino
            or info.st_mode & 0o022
            or info.st_size <= 0
        ):
            raise ValueError("native replay source must be an owned regular file")
        first_raw = stream.readline(_MAX_RECORD_BYTES + 1)
        if len(first_raw) > _MAX_RECORD_BYTES or not first_raw.endswith(b"\n"):
            raise ValueError("invalid native session metadata")
        first = json.loads(first_raw)
        if not isinstance(first, Mapping):
            raise ValueError("invalid native session metadata")
        meta = _mapping_field(first, "payload")
        if (
            first.get("type") != "session_meta"
            or meta.get("id") != event.get("session_id")
            or meta.get("forked_from_id")
            or meta.get("history_mode") != "paginated"
            or meta.get("cli_version") not in (*_QUALIFIED_WRITER_VERSIONS, *additional_writer_versions)
            or not event.get("model")
            or not event.get("permission_mode")
        ):
            raise ValueError("unqualified native replay metadata")
        stream.seek(info.st_size - 1)
        if stream.read(1) != b"\n":
            raise ValueError("native replay observation ends within a record")
        moved = meta.get("cwd") != event.get("cwd")
        if moved and not allow_wake_workdir:
            raise ValueError("unqualified native replay workdir")
        if allow_wake_workdir:
            from .native_heartbeat_wake import observed_wake_turn

            scope_end = info.st_size if wake_scope_end is None else wake_scope_end
            if (
                not isinstance(meta.get("cwd"), str)
                or not len(first_raw) <= scope_end <= info.st_size
                or not observed_wake_turn(stream, len(first_raw), scope_end, event, moved=moved)
            ):
                raise ValueError("unqualified native wake Turn")
        facts: dict[str, object] = {
            "path": str(path),
            "device": str(info.st_dev),
            "inode": str(info.st_ino),
            "metadata_sha256": hashlib.sha256(first_raw).hexdigest(),
            "observed_bytes": info.st_size,
            "model": event["model"],
            "permission_mode": event["permission_mode"],
        }
        yield facts, stream
        after = os.fstat(stream.fileno())
        if (
            after.st_size != info.st_size
            or after.st_mtime_ns != info.st_mtime_ns
            or path.lstat().st_ino != info.st_ino
        ):
            raise ValueError("native replay source changed during observation")


def observe_native_read(
    state: Mapping[str, object],
    event: Mapping[str, object],
    pages: Sequence[Mapping[str, object]],
) -> dict[str, object]:
    """Collect content-free IO facts alongside the existing pending byte ranges."""
    pending, call = state.get("pending"), event.get("tool_use_id")
    if not isinstance(call, str) or not call or not pages or any(p.get("ok") is not True for p in pages):
        return dict(state)
    if pending is None:
        recovery, candidate = state.get("recovery"), state.get("candidate") or {}
        if (
            not isinstance(recovery, dict)
            or not isinstance(candidate, dict)
            or any(page.get("sha256") != recovery.get("sha256") for page in pages)
            or (
                candidate.get("capture_sha256") == recovery.get("sha256")
                and candidate.get("capture_bytes_verified") is True
            )
        ):
            return dict(state)
        pending = {}
    if not isinstance(pending, dict):
        return dict(state)
    try:
        with _snapshot(event) as (facts, stream):
            observed_bytes = facts["observed_bytes"]
            if not isinstance(observed_bytes, int):
                raise TypeError("observed_bytes must be an int")
            native_reader = _native_reader(stream, observed_bytes, event)
    except _REPLAY_ERRORS:
        return dict(state)
    if native_reader is None:
        return dict(state)
    offset, digest = native_reader
    read = _read_receipt(offset, digest, pages)
    start, reads = pending.get("native_reader_start"), pending.get("native_reads")
    if not isinstance(start, dict) or not isinstance(reads, list) or not _same_replay_source(start, facts):
        start, reads = {**facts, "reader_start": offset}, []
    elif isinstance(start.get("reader_start"), int) and offset < start["reader_start"]:
        start = {**facts, "reader_start": offset}
    if read not in reads:
        reads = [*reads, read]
    return {**state, "pending": {**pending, "native_reads": reads, "native_reader_start": start}}


def observe_completed_native_reread(
    state: Mapping[str, object],
    updated: dict[str, object],
    event: Mapping[str, object],
    pages: Sequence[Mapping[str, object]],
) -> None:
    """Add independently observed output to the current full-capture checkpoint."""
    candidate = updated.get("candidate")
    if not isinstance(candidate, dict) or candidate != state.get("candidate") or not pages:
        return
    anchor, reference = candidate.get("native_resume"), state.get("recovery")
    if not isinstance(anchor, dict) or not isinstance(reference, dict):
        return
    anchor_read_source = anchor.get("read_source")
    if (
        not isinstance(anchor_read_source, Mapping)
        or anchor_read_source.get("sha256") != reference.get("sha256")
        or any(page.get("ok") is not True or page.get("sha256") != reference.get("sha256") for page in pages)
    ):
        return
    try:
        with _snapshot(event) as (facts, stream):
            anchor_bytes, facts_bytes, anchor_start = (
                anchor["observed_bytes"], facts["observed_bytes"], anchor["reader_start"],
            )
            if (
                not _same_replay_source(anchor, facts)
                or not isinstance(anchor_bytes, int)
                or not isinstance(facts_bytes, int)
                or not isinstance(anchor_start, int)
                or anchor_bytes > facts_bytes
            ):
                return
            native_reader = _native_reader(stream, facts_bytes, event)
            if native_reader is None or native_reader[0] < anchor_start:
                return
            read = _read_receipt(*native_reader, pages)
        rereads, existing_reads = anchor.get("rereads", []), anchor["reads"]
        if (
            isinstance(existing_reads, list)
            and isinstance(rereads, list)
            and read not in existing_reads
            and read not in rereads
        ):
            candidate["native_resume"] = {
                **anchor,
                "rereads": [*rereads, read][-_MAX_COMPLETE_REREADS:],
            }
    except _REPLAY_ERRORS:
        return


def native_resume_verified(state: Mapping[str, object], event: Mapping[str, object]) -> bool:
    """Observe a qualified replay source; the shared TS owner decides reuse."""
    candidate = state.get("candidate") or {}
    if not isinstance(candidate, dict):
        return False
    anchor = candidate.get("native_resume")
    if not _matching_resume_session(state, event, anchor) or state.get("pending") or not isinstance(anchor, dict):
        return False
    try:
        with _snapshot(event) as (facts, stream):
            return _matches(anchor, facts, stream, event)
    except _REPLAY_ERRORS:
        return False


def native_resume_sections(state: Mapping[str, object], event: Mapping[str, object]) -> dict[str, str]:
    """Verify replay of exact selected outputs without claiming a whole capture read."""
    anchor = state.get("selected_resume")
    if (
        not _matching_resume_session(state, event, anchor)
        or not isinstance(anchor, dict)
        or anchor.get("scope") != state.get("read_scope")
        or anchor.get("epoch") != state.get("context_epoch")
        or anchor.get("read_source") != state.get("source_recovery")
    ):
        return {}
    try:
        with _snapshot(event) as (facts, stream):
            return _replayed_selection_sections(anchor, facts, stream, event)
    except _REPLAY_ERRORS:
        return {}


def _same_selected_source(
    previous: object,
    *,
    scope: object,
    epoch: object,
    source: object,
    event: Mapping[str, object],
) -> bool:
    return (
        isinstance(previous, dict)
        and previous.get("scope") == scope
        and previous.get("epoch") == epoch
        and previous.get("read_source") == source
        and previous.get("path") == event.get("transcript_path")
        and all(previous.get(k) == event.get(k) for k in ("model", "permission_mode"))
    )


def checkpoint_native_selection(
    state: Mapping[str, object],
    updated: dict[str, object],
    event: Mapping[str, object],
    raw_pages: Sequence[Mapping[str, object]],
    verified_pages: Sequence[Mapping[str, object]],
) -> None:
    """Record bounded, self-contained selections after literal byte verification."""
    if len(raw_pages) != 1 or len(verified_pages) != 1:
        return
    raw, page = raw_pages[0], verified_pages[0]
    sections, source = page.get("read_sections"), state.get("source_recovery")
    scope, epoch, call = state.get("read_scope"), state.get("context_epoch"), event.get("tool_use_id")
    consumed = updated.get("consumed_pointers", {})
    if (
        not (
            raw.get("schema_version") == "context_capture_selection_page_v1"
            or ("selected_pointers" in raw and "selection_sha256" in raw)
        )
        or page.get("ok") is not True
        or page.get("read_sections_inherited")
        or not isinstance(sections, dict)
        or not isinstance(source, dict)
        or page.get("source_sha256") != source.get("sha256")
        or not isinstance(scope, dict)
        or not epoch
        or scope.get("context_epoch") != epoch
        or not isinstance(call, str)
        or not call
        or not isinstance(consumed, dict)
    ):
        return
    previous = state.get("selected_resume")
    same_source = _same_selected_source(previous, scope=scope, epoch=epoch, source=source, event=event)
    try:
        with _snapshot(event) as (facts, stream):
            end = facts["observed_bytes"]
            if not isinstance(end, int):
                raise TypeError("observed_bytes must be an int")
            native_reader = _native_reader(stream, end, event)
            if native_reader is None:
                return
            native_offset, native_sha256 = native_reader
            anchor: dict[str, object] = (
                dict(previous)
                if isinstance(previous, dict) and same_source and _same_replay_source(previous, facts)
                else {}
            )
            raw_selections = anchor.get("selections", {})
            selections: dict[str, dict[str, object]] = (
                dict(raw_selections) if isinstance(raw_selections, dict) else {}
            )
            all_reads = [
                read
                for entry in selections.values()
                if isinstance(entry, Mapping)
                for read in cast(Sequence[Mapping[str, object]], entry["reads"])
            ]
            if any(read["call_id"] == call and read["native_offset"] == native_offset for read in all_reads):
                return
            if not selections or len(all_reads) >= _MAX_SELECTED_REPLAY_READS:
                anchor = {
                    **facts,
                    "reader_start": native_offset,
                    "reader_sha256": _region_digest(stream, native_offset, end),
                    "read_source": source,
                    "scope": scope,
                    "epoch": epoch,
                }
                selections = {}
            anchor_start = anchor["reader_start"]
            if not isinstance(anchor_start, int) or native_offset < anchor_start:
                return
        selection = _digest([raw.get("reference_file") or raw["sha256"], page["sha256"]])
        offset, content, total_bytes = page["offset"], page["content"], page["total_bytes"]
        if not isinstance(offset, int) or not isinstance(content, str) or not isinstance(total_bytes, int):
            raise TypeError("verified selection page missing integer bounds")
        receipt: dict[str, object] = {
            "call_id": call,
            **_read_receipt(native_offset, native_sha256, raw_pages),
            "start": offset,
            "end": offset + len(content.encode("utf-8")),
        }
        entry = selections.get(selection, {})
        observed = entry.get("sections", {}) if isinstance(entry, Mapping) else {}
        prev_reads = entry.get("reads", []) if isinstance(entry, Mapping) else []
        progress = [*cast(Sequence[Mapping[str, object]], prev_reads), receipt]
        if _covers_bytes([(int(str(r["start"])), int(str(r["end"]))) for r in progress], total_bytes):
            if sections and all(consumed.get(pointer) == digest for pointer, digest in sections.items()):
                observed = sections
        selections[selection] = {"reads": progress, "sections": observed, "total_bytes": total_bytes}
        updated["selected_resume"] = {**anchor, "selections": selections}
    except _REPLAY_ERRORS:
        return


def checkpoint_native_read(
    state: Mapping[str, object],
    updated: dict[str, object],
    event: Mapping[str, object],
    pages: Sequence[Mapping[str, object]],
) -> None:
    """Attach content-free native source facts only after the typed complete read."""
    candidate = updated.get("candidate")
    if (
        not isinstance(candidate, dict)
        or updated.get("pending")
        or not pages
        or candidate == state.get("candidate")
        or not event.get("tool_use_id")
    ):
        return
    try:
        pending = state.get("pending") or {}
        if not isinstance(pending, Mapping):
            return
        reference = pending if candidate.get("ancestry", 0) else state.get("recovery")
        reads, start = pending.get("native_reads"), pending.get("native_reader_start")
        if not isinstance(reference, dict) or not isinstance(reads, list) or not reads or not isinstance(start, dict):
            return
        with _snapshot(event) as (facts, stream):
            if any(start.get(k) != facts.get(k) for k in ("path", "device", "inode", "metadata_sha256")):
                return
            reader_start, observed_bytes = start["reader_start"], facts["observed_bytes"]
            if not isinstance(reader_start, int) or not isinstance(observed_bytes, int):
                return
            if candidate.get("ancestry", 0):
                state_candidate = state.get("candidate") or {}
                anchor = state_candidate.get("native_resume") if isinstance(state_candidate, Mapping) else None
                if not isinstance(anchor, dict) or not _matches(anchor, facts, stream, event):
                    return
                anchor_start = anchor["reader_start"]
                if not isinstance(anchor_start, int):
                    return
                reader_start = min(reader_start, anchor_start)
            if not 0 < reader_start <= observed_bytes:
                return
            checkpoint: dict[str, object] = {
                **facts,
                "reader_start": reader_start,
                "reader_sha256": _region_digest(stream, reader_start, observed_bytes),
                "reads": reads,
                "read_source": {key: reference[key] for key in ("path", "sha256")},
            }
        candidate["native_resume"] = checkpoint
    except _REPLAY_ERRORS:
        return
