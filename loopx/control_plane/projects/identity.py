"""Pure Goal naming and creation-conflict identity, shared by App and bootstrap."""
from __future__ import annotations

import re
from pathlib import Path

from ..runtime.public_safety import public_safe_compact_text


class GoalCreationConflictError(ValueError):
    """A create-only bootstrap cannot adopt another registry operation."""


def slugify_goal_id(value: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", value.lower()).strip("-")
    return slug or "project-goal"


def default_goal_id(project: Path) -> str:
    return f"{slugify_goal_id(project.name)}-goal"


# Refs #10702: the default Goal display name is a concise title, not a raw
# truncation of the prompt. The full objective stays in the Goal state; this
# budget only bounds the title rendered by registries and dashboards.
GOAL_DISPLAY_NAME_MAX_CHARS = 64
# Pre-#10702 auto-derived Goal display name ceiling, retained strictly so
# first-turn recovery recognizes Goals auto-named before concise derivation.
LEGACY_GOAL_DISPLAY_NAME_MAX_CHARS = 132
# Visible characters before the truncation ellipsis, mirroring the
# ``compact_text`` convention of ``limit - 1`` characters plus "…".
_GOAL_TITLE_VISIBLE_MAX = GOAL_DISPLAY_NAME_MAX_CHARS - 1
# Sentence-ish terminators (ASCII and CJK) end a title fragment; soft
# punctuation such as commas and colons does not. An ASCII period only ends a
# fragment before whitespace or end of text, so version tokens such as "v1.2"
# stay intact, and a period directly after a space-prefixed digit is a list
# marker ("... the bug 2. Add tests"), not a sentence end.
_GOAL_TITLE_SENTENCE_BOUNDARY = re.compile(r"(?<!\s\d)\.(?=\s|$)|[!?;；。！？]")
# Leading prompt scaffolding ("1. ", "- ", "10) ", "・") is not title text. The
# bullet must be followed by whitespace so tokens like "v1.2" stay intact.
_GOAL_TITLE_LEADING_BULLET = re.compile(r"^(?:[-*+•・]\s+|\d{1,3}[.、)]\s+)")
# Clause punctuation left dangling after a word-boundary trim. Sentence
# terminators cannot appear here: the fragment was already cut at the first
# sentence boundary, so only soft punctuation can dangle.
_GOAL_TITLE_TRAILING_CLAUSE_PUNCT = " \t,、，:：-\u2013\u2014"


def _goal_title_fragment(goal_text: str) -> str:
    """Extract the first sentence or leading clause of the goal text.

    The prompt is flattened to one whitespace-normalized line first so soft
    line wraps never split a sentence, then cut at the first sentence
    terminator. Titles read as prose, so this stays deliberately line-agnostic.
    """

    text = " ".join(goal_text.strip().split())
    text = _GOAL_TITLE_LEADING_BULLET.sub("", text, count=1)
    match = _GOAL_TITLE_SENTENCE_BOUNDARY.search(text)
    fragment = text[: match.start()] if match else text
    return fragment.strip()


def _trim_goal_title_fragment(fragment: str) -> str:
    """Cap a fragment at the title budget, preferring a word boundary."""

    if len(fragment) <= _GOAL_TITLE_VISIBLE_MAX:
        return fragment
    cut = fragment[:_GOAL_TITLE_VISIBLE_MAX].rstrip()
    head = cut.rsplit(" ", 1)[0].rstrip(_GOAL_TITLE_TRAILING_CLAUSE_PUNCT) if " " in cut else ""
    # Reject a trim that would discard most of the window (one long unbroken
    # token such as a URL or unsegmented CJK) and hard-cut it instead.
    if len(head) >= _GOAL_TITLE_VISIBLE_MAX // 2:
        return head
    return cut


def derive_goal_display_name(goal_text: str | None) -> str | None:
    """Derive a public-safe, concise display title from user-supplied goal text.

    Deterministic title extraction only (first sentence or leading clause,
    capped well below the historical raw truncation): no model calls, no
    provider cost, and the same input always yields the same title. The full
    prompt is preserved in the Goal objective. Empty or whitespace-only input
    stays ``None``; when the extracted fragment yields nothing, the compacted
    whole-text form is kept as a fallback. Public-safety rejection (local
    paths, credential-like values) still yields ``None`` exactly as before.
    """

    if goal_text is None:
        return None
    extracted = _goal_title_fragment(goal_text)
    fragment = _trim_goal_title_fragment(extracted)
    title = public_safe_compact_text(fragment, limit=GOAL_DISPLAY_NAME_MAX_CHARS)
    if title is None:
        # The fragment was empty or rejected by public safety; fall back to the
        # compacted whole text (a rejected fragment implies a rejected text).
        return public_safe_compact_text(goal_text, limit=GOAL_DISPLAY_NAME_MAX_CHARS)
    if len(fragment) < len(extracted):
        return title + "…"
    return title


def legacy_derive_goal_display_name(goal_text: str | None) -> str | None:
    """Return the pre-#10702 auto-derived Goal display title.

    Kept strictly for first-execution recovery compatibility so upgrades match
    previously auto-derived default titles without matching explicitly named
    Goal creations when ``--display-name`` is omitted on retry.
    """

    return public_safe_compact_text(goal_text, limit=LEGACY_GOAL_DISPLAY_NAME_MAX_CHARS)
