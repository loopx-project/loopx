"""Reviewed HTTPS transport owner for Ark Managed Agent sessions.

Platform and BYOK model credentials are resolved strictly from environment
variables in memory at request time, never written to disk, receipts, or logs,
and redacted from any surfaced upstream error detail.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Protocol
import urllib.error
import urllib.parse
import urllib.request
import uuid

from .host_failure import BuiltInHostError

DEFAULT_ARK_MA_DEFAULT_API_KEY_ENV = "ARK_API_KEY"
DEFAULT_ARK_MA_BETA_HEADER = "agentic-2026-06-01"
DEFAULT_ARK_MA_MODEL_AUTH_HEADER = "X-User-Model-Header-Authorization"
_SAFE_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,63}$")
_SUBSECOND_TRUNCATE_RE = re.compile(r"(\.\d{6})\d+")
_TERMINAL_TURN_EVENT_TYPES = frozenset({
    "session.status_idle",
    "session.thread_status_idle",
    "session.error",
})
_READ_ONLY_TOOL_NAMES = frozenset({
    "read",
    "read_file",
    "glob",
    "grep",
    "ls",
    "list_files",
    "find_files",
})
_RETRYABLE_GET_HTTP_STATUSES = frozenset({429, 500, 502, 503, 504})
_GET_RETRY_BACKOFFS = (0.3, 0.8, 1.5)


class ArkMaClientError(RuntimeError):
    """Typed transport or API failure from the Ark Managed Agent client."""

    def __init__(
        self,
        message: str,
        *,
        failure_kind: str = "contract_rejected",
        truncated_response: bool = False,
        http_status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.failure_kind = failure_kind
        self.truncated_response = bool(truncated_response)
        self.http_status = http_status


def _is_requires_action_rejected(exc: ArkMaClientError) -> bool:
    """Return True when Ark MA rejects user.message because a tool result is pending."""
    if exc.http_status is not None and exc.http_status != 400:
        return False
    lowered = str(exc).lower()
    return (
        "requiresactionrejected" in lowered
        or "waiting on responses to events" in lowered
    )


@dataclass
class _ArkMaPendingSteer:
    """One deferred mid-turn steering message queued across a requires_action round."""

    text: str
    session_thread_id: str | None = None
    content_blocks: Sequence[Mapping[str, Any]] | None = None
    done: threading.Event = field(default_factory=threading.Event)
    event_id: str | None = None
    error: Exception | None = None
    delivery_mode: str = "mid_turn_steer"


@dataclass
class _ArkMaActiveTurnState:
    """Per-session active turn state coordinating direct vs post-tool_result steering."""

    session_id: str
    quoted: str
    session_thread_id: str | None
    has_tool_executor: bool
    lock: threading.Lock = field(default_factory=threading.Lock)
    in_requires_action: bool = False
    closed: bool = False
    pending_steers: list[_ArkMaPendingSteer] = field(default_factory=list)


class _ArkMaToolReceiptStore:
    """Atomic per-upstream-session receipt journal preventing duplicate mutating tool replays across reattach."""

    def __init__(self, receipt_dir: Path) -> None:
        self._dir = Path(receipt_dir)
        self._lock = threading.Lock()

    def _path(self, session_id: str) -> Path:
        digest = hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:24]
        return self._dir / f"ark-ma-tools-{digest}.json"

    @staticmethod
    def _key(session_id: str, anchor_event_id: str | None, tool_use_id: str) -> str:
        return f"{session_id}::{anchor_event_id or ''}::{tool_use_id}"

    def _load(self, path: Path) -> dict[str, dict[str, Any]]:
        try:
            raw_text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        except OSError as exc:
            raise ArkMaClientError(
                f"Failed to read Ark MA tool receipt journal {path.name}: {exc}",
                failure_kind="contract_rejected",
            ) from exc
        try:
            raw = json.loads(raw_text)
        except (ValueError, json.JSONDecodeError) as exc:
            raise ArkMaClientError(
                f"Malformed Ark MA tool receipt journal {path.name}: {exc}",
                failure_kind="contract_rejected",
            ) from exc
        if not isinstance(raw, dict) or not isinstance(raw.get("entries"), dict):
            raise ArkMaClientError(
                f"Invalid Ark MA tool receipt journal schema in {path.name}",
                failure_kind="contract_rejected",
            )
        return dict(raw["entries"])

    def _save(self, path: Path, entries: dict[str, dict[str, Any]]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        if len(entries) > 256:
            keys = list(entries.keys())[-256:]
            entries = {k: entries[k] for k in keys}
        tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.tmp")
        tmp.write_text(
            json.dumps({"schema_version": 1, "entries": entries}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(tmp, path)

    def get(self, session_id: str, anchor_event_id: str | None, tool_use_id: str) -> dict[str, Any] | None:
        with self._lock:
            path = self._path(session_id)
            entries = self._load(path)
            key = self._key(session_id, anchor_event_id, tool_use_id)
            if key not in entries:
                return None
            row = entries[key]
            if not isinstance(row, dict):
                raise ArkMaClientError(
                    f"Malformed Ark MA tool receipt entry for '{tool_use_id}' in {path.name}",
                    failure_kind="contract_rejected",
                )
            return dict(row)

    def record_started(self, session_id: str, anchor_event_id: str | None, tool_use_id: str, *, tool_name: str) -> None:
        with self._lock:
            path = self._path(session_id)
            entries = self._load(path)
            entries[self._key(session_id, anchor_event_id, tool_use_id)] = {
                "status": "started",
                "tool_name": tool_name,
            }
            self._save(path, entries)

    def record_completed(
        self,
        session_id: str,
        anchor_event_id: str | None,
        tool_use_id: str,
        *,
        tool_name: str,
        out_text: str,
        is_error: bool,
    ) -> None:
        with self._lock:
            path = self._path(session_id)
            entries = self._load(path)
            entries[self._key(session_id, anchor_event_id, tool_use_id)] = {
                "status": "completed",
                "tool_name": tool_name,
                "out_text": out_text,
                "is_error": bool(is_error),
            }
            self._save(path, entries)


class ArkMaClient(Protocol):
    """Minimal transport seam for creating MA sessions and streaming Turn events."""

    def create_session(
        self,
        *,
        agent_id: str,
        environment_id: str | None = None,
        title: str,
        vault_ids: Sequence[str] = (),
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]: ...

    def send_turn_events(
        self,
        *,
        session_id: str,
        text: str,
        session_thread_id: str | None = None,
        timeout_seconds: float | None = None,
    ) -> list[dict[str, Any]]: ...


def extract_created_session_id(payload: Mapping[str, Any]) -> str:
    for container in (payload, payload.get("Result"), payload.get("result"), payload.get("data")):
        if isinstance(container, Mapping):
            for key in ("Id", "id", "session_id", "SessionId"):
                val = container.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()
    raise BuiltInHostError(
        "Ark Managed Agent CreateSession response missing session id",
        failure_kind="contract_rejected",
    )


def _redact_secrets(text: str, secrets: Sequence[str]) -> str:
    cleaned = text
    for secret in secrets:
        if secret and len(secret) >= 6:
            cleaned = cleaned.replace(secret, "[REDACTED]")
    return cleaned


def _response_socket(resp: Any) -> Any:
    fp = getattr(resp, "fp", None)
    if fp is not None and getattr(fp, "fp", None) is not None:
        fp = getattr(fp, "fp", None)
    raw = getattr(fp, "raw", None)
    sock = getattr(raw, "_sock", None)
    if sock is not None and hasattr(sock, "settimeout"):
        return sock
    if raw is not None and hasattr(raw, "settimeout"):
        return raw
    return None


def _expected_content_length(resp: Any) -> int | None:
    headers = getattr(resp, "headers", None)
    if headers is None or not hasattr(headers, "get"):
        return None
    raw_len = headers.get("Content-Length")
    if raw_len is None:
        return None
    try:
        parsed = int(str(raw_len).strip())
    except ValueError:
        return None
    return parsed if parsed >= 0 else None


def _read_response_body_with_deadline(
    resp: Any,
    effective_deadline: float | None,
    *,
    max_bytes: int | None = None,
) -> str:
    stream = resp.fp if isinstance(resp, urllib.error.HTTPError) and getattr(resp, "fp", None) is not None else resp
    if effective_deadline is None:
        data = stream.read(max_bytes) if max_bytes is not None else stream.read()
        return data.decode("utf-8", errors="replace")
    sock = _response_socket(resp)
    expected_length = _expected_content_length(stream)
    if expected_length is None:
        expected_length = _expected_content_length(resp)
    chunks: list[bytes] = []
    total_bytes = 0
    while True:
        if max_bytes is not None and total_bytes >= max_bytes:
            break
        if callable(getattr(stream, "isclosed", None)) and stream.isclosed():
            break
        rem = effective_deadline - time.monotonic()
        if rem <= 0:
            raise ArkMaClientError(
                "Ark MA HTTP request exceeded timeout_seconds",
                failure_kind="executor_timeout",
            )
        if sock is not None and getattr(sock, "fileno", lambda: -1)() >= 0:
            try:
                sock.settimeout(max(0.01, rem))
            except OSError:
                pass
        read_cap = min(65536, max_bytes - total_bytes) if max_bytes is not None else 65536
        read_one = getattr(stream, "read1", None)
        try:
            if callable(read_one):
                chunk = read_one(read_cap)
            else:
                try:
                    chunk = stream.read(read_cap)
                except TypeError:
                    chunk = stream.read()
                    if chunk:
                        chunks.append(chunk[:read_cap] if max_bytes is not None else chunk)
                        total_bytes += len(chunks[-1])
                    break
        except TimeoutError as exc:
            if effective_deadline - time.monotonic() <= 0.05:
                raise ArkMaClientError(
                    "Ark MA HTTP request exceeded timeout_seconds",
                    failure_kind="executor_timeout",
                ) from exc
            raise
        if not chunk:
            break
        chunks.append(chunk)
        total_bytes += len(chunk)
        if expected_length is not None and total_bytes >= expected_length:
            break
    body = b"".join(chunks)
    if effective_deadline - time.monotonic() <= 0:
        raise ArkMaClientError(
            "Ark MA HTTP request exceeded timeout_seconds",
            failure_kind="executor_timeout",
        )
    if max_bytes is None and expected_length is not None and len(body) < expected_length:
        raise http.client.IncompleteRead(body, expected_length - len(body))
    return body.decode("utf-8", errors="replace")


def _next_events_page_cursor(
    page: Mapping[str, Any],
    last_id: str | None,
) -> tuple[str, str | None]:
    next_page = page.get("next_page")
    if isinstance(next_page, str) and next_page.strip():
        return "page", next_page.strip()
    if page.get("has_more"):
        raw_next = page.get("next_cursor") or page.get("last_id") or last_id
        if isinstance(raw_next, str) and raw_next.strip():
            return "after", raw_next.strip()
    return "page", None


def _parse_event_created_at_utc(raw_value: Any) -> datetime | None:
    if not isinstance(raw_value, str):
        return None
    text = raw_value.strip()
    if not text:
        return None
    normalized = _SUBSECOND_TRUNCATE_RE.sub(r"\1", text)
    if normalized.endswith(("Z", "z")):
        normalized = normalized[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _timestamp_order_is_descending(events: Sequence[Mapping[str, Any]]) -> bool | None:
    if len(events) < 2:
        return None
    first_instant = _parse_event_created_at_utc(events[0].get("created_at"))
    last_instant = _parse_event_created_at_utc(events[-1].get("created_at"))
    if first_instant is None or last_instant is None:
        return None
    if first_instant == last_instant:
        return None
    return first_instant > last_instant


def _is_descending_by_timestamp(events: Sequence[Mapping[str, Any]], *, default: bool) -> bool:
    ts_desc = _timestamp_order_is_descending(events)
    if ts_desc is not None:
        return ts_desc
    return default


def _is_requires_action_idle_event(item: Mapping[str, Any]) -> bool:
    ev_type = str(item.get("type") or "").strip()
    reason = item.get("stop_reason")
    return (
        ev_type in {"session.status_idle", "session.thread_status_idle"}
        and isinstance(reason, Mapping)
        and str(reason.get("type") or "").strip() == "requires_action"
    )


def _segment_order_hint(segment: Sequence[Mapping[str, Any]]) -> bool | None:
    """Infer descending (True) vs ascending (False) within a single user.message turn."""
    def _check_subsegment(chunk: Sequence[Mapping[str, Any]]) -> bool | None:
        idle_idx: int | None = None
        agent_idx: int | None = None
        for idx, item in enumerate(chunk):
            ev_type = str(item.get("type") or "")
            if (
                idle_idx is None
                and ev_type in _TERMINAL_TURN_EVENT_TYPES
                and not _is_requires_action_idle_event(item)
            ):
                idle_idx = idx
            elif agent_idx is None and (
                ev_type.startswith("agent.") or ev_type == "user.tool_result"
            ):
                agent_idx = idx
        if idle_idx is not None and agent_idx is not None:
            return idle_idx < agent_idx
        return None

    subsegment: list[Mapping[str, Any]] = []
    for item in segment:
        if str(item.get("type") or "") == "user.message":
            hint = _check_subsegment(subsegment)
            if hint is not None:
                return hint
            subsegment = []
        else:
            subsegment.append(item)
    return _check_subsegment(subsegment)


def _requires_action_order_hint(segment: Sequence[Mapping[str, Any]]) -> bool | None:
    """Infer descending (True) vs ascending (False) from requires_action -> referenced tool_use order."""
    def _check_chunk(chunk: Sequence[Mapping[str, Any]]) -> bool | None:
        id_positions: dict[str, int] = {}
        for idx, item in enumerate(chunk):
            ev_id = str(item.get("id") or "").strip()
            if ev_id and ev_id not in id_positions:
                id_positions[ev_id] = idx
        for req_idx, item in enumerate(chunk):
            if not _is_requires_action_idle_event(item):
                continue
            reason = item.get("stop_reason")
            raw_ids = reason.get("event_ids") if isinstance(reason, Mapping) else None
            if not isinstance(raw_ids, list):
                continue
            for raw_ref in raw_ids:
                ref_id = str(raw_ref or "").strip()
                call_idx = id_positions.get(ref_id)
                if call_idx is not None and call_idx != req_idx:
                    return req_idx < call_idx
        return None

    subsegment: list[Mapping[str, Any]] = []
    for item in segment:
        if str(item.get("type") or "") == "user.message":
            hint = _check_chunk(subsegment)
            if hint is not None:
                return hint
            subsegment = []
        else:
            subsegment.append(item)
    return _check_chunk(subsegment)


def _events_order_is_descending(events: Sequence[Mapping[str, Any]]) -> bool:
    """Determine whether an event page is descending using timestamps, terminal hints, or tool-pause causality."""
    if len(events) < 2:
        return True
    ts_desc = _timestamp_order_is_descending(events)
    if ts_desc is not None:
        return ts_desc
    seg_hint = _segment_order_hint(events)
    if seg_hint is not None:
        return seg_hint
    ra_hint = _requires_action_order_hint(events)
    if ra_hint is not None:
        return ra_hint
    first_instant = _parse_event_created_at_utc(events[0].get("created_at"))
    last_instant = _parse_event_created_at_utc(events[-1].get("created_at"))
    return False if (first_instant is not None and last_instant is not None) else True


def _anchor_page_is_descending(
    events: Sequence[Mapping[str, Any]],
    *,
    idx_a: int,
    idx_s: int | None,
) -> bool:
    if idx_s is not None:
        return idx_a < idx_s
    ts_desc = _timestamp_order_is_descending(events)
    if ts_desc is not None:
        return ts_desc
    before = events[:idx_a]
    after = events[idx_a + 1 :]
    before_hint = _segment_order_hint(before)
    if before_hint is not None:
        return before_hint
    after_hint = _segment_order_hint(after)
    if after_hint is not None:
        return after_hint
    after_has_user = any(str(item.get("type") or "") == "user.message" for item in after)
    before_has_user = any(str(item.get("type") or "") == "user.message" for item in before)
    if after_has_user != before_has_user:
        return after_has_user
    if idx_a == 0 and after and str(after[0].get("type") or "") == "session.status_idle":
        return True
    return idx_a > 0


def _slice_session_events_window(
    events: list[dict[str, Any]],
    *,
    stop_set: set[str],
    latest_prior_id: str | None,
    anchor_event_id: str | None,
) -> list[dict[str, Any]]:
    if len(events) == 1 and latest_prior_id and str(events[0].get("id") or "") == latest_prior_id:
        return []
    if len(events) < 2:
        return events
    if anchor_event_id:
        idx_a = next((i for i, item in enumerate(events) if str(item.get("id") or "") == anchor_event_id), None)
        if idx_a is None:
            return events
        idx_s = next((i for i, item in enumerate(events) if str(item.get("id") or "") in stop_set), None)
        is_desc = _anchor_page_is_descending(events, idx_a=idx_a, idx_s=idx_s)
        if is_desc:
            events.reverse()
            idx_a = len(events) - 1 - idx_a
        return events[idx_a:]
    if latest_prior_id:
        idx_p = next((i for i, item in enumerate(events) if str(item.get("id") or "") == latest_prior_id), None)
        if idx_p is None:
            return []
        other_prior = next(
            (i for i, item in enumerate(events) if i != idx_p and str(item.get("id") or "") in stop_set),
            None,
        )
        is_desc = (idx_p < other_prior) if other_prior is not None else _is_descending_by_timestamp(events, default=True)
        return list(reversed(events[:idx_p])) if is_desc else events[idx_p + 1 :]
    if _is_descending_by_timestamp(events, default=False):
        events.reverse()
    return events


@dataclass(frozen=True)
class ArkMaHttpClient:
    """Direct HTTPS client for Ark Managed Agent sessions with per-request BYOK header pass-through."""

    base_url: str
    api_key_env: str = DEFAULT_ARK_MA_DEFAULT_API_KEY_ENV
    beta_header: str | None = DEFAULT_ARK_MA_BETA_HEADER
    model_auth_header: str | None = DEFAULT_ARK_MA_MODEL_AUTH_HEADER
    model_auth_env: str | None = None
    model_auth_prefix: str = "Bearer "
    poll_interval_seconds: float = 0.75
    environ: Mapping[str, str] | None = None
    _active_turns_lock: threading.Lock = field(
        default_factory=threading.Lock, init=False, repr=False, compare=False
    )
    _active_turns: dict[str, _ArkMaActiveTurnState] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )

    def _env_value(self, var_name: str | None) -> str:
        if not var_name or not var_name.strip():
            return ""
        source = self.environ if self.environ is not None else os.environ
        return str(source.get(var_name.strip()) or "").strip()

    def _normalized_base_url(self) -> str:
        raw = self.base_url.strip().rstrip("/")
        if not raw.startswith(("http://", "https://")):
            raise ArkMaClientError("Ark MA HTTP client requires an http:// or https:// base_url")
        return raw

    def _api_path(self, suffix: str) -> str:
        base = self._normalized_base_url()
        clean_suffix = suffix if suffix.startswith("/") else f"/{suffix}"
        if base.endswith("/api/v3"):
            return f"{base}{clean_suffix}"
        return f"{base}/api/v3{clean_suffix}"

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        body: Mapping[str, Any] | None = None,
        extra_headers: Mapping[str, str] | None = None,
        timeout_seconds: float | None = None,
        deadline: float | None = None,
    ) -> dict[str, Any]:
        api_key = self._env_value(self.api_key_env)
        if not api_key:
            raise ArkMaClientError(
                f"Ark MA API key environment variable '{self.api_key_env}' is not set",
                failure_kind="contract_rejected",
            )
        effective_deadline = (
            deadline
            if deadline is not None
            else (time.monotonic() + timeout_seconds if timeout_seconds is not None else None)
        )
        if (timeout_seconds is not None and timeout_seconds <= 0) or (
            effective_deadline is not None and effective_deadline - time.monotonic() <= 0
        ):
            raise ArkMaClientError(
                "Ark MA HTTP request exceeded timeout_seconds",
                failure_kind="executor_timeout",
            )
        headers: dict[str, str] = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        if self.beta_header and self.beta_header.strip():
            headers["X-Ark-Beta"] = self.beta_header.strip()
        secrets = [api_key]
        raw_model_token = self._env_value(self.model_auth_env)
        if raw_model_token:
            secrets.append(raw_model_token)
        if extra_headers:
            for key, value in extra_headers.items():
                headers[key] = value
                if key.lower().startswith("x-user-model-header-") and value:
                    secrets.append(value)
                    for part in value.split():
                        if len(part) >= 6:
                            secrets.append(part)
        data = json.dumps(dict(body)).encode("utf-8") if body is not None else None
        url = self._api_path(path)
        max_attempts = (1 + len(_GET_RETRY_BACKOFFS)) if method.upper() == "GET" else 1
        raw = ""
        for attempt in range(max_attempts):
            rem = (effective_deadline - time.monotonic()) if effective_deadline is not None else None
            if rem is not None and rem <= 0:
                raise ArkMaClientError(
                    "Ark MA HTTP request exceeded timeout_seconds",
                    failure_kind="executor_timeout",
                )
            socket_timeout = min(60.0, rem) if rem is not None else 60.0
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=max(0.005, socket_timeout)) as resp:
                    raw = _read_response_body_with_deadline(resp, effective_deadline)
                break
            except urllib.error.HTTPError as exc:
                try:
                    raw_detail = _read_response_body_with_deadline(
                        exc,
                        effective_deadline,
                        max_bytes=4096,
                    )
                except http.client.IncompleteRead as read_exc:
                    raw_detail = (read_exc.partial or b"").decode("utf-8", errors="replace")
                except (http.client.HTTPException, OSError):
                    raw_detail = ""
                finally:
                    exc.close()
                detail = _redact_secrets(raw_detail.strip()[:400], secrets)
                if method.upper() == "GET" and exc.code in _RETRYABLE_GET_HTTP_STATUSES and attempt + 1 < max_attempts:
                    backoff = _GET_RETRY_BACKOFFS[attempt]
                    if effective_deadline is None or (effective_deadline - time.monotonic()) > backoff:
                        time.sleep(backoff)
                        continue
                if effective_deadline is not None and effective_deadline - time.monotonic() <= 0:
                    raise ArkMaClientError(
                        "Ark MA HTTP request exceeded timeout_seconds",
                        failure_kind="executor_timeout",
                    ) from exc
                raise ArkMaClientError(
                    f"Ark MA HTTP {method} {path} returned {exc.code}: {detail}",
                    failure_kind="contract_rejected",
                    http_status=exc.code,
                ) from exc
            except TimeoutError as exc:
                if method.upper() == "GET" and attempt + 1 < max_attempts:
                    backoff = _GET_RETRY_BACKOFFS[attempt]
                    if effective_deadline is None or (effective_deadline - time.monotonic()) > backoff:
                        time.sleep(backoff)
                        continue
                raise ArkMaClientError(
                    f"Ark MA HTTP {method} {path} timed out",
                    failure_kind="executor_timeout",
                ) from exc
            except (urllib.error.URLError, http.client.HTTPException, OSError) as exc:
                raw_reason = str(exc.reason) if isinstance(exc, urllib.error.URLError) else f"{type(exc).__name__}: {exc}"
                reason = _redact_secrets(raw_reason, secrets)
                is_timeout = isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, TimeoutError)
                is_truncated = isinstance(exc, (http.client.IncompleteRead, http.client.RemoteDisconnected))
                if method.upper() == "GET" and attempt + 1 < max_attempts:
                    backoff = _GET_RETRY_BACKOFFS[attempt]
                    if effective_deadline is None or (effective_deadline - time.monotonic()) > backoff:
                        time.sleep(backoff)
                        continue
                raise ArkMaClientError(
                    f"Ark MA HTTP {method} {path} failed: {reason}",
                    failure_kind="executor_timeout" if is_timeout else "contract_rejected",
                    truncated_response=is_truncated,
                ) from exc
        try:
            payload = json.loads(raw)
        except ValueError as exc:
            raise ArkMaClientError(
                f"Ark MA HTTP {method} {path} returned invalid JSON: {exc}",
                failure_kind="contract_rejected",
                truncated_response=(method.upper() == "GET"),
            ) from exc
        if not isinstance(payload, dict):
            raise ArkMaClientError(f"Ark MA HTTP {method} {path} returned a non-object payload")
        return payload

    def _model_auth_headers(self) -> dict[str, str]:
        if not self.model_auth_env or not self.model_auth_env.strip():
            return {}
        token = self._env_value(self.model_auth_env)
        if not token:
            raise ArkMaClientError(
                f"Ark MA BYOK model credential environment variable '{self.model_auth_env}' is not set",
                failure_kind="contract_rejected",
            )
        header_name = (self.model_auth_header or DEFAULT_ARK_MA_MODEL_AUTH_HEADER).strip()
        if not _SAFE_HEADER_NAME_RE.fullmatch(header_name) or not header_name.lower().startswith("x-user-model-header-"):
            raise ArkMaClientError(
                "Ark MA BYOK model auth header must use the X-User-Model-Header-* prefix",
                failure_kind="contract_rejected",
            )
        prefix = self.model_auth_prefix
        if prefix and not token.startswith(prefix):
            header_value = f"{prefix}{token}"
        else:
            header_value = token
        return {header_name: header_value}

    def create_session(
        self,
        *,
        agent_id: str,
        environment_id: str | None = None,
        title: str,
        vault_ids: Sequence[str] = (),
        timeout_seconds: float | None = None,
        launch_guard: Callable[[], AbstractContextManager[None]] | None = None,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout_seconds if timeout_seconds is not None else None
        payload: dict[str, Any] = {
            "agent": {"type": "agent", "id": agent_id.strip()},
            "title": title[:120],
        }
        if environment_id and environment_id.strip():
            payload["environment_id"] = environment_id.strip()
        clean_vaults = [v.strip() for v in vault_ids if isinstance(v, str) and v.strip()]
        if clean_vaults:
            payload["vault_ids"] = clean_vaults
        with (launch_guard() if launch_guard is not None else nullcontext()):
            created = self._request_json(
                "POST",
                "/sessions",
                body=payload,
                timeout_seconds=deadline - time.monotonic() if deadline is not None else None,
            )
        session_id = extract_created_session_id(created)
        status = str(created.get("status") or "").strip().lower()
        while status not in {"idle", "running"}:
            remaining = (deadline - time.monotonic()) if deadline is not None else 30.0
            if remaining <= 0:
                raise ArkMaClientError(
                    "Ark MA session did not become ready before timeout_seconds",
                    failure_kind="executor_timeout",
                )
            time.sleep(min(max(0.05, self.poll_interval_seconds), remaining))
            polled = self._request_json(
                "GET",
                f"/sessions/{urllib.parse.quote(session_id, safe='')}",
                timeout_seconds=(deadline - time.monotonic()) if deadline is not None else 30.0,
            )
            status = str(polled.get("status") or "").strip().lower()
            if status in {"failed", "error", "terminated", "deleted"}:
                raise ArkMaClientError(f"Ark MA session entered terminal status '{status}' during creation")
        return created

    def _list_session_events(
        self,
        session_id: str,
        *,
        stop_ids: set[str] | None = None,
        latest_prior_id: str | None = None,
        anchor_event_id: str | None = None,
        limit: int = 50,
        max_pages: int = 50,
        timeout_seconds: float | None = None,
        deadline: float | None = None,
    ) -> list[dict[str, Any]]:
        effective_deadline = (
            deadline
            if deadline is not None
            else (time.monotonic() + timeout_seconds if timeout_seconds is not None else None)
        )
        quoted = urllib.parse.quote(session_id, safe="")
        events: list[dict[str, Any]] = []
        cursor: str | None = None
        cursor_param = "page"
        seen_page_tokens: set[str] = set()
        stop_set = stop_ids or set()
        hit_boundary = False
        page_limit = max(1, int(limit))
        pages_fetched = 0
        while pages_fetched < max(1, max_pages):
            if effective_deadline is not None and effective_deadline - time.monotonic() <= 0:
                raise ArkMaClientError(
                    "Ark MA HTTP session events list exceeded timeout_seconds",
                    failure_kind="executor_timeout",
                )
            query = f"/sessions/{quoted}/events?limit={page_limit}&order=desc"
            if cursor:
                query += f"&{cursor_param}={urllib.parse.quote(cursor, safe='')}"
            try:
                page = self._request_json("GET", query, deadline=effective_deadline)
            except ArkMaClientError as exc:
                if exc.truncated_response and page_limit > 5:
                    page_limit = max(5, page_limit // 2)
                    continue
                raise
            pages_fetched += 1
            batch = page.get("data")
            if not isinstance(batch, list) or not batch:
                break
            added = 0
            last_id: str | None = None
            for item in batch:
                if isinstance(item, dict):
                    events.append(item)
                    added += 1
                    ev_id = item.get("id")
                    if isinstance(ev_id, str) and ev_id.strip():
                        last_id = ev_id.strip()
                        if (anchor_event_id and last_id == anchor_event_id) or (last_id in stop_set):
                            hit_boundary = True
            if hit_boundary:
                break
            cursor_param, next_cursor = _next_events_page_cursor(page, last_id)
            if not next_cursor or added == 0 or next_cursor in seen_page_tokens:
                break
            seen_page_tokens.add(next_cursor)
            cursor = next_cursor
        return _slice_session_events_window(
            events,
            stop_set=stop_set,
            latest_prior_id=latest_prior_id,
            anchor_event_id=anchor_event_id,
        )

    def interrupt_session(
        self,
        session_id: str,
        *,
        session_thread_id: str | None = None,
        timeout_seconds: float = 5.0,
        deadline: float | None = None,
    ) -> bool:
        """Send a best-effort ``user.interrupt`` to clear a running turn or stale requires_action barrier."""
        quoted = urllib.parse.quote(session_id, safe="")
        event_item: dict[str, Any] = {"type": "user.interrupt"}
        if session_thread_id and session_thread_id.strip():
            event_item["session_thread_id"] = session_thread_id.strip()
        req_id = f"loopx_int_{uuid.uuid4().hex[:14]}"
        effective_timeout = max(0.005, timeout_seconds)
        if deadline is not None:
            rem = deadline - time.monotonic()
            if rem <= 0:
                return False
            effective_timeout = min(effective_timeout, rem)
        try:
            self._request_json(
                "POST",
                f"/sessions/{quoted}/events",
                body={"events": [event_item]},
                extra_headers={"X-Client-Request-Id": req_id, "X-Request-Id": req_id},
                timeout_seconds=effective_timeout,
                deadline=deadline,
            )
            return True
        except ArkMaClientError:
            return False

    @staticmethod
    def _latest_event_needs_pre_interrupt(events: Sequence[Mapping[str, Any]]) -> bool:
        if not events:
            return False
        ts_desc = _events_order_is_descending(events)
        latest = events[-1] if (len(events) >= 2 and ts_desc is False) else events[0]
        ev_type = str(latest.get("type") or "").strip()
        if ev_type in {
            "session.status_running",
            "session.thread_status_running",
            "span.model_request_start",
            "agent.tool_use",
        }:
            return True
        reason = latest.get("stop_reason")
        return (
            ev_type in {"session.status_idle", "session.thread_status_idle"}
            and isinstance(reason, Mapping)
            and str(reason.get("type") or "").strip() == "requires_action"
        )

    @staticmethod
    def _is_requires_action_event(item: Mapping[str, Any]) -> bool:
        reason = item.get("stop_reason")
        return (
            _is_requires_action_idle_event(item)
            and isinstance(reason, Mapping)
            and isinstance(reason.get("event_ids"), list)
        )

    @staticmethod
    def _collect_requires_action_ids(
        item: Mapping[str, Any],
        *,
        submitted_ids: set[str],
        target_ids: list[str],
    ) -> bool:
        if not ArkMaHttpClient._is_requires_action_event(item):
            return False
        reason = item.get("stop_reason")
        assert isinstance(reason, Mapping)
        for raw_tid in reason["event_ids"]:
            if isinstance(raw_tid, str):
                clean_tid = raw_tid.strip()
                if clean_tid and clean_tid not in submitted_ids and clean_tid not in target_ids:
                    target_ids.append(clean_tid)
        return True

    def _prepare_prior_events(
        self,
        session_id: str,
        *,
        session_thread_id: str | None,
        deadline: float | None,
        clear_stale_requires_action: bool,
        launch_guard: Callable[[], AbstractContextManager[None]] | None = None,
        prior_events: list[dict[str, Any]] | None = None,
    ) -> tuple[set[str], str | None]:
        if prior_events is None:
            prior_events = self._list_session_events(session_id, limit=5, max_pages=1, deadline=deadline)
        if clear_stale_requires_action and self._latest_event_needs_pre_interrupt(prior_events):
            rem = (deadline - time.monotonic()) if deadline is not None else 5.0
            if deadline is not None and rem <= 0:
                raise ArkMaClientError(
                    "Ark MA turn exceeded timeout_seconds before preflight interrupt",
                    failure_kind="executor_timeout",
                )
            with (launch_guard() if launch_guard is not None else nullcontext()):
                interrupted = self.interrupt_session(
                    session_id,
                    session_thread_id=session_thread_id,
                    timeout_seconds=min(5.0, max(0.005, rem)),
                    deadline=deadline,
                )
            if interrupted:
                rem_wait = (deadline - time.monotonic()) if deadline is not None else None
                if rem_wait is not None and rem_wait <= 0:
                    raise ArkMaClientError(
                        "Ark MA turn exceeded timeout_seconds after preflight interrupt",
                        failure_kind="executor_timeout",
                    )
                if rem_wait is None:
                    time.sleep(0.25)
                elif rem_wait > 0.2:
                    time.sleep(min(0.25, rem_wait - 0.1))
                prior_events = self._list_session_events(session_id, limit=5, max_pages=1, deadline=deadline)
            elif deadline is not None and deadline - time.monotonic() <= 0:
                raise ArkMaClientError(
                    "Ark MA turn exceeded timeout_seconds during preflight interrupt",
                    failure_kind="executor_timeout",
                )
        seen_ids: set[str] = {
            str(item.get("id")) for item in prior_events if isinstance(item.get("id"), str) and item.get("id")
        }
        latest_prior_id: str | None = None
        if prior_events:
            ts_desc = _events_order_is_descending(prior_events)
            raw_latest = (
                prior_events[-1].get("id")
                if len(prior_events) >= 2 and ts_desc is False
                else prior_events[0].get("id")
            )
            if isinstance(raw_latest, str) and raw_latest.strip():
                latest_prior_id = raw_latest.strip()
        return seen_ids, latest_prior_id

    def _interrupt_within_deadline(
        self,
        session_id: str,
        *,
        session_thread_id: str | None,
        deadline: float | None,
    ) -> None:
        if deadline is None:
            self.interrupt_session(session_id, session_thread_id=session_thread_id)
            return
        rem = deadline - time.monotonic()
        if rem <= 0.05:
            return
        self.interrupt_session(
            session_id,
            session_thread_id=session_thread_id,
            timeout_seconds=min(5.0, rem),
            deadline=deadline,
        )

    def _should_stop_for_cancel_or_detach(
        self,
        *,
        session_id: str,
        session_thread_id: str | None,
        cancel_event: threading.Event | None,
        detach_event: threading.Event | None,
        deadline: float | None,
        send_interrupt_on_cancel: bool,
    ) -> bool:
        if detach_event is not None and detach_event.is_set():
            return True
        if cancel_event is not None and cancel_event.is_set():
            if send_interrupt_on_cancel:
                self._interrupt_within_deadline(
                    session_id, session_thread_id=session_thread_id, deadline=deadline
                )
            return True
        return False

    def _execute_requires_action_round(
        self,
        *,
        session_id: str,
        quoted: str,
        session_thread_id: str | None,
        requires_action_ids: Sequence[str],
        tool_use_by_id: Mapping[str, dict[str, Any]],
        submitted_tool_use_ids: set[str],
        collected: Sequence[Mapping[str, Any]],
        seen_ids: set[str],
        tool_executor: Callable[[Mapping[str, Any], float | None], tuple[str, bool]],
        cancel_event: threading.Event | None,
        detach_event: threading.Event | None,
        deadline: float | None,
        remaining_fn: Callable[[], float | None],
        anchor_event_id: str | None = None,
        tool_receipt_store: _ArkMaToolReceiptStore | None = None,
        pending_queue_notice: Callable[[], str | None] | None = None,
        last_injected_notice: list[str] | None = None,
        turn_state: _ArkMaActiveTurnState | None = None,
    ) -> tuple[bool, str | None]:
        pending_uses: list[dict[str, Any]] = []
        for tid in requires_action_ids:
            ev = tool_use_by_id.get(tid)
            if ev is None:
                continue
            if str(ev.get("evaluated_permission") or "").strip().lower() == "ask":
                return False, None
            pending_uses.append(ev)
        if not pending_uses:
            return False, None

        tool_results: list[dict[str, Any]] = []
        pending_ids: list[str] = []
        for ev in pending_uses:
            if self._should_stop_for_cancel_or_detach(
                session_id=session_id,
                session_thread_id=session_thread_id,
                cancel_event=cancel_event,
                detach_event=detach_event,
                deadline=deadline,
                send_interrupt_on_cancel=True,
            ):
                return False, None
            rem_for_tool = remaining_fn()
            tid = str(ev["id"])
            tool_name = str(ev.get("name") or "").strip().lower()
            is_mutating = tool_name not in _READ_ONLY_TOOL_NAMES
            prior_receipt = (
                tool_receipt_store.get(session_id, anchor_event_id, tid)
                if (is_mutating and tool_receipt_store is not None)
                else None
            )
            if prior_receipt is not None:
                prior_status = prior_receipt.get("status")
                prior_tool_name = prior_receipt.get("tool_name")
                prior_out_text = prior_receipt.get("out_text")
                prior_is_error = prior_receipt.get("is_error")
                if (
                    prior_status == "completed"
                    and isinstance(prior_tool_name, str)
                    and prior_tool_name.strip().lower() == tool_name
                    and isinstance(prior_out_text, str)
                    and isinstance(prior_is_error, bool)
                ):
                    out_text = prior_out_text
                    is_error = prior_is_error
                else:
                    raise ArkMaClientError(
                        f"Ark MA mutating tool '{tool_name}' ({tid}) has an unknown prior write outcome; refusing automatic replay",
                        failure_kind="contract_rejected",
                    )
            else:
                if is_mutating and tool_receipt_store is not None:
                    tool_receipt_store.record_started(
                        session_id, anchor_event_id, tid, tool_name=tool_name
                    )
                out_text, is_error = tool_executor(ev, rem_for_tool)
                if is_mutating and tool_receipt_store is not None:
                    tool_receipt_store.record_completed(
                        session_id,
                        anchor_event_id,
                        tid,
                        tool_name=tool_name,
                        out_text=str(out_text),
                        is_error=bool(is_error),
                    )
            if self._should_stop_for_cancel_or_detach(
                session_id=session_id,
                session_thread_id=session_thread_id,
                cancel_event=cancel_event,
                detach_event=detach_event,
                deadline=deadline,
                send_interrupt_on_cancel=True,
            ):
                return False, None
            result_ev: dict[str, Any] = {
                "type": "user.tool_result",
                "tool_use_id": tid,
                "content": [{"type": "text", "text": str(out_text)}],
                "is_error": bool(is_error),
            }
            if session_thread_id and session_thread_id.strip():
                result_ev["session_thread_id"] = session_thread_id.strip()
            tool_results.append(result_ev)
            pending_ids.append(tid)

        if self._should_stop_for_cancel_or_detach(
            session_id=session_id,
            session_thread_id=session_thread_id,
            cancel_event=cancel_event,
            detach_event=detach_event,
            deadline=deadline,
            send_interrupt_on_cancel=True,
        ):
            return False, None
        remaining_fn()
        injected_notice = ""
        if pending_queue_notice is not None and tool_results:
            try:
                raw_notice = pending_queue_notice()
            except (KeyError, OSError, RuntimeError, ValueError, TypeError):
                raw_notice = None
            if cancel_event is not None and cancel_event.is_set():
                self._interrupt_within_deadline(
                    session_id, session_thread_id=session_thread_id, deadline=deadline
                )
                return False, None
            clean_notice = raw_notice.strip() if isinstance(raw_notice, str) else ""
            prev_notice = last_injected_notice[0] if last_injected_notice else ""
            if clean_notice and clean_notice != prev_notice:
                content = tool_results[-1].get("content")
                if isinstance(content, list):
                    content.append({"type": "text", "text": clean_notice})
                    injected_notice = clean_notice
        for prev_ev in collected:
            prev_id = str(prev_ev.get("id") or "")
            if prev_id:
                seen_ids.add(prev_id)
        tr_req_id = f"loopx_tr_{uuid.uuid4().hex[:14]}"
        tr_headers: dict[str, str] = {
            "X-Client-Request-Id": tr_req_id,
            "X-Request-Id": tr_req_id,
            **self._model_auth_headers(),
        }
        tr_posted = self._request_json(
            "POST",
            f"/sessions/{quoted}/events",
            body={"events": tool_results},
            extra_headers=tr_headers,
            deadline=deadline,
        )
        submitted_tool_use_ids.update(pending_ids)
        if injected_notice and last_injected_notice is not None:
            last_injected_notice[0] = injected_notice
        if turn_state is not None:
            self._flush_pending_steers_after_tool_result(
                turn_state=turn_state,
                deadline=deadline,
            )
        tr_data = tr_posted.get("data")
        new_anchor: str | None = None
        if isinstance(tr_data, list) and tr_data and isinstance(tr_data[0], dict):
            raw_tr_anchor = tr_data[0].get("id")
            if isinstance(raw_tr_anchor, str) and raw_tr_anchor.strip():
                new_anchor = raw_tr_anchor.strip()
        return True, new_anchor

    def _post_user_message(
        self,
        *,
        quoted: str,
        text: str,
        session_thread_id: str | None,
        deadline: float | None,
        content_blocks: Sequence[Mapping[str, Any]] | None = None,
    ) -> str | None:
        request_id = f"loopx_{uuid.uuid4().hex[:16]}"
        extra_headers: dict[str, str] = {
            "X-Client-Request-Id": request_id,
            "X-Request-Id": request_id,
            **self._model_auth_headers(),
        }
        content: list[dict[str, Any]] = [
            dict(block) for block in (content_blocks or ()) if isinstance(block, Mapping)
        ]
        content.append({"type": "text", "text": text})
        event_item: dict[str, Any] = {
            "type": "user.message",
            "content": content,
        }
        if session_thread_id and session_thread_id.strip():
            event_item["session_thread_id"] = session_thread_id.strip()
        posted = self._request_json(
            "POST",
            f"/sessions/{quoted}/events",
            body={"events": [event_item]},
            extra_headers=extra_headers,
            deadline=deadline,
        )
        posted_data = posted.get("data")
        if isinstance(posted_data, list) and posted_data and isinstance(posted_data[0], dict):
            raw_anchor = posted_data[0].get("id")
            if isinstance(raw_anchor, str) and raw_anchor.strip():
                return raw_anchor.strip()
        return None

    @contextmanager
    def _active_turn_scope(
        self,
        *,
        session_id: str,
        quoted: str,
        session_thread_id: str | None,
        has_tool_executor: bool,
    ):
        turn_state = _ArkMaActiveTurnState(
            session_id=session_id,
            quoted=quoted,
            session_thread_id=session_thread_id,
            has_tool_executor=has_tool_executor,
        )
        with self._active_turns_lock:
            self._active_turns[session_id] = turn_state
        try:
            yield turn_state
        finally:
            with self._active_turns_lock:
                if self._active_turns.get(session_id) is turn_state:
                    self._active_turns.pop(session_id, None)
            with turn_state.lock:
                turn_state.closed = True
                turn_state.in_requires_action = False
                abandoned = list(turn_state.pending_steers)
                turn_state.pending_steers.clear()
            for entry in abandoned:
                entry.error = ArkMaClientError(
                    "Active Ark MA turn ended before steering input could be delivered",
                    failure_kind="contract_rejected",
                )
                entry.done.set()

    def _flush_pending_steers_after_tool_result(
        self,
        *,
        turn_state: _ArkMaActiveTurnState,
        deadline: float | None,
    ) -> None:
        """Dispatch buffered mid-turn steers right after user.tool_result resumes the turn."""
        while True:
            with turn_state.lock:
                if not turn_state.pending_steers:
                    turn_state.in_requires_action = False
                    return
                batch = list(turn_state.pending_steers)
                turn_state.pending_steers.clear()
            for entry in batch:
                try:
                    event_id = self._post_user_message(
                        quoted=turn_state.quoted,
                        text=entry.text,
                        session_thread_id=entry.session_thread_id or turn_state.session_thread_id,
                        deadline=deadline,
                        content_blocks=entry.content_blocks,
                    )
                    entry.event_id = event_id
                except Exception as exc:  # noqa: BLE001 - isolate steer errors from active turn
                    entry.error = exc
                finally:
                    entry.done.set()

    def steer_active_turn(
        self,
        *,
        session_id: str,
        text: str,
        session_thread_id: str | None = None,
        timeout_seconds: float | None = 30.0,
        content_blocks: Sequence[Mapping[str, Any]] | None = None,
    ) -> dict[str, str]:
        """Inject a mid-turn user.message into an active Ark MA turn.

        When the turn is running, sends ``user.message`` directly. When the turn
        is paused in ``requires_action`` (executing self-hosted tools) or races
        into ``RequiresActionRejected``, buffers the steer and flushes it
        immediately after ``user.tool_result`` resumes the session.
        """
        clean_session = str(session_id or "").strip()
        clean_text = str(text or "").strip()
        if not clean_session or not clean_text:
            raise ArkMaClientError(
                "Ark MA steering requires a non-empty session_id and message text",
                failure_kind="contract_rejected",
            )
        if timeout_seconds is not None and timeout_seconds <= 0:
            raise ArkMaClientError(
                "Ark MA HTTP steering exceeded timeout_seconds",
                failure_kind="executor_timeout",
            )
        deadline = time.monotonic() + timeout_seconds if timeout_seconds is not None else None
        with self._active_turns_lock:
            turn_state = self._active_turns.get(clean_session)
        if turn_state is None:
            raise ArkMaClientError(
                "No active Ark MA turn is running for this session",
                failure_kind="contract_rejected",
            )

        pending: _ArkMaPendingSteer | None = None
        with turn_state.lock:
            if turn_state.closed:
                raise ArkMaClientError(
                    "Active Ark MA turn already ended before steering input could be delivered",
                    failure_kind="contract_rejected",
                )
            if turn_state.in_requires_action:
                pending = _ArkMaPendingSteer(
                    text=clean_text,
                    session_thread_id=session_thread_id,
                    content_blocks=content_blocks,
                )
                turn_state.pending_steers.append(pending)

        if pending is None:
            try:
                event_id = self._post_user_message(
                    quoted=turn_state.quoted,
                    text=clean_text,
                    session_thread_id=session_thread_id or turn_state.session_thread_id,
                    deadline=deadline,
                    content_blocks=content_blocks,
                )
                return {
                    "event_id": event_id or "",
                    "landed": "steered",
                    "delivery_mode": "mid_turn_steer",
                }
            except ArkMaClientError as exc:
                if not (_is_requires_action_rejected(exc) and turn_state.has_tool_executor):
                    raise
                with turn_state.lock:
                    if turn_state.closed:
                        raise
                    pending = _ArkMaPendingSteer(
                        text=clean_text,
                        session_thread_id=session_thread_id,
                        content_blocks=content_blocks,
                    )
                    turn_state.pending_steers.append(pending)

        wait_budget = (
            max(0.0, deadline - time.monotonic())
            if deadline is not None
            else None
        )
        if not pending.done.wait(timeout=wait_budget):
            with turn_state.lock:
                if pending in turn_state.pending_steers:
                    turn_state.pending_steers.remove(pending)
                    raise ArkMaClientError(
                        "Timed out waiting for Ark MA self-hosted tool round to complete before steering",
                        failure_kind="executor_timeout",
                    )
            if not pending.done.wait(timeout=5.0):
                raise ArkMaClientError(
                    "Timed out waiting for in-flight Ark MA steering dispatch after tool_result",
                    failure_kind="executor_timeout",
                )
        if pending.error is not None:
            raise pending.error
        return {
            "event_id": pending.event_id or "",
            "landed": "steered",
            "delivery_mode": pending.delivery_mode,
        }

    def _consume_polled_events(
        self,
        recent_events: Sequence[dict[str, Any]],
        *,
        seen_ids: set[str],
        emitted_ids: set[str],
        anchor_event_id: str | None,
        anchor_seen: bool,
        collected: list[dict[str, Any]],
        on_event: Callable[[dict[str, Any]], None] | None,
        tool_use_by_id: dict[str, dict[str, Any]],
        submitted_tool_use_ids: set[str],
        has_tool_executor: bool = False,
    ) -> tuple[bool, bool, list[str], bool]:
        requires_action_ids: list[str] = []
        saw_non_action_terminal = False
        terminal_seen = False

        # Bound the current turn chronologically from its anchor through its first
        # true (non-requires_action) terminal event so later turns present on the
        # same page never leak into tool deduplication, callbacks, or reduction.
        turn_slice: list[dict[str, Any]] = []
        slice_anchor_seen = anchor_seen
        for item in recent_events:
            ev_id = str(item.get("id") or "")
            if ev_id and ev_id in seen_ids:
                continue
            ev_type = str(item.get("type") or "").strip()
            if anchor_event_id and ev_id == anchor_event_id:
                slice_anchor_seen = True
            elif anchor_event_id is None and ev_type == "user.message":
                slice_anchor_seen = True
            if not slice_anchor_seen:
                continue
            turn_slice.append(item)
            if ev_type in _TERMINAL_TURN_EVENT_TYPES and not self._is_requires_action_event(item):
                break

        anchor_seen = slice_anchor_seen
        for item in turn_slice:
            if str(item.get("type") or "").strip() == "user.tool_result":
                raw_tid = item.get("tool_use_id")
                if isinstance(raw_tid, str) and raw_tid.strip():
                    submitted_tool_use_ids.add(raw_tid.strip())

        for item in turn_slice:
            ev_id = str(item.get("id") or "")
            if ev_id and ev_id in emitted_ids:
                continue
            if ev_id:
                emitted_ids.add(ev_id)
            collected.append(item)
            if on_event is not None:
                on_event(item)
            ev_type = str(item.get("type") or "").strip()
            if ev_type == "agent.tool_use" and ev_id:
                tool_use_by_id[ev_id] = item
            if ev_type in _TERMINAL_TURN_EVENT_TYPES:
                before_len = len(requires_action_ids)
                if not self._collect_requires_action_ids(
                    item,
                    submitted_ids=submitted_tool_use_ids,
                    target_ids=requires_action_ids,
                ):
                    terminal_seen = True
                    saw_non_action_terminal = True
                    break
                reason = item.get("stop_reason")
                has_empty_action_ids = isinstance(reason, Mapping) and not reason.get("event_ids")
                if len(requires_action_ids) > before_len or (
                    not has_tool_executor and has_empty_action_ids
                ):
                    terminal_seen = True
        return anchor_seen, terminal_seen, requires_action_ids, saw_non_action_terminal

    def send_turn_events(
        self,
        *,
        session_id: str,
        text: str,
        session_thread_id: str | None = None,
        timeout_seconds: float | None = None,
        idle_timeout_seconds: float | None = None,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        on_anchor: Callable[[str], None] | None = None,
        cancel_event: threading.Event | None = None,
        detach_event: threading.Event | None = None,
        tool_executor: Callable[[Mapping[str, Any], float | None], tuple[str, bool]] | None = None,
        max_tool_rounds: int | None = None,
        launch_guard: Callable[[], AbstractContextManager[None]] | None = None,
        tool_receipt_dir: Path | None = None,
        content_blocks: Sequence[Mapping[str, Any]] | None = None,
        pending_queue_notice: Callable[[], str | None] | None = None,
    ) -> list[dict[str, Any]]:
        if timeout_seconds is not None and timeout_seconds <= 0:
            raise ArkMaClientError(
                "Ark MA HTTP session events send exceeded timeout_seconds",
                failure_kind="executor_timeout",
            )
        if idle_timeout_seconds is not None and idle_timeout_seconds <= 0:
            raise ArkMaClientError(
                "Ark MA HTTP session events send exceeded idle_timeout_seconds",
                failure_kind="executor_timeout",
            )
        deadline = time.monotonic() + timeout_seconds if timeout_seconds is not None else None
        quoted = urllib.parse.quote(session_id, safe="")
        initial_prior_events = self._list_session_events(session_id, limit=5, max_pages=1, deadline=deadline)
        with (launch_guard() if launch_guard is not None else nullcontext()):
            seen_ids, latest_prior_id = self._prepare_prior_events(
                session_id,
                session_thread_id=session_thread_id,
                deadline=deadline,
                clear_stale_requires_action=tool_executor is not None,
                launch_guard=None,
                prior_events=initial_prior_events,
            )
            anchor_event_id = self._post_user_message(
                quoted=quoted,
                text=text,
                session_thread_id=session_thread_id,
                deadline=deadline,
                content_blocks=content_blocks,
            )
        with self._active_turn_scope(
            session_id=session_id,
            quoted=quoted,
            session_thread_id=session_thread_id,
            has_tool_executor=tool_executor is not None,
        ) as turn_state:
            if anchor_event_id and on_anchor is not None:
                on_anchor(anchor_event_id)
            return self._poll_turn_events(
                session_id=session_id,
                quoted=quoted,
                session_thread_id=session_thread_id,
                anchor_event_id=anchor_event_id,
                seen_ids=seen_ids,
                latest_prior_id=latest_prior_id,
                deadline=deadline,
                idle_timeout_seconds=idle_timeout_seconds,
                on_event=on_event,
                on_anchor=on_anchor,
                cancel_event=cancel_event,
                detach_event=detach_event,
                tool_executor=tool_executor,
                max_tool_rounds=max_tool_rounds,
                tool_receipt_store=_ArkMaToolReceiptStore(tool_receipt_dir) if tool_receipt_dir is not None else None,
                pending_queue_notice=pending_queue_notice,
                turn_state=turn_state,
            )

    def resume_turn_events(
        self,
        *,
        session_id: str,
        anchor_event_id: str,
        session_thread_id: str | None = None,
        timeout_seconds: float | None = None,
        idle_timeout_seconds: float | None = None,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        on_anchor: Callable[[str], None] | None = None,
        cancel_event: threading.Event | None = None,
        detach_event: threading.Event | None = None,
        tool_executor: Callable[[Mapping[str, Any], float | None], tuple[str, bool]] | None = None,
        max_tool_rounds: int | None = None,
        tool_receipt_dir: Path | None = None,
    ) -> list[dict[str, Any]]:
        """Reattach to an already-dispatched Ark MA turn from its persisted anchor event ID."""
        clean_anchor = str(anchor_event_id or "").strip()
        if not clean_anchor:
            raise ArkMaClientError(
                "Ark MA resume_turn_events requires a non-empty anchor_event_id",
                failure_kind="contract_rejected",
            )
        if timeout_seconds is not None and timeout_seconds <= 0:
            raise ArkMaClientError(
                "Ark MA HTTP session events resume exceeded timeout_seconds",
                failure_kind="executor_timeout",
            )
        if idle_timeout_seconds is not None and idle_timeout_seconds <= 0:
            raise ArkMaClientError(
                "Ark MA HTTP session events resume exceeded idle_timeout_seconds",
                failure_kind="executor_timeout",
            )
        deadline = time.monotonic() + timeout_seconds if timeout_seconds is not None else None
        quoted = urllib.parse.quote(session_id, safe="")
        return self._poll_turn_events(
            session_id=session_id,
            quoted=quoted,
            session_thread_id=session_thread_id,
            anchor_event_id=clean_anchor,
            seen_ids=set(),
            latest_prior_id=None,
            deadline=deadline,
            idle_timeout_seconds=idle_timeout_seconds,
            on_event=on_event,
            on_anchor=on_anchor,
            cancel_event=cancel_event,
            detach_event=detach_event,
            tool_executor=tool_executor,
            max_tool_rounds=max_tool_rounds,
            tool_receipt_store=_ArkMaToolReceiptStore(tool_receipt_dir) if tool_receipt_dir is not None else None,
        )

    def _resume_requires_action_round(
        self,
        *,
        session_id: str,
        quoted: str,
        session_thread_id: str | None,
        requires_action_ids: list[str],
        tool_use_by_id: dict[str, dict[str, Any]],
        submitted_tool_use_ids: set[str],
        collected: list[dict[str, Any]],
        seen_ids: set[str],
        tool_executor: Callable[[Mapping[str, Any], float | None], tuple[str, bool]],
        cancel_event: threading.Event | None,
        detach_event: threading.Event | None,
        deadline: float | None,
        remaining_fn: Callable[[], float | None],
        tool_rounds: int,
        max_tool_rounds: int | None,
        on_anchor: Callable[[str], None] | None,
        anchor_event_id: str | None = None,
        tool_receipt_store: _ArkMaToolReceiptStore | None = None,
        pending_queue_notice: Callable[[], str | None] | None = None,
        last_injected_notice: list[str] | None = None,
        turn_state: _ArkMaActiveTurnState | None = None,
    ) -> tuple[bool, str | None]:
        if max_tool_rounds is not None and tool_rounds >= max(1, max_tool_rounds):
            raise ArkMaClientError(
                f"Ark MA self-hosted tool continuation exceeded max_tool_rounds ({max_tool_rounds})",
                failure_kind="contract_rejected",
            )
        if turn_state is not None:
            with turn_state.lock:
                turn_state.in_requires_action = True
        resumed = False
        new_anchor: str | None = None
        try:
            resumed, new_anchor = self._execute_requires_action_round(
                session_id=session_id,
                quoted=quoted,
                session_thread_id=session_thread_id,
                requires_action_ids=requires_action_ids,
                tool_use_by_id=tool_use_by_id,
                submitted_tool_use_ids=submitted_tool_use_ids,
                collected=collected,
                seen_ids=seen_ids,
                tool_executor=tool_executor,
                cancel_event=cancel_event,
                detach_event=detach_event,
                deadline=deadline,
                remaining_fn=remaining_fn,
                anchor_event_id=anchor_event_id,
                tool_receipt_store=tool_receipt_store,
                pending_queue_notice=pending_queue_notice,
                last_injected_notice=last_injected_notice,
                turn_state=turn_state,
            )
        finally:
            if turn_state is not None and not resumed:
                with turn_state.lock:
                    turn_state.in_requires_action = False
        if resumed and new_anchor and on_anchor is not None:
            on_anchor(new_anchor)
        return resumed, new_anchor

    def _poll_turn_events(
        self,
        *,
        session_id: str,
        quoted: str,
        session_thread_id: str | None,
        anchor_event_id: str | None,
        seen_ids: set[str],
        latest_prior_id: str | None,
        deadline: float | None,
        idle_timeout_seconds: float | None,
        on_event: Callable[[dict[str, Any]], None] | None,
        on_anchor: Callable[[str], None] | None,
        cancel_event: threading.Event | None,
        detach_event: threading.Event | None,
        tool_executor: Callable[[Mapping[str, Any], float | None], tuple[str, bool]] | None,
        max_tool_rounds: int | None,
        tool_receipt_store: _ArkMaToolReceiptStore | None = None,
        pending_queue_notice: Callable[[], str | None] | None = None,
        turn_state: _ArkMaActiveTurnState | None = None,
    ) -> list[dict[str, Any]]:
        last_activity = time.monotonic()

        def active_deadline() -> float | None:
            idle_dl = (last_activity + idle_timeout_seconds) if idle_timeout_seconds is not None else None
            if deadline is None:
                return idle_dl
            if idle_dl is None:
                return deadline
            return min(deadline, idle_dl)

        def raise_if_idle_stalled(exc: ArkMaClientError | None = None) -> None:
            now_ts = time.monotonic()
            if deadline is not None and deadline - now_ts <= 0:
                if exc is not None:
                    raise exc
                raise ArkMaClientError(
                    "Ark MA HTTP session events send exceeded timeout_seconds",
                    failure_kind="executor_timeout",
                )
            if idle_timeout_seconds is not None and (last_activity + idle_timeout_seconds) - now_ts <= 0:
                self._interrupt_within_deadline(
                    session_id,
                    session_thread_id=session_thread_id,
                    deadline=deadline,
                )
                raise ArkMaClientError(
                    "Ark MA HTTP session stalled without new events (idle_timeout_seconds)",
                    failure_kind="executor_timeout",
                ) from exc

        def remaining() -> float | None:
            raise_if_idle_stalled()
            step_dl = active_deadline()
            if step_dl is None:
                return None
            return max(0.0, step_dl - time.monotonic())

        collected: list[dict[str, Any]] = []
        emitted_ids: set[str] = set()
        tool_use_by_id: dict[str, dict[str, Any]] = {}
        submitted_tool_use_ids: set[str] = set()
        last_injected_notice: list[str] = [""]
        tool_rounds = 0
        round_start_idx = 0
        anchor_seen = False
        terminal_seen = False
        poll_step = max(0.05, self.poll_interval_seconds)

        scope = (
            nullcontext(turn_state)
            if turn_state is not None
            else self._active_turn_scope(
                session_id=session_id,
                quoted=quoted,
                session_thread_id=session_thread_id,
                has_tool_executor=tool_executor is not None,
            )
        )
        with scope as turn_state:
            while True:
                if self._should_stop_for_cancel_or_detach(
                    session_id=session_id,
                    session_thread_id=session_thread_id,
                    cancel_event=cancel_event,
                    detach_event=detach_event,
                    deadline=deadline,
                    send_interrupt_on_cancel=tool_executor is not None,
                ):
                    return collected
                try:
                    recent_events = self._list_session_events(
                        session_id,
                        stop_ids=seen_ids,
                        latest_prior_id=latest_prior_id if anchor_event_id is None else None,
                        anchor_event_id=anchor_event_id,
                        limit=50,
                        deadline=active_deadline(),
                    )
                except ArkMaClientError as exc:
                    if exc.failure_kind == "executor_timeout":
                        raise_if_idle_stalled(exc)
                    raise
                prev_count = len(collected)
                remaining()
                anchor_seen, batch_terminal, requires_action_ids, saw_non_action_terminal = (
                    self._consume_polled_events(
                        recent_events,
                        seen_ids=seen_ids,
                        emitted_ids=emitted_ids,
                        anchor_event_id=anchor_event_id,
                        anchor_seen=anchor_seen,
                        collected=collected,
                        on_event=on_event,
                        tool_use_by_id=tool_use_by_id,
                        submitted_tool_use_ids=submitted_tool_use_ids,
                        has_tool_executor=tool_executor is not None,
                    )
                )
                if len(collected) > prev_count:
                    last_activity = time.monotonic()
                terminal_seen = terminal_seen or batch_terminal
                if requires_action_ids and not saw_non_action_terminal and tool_executor is not None:
                    resumed, new_anchor = self._resume_requires_action_round(
                        session_id=session_id,
                        quoted=quoted,
                        session_thread_id=session_thread_id,
                        requires_action_ids=requires_action_ids,
                        tool_use_by_id=tool_use_by_id,
                        submitted_tool_use_ids=submitted_tool_use_ids,
                        collected=collected,
                        seen_ids=seen_ids,
                        tool_executor=tool_executor,
                        cancel_event=cancel_event,
                        detach_event=detach_event,
                        deadline=deadline,
                        remaining_fn=remaining,
                        tool_rounds=tool_rounds,
                        max_tool_rounds=max_tool_rounds,
                        on_anchor=on_anchor,
                        anchor_event_id=anchor_event_id,
                        tool_receipt_store=tool_receipt_store,
                        pending_queue_notice=pending_queue_notice,
                        last_injected_notice=last_injected_notice,
                        turn_state=turn_state,
                    )
                    if not resumed:
                        return collected
                    last_activity = time.monotonic()
                    if new_anchor:
                        anchor_event_id = new_anchor
                        anchor_seen = False
                    round_start_idx = len(collected)
                    tool_rounds += 1
                    terminal_seen = False
                    continue
                if terminal_seen:
                    remaining()
                    return collected
                try:
                    session_state = self._request_json(
                        "GET",
                        f"/sessions/{quoted}",
                        deadline=active_deadline(),
                    )
                except ArkMaClientError as exc:
                    if exc.failure_kind == "executor_timeout":
                        raise_if_idle_stalled(exc)
                    raise
                status = str(session_state.get("status") or "").strip().lower()
                if status == "idle":
                    try:
                        catchup_events = self._list_session_events(
                            session_id,
                            stop_ids=seen_ids,
                            latest_prior_id=latest_prior_id if anchor_event_id is None else None,
                            anchor_event_id=anchor_event_id,
                            limit=50,
                            deadline=active_deadline(),
                        )
                    except ArkMaClientError as exc:
                        if exc.failure_kind == "executor_timeout":
                            raise_if_idle_stalled(exc)
                        raise
                    prev_catchup = len(collected)
                    remaining()
                    anchor_seen, catchup_terminal, catchup_requires_action, catchup_non_action_terminal = (
                        self._consume_polled_events(
                            catchup_events,
                            seen_ids=seen_ids,
                            emitted_ids=emitted_ids,
                            anchor_event_id=anchor_event_id,
                            anchor_seen=anchor_seen,
                            collected=collected,
                            on_event=on_event,
                            tool_use_by_id=tool_use_by_id,
                            submitted_tool_use_ids=submitted_tool_use_ids,
                            has_tool_executor=tool_executor is not None,
                        )
                    )
                    if len(collected) > prev_catchup:
                        last_activity = time.monotonic()
                    terminal_seen = terminal_seen or catchup_terminal
                    if catchup_requires_action and not catchup_non_action_terminal and tool_executor is not None:
                        resumed, new_anchor = self._resume_requires_action_round(
                            session_id=session_id,
                            quoted=quoted,
                            session_thread_id=session_thread_id,
                            requires_action_ids=catchup_requires_action,
                            tool_use_by_id=tool_use_by_id,
                            submitted_tool_use_ids=submitted_tool_use_ids,
                            collected=collected,
                            seen_ids=seen_ids,
                            tool_executor=tool_executor,
                            cancel_event=cancel_event,
                            detach_event=detach_event,
                            deadline=deadline,
                            remaining_fn=remaining,
                            tool_rounds=tool_rounds,
                            max_tool_rounds=max_tool_rounds,
                            on_anchor=on_anchor,
                            anchor_event_id=anchor_event_id,
                            tool_receipt_store=tool_receipt_store,
                            pending_queue_notice=pending_queue_notice,
                            last_injected_notice=last_injected_notice,
                            turn_state=turn_state,
                        )
                        if not resumed:
                            return collected
                        last_activity = time.monotonic()
                        if new_anchor:
                            anchor_event_id = new_anchor
                            anchor_seen = False
                        round_start_idx = len(collected)
                        tool_rounds += 1
                        terminal_seen = False
                        continue
                    if terminal_seen or (
                        anchor_seen
                        and any(
                            str(ev.get("type") or "").strip() in {"agent.message", "assistant.message", "session.error"}
                            for ev in collected[round_start_idx:]
                        )
                    ):
                        remaining()
                        return collected
                if status in {"failed", "error", "terminated", "deleted"}:
                    raise ArkMaClientError(f"Ark MA session entered terminal status '{status}' during turn")
                rem = remaining()
                wait_for = min(poll_step, rem) if rem is not None else poll_step
                if cancel_event is not None:
                    if cancel_event.wait(timeout=wait_for):
                        self._should_stop_for_cancel_or_detach(
                            session_id=session_id,
                            session_thread_id=session_thread_id,
                            cancel_event=cancel_event,
                            detach_event=detach_event,
                            deadline=deadline,
                            send_interrupt_on_cancel=tool_executor is not None,
                        )
                        return collected
                else:
                    time.sleep(wait_for)
