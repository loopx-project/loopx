"""Check instruction delivery, combined budgets, anchor integrity, and obligation retention."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest
from markdown_it import MarkdownIt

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
    "&#", "&period;",
    "%41", "%61", "%47", "%67", "%45", "%65", "%4e", "%6e",
    "%54", "%74", "%53", "%73", "%2e", "%4d", "%6d", "%44", "%64",
)
_MARKDOWN = MarkdownIt("commonmark").enable("table")


def _heading_anchors(path: Path) -> set[str]:
    anchors: set[str] = set()
    counts: dict[str, int] = {}
    tokens = _MARKDOWN.parse(path.read_text(encoding="utf-8"))
    blockquote_depth = 0
    for idx, token in enumerate(tokens):
        if token.type == "blockquote_open":
            blockquote_depth += 1
        elif token.type == "blockquote_close":
            blockquote_depth = max(0, blockquote_depth - 1)
        elif token.type == "heading_open" and blockquote_depth == 0:
            inline = tokens[idx + 1] if idx + 1 < len(tokens) else None
            if inline is None or inline.type != "inline":
                continue
            raw = "".join(
                child.content
                for child in (inline.children or ())
                if child.type in {"text", "code_inline"}
            )
            heading = re.sub(r"[^\w\- ]", "", raw.lower()).replace(" ", "-")
            suffix = counts.get(heading, 0)
            counts[heading] = suffix + 1
            anchors.add(f"{heading}-{suffix}" if suffix else heading)
    return anchors


def _extract_markdown_link_targets(text: str) -> list[str]:
    targets: list[str] = []
    for block in _MARKDOWN.parse(text):
        for token in block.children or ():
            if token.type == "link_open":
                href = token.attrGet("href")
                if isinstance(href, str):
                    targets.append(href)
    return targets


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
        grep_cmd.extend(["--", ":(icase)*.md"])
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


def _render_inline_prose(token: object, *, collapse_breaks: bool = False) -> str:
    children = getattr(token, "children", None) or ()
    parts: list[str] = []
    link_hrefs: list[str] = []
    for child in children:
        ctype = child.type
        if ctype == "html_inline":
            continue
        if ctype == "text":
            parts.append(child.content)
        elif ctype == "code_inline":
            parts.append(f"`{child.content}`")
        elif ctype in {"softbreak", "hardbreak"}:
            parts.append(" " if collapse_breaks else "\n")
        elif ctype == "link_open":
            link_hrefs.append(str(child.attrGet("href") or ""))
            parts.append("[")
        elif ctype == "link_close":
            href = link_hrefs.pop() if link_hrefs else ""
            parts.append(f"]({href})" if href else "]")
    return "".join(parts)


def _markdown_h2_sections(text: str) -> dict[str, str]:
    tokens = _MARKDOWN.parse(text)
    sections: dict[str, list[str]] = {"": []}
    current = ""
    blockquote_depth = 0
    in_h2_heading = False
    in_table_row = False
    in_table_cell = False
    row_cells: list[str] = []
    cell_parts: list[str] = []

    for idx, token in enumerate(tokens):
        ttype = token.type
        if ttype == "blockquote_open":
            blockquote_depth += 1
        elif ttype == "blockquote_close":
            blockquote_depth = max(0, blockquote_depth - 1)
        elif ttype in {"fence", "code_block", "html_block"}:
            continue
        elif ttype == "heading_open":
            if token.tag == "h2" and blockquote_depth == 0:
                in_h2_heading = True
                inline = tokens[idx + 1] if idx + 1 < len(tokens) else None
                heading = (
                    _render_inline_prose(inline, collapse_breaks=True).strip()
                    if inline is not None and inline.type == "inline"
                    else ""
                )
                current = heading
                sections.setdefault(current, [])
        elif ttype == "heading_close":
            in_h2_heading = False
        elif ttype == "tr_open":
            in_table_row = True
            row_cells = []
        elif ttype == "tr_close":
            in_table_row = False
            if any(cell.strip() for cell in row_cells):
                sections[current].append("| " + " | ".join(row_cells) + " |")
        elif ttype in {"td_open", "th_open"}:
            in_table_cell = True
            cell_parts = []
        elif ttype in {"td_close", "th_close"}:
            in_table_cell = False
            row_cells.append(" ".join(cell_parts).strip())
        elif ttype == "inline":
            if in_h2_heading:
                continue
            rendered = _render_inline_prose(token, collapse_breaks=in_table_row)
            if in_table_cell:
                if rendered:
                    cell_parts.append(rendered)
            elif rendered.strip():
                sections[current].append(rendered)
    return {heading: "\n".join(body) for heading, body in sections.items()}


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
            and bool(re.search(r"(?<!never\s)(?<!not\s)\brequire\s+explicit\s+maintainer\s+merge\s+authorization\b", s, re.IGNORECASE))
        ),
        "TypeScript-first single authority": lambda s: (
            "TypeScript" in s
            and bool(re.search(r"\bnever\s+create\s+a\s+parallel\s+python\s+decision\s+owner\b", s, re.IGNORECASE))
        ),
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
        "all product changes" in row.partition("|")[2].split("|")[0].lower()
        and "read the delivery guide before implementation" in row.lower()
        and "inspect existing settings and capability editors before declaring a change backend-only" in row.lower()
        for row in routing_lines if "docs/development/frontend-delivery.md#" in row
    ):
        missing.append("pre-implementation product delivery and backend-only inspection")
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
        "missing-title", "missing-angle", "missing-root", "missing-ref-a", "missing-ref-b",
        "missing-ref-c", "between-escaped", "after-blocks",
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


def test_inbound_guard_reads_rendered_links_and_decodes_entity_destinations(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "AGENTS.md").write_text("# Root\n", encoding="utf-8")
    (tmp_path / "plain.md").write_text("Unmatched ](AGENTS.md#plain)\n", encoding="utf-8")
    (tmp_path / "entity.md").write_text("[Runbook](&#65;GENTS.md#missing)\n", encoding="utf-8")
    subprocess.run(["git", "add", "AGENTS.md", "plain.md", "entity.md"], cwd=tmp_path, check=True)
    assert _find_broken_inbound_anchors(tmp_path) == ["entity.md -> AGENTS.md#missing"]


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
        (r"All product changes", "UI changes", 1, "pre-implementation product delivery and backend-only inspection"),
        (r"guide before implementation", "guide after implementation", 1, "pre-implementation product delivery and backend-only inspection"),
        (r"Inspect existing settings and capability editors", "Skip existing editors", 1, "pre-implementation product delivery and backend-only inspection"),
        (r",\s*fixture", "", 1, "fixture trigger in scope-fit routing row"),
        (r': "\$\{PR_BASE_REF:\?[^"]+\}" && ', "", 1, "verified base-ref guard for bilingual RFC gate"),
        (r"never create a parallel Python decision owner", "always create a parallel Python decision owner", 1, "TypeScript-first single authority"),
        (r"require explicit maintainer merge", "never require explicit maintainer merge", 1, "protected-surface merge authority"),
    ],
)
def test_obligation_check_detects_clause_deletions_and_modality_inversions(
    pattern: str, replacement: str, count_limit: int, expected_missing: str
) -> None:
    original = INSTRUCTIONS.read_text(encoding="utf-8")
    mutated, count = re.subn(pattern, replacement, original, count=count_limit)
    assert count >= 1, f"Mutation pattern did not match AGENTS.md: {pattern}"
    assert expected_missing in _missing_always_on_obligations(mutated)


def test_markdown_token_parser_ignores_html_comments_blockquotes_and_checks_uppercase_md(
    tmp_path: Path,
) -> None:
    sample = tmp_path / "sample.md"
    sample.write_text(
        "<!--\n## Fake In Comment\n-->\n\n> ## Fake In Blockquote\n\n## Real Heading\n",
        encoding="utf-8",
    )
    assert _heading_anchors(sample) == {"real-heading"}
    assert list(_markdown_h2_sections(sample.read_text(encoding="utf-8")).keys()) == ["", "Real Heading"]

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    (repo / "AGENTS.md").write_text("# Root\n\n## Valid Anchor\n", encoding="utf-8")
    (repo / "UPPER.MD").write_text("[Broken](AGENTS.md#missing-upper)\n", encoding="utf-8")
    subprocess.run(["git", "add", "AGENTS.md", "UPPER.MD"], cwd=repo, check=True)
    broken = _find_broken_inbound_anchors(repo)
    assert broken == ["UPPER.MD -> AGENTS.md#missing-upper"]


def test_obligation_check_rejects_commented_fenced_and_indented_non_prose_bodies() -> None:
    original = INSTRUCTIONS.read_text(encoding="utf-8")
    start_marker = "## Precedence & Always-On Invariants\n"
    end_marker = "\n## Task-Triggered Owner Routing\n"
    start_idx = original.index(start_marker) + len(start_marker)
    end_idx = original.index(end_marker)
    invariants_body = original[start_idx:end_idx]

    # 1. Enclosing the entire always-on invariants body in an HTML comment must fail closed.
    html_commented = original[:start_idx] + f"\n<!--\n{invariants_body}\n-->\n" + original[end_idx:]
    assert _missing_always_on_obligations(html_commented) == ["section: Precedence & Always-On Invariants"]

    # 2. Wrapping the always-on invariants body in a fenced code block must also fail closed.
    fenced_body = original[:start_idx] + f"\n```md\n{invariants_body}\n```\n" + original[end_idx:]
    assert _missing_always_on_obligations(fenced_body) == ["section: Precedence & Always-On Invariants"]

    # 3. Leaving a dummy paragraph while fencing or commenting all obligations reports all 12 missing.
    fenced_with_filler = original[:start_idx] + f"\nPlaceholder prose.\n\n```md\n{invariants_body}\n```\n" + original[end_idx:]
    missing_fenced = _missing_always_on_obligations(fenced_with_filler)
    assert len(missing_fenced) == 12

    commented_with_filler = original[:start_idx] + f"\nPlaceholder prose.\n\n<!--\n{invariants_body}\n-->\n" + original[end_idx:]
    missing_commented = _missing_always_on_obligations(commented_with_filler)
    assert len(missing_commented) == 12

    # 4. Inline HTML comment hiding a single clause must also be caught.
    inline_commented, count = re.subn(
        r"never create a parallel Python decision owner",
        "<!-- never create a parallel Python decision owner -->",
        original,
        count=1,
    )
    assert count == 1
    assert "TypeScript-first single authority" in _missing_always_on_obligations(inline_commented)

    # 5. Indented 4-space code block hiding an obligation must also be caught.
    indented_body = "\n".join(f"    {line}" if line else "" for line in invariants_body.splitlines())
    indented_with_filler = original[:start_idx] + f"\nPlaceholder prose.\n\n{indented_body}\n" + original[end_idx:]
    assert len(_missing_always_on_obligations(indented_with_filler)) == 12
