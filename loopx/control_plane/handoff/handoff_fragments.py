"""Thin Python adapter for TypeScript-owned handoff fragmentation policy."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from ...handoff_budget import handoff_budget_contract
from ..effect_runtime import effect_runtime_projection_result, effect_runtime_result

SHARD_FORMAT_VERSION = "1"

ENVELOPE_PREFIX = "<!--loopx-handoff "
ENVELOPE_RE = re.compile(
    r"^<!--loopx-handoff "
    r"v=(?P<v>\d+) "
    r"id=(?P<id>[0-9a-f]{16}) "
    r"i=(?P<i>\d+) "
    r"n=(?P<n>\d+) "
    r"c=(?P<c>[0-9a-f]{16}) "
    r"p=(?P<p>-|[0-9a-f]{16}) "
    r"d=(?P<d>[0-9a-f]{64})-->$"
)
SHARD_TITLE_PREFIXES = ("【交接分片 ", "【给项目 Agent · 交接分片 ")

LINE_CONTINUATION_MARKER = "@@loopx-handoff:cont@@"
FENCE_OPEN_MARKER = "# loopx-handoff:fence-open"
FENCE_RESUME_MARKER = "# loopx-handoff:fence-resume"

ENVELOPE_CHAR_RESERVE = 200
MANIFEST_SCHEMA_VERSION = "project_agent_handoff_shard_v1"

_POLICY_METHOD = "handoff.fragments.evaluate"
# Responses for fragmentation/extraction/rendering add envelopes/framing and can
# exceed the 8 MiB inline response cap even when the request fits inline.
_EXPANDING_SNAPSHOT_CHAR_THRESHOLD = 512 * 1024


class HandoffShardError(ValueError):
    """A handoff shard failed envelope, integrity, order, or set validation."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class HandoffShard:
    set_id: str
    index: int
    total: int
    payload: str
    chunk_hash: str
    prev_hash: str | None
    digest_hex: str


def _sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _call_policy(
    operation: str,
    params: Mapping[str, object],
    *,
    force_local_snapshot: bool = False,
) -> dict[str, Any]:
    request: dict[str, object] = {"operation": operation, **params}
    if force_local_snapshot:
        response = effect_runtime_result(
            _POLICY_METHOD, request, large_local_snapshot=True
        )
    else:
        response = effect_runtime_projection_result(_POLICY_METHOD, request)
    if not isinstance(response, Mapping):
        raise RuntimeError(
            "TypeScript handoff.fragments.evaluate returned invalid payload"
        )
    if response.get("ok") is False:
        raise HandoffShardError(
            str(response.get("error_code", "structure")),
            str(response.get("error_message", "handoff fragment policy error")),
        )
    if response.get("ok") is not True:
        raise RuntimeError(
            "TypeScript handoff.fragments.evaluate returned malformed status"
        )
    return dict(response)


def _envelope_line(
    *,
    set_id: str,
    index: int,
    total: int,
    chunk_hash: str,
    prev_hash: str | None,
    digest_hex: str,
) -> str:
    result = _call_policy(
        "envelope_line",
        {
            "set_id": set_id,
            "index": index,
            "total": total,
            "chunk_hash": chunk_hash,
            "prev_hash": prev_hash,
            "digest_hex": digest_hex,
        },
    )
    return str(result["line"])


def split_handoff_text(
    text: str,
    *,
    max_lines: int | None = None,
    max_chars: int | None = None,
) -> list[str]:
    """Fragment an over-budget handoff text into verifiable ordered shards."""
    if not isinstance(text, str):
        raise HandoffShardError("input", "handoff text must be a string")
    contract = handoff_budget_contract()
    line_limit = int(max_lines if max_lines is not None else contract["max_lines"])
    char_limit = int(max_chars if max_chars is not None else contract["max_chars"])
    result = _call_policy(
        "split_handoff_text",
        {"text": text, "max_lines": line_limit, "max_chars": char_limit},
        force_local_snapshot=len(text) > _EXPANDING_SNAPSHOT_CHAR_THRESHOLD,
    )
    if result.get("unchanged") is True:
        return [text]
    return list(result["shards"])


def parse_handoff_shard(text: str) -> HandoffShard:
    """Parse one shard text and verify its per-shard payload checksum."""
    if not isinstance(text, str):
        raise HandoffShardError("envelope", "handoff shard must be a non-empty string")
    result = _call_policy("parse_handoff_shard", {"text": text})
    shard = result["shard"]
    return HandoffShard(
        set_id=str(shard["set_id"]),
        index=int(shard["index"]),
        total=int(shard["total"]),
        payload=str(shard["payload"]),
        chunk_hash=str(shard["chunk_hash"]),
        prev_hash=None if shard["prev_hash"] is None else str(shard["prev_hash"]),
        digest_hex=str(shard["digest_hex"]),
    )


def reassemble_handoff_shards(shard_texts: Iterable[str]) -> str:
    """Parse, verify and concatenate handoff shards back to the original text."""
    items = list(shard_texts)
    result = _call_policy("reassemble_handoff_shards", {"shard_texts": items})
    return str(result["text"])


def restore_handoff_text(value: str | Iterable[str]) -> str:
    """Restore a handoff from either the legacy single text or shard form."""
    if isinstance(value, str):
        result = _call_policy("restore_handoff_text", {"value": value})
        if result.get("unchanged") is True:
            return value
        return str(result["text"])
    shard_texts = list(value)
    result = _call_policy("restore_handoff_text", {"value": shard_texts})
    return str(result["text"])


def extract_handoff_shards(text: str) -> list[str]:
    """Extract shard blocks embedded in a larger text (e.g. a full packet)."""
    if not isinstance(text, str):
        raise HandoffShardError("envelope", "no handoff shard envelope found")
    result = _call_policy(
        "extract_handoff_shards",
        {"text": text},
        force_local_snapshot=len(text) > _EXPANDING_SNAPSHOT_CHAR_THRESHOLD,
    )
    return list(result["shards"])


def build_handoff_shard_manifest(
    original_text: str, shard_texts: list[str]
) -> dict[str, Any]:
    """Structured projection of a fragmented handoff for JSON surfaces."""
    result = _call_policy(
        "build_handoff_shard_manifest",
        {"original_text": original_text, "shard_texts": list(shard_texts)},
    )
    return dict(result["manifest"])


def render_handoff_transport(text: str, shards: list[str]) -> str:
    """Render complete plain text or an ordered transport set, never both."""
    shard_list = list(shards)
    if not shard_list:
        return text
    total_chars = len(text) + sum(len(item) for item in shard_list if isinstance(item, str))
    result = _call_policy(
        "render_handoff_transport",
        {"text": text, "shards": shard_list},
        force_local_snapshot=total_chars > _EXPANDING_SNAPSHOT_CHAR_THRESHOLD,
    )
    if result.get("unchanged") is True:
        return text
    return str(result["text"])
