"""Recall transport for Supermemory (stdlib HTTP + deterministic offline fixture client).

Enforces:
- Strict namespace isolation (never returns records from another container tag).
- Immediate suppression of retired/tombstoned advice.
- Bounded top-k and approximate token budget to avoid prompt bloat / cache busting.
"""

from __future__ import annotations

import json
import math
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Protocol

from .config import Profile


@dataclass(frozen=True)
class MemoryRecord:
    memory_id: str
    namespace: str
    text: str
    score: float = 1.0
    surface: str | None = None
    retired: bool = False
    superseded_by: str | None = None
    revision: int = 1


class RecallClient(Protocol):
    def recall(self, query: str) -> list[dict[str, Any]]: ...


def _approx_tokens(text: str) -> int:
    # Conservative token estimate suitable for budget capping without tokenizer deps.
    return max(1, math.ceil(len(text) / 3))


def filter_and_bound_records(
    records: list[MemoryRecord],
    *,
    expected_namespace: str,
    max_items: int,
    max_tokens: int,
) -> list[dict[str, Any]]:
    """Filter strictly to ``expected_namespace``, drop retired/superseded, bound budget."""
    eligible = [
        r
        for r in records
        if r.namespace == expected_namespace
        and not r.retired
        and r.superseded_by is None
        and r.text.strip()
    ]
    eligible.sort(key=lambda r: (-r.score, -r.revision, r.memory_id))
    items: list[dict[str, Any]] = []
    used_tokens = 0
    for rec in eligible:
        if len(items) >= max_items:
            break
        cost = _approx_tokens(rec.text)
        if items and used_tokens + cost > max_tokens:
            continue
        item: dict[str, Any] = {
            "id": rec.memory_id,
            "text": rec.text,
            "score": round(rec.score, 4),
            "revision": rec.revision,
        }
        if rec.surface:
            item["surface"] = rec.surface
        items.append(item)
        used_tokens += cost
    return items


def _lexical_score(query: str, text: str) -> float:
    q_terms = {t for t in query.lower().split() if t}
    if not q_terms:
        return 0.0
    t_lower = text.lower()
    hits = sum(1 for t in q_terms if t in t_lower)
    return hits / len(q_terms)


class SyntheticSupermemoryClient:
    """Offline deterministic recall client for CI and synthetic-fixture verification."""

    def __init__(self, profile: Profile, records: list[MemoryRecord]) -> None:
        self._profile = profile
        self._records = list(records)

    def recall(self, query: str) -> list[dict[str, Any]]:
        scored = [
            MemoryRecord(
                memory_id=r.memory_id,
                namespace=r.namespace,
                text=r.text,
                score=_lexical_score(query, r.text) if query.strip() else r.score,
                surface=r.surface,
                retired=r.retired,
                superseded_by=r.superseded_by,
                revision=r.revision,
            )
            for r in self._records
        ]
        # Keep only positive relevance matches when query terms are provided.
        if query.strip():
            scored = [r for r in scored if r.score > 0.0]
        return filter_and_bound_records(
            scored,
            expected_namespace=self._profile.namespace,
            max_items=self._profile.max_items,
            max_tokens=self._profile.max_tokens,
        )


class SupermemoryClient:
    """Minimal stdlib HTTP client for Supermemory search (recall-only Phase 1)."""

    def __init__(self, profile: Profile, *, deadline: float) -> None:
        self._profile = profile
        self._deadline = deadline

    def _remaining(self) -> float:
        rem = self._deadline - time.monotonic()
        if rem <= 0:
            raise TimeoutError("supermemory recall deadline exceeded")
        return rem

    def recall(self, query: str) -> list[dict[str, Any]]:
        if not self._profile.endpoint:
            raise RuntimeError("supermemory endpoint is not configured")
        api_key = self._profile.api_key()
        if not api_key:
            raise RuntimeError("supermemory API key env var is not set")
        url = self._profile.endpoint.rstrip("/") + "/v3/search"
        body = json.dumps(
            {
                "q": query,
                "containerTag": self._profile.namespace,
                "limit": self._profile.max_items,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=self._remaining()) as resp:
                payload = json.loads(resp.read(131072).decode("utf-8"))
        except urllib.error.URLError as exc:
            raise RuntimeError("supermemory recall request failed") from exc
        raw_results = payload.get("results") if isinstance(payload, dict) else None
        if not isinstance(raw_results, list):
            return []
        parsed: list[MemoryRecord] = []
        for idx, row in enumerate(raw_results):
            if not isinstance(row, dict):
                continue
            tag = row.get("containerTag")
            # Fail closed if backend omits or mismatches the bound namespace.
            if tag != self._profile.namespace:
                continue
            text = row.get("content") or row.get("text") or ""
            if not isinstance(text, str):
                continue
            meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
            parsed.append(
                MemoryRecord(
                    memory_id=str(row.get("id") or f"sm-{idx}"),
                    namespace=tag,
                    text=text,
                    score=float(row.get("score") or 0.0),
                    surface=meta.get("surface") if isinstance(meta.get("surface"), str) else None,
                    retired=meta.get("retired") is True,
                    superseded_by=(
                        meta.get("superseded_by")
                        if isinstance(meta.get("superseded_by"), str)
                        else None
                    ),
                    revision=int(meta.get("revision") or 1),
                )
            )
        return filter_and_bound_records(
            parsed,
            expected_namespace=self._profile.namespace,
            max_items=self._profile.max_items,
            max_tokens=self._profile.max_tokens,
        )
