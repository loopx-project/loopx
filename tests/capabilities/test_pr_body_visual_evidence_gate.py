"""Verify fail-closed PR-body visual evidence gating for rendered UI changes."""

from __future__ import annotations

from pathlib import Path

from loopx.canary.premerge import classify_premerge_surfaces
from loopx.capabilities.pr_review_queue.merge_readiness import build_merge_readiness
from loopx.capabilities.pr_review_queue.visual_assessment import (
    assess_pr_body_visual_evidence,
    extract_pr_body_image_refs,
    ui_presentation_paths,
)
from loopx.pr_review_merge_readiness import build_pr_merge_readiness_packet

HEAD_OID = "a" * 40


def _base_pr(*, files: list[dict[str, object]], body: str | None = None, omit_body: bool = False) -> dict[str, object]:
    pr: dict[str, object] = {
        "number": 42,
        "title": "feat(ui): update panel",
        "url": "https://github.com/demo-org/demo-repo/pull/42",
        "state": "OPEN",
        "isDraft": False,
        "reviewDecision": "APPROVED",
        "mergeStateStatus": "CLEAN",
        "mergeable": "MERGEABLE",
        "headRefName": "codex/ui-panel",
        "headRefOid": HEAD_OID,
        "baseRefName": "main",
        "baseRefOid": "b" * 40,
        "author": {"login": "contributor"},
        "files": files,
        "changedFiles": len(files),
        "reviews": [
            {
                "state": "APPROVED",
                "author": {"login": "reviewer"},
                "submittedAt": "2026-12-06T12:00:00Z",
                "commit": {"oid": HEAD_OID},
                "body": (
                    f"Reviewed head: `42@{HEAD_OID}`\n\n"
                    "### 动机 / Motivation\n" + ("动机说明" * 15) + "\n\n"
                    "### 改动思路 / Approach\n" + ("改动思路说明" * 20) + "\n\n"
                    "### 具体改动 / Changes\n" + ("具体改动详细描述" * 30) + "\n\n"
                    "### 对主干的风险 / Risks\n" + ("风险评估与回归边界分析" * 20) + "\n\n"
                    "### 我的整体评价 / Verdict\n" + ("整体评价与验收结论完整通过" * 10) + "\n\n"
                    "English Verdict: APPROVE\n"
                ),
            }
        ],
    }
    if not omit_body:
        pr["body"] = body or ""
    return pr


def test_ui_presentation_paths_selects_rendered_ui_and_excludes_tests_and_backend() -> None:
    paths = [
        "apps/workbench/packages/web/src/components/Sidebar.tsx",
        "apps/workbench/packages/web/src/loopx/loopx.css",
        "apps/workbench/packages/web/test/main-conversations.test.tsx",
        "apps/workbench/packages/daemon/src/steward-ledger.ts",
        "loopx/pr_review.py",
        "docs/product/guide.md",
    ]
    assert ui_presentation_paths(paths) == [
        "apps/workbench/packages/web/src/components/Sidebar.tsx",
        "apps/workbench/packages/web/src/loopx/loopx.css",
    ]


def test_extract_pr_body_image_refs_ignores_comments_and_fenced_code_blocks() -> None:
    body = (
        "<!-- ![hidden](https://example.com/hidden.png) -->\n"
        "```markdown\n"
        "![fenced](https://example.com/fenced.png)\n"
        "<img src=\"https://example.com/fenced-html.png\" />\n"
        "```\n"
        "Inline code example `![inline](https://example.com/inline.png)` and `<img src=\"https://example.com/inline.png\">`.\n"
        "Text-only visual evidence note.\n"
    )
    assert extract_pr_body_image_refs(body) == []

    visible_body = (
        "![Before](https://gist.githubusercontent.com/demo/1/raw/before.png)\n"
        "<img alt=\"After\" src=\"https://gist.githubusercontent.com/demo/1/raw/after.png\" />\n"
    )
    assert extract_pr_body_image_refs(visible_body) == [
        "https://gist.githubusercontent.com/demo/1/raw/before.png",
        "https://gist.githubusercontent.com/demo/1/raw/after.png",
    ]


def test_extract_pr_body_image_refs_supports_gfm_reference_images_and_rejects_non_rendered_variants() -> None:
    reference_body = (
        "## Visual Evidence\n\n"
        "![Before Desktop][before-img]\n"
        "![After   Desktop][]\n"
        "![narrow-view]\n"
        "[![Linked [v2]](https://example.com/linked_(1).png \"title\")](https://example.com/details)\n"
        "<img\n  alt=\"Multiline\"\n  src=\"https://example.com/multiline.png\"\n/>\n\n"
        "[BEFORE-IMG]: https://example.com/before.png \"Desktop before\"\n"
        "[after desktop]: <https://example.com/after.png>\n"
        "[narrow-view]:\n"
        "  https://example.com/narrow.png\n"
        "  'Narrow after'\n"
    )
    assert extract_pr_body_image_refs(reference_body) == [
        "https://example.com/before.png",
        "https://example.com/after.png",
        "https://example.com/narrow.png",
        "https://example.com/linked_(1).png",
        "https://example.com/multiline.png",
    ]

    # Non-rendered variants must still return empty:
    # - link (no `!`), undefined ref, definition inside fence/comment, double-backtick code span,
    # - escaped `\!`, and link reference definition interrupting a paragraph without a blank line.
    non_rendered_body = (
        "Plain link [Before][defined-link]\n"
        "Undefined ref ![Missing][no-such-def]\n"
        "Double backtick ``![Code][defined-link]`` and ``![Inline](https://example.com/code.png)``\n"
        "Escaped \\![Escaped][defined-link] and \\![Escaped](https://example.com/escaped.png)\n"
        "![CommentedDef][commented-def]\n"
        "![FencedDef][fenced-def]\n\n"
        "[defined-link]: https://example.com/link-only.png\n"
        "<!--\n[commented-def]: https://example.com/commented.png\n-->\n"
        "```markdown\n"
        "[fenced-def]: https://example.com/fenced.png\n"
        "```\n\n"
        "![NoBlankBeforeDef][interrupted]\n"
        "[interrupted]: https://example.com/interrupted.png\n\n"
        "    ![IndentedCodeBlock](https://example.com/indented-code.png)\n"
    )
    assert extract_pr_body_image_refs(non_rendered_body) == []

    # Indented list-item continuation paragraph IS rendered by GFM, unlike a top-level indented code block.
    list_continuation_body = "- Desktop evidence:\n\n    ![Desktop](https://example.com/list-desktop.png)\n"
    assert extract_pr_body_image_refs(list_continuation_body) == [
        "https://example.com/list-desktop.png",
    ]

    # Setext headings (`===` / `---`), post-fence boundaries, and unquoted HTML `src` attributes match GFM.
    setext_eq_body = (
        "Visual Evidence\n"
        "===\n"
        "[before]: https://example.com/before.png\n"
        "[after]: https://example.com/after.png\n\n"
        "![Before][before]\n"
        "![After][after]\n"
    )
    assert extract_pr_body_image_refs(setext_eq_body) == [
        "https://example.com/before.png",
        "https://example.com/after.png",
    ]
    setext_dash_body = (
        "Visual Evidence\n"
        "---\n"
        "[before]: https://example.com/before.png\n\n"
        "![Before][before]\n"
    )
    assert extract_pr_body_image_refs(setext_dash_body) == [
        "https://example.com/before.png",
    ]
    post_fence_body = (
        "Summary paragraph\n"
        "```txt\n"
        "ok\n"
        "```\n"
        "[before]: https://example.com/after-fence.png\n\n"
        "![Before][before]\n"
    )
    assert extract_pr_body_image_refs(post_fence_body) == [
        "https://example.com/after-fence.png",
    ]
    unquoted_html_body = (
        "<img src=https://example.com/a.png> "
        "<img src=https://example.com/b.png />\n"
    )
    assert extract_pr_body_image_refs(unquoted_html_body) == [
        "https://example.com/a.png",
        "https://example.com/b.png",
    ]

    # Container-nested fenced code blocks (blockquotes, nested blockquotes, list items)
    # must close properly and preserve block boundaries for subsequent reference definitions.
    blockquoted_fence_body = (
        "> Summary paragraph\n"
        "> ```txt\n"
        "> ![FakeInsideQuoteFence](https://example.com/fake.png)\n"
        "> ```\n"
        "> [before]: https://example.com/bq-before.png\n"
        "> [after]: https://example.com/bq-after.png\n"
        ">\n"
        "> ![Before][before]\n"
        "> ![After][after]\n"
    )
    assert extract_pr_body_image_refs(blockquoted_fence_body) == [
        "https://example.com/bq-before.png",
        "https://example.com/bq-after.png",
    ]
    list_fence_body = (
        "- Build log:\n"
        "  ```txt\n"
        "  ![FakeInsideListFence](https://example.com/fake.png)\n"
        "  ```\n"
        "  [shot]: https://example.com/list-shot.png\n\n"
        "  ![Shot][shot]\n"
    )
    assert extract_pr_body_image_refs(list_fence_body) == [
        "https://example.com/list-shot.png",
    ]
    unclosed_bq_fence_body = (
        "> ```html\n"
        "> <!--\n"
        "[shot]: https://example.com/after-unclosed-bq-fence.png\n\n"
        "![Shot][shot]\n"
    )
    assert extract_pr_body_image_refs(unclosed_bq_fence_body) == [
        "https://example.com/after-unclosed-bq-fence.png",
    ]


def test_merge_readiness_passes_ui_pr_with_top_level_and_blockquoted_fenced_log_screenshots() -> None:
    top_level = (
        "Summary paragraph\n"
        "```txt\n"
        "build ok\n"
        "```\n"
        "[before]: https://example.com/before.png\n"
        "[after]: https://example.com/after.png\n\n"
        "![Before][before]\n"
        "![After][after]\n"
    )
    blockquoted = "\n".join(f"> {line}" if line else ">" for line in top_level.splitlines()) + "\n"
    for body in (top_level, blockquoted):
        pr = _base_pr(
            files=[{"path": "apps/workbench/packages/web/src/components/Sidebar.tsx", "additions": 10, "deletions": 2}],
            body=body,
        )
        packet = build_pr_merge_readiness_packet(
            pull_request=pr,
            repository="demo-org/demo-repo",
            expected_exact_head=f"42@{HEAD_OID}",
            reviewer_login="reviewer",
            review_threads={"complete": True, "total_count": 0, "unresolved_count": 0},
            source="fixture",
            wait_for_ci=False,
        )
        assert packet["ready"] is True
        assert packet["blocking_reasons"] == []
        assert packet["pr_body_visual_evidence"]["status"] == "present"
        assert packet["pr_body_visual_evidence"]["embedded_image_count"] == 2


def test_merge_readiness_passes_ui_pr_when_blockquote_interrupts_paragraph() -> None:
    with_blank = (
        "Summary overview paragraph.\n\n"
        "> [before]: https://example.com/before.png\n"
        "> [after]: https://example.com/after.png\n"
        ">\n"
        "> ![Before][before]\n"
        "> ![After][after]\n"
    )
    without_blank = (
        "Summary overview paragraph.\n"
        "> [before]: https://example.com/before.png\n"
        "> [after]: https://example.com/after.png\n"
        ">\n"
        "> ![Before][before]\n"
        "> ![After][after]\n"
    )
    for body in (with_blank, without_blank):
        pr = _base_pr(
            files=[{"path": "apps/workbench/packages/web/src/components/Sidebar.tsx", "additions": 10, "deletions": 2}],
            body=body,
        )
        packet = build_pr_merge_readiness_packet(
            pull_request=pr,
            repository="demo-org/demo-repo",
            expected_exact_head=f"42@{HEAD_OID}",
            reviewer_login="reviewer",
            review_threads={"complete": True, "total_count": 0, "unresolved_count": 0},
            source="fixture",
            wait_for_ci=False,
        )
        assert packet["ready"] is True
        assert packet["blocking_reasons"] == []
        assert packet["pr_body_visual_evidence"]["status"] == "present"
        assert packet["pr_body_visual_evidence"]["embedded_image_count"] == 2

    # Lazy continuation exiting a blockquote still does NOT start a link reference definition.
    assert (
        extract_pr_body_image_refs(
            "> Quoted paragraph\n[before]: https://example.com/lazy.png\n\n![Before][before]\n"
        )
        == []
    )
    # Exiting a blockquote after an HTML block DOES end the HTML block (no lazy continuation).
    assert extract_pr_body_image_refs(
        "> <div>\n> hello\n> </div>\n[before]: https://example.com/after-bq-html.png\n\n![Before][before]\n"
    ) == ["https://example.com/after-bq-html.png"]
    # Single-line Type 1/4 HTML blocks close on the same line, allowing following definitions.
    assert extract_pr_body_image_refs(
        "<pre>ok</pre>\n[before]: https://example.com/after-pre.png\n\n![Before][before]\n"
    ) == ["https://example.com/after-pre.png"]
    # Multi-line Type 1 HTML blocks (e.g. <pre>) span blank lines, ignore inner fences, and preserve raw <img>.
    assert extract_pr_body_image_refs(
        "<pre>\nline 1\n\nline 2\n```\n</pre>\n"
        "[before]: https://example.com/pre-before.png\n"
        "[after]: https://example.com/pre-after.png\n\n"
        "![Before][before]\n![After][after]\n"
    ) == ["https://example.com/pre-before.png", "https://example.com/pre-after.png"]
    assert extract_pr_body_image_refs('<pre>\n<img src="https://example.com/in-pre.png">\n</pre>\n') == [
        "https://example.com/in-pre.png"
    ]
    # Literal fence markers inside CommonMark §4.6 HTML blocks (Types 2/3/4/5/6) must NOT open Markdown fences.
    for html_block_md in (
        "<?xml\n```\n?>\n",
        "<![CDATA[\n```\n]]>\n",
        "<!--\n```\n-->\n",
        "<!DOCTYPE\n```\n>\n",
        "<div>\n```\n</div>\n\n",
    ):
        body = (
            html_block_md
            + "[before]: https://example.com/html-before.png\n"
            + "[after]: https://example.com/html-after.png\n\n"
            + "![Before][before]\n![After][after]\n"
        )
        assert extract_pr_body_image_refs(body) == [
            "https://example.com/html-before.png",
            "https://example.com/html-after.png",
        ]
    # Markdown image syntax inside a raw Type 6 HTML block is NOT rendered, while raw <img> IS rendered.
    assert extract_pr_body_image_refs("<div>\n![NotRendered](https://example.com/no.png)\n</div>\n") == []
    assert extract_pr_body_image_refs('<div>\n<img src="https://example.com/yes.png">\n</div>\n') == [
        "https://example.com/yes.png"
    ]


def test_merge_readiness_passes_ui_pr_with_list_item_nested_blockquote_reference_defs() -> None:
    ordinary_blockquote = (
        "> [before]: https://example.com/before.png\n"
        "> [after]: https://example.com/after.png\n\n"
        "> ![Before][before]\n"
        "> ![After][after]\n"
    )
    list_nested_blockquote = (
        "- > [before]: https://example.com/before.png\n"
        "- > [after]: https://example.com/after.png\n\n"
        "> ![Before][before]\n"
        "> ![After][after]\n"
    )
    deep_nested = (
        "> - > [before]: https://example.com/before.png\n"
        "> - > [after]: https://example.com/after.png\n"
        ">\n"
        "> ![Before][before]\n"
        "> ![After][after]\n"
    )
    for body in (ordinary_blockquote, list_nested_blockquote, deep_nested):
        pr = _base_pr(
            files=[{"path": "apps/workbench/packages/web/src/components/Sidebar.tsx", "additions": 10, "deletions": 2}],
            body=body,
        )
        packet = build_pr_merge_readiness_packet(
            pull_request=pr,
            repository="demo-org/demo-repo",
            expected_exact_head=f"42@{HEAD_OID}",
            reviewer_login="reviewer",
            review_threads={"complete": True, "total_count": 0, "unresolved_count": 0},
            source="fixture",
            wait_for_ci=False,
        )
        assert packet["ready"] is True
        assert packet["blocking_reasons"] == []
        assert packet["pr_body_visual_evidence"]["status"] == "present"
        assert packet["pr_body_visual_evidence"]["embedded_image_count"] == 2

    # Fences and HTML blocks inside list-nested blockquotes still suppress hidden images and close cleanly.
    assert extract_pr_body_image_refs(
        "- > ```txt\n"
        "  > ![Fake](https://example.com/fake.png)\n"
        "  > ```\n"
        "  > [real]: https://example.com/real.png\n"
        "  >\n"
        "  > ![Real][real]\n"
    ) == ["https://example.com/real.png"]
    assert extract_pr_body_image_refs(
        "- > <div>\n"
        "  > hi\n"
        "  > </div>\n"
        "  [after]: https://example.com/after.png\n\n"
        "![After][after]\n"
    ) == ["https://example.com/after.png"]
    # Lazy continuation and 5-space indented code inside list items still suppress non-rendered images.
    assert extract_pr_body_image_refs(
        "- > Quoted paragraph\n"
        "  [lazy]: https://example.com/lazy.png\n\n"
        "![Lazy][lazy]\n"
    ) == []
    assert extract_pr_body_image_refs("-     ![Code](https://example.com/code.png)\n") == []
    assert extract_pr_body_image_refs("- Item:\n\n      ![Code](https://example.com/code.png)\n") == []


def test_merge_readiness_preserves_sibling_block_boundaries_inline_code_and_quoted_html_attrs() -> None:
    # 1. Split image syntax across sibling list items must NOT merge into a phantom image.
    split_across_items = "- > ![half\n- > ](https://example.com/phantom.png)\n"
    split_packet = build_pr_merge_readiness_packet(
        pull_request=_base_pr(
            files=[{"path": "apps/workbench/packages/web/src/components/Sidebar.tsx", "additions": 5, "deletions": 1}],
            body=split_across_items,
        ),
        repository="demo-org/demo-repo",
        expected_exact_head=f"42@{HEAD_OID}",
        reviewer_login="reviewer",
        review_threads={"complete": True, "total_count": 0, "unresolved_count": 0},
        source="fixture",
        wait_for_ci=False,
    )
    assert split_packet["ready"] is False
    assert "missing_ui_visual_evidence_in_pr_body" in split_packet["blocking_reasons"]
    assert split_packet["pr_body_visual_evidence"]["embedded_image_count"] == 0

    # 2. Unmatched backticks in sibling list items must NOT swallow a real screenshot between them.
    # 3. Literal `<!--` inside an inline code span must NOT swallow a subsequent screenshot.
    # 4. Quoted `>` inside HTML `<img alt="a > b" src="...">` must NOT truncate the tag before `src`.
    valid_bodies = [
        "- `unmatched\n- ![Real](https://example.com/real.png)\n- `also unmatched\n",
        "Use `<!--` before ![After](https://example.com/after-code-comment.png)\n",
        '<img alt="before > after" src="https://example.com/quoted-gt.png">\n',
        '<div>\n<img alt="a > b" src="https://example.com/div-quoted-gt.png">\n</div>\n',
        "- ![Before\n  Desktop](https://example.com/multiline-same-item.png)\n",
    ]
    for body in valid_bodies:
        packet = build_pr_merge_readiness_packet(
            pull_request=_base_pr(
                files=[{"path": "apps/workbench/packages/web/src/components/Sidebar.tsx", "additions": 5, "deletions": 1}],
                body=body,
            ),
            repository="demo-org/demo-repo",
            expected_exact_head=f"42@{HEAD_OID}",
            reviewer_login="reviewer",
            review_threads={"complete": True, "total_count": 0, "unresolved_count": 0},
            source="fixture",
            wait_for_ci=False,
        )
        assert packet["ready"] is True, f"Expected ready=True for body={body!r}"
        assert packet["blocking_reasons"] == []
        assert packet["pr_body_visual_evidence"]["status"] == "present"
        assert packet["pr_body_visual_evidence"]["embedded_image_count"] == 1

    # Fake <img> or ![...] inside another HTML tag's quoted attribute must NOT count as evidence.
    assert extract_pr_body_image_refs('<span title="<img src=\'https://example.com/fake.png\'>">hi</span>\n') == []
    assert extract_pr_body_image_refs('<span title="![Fake](https://example.com/fake.png)">hi</span>\n') == []
    # Inline unclosed `<!--` is escaped literal text in GFM, unlike block-level Type 2 comments.
    assert extract_pr_body_image_refs("Intro <!-- unclosed\n![Shown](https://example.com/shown.png)\n") == [
        "https://example.com/shown.png"
    ]


def test_merge_readiness_handles_link_titles_gfm_table_cells_inline_raw_html_and_duplicate_src() -> None:
    # Zero-image bodies that must fail closed (ready=False, missing_ui_visual_evidence_in_pr_body):
    zero_image_bodies = [
        '[click](https://example.com/page "![Fake](https://example.com/fake.png)")\n',
        '[click](https://example.com/page \'<img src="https://example.com/fake.png">\')\n',
        '[click](<https://example.com/![fake](https://example.com/fake.png)>)\n',
        '<https://example.com/![fake](https://example.com/fake.png)>\n',
        'Intro <![CDATA[ ![Fake](https://example.com/fake.png) <img src="https://example.com/fake2.png"> ]]> tail\n',
        'Intro <?xml ![Fake](https://example.com/fake.png) <img src="https://example.com/fake2.png"> ?> tail\n',
        'Intro <!DOCTYPE ![Fake](https://example.com/fake.png) <img src="https://example.com/fake2.png"> > tail\n',
        '<img src="" src="https://example.com/second.png">\n',
        '<img src="   " src="https://example.com/second.png">\n',
        '<img src src="https://example.com/second.png">\n',
    ]
    for body in zero_image_bodies:
        packet = build_pr_merge_readiness_packet(
            pull_request=_base_pr(
                files=[{"path": "apps/workbench/packages/web/src/components/Sidebar.tsx", "additions": 5, "deletions": 1}],
                body=body,
            ),
            repository="demo-org/demo-repo",
            expected_exact_head=f"42@{HEAD_OID}",
            reviewer_login="reviewer",
            review_threads={"complete": True, "total_count": 0, "unresolved_count": 0},
            source="fixture",
            wait_for_ci=False,
        )
        assert packet["ready"] is False, f"Expected ready=False for zero-image body={body!r}"
        assert "missing_ui_visual_evidence_in_pr_body" in packet["blocking_reasons"]
        assert packet["pr_body_visual_evidence"]["embedded_image_count"] == 0

    # Paired valid bodies (visible image inside link label, GFM table cells with sibling backticks,
    # and duplicate `src` where the first `src` is valid):
    valid_bodies = [
        '[click ![Real](https://example.com/real.png)](https://example.com/page "![Fake](https://example.com/fake.png)")\n',
        "| A | B | C |\n| --- | --- | --- |\n| `left | ![Real](https://example.com/real.png) | `right |\n",
        "| A | B |\n| --- | --- |\n| `a \\| b` | ![Real](https://example.com/real.png) |\n",
        "| `head | ![Real](https://example.com/real.png) |\n| --- | --- |\n| x | `foot |\n",
        '<img src="https://example.com/first.png" src="https://example.com/second.png">\n',
    ]
    for body in valid_bodies:
        packet = build_pr_merge_readiness_packet(
            pull_request=_base_pr(
                files=[{"path": "apps/workbench/packages/web/src/components/Sidebar.tsx", "additions": 5, "deletions": 1}],
                body=body,
            ),
            repository="demo-org/demo-repo",
            expected_exact_head=f"42@{HEAD_OID}",
            reviewer_login="reviewer",
            review_threads={"complete": True, "total_count": 0, "unresolved_count": 0},
            source="fixture",
            wait_for_ci=False,
        )
        assert packet["ready"] is True, f"Expected ready=True for valid body={body!r}"
        assert packet["blocking_reasons"] == []
        assert packet["pr_body_visual_evidence"]["status"] == "present"
        assert packet["pr_body_visual_evidence"]["embedded_image_count"] == 1


def test_merge_readiness_handles_nested_links_and_type7_html_blocks() -> None:
    # Nested Markdown link invalidates the outer link per CommonMark §6.3, so the outer tail renders its image.
    # Type 7 HTML blocks suppress Markdown syntax until a blank line, allow raw <img>, and cannot interrupt paragraphs.
    valid_bodies = [
        '[outer [inner](https://example.com/in)](https://example.com/out "![Real](https://example.com/real.png)")\n',
        '[outer [inner][r]](https://example.com/out "![Real](https://example.com/real.png)")\n\n[r]: https://example.com/in\n',
        '<custom-note>\n<img src="https://example.com/yes.png">\n</custom-note>\n',
        "<custom-note>\n\n![Restored](https://example.com/restored.png)\n</custom-note>\n",
        "Intro paragraph\n<custom-note>\n![InPara](https://example.com/in-para.png)\n</custom-note>\n",
        "<custom-note> inline text\n![Rendered](https://example.com/inline-tag.png)\n",
    ]
    for body in valid_bodies:
        packet = build_pr_merge_readiness_packet(
            pull_request=_base_pr(
                files=[{"path": "apps/workbench/packages/web/src/components/Sidebar.tsx", "additions": 5, "deletions": 1}],
                body=body,
            ),
            repository="demo-org/demo-repo",
            expected_exact_head=f"42@{HEAD_OID}",
            reviewer_login="reviewer",
            review_threads={"complete": True, "total_count": 0, "unresolved_count": 0},
            source="fixture",
            wait_for_ci=False,
        )
        assert packet["ready"] is True, f"Expected ready=True for body={body!r}"
        assert packet["blocking_reasons"] == []
        assert packet["pr_body_visual_evidence"]["embedded_image_count"] == 1

    # Literal Markdown inside a Type 7 HTML block (no blank line) and valid outer links with fake title must fail closed.
    zero_image_bodies = [
        "<custom-note>\n![Literal](https://example.com/no.png)\n</custom-note>\n",
        "</custom-note>\n![Literal](https://example.com/no.png)\n",
        '[outer [not-a-link]](https://example.com/out "![Fake](https://example.com/fake.png)")\n',
        '[outer <https://example.com/in>](https://example.com/out "![Fake](https://example.com/fake.png)")\n',
    ]
    for body in zero_image_bodies:
        packet = build_pr_merge_readiness_packet(
            pull_request=_base_pr(
                files=[{"path": "apps/workbench/packages/web/src/components/Sidebar.tsx", "additions": 5, "deletions": 1}],
                body=body,
            ),
            repository="demo-org/demo-repo",
            expected_exact_head=f"42@{HEAD_OID}",
            reviewer_login="reviewer",
            review_threads={"complete": True, "total_count": 0, "unresolved_count": 0},
            source="fixture",
            wait_for_ci=False,
        )
        assert packet["ready"] is False, f"Expected ready=False for body={body!r}"
        assert "missing_ui_visual_evidence_in_pr_body" in packet["blocking_reasons"]
        assert packet["pr_body_visual_evidence"]["embedded_image_count"] == 0

    # Standalone <img> starts Type 7 HTML block: following Markdown line without blank is literal, raw <img> renders.
    assert extract_pr_body_image_refs(
        '<img src="https://example.com/a.png">\n![B](https://example.com/b.png)\n'
    ) == ["https://example.com/a.png"]
    assert extract_pr_body_image_refs(
        '<img src="https://example.com/a.png">\n<img src="https://example.com/b.png">\n'
    ) == ["https://example.com/a.png", "https://example.com/b.png"]

    # Empty-destination reference definitions (`[r]: <>`) are valid CommonMark §4.7 link targets:
    # inner full/collapsed/shortcut reference links (and empty inline links) invalidate outer links,
    # while empty-src images (`![Alt][r]` / `![Alt](<>)`) still produce zero valid screenshots.
    empty_ref_valid_bodies = [
        '[outer [inner][r]](https://example.com "![Window](https://example.com/window.png)")\n\n[r]: <>\n',
        '[outer [r][]](https://example.com "![Window](https://example.com/window.png)")\n\n[r]: <>\n',
        '[outer [r]](https://example.com "![Window](https://example.com/window.png)")\n\n[r]: <>\n',
        '[outer [inner]()](https://example.com "![Window](https://example.com/window.png)")\n',
        '[outer [inner][r]](https://example.com "![Window](https://example.com/window.png)")\n\n[r]: https://example.com/in\n',
    ]
    for body in empty_ref_valid_bodies:
        packet = build_pr_merge_readiness_packet(
            pull_request=_base_pr(
                files=[{"path": "apps/workbench/packages/web/src/components/Sidebar.tsx", "additions": 5, "deletions": 1}],
                body=body,
            ),
            repository="demo-org/demo-repo",
            expected_exact_head=f"42@{HEAD_OID}",
            reviewer_login="reviewer",
            review_threads={"complete": True, "total_count": 0, "unresolved_count": 0},
            source="fixture",
            wait_for_ci=False,
        )
        assert packet["ready"] is True, f"Expected ready=True for body={body!r}"
        assert packet["blocking_reasons"] == []
        assert packet["pr_body_visual_evidence"]["embedded_image_count"] == 1

    for empty_img_body in ("![Alt][r]\n\n[r]: <>\n", "![Alt](<>)\n"):
        packet = build_pr_merge_readiness_packet(
            pull_request=_base_pr(
                files=[{"path": "apps/workbench/packages/web/src/components/Sidebar.tsx", "additions": 5, "deletions": 1}],
                body=empty_img_body,
            ),
            repository="demo-org/demo-repo",
            expected_exact_head=f"42@{HEAD_OID}",
            reviewer_login="reviewer",
            review_threads={"complete": True, "total_count": 0, "unresolved_count": 0},
            source="fixture",
            wait_for_ci=False,
        )
        assert packet["ready"] is False
        assert "missing_ui_visual_evidence_in_pr_body" in packet["blocking_reasons"]
        assert packet["pr_body_visual_evidence"]["embedded_image_count"] == 0

    # Link inside an image's alt text also invalidates an enclosing outer link, preserving both images.
    assert extract_pr_body_image_refs(
        '[outer ![alt [inner](https://example.com/in)](https://example.com/img1.png)]'
        '(https://example.com/out "![img2](https://example.com/img2.png)")\n'
    ) == ["https://example.com/img1.png", "https://example.com/img2.png"]


def test_merge_readiness_passes_ui_pr_with_atx_and_setext_reference_screenshots() -> None:
    bodies = [
        (
            "## Visual Evidence\n"
            "[before]: https://example.com/before.png\n"
            "[after]: https://example.com/after.png\n\n"
            "![Before][before]\n"
            "![After][after]\n"
        ),
        (
            "Visual Evidence\n"
            "===\n"
            "[before]: https://example.com/before.png\n"
            "[after]: https://example.com/after.png\n\n"
            "![Before][before]\n"
            "![After][after]\n"
        ),
    ]
    for body in bodies:
        pr = _base_pr(
            files=[{"path": "apps/workbench/packages/web/src/components/Sidebar.tsx", "additions": 10, "deletions": 2}],
            body=body,
        )
        packet = build_pr_merge_readiness_packet(
            pull_request=pr,
            repository="demo-org/demo-repo",
            expected_exact_head=f"42@{HEAD_OID}",
            reviewer_login="reviewer",
            review_threads={"complete": True, "total_count": 0, "unresolved_count": 0},
            source="fixture",
            wait_for_ci=False,
        )
        assert packet["ready"] is True
        assert packet["blocking_reasons"] == []
        assert packet["pr_body_visual_evidence"]["status"] == "present"
        assert packet["pr_body_visual_evidence"]["embedded_image_count"] == 2


def test_merge_readiness_passes_ui_pr_with_reference_style_screenshots() -> None:
    pr = _base_pr(
        files=[{"path": "apps/workbench/packages/web/src/components/Sidebar.tsx", "additions": 10, "deletions": 2}],
        body=(
            "## Visual Evidence\n\n"
            "| Before | After |\n"
            "| --- | --- |\n"
            "| ![Before][before] | ![After][after] |\n\n"
            "[before]: https://example.com/before.png\n"
            "[after]: https://example.com/after.png\n"
        ),
    )
    packet = build_pr_merge_readiness_packet(
        pull_request=pr,
        repository="demo-org/demo-repo",
        expected_exact_head=f"42@{HEAD_OID}",
        reviewer_login="reviewer",
        review_threads={"complete": True, "total_count": 0, "unresolved_count": 0},
        source="fixture",
        wait_for_ci=False,
    )
    assert packet["ready"] is True
    assert packet["blocking_reasons"] == []
    assert packet["pr_body_visual_evidence"]["status"] == "present"
    assert packet["pr_body_visual_evidence"]["embedded_image_count"] == 2


def test_merge_readiness_blocks_ui_pr_without_embedded_screenshots_even_under_admin_bypass() -> None:
    pr = _base_pr(
        files=[{"path": "apps/workbench/packages/web/src/components/Sidebar.tsx", "additions": 10, "deletions": 2}],
        body="## Visual Evidence\nTested locally on desktop.",
    )
    packet = build_pr_merge_readiness_packet(
        pull_request=pr,
        repository="demo-org/demo-repo",
        expected_exact_head=f"42@{HEAD_OID}",
        reviewer_login="reviewer",
        review_threads={"complete": True, "total_count": 0, "unresolved_count": 0},
        source="fixture",
        wait_for_ci=False,
    )
    assert packet["ready"] is False
    assert "missing_ui_visual_evidence_in_pr_body" in packet["blocking_reasons"]
    assert packet["authority"]["admin_bypass_overrides_this_gate"] is False
    assert packet["pr_body_visual_evidence"]["status"] == "missing"
    assert packet["pr_body_visual_evidence"]["embedded_image_count"] == 0


def test_merge_readiness_passes_ui_pr_with_embedded_screenshots() -> None:
    pr = _base_pr(
        files=[{"path": "apps/workbench/packages/web/src/components/Sidebar.tsx", "additions": 10, "deletions": 2}],
        body=(
            "## Visual Evidence\n"
            "![Before](https://example.com/before.png)\n"
            "![After](https://example.com/after.png)\n"
        ),
    )
    packet = build_pr_merge_readiness_packet(
        pull_request=pr,
        repository="demo-org/demo-repo",
        expected_exact_head=f"42@{HEAD_OID}",
        reviewer_login="reviewer",
        review_threads={"complete": True, "total_count": 0, "unresolved_count": 0},
        source="fixture",
        wait_for_ci=False,
    )
    assert packet["ready"] is True
    assert packet["blocking_reasons"] == []
    assert packet["pr_body_visual_evidence"]["status"] == "present"
    assert packet["pr_body_visual_evidence"]["embedded_image_count"] == 2


def test_merge_readiness_non_ui_pr_and_omitted_body_fixture_remain_unblocked() -> None:
    non_ui = _base_pr(
        files=[{"path": "loopx/pr_review.py", "additions": 5, "deletions": 1}],
        body="Backend-only change.",
    )
    non_ui_packet = build_pr_merge_readiness_packet(
        pull_request=non_ui,
        repository="demo-org/demo-repo",
        expected_exact_head=f"42@{HEAD_OID}",
        reviewer_login="reviewer",
        review_threads={"complete": True, "total_count": 0, "unresolved_count": 0},
        source="fixture",
        wait_for_ci=False,
    )
    assert non_ui_packet["ready"] is True
    assert non_ui_packet["pr_body_visual_evidence"]["status"] == "not_required"

    omitted_body_pr = _base_pr(
        files=[{"path": "apps/workbench/packages/web/src/components/Sidebar.tsx", "additions": 5, "deletions": 1}],
        omit_body=True,
    )
    omitted_packet = build_pr_merge_readiness_packet(
        pull_request=omitted_body_pr,
        repository="demo-org/demo-repo",
        expected_exact_head=f"42@{HEAD_OID}",
        reviewer_login="reviewer",
        review_threads={"complete": True, "total_count": 0, "unresolved_count": 0},
        source="fixture",
        wait_for_ci=False,
    )
    assert omitted_packet["ready"] is True
    assert omitted_packet["pr_body_visual_evidence"]["status"] == "not_inspected"


def test_premerge_surface_classification_adds_first_screen_visual_evidence_hold(tmp_path: Path) -> None:
    classification = classify_premerge_surfaces(
        ["apps/workbench/packages/web/src/components/Sidebar.tsx"],
        repo_root=tmp_path,
    )
    assert "ui_presentation" in classification["surfaces"]
    holds = [h for h in classification["manual_holds"] if h["kind"] == "first_screen_visual_evidence"]
    assert len(holds) == 1
    assert holds[0]["path"] == "apps/workbench/packages/web/src/components/Sidebar.tsx"
    assert "before/after screenshots" in holds[0]["reason"]


def test_build_merge_readiness_direct_visual_evidence_block() -> None:
    visual = assess_pr_body_visual_evidence(
        "No screenshots yet",
        ["apps/workbench/packages/web/src/loopx/loopx.css"],
    )
    assert visual["status"] == "missing"
    readiness = build_merge_readiness(
        repository="demo-org/demo-repo",
        expected_exact_head=f"42@{HEAD_OID}",
        item={
            "number": 42,
            "head_oid": HEAD_OID,
            "state": "OPEN",
            "is_draft": False,
            "review_decision": "APPROVED",
            "merge_state": "CLEAN",
            "mergeability": "MERGEABLE",
            "review_conclusion": {"valid": True, "status": "valid", "state": "APPROVED", "verdict": "APPROVE"},
            "checks": {"total": 0, "counts": {}},
            "pr_body_visual_evidence": visual,
        },
        review_threads={"complete": True, "total_count": 0, "unresolved_count": 0},
        source="fixture",
        wait_for_ci=False,
    )
    assert readiness["ready"] is False
    assert readiness["blocking_reasons"] == ["missing_ui_visual_evidence_in_pr_body"]
