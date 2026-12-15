"""The default Goal display name is a concise title, not a raw truncation.

Refs #10702: `derive_goal_display_name` is the creation-time default when no
explicit `--display-name` is given. These tests pin the independent title
semantics — first-sentence extraction, bounded truncation with an ellipsis,
public-safety retention, and the empty-input None contract — rather than
restating the implementation's constants.
"""

from __future__ import annotations

import pytest

from loopx.control_plane.projects.identity import (
    GOAL_DISPLAY_NAME_MAX_CHARS,
    derive_goal_display_name,
)
from loopx.control_plane.runtime.public_safety import public_safe_compact_text


MULTI_SENTENCE_GOAL = (
    "Fix the login bug. Then add regression tests for the session flow. "
    "Finally update the changelog and release notes."
)
# A first sentence deliberately longer than the 64-char title budget so the
# truncation path (word boundary + ellipsis) is exercised.
LONG_FIRST_SENTENCE = (
    "Optimize the import pipeline so that cold starts finish under two seconds "
    "without regressing the warm cache path"
)
LONG_FIRST_SENTENCE_GOAL = f"{LONG_FIRST_SENTENCE}. Afterwards write a benchmark report."


def test_none_and_blank_input_keep_none_contract() -> None:
    assert derive_goal_display_name(None) is None
    assert derive_goal_display_name("") is None
    assert derive_goal_display_name("   ") is None
    assert derive_goal_display_name(" \n\t ") is None


def test_short_goal_becomes_itself_with_collapsed_whitespace() -> None:
    assert derive_goal_display_name("Fix the login bug") == "Fix the login bug"
    assert (
        derive_goal_display_name("Fix   the\nlogin  bug. Then add tests.")
        == "Fix the login bug"
    )


def test_multi_sentence_goal_takes_first_sentence_only() -> None:
    assert derive_goal_display_name(MULTI_SENTENCE_GOAL) == "Fix the login bug"


def test_line_wraps_do_not_split_a_sentence_flow() -> None:
    # Titles read as prose: a soft line wrap inside a sentence must not split
    # the fragment, and separate lines without punctuation form one flow.
    assert derive_goal_display_name("Rotate the staging secrets\nThen rerun the soak") == (
        "Rotate the staging secrets Then rerun the soak"
    )


@pytest.mark.parametrize(
    ("goal_text", "expected"),
    [
        (
            "1. Fix the login bug\n2. Add regression tests",
            "Fix the login bug 2. Add regression tests",
        ),
        ("- fix auth\n- add tests", "fix auth - add tests"),
        ("10) Prepare the release checklist", "Prepare the release checklist"),
    ],
)
def test_leading_list_scaffolding_is_not_title_text(goal_text: str, expected: str) -> None:
    assert derive_goal_display_name(goal_text) == expected


def test_version_tokens_are_not_treated_as_sentence_ends() -> None:
    assert derive_goal_display_name("Upgrade loopx to v1.2. Then run migrations.") == (
        "Upgrade loopx to v1.2"
    )


def test_inner_numbered_markers_do_not_end_the_title() -> None:
    # "... bug 2. Add" is a numbered item, not a sentence end; the following
    # real sentence terminator is where the title stops.
    goal_text = "Fix the login bug 2. Add regression tests. Finally ship it"
    assert derive_goal_display_name(goal_text) == (
        "Fix the login bug 2. Add regression tests"
    )


def test_long_first_sentence_is_ellipsis_truncated_within_budget() -> None:
    title = derive_goal_display_name(LONG_FIRST_SENTENCE_GOAL)
    assert title is not None

    assert title.endswith("…")
    assert len(title) <= GOAL_DISPLAY_NAME_MAX_CHARS
    # The kept part is a prefix of the source sentence, and it ends at a word
    # boundary: the last kept word is complete in the source text.
    kept = title[:-1]
    assert LONG_FIRST_SENTENCE.startswith(kept)
    last_word = kept.rsplit(" ", 1)[-1]
    assert f" {last_word} " in f" {LONG_FIRST_SENTENCE} "
    # The title must never regress to the historical raw 132-char truncation.
    assert len(title) < 132


def test_unbroken_cjk_goal_is_hard_capped_with_ellipsis() -> None:
    cjk_goal = "持续优化登录链路的性能并且确保移动端和桌面端的用户都能在弱网环境下正常完成登录流程" * 2
    title = derive_goal_display_name(cjk_goal)
    assert title is not None
    assert title.endswith("…")
    assert len(title) <= GOAL_DISPLAY_NAME_MAX_CHARS
    assert cjk_goal.startswith(title[:-1])


def test_cjk_sentence_boundary_ends_the_title() -> None:
    assert derive_goal_display_name("修复登录问题。然后补充回归测试。") == "修复登录问题"


def test_word_boundary_trim_does_not_dangle_clause_punctuation() -> None:
    goal = (
        "Ship the billing refactor, verify the ledger totals, reconcile the "
        "pending invoices, and only then announce the maintenance window"
    )
    title = derive_goal_display_name(goal)
    assert title is not None
    assert title.endswith("…")
    assert len(title) <= GOAL_DISPLAY_NAME_MAX_CHARS
    assert title[-2] not in ",、，:：- \t"


def test_empty_fragment_falls_back_to_compacted_whole_text() -> None:
    # A prompt that opens with sentence punctuation yields no fragment; the
    # compacted whole text is kept instead of dropping the name entirely.
    goal_text = ". Start the preview server before the smoke suite"
    expected_fallback = public_safe_compact_text(
        goal_text, limit=GOAL_DISPLAY_NAME_MAX_CHARS
    )
    assert derive_goal_display_name(goal_text) == expected_fallback
    assert (
        derive_goal_display_name(goal_text) == ". Start the preview server before the smoke suite"
    )


def test_local_path_goal_text_still_yields_none() -> None:
    # Public-safety rejection is unchanged by title extraction.
    goal_text = "Fix the config at /Users/dev/credentials.txt then restart the service"
    assert derive_goal_display_name(goal_text) is None


def test_derivation_is_deterministic_and_model_free() -> None:
    for goal_text in (MULTI_SENTENCE_GOAL, LONG_FIRST_SENTENCE_GOAL, "Fix the login bug"):
        results = {derive_goal_display_name(goal_text) for _ in range(3)}
        assert len(results) == 1
        title = results.pop()
        assert title is not None
        assert len(title) <= GOAL_DISPLAY_NAME_MAX_CHARS


def test_issue_reported_shape_stays_within_title_budget() -> None:
    # The issue's report: 100+ characters of raw truncated input ending in "…"
    # on the dashboard. Any multi-sentence prompt now derives at most
    # GOAL_DISPLAY_NAME_MAX_CHARS characters.
    long_prompt = MULTI_SENTENCE_GOAL + " " + ("Also coordinate with the on-call rotation. " * 4)
    assert len(long_prompt) > 200
    assert derive_goal_display_name(long_prompt) == "Fix the login bug"
