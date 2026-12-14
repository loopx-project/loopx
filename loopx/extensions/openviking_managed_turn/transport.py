"""Bounded-timeout, secret-redacted OpenViking HTTP client for host-owned turn memory."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import hashlib
import http.client
import json
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

OV_MANAGED_TURN_MEMORY_TYPES: tuple[str, ...] = ("profile", "entities", "events")


class OpenVikingTransportError(RuntimeError):
    """Typed, secret-redacted error raised by OpenViking HTTP operations."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        outcome_uncertain: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.outcome_uncertain = outcome_uncertain


def _redact_secret(text: str, secret: str | None) -> str:
    if secret and len(secret) >= 6:
        return text.replace(secret, "[REDACTED]")
    return text


def _extract_response_socket(stream: Any) -> Any:
    """Locate the underlying socket object on an HTTPResponse or HTTPError stream."""
    current = stream
    for _ in range(6):
        if current is None:
            return None
        if hasattr(current, "settimeout"):
            return current
        for attr in ("_sock", "raw", "fp"):
            nxt = getattr(current, attr, None)
            if nxt is not None and nxt is not current:
                current = nxt
                break
        else:
            return None
    return None


def _read_stream_until_deadline(
    stream: Any,
    *,
    max_bytes: int,
    deadline: float,
    raise_on_timeout: bool,
) -> bytes:
    """Read up to max_bytes from an HTTP response stream under one monotonic deadline."""
    target = getattr(stream, "fp", None) if isinstance(stream, urllib.error.HTTPError) else stream
    if target is None or max_bytes <= 0:
        return b""
    sock = _extract_response_socket(target)
    read_fn = getattr(target, "read1", None)
    if not callable(read_fn):
        read_fn = getattr(target, "read", None)
    if not callable(read_fn):
        return b""
    isclosed_fn = getattr(target, "isclosed", None)
    chunks: list[bytes] = []
    remaining_bytes = max_bytes
    while remaining_bytes > 0:
        if callable(isclosed_fn) and isclosed_fn():
            break
        remaining_time = deadline - time.monotonic()
        if remaining_time <= 0.0:
            if not raise_on_timeout:
                break
            if chunks:
                raise TimeoutError("response body timeout budget exhausted")
            socket_timeout = 0.001
        else:
            socket_timeout = max(0.001, remaining_time)
        try:
            if sock is not None:
                sock.settimeout(socket_timeout)
            chunk = read_fn(remaining_bytes)
        except (OSError, TimeoutError, http.client.HTTPException):
            if raise_on_timeout:
                raise
            break
        if not chunk:
            break
        chunks.append(chunk)
        remaining_bytes -= len(chunk)
    return b"".join(chunks)


def filter_tenant_recall_entries(
    entries: list[dict[str, Any]],
    *,
    user_id: str | None,
) -> list[dict[str, Any]]:
    """Fail-closed client-side tenant URI isolation and dot-file filter for OpenViking recall."""
    expected_user = str(user_id or "").strip()
    prefix = "viking://user/"
    filtered: list[dict[str, Any]] = []
    for item in entries:
        uri = str(item.get("uri") or "").strip()
        if uri:
            leaf = uri.rstrip("/").rsplit("/", 1)[-1]
            if leaf.startswith("."):
                continue
            if expected_user and uri.startswith(prefix):
                rest = uri[len(prefix) :]
                tenant = rest.split("/", 1)[0]
                if tenant != expected_user:
                    continue
        filtered.append(item)
    return filtered


class OpenVikingManagedTurnClient:
    """Minimal OpenViking HTTP client for host-owned turn-memory recall and sync."""

    def __init__(
        self,
        *,
        service_url: str,
        api_key: str | None = None,
        account_id: str | None = None,
        user_id: str | None = None,
    ) -> None:
        self.service_url = service_url.rstrip("/")
        self._api_key = (api_key or "").strip() or None
        self._account_id = (account_id or "").strip() or None
        self._user_id = (user_id or "").strip() or None
        self._resolved_user_id: str | None = None
        self._namespace_digest: str | None = None

    @property
    def user_id(self) -> str:
        """Effective OpenViking user scope identifier (defaults to 'default')."""
        return self._resolved_user_id or self._user_id or "default"

    @property
    def memories_root_uri(self) -> str:
        """Canonical OpenViking 0.5.8+ user-scoped memories root URI."""
        return f"viking://user/{self.user_id}/memories"

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if self._api_key:
            headers["X-API-Key"] = self._api_key
        if self._account_id:
            headers["X-OpenViking-Account"] = self._account_id
        if self._user_id:
            headers["X-OpenViking-User"] = self._user_id
        return headers

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        body: Mapping[str, Any] | None = None,
        extra_headers: Mapping[str, str] | None = None,
        timeout_seconds: float = 3.0,
    ) -> dict[str, Any]:
        effective_timeout = float(timeout_seconds)
        if effective_timeout <= 0.0:
            raise OpenVikingTransportError(
                f"OpenViking {method} {path} skipped: timeout budget exhausted",
                outcome_uncertain=False,
            )
        url = f"{self.service_url}{path}"
        data = (
            json.dumps(dict(body), ensure_ascii=False).encode("utf-8")
            if body is not None
            else None
        )
        headers = self._headers()
        if extra_headers:
            headers.update(extra_headers)
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        request_deadline = time.monotonic() + effective_timeout
        try:
            with urllib.request.urlopen(req, timeout=max(0.001, effective_timeout)) as resp:
                raw = _read_stream_until_deadline(
                    resp,
                    max_bytes=262144,
                    deadline=request_deadline,
                    raise_on_timeout=True,
                ).decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            try:
                detail = (
                    _read_stream_until_deadline(
                        exc,
                        max_bytes=1024,
                        deadline=request_deadline,
                        raise_on_timeout=False,
                    )
                    .decode("utf-8", errors="replace")
                    .strip()[:200]
                )
            finally:
                exc.close()
            redacted_detail = _redact_secret(detail, self._api_key)
            suffix = f": {redacted_detail}" if redacted_detail else ""
            raise OpenVikingTransportError(
                f"OpenViking {method} {path} returned {exc.code}{suffix}",
                status_code=int(exc.code),
                outcome_uncertain=False,
            ) from exc
        except (urllib.error.URLError, TimeoutError, http.client.HTTPException, OSError) as exc:
            raise OpenVikingTransportError(
                f"OpenViking {method} {path} failed: {_redact_secret(str(exc), self._api_key)}",
                outcome_uncertain=(method.upper() == "POST"),
            ) from exc
        try:
            parsed = json.loads(raw)
        except ValueError as exc:
            raise OpenVikingTransportError(
                f"OpenViking {method} {path} returned non-JSON payload",
                outcome_uncertain=(method.upper() == "POST"),
            ) from exc
        if not isinstance(parsed, dict):
            raise OpenVikingTransportError(
                f"OpenViking {method} {path} returned non-object JSON",
                outcome_uncertain=(method.upper() == "POST"),
            )
        return parsed

    def resolve_namespace(self, *, timeout_seconds: float = 3.0) -> str:
        """Probe /health and compute a namespace digest binding (url, account, user)."""
        if self._namespace_digest is not None:
            return self._namespace_digest
        health = self._request_json("GET", "/health", timeout_seconds=timeout_seconds)
        user = str(health.get("user_id") or self._user_id or "")
        if user:
            self._resolved_user_id = user
        auth_mode = str(health.get("auth_mode") or "")
        account = str(
            health.get("account_id")
            or (self._api_key if auth_mode == "api_key" else self._account_id)
            or ""
        )
        digest = hashlib.sha256(
            json.dumps([self.service_url, account, user], separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        self._namespace_digest = digest
        return digest

    def create_session(
        self,
        session_id: str,
        *,
        memory_types: Sequence[str] = OV_MANAGED_TURN_MEMORY_TYPES,
        timeout_seconds: float = 5.0,
    ) -> dict[str, Any]:
        """Create an epoch-scoped OpenViking session restricted to factual work memory categories."""
        payload = {
            "session_id": session_id,
            "auto_commit_policy": {
                "pending_token_threshold": 0,
                "message_count_threshold": 0,
                "idle_timeout_seconds": 0,
            },
            "memory_policy": {
                "memory_types": list(memory_types),
            },
        }
        res = self._request_json(
            "POST", "/api/v1/sessions", body=payload, timeout_seconds=timeout_seconds
        )
        result = res.get("result")
        return dict(result) if isinstance(result, Mapping) else res

    def append_message(
        self,
        session_id: str,
        *,
        role: str,
        content: str,
        idempotency_key: str | None = None,
        timeout_seconds: float = 5.0,
    ) -> dict[str, Any]:
        """Append one bounded public-safe turn summary to an OpenViking session."""
        quoted = urllib.parse.quote(session_id, safe="")
        extra = {"X-Idempotency-Key": idempotency_key} if idempotency_key else None
        res = self._request_json(
            "POST",
            f"/api/v1/sessions/{quoted}/messages",
            body={"role": role, "content": content},
            extra_headers=extra,
            timeout_seconds=timeout_seconds,
        )
        result = res.get("result")
        return dict(result) if isinstance(result, Mapping) else res

    def commit_session(
        self,
        session_id: str,
        *,
        final: bool = True,
        idempotency_key: str | None = None,
        timeout_seconds: float = 5.0,
    ) -> dict[str, Any]:
        """Commit session memory on compaction or epoch finalization."""
        quoted = urllib.parse.quote(session_id, safe="")
        extra = {"X-Idempotency-Key": idempotency_key} if idempotency_key else None
        body: dict[str, Any] = {"keep_recent_count": 0} if final else {"keep_recent_count": 2}
        res = self._request_json(
            "POST",
            f"/api/v1/sessions/{quoted}/commit",
            body=body,
            extra_headers=extra,
            timeout_seconds=timeout_seconds,
        )
        result = res.get("result")
        return dict(result) if isinstance(result, Mapping) else res

    def search_context(
        self,
        query: str,
        *,
        session_id: str | None = None,
        score_threshold: float = 0.45,
        max_tokens: int = 800,
        dedup_turns: int = 8,
        timeout_seconds: float = 3.0,
    ) -> list[dict[str, Any]]:
        """Run bounded context recall with server-side per-session deduplication."""
        body: dict[str, Any] = {
            "query": query,
            "mode": "context",
            "score_threshold": score_threshold,
            "max_tokens": max_tokens,
        }
        if session_id:
            body["session_id"] = session_id
            body["dedup_turns"] = dedup_turns
            body["query_expansion"] = "off"
        res = self._request_json(
            "POST", "/api/v1/search/search", body=body, timeout_seconds=timeout_seconds
        )
        result = res.get("result")
        entries = result.get("entries") if isinstance(result, Mapping) else None
        if not isinstance(entries, list):
            return []
        return filter_tenant_recall_entries(
            [dict(item) for item in entries if isinstance(item, Mapping)],
            user_id=self.user_id,
        )

    def list_uris(
        self,
        uri: str,
        *,
        timeout_seconds: float = 3.0,
        deadline: float | None = None,
        recursive: bool = False,
        max_depth: int = 3,
    ) -> list[str]:
        """List files under an OpenViking URI; supports bounded v3 recursive traversal and skips dot-files."""
        out: list[str] = []
        seen_dirs: set[str] = set()
        depth_limit = max(0, int(max_depth))
        effective_deadline = (
            deadline
            if deadline is not None
            else time.monotonic() + max(0.0, float(timeout_seconds))
        )

        def _walk(target_uri: str, depth: int) -> None:
            if target_uri in seen_dirs:
                return
            remaining = effective_deadline - time.monotonic()
            if remaining <= 0.0:
                return
            seen_dirs.add(target_uri)
            quoted = urllib.parse.quote(target_uri, safe="")
            try:
                res = self._request_json(
                    "GET", f"/api/v1/fs/ls?uri={quoted}", timeout_seconds=remaining
                )
            except OpenVikingTransportError as exc:
                if exc.status_code == 404:
                    return
                raise
            raw = res.get("result")
            if not isinstance(raw, list):
                return
            for entry in raw:
                if not isinstance(entry, Mapping):
                    continue
                item_uri = str(entry.get("uri") or "").strip()
                if not item_uri:
                    continue
                basename = item_uri.rstrip("/").rsplit("/", 1)[-1]
                if basename.startswith("."):
                    continue
                if entry.get("isDir"):
                    if recursive and depth < depth_limit and (effective_deadline - time.monotonic()) > 0.0:
                        _walk(item_uri, depth + 1)
                else:
                    out.append(item_uri)

        _walk(uri, 0)
        return out

    def read_content(self, uri: str, *, timeout_seconds: float = 3.0) -> str | None:
        """Read one OpenViking URI's text content; HTTP 404 returns None."""
        quoted = urllib.parse.quote(uri, safe="")
        try:
            res = self._request_json(
                "GET", f"/api/v1/content/read?uri={quoted}", timeout_seconds=timeout_seconds
            )
        except OpenVikingTransportError as exc:
            if exc.status_code == 404:
                return None
            raise
        result = res.get("result")
        if isinstance(result, str) and result.strip():
            return result.strip()
        return None
