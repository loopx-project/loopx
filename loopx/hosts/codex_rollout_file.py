"""Read-only Codex provider IO that does not prevent native log rotation."""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import time
from typing import BinaryIO

from ..control_plane.runtime.file_paths import open_binary_read_sharing_delete as open_rollout


_MAX_ROLLOUT_RECORD_BYTES = 16 * 1024 * 1024
_ROLLOUT_TIMESTAMP = re.compile(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.(\d{1,9}))?(?:Z|[+-]\d\d:\d\d)')


def complete_rollout_records(stream: BinaryIO, *, deadline: float | None = None):
    while True:
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError('Failed native rollout readback window closed')
        raw = stream.readline(_MAX_ROLLOUT_RECORD_BYTES + 1)
        if not raw:
            return
        if len(raw) > _MAX_ROLLOUT_RECORD_BYTES or not raw.endswith(b'\n'):
            raise ValueError('Failed native rollout has an incomplete or oversized record')
        row = json.loads(raw)
        if not isinstance(row, dict) or not isinstance(row.get('payload'), dict):
            raise ValueError('Failed native rollout has an invalid record')
        yield raw, row, row['payload']


def read_completed_exec_turn_message(
    path: Path, *, session_id: str, workspace: str, input_sha256: str,
) -> str | None:
    """Read the latest completed exec Turn only when it carried the exact input."""
    with open_rollout(path) as stream:
        before = os.fstat(stream.fileno())
        if before.st_size > 32 * 1024 * 1024:
            return None
        records = complete_rollout_records(stream, deadline=time.monotonic() + 4)
        _, first, meta = next(records, (None, {}, {}))
        if (first.get("type") != "session_meta" or meta.get("id") != session_id
                or meta.get("cwd") != workspace or meta.get("source") != "exec"):
            return None
        active, completed = None, None
        matched = False
        matches = 0
        for _, row, payload in records:
            record_type, kind = row.get("type"), payload.get("type")
            if record_type == "event_msg" and kind == "task_started":
                active, completed, matched = None, None, False
                turn_id, attribution = payload.get("turn_id"), payload.get("turn_attribution")
                if (isinstance(turn_id, str) and turn_id and payload.get("root_turn_id") == turn_id
                        and isinstance(attribution, dict) and attribution.get("turn_id") == turn_id
                        and attribution.get("root_turn_id") == turn_id
                        and attribution.get("parent_turn_id") is None
                        and attribution.get("turn_trigger") == "exec"):
                    active = turn_id
            elif record_type == "event_msg" and kind in ("task_complete", "task_completed", "turn_aborted"):
                if (kind != "turn_aborted" and active is not None and matched
                        and active == payload.get("turn_id") == payload.get("root_turn_id")
                        and payload.get("error") is None):
                    completed = payload.get("last_agent_message")
                else:
                    completed = None
                active, matched = None, False
            elif (active is not None and record_type == "response_item"
                    and kind == "message" and payload.get("role") == "user"):
                content = payload.get("content")
                if (isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict)
                        and content[0].get("type") == "input_text" and isinstance(content[0].get("text"), str)
                        and hashlib.sha256(content[0]["text"].encode()).hexdigest() == input_sha256):
                    matched = True
                    matches += 1
                    if matches > 1:
                        return None
        after = path.stat()
        if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
            after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns,
        ):
            return None
        return completed if isinstance(completed, str) and len(completed.encode()) <= 131072 else None


def read_failed_turn_cursor(path: Path, *, session_id: str, workspace: str,
                            process_started_at: float, process_stopped_at: float,
                            deadline: float) -> dict[str, str | float]:
    """Read one failed native Turn from the precise records of the observed process."""
    with open_rollout(path) as stream:
        records = complete_rollout_records(stream, deadline=deadline)
        _, first, meta = next(records, (None, {}, {}))
        if (first.get('type') != 'session_meta' or meta.get('id') != session_id
                or meta.get('cwd') != workspace):
            raise ValueError('Failed native rollout differs from the bound session')
        markers = []
        for raw, row, payload in records:
            kind = payload.get('type')
            if row.get('type') != 'event_msg' or kind not in (
                    'task_started', 'task_complete', 'task_completed', 'turn_aborted'):
                continue
            timestamp = row.get('timestamp')
            match = _ROLLOUT_TIMESTAMP.fullmatch(timestamp) if isinstance(timestamp, str) else None
            if match is None:
                raise ValueError('Failed native rollout requires precise turn timestamps')
            observed = datetime.fromisoformat(timestamp).timestamp()
            # A timestamp truncated to its recorded precision must fit entirely
            # within the observed process window.
            latest = observed + 10 ** -min(len(match[1] or ''), 6)
            if not markers and latest <= process_started_at:
                continue
            if observed < process_started_at or latest > process_stopped_at or len(markers) == 2:
                raise ValueError('Native rollout has another turn in or after the returned process window')
            markers.append((raw, kind, observed, payload))

    if len(markers) != 2:
        raise ValueError('Failed native rollout requires one returned turn')
    started_raw, start_kind, started, start = markers[0]
    ended_raw, end_kind, ended, end = markers[1]
    turn_id = start.get('turn_id')
    if (start_kind != 'task_started' or end_kind not in ('task_complete', 'task_completed') or started > ended
            or not isinstance(turn_id, str) or not turn_id or end.get('turn_id') != turn_id
            or not isinstance(end.get('error'), dict)):
        raise ValueError('Native rollout did not record the exact failed turn')
    return {'turn_id': turn_id, 'started_at': started, 'completed_at': ended,
            'record_sha256': hashlib.sha256(started_raw + ended_raw).hexdigest()}
