"""Return delivery reuses the actual Lark inbox/preview/readback path."""

from datetime import UTC, datetime, timedelta
import json
from types import SimpleNamespace

import pytest

import test_lark_goal_topic_connections as fixtures
from loopx.chat_store import ChatSessionStore
from loopx.extensions.lark import manager_returns
from loopx.extensions.lark.manager_returns import send_return, verify_return
from loopx.extensions.lark.goal_topic_runtime import _inbox_config
from loopx.extensions.lark.goal_topic_connections import decide_lark_topic_event
from loopx.extensions.lark.goal_channel_targets import read_goal_channel_targets
from loopx.extensions.lark.event_inbox import (
    ingest_lark_event_inbox,
    acknowledge_lark_event_inbox,
    load_lark_event_inbox_config,
)
from loopx.extensions.lark.inbox_reactions import (
    record_lark_inbox_reaction,
    lark_inbox_reaction_receipts,
)
from loopx.capabilities.manager_context import (
    _root,
    _write,
    register_ingress,
    POLICY_SCHEMA,
    deliver,
    acknowledge,
)
from loopx.capabilities.manager_context.roundtrip import drain, reply_status, report


def _return_fixture(tmp_path):
    kwargs, _, bindings = fixtures._manager_fixture(tmp_path)
    root = tmp_path / "runtime"
    registry = kwargs["registry_path"]
    targets = read_goal_channel_targets(kwargs["target_path"])
    snapshot = {"target_payload": targets, "binding_payloads": {"goal-alpha": bindings}}
    event = {
        "schema_version": "lark_event_inbox_event_v0",
        "event_id": "event-return",
        "chat_id": fixtures.CHAT_ID,
        "message_id": "om_return_source",
        "root_id": "om_original_thread",
        "mentions": [{"id": fixtures.APP_ID}],
        "content": "Assess the constraint",
        "sender_id": "owner",
    }
    route = decide_lark_topic_event(
        target_payload=targets,
        binding_payloads=snapshot["binding_payloads"],
        event=event,
    )["route"]
    store = ChatSessionStore(root)
    session = store.create_session(
        goal_id="loopx-manager",
        agent_id="codex",
        adapter_kind="codex_app_server",
        upstream_thread_id="test",
        session_id=route["session_id"],
        channel_id=route["manager_channel_id"],
    )
    turn, _ = store.create_turn(
        session["session_id"],
        client_turn_id="source",
        message=event["content"],
        origin="lark",
    )
    target = {"goal_id": "goal-alpha", "agent_id": "agent-alpha"}
    policy = {
        "schema_version": POLICY_SCHEMA,
        "sources": {
            session["channel_id"]: {"local_delivery_scope": "selected", "sender_ids": ["owner"], "targets": [target]}
        },
    }
    _write(_root(root) / "policy.json", policy)
    register_ingress(
        root,
        session_id=session["session_id"],
        client_turn_id="source",
        channel=session["channel_id"],
        sender_id="owner",
        message=turn["message"],
        source_id="lark:" + event["message_id"],
    )
    receipt = deliver(root, registry, session=session, turn=turn, request=target)
    rid = receipt["request_id"]
    return_route = {
        **target,
        "request_id": rid,
        "session_id": session["session_id"],
        "source_id": "lark:" + event["message_id"],
    }
    config, _ = _inbox_config(runtime_root=root, route=route, target_payload=targets)
    ingest_lark_event_inbox(
        project=root, config_path=config, events=[event], execute=True
    )
    return SimpleNamespace(root=root, registry=registry, snapshot=snapshot, config=config, store=store,
                           session=session, turn=turn, route=return_route, event=event, receipt=receipt)


def _accept_source(fixture):
    acknowledge_lark_event_inbox(project=fixture.root, config_path=fixture.config,
                               message_ids=[fixture.event["message_id"]], execute=True)
    inbox = load_lark_event_inbox_config(project=fixture.root, config_path=fixture.config)["inbox_path"]
    record_lark_inbox_reaction(inbox=inbox, message_id=fixture.event["message_id"], phase="received",
                               reaction_id="reaction_Get", emoji_type="Get")
    return inbox


@pytest.mark.parametrize("text", ["Concrete conclusion", "**Complete field**\n\n" + "测" * 24000], ids=["one-post", "split-posts"])
@pytest.mark.parametrize("revoke_before_send", [False, True])
def test_original_source_reply_waits_for_ack_and_rechecks_authority(
    tmp_path, revoke_before_send, text
):
    prepared = _return_fixture(tmp_path)
    root, registry, snapshot = prepared.root, prepared.registry, prepared.snapshot
    session, turn, return_route = prepared.session, prepared.turn, prepared.route
    config = prepared.config
    calls = []
    sent = []
    attempts = []
    messages = {}

    def transport(args):
        calls.append(args)
        if "auth" in args:
            data = {
                "appId": fixtures.APP_ID,
                "identities": {
                    "bot": {"available": True, "verified": True, "appName": "LoopX Mew"}
                },
            }
        elif "chats" in args:
            data = {"data": {"chat_id": fixtures.CHAT_ID}}
        elif "+chat-members-list" in args:
            data = {"data": {"items": [{"app_id": fixtures.APP_ID}]}}
        elif "+messages-reply" in args:
            assert args[args.index("--message-id") + 1] == "om_return_source"
            assert args[args.index("--msg-type") + 1] == "post"
            content = args[args.index("--content") + 1]
            if "--dry-run" in args:
                if revoke_before_send:
                    _write(
                        _root(root) / "policy.json",
                        {"schema_version": POLICY_SCHEMA, "sources": {}},
                    )
                data = {"api": [{"body": {"msg_type": "post", "content": content}}]}
            else:
                sent.append(args)
                mid = f"om_return_result_{len(sent)}"
                messages[mid] = {"message_id": mid, "msg_type": "post", "body": {"content": content}}
                data = {"data": {"message_id": mid}}
        elif "+messages-mget" in args:
            mid = args[args.index("--message-ids") + 1]
            data = {"data": {"items": [messages[mid]]}}
        else:
            raise AssertionError(args)
        return {"returncode": 0, "stdout": json.dumps(data)}

    def invoke():
        return send_return(
            root=root,
            registry=registry,
            snapshot_provider=lambda: snapshot,
            route=return_route,
            session=session,
            turn=turn,
            text=text,
            delivery_attempt_recorder=attempts.append, runner=transport,
        )

    with pytest.raises(ValueError, match="initial reply") as pending:
        invoke()
    assert pending.value.reason == "initial_delivery_receipt_unavailable"
    assert not calls
    inbox = _accept_source(prepared)
    if revoke_before_send:
        with pytest.raises(ValueError, match="revoked") as revoked:
            invoke()
        assert revoked.value.reason == "return_authorization_unavailable"
        assert not sent
    else:
        result = invoke()
        assert result["reply_verified"] and result["external_write_performed"], result
        part_count = len(sent)
        assert part_count >= 1 and "--idempotency-key" in sent[0]
        if text != "Concrete conclusion":
            assert part_count > 1
            parts = [json.loads(m["body"]["content"])["zh_cn"]["content"][0][0]["text"] for m in messages.values()]
            assert "".join(part.split("\n\n", 1)[1] for part in parts) == text
        assert load_lark_event_inbox_config(project=root, config_path=config)["reply"][
            "received_reaction_policy"
        ] == "retain"
        assert lark_inbox_reaction_receipts(
            inbox=inbox, message_id=prepared.event["message_id"]
        )["received"]["reaction_id"] == "reaction_Get"
        assert verify_return(root=root, registry=registry, snapshot_provider=lambda: snapshot,
            route=return_route, session=session, turn=turn, text=text, attempt=attempts[-1],
            runner=transport)["reply_verified"]
        assert len(sent) == part_count
        assert not any("reactions" in call for call in calls)


@pytest.mark.parametrize("sender,expected", [
    ({"id": fixtures.APP_ID, "id_type": "app_id", "sender_type": "app"}, "delivered"),
    ({"id": "ou_original_bot", "id_type": "open_id", "sender_type": "app"}, "delivered"),
    ({"id": "cli_different_app", "id_type": "app_id", "sender_type": "app"}, "explicit_unverified"),
    (None, "verification_required"),
], ids=["app", "bot-alias", "foreign-app", "missing-sender"])
def test_saved_group_return_matches_original_publisher(tmp_path, monkeypatch, sender, expected):
    prepared = _return_fixture(tmp_path)
    root, registry, route = prepared.root, prepared.registry, prepared.route
    _accept_source(prepared)
    prepared.store.update_turn(prepared.session["session_id"], prepared.turn["turn_id"], status="completing",
        response={"message": "Delegated.", "context_handoff_receipt": prepared.receipt})
    prepared.store.finalize_managed_turn_completion(prepared.session["session_id"], prepared.turn["turn_id"])
    acknowledge(root, route["goal_id"], route["agent_id"], route["request_id"], "adopt", "Accepted.", registry=registry)
    report(root, route["goal_id"], route["agent_id"], route["request_id"], "conclusion", "Publisher receipt.", registry=registry)
    sends = []
    visible = False

    def transport(args):
        if "auth" in args:
            data = {"appId": fixtures.APP_ID, "identities": {"bot": {
                "available": True, "verified": True, "appName": "LoopX Mew", "openId": "ou_original_bot"}}}
        elif "chats" in args:
            data = {"data": {"chat_id": fixtures.CHAT_ID}}
        elif "+messages-reply" in args:
            content = args[args.index("--content") + 1]
            if "--dry-run" in args:
                data = {"api": [{"body": {"msg_type": "post", "content": content}}]}
            else:
                sends.append(content)
                data = {"data": {"message_id": "om_publisher_receipt"}}
        elif "+messages-mget" in args:
            assert args[args.index("--message-ids") + 1] == "om_publisher_receipt"
            message = {"message_id": "om_publisher_receipt", "msg_type": "post", "chat_id": fixtures.CHAT_ID,
                       "body": {"content": sends[0]}, "sender": sender}
            data = {"data": {"items": [message] if visible else []}}
        else:
            raise AssertionError(args)
        return {"returncode": 0, "stdout": json.dumps(data)}

    monkeypatch.setattr(manager_returns, "_default_runner", transport)
    server = SimpleNamespace(registry_path=registry,
        lark_goal_topic_runtime=SimpleNamespace(snapshot_provider=lambda: prepared.snapshot))
    first_scan = datetime.now(UTC)
    drain(root, registry, ChatSessionStore(root), manager_returns.LarkManagerReturnTransport(server, root), now=first_scan)
    assert reply_status(root, route)[0]["status"] == "verification_required"
    state = _root(root) / "replies" / route["request_id"] / "conclusion.delivery.json"
    receipt = json.loads(state.read_bytes())
    assert receipt["attempt"]["message_ref"] == "om_publisher_receipt"
    assert "original_publisher" not in receipt["attempt"]
    assert receipt["original_publisher"] == {"app_id": fixtures.APP_ID, "bot_open_id": "ou_original_bot"}

    visible = True
    drain(root, registry, ChatSessionStore(root), manager_returns.LarkManagerReturnTransport(server, root),
          now=first_scan + timedelta(days=2))
    assert reply_status(root, route)[0]["status"] == expected
    assert len(sends) == 1
