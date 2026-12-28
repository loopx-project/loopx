"""Read-only usage evidence for one native Codex exec resume."""

from __future__ import annotations

from collections.abc import Callable, Mapping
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
_TURN_COMPLETIONS = ("task_complete", "task_completed")
_TURN_MARKERS = ("task_started", *_TURN_COMPLETIONS, "turn_aborted")


class CodexAttemptUsage:
    """One host attempt may ask for several replies, including format corrections."""

    def __init__(self) -> None:
        self._replies: list[dict[str, Any]] = []

    def begin_reply(self) -> Callable[[Mapping[str, Any]], None]:
        # Reserve before dispatch. A missing counter invalidates the attempt total.
        reply: dict[str, Any] = {}
        self._replies.append(reply)
        return reply.update

    def measurement(self) -> dict[str, Any] | None:
        if not self._replies:
            return None
        model = self._replies[0].get("model")
        if not isinstance(model, str) or not model.strip():
            return None
        for reply in self._replies:
            raw = {**reply, "cached_input_tokens": reply.get("cache_tokens", 0)}
            counts = codex_usage_counts(raw)
            if (reply.get("model") != model or counts is None
                    or not (counts["input_tokens"] or counts["output_tokens"])):
                return None
        totals = {key: sum(reply[key] for reply in self._replies)
                  for key in _COUNTER_FIELDS if all(key in reply for reply in self._replies)}
        if any(value > 2**53 - 1 for value in totals.values()):
            return None
        return {"model": model, **totals}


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


def _rollout_header(stream: BinaryIO, file_bytes: int) -> tuple[str, bytes]:
    header = stream.readline(min(file_bytes, MAX_REQUEST_BYTES) + 1)
    if not header.endswith(b"\n") or len(header) > file_bytes:
        raise ValueError("Incomplete native rollout header")
    row = json.loads(header)
    meta = row.get("payload") if isinstance(row, dict) else None
    if (not isinstance(meta, dict) or row.get("type") != "session_meta"
            or not isinstance(session := meta.get("id"), str)):
        raise ValueError("Native rollout has no session identity")
    return session, header


def _file_anchor(stream: BinaryIO, opening_bytes: int) -> tuple[str, str]:
    stream.seek(0)
    session, header = _rollout_header(stream, opening_bytes)
    stream.seek(max(0, opening_bytes - _ANCHOR_BYTES))
    tail = stream.read(min(opening_bytes, _ANCHOR_BYTES))
    if not tail.endswith(b"\n"):
        raise ValueError("Incomplete native rollout anchor")
    return session, sha256(header + tail).hexdigest()


def _revision(stamp: os.stat_result) -> tuple[int, int, int]:
    return stamp.st_size, stamp.st_mtime_ns, stamp.st_ctime_ns


@dataclass(frozen=True)
class CodexResumeUsageCapture:
    home: Path
    session_id: str
    path: Path
    identity: tuple[int, int] | None
    opening_bytes: int
    prefix_digest: str | None

    @classmethod
    def before_launch(
        cls, project: Path, session_id: str, *, home: Path | None = None,
    ) -> CodexResumeUsageCapture | None:
        try:
            home = (home or project / Path(os.environ.get("CODEX_HOME") or "~/.codex").expanduser()).resolve()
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

    @classmethod
    def before_first_launch(cls, home: Path, session_id: str, path: Path) -> CodexResumeUsageCapture | None:
        """Bind a fresh thread's declared rollout while it is still absent."""
        try:
            if not path.is_absolute():
                return None
            home = home.resolve()
            path.lstat()
        except FileNotFoundError:
            try:
                path = path.resolve()
            except (OSError, ValueError, RuntimeError):
                return None
            if path.is_relative_to(home / "sessions"):
                return cls(home, session_id, path, None, 0, None)
        except (OSError, ValueError, RuntimeError):
            return None
        return None

    def _read_append(self) -> bytes:
        if indexed_active_codex_rollout(self.home, self.session_id) != self.path:
            raise ValueError("The original native rollout binding changed")
        with os.fdopen(open_regular_capture(self.path), "rb") as stream:
            stamp = os.fstat(stream.fileno())
            appended = stamp.st_size - self.opening_bytes
            if not 0 < appended <= MAX_REQUEST_BYTES:
                raise ValueError("Missing, replaced or oversized native append")
            if self.identity is None:
                observed, header = _rollout_header(stream, stamp.st_size)
                if observed != self.session_id:
                    raise ValueError("The first native rollout has a different session identity")
                appended -= len(header)
            else:
                if (self.identity != (stamp.st_dev, stamp.st_ino)
                        or _file_anchor(stream, self.opening_bytes) != (self.session_id, self.prefix_digest)):
                    raise ValueError("The opening native rollout anchor changed")
                stream.seek(self.opening_bytes)
            raw = stream.read(appended)
            if len(raw) != appended or _revision(os.fstat(stream.fileno())) != _revision(stamp):
                raise ValueError("Native rollout advanced during usage readback")
            return raw

    def read_attempt(
        self, prompt: str, terminal: Mapping[str, Any], *,
        model: str | None = None, expected_turn_id: str | None = None,
    ) -> dict[str, Any] | None:
        try:
            first_turn = self.identity is None
            if first_turn and expected_turn_id is None:
                return None
            selected_model = model if model is not None else terminal.get("model")
            turns = _one_completed_turn(self._read_append(), prompt, selected_model)
            if turns is None or "cache_tokens" not in terminal:
                return None
            turn_id, root_id, observed_model, requests, token_counts, compacted_count, stream_events = turns
            if expected_turn_id is not None and (expected_turn_id != turn_id or not token_counts):
                return None
            counters = _reconcile_requests(
                requests, session=self.session_id, turn_id=turn_id, root_id=root_id,
                terminal={key: terminal[key] for key in _COUNTER_FIELDS},
                token_counts=token_counts,
                compacted_count=compacted_count,
                stream_events=stream_events,
                require_distinct_checkpoints=expected_turn_id is not None,
                first_turn=first_turn,
            )
            return {**counters, "model": observed_model} if counters is not None else None
        except (OSError, ValueError, RuntimeError):
            return None


@dataclass
class CodexAppAttemptUsage:
    """Keep legacy App Server observation bound to this native Turn."""

    capture: CodexResumeUsageCapture
    observer: Callable[[Mapping[str, Any]], None]
    model: str | None
    terminal: dict[str, int] | None = None

    @classmethod
    def open(
        cls, workspace: Path, thread_id: str, home: Path | None,
        observer: Callable[[Mapping[str, Any]], None] | None,
        *, text_only: bool, model: str | None, first_rollout: Path | None = None,
    ) -> CodexAppAttemptUsage | None:
        if observer is None or home is None or not text_only:
            return None
        capture = CodexResumeUsageCapture.before_launch(workspace, thread_id, home=home)
        if capture is None and first_rollout is not None:
            capture = CodexResumeUsageCapture.before_first_launch(home, thread_id, first_rollout)
        return cls(capture, observer, model) if capture is not None else None

    def update(self, params: object, *, same_turn: bool) -> None:
        if same_turn:
            self.terminal = codex_app_thread_usage(params)

    def finish(self, *, prompt: str, turn_id: str, completed: bool) -> None:
        if completed and self.terminal is not None:
            measured = self.capture.read_attempt(
                prompt, self.terminal, model=self.model, expected_turn_id=turn_id,
            )
            if measured is not None:
                self.observer(measured)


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


def _token_count_pair(payload: Mapping[str, Any]) -> tuple[dict[str, int], dict[str, int]] | None:
    info = payload.get("info")
    if not isinstance(info, Mapping):
        return None
    total = codex_usage_counts(info.get("total_token_usage"))
    last = codex_usage_counts(info.get("last_token_usage"))
    if (
        total is None
        or last is None
        or "cache_tokens" not in total
        or "cache_tokens" not in last
        or any(total[key] < last[key] for key in _COUNTER_FIELDS)
    ):
        return None
    return total, last


def _reconcile_token_counts(
    token_counts: list[tuple[dict[str, int], dict[str, int]]],
    *,
    terminal: dict[str, int],
) -> dict[str, int] | None:
    """Verify monotonic native token_count notifications and return pre-turn baseline."""
    first_total, first_last = token_counts[0]
    before = {key: first_total[key] - first_last[key] for key in _COUNTER_FIELDS}
    prev_total, prev_last = first_total, first_last
    for cur_total, cur_last in token_counts[1:]:
        if (cur_total, cur_last) == (prev_total, prev_last):
            continue
        if all(cur_last[key] == 0 for key in _COUNTER_FIELDS) and cur_total == prev_total:
            prev_total, prev_last = cur_total, cur_last
            continue
        if {key: prev_total[key] + cur_last[key] for key in _COUNTER_FIELDS} == cur_total:
            prev_total, prev_last = cur_total, cur_last
            continue
        return None
    return before if prev_total == terminal else None


def _latest_record_matches_request(
    latest_rec: object,
    request_row: Mapping[str, Any],
    *,
    own: dict[str, int],
    cumulative: dict[str, int],
    observed_thread: dict[str, int],
) -> bool:
    if not isinstance(latest_rec, Mapping):
        return False
    for id_field in ("response_id", "session_id", "thread_id", "turn_id", "root_turn_id"):
        if id_field in latest_rec and latest_rec[id_field] != request_row.get(id_field):
            return False
    for counter_field, expected in (
        ("usage", own),
        ("turn_token_usage", cumulative),
        ("thread_token_usage", observed_thread),
    ):
        if counter_field in latest_rec:
            observed = codex_usage_counts(latest_rec[counter_field])
            if observed is None or "cache_tokens" not in observed or observed != expected:
                return False
    return True


def _reconcile_stream_attribution(
    stream_events: list[tuple[str, Any]], *, require_distinct_checkpoints: bool,
) -> dict[str, int] | None:
    """Pair every unique request 1-to-1 with either an ordinary token_count delta or a compacted record."""
    seen_responses: set[str] = set()
    pending_request: tuple[str, dict[str, int], dict[str, int], dict[str, int], Mapping[str, Any]] | None = None
    prev_tc: tuple[dict[str, int], dict[str, int]] | None = None
    compaction_total = dict.fromkeys(_COUNTER_FIELDS, 0)
    needs_fresh_checkpoint = False
    for kind, value in stream_events:
        if kind == "request":
            response_id = str(value["response_id"])
            if response_id in seen_responses:
                continue
            seen_responses.add(response_id)
            if pending_request is not None:
                return None
            own = codex_usage_counts(value.get("usage"))
            cumulative = codex_usage_counts(value.get("turn_token_usage"))
            observed_thread = codex_usage_counts(value.get("thread_token_usage"))
            if (
                own is None
                or cumulative is None
                or observed_thread is None
                or any("cache_tokens" not in c for c in (own, cumulative, observed_thread))
                or not (own["input_tokens"] or own["output_tokens"])
            ):
                return None
            pending_request = (response_id, own, cumulative, observed_thread, value)
        elif kind == "compacted":
            if pending_request is None or not isinstance(value, Mapping):
                return None
            req_id, req_own, req_cum, req_thread, req_row = pending_request
            comp_response_id = value.get("compaction_response_id")
            if comp_response_id is not None and (
                not isinstance(comp_response_id, str)
                or not comp_response_id
                or comp_response_id != req_id
            ):
                return None
            latest_rec = value.get("latest_token_usage_record")
            if latest_rec is not None and not _latest_record_matches_request(
                latest_rec, req_row, own=req_own, cumulative=req_cum, observed_thread=req_thread
            ):
                return None
            compaction_total = {key: compaction_total[key] + req_own[key] for key in _COUNTER_FIELDS}
            pending_request = None
        elif kind == "token_count":
            tot, last = value
            if prev_tc is not None and (tot, last) == prev_tc:
                if require_distinct_checkpoints and any(last.values()):
                    # A repeated notification cannot account for a pending request.
                    # Only a later matched advance can disambiguate a stale total.
                    if pending_request is not None:
                        return None
                    needs_fresh_checkpoint = True
                continue
            prev_tc = (tot, last)
            if all(last[key] == 0 for key in _COUNTER_FIELDS):
                continue
            if pending_request is None or pending_request[1] != last:
                return None
            needs_fresh_checkpoint = False
            pending_request = None
        else:
            return None
    return compaction_total if pending_request is None and not needs_fresh_checkpoint else None


def _one_completed_turn(
    raw: bytes, prompt: str, model: str | None,
) -> tuple[
    str,
    str,
    str,
    list[dict[str, Any]],
    list[tuple[dict[str, int], dict[str, int]]],
    int,
    list[tuple[str, Any]],
] | None:
    marks = []
    requests = []
    token_counts: list[tuple[dict[str, int], dict[str, int]]] = []
    stream_events: list[tuple[str, Any]] = []
    compacted_count = 0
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
                requests.append(payload)
                stream_events.append(("request", payload))
            if record_type == "compacted":
                if len(marks) != 1:
                    return None
                compacted_count += 1
                stream_events.append(("compacted", payload))
            if record_type == "event_msg" and payload.get("type") == "token_count":
                if len(marks) != 1:
                    return None
                pair = _token_count_pair(payload)
                if pair is None:
                    return None
                token_counts.append(pair)
                stream_events.append(("token_count", pair))
            if len(marks) != 1:
                continue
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
    if (start.get("type") != "task_started" or end.get("type") not in _TURN_COMPLETIONS
            or not all(isinstance(value, str) and value for value in (turn_id, root_id))
            or end.get("turn_id") != turn_id or end.get("root_turn_id") != root_id
            or end.get("error")):
        return None
    return turn_id, root_id, observed_model, requests, token_counts, compacted_count, stream_events


def _reconcile_requests(
    requests: list[dict[str, Any]],
    *,
    session: str,
    turn_id: str,
    root_id: str,
    terminal: dict[str, int],
    token_counts: list[tuple[dict[str, int], dict[str, int]]] | None = None,
    compacted_count: int = 0,
    stream_events: list[tuple[str, Any]] | None = None,
    require_distinct_checkpoints: bool = False,
    first_turn: bool = False,
) -> dict[str, int] | None:
    seen: dict[str, tuple[dict[str, int], ...]] = {}
    total = dict.fromkeys(_COUNTER_FIELDS, 0)
    thread: dict[str, int] | None = None
    thread_before: dict[str, int] | None = None
    for row in requests:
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
        if thread_before is None:
            thread_before = {key: observed_thread[key] - own[key] for key in _COUNTER_FIELDS}
            if first_turn and any(thread_before.values()):
                return None
        total = {key: total[key] + own[key] for key in _COUNTER_FIELDS}
        if cumulative != total or any(observed_thread[key] < total[key] for key in _COUNTER_FIELDS):
            return None
        if thread is not None and any(observed_thread[key] - thread[key] != own[key] for key in _COUNTER_FIELDS):
            return None
        seen[response] = measurement
        thread = observed_thread
    if thread is None or thread_before is None or not (total["input_tokens"] or total["output_tokens"]):
        return None
    if not token_counts:
        return total if compacted_count == 0 and thread == terminal else None
    tc_before = _reconcile_token_counts(token_counts, terminal=terminal)
    if tc_before is None:
        return None
    prior_gap = {key: thread_before[key] - tc_before[key] for key in _COUNTER_FIELDS}
    end_gap = {key: thread[key] - terminal[key] for key in _COUNTER_FIELDS}
    if any(prior_gap[key] < 0 or end_gap[key] < 0 for key in _COUNTER_FIELDS):
        return None
    turn_compaction_delta = {key: end_gap[key] - prior_gap[key] for key in _COUNTER_FIELDS}
    if compacted_count == 0:
        if any(value != 0 for value in turn_compaction_delta.values()):
            return None
    if stream_events is not None:
        compaction_total = _reconcile_stream_attribution(
            stream_events, require_distinct_checkpoints=require_distinct_checkpoints,
        )
        if compaction_total is None or turn_compaction_delta != compaction_total:
            return None
        return total
    return total if compacted_count == 0 else None
