"""Verify Python `loopx-lark` modules delegate cleanly to `@loopx/lark` without dual-language fallbacks."""

from __future__ import annotations

import json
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
