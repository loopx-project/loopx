#!/usr/bin/env python3
"""A retried chat-root report must preserve the verified prefix and every link."""

from __future__ import annotations

from functools import partial
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from loopx.extensions.lark.inbox_reply import send_lark_inbox_message
from loopx.extensions.lark.managed_session_reports import (
    deliver_managed_session_report_to_lark,
    read_managed_session_report_lark_receipt,
)


def main() -> None:
    chat = "oc_report_fixture"
    bot = "Report Fixture"
    links = [f"[Item {i}](https://example.org/items/{i})" for i in range(205)]
    text = "\n".join(f"- {link} " + '检查 "内容" 🚦' * 16 for link in links)
    messages = {}
    keys = set()
    reads = set()
    unreadable = {"om_report_2"}

    def provider(args):
        if args[3:6] == ["auth", "status", "--verify"]:
            payload = {"identities": {"bot": {"available": True, "verified": True, "appName": bot}}}
        elif args[3:6] == ["im", "chats", "get"]:
            payload = {}
        elif "+messages-send" in args:
            assert args[args.index("--chat-id") + 1] == chat
            assert args[args.index("--msg-type") + 1] == "post"
            content = args[args.index("--content") + 1]
            key = args[args.index("--idempotency-key") + 1]
            body = {"msg_type": "post", "content": content, "uuid": key, "receive_id": chat}
            if "--dry-run" in args:
                payload = {"api": [{"body": body}]}
            else:
                assert len(json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()) <= 30_000
                assert key not in keys, "sent an already attempted post"
                keys.add(key)
                mid = f"om_report_{len(messages) + 1}"
                messages[mid] = {"message_id": mid, "chat_id": chat, "msg_type": "post",
                                 "body": {"content": json.loads(content)}}
                payload = {"message_id": mid}
        elif "+messages-mget" in args:
            mid = args[args.index("--message-ids") + 1]
            reads.add(mid)
            if mid in unreadable:
                return {"returncode": 1, "stdout": ""}
            payload = {"items": [messages[mid]]}
        else:
            raise AssertionError("unexpected provider operation")
        return {"returncode": 0, "stdout": json.dumps(payload)}

    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        config = root / "inbox.json"
        config.write_text(json.dumps({
            "schema_version": "lark_event_inbox_config_v0", "enabled": True,
            "inbox_dir": ".loopx/inbox/feedback", "capture_scope": "configured_chat_all",
            "reply": {"enabled": True, "sender_profile": "report-fixture", "sender_identity": "bot",
                      "bot_display_name": bot, "chat_id": chat, "received_reaction_emoji": ""},
        }), encoding="utf-8")

        deliver = partial(
            deliver_managed_session_report_to_lark,
            folder=root, window_id="daily", generation_id="one", body=text,
            target={"project": root, "config_path": config, "route_key": "updates"},
            sender=partial(send_lark_inbox_message, runner=provider),
        )
        interrupted = deliver()
        assert not interrupted["ok"] and len(messages) == 2
        # The in-flight post is readable again, but the earlier proof is now missing.
        unreadable.clear()
        unreadable.add("om_report_1")
        blocked = deliver()
        assert not blocked["ok"] and len(messages) == 2
        assert read_managed_session_report_lark_receipt(root) is None
        unreadable.clear()
        reads.clear()
        complete = deliver()
        count = len(messages)
        assert complete["ok"] and count > 2
        assert reads == set(messages), "recovery must verify both the prefix and the tail"
        assert complete["receipt"]["delivery_part_count"] == count
        replay = deliver()
        assert replay["reused"] and replay["receipt"] == complete["receipt"] and len(messages) == count
        parts = []
        for i, message in enumerate(messages.values(), 1):
            post = message["body"]["content"]["zh_cn"]["content"][0][0]["text"]
            label, content = post.split("\n\n", 1)
            assert label == f"（{i}/{count}）"
            parts.append(content)
        assert all(any(link in part for part in parts) for link in links)
        # The sender trims trailing whitespace. A new post starting a list
        # row supplies the line break, while a mid-row cut supplies none.
        restored = parts[0]
        for part in parts[1:]:
            if part.startswith("- [Item ") and not restored.endswith("\n"):
                restored += "\n"
            restored += part
        assert restored == text, "report truncated, duplicated, or reordered"


if __name__ == "__main__":
    main()
