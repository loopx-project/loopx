"""Process-exit recovery through the registered return pump and a separate receiver store."""
import json
import multiprocessing
import os
import shutil
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from test_lark_manager_returns import _source_readback

from loopx.capabilities.manager_context import _root, _write, acknowledge, roundtrip
from loopx.capabilities.manager_context.roundtrip import drain, report
from loopx.capabilities.native_chat.transports import ChatConversationTransports
from loopx.chat_store import ChatSessionStore
from loopx.control_plane.effect_runtime import restart_effect_runtime
from loopx.extensions.lark import manager_returns
from loopx.extensions.lark.event_inbox import (
    acknowledge_lark_event_inbox,
    load_lark_event_inbox_config,
)
from loopx.extensions.lark.inbox_reactions import record_lark_inbox_reaction

pytest_plugins = ("test_lark_manager_returns",)


def _worker(root, registry, snapshot, event, ledger, clock, stop, *, composed, checkpointed):
    store = ChatSessionStore(root)
    if stop == "admitted":
        append = store.append_message

        def append_and_exit(*args, **kwargs):
            append(*args, **kwargs)
            os._exit(83)

        store.append_message = append_and_exit

    if stop == "stale-projection":
        before_dispatch = roundtrip._ReturnAttemptRecorder.before_provider_dispatch

        def copy_old_projection(recorder, provider):
            delivery, = (_root(root) / "replies").glob("*/conclusion.delivery.json")
            (ledger.parent / "before-checkpoint.json").write_bytes(delivery.read_bytes())
            before_dispatch(recorder, provider)

        roundtrip._ReturnAttemptRecorder.before_provider_dispatch = copy_old_projection

    def provider(args):
        if any(op in args for op in ("auth", "chats", "+chat-members-list")):
            payload = _source_readback(args)
        elif "+messages-reply" in args:
            body = args[args.index("--content") + 1]
            if "--dry-run" in args:
                if stop in {"preview", "revoked"}:
                    os._exit(83)
                payload = {"api": [{"body": {"msg_type": "post", "content": body}}]}
            else:
                if stop == "checkpoint":
                    os._exit(83)
                parent = args[args.index("--message-id") + 1]
                key = args[args.index("--idempotency-key") + 1]
                with closing(sqlite3.connect(ledger)) as db, db:
                    seq = db.execute("insert into effects(worker,at,parent,key,body) values (?,?,?,?,?)",
                                     (os.getpid(), clock.isoformat(), parent, key, body)).lastrowid
                if stop in {"effect", "stale-projection"}:
                    os._exit(83)
                payload = {"data": {"message_id": f"om_effect_{seq}"}}
        elif "+messages-mget" in args:
            mid = args[args.index("--message-ids") + 1]
            with closing(sqlite3.connect(ledger)) as db:
                parent, body = db.execute("select parent,body from effects where id=?", (int(mid.rsplit("_", 1)[1]),)).fetchone()
            payload = {"data": {"items": [{"message_id": mid, "parent_id": parent, "root_id": event["root_id"],
                "chat_id": event["chat_id"], "msg_type": "post", "body": {"content": body},
                "sender": {"id": _source_readback(["auth"])["appId"], "id_type": "app_id", "sender_type": "app"}}]}}
        else:
            raise AssertionError(args)
        return {"returncode": 0, "stdout": json.dumps(payload)}

    # Only this child can reach this provider and process-exit hook.
    manager_returns._default_runner = provider
    server = SimpleNamespace(registry_path=registry, lark_goal_topic_runtime=SimpleNamespace(snapshot_provider=lambda: snapshot))
    transport = manager_returns.LarkManagerReturnTransport(server, root)
    if not checkpointed:
        transport = SimpleNamespace(send_with_attempt=transport.send_with_attempt, verify=transport.verify)
    if composed:
        composition = ChatConversationTransports(observe_default=lambda _: {})
        composition.default_return = transport
        transport = composition
    drain(root, registry, store, transport, now=clock)


@pytest.mark.parametrize("original_lark_return", ["exact"], indirect=True)
@pytest.mark.parametrize(("cut", "composed", "split", "qualified", "expected"), [
    ("admitted", False, False, True, "delivered"),
    ("preview", True, False, True, "delivered"),
    ("checkpoint", False, False, True, "explicit_unverified"),
    ("effect", True, False, True, "explicit_unverified"),
    ("effect", True, True, True, "explicit_unverified"),
    ("stale-projection", False, False, True, "explicit_unverified"),
    ("revoked", True, False, True, "delivered"),
    ("admitted", False, False, False, "explicit_unverified"),
])
def test_takeover_after_child_exits(original_lark_return, tmp_path, monkeypatch, cut, composed, split, qualified, expected):
    root, registry, snapshot, _, _, route, event, config = original_lark_return
    monkeypatch.setenv("LOOPX_RETURN_WITNESS_DIR", str(tmp_path / "detached"))
    acknowledge_lark_event_inbox(project=root, config_path=config, message_ids=[event["message_id"]], execute=True)
    inbox = load_lark_event_inbox_config(project=root, config_path=config)["inbox_path"]
    record_lark_inbox_reaction(inbox=inbox, message_id=event["message_id"], phase="received", reaction_id="reaction_Get", emoji_type="Get")
    acknowledge(root, route["goal_id"], route["agent_id"], route["request_id"], "adopt", "Accepted.", registry=registry)
    text = "A single return." if not split else "分段结果\n\n" + "测" * 11500
    report(root, route["goal_id"], route["agent_id"], route["request_id"], "conclusion", text, registry=registry)
    restore_runtime = cut == "admitted" and qualified
    before_prepare = tmp_path / "before-prepare"
    if restore_runtime:
        shutil.copytree(root, before_prepare)
    ledger = tmp_path / "receiver.sqlite"
    with closing(sqlite3.connect(ledger)) as db, db:
        db.execute("create table effects(id integer primary key,worker integer,at text,parent text,key text,body text)")
    now = datetime.now(UTC)

    def child(at, stop=None, can_checkpoint=True):
        proc = multiprocessing.get_context("spawn").Process(target=_worker,
            args=(root, registry, snapshot, event, ledger, at, stop), kwargs={"composed": composed, "checkpointed": can_checkpoint})
        proc.start()
        try:
            proc.join(30)
            assert proc.exitcode == (83 if stop else 0)
            return proc.pid
        finally:
            if proc.is_alive():
                proc.kill()
                proc.join(5)
            proc.close()

    old = child(now, cut, qualified)
    state_path = _root(root) / "replies" / route["request_id"] / "conclusion.delivery.json"
    admitted = json.loads(state_path.read_bytes())
    assert restart_effect_runtime(wait_for_exit=True)["stopped"]
    if restore_runtime:
        root.rename(tmp_path / "after-original")
        shutil.copytree(before_prepare, root)
        assert not state_path.exists()
    deadline = now + timedelta(seconds=60)
    child(deadline - timedelta(microseconds=1))
    early = json.loads(state_path.read_bytes())
    after_unqualified = None
    if cut == "preview":
        child(deadline, can_checkpoint=False)
        after_unqualified = json.loads(state_path.read_bytes())
    if cut == "stale-projection":
        before = (tmp_path / "before-checkpoint.json").read_bytes()
        assert json.loads(before)["admission"]["dispatch_started"] is False
        state_path.write_bytes(before)
    if cut == "revoked":
        policy_path = _root(root) / "policy.json"
        grant = policy_path.read_bytes()
        _write(policy_path, {**json.loads(grant), "sources": {}})
        child(deadline)
        assert json.loads(state_path.read_bytes()) == admitted
        with closing(sqlite3.connect(ledger)) as db:
            assert db.execute("select count(*) from effects").fetchone()[0] == 0
        policy_path.write_bytes(grant)
    resume_at = deadline + timedelta(days=2) if restore_runtime else deadline
    new = child(resume_at)
    final = state_path.read_bytes()
    child(resume_at + timedelta(days=2))
    assert state_path.read_bytes() == final
    with closing(sqlite3.connect(ledger)) as db:
        effects = db.execute("select worker,at,parent,key,body from effects order by id").fetchall()
    trace = {"cut": cut, "composed": composed, "split": split, "qualified": qualified,
             "admission": {key: admitted["admission"].get(key) for key in ("admitted_at", "expires_at", "dispatch_started", "dispatch_protocol")},
             "old_pid": old, "successor_pid": new, "original_exit_code": 83, "final_status": json.loads(final)["status"],
             "restored_runtime": restore_runtime, "resumed_at": resume_at.isoformat(),
             "receiver_effects": len(effects), "receiver_workers": [row[0] for row in effects], "early_unchanged": early == admitted,
             "unqualified_unchanged": None if after_unqualified is None else after_unqualified == admitted}
    (tmp_path / "takeover-trace.json").write_text(json.dumps(trace))
    assert admitted["status"] == "admitted" and early == admitted
    assert json.loads(final)["status"] == expected
    assert (admitted["admission"].get("dispatch_protocol") == "checkpoint_before_effect_v1") == qualified
    assert admitted["admission"]["dispatch_started"] == (cut in ("checkpoint", "effect", "stale-projection"))
    assert after_unqualified is None or after_unqualified == admitted
    expected_worker = new if expected == "delivered" else old if cut in {"effect", "stale-projection"} else None
    assert len(effects) == int(expected_worker is not None)
    if effects:
        worker, at, parent, key, body = effects[0]
        assert worker == expected_worker and parent == event["message_id"] and key.startswith("loopx-")
        assert at == (resume_at if expected == "delivered" else now).isoformat()
        assert ("分段结果" if split else text) in body
