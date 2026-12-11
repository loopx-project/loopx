"""Lossless fragmentation for interface-budgeted project-agent handoffs.

Thin Python facade delegating sharding, verification, extraction, reassembly,
and manifest construction to the single TypeScript owner
(``handoff_fragments_policy.ts``).
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any, Iterable, cast

from ...handoff_budget import handoff_budget_contract
from ..effect_runtime import EffectRuntimeRejected, effect_runtime_result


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


def _envelope_line(
    *,
    set_id: str,
    index: int,
    total: int,
    chunk_hash: str,
    prev_hash: str | None,
    digest_hex: str,
) -> str:
    prev_field = prev_hash or "-"
    return (
        f"{ENVELOPE_PREFIX}v={SHARD_FORMAT_VERSION} id={set_id} "
        f"i={index} n={total} c={chunk_hash} p={prev_field} d={digest_hex}-->"
    )


def _budget_limits(max_lines: int | None, max_chars: int | None) -> tuple[int, int]:
    contract = handoff_budget_contract()
    line_limit = int(max_lines if max_lines is not None else contract["max_lines"])
    char_limit = int(max_chars if max_chars is not None else contract["max_chars"])
    if line_limit < 2 or char_limit <= ENVELOPE_CHAR_RESERVE + 32:
        raise HandoffShardError(
            "budget",
            f"handoff shard budget too small: max_lines={line_limit}, max_chars={char_limit}",
        )
    return line_limit, char_limit


def _call_handoff_fragments(handler: str, params: dict[str, Any]) -> dict[str, Any]:
    try:
        result = effect_runtime_result(handler, params, large_local_snapshot=True)
    except EffectRuntimeRejected as exc:
        raise HandoffShardError(exc.diagnostic_code or "envelope", str(exc)) from None
    if not isinstance(result, dict):
        raise TypeError(f"TypeScript {handler} returned an invalid response")
    return result


def split_handoff_text(
    text: str,
    *,
    max_lines: int | None = None,
    max_chars: int | None = None,
) -> list[str]:
    """Fragment an over-budget handoff text into verifiable ordered shards."""
    if not isinstance(text, str):
        raise HandoffShardError("input", "handoff text must be a string")
    line_limit, char_limit = _budget_limits(max_lines, max_chars)
    result = _call_handoff_fragments(
        "handoff.fragments.split",
        {"text": text, "max_lines": line_limit, "max_chars": char_limit},
    )
    return cast(list[str], result["shards"])


def parse_handoff_shard(text: str) -> HandoffShard:
    """Parse one shard text and verify its per-shard payload checksum."""
    result = _call_handoff_fragments("handoff.fragments.parse", {"text": text})
    s = cast(dict[str, Any], result["shard"])
    return HandoffShard(
        set_id=str(s["set_id"]),
        index=int(s["index"]),
        total=int(s["total"]),
        payload=str(s["payload"]),
        chunk_hash=str(s["chunk_hash"]),
        prev_hash=cast(str | None, s["prev_hash"]),
        digest_hex=str(s["digest_hex"]),
    )


def reassemble_handoff_shards(shard_texts: Iterable[str]) -> str:
    """Parse, verify and concatenate handoff shards back to the original text."""
    result = _call_handoff_fragments("handoff.fragments.reassemble", {"shards": list(shard_texts)})
    return str(result["text"])


def restore_handoff_text(value: str | Iterable[str]) -> str:
    """Restore a handoff from either the legacy single text or shard form."""
    transport_value: str | list[str] = value if isinstance(value, str) else list(value)
    result = _call_handoff_fragments("handoff.fragments.restore", {"value": transport_value})
    restored = str(result["text"])
    if isinstance(value, str) and restored == value:
        return value
    return restored


def extract_handoff_shards(text: str) -> list[str]:
    """Extract shard blocks embedded in a larger text (e.g. a full packet)."""
    result = _call_handoff_fragments("handoff.fragments.extract", {"text": text})
    return cast(list[str], result["shards"])


def build_handoff_shard_manifest(original_text: str, shard_texts: list[str]) -> dict[str, Any]:
    """Structured projection of a fragmented handoff for JSON surfaces."""
    result = _call_handoff_fragments(
        "handoff.fragments.manifest",
        {"original_text": original_text, "shard_texts": shard_texts},
    )
    return cast(dict[str, Any], result["manifest"])


def render_handoff_transport(text: str, shards: list[str]) -> str:
    """Render complete plain text or an ordered transport set, never both."""
    if not shards:
        return text
    return "\n\n".join(
        f"【交接分片 {index + 1}/{len(shards)}；收齐后用 loopx handoff restore 校验；恢复不授予执行权限】\n{shard}"
        for index, shard in enumerate(shards)
    )
