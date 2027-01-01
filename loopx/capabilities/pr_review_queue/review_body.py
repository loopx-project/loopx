"""Shared publication/readback shape checks."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any

from ...control_plane.content_digest import ENVELOPED_SHA256_PATTERN
from ...public_safe_text import (
    CATEGORY_LOCAL_PATH,
    TEXT_OWNER_CATEGORIES,
    classify_private_text,
    find_public_safe_local_path,
    mask_http_url_paths,
)
from ...reasoning_effort import REASONING_EFFORTS
from .markdown_images import FENCE_CLOSE, FENCE_OPEN, visible_inline_html_containers, visible_markdown_lines

# Presentation aliases share the existing canonical section ids. They do not
# broaden evidence matching to arbitrary headings that contain a Chinese word.
REVIEW_SECTION_TITLES = {
    "动机": "动机 / Motivation",
    "改动思路": "改动思路 / Approach",
    "具体改动": "具体改动 / Changes",
    "对主干的风险": "对主干的风险 / Risks",
    "我的整体评价": "我的整体评价 / Verdict",
}
REQUIRED_FINAL_SECTIONS = list(REVIEW_SECTION_TITLES)
AUTHOR_OWNED_APPROVAL_FALLBACK_TITLE = (
    "Approval conclusion (author-owned PR; GitHub blocks formal self-approval)"
)
AUTHOR_OWNED_REQUEST_CHANGES_FALLBACK_TITLE = (
    "Request changes conclusion (author-owned PR; GitHub blocks formal self-review)"
)
REVIEWER_DECLARATION_SOURCES = ("runtime_reported", "self_reported")
REVIEW_PROFILE_DIGEST_MARKER = "Review profile digest:"
_REVIEW_PROFILE_DIGEST_LINE = re.compile(
    r"(?i)^(?:[-*]\s+)?(?:review\s+)?profile\s+digest\s*:\s*(.+?)\s*$"
)
_PRIVATE_VERIFY_TREE_PACK_PATH_PATTERN = re.compile(
    r"(?i)(?<![A-Za-z0-9_.-])"
    r"(?:loopx-verify-trees[/\\]+packs|private[-_]?verify[-_]?trees[/\\]+packs)"
    r"[/\\]+[^\s`'\"<>]+"
)
_PRIVATE_VERIFY_TREE_MARKER_PATTERN = re.compile(
    r"(?i)(?:"
    r"\bheld[-_]?out[-_](?:case|fixture|suite|pack|prompt|eval)s?\b|"
    r"\bprivate[-_](?:verify[-_]?tree[-_]?(?:fixture|pack|case|suite)|fixture[-_]?(?:path|body|snippet))\b|"
    r"\bLOOPX_PRIVATE_VERIFY_TREES_DIR\s*[:=]\s*[^\s`'\"<>]+"
    r")"
)
PUBLIC_REDACTION_REMEDIATION = (
    "Remove private VerifyTree local paths, pack suite paths, and held-out markers "
    "from review_body; publish generalized public contract invariant descriptions "
    "and minimal public repro steps instead."
)


def public_redaction_errors(body: str) -> list[str]:
    """Fail closed when a public review body leaks private paths or VerifyTree pack/held-out details."""
    if not body:
        return []
    reasons: list[str] = []
    if find_public_safe_local_path(body) is not None:
        reasons.append("public_redaction_local_path")
    private_match = classify_private_text(
        body, categories=TEXT_OWNER_CATEGORIES, include_path_gaps=True,
    )
    if private_match is not None:
        reason = (
            "public_redaction_local_path"
            if private_match.category == CATEGORY_LOCAL_PATH
            else "public_redaction_private_text"
        )
        if reason not in reasons:
            reasons.append(reason)
    masked = mask_http_url_paths(body)
    if _PRIVATE_VERIFY_TREE_PACK_PATH_PATTERN.search(masked):
        reasons.append("public_redaction_private_verify_tree_pack_path")
    if _PRIVATE_VERIFY_TREE_MARKER_PATTERN.search(masked):
        reasons.append("public_redaction_private_verify_tree_marker")
    return reasons


@dataclass(frozen=True)
class PublishedModelDeclaration:
    model: str
    provider: str
    source: str | None
    reasoning_effort: str | None
    has_model_actor: bool
    review_role: str | None = None


@dataclass(frozen=True)
class PublishedReviewProfileDigest:
    status: str  # "bound" | "missing" | "ambiguous" | "invalid"
    digest: str | None = None


def parse_published_review_profile_digest(body: str) -> PublishedReviewProfileDigest:
    """Parse the single explicit visible Review profile digest binding line."""
    values: list[str] = []
    for line in _visible_lines(body):
        cleaned = line.strip().replace("**", "")
        match = _REVIEW_PROFILE_DIGEST_LINE.match(cleaned)
        if match:
            values.append(_reviewer_field(match.group(1)).strip().lower())
    if not values:
        return PublishedReviewProfileDigest(status="missing", digest=None)
    if len(values) > 1:
        return PublishedReviewProfileDigest(status="ambiguous", digest=None)
    candidate = values[0]
    if not ENVELOPED_SHA256_PATTERN.fullmatch(candidate):
        return PublishedReviewProfileDigest(status="invalid", digest=None)
    return PublishedReviewProfileDigest(status="bound", digest=candidate)


def review_body_requirements(*, behavior_bearing: bool) -> dict[str, int]:
    # Count letters/numbers in explanatory prose, not Markdown, URLs or code.
    # Documentation-only fixes need less space than an executable contract.
    return dict(zip(REQUIRED_FINAL_SECTIONS,
                    (40, 80, 180, 120, 60) if behavior_bearing else (20, 30, 50, 30, 20)))


def english_review_verdict(body: str) -> str | None:
    verdicts = _english_verdicts(body)
    return verdicts[0] if len(verdicts) == 1 else None


def _english_verdicts(body: str) -> list[str]:
    verdicts: list[str] = []
    for line in _visible_lines(body):
        match = re.match(r"(?i)^english verdict\s*:\s*(APPROVE|REQUEST_CHANGES)\b",
                         line.strip().replace("**", ""))
        if match:
            verdicts.append(match.group(1).upper())
    return verdicts


class _ReviewHtmlContainers(HTMLParser):
    """Track raw HTML containers so only top-level Markdown can declare a title."""

    _VOID_ELEMENTS = frozenset({
        "area", "base", "basefont", "bgsound", "br", "col", "embed", "frame", "hr",
        "img", "input", "keygen", "link", "meta", "param", "source", "track", "wbr",
    })
    _FOREIGN_ROOTS = frozenset({"math", "svg"})
    _PARAGRAPH_SCOPE_BOUNDARIES = frozenset({
        "applet", "button", "caption", "html", "marquee", "object",
        "table", "td", "template", "th",
    }) | _FOREIGN_ROOTS
    _PARAGRAPH_ENDING_STARTS = frozenset({
        "address", "article", "aside", "blockquote", "center", "dd", "details",
        "dialog", "dir", "div", "dl", "dt", "fieldset", "figcaption", "figure",
        "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hgroup",
        "hr", "li", "listing", "main", "menu", "nav", "ol", "p", "plaintext",
        "pre", "search", "section", "summary", "table", "ul", "xmp",
    })

    def __init__(self) -> None:
        super().__init__()
        self.open_tags: list[str] = []

    def close_paragraph(self) -> None:
        for index in range(len(self.open_tags) - 1, -1, -1):
            tag = self.open_tags[index]
            if tag in self._PARAGRAPH_SCOPE_BOUNDARIES:
                return
            if tag == "p":
                del self.open_tags[index:]
                return

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._PARAGRAPH_ENDING_STARTS:
            self.close_paragraph()
        if tag not in self._VOID_ELEMENTS:
            self.open_tags.append(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        # A trailing slash self-closes foreign elements. HTML container tags
        # still open a container, and handle_starttag already skips void tags.
        if tag not in self._FOREIGN_ROOTS and self._FOREIGN_ROOTS.isdisjoint(self.open_tags):
            self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        if tag in self.open_tags:
            while self.open_tags.pop() != tag:
                pass


def _visible_lines(body: str) -> Iterator[str]:
    fence: str | None = None
    comment_open = False
    for line in body.splitlines():
        if fence is not None:
            closing = FENCE_CLOSE.match(line)
            if closing and closing[1][0] == fence[0] and len(closing[1]) >= len(fence):
                fence = None
            continue
        visible_parts: list[str] = []
        offset = 0
        while offset < len(line):
            if comment_open:
                end = line.find("-->", offset)
                if end < 0:
                    break
                comment_open = False
                offset = end + 3
            else:
                start = line.find("<!--", offset)
                if start < 0:
                    visible_parts.append(line[offset:])
                    break
                visible_parts.append(line[offset:start])
                comment_open = True
                offset = start + 4
        visible = "".join(visible_parts)
        opening = FENCE_OPEN.match(visible)
        if opening and (opening[1][0] == "~" or "`" not in opening[2]):
            fence = opening[1]
            continue
        yield visible


def visible_review_text(body: str) -> str:
    return "\n".join(_visible_lines(body))


def author_owned_review_title_matches(body: str, verdict: str | None) -> bool:
    """Use the same visible, literal conclusion at publication and readback."""
    expected = {
        "APPROVE": AUTHOR_OWNED_APPROVAL_FALLBACK_TITLE,
        "REQUEST_CHANGES": AUTHOR_OWNED_REQUEST_CHANGES_FALLBACK_TITLE,
    }.get(verdict or "")
    if expected is None or expected not in body:
        return False
    titles = {expected, f"**{expected}**", f"__{expected}__"}
    heading = re.compile(r"^ {0,3}#{1,6}[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$")
    lines = visible_markdown_lines(body)
    html = _ReviewHtmlContainers()
    inline_block: list[str] = []

    def flush_inline_block() -> None:
        for tag in visible_inline_html_containers("\n".join(inline_block)):
            html.feed(tag)
        inline_block.clear()

    for index, (depth, line, _, raw_html) in enumerate(lines):
        if raw_html or depth or not line.strip():
            flush_inline_block()
            if raw_html:
                html.feed(line + "\n")
            continue
        match = heading.fullmatch(line)
        candidate = bool(match and match[1] in titles)
        if not match and line.strip() in titles and re.match(r"^ {0,3}[^ \t]", line):
            # A bare title must occupy its own paragraph.
            previous = lines[index - 1][1] if index else ""
            following = lines[index + 1][1] if index + 1 < len(lines) else ""
            candidate = all(not neighbor.strip() or heading.fullmatch(neighbor) for neighbor in (previous, following))
        if match or candidate:
            flush_inline_block()
            # Markdown renders both ATX headings and standalone title
            # paragraphs with a start tag that ends an open HTML paragraph.
            html.close_paragraph()
            if candidate and not html.open_tags:
                return True
        inline_block.append(line)
        if match:
            flush_inline_block()
    return False


def review_agent_header(agent: object, role: object, head: str, reviewer: object) -> str:
    """Only copy public review aliases, never arbitrary Goal agent IDs."""
    if agent not in ("review-a", "review-b") or not role or not isinstance(reviewer, dict):
        return ""
    if not isinstance(role, str) or not _REVIEWER_ROLE_TOKEN.fullmatch(role):
        return ""
    if reviewer.get("actor_kind") == "human_operator":
        return ""
    source = reviewer.get("declaration_source") or "self_reported"
    fields = [
        "model_agent", reviewer.get("declared_model") or "MODEL",
        reviewer.get("declared_provider") or "PROVIDER", source,
    ]
    if source == "runtime_reported":
        fields.append(reviewer.get("declared_reasoning_effort") or "effort_unavailable")
    fields.append(f"role={role}")
    return "  \n".join((
        "Reviewer: " + " · ".join(map(str, fields)),
        "Reviewer-Role: review_agent", f"Review-Agent: {agent}", f"Head: {head}",
    ))


def reviewer_declaration_lines(body: str) -> list[str]:
    # Same visibility rule as the English verdict: a comment or fenced block
    # cannot carry the declaration a reader is meant to see.
    lines: list[str] = []
    for line in _visible_lines(body):
        match = re.match(r"(?i)^reviewer\s*:\s*(.+)$", line.strip().replace("**", ""))
        if match:
            lines.append(match.group(1).strip())
    return lines


def _reviewer_field(text: str) -> str:
    text = text.strip()
    if text.startswith("`") and text.endswith("`"):
        left = text.lstrip("`")
        right = text.rstrip("`")
        if len(left) == len(right):
            return left.rstrip("`").strip()
    elif len(text) > 2 and text[0] in "*_" and text[0] == text[-1]:
        return text[1:-1].strip()
    return text


_REVIEWER_ROLE_TOKEN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,79}$", re.IGNORECASE)


def _extract_reviewer_role_fields(fields: list[str]) -> tuple[list[str], str | None, bool]:
    remaining: list[str] = []
    roles: list[str] = []
    for field in fields:
        name, sep, text = field.partition("=")
        key = _reviewer_field(name).casefold()
        if sep and key in ("role", "review_role"):
            value = _reviewer_field(text)
            if not _REVIEWER_ROLE_TOKEN.fullmatch(value):
                return remaining, None, False
            roles.append(value)
        else:
            remaining.append(field)
    if len(roles) > 1:
        return remaining, None, False
    return remaining, (roles[0] if roles else None), True


def _keyed_reviewer_fields(fields: list[str]) -> dict[str, str] | None:
    values: dict[str, str] = {}
    for field in fields:
        name, sep, text = field.partition("=")
        key = _reviewer_field(name).casefold()
        if key == "declaration_source":
            key = "source"
        if key == "review_role":
            key = "role"
        if not sep or key not in ("model", "provider", "source", "reasoning_effort", "role") or key in values:
            return None
        value = _reviewer_field(text)
        if key == "role" and not _REVIEWER_ROLE_TOKEN.fullmatch(value):
            return None
        values[key] = value
    return values if all(values.get(key) for key in ("model", "provider", "source")) else None


def parse_model_reviewer_line(line: str) -> PublishedModelDeclaration | None:
    """Parse the fields after the visible Reviewer label, including historical forms."""
    # The historical compact form puts the source and optional effort in parentheses.
    pair, _, attribution = line.rpartition("(")
    basis = attribution[:-1].split(",") if pair and attribution.endswith(")") else []
    source_label = _reviewer_field(basis[0]).casefold() if basis else ""
    compact = source_label in REVIEWER_DECLARATION_SOURCES
    # Old self-reports could include this note without the typed source marker.
    legacy_self_report = len(basis) == 1 and source_label == "self-reported family"
    identity = pair.rstrip() if compact or legacy_self_report else line
    if ";" in identity:
        identity = identity.removesuffix(".")
    fields = [_reviewer_field(field) for field in re.split(r"[·|;]", identity)]
    has_model_actor = fields[0].casefold() == "model_agent"
    if has_model_actor:
        fields = fields[1:]
    elif not compact:
        return None

    source: str | None = None
    effort: str | None = None
    review_role: str | None = None
    explicit_effort = False
    if compact:
        fields, review_role, ok = _extract_reviewer_role_fields(fields)
        if not ok or len(fields) != 2 or len(basis) > 2:
            return None
        model, provider = fields
        source = basis[0]
        if len(basis) == 2:
            effort = basis[1]
            explicit_effort = True
    elif any("=" in field for field in fields[:2]):
        keyed = _keyed_reviewer_fields(fields)
        if keyed is None:
            return None
        model, provider, source = keyed["model"], keyed["provider"], keyed["source"]
        effort = keyed.get("reasoning_effort")
        review_role = keyed.get("role")
        explicit_effort = effort is not None
    else:
        fields, review_role, ok = _extract_reviewer_role_fields(fields)
        if not ok or not 2 <= len(fields) <= 4:
            return None
        if len(fields) == 3 and fields[0].casefold() in REVIEWER_DECLARATION_SOURCES:
            fields = fields[1:] + fields[:1]
        model, provider, *basis = fields
        source = basis[0] if basis else None
        if len(basis) == 2:
            name, sep, text = basis[1].partition("=")
            explicit_effort = bool(sep) and _reviewer_field(name).casefold() == "reasoning_effort"
            effort = text if explicit_effort else basis[1]

    if any(not re.fullmatch(r"[^·|;=`]+", field) or field.casefold() in REVIEWER_DECLARATION_SOURCES
           for field in (model, provider)):
        return None
    if source is not None:
        source = _reviewer_field(source).casefold()
        if source not in REVIEWER_DECLARATION_SOURCES:
            return None
    if effort is not None:
        effort = _reviewer_field(effort).casefold()
        if explicit_effort:
            if not re.fullmatch(r"[\w -]+", effort) or effort in REVIEWER_DECLARATION_SOURCES:
                return None
        elif effort not in (*REASONING_EFFORTS, "effort_unavailable"):
            return None
    return PublishedModelDeclaration(model, provider, source, effort, has_model_actor, review_role)


def normalized_review_prose(prose: str) -> str:
    """Compare visible wording while tolerating ordinary Markdown formatting."""
    prose = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", prose)
    prose = re.sub(r"[`*_]", "", prose)
    return "".join(prose.split())


def _prose_size(lines: list[str]) -> int:
    prose = "\n".join(dict.fromkeys(lines))
    prose = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", prose)
    prose = re.sub(r"https?://\S+|\b[0-9a-fA-F]{40,64}\b", "", prose)
    return sum(char.isalnum() for char in prose)


def _review_sections(body: str) -> tuple[dict[str, list[str]], list[str]]:
    sections: dict[str, list[str]] = {}
    current: str | None = None
    section_level = 0
    reasons: list[str] = []
    visible_lines = list(_visible_lines(body))
    for line in visible_lines:
        stripped = line.strip()
        heading = re.match(r"^(#{1,6})\s+(.+?)\s*#*\s*$", stripped)
        if heading:
            level, label = len(heading[1]), heading[2]
            canonical = next((section for section, title in REVIEW_SECTION_TITLES.items()
                              if label in (section, title)), None)
            if canonical is not None:
                if canonical in sections:
                    reasons.append(f"duplicate_section:{canonical}")
                sections.setdefault(canonical, [])
                current, section_level = canonical, level
            elif level <= section_level:
                current = None
            continue
        if english_review_verdict(line):
            continue
        if current and stripped:
            sections[current].append(stripped)
    return sections, reasons


def review_section_text(body: str, label: str) -> str:
    sections, _ = _review_sections(body)
    return "\n".join(sections.get(label, []))


def check_review_body(body: str, *, head_oid: str, behavior_bearing: bool) -> dict[str, Any]:
    floors = review_body_requirements(behavior_bearing=behavior_bearing)
    sections, reasons = _review_sections(body)
    visible_lines = list(_visible_lines(body))
    sizes = {label: _prose_size(lines) for label, lines in sections.items()}
    for label, floor in floors.items():
        if label not in sections:
            reasons.append(f"missing_section:{label}")
        elif sizes[label] < floor:
            reasons.append(f"section_too_short:{label}:{sizes[label]}<{floor}")
    exact_head_mentioned = bool(
        head_oid and head_oid.casefold() in "\n".join(visible_lines).casefold()
    )
    if not exact_head_mentioned:
        reasons.append("missing_exact_head")
    verdicts = _english_verdicts(body)
    verdict = verdicts[0] if len(verdicts) == 1 else None
    if len(verdicts) > 1:
        reasons.append("ambiguous_english_verdict")
    elif verdict is None:
        reasons.append("missing_english_verdict")
    return {"valid": not reasons, "invalid_reasons": reasons,
            "section_lengths": sizes, "minimum_prose_characters": floors,
            "verdict": verdict, "evidence_truth_verified": False,
            "head_binding": {
                "exact_head_mentioned": exact_head_mentioned,
                "source": "review_body_visible_text",
            }}
