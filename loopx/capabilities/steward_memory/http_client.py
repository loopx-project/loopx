"""Direct lightweight HTTP client for isolated Steward OpenViking memory.

Modeled after OpenViking ``feat/vika`` (``ov-connection.mjs``, ``ov-recall.mjs``,
``ov-tools.mjs``, ``ov-session-context.mjs``): communicates directly with the
OpenViking REST API using strict per-request timeouts, loopback proxy bypass,
explicit identity headers, fail-closed error redaction (never echoes service
URLs, API keys, or response bodies), locked session extraction policy
(``['profile', 'entities', 'events']``), and Vika's replace->create preference
writes and context-mode search.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any

MAX_RESPONSE_BYTES = 8_000_000
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

OV_MEMORY_TYPES: tuple[str, ...] = ("profile", "entities", "events")
RETAINED_TOKENS = 24_000
COMMIT_TOKENS = 24_000
CONTEXT_TOKENS = RETAINED_TOKENS + COMMIT_TOKENS
DEFAULT_RECALL_MAX_TOKENS = 1_600
DEFAULT_SCORE_THRESHOLD = 0.35
DEFAULT_DEDUP_TURNS = 5

_MEMORY_FIELDS_RE = re.compile(r"\n*<!-- MEMORY_FIELDS[\s\S]*?-->\s*$")


def strip_memory_fields(text: str) -> str:
    """Strip OpenViking's trailing bookkeeping comment from a memory file."""
    return _MEMORY_FIELDS_RE.sub("", str(text or "")).strip()


def without_working_memory(context: Mapping[str, Any]) -> dict[str, Any]:
    """Strip ever-growing Working Memory fields and checkpoint entries from session context."""
    cleaned = {
        key: value
        for key, value in context.items()
        if key not in {"latest_archive_overview", "pre_archive_abstracts"}
    }
    messages = cleaned.get("messages")
    if isinstance(messages, list):
        cleaned["messages"] = [
            msg
            for msg in messages
            if not (isinstance(msg, Mapping) and msg.get("message_kind") == "checkpoint")
        ]
    return cleaned


class OpenVikingHttpError(RuntimeError):
    """Sanitized transport or HTTP error that never leaks URLs or secrets."""

    def __init__(
        self,
        message: str,
        *,
        http_status: int | None = None,
        timed_out: bool = False,
    ) -> None:
        super().__init__(message)
        self.http_status = http_status
        self.timed_out = timed_out


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        raise OpenVikingHttpError("OpenViking redirect rejected", http_status=code)


HttpRequestFn = Callable[[urllib.request.Request, float], tuple[int, bytes]]


def validate_openviking_service_url(raw_url: str) -> str:
    """Validate and normalize an OpenViking HTTP(S) base URL without credentials."""
    parsed = urllib.parse.urlsplit(str(raw_url or "").strip())
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("OpenViking service URL is missing or invalid")
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path.rstrip("/"), "", ""))


def _default_opener_request(url: str) -> HttpRequestFn:
    host = (urllib.parse.urlsplit(url).hostname or "").strip().lower()
    handlers: list[urllib.request.BaseHandler] = [_NoRedirectHandler()]
    if host in _LOOPBACK_HOSTS:
        handlers.insert(0, urllib.request.ProxyHandler({}))
    opener = urllib.request.build_opener(*handlers)

    def _send(request: urllib.request.Request, timeout_seconds: float) -> tuple[int, bytes]:
        with opener.open(request, timeout=timeout_seconds) as response:
            status = int(getattr(response, "status", 200))
            payload = response.read(MAX_RESPONSE_BYTES + 1)
            return status, payload

    return _send


class OpenVikingHttpClient:
    """Lightweight REST client for an isolated Steward OpenViking instance."""

    def __init__(
        self,
        profile: Mapping[str, Any],
        *,
        actor_peer_id: str | None = None,
        request_fn: HttpRequestFn | None = None,
    ) -> None:
        self.base_url = validate_openviking_service_url(str(profile.get("service_url") or ""))
        api_key = str(profile.get("api_key") or "").strip()
        if not api_key:
            raise ValueError("OpenViking API key is required")
        headers: dict[str, str] = {
            "Accept": "application/json",
            "X-API-Key": api_key,
        }
        if profile.get("account_id"):
            headers["X-OpenViking-Account"] = str(profile["account_id"]).strip()
        if profile.get("user_id"):
            headers["X-OpenViking-User"] = str(profile["user_id"]).strip()
        if actor_peer_id and profile.get("pass_actor_peer_id", True):
            headers["X-OpenViking-Actor-Peer"] = actor_peer_id
        self._headers = headers
        self._request_fn = request_fn or _default_opener_request(self.base_url)

    def _request_json(
        self,
        method: str,
        route: str,
        *,
        body: Mapping[str, Any] | None = None,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        if timeout_seconds <= 0.05:
            raise OpenVikingHttpError("OpenViking request timed out", timed_out=True)
        headers = dict(self._headers)
        data: bytes | None = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            f"{self.base_url}{route}",
            data=data,
            headers=headers,
            method=method,
        )
        status: int | None = None
        try:
            status, raw = self._request_fn(request, timeout_seconds)
        except OpenVikingHttpError:
            raise
        except urllib.error.HTTPError as exc:
            raise OpenVikingHttpError(
                f"OpenViking request failed (HTTP {exc.code})",
                http_status=int(exc.code),
            ) from None
        except TimeoutError:
            raise OpenVikingHttpError("OpenViking request timed out", timed_out=True) from None
        except urllib.error.URLError as exc:
            reason = exc.reason
            timed_out = isinstance(reason, TimeoutError) or "timed out" in str(reason).lower()
            raise OpenVikingHttpError(
                "OpenViking request timed out" if timed_out else "OpenViking request failed",
                timed_out=timed_out,
            ) from None
        except OSError:
            raise OpenVikingHttpError("OpenViking request failed") from None

        if len(raw) > MAX_RESPONSE_BYTES:
            raise OpenVikingHttpError("OpenViking response exceeded size limit", http_status=status)
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise OpenVikingHttpError(
                f"OpenViking invalid JSON response (HTTP {status})",
                http_status=status,
            ) from None
        if not isinstance(parsed, dict) or status < 200 or status >= 300:
            raise OpenVikingHttpError(
                f"OpenViking request failed (HTTP {status})",
                http_status=status,
            )
        if parsed.get("status") not in {None, "ok"}:
            raise OpenVikingHttpError(
                f"OpenViking operation rejected (HTTP {status})",
                http_status=status,
            )
        return parsed

    def health(self, *, timeout_seconds: float) -> dict[str, Any]:
        return self._request_json("GET", "/health", timeout_seconds=timeout_seconds)

    def system_status(self, *, timeout_seconds: float) -> dict[str, Any]:
        return self._request_json("GET", "/api/v1/system/status", timeout_seconds=timeout_seconds)

    def check(self, *, timeout_seconds: float) -> dict[str, Any]:
        health = self.health(timeout_seconds=timeout_seconds)
        status = self.system_status(timeout_seconds=timeout_seconds)
        result = status.get("result")
        if isinstance(result, Mapping) and result.get("initialized") is False:
            raise OpenVikingHttpError("OpenViking is still starting")
        return health

    def ls(
        self,
        uri: str,
        *,
        limit: int = 100,
        offset: int = 0,
        recursive: bool = False,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        query = urllib.parse.urlencode(
            {
                "uri": uri,
                "recursive": "true" if recursive else "false",
                "node_limit": str(max(1, int(limit))),
                "offset": str(max(0, int(offset))),
                "output": "original",
            }
        )
        return self._request_json("GET", f"/api/v1/fs/ls?{query}", timeout_seconds=timeout_seconds)

    def read(
        self,
        uri: str,
        *,
        offset: int | None = None,
        limit: int | None = None,
        raw: bool = False,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        params: dict[str, str] = {"uri": uri}
        if offset is not None:
            params["offset"] = str(max(0, int(offset)))
        if limit is not None:
            params["limit"] = str(int(limit))
        if raw:
            params["raw"] = "true"
        query = urllib.parse.urlencode(params)
        return self._request_json("GET", f"/api/v1/content/read?{query}", timeout_seconds=timeout_seconds)

    def write(
        self,
        uri: str,
        content: str,
        *,
        mode: str = "replace",
        wait: bool = False,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        """Write a file following Vika's replace->404->create fallback contract."""
        try:
            return self._request_json(
                "POST",
                "/api/v1/content/write",
                body={
                    "uri": uri,
                    "content": content,
                    "mode": mode,
                    "wait": wait,
                },
                timeout_seconds=timeout_seconds,
            )
        except OpenVikingHttpError as exc:
            if mode == "create" or exc.http_status != 404:
                raise
            return self._request_json(
                "POST",
                "/api/v1/content/write",
                body={
                    "uri": uri,
                    "content": content,
                    "mode": "create",
                    "wait": wait,
                },
                timeout_seconds=timeout_seconds,
            )

    def delete(
        self,
        uri: str,
        *,
        recursive: bool = False,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        query = urllib.parse.urlencode({"uri": uri, "recursive": "true" if recursive else "false"})
        return self._request_json("DELETE", f"/api/v1/fs?{query}", timeout_seconds=timeout_seconds)

    def find(
        self,
        query: str,
        *,
        target_uri: str | None = None,
        limit: int = 10,
        context_type: str | None = None,
        score_threshold: float | None = None,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"query": str(query or ""), "limit": max(1, int(limit))}
        if target_uri:
            body["target_uri"] = target_uri
        if context_type:
            body["context_type"] = context_type
        if score_threshold is not None:
            body["score_threshold"] = float(score_threshold)
        return self._request_json(
            "POST",
            "/api/v1/search/find",
            body=body,
            timeout_seconds=timeout_seconds,
        )

    def search_list(
        self,
        query: str,
        *,
        limit: int = 10,
        target_uri: str | None = None,
        context_type: str | None = None,
        score_threshold: float | None = None,
        search_type: str | None = None,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"query": str(query or ""), "limit": max(1, int(limit))}
        if target_uri:
            body["target_uri"] = target_uri
        if context_type:
            body["context_type"] = context_type
        if score_threshold is not None:
            body["score_threshold"] = float(score_threshold)
        if search_type:
            body["search_type"] = search_type
        return self._request_json(
            "POST",
            "/api/v1/search/search",
            body=body,
            timeout_seconds=timeout_seconds,
        )

    def search_context(
        self,
        query: str,
        *,
        session_id: str | None = None,
        score_threshold: float = DEFAULT_SCORE_THRESHOLD,
        max_tokens: int = DEFAULT_RECALL_MAX_TOKENS,
        dedup_turns: int = DEFAULT_DEDUP_TURNS,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "query": str(query or ""),
            "mode": "context",
            "score_threshold": float(score_threshold),
            "max_tokens": int(max_tokens),
        }
        if session_id:
            body["session_id"] = session_id
            body["dedup_turns"] = int(dedup_turns)
            body["query_expansion"] = "off"
        return self._request_json(
            "POST",
            "/api/v1/search/search",
            body=body,
            timeout_seconds=timeout_seconds,
        )

    def create_session(
        self,
        session_id: str,
        *,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        """Create an OV session locked strictly to ['profile', 'entities', 'events']."""
        return self._request_json(
            "POST",
            "/api/v1/sessions",
            body={
                "session_id": session_id,
                "auto_commit_policy": {
                    "pending_token_threshold": 0,
                    "message_count_threshold": 0,
                    "idle_timeout_seconds": 0,
                },
                "memory_policy": {
                    "memory_types": list(OV_MEMORY_TYPES),
                },
            },
            timeout_seconds=timeout_seconds,
        )

    def append_session_message(
        self,
        session_id: str,
        *,
        role: str,
        content: str,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        encoded = urllib.parse.quote(session_id, safe="")
        return self._request_json(
            "POST",
            f"/api/v1/sessions/{encoded}/messages",
            body={"role": role, "content": content},
            timeout_seconds=timeout_seconds,
        )

    def commit_session(
        self,
        session_id: str,
        *,
        final: bool = False,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        encoded = urllib.parse.quote(session_id, safe="")
        body: dict[str, Any] = (
            {"keep_recent_count": 0}
            if final
            else {
                "retention_mode": "turn_budget",
                "keep_recent_turn_count": 10_000,
                "retained_message_token_budget": RETAINED_TOKENS,
            }
        )
        return self._request_json(
            "POST",
            f"/api/v1/sessions/{encoded}/commit",
            body=body,
            timeout_seconds=timeout_seconds,
        )

    def session_context(
        self,
        session_id: str,
        *,
        token_budget: int = CONTEXT_TOKENS,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        encoded = urllib.parse.quote(session_id, safe="")
        payload = self._request_json(
            "GET",
            f"/api/v1/sessions/{encoded}/context?token_budget={int(token_budget)}",
            timeout_seconds=timeout_seconds,
        )
        result = payload.get("result")
        if isinstance(result, Mapping):
            return without_working_memory(result)
        return {}
