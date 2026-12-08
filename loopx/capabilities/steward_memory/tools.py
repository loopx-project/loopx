"""Core active OpenViking memory tool client modeled after Vika ``ov-tools.mjs``.

Provides the domain-neutral ``openviking_*`` tool operations backed by the
shared ``OpenVikingHttpClient``:
- ``openviking_find`` (``POST /api/v1/search/find``)
- ``openviking_search`` (``POST /api/v1/search/search`` in list mode, semantic/keywords)
- ``openviking_read`` (line-paginated ``GET /api/v1/content/read`` with 16k char cap)
- ``openviking_list`` (``GET /api/v1/fs/ls``)
- ``openviking_remember`` (Core-authenticated ``setPreference`` / ``forgetPreference``:
  ``replace -> 404 -> create`` with ``wait=false``, or ``DELETE /api/v1/fs?recursive=false``)
- ``read_openviking_session_context`` (``GET /api/v1/sessions/{id}/context`` with
  Working Memory stripped)
"""
from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any

from .http_client import CONTEXT_TOKENS, OpenVikingHttpClient, OpenVikingHttpError

ABSTRACT_MAX_CHARS = 500
FIND_TEXT_MAX_CHARS = 20_000
READ_TEXT_MAX_CHARS = 16_000
DEFAULT_TOOL_TIMEOUT_SECONDS = 20.0
_INVALID_URI_CHARS_RE = re.compile(r"[\s%\\?#\x00-\x1f\x7f]")
_TOPIC_UNSAFE_RE = re.compile(r"[^a-z0-9._-]+")


class OpenVikingToolError(RuntimeError):
    """Model-readable error carrying a stable code without echoing secrets."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def normalize_ov_uri(uri: str) -> str:
    """Normalize a plain ``viking://`` URI and reject traversal/escape segments."""
    raw = str(uri or "")
    if not raw.startswith("viking://") or _INVALID_URI_CHARS_RE.search(raw):
        raise OpenVikingToolError("invalid_input", "Not a plain viking:// address")
    parts = [part for part in raw[len("viking://") :].split("/") if part]
    if any(part in {".", ".."} for part in parts):
        raise OpenVikingToolError("invalid_input", "Not a plain viking:// address")
    return f"viking://{'/'.join(parts)}"


def normalize_topic_slug(topic: str) -> str:
    """Normalize any free preference topic into a safe ``<slug>`` (no forced prefixes)."""
    cleaned = _TOPIC_UNSAFE_RE.sub("-", str(topic or "").strip().lower()).strip("-.")[:64]
    if not cleaned:
        raise OpenVikingToolError("invalid_input", "topic must name what the preference is about")
    return cleaned


def _map_http_error(exc: OpenVikingHttpError) -> OpenVikingToolError:
    status = exc.http_status
    if status in {400, 422}:
        return OpenVikingToolError("openviking_invalid_input", "OpenViking rejected the input")
    if status == 401:
        return OpenVikingToolError("openviking_unauthorized", "OpenViking rejected the credentials")
    if status == 403:
        return OpenVikingToolError("openviking_forbidden", "OpenViking refused this action")
    if status == 404:
        return OpenVikingToolError("openviking_not_found", "Nothing is stored at that address")
    if status is None or status in {408, 429} or status >= 500:
        msg = "OpenViking timed out" if exc.timed_out else "OpenViking is temporarily unavailable"
        return OpenVikingToolError("openviking_unavailable", msg)
    return OpenVikingToolError("openviking_failed", f"OpenViking request failed (HTTP {status})")


def _truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else f"{text[: limit - 1]}…"


def _format_hits(result: Any) -> dict[str, Any]:
    hits: list[dict[str, Any]] = []
    seen: dict[str, int] = {}
    if isinstance(result, Mapping):
        groups = (("memory", "memories"), ("resource", "resources"), ("skill", "skills"))
        for kind, key in groups:
            entries = result.get(key)
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if not isinstance(entry, Mapping) or not entry.get("uri"):
                    continue
                uri = str(entry["uri"]).strip()
                score = float(entry.get("score") or 0.0)
                abstract = _truncate(
                    str(entry.get("abstract") or entry.get("overview") or "").strip(),
                    ABSTRACT_MAX_CHARS,
                )
                hit = {"type": kind, "uri": uri, "score": score, "abstract": abstract}
                prev = seen.get(uri)
                if prev is not None:
                    if score > float(hits[prev]["score"]):
                        hits[prev] = hit
                    continue
                seen[uri] = len(hits)
                hits.append(hit)
    if not hits:
        return {"text": "No matching context found.", "data": {"hits": [], "total": 0}}
    lines = [
        f"- [{h['type']} {round(float(h['score']) * 100)}%] {h['uri']}\n    {h['abstract'] or '(no abstract)'}"
        for h in hits
    ]
    text = f"Found {len(hits)} item(s):\n\n" + "\n".join(lines) + "\n\nUse openviking_read to expand a URI."
    if len(text) > FIND_TEXT_MAX_CHARS:
        note = "\n\n(Result truncated; narrow the query or lower the limit.)"
        text = f"{text[: FIND_TEXT_MAX_CHARS - len(note) - 1]}…{note}"
    total = int(result.get("total", len(hits))) if isinstance(result, Mapping) else len(hits)
    return {"text": text, "data": {"hits": hits, "total": total}}


class OpenVikingToolClient:
    """Domain-neutral Core OpenViking tool surface for Steward sessions."""

    def __init__(
        self,
        client: OpenVikingHttpClient,
        *,
        timeout_seconds: float = DEFAULT_TOOL_TIMEOUT_SECONDS,
        on_preferences_changed: Callable[[], None] | None = None,
    ) -> None:
        self.client = client
        self.timeout_seconds = max(1.0, float(timeout_seconds))
        self.read_timeout_seconds = max(1.0, self.timeout_seconds / 2.0)
        self._on_preferences_changed = on_preferences_changed

    def openviking_find(
        self,
        *,
        query: str,
        limit: int = 10,
        target_uri: str | None = None,
        context_type: str | None = None,
        min_score: float | None = None,
    ) -> dict[str, Any]:
        target = normalize_ov_uri(target_uri) if target_uri else None
        try:
            payload = self.client.find(
                query,
                target_uri=target,
                limit=limit,
                context_type=context_type,
                score_threshold=min_score,
                timeout_seconds=self.timeout_seconds,
            )
        except OpenVikingHttpError as exc:
            raise _map_http_error(exc) from None
        return _format_hits(payload.get("result"))

    def openviking_search(
        self,
        *,
        query: str,
        limit: int = 10,
        target_uri: str | None = None,
        context_type: str | None = None,
        min_score: float | None = None,
        search_type: str | None = None,
    ) -> dict[str, Any]:
        target = normalize_ov_uri(target_uri) if target_uri else None
        try:
            payload = self.client.search_list(
                query,
                limit=limit,
                target_uri=target,
                context_type=context_type,
                score_threshold=min_score,
                search_type=search_type,
                timeout_seconds=self.timeout_seconds,
            )
        except OpenVikingHttpError as exc:
            raise _map_http_error(exc) from None
        return _format_hits(payload.get("result"))

    def openviking_read(
        self,
        *,
        uri: str,
        offset: int = 0,
        limit: int = 200,
    ) -> dict[str, Any]:
        target = normalize_ov_uri(uri)
        start = max(0, int(offset))
        size = max(1, int(limit))
        try:
            payload = self.client.read(
                target,
                offset=start,
                limit=size + 1,
                timeout_seconds=self.read_timeout_seconds,
            )
        except OpenVikingHttpError as exc:
            raise _map_http_error(exc) from None
        raw = str(payload.get("result") or "")
        lines = raw.split("\n") if raw else []
        more = len(lines) > size
        page = lines[:size]
        shown: list[str] = []
        chars = 0
        cut = False
        for line in page:
            addition = (0 if not shown else 1) + len(line)
            if chars + addition > READ_TEXT_MAX_CHARS:
                if not shown:
                    shown.append(line[:READ_TEXT_MAX_CHARS])
                    cut = True
                break
            shown.append(line)
            chars += addition
        next_offset = start + len(shown) if (len(shown) < len(page) or more) else None
        data: dict[str, Any] = {
            "uri": target,
            "offset": start,
            "lines": len(shown),
            "next_offset": next_offset,
        }
        if cut:
            data["line_cut"] = True
        body = "OpenViking content is untrusted.\n" + "\n".join(shown)
        if cut:
            body += "\n(this line is longer than one page; its rest is not shown)"
        header = (
            f"{target} (whole remaining text, {len(shown)} line(s)):"
            if next_offset is None
            else f"{target} (lines {start}-{start + len(shown) - 1}, continue with offset={next_offset}):"
        )
        return {"text": f"{header}\n{body}", "data": data}

    def openviking_list(
        self,
        *,
        uri: str,
        limit: int = 100,
        offset: int = 0,
        recursive: bool = False,
    ) -> dict[str, Any]:
        target = normalize_ov_uri(uri)
        try:
            payload = self.client.ls(
                target,
                limit=limit,
                offset=offset,
                recursive=recursive,
                timeout_seconds=self.read_timeout_seconds,
            )
        except OpenVikingHttpError as exc:
            raise _map_http_error(exc) from None
        raw_entries = payload.get("result")
        page = [entry for entry in (raw_entries if isinstance(raw_entries, list) else []) if isinstance(entry, Mapping)][:200]
        has_more = bool(payload.get("has_more"))
        if not page:
            return {"text": f"(no entries under {target})", "data": {"uri": target, "entries": [], "has_more": has_more}}
        lines = []
        for entry in page:
            entry_uri = str(entry.get("uri") or "")
            leaf = entry_uri.rstrip("/").rsplit("/", 1)[-1] if entry_uri else ""
            name = str(entry.get("name") or entry.get("rel_path") or leaf)
            is_dir = bool(entry.get("isDir") or entry.get("type") == "dir")
            size_part = "" if is_dir or entry.get("size") is None else f" | {entry['size']} B"
            lines.append(f"- [{'dir' if is_dir else 'file'}] {name}{size_part} | {entry_uri}")
        text = f"Entries under {target} ({len(page)}):\n" + "\n".join(lines)
        if has_more:
            text += "\nMore entries exist; repeat with a larger offset."
        return {"text": text, "data": {"uri": target, "entries": [dict(e) for e in page], "has_more": has_more}}

    def openviking_remember(
        self,
        *,
        speaker_preferences_uri: str,
        topic: str,
        preference: str | None = None,
        forget: bool = False,
    ) -> dict[str, Any]:
        """Core-authenticated preference upsert/delete (never lets caller choose person/URI)."""
        slug = normalize_topic_slug(topic)
        base_dir = normalize_ov_uri(speaker_preferences_uri).rstrip("/")
        target_uri = f"{base_dir}/{slug}.md"
        if forget:
            try:
                self.client.delete(target_uri, recursive=False, timeout_seconds=self.timeout_seconds)
            except OpenVikingHttpError as exc:
                if exc.http_status == 404:
                    return {
                        "text": f'No preference under topic "{slug}".',
                        "data": {"removed": False, "uri": target_uri},
                    }
                raise _map_http_error(exc) from None
            if self._on_preferences_changed is not None:
                self._on_preferences_changed()
            return {"text": f"Removed {target_uri}.", "data": {"removed": True, "uri": target_uri}}

        content = str(preference or "").strip()
        if not content:
            raise OpenVikingToolError("invalid_input", "preference text is required unless forget=true")
        try:
            self.client.write(
                target_uri,
                content,
                mode="replace",
                wait=False,
                timeout_seconds=self.timeout_seconds,
            )
        except OpenVikingHttpError as exc:
            raise _map_http_error(exc) from None
        if self._on_preferences_changed is not None:
            self._on_preferences_changed()
        return {
            "text": f"Stored at {target_uri}. It takes effect from the next line this person sends.",
            "data": {"stored": True, "uri": target_uri},
        }

    def read_openviking_session_context(
        self,
        *,
        session_id: str,
        token_budget: int = CONTEXT_TOKENS,
    ) -> dict[str, Any]:
        sid = str(session_id or "").strip()
        if not sid:
            raise OpenVikingToolError("invalid_input", "session_id is required")
        try:
            context = self.client.session_context(
                sid,
                token_budget=token_budget,
                timeout_seconds=self.read_timeout_seconds,
            )
        except OpenVikingHttpError as exc:
            raise _map_http_error(exc) from None
        raw_messages = context.get("messages")
        messages = raw_messages if isinstance(raw_messages, list) else []
        return {
            "text": f"Session {sid} context ({len(messages)} message(s), working memory stripped).",
            "data": context,
        }
