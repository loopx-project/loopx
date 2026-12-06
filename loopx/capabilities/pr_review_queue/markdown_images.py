"""GFM-compatible extraction of visible rendered image references from Markdown text.

Supports inline Markdown images, full/collapsed/shortcut reference-style images
(CommonMark §4.7 & §6.4), and HTML ``<img>`` tags while ignoring HTML comments,
fenced code blocks, and inline code spans (including multi-backtick spans).
"""

from __future__ import annotations

from collections.abc import Mapping
import re

from .review_body import FENCE_CLOSE, FENCE_OPEN

_HTML_IMG_TAG_PATTERN = re.compile(r"<img\b[^>]*>", re.IGNORECASE | re.DOTALL)
_HTML_IMG_SRC_ATTR_PATTERN = re.compile(
    r"""\bsrc\s*=\s*(?:"([^"]+)"|'([^']+)'|([^\s"'=<>`]+))""",
    re.IGNORECASE,
)
_HTML_BLOCK_TAGS = (
    "address|article|aside|base|basefont|blockquote|body|caption|center|col|colgroup"
    "|dd|details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|form|frame|frameset"
    "|h[1-6]|head|header|hr|html|iframe|legend|li|link|main|menu|menuitem|nav|noframes"
    "|ol|optgroup|option|p|param|picture|pre|script|search|section|style|summary"
    "|table|tbody|td|textarea|tfoot|th|thead|title|tr|track|ul|br"
)
_BLOCKQUOTE_STEP_PATTERN = re.compile(r"^ {0,3}>[ \t]?")
_NON_PARAGRAPH_LINE_PATTERN = re.compile(
    r"^(?: {0,3}#{1,6}(?:[ \t]|$)"
    r"| {0,3}(?:=+|-+)[ \t]*$"
    r"| {0,3}(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$)",
)
_HTML_TYPE1_START_PATTERN = re.compile(r"^ {0,3}<(pre|script|style|textarea)(?:[\s>]|$)", re.IGNORECASE)
_HTML_TYPE1_END_PATTERNS = {
    "pre": re.compile(r"</pre>", re.IGNORECASE),
    "script": re.compile(r"</script>", re.IGNORECASE),
    "style": re.compile(r"</style>", re.IGNORECASE),
    "textarea": re.compile(r"</textarea>", re.IGNORECASE),
}
_HTML_TYPE2_START_PATTERN = re.compile(r"^ {0,3}<!--")
_HTML_TYPE2_END_PATTERN = re.compile(r"-->")
_HTML_TYPE3_START_PATTERN = re.compile(r"^ {0,3}<\?")
_HTML_TYPE3_END_PATTERN = re.compile(r"\?>")
_HTML_TYPE4_START_PATTERN = re.compile(r"^ {0,3}<![A-Za-z]")
_HTML_TYPE4_END_PATTERN = re.compile(r">")
_HTML_TYPE5_START_PATTERN = re.compile(r"^ {0,3}<!\[CDATA\[")
_HTML_TYPE5_END_PATTERN = re.compile(r"\]\]>")
_HTML_TYPE6_START_PATTERN = re.compile(
    rf"^ {{0,3}}</?(?:{_HTML_BLOCK_TAGS})(?:[\s/>]|$)",
    re.IGNORECASE,
)


def _match_html_block_start(plain: str) -> tuple[bool, re.Pattern[str] | None, bool]:
    """Return ``(matched, end_pattern_or_none, suppresses_html_img)`` per CommonMark §4.6 Types 1–6."""
    m1 = _HTML_TYPE1_START_PATTERN.match(plain)
    if m1 is not None:
        tag = m1.group(1).lower()
        return True, _HTML_TYPE1_END_PATTERNS[tag], tag != "pre"
    if _HTML_TYPE2_START_PATTERN.match(plain):
        return True, _HTML_TYPE2_END_PATTERN, False
    if _HTML_TYPE3_START_PATTERN.match(plain):
        return True, _HTML_TYPE3_END_PATTERN, True
    if _HTML_TYPE4_START_PATTERN.match(plain):
        return True, _HTML_TYPE4_END_PATTERN, True
    if _HTML_TYPE5_START_PATTERN.match(plain):
        return True, _HTML_TYPE5_END_PATTERN, True
    if _HTML_TYPE6_START_PATTERN.match(plain):
        return True, None, False
    return False, None, False
_LIST_ITEM_MARKER_PATTERN = re.compile(r"^( {0,3}(?:([-+*])|(\d{1,9})([.)]))(?:[ \t]+|$))")


def _split_blockquote(line: str) -> tuple[int, str]:
    depth = 0
    rest = line
    while True:
        match = _BLOCKQUOTE_STEP_PATTERN.match(rest)
        if match is None:
            return depth, rest
        depth += 1
        rest = rest[match.end() :]


def _strip_list_indent(text: str, indent: int) -> tuple[str, bool]:
    """Strip up to ``indent`` columns of leading spaces/tabs; return (rest, satisfied)."""
    cols = 0
    idx = 0
    while idx < len(text) and cols < indent:
        ch = text[idx]
        if ch == " ":
            cols += 1
            idx += 1
        elif ch == "\t":
            tab_width = 4 - (cols % 4)
            cols += tab_width
            idx += 1
            if cols > indent:
                return (" " * (cols - indent)) + text[idx:], True
        else:
            break
    if cols >= indent:
        return text[idx:], True
    return text, False


def _strip_html_comments_line(line: str, comment_open: bool) -> tuple[str, bool]:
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
    return "".join(visible_parts), comment_open


def _visible_lines_with_block_breaks(body: str) -> list[tuple[int, str, bool, bool, bool, bool]]:
    """Strip HTML comments, container-aware fenced code blocks, and CommonMark §4.6 HTML blocks.

    All leaf blocks (fences and HTML Types 1–6) are tracked in one container-aware pass so
    literal fence markers or comments inside HTML blocks never hijack block state.

    Returns tuples of ``(blockquote_depth, content_line, starts_list_item, list_interrupts_para, in_list_item, raw_html_only)``.
    """
    entries: list[tuple[int, str, bool, bool, bool, bool]] = []
    fence: tuple[str, int, int, int | None] | None = None
    # (end_pattern_or_none, html_bq_depth, html_list_indent, suppress_img)
    html_block: tuple[re.Pattern[str] | None, int, int | None, bool] | None = None
    comment_open = False
    active_list_indent: int | None = None
    active_list_bq: int = 0
    can_start_indented_code = True
    for raw_line in body.splitlines():
        bq_depth, after_bq = _split_blockquote(raw_line)
        if html_block is not None:
            end_pat, html_bq, html_list_indent, suppress_img = html_block
            if bq_depth != html_bq:
                # CommonMark §5.1: HTML blocks never lazily continue across blockquote depth changes.
                html_block = None
                if bq_depth < html_bq:
                    active_list_indent = None
                can_start_indented_code = True
                entries.append((bq_depth, "", False, False, False, False))
            else:
                candidate = after_bq
                if html_list_indent is not None:
                    stripped, ok = _strip_list_indent(candidate, html_list_indent)
                    if ok:
                        candidate = stripped
                    elif candidate.strip():
                        html_block = None
                        active_list_indent = None
                        can_start_indented_code = True
                        entries.append((bq_depth, "", False, False, False, False))
                if html_block is not None:
                    if end_pat is None and not candidate.strip():
                        # Type 6 HTML blocks end on a blank line; Types 1–5 span blank lines.
                        html_block = None
                        can_start_indented_code = True
                        entries.append((bq_depth, "", False, False, active_list_indent is not None, False))
                        continue
                    closed_here = end_pat is not None and bool(end_pat.search(candidate))
                    emitted = ""
                    if not suppress_img:
                        emitted, comment_open = _strip_html_comments_line(candidate, comment_open)
                    if closed_here:
                        html_block = None
                        can_start_indented_code = True
                    entries.append((bq_depth, emitted, False, False, active_list_indent is not None, True))
                    continue
        if fence is not None:
            fence_char, fence_len, fence_bq, fence_list_indent = fence
            if bq_depth < fence_bq:
                # Dropping out of the enclosing blockquote closes the fenced block per CommonMark §5.1.
                fence = None
                active_list_indent = None
                can_start_indented_code = True
                entries.append((bq_depth, "", False, False, False, False))
            else:
                candidate = after_bq
                if bq_depth == fence_bq and fence_list_indent is not None:
                    stripped, ok = _strip_list_indent(candidate, fence_list_indent)
                    if ok:
                        candidate = stripped
                    elif candidate.strip():
                        # Non-indented content exited the enclosing list item -> closes fence.
                        fence = None
                        active_list_indent = None
                        can_start_indented_code = True
                        entries.append((bq_depth, "", False, False, False, False))
                if fence is not None:
                    if bq_depth == fence_bq:
                        closing = FENCE_CLOSE.match(candidate)
                        if closing and closing[1][0] == fence_char and len(closing[1]) >= fence_len:
                            fence = None
                            can_start_indented_code = True
                            entries.append((bq_depth, "", False, False, active_list_indent is not None, False))
                            continue
                    continue
        if not after_bq.strip():
            can_start_indented_code = True
            entries.append(
                (bq_depth, "", False, False, active_list_indent is not None and bq_depth == active_list_bq, False)
            )
            continue
        if active_list_indent is not None and bq_depth != active_list_bq:
            active_list_indent = None
        starts_list_item = False
        list_interrupts_para = False
        candidate_line = after_bq
        if active_list_indent is not None:
            stripped, ok = _strip_list_indent(after_bq, active_list_indent)
            if ok:
                candidate_line = stripped
            else:
                active_list_indent = None
        if not comment_open and can_start_indented_code and active_list_indent is None and (
            candidate_line.startswith("    ") or candidate_line.startswith("\t")
        ):
            # Indented code block: ignore inner comments, fences, and Markdown syntax per CommonMark §4.4.
            entries.append((bq_depth, "", False, False, False, False))
            continue
        if not comment_open:
            list_match = _LIST_ITEM_MARKER_PATTERN.match(candidate_line)
            if list_match is not None:
                marker_width = len(list_match.group(1).expandtabs(4))
                after_marker = candidate_line[list_match.end() :]
                ordered_num = list_match.group(3)
                # CommonMark §5.2: only non-empty list items (and ordered lists starting at 1) interrupt a paragraph.
                list_interrupts_para = bool(after_marker.strip()) and (ordered_num is None or int(ordered_num) == 1)
                active_list_indent = (active_list_indent or 0) + marker_width
                active_list_bq = bq_depth
                starts_list_item = True
                candidate_line = after_marker
            opening = FENCE_OPEN.match(candidate_line)
            if opening and (opening[1][0] == "~" or "`" not in opening[2]):
                fence = (opening[1][0], len(opening[1]), bq_depth, active_list_indent)
                can_start_indented_code = True
                entries.append((bq_depth, "", False, False, active_list_indent is not None, False))
                continue
            matched_html, end_pat, suppress_img = _match_html_block_start(candidate_line)
            if matched_html:
                closed_here = end_pat is not None and bool(end_pat.search(candidate_line))
                emitted = ""
                if not suppress_img:
                    emitted, comment_open = _strip_html_comments_line(candidate_line, comment_open)
                if not closed_here:
                    html_block = (end_pat, bq_depth, active_list_indent, suppress_img)
                can_start_indented_code = True
                entries.append((bq_depth, emitted, False, False, active_list_indent is not None, True))
                continue
        visible_line, comment_open = _strip_html_comments_line(candidate_line, comment_open)
        if not visible_line.strip():
            can_start_indented_code = True
            entries.append((bq_depth, "", False, False, active_list_indent is not None, False))
            continue
        can_start_indented_code = bool(_NON_PARAGRAPH_LINE_PATTERN.match(visible_line))
        entries.append((bq_depth, visible_line, starts_list_item, list_interrupts_para, active_list_indent is not None, False))
    return entries


def _is_escaped(text: str, pos: int) -> bool:
    backslashes = 0
    idx = pos - 1
    while idx >= 0 and text[idx] == "\\":
        backslashes += 1
        idx -= 1
    return (backslashes % 2) == 1


def _normalize_link_label(label: str) -> str:
    return re.sub(r"[ \t\r\n]+", " ", label.strip()).casefold()


def _strip_inline_code_spans(text: str) -> str:
    """Replace CommonMark inline code spans (including multi-backtick spans) with whitespace."""
    out: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        if text[i] == "`" and not _is_escaped(text, i):
            tick_end = i
            while tick_end < n and text[tick_end] == "`":
                tick_end += 1
            tick_len = tick_end - i
            j = tick_end
            close_start = -1
            while j < n:
                if text[j] == "\n":
                    k = j + 1
                    while k < n and text[k] in " \t":
                        k += 1
                    if k < n and text[k] == "\n":
                        break
                if text[j] == "`":
                    run_end = j
                    while run_end < n and text[run_end] == "`":
                        run_end += 1
                    if run_end - j == tick_len:
                        close_start = j
                        break
                    j = run_end
                    continue
                j += 1
            if close_start >= 0:
                close_end = close_start + tick_len
                out.append("".join("\n" if ch == "\n" else " " for ch in text[i:close_end]))
                i = close_end
                continue
            out.append(text[i:tick_end])
            i = tick_end
            continue
        out.append(text[i])
        i += 1
    return "".join(out)


def _parse_link_destination(text: str, start: int) -> tuple[str, int] | None:
    n = len(text)
    if start >= n:
        return None
    if text[start] == "<":
        i = start + 1
        while i < n:
            ch = text[i]
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch in ("<", "\n", "\r"):
                return None
            if ch == ">":
                return text[start + 1 : i].strip(), i + 1
            i += 1
        return None
    i = start
    parens = 0
    while i < n:
        ch = text[i]
        if ord(ch) <= 0x20 or ord(ch) == 0x7F:
            break
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "(":
            parens += 1
        elif ch == ")":
            if parens == 0:
                break
            parens -= 1
        i += 1
    if i == start or parens != 0:
        return None
    return text[start:i].strip(), i


def _parse_link_title(text: str, start: int) -> int | None:
    if start >= len(text) or text[start] not in ('"', "'", "("):
        return None
    close_ch = ")" if text[start] == "(" else text[start]
    i = start + 1
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "\n":
            k = i + 1
            while k < n and text[k] in " \t":
                k += 1
            if k < n and text[k] == "\n":
                return None
        if ch == close_ch:
            return i + 1
        if close_ch == ")" and ch == "(":
            return None
        i += 1
    return None


def _parse_link_label_bracket(text: str, open_pos: int) -> tuple[str, int] | None:
    """Parse a CommonMark link label `[...]` (no unescaped inner `[` or `]`, max 999 chars)."""
    n = len(text)
    if open_pos >= n or text[open_pos] != "[":
        return None
    i = open_pos + 1
    limit = min(n, open_pos + 1001)
    while i < limit:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "[":
            return None
        if ch == "]":
            return text[open_pos + 1 : i], i + 1
        i += 1
    return None


def _try_parse_reference_definition(
    lines: list[str],
    bq_depths: list[int],
    start_idx: int,
) -> tuple[str, str, int] | None:
    """Parse a CommonMark §4.7 link reference definition starting at ``lines[start_idx]``."""
    stripped_block: list[str] = []
    start_bq = bq_depths[start_idx]
    idx = start_idx
    while idx < len(lines) and bq_depths[idx] <= start_bq:
        plain = lines[idx]
        if not plain.strip():
            break
        stripped_block.append(plain)
        idx += 1
    if not stripped_block:
        return None
    first = stripped_block[0]
    lead = len(first) - len(first.lstrip(" "))
    if lead > 3 or lead >= len(first) or first[lead] != "[":
        return None
    block = "\n".join(stripped_block)
    parsed_label = _parse_link_label_bracket(block, lead)
    if parsed_label is None:
        return None
    raw_label, pos = parsed_label
    norm_label = _normalize_link_label(raw_label)
    if not norm_label or pos >= len(block) or block[pos] != ":":
        return None
    pos += 1
    newlines = 0
    while pos < len(block) and block[pos] in " \t\n":
        if block[pos] == "\n":
            newlines += 1
            if newlines > 1:
                return None
        pos += 1
    parsed_dest = _parse_link_destination(block, pos)
    if parsed_dest is None:
        return None
    dest, dest_end = parsed_dest
    if not dest:
        return None
    line_end = block.find("\n", dest_end)
    if line_end < 0:
        line_end = len(block)
    same_line_rest = block[dest_end:line_end]
    if same_line_rest.strip():
        ws_end = dest_end
        while ws_end < line_end and block[ws_end] in " \t":
            ws_end += 1
        if ws_end == dest_end:
            return None
        title_end = _parse_link_title(block, ws_end)
        if title_end is None:
            return None
        after_title_eol = block.find("\n", title_end)
        if after_title_eol < 0:
            after_title_eol = len(block)
        if block[title_end:after_title_eol].strip():
            return None
        consumed_lines = block[:after_title_eol].count("\n") + 1
        return norm_label, dest, consumed_lines
    consumed_lines = block[:line_end].count("\n") + 1
    if line_end < len(block):
        next_pos = line_end + 1
        while next_pos < len(block) and block[next_pos] in " \t":
            next_pos += 1
        title_end = _parse_link_title(block, next_pos)
        if title_end is not None:
            after_title_eol = block.find("\n", title_end)
            if after_title_eol < 0:
                after_title_eol = len(block)
            if not block[title_end:after_title_eol].strip():
                consumed_lines = block[:after_title_eol].count("\n") + 1
    return norm_label, dest, consumed_lines


def _extract_reference_definitions(
    visible_entries: list[tuple[int, str, bool, bool, bool, bool]],
) -> tuple[dict[str, str], str, str]:
    """Return ``(definitions, markdown_text, html_block_text)`` per CommonMark §4.6/§4.7/§5."""
    definitions: dict[str, str] = {}
    md_lines: list[str] = []
    html_lines: list[str] = []
    plain_lines = [entry[1] for entry in visible_entries]
    bq_depths = [entry[0] for entry in visible_entries]
    in_paragraph = False
    prev_bq_depth = 0
    i = 0
    while i < len(visible_entries):
        bq_depth, plain, starts_list_item, list_interrupts_para, in_list_item, raw_html_only = visible_entries[i]
        if raw_html_only:
            in_paragraph = False
            prev_bq_depth = bq_depth
            md_lines.append("")
            html_lines.append(plain)
            i += 1
            continue
        if not plain.strip():
            in_paragraph = False
            prev_bq_depth = bq_depth
            md_lines.append("")
            html_lines.append("")
            i += 1
            continue
        if bq_depth > prev_bq_depth:
            in_paragraph = False
        if starts_list_item and (not in_paragraph or list_interrupts_para):
            in_paragraph = False
        is_indented_code = plain.startswith("    ") or plain.startswith("\t")
        if not in_paragraph and not in_list_item and is_indented_code:
            prev_bq_depth = bq_depth
            md_lines.append("")
            html_lines.append("")
            i += 1
            continue
        if not in_paragraph:
            parsed = _try_parse_reference_definition(plain_lines, bq_depths, i)
            if parsed is not None:
                norm_label, dest, consumed = parsed
                definitions.setdefault(norm_label, dest)
                prev_bq_depth = bq_depth
                for _ in range(consumed):
                    md_lines.append("")
                    html_lines.append("")
                i += consumed
                continue
        md_lines.append(plain)
        html_lines.append("")
        in_paragraph = not bool(_NON_PARAGRAPH_LINE_PATTERN.match(plain))
        prev_bq_depth = bq_depth
        i += 1
    return definitions, "\n".join(md_lines), "\n".join(html_lines)


def _find_image_alt_end(text: str, open_bracket: int) -> int | None:
    """Find matching `]` for image alt text starting at `[` (supporting nested brackets)."""
    n = len(text)
    depth = 1
    i = open_bracket + 1
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "\n":
            k = i + 1
            while k < n and text[k] in " \t":
                k += 1
            if k < n and text[k] == "\n":
                return None
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return None


def _extract_markdown_images(text: str, definitions: Mapping[str, str]) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    n = len(text)
    i = 0
    while i < n - 1:
        if text[i] == "!" and text[i + 1] == "[" and not _is_escaped(text, i):
            close_alt = _find_image_alt_end(text, i + 1)
            if close_alt is None:
                i += 2
                continue
            alt_text = text[i + 2 : close_alt]
            after = close_alt + 1
            if after < n and text[after] == "(":
                pos = after + 1
                while pos < n and text[pos] in " \t\n":
                    pos += 1
                parsed_dest = _parse_link_destination(text, pos)
                if parsed_dest is not None:
                    dest, pos = parsed_dest
                    ws_start = pos
                    while pos < n and text[pos] in " \t\n":
                        pos += 1
                    if pos > ws_start and pos < n and text[pos] in ('"', "'", "("):
                        title_end = _parse_link_title(text, pos)
                        if title_end is not None:
                            pos = title_end
                            while pos < n and text[pos] in " \t\n":
                                pos += 1
                    if pos < n and text[pos] == ")":
                        if dest:
                            found.append((i, dest))
                        i = pos + 1
                        continue
            if after < n and text[after] == "[":
                parsed_ref = _parse_link_label_bracket(text, after)
                if parsed_ref is not None:
                    ref_label, ref_end = parsed_ref
                    lookup = _normalize_link_label(alt_text if not ref_label else ref_label)
                    if lookup and lookup in definitions:
                        found.append((i, definitions[lookup]))
                        i = ref_end
                        continue
            elif after >= n or text[after] != "[":
                lookup = _normalize_link_label(alt_text)
                if lookup and lookup in definitions:
                    found.append((i, definitions[lookup]))
                    i = after
                    continue
            i += 2
            continue
        i += 1
    return found


def extract_markdown_image_refs(body: object) -> list[str]:
    """Extract visible rendered image URLs from a GFM Markdown document in document order."""
    text = body if isinstance(body, str) else str(body or "")
    if not text.strip():
        return []
    visible_entries = _visible_lines_with_block_breaks(text)
    definitions, md_text, html_block_text = _extract_reference_definitions(visible_entries)
    unquoted_md = _strip_inline_code_spans(md_text)
    # Recombine unquoted Markdown lines with raw HTML-block lines (where backticks are literal HTML)
    # so HTML <img> tags are found in exact document order across both regions.
    combined_for_html = "\n".join(
        html_line if html_line else md_line
        for md_line, html_line in zip(unquoted_md.split("\n"), html_block_text.split("\n"), strict=True)
    )
    located: list[tuple[int, str]] = _extract_markdown_images(unquoted_md, definitions)
    for tag_match in _HTML_IMG_TAG_PATTERN.finditer(combined_for_html):
        src_match = _HTML_IMG_SRC_ATTR_PATTERN.search(tag_match.group(0))
        if src_match is None:
            continue
        url = (src_match.group(1) or src_match.group(2) or src_match.group(3) or "").strip()
        if url:
            located.append((tag_match.start(), url))
    located.sort(key=lambda item: item[0])
    refs: list[str] = []
    seen: set[str] = set()
    for _, url in located:
        if url not in seen:
            seen.add(url)
            refs.append(url)
    return refs
