"""OpenViking session API. One deadline, direct connection, no redirects or error-body echo."""
from __future__ import annotations

from hashlib import sha256
import http.client
import json
import time
from typing import Any
from urllib.parse import quote, urlsplit

from .config import Profile

_MEMORY_TYPES = ("events", "entities")


class Rejected(RuntimeError):
    """No request was sent or the server explicitly rejected it."""


class Client:
    def __init__(self, profile: Profile, *, deadline: float) -> None:
        self.profile = profile
        self.deadline = deadline

    def remaining(self) -> float:
        budget = self.deadline - time.monotonic()
        if budget <= 0:
            raise Rejected("deadline exceeded")
        return budget

    def _request(self, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        profile = self.profile
        url = urlsplit(profile.origin)
        connection = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
        headers = {
            "Content-Type": "application/json",
            "X-OpenViking-Account": profile.account,
            "X-OpenViking-User": profile.user,
        }
        if profile.api_key:
            headers["X-API-Key"] = profile.api_key
        conn = connection(url.hostname or "", url.port, timeout=self.remaining())
        try:
            data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
            conn.request("POST" if data else "GET", path, body=data, headers=headers)
            with conn.getresponse() as response:
                if response.status in (400, 401, 403, 404, 422, 429):
                    raise Rejected("provider rejected the request")
                if response.status != 200:
                    raise ValueError("unknown provider outcome")
                raw = response.read(262145)
                if len(raw) > 262144:
                    raise ValueError("oversize provider response")
                value = json.loads(raw)
        finally:
            conn.close()
        if not isinstance(value, dict) or value.get("status") != "ok" or value.get("error"):
            raise ValueError("invalid OpenViking response")
        return value

    def check_scope(self) -> None:
        health = self._request("/health")
        expected = {"user_id": self.profile.user, "account_id": self.profile.account}
        # A loopback dev server uses the supplied headers, but its health probe
        # omits identity. Creation still has to confirm the user before appending.
        dev = health.get("auth_mode") == "dev" and not self.profile.api_key
        if health.get("healthy") is not True or any(
            health.get(key, value if dev else None) != value for key, value in expected.items()
        ):
            raise ValueError("OpenViking identity mismatch")

    def create(self, session: str) -> None:
        result = self._request("/api/v1/sessions", {
            "session_id": session,
            "memory_policy": {"memory_types": list(_MEMORY_TYPES)},
            "auto_commit_policy": {
                "pending_token_threshold": 0, "message_count_threshold": 0, "idle_timeout_seconds": 0,
            },
        })["result"]
        user = result["user"]
        if (result["session_id"] != session or user["user_id"] != self.profile.user
                or user["account_id"] != self.profile.account):
            raise ValueError("incorrect OpenViking session owner")

    def append(self, session: str, event: str, inbound: str, outbound: str) -> None:
        result = self._request(f"/api/v1/sessions/{session}/messages/batch", {"messages": [
            {"role": "user", "content": inbound, "turn_id": event},
            {"role": "assistant", "content": outbound, "turn_id": event},
        ]})["result"]
        if result["session_id"] != session or result["added"] != 2:
            raise ValueError("incomplete turn")

    def commit(self, session: str, *, keep: int) -> None:
        result = self._request(f"/api/v1/sessions/{session}/commit", {"keep_recent_count": keep})["result"]
        if result["session_id"] != session or result.get("archived") is not True:
            raise ValueError("archive unconfirmed")

    def _concrete(self, item: dict[str, Any]) -> bool:
        uri = item.get("uri")
        prefix = f"viking://user/{self.profile.user}/memories/"
        if not isinstance(uri, str) or not uri.startswith(prefix) or item.get("detail") == "overview":
            return False
        parts = uri[len(prefix):].split("/")
        # An approximate hit cannot establish the current revision or retirement
        # of an explicit preference. Return only episodic and entity observations.
        if len(parts) < 2 or parts[0] not in _MEMORY_TYPES:
            return False
        return all(part and not part.startswith(".") and part.isprintable() and
                   not any(c in part for c in "%?#\\") for part in parts)

    def recall(self, query: str) -> list[dict[str, str]]:
        # Context mode cannot bind target_uri. Search the exact user directory
        # and independently check the returned URI before even reading a body.
        response = self._request("/api/v1/search/find", {
            "query": query, "limit": 12, "score_threshold": 0.45,
            "target_uri": f"viking://user/{self.profile.user}/memories/",
        })
        items: list[dict[str, str]] = []
        reads = 0
        for item in response["result"]["memories"][:12]:
            if not isinstance(item, dict) or not self._concrete(item):
                continue
            text = item.get("text") or item.get("content") or item.get("abstract")
            if not text and reads < 3:
                reads += 1
                try:
                    text = self._request("/api/v1/content/read?uri=" + quote(item["uri"], safe=""))["result"]
                except Rejected:
                    continue
            if not isinstance(text, str) or not text.strip() or "\0" in text:
                continue
            ref = "sha256:" + sha256(item["uri"].encode()).hexdigest()
            if any(row["source_ref"] == ref or row["text"] == text for row in items):
                continue
            candidate = {"source_ref": ref, "text": text}
            if len(json.dumps([*items, candidate], ensure_ascii=False).encode()) <= 4096:
                items.append(candidate)
            if len(items) == 5:
                break
        return items
