"""Read-only usage evidence bound to a native Codex exec Turn."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from typing import Any, BinaryIO

from ...codex_app_thread_activity import indexed_active_codex_rollout
from ...hosts.codex_rollout_file import complete_rollout_records
from ..effect_runtime import MAX_REQUEST_BYTES
from .decision_capture import open_regular_capture


_COUNTER_FIELDS = ("input_tokens", "cache_tokens", "output_tokens")
_ANCHOR_BYTES = 256
_TURN_MARKERS = ("task_started", "task_complete", "turn_aborted")


def codex_usage_counts(value: object) -> dict[str, int] | None:
    if not isinstance(value, Mapping):
        return None
    counts: dict[str, int] = {}
    for source, target in (("input_tokens", "input_tokens"), ("output_tokens", "output_tokens"),
                           ("cached_input_tokens", "cache_tokens")):
        if source == "cached_input_tokens" and source not in value:
            continue
        count = value.get(source)
        if type(count) is not int or not 0 <= count <= 2**53 - 1:
            return None
        counts[target] = count
    return counts if counts.get("cache_tokens", 0) <= counts["input_tokens"] else None


def codex_app_thread_usage(params: object) -> dict[str, int] | None:
    """Use the app-server's thread total to check the native requests."""
    usage = params.get("tokenUsage") if isinstance(params, Mapping) else None
    total = usage.get("total") if isinstance(usage, Mapping) else None
    if not isinstance(total, Mapping):
        return None
    return codex_usage_counts({"input_tokens": total.get("inputTokens"),
                               "cached_input_tokens": total.get("cachedInputTokens"),
                               "output_tokens": total.get("outputTokens")})


def _file_anchor(stream: BinaryIO, opening_bytes: int) -> tuple[str, str]:
    stream.seek(0)
    header = stream.readline(min(opening_bytes, MAX_REQUEST_BYTES) + 1)
    stream.seek(max(0, opening_bytes - _ANCHOR_BYTES))
    tail = stream.read(min(opening_bytes, _ANCHOR_BYTES))
    if not header.endswith(b"\n") or not tail.endswith(b"\n") or len(header) > opening_bytes:
        raise ValueError("Incomplete native rollout anchor")
    row = json.loads(header)
    meta = row.get("payload") if isinstance(row, dict) else None
    if (not isinstance(meta, dict) or row.get("type") != "session_meta"
            or not isinstance(session := meta.get("id"), str)):
        raise ValueError("Native rollout has no session identity")
    return session, sha256(header + tail).hexdigest()


def _revision(stamp: os.stat_result) -> tuple[int, int, int]:
    return stamp.st_size, stamp.st_mtime_ns, stamp.st_ctime_ns


def _native_home(project: Path) -> Path:
    return (project / Path(os.environ.get("CODEX_HOME") or "~/.codex").expanduser()).resolve()


def read_fresh_codex_usage(
    project: Path, session_id: str, prompt: str, terminal: Mapping[str, int],
) -> dict[str, Any] | None:
    """Recover the model from the just-started session's single verified Turn."""
    try:
        path = indexed_active_codex_rollout(_native_home(project), session_id)
        if path is None:
            return None
        with os.fdopen(open_regular_capture(path), "rb") as stream:
            stamp = os.fstat(stream.fileno())
            if not 0 < stamp.st_size <= MAX_REQUEST_BYTES:
                return None
            header = json.loads(stream.readline(stamp.st_size))
            meta = header.get("payload") if isinstance(header, dict) else None
            if (not isinstance(meta, dict) or header.get("type") != "session_meta"
                    or meta.get("id") != session_id or meta.get("source") != "exec"
                    or not isinstance(cwd := meta.get("cwd"), str) or Path(cwd).resolve() != project.resolve()):
                return None
            remaining = stamp.st_size - stream.tell()
            raw = stream.read(remaining + 1)
            latest = path.lstat()
            if (len(raw) != remaining or (latest.st_dev, latest.st_ino) != (stamp.st_dev, stamp.st_ino)
                    or _revision(latest) != _revision(stamp)):
                return None
        usage = _attempt_usage(raw, session_id, prompt, terminal)
        if usage is None or any(usage[key] != terminal[key] for key in _COUNTER_FIELDS):
            return None
        return usage
    except (OSError, ValueError, RuntimeError):
        return None


@dataclass(frozen=True)
class CodexResumeUsageCapture:
    home: Path
    session_id: str
    path: Path
    identity: tuple[int, int]
    opening_bytes: int
    prefix_digest: str

    @classmethod
    def before_launch(
        cls, project: Path, session_id: str, *, home: Path | None = None,
    ) -> CodexResumeUsageCapture | None:
        try:
            home = _native_home(project) if home is None else home.resolve()
            path = indexed_active_codex_rollout(home, session_id)
            if path is None:
                return None
            with os.fdopen(open_regular_capture(path), "rb") as stream:
                stamp = os.fstat(stream.fileno())
                observed, digest = _file_anchor(stream, stamp.st_size)
                if observed != session_id or _revision(os.fstat(stream.fileno())) != _revision(stamp):
                    return None
            return cls(home, session_id, path, (stamp.st_dev, stamp.st_ino), stamp.st_size, digest)
        except (OSError, ValueError, RuntimeError):
            return None

    def _read_append(self) -> bytes:
        if indexed_active_codex_rollout(self.home, self.session_id) != self.path:
            raise ValueError("The original native rollout binding changed")
        with os.fdopen(open_regular_capture(self.path), "rb") as stream:
            stamp = os.fstat(stream.fileno())
            appended = stamp.st_size - self.opening_bytes
            if self.identity != (stamp.st_dev, stamp.st_ino) or not 0 < appended <= MAX_REQUEST_BYTES:
                raise ValueError("Missing, replaced or oversized native append")
            if _file_anchor(stream, self.opening_bytes) != (self.session_id, self.prefix_digest):
                raise ValueError("The opening native rollout anchor changed")
            stream.seek(self.opening_bytes)
            raw = stream.read(appended)
            if len(raw) != appended or _revision(os.fstat(stream.fileno())) != _revision(stamp):
                raise ValueError("Native rollout advanced during usage readback")
            return raw

    def read_attempt(
        self, prompt: str, terminal: Mapping[str, int], *, model: str | None = None,
        expected_turn_id: str | None = None,
    ) -> dict[str, Any] | None:
        try:
            return _attempt_usage(self._read_append(), self.session_id, prompt, terminal,
                                  model=model, expected_turn_id=expected_turn_id)
        except (OSError, ValueError, RuntimeError):
            return None


def _attempt_usage(
    raw: bytes, session: str, prompt: str, terminal: Mapping[str, int], *, model: str | None = None,
    expected_turn_id: str | None = None,
) -> dict[str, Any] | None:
    require_response_checkpoints = expected_turn_id is not None
    turn = _one_completed_turn(raw, prompt, model, read_response_checkpoints=require_response_checkpoints)
    if turn is None or "cache_tokens" not in terminal:
        return None
    turn_id, root_id, observed_model, observations = turn
    if expected_turn_id is not None and turn_id != expected_turn_id:
        return None
    counters = _reconcile_requests(
        observations, session=session, turn_id=turn_id, root_id=root_id,
        terminal={key: terminal[key] for key in _COUNTER_FIELDS},
        require_response_checkpoints=require_response_checkpoints,
    )
    return {**counters, "model": observed_model} if counters is not None else None


def _prompt_matches(payload: Mapping[str, Any], prompt: str) -> bool:
    if payload.get("type") != "message" or payload.get("role") != "user":
        return False
    parts = payload.get("content")
    return bool(
        isinstance(parts, list) and parts
        and all(isinstance(part, dict) and part.get("type") == "input_text"
                and isinstance(part.get("text"), str) for part in parts)
        and "".join(part["text"] for part in parts) == prompt
    )


def _one_completed_turn(
    raw: bytes, prompt: str, model: str | None, *, read_response_checkpoints: bool,
) -> tuple[str, str, str, list[tuple[str, dict[str, Any]]]] | None:
    marks = []
    observations = []
    matching_inputs = 0
    observed_model: str | None = None
    with BytesIO(raw) as stream:
        for _, row, payload in complete_rollout_records(stream):
            record_type = row.get("type")
            if record_type == "session_meta":
                return None
            if record_type == "event_msg" and payload.get("type") in _TURN_MARKERS:
                marks.append(payload)
                if len(marks) > 2:
                    return None
            if record_type == "token_usage_record":
                if len(marks) != 1:
                    return None
                observations.append(("token_usage_record", payload))
            if len(marks) != 1:
                continue
            if read_response_checkpoints and record_type == "event_msg" and payload.get("type") == "token_count":
                observations.append(("token_count", payload))
            if record_type == "response_item" and _prompt_matches(payload, prompt):
                matching_inputs += 1
            elif record_type == "turn_context":
                candidate = payload.get("model")
                if (payload.get("turn_id") != marks[0].get("turn_id")
                        or not isinstance(candidate, str) or not candidate.strip()
                        or (model is not None and candidate != model)
                        or (observed_model is not None and candidate != observed_model)):
                    return None
                observed_model = candidate
    if len(marks) != 2 or matching_inputs != 1 or observed_model is None:
        return None
    start, end = marks
    turn_id, root_id = start.get("turn_id"), start.get("root_turn_id")
    if (start.get("type") != "task_started" or end.get("type") != "task_complete"
            or not all(isinstance(value, str) and value for value in (turn_id, root_id))
            or end.get("turn_id") != turn_id or end.get("root_turn_id") != root_id
            or end.get("error")):
        return None
    return turn_id, root_id, observed_model, observations


def _reconcile_requests(
    observations: list[tuple[str, dict[str, Any]]], *, session: str, turn_id: str, root_id: str,
    terminal: dict[str, int], require_response_checkpoints: bool,
) -> dict[str, int] | None:
    seen: dict[str, tuple[dict[str, int], ...]] = {}
    total = dict.fromkeys(_COUNTER_FIELDS, 0)
    thread: dict[str, int] | None = None
    last_usage: dict[str, int] | None = None
    checkpointed_responses = 0
    for kind, row in observations:
        if kind == "token_count":
            # The App host can emit a cumulative snapshot after a response
            # without usage. A repeated total alone cannot account for it.
            info = row.get("info")
            if (len(seen) != checkpointed_responses + 1 or not isinstance(info, Mapping)
                    or codex_usage_counts(info.get("total_token_usage")) != thread
                    or codex_usage_counts(info.get("last_token_usage")) != last_usage):
                return None
            checkpointed_responses = len(seen)
            continue
        response = row.get("response_id")
        if (
            not isinstance(response, str) or not response
            or row.get("session_id") != session or row.get("thread_id") != session
            or row.get("turn_id") != turn_id or row.get("root_turn_id") != root_id
        ):
            return None
        own = codex_usage_counts(row.get("usage"))
        cumulative = codex_usage_counts(row.get("turn_token_usage"))
        observed_thread = codex_usage_counts(row.get("thread_token_usage"))
        if not own or not cumulative or not observed_thread or any(
            "cache_tokens" not in counts for counts in (own, cumulative, observed_thread)
        ):
            return None
        measurement = own, cumulative, observed_thread
        if response in seen:
            if seen[response] != measurement:
                return None
            continue
        total = {key: total[key] + own[key] for key in _COUNTER_FIELDS}
        if cumulative != total or any(observed_thread[key] < total[key] for key in _COUNTER_FIELDS):
            return None
        if thread is not None and any(observed_thread[key] - thread[key] != own[key] for key in _COUNTER_FIELDS):
            return None
        seen[response] = measurement
        thread = observed_thread
        last_usage = own
    if require_response_checkpoints and checkpointed_responses != len(seen):
        return None
    if thread == terminal and (total["input_tokens"] or total["output_tokens"]):
        return total
    return None
