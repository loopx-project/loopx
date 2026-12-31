"""Tests for the shared Lark conversation interaction layer and managed steering UX."""

from __future__ import annotations

import json
import time
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from loopx.capabilities.native_chat.managed_goal_continuation import advance_idle_session
from loopx.capabilities.native_chat.steward_managed_mode import ManagedSessionTurn
from loopx.extensions.lark import goal_topic_runtime
from loopx.extensions.lark import managed_inbox_steering as steering
from loopx.extensions.lark.conversation_interaction import (
    authorized_continuation_reply_routes,
    deliver_lark_markdown_reply,
    format_lark_markdown_reply,
    format_steering_feedback_text,
    steering_feedback_finalizes_reactions,
)
from loopx.extensions.lark.event_inbox import (
    acknowledge_lark_event_inbox,
    ingest_lark_event_inbox,
    is_lark_event_inbox_processed,
)


class _FakeLarkRunner:
    """Deterministic `lark-cli` runner tracking reactions and Markdown `post` replies."""

    def __init__(self, *, bot_name: str = "Context Bot") -> None:
        self.bot_name = bot_name
        self.calls: list[list[str]] = []
        self.created_reactions: list[tuple[str, str, str]] = []
        self.deleted_reactions: list[tuple[str, str]] = []
        self.active_reactions: dict[str, list[dict[str, Any]]] = {}
        self.fail_onit_delete = False
        self.fail_readback = False
        self.sent_replies: list[dict[str, Any]] = []
        self._messages: dict[str, dict[str, Any]] = {}
        self._seq = 0

    def __call__(self, args: Sequence[str]) -> dict[str, Any]:
        call = list(args)
        self.calls.append(call)
        if call[3:6] == ["auth", "status", "--verify"]:
            return {
                "returncode": 0,
                "stdout": json.dumps(
                    {
                        "identities": {
                            "bot": {
                                "available": True,
                                "verified": True,
                                "appName": self.bot_name,
                            }
                        }
                    }
                ),
                "stderr": "",
            }
        if call[3:6] == ["im", "chats", "get"]:
            return {"returncode": 0, "stdout": "{}", "stderr": ""}
        if call[3:6] == ["im", "reactions", "create"]:
            self._seq += 1
            message_id = call[call.index("--message-id") + 1]
            data = json.loads(call[call.index("--data") + 1])
            emoji = data["reaction_type"]["emoji_type"]
            reaction_id = f"react_{self._seq}_{emoji}"
            self.created_reactions.append((message_id, emoji, reaction_id))
            self.active_reactions.setdefault(message_id, []).append(
                {"reaction_id": reaction_id, "reaction_type": {"emoji_type": emoji}}
            )
            return {
                "returncode": 0,
                "stdout": json.dumps({"ok": True, "data": {"reaction_id": reaction_id}}),
                "stderr": "",
            }
        if call[3:6] == ["im", "reactions", "delete"]:
            message_id = call[call.index("--message-id") + 1]
            reaction_id = call[call.index("--reaction-id") + 1]
            if self.fail_onit_delete and "OnIt" in reaction_id:
                return {
                    "returncode": 1,
                    "stdout": "",
                    "stderr": "transient reaction delete failure",
                }
            self.deleted_reactions.append((message_id, reaction_id))
            self.active_reactions[message_id] = [
                row
                for row in self.active_reactions.get(message_id, [])
                if row.get("reaction_id") != reaction_id
            ]
            return {
                "returncode": 0,
                "stdout": json.dumps({"ok": True}),
                "stderr": "",
            }
        if call[3:6] == ["im", "reactions", "list"]:
            message_id = call[call.index("--message-id") + 1]
            return {
                "returncode": 0,
                "stdout": json.dumps(
                    {"ok": True, "data": {"items": list(self.active_reactions.get(message_id, []))}}
                ),
                "stderr": "",
            }
        if "+messages-reply" in call or "+messages-send" in call:
            msg_type = call[call.index("--msg-type") + 1] if "--msg-type" in call else "text"
            content = call[call.index("--content") + 1] if "--content" in call else ""
            if "--dry-run" in call:
                return {
                    "returncode": 0,
                    "stdout": json.dumps(
                        {"data": {"api": [{"body": {"msg_type": msg_type, "content": content}}]}},
                        ensure_ascii=False,
                    ),
                    "stderr": "",
                }
            self._seq += 1
            reply_id = f"om_reply_{self._seq}"
            text = ""
            if msg_type == "post" and content:
                parsed = json.loads(content)
                text = parsed["zh_cn"]["content"][0][0]["text"]
            source_id = (
                call[call.index("--message-id") + 1]
                if "--message-id" in call
                else None
            )
            chat_id = (
                call[call.index("--chat-id") + 1]
                if "--chat-id" in call
                else ("oc_group_b" if source_id and "_b" in source_id else "oc_group_a")
            )
            record = {
                "reply_id": reply_id,
                "source_message_id": source_id,
                "chat_id": chat_id,
                "msg_type": msg_type,
                "content": content,
                "text": text,
                "reply_in_thread": "--reply-in-thread" in call,
            }
            self.sent_replies.append(record)
            self._messages[reply_id] = {
                "message_id": reply_id,
                "chat_id": chat_id,
                "msg_type": msg_type,
                "content": text,
            }
            return {
                "returncode": 0,
                "stdout": json.dumps({"message_id": reply_id}),
                "stderr": "",
            }
        if "+messages-mget" in call:
            if self.fail_readback:
                return {"returncode": 1, "stdout": ""}
            message_id = call[call.index("--message-ids") + 1]
            row = self._messages.get(message_id)
            return {
                "returncode": 0,
                "stdout": json.dumps({"items": [row] if row else []}, ensure_ascii=False),
                "stderr": "",
            }
        raise AssertionError(f"unexpected lark-cli call: {call}")


def _write_multi_route_collector(project: Path) -> tuple[Path, Path, Path, Path]:
    cfg_dir = project / ".loopx" / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    inbox_a = cfg_dir / "inbox-a.json"
    inbox_b = cfg_dir / "inbox-b.json"
    inbox_ro = cfg_dir / "inbox-readonly.json"
    for path, route_key, chat_id, reply_enabled in (
        (inbox_a, "group_a", "oc_group_a", True),
        (inbox_b, "group_b", "oc_group_b", True),
        (inbox_ro, "group_readonly", "oc_group_ro", False),
    ):
        reply_cfg: dict[str, Any] = (
            {
                "enabled": True,
                "sender_profile": "context-bot",
                "sender_identity": "bot",
                "bot_display_name": "Context Bot",
                "bot_app_id": "cli_test",
                "chat_id": chat_id,
                "placement_policy": "source_thread",
                "received_reaction_emoji": "Get",
                "processing_reaction_emoji": "OnIt",
            }
            if reply_enabled
            else {
                "enabled": False,
                "chat_id": chat_id,
            }
        )
        path.write_text(
            json.dumps(
                {
                    "schema_version": "lark_event_inbox_config_v0",
                    "enabled": True,
                    "route_key": route_key,
                    "inbox_dir": f".loopx/inbox/{route_key}",
                    "capture_scope": "configured_chat_all",
                    "reply": reply_cfg,
                    "material_review": {"enabled": True, "drain_limit": 3},
                }
            ),
            encoding="utf-8",
        )
    collector = cfg_dir / "collector.json"
    collector.write_text(
        json.dumps(
            {
                "schema_version": "lark_event_collector_config_v1",
                "enabled": True,
                "service_name": "loopx-test-collector",
                "event_key": "im.message.receive_v1",
                "identity": "bot",
                "supervisor": "systemd",
                "consume_timeout": "30m",
                "lark_cli_bin": "lark-cli",
                "routes": [
                    {
                        "route_key": "group_a",
                        "chat_id": "oc_group_a",
                        "event_inbox_config": ".loopx/config/inbox-a.json",
                    },
                    {
                        "route_key": "group_b",
                        "chat_id": "oc_group_b",
                        "event_inbox_config": ".loopx/config/inbox-b.json",
                    },
                    {
                        "route_key": "group_readonly",
                        "chat_id": "oc_group_ro",
                        "event_inbox_config": ".loopx/config/inbox-readonly.json",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    return collector, inbox_a, inbox_b, inbox_ro


def test_shared_steering_feedback_matches_manager_goal_topic_runtime():
    route = {"session_id": "sess-1", "goal_id": "demo", "agent_id": "codex"}
    cases = [
        ({"action": "delivered"}, "delivered", None, False),
        ({"action": "unresolved"}, "unresolved", None, True),
        (
            {"action": "rejected", "error_code": "queue_steering_attachments_unavailable"},
            "rejected",
            "queue_steering_attachments_unavailable",
            True,
        ),
        (
            {"action": "rejected", "error_code": "live_steering_turn_mismatch"},
            "rejected",
            "live_steering_turn_mismatch",
            True,
        ),
        (
            {"action": "rejected", "error_code": "live_steering_turn_not_started"},
            "rejected",
            "live_steering_turn_not_started",
            True,
        ),
        (
            {"action": "rejected", "error_code": "live_steering_requires_active_turn"},
            "rejected",
            "live_steering_requires_active_turn",
            True,
        ),
        (
            {"action": "rejected", "error_code": "other_error"},
            "rejected",
            "other_error",
            True,
        ),
    ]
    for decision, action, error_code, expected_finalize in cases:
        manager_reply = goal_topic_runtime._steering_reply(route, decision)
        shared_text = format_steering_feedback_text(action=action, error_code=error_code)
        assert manager_reply["response_text"] == shared_text
        assert steering_feedback_finalizes_reactions(action=action) is expected_finalize

    assert format_steering_feedback_text(action="queued") == "已加入当前会话队列，当前回合完成后将自动处理。"
    assert steering_feedback_finalizes_reactions(action="queued") is False

    formatted, repairs = format_lark_markdown_reply("结论：\\n- 第一条\\n- 第二条")
    assert "\n- 第一条" in formatted
    assert repairs


def test_authorized_continuation_reply_routes_normalizes_single_and_multi():
    assert authorized_continuation_reply_routes(None) == ()
    assert authorized_continuation_reply_routes({"continuation_reply_route": "group_a"}) == ("group_a",)
    assert authorized_continuation_reply_routes(
        {"continuation_reply_routes": ["group_a", "group_b", "group_a"]}
    ) == ("group_a", "group_b")
    assert authorized_continuation_reply_routes(
        {"continuation_reply_route": "group_a", "continuation_reply_routes": ["group_b", "group_a"]}
    ) == ("group_b", "group_a")
    assert authorized_continuation_reply_routes(
        {"continuation_reply_route": "primary", "continuation_reply_routes": ["secondary"]}
    ) == ("primary", "secondary")


def test_live_steering_multi_route_reactions_receipt_and_completion_delivery(
    tmp_path: Path, monkeypatch
):
    project = tmp_path / "project"
    runtime = tmp_path / "runtime"
    project.mkdir()
    runtime.mkdir()
    collector, inbox_a, inbox_b, inbox_ro = _write_multi_route_collector(project)
    started = datetime.now(timezone.utc) - timedelta(seconds=5)
    now_ms = int(time.time() * 1000)

    ingest_lark_event_inbox(
        project=project,
        config_path=inbox_a,
        events=[
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": "evt_live_a",
                "message_id": "om_live_a",
                "route_key": "group_a",
                "chat_type": "group",
                "thread_id": "omt_thread_a",
                "sender_type": "user",
                "content": "@Context Bot prioritize regression fix",
                "mentions": [{"name": "Context Bot", "id": {"open_id": "cli_test"}}],
            }
        ],
        live_received_at_ms=now_ms,
        execute=True,
    )
    ingest_lark_event_inbox(
        project=project,
        config_path=inbox_b,
        events=[
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": "evt_live_b",
                "message_id": "om_live_b",
                "route_key": "group_b",
                "chat_type": "group",
                "thread_id": "omt_thread_b",
                "parent_id": "om_bot_prev",
                "sender_type": "user",
                "content": "Follow up on group B metrics",
                "reply_context_verified": True,
                "reply_to_bot": True,
            }
        ],
        live_received_at_ms=now_ms,
        execute=True,
    )
    ingest_lark_event_inbox(
        project=project,
        config_path=inbox_ro,
        events=[
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": "evt_live_ro",
                "message_id": "om_live_ro",
                "route_key": "group_readonly",
                "chat_type": "group",
                "sender_type": "user",
                "content": "@Context Bot should be ignored on read-only route",
                "mentions": [{"name": "Context Bot", "id": {"open_id": "cli_test"}}],
            }
        ],
        live_received_at_ms=now_ms,
        execute=True,
    )

    monkeypatch.setattr(steering, "native_goal_source", lambda _c, _g: (tmp_path / "reg.json", runtime))
    monkeypatch.setattr(
        steering,
        "resolve_goal_project_route",
        lambda **_kw: (
            {"control_plane": {"lark_event_inbox": {"enabled": True, "config_path": str(collector)}}},
            project,
            None,
        ),
    )
    monkeypatch.setattr(steering, "_resolve_lark_activation", lambda *_a, **_kw: {"ok": True})

    session = {
        "session_id": "sess-multi",
        "continue_goal": True,
        "managed_agent_id": "codex",
        "goal_id": "demo",
        "active_turn_id": "turn-live",
        "continuation_reply_route": "group_a",
        "continuation_reply_routes": ["group_a", "group_b", "group_readonly"],
    }
    turn = {
        "turn_id": "turn-live",
        "status": "running",
        "upstream_turn_id": "up-1",
        "started_at": started.isoformat(),
        "loopx_request": {
            "work_kind": "native_turn",
            "actor": {"session_id": "sess-multi", "agent_id": "codex", "goal_id": "demo"},
        },
    }

    receipts: set[str] = set()
    service = Mock()
    service.store.load_session.return_value = session
    service.store.turn_for_client.return_value = None
    service.store.steering_receipt.side_effect = lambda _sid, cid: (
        {"status": "delivered"} if cid in receipts else None
    )
    service.controller.coordination_runtime_root = runtime

    def _fake_steer(**kwargs):
        cid = kwargs["client_ingress_id"]
        if cid in receipts:
            return turn, False
        receipts.add(cid)
        return turn, True

    service.controller.steer_active_turn.side_effect = _fake_steer
    runner = _FakeLarkRunner()
    observations: dict[str, tuple[str, float, Any]] = {}

    steering.steer_running_inbox(service, session, turn, observations, runner=runner)

    # Both reply-enabled routes were steered; read-only route was ignored.
    assert service.controller.steer_active_turn.call_count == 2
    steered_messages = [call.kwargs["message"] for call in service.controller.steer_active_turn.call_args_list]
    assert any("om_live_a" in msg for msg in steered_messages)
    assert any("om_live_b" in msg for msg in steered_messages)
    assert not any("om_live_ro" in msg for msg in steered_messages)

    # Reactions: Get -> OnIt created on both om_live_a and om_live_b; Get deleted on OnIt transition;
    # OnIt MUST NOT be deleted yet because steering receipt uses finalize_reactions=False.
    created_pairs = [(mid, emoji) for mid, emoji, _rid in runner.created_reactions]
    assert ("om_live_a", "Get") in created_pairs
    assert ("om_live_a", "OnIt") in created_pairs
    assert ("om_live_b", "Get") in created_pairs
    assert ("om_live_b", "OnIt") in created_pairs
    assert not any(mid == "om_live_ro" for mid, _emoji, _rid in runner.created_reactions)
    assert not any("OnIt" in rid for _mid, rid in runner.deleted_reactions)

    # Immediate steering receipt sent in Markdown post with canonical Chinese copy.
    assert len(runner.sent_replies) == 2
    assert {r["source_message_id"] for r in runner.sent_replies} == {"om_live_a", "om_live_b"}
    assert all(r["text"] == "已送达当前回合。" for r in runner.sent_replies)
    assert all(r["msg_type"] == "post" for r in runner.sent_replies)

    # Repeat poll (even with empty observations) must not duplicate steering or receipts.
    steering.steer_running_inbox(service, session, turn, {}, runner=runner)
    assert service.controller.steer_active_turn.call_count == 2
    assert len(runner.sent_replies) == 2

    # Turn completes: shared layer delivers final Markdown post answer, clears OnIt, and ACKs both messages.
    results = steering.finalize_managed_inbox_mention_turn(
        service.controller,
        session=session,
        turn=turn,
        response="## 验证结果\n- Group A 回归已修复\n- Group B 指标已核对",
        runner=runner,
    )
    assert len(results) == 2
    assert all(row["delivered"] is True for row in results)
    assert len(runner.sent_replies) == 4
    final_replies = runner.sent_replies[2:]
    assert all(r["msg_type"] == "post" and "验证结果" in r["text"] for r in final_replies)

    # Both OnIt reactions cleaned up and both source messages ACKed.
    deleted_onit_mids = {mid for mid, rid in runner.deleted_reactions if "OnIt" in rid}
    assert deleted_onit_mids == {"om_live_a", "om_live_b"}
    assert is_lark_event_inbox_processed(project=project, config_path=inbox_a, message_id="om_live_a") is True
    assert is_lark_event_inbox_processed(project=project, config_path=inbox_b, message_id="om_live_b") is True

    # Calling finalize again is idempotent (no duplicate replies).
    assert (
        steering.finalize_managed_inbox_mention_turn(
            service.controller, session=session, turn=turn, response="second try", runner=runner
        )
        == []
    )
    assert len(runner.sent_replies) == 4


def test_idle_mention_delivery_no_double_reply_and_failure_cleanup(tmp_path: Path, monkeypatch):
    project = tmp_path / "project"
    runtime = tmp_path / "runtime"
    project.mkdir()
    runtime.mkdir()
    collector, inbox_a, inbox_b, _ = _write_multi_route_collector(project)
    ingest_lark_event_inbox(
        project=project,
        config_path=inbox_a,
        events=[
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": "evt_idle_1",
                "message_id": "om_idle_1",
                "route_key": "group_a",
                "chat_type": "group",
                "thread_id": "omt_1",
                "content": "@Context Bot summarize status",
                "mentions": [{"name": "Context Bot", "id": {"open_id": "cli_test"}}],
            },
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": "evt_idle_2",
                "message_id": "om_idle_2",
                "route_key": "group_a",
                "chat_type": "group",
                "thread_id": "omt_2",
                "content": "@Context Bot manual reply case",
                "mentions": [{"name": "Context Bot", "id": {"open_id": "cli_test"}}],
            },
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": "evt_idle_3",
                "message_id": "om_idle_3",
                "route_key": "group_a",
                "chat_type": "group",
                "thread_id": "omt_3",
                "content": "@Context Bot failed turn case",
                "mentions": [{"name": "Context Bot", "id": {"open_id": "cli_test"}}],
            },
        ],
        execute=True,
    )
    monkeypatch.setattr(steering, "native_goal_source", lambda _c, _g: (tmp_path / "reg.json", runtime))
    monkeypatch.setattr(
        steering,
        "resolve_goal_project_route",
        lambda **_kw: (
            {"control_plane": {"lark_event_inbox": {"enabled": True, "config_path": str(collector)}}},
            project,
            None,
        ),
    )
    monkeypatch.setattr(steering, "_resolve_lark_activation", lambda *_a, **_kw: {"ok": True})

    session = {
        "session_id": "sess-idle",
        "continue_goal": True,
        "managed_agent_id": "codex",
        "goal_id": "demo",
        "active_turn_id": None,
        "continuation_reply_routes": ["group_a", "group_b"],
    }
    actor = {
        "session_id": "sess-idle",
        "agent_id": "codex",
        "goal_id": "demo",
        "workspace_path": str(project),
    }

    enqueued_ids: set[str] = set()
    turn_counter = [0]
    service = Mock()
    service.store.load_session.return_value = session
    service.store.queued_turns.return_value = []
    service.store.turn_for_client.side_effect = lambda _sid, cid: (
        {"turn_id": "existing"} if cid in enqueued_ids else None
    )
    service.store.steering_receipt.return_value = None
    service.controller.coordination_runtime_root = runtime

    def _enqueue(**kwargs):
        turn_counter[0] += 1
        enqueued_ids.add(kwargs["client_turn_id"])
        return {"turn_id": f"turn-idle-{turn_counter[0]}", "origin": "lark"}, True

    service.controller.enqueue_turn.side_effect = _enqueue
    runner = _FakeLarkRunner()

    # Case 1: Normal idle mention -> Get -> OnIt -> Markdown post answer -> OnIt cleared + ACKed.
    turn1 = steering.deliver_idle_mention(service, actor, "group_a", runner=runner)
    assert turn1 is not None and turn1["turn_id"] == "turn-idle-1"
    assert ("om_idle_1", "Get") in [(m, e) for m, e, _ in runner.created_reactions]
    assert ("om_idle_1", "OnIt") in [(m, e) for m, e, _ in runner.created_reactions]
    res1 = steering.finalize_managed_inbox_mention_turn(
        service.controller, session=session, turn=turn1, response="**全部通过**", runner=runner
    )
    assert len(res1) == 1 and res1[0]["delivered"] is True
    assert len(runner.sent_replies) == 1 and runner.sent_replies[0]["text"] == "**全部通过**"
    assert is_lark_event_inbox_processed(project=project, config_path=inbox_a, message_id="om_idle_1") is True
    assert any(m == "om_idle_1" and "OnIt" in r for m, r in runner.deleted_reactions)

    # Case 2: Agent manually replied + ACKed during the Turn -> finalize MUST NOT double-reply.
    turn2 = steering.deliver_idle_mention(service, actor, "group_a", runner=runner)
    assert turn2 is not None and turn2["turn_id"] == "turn-idle-2"
    acknowledge_lark_event_inbox(
        project=project, config_path=inbox_a, message_ids=["om_idle_2"], execute=True
    )
    res2 = steering.finalize_managed_inbox_mention_turn(
        service.controller, session=session, turn=turn2, response="should not send again", runner=runner
    )
    assert len(res2) == 1 and res2[0]["status"] == "already_processed" and res2[0]["delivered"] is False
    assert len(runner.sent_replies) == 1  # Zero duplicate replies!
    assert any(m == "om_idle_2" and "OnIt" in r for m, r in runner.deleted_reactions)

    # Case 3: Failed / interrupted Turn -> cleans up OnIt without ACKing the source message.
    turn3 = steering.deliver_idle_mention(service, actor, "group_a", runner=runner)
    assert turn3 is not None and turn3["turn_id"] == "turn-idle-3"
    cleanup = steering.cleanup_failed_managed_inbox_mention_turn(
        service.controller, session=session, turn=turn3, runner=runner
    )
    assert len(cleanup) == 1 and cleanup[0]["status"] == "failed_cleaned"
    assert any(m == "om_idle_3" and "OnIt" in r for m, r in runner.deleted_reactions)
    assert is_lark_event_inbox_processed(project=project, config_path=inbox_a, message_id="om_idle_3") is False


def test_configure_continuation_and_advance_idle_session_multi_route(monkeypatch):
    # Test configure_continuation + inspect multi-route normalization and validation.
    stored: dict[str, Any] = {
        "session_id": "sess-1",
        "managed_agent_id": "codex",
        "goal_id": "demo",
        "continue_goal": False,
        "continuation_reply_route": None,
        "continuation_reply_routes": None,
    }
    controller = Mock()
    controller._session_adapter_lock.return_value.__enter__ = lambda _s: None
    controller._session_adapter_lock.return_value.__exit__ = lambda *_a: None
    controller.store.load_session.side_effect = lambda _sid: dict(stored)

    def _update(_sid, **changes):
        stored.update(changes)

    controller.store.update_session.side_effect = _update
    service = ManagedSessionTurn(controller)
    monkeypatch.setattr(service, "_request", lambda sid, aid, kind: {"sid": sid, "aid": aid, "kind": kind})
    monkeypatch.setattr(service, "admit", lambda _req: None)

    saved = service.configure_continuation(
        "sess-1",
        agent_id="codex",
        continue_goal=True,
        reply_routes=["group_a", "group_b", "group_a"],
    )
    assert saved["reply_route"] == "group_a"
    assert saved["reply_routes"] == ["group_a", "group_b"]
    assert stored["continuation_reply_route"] == "group_a"
    assert stored["continuation_reply_routes"] == ["group_a", "group_b"]

    with pytest.raises(ValueError, match="reply_routes"):
        service.configure_continuation(
            "sess-1", agent_id="codex", continue_goal=False, reply_routes=["group_a"]
        )

    # Test advance_idle_session passes all routes and delivers from group_b when group_a is quiet.
    guard_routes: list[tuple[str, ...]] = []
    monkeypatch.setattr(
        "loopx.capabilities.native_chat.managed_goal_continuation._should_run_guard",
        lambda _c, *, allowed_reply_routes, **_kw: (
            guard_routes.append(tuple(allowed_reply_routes))
            or {
                "should_run": True,
                "effective_action": "lark_inbox_reply_due",
                "automation_cadence_readback": {"eligibility": {"eligible_now": True}},
            }
        ),
    )
    attempted_routes: list[str] = []
    monkeypatch.setattr(
        steering,
        "deliver_idle_mention",
        lambda _svc, _actor, route: (
            attempted_routes.append(route)
            or ({"turn_id": "turn-from-b", "origin": "lark"} if route == "group_b" else None)
        ),
    )

    actor = {"session_id": "sess-1", "agent_id": "codex", "goal_id": "demo"}
    result = advance_idle_session(service, actor)
    assert result == {"turn_id": "turn-from-b", "origin": "lark"}
    assert guard_routes == [("group_a", "group_b")]
    assert attempted_routes == ["group_a", "group_b"]


def test_deliver_lark_markdown_reply_verifies_and_acknowledges(tmp_path: Path):
    project = tmp_path / "project"
    project.mkdir()
    _, inbox_a, _, _ = _write_multi_route_collector(project)
    ingest_lark_event_inbox(
        project=project,
        config_path=inbox_a,
        events=[
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": "evt_direct",
                "message_id": "om_direct_1",
                "route_key": "group_a",
                "chat_type": "group",
                "thread_id": "omt_direct",
                "content": "@Context Bot ping",
                "mentions": [{"name": "Context Bot", "id": {"open_id": "cli_test"}}],
            }
        ],
        execute=True,
    )
    runner = _FakeLarkRunner()
    res = deliver_lark_markdown_reply(
        project=project,
        config_path=inbox_a,
        message_id="om_direct_1",
        text="已完成：\\n- 项目一",
        finalize_reactions=True,
        acknowledge=True,
        runner=runner,
    )
    assert res["ok"] is True
    assert res["reply_verified"] is True
    assert res["source_acknowledged"] is True
    assert len(runner.sent_replies) == 1
    assert "\n- 项目一" in runner.sent_replies[0]["text"]
    assert is_lark_event_inbox_processed(project=project, config_path=inbox_a, message_id="om_direct_1") is True


def test_reconcile_recovers_after_crash_from_binding_or_core_steering_receipt(
    tmp_path: Path, monkeypatch
):
    project = tmp_path / "project"
    runtime = tmp_path / "runtime"
    project.mkdir()
    runtime.mkdir()
    collector, inbox_a, _, _ = _write_multi_route_collector(project)
    ingest_lark_event_inbox(
        project=project,
        config_path=inbox_a,
        events=[
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": "evt_recover_1",
                "message_id": "om_recover_1",
                "route_key": "group_a",
                "chat_type": "group",
                "thread_id": "omt_rec_1",
                "content": "@Context Bot crash after steer",
                "mentions": [{"name": "Context Bot", "id": {"open_id": "cli_test"}}],
            }
        ],
        execute=True,
    )
    monkeypatch.setattr(steering, "native_goal_source", lambda _c, _g: (tmp_path / "reg.json", runtime))
    monkeypatch.setattr(
        steering,
        "resolve_goal_project_route",
        lambda **_kw: (
            {"control_plane": {"lark_event_inbox": {"enabled": True, "config_path": str(collector)}}},
            project,
            None,
        ),
    )
    monkeypatch.setattr(steering, "_resolve_lark_activation", lambda *_a, **_kw: {"ok": True})

    session = {
        "session_id": "sess-recover",
        "continue_goal": True,
        "managed_agent_id": "codex",
        "goal_id": "demo",
        "active_turn_id": None,
        "continuation_reply_routes": ["group_a"],
    }
    actor = {
        "session_id": "sess-recover",
        "agent_id": "codex",
        "goal_id": "demo",
        "workspace_path": str(project),
    }
    completed_turn = {
        "turn_id": "turn-crashed-before-binding",
        "status": "completed",
        "response": "已恢复并补投最终结果。",
    }
    ingress = steering._mention_ingress_id("group_a", "om_recover_1")

    service = Mock()
    service.store.load_session.return_value = session
    service.store.queued_turns.return_value = []
    service.store.turn_for_client.return_value = None
    service.store.steering_receipt.side_effect = lambda _sid, cid: (
        {"status": "delivered", "active_turn_id": "turn-crashed-before-binding"}
        if cid == ingress
        else None
    )
    service.controller.coordination_runtime_root = runtime
    service.controller.store.load_session.return_value = session
    service.controller.store.load_turn.return_value = completed_turn

    runner = _FakeLarkRunner()
    # Even if process crashed after Core persisted steering_receipt and before
    # any binding file existed, deliver_idle_mention recovers delivery using the
    # completed Turn's response without enqueuing a duplicate Turn.
    assert steering.deliver_idle_mention(service, actor, "group_a", runner=runner) is None
    assert service.controller.enqueue_turn.call_count == 0
    assert len(runner.sent_replies) == 1
    assert runner.sent_replies[0]["text"] == "已恢复并补投最终结果。"
    assert is_lark_event_inbox_processed(project=project, config_path=inbox_a, message_id="om_recover_1") is True

    # Calling reconcile again is idempotent (no duplicate replies).
    assert steering.reconcile_pending_managed_inbox_deliveries(
        service.controller, session=session, runner=runner
    ) == []
    assert len(runner.sent_replies) == 1


def test_transient_reaction_delete_failure_persists_cleanup_pending_and_recovers(
    tmp_path: Path, monkeypatch
):
    project = tmp_path / "project"
    runtime = tmp_path / "runtime"
    project.mkdir()
    runtime.mkdir()
    collector, inbox_a, _, _ = _write_multi_route_collector(project)
    ingest_lark_event_inbox(
        project=project,
        config_path=inbox_a,
        events=[
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": "evt_cp_1_fail",
                "message_id": "om_cp_1_fail",
                "route_key": "group_a",
                "chat_type": "group",
                "thread_id": "omt_cp_1",
                "content": "@Context Bot failed turn reaction cleanup",
                "mentions": [{"name": "Context Bot", "id": {"open_id": "cli_test"}}],
            },
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": "evt_cp_2_acked",
                "message_id": "om_cp_2_acked",
                "route_key": "group_a",
                "chat_type": "group",
                "thread_id": "omt_cp_2",
                "content": "@Context Bot already acked reaction cleanup",
                "mentions": [{"name": "Context Bot", "id": {"open_id": "cli_test"}}],
            },
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": "evt_cp_3_delivered",
                "message_id": "om_cp_3_delivered",
                "route_key": "group_a",
                "chat_type": "group",
                "thread_id": "omt_cp_3",
                "content": "@Context Bot delivered reply reaction cleanup",
                "mentions": [{"name": "Context Bot", "id": {"open_id": "cli_test"}}],
            },
        ],
        execute=True,
    )
    monkeypatch.setattr(steering, "native_goal_source", lambda _c, _g: (tmp_path / "reg.json", runtime))
    monkeypatch.setattr(
        steering,
        "resolve_goal_project_route",
        lambda **_kw: (
            {"control_plane": {"lark_event_inbox": {"enabled": True, "config_path": str(collector)}}},
            project,
            None,
        ),
    )
    monkeypatch.setattr(steering, "_resolve_lark_activation", lambda *_a, **_kw: {"ok": True})

    session = {
        "session_id": "sess-cleanup-pending",
        "continue_goal": True,
        "managed_agent_id": "codex",
        "goal_id": "demo",
        "active_turn_id": None,
        "continuation_reply_routes": ["group_a"],
    }
    actor = {
        "session_id": "sess-cleanup-pending",
        "agent_id": "codex",
        "goal_id": "demo",
        "workspace_path": str(project),
    }

    enqueued_ids: set[str] = set()
    turns_by_id: dict[str, dict[str, Any]] = {}
    turn_counter = [0]
    service = Mock()
    service.store.load_session.return_value = session
    service.store.queued_turns.return_value = []
    service.store.turn_for_client.side_effect = lambda _sid, cid: (
        {"turn_id": "existing"} if cid in enqueued_ids else None
    )
    service.store.steering_receipt.return_value = None
    service.controller.coordination_runtime_root = runtime
    service.controller.store.load_session.return_value = session
    service.controller.store.load_turn.side_effect = lambda _sid, tid: turns_by_id.get(tid)

    def _enqueue(**kwargs):
        turn_counter[0] += 1
        tid = f"turn-cp-{turn_counter[0]}"
        enqueued_ids.add(kwargs["client_turn_id"])
        row = {"turn_id": tid, "origin": "lark", "status": "running"}
        turns_by_id[tid] = row
        return row, True

    service.controller.enqueue_turn.side_effect = _enqueue
    runner = _FakeLarkRunner()

    # 1. Failed Turn with transient OnIt delete failure -> persists cleanup_pending,
    #    no reply, no ACK; transport recovers -> reconcile deletes OnIt & marks terminal.
    turn_fail = steering.deliver_idle_mention(service, actor, "group_a", runner=runner)
    assert turn_fail is not None
    turns_by_id[turn_fail["turn_id"]]["status"] = "failed"
    runner.fail_onit_delete = True

    fail_cleanup = steering.cleanup_failed_managed_inbox_mention_turn(
        service.controller, session=session, turn=turn_fail, runner=runner
    )
    assert len(fail_cleanup) == 1
    assert fail_cleanup[0]["status"] == "cleanup_pending"
    assert fail_cleanup[0]["reaction_cleanup_verified"] is False
    assert any("OnIt" in r["reaction_id"] for r in runner.active_reactions.get("om_cp_1_fail", []))
    assert len(runner.sent_replies) == 0
    assert is_lark_event_inbox_processed(project=project, config_path=inbox_a, message_id="om_cp_1_fail") is False

    binding_fail = steering._load_delivery_binding(
        steering._delivery_binding_path(runtime, "sess-cleanup-pending", turn_fail["turn_id"])
    )
    assert binding_fail is not None
    assert binding_fail["entries"][0]["status"] == "cleanup_pending"
    assert binding_fail["entries"][0]["settled_status"] == "failed_cleaned"

    runner.fail_onit_delete = False
    recovered_fail = steering.reconcile_pending_managed_inbox_deliveries(
        service.controller, session=session, runner=runner
    )
    assert len(recovered_fail) == 1
    assert recovered_fail[0]["status"] == "failed_cleaned"
    assert recovered_fail[0]["reaction_cleanup_verified"] is True
    assert [r["reaction_type"]["emoji_type"] for r in runner.active_reactions.get("om_cp_1_fail", [])] == ["Get"]
    assert len(runner.sent_replies) == 0
    assert is_lark_event_inbox_processed(project=project, config_path=inbox_a, message_id="om_cp_1_fail") is False
    assert steering.reconcile_pending_managed_inbox_deliveries(
        service.controller, session=session, runner=runner
    ) == []

    # 2. Already-ACKed Turn with transient OnIt delete failure -> persists cleanup_pending,
    #    no duplicate reply; transport recovers -> reconcile deletes OnIt & marks terminal.
    turn_acked = steering.deliver_idle_mention(service, actor, "group_a", runner=runner)
    assert turn_acked is not None
    turns_by_id[turn_acked["turn_id"]]["status"] = "completed"
    turns_by_id[turn_acked["turn_id"]]["response"] = "manual reply already sent"
    acknowledge_lark_event_inbox(
        project=project, config_path=inbox_a, message_ids=["om_cp_2_acked"], execute=True
    )
    runner.fail_onit_delete = True

    acked_res = steering.finalize_managed_inbox_mention_turn(
        service.controller,
        session=session,
        turn=turn_acked,
        response="manual reply already sent",
        runner=runner,
    )
    assert len(acked_res) == 1
    assert acked_res[0]["status"] == "cleanup_pending"
    assert acked_res[0]["delivered"] is False
    assert acked_res[0]["reaction_cleanup_verified"] is False
    assert len(runner.sent_replies) == 0
    assert any("OnIt" in r["reaction_id"] for r in runner.active_reactions.get("om_cp_2_acked", []))

    binding_acked = steering._load_delivery_binding(
        steering._delivery_binding_path(runtime, "sess-cleanup-pending", turn_acked["turn_id"])
    )
    assert binding_acked is not None
    assert binding_acked["entries"][0]["status"] == "cleanup_pending"
    assert binding_acked["entries"][0]["settled_status"] == "already_processed"

    runner.fail_onit_delete = False
    recovered_acked = steering.reconcile_pending_managed_inbox_deliveries(
        service.controller, session=session, runner=runner
    )
    assert len(recovered_acked) == 1
    assert recovered_acked[0]["status"] == "already_processed"
    assert recovered_acked[0]["reaction_cleanup_verified"] is True
    assert [r["reaction_type"]["emoji_type"] for r in runner.active_reactions.get("om_cp_2_acked", [])] == ["Get"]
    assert len(runner.sent_replies) == 0
    assert steering.reconcile_pending_managed_inbox_deliveries(
        service.controller, session=session, runner=runner
    ) == []

    # 3. Completed Turn where Markdown post reply + ACK succeed, but OnIt delete fails
    #    transiently -> persists cleanup_pending (settled_status=delivered); transport
    #    recovers -> reconcile clears OnIt WITHOUT sending a duplicate reply!
    turn_deliv = steering.deliver_idle_mention(service, actor, "group_a", runner=runner)
    assert turn_deliv is not None
    turns_by_id[turn_deliv["turn_id"]]["status"] = "completed"
    turns_by_id[turn_deliv["turn_id"]]["response"] = "最终 Markdown 结果"
    runner.fail_onit_delete = True

    deliv_res = steering.finalize_managed_inbox_mention_turn(
        service.controller,
        session=session,
        turn=turn_deliv,
        response="最终 Markdown 结果",
        runner=runner,
    )
    assert len(deliv_res) == 1
    assert deliv_res[0]["status"] == "cleanup_pending"
    assert deliv_res[0]["delivered"] is True
    assert deliv_res[0]["reaction_cleanup_verified"] is False
    assert len(runner.sent_replies) == 1
    assert is_lark_event_inbox_processed(project=project, config_path=inbox_a, message_id="om_cp_3_delivered") is True
    assert any("OnIt" in r["reaction_id"] for r in runner.active_reactions.get("om_cp_3_delivered", []))

    runner.fail_onit_delete = False
    recovered_deliv = steering.reconcile_pending_managed_inbox_deliveries(
        service.controller, session=session, runner=runner
    )
    assert len(recovered_deliv) == 1
    assert recovered_deliv[0]["status"] == "delivered"
    assert recovered_deliv[0]["reaction_cleanup_verified"] is True
    assert [r["reaction_type"]["emoji_type"] for r in runner.active_reactions.get("om_cp_3_delivered", [])] == ["Get"]
    assert len(runner.sent_replies) == 1  # Zero duplicate replies!
    assert steering.reconcile_pending_managed_inbox_deliveries(
        service.controller, session=session, runner=runner
    ) == []


def test_managed_turn_admit_allows_inbox_steer_only_for_active_inbox_mention_turn(tmp_path: Path) -> None:
    from loopx.capabilities.native_chat.conversation_bindings import ChatConversationBindings

    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)
    valid_client_turn_id = "inbox." + ("a" * 64)
    valid_session_id = "0" * 32
    session = {
        "session_id": valid_session_id,
        "goal_id": "goal-demo",
        "managed_agent_id": "agent-demo",
        "managed_workspace_path": str(workspace),
        "agent_id": "pi",
        "adapter_kind": "oar_runtime",
        "executor_endpoint_id": "pi",
        "session_mode": "managed_runtime",
        "channel_id": "agent.agent-demo",
        "status": "busy",
        "active_turn_id": "turn-active-inbox",
        "continue_goal": True,
    }
    actor = {
        "schema_version": "loopx_managed_session_actor_v0",
        "goal_id": "goal-demo",
        "goal_instance_id": None,
        "session_id": valid_session_id,
        "agent_id": "agent-demo",
        "workspace_path": str(workspace),
    }
    request = {
        "operation": "native_turn",
        "host": "oar",
        "actor": actor,
        "turn_instance_id": "managed-session.inbox-steer",
        "todo_id": None,
        "work_kind": "native_turn",
        "validation_command": None,
    }
    goal = {
        "goal_id": "goal-demo",
        "goal_instance_id": None,
        "workspace_path": str(workspace),
        "registered_agents": ["agent-demo"],
    }
    active_inbox_turn = {
        "turn_id": "turn-active-inbox",
        "session_id": valid_session_id,
        "status": "running",
        "origin": "lark",
        "client_turn_id": valid_client_turn_id,
        "loopx_request": None,
    }

    admitted = ChatConversationBindings._core(
        "collaboration.session.managed_turn.admit",
        {
            "session": session,
            "request": request,
            "turn": active_inbox_turn,
            "goal": goal,
            "goal_active": True,
            "monitor_todo": None,
            "queued_turn_count": 0,
        },
    )
    assert admitted["actor"]["agent_id"] == "agent-demo"

    # Fail closed when turn is omitted, non-inbox, non-running, wrong instance id, or not enrolled.
    negative_cases = [
        (session, request, None),
        (session, request, {**active_inbox_turn, "client_turn_id": "inbox.not-a-sha256"}),
        (session, request, {**active_inbox_turn, "origin": "web"}),
        (session, request, {**active_inbox_turn, "status": "completed"}),
        (session, request, {**active_inbox_turn, "turn_id": "turn-other"}),
        (session, request, {**active_inbox_turn, "session_id": "3" * 32}),
        (session, {**request, "turn_instance_id": "managed-session.advancement"}, active_inbox_turn),
        ({**session, "continue_goal": False}, request, active_inbox_turn),
    ]
    for neg_session, neg_request, neg_turn in negative_cases:
        with pytest.raises(ValueError, match="busy or no longer owns this Turn"):
            ChatConversationBindings._core(
                "collaboration.session.managed_turn.admit",
                {
                    "session": neg_session,
                    "request": neg_request,
                    "turn": neg_turn,
                    "goal": goal,
                    "goal_active": True,
                    "monitor_todo": None,
                    "queued_turn_count": 0,
                },
            )


def test_steer_running_inbox_passes_active_inbox_turn_to_admit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import datetime, timedelta, timezone

    project = tmp_path / "project"
    runtime = tmp_path / "runtime"
    project.mkdir(parents=True)
    runtime.mkdir(parents=True)
    collector, inbox_a, _inbox_b, _inbox_ro = _write_multi_route_collector(project)
    now = datetime.now(timezone.utc)
    started = now - timedelta(seconds=60)
    fresh_ms = int((now - timedelta(seconds=10)).timestamp() * 1000)
    ingest_lark_event_inbox(
        project=project,
        config_path=inbox_a,
        events=[
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": "evt_follow_up_1",
                "message_id": "om_follow_up_during_inbox_turn",
                "route_key": "group_a",
                "chat_type": "group",
                "thread_id": "omt_follow_1",
                "sender_type": "user",
                "content": "@Context Bot follow up while active inbox turn runs",
                "mentions": [{"name": "Context Bot", "id": {"open_id": "cli_test"}}],
            }
        ],
        live_received_at_ms=fresh_ms,
        execute=True,
    )
    active_turn = {
        "turn_id": "turn-inbox-1",
        "session_id": "sess-inbox-follow",
        "status": "running",
        "origin": "lark",
        "client_turn_id": "inbox." + ("b" * 64),
        "started_at": started.isoformat().replace("+00:00", "Z"),
        "upstream_turn_id": "oar:sesn-1:sevt-1",
        "loopx_request": None,
    }
    session = {
        "session_id": "sess-inbox-follow",
        "goal_id": "g1",
        "managed_agent_id": "agent-1",
        "adapter_kind": "oar_runtime",
        "active_turn_id": "turn-inbox-1",
        "continue_goal": True,
        "continuation_reply_routes": ["group_a"],
    }
    admit_calls: list[tuple[dict[str, Any], dict[str, Any] | None]] = []
    enqueued: list[dict[str, Any]] = []
    runner = _FakeLarkRunner()

    class _FakeStore:
        def load_session(self, sid: str) -> dict[str, Any]:
            return dict(session)

        def turn_for_client(self, sid: str, cid: str) -> None:
            return None

        def steering_receipt(self, sid: str, cid: str) -> None:
            return None

        def load_turn(self, sid: str, tid: str) -> dict[str, Any] | None:
            return active_turn if tid == "turn-inbox-1" else None

    class _FakeController:
        def __init__(self) -> None:
            self.store = _FakeStore()
            self.runtime_root = runtime
            self.adapters = {
                session["session_id"]: type(
                    "_QueueOnlyAdapter",
                    (),
                    {"capabilities": staticmethod(lambda: {"steering": False})},
                )()
            }

        def enqueue_turn(self, **kwargs: Any) -> tuple[dict[str, Any], bool]:
            row = {"turn_id": "turn-inbox-2", "status": "queued", **kwargs}
            enqueued.append(row)
            return row, True

    class _FakeService:
        def __init__(self) -> None:
            self.controller = _FakeController()
            self.store = self.controller.store

        def _request(self, sid: str, agent_id: str, op_id: str) -> dict[str, Any]:
            return {"operation": "native_turn", "turn_instance_id": f"managed-session.{op_id}", "actor": {"session_id": sid, "agent_id": agent_id}}

        def admit(self, req: dict[str, Any], *, turn: dict[str, Any] | None = None) -> dict[str, Any]:
            admit_calls.append((req, turn))
            assert turn is active_turn
            return {"ok": True}

    monkeypatch.setattr(steering, "native_goal_source", lambda _c, _g: (tmp_path / "reg.json", runtime))
    monkeypatch.setattr(
        steering,
        "resolve_goal_project_route",
        lambda **_kw: (
            {"control_plane": {"lark_event_inbox": {"enabled": True, "config_path": str(collector)}}},
            project,
            None,
        ),
    )
    monkeypatch.setattr(steering, "_resolve_lark_activation", lambda *_a, **_kw: {"ok": True})

    observations: dict[str, Any] = {}
    steering.steer_running_inbox(_FakeService(), session, active_turn, observations, runner=runner)
    assert len(admit_calls) == 1
    assert admit_calls[0][1] is active_turn
    assert len(enqueued) == 1
    assert "om_follow_up_during_inbox_turn" in enqueued[0]["message"]
    assert any("已加入当前会话队列" in r["text"] for r in runner.sent_replies)


def _managed_reply(tmp_path, *, review):
    project = tmp_path / "project"
    project.mkdir()
    _, inbox, _, _ = _write_multi_route_collector(project)
    if not review:
        config = json.loads(inbox.read_text())
        config["material_review"] = {"enabled": False}
        inbox.write_text(json.dumps(config))
    mid = "om_recover_final"
    ingest_lark_event_inbox(project=project, config_path=inbox, execute=True, events=[{
        "schema_version": "lark_event_inbox_event_v0", "event_id": "evt_final",
        "message_id": mid, "route_key": "group_a", "content": "Please check",
    }])
    runtime = tmp_path / "runtime"
    controller = Mock(coordination_runtime_root=runtime)
    session = dict(session_id="s", managed_agent_id="worker", goal_id="g",
                   continue_goal=True, continuation_reply_routes=["group_a"])
    turn = dict(turn_id="t", status="completed", response="Checked.")
    controller.store.load_turn.return_value = turn
    controller.store.load_session.return_value = session
    binding = steering._record_managed_delivery_binding(
        runtime_root=runtime, session_id="s", turn_id="t", goal_id="g", agent_id="worker",
        kind="idle_mention", route="group_a", message_id=mid, client_ingress_id="ingress",
        project=project, config_path=inbox,
    )
    runner = _FakeLarkRunner()

    def recover():
        return steering.reconcile_pending_managed_inbox_deliveries(controller, session=session, runner=runner)

    return project, inbox, mid, turn, binding, runner, recover


@pytest.mark.parametrize("review, concurrent_ack", [(False, False), (True, False), (False, True)])
def test_managed_answer_recovers_only_the_unsent_tail(tmp_path, monkeypatch, review, concurrent_ack):
    project, inbox, mid, turn, binding, runner, recover = _managed_reply(tmp_path, review=review)
    answer = "完整字段与来源。" * 2400
    turn["response"] = answer
    runner.fail_readback = True
    recover()
    runner.fail_readback = False
    assert len(runner.sent_replies) == 1
    assert not is_lark_event_inbox_processed(project=project, config_path=inbox, message_id=mid)
    assert json.loads(binding.read_text())["entries"][0]["status"] == "pending"
    if not review:
        for incomplete in ("", "Different answer"):
            turn["response"] = incomplete
            recover()
            assert len(runner.sent_replies) == 1
            assert json.loads(binding.read_text())["entries"][0]["status"] == "pending"
        turn["response"] = answer
    if concurrent_ack:
        original = _FakeLarkRunner.__call__

        def settle_during_preview(self, args):
            result = original(self, args)
            if "--dry-run" in args:
                acknowledge_lark_event_inbox(project=project, config_path=inbox, message_ids=[mid], execute=True)
            return result

        monkeypatch.setattr(_FakeLarkRunner, "__call__", settle_during_preview)
        recover()
        assert len(runner.sent_replies) == 1
        assert is_lark_event_inbox_processed(project=project, config_path=inbox, message_id=mid)
        return
    recover()
    assert len(runner.sent_replies) > 1
    assert "".join(row["text"].split("\n\n", 1)[1] for row in runner.sent_replies) == answer
    assert is_lark_event_inbox_processed(project=project, config_path=inbox, message_id=mid)
    assert "delivery_attempt" not in json.loads(binding.read_text())["entries"][0]
    assert recover() == []


@pytest.mark.parametrize("failure", ["exception", "rejected", "binding_write", "both", "corrupt", "review_off"])
def test_managed_verified_answer_survives_incomplete_ack(tmp_path, monkeypatch, failure):
    from loopx.extensions.lark import conversation_interaction as interaction

    project, inbox, mid, turn, binding, runner, recover = _managed_reply(tmp_path, review=failure != "review_off")
    if failure == "both":
        interaction.emit_processing_feedback(project=project, config_path=inbox, message_id=mid, runner=runner)
        assert any("OnIt" in r["reaction_id"] for r in runner.active_reactions[mid])

    def unavailable(*args, **kwargs):
        raise OSError("temporary local write failure")

    with monkeypatch.context() as patch:
        patch.setattr(interaction, "acknowledge_lark_event_inbox",
                      (lambda **kwargs: {"ok": False}) if failure == "rejected" else unavailable)
        if failure == "binding_write":
            patch.setattr(steering, "write_private_json_atomic", unavailable)
        runner.fail_onit_delete = failure == "both"
        first = recover()
    assert len(runner.sent_replies) == 1
    assert not is_lark_event_inbox_processed(project=project, config_path=inbox, message_id=mid)
    if failure == "both":
        assert first[0]["reaction_cleanup_verified"] is False
    if failure == "corrupt":
        cfg = steering.load_lark_event_inbox_config(project=project, config_path=inbox)
        ledger = cfg["inbox_path"] / "replies/receipts.json"
        original = ledger.read_bytes()
        ledger.write_text("{")
        recover()
        assert not is_lark_event_inbox_processed(project=project, config_path=inbox, message_id=mid)
        assert len(runner.sent_replies) == 1
        ledger.write_bytes(original)
    runner.fail_onit_delete = False
    if failure == "review_off":
        turn["response"] = "Different answer"
        recover()
        assert len(runner.sent_replies) == 1
        assert not is_lark_event_inbox_processed(project=project, config_path=inbox, message_id=mid)
        turn["response"] = "Checked."
    recover()
    assert len(runner.sent_replies) == 1
    assert is_lark_event_inbox_processed(project=project, config_path=inbox, message_id=mid)
    assert first[0]["delivered"] is True
    assert first[0]["status"] == ("pending" if failure == "review_off" else "cleanup_pending")
    if failure == "review_off":
        cfg = steering.load_lark_event_inbox_config(project=project, config_path=inbox)
        assert not (cfg["inbox_path"] / "replies/receipts.json").exists()
    entry = json.loads(binding.read_text())["entries"][0]
    assert entry["source_acknowledged"] is True and entry["reaction_cleanup_verified"] is True
    assert recover() == []


def test_managed_answer_rechecks_ack_after_preview(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    _, inbox, _, _ = _write_multi_route_collector(project)
    mid = "om_preview_race"
    ingest_lark_event_inbox(project=project, config_path=inbox, execute=True, events=[{
        "schema_version": "lark_event_inbox_event_v0", "event_id": "evt_preview",
        "message_id": mid, "route_key": "group_a", "content": "Please check",
    }])
    runtime = tmp_path / "runtime"
    steering._record_managed_delivery_binding(
        runtime_root=runtime, session_id="s", turn_id="t", goal_id="g", agent_id="worker",
        kind="idle_mention", route="group_a", message_id=mid, client_ingress_id="ingress",
        project=project, config_path=inbox,
    )
    runner = _FakeLarkRunner()

    def settle_during_preview(args, **kwargs):
        result = runner(args, **kwargs)
        if "--dry-run" in args:
            acknowledge_lark_event_inbox(project=project, config_path=inbox, message_ids=[mid], execute=True)
        return result

    kwargs = dict(controller=Mock(coordination_runtime_root=runtime),
                  session=dict(session_id="s", continue_goal=True, continuation_reply_routes=["group_a"]),
                  turn=dict(turn_id="t"), response="Checked.", runner=settle_during_preview)
    first = steering.finalize_managed_inbox_mention_turn(**kwargs)
    assert first[0]["delivered"] is False
    assert steering.finalize_managed_inbox_mention_turn(**kwargs)[0]["status"] == "already_processed"
    assert runner.sent_replies == []
