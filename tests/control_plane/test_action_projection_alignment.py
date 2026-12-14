from __future__ import annotations

import pytest

from loopx.state_projection import (
    _action_projection_compare_text,
    actions_are_projection_aligned,
    active_state_next_action_entries,
    next_action_projection_warning,
    state_action_projection_warning,
)


def test_inline_markdown_code_and_bold_align_with_plain_recommended_action() -> None:
    markdown_action = (
        "[P1] Run `loopx upgrade` and verify **Workbench** `127.0.0.1:8796` health"
    )
    plain_action = "Run loopx upgrade and verify Workbench 127.0.0.1:8796 health"

    assert actions_are_projection_aligned(markdown_action, plain_action) is True
    assert actions_are_projection_aligned(plain_action, markdown_action) is True
    assert (
        next_action_projection_warning(
            active_state_next_action=markdown_action,
            latest_run_recommended_action=plain_action,
        )
        is None
    )


def test_long_markdown_next_action_truncated_at_220_chars_aligns_without_false_warning() -> None:
    full_markdown = (
        "- [P1] 持续巡检上游全部 12 个开放 PR（#11054@`cccaaaab20` 已 `APPROVED` 待合入；"
        "#11048@`b9d2bfb826`、#11055@`210297fcc3`、#11088@`0f386a4a8a` 已推送待复审；"
        "#11083@`5498629636`、#11084@`ae369f619a`、#11087@`f45bbcffc7`、#11089@`557c5fe1e7`、"
        "#11090@`4cc56b7c06`、#11091@`97e0311ccb`、#11092@`245e4b9d23`、#11094@`d525e72760` "
        "待首轮评审）的评审与合入状态；按需在干净 worktree 修补验证推送，合入后升级本机验收。"
    )
    state_text = f"# Active Goal State\n\n## Next Action\n\n{full_markdown}\n"
    extracted = active_state_next_action_entries(state_text)
    assert len(extracted) == 1
    assert extracted[0].endswith("…")

    plain_run_action = full_markdown.removeprefix("- ").replace("`", "")
    assert actions_are_projection_aligned(extracted[0], plain_run_action) is True
    assert (
        next_action_projection_warning(
            active_state_next_action=extracted[0],
            latest_run_recommended_action=plain_run_action,
        )
        is None
    )


def test_truncation_mid_code_span_or_bold_span_still_aligns() -> None:
    # Simulate _compact_text cutting directly inside an inline code span and a bold span.
    truncated_code = (
        "[P1] Verify release activation lineage across `update_source.py`, "
        "`activation_qualification.py`, and `support_control_upgrade.py` before merging `0f386…"
    )
    full_plain = (
        "Verify release activation lineage across update_source.py, "
        "activation_qualification.py, and support_control_upgrade.py before merging 0f386a4a8a into main."
    )
    assert actions_are_projection_aligned(truncated_code, full_plain) is True

    truncated_bold = (
        "[P1] Complete end-to-end validation for **Workbench daemon** and **Desktop app** "
        "before promoting **release_20261214…"
    )
    full_bold_plain = (
        "Complete end-to-end validation for Workbench daemon and Desktop app "
        "before promoting release_20261214T042211Z to local users."
    )
    assert actions_are_projection_aligned(truncated_bold, full_bold_plain) is True


def test_bold_priority_prefix_and_double_backticks_normalize_cleanly() -> None:
    left = "**[P1]** Inspect ``loopx quota should-run`` payload for unscoped goals"
    right = "Inspect loopx quota should-run payload for unscoped goals"
    assert actions_are_projection_aligned(left, right) is True
    assert (
        state_action_projection_warning(
            {"active_state_next_action": left},
            agent_todo_summary=None,
            selected_action=right,
            work_lane_contract={
                "lane": "advancement_task",
                "reason_codes": ["open_agent_todo"],
            },
        )
        is None
    )


def test_genuinely_divergent_actions_still_emit_projection_warning() -> None:
    active = "[P1] Audit `voice-service.ts` idle polling and submit Workbench daemon fix"
    latest = "[P1] Migrate SQLite projection outbox schema to v2 and verify rollback"

    assert actions_are_projection_aligned(active, latest) is False
    warning = next_action_projection_warning(
        active_state_next_action=active,
        latest_run_recommended_action=latest,
    )
    assert warning is not None
    assert warning["kind"] == "next_action_projection_mismatch"
    assert warning["requires_state_writeback"] is True


def test_short_ellipsis_does_not_falsely_align_unrelated_actions() -> None:
    # Short intentional ellipsis (< 33 chars) must not strip trailing "…" to match unrelated prose.
    assert actions_are_projection_aligned("Fix bug…", "Fix bug in an unrelated subsystem") is False


@pytest.mark.parametrize(
    "sample",
    [
        "[P1] Run `loopx check` on **public** docs",
        "**[P2]** Verify ``nested_worktrees`` and `git worktree list` output",
        "[P1] Long truncated action covering `alpha`, `beta`, `gamma`, and `del…",
        "agent: Verify `a ** b` math expression without breaking operators",
        "todo_abc123: Check `foo_bar_baz` snake_case identifiers stay intact",
    ],
)
def test_compare_text_is_idempotent_and_preserves_snake_case_and_operators(sample: str) -> None:
    once = _action_projection_compare_text(sample)
    twice = _action_projection_compare_text(once)
    assert once == twice
    if "a ** b" in sample:
        assert "a ** b" in once
    if "foo_bar_baz" in sample:
        assert "foo_bar_baz" in once
