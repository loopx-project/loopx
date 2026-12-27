"""Verify Python `loopx-lark` modules delegate cleanly to `@loopx/lark` without dual-language fallbacks."""

from __future__ import annotations

import json
import subprocess
import sys
from typing import Any

import pytest

from loopx.extensions.lark import outbound, periodic_report_request, provider
from loopx.extensions.lark.outbound import (
    LarkMention,
    LarkOutboundTextError,
    build_lark_mention_prefix,
    expected_lark_mention_identities,
    lark_member_identities,
    lark_provider_preview_matches_outbound,
    lark_readback_matches_outbound,
    normalize_lark_outbound_text,
    present_lark_conversation_text,
    safe_lark_plain_text_fallback,
    split_lark_outbound_text,
)
from loopx.extensions.ts_runtime import TsExtensionRuntimeUnavailableError, invoke_ts_module_export


def test_python_lark_modules_delegate_to_ts_package_with_zero_dual_language_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, str]] = []
    real_invoke = invoke_ts_module_export

    def spy(specifier: str, export_name: str, payload: object, **kwargs: Any) -> Any:
        calls.append((specifier, export_name))
        return real_invoke(specifier, export_name, payload, **kwargs)

    monkeypatch.setattr(outbound, "invoke_ts_module_export", spy)
    monkeypatch.setattr(periodic_report_request, "invoke_ts_module_export", spy)
    monkeypatch.setattr(provider, "invoke_ts_module_export", spy)

    provider.doctor_lark_provider()
    assert ("packages/loopx-lark/src/provider.ts", "doctor") in calls

    prefix = build_lark_mention_prefix([LarkMention("open_id", "ou_rev_9", "Reviewer Nine")])
    mention_text = f"{prefix} shipped slice"
    assert expected_lark_mention_identities(mention_text) == {"ou_rev_9": "open_id"}
    assert lark_member_identities({"items": [{"member_id": "ou_rev_9"}]}) == {"ou_rev_9"}
    assert normalize_lark_outbound_text(mention_text) == mention_text
    assert len(split_lark_outbound_text("a" * 1300, limit=700)) == 2
    assert safe_lark_plain_text_fallback("hi @bob\\nok") == "hi ＠bob\nok"
    assert present_lark_conversation_text("hi @bob") == "hi ＠bob"
    assert lark_provider_preview_matches_outbound(
        outbound_text=mention_text, payload={"api": [{"body": {"text": mention_text}}]}
    )
    assert lark_readback_matches_outbound(
        outbound_text=mention_text,
        message={
            "content": json.dumps({"text": "@_user_1 shipped slice"}),
            "mentions": [{"key": "@_user_1", "open_id": "ou_rev_9", "name": "Reviewer Nine"}],
        },
    )
    assert periodic_report_request._observed_at("1788670800000") == "2026-09-06T05:00:00Z"

    with pytest.raises(LarkOutboundTextError, match="literal @ mention"):
        normalize_lark_outbound_text("hello @alice")

    # Confirm hard subtraction: no Python fallback exists when TS runtime is unavailable.
    def unavailable(*_args: Any, **_kwargs: Any) -> Any:
        raise TsExtensionRuntimeUnavailableError("node unavailable")

    monkeypatch.setattr(outbound, "invoke_ts_module_export", unavailable)
    monkeypatch.setattr(periodic_report_request, "invoke_ts_module_export", unavailable)
    monkeypatch.setattr(provider, "invoke_ts_module_export", unavailable)

    with pytest.raises(TsExtensionRuntimeUnavailableError):
        normalize_lark_outbound_text("plain text")
    with pytest.raises(TsExtensionRuntimeUnavailableError):
        periodic_report_request._observed_at("2026-09-06T05:00:00Z")
    with pytest.raises(TsExtensionRuntimeUnavailableError):
        provider.doctor_lark_provider()


def test_markdown_card_is_utf8_encodable_at_title_body_and_footer_limits():
    from loopx.extensions.lark.ts_bridge import build_lark_markdown_reply_card

    suffix = "\n\n...truncated."
    title = "标" * 68 + "🚀"
    body = "文" * (3600 - len(suffix) - 1) + "🚀"
    footer = "尾" * 92 + "🚀"
    card = build_lark_markdown_reply_card(body + "x" * 20, title=title + "abcde", footer=footer + "abcde")
    encoded = json.dumps(card, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    assert len(encoded) < 28 * 1024
    assert card["header"]["title"]["content"] == title + "..."
    assert card["elements"][0]["text"]["content"] == body + suffix
    assert card["elements"][-1]["elements"][0]["content"] == footer + "..."


def test_private_project_page_renders_in_one_host_call_and_keeps_full_callback_identity(monkeypatch):
    from loopx.extensions import ts_runtime
    from loopx.extensions.lark import private_steward_triage as triage

    invoke = ts_runtime.call_ts_extension_host
    calls = []

    def record_call(verb, request, **kwargs):
        calls.append(verb)
        return invoke(verb, request, **kwargs)

    monkeypatch.setattr(ts_runtime, "call_ts_extension_host", record_call)
    ids = [f"demo-{i:02d}-" + "a" * 50 for i in range(13)]
    for count, offset, start, nav in [(13, 6, 6, ["0", "12"]), (7, 6, 6, ["0"]), (7, 12, 0, ["6"]), (0, 0, 0, [])]:
        calls.clear()
        action = {"operation": "projects", "focus": "todos", "offset": str(offset)}
        if count:
            action["goal"] = ids[0]
        record = {"request_ref": "request-1", "triage": {"action": action}}
        card = triage._render(None, record, {"context": {"goal_ids": ids[:count][::-1]}})
        assert calls == ["invoke"]
        assert not card["config"]["enable_forward"]
        assert card["header"]["title"]["content"] == "选择项目 · 任务速览"
        if count:
            assert card["elements"][0]["text"]["content"] == "当前：" + ids[0]
        buttons = [b for row in card["elements"] for b in row.get("actions", [])]
        values = [b["value"] for b in buttons]
        assert all(v["request"] == "request-1" and v["schema_version"] == triage.TRIAGE_CARD_ACTION for v in values)
        assert [v["goal"] for v in values if v.get("goal")] == ids[start:min(start + 6, count)]
        assert [v["offset"] for v in values if v["operation"] == "projects"] == nav
        assert [v["operation"] for v in values[-2:]] == ["query", "menu"]
        assert all(len(b["text"]["content"]) <= 36 for b in buttons)


def test_importing_private_triage_does_not_start_a_typescript_worker():
    subprocess.run([sys.executable, "-c", """
from unittest.mock import patch
from loopx.extensions import ts_runtime
with patch.object(ts_runtime, 'call_ts_extension_host', side_effect=AssertionError) as call:
    from loopx.extensions.lark import private_steward_triage
    call.assert_not_called()
"""], check=True, timeout=30)


@pytest.mark.parametrize("patch", [{"focus": "__proto__"}, {"offset": "-6"}, {"offset": "1"}])
def test_private_project_page_rejects_invalid_navigation(patch):
    from loopx.extensions.lark import private_steward_triage as triage

    action = {"operation": "projects", "focus": "all", **patch}
    record = {"request_ref": "request-1", "triage": {"action": action}}
    with pytest.raises(ValueError):
        triage._render(None, record, {"context": {"goal_ids": ["demo"]}})


def test_plain_reply_parts_survive_utf8_transport_at_the_default_split():
    first = "字" * 1189 + "🚀"
    parts = split_lark_outbound_text(first + "b" * 12)
    assert [part.encode("utf-8") for part in parts] == [
        ("(1/2) " + first).encode("utf-8"), b"(2/2) bbbbbbbbbbbb",
    ]
