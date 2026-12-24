"""Recall transport for Supermemory (stdlib HTTP + deterministic offline fixture client).

Enforces:
- Strict namespace isolation (never returns records from another container tag).
- Immediate suppression of retired/tombstoned advice.
- Exact ``turn_memory_provider_v1`` projection shape (``source_ref`` + ``text`` only).
- Hard caps: <= 5 items, serialized JSON <= 4096 UTF-8 bytes, and token budget on every item
  including the first.
"""

from __future__ import annotations

import hashlib
import json
import math
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Protocol

from .config import PROTOCOL_MAX_ITEMS, Profile

PROTOCOL_MAX_ITEMS_BYTES = 4096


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
    # Conservative upper bound for byte-level BPE tokenizers (e.g. o200k_base/cl100k_base):
    # each UTF-8 byte maps to at most one token, preventing CJK/multilingual undercounting.
    return max(1, len(text.encode("utf-8")))


def derive_source_ref(namespace: str, memory_id: str, revision: int, text: str) -> str:
    """Return a deterministic ``sha256:<64 hex>`` digest matching ENVELOPED_SHA256_PATTERN."""
    payload = json.dumps(
        {
            "namespace": namespace,
            "memory_id": memory_id,
            "revision": revision,
            "text": text,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(payload).hexdigest()}"


def _serialized_items_bytes(items: list[dict[str, Any]]) -> int:
    return len(json.dumps(items, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def filter_and_bound_records(
    records: list[MemoryRecord],
    *,
    expected_namespace: str,
    max_items: int,
    max_tokens: int,
) -> list[dict[str, Any]]:
    """Filter strictly to ``expected_namespace``, drop retired/superseded, project & bound."""
    eligible = [
        r
        for r in records
        if r.namespace == expected_namespace
        and not r.retired
        and r.superseded_by is None
        and r.text.strip()
        and "\0" not in r.text
    ]
    eligible.sort(key=lambda r: (-r.score, -r.revision, r.memory_id))
    item_cap = min(max_items, PROTOCOL_MAX_ITEMS)
    items: list[dict[str, Any]] = []
    seen_refs: set[str] = set()
    used_tokens = 0
    for rec in eligible:
        if len(items) >= item_cap:
            break
        cost = _approx_tokens(rec.text)
        # Enforce token budget on every item, including the first.
        if used_tokens + cost > max_tokens:
            continue
        source_ref = derive_source_ref(rec.namespace, rec.memory_id, rec.revision, rec.text)
        if source_ref in seen_refs:
            continue
        item: dict[str, Any] = {
            "source_ref": source_ref,
            "text": rec.text,
        }
        candidate = [*items, item]
        if _serialized_items_bytes(candidate) > PROTOCOL_MAX_ITEMS_BYTES:
            continue
        seen_refs.add(source_ref)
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
        # Safe degradation: return empty when endpoint or credentials are unconfigured.
        if not self._profile.endpoint:
            return []
        api_key = self._profile.api_key()
        if not api_key:
            return []
        url = self._profile.endpoint.rstrip("/") + "/v3/search"
        body = json.dumps(
            {
                "q": query,
                "containerTag": self._profile.namespace,
                "limit": min(self._profile.max_items, PROTOCOL_MAX_ITEMS),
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
        if not isinstance(payload, dict):
            raise ValueError("invalid_search_response: expected JSON object")
        if payload.get("error"):
            raise ValueError("invalid_search_response: backend returned application error")
        raw_results = payload.get("results")
        if not isinstance(raw_results, list):
            raise ValueError("invalid_search_response: results must be a list")
        parsed: list[MemoryRecord] = []
        untagged_rows = 0
        for idx, row in enumerate(raw_results):
            if not isinstance(row, dict):
                continue
            meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
            tag = row.get("containerTag")
            if tag is None:
                tag = meta.get("containerTag")
            if not isinstance(tag, str) or not tag.strip():
                # Track untagged rows so unsupported backends fail closed instead of
                # silently masquerading as a genuine empty recall.
                untagged_rows += 1
                continue
            # Reject any row whose echoed containerTag belongs to another scope.
            if tag != self._profile.namespace:
                continue
            text = row.get("content") or row.get("text")
            if not text and isinstance(row.get("chunks"), list):
                chunk_texts = [
                    str(ch.get("content"))
                    for ch in row["chunks"]
                    if isinstance(ch, dict) and isinstance(ch.get("content"), str) and ch.get("content").strip()
                ]
                text = "\n".join(chunk_texts)
            if not isinstance(text, str):
                continue
            memory_id = str(row.get("id") or row.get("documentId") or f"sm-{idx}")
            parsed.append(
                MemoryRecord(
                    memory_id=memory_id,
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
        if raw_results and untagged_rows == len([r for r in raw_results if isinstance(r, dict)]):
            raise ValueError("unverified_scope_response: backend results omitted containerTag")
        return filter_and_bound_records(
            parsed,
            expected_namespace=self._profile.namespace,
            max_items=self._profile.max_items,
            max_tokens=self._profile.max_tokens,
        )
