from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import pytest

from loopx.capabilities.native_chat.codex_adapter import start_attachment_turn
from loopx.chat.ark_ma_chat_adapter import ArkMaChatAdapter
from loopx.control_plane.turn_driver.ark_ma_http_transport import ArkMaHttpClient
from loopx.extensions.lark.managed_inbox_steering import (
    _extract_group_mention_image_attachments,
)


_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
_TINY_PNG_B64 = base64.b64encode(_TINY_PNG).decode("ascii")


def test_ark_ma_http_transport_posts_image_content_blocks_before_text() -> None:
    posted_bodies: list[dict[str, Any]] = []

    class _StubClient(ArkMaHttpClient):
        def _request_json(self, method: str, path: str, *, body: Any = None, extra_headers: Any = None, deadline: Any = None) -> dict[str, Any]:
            if method == "POST" and path.endswith("/events"):
                posted_bodies.append(body)
                return {"data": [{"id": "evt-user-1"}]}
            raise AssertionError(f"unexpected call: {method} {path}")

    client = _StubClient(base_url="https://example.invalid/v1", environ={"ARK_API_KEY": "test-key"})
    anchor = client._post_user_message(
        quoted="sesn-test-1",
        text="Describe this image",
        session_thread_id=None,
        deadline=None,
        content_blocks=[
            {
                "type": "image",
                "source": {"type": "base64", "media_type": "image/png", "data": _TINY_PNG_B64},
            }
        ],
    )
    assert anchor == "evt-user-1"
    assert len(posted_bodies) == 1
    event = posted_bodies[0]["events"][0]
    assert event["type"] == "user.message"
    assert event["content"] == [
        {
            "type": "image",
            "source": {"type": "base64", "media_type": "image/png", "data": _TINY_PNG_B64},
        },
        {"type": "text", "text": "Describe this image"},
    ]


def test_ark_ma_adapter_and_start_attachment_turn_pass_normalized_image_blocks(tmp_path: Path) -> None:
    captured: list[dict[str, Any]] = []

    class _FakeHttpClient(ArkMaHttpClient):
        def send_turn_events(self, **kwargs: Any) -> list[dict[str, Any]]:
            captured.append(kwargs)
            return [
                {"id": "e1", "type": "agent.message", "content": [{"type": "text", "text": "Red"}]},
                {"id": "e2", "type": "session.status_idle", "stop_reason": {"type": "end_turn"}},
            ]

    adapter = ArkMaChatAdapter(
        work_dir=tmp_path,
        ark_agent_id="agent-demo",
        environment_id="env-demo",
        session_id="sesn-demo",
        client=_FakeHttpClient(base_url="https://example.invalid/v1", environ={"ARK_API_KEY": "test-key"}),
    )
    adapter._primed = True
    attachments = [
        {
            "id": "lark-image-1",
            "name": "image-1",
            "mime_type": "image/png",
            "data_url": f"data:image/png;base64,{_TINY_PNG_B64}",
            "size": len(_TINY_PNG),
        }
    ]
    session = {
        "session_id": "s1",
        "agent_id": "ark-managed-agent",
        "adapter_kind": "ark_managed_agent",
        "session_mode": "managed_runtime",
    }
    response = start_attachment_turn(
        adapter,
        session,
        {"origin": "lark"},
        "Check screenshot [图片 1]",
        lambda _k, _p: None,
        attachments,
    )
    assert response["message"] == "Red"
    assert len(captured) == 1
    assert captured[0]["content_blocks"] == [
        {
            "type": "image",
            "source": {"type": "base64", "media_type": "image/png", "data": _TINY_PNG_B64},
        }
    ]


def test_ark_ma_start_turn_with_attachments_rejects_invalid_data_url(tmp_path: Path) -> None:
    adapter = ArkMaChatAdapter(
        work_dir=tmp_path,
        ark_agent_id="agent-demo",
        environment_id="env-demo",
        session_id="sesn-demo",
        client=ArkMaHttpClient(base_url="https://example.invalid/v1", environ={"ARK_API_KEY": "test-key"}),
    )
    with pytest.raises(ValueError, match="image attachment"):
        adapter.start_turn_with_attachments(
            "bad",
            None,
            [{"id": "bad", "name": "bad", "mime_type": "image/png", "data_url": "not-a-data-url"}],
        )


def test_extract_group_mention_image_attachments_downloads_and_fails_open(tmp_path: Path) -> None:
    inbox_dir = tmp_path / ".loopx" / "inbox" / "lark"
    inbox_dir.mkdir(parents=True)
    cfg_path = tmp_path / "route.json"
    cfg_path.write_text(
        json.dumps(
            {
                "schema_version": "lark_event_inbox_config_v0",
                "enabled": True,
                "inbox_dir": ".loopx/inbox/lark",
                "capture_scope": "configured_chat_all",
                "reply": {
                    "enabled": True,
                    "sender_profile": "bot-profile",
                    "sender_identity": "bot",
                    "bot_display_name": "Fixture Bot",
                    "chat_id": "oc_synthetic_group",
                },
            }
        ),
        encoding="utf-8",
    )
    session = {"adapter_kind": "ark_managed_agent"}

    # 1. Text-only message skips resource download entirely.
    calls: list[list[str]] = []
    text_item = {"message_id": "om_text", "attachment_count": 0, "content": "@Bot hello world"}
    out_item, out_att = _extract_group_mention_image_attachments(
        text_item,
        project=tmp_path,
        config_path=cfg_path,
        session=session,
        runner=lambda args, cwd=None: calls.append(list(args)) or {"returncode": 0, "stdout": "{}"},
    )
    assert out_item is text_item
    assert out_att is None
    assert calls == []

    # 2. Group mention with embedded ![Image](img_...) downloads PNGs even when attachment_count=0 & message_type=None.
    def ok_runner(args: list[str], cwd: Path | None = None) -> dict[str, Any]:
        calls.append(list(args))
        out_idx = args.index("--output") + 1
        target = (cwd or tmp_path) / args[out_idx]
        target.write_bytes(_TINY_PNG)
        return {"returncode": 0, "stdout": json.dumps({"ok": True, "data": {"saved_path": str(target)}})}

    img_item = {
        "message_id": "om_with_imgs",
        "message_type": None,
        "attachment_count": 0,
        "content": "@Bot update tab style ![Image](img_v3_alpha) ![Image](img_v3_beta)",
    }
    updated_item, attachments = _extract_group_mention_image_attachments(
        img_item,
        project=tmp_path,
        config_path=cfg_path,
        session=session,
        runner=ok_runner,
    )
    assert attachments is not None
    assert len(attachments) == 2
    assert all(row["mime_type"] == "image/png" for row in attachments)
    assert "[图片 1]" in str(updated_item["content"])
    assert "[图片 2]" in str(updated_item["content"])
    assert updated_item["attachment_count"] == 2
    assert len(calls) == 2

    # 3. Download failure fails open to text-only without raising.
    fallback_item, fallback_att = _extract_group_mention_image_attachments(
        img_item,
        project=tmp_path,
        config_path=cfg_path,
        session=session,
        runner=lambda args, cwd=None: {"returncode": 1, "stdout": json.dumps({"ok": False})},
    )
    assert fallback_item is img_item
    assert fallback_att is None
