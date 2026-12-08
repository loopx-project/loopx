"""Direct lightweight HTTP client for isolated Steward OpenViking memory.

Modeled after OpenViking ``feat/vika`` (``ov-connection.mjs``): communicates
directly with the OpenViking REST API using strict per-request timeouts,
loopback proxy bypass, explicit identity headers, and fail-closed error
redaction (never echoes service URLs, API keys, or response bodies).
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any

MAX_RESPONSE_BYTES = 8_000_000
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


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

    def ls(self, uri: str, *, limit: int = 100, timeout_seconds: float) -> dict[str, Any]:
        query = urllib.parse.urlencode({"uri": uri, "limit": str(limit)})
        return self._request_json("GET", f"/api/v1/fs/ls?{query}", timeout_seconds=timeout_seconds)

    def read(self, uri: str, *, timeout_seconds: float) -> dict[str, Any]:
        query = urllib.parse.urlencode({"uri": uri})
        return self._request_json("GET", f"/api/v1/content/read?{query}", timeout_seconds=timeout_seconds)

    def write(
        self,
        uri: str,
        content: str,
        *,
        processing_mode: str = "vectors_only",
        wait: bool = True,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        return self._request_json(
            "POST",
            "/api/v1/content/write",
            body={
                "uri": uri,
                "content": content,
                "mode": "replace",
                "wait": wait,
                "processing_mode": processing_mode,
            },
            timeout_seconds=timeout_seconds,
        )

    def delete(self, uri: str, *, timeout_seconds: float) -> dict[str, Any]:
        query = urllib.parse.urlencode({"uri": uri})
        return self._request_json("DELETE", f"/api/v1/fs?{query}", timeout_seconds=timeout_seconds)

    def find(
        self,
        query: str,
        *,
        target_uri: str,
        limit: int = 6,
        score_threshold: float = 0.35,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        return self._request_json(
            "POST",
            "/api/v1/search/find",
            body={
                "query": query,
                "target_uri": target_uri,
                "limit": limit,
                "score_threshold": score_threshold,
            },
            timeout_seconds=timeout_seconds,
        )
