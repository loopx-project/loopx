"""Automatic feedback-signal detection and commit policy for Turn Memory."""
from __future__ import annotations

import re

from .contract import TurnMemoryInteraction

INTERACTIVE_IMMEDIATE_COMMIT_SURFACES = frozenset(
    {"lark_steering", "direct_chat", "explicit_preference"}
)

_PREFERENCE_OR_FEEDBACK_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(之后|以后|今后|后续|每次|统一|默认).{0,24}(要|不要|必须|禁止|改用|使用|用大白话|说明|写明|保留|遵循)"
    ),
    re.compile(r"(用大白话|来源明确|不要再|请记住|记住以后|规则沉淀|以后都批准|默认都)"),
    re.compile(
        r"\b(from now on|in the future|always\s+(?:use|include|explain|write|keep)|"
        r"never\s+(?:use|include|send|expose|leak)|remember\s+to|please\s+don't|"
        r"standing\s+(?:rule|approval|preference)|prefer\s+to)\b",
        re.IGNORECASE,
    ),
)

_CODE_FENCE_RE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_QUOTED_SEGMENT_RE = re.compile(
    r'(?:"[^"\n]{1,200}"|\'[^\'\n]{1,200}\'|“[^”\n]{1,200}”|「[^」\n]{1,200}」)'
)


def _strip_quoted_and_code_examples(text: str) -> str:
    """Remove fenced code blocks, blockquotes, and quoted examples before signal matching."""
    without_fences = _CODE_FENCE_RE.sub(" ", str(text or ""))
    non_quoted_lines = [
        line for line in without_fences.splitlines() if not line.lstrip().startswith(">")
    ]
    joined = " ".join(non_quoted_lines)
    joined = _INLINE_CODE_RE.sub(" ", joined)
    joined = _QUOTED_SEGMENT_RE.sub(" ", joined)
    return " ".join(joined.split())


def detect_preference_or_feedback_signal(text: str) -> bool:
    """Detect explicit standing-rule, style, or workflow feedback in an inbound message."""
    cleaned = _strip_quoted_and_code_examples(text)
    if len(cleaned) < 4:
        return False
    return any(pattern.search(cleaned) is not None for pattern in _PREFERENCE_OR_FEEDBACK_PATTERNS)


def build_turn_memory_interaction(
    *,
    turn_key: str,
    epoch: str,
    surface: str,
    inbound_text: str,
    outbound_text: str,
    compacted: bool = False,
    explicit_preference: bool = False,
) -> TurnMemoryInteraction:
    """Build a normalized TurnMemoryInteraction with automatic commit & sharing classification."""
    feedback_detected = bool(
        explicit_preference or detect_preference_or_feedback_signal(inbound_text)
    )
    interactive = surface in INTERACTIVE_IMMEDIATE_COMMIT_SURFACES
    commit_immediately = bool(compacted or interactive or feedback_detected)
    share_to_goal_scope = bool(
        explicit_preference
        or (feedback_detected and surface in {"lark_steering", "direct_chat", "quota_refresh"})
    )
    return TurnMemoryInteraction(
        turn_key=str(turn_key or "").strip(),
        epoch=str(epoch or "").strip(),
        surface=str(surface or "").strip() or "managed_turn",
        inbound_text=str(inbound_text or "").strip(),
        outbound_text=str(outbound_text or "").strip(),
        compacted=bool(compacted),
        feedback_detected=feedback_detected,
        commit_immediately=commit_immediately,
        share_to_goal_scope=share_to_goal_scope,
    )
