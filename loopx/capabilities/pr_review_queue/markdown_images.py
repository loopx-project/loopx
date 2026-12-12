"""GFM-compatible extraction of visible rendered image references from Markdown text.

Supports inline Markdown images, full/collapsed/shortcut reference-style images
(CommonMark §4.7 & §6.4), and HTML ``<img>`` tags while ignoring HTML comments,
fenced code blocks, and inline code spans (including multi-backtick spans).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import re

FENCE_OPEN = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
FENCE_CLOSE = re.compile(r"^ {0,3}(`{3,}|~{3,})[ \t]*$")

_HTML_TAG_NAME_PATTERN = re.compile(r"[A-Za-z][A-Za-z0-9-]*")
_HTML_CLOSE_TAG_PATTERN = re.compile(r"</[A-Za-z][A-Za-z0-9-]*[ \t\r\n]*>")
_HTML_ATTR_NAME_PATTERN = re.compile(r"[A-Za-z_:][A-Za-z0-9_.:-]*")
_HTML_UNQUOTED_VALUE_PATTERN = re.compile(r"""[^\s"'=<>`]+""")
_AUTOLINK_PATTERN = re.compile(r"<[A-Za-z][A-Za-z0-9+.-]{1,31}:[^\s<>]*>")
_GFM_TABLE_DELIM_CELL_PATTERN = re.compile(r"^:?-{1,}:?$")
_HTML_BLOCK_TAGS = (
    "address|article|aside|base|basefont|blockquote|body|caption|center|col|colgroup"
    "|dd|details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|form|frame|frameset"
    "|h[1-6]|head|header|hr|html|iframe|legend|li|link|main|menu|menuitem|nav|noframes"
    "|ol|optgroup|option|p|param|picture|pre|script|search|section|style|summary"
    "|table|tbody|td|textarea|tfoot|th|thead|title|tr|track|ul|br"
)
_BLOCKQUOTE_STEP_PATTERN = re.compile(r"^ {0,3}>[ \t]?")
_ATX_HEADING_PATTERN = re.compile(r"^ {0,3}#{1,6}(?:[ \t]|$)")
_THEMATIC_BREAK_PATTERN = re.compile(
    r"^ {0,3}(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$",
)
_SETEXT_UNDERLINE_PATTERN = re.compile(r"^ {0,3}(?:=+|-+)[ \t]*$")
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
_LIST_ITEM_MARKER_PATTERN = re.compile(r"^( {0,3})((?:[-+*])|(\d{1,9})[.)])(?:([ \t]+)|$)")


def _is_html_type7_start(plain: str) -> bool:
    """CommonMark §4.6 Type 7: 0-3 spaces + complete single-line open/closing tag + optional spaces/tabs."""
    lead = len(plain) - len(plain.lstrip(" "))
    if lead > 3 or lead >= len(plain) or plain[lead] != "<":
        return False
    close_match = _HTML_CLOSE_TAG_PATTERN.match(plain, lead)
    if close_match is not None:
        return not plain[close_match.end() :].strip(" \t")
    parsed_tag = _parse_html_open_tag(plain, lead)
    if parsed_tag is None:
        return False
    tag_name, _, tag_end = parsed_tag
    if tag_name in _HTML_TYPE1_END_PATTERNS:
        return False
    return not plain[tag_end:].strip(" \t")


def _match_html_block_start(plain: str, *, in_paragraph: bool = False) -> tuple[bool, re.Pattern[str] | None, bool]:
    """Return ``(matched, end_pattern_or_none, suppresses_html_img)`` per CommonMark §4.6 Types 1–7."""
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
    if not in_paragraph and _is_html_type7_start(plain):
        return True, None, False
    return False, None, False


def _match_list_marker(line: str) -> tuple[int, str, bool] | None:
    """Match a CommonMark §5.2 list marker; return ``(indent_cols, after_marker, can_interrupt_para)``."""
    match = _LIST_ITEM_MARKER_PATTERN.match(line)
    if match is None:
        return None
    lead_spaces = len(match.group(1))
    marker = match.group(2)
    ordered_num = match.group(3)
    ws_after = match.group(4) or ""
    rest = line[match.end() :]
    base_width = lead_spaces + len(marker)
    if not rest.strip():
        return base_width + 1, "", False
    cols = base_width
    for ch in ws_after:
        cols += (4 - (cols % 4)) if ch == "\t" else 1
    ws_cols = cols - base_width
    can_interrupt = ordered_num is None or int(ordered_num) == 1
    if ws_cols >= 5:
        return base_width + 1, (" " * (ws_cols - 1)) + rest, can_interrupt
    return cols, rest, can_interrupt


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


@dataclass
class _ContainerFrame:
    kind: str
    indent: int = 0
    had_content: bool = True


def _match_open_containers(
    raw_line: str,
    stack: list[_ContainerFrame],
) -> tuple[int, str]:
    """Match open CommonMark §5 containers (blockquotes and list items) outermost-to-innermost."""
    rest = raw_line
    matched = 0
    for frame in stack:
        if frame.kind == "bq":
            match = _BLOCKQUOTE_STEP_PATTERN.match(rest)
            if match is None:
                break
            rest = rest[match.end() :]
            matched += 1
        else:
            if not rest.strip():
                if not frame.had_content:
                    break
                matched += 1
                rest = ""
                continue
            stripped, ok = _strip_list_indent(rest, frame.indent)
            if not ok:
                break
            frame.had_content = True
            rest = stripped
            matched += 1
    return matched, rest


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


def visible_markdown_lines(body: str) -> list[tuple[int, str, bool, bool]]:
    """Strip container prefixes, HTML comments, fenced code blocks, and CommonMark §4.6 HTML blocks.

    Uses a recursive CommonMark §5 container stack (arbitrary nesting of blockquotes and list items)
    and tracks all leaf blocks (fences and HTML Types 1–6) in one pass.

    Returns tuples of ``(container_depth, content_line, entered_new_container, raw_html_only)``.
    """
    entries: list[tuple[int, str, bool, bool]] = []
    stack: list[_ContainerFrame] = []
    # (fence_char, fence_len, leaf_depth)
    fence: tuple[str, int, int] | None = None
    # (end_pattern_or_none, leaf_depth, suppress_img)
    html_block: tuple[re.Pattern[str] | None, int, bool] | None = None
    comment_open = False
    in_paragraph = False
    for raw_line in body.splitlines():
        matched, rest = _match_open_containers(raw_line, stack)
        if html_block is not None:
            end_pat, leaf_depth, suppress_img = html_block
            if matched < leaf_depth:
                html_block = None
                in_paragraph = False
                stack = stack[:matched]
                entries.append((matched, "", False, False))
            else:
                if end_pat is None and not rest.strip():
                    html_block = None
                    in_paragraph = False
                    entries.append((matched, "", False, False))
                    continue
                closed_here = end_pat is not None and bool(end_pat.search(rest))
                emitted = ""
                if not suppress_img:
                    emitted, comment_open = _strip_html_comments_line(rest, comment_open)
                if closed_here:
                    html_block = None
                    in_paragraph = False
                entries.append((matched, emitted, False, True))
                continue
        if fence is not None:
            fence_char, fence_len, leaf_depth = fence
            if matched < leaf_depth:
                fence = None
                in_paragraph = False
                stack = stack[:matched]
                entries.append((matched, "", False, False))
            else:
                closing = FENCE_CLOSE.match(rest)
                if closing and closing[1][0] == fence_char and len(closing[1]) >= fence_len:
                    fence = None
                    in_paragraph = False
                    entries.append((matched, "", False, False))
                continue
        if not rest.strip():
            stack = stack[:matched]
            in_paragraph = False
            entries.append((len(stack), "", False, False))
            continue
        prev_stack_len = len(stack)
        stack = stack[:matched]
        entered_new_container = False
        if not comment_open:
            while True:
                if not in_paragraph and (rest.startswith("    ") or rest.startswith("\t")):
                    break
                bq_match = _BLOCKQUOTE_STEP_PATTERN.match(rest)
                if bq_match is not None:
                    stack.append(_ContainerFrame("bq"))
                    rest = rest[bq_match.end() :]
                    entered_new_container = True
                    in_paragraph = False
                    continue
                if _THEMATIC_BREAK_PATTERN.match(rest):
                    break
                list_match = _match_list_marker(rest)
                if list_match is not None:
                    indent_cols, after_marker, can_interrupt_para = list_match
                    if not in_paragraph or can_interrupt_para:
                        stack.append(_ContainerFrame("list", indent_cols, bool(after_marker.strip())))
                        rest = after_marker
                        entered_new_container = True
                        in_paragraph = False
                        continue
                break
        if not rest.strip():
            in_paragraph = False
            entries.append((len(stack), "", entered_new_container, False))
            continue
        if comment_open:
            # An unclosed block-level Type 2 HTML comment (`<!--` without `-->`) suppresses
            # subsequent rendered HTML in GitHub's sanitizer until a matching `-->` appears.
            visible_line, comment_open = _strip_html_comments_line(rest, comment_open)
            if not visible_line.strip():
                in_paragraph = False
                entries.append((len(stack), "", entered_new_container, False))
                continue
            rest = visible_line
        if not in_paragraph and (rest.startswith("    ") or rest.startswith("\t")):
            entries.append((len(stack), "", False, False))
            continue
        opening = FENCE_OPEN.match(rest)
        if opening and (opening[1][0] == "~" or "`" not in opening[2]):
            fence = (opening[1][0], len(opening[1]), len(stack))
            in_paragraph = False
            entries.append((len(stack), "", entered_new_container, False))
            continue
        matched_html, end_pat, suppress_img = _match_html_block_start(rest, in_paragraph=in_paragraph)
        if matched_html:
            closed_here = end_pat is not None and bool(end_pat.search(rest))
            emitted = ""
            if not suppress_img:
                emitted, comment_open = _strip_html_comments_line(rest, comment_open)
            if not closed_here:
                html_block = (end_pat, len(stack), suppress_img)
            in_paragraph = False
            entries.append((len(stack), emitted, entered_new_container, True))
            continue
        if _ATX_HEADING_PATTERN.match(rest) or _THEMATIC_BREAK_PATTERN.match(rest):
            in_paragraph = False
        elif (
            _SETEXT_UNDERLINE_PATTERN.match(rest)
            and in_paragraph
            and not entered_new_container
            and matched == prev_stack_len
        ):
            in_paragraph = False
        else:
            in_paragraph = True
        entries.append((len(stack), rest, entered_new_container, False))
    return entries


def _normalize_link_label(label: str) -> str:
    return re.sub(r"[ \t\r\n]+", " ", label.strip()).casefold()


def _find_code_span_end(text: str, open_pos: int) -> int | None:
    """Return index immediately after matching closing backtick run, or ``None`` if unmatched."""
    n = len(text)
    tick_end = open_pos
    while tick_end < n and text[tick_end] == "`":
        tick_end += 1
    tick_len = tick_end - open_pos
    j = tick_end
    while j < n:
        if text[j] == "`":
            run_end = j
            while run_end < n and text[run_end] == "`":
                run_end += 1
            if run_end - j == tick_len:
                return run_end
            j = run_end
            continue
        j += 1
    return None


def _parse_html_open_tag(text: str, start: int) -> tuple[str, str | None, int] | None:
    """Parse a CommonMark §6.6 HTML open tag starting at ``text[start] == '<'``.

    Returns ``(lower_tag_name, img_src_or_none, end_pos)`` or ``None`` if not a valid open tag.
    Handles ``>`` inside quoted attribute values without premature truncation.
    """
    n = len(text)
    if start + 1 >= n or text[start] != "<":
        return None
    name_match = _HTML_TAG_NAME_PATTERN.match(text, start + 1)
    if name_match is None:
        return None
    tag_name = name_match.group(0).lower()
    pos = name_match.end()
    src_url: str | None = None
    seen_src = False
    while pos < n:
        ws_start = pos
        while pos < n and text[pos] in " \t\r\n":
            pos += 1
        if pos >= n:
            return None
        if text[pos] == ">":
            return tag_name, src_url, pos + 1
        if text[pos : pos + 2] == "/>":
            return tag_name, src_url, pos + 2
        if pos == ws_start:
            return None
        attr_match = _HTML_ATTR_NAME_PATTERN.match(text, pos)
        if attr_match is None:
            return None
        attr_name = attr_match.group(0).lower()
        pos = attr_match.end()
        eq_pos = pos
        while eq_pos < n and text[eq_pos] in " \t\r\n":
            eq_pos += 1
        if eq_pos < n and text[eq_pos] == "=":
            pos = eq_pos + 1
            while pos < n and text[pos] in " \t\r\n":
                pos += 1
            if pos >= n:
                return None
            if text[pos] in ('"', "'"):
                quote = text[pos]
                close_quote = text.find(quote, pos + 1)
                if close_quote < 0:
                    return None
                val = text[pos + 1 : close_quote]
                pos = close_quote + 1
            else:
                val_match = _HTML_UNQUOTED_VALUE_PATTERN.match(text, pos)
                if val_match is None:
                    return None
                val = val_match.group(0)
                pos = val_match.end()
            if tag_name == "img" and attr_name == "src" and not seen_src:
                seen_src = True
                src_url = val.strip() or None
        elif tag_name == "img" and attr_name == "src" and not seen_src:
            # HTML5 uses the first `src` attribute even when boolean/empty; later duplicates are ignored.
            seen_src = True
            src_url = None
    return None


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
    visible_entries: list[tuple[int, str, bool, bool]],
    start_idx: int,
) -> tuple[str, str, int] | None:
    """Parse a CommonMark §4.7 link reference definition starting at ``visible_entries[start_idx]``."""
    stripped_block: list[str] = []
    start_depth = visible_entries[start_idx][0]
    idx = start_idx
    while idx < len(visible_entries):
        depth, plain, entered_new_container, raw_html_only = visible_entries[idx]
        if raw_html_only or not plain.strip():
            break
        if idx > start_idx and (entered_new_container or depth > start_depth):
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
    visible_entries: list[tuple[int, str, bool, bool]],
) -> tuple[dict[str, str], list[tuple[str, bool]]]:
    """Return ``(definitions, leaf_blocks)`` preserving real block/container boundaries.

    Each item in ``leaf_blocks`` is ``(block_text, is_raw_html)`` so inline parsing never
    bleeds across sibling list items, blockquotes, headings, or separate paragraphs.
    """
    definitions: dict[str, str] = {}
    blocks: list[tuple[str, bool]] = []
    md_buf: list[str] = []
    html_buf: list[str] = []

    def flush_md() -> None:
        if md_buf:
            blocks.append(("\n".join(md_buf), False))
            md_buf.clear()

    def flush_html() -> None:
        if html_buf:
            blocks.append(("\n".join(html_buf), True))
            html_buf.clear()

    in_paragraph = False
    prev_depth = 0
    i = 0
    while i < len(visible_entries):
        depth, plain, entered_new_container, raw_html_only = visible_entries[i]
        if raw_html_only:
            flush_md()
            if entered_new_container:
                flush_html()
            in_paragraph = False
            prev_depth = depth
            if plain:
                html_buf.append(plain)
            i += 1
            continue
        flush_html()
        if not plain.strip():
            flush_md()
            in_paragraph = False
            prev_depth = depth
            i += 1
            continue
        if entered_new_container:
            flush_md()
            in_paragraph = False
        if not in_paragraph:
            parsed = _try_parse_reference_definition(visible_entries, i)
            if parsed is not None:
                norm_label, dest, consumed = parsed
                definitions.setdefault(norm_label, dest)
                prev_depth = visible_entries[i + consumed - 1][0]
                i += consumed
                continue
        if _ATX_HEADING_PATTERN.match(plain):
            flush_md()
            blocks.append((plain, False))
            in_paragraph = False
            prev_depth = depth
            i += 1
            continue
        if _THEMATIC_BREAK_PATTERN.match(plain):
            flush_md()
            in_paragraph = False
            prev_depth = depth
            i += 1
            continue
        if _SETEXT_UNDERLINE_PATTERN.match(plain) and in_paragraph and not entered_new_container and depth == prev_depth:
            flush_md()
            in_paragraph = False
            prev_depth = depth
            i += 1
            continue
        md_buf.append(plain)
        in_paragraph = True
        prev_depth = depth
        i += 1
    flush_md()
    flush_html()
    return definitions, blocks


def _find_image_alt_end(text: str, open_bracket: int) -> int | None:
    """Find matching `]` for image alt text starting at `[` (respecting escapes and code spans)."""
    n = len(text)
    depth = 1
    i = open_bracket + 1
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "`":
            code_end = _find_code_span_end(text, i)
            if code_end is not None:
                i = code_end
                continue
            while i < n and text[i] == "`":
                i += 1
            continue
        if ch == "<":
            scanned = _scan_inline_angle(text, i)
            if scanned is not None:
                i = scanned[1]
                continue
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return None


def _scan_inline_angle(text: str, start: int) -> tuple[str | None, int] | None:
    """Scan CommonMark §6.5 autolinks and §6.6 inline raw HTML starting at ``text[start] == '<'``.

    Returns ``(img_src_or_none, end_pos)`` or ``None`` if ``<`` is literal text.
    """
    n = len(text)
    if start >= n or text[start] != "<":
        return None
    if text.startswith("<!--", start):
        comment_end = text.find("-->", start + 4)
        return (None, comment_end + 3) if comment_end >= 0 else None
    if text.startswith("<![CDATA[", start):
        cdata_end = text.find("]]>", start + 9)
        return (None, cdata_end + 3) if cdata_end >= 0 else None
    if text.startswith("<?", start):
        pi_end = text.find("?>", start + 2)
        return (None, pi_end + 2) if pi_end >= 0 else None
    if start + 2 < n and text[start + 1] == "!" and text[start + 2].isascii() and text[start + 2].isalpha():
        decl_end = text.find(">", start + 3)
        return (None, decl_end + 1) if decl_end >= 0 else None
    close_match = _HTML_CLOSE_TAG_PATTERN.match(text, start)
    if close_match is not None:
        return None, close_match.end()
    autolink_match = _AUTOLINK_PATTERN.match(text, start)
    if autolink_match is not None:
        return None, autolink_match.end()
    parsed_tag = _parse_html_open_tag(text, start)
    if parsed_tag is not None:
        tag_name, src_url, tag_end = parsed_tag
        return (src_url if tag_name == "img" else None), tag_end
    return None


def _parse_inline_link_tail(text: str, open_paren: int) -> tuple[str, int] | None:
    """Parse ``( [dest] [title] )`` starting at ``open_paren``; return ``(dest, end_pos)``."""
    n = len(text)
    if open_paren >= n or text[open_paren] != "(":
        return None
    pos = open_paren + 1
    while pos < n and text[pos] in " \t\n":
        pos += 1
    if pos < n and text[pos] == ")":
        return "", pos + 1
    parsed_dest = _parse_link_destination(text, pos)
    if parsed_dest is None:
        return None
    dest, pos = parsed_dest
    ws_start = pos
    while pos < n and text[pos] in " \t\n":
        pos += 1
    if pos > ws_start and pos < n and text[pos] in ('"', "'", "("):
        title_end = _parse_link_title(text, pos)
        if title_end is None:
            return None
        pos = title_end
        while pos < n and text[pos] in " \t\n":
            pos += 1
    if pos < n and text[pos] == ")":
        return dest, pos + 1
    return None


def _split_gfm_table_row(line: str) -> list[str]:
    """Split a GFM §4.10 table row on unescaped ``|`` and unescape ``\\|`` inside cells."""
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    # Strip a single unescaped trailing pipe.
    if stripped.endswith("|"):
        bs = 0
        k = len(stripped) - 2
        while k >= 0 and stripped[k] == "\\":
            bs += 1
            k -= 1
        if bs % 2 == 0:
            stripped = stripped[:-1]
    cells: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(stripped)
    while i < n:
        ch = stripped[i]
        if ch == "\\" and i + 1 < n and stripped[i + 1] == "|":
            buf.append("|")
            i += 2
            continue
        if ch == "|":
            cells.append("".join(buf).strip())
            buf.clear()
            i += 1
            continue
        buf.append(ch)
        i += 1
    cells.append("".join(buf).strip())
    return cells


def _gfm_table_delimiter_cols(line: str) -> int | None:
    """Return column count if ``line`` is a valid GFM §4.10 table delimiter row, else ``None``."""
    stripped = line.strip()
    if not stripped or "-" not in stripped:
        return None
    cells = _split_gfm_table_row(stripped)
    if not cells:
        return None
    if len(cells) == 1 and "|" not in stripped:
        return None
    if all(_GFM_TABLE_DELIM_CELL_PATTERN.match(cell) for cell in cells):
        return len(cells)
    return None


def _split_markdown_block_into_inline_segments(block_text: str) -> list[str]:
    """Split GFM tables inside a Markdown leaf block into per-cell inline segments."""
    lines = block_text.split("\n")
    if len(lines) < 2:
        return [block_text]
    segments: list[str] = []
    para_buf: list[str] = []
    i = 0
    while i < len(lines):
        if i + 1 < len(lines):
            delim_cols = _gfm_table_delimiter_cols(lines[i + 1])
            if delim_cols is not None:
                header_cells = _split_gfm_table_row(lines[i])
                if len(header_cells) == delim_cols and (delim_cols > 1 or "|" in lines[i]):
                    if para_buf:
                        segments.append("\n".join(para_buf))
                        para_buf.clear()
                    segments.extend(header_cells)
                    i += 2
                    while i < len(lines) and lines[i].strip():
                        row_cells = _split_gfm_table_row(lines[i])
                        # GFM §4.10: excess body cells beyond header column count are ignored.
                        segments.extend(row_cells[:delim_cols])
                        i += 1
                    continue
        para_buf.append(lines[i])
        i += 1
    if para_buf:
        segments.append("\n".join(para_buf))
    return segments


def _extract_raw_html_block_images(text: str) -> list[str]:
    """Extract rendered ``<img src=...>`` URLs from a raw HTML block in document order."""
    found: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        if text[i] == "<":
            if text.startswith("<!--", i):
                end = text.find("-->", i + 4)
                if end < 0:
                    break
                i = end + 3
                continue
            if text.startswith("<![CDATA[", i):
                end = text.find("]]>", i + 9)
                if end < 0:
                    break
                i = end + 3
                continue
            if text.startswith("<?", i):
                end = text.find("?>", i + 2)
                if end < 0:
                    break
                i = end + 2
                continue
            if i + 2 < n and text[i + 1] == "!" and text[i + 2].isascii() and text[i + 2].isalpha():
                end = text.find(">", i + 3)
                if end < 0:
                    break
                i = end + 1
                continue
            parsed_tag = _parse_html_open_tag(text, i)
            if parsed_tag is not None:
                tag_name, src_url, tag_end = parsed_tag
                if tag_name == "img" and src_url:
                    found.append(src_url)
                i = tag_end
                continue
        i += 1
    return found


def _contains_markdown_link(text: str, definitions: Mapping[str, str]) -> bool:
    """Return True if ``text`` contains a valid Markdown link (which invalidates an outer link per CommonMark §6.3)."""
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "`":
            code_end = _find_code_span_end(text, i)
            if code_end is not None:
                i = code_end
                continue
            while i < n and text[i] == "`":
                i += 1
            continue
        if ch == "<":
            scanned = _scan_inline_angle(text, i)
            if scanned is not None:
                i = scanned[1]
                continue
        if ch == "!" and i + 1 < n and text[i + 1] == "[":
            close_alt = _find_image_alt_end(text, i + 1)
            if close_alt is not None:
                alt_text = text[i + 2 : close_alt]
                after = close_alt + 1
                if after < n and text[after] == "(":
                    parsed_tail = _parse_inline_link_tail(text, after)
                    if parsed_tail is not None:
                        if _contains_markdown_link(alt_text, definitions):
                            return True
                        i = parsed_tail[1]
                        continue
                if after < n and text[after] == "[":
                    parsed_ref = _parse_link_label_bracket(text, after)
                    if parsed_ref is not None:
                        ref_label, ref_end = parsed_ref
                        lookup = _normalize_link_label(alt_text if not ref_label else ref_label)
                        if lookup and lookup in definitions:
                            if _contains_markdown_link(alt_text, definitions):
                                return True
                            i = ref_end
                            continue
                elif after >= n or text[after] != "[":
                    lookup = _normalize_link_label(alt_text)
                    if lookup and lookup in definitions:
                        if _contains_markdown_link(alt_text, definitions):
                            return True
                        i = after
                        continue
            i += 2
            continue
        if ch == "[":
            close_label = _find_image_alt_end(text, i)
            if close_label is not None:
                label_text = text[i + 1 : close_label]
                after = close_label + 1
                if after < n and text[after] == "(" and _parse_inline_link_tail(text, after) is not None:
                    return True
                if after < n and text[after] == "[":
                    parsed_ref = _parse_link_label_bracket(text, after)
                    if parsed_ref is not None:
                        ref_label, _ = parsed_ref
                        lookup = _normalize_link_label(label_text if not ref_label else ref_label)
                        if lookup and lookup in definitions:
                            return True
                elif after >= n or text[after] != "[":
                    lookup = _normalize_link_label(label_text)
                    if lookup and lookup in definitions:
                        return True
        i += 1
    return False


def _extract_inline_block_images(
    text: str, definitions: Mapping[str, str], *, html_containers: list[str] | None = None,
) -> list[str]:
    """Scan a single Markdown inline segment left-to-right per CommonMark §6 precedence."""
    found: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "`":
            code_end = _find_code_span_end(text, i)
            if code_end is not None:
                i = code_end
                continue
            while i < n and text[i] == "`":
                i += 1
            continue
        if ch == "<":
            scanned = _scan_inline_angle(text, i)
            if scanned is not None:
                img_src, angle_end = scanned
                if img_src:
                    found.append(img_src)
                if html_containers is not None:
                    tag = text[i:angle_end]
                    if tag.startswith("</") or _match_html_block_start(tag, in_paragraph=True)[0]:
                        html_containers.append(tag)
                i = angle_end
                continue
        if ch == "!" and i + 1 < n and text[i + 1] == "[":
            close_alt = _find_image_alt_end(text, i + 1)
            if close_alt is None:
                i += 2
                continue
            alt_text = text[i + 2 : close_alt]
            after = close_alt + 1
            if after < n and text[after] == "(":
                parsed_tail = _parse_inline_link_tail(text, after)
                if parsed_tail is not None:
                    dest, tail_end = parsed_tail
                    if dest:
                        found.append(dest)
                    i = tail_end
                    continue
            if after < n and text[after] == "[":
                parsed_ref = _parse_link_label_bracket(text, after)
                if parsed_ref is not None:
                    ref_label, ref_end = parsed_ref
                    lookup = _normalize_link_label(alt_text if not ref_label else ref_label)
                    if lookup and lookup in definitions:
                        ref_dest = definitions[lookup]
                        if ref_dest:
                            found.append(ref_dest)
                        i = ref_end
                        continue
            elif after >= n or text[after] != "[":
                lookup = _normalize_link_label(alt_text)
                if lookup and lookup in definitions:
                    ref_dest = definitions[lookup]
                    if ref_dest:
                        found.append(ref_dest)
                    i = after
                    continue
            i += 2
            continue
        if ch == "[":
            close_label = _find_image_alt_end(text, i)
            if close_label is not None:
                label_text = text[i + 1 : close_label]
                after = close_label + 1
                if after < n and text[after] == "(" and not _contains_markdown_link(label_text, definitions):
                    parsed_tail = _parse_inline_link_tail(text, after)
                    if parsed_tail is not None:
                        _, tail_end = parsed_tail
                        # CommonMark §6.3: scan only visible link content; skip destination and title.
                        found.extend(_extract_inline_block_images(
                            label_text, definitions, html_containers=html_containers))
                        i = tail_end
                        continue
                if after < n and text[after] == "[" and not _contains_markdown_link(label_text, definitions):
                    parsed_ref = _parse_link_label_bracket(text, after)
                    if parsed_ref is not None:
                        ref_label, ref_end = parsed_ref
                        lookup = _normalize_link_label(label_text if not ref_label else ref_label)
                        if lookup and lookup in definitions:
                            found.extend(_extract_inline_block_images(
                                label_text, definitions, html_containers=html_containers))
                            i = ref_end
                            continue
        i += 1
    return found


def visible_inline_html_containers(block: str) -> list[str]:
    """Read block HTML tags rendered inside Markdown prose in source order."""
    definitions, blocks = _extract_reference_definitions([(0, line, False, False) for line in block.splitlines()])
    containers: list[str] = []
    for text, _ in blocks:
        for segment in _split_markdown_block_into_inline_segments(text):
            _extract_inline_block_images(segment, definitions, html_containers=containers)
    return containers


def extract_markdown_image_refs(body: object) -> list[str]:
    """Extract visible rendered image URLs from a GFM Markdown document in document order."""
    text = body if isinstance(body, str) else str(body or "")
    if not text.strip():
        return []
    visible_entries = visible_markdown_lines(text)
    definitions, blocks = _extract_reference_definitions(visible_entries)
    refs: list[str] = []
    seen: set[str] = set()
    for block_text, is_raw_html in blocks:
        if is_raw_html:
            block_urls = _extract_raw_html_block_images(block_text)
        else:
            block_urls = []
            for segment in _split_markdown_block_into_inline_segments(block_text):
                block_urls.extend(_extract_inline_block_images(segment, definitions))
        for url in block_urls:
            if url not in seen:
                seen.add(url)
                refs.append(url)
    return refs
