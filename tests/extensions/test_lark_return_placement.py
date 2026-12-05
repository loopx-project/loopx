"""Placement is checked against a durable receiver at send and readback."""

from contextlib import closing
import json
import sqlite3

import pytest
import test_lark_goal_topic_connections as topic_fixture

from loopx.extensions.lark.event_inbox import acknowledge_lark_event_inbox, ingest_lark_event_inbox
from loopx.extensions.lark.goal_channel_targets import read_goal_channel_targets
from loopx.extensions.lark.goal_topic_connections import decide_lark_topic_event
from loopx.extensions.lark.goal_topic_runtime import _inbox_config
from loopx.extensions.lark.inbox_reply import reply_lark_event_inbox, verify_lark_inbox_reply


def _source_message(threaded):
    event = {"schema_version": "lark_event_inbox_event_v0", "event_id": "event-placement",
             "chat_id": topic_fixture.CHAT_ID, "message_id": "om_return_source", "sender_id": "owner",
             "mentions": [{"id": topic_fixture.APP_ID}], "content": "Assess the placement"}
    if threaded:
        event.update(root_id="om_original_root", thread_id="omt_original_thread")
    return event


def _receiver(ledger, event, case, scan_day):
    with closing(sqlite3.connect(ledger)) as db, db:
        db.execute("create table received(id integer primary key, chat text, parent text, content text, key text, operation text, day int)")
    source_id = event["message_id"]
    threaded = "thread_id" in event
    source_root = event.get("root_id") or ("om_original_root" if threaded else None)
    sent_as_reply = {"reply-to-in-main-chat", "position-zero-in-main-chat"}
    operation = "+messages-reply" if threaded else "+messages-send"
    reads = []

    def provider(args):
        day = scan_day()
        if "auth" in args:
            response = {"appId": topic_fixture.APP_ID, "identities": {
                "bot": {"available": True, "verified": True, "appName": "LoopX Mew"}}}
        elif "chats" in args:
            response = {"data": {"chat_id": event["chat_id"]}}
        elif "+chat-members-list" in args:
            response = {"data": {"items": [{"app_id": topic_fixture.APP_ID}]}}
        elif operation in args:
            if threaded:
                assert args[args.index("--message-id") + 1] == source_id and "--reply-in-thread" in args
            else:
                assert args[args.index("--chat-id") + 1] == event["chat_id"] and "--reply-in-thread" not in args
            content = args[args.index("--content") + 1]
            if "--dry-run" in args:
                response = {"api": [{"body": {"msg_type": "post", "content": content}}]}
            else:
                chat = "oc_different_fixture" if case == "different-chat" else event["chat_id"]
                parent = source_id if threaded else None
                if case in sent_as_reply or case == "wrong-parent-in-same-thread":
                    parent = "om_other_source"
                with closing(sqlite3.connect(ledger)) as db, db:
                    effect_id = db.execute("insert into received(chat,parent,content,key,operation,day) values (?,?,?,?,?,?)",
                        (chat, parent, content, args[args.index("--idempotency-key") + 1], operation, day)).lastrowid
                response = {"data": {"message_id": source_id if case == "source-message-id" else f"om_effect_{effect_id}"}}
        elif "+messages-mget" in args or "api" in args:
            raw = "api" in args
            if raw:
                command, path = args[args.index("api") + 1 : args.index("api") + 3]
                assert command == "GET" and path.startswith("/open-apis/im/v1/messages/")
                mid = path.rsplit("/", 1)[-1]
            else:
                mid = args[args.index("--message-ids") + 1]
            if mid == source_root:
                original = {"message_id": mid, "chat_id": event["chat_id"], "thread_id": event["thread_id"]}
                return {"returncode": 0, "stdout": json.dumps({"data": {"items": [original]}})}
            with closing(sqlite3.connect(ledger)) as db:
                effect_id = 1 if mid == source_id else int(mid.removeprefix("om_effect_"))
                chat, parent, content = db.execute("select chat,parent,content from received where id=?", (effect_id,)).fetchone()
            body = json.loads(content)["zh_cn"]["content"][0][0]["text"]
            observed = {"message_id": mid, "chat_id": chat, "msg_type": "post", "content": body}
            if case in {"reply-to-in-main-chat", "cli-parent-alias"}:
                observed["reply_to"] = parent
            elif case == "position-zero-in-main-chat":
                observed["thread_message_position"] = 0
            elif case in {"promoted-root", "thread-without-position"}:
                observed["thread_id"] = "omt_promoted"
                if case == "promoted-root" or day == 4:
                    observed["thread_message_position"] = "-1"
            elif case == "malformed-parent" and day < 4:
                observed["reply_to"] = {}
            elif case == "malformed-position" and day < 4:
                observed["thread_message_position"] = "unknown"
            elif case in {"api-parent", "conflicting-parents", "parent-with-main-chat-position"}:
                observed.update(parent_id=parent, root_id=source_root)
                if case == "conflicting-parents":
                    observed["reply_to"] = "om_other_source"
                if case == "parent-with-main-chat-position":
                    observed["thread_message_position"] = "-1"
            elif case in {"cli-thread-only", "wrong-parent-in-same-thread", "missing-raw-parent"} or case.startswith("nested-source-"):
                observed.update(thread_id=event["thread_id"], thread_message_position="2")
                if raw and case != "missing-raw-parent":
                    observed.update(parent_id=parent, root_id=source_root)
                    if case == "nested-source-without-raw-thread":
                        del observed["thread_id"]
                    elif case == "nested-source-wrong-thread":
                        observed["thread_id"] = "omt_unrelated"
            if case == "missing-chat" and day < 4:
                del observed["chat_id"]
            reads.append({"day": day, "message": mid, "raw": raw,
                          "placement": {k:v for k,v in observed.items() if k != "content"}})
            response = {"data": {"items": [observed]}}
        else:
            raise AssertionError(args)
        return {"returncode": 0, "stdout": json.dumps(response)}

    return provider, reads


@pytest.mark.parametrize("case,threaded,verdict", [
    ("main-chat", False, "verified"),
    ("promoted-root", False, "verified"),
    ("reply-to-in-main-chat", False, "conflict"),
    ("position-zero-in-main-chat", False, "conflict"),
    ("thread-without-position", False, "recover"),
    ("malformed-parent", False, "recover"),
    ("malformed-position", False, "recover"),
    ("missing-chat", False, "recover"),
    ("source-message-id", False, "conflict"),
    ("different-chat", False, "conflict"),
    ("api-parent", True, "verified"),
    ("cli-parent-alias", True, "verified"),
    ("conflicting-parents", True, "conflict"),
    ("parent-with-main-chat-position", True, "conflict"),
    ("cli-thread-only", True, "verified"),
    ("wrong-parent-in-same-thread", True, "conflict"),
    ("missing-raw-parent", True, "unknown"),
    ("nested-source-without-root", True, "verified"),
    ("nested-source-without-raw-thread", True, "unknown"),
    ("nested-source-wrong-thread", True, "conflict"),
], ids=lambda value: value if isinstance(value, str) else None)
def test_explicit_placement_can_only_verify_the_original_result(tmp_path, case, threaded, verdict):
    kwargs, _, bindings = topic_fixture._manager_fixture(tmp_path)
    root = tmp_path / "runtime"
    event = _source_message(threaded)
    if case.startswith("nested-source-"):
        del event["root_id"]
        event["parent_id"] = "om_intermediate_parent"
    targets = read_goal_channel_targets(kwargs["target_path"])
    ingress = decide_lark_topic_event(target_payload=targets, binding_payloads={"goal-alpha": bindings}, event=event)["route"]
    config, _ = _inbox_config(runtime_root=root, route=ingress, target_payload=targets)
    ingest_lark_event_inbox(project=root, config_path=config, events=[event], execute=True)
    acknowledge_lark_event_inbox(project=root, config_path=config, message_ids=[event["message_id"]], execute=True)
    ledger = tmp_path / "provider.sqlite"
    day = 0
    provider, reads = _receiver(ledger, event, case, lambda: day)
    placement = "source_thread" if threaded else "chat_root"
    args = {"project": root, "config_path": config, "message_id": event["message_id"], "text": "Placement receipt.",
            "reply_placement": placement, "runner": provider, "finalize_reactions": False}
    attempts = []
    sent = reply_lark_event_inbox(**args, content_format="markdown", execute=True, delivery_attempt_recorder=attempts.append)
    assert sent["external_write_performed"]
    (receipt,) = attempts
    history = [sent]
    for day in (2, 4):
        history.append(verify_lark_inbox_reply(**args, attempt=receipt))
    with closing(sqlite3.connect(ledger)) as db:
        effects, keys = db.execute("select count(*), count(distinct key) from received").fetchone()
    states = [{k: r.get(k) for k in ("reply_verified", "verification_performed", "blocker")} for r in history]
    evidence = {"case": case, "threaded": threaded, "verdict": verdict, "history": states,
                "reads": reads, "effects": effects, "keys": keys, "locator": receipt["message_ref"]}
    (tmp_path / "placement-trace.json").write_text(json.dumps(evidence, indent=2))
    assert effects == keys == 1
    assert [r.get("reply_verified") for r in history] == {
        "verified": [True, True, True], "conflict": [False, False, False],
        "recover": [False, False, True], "unknown": [False, False, False],
    }[verdict]
    if verdict in {"recover", "unknown"}:
        assert history[1]["blocker"] == "provider_verification_unavailable"
    if verdict == "conflict":
        assert all(r["blocker"] == "provider_delivery_mismatch" for r in history[1:])
