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
        self._namespace_digest: str | None = None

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
                remaining_for_body = request_deadline - time.monotonic()
                raw_sock = getattr(resp.fp, "raw", None)
                sock = getattr(raw_sock, "_sock", None)
                if sock is not None and hasattr(sock, "settimeout"):
                    sock.settimeout(max(0.001, remaining_for_body))
                raw = resp.read(262144).decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            try:
                detail = exc.read(1024).decode("utf-8", errors="replace").strip()[:200]
            except (OSError, http.client.HTTPException):
                detail = ""
            finally:
                exc.close()
            raise OpenVikingTransportError(
                f"OpenViking {method} {path} returned {exc.code}: "
                f"{_redact_secret(detail, self._api_key)}",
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
        entries = result.get("entries") if isinstance(result, Mapping) else res.get("entries")
        if not isinstance(entries, list):
            return []
        return [dict(item) for item in entries if isinstance(item, Mapping)]

    def list_uris(self, uri: str, *, timeout_seconds: float = 3.0) -> list[str]:
        """List files under an OpenViking URI; HTTP 404 returns an empty list."""
        quoted = urllib.parse.quote(uri, safe="")
        try:
            res = self._request_json(
                "GET", f"/api/v1/fs/ls?uri={quoted}", timeout_seconds=timeout_seconds
            )
        except OpenVikingTransportError as exc:
            if exc.status_code == 404:
                return []
            raise
        raw = res.get("result")
        if not isinstance(raw, list):
            return []
        out: list[str] = []
        for entry in raw:
            if isinstance(entry, Mapping):
                item_uri = str(entry.get("uri") or "").strip()
                if item_uri and not entry.get("isDir"):
                    out.append(item_uri)
            elif isinstance(entry, str) and entry.strip():
                out.append(entry.strip())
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
