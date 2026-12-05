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


def _source_readback(args):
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
    else:
        raise AssertionError(args)
    return data


def _return_fixture(tmp_path, *, mode="legacy", finalize=False):
    kwargs, _, bindings = fixtures._manager_fixture(tmp_path)
    root = tmp_path / "runtime"
    registry = kwargs["registry_path"]
    if mode == "exact":
        from loopx.control_plane.projects.registry_codec import source_session_registry_transaction

        payload = json.loads(registry.read_text())
        payload.update(profile_id="source_session_v1", session_bindings=[], session_receipts=[], lifetime_receipts=[])
        for index, goal in enumerate(payload["goals"], 1):
            goal.update(status="active", goal_instance_id=f"ginst_{index:032x}")
        registry = tmp_path / "exact" / ".loopx" / "registry.json"
        with source_session_registry_transaction(registry, operation="test_return", create=lambda: payload) as tx:
            tx.commit(tx.payload_copy())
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
    if finalize:
        store.update_turn(session["session_id"], turn["turn_id"], status="completing",
                          response={"message": "Delegated.", "context_handoff_receipt": receipt})
        store.finalize_managed_turn_completion(session["session_id"], turn["turn_id"])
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


@pytest.fixture
def original_lark_return(tmp_path, request):
    prepared = _return_fixture(tmp_path, mode=getattr(request, "param", "legacy"), finalize=True)
    return (
        prepared.root, prepared.registry, prepared.snapshot,
        prepared.session, prepared.turn, prepared.route, prepared.event, prepared.config,
    )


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
    event, config = prepared.event, prepared.config
    calls = []
    sent = []
    attempts = []
    messages = {}

    def transport(args):
        calls.append(args)
        if any(name in args for name in ("auth", "chats", "+chat-members-list")):
            data = _source_readback(args)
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
                messages[mid] = {"message_id": mid, "msg_type": "post", "chat_id": fixtures.CHAT_ID,
                                 "parent_id": event["message_id"], "root_id": event["root_id"], "body": {"content": content}}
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


@pytest.mark.parametrize(
    ("original_lark_return", "fault", "expected_status", "expected_deliveries"),
    [
        ("legacy", "lost-first-ack", "delivered", 1),
        ("legacy", "rejected-before-write", "delivered", 1),
        ("legacy", "lost-both-acks", "explicit_unverified", 1),
        ("legacy", "lost-before-both-writes", "explicit_unverified", 0),
        ("legacy", "wrong-chat", "explicit_unverified", 1),
        ("legacy", "wrong-parent", "explicit_unverified", 1),
        ("legacy", "missing-route", "verification_required", 1),
        ("legacy", "historical-attempt", "delivered", 1),
        ("legacy", "independent-update", "delivered", 2),
        ("exact", "live-admission", "delivered", 1),
        ("exact", "rejected-before-write", "delivered", 1),
        ("exact", "exception-after-send", "explicit_unverified", 1),
        ("exact", "expires-in-preview", "delivered", 1),
        ("exact", "expires-after-send", "explicit_unverified", 1),
        ("exact", "restore-confirmed", "delivered", 1),
        ("legacy", "restore-confirmed", "delivered", 1),
        ("exact", "restore-refused", "delivered", 1),
        ("exact", "restore-ambiguous", "explicit_unverified", 1),
        ("exact", "restore-unknown-zero", "explicit_unverified", 0),
        ("exact", "restore-verify", "delivered", 1),
        ("exact", "restore-missing", "explicit_unverified", 1),
        ("exact", "restore-damaged", "explicit_unverified", 1),
        ("exact", "restore-reattached", "delivered", 1),
        ("exact", "restore-revoked", "explicit_unverified", 1),
        ("exact", "restore-before-report", "delivered", 1),
        ("legacy", "historical-unknown", "explicit_unverified", 0),
    ],
    indirect=["original_lark_return"],
)
def test_steward_return_reconciles_single_text_with_receiver_ledger(
    original_lark_return, tmp_path, monkeypatch, fault, expected_status, expected_deliveries,
):
    import shutil
    import sqlite3
    from contextlib import closing
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace

    from loopx.capabilities.manager_context import acknowledge, roundtrip
    from loopx.capabilities.manager_context.roundtrip import drain, reply_status, report
    from loopx.extensions.lark import manager_returns

    root, registry, snapshot, session, turn, route, event, config = original_lark_return
    witness_directory = tmp_path / "recovery-store"
    monkeypatch.setenv("LOOPX_RETURN_WITNESS_DIR", str(witness_directory))
    acknowledge_lark_event_inbox(project=root, config_path=config, message_ids=[event["message_id"]], execute=True)
    inbox = load_lark_event_inbox_config(project=root, config_path=config)["inbox_path"]
    record_lark_inbox_reaction(inbox=inbox, message_id=event["message_id"], phase="received",
                               reaction_id="reaction_Get", emoji_type="Get")
    acknowledge(root, route["goal_id"], route["agent_id"], route["request_id"], "adopt", "Accepted.", registry=registry)
    def publish(**kwargs):
        return report(root, route["goal_id"], route["agent_id"], route["request_id"],
                      "conclusion", "Return ledger check.", registry=registry, **kwargs)

    if fault == "restore-before-report":
        shutil.copytree(root, tmp_path / "before-dispatch")
    publish()
    result_path = _root(root) / "replies" / route["request_id"] / "conclusion.json"
    if fault in {"historical-attempt", "historical-unknown"}:
        historical = json.loads(result_path.read_text())
        del historical["provider_delivery_id"]
        del historical["return_witness_id"]
        _write(result_path, historical)
        original_bytes = result_path.read_bytes()
        publish()
        assert result_path.read_bytes() == original_bytes

    ledger = tmp_path / "provider.sqlite"
    with closing(sqlite3.connect(ledger)) as db, db:
        db.execute("CREATE TABLE inbox (id INTEGER PRIMARY KEY, chat TEXT, source TEXT, content TEXT)")
        db.execute("CREATE TABLE attempts (request_key TEXT, scan_day INTEGER)")
    recent_keys = {}
    start = datetime.now(timezone.utc)
    current_time = start

    class ReturnClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return current_time.astimezone(tz)

    monkeypatch.setattr(roundtrip, "datetime", ReturnClock)

    def provider(args):
        nonlocal current_time
        if any(name in args for name in ("auth", "chats", "+chat-members-list")):
            payload = _source_readback(args)
        elif "+messages-reply" in args:
            content = args[args.index("--content") + 1]
            if "--dry-run" in args:
                if fault == "expires-in-preview" and days == 0:
                    current_time += timedelta(seconds=60)
                payload = {"api": [{"body": {"msg_type": "post", "content": content}}]}
            else:
                key = args[args.index("--idempotency-key") + 1]
                source = args[args.index("--message-id") + 1]
                with closing(sqlite3.connect(ledger)) as db, db:
                    attempt_number = db.execute("INSERT INTO attempts VALUES (?,?)", (key, days)).lastrowid
                if fault in {"rejected-before-write", "restore-refused"} and attempt_number == 1:
                    return {"returncode": 1, "spawn_failed": True}
                if fault in {"lost-before-both-writes", "restore-unknown-zero"}:
                    return {"returncode": 1, "timed_out": True}
                chat = "oc_wrong_audience" if fault == "wrong-chat" else fixtures.CHAT_ID
                if fault == "wrong-parent":
                    source = "om_different_parent"
                if key not in recent_keys:
                    with closing(sqlite3.connect(ledger)) as db, db:
                        recent_keys[key] = db.execute(
                            "INSERT INTO inbox(chat,source,content) VALUES (?,?,?)", (chat, source, content),
                        ).lastrowid
                if fault == "exception-after-send" and attempt_number == 1:
                    raise RuntimeError("Synthetic failure after the receiver committed the effect")
                if fault == "expires-after-send" and attempt_number == 1:
                    current_time += timedelta(seconds=60)
                    return {"returncode": 1, "timed_out": True}
                if fault in {"lost-both-acks", "restore-ambiguous"} or (fault == "lost-first-ack" and attempt_number == 1):
                    return {"returncode": 1, "timed_out": True}
                payload = {"data": {"message_id": f"om_effect_{recent_keys[key]}"}}
        elif "+messages-mget" in args:
            mid = args[args.index("--message-ids") + 1]
            if fault in {"historical-attempt", "restore-verify"} and days == 0:
                return {"returncode": 1, "timed_out": True}
            with closing(sqlite3.connect(ledger)) as db, db:
                chat, source, content = db.execute(
                    "SELECT chat,source,content FROM inbox WHERE id=?", (int(mid.rsplit("_", 1)[1]),),
                ).fetchone()
            payload = {"data": {"items": [{"message_id": mid, "parent_id": source, "root_id": event["root_id"], "chat_id": chat,
                                            "msg_type": "post", "body": {"content": content},
                                            "sender": {"id": fixtures.APP_ID, "id_type": "app_id", "sender_type": "app"}}]}}
            if fault == "missing-route":
                del payload["data"]["items"][0]["chat_id"]
        else:
            raise AssertionError(args)
        return {"returncode": 0, "stdout": json.dumps(payload)}

    monkeypatch.setattr(manager_returns, "_default_runner", provider)
    server = SimpleNamespace(registry_path=registry, lark_goal_topic_runtime=SimpleNamespace(snapshot_provider=lambda: snapshot))
    if fault.startswith("restore-") and fault != "restore-before-report":
        shutil.copytree(root, tmp_path / "before-dispatch")
    for days in (0, 2, 4):
        if fault.startswith("restore-") and days == 2:
            from loopx.control_plane.effect_runtime import restart_effect_runtime

            assert restart_effect_runtime(wait_for_exit=True)["stopped"]
            root.rename(tmp_path / "after-dispatch")
            shutil.copytree(tmp_path / "before-dispatch", root)
            if fault == "restore-before-report":
                with pytest.raises(ValueError, match="return recovery record unavailable or conflicting"):
                    report(root, route["goal_id"], route["agent_id"], route["request_id"],
                           "conclusion", "Different result.", registry=registry)
                assert not result_path.exists()
                publish()
            if fault == "restore-revoked":
                _write(_root(root) / "policy.json", {"schema_version": POLICY_SCHEMA, "sources": {}})
            if fault in {"restore-missing", "restore-reattached"}:
                witness_directory.rename(tmp_path / "detached")
            if fault == "restore-damaged":
                witness_file, = witness_directory.rglob("handoff.*.json")
                witness = json.loads(witness_file.read_text())
                witness["state"] = {}
                witness_file.write_text(json.dumps(witness))
        if days == 4 and fault == "restore-reattached":
            shutil.copytree(tmp_path / "detached", witness_directory, dirs_exist_ok=True)
        current_time = start + timedelta(days=days)
        recent_keys.clear()  # A later worker cannot rely on a provider's expired deduplication window.
        sender = manager_returns.LarkManagerReturnTransport(server, root)
        if days == 0 and fault == "historical-attempt":
            # Recreate a pre-upgrade receipt under its original content-derived provider key.
            attempts = []
            historical_text = f"Return ledger check.\n\n协作回复 · {route['agent_id']} · 委托 {route['request_id'][:8]}"
            send_return(root=root, registry=registry, snapshot_provider=lambda: snapshot, route=route, session=session,
                        turn=turn, text=historical_text, runner=provider, delivery_attempt_recorder=attempts.append)
            _write(
                result_path.with_name("conclusion.delivery.json"),
                {
                    "status": "verification_required",
                    "attempt": attempts[0],
                    "original_publisher": {"app_id": fixtures.APP_ID},
                },
            )
        drain(root, registry, ChatSessionStore(root), sender)
        if days == 2 and fault == "restore-reattached":
            assert reply_status(root, route)[0]["error"] == "return_recovery_evidence_unavailable"
        if days == 0 and fault in {"expires-in-preview", "expires-after-send", "exception-after-send"}:
            with closing(sqlite3.connect(ledger)) as db:
                count = db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0]
            assert count == (0 if fault == "expires-in-preview" else 1)
        if days == 0 and fault == "historical-attempt":
            assert reply_status(root, route)[0]["status"] == "verification_required"
        if days == 0 and fault == "independent-update":
            publish(update_id="second-observation")
            publish(update_id="second-observation")
            drain(root, registry, store=ChatSessionStore(root), external_sender=sender)
    with closing(sqlite3.connect(ledger)) as db, db:
        delivered = db.execute("SELECT chat,source,content FROM inbox").fetchall()
        request_counts = db.execute("SELECT COUNT(*),COUNT(DISTINCT request_key) FROM attempts").fetchone()
    assert len(delivered) == expected_deliveries
    for chat, source, content in delivered:
        assert chat == ("oc_wrong_audience" if fault == "wrong-chat" else fixtures.CHAT_ID)
        assert source == ("om_different_parent" if fault == "wrong-parent" else event["message_id"])
        assert "Return ledger check." in content
    if fault == "independent-update":
        assert request_counts == (2, 2)
    elif fault == "historical-unknown":
        assert request_counts == (0, 0)
    elif fault in {"restore-revoked", "restore-before-report", "restore-confirmed", "restore-verify", "restore-missing", "restore-damaged", "restore-reattached", "wrong-parent", "wrong-chat", "historical-attempt", "missing-route", "live-admission", "expires-in-preview", "expires-after-send", "exception-after-send"}:
        assert request_counts == (1, 1)
    else:
        assert request_counts == (2, 1)
    statuses = [row["status"] for row in reply_status(root, route)]
    assert statuses == [expected_status] * (2 if fault == "independent-update" else 1)

    from loopx.control_plane.collaboration.goal_instance_scope import (
        collaboration_goal_scope,
    )
    from loopx.control_plane.collaboration.inbox import read_inbox_transaction

    with collaboration_goal_scope(registry, goal_id=route["goal_id"], agents=(route["agent_id"],)) as scope:
        observed = read_inbox_transaction(root, {"operation": "reconciliation", "goal_id": route["goal_id"],
            "agent_id": route["agent_id"], "request_id": route["request_id"], "offset": 0, "limit": 1,
            "observed_at": current_time.isoformat(), "escalate_after_seconds": 86400}, scope=scope)
    assert observed["scan_complete"]
    assert observed["open_count"] == int(expected_status != "delivered")
    if observed["open_count"]:
        item = observed["rows"][0]
        assert item["mode"] == ("manual" if expected_status == "explicit_unverified" else "automatic_check")
        if fault in {"restore-missing", "restore-damaged", "restore-revoked", "historical-unknown"}:
            assert item["reason"] == "return_recovery_evidence_unavailable"
            assert item["unverified_since"] is None
        else:
            assert item["unverified_since"] == start.isoformat()
            assert observed["escalation_due_count"] == 1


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
