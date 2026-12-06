"""Check instruction delivery, combined budgets, anchor integrity, and obligation retention."""

from __future__ import annotations

import re
import string
import subprocess
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[1]
INSTRUCTIONS = ROOT / "AGENTS.md"
INSTRUCTION_FILENAMES = ("AGENTS.override.md", "AGENTS.md")
# Codex defaults to 32 KiB across discovered instruction files; Antigravity caps
# individual rule files at 24,000 bytes (24 KB). Combined chains reserve 4 KiB
# inside Codex's 32 KiB budget for host/user-level instructions.
DEFAULT_PROJECT_DOC_MAX_BYTES = 32 * 1024
ANTIGRAVITY_RULE_FILE_MAX_BYTES = 24_000
HOST_GLOBAL_INSTRUCTION_HEADROOM_BYTES = 4 * 1024
IGNORED_SCAN_PARTS = frozenset({".git", "node_modules", ".venv", ".pytest_cache", "__pycache__"})

# CommonMark §2.4 allows backslash escapes only before ASCII punctuation (never
# letters), so any link resolving to AGENTS.md must contain "agents.md",
# "agents\.md", a percent-encoded char of "agents.md", or a tracked symlink name.
_AGENTS_PREFILTER_TOKENS = (
    "agents.md", "agents\\.md",
    "%41", "%61", "%47", "%67", "%45", "%65", "%4e", "%6e",
    "%54", "%74", "%53", "%73", "%2e", "%4d", "%6d", "%44", "%64",
)
_BLOCKQUOTE_RE = re.compile(r"^(?:[ ]{0,3}>[ ]?)+")
_LIST_ITEM_RE = re.compile(r"^([ ]{0,3}(?:[-+*]|\d{1,9}[.)])[ \t]+)")
_FENCE_OPEN_RE = re.compile(r"^(`{3,}|~{3,})(.*)$")
_REF_DEF_RE = re.compile(
    r'^[ ]{0,3}\[([^\]\n]+)\]:[ \t]*(?:\n[ \t]*)?(?:<([^>\n]+)>|([^\s<>]+))'
    r'(?:[ \t]+(?:"[^"\n]*"|\'[^\'\n]*\'|\([^)\n]*\)))?[ \t]*$',
    re.MULTILINE,
)
_INLINE_TAIL_RE = re.compile(
    r'[ \t\r\n]*(?:(?<=[ \t\r\n])(?:"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|\((?:\\.|[^()\\])*\))[ \t\r\n]*)?\)'
)
_ASCII_PUNCT = frozenset(string.punctuation)


def _strip_markdown_code_blocks(text: str) -> str:
    """Strip CommonMark fenced and 4-space indented code blocks."""
    kept: list[str] = []
    open_fence: tuple[str, int, int] | None = None
    in_indented, prev_blank = False, True
    list_indent: int | None = None

    for raw_line in text.splitlines():
        line = _BLOCKQUOTE_RE.sub("", raw_line)
        if not line.strip():
            prev_blank = True
            if open_fence is None:
                kept.append("")
            continue
        expanded = line.expandtabs(4)
        rest = expanded.lstrip(" ")
        indent = len(expanded) - len(rest)

        if open_fence is not None:
            f_char, f_len, base = open_fence
            stripped = rest.rstrip(" ")
            if indent < base + 4 and len(stripped) >= f_len and stripped == f_char * len(stripped):
                open_fence, prev_blank = None, False
            continue

        base = list_indent or 0
        if in_indented:
            if indent >= base + 4:
                continue
            in_indented = False
        if prev_blank and indent >= base + 4:
            in_indented = True
            continue
        if list_indent is not None and indent < list_indent:
            list_indent, base = None, 0
        if match := _LIST_ITEM_RE.match(line):
            list_indent = base = len(match.group(1).expandtabs(4))
        if (
            indent < base + 4
            and (fm := _FENCE_OPEN_RE.match(rest))
            and not (fm.group(1)[0] == "`" and "`" in fm.group(2))
        ):
            open_fence, prev_blank = (fm.group(1)[0], len(fm.group(1)), base), False
            continue

        prev_blank = False
        kept.append(line)
    return "\n".join(kept)


def _strip_inline_code_spans(text: str) -> str:
    """Strip CommonMark inline code spans per paragraph, ignoring escaped opening backticks."""
    if "`" not in text:
        return text
    chunks = re.split(r"(\n[ \t]*\n)", text)
    for idx in range(0, len(chunks), 2):
        para = chunks[idx]
        if "`" not in para:
            continue
        out: list[str] = []
        i, n = 0, len(para)
        while (pos := para.find("`", i)) != -1:
            out.append(para[i:pos])
            bs = len(para[:pos]) - len(para[:pos].rstrip("\\"))
            if bs % 2 == 1:
                out.append("`")
                i = pos + 1
                continue
            j = pos
            while j < n and para[j] == "`":
                j += 1
            ticks = j - pos
            needle, search, closed = "`" * ticks, j, False
            while (end := para.find(needle, search)) != -1:
                after = end + ticks
                if (end == 0 or para[end - 1] != "`") and (after == n or para[after] != "`"):
                    span = para[pos:after]
                    out.append("\n" * span.count("\n") if "\n" in span else " " * len(span))
                    i, closed = after, True
                    break
                search = end + 1
            if not closed:
                out.append(para[pos:j])
                i = j
        out.append(para[i:])
        chunks[idx] = "".join(out)
    return "".join(chunks)


def _normalize_ref_label(label: str) -> str:
    return re.sub(r"\s+", " ", label.strip()).casefold()


def _parse_inline_destination(body: str, start: int) -> tuple[str | None, int]:
    """Parse a CommonMark inline link destination starting right after `](`."""
    n, i = len(body), start
    while i < n and body[i] in " \t":
        i += 1
    if i < n and body[i] == "\n":
        i += 1
        while i < n and body[i] in " \t":
            i += 1
    if i >= n:
        return None, start

    chars: list[str] = []
    if body[i] == "<":
        i += 1
        while i < n and body[i] not in ">\n":
            if body[i] == "\\" and i + 1 < n:
                chars.append(body[i + 1])
                i += 2
            else:
                chars.append(body[i])
                i += 1
        if i >= n or body[i] != ">":
            return None, start
        i += 1
    else:
        depth = 0
        while i < n and body[i] not in " \t\r\n":
            ch = body[i]
            if ch == "\\" and i + 1 < n and body[i + 1] in _ASCII_PUNCT:
                chars.append(body[i + 1])
                i += 2
                continue
            if ch == "(":
                depth += 1
            elif ch == ")":
                if depth == 0:
                    break
                depth -= 1
            chars.append(ch)
            i += 1
        if not chars or depth != 0:
            return None, start

    tail = _INLINE_TAIL_RE.match(body, i)
    return ("".join(chars), tail.end()) if tail else (None, start)


def _extract_markdown_link_targets(text: str) -> list[str]:
    body = _strip_inline_code_spans(_strip_markdown_code_blocks(text))
    ref_defs: dict[str, str] = {}
    for match in _REF_DEF_RE.finditer(body):
        label = _normalize_ref_label(match.group(1))
        dest = match.group(2) if match.group(2) is not None else match.group(3)
        if label and dest and label not in ref_defs:
            ref_defs[label] = dest
    clean = _REF_DEF_RE.sub("", body)

    targets: list[str] = []
    i = 0
    while (pos := clean.find("](", i)) != -1:
        if pos > 0 and clean[pos - 1] == "\\":
            i = pos + 2
            continue
        dest, end = _parse_inline_destination(clean, pos + 2)
        if dest is not None:
            targets.append(dest)
            i = end
        else:
            i = pos + 2

    if ref_defs:
        used: list[tuple[int, int]] = []
        for match in re.finditer(r"\[([^\[\]\n]+)\]\[([^\[\]\n]*)\]", clean):
            label = _normalize_ref_label(match.group(2) or match.group(1))
            if label in ref_defs:
                targets.append(ref_defs[label])
                used.append(match.span())
        for match in re.finditer(r"\[([^\[\]\n]+)\](?![(\[:])", clean):
            s_pos, e_pos = match.span()
            if not any(s <= s_pos and e_pos <= e for s, e in used):
                label = _normalize_ref_label(match.group(1))
                if label in ref_defs:
                    targets.append(ref_defs[label])
    return targets


def _heading_anchors(path: Path) -> set[str]:
    anchors: set[str] = set()
    counts: dict[str, int] = {}
    for line in _strip_markdown_code_blocks(path.read_text(encoding="utf-8")).splitlines():
        if match := re.match(r"^#{1,6}\s+(.+?)\s*#*\s*$", line):
            raw = re.sub(r"!?\[([^\]]+)\]\([^)]*\)", r"\1", match[1])
            heading = re.sub(r"[^\w\- ]", "", raw.lower()).replace(" ", "-")
            suffix = counts.get(heading, 0)
            counts[heading] = suffix + 1
            anchors.add(f"{heading}-{suffix}" if suffix else heading)
    return anchors


def _local_links(path: Path, *, root: Path = ROOT, anchors_only: bool = False) -> list[tuple[Path, str]]:
    links: list[tuple[Path, str]] = []
    parent_res, path_res, root_res = path.parent.resolve(), path.resolve(), root.resolve()
    for target in _extract_markdown_link_targets(path.read_text(encoding="utf-8")):
        if anchors_only and "#" not in target:
            continue
        parts = urlsplit(target)
        if parts.scheme or parts.netloc:
            continue
        fragment = unquote(parts.fragment)
        if anchors_only and not fragment:
            continue
        if not parts.path:
            resolved = path_res
        elif parts.path.startswith("/"):
            resolved = (root_res / unquote(parts.path.lstrip("/"))).resolve()
        else:
            resolved = (parent_res / unquote(parts.path)).resolve()
        links.append((resolved, fragment))
    return links


def _tracked_files(*patterns: str, root: Path = ROOT) -> list[Path]:
    if (root / ".git").exists():
        res = subprocess.run(["git", "ls-files", "-z", "--", *patterns], cwd=root, capture_output=True, check=False)
        if res.returncode == 0:
            # Preserve checkout paths (do not .resolve()) so symlinks keep their discovery location.
            paths = [root / raw.decode("utf-8", errors="surrogateescape") for raw in res.stdout.split(b"\0") if raw]
            return sorted(p for p in paths if p.is_file() or p.is_symlink())
    return sorted(
        {
            p
            for pat in patterns
            for p in root.rglob(Path(pat).name)
            if (p.is_file() or p.is_symlink()) and not any(part in IGNORED_SCAN_PARTS for part in p.parts)
        }
    )


def _tracked_instruction_files(root: Path = ROOT) -> list[Path]:
    patterns = [pat for name in INSTRUCTION_FILENAMES for pat in (name, f"**/{name}")]
    return sorted({p for p in _tracked_files(*patterns, root=root) if p.name in INSTRUCTION_FILENAMES})


def _agents_discovery_chain(leaf: Path, *, tracked_set: set[Path], root: Path = ROOT) -> list[Path]:
    chain: list[Path] = []
    current = leaf.parent
    while True:
        for name in INSTRUCTION_FILENAMES:
            cand = current / name
            if cand in tracked_set and cand.is_file() and (name == "AGENTS.md" or cand.stat().st_size > 0):
                chain.append(cand)
                break
        if current == root or current.parent == current:
            break
        current = current.parent
    chain.reverse()
    return chain


def _check_instruction_budgets(root: Path = ROOT) -> list[str]:
    instruction_files = _tracked_instruction_files(root=root)
    if not instruction_files:
        return ["No tracked AGENTS.md or AGENTS.override.md files found."]
    tracked_set, errors = set(instruction_files), []

    for file_path in instruction_files:
        rel = file_path.relative_to(root)
        if not file_path.is_file():
            errors.append(f"{rel} is a broken symlink or unreadable instruction file.")
            continue
        size = len(file_path.read_bytes())
        for host_name, limit in (
            ("Antigravity per-file rule cap", ANTIGRAVITY_RULE_FILE_MAX_BYTES),
            ("Codex default project_doc_max_bytes", DEFAULT_PROJECT_DOC_MAX_BYTES),
        ):
            if size > limit:
                errors.append(
                    f"{rel} loses {size - limit} bytes at the {host_name} ({limit} bytes) boundary; "
                    "route applicable detail to its existing owner."
                )

    combined_limit = DEFAULT_PROJECT_DOC_MAX_BYTES - HOST_GLOBAL_INSTRUCTION_HEADROOM_BYTES
    seen_chains: set[tuple[Path, ...]] = set()
    for file_path in instruction_files:
        if not file_path.is_file():
            continue
        chain = tuple(_agents_discovery_chain(file_path, tracked_set=tracked_set, root=root))
        if not chain or chain in seen_chains:
            continue
        seen_chains.add(chain)
        chain_bytes = sum(item.stat().st_size for item in chain)
        if chain_bytes > combined_limit:
            names = " + ".join(str(item.relative_to(root)) for item in chain)
            errors.append(
                f"Combined instruction chain ({names}) uses {chain_bytes} bytes, exceeding "
                f"{combined_limit} bytes ({DEFAULT_PROJECT_DOC_MAX_BYTES} minus "
                f"{HOST_GLOBAL_INSTRUCTION_HEADROOM_BYTES} host headroom)."
            )
    return errors


def _candidate_markdown_files_for_root_links(root: Path) -> list[Path]:
    root_resolved = (root / "AGENTS.md").resolve()
    extra_tokens: list[str] = []
    symlink_mds: list[Path] = []
    if (root / ".git").exists():
        ls = subprocess.run(["git", "ls-files", "-s", "-z"], cwd=root, capture_output=True, check=False)
        if ls.returncode == 0:
            for entry in ls.stdout.split(b"\0"):
                if entry.startswith(b"120000 ") and b"\t" in entry:
                    p = root / entry.split(b"\t", 1)[1].decode("utf-8", errors="surrogateescape")
                    if p.suffix.lower() == ".md" and p.is_file():
                        symlink_mds.append(p)
                    if p.is_file() and p.resolve() == root_resolved:
                        extra_tokens.append(p.name)

        grep_cmd = ["git", "grep", "-z", "-l", "-i", "-F"]
        for tok in (*_AGENTS_PREFILTER_TOKENS, *extra_tokens):
            grep_cmd.extend(["-e", tok])
        grep_cmd.extend(["--", "*.md"])
        res = subprocess.run(grep_cmd, cwd=root, capture_output=True, check=False)
        if res.returncode in (0, 1):
            hits = {root / raw.decode("utf-8", errors="surrogateescape") for raw in res.stdout.split(b"\0") if raw}
            return sorted(p for p in (hits | set(symlink_mds)) if p.is_file())

    byte_tokens = tuple(t.encode("ascii") for t in _AGENTS_PREFILTER_TOKENS)
    return [
        p
        for p in _tracked_files("*.md", root=root)
        if p.is_file() and any(tok in p.read_bytes().lower() for tok in byte_tokens)
    ]


def _find_broken_inbound_anchors(root: Path = ROOT) -> list[str]:
    instructions = root / "AGENTS.md"
    root_resolved, root_anchors = instructions.resolve(), _heading_anchors(instructions)
    broken: list[str] = []
    for md_path in _candidate_markdown_files_for_root_links(root):
        if md_path.resolve() == root_resolved:
            continue
        for target, anchor in _local_links(md_path, root=root, anchors_only=True):
            if target == root_resolved and anchor not in root_anchors:
                broken.append(f"{md_path.relative_to(root)} -> AGENTS.md#{anchor}")
    return broken


def _markdown_h2_sections(text: str) -> dict[str, str]:
    sections: dict[str, list[str]] = {"": []}
    current = ""
    for line in _strip_markdown_code_blocks(text).splitlines():
        if match := re.match(r"^##\s+(.+?)\s*#*\s*$", line):
            current = match.group(1).strip()
            sections.setdefault(current, [])
            continue
        sections[current].append(line)
    return {heading: "\n".join(lines) for heading, lines in sections.items()}


def _missing_always_on_obligations(text: str) -> list[str]:
    sections = _markdown_h2_sections(text)
    invariants = sections.get("Precedence & Always-On Invariants", "")
    if not invariants:
        return ["section: Precedence & Always-On Invariants"]

    checks = {
        "precedence order": lambda s: "Precedence:" in s,
        "clean git worktree rule": lambda s: "git worktree" in s and "`codex/`" in s,
        "DCO sign-off": lambda s: "git commit -s" in s and "Signed-off-by" in s,
        "pre-staging scan and raw logs boundary": lambda s: (
            bool(re.search(r"\bclassify\b", s, re.IGNORECASE))
            and bool(re.search(r"\bscan\b", s, re.IGNORECASE))
            and len(re.findall(r"\braw logs\b", s, re.IGNORECASE)) >= 2
            and "`.local/`" in s
        ),
        "ban on git add .": lambda s: bool(re.search(r"\bnever\b[^.\n]*git add \.", s, re.IGNORECASE)),
        "local-first CI policy": lambda s: (
            "wait_for_ci=false" in s and bool(re.search(r"never wait on or poll remote ci", s, re.IGNORECASE))
        ),
        "protected-surface merge authority": lambda s: (
            bool(re.search(r"protected surfaces", s, re.IGNORECASE))
            and bool(re.search(r"explicit maintainer merge\s+authorization", s, re.IGNORECASE))
        ),
        "TypeScript-first single authority": lambda s: "TypeScript" in s and "parallel Python decision owner" in s,
        "source-checkout Python": lambda s: "uv run --extra test" in s and "sys.executable" in s,
        "complete right-sized delivery": lambda s: "Complete, right-sized delivery" in s and "readback" in s,
        "multi-agent and companion surfaces": lambda s: all(tok in s for tok in ("frontend", "Lark", "CLI")),
        "self-repair route": lambda s: "skills/loopx-self-repair/SKILL.md" in s,
    }
    missing = [label for label, pred in checks.items() if not pred(invariants)]

    routing_lines = sections.get("Task-Triggered Owner Routing", "").splitlines()
    if not any("PR_BASE_REF:?" in r for r in routing_lines if "scripts/check_rfc_bilingual.py" in r):
        missing.append("verified base-ref guard for bilingual RFC gate")
    if not any(
        all(t in r.lower() for t in ("unless", "local-only", "dry-run", "private", "security-sensitive"))
        for r in routing_lines
        if "skills/loopx-pr-review/SKILL.md" in r
    ):
        missing.append("review publication exemptions (local-only/dry-run/private/security-sensitive)")
    if not any(
        "caller-facing capabilities" in r.split("|")[1].lower()
        for r in routing_lines
        if "docs/development/frontend-delivery.md#" in r and len(r.split("|")) > 2
    ):
        missing.append("caller-facing capabilities trigger in frontend delivery row")
    if not any(
        "fixture" in r.split("|")[1].lower()
        for r in routing_lines
        if "docs/development/README.md#scope-fit-review" in r and len(r.split("|")) > 2
    ):
        missing.append("fixture trigger in scope-fit routing row")
    if "--check-merge-readiness" not in sections.get("Pinned Root Contracts", ""):
        missing.append("merge readiness check")
    return missing


def test_root_instructions_fit_default_project_doc_loading() -> None:
    assert INSTRUCTIONS in _tracked_instruction_files()
    errors = _check_instruction_budgets(ROOT)
    assert not errors, "\n".join(errors)


def test_root_instruction_routes_resolve_to_existing_files_and_sections() -> None:
    links = _local_links(INSTRUCTIONS)
    assert links, "Root instructions need reachable task-specific procedures."
    seen: set[tuple[Path, str]] = set()
    duplicates: list[str] = []
    for target, anchor in links:
        assert target.is_relative_to(ROOT), f"Instruction route escapes repository: {target}"
        rel = target.relative_to(ROOT)
        assert target.is_file(), f"Missing instruction route: {rel}"
        if anchor:
            assert anchor in _heading_anchors(target), f"Missing instruction section: {rel}#{anchor}"
        if (target, anchor) in seen:
            duplicates.append(f"{rel}#{anchor}" if anchor else str(rel))
        seen.add((target, anchor))
    assert not duplicates, f"Duplicate routes in AGENTS.md bloat startup context: {duplicates}"


@pytest.mark.parametrize(
    "consumer",
    [
        ".github/GOVERNANCE.md",
        "loopx/capabilities/pr_review_queue/README.md",
        "docs/development/design.md",
        "docs/development/frontend-delivery.md",
    ],
)
def test_existing_consumers_can_follow_root_instruction_anchors(consumer: str) -> None:
    anchors = [anchor for target, anchor in _local_links(ROOT / consumer) if target == INSTRUCTIONS.resolve()]
    assert anchors, f"{consumer} must retain its repository-policy route."
    root_anchors = _heading_anchors(INSTRUCTIONS)
    for anchor in anchors:
        assert anchor in root_anchors, f"Broken root-policy anchor: {anchor}"


def test_pinned_external_html_blog_anchor_resolves() -> None:
    assert "bounded-future-facing-refactoring" in _heading_anchors(INSTRUCTIONS)
    for blog_rel in (
        "apps/presentation/site/public/blog/semantic-software-development/index.html",
        "apps/presentation/site/public/blog/zh/semantic-software-development/index.html",
    ):
        blog_path = ROOT / blog_rel
        if blog_path.is_file():
            assert "AGENTS.md#bounded-future-facing-refactoring" in blog_path.read_text(encoding="utf-8")


def test_all_repository_markdown_inbound_links_to_root_instructions_resolve() -> None:
    broken = _find_broken_inbound_anchors(ROOT)
    assert not broken, f"Broken inbound AGENTS.md anchors across repository: {broken}"


def test_root_instructions_retain_always_on_obligations() -> None:
    missing = _missing_always_on_obligations(INSTRUCTIONS.read_text(encoding="utf-8"))
    assert not missing, f"AGENTS.md dropped required always-on obligations: {missing}"


def test_claude_imports_one_shared_policy_without_eager_detail_imports() -> None:
    assert (ROOT / "CLAUDE.md").read_text(encoding="utf-8").strip() == "@AGENTS.md"
    assert not re.search(r"^\s*@\S+", INSTRUCTIONS.read_text(encoding="utf-8"), re.MULTILINE)


def test_markdown_parser_handles_code_blocks_escapes_references_and_root_links(tmp_path: Path) -> None:
    doc = tmp_path / "docs" / "sample.md"
    doc.parent.mkdir(parents=True)
    (tmp_path / "AGENTS.md").write_text("# Root\n\n## See [Design](design.md) & `code`\n", encoding="utf-8")
    doc.write_text(
        'Inline [titled](../AGENTS.md#missing-title "Title"), [angle](<../AGENTS.md#missing-angle> \'T\'), '
        "and [root-rel](/AGENTS.md#missing-root).\n"
        "Ref [full][ref-a], collapsed [ref-b][], shortcut [ref-c].\n"
        "Inline code `[ignored](../AGENTS.md#in-code)` skipped.\n\n"
        "Escaped \\` tick in paragraph one.\n\n"
        "Unclosed ` tick in paragraph two.\n\n"
        "Real link [between](../AGENTS.md#between-escaped) paragraphs.\n\n"
        "Second escaped \\` tick and unclosed ` tick.\n\n"
        "    ```\n"
        "    [indented](../AGENTS.md#in-indented-code)\n\n"
        "````markdown\n```\n[fenced](../AGENTS.md#in-fence)\n```\n````\n"
        "After blocks [real](../AGENTS.md#after-blocks).\n\n"
        '[ref-a]: ../AGENTS.md#missing-ref-a "Title"\n'
        "[ref-b]: <../AGENTS.md#missing-ref-b>\n"
        "[ref-c]: /AGENTS.md#missing-ref-c\n",
        encoding="utf-8",
    )
    assert _heading_anchors(tmp_path / "AGENTS.md") == {"root", "see-design--code"}
    anchors = [a for target, a in _local_links(doc, root=tmp_path) if target == (tmp_path / "AGENTS.md").resolve()]
    assert anchors == [
        "missing-title", "missing-angle", "missing-root", "between-escaped",
        "after-blocks", "missing-ref-a", "missing-ref-b", "missing-ref-c",
    ]


def test_tracked_files_handles_non_ascii_and_root_relative_links(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "core.quotePath", "true"], cwd=tmp_path, check=True)
    (tmp_path / "AGENTS.md").write_text("# Agent Instructions\n\n## Valid Section\n", encoding="utf-8")
    doc = tmp_path / "docs" / "政策.md"
    doc.parent.mkdir(parents=True)
    doc.write_text(
        'See [rel](../AGENTS.md#bad-rel "P"), [root](/AGENTS.md#bad-root), '
        "[bs](../AGENTS\\.md#bad-bs), and [pct](../%41GENTS.md#bad-pct).\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "AGENTS.md", "docs/政策.md"], cwd=tmp_path, check=True)

    assert _find_broken_inbound_anchors(tmp_path) == [
        "docs/政策.md -> AGENTS.md#bad-rel",
        "docs/政策.md -> AGENTS.md#bad-root",
        "docs/政策.md -> AGENTS.md#bad-bs",
        "docs/政策.md -> AGENTS.md#bad-pct",
    ]


def test_instruction_budgets_enforce_chain_override_and_ignore_untracked_overrides(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "AGENTS.md").write_bytes(b"r" * 16_000)
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "AGENTS.md").write_bytes(b"s" * 16_000)
    (tmp_path / "override_dir").mkdir()
    (tmp_path / "override_dir" / "AGENTS.override.md").write_bytes(b"y" * (DEFAULT_PROJECT_DOC_MAX_BYTES + 1024))
    subprocess.run(
        ["git", "add", "AGENTS.md", "sub/AGENTS.md", "override_dir/AGENTS.override.md"], cwd=tmp_path, check=True
    )
    (tmp_path / "sub" / "AGENTS.override.md").write_bytes(b"x")  # untracked override must not mask tracked overflow

    errors = _check_instruction_budgets(tmp_path)
    assert any("AGENTS.md + sub/AGENTS.md" in err for err in errors), errors
    assert any("override_dir/AGENTS.override.md" in err for err in errors), errors


def test_instruction_budgets_measure_symlinked_file_at_checkout_location(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "AGENTS.md").write_bytes(b"r" * 10_000)
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "AGENTS.md").write_bytes(b"m" * 10_000)
    (tmp_path / "policy.md").write_bytes(b"l" * 10_000)
    (tmp_path / "a" / "b").mkdir()
    try:
        (tmp_path / "a" / "b" / "AGENTS.md").symlink_to(Path("../../policy.md"))
    except OSError as exc:
        pytest.skip(f"symlink creation unavailable: {exc}")
    subprocess.run(
        ["git", "add", "AGENTS.md", "a/AGENTS.md", "policy.md", "a/b/AGENTS.md"], cwd=tmp_path, check=True
    )

    errors = _check_instruction_budgets(tmp_path)
    assert any("AGENTS.md + a/AGENTS.md + a/b/AGENTS.md" in err for err in errors), errors


@pytest.mark.parametrize(
    ("pattern", "replacement", "count_limit", "expected_missing"),
    [
        (r"(?ms)^\d+\.\s+\*\*Local-first CI\b.*?(?=^\d+\.\s+\*\*|\Z)", "", 1, "local-first CI policy"),
        (
            r"(?ms)^\d+\.\s+\*\*Merge authority boundary:.*?(?=^\d+\.\s+\*\*|\Z)",
            "",
            1,
            "protected-surface merge authority",
        ),
        (r"\*\*never `git add \.`\*\*", "**always `git add .`**", 1, "ban on git add ."),
        (r"\braw logs,\s*", "", 1, "pre-staging scan and raw logs boundary"),
        (r"dry-run", "normal", 1, "review publication exemptions (local-only/dry-run/private/security-sensitive)"),
        (
            r"security-sensitive",
            "routine",
            1,
            "review publication exemptions (local-only/dry-run/private/security-sensitive)",
        ),
        (
            r",\s*new/extended caller-facing capabilities",
            "",
            1,
            "caller-facing capabilities trigger in frontend delivery row",
        ),
        (r",\s*fixture", "", 1, "fixture trigger in scope-fit routing row"),
        (r': "\$\{PR_BASE_REF:\?[^"]+\}" && ', "", 1, "verified base-ref guard for bilingual RFC gate"),
    ],
)
def test_obligation_check_detects_clause_deletions_and_modality_inversions(
    pattern: str, replacement: str, count_limit: int, expected_missing: str
) -> None:
    original = INSTRUCTIONS.read_text(encoding="utf-8")
    mutated, count = re.subn(pattern, replacement, original, count=count_limit)
    assert count >= 1, f"Mutation pattern did not match AGENTS.md: {pattern}"
    assert expected_missing in _missing_always_on_obligations(mutated)
