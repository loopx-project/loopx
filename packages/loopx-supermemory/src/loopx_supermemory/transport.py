"""Recall transport for Supermemory v5 (stdlib HTTP + deterministic offline fixture client).

Enforces:
- Supermemory v5 single-namespace route isolation (``POST /ns/{namespace}/search`` with
  ``^[a-zA-Z0-9_:-]{1,100}$`` validation and zero legacy ``containerTag`` body fields).
- Immediate suppression of forgotten/non-latest (``isLatest=False``), retired, or superseded advice.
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

from .config import PROTOCOL_MAX_ITEMS, V5_NAMESPACE_RE, Profile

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


def _is_finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _parse_v5_result_row(row: Any, expected_namespace: str) -> MemoryRecord | None:
    """Validate one Supermemory v5 search result row, failing closed on malformed/legacy rows."""
    if not isinstance(row, dict):
        raise ValueError("invalid_search_response: result row must be a JSON object")
    row_id = row.get("id")
    if not isinstance(row_id, str) or not row_id.strip():
        raise ValueError("invalid_search_response: v5 result row missing non-empty id")
    meta = row.get("metadata")
    if not isinstance(meta, dict):
        raise ValueError("invalid_search_response: v5 result row metadata must be an object")
    sim = row.get("similarity")
    if not _is_finite_number(sim) or not (0.0 <= float(sim) <= 1.0):
        raise ValueError("invalid_search_response: v5 similarity must be a finite number in [0, 1]")
    is_latest = row.get("isLatest")
    if not isinstance(is_latest, bool):
        raise ValueError("invalid_search_response: v5 isLatest must be a boolean")
    is_inference = row.get("isInference")
    if not isinstance(is_inference, bool):
        raise ValueError("invalid_search_response: v5 isInference must be a boolean")
    sys_obj = row.get("system")
    if not isinstance(sys_obj, dict) or not isinstance(sys_obj.get("updatedAt"), str) or not sys_obj["updatedAt"].strip():
        raise ValueError("invalid_search_response: v5 system.updatedAt must be a non-empty string")

    # Defense-in-depth scope verification if explicit namespace/containerTag metadata is present.
    for candidate_tag in (
        row.get("namespace"),
        meta.get("namespace"),
        row.get("containerTag"),
        meta.get("containerTag"),
    ):
        if candidate_tag is None:
            continue
        if not isinstance(candidate_tag, str) or not candidate_tag.strip():
            raise ValueError("invalid_search_response: malformed scope tag in result row")
        if candidate_tag != expected_namespace:
            return None

    mem_val = row.get("memory")
    chk_val = row.get("chunk")
    if mem_val is not None and not isinstance(mem_val, str):
        raise ValueError("invalid_search_response: v5 memory field must be a string")
    if chk_val is not None and not isinstance(chk_val, str):
        raise ValueError("invalid_search_response: v5 chunk field must be a string")
    if mem_val is None and chk_val is None:
        raise ValueError("invalid_search_response: v5 result row must carry memory or chunk")
    text = mem_val if (isinstance(mem_val, str) and mem_val.strip()) else (chk_val or "")
    if not text.strip():
        return None

    raw_retired = meta.get("retired")
    if raw_retired is not None and not isinstance(raw_retired, bool):
        raise ValueError("invalid_search_response: metadata.retired must be a boolean")
    raw_superseded = meta.get("superseded_by")
    if raw_superseded is not None and not isinstance(raw_superseded, str):
        raise ValueError("invalid_search_response: metadata.superseded_by must be a string")
    superseded_by = raw_superseded.strip() or None if isinstance(raw_superseded, str) else None
    raw_revision = meta.get("revision")
    if raw_revision is None:
        revision = 1
    elif isinstance(raw_revision, int) and not isinstance(raw_revision, bool) and raw_revision >= 1:
        revision = raw_revision
    else:
        raise ValueError("invalid_search_response: metadata.revision must be a positive integer")

    return MemoryRecord(
        memory_id=row_id,
        namespace=expected_namespace,
        text=text,
        score=float(sim),
        surface=meta.get("surface") if isinstance(meta.get("surface"), str) else None,
        retired=(not is_latest) or (raw_retired is True),
        superseded_by=superseded_by,
        revision=revision,
    )


class SupermemoryClient:
    """Minimal stdlib HTTP client for Supermemory v5 search (recall-only Phase 1)."""

    def __init__(self, profile: Profile, *, deadline: float) -> None:
        self._profile = profile
        self._deadline = deadline

    def _remaining(self) -> float:
        rem = self._deadline - time.monotonic()
        if rem <= 0:
            raise TimeoutError("supermemory recall deadline exceeded")
        return rem

    def recall(self, query: str) -> list[dict[str, Any]]:
        if not V5_NAMESPACE_RE.fullmatch(self._profile.namespace):
            raise ValueError("invalid supermemory v5 namespace")
        if not isinstance(query, str) or not query.strip():
            return []
        # Safe degradation: return empty when endpoint or credentials are unconfigured.
        if not self._profile.endpoint:
            return []
        api_key = self._profile.api_key()
        if not api_key:
            return []
        url = f"{self._profile.endpoint.rstrip('/')}/ns/{self._profile.namespace}/search"
        body = json.dumps(
            {
                "query": query,
                "searchMode": "hybrid",
                "limit": min(self._profile.max_items, PROTOCOL_MAX_ITEMS),
            },
            ensure_ascii=False,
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
        search_time = payload.get("searchTime")
        if "searchTime" not in payload or not _is_finite_number(search_time) or float(search_time) < 0.0:
            raise ValueError("invalid_search_response: searchTime must be a finite non-negative number")
        parsed: list[MemoryRecord] = []
        for row in raw_results:
            rec = _parse_v5_result_row(row, self._profile.namespace)
            if rec is not None:
                parsed.append(rec)
        return filter_and_bound_records(
            parsed,
            expected_namespace=self._profile.namespace,
            max_items=self._profile.max_items,
            max_tokens=self._profile.max_tokens,
        )
