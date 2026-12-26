from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

from loopx.extensions.lark.managed_inbox_steering import (
    _extract_group_mention_image_attachments,
)


_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def test_extract_group_mention_image_attachments_downloads_and_fails_open(
    tmp_path: Path,
) -> None:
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
    session = {"adapter_kind": "codex_app_server"}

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
