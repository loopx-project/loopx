"""Structured redaction, retry-storm collapse, and output budget guards for worker-session-retrieval (v0)."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
import re

from ...public_safe_text import (
    CONNECTED_CREDENTIAL_VALUE_SHAPE_PATTERN,
    FILE_URL_LOCAL_PATH_PATTERN,
    HOME_RELATIVE_PATH_PATTERN,
    HOST_DIAGNOSTIC_CREDENTIAL_PATTERN,
    LOCAL_PATH_SURFACE_PATTERN,
    MULTI_SLASH_LOCAL_PATH_PATTERN,
    PATH_PREFIX_LOCAL_PATTERN,
    PRESENTATION_COLON_PREFIXED_WINDOWS_PATH_PATTERN,
    PRESENTATION_EXTENDED_WINDOWS_PATH_PATTERN,
    PROVIDER_TOKEN_SHAPE_PATTERN_SOURCE,
    QUOTED_CREDENTIAL_VALUE_SHAPE_PATTERN,
    SECRET_LIKE_SURFACE_PATTERN,
    SINK_COMPOUND_CREDENTIAL_ASSIGNMENT_PATTERN,
    find_public_safe_local_path,
    mask_http_url_paths,
)
from .contract import (
    WORKER_SESSION_MAX_CHARS_PER_ITEM,
    WORKER_SESSION_MAX_READ_SLICE_CHARS,
    WORKER_SESSION_MAX_SEARCH_TOTAL_CHARS,
    RedactionCategory,
    SessionEventKind,
)

WORKER_SESSION_RAW_SCAN_CHAR_CEILING = 65536

_REDACTED_SECRET = "<REDACTED:SECRET>"
_REDACTED_PATH = "<REDACTED:PATH>"
_REDACTED_ENV = "<REDACTED:ENV>"
_REDACTED_PLACEHOLDER_RE = re.compile(r"<REDACTED:(?:SECRET|PATH|ENV)>")

_PROVIDER_TOKEN_RE = re.compile(r"(?i)(?:" + PROVIDER_TOKEN_SHAPE_PATTERN_SOURCE + r")")
_AUTHORIZATION_HEADER_VALUE_RE = re.compile(
    r"(?i)\bAuthorization[\"']?\s*[:=]\s*(?:\"[^\"\r\n]*\"|'[^'\r\n]*'|(?:Bearer|Basic)\s+[^\s,;\"']+|[^\s,;\"']+)"
)
_BASIC_AUTH_VALUE_RE = re.compile(
    r"\b[Bb]asic\s+(?=[A-Za-z0-9+/=]*[a-z])(?=[A-Za-z0-9+/=]*[A-Z])[A-Za-z0-9+/=]{16,}"
)
_COLON_OR_EQUALS_UNIX_PATH_RE = re.compile(
    r"(?<=[:=])/(?:Users|home|Volumes|private|tmp|var|etc|opt|srv|mnt|root|data|workspace|workspaces)/[^\s`'\"<>]*"
)
_RAW_ENV_ASSIGNMENT_RE = re.compile(
    r"(?m)(?P<prefix>^|[\s,;])(?P<export>export\s+)?"
    r"(?P<name>(?:[A-Z][A-Z0-9_]*_[A-Z0-9_]+|HOME|PATH|USER|PWD|TMPDIR|SHELL|PYTHONPATH|NODE_OPTIONS))"
    r"=(?P<val>\"[^\"\r\n]*\"|'[^'\r\n]*'|[^\s,;]+)"
)


@dataclass(frozen=True, slots=True)
class RedactedText:
    """Redacted text with deterministic category provenance."""

    text: str
    categories: tuple[RedactionCategory, ...]
    pre_truncated: bool = False


@dataclass(frozen=True, slots=True)
class BoundedRedactedText:
    """Redacted text strictly bounded to `max_chars`."""

    text: str
    categories: tuple[RedactionCategory, ...]
    truncated: bool


def merge_redaction_categories(
    *groups: Iterable[RedactionCategory],
) -> tuple[RedactionCategory, ...]:
    """Merge redaction categories in canonical enum declaration order."""

    seen: set[RedactionCategory] = set()
    for group in groups:
        seen.update(group)
    return tuple(category for category in RedactionCategory if category in seen)


def collapse_repeated_lines(text: str) -> str:
    """Collapse consecutive identical non-empty lines from error/retry storms."""

    if "\n" not in text:
        return text
    raw_lines = text.splitlines()
    collapsed: list[str] = []
    index = 0
    total = len(raw_lines)
    while index < total:
        current = raw_lines[index]
        stripped = current.strip()
        if not stripped:
            collapsed.append(current)
            index += 1
            continue
        repeat_count = 1
        while index + repeat_count < total and raw_lines[index + repeat_count].strip() == stripped:
            repeat_count += 1
        if repeat_count > 1:
            collapsed.append(f"{current} [repeated x{repeat_count}]")
        else:
            collapsed.append(current)
        index += repeat_count
    return "\n".join(collapsed)


def _contains_secret_shape(text: str) -> bool:
    return bool(
        SECRET_LIKE_SURFACE_PATTERN.search(text)
        or _PROVIDER_TOKEN_RE.search(text)
        or SINK_COMPOUND_CREDENTIAL_ASSIGNMENT_PATTERN.search(text)
        or HOST_DIAGNOSTIC_CREDENTIAL_PATTERN.search(text)
        or _AUTHORIZATION_HEADER_VALUE_RE.search(text)
        or _BASIC_AUTH_VALUE_RE.search(text)
        or CONNECTED_CREDENTIAL_VALUE_SHAPE_PATTERN.search(text)
        or QUOTED_CREDENTIAL_VALUE_SHAPE_PATTERN.search(text)
    )


def _redact_local_paths_preserving_http_urls(text: str) -> tuple[str, bool]:
    """Replace local filesystem paths with `<REDACTED:PATH>` without mangling ordinary HTTP(S) URLs."""

    changed = False
    current = text
    # Direct unambiguous local URL/prefix patterns first.
    for pattern in (
        FILE_URL_LOCAL_PATH_PATTERN,
        PATH_PREFIX_LOCAL_PATTERN,
        HOME_RELATIVE_PATH_PATTERN,
        PRESENTATION_EXTENDED_WINDOWS_PATH_PATTERN,
        PRESENTATION_COLON_PREFIXED_WINDOWS_PATH_PATTERN,
        _COLON_OR_EQUALS_UNIX_PATH_RE,
    ):
        if pattern is FILE_URL_LOCAL_PATH_PATTERN:
            file_url_full = re.compile(r"(?i)\bfile://[^\s`'\"<>]*")
            updated, count = file_url_full.subn(_REDACTED_PATH, current)
        else:
            updated, count = pattern.subn(_REDACTED_PATH, current)
        if count:
            changed = True
            current = updated

    # Mask HTTP(S) URLs by character offset so `/home/` inside `https://example.com/home/doc` is preserved.
    for pattern in (MULTI_SLASH_LOCAL_PATH_PATTERN, LOCAL_PATH_SURFACE_PATTERN):
        masked = mask_http_url_paths(current)
        matches = list(pattern.finditer(masked))
        if not matches:
            continue
        changed = True
        pieces: list[str] = []
        cursor = 0
        for match in matches:
            start, end = match.span()
            if start < cursor:
                continue
            pieces.append(current[cursor:start])
            pieces.append(_REDACTED_PATH)
            cursor = end
        pieces.append(current[cursor:])
        current = "".join(pieces)

    return current, changed


def redact_session_text(
    raw_text: str,
    *,
    scan_char_ceiling: int = WORKER_SESSION_RAW_SCAN_CHAR_CEILING,
) -> RedactedText:
    """Strip credentials, raw env values, and local paths from session text."""

    source = str(raw_text or "")
    categories: set[RedactionCategory] = set()
    pre_truncated = False
    if len(source) > scan_char_ceiling:
        source = source[:scan_char_ceiling]
        categories.add(RedactionCategory.OVERSIZED_PAYLOAD)
        pre_truncated = True

    current = collapse_repeated_lines(source)

    # 1. Raw environment variable assignments (inspecting RHS for secrets/paths before replacing).
    def _replace_env(match: re.Match[str]) -> str:
        categories.add(RedactionCategory.RAW_ENV_VALUE)
        val = match.group("val")
        if _REDACTED_PLACEHOLDER_RE.fullmatch(val):
            return match.group(0)
        if _contains_secret_shape(f"{match.group('name')}={val}") or _contains_secret_shape(val):
            categories.add(RedactionCategory.CREDENTIAL_SECRET)
        if find_public_safe_local_path(val) is not None:
            categories.add(RedactionCategory.ABSOLUTE_PATH)
        export_prefix = match.group("export") or ""
        return f"{match.group('prefix')}{export_prefix}{match.group('name')}={_REDACTED_ENV}"

    current = _RAW_ENV_ASSIGNMENT_RE.sub(_replace_env, current)

    # 2. Credential and token patterns.
    for secret_pattern in (
        SECRET_LIKE_SURFACE_PATTERN,
        _PROVIDER_TOKEN_RE,
        _AUTHORIZATION_HEADER_VALUE_RE,
        _BASIC_AUTH_VALUE_RE,
        SINK_COMPOUND_CREDENTIAL_ASSIGNMENT_PATTERN,
        HOST_DIAGNOSTIC_CREDENTIAL_PATTERN,
        QUOTED_CREDENTIAL_VALUE_SHAPE_PATTERN,
        CONNECTED_CREDENTIAL_VALUE_SHAPE_PATTERN,
    ):
        updated, count = secret_pattern.subn(_REDACTED_SECRET, current)
        if count:
            categories.add(RedactionCategory.CREDENTIAL_SECRET)
            current = updated

    # 3. Local filesystem paths.
    current, path_changed = _redact_local_paths_preserving_http_urls(current)
    if path_changed:
        categories.add(RedactionCategory.ABSOLUTE_PATH)

    # 4. Fail-safe post-verification so no residual secret or local path can survive.
    if SECRET_LIKE_SURFACE_PATTERN.search(current):
        categories.add(RedactionCategory.CREDENTIAL_SECRET)
        current = SECRET_LIKE_SURFACE_PATTERN.sub(_REDACTED_SECRET, current)
    if find_public_safe_local_path(current) is not None:
        categories.add(RedactionCategory.ABSOLUTE_PATH)
        current = _REDACTED_PATH

    return RedactedText(
        text=current,
        categories=merge_redaction_categories(categories),
        pre_truncated=pre_truncated,
    )


def _safe_truncate(text: str, max_chars: int) -> str:
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text
    if max_chars == 1:
        return "…"
    cut = max_chars - 1
    # Avoid cutting inside `<REDACTED:...>` placeholder tags.
    for match in _REDACTED_PLACEHOLDER_RE.finditer(text):
        start, end = match.span()
        if start < cut < end:
            cut = start
            break
    prefix = text[:cut].rstrip()
    return f"{prefix}…" if prefix else "…"


def bound_redacted_text(
    raw_text: str,
    *,
    max_chars: int = WORKER_SESSION_MAX_CHARS_PER_ITEM,
    single_line: bool = False,
) -> BoundedRedactedText:
    """Redact sensitive tokens/paths first, then enforce a hard character cap."""

    if max_chars <= 0:
        raise ValueError("max_chars must be a positive integer")
    redacted = redact_session_text(raw_text)
    text = " ".join(redacted.text.split()) if single_line else redacted.text
    categories = set(redacted.categories)
    truncated = redacted.pre_truncated
    if len(text) > max_chars:
        text = _safe_truncate(text, max_chars)
        categories.add(RedactionCategory.OVERSIZED_PAYLOAD)
        truncated = True
    return BoundedRedactedText(
        text=text,
        categories=merge_redaction_categories(categories),
        truncated=truncated,
    )


def clamp_item_char_budget(requested: int | None) -> int:
    if requested is None:
        return WORKER_SESSION_MAX_CHARS_PER_ITEM
    if isinstance(requested, bool) or not isinstance(requested, int) or requested <= 0:
        raise ValueError("max_chars_per_hit must be a positive integer")
    return min(requested, WORKER_SESSION_MAX_CHARS_PER_ITEM)


def clamp_read_slice_budget(requested: int | None, *, default: int) -> int:
    if requested is None:
        return min(default, WORKER_SESSION_MAX_READ_SLICE_CHARS)
    if isinstance(requested, bool) or not isinstance(requested, int) or requested <= 0:
        raise ValueError("max_chars must be a positive integer")
    return min(requested, WORKER_SESSION_MAX_READ_SLICE_CHARS)


def enforce_search_total_char_cap(
    snippets: Sequence[BoundedRedactedText],
    *,
    total_cap: int = WORKER_SESSION_MAX_SEARCH_TOTAL_CHARS,
) -> tuple[list[BoundedRedactedText], bool, tuple[RedactionCategory, ...]]:
    """Enforce the aggregate search response cap (`<= 3400` chars across hits)."""

    kept: list[BoundedRedactedText] = []
    categories: list[tuple[RedactionCategory, ...]] = []
    remaining = total_cap
    budget_hit = False

    for item in snippets:
        if remaining <= 0:
            budget_hit = True
            categories.append((RedactionCategory.OVERSIZED_PAYLOAD,))
            break
        if len(item.text) <= remaining:
            kept.append(item)
            categories.append(item.categories)
            remaining -= len(item.text)
            continue
        budget_hit = True
        if remaining >= 16:
            trimmed = _safe_truncate(item.text, remaining)
            merged = merge_redaction_categories(
                item.categories, (RedactionCategory.OVERSIZED_PAYLOAD,)
            )
            kept.append(BoundedRedactedText(text=trimmed, categories=merged, truncated=True))
            categories.append(merged)
        else:
            categories.append((RedactionCategory.OVERSIZED_PAYLOAD,))
        remaining = 0
        break

    return kept, budget_hit, merge_redaction_categories(*categories)


@dataclass(frozen=True, slots=True)
class RawEventForCollapse:
    """Minimal structural wrapper for retry-storm collapsing across provider events."""

    event_ref: str
    turn_index: int
    turn_id: str | None
    event_kind: SessionEventKind
    status: str | None
    duration_ms: int | None
    observed_at: str | None
    summary: str
    content: str
    collapsed_count: int = 1


def collapse_error_retry_storms(
    events: Sequence[RawEventForCollapse],
) -> tuple[RawEventForCollapse, ...]:
    """Collapse consecutive identical `tool_error` events into one bounded entry."""

    if len(events) <= 1:
        return tuple(events)
    collapsed: list[RawEventForCollapse] = []
    index = 0
    total = len(events)
    while index < total:
        head = events[index]
        if head.event_kind is not SessionEventKind.TOOL_ERROR:
            collapsed.append(head)
            index += 1
            continue
        head_sig = " ".join((head.summary or head.content).split())
        count = 1
        total_duration = head.duration_ms if head.duration_ms is not None else None
        while index + count < total:
            nxt = events[index + count]
            if nxt.event_kind is not SessionEventKind.TOOL_ERROR:
                break
            nxt_sig = " ".join((nxt.summary or nxt.content).split())
            if nxt_sig != head_sig:
                break
            if total_duration is not None and nxt.duration_ms is not None:
                total_duration += nxt.duration_ms
            count += 1
        if count > 1:
            base_summary = head.summary or head.content
            collapsed.append(
                RawEventForCollapse(
                    event_ref=head.event_ref,
                    turn_index=head.turn_index,
                    turn_id=head.turn_id,
                    event_kind=head.event_kind,
                    status=head.status,
                    duration_ms=total_duration,
                    observed_at=head.observed_at,
                    summary=f"[repeated x{count}] {base_summary}",
                    content=f"[repeated x{count}]\n{head.content or head.summary}",
                    collapsed_count=count,
                )
            )
        else:
            collapsed.append(head)
        index += count
    return tuple(collapsed)
