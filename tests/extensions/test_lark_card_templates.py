from __future__ import annotations

import json
from pathlib import Path

import pytest

from loopx.cli import main as cli_main
from loopx.extensions.lark.goal_channel_message_delivery import message_card_matches
from loopx.extensions.lark.presentation import (
    PRESET_CARD_TEMPLATES,
    get_preset_card_template,
    list_preset_card_templates,
    render_preset_card_template,
)
from loopx.extensions.lark.presentation.card_templates import sanitize_lark_md_text


def test_catalog_exposes_four_default_presets_and_examples_render_cleanly():
    catalog = list_preset_card_templates(include_examples=True)
    ids = [item["template_id"] for item in catalog]
    assert ids == [
        "human_review_closed_loop",
        "incident_feedback_summary",
        "milestone_progress_digest",
        "approval_escalation_alert",
    ]
    for template_id, spec in PRESET_CARD_TEMPLATES.items():
        fetched = get_preset_card_template(template_id)
        assert fetched.template_id == template_id
        card = render_preset_card_template(template_id, spec.example_payload)
        assert card["config"]["wide_screen_mode"] is True
        assert card["header"]["template"] == spec.header_template
        assert card["header"]["title"]["tag"] == "plain_text"
        assert isinstance(card["elements"], list) and len(card["elements"]) >= 2
        assert message_card_matches({"body": {"content": json.dumps(card, ensure_ascii=False)}}, card)


def test_human_review_closed_loop_renders_four_stage_loop_and_scoped_mentions():
    card = render_preset_card_template(
        "human_review_closed_loop",
        {
            "title": "Review Gate · 1 Ready / 1 Staging",
            "mentions": [{"open_id": "ou_reviewer_1", "name": "Reviewer One"}],
            "sections": [
                {
                    "heading": "1. Ready for CR",
                    "items": [
                        {
                            "id": "!101",
                            "title": "Reject unexecuted <invoke>/<tool_call> markup",
                            "url": "https://example.com/repo/merge_requests/101",
                            "status": "Ready · `checkReviewPassed`",
                            "ci": "4/4 CI passed",
                            "cause": "Terminal <invoke> XML tags leaked when finish=stop.",
                            "change": "Classify unfenced terminal tool XML as failed result.",
                            "outcome": "5/5 replay scenarios green; 4/4 CI passed.",
                            "boundary": "Verified offline + CI; not yet observed on production traffic.",
                        }
                    ],
                },
                {
                    "heading": "2. Staging Replay Pending",
                    "mentions": ["ou_lane_owner_1"],
                    "items": [
                        {
                            "id": "!102",
                            "title": "Draft routing guardrail",
                            "cause": "Negated handoff requests were misrouted.",
                            "change": "Added negation guard before handoff trigger.",
                            "outcome": "6/6 counterexamples fixed offline.",
                            "boundary": "Pending staging lane replay before CR.",
                        }
                    ],
                },
            ],
        },
    )
    encoded = json.dumps(card, ensure_ascii=False)
    assert "<at id=ou_reviewer_1></at>" in encoded
    assert "<at id=ou_lane_owner_1></at>" in encoded
    assert "前因（问题与事件）" in encoded
    assert "改动（根因修复）" in encoded
    assert "后果（已验证）" in encoded
    assert "边界与审阅重点" in encoded
    # Raw XML tags are rewritten so Feishu lark_md does not silently strip them.
    assert "<invoke>" not in encoded
    assert "＜invoke＞" in encoded
    # Nested backticks are stripped inside inline code badges.
    assert "``" not in encoded


def test_sanitize_lark_md_preserves_at_tags_while_escaping_raw_xml():
    text = "<at id=ou_abc123></at> saw <tool_call> and </invoke> in output"
    cleaned = sanitize_lark_md_text(text)
    assert "<at id=ou_abc123></at>" in cleaned
    assert "<tool_call>" not in cleaned
    assert "</invoke>" not in cleaned
    assert "＜tool_call＞" in cleaned
    assert "＜/invoke＞" in cleaned


def test_preset_validation_rejects_unknown_template_and_missing_required_fields():
    with pytest.raises(ValueError, match="unknown preset card template"):
        render_preset_card_template("nonexistent_template", {})

    with pytest.raises(ValueError, match="requires non-empty 'sections' or 'items'"):
        render_preset_card_template("human_review_closed_loop", {"title": "Empty"})

    with pytest.raises(ValueError, match="findings"):
        render_preset_card_template(
            "incident_feedback_summary",
            {"title": "Postmortem", "summary": "Summary only"},
        )

    with pytest.raises(ValueError, match="requested_action"):
        render_preset_card_template(
            "approval_escalation_alert",
            {"title": "Alert", "blocker": "Blocked on release gate"},
        )


def test_cli_card_templates_list_describe_and_render(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    assert cli_main(["lark-inbox", "card-templates", "list", "--format", "json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed["ok"] is True
    assert listed["action"] == "list"
    assert len(listed["templates"]) == 4

    assert (
        cli_main(
            [
                "lark-inbox",
                "card-templates",
                "describe",
                "--template",
                "incident_feedback_summary",
                "--format",
                "json",
            ]
        )
        == 0
    )
    described = json.loads(capsys.readouterr().out)
    assert described["template"]["template_id"] == "incident_feedback_summary"
    assert "example_payload" in described["template"]

    payload_file = tmp_path / "payload.json"
    out_file = tmp_path / "rendered-card.json"
    payload_file.write_text(
        json.dumps(PRESET_CARD_TEMPLATES["milestone_progress_digest"].example_payload, ensure_ascii=False),
        encoding="utf-8",
    )
    assert (
        cli_main(
            [
                "lark-inbox",
                "card-templates",
                "render",
                "--template",
                "milestone_progress_digest",
                "--payload-file",
                str(payload_file),
                "--out",
                str(out_file),
                "--format",
                "json",
            ]
        )
        == 0
    )
    rendered = json.loads(capsys.readouterr().out)
    assert rendered["ok"] is True
    assert rendered["output_path"] == str(out_file)
    written = json.loads(out_file.read_text(encoding="utf-8"))
    assert written == rendered["card"]
    assert written["header"]["template"] == "green"


def test_human_review_card_preserves_all_four_closed_loop_sections_under_long_cause() -> None:
    """Long cause text must be bounded per section so change, outcome, and boundary are never truncated away."""
    short_card = render_preset_card_template(
        "human_review_closed_loop",
        {
            "title": "审核卡片长度测试",
            "items": [
                {
                    "id": "PR #1",
                    "title": "短前因对照",
                    "cause": "短前因说明。",
                    "change": "精准根因改动。",
                    "outcome": "离线回归全绿。",
                    "boundary": "未连接线上生产环境。",
                }
            ],
        },
    )
    long_card = render_preset_card_template(
        "human_review_closed_loop",
        {
            "title": "审核卡片长度测试",
            "items": [
                {
                    "id": "PR #1",
                    "title": "长前因截断保护",
                    "cause": "前因详情" * 1000,
                    "change": "精准根因改动。",
                    "outcome": "离线回归全绿。",
                    "boundary": "未连接线上生产环境。",
                }
            ],
        },
    )
    for card in (short_card, long_card):
        rendered_text = json.dumps(card, ensure_ascii=False)
        assert "前因（问题与事件）" in rendered_text
        assert "改动（根因修复）" in rendered_text and "精准根因改动。" in rendered_text
        assert "后果（已验证）" in rendered_text and "离线回归全绿。" in rendered_text
        assert "边界与审阅重点" in rendered_text and "未连接线上生产环境。" in rendered_text


def test_milestone_progress_digest_accepts_numeric_zero_and_rejects_empty_or_bool() -> None:
    """Numeric 0 is a valid metric value (e.g. 0 blockers), while None/empty/bool remain rejected."""
    card = render_preset_card_template(
        "milestone_progress_digest",
        {
            "title": "里程碑进度",
            "summary": "本周阻塞归零。",
            "metrics": [
                {"label": "当前阻塞数", "value": 0},
                {"label": "已合入 PR", "value": 1},
                {"label": "待修复红灯", "value": "0"},
            ],
            "completed": ["完成全量回归。"],
        },
    )
    text = json.dumps(card, ensure_ascii=False)
    assert "当前阻塞数**：`0`" in text
    assert "已合入 PR**：`1`" in text
    assert "待修复红灯**：`0`" in text

    for invalid_value in (None, "", "   ", True, False, float("nan"), float("inf"), [1, 2], {"remaining": 0}):
        with pytest.raises(ValueError):
            render_preset_card_template(
                "milestone_progress_digest",
                {
                    "title": "里程碑进度",
                    "summary": "无效指标。",
                    "metrics": [{"label": "阻塞", "value": invalid_value}],
                    "completed": ["完成。"],
                },
            )


def test_milestone_progress_digest_cli_rejects_malformed_metrics_and_container_values() -> None:
    """CLI must exit non-zero on dict metrics or container values, while accepting valid list with numeric 0."""
    import subprocess
    import sys

    def _run_render(payload: dict) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "loopx.cli",
                "--format",
                "json",
                "lark-inbox",
                "card-templates",
                "render",
                "--template",
                "milestone_progress_digest",
                "--payload-json",
                json.dumps(payload, ensure_ascii=False),
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    valid = _run_render({
        "title": "Gate",
        "summary": "Progress",
        "metrics": [{"label": "remaining", "value": 0}],
    })
    assert valid.returncode == 0, valid.stderr
    assert "remaining**：`0`" in valid.stdout

    for bad_payload in (
        {"title": "Gate", "summary": "Progress", "metrics": {"remaining": 0}},
        {"title": "Gate", "summary": "Progress", "metrics": "remaining=0"},
        {"title": "Gate", "summary": "Progress", "metrics": [{"label": "remaining", "value": [0]}]},
        {"title": "Gate", "summary": "Progress", "metrics": [{"label": "remaining", "value": {"n": 0}}]},
        {"title": "Gate", "summary": "Progress", "completed": {"item": "done"}},
    ):
        rejected = _run_render(bad_payload)
        assert rejected.returncode != 0, f"expected non-zero for {bad_payload}, got stdout={rejected.stdout}"
