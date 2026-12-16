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

_FENCE_OPEN_RE = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")
_INLINE_CODE_RE = re.compile(r"(`+)[^\n]+?\1")
_QUOTED_SEGMENT_RE = re.compile(
    r'(?:"[^"\n]+"|(?<![A-Za-z0-9_])\'(?:[^\'\n]|(?<=[A-Za-z])\'(?=[A-Za-z]))+\'(?![A-Za-z0-9_])|'
    r'“[^”\n]+”|‘[^’\n]+’|「[^」\n]+」|『[^』\n]+』|《[^》\n]+》|«[^»\n]+»)'
)


def _strip_quoted_and_code_examples(text: str) -> str:
    """Remove fenced code blocks, blockquotes, and quoted examples before signal matching."""
    non_quoted_lines: list[str] = []
    active_fence_char: str | None = None
    active_fence_len = 0
    for line in str(text or "").splitlines():
        stripped = line.lstrip()
        if active_fence_char is not None:
            if stripped.startswith(active_fence_char * active_fence_len) and stripped.strip(active_fence_char).strip() == "":
                active_fence_char = None
                active_fence_len = 0
            continue
        fence_match = _FENCE_OPEN_RE.match(line)
        if fence_match is not None:
            fence_token = fence_match.group(1)
            fence_info = fence_match.group(2)
            # Backtick info strings cannot contain backticks in CommonMark; inline triple-backtick spans close on same line.
            if fence_token[0] == "`" and fence_token in fence_info:
                cleaned_inline = re.sub(r"`{3,}[^`\n]*`{3,}", " ", line)
                if cleaned_inline.strip() and not cleaned_inline.lstrip().startswith(">"):
                    non_quoted_lines.append(cleaned_inline)
                continue
            active_fence_char = fence_token[0]
            active_fence_len = len(fence_token)
            continue
        if stripped.startswith(">") or line.startswith("    ") or line.startswith("\t"):
            continue
        non_quoted_lines.append(line)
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
    commit_immediately = bool(interactive or feedback_detected)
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
