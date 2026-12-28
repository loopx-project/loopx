"""Regression tests for @mention FIFO queue fallback on non-steerable Sessions."""

from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from collections.abc import Callable

import pytest
from test_antigravity_steward_adapter import language_server  # noqa: F401
from test_chat_image_attachments import PNG_DATA_URL
from test_lark_private_conversations import _private_mention_event
from test_lark_private_images import image_runner
from test_native_steward_private import steward

from loopx.chat.store import (
    CHAT_SESSION_MODE_ATTACHED,
    CHAT_SESSION_MODE_MANAGED,
    ChatSessionStore,
    session_live_steering_supported,
)
from loopx.extensions.lark.conversation_identity import identity_ref
from loopx.extensions.lark.goal_topic_runtime import (
    answer_lark_goal_topic,
    capture_topic_mention,
)
from loopx.extensions.lark.managed_inbox_steering import (
    _session_live_steering_unsupported,
)


@pytest.mark.parametrize(
    ("adapter_kind", "expected"),
    [
        ("codex_app_server", True),
        ("oar_runtime", True),
        ("antigravity_ls", True),
        ("deepseek_harness_segment", False),
        ("ark_managed_agent", False),
        ("acp", False),
        ("claude_code_cli", False),
        ("anthropic_messages_api", False),
        ("openai_responses_api", False),
        ("generic_project_goal_v0", False),
    ],
)
def test_session_live_steering_supported_across_adapter_kinds(
    adapter_kind: str, expected: bool
) -> None:
    session: dict[str, object] = {
        "session_id": "sess-1",
        "status": "busy",
        "session_mode": CHAT_SESSION_MODE_MANAGED,
        "adapter_kind": adapter_kind,
        "agent_id": "codex" if adapter_kind == "codex_app_server" else "antigravity",
    }
    assert session_live_steering_supported(session) is expected
    assert session_live_steering_supported({**session, "status": "closed"}) is False

    override_true = SimpleNamespace(capabilities=lambda: {"steering": True})
    override_false = SimpleNamespace(capabilities=lambda: {"steering": False})
    assert session_live_steering_supported(session, live_adapter=override_true) is True
    assert session_live_steering_supported(session, live_adapter=override_false) is False

    controller = SimpleNamespace(adapters={})
    _, unsupported = _session_live_steering_unsupported(controller, session, "sess-1")
    assert unsupported is (not expected)


def test_session_live_steering_supported_attached_and_partial_views() -> None:
    assert session_live_steering_supported(None) is False
    attached_queue_only: dict[str, object] = {
        "session_id": "att-1",
        "status": "busy",
        "session_mode": CHAT_SESSION_MODE_ATTACHED,
        "adapter_kind": "attached_host",
        "attached_capabilities": {"session_queue": True, "live_steering": False},
    }
    attached_steerable: dict[str, object] = {
        **attached_queue_only,
        "attached_capabilities": {"session_queue": True, "live_steering": True},
    }
    assert session_live_steering_supported(attached_queue_only) is False
    assert session_live_steering_supported(attached_steerable) is True
    assert session_live_steering_supported({"agent_id": "antigravity"}) is True
    assert session_live_steering_supported({"agent_id": "claude-code"}) is False
    assert session_live_steering_supported({"agent_id": "codex"}) is True
    assert session_live_steering_supported({"managed_agent_id": "worker-1"}) is True


def test_private_steward_non_steerable_mention_enqueues_and_drains_in_fifo_order(
    tmp_path: Path, language_server: dict[str, object], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    from loopx.capabilities.native_chat.antigravity_adapter import AntigravityAdapter

    monkeypatch.setattr(
        AntigravityAdapter,
        "capabilities",
        lambda self: {
            "adapter_kind": self.adapter_kind,
            "streaming": True,
            "resume": True,
            "interrupt": True,
            "steering": False,
        },
    )
    unwrapped_steward = cast(Callable[[Path], Any], getattr(steward, "__wrapped__"))
    fixture = unwrapped_steward(tmp_path)
    store, runtime, provider, transport, binding, _, _ = next(fixture)
    typed_image_runner = cast(Callable[[Any], Any], image_runner)
    typed_mention_event = cast(Callable[[Any, str, str, str], dict[str, Any]], _private_mention_event)
    transport.runner = typed_image_runner(provider)
    with closing(fixture):
        binding = transport.bindings.configure(
            transport_ref="steward-app",
            project_ref=binding["project_ref"],
            executor_endpoint_id="antigravity",
            context_kind="steward",
        )
        language_server["mode"] = "running"

        first_event = typed_mention_event(
            provider,
            "steward-app",
            "topic-turn-1",
            "Keep review seats minimal and reuse the two review workers.",
        )
        assert transport.admit("steward-app", first_event)["status"] == "durably_accepted"
        first_ref = identity_ref(binding["provider_ref"], first_event["message_id"])
        first_row = transport.core.read_request(first_ref)
        sid = str(first_row["session_id"])
        tid1 = str(first_row["turn_id"])

        sent_event = language_server["sent"]
        assert hasattr(sent_event, "wait") and sent_event.wait(10)
        active_session = store.load_session(sid)
        assert active_session is not None
        assert active_session["adapter_kind"] == "antigravity_ls"
        assert active_session["active_turn_id"] == tid1

        # Text @mention reply in the same topic while Turn 1 is actively running.
        follow_event = typed_mention_event(
            provider,
            "steward-app",
            "topic-turn-2",
            "Same account is fine as long as review agent identity is explicit.",
        )
        follow_msg = provider.messages[follow_event["message_id"]]
        follow_msg["root_id"] = first_event["message_id"]
        follow_msg["parent_id"] = first_event["message_id"]
        follow_event["root_id"] = first_event["message_id"]
        follow_event["parent_id"] = first_event["message_id"]

        assert transport.admit("steward-app", follow_event)["status"] == "durably_accepted"
        follow_ref = identity_ref(binding["provider_ref"], follow_event["message_id"])
        follow_row = transport.core.read_request(follow_ref)
        assert follow_row["status"] == "accepted"
        assert follow_row["session_id"] == sid
        assert follow_row["mention_capture"]["target_turn_id"] is None
        assert follow_row["mention_delivery"] == {"action": "enqueue"}
        tid2 = str(follow_row["turn_id"])
        queued_turn_2 = store.load_turn(sid, tid2)
        assert queued_turn_2 is not None and queued_turn_2["status"] == "queued"

        # Image + caption @mention reply in the same topic while Turn 1 is still running.
        image_event = typed_mention_event(
            provider,
            "steward-app",
            "topic-turn-3",
            "Check this screenshot too\n![Image](img_example)",
        )
        image_event["message_type"] = "post"
        image_event["root_id"] = first_event["message_id"]
        image_event["parent_id"] = first_event["message_id"]
        image_msg = provider.messages[image_event["message_id"]]
        image_msg["msg_type"] = "post"
        image_msg["root_id"] = first_event["message_id"]
        image_msg["parent_id"] = first_event["message_id"]

        assert transport.admit("steward-app", image_event)["status"] == "durably_accepted"
        image_ref = identity_ref(binding["provider_ref"], image_event["message_id"])
        image_row = transport.core.read_request(image_ref)
        assert image_row["status"] == "accepted"
        assert image_row["session_id"] == sid
        assert image_row["mention_delivery"] == {"action": "enqueue"}
        tid3 = str(image_row["turn_id"])
        queued_turn_3 = store.load_turn(sid, tid3)
        assert queued_turn_3 is not None and queued_turn_3["status"] == "queued"
        assert queued_turn_3["attachments"][0]["data_url"] == PNG_DATA_URL

        # Source drift during preflight on non-steerable @mention still fails closed.
        tampered_event = typed_mention_event(
            provider,
            "steward-app",
            "topic-tampered",
            "Tampered mention must not queue.",
        )
        tampered_event["root_id"] = first_event["message_id"]
        tampered_event["parent_id"] = first_event["message_id"]
        tampered_msg = provider.messages[tampered_event["message_id"]]
        tampered_msg["root_id"] = first_event["message_id"]
        tampered_msg["parent_id"] = first_event["message_id"]
        original_admit = transport.core.admit

        def tamper_mentions(**kwargs: Any) -> dict[str, Any]:
            verify = kwargs["source_preflight"]

            def wrapped_preflight(selected: dict[str, Any]) -> None:
                tampered_msg["mentions"] = []
                verify(selected)

            return cast(dict[str, Any], original_admit(**{**kwargs, "source_preflight": wrapped_preflight}))

        transport.core.admit = tamper_mentions
        try:
            assert transport.admit("steward-app", tampered_event)["status"] == "command_rejected"
        finally:
            transport.core.admit = original_admit
        assert [t["turn_id"] for t in store.queued_turns(sid)] == [tid2, tid3]

        # Reconcile while busy: queued feedback is delivered, never the live-steering rejection.
        transport.reconcile()
        delivered_texts = [text for _, text in provider.writes] + [
            text for _, _, text in getattr(provider, "topic_writes", [])
        ]
        assert any("已收到，这条已排队。" in text for text in delivered_texts)
        assert not any("未送达接收时的回合" in text for text in delivered_texts)

        # Release Turn 1 and verify all three turns complete in FIFO order.
        language_server["mode"] = "complete"
        done1 = runtime.wait_for_turn(session_id=sid, turn_id=tid1, timeout_sec=15)
        done2 = runtime.wait_for_turn(session_id=sid, turn_id=tid2, timeout_sec=15)
        done3 = runtime.wait_for_turn(session_id=sid, turn_id=tid3, timeout_sec=15)
        assert done1["status"] == "completed" and "Argon answer 1" in str(done1["response"]["message"])
        assert done2["status"] == "completed" and "Argon answer 2" in str(done2["response"]["message"])
        assert done3["status"] == "completed" and "Argon answer 3" in str(done3["response"]["message"])
        assert store.queued_turns(sid) == []


def test_goal_topic_mention_enqueues_on_non_steerable_session_and_rejects_attachments(
    tmp_path: Path,
) -> None:
    store = ChatSessionStore(tmp_path / "chat", startup_maintenance=False)
    session = store.create_session(
        goal_id="goal-alpha",
        agent_id="antigravity",
        adapter_kind="antigravity_ls",
        upstream_thread_id="cascade-topic-1",
        channel_id="goal.goal-alpha",
    )
    sid = str(session["session_id"])
    active, _ = store.create_turn(sid, client_turn_id="t-running", message="initial", origin="lark")
    turn_path = store._turn_path(sid, str(active["turn_id"]))
    raw_turn = json.loads(turn_path.read_text(encoding="utf-8"))
    raw_turn["status"] = "running"
    turn_path.write_text(json.dumps(raw_turn), encoding="utf-8")

    enqueued: list[dict[str, object]] = []

    class _FakeController:
        def __init__(self) -> None:
            self.store = store
            self.adapters = {
                sid: SimpleNamespace(capabilities=lambda: {"steering": False})
            }

        def steer_active_turn(self, **_kwargs: object) -> tuple[dict[str, object], bool]:
            raise AssertionError("non-steerable topic session must not call steer_active_turn")

        def enqueue_turn(self, **kwargs: object) -> tuple[dict[str, object], bool]:
            turn, created = store.create_queued_turn(
                str(kwargs["session_id"]),
                client_turn_id=str(kwargs["client_turn_id"]),
                message=str(kwargs["message"]),
                origin=str(kwargs.get("origin") or "lark"),
            )
            enqueued.append(turn)
            return turn, created

        def wait_for_turn(self, *, session_id: str, turn_id: str, **_kw: object) -> dict[str, object]:
            loaded = store.load_turn(session_id, turn_id)
            assert loaded is not None
            return {**loaded, "status": "completed", "response": {"message": "Queued topic answer"}}

    controller = _FakeController()
    base_route: dict[str, object] = {
        "goal_id": "goal-alpha",
        "agent_id": "antigravity",
        "session_id": sid,
        "connection_id": "conn-1",
        "ingress_mode": "session_queue",
        "message_id": "om_topic_mention_1",
        "topic_root_message_id": "om_topic_root_1",
    }

    live_route = {**base_route, "ingress_mode": "live_steering"}
    assert capture_topic_mention(live_route, cast(Any, controller))["binding_matches"] is False

    capture = capture_topic_mention(base_route, cast(Any, controller))
    assert capture == {
        "connection_id": "conn-1",
        "session_id": sid,
        "binding_matches": True,
        "target_turn_id": None,
    }

    file_reply = answer_lark_goal_topic(
        route={
            **base_route,
            "message_id": "om_topic_file_1",
            "native_mention": True,
            "native_mention_text_only": False,
            "native_mention_fresh": True,
            "mention_capture": capture,
        },
        text="file payload",
        work_dir=tmp_path,
        objective="goal-alpha",
        runtime_controller=controller,  # type: ignore[arg-type]
    )
    assert isinstance(file_reply, dict)
    assert "本轮调整仅支持文字" in str(file_reply.get("response_text"))
    assert enqueued == []

    answer = answer_lark_goal_topic(
        route={
            **base_route,
            "native_mention": True,
            "native_mention_text_only": True,
            "native_mention_fresh": True,
            "mention_capture": capture,
        },
        text="Queue this follow-up in topic.",
        work_dir=tmp_path,
        objective="goal-alpha",
        runtime_controller=controller,  # type: ignore[arg-type]
    )
    assert isinstance(answer, dict) and answer.get("response_text") == "Queued topic answer" or answer == "Queued topic answer"
    assert len(enqueued) == 1
