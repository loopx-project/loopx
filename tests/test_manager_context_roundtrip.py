"""One delegation automatically returns a conclusion without a second question."""

from contextlib import ExitStack, closing
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
import shutil

import pytest

from loopx.capabilities.manager_context import (
    _root,
    _write,
    acknowledge,
    authority,
    deliver,
    pending,
    register_ingress,
    POLICY_SCHEMA,
)
from loopx.capabilities.manager_context.roundtrip import (
    ReturnService,
    ReturnResolutionBlocked,
    _hash,
    drain,
    project_chat_return_deliveries,
    project_chat_session_snapshot,
    report,
    reply_status,
)
from loopx.control_plane.collaboration.action_store import ChatActionStore
from loopx.chat.store import ChatSessionStore
from loopx.control_plane.collaboration import conversation_scope


@pytest.fixture
def frozen_private_reply(tmp_path):
    """Existing provider/Chat receipts, without starting a model or consumer."""
    from loopx.control_plane.collaboration import conversation_reply_context
    from loopx.extensions.lark.conversation_identity import identity_ref, lark_private_source

    store = ChatSessionStore(tmp_path)
    event = {"message_id": "om_current", "parent_id": "om_parent", "root_id": "om_root",
             "thread_id": "omt_topic", "chat_id": "oc_owner", "sender_id": "ou_owner",
             "sender_type": "user", "chat_type": "p2p"}
    provider = identity_ref("cli_fixture")
    source = lark_private_source(provider_ref=provider, event=event)
    saved = {"kind": "bound_steward", "project_ref": "a" * 24, "workspace_path": str(tmp_path),
             "audience": "bound_owner", "grant": "portfolio_read", "binding_id": "b" * 24,
             "provider_ref": provider, "operator_ref": source["sender_ref"],
             "source_ref": source["source_ref"], "goal_ids": []}
    session = store.create_session(goal_id="loopx-manager", agent_id="codex",
        adapter_kind="codex_app_server", upstream_thread_id="original", steward_context=saved,
        channel_id=f"manager.external.native.{saved['binding_id']}.{source['source_ref']}")
    parent = "Original parent with a code sample.\n\n```py\nprint('example')\n```"
    source_text = "只核对这次修改。\n\nCurrent user message:\n用户自己输入的字样也要保留。"
    context = {**event, "source_conversation_id": event["chat_id"], "reply_context": {
        "message_id": event["parent_id"], "conversation_id": event["chat_id"], "content": parent},
        "thread_context": {"conversation_id": event["chat_id"], "root_message_id": event["root_id"],
            "thread_id": event["thread_id"], "messages": [
                {"message_id": event["root_id"], "conversation_id": event["chat_id"], "thread_id": event["thread_id"],
                 "position": -1, "content": "Earlier topic introduction", "sender": {"id": "ou_owner", "kind": "user"}},
                {"message_id": event["message_id"], "conversation_id": event["chat_id"], "thread_id": event["thread_id"],
                 "position": 2, "content": source_text}]}}
    text = conversation_reply_context(context)["context_text"] + "\n\nCurrent user message:\n" + source_text
    request = identity_ref(provider, event["message_id"])
    turn, _ = store.create_turn(session["session_id"], client_turn_id=f"external-{request}", message=text, origin="lark")
    correlation = {"request_ref": request, "binding_id": saved["binding_id"], "source": source,
                   "session_id": session["session_id"], "turn_id": turn["turn_id"]}
    native = {**correlation, "message": text, "command": None}
    record = {**correlation, "event": event, "reply_context_message": text, "reply_context_source_text": source_text}
    for directory, value in (("external-requests", native), ("lark-private-deliveries", record)):
        _write(store.root / directory / f"{request}.json", value)
    return store, session, turn, request, native, record, source_text, parent


@pytest.fixture
def private_snapshot(frozen_private_reply, tmp_path):
    """Exercise provider history at its shipped HTTP composition boundary."""
    import http.client
    from types import SimpleNamespace
    from urllib.parse import urlencode

    from loopx.chat.server import ChatHTTPServer, ChatRequestHandler

    store, session, *_ = frozen_private_reply
    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.chat_store, server.verbose = store, False
    server.registry_path, server.runtime_root = tmp_path / "absent.json", tmp_path
    server.runtime_controller = SimpleNamespace(
        recover_exited_turn=lambda _: None, close=lambda: None,
        # Chat keeps its own storage when no registry names another root.
        coordination_runtime_root=store.root.parent,
    )
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()

    def read(*, expected_status=200, session_id=session["session_id"], headers=None, path=None, raw=False, **query):
        connection = http.client.HTTPConnection(*server.server_address, timeout=15)
        with closing(connection):
            connection.request("GET", path or f"/api/chat/sessions/{session_id}?{urlencode(query)}",
                               headers=headers or {})
            response = connection.getresponse()
            body = response.read()
            if raw:
                return response.status, dict(response.getheaders()), body
            payload = json.loads(body)
            assert response.status == expected_status, payload
            return payload

    try:
        yield read
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_frozen_private_reply_projects_original_text_without_mutating_model_input(frozen_private_reply, tmp_path, private_snapshot):
    store, session, turn, _, _, _, source_text, parent = frozen_private_reply
    before = {str(p): p.read_bytes() for p in store.root.rglob("*") if p.is_file()}
    # The core projection carries no provider history; the composition root joins it.
    generic = project_chat_session_snapshot(tmp_path, store, session["session_id"], registry=tmp_path / "absent.json",
                                          message_limit=1)
    assert "reply_context" not in generic["messages"][0]
    for scoped in (False, True):
        snapshot = private_snapshot(message_limit=1, **({"turn_id": turn["turn_id"]} if scoped else {}))
        message = snapshot["messages"][0]
        assert message["text"] == turn["message"]
        assert message["reply_context"]["source_text"] == source_text
        assert message["reply_context"]["parent"]["content"] == parent
        assert message["reply_context"]["parent"]["complete"] is True
        assert [row["content"] for row in message["reply_context"]["thread"]["messages"]] == ["Earlier topic introduction"]
    assert {str(p): p.read_bytes() for p in store.root.rglob("*") if p.is_file()} == before


def test_saved_answer_reads_only_its_original_question_and_exact_answer(frozen_private_reply, private_snapshot):
    store, session, turn, _, _, _, source_text, _ = frozen_private_reply
    sid, tid = session["session_id"], turn["turn_id"]
    answer = store.append_message(sid, role="agent", text="The saved answer", turn_id=tid)
    store.append_message(sid, role="agent", text="Later answer from the same Turn", turn_id=tid)
    no_turn = store.append_message(sid, role="agent", text="An older saved answer without a Turn")
    other_session = store.create_session(goal_id="notes", agent_id="codex", adapter_kind="codex_app_server",
                                         upstream_thread_id="another-conversation")
    foreign = store.append_message(other_session["session_id"], role="agent", text="An answer from another Session")
    journal = store.sessions_root / sid / "messages.jsonl"
    before = journal.read_bytes()

    response = private_snapshot(report_message_id=answer["message_id"])
    assert response["session"]["session_id"] == sid
    assert response["report_message_id"] == answer["message_id"]
    assert response["active_turn"] is None
    question, saved = response["messages"]
    assert question["reply_context"]["source_text"] == source_text
    assert saved == answer
    assert private_snapshot(report_message_id=answer["message_id"], turn_id=tid) == response
    assert private_snapshot(report_message_id=answer["message_id"], turn_id="unrelated-turn")["messages"] == []
    assert private_snapshot(report_message_id=no_turn["message_id"])["messages"] == [no_turn]
    for unavailable in (foreign["message_id"], question["message_id"]):
        assert private_snapshot(report_message_id=unavailable)["messages"] == []
    private_snapshot(report_message_id=answer["message_id"], message_limit=200, expected_status=400)
    assert journal.read_bytes() == before


def test_history_pages_reread_provider_receipts_and_fail_on_unreadable_journal(
        frozen_private_reply, private_snapshot):
    store, session, turn, request, *_ = frozen_private_reply
    sid = session["session_id"]
    answer = store.append_message(sid, role="agent", text="Original answer", turn_id=turn["turn_id"])
    assistant = store.create_session(goal_id="notes", agent_id="codex", adapter_kind="codex_app_server",
                                     upstream_thread_id="assistant")
    other_id = assistant["session_id"]
    other = store.append_message(other_id, role="agent", text="The second conversation")
    journal = store.sessions_root / sid / "messages.jsonl"
    first = private_snapshot(message_limit=1)
    assert "reply_context" in first["messages"][0]
    cursor = first["message_page"]["next_cursor"]
    # Reading the other Bot between pages must not force another decode of this
    # unchanged journal or substitute the other Session's messages.
    assert private_snapshot(session_id=other_id, message_limit=1)["messages"] == [other]
    assert private_snapshot(message_limit=1, message_cursor=cursor)["messages"] == [answer]
    # Cached parsing must not keep a deleted provider receipt visible.
    (store.root / "lark-private-deliveries" / f"{request}.json").unlink()
    fresh = private_snapshot(message_limit=1)
    assert "reply_context" not in fresh["messages"][0]
    assert fresh["message_page"] == first["message_page"]
    # Make the real TypeScript reader fail even with a warm transcript.
    journal.rename(journal.with_suffix(".saved"))
    journal.mkdir()
    rejected = private_snapshot(message_limit=1, message_cursor=cursor, expected_status=503)
    assert "history is temporarily unavailable" in rejected["error"]


def test_warm_history_keeps_frozen_prefix_and_rejects_same_stamp_rewrite(
        frozen_private_reply, private_snapshot, monkeypatch):
    store, session, turn, *_ = frozen_private_reply
    sid = session["session_id"]
    answer = store.append_message(sid, role="agent", text="Original answer", turn_id=turn["turn_id"])
    first = private_snapshot(message_limit=1)
    cursor = first["message_page"]["next_cursor"]
    extra = store.append_message(sid, role="agent", text="Later result")
    second = private_snapshot(message_limit=1, message_cursor=cursor)
    assert second["messages"] == [answer] and second["message_page"]["next_cursor"] is None
    assert private_snapshot(message_limit=3)["messages"][-1] == extra

    path = store.sessions_root / sid / "messages.jsonl"
    stat = path.stat()
    original = path.read_bytes()
    rewritten = original.replace(b"Original answer", b"Modified answer", 1)
    assert len(rewritten) == len(original) and rewritten != original
    stat_path = Path.stat
    for replace in (False, True):
        path.write_bytes(original)
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        private_snapshot(message_limit=1)
        target = path.with_suffix(".replacement") if replace else path
        target.write_bytes(rewritten)
        os.utime(target, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        if replace:
            target.replace(path)
        # A filesystem can expose the same metadata for different journal bytes.
        with monkeypatch.context() as observation:
            observation.setattr(Path, "stat", lambda item, *a, **kw: stat if item == path else stat_path(item, *a, **kw))
            rejected = private_snapshot(message_limit=1, message_cursor=cursor, expected_status=400)
            assert "history cursor source changed" in rejected["error"]
    assert private_snapshot(message_limit=3)["messages"][1]["text"] == "Modified answer"
    path.write_bytes(rewritten + b"{invalid record}\n")
    rejected = private_snapshot(message_limit=3, expected_status=400)
    assert "invalid Chat journal record" in rejected["error"]
    path.write_bytes(rewritten)
    assert private_snapshot(message_limit=3)["messages"][-1] == extra


def test_reply_history_keeps_failed_and_recorded_recovery_context(frozen_private_reply, tmp_path, private_snapshot):
    store, session, original, request, native, record, source_text, _ = frozen_private_reply
    client = f"external-{request}-recovery-21-quota-1"
    store.update_turn(session["session_id"], original["turn_id"], status="failed", error_code="synthetic_upstream_failure")
    store.release_active_turn(session["session_id"], original["turn_id"])
    recovery, _ = store.create_turn(session["session_id"], client_turn_id=client, message=original["message"], origin="lark")
    native.update(turn_id=recovery["turn_id"], context_recovery={"client_turn_id": client, "failed_turn_id": original["turn_id"]})
    record["turn_id"] = recovery["turn_id"]
    for directory, row in (("external-requests", native), ("lark-private-deliveries", record)):
        _write(store.root / directory / f"{request}.json", row)
    snapshot = private_snapshot()
    assert [m["reply_context"]["source_text"] for m in snapshot["messages"]] == [source_text, source_text]
    # A plausible-looking suffix without its original native receipt is not a source.
    store.update_turn(session["session_id"], recovery["turn_id"], status="completed")
    store.release_active_turn(session["session_id"], recovery["turn_id"])
    store.create_turn(session["session_id"], client_turn_id=f"external-{request}-recovery-999", message=original["message"], origin="lark")
    snapshot = private_snapshot()
    assert "reply_context" not in snapshot["messages"][-1]


def test_private_reply_view_requires_exact_frozen_source(frozen_private_reply, private_snapshot):
    store, session, turn, request, native, record, _, _ = frozen_private_reply
    path = store.root / "lark-private-deliveries" / f"{request}.json"
    native_path = store.root / "external-requests" / f"{request}.json"
    turn_path = store._turn_path(session["session_id"], turn["turn_id"])
    journal_path = store.sessions_root / session["session_id"] / "messages.jsonl"
    saved_record = path.read_bytes()
    saved_native = native_path.read_bytes()
    saved_turn = turn_path.read_bytes()
    saved_journal = journal_path.read_bytes()

    for drift in (
        "session", "turn", "binding", "source", "native_message", "frozen_message",
        "parent", "thread", "order", "timestamp", "sender", "event_shape",
        "missing", "user_spoof", "foreign_origin",
    ):
        path.write_bytes(saved_record)
        native_path.write_bytes(saved_native)
        turn_path.write_bytes(saved_turn)
        journal_path.write_bytes(saved_journal)
        cur_native = json.loads(saved_native)
        cur_record = json.loads(saved_record)
        if drift in {"session", "turn", "binding"}:
            cur_record[{"session": "session_id", "turn": "turn_id", "binding": "binding_id"}[drift]] = "foreign"
        elif drift == "source":
            cur_record["source"] = {**cur_record["source"], "source_ref": "d" * 24}
        elif drift == "native_message":
            cur_native["message"] = "different input"
        elif drift == "frozen_message":
            cur_record["reply_context_message"] += "changed"
        elif drift == "event_shape":
            cur_record["event"] = []
        elif drift in {"parent", "thread"}:
            cur_record["event"]["parent_id" if drift == "parent" else "thread_id"] = "foreign"
        elif drift in {"order", "timestamp", "sender"}:
            # Keep all correlation text identical, but challenge the wire decoder's ordering oracle.
            replacement = {"order": '"position":-2', "timestamp": '"position":-1,"created_at":{}',
                           "sender": '"position":-1,"sender":"invalid"'}[drift]
            text = turn["message"].replace('"position":-1', replacement)
            if drift == "sender":
                text = text.replace(',"sender":{"id":"ou_owner","kind":"user"}', '')
            cur_native["message"] = cur_record["reply_context_message"] = text
            _write(turn_path, {**turn, "message": text})
            store.append_message(session["session_id"], role="user", text=text, turn_id=turn["turn_id"], origin="lark")
        _write(path, cur_record)
        _write(native_path, cur_native)
        if drift in {"missing", "user_spoof"}:
            path.unlink()
        if drift == "foreign_origin":
            store.append_message(session["session_id"], role="user", text=turn["message"], turn_id=turn["turn_id"], origin="peer")
        snapshot = private_snapshot()
        message = snapshot["messages"][-1]
        assert "reply_context" not in message, drift
        assert message["text"] in {turn["message"], cur_record["reply_context_message"]}, drift


@pytest.fixture
def flow(tmp_path):
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "goals": [
                    {
                        "id": "research",
                        "repo": str(tmp_path),
                        "coordination": {"registered_agents": ["worker"]},
                    }
                ]
            }
        )
    )
    store = ChatSessionStore(tmp_path)
    seq = [0]

    def create(external=False, project=False, brief=None, source_store=None, native=False):
        seq[0] += 1
        call_n = seq[0]
        client_turn_id = "question" if call_n == 1 else f"question-{call_n}"
        source_id = "lark:om_fixture_source" if call_n == 1 else f"lark:om_fixture_source_{call_n}"
        actual_store = source_store or store
        session = actual_store.create_session(
            goal_id="research" if project else "loopx-manager",
            agent_id="codex",
            adapter_kind="codex_app_server",
            upstream_thread_id="test",
            channel_id=("goal.research" if project else "manager.external.native.fixture.owner" if native
                        else "manager.external.test" if external else "manager"),
        )
        turn, _ = actual_store.create_turn(
            session["session_id"],
            client_turn_id=client_turn_id,
            message="Investigate this new constraint",
            origin="lark" if external else "web",
        )
        target = {"goal_id": "research", "agent_id": "worker"}
        if external:
            _write(
                _root(tmp_path) / "policy.json",
                {
                    "schema_version": POLICY_SCHEMA,
                    "sources": {
                        session["channel_id"]: {
                            "local_delivery_scope": "selected", "sender_ids": ["owner"],
                            "targets": [target],
                        }
                    },
                },
            )
            register_ingress(
                tmp_path,
                session_id=session["session_id"],
                client_turn_id=client_turn_id,
                channel=session["channel_id"],
                sender_id="owner",
                message=turn["message"],
                source_id=source_id,
            )
        receipt = deliver(
            tmp_path, registry, session=session, turn=turn,
            request={**target, **({"brief": brief} if brief else {})},
            source_store=source_store,
        )
        actual_store.update_turn(
            session["session_id"],
            turn["turn_id"],
            status="completing",
            response={
                "message": "Delivered; a conclusion will return here.",
                "context_handoff_receipt": receipt,
            },
        )
        actual_store.finalize_managed_turn_completion(session["session_id"], turn["turn_id"])
        return session, turn, receipt

    return tmp_path, registry, store, create


@pytest.mark.parametrize(
    ("peer_database", "exact"),
    [("exclusive_writer", True), ("unavailable", False)],
    ids=["exclusive_writer-source-session", "unavailable-legacy"],
)
def test_original_chat_route_remains_independent_of_peer_mailbox(flow, peer_database, exact, monkeypatch):
    from contextlib import closing
    import sqlite3

    from loopx.capabilities.manager_context.roundtrip import _route, register
    from loopx.control_plane.collaboration.peer_mailbox import DATABASE
    from loopx.control_plane.collaboration.peers import read_inbox, request

    root, registry, store, create = flow
    config = json.loads(registry.read_text())
    if exact:
        config.update(profile_id="source_session_v1", session_bindings=[], session_receipts=[], lifetime_receipts=[])
        config["goals"][0].update(status="active", goal_instance_id="ginst_" + "a" * 32)
    config["goals"][0]["coordination"]["registered_agents"].append("reviewer")
    registry.write_text(json.dumps(config))
    session, turn, chat = create()
    brief = {"schema_version": "collaboration_brief_v0", "purpose": "Check an independent input",
             "context": "Keep the original route", "constraints": [], "inputs": [],
             "acceptance": ["Inspect the evidence"], "return_requirement": "Return the finding"}
    peer = request(root, registry, "research", "worker", "reviewer", "independent-peer", brief)
    assert peer["request_id"] != chat["request_id"]
    acknowledge(root, "research", "reviewer", peer["request_id"], "adopt", "Review the peer input", registry=registry)
    path = _root(root) / "roundtrips" / (chat["request_id"] + ".json")
    saved = path.read_bytes()
    database = _root(root) / DATABASE
    rid = chat["request_id"]
    sid = session["session_id"]
    acknowledge(root, "research", "worker", rid, "adopt", "Review the original input", registry=registry)
    report(root, "research", "worker", rid, "conclusion", "Verified the original evidence", registry=registry)
    unopened_session, unopened_turn, unopened = create()

    class InterruptedAfterAppend(BaseException):
        pass

    def no_external_delivery(*_):
        pytest.fail("An owner-only return cannot send an external message")

    append_message = store.append_message

    def interrupt_after_append(*args, **kwargs):
        message = append_message(*args, **kwargs)
        if kwargs.get("origin") == "manager_followup":
            raise InterruptedAfterAppend()
        return message

    initial_clock = datetime.now(timezone.utc)
    recovery_clock = initial_clock + timedelta(seconds=3)
    with monkeypatch.context() as interrupted:
        interrupted.setattr(store, "append_message", interrupt_after_append)
        with pytest.raises(InterruptedAfterAppend):
            drain(root, registry, store, no_external_delivery, now=initial_clock)
    [committed] = [message for message in store.messages(sid) if message.get("origin") == "manager_followup"]

    def original_readback():
        register(root, chat, session, turn)
        route = _route(root, chat)
        assert route["session_id"] == session["session_id"]
        assert route["client_turn_id"] == turn["client_turn_id"]
        assert path.read_bytes() == saved
        reopened = ChatSessionStore(root)
        with monkeypatch.context() as recovery:
            if exact:
                state = _root(root) / "replies" / rid / "conclusion.delivery.json"
                admitted = state.read_bytes()
                assert json.loads(admitted)["status"] == "admitted"
                with monkeypatch.context() as invalid_readback:
                    invalid_readback.setattr(reopened, "read_history_message",
                        lambda *_, **_options: {**committed, "turn_id": "different-turn"})
                    assert drain(root, registry, reopened, no_external_delivery, now=recovery_clock) == 0
                assert state.read_bytes() == admitted

                def unexpected_append(*args, **kwargs):
                    pytest.fail("Recovering an existing private result must not append another message")

                recovery.setattr(reopened, "append_message", unexpected_append)
            assert drain(root, registry, reopened, no_external_delivery, now=recovery_clock) == 1
        assert drain(root, registry, reopened, no_external_delivery, now=recovery_clock) == 0
        messages = project_chat_return_deliveries(root, sid, reopened.messages(sid), source_store=reopened, registry=registry)
        [returned] = [message for message in messages if message.get("origin") == "manager_followup"]
        assert returned["message_id"] == committed["message_id"] and returned["turn_id"] == turn["turn_id"]
        assert returned["return_delivery"]["status"] == "delivered"

        def publish_update():
            return report(root, "research", "worker", rid, "conclusion", "Verified a correction after restart",
                          update_id="correction", registry=registry)

        update = publish_update()
        assert update["status"] == "queued_for_original_conversation" and update["result_key"] != "conclusion"
        assert publish_update()["result_key"] == update["result_key"]
        assert drain(root, registry, reopened, no_external_delivery, now=recovery_clock) == 1
        assert drain(root, registry, reopened, no_external_delivery, now=recovery_clock) == 0
        messages = project_chat_return_deliveries(root, sid, reopened.messages(sid), source_store=reopened, registry=registry)
        returns = [message for message in messages if message.get("origin") == "manager_followup"]
        assert [message["return_delivery"]["status"] for message in returns] == ["delivered", "delivered"]
        assert {message["turn_id"] for message in returns} == {turn["turn_id"]}
        assert returns[1]["text"].startswith("Verified a correction after restart")

        unopened_id = unopened["request_id"]
        if exact:
            # With a Chat action store, the CLI records the read in a second
            # runtime call after checking the receiver's linked work.
            ChatActionStore(store.root / "actions")
        [offered] = read_inbox(root, registry, "research", "worker", request_id=unopened_id)["items"]
        assert offered["request_id"] == unopened_id
        assert acknowledge(root, "research", "worker", unopened_id, "adopt",
                           "Assess the newly read evidence", registry=registry)["decision"] == "adopt"
        report(root, "research", "worker", unopened_id, "conclusion", "Verified a second original request",
               registry=registry)
        assert drain(root, registry, reopened, no_external_delivery, now=recovery_clock) == 1
        [second] = [message for message in reopened.messages(unopened_session["session_id"])
                    if message.get("origin") == "manager_followup"]
        assert second["turn_id"] == unopened_turn["turn_id"]

    if peer_database == "exclusive_writer":
        with closing(sqlite3.connect(database)) as writer:
            writer.execute("BEGIN EXCLUSIVE")
            try:
                original_readback()
            finally:
                writer.rollback()
    else:
        offline = database.with_suffix(".offline")
        database.rename(offline)
        try:
            original_readback()
            assert not database.exists()
            with pytest.raises(OSError, match="peer mailbox database is missing"):
                report(root, "research", "reviewer", peer["request_id"], "conclusion", "Peer input verified",
                       registry=registry)
            peer_route = path.with_name(peer["request_id"] + ".json")
            prior_route = peer_route.read_bytes() if peer_route.exists() else None
            [peer_entry] = (_root(root) / "entries").glob(f"*/{peer['request_id']}.json")
            original = json.loads(peer_entry.read_bytes())
            _write(peer_route, {**json.loads(saved), **{key: original[key]
                   for key in ("request_id", "source_id", "agent_id")}})
            try:
                with pytest.raises(ValueError, match="context return route identity mismatch"):
                    acknowledge(root, "research", "reviewer", peer["request_id"], "defer", "Cannot confirm ownership",
                                registry=registry)
                with pytest.raises(ValueError, match="peer return route identity conflict"):
                    report(root, "research", "reviewer", peer["request_id"], "conclusion", "Peer input verified",
                           registry=registry)
            finally:
                if prior_route is None:
                    peer_route.unlink()
                else:
                    peer_route.write_bytes(prior_route)
            assert not (_root(root) / "replies" / peer["request_id"] / "conclusion.json").exists()
        finally:
            offline.rename(database)


def _adopt_build_request(flow):
    root, registry, store, create = flow
    brief = {"schema_version": "collaboration_brief_v0", "purpose": "Check the build",
             "context": "Test the original revision", "constraints": [], "inputs": [],
             "acceptance": ["Build verified"], "return_requirement": "Return verification"}
    session, _, receipt = create(project=True, brief=brief)
    rid, sid = receipt["request_id"], session["session_id"]
    acknowledge(root, "research", "worker", rid, "adopt", "Inspect the build")
    return root, registry, store, rid, sid


def test_goal_conversation_keeps_partial_reply_open_until_final_delivery(flow, monkeypatch):
    from loopx.control_plane.collaboration import inbox
    from loopx.capabilities.manager_context.presentation import project_collaboration

    root, registry, store, rid, sid = _adopt_build_request(flow)

    def replies():
        reader = ChatSessionStore(root)
        messages = reader.messages(sid)
        rows = project_collaboration(reader, root, sid, messages, registry=registry)
        card, = [row["collaboration"] for row in rows if row.get("collaboration")]
        assert card["request_id"] == rid and "Private verification" not in json.dumps(card)
        assert reader.messages(sid) == messages
        return [(item["status"], item.get("has_remaining_work")) for item in card["returns"]]

    def local_only(*args):
        pytest.fail("Unexpected external delivery")

    report(root, "research", "worker", rid, "conclusion", "First check passed.",
           remaining_work={"summary": "Private verification", "resume_when": "Build available"})
    assert drain(root, registry, store, local_only) == 1
    assert replies() == [("delivered", True)]
    # A final result may arrive as the card requests its receipt snapshot.
    read = inbox.read_inbox_transaction
    published = False

    def publish_before_snapshot(runtime_root, request, **kwargs):
        nonlocal published
        if request["operation"] == "receipt_states" and not published:
            published = True
            report(root, "research", "worker", rid, "conclusion", "Verified.", update_id="final")
        return read(runtime_root, request, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(inbox, "read_inbox_transaction", publish_before_snapshot)
        assert replies() == [("delivered", None), ("queued", None)]
    assert published
    assert drain(root, registry, store, local_only) == 1
    assert replies() == [("delivered", None), ("delivered", None)]


@pytest.mark.parametrize("prior_reply", [False, True])
def test_tail_reloads_when_final_delivery_overtakes_the_transcript(flow, monkeypatch, prior_reply):
    from loopx.capabilities.manager_context.roundtrip import parse_chat_history_selection, read_chat_history_selection
    from loopx.control_plane.collaboration import inbox

    root, registry, store, rid, sid = _adopt_build_request(flow)
    def local_only(*args):
        pytest.fail("Unexpected external delivery")

    if prior_reply:
        report(root, "research", "worker", rid, "conclusion", "First check.",
               remaining_work={"summary": "Private verification", "resume_when": "Build available"})
        assert drain(root, registry, store, local_only) == 1
        report(root, "research", "worker", rid, "conclusion", "Verified.", update_id="final")
    else:
        report(root, "research", "worker", rid, "conclusion", "Verified.")

    read = inbox.read_inbox_transaction
    reads = 0

    def deliver_before_receipt(runtime_root, request, **kwargs):
        nonlocal reads
        if request.get("include_return_statuses"):
            reads += 1
            if reads == 1:
                assert drain(root, registry, store, local_only) == 1
        return read(runtime_root, request, **kwargs)

    monkeypatch.setattr(inbox, "read_inbox_transaction", deliver_before_receipt)

    projections = []

    def project_page(rows, source):
        projections.append((rows[-1]["message_id"], source[-1]["message_id"]))
        return rows

    def tail(limit=30, cursor=None):
        query = {"message_limit": [str(limit)], "message_order": ["tail"]}
        if cursor:
            query["message_cursor"] = [cursor]
        return read_chat_history_selection(
            root, store, sid, registry=registry, project_page=project_page, project_provider=lambda rows: rows,
            selection=parse_chat_history_selection(query),
        )

    if prior_reply:
        # Only the partial return is still on screen when the final one lands.
        final, = tail(1)["messages"]
        assert len(projections) == 2
        assert projections[0][0] != final["message_id"]
        assert projections[1] == (final["message_id"], final["message_id"])
        assert "Verified." in final["text"] and reads == 2
        assert "Private verification" not in json.dumps(final)
        assert tail(1)["messages"] == [final] and reads == 3
        return
    snapshot = tail()
    messages = snapshot["messages"]
    card, = [row["collaboration"] for row in messages if row.get("collaboration")]
    assert card["returns"][-1]["status"] == "delivered"
    assert messages[-1].get("origin") == "manager_followup"
    assert snapshot["message_page"]["total"] == len(messages) == len(store.messages(sid))
    assert reads == 2
    assert tail()["messages"] == messages and reads == 3

    # A pinned older page deliberately excludes the conclusion. Never advance it.
    latest = tail(1)
    returned, = latest["messages"]
    assert returned["message_id"] == messages[-1]["message_id"]
    relay = returned["return_delivery"]["collaboration"]
    assert relay["request_id"] == rid
    assert relay["returns"][-1]["status"] == "delivered"
    assert "control_route" not in relay and "decision_reason" not in relay
    assert "collaboration" not in messages[-1]["return_delivery"]
    before_previous = reads
    previous = tail(1, latest["message_page"]["prev_cursor"])
    assert previous["message_page"]["snapshot_sha256"] == latest["message_page"]["snapshot_sha256"]
    assert previous["messages"] == messages[-2:-1]
    assert projections[-1] == (messages[-2]["message_id"], messages[-1]["message_id"])
    assert reads == before_previous + 1
    assert drain(root, registry, store, local_only) == 0


def test_handoff_reader_retains_partial_scope_after_delivery_and_later_results(flow):
    from loopx.capabilities.manager_context.inspection import ManagerInspection, TOOL_NAME

    root, registry, store, create = flow
    remaining = {"summary": "Measure the original revision sequence", "resume_when": "The original evidence is available"}

    def sender(*_):
        return {"ok": True, "reply_verified": True}

    for external in (False, True):
        session, _, receipt = create(external=external)
        rid = receipt["request_id"]
        acknowledge(root, "research", "worker", rid, "adopt", "Inspect original evidence")
        tool = ManagerInspection(context={"goals": [{"goal_id": "research"}]},
            registry_path=registry, runtime_root=root, owner_scope=not external,
            channel_id=session["channel_id"], scope_valid=lambda: True, record=lambda _: None)

        def read(tool=tool, rid=rid):
            before = {str(p): p.read_bytes() for p in _root(root).rglob("*.json")}
            page = tool.read(TOOL_NAME, {"view": "handoffs", "request_id": rid})
            assert page["ok"] and not page["unknown"] and len(page["rows"]) == 1
            assert {str(p): p.read_bytes() for p in _root(root).rglob("*.json")} == before
            return page["rows"][0]

        report(root, "research", "worker", rid, "conclusion", "An initial analysis is available.", remaining_work=remaining)
        assert read()["remaining_work"] == remaining
        assert drain(root, registry, store, sender) == 1
        partial = read()
        assert partial["return_replies"][0]["status"] == "delivered"
        assert partial["inbox_state"] == "awaiting_conclusion"
        assert partial["agenda"]["remaining_work"] == remaining
        assert partial["agenda"]["step"] == "await_peer_result"

        report(root, "research", "worker", rid, "conclusion", "Original evidence measured.", update_id="measured")
        queued = read()
        assert "remaining_work" not in queued
        assert queued["agenda"]["step"] == "await_return_delivery"
        assert drain(root, registry, store, sender) == 1
        complete = read()
        assert complete["inbox_state"] == "settled" and complete["agenda"] is None

        # An old delivered conclusion must not erase a later explicit remainder.
        report(root, "research", "worker", rid, "conclusion", "A qualification gap remains.",
               update_id="qualification", remaining_work=remaining)
        assert drain(root, registry, store, sender) == 1
        restarted = ManagerInspection(context=tool.context, registry_path=registry, runtime_root=root,
            owner_scope=not external, channel_id=session["channel_id"], scope_valid=lambda: True, record=lambda _: None)
        row = restarted.read(TOOL_NAME, {"view": "handoffs", "request_id": rid})["rows"][0]
        assert row["remaining_work"] == remaining and row["agenda"]["receipt_state"] == "awaiting_conclusion"
        scope_reads = []

        def revoked_after_read(scope_reads=scope_reads):
            scope_reads.append(True)
            return len(scope_reads) == 1

        restarted.scope_valid = revoked_after_read
        assert restarted.read(TOOL_NAME, {"view": "handoffs", "request_id": rid}) == {
            "ok": False, "error": "authorization_changed"}


def test_handoff_reader_keeps_conflicting_result_scope_unknown_and_audience_bound(flow):
    from loopx.capabilities.manager_context.inspection import ManagerInspection, TOOL_NAME

    root, registry, store, create = flow
    session, _, receipt = create(external=True)
    rid = receipt["request_id"]
    acknowledge(root, "research", "worker", rid, "adopt", "Checked")
    report(root, "research", "worker", rid, "conclusion", "Original partial result.",
           remaining_work={"summary": "Validate", "resume_when": "Evidence available"})
    assert drain(root, registry, store, lambda *_: {"ok": True, "reply_verified": True}) == 1
    path = _root(root) / "replies" / rid / "conclusion.json"
    saved = json.loads(path.read_text())
    saved["remaining_work"] = {"summary": "Missing continuation condition"}
    path.write_text(json.dumps(saved))
    tool = ManagerInspection(context={"goals": [{"goal_id": "research"}]},
        registry_path=registry, runtime_root=root, owner_scope=False,
        channel_id=session["channel_id"], scope_valid=lambda: True, record=lambda _: None)
    page = tool.read(TOOL_NAME, {"view": "handoffs", "request_id": rid})
    assert page["unknown"]
    row = page["rows"][0]
    assert row["inbox_state"] == "receipt_unavailable"
    assert row["agenda"]["step"] == "recover_evidence"
    assert "conclusion_unreadable_or_conflicting" in row["warnings"]
    tool.channel_id = "manager.external.another-owner"
    other = tool.read(TOOL_NAME, {"view": "handoffs", "request_id": rid})
    assert other["ok"] and other["rows"] == []


def test_handoff_scope_is_independent_of_page_size_and_stale_projection_annotations(flow, monkeypatch):
    from loopx.capabilities.manager_context.inspection import ManagerInspection, TOOL_NAME
    from loopx.capabilities.manager_context import tracking

    root, registry, store, create = flow
    session, _, receipt = create()
    rid = receipt["request_id"]
    acknowledge(root, "research", "worker", rid, "adopt", "Checked")
    remaining = {"summary": "Validate", "resume_when": "Evidence available"}
    report(root, "research", "worker", rid, "conclusion", "A partial result.", remaining_work=remaining)
    assert drain(root, registry, store, None) == 1
    for _ in range(12):
        create()
    tool = ManagerInspection(context={"goals": [{"goal_id": "research"}]},
        registry_path=registry, runtime_root=root, owner_scope=True,
        channel_id=session["channel_id"], scope_valid=lambda: True, record=lambda _: None)

    def pages(limit):
        result, offset = {}, 0
        while offset is not None:
            page = tool.read(TOOL_NAME, {"view": "handoffs", "limit": limit, "offset": offset})
            assert page["ok"] and not page["unknown"]
            result.update({row["request_id"]: row for row in page["rows"]})
            offset = page["next_offset"]
        return result

    small, large = pages(3), pages(12)
    assert len(small) == len(large) == 13
    assert {key: (row["inbox_state"], row["agenda"]) for key, row in small.items()} == {
        key: (row["inbox_state"], row["agenda"]) for key, row in large.items()}
    assert small[rid]["remaining_work"] == remaining
    report(root, "research", "worker", rid, "conclusion", "Final result.", update_id="verified")
    assert drain(root, registry, store, None) == 1
    # Inject stale fields at the audience-checked input to the single receipt
    # join. query() now returns the finished projection, not an intermediate one.
    verify = tracking._verify_goal_group
    read = tracking.read_inbox_transaction
    annotated, snapshots = [], []

    def stale_annotation(*args, **kwargs):
        checked, unreadable = verify(*args, **kwargs)
        for _, row in checked:
            if row["request_id"] == rid:
                row.update({key: small[rid][key] for key in ("inbox_state", "agenda", "remaining_work")})
                annotated.append(rid)
        return checked, unreadable

    def observe_snapshot(root, request):
        snapshots.append([row["request_id"] for row in request["rows"]])
        return read(root, request)

    monkeypatch.setattr(tracking, "_verify_goal_group", stale_annotation)
    monkeypatch.setattr(tracking, "read_inbox_transaction", observe_snapshot)
    final = tool.read(TOOL_NAME, {"view": "handoffs", "request_id": rid})["rows"][0]
    assert annotated == [rid] and snapshots == [[rid]]
    assert final["inbox_state"] == "settled" and final["agenda"] is None
    assert "remaining_work" not in final


def test_single_request_returns_to_original_transcript_without_second_model_turn(flow):
    root, registry, store, create = flow

    def unexpected(*_):
        raise AssertionError("owner conversation must not send external messages")

    for project in (False, True):
        session, turn, receipt = create(project=project)
        rid = receipt["request_id"]
        acknowledge(root, "research", "worker", rid, "adopt", "Private deliberation")
        assert pending(root, "research", "worker")["items"]
        report(
            root,
            "research",
            "worker",
            rid,
            "conclusion",
            "Checked the constraint, updated the existing plan, and recorded the validation result.",
        )
        assert not pending(root, "research", "worker")["items"]
        before_turns = list(
            (store.root / "sessions" / session["session_id"] / "turns").glob("*.json")
        )
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda _: drain(root, registry, store, unexpected), range(2)))
        # A new store models restart: no in-memory dedupe or new user prompt needed.
        drain(root, registry, ChatSessionStore(root), unexpected)
        rows = store.messages(session["session_id"])
        returned = [x for x in rows if x.get("origin") == "manager_followup"]
        assert len(returned) == 1 and returned[0]["turn_id"] == turn["turn_id"]
        assert "updated the existing plan" in returned[0]["text"]
        assert "Private deliberation" not in returned[0]["text"]
        assert len(
            list((store.root / "sessions" / session["session_id"] / "turns").glob("*.json"))
        ) == len(before_turns)
        assert reply_status(root, receipt)[0]["status"] == "delivered"
        assert not list(_root(root).glob("policy*"))


@pytest.mark.parametrize(
    "condition", ["committed", "incomplete", "ambiguous", "ambiguous_legacy", "receipt_mismatch",
                  "legacy_committed", "legacy_untruncated", "legacy_copied_turn", "legacy_corrupt_journal"],
)
def test_original_return_uses_only_unique_committed_archived_turn(flow, condition):
    root, registry, store, create = flow
    session, turn, request = create(external=True, native=True)
    session_id = session["session_id"]
    acknowledge(root, "research", "worker", request["request_id"], "adopt", "Accepted.")
    report(root, "research", "worker", request["request_id"], "conclusion", "Verified result.")
    archive = store.archive_session_history(session_id, retain_messages=0, retain_turns=0)
    assert archive["archived_turn_count"] == 1
    assert store.turn_for_client(session_id, turn["client_turn_id"]) is None
    archives = store._session_dir(session_id) / "archives"
    published = archives / archive["archive_id"]
    if condition.startswith("legacy_"):
        route_path = _root(root) / "roundtrips" / f"{request['request_id']}.json"
        route = json.loads(route_path.read_bytes())
        del route["turn_id"], route["source_message_id"]
        _write(route_path, route)
        manifest_path = published / "manifest.json"
        manifest = json.loads(manifest_path.read_bytes())
        del manifest["commit_phase"], manifest["archived_turn_ids"]
        _write(manifest_path, manifest)
        journal = published / "messages.archived.jsonl"
        live_dir = store._session_dir(session_id)
        if condition == "legacy_untruncated":
            (live_dir / "messages.jsonl").write_bytes(journal.read_bytes())
        if condition == "legacy_copied_turn":
            name = f"{turn['turn_id']}.json"
            shutil.copyfile(published / "turns" / name, live_dir / "turns" / name)
        if condition == "legacy_corrupt_journal":
            journal.write_bytes(journal.read_bytes() + b"corrupt\n")
    if condition == "incomplete":
        manifest = published / "manifest.json"
        _write(manifest, json.loads(manifest.read_bytes()) | {"commit_phase": "messages_truncated"})
    if condition in {"ambiguous", "ambiguous_legacy"}:
        if condition == "ambiguous_legacy":
            route_path = _root(root) / "roundtrips" / f"{request['request_id']}.json"
            route = json.loads(route_path.read_bytes())
            del route["turn_id"], route["source_message_id"]
            _write(route_path, route)
        second = archives / "duplicate-archive"
        shutil.copytree(published, second)
        manifest = second / "manifest.json"
        _write(manifest, json.loads(manifest.read_bytes()) | {"archive_id": second.name})
    if condition == "receipt_mismatch":
        path = published / "turns" / f"{turn['turn_id']}.json"
        invalid = json.loads(path.read_bytes())
        invalid["response"]["context_handoff_receipt"]["request_id"] = "0" * 64
        _write(path, invalid)

    sent = []

    def sender(route, original_session, original_turn, text):
        sent.append((route["session_id"], original_session["session_id"], original_turn["turn_id"], text))
        return {"ok": True, "reply_verified": True}

    drain(root, registry, ChatSessionStore(root), sender)
    drain(root, registry, ChatSessionStore(root), sender)
    returned = [row for row in store.messages(session_id) if row.get("origin") == "manager_followup"]
    if condition in {"committed", "legacy_committed"}:
        assert len(sent) == len(returned) == 1
        assert sent[0][:3] == (session_id, session_id, turn["turn_id"])
        assert "Verified result." in sent[0][3]
        assert reply_status(root, request)[0]["status"] == "delivered"
    else:
        assert not sent and not returned
        status = reply_status(root, request)[0]
        if condition == "receipt_mismatch":
            assert status["status"] == "retry_pending"
            assert status["error"] == "initial_delivery_receipt_unavailable"
        else:
            assert status["status"] == "queued"
    if condition != "legacy_copied_turn":
        assert store.turn_for_client(session_id, turn["client_turn_id"]) is None


@pytest.mark.parametrize("exact", [False, True], ids=["legacy", "source-session"])
@pytest.mark.parametrize(("old_route", "damage_original"), [
    (False, False), (True, False), (True, True),
], ids=["pinned", "unpinned", "unpinned-damaged-original"])
@pytest.mark.parametrize("archive_collision", [False, True], ids=["online-replay", "archived-replay"])
@pytest.mark.parametrize("replayed_receipt", [True, False], ids=["unique-initial", "two-initial"])
def test_original_return_disambiguates_client_turn_reuse(
    flow, exact, old_route, damage_original, archive_collision, replayed_receipt,
):
    root, registry, store, create = flow
    if exact:
        config = json.loads(registry.read_bytes())
        config.update(profile_id="source_session_v1", session_bindings=[], session_receipts=[], lifetime_receipts=[])
        config["goals"][0].update(status="active", goal_instance_id="ginst_" + "a" * 32)
        registry.write_text(json.dumps(config))
    session, original, request = create()
    session_id, request_id = session["session_id"], request["request_id"]
    route_path = _root(root) / "roundtrips" / f"{request_id}.json"
    route = json.loads(route_path.read_bytes())
    assert route["turn_id"] == original["turn_id"]
    if old_route:
        del route["turn_id"], route["source_message_id"]
        _write(route_path, route)
    original_archive = store.archive_session_history(session_id, retain_messages=0, retain_turns=0)
    collision, created = store.create_turn(session_id, client_turn_id=original["client_turn_id"], message="Another question")
    assert created and collision["turn_id"] != original["turn_id"]
    store.update_turn(session_id, collision["turn_id"], status="completing", response={
        "message": "Unrelated turn", "context_handoff_receipt": {**request, "replayed": replayed_receipt},
    })
    store.finalize_managed_turn_completion(session_id, collision["turn_id"])
    if archive_collision:
        archive = store.archive_session_history(session_id, retain_messages=0, retain_turns=0)
        assert archive["archived_turn_count"] == 1
        assert store.turn_for_client(session_id, original["client_turn_id"]) is None
    if damage_original:
        directory = store._session_dir(session_id) / "archives" / original_archive["archive_id"]
        (directory / "manifest.json").write_bytes(b"damaged\n")

    acknowledge(root, "research", "worker", request_id, "adopt", "Accepted.", registry=registry)
    report(root, "research", "worker", request_id, "conclusion", "Original result.", registry=registry)

    def unexpected(*_):
        pytest.fail("Owner-only result must use the original local transcript")

    drain(root, registry, ChatSessionStore(root), unexpected)
    drain(root, registry, ChatSessionStore(root), unexpected)
    status = reply_status(root, request)[0]["status"]
    returned = [row for row in store.messages(session_id) if row.get("origin") == "manager_followup"]
    if damage_original:
        assert status in {"queued", "retry_pending"}
        assert returned == []
    elif old_route and not replayed_receipt:
        assert status == ("queued" if exact else "retry_pending")
        assert returned == []
    else:
        assert status == "delivered"
        assert [row["turn_id"] for row in returned] == [original["turn_id"]]


@pytest.mark.parametrize("exact", [False, True], ids=["legacy", "source-session"])
@pytest.mark.parametrize("damage", ["journal", "manifest", "manifest_shape", "incomplete"])
@pytest.mark.parametrize(("legacy_route", "source_message_live"), [
    (False, True), (True, True), (True, False),
], ids=["pinned", "unpinned", "unpinned-archived-source"])
def test_fresh_live_return_isolated_from_older_archive_damage(
    flow, exact, damage, legacy_route, source_message_live,
):
    root, registry, store, create = flow
    if exact:
        config = json.loads(registry.read_bytes())
        config.update(profile_id="source_session_v1", session_bindings=[], session_receipts=[], lifetime_receipts=[])
        config["goals"][0].update(status="active", goal_instance_id="ginst_" + "a" * 32)
        registry.write_text(json.dumps(config))
    session, _, _ = create()
    session_id = session["session_id"]
    archive = store.archive_session_history(session_id, retain_messages=0, retain_turns=0)
    archive_dir = store._session_dir(session_id) / "archives" / archive["archive_id"]
    filename = "messages.archived.jsonl" if damage == "journal" else "manifest.json"
    if damage == "incomplete":
        manifest = archive_dir / filename
        _write(manifest, json.loads(manifest.read_bytes()) | {"commit_phase": "messages_truncated"})
    elif damage == "manifest_shape":
        _write(archive_dir / filename, {})
    else:
        (archive_dir / filename).write_bytes(b"damaged\n")
    turn, created = store.create_turn(session_id, client_turn_id="fresh-question", message="Fresh question")
    assert created
    request = deliver(root, registry, session=store.load_session(session_id), turn=turn,
                      request={"goal_id": "research", "agent_id": "worker"})
    store.update_turn(session_id, turn["turn_id"], status="completing",
                      response={"message": "Delegated.", "context_handoff_receipt": request})
    store.finalize_managed_turn_completion(session_id, turn["turn_id"])
    if legacy_route:
        route_path = _root(root) / "roundtrips" / f"{request['request_id']}.json"
        route = json.loads(route_path.read_bytes())
        del route["turn_id"], route["source_message_id"]
        _write(route_path, route)
    if not source_message_live:
        store.archive_session_history(session_id, retain_messages=0, retain_turns=1)
        assert store.load_turn(session_id, turn["turn_id"]) is not None

    acknowledge(root, "research", "worker", request["request_id"], "adopt", "Accepted.", registry=registry)
    report(root, "research", "worker", request["request_id"], "conclusion", "Fresh result.", registry=registry)

    def unexpected(*_):
        pytest.fail("Owner-only result must use the original local transcript")

    drain(root, registry, ChatSessionStore(root), unexpected)
    drain(root, registry, ChatSessionStore(root), unexpected)
    returned = [row for row in store.messages(session_id) if row.get("origin") == "manager_followup"]
    status = reply_status(root, request)[0]["status"]
    if source_message_live:
        assert [row["turn_id"] for row in returned] == [turn["turn_id"]]
        assert status == "delivered"
    else:
        assert returned == []
        assert status in {"queued", "retry_pending"}


def test_manager_return_replay_does_not_reappend_archived_message(flow):
    root, _, store, create = flow
    session, turn, request = create()
    session_id = session["session_id"]
    route = json.loads((_root(root) / "roundtrips" / f"{request['request_id']}.json").read_bytes())
    fields = dict(role="agent", text="Original result.", origin="manager_followup",
                  turn_id=turn["turn_id"], message_id="handoff.retained",
                  return_source_message_id=route["source_message_id"])
    saved = store.append_message(session_id, **fields, return_dispatch_provider="original-provider")
    archive = store.archive_session_history(session_id, retain_messages=0, retain_turns=1)
    later_user_message = store.append_message(session_id, role="user", text="A later user message.",
                                               turn_id=turn["turn_id"])
    assert store.read_history_message(session_id, fields["message_id"], include_archived=True) == saved
    assert store.append_message(session_id, **fields) == saved
    assert store.messages(session_id) == [later_user_message]
    with pytest.raises(ValueError, match="conflicts with existing message payload"):
        store.append_message(session_id, **(fields | {"text": "Changed result."}))

    journal = store._session_dir(session_id) / "archives" / archive["archive_id"] / "messages.archived.jsonl"
    journal.write_bytes(journal.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="journal does not match its manifest"):
        store.append_message(session_id, **fields)
    assert store.messages(session_id) == [later_user_message]


@pytest.mark.parametrize("retain_turns", [0, 1], ids=["archived-turn", "retained-turn"])
def test_manager_return_recovers_an_archived_committed_append(flow, monkeypatch, retain_turns):
    root, registry, store, create = flow
    config = json.loads(registry.read_bytes())
    config.update(profile_id="source_session_v1", session_bindings=[], session_receipts=[], lifetime_receipts=[])
    config["goals"][0].update(status="active", goal_instance_id="ginst_" + "a" * 32)
    registry.write_text(json.dumps(config))
    session, turn, request = create()
    session_id = session["session_id"]
    acknowledge(root, "research", "worker", request["request_id"], "adopt", "Accepted.", registry=registry)
    report(root, "research", "worker", request["request_id"], "conclusion", "Verified result.", registry=registry)
    append = store.append_message

    class InterruptedAfterAppend(BaseException):
        pass

    def append_then_interrupt(*args, **kwargs):
        append(*args, **kwargs)
        raise InterruptedAfterAppend()

    def unexpected(*args, **kwargs):
        pytest.fail("A retained private result needs no new append or provider effect")

    started = datetime.now(timezone.utc)
    with monkeypatch.context() as interrupted:
        interrupted.setattr(store, "append_message", append_then_interrupt)
        with pytest.raises(InterruptedAfterAppend):
            drain(root, registry, store, unexpected, now=started)
    saved, = [row for row in store.messages(session_id) if row.get("origin") == "manager_followup"]
    store.archive_session_history(session_id, retain_messages=0, retain_turns=retain_turns)
    assert not store.messages(session_id)
    assert (store.turn_for_client(session_id, turn["client_turn_id"]) is not None) == bool(retain_turns)
    reopened = ChatSessionStore(root)
    monkeypatch.setattr(reopened, "append_message", unexpected)
    assert drain(root, registry, reopened, unexpected, now=started + timedelta(seconds=3)) == 1
    assert drain(root, registry, reopened, unexpected, now=started + timedelta(seconds=4)) == 0
    assert reply_status(root, request)[0]["status"] == "delivered"
    assert reopened.read_history_message(session_id, saved["message_id"], include_archived=True) == saved
    assert not reopened.messages(session_id)


def test_cli_legacy_explicit_original_revision_returns_once(flow, capsys):
    from loopx.cli import main

    root, registry, store, create = flow
    session, turn, receipt = create()
    rid = receipt["request_id"]
    acknowledge(root, "research", "worker", rid, "adopt", "Checked the original request")
    text = "Checked the original request and completed its existing work."
    argv = ["--registry", str(registry), "--runtime-root", str(root), "--format", "json",
            "manager-inbox", "report", "--goal-id", "research", "--agent-id", "worker",
            "--request-id", rid, "--reply-text", text]
    assert main([*argv, "--request-revision", "1"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "queued_for_original_conversation"
    assert main(argv) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    assert drain(root, registry, store, None) == 1
    assert drain(root, registry, ChatSessionStore(root), None) == 0
    returned = [row for row in store.messages(session["session_id"])
                if row.get("origin") == "manager_followup"]
    assert len(returned) == 1 and returned[0]["turn_id"] == turn["turn_id"]
    assert returned[0]["text"] == f"{text}\n\n协作回复 · worker · 委托 {rid[:8]}"
    assert reply_status(root, receipt)[0]["status"] == "delivered"
    assert not list(_root(root).glob("policy*"))
    entry = next((_root(root) / "entries").glob("*/*.json"))
    assert "request_control" not in json.loads(entry.read_text())

    # Legacy original revision must not repair a mismatched initial delivery receipt.
    ext_session, ext_turn, ext_receipt = create(True)
    ext_rid = ext_receipt["request_id"]
    store.update_turn(ext_session["session_id"], ext_turn["turn_id"], response={
        "context_handoff_receipt": {**ext_receipt, "agent_id": "another-worker"},
    })
    acknowledge(root, "research", "worker", ext_rid, "adopt", "Checked")
    report(root, "research", "worker", ext_rid, "conclusion", "Checked the original request.",
           registry=registry, request_revision=1)
    calls = []
    drain(root, registry, store, lambda *args: calls.append(args))
    assert calls == []
    assert not any(row.get("origin") == "manager_followup"
                   for row in store.messages(ext_session["session_id"]))
    assert reply_status(root, ext_receipt)[0]["status"] != "delivered"
    assert store.load_turn(ext_session["session_id"], ext_turn["turn_id"])["response"][
        "context_handoff_receipt"]["agent_id"] == "another-worker"


def test_recovered_project_identity_cannot_publish_as_a_manager(flow):
    root, registry, base_store, _ = flow
    store = ChatSessionStore(root / "separate-chat-host")
    for audience in ("local_owner", "bound_owner"):
        for drift in ("channel", "goal", "context", "context_missing", "context_null"):
            project = {"kind": "project_workspace", "project_ref": "a" * 24,
                       "workspace_path": str(root), "audience": audience, "grant": "workspace_read"}
            channel = "project." + project["project_ref"]
            if audience == "bound_owner":
                project.update(binding_id="b" * 24, source_ref="c" * 24,
                               provider_ref="d" * 24, operator_ref="e" * 24)
                channel = "project.external." + project["binding_id"] + "." + project["source_ref"]
            session = store.create_session(goal_id=None, agent_id="codex", adapter_kind="codex_app_server",
                                           upstream_thread_id="original", channel_id=channel, project_context=project)
            turn, _ = store.create_turn(session["session_id"], client_turn_id="question",
                                        message="Read-only project question", origin="web")
            path = store.root / "sessions" / session["session_id"] / "session.json"
            saved = json.loads(path.read_text())
            saved["channel_id"] = "manager"
            if drift == "goal":
                saved["goal_id"] = "research"
            elif drift == "context":
                saved["project_context"]["grant"] = "invalid"
            elif drift == "context_missing":
                saved.pop("project_context")
            elif drift == "context_null":
                saved["project_context"] = None
            path.write_text(json.dumps(saved))
            observed = store.load_session(session["session_id"])
            before = {p.relative_to(_root(root)): p.read_bytes() for p in _root(root).rglob("*.json")}
            with pytest.raises(ValueError, match="context recipient is not authorized or registered"):
                deliver(root, registry, session=observed, turn=turn,
                        request={"goal_id": "research", "agent_id": "worker"}, source_store=store)
            assert {p.relative_to(_root(root)): p.read_bytes() for p in _root(root).rglob("*.json")} == before
            assert not pending(root, "research", "worker")["items"]
            assert json.loads(path.read_text()) == saved
            assert store.load_turn(session["session_id"], turn["turn_id"]) == turn

    # Legacy manager source preserves missing goal_id instead of treating it as project null.
    mgr = base_store.create_session(goal_id="loopx-manager", agent_id="codex", adapter_kind="codex_app_server",
                                    upstream_thread_id="original", channel_id="manager")
    mgr_turn, _ = base_store.create_turn(mgr["session_id"], client_turn_id="question", message="Original question", origin="web")
    legacy = {key: value for key, value in mgr.items() if key != "goal_id"}
    assert conversation_scope(legacy)["kind"] == "owner_portfolio"
    assert conversation_scope({**legacy, "goal_id": None})["kind"] == "unavailable"
    assert authority(root, registry, legacy, mgr_turn)["targets"] == [{"goal_id": "research", "agent_id": "worker"}]
    assert authority(root, registry, {**legacy, "goal_id": None}, mgr_turn) == {"mode": "unavailable", "targets": []}


def test_other_chat_host_cannot_delay_original_host_return(flow):
    from loopx.control_plane.projects.registry_codec import SOURCE_SESSION_PROFILE_ID

    root, registry, base_store, create = flow
    now = datetime.now(timezone.utc)
    foreign = ChatSessionStore(root / "other-chat-host")

    for explicit_source in (False, True):
        store = ChatSessionStore(root / "private-chat-host") if explicit_source else base_store
        session, turn, receipt = create(True, source_store=store if explicit_source else None)
        rid = receipt["request_id"]
        acknowledge(root, "research", "worker", rid, "adopt", "Checked")
        report(root, "research", "worker", rid, "conclusion", "The original task is complete.")
        state_path = _root(root) / "replies" / rid / "conclusion.delivery.json"
        before = state_path.read_bytes() if state_path.exists() else None
        sent = []

        def sender(route, session, turn, text, sent=sent):
            sent.append(text)
            return {"reply_verified": True, "idempotency_key": "sha256:provider-proof"}

        assert drain(root, registry, foreign, sender, now=now) == 0
        assert (state_path.read_bytes() if state_path.exists() else None) == before
        assert sent == []
        # The wrong host cannot impose retry_at and starve the source host's immediately following tick.
        assert drain(root, registry, store, sender, now=now) == 1
        drain(root, registry, ChatSessionStore(store.root.parent), sender, now=now)
        returned = [m for m in store.messages(session["session_id"])
                    if m.get("origin") == "manager_followup"]
        assert len(sent) == len(returned) == 1
        assert returned[0]["turn_id"] == turn["turn_id"]
        assert reply_status(root, receipt)[0]["status"] == "delivered"

    # Under source_session profile, exact return skips other host before admission.
    _, _, exact_receipt = create()
    acknowledge(root, "research", "worker", exact_receipt["request_id"], "adopt", "Checked")
    report(root, "research", "worker", exact_receipt["request_id"], "conclusion", "Complete.")
    profile = json.loads(registry.read_text())
    profile["profile_id"] = SOURCE_SESSION_PROFILE_ID
    registry.write_text(json.dumps(profile))
    before_exact = {path: path.read_bytes() for path in (_root(root) / "replies").rglob("*.json")}
    assert drain(root, registry, foreign, lambda *a, **kw: pytest.fail("foreign host admitted return")) == 0
    assert {path: path.read_bytes() for path in before_exact} == before_exact


def test_original_return_survives_transient_goal_marker_release_failure(flow, monkeypatch):
    import errno

    from loopx.control_plane.collaboration.goal_instance_scope import collaboration_goal_scope
    from loopx.control_plane.goals.source_session_registry_state import guard_path
    from loopx.file_lock import _effect_mutation_lock_path

    root, registry, _, create = flow
    store = ChatSessionStore(root / "source-chat")
    session, turn, receipt = create(external=True, source_store=store)
    request_id = receipt["request_id"]
    acknowledge(root, "research", "worker", request_id, "adopt", "Accepted the original request")
    report(root, "research", "worker", request_id, "conclusion", "The original request is complete.")
    marker = _effect_mutation_lock_path(guard_path(registry, "research"))
    retire = Path.replace
    failed = False

    def fail_once(path, target):
        nonlocal failed
        if path == marker and not failed:
            failed = True
            raise OSError(errno.ENOSPC, "simulated transient failure retiring the goal marker")
        return retire(path, target)

    monkeypatch.setattr(Path, "replace", fail_once)
    with collaboration_goal_scope(registry, goal_id="research", agents=("worker",)):
        assert marker.exists()
    assert failed

    calls = []

    def sender(route, original_session, original_turn, text):
        calls.append((route["return_message_id"], original_session["session_id"], original_turn["turn_id"]))
        return {"reply_verified": True, "idempotency_key": "fixture-confirmation"}

    assert drain(root, registry, store, sender) == 1
    assert reply_status(root, receipt)[0]["status"] == "delivered"
    assert drain(root, registry, store, sender) == 0
    messages = [item for item in store.messages(session["session_id"]) if item.get("origin") == "manager_followup"]
    assert len(messages) == 1
    assert calls == [(messages[0]["message_id"], session["session_id"], turn["turn_id"])]
    assert not marker.exists()


def test_conclusion_coalesces_unsent_intermediate_decision_and_is_immutable(flow):
    root, registry, store, create = flow
    session, _, r = create()
    rid = r["request_id"]
    with pytest.raises(ValueError, match="receiver decision"):
        report(root, "research", "worker", rid, "conclusion", "No change required.")
    acknowledge(root, "research", "worker", rid, "no_change", "Evidence unchanged")
    report(
        root,
        "research",
        "worker",
        rid,
        "decision",
        "Reviewing the original constraint.",
    )
    report(
        root,
        "research",
        "worker",
        rid,
        "conclusion",
        "The existing plan already covers this constraint. No priority changed.",
    )
    report(
        root,
        "research",
        "worker",
        rid,
        "conclusion",
        "The existing plan already covers this constraint. No priority changed.",
    )
    with pytest.raises(ValueError, match="conflicting"):
        report(root, "research", "worker", rid, "conclusion", "Different text")
    drain(root, registry, store, lambda *_: None)
    assert (
        len(
            [
                x
                for x in store.messages(session["session_id"])
                if x.get("origin") == "manager_followup"
            ]
        )
        == 1
    )
    assert {x["status"] for x in reply_status(root, r)} == {"superseded", "delivered"}


def test_later_completion_returns_to_original_conversation_once(flow):
    root, registry, store, create = flow
    external = True
    session, turn, receipt = create(external)
    rid = receipt["request_id"]
    acknowledge(root, "research", "worker", rid, "adopt", "Work accepted")
    report(root, "research", "worker", rid, "conclusion", "Draft ready; awaiting review.")
    sent = []

    def sender(route, source_session, source_turn, text):
        sent.append((route["session_id"], source_turn["turn_id"], text))
        return {"ok": True, "reply_verified": True}

    drain(root, registry, store, sender)
    before = (root / ".local/manager-context/replies" / rid / "conclusion.json").read_bytes()
    update = report(root, "research", "worker", rid, "conclusion", "Review passed; delivery complete.", update_id="review-complete")
    assert update["result_key"] != "conclusion"
    assert report(root, "research", "worker", rid, "conclusion", "Review passed; delivery complete.", update_id="review-complete")["result_key"] == update["result_key"]
    with pytest.raises(ValueError, match="conflicting"):
        report(root, "research", "worker", rid, "conclusion", "Another result", update_id="review-complete")
    report(root, "research", "worker", rid, "conclusion", "Receiver adopted the delivery.", update_id="receiver-adopted")
    store = ChatSessionStore(root)  # The ordinary production reader after restart.
    drain(root, registry, store, sender)
    drain(root, registry, store, sender)
    messages = [m for m in store.messages(session["session_id"]) if m.get("origin") == "manager_followup"]
    assert len(messages) == 3
    assert messages[1]["text"] == f"Review passed; delivery complete.\n\n协作回复 · worker · 委托 {rid[:8]}"
    assert messages[-1]["text"] == f"Receiver adopted the delivery.\n\n协作回复 · worker · 委托 {rid[:8]}"
    assert len({m["message_id"] for m in messages}) == 3
    assert {m["turn_id"] for m in messages} == {turn["turn_id"]}
    assert (root / ".local/manager-context/replies" / rid / "conclusion.json").read_bytes() == before
    assert [r["status"] for r in reply_status(root, receipt)] == ["delivered"] * 3
    if external:
        assert len(sent) == 3
        assert len({m[-1] for m in sent}) == 3


def test_return_commit_refreshes_session_hint_without_rewriting_original_messages(flow, monkeypatch, caplog):
    root, registry, store, create = flow
    for idx, outcome in enumerate(("delivered", "retry_pending", "explicit_unverified")):
        session, turn, receipt = create(True)
        sid, rid = session["session_id"], receipt["request_id"]
        acknowledge(root, "research", "worker", rid, "adopt", "Accepted")
        report(root, "research", "worker", rid, "conclusion", f"The receiver returned result {idx}.")
        queued = {}

        def sender(*_, sid=sid, outcome=outcome, idx=idx, queued=queued):
            queued["session"] = store.public_session(store.load_session(sid))
            queued["messages"] = store.messages(sid)
            queued["journal"] = (store.sessions_root / sid / "messages.jsonl").read_bytes()
            view = project_chat_return_deliveries(root, sid, queued["messages"], source_store=store)
            assert view[-1]["return_delivery"]["status"] == "queued"
            stamp = (datetime.now(timezone.utc) + timedelta(minutes=idx + 1)).isoformat().replace("+00:00", "Z")
            monkeypatch.setattr("loopx.chat.store.utc_now", lambda stamp=stamp: stamp)
            return {"ok": outcome == "delivered", "reply_verified": outcome == "delivered",
                    "external_write_performed": outcome == "explicit_unverified"}

        drain(root, registry, store, sender)
        current = store.public_session(store.load_session(sid))
        assert reply_status(root, receipt)[0]["status"] == outcome
        assert current["updated_at"] != queued["session"]["updated_at"], (
            "A committed delivery change must invalidate a cached bound conversation")
        assert current["transcript_revision"] == queued["session"]["transcript_revision"]
        assert store.messages(sid) == queued["messages"]
        assert (store.sessions_root / sid / "messages.jsonl").read_bytes() == queued["journal"]
        assert current["active_turn_id"] is None and current["status"] == "ready"
        assert {path.stem for path in (store.sessions_root / sid / "turns").glob("*.json")} == {turn["turn_id"]}
        assert all(current[key] == queued["session"][key] for key in current if key != "updated_at")

    # A session metadata read-hint update failure must not resend an already committed reply.
    _, _, hint_receipt = create(True)
    hint_rid = hint_receipt["request_id"]
    acknowledge(root, "research", "worker", hint_rid, "adopt", "Accepted")
    report(root, "research", "worker", hint_rid, "conclusion", "The original result is ready.")
    sent = []

    def unavailable(*args, **kwargs):
        raise OSError("Synthetic session metadata failure")

    def hint_sender(*args):
        sent.append(args)
        monkeypatch.setattr(store, "update_session", unavailable)
        return {"ok": True, "reply_verified": True}

    assert drain(root, registry, store, hint_sender) == 1
    assert reply_status(root, hint_receipt)[0]["status"] == "delivered"
    assert "Manager return session read hint unavailable" in caplog.text
    assert drain(root, registry, store, hint_sender) == 0
    assert len(sent) == 1


@pytest.mark.parametrize("native", [False, True])
def test_external_progress_keeps_receipts_without_repeated_notifications(flow, native):
    root, registry, store, create = flow
    sent = []

    def publish(route, session, turn, text):
        sent.append(text.splitlines()[0])
        return {"ok": True, "reply_verified": True}

    def flush():
        drain(root, registry, ChatSessionStore(root), publish)

    for i in range(2):
        session, _, receipt = create(True, native=native)
        rid = receipt["request_id"]
        acknowledge(root, "research", "worker", rid, "adopt", "Accepted")

        def send(text, **options):
            return report(root, "research", "worker", rid, "conclusion", text, **options)

        work = {"summary": "Check on restart", "resume_when": "Runner available"}
        send("Finding", remaining_work=work)
        flush()
        for step in range(2):
            next_work = {"summary": f"Test {step}", "resume_when": f"Run {step} finishes"}
            args = dict(update_id=f"sample-{step}", remaining_work=next_work)
            assert send(f"Sample {step}", **args)["status"] == "progress_recorded"
            assert send(f"Sample {step}", **args)["status"] == "progress_recorded"
            flush()
        assert sent == ["Finding", "Decision", "Changed", "Done"] * i + ["Finding"]
        assert [s["status"] for s in reply_status(root, receipt)] == ["delivered", "superseded", "superseded"]
        folder = _root(root) / "replies" / rid
        last = json.loads((folder / "conclusion-00000002.json").read_text())
        assert last["text"] == "Sample 1" and last["remaining_work"] == next_work
        from loopx.capabilities.manager_context.inspection import ManagerInspection, TOOL_NAME

        tool = ManagerInspection(context={"goals": [{"goal_id": "research"}]},
            registry_path=registry, runtime_root=root, owner_scope=False,
            channel_id=session["channel_id"], scope_valid=lambda: True, record=lambda _: None)
        [item] = tool.read(TOOL_NAME, {"view": "handoffs", "request_id": rid})["rows"]
        assert item["inbox_state"] == "awaiting_conclusion" and item["remaining_work"] == next_work
        for label, event in [("Decision", "decision_required"), ("Changed", "conclusion_changed")]:
            send(label, update_id=event, remaining_work={**work, "owner_event": event})
            flush()
        send("Done", update_id="done")
        flush()
        flush()
        assert sent == ["Finding", "Decision", "Changed", "Done"] * (i + 1)


def test_progress_cannot_overtake_an_uncertain_return_or_another_worker(flow):
    root, registry, store, create = flow
    _, _, receipt = create(True)
    rid = receipt["request_id"]
    acknowledge(root, "research", "worker", rid, "adopt", "Accepted")
    work = {"summary": "Check recovery", "resume_when": "After restart"}
    report(root, "research", "worker", rid, "conclusion", "Finding", remaining_work=work)

    def update(sample):
        try:
            return report(root, "research", "worker", rid, "conclusion", f"Run {sample}",
                          remaining_work=work, expected_previous_result_key="conclusion")["status"]
        except ValueError as error:
            assert "partial result changed" in str(error)
            return "stale"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(update, (1, 2))) == ["progress_recorded", "stale"]

    with pytest.raises(ValueError):
        report(root, "research", "worker", rid, "conclusion", "More", update_id="bad",
               remaining_work={**work, "owner_event": "anything"})
    report(root, "research", "worker", rid, "conclusion", "Done", update_id="done")
    calls = []

    def uncertain(*args):
        calls.append(args[-1])
        return {"ok": False, "external_write_performed": True, "reply_verified": False}

    drain(root, registry, store, uncertain)
    drain(root, registry, ChatSessionStore(root), uncertain)
    assert len(calls) == 1 and calls[0].startswith("Finding")
    assert [r["status"] for r in reply_status(root, receipt)][1:] == ["queued", "queued"]


def test_result_update_does_not_overtake_unknown_external_delivery(flow, capsys):
    from loopx.cli import main

    root, registry, store, create = flow
    session, _, receipt = create(True)
    rid = receipt["request_id"]
    acknowledge(root, "research", "worker", rid, "adopt", "Accepted")
    report(root, "research", "worker", rid, "conclusion", "Waiting for review.")
    first_update = report(root, "research", "worker", rid, "conclusion", "Review complete.", update_id="reviewed")
    report(root, "research", "worker", rid, "conclusion", "Follow-up verified.", update_id="verified")
    calls = []

    def unknown(route, source_session, source_turn, text):
        calls.append(text)
        return {"ok": False, "external_write_performed": True, "reply_verified": False}

    drain(root, registry, store, unknown)
    drain(root, registry, ChatSessionStore(root), unknown, now=datetime.now(timezone.utc) + timedelta(days=2))
    assert len(calls) == 1
    statuses = reply_status(root, receipt)
    assert [r["status"] for r in statuses] == ["explicit_unverified", "queued", "queued"]
    assert statuses[0]["error"] == "provider_locator_unavailable"
    assert statuses[0]["delivered_at"] is None
    messages = [m for m in store.messages(session["session_id"]) if m.get("origin") == "manager_followup"]
    assert len(messages) == 1
    assert messages[0]["text"] == f"Waiting for review.\n\n协作回复 · worker · 委托 {rid[:8]}"

    command = ["--registry", str(registry), "--runtime-root", str(root), "--format", "json",
        "manager-inbox", "reconciliation", "--goal-id", "research", "--agent-id", "worker",
        "--request-id", rid, "--limit", "1"]
    assert main(command) == 0
    reconciliation = json.loads(capsys.readouterr().out)
    assert reconciliation["open_count"] == 1
    [blocking_return] = reconciliation["rows"]
    assert blocking_return["result_key"] == "conclusion"
    assert blocking_return["mode"] == "manual"
    assert blocking_return["reason"] == "provider_locator_unavailable"
    assert blocking_return["blocked_update_count"] == 2
    assert reply_status(root, receipt) == statuses and len(calls) == 1

    # A later update cannot be attributed through a missing publication.
    (_root(root) / "replies" / rid / f"{first_update['result_key']}.json").unlink()
    assert main(command) == 0
    [blocking_return] = json.loads(capsys.readouterr().out)["rows"]
    assert blocking_return["result_key"] == "conclusion"
    assert "blocked_update_count" not in blocking_return


def test_external_failure_retries_same_reply_after_restart_without_duplicate_transcript(
    flow,
):
    root, registry, store, create = flow
    session, turn, r = create(True)
    rid = r["request_id"]
    acknowledge(root, "research", "worker", rid, "adopt", "Private rationale")
    report(
        root,
        "research",
        "worker",
        rid,
        "conclusion",
        "Validation completed; the revised plan preserves the existing priorities.",
    )
    calls = []

    def offline(route, s, t, text):
        calls.append((route, s, t, text))
        return {"ok": False, "external_write_performed": False}

    now = datetime.now(timezone.utc)
    drain(root, registry, store, offline, now=now)
    assert reply_status(root, r)[0]["status"] == "retry_pending"
    drain(root, registry, store, offline, now=now)
    assert len(calls) == 1

    def online(*args):
        assert args[0] == calls[0][0] and args[2:] == calls[0][2:]
        assert {key: value for key, value in args[1].items() if key != "updated_at"} == {
            key: value for key, value in calls[0][1].items() if key != "updated_at"
        }
        assert args[1]["updated_at"] != calls[0][1]["updated_at"]
        return {"ok": True, "reply_verified": True}

    drain(
        root, registry, ChatSessionStore(root), online, now=now + timedelta(minutes=10)
    )
    assert reply_status(root, r)[0]["status"] == "delivered"
    assert (
        len(
            [
                x
                for x in store.messages(session["session_id"])
                if x.get("origin") == "manager_followup"
            ]
        )
        == 1
    )


def test_revocation_and_closed_conversation_never_retarget(flow):
    root, registry, store, create = flow
    session, _, r = create(True)
    rid = r["request_id"]
    acknowledge(root, "research", "worker", rid, "reject", "Unsupported")
    report(
        root,
        "research",
        "worker",
        rid,
        "conclusion",
        "The request was assessed and declined because the required evidence is absent.",
    )
    _write(
        _root(root) / "policy.json", {"schema_version": POLICY_SCHEMA, "sources": {}}
    )

    def unexpected(*_):
        raise AssertionError("revoked request must not be sent")

    drain(root, registry, store, unexpected)
    assert not [
        x
        for x in store.messages(session["session_id"])
        if x.get("origin") == "manager_followup"
    ]
    store.update_session(session["session_id"], status="closed")
    drain(
        root,
        registry,
        store,
        unexpected,
        now=datetime.now(timezone.utc) + timedelta(minutes=10),
    )
    assert reply_status(root, r)[0]["status"] == "retry_pending"


def test_legacy_route_is_recovered_only_from_exact_persisted_chat_receipt(flow):
    root, registry, store, create = flow
    session, _, r = create()
    rid = r["request_id"]
    (_root(root) / "roundtrips" / (rid + ".json")).unlink()
    acknowledge(root, "research", "worker", rid, "defer", "Dependent data unavailable")
    report(
        root,
        "research",
        "worker",
        rid,
        "conclusion",
        "Deferred until the named dependency is available; no work result is claimed.",
    )
    drain(root, registry, store, lambda *_: None)
    assert (
        len(
            [
                x
                for x in store.messages(session["session_id"])
                if x.get("origin") == "manager_followup"
            ]
        )
        == 1
    )


def _adopt_research_reply(root, rid):
    acknowledge(root, "research", "worker", rid, "adopt", "Checked")
    report(
        root,
        "research",
        "worker",
        rid,
        "conclusion",
        "Processed with a recorded validation result.",
    )


def test_return_scan_isolates_invalid_address_from_valid_result(flow):
    root, registry, store, create = flow
    session, turn, receipt = create()
    rid = receipt["request_id"]
    acknowledge(root, "research", "worker", rid, "adopt", "Checked")
    report(root, "research", "worker", rid, "conclusion", "The original request is complete.")
    orphan = _root(root) / "replies" / "!orphan" / "conclusion.json"
    _write(orphan, {"text": "An unrelated damaged address."})
    original = orphan.read_bytes()

    assert drain(root, registry, store, None) == 1
    assert drain(root, registry, ChatSessionStore(root), None) == 0
    assert reply_status(root, receipt)[0]["status"] == "delivered"
    returned = [row for row in store.messages(session["session_id"])
                if row.get("origin") == "manager_followup"]
    assert len(returned) == 1 and returned[0]["turn_id"] == turn["turn_id"]
    assert orphan.read_bytes() == original
    assert not orphan.with_name("conclusion.delivery.json").exists()


def test_return_scan_keeps_sqlite_peer_results_with_the_requester(flow):
    import sqlite3

    from loopx.control_plane.collaboration import inbox, peer_mailbox, peers

    root, registry, store, create = flow
    config = json.loads(registry.read_text())
    config["goals"][0]["coordination"]["registered_agents"].append("requester")
    registry.write_text(json.dumps(config))
    session, turn, receipt = create()
    rid = receipt["request_id"]
    acknowledge(root, "research", "worker", rid, "adopt", "Checked")
    report(root, "research", "worker", rid, "conclusion", "Original conversation result")

    brief = {"schema_version": "collaboration_brief_v0", "purpose": "Review the result",
             "context": "Independent review", "constraints": [], "inputs": [],
             "acceptance": ["Check the result"], "return_requirement": "Respond to the requester"}
    peer_id = peers.request(root, registry, "research", "requester", "worker", "review", brief)["request_id"]
    acknowledge(root, "research", "worker", peer_id, "adopt", "Reviewing")
    peer_entry = inbox._entry(root, "research", "worker", peer_id)
    inbox.record_result(root, peer_entry, "decision", "Review is underway")
    peers.return_result(root, "research", "worker", peer_id, "Review complete", registry=registry)

    owner = _root(root)
    folder = owner / "replies"
    peer_route = owner / "roundtrips" / f"{peer_id}.json"
    assert not peer_route.exists()
    assert (folder / peer_id / "decision.json").is_file()
    assert list(inbox.iter_result_paths(folder)) == [folder / rid / "conclusion.json"]
    legacy_route = peer_mailbox.return_route(peer_route)
    assert legacy_route is not None

    route_less = folder / ("f" * 64) / "conclusion.json"
    _write(route_less, {"text": "Peer compatibility history without a File route"})
    assert not (owner / "roundtrips" / f"{route_less.parent.name}.json").exists()
    database = owner / peer_mailbox.DATABASE
    with closing(sqlite3.connect(database)) as writer, writer:
        writer.execute("BEGIN EXCLUSIVE")
        assert list(inbox.iter_result_paths(folder)) == [folder / rid / "conclusion.json"]

        # A matching legacy route remains a discovery candidate during a lock.
        _write(peer_route, legacy_route)
        assert set(inbox.iter_result_paths(folder)) == {
            folder / rid / "conclusion.json", folder / peer_id / "decision.json",
        }

    assert drain(root, registry, store, None) == 1
    assert drain(root, registry, store, None) == 0
    messages = [row for row in store.messages(session["session_id"]) if row.get("origin") == "manager_followup"]
    assert len(messages) == 1 and messages[0]["turn_id"] == turn["turn_id"]
    peer_returns = peers.read_inbox(root, registry, "research", "requester")["peer_returns"]["items"]
    assert [(row["request_id"], row["text"]) for row in peer_returns] == [(peer_id, "Review complete")]


def test_accepted_return_with_missing_original_route_terminates_without_resend(flow):
    root, registry, store, create = flow
    attempt = {
        "schema_version": "manager_return_delivery_attempt_v0", "provider": "lark",
        "message_ref": "om_recorded_result", "intent_digest": "sha256:" + "a" * 64,
        "provider_receipt": "sha256:" + "b" * 64,
    }
    for missing in ("session", "turn"):
        session, turn, receipt = create(True)
        rid = receipt["request_id"]
        acknowledge(root, "research", "worker", rid, "adopt", "Checked")
        report(root, "research", "worker", rid, "conclusion", f"Complete ({missing}).")

        class Transport:
            sends = 0

            def send_with_attempt(self, route, session, turn, text, record_attempt):
                self.sends += 1
                record_attempt(attempt)
                return {"external_write_performed": True, "reply_verified": False}

            def verify(self, *_):
                pytest.fail("a missing original route cannot authorize verification")

        sender = Transport()
        drain(root, registry, store, sender)
        path = _root(root) / "replies" / rid / "conclusion.delivery.json"
        assert json.loads(path.read_text())["status"] == "verification_required"
        directory = store.root / "sessions" / session["session_id"]
        (directory / "session.json" if missing == "session" else
         directory / "turns" / (turn["turn_id"] + ".json")).unlink()

        assert drain(root, registry, ChatSessionStore(root), sender) == 1
        state = json.loads(path.read_text())
        assert state["status"] == "explicit_unverified"
        assert state["error"] == "original_route_unavailable"
        assert state["attempt"] == attempt
        saved = path.read_bytes()
        assert drain(root, registry, ChatSessionStore(root), sender,
                     now=datetime.now(timezone.utc) + timedelta(days=1)) == 0
        assert sender.sends == 1 and path.read_bytes() == saved


def _provider_reply_attempt():
    return {
        "schema_version": "manager_return_delivery_attempt_v0",
        "provider": "lark",
        "message_ref": "om_provider_reply",
        "intent_digest": "sha256:" + "a" * 64,
        "provider_receipt": "sha256:" + "b" * 64,
    }


def test_known_provider_locator_is_verified_after_restart_without_resend(flow, monkeypatch):
    from loopx.capabilities.manager_context import roundtrip

    class Clock:
        instant = datetime.now(timezone.utc)

        @classmethod
        def now(cls, tz):
            assert tz is timezone.utc
            return cls.instant

    monkeypatch.setattr(roundtrip, "datetime", Clock)
    root, registry, store, create = flow
    session, _, receipt = create(True)
    rid = receipt["request_id"]
    _adopt_research_reply(root, rid)

    class Transport:
        def __init__(self):
            self.send_calls = 0
            self.verify_calls = 0

        def send_with_attempt(self, route, session, turn, text, record_attempt):
            self.send_calls += 1
            record_attempt(
                _provider_reply_attempt()
            )
            raise RuntimeError("synthetic process interruption after provider send")

        def verify(self, route, session, turn, text, attempt):
            self.verify_calls += 1
            assert attempt["message_ref"] == "om_provider_reply"
            Clock.instant += timedelta(seconds=7)
            return {
                "ok": True,
                "verification_performed": True,
                "reply_verified": True,
            }

    transport = Transport()
    drain(root, registry, store, transport)
    first = reply_status(root, receipt)[0]
    assert first["status"] == "verification_required"
    assert "message_ref" not in first and "intent_digest" not in first
    first_projection = project_chat_return_deliveries(
        root, session["session_id"], store.messages(session["session_id"])
    )
    assert next(
        row for row in first_projection if row.get("origin") == "manager_followup"
    )["return_delivery"]["status"] == "verification_required"
    assert "om_provider_reply" not in json.dumps(first_projection)

    drain(root, registry, ChatSessionStore(root), transport)
    recovered = reply_status(root, receipt)[0]
    assert recovered["status"] == "delivered"
    assert datetime.fromisoformat(recovered["delivered_at"]) == Clock.instant
    assert recovered["verification"] == "reconciled_after_restart"
    assert transport.send_calls == 1
    assert transport.verify_calls == 1

    projected = project_chat_return_deliveries(
        root, session["session_id"], store.messages(session["session_id"])
    )
    returned = [row for row in projected if row.get("origin") == "manager_followup"]
    assert returned[0]["return_delivery"] == {
        "schema_version": "manager_return_delivery_status_v0",
        **recovered,
    }


def test_chat_snapshot_keeps_current_session_delivery_after_unrelated_route_limit(flow):
    root, registry, store, _ = flow
    session = store.create_session(
        goal_id="loopx-manager",
        agent_id="codex",
        adapter_kind="codex_app_server",
        upstream_thread_id="projection-limit",
        channel_id="manager",
    )
    turn, _ = store.create_turn(
        session["session_id"],
        client_turn_id="projection-limit",
        message="Check delivery projection completeness",
        origin="web",
    )

    expected = {}
    for request_id, status in (
        ("e" * 64, "delivered"),
        ("f" * 64, "verification_required"),
    ):
        _write(
            _root(root) / "roundtrips" / f"{request_id}.json",
            {"request_id": request_id, "session_id": session["session_id"]},
        )
        _write(
            _root(root) / "replies" / request_id / "conclusion.json",
            {
                "request_id": request_id,
                "phase": "conclusion",
                "created_at": "2026-09-14T00:00:00+00:00",
            },
        )
        delivery = {"status": status}
        if status == "verification_required":
            delivery["error"] = "provider_delivery_unverified"
        _write(
            _root(root) / "replies" / request_id / "conclusion.delivery.json",
            delivery,
        )
        message_id = "handoff." + _hash([request_id, "conclusion"])
        store.append_message(
            session["session_id"],
            role="agent",
            text=f"Projected {status}",
            turn_id=turn["turn_id"],
            origin="manager_followup",
            message_id=message_id,
        )
        expected[message_id] = status

    for index in range(2000):
        request_id = f"{index:064x}"
        _write(
            _root(root) / "roundtrips" / f"{request_id}.json",
            {"request_id": request_id, "session_id": f"unrelated-{index}"},
        )

    snapshot = project_chat_session_snapshot(root, store, session["session_id"], registry=registry)
    returned = {
        row["message_id"]: row["return_delivery"]["status"]
        for row in snapshot["messages"]
        if row.get("message_id") in expected
    }
    assert returned == expected


@pytest.fixture
def returned_history(flow):
    root, registry, store, create = flow
    session, turn, receipt = create()
    acknowledge(root, "research", "worker", receipt["request_id"], "adopt", "Checked")
    report(root, "research", "worker", receipt["request_id"], "conclusion", "Completed the original request.")
    assert drain(root, registry, store, None) == 1
    return root, registry, store, session, turn, receipt


@pytest.fixture
def returned_file_history(flow, request):
    import os

    if os.open not in os.supports_dir_fd or not hasattr(os, "O_NOFOLLOW"):
        pytest.skip("result snapshots require no-follow directory opens")
    root, registry, store, create = flow
    session, turn, receipt = create(external=True, native=True)
    acknowledge(root, "research", "worker", receipt["request_id"], "adopt", "Return the requested artifacts")
    sources = {"结果.json": b'\xef\xbb\xbf{"result":"verified"}\r\n', "source.bin": b"\x00\xffbinary source\x00",
               "copy.bin": b"\x00\xffbinary source\x00"}
    for name, raw in sources.items():
        (root / name).write_bytes(raw)
    report(root, "research", "worker", receipt["request_id"], "conclusion",
        "The result and original artifacts are saved.\n\n" + "Complete original answer. " * 40,
        registry=registry, attachment_refs=list(sources))

    class Sender:
        supports_result_files = True
        calls = 0

        def __call__(self, *_):
            self.calls += 1
            return {"ok": True, "reply_verified": True}

    sender = Sender()
    delivery_root = root
    storage = getattr(request, "param", None)
    if storage == "archived-source":
        store.archive_session_history(session["session_id"], retain_messages=0, retain_turns=0)
        assert store.load_turn(session["session_id"], turn["turn_id"]) is None
    if storage == "runtime-alias":
        delivery_root = root.with_name(f"{root.name}-alias")
        delivery_root.symlink_to(root.resolve(), target_is_directory=True)
    assert drain(delivery_root, registry, store, sender) == 1
    assert sender.calls == 1
    message = next(row for row in store.messages(session["session_id"]) if row.get("origin") == "manager_followup")
    assert not message.get("attachments"), "Reproduce an existing delivered answer whose transcript lost its files"
    return root, registry, store, session, turn, receipt, message, sources, sender


@pytest.mark.parametrize("returned_file_history", ["direct", "runtime-alias", "archived-source"], indirect=True)
def test_existing_return_files_project_without_resending_or_rewriting(returned_file_history):
    from loopx.capabilities.manager_context.roundtrip import read_chat_return_file
    from loopx.chat.attachments import normalize_chat_attachments

    root, registry, store, session, _, _, message, sources, sender = returned_file_history
    before = {path: path.read_bytes() for path in root.rglob("*.json")}
    messages = store.messages(session["session_id"])
    snapshot = project_chat_session_snapshot(root, store, session["session_id"], registry=registry)
    visible = next(row for row in snapshot["messages"] if row["message_id"] == message["message_id"])
    assert visible["text"] == message["text"]
    assert [row["name"] for row in visible["attachments"]] == list(sources)
    assert all(row["mime_type"] == "application/octet-stream" and row["data_url"].startswith("/api/chat/sessions/")
               for row in visible["attachments"])
    for file in visible["attachments"]:
        attachment, raw = read_chat_return_file(root, store, session["session_id"], message["message_id"],
            file["id"].removeprefix("result-file."), registry=registry)
        assert attachment["name"] == file["name"] and raw == sources[file["name"]]
    with pytest.raises(ValueError):
        normalize_chat_attachments(visible["attachments"])
    assert sender.calls == 1
    assert store.messages(session["session_id"]) == messages
    assert {path: path.read_bytes() for path in root.rglob("*.json")} == before


@pytest.fixture
def returned_file_http(returned_file_history):
    import http.client
    from types import SimpleNamespace
    from loopx.chat.server import ChatHTTPServer, ChatRequestHandler

    root, registry, store, session, *_ = returned_file_history
    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.chat_store, server.verbose = store, False
    server.registry_path, server.runtime_root = registry, root
    server.runtime_controller = SimpleNamespace(coordination_runtime_root=root, close=lambda: None)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()

    def get(path, headers=None):
        connection = http.client.HTTPConnection(*server.server_address, timeout=15)
        with closing(connection):
            connection.request("GET", path, headers=headers or {})
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()

    try:
        yield get
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.parametrize("returned_file_history", ["direct", "archived-source"], indirect=True)
def test_returned_file_http_preserves_bytes_and_rechecks_source_and_snapshot(returned_file_history, returned_file_http):
    from urllib.parse import unquote

    root, registry, store, session, _, receipt, message, sources, _ = returned_file_history
    visible = project_chat_return_deliveries(root, session["session_id"], [message], source_store=store, registry=registry)[0]
    for file in visible["attachments"]:
        status, headers, raw = returned_file_http(file["data_url"])
        assert status == 200 and raw == sources[file["name"]]
        assert headers["Content-Type"] == "application/octet-stream"
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert unquote(headers["Content-Disposition"].split("''")[1]) == file["name"]

    file = visible["attachments"][0]
    base_url = file["data_url"]
    route_path = _root(root) / "roundtrips" / (receipt["request_id"] + ".json")
    saved_route = route_path.read_bytes()
    for drift in ("session", "message", "origin", "channel", "turn", "snapshot"):
        route_path.write_bytes(saved_route)
        url = base_url
        if drift == "session":
            url = url.replace(session["session_id"], "another-session")
        elif drift == "message":
            url = url.replace(message["message_id"], "handoff." + "0" * 64)
        elif drift in {"channel", "turn"}:
            route = json.loads(saved_route)
            route["channel_id" if drift == "channel" else "client_turn_id"] = "another-source"
            _write(route_path, route)
        elif drift == "snapshot":
            (_root(root) / "result-files" / file["id"].removeprefix("result-file.").split(".")[0]).write_bytes(b"changed snapshot")
        status, _, raw = returned_file_http(url, {"Origin": "https://unrelated.example"} if drift == "origin" else None)
        assert status == (503 if drift == "snapshot" else 403 if drift == "origin" else 404), drift
        assert json.loads(raw)["ok"] is False, drift


def test_original_steward_history_links_images_but_preserves_bytes_and_cursor(
        frozen_private_reply, private_snapshot):
    from base64 import b64decode, b64encode

    store, session, *_ = frozen_private_reply
    session_id = session["session_id"]
    encoded = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jrWQAAAAASUVORK5CYII="
    body = b64decode(encoded)
    image = {"id": "one", "name": "original.png", "mime_type": "image/png",
             "size": len(body), "data_url": f"data:image/png;base64,{encoded}"}
    row = store.append_message(session_id, role="user", text="Keep my original image",
                               origin="lark", attachments=[image])
    headers = {"X-LoopX-History-Images": "linked"}

    def message(payload):
        return next(r for r in payload["messages"] if r["message_id"] == row["message_id"])

    assert message(private_snapshot(message_limit=200))["attachments"] == [image]
    snapshot = private_snapshot(message_limit=200, headers=headers)
    projected = message(snapshot)["attachments"][0]
    url = projected["data_url"]
    assert url.startswith(f"/api/chat/sessions/{session_id}/messages/{row['message_id']}/images/0/")
    assert projected == {**image, "data_url": url}
    assert message(snapshot)["text"] == row["text"]
    assert store.messages(session_id, strict=True)[-1] == row

    code, image_headers, saved_bytes = private_snapshot(path=url, raw=True)
    assert code == 200 and saved_bytes == body
    assert image_headers["Content-Type"] == "image/png"
    assert image_headers["Cross-Origin-Resource-Policy"] == "same-origin"
    assert private_snapshot(path=url, raw=True, headers={"Sec-Fetch-Site": "cross-site"})[0] == 403
    assert private_snapshot(path=url, raw=True, headers={"Origin": "https://unrelated.example"})[0] == 403
    assert private_snapshot(path=url.replace(row["message_id"], "unknown-message"), raw=True)[0] == 404
    assert private_snapshot(path=url.replace(session_id, "unknown-session"), raw=True)[0] == 404
    assert private_snapshot(path=url.rsplit("/", 1)[0] + "/" + "0" * 64, raw=True)[0] == 404

    page = snapshot["message_page"]
    basis = f"{page['total']}:{page['visible_page_sha256']}"
    resumed = private_snapshot(message_limit=200, known_history=basis, headers=headers)
    assert resumed["history_resume"]["next"] == basis and resumed["messages"] == []
    assert private_snapshot(message_limit=200, known_history=basis)["status"] == "restart"

    journal = store.sessions_root / session_id / "messages.jsonl"
    changed_bytes = body[:-1] + bytes([body[-1] ^ 1])
    journal.write_bytes(journal.read_bytes().replace(encoded.encode(), b64encode(changed_bytes), 1))
    assert private_snapshot(path=url, raw=True)[0] == 404
    current_url = message(private_snapshot(message_limit=200, headers=headers))["attachments"][0]["data_url"]
    assert current_url != url
    assert private_snapshot(path=current_url, raw=True)[2] == changed_bytes


def test_history_delivery_reads_original_route_without_global_scan_and_stays_fresh(returned_history, monkeypatch):
    root, _, store, session, turn, receipt = returned_history
    sid, rid = session["session_id"], receipt["request_id"]
    routes = _root(root) / "roundtrips"
    for index in range(10):
        _write(routes / f"{index:064x}.json", {"request_id": f"{index:064x}", "session_id": "unrelated"})
    original_glob = Path.glob

    def no_global_routes(path, pattern, **kwargs):
        assert path != routes, "A known original receipt must not enumerate all conversations"
        return original_glob(path, pattern, **kwargs)

    monkeypatch.setattr(Path, "glob", no_global_routes)
    for plural in (False, True):
        if plural:
            store.update_turn(sid, turn["turn_id"], response={"context_handoff_receipts": [receipt]})
        messages = store.messages(sid)
        followups = [message for message in messages if message.get("origin") == "manager_followup"]
        before = {path: path.read_bytes() for path in root.rglob("*.json")}
        projected = project_chat_return_deliveries(root, sid, followups, source_store=store)
        assert len(projected) == len(followups) == 1
        assert projected[0]["return_delivery"]["status"] == "delivered"
        assert {path: path.read_bytes() for path in root.rglob("*.json")} == before
    # Delivery state remains current even when the original transcript is unchanged.
    _write(_root(root) / "replies" / rid / "conclusion.delivery.json", {
        "status": "verification_required", "error": "provider_delivery_unverified",
    })
    latest = project_chat_return_deliveries(root, sid, followups, source_store=store)
    assert latest[0]["return_delivery"]["status"] == "verification_required"
    assert latest[0]["return_delivery"]["error"] == "provider_delivery_unverified"
    assert store.messages(sid) == messages


def test_history_delivery_fallback_and_locator_authority_boundaries(returned_history, monkeypatch):
    root, _, store, session, turn, receipt = returned_history
    sid, rid = session["session_id"], receipt["request_id"]
    turn_path = store.root / "sessions" / sid / "turns" / (turn["turn_id"] + ".json")
    saved_turn = turn_path.read_bytes()
    routes = _root(root) / "roundtrips"
    original_glob = Path.glob
    expected = {"schema_version": "manager_return_delivery_status_v0", **reply_status(root, receipt)[0]}

    for receipt_state in ("lost", "malformed", "unmatched", "unreadable_turn"):
        turn_path.write_bytes(saved_turn)
        if receipt_state == "unreadable_turn":
            turn_path.write_text("{")
        else:
            response = {"context_handoff_receipts": "unsupported"} if receipt_state == "malformed" else (
                {"context_handoff_receipts": [None, {"request_id": "../outside"}, {"request_id": "0" * 64}]}
                if receipt_state == "unmatched" else None
            )
            store.update_turn(sid, turn["turn_id"], response=response)
        messages = store.messages(sid)
        scanned = []

        def observe(path, pattern, scanned=scanned, **kwargs):
            if path == routes:
                scanned.append(path)
            return original_glob(path, pattern, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr(Path, "glob", observe)
            projected = project_chat_return_deliveries(root, sid, messages, source_store=store)
        assert len(scanned) == 1, receipt_state
        assert len(projected) == len(messages)
        returned = next(message for message in projected if message.get("origin") == "manager_followup")
        assert returned["return_delivery"] == expected, receipt_state
        assert store.messages(sid) == messages

    # Original receipt is only a locator, never route authority.
    turn_path.write_bytes(saved_turn)
    route_path = _root(root) / "roundtrips" / (rid + ".json")
    saved_route = route_path.read_bytes()
    messages = store.messages(sid)
    for drift in ("session", "host", "request"):
        route = json.loads(saved_route)
        if drift == "session":
            route["session_id"] = "another-session"
        elif drift == "host":
            route["source_chat_runtime_root"] = str(root / "another-host")
        else:
            route["request_id"] = "0" * 64
        _write(route_path, route)
        assert project_chat_return_deliveries(root, sid, messages, source_store=store) == messages, drift


def test_history_fallback_reads_only_visible_result_states(returned_history, monkeypatch):
    from loopx.control_plane.collaboration import inbox

    root, _, store, session, turn, receipt = returned_history
    sid, rid = session["session_id"], receipt["request_id"]
    # Lost locators and an unmatched legacy message must retain the exhaustive
    # fallback, without deserializing all other requests' complete answer bodies.
    store.update_turn(sid, turn["turn_id"], response=None)
    store.append_message(sid, role="agent", origin="manager_followup",
        message_id="handoff." + "0" * 64, text="Legacy result without a known receipt")
    replies = _root(root) / "replies"
    for index in range(30):
        other = f"{index:064x}"
        _write(_root(root) / "roundtrips" / f"{other}.json", {"request_id": other, "session_id": sid})
        for version in range(4):
            _write(replies / other / f"conclusion-{version:08}.json", {
                "phase": "conclusion", "created_at": "2026-09-14T00:00:00+00:00",
                "text": "A complete off-page answer. " * 1000,
            })
    expected = {"schema_version": "manager_return_delivery_status_v0", **reply_status(root, receipt)[0]}
    before = {path: path.read_bytes() for path in root.rglob("*.json")}
    original_read, reads = inbox._read_file, []

    def read(path):
        if path.parent.parent == replies:
            reads.append(path)
        return original_read(path)

    monkeypatch.setattr(inbox, "_read_file", read)
    messages = store.messages(sid)
    projected = project_chat_return_deliveries(root, sid, messages, source_store=store)
    returned = [message for message in projected if message.get("return_delivery")]
    assert len(returned) == 1 and returned[0]["return_delivery"] == expected
    assert set(reads) == {replies / rid / "conclusion.json", replies / rid / "conclusion.delivery.json"}
    assert {path: path.read_bytes() for path in root.rglob("*.json")} == before
    assert store.messages(sid) == messages


def test_dense_return_history_reads_routes_once_without_opening_each_turn(frozen_private_reply, monkeypatch):
    store, session, *_ = frozen_private_reply
    root, sid = store.root.parent, session["session_id"]
    messages = []
    for i in range(202):
        rid, tid = f"{i:064x}", f"{i:032x}"
        source = root if i != 201 else root / "other-chat-host"
        _write(_root(root) / "roundtrips" / f"{rid}.json", {
            "request_id": rid, "session_id": sid, "source_chat_runtime_root": str(source),
        })
        replies = _root(root) / "replies" / rid
        _write(replies / "conclusion.json", {"text": f"Original result {i}"})
        _write(replies / "conclusion.delivery.json", {"status": "delivered"})
        messages.append({
            "message_id": "handoff." + _hash([rid, "conclusion"]),
            "turn_id": tid, "role": "agent", "origin": "manager_followup", "text": f"Original result {i}",
        })
    load_turn, opened = store.load_turn, []

    def track_turn(session_id, turn_id):
        opened.append(turn_id)
        return load_turn(session_id, turn_id)

    monkeypatch.setattr(store, "load_turn", track_turn)
    projected = project_chat_return_deliveries(root, sid, messages, source_store=store)
    assert [row["text"] for row in projected] == [row["text"] for row in messages]
    assert all(row["return_delivery"]["status"] == "delivered" for row in projected[:-1])
    assert projected[-1] == messages[-1]
    assert not opened

    first = _root(root) / "replies" / ("0" * 64) / "conclusion.delivery.json"
    _write(first, {"status": "verification_required", "error": "provider_delivery_unverified"})
    reread = project_chat_return_deliveries(root, sid, messages, source_store=store)
    assert reread[0]["return_delivery"]["status"] == "verification_required"


def test_paged_history_filters_result_io_and_rereads_late_state(frozen_private_reply, private_snapshot, monkeypatch):
    from loopx.control_plane.collaboration import inbox

    store, session, turn, *_ = frozen_private_reply
    root, sid, rid = store.root.parent, session["session_id"], "e" * 64
    replies = _root(root) / "replies" / rid
    _write(_root(root) / "roundtrips" / f"{rid}.json", {"request_id": rid, "session_id": sid})
    body = "Original full body. " * 1000
    keys = ["decision", "conclusion-00000001"]
    for index, key in enumerate(keys):
        _write(replies / f"{key}.json", {"created_at": "2026-09-14T00:00:00+00:00", "text": body})
        _write(replies / f"{key}.delivery.json", {"status": "delivered"})
        store.append_message(sid, role="agent", origin="manager_followup",
            message_id="handoff." + _hash([rid, key]), turn_id=turn["turn_id"], text=body)
        if index == 0:
            for filler in range(205):
                store.append_message(sid, role="agent", message_id=f"filler-{filler}", text=f"Earlier row {filler}")
    original_read, reads = inbox._read_file, []

    def read(path):
        if path.parent == replies:
            reads.append(path.name)
        return original_read(path)

    monkeypatch.setattr(inbox, "_read_file", read)
    first = private_snapshot(message_limit=200)
    assert set(reads) == {"decision.json", "decision.delivery.json"}
    assert next(message for message in first["messages"] if message.get("return_delivery"))["text"] == body
    _write(replies / "conclusion-00000001.delivery.json", {
        "status": "verification_required", "error": "provider_delivery_unverified",
    })
    reads.clear()
    tail = private_snapshot(message_limit=200, message_cursor=first["message_page"]["next_cursor"])
    returned = next(message for message in tail["messages"] if message.get("return_delivery"))
    assert returned["text"] == body
    assert returned["return_delivery"]["result_key"] == "conclusion-00000001"
    assert returned["return_delivery"]["status"] == "verification_required"
    assert set(reads) == {"conclusion-00000001.json", "conclusion-00000001.delivery.json"}
    (replies / "conclusion-00000001.delivery.json").write_text("{")
    fresh = private_snapshot(message_limit=200, message_cursor=first["message_page"]["next_cursor"])
    failed = next(message for message in fresh["messages"] if message.get("return_delivery"))
    assert failed["return_delivery"]["status"] == "explicit_unverified"
    assert failed["return_delivery"]["error"] == "delivery_state_unreadable"


def _read_history_with_visible_proof(read):
    rows, digests, cursor = [], [], None
    while True:
        payload = read(message_limit=200, **({"message_cursor": cursor} if cursor else {}))
        page = payload["message_page"]
        rows.extend(payload["messages"])
        digests.append(page["visible_page_sha256"])
        cursor = page["next_cursor"]
        if cursor is None:
            return rows, f"{len(rows)}:{''.join(digests)}"


def test_verified_history_suffix_reuses_short_last_page_and_invalidates_on_late_delivery_state(
        frozen_private_reply, private_snapshot):
    store, session, turn, _, _, _, source_text, parent = frozen_private_reply
    sid = session["session_id"]
    for index in range(204):
        store.append_message(sid, role="agent", message_id=f"original-{index}", text="A full original body. " * 20)
    earlier, basis = _read_history_with_visible_proof(private_snapshot)
    assert earlier[0]["reply_context"]["source_text"] == source_text
    assert earlier[0]["reply_context"]["parent"]["content"] == parent

    for batch in (7, 3):
        for index in range(batch):
            store.append_message(sid, role="agent", text=f"Natural reply {index}. " * 180)
        suffix = private_snapshot(message_limit=200, known_history=basis)
        full, expected_basis = _read_history_with_visible_proof(private_snapshot)
        assert suffix["session"]["session_id"] == sid
        assert len(suffix["messages"]) == batch
        assert earlier + suffix["messages"] == full
        assert suffix["history_resume"]["base"] == basis
        assert suffix["history_resume"]["next"] == expected_basis
        earlier, basis = full, expected_basis
    empty = private_snapshot(message_limit=200, known_history=basis)
    assert empty["messages"] == []
    assert empty["history_resume"]["next"] == basis

    # A late delivery state change invalidates the visible history proof without mutating the journal.
    rid = "3" * 64
    root = _root(store.root.parent)
    reply = root / "replies" / rid / "conclusion.json"
    state = reply.with_name("conclusion.delivery.json")
    _write(root / "roundtrips" / f"{rid}.json", {"request_id": rid, "session_id": sid})
    _write(reply, {"created_at": "2026-09-14T00:00:00+00:00", "text": "Actual receiver result"})
    _write(state, {"status": "delivered"})
    store.append_message(sid, role="agent", origin="manager_followup",
        message_id="handoff." + _hash([rid, "conclusion"]), turn_id=turn["turn_id"], text="Actual receiver result")
    rows, deliv_basis = _read_history_with_visible_proof(private_snapshot)
    assert rows[-1]["return_delivery"]["status"] == "delivered"
    journal = store.sessions_root / sid / "messages.jsonl"
    before = journal.read_bytes()
    _write(state, {"status": "verification_required", "error": "provider_delivery_unverified"})
    assert private_snapshot(message_limit=200, known_history=deliv_basis) == {
        "ok": True, "schema_version": "loopx_chat_history_resume_v1", "status": "restart",
    }
    fresh, new_basis = _read_history_with_visible_proof(private_snapshot)
    assert new_basis != deliv_basis and fresh[-1]["return_delivery"]["status"] == "verification_required"
    assert journal.read_bytes() == before


def test_provider_verification_outage_mismatch_and_revocation_boundaries(flow):
    root, registry, store, create = flow

    # 1. Outage retries read-only without resending.
    _, _, r_outage = create(True)
    _adopt_research_reply(root, r_outage["request_id"])

    class OutageTransport:
        send_calls = 0
        verify_calls = 0

        def send_with_attempt(self, route, session, turn, text, record_attempt):
            self.send_calls += 1
            record_attempt(_provider_reply_attempt())
            return {"external_write_performed": True, "reply_verified": False}

        def verify(self, *_args):
            self.verify_calls += 1
            return {
                "ok": False, "verification_performed": False, "reply_verified": False,
                "blocker": "provider_verification_unavailable",
            }

    outage = OutageTransport()
    now = datetime.now(timezone.utc)
    drain(root, registry, store, outage, now=now)
    drain(root, registry, ChatSessionStore(root), outage, now=now)
    st_out = reply_status(root, r_outage)[0]
    assert st_out["status"] == "verification_required" and st_out["error"] == "provider_verification_unavailable"
    assert outage.send_calls == 1 and outage.verify_calls == 1

    # 2. Verification mismatch is terminal and public-safe.
    _, _, r_mis = create(True)
    _adopt_research_reply(root, r_mis["request_id"])

    class MismatchTransport:
        def send_with_attempt(self, route, session, turn, text, record_attempt):
            record_attempt({**_provider_reply_attempt(), "message_ref": "om_private_provider_reply"})
            return {"external_write_performed": True, "reply_verified": False}

        def verify(self, *_args):
            return {
                "ok": False, "verification_performed": True, "reply_verified": False,
                "blocker": "private provider mismatch detail",
            }

    mismatch = MismatchTransport()
    drain(root, registry, store, mismatch, now=now)
    drain(root, registry, ChatSessionStore(root), mismatch, now=now)
    st_mis = reply_status(root, r_mis)[0]
    assert st_mis["status"] == "explicit_unverified" and st_mis["error"] == "provider_delivery_mismatch"
    assert "private" not in str(st_mis)

    # 3. Verification stops after return authority revocation.
    _, _, r_rev = create(True)
    _adopt_research_reply(root, r_rev["request_id"])

    class RevokedTransport:
        verify_calls = 0

        def send_with_attempt(self, route, session, turn, text, record_attempt):
            record_attempt(_provider_reply_attempt())
            return {"external_write_performed": True, "reply_verified": False}

        def verify(self, *_args):
            self.verify_calls += 1
            return {"verification_performed": True, "reply_verified": True}

    revoked = RevokedTransport()
    drain(root, registry, store, revoked, now=now)
    _write(_root(root) / "policy.json", {"schema_version": POLICY_SCHEMA, "sources": {}})
    drain(root, registry, ChatSessionStore(root), revoked, now=now)
    st_rev = reply_status(root, r_rev)[0]
    assert st_rev["status"] == "explicit_unverified" and st_rev["error"] == "return_authorization_unavailable"
    assert revoked.verify_calls == 0


def test_legacy_verification_required_without_locator_is_never_resent(flow):
    """A record from before locators were persisted must not be guessed or resent."""
    root, registry, store, create = flow
    _, _, receipt = create(True)
    rid = receipt["request_id"]
    acknowledge(root, "research", "worker", rid, "adopt", "Checked")
    report(root, "research", "worker", rid, "conclusion", "Legacy ambiguous result.")
    result_path = _root(root) / "replies" / rid / "conclusion.json"
    historical = json.loads(result_path.read_text())
    historical.pop("return_witness_id", None)
    _write(result_path, historical)
    _write(
        _root(root) / "replies" / rid / "conclusion.delivery.json",
        {"status": "verification_required", "error": "provider_delivery_unverified"},
    )

    class Transport:
        send_calls = 0

        def send_with_attempt(self, route, session, turn, text, record_attempt):
            self.send_calls += 1
            return {"reply_verified": True}

        def verify(self, *_args):
            raise AssertionError("a locatorless return has nothing to verify")

    transport = Transport()
    drain(root, registry, store, transport)
    drain(root, registry, ChatSessionStore(root), transport)
    state = reply_status(root, receipt)[0]
    assert state["status"] == "explicit_unverified"
    assert state["error"] == "provider_locator_unavailable"
    # Terminal: no later pump may resend the already published conclusion.
    drain(
        root,
        registry,
        ChatSessionStore(root),
        transport,
        now=datetime.now(timezone.utc) + timedelta(days=2),
    )
    assert transport.send_calls == 0


def accepted_attempt():
    return _provider_reply_attempt()


@pytest.mark.parametrize(
    "reason",
    [
        "return_authorization_unavailable",
        "original_route_unavailable",
        "initial_delivery_receipt_unavailable",
    ],
)
def test_typed_return_resolution_terminalizes_without_repeating_readback(
    flow, reason
):
    root, registry, store, create = flow
    _, _, receipt = create(True)
    rid = receipt["request_id"]
    acknowledge(root, "research", "worker", rid, "adopt", "Checked")
    report(root, "research", "worker", rid, "conclusion", "Bounded result.")

    class Transport:
        verify_calls = 0

        def send_with_attempt(self, route, session, turn, text, record_attempt):
            record_attempt(accepted_attempt())
            return {"external_write_performed": True, "reply_verified": False}

        def verify(self, *_args):
            self.verify_calls += 1
            raise ReturnResolutionBlocked(reason, "Adapter resolution blocked")

    transport = Transport()
    drain(root, registry, store, transport)
    drain(root, registry, ChatSessionStore(root), transport)
    state = reply_status(root, receipt)[0]
    assert state["status"] == "explicit_unverified"
    assert state["error"] == reason
    assert transport.verify_calls == 1
    # A terminal reason is never re-read, not even after the backoff window.
    drain(
        root,
        registry,
        ChatSessionStore(root),
        transport,
        now=datetime.now(timezone.utc) + timedelta(days=2),
    )
    assert transport.verify_calls == 1


@pytest.mark.parametrize("message", [
    "provider readback transport failed",
    "route lookup temporarily unavailable",
    "authorization service read timed out",
    "initial reply read interrupted",
])
def test_unclassified_verification_failure_recovers_without_resending(flow, message):
    root, registry, store, create = flow
    session, _, receipt = create(True)
    rid = receipt["request_id"]
    acknowledge(root, "research", "worker", rid, "adopt", "Checked")
    report(root, "research", "worker", rid, "conclusion", "Bounded result.")

    class Transport:
        verify_calls = 0
        send_calls = 0

        def send_with_attempt(self, route, session, turn, text, record_attempt):
            self.send_calls += 1
            record_attempt(accepted_attempt())
            # A recorded provider write resumes readback regardless of wording.
            raise RuntimeError(message)

        def verify(self, *_args):
            self.verify_calls += 1
            if self.verify_calls == 1:
                raise RuntimeError(message)
            return {"verification_performed": True, "reply_verified": True}

    transport = Transport()
    drain(root, registry, store, transport)
    drain(root, registry, ChatSessionStore(root), transport)
    assert reply_status(root, receipt)[0]["status"] == "verification_required"
    assert transport.verify_calls == 1
    # The kept locator stays retryable, but the next pump must respect the
    # backoff instead of re-running the provider readback every few seconds.
    drain(root, registry, ChatSessionStore(root), transport)
    assert transport.verify_calls == 1
    drain(
        root,
        registry,
        ChatSessionStore(root),
        transport,
        now=datetime.now(timezone.utc) + timedelta(days=2),
    )
    assert transport.verify_calls == 2
    assert transport.send_calls == 1
    assert reply_status(root, receipt)[0]["status"] == "delivered"
    snapshot = project_chat_session_snapshot(root, ChatSessionStore(root), session["session_id"], registry=registry)
    replies = [m for m in snapshot["messages"] if m.get("origin") == "manager_followup"]
    assert len(replies) == 1
    assert replies[0]["return_delivery"]["status"] == "delivered"
    assert message not in json.dumps(snapshot)


def test_public_delivery_projection_normalizes_unknown_private_state(flow):
    root, _, _, create = flow
    _, _, receipt = create(True)
    rid = receipt["request_id"]
    acknowledge(root, "research", "worker", rid, "adopt", "Checked")
    report(root, "research", "worker", rid, "conclusion", "Bounded result.")
    _write(
        _root(root) / "replies" / rid / "conclusion.delivery.json",
        {"status": "verification_required", "error": "private provider detail"},
    )

    state = reply_status(root, receipt)[0]
    assert state["status"] == "explicit_unverified"
    assert state["error"] == "delivery_state_unreadable"
    assert "private" not in str(state)


def test_background_service_delivers_without_another_agent_or_query(flow, monkeypatch):
    observations = []
    monkeypatch.setattr('loopx.usage_ping.observe_verified_return', lambda: observations.append('verified'))
    root, registry, store, create = flow
    _, _, receipt = create(True)
    rid = receipt["request_id"]
    acknowledge(root, "research", "worker", rid, "no_change", "Reviewed")
    report(
        root,
        "research",
        "worker",
        rid,
        "conclusion",
        "No change is needed after checking the existing plan.",
    )
    sent = threading.Event()

    def transport(*_):
        sent.set()
        return {"reply_verified": True, "idempotency_key": "sha256:provider-proof"}

    service = ReturnService(root, registry, store, transport)
    service.start()
    with closing(service):
        assert sent.wait(timeout=5)
    state = json.loads(
        (_root(root) / "replies" / rid / "conclusion.delivery.json").read_text()
    )
    assert state["status"] == "delivered"
    assert state["provider_receipt"] == "sha256:provider-proof"
    assert not service.thread.is_alive()
    drain(root, registry, store, transport)
    assert observations == []  # Legacy delivery is outside the exact-source telemetry contract.


def test_return_service_can_close_before_start(flow):
    root, registry, store, _ = flow
    service = ReturnService(root, registry, store, lambda *_: {"reply_verified": True})

    service.close()

    assert service.stop.is_set()
    assert not service.thread.is_alive()


@pytest.mark.parametrize("restart", [False, True], ids=["same-service", "restarted-service"])
def test_busy_return_service_reaches_later_requests_on_the_next_tick(flow, restart):
    root, registry, store, create = flow
    routes = {}
    for _ in range(21):
        session, turn, receipt = create()
        rid = receipt["request_id"]
        routes[rid] = (session["session_id"], turn["turn_id"])
        acknowledge(root, "research", "worker", rid, "adopt", "Reviewed")
        report(root, "research", "worker", rid, "conclusion", "Initial result.")
    *busy, waiting = sorted(routes)

    def returned(rid):
        sid, tid = routes[rid]
        return [
            row for row in store.messages(sid)
            if row.get("origin") == "manager_followup" and row["turn_id"] == tid
        ]

    def no_provider(*_):
        pytest.fail("local results must not be dispatched through a provider")

    with ExitStack() as services:
        service = services.enter_context(closing(ReturnService(root, registry, store, no_provider)))
        service._return_step()
        assert all(len(returned(rid)) == 1 for rid in busy)
        assert returned(waiting) == []
        for rid in busy:
            report(root, "research", "worker", rid, "conclusion", "A new update.", update_id="update-1")
        if restart:
            service.close()
            store = ChatSessionStore(store.root.parent)
            service = services.enter_context(closing(ReturnService(root, registry, store, no_provider)))

        service._return_step()
        assert len(returned(waiting)) == 1
        service._return_step()
        service._return_step()
        assert all(len(returned(rid)) == 2 for rid in busy)
        assert len(returned(waiting)) == 1


def test_host_recovery_returns_the_original_result_once(flow, monkeypatch):
    from loopx.capabilities.manager_context import roundtrip
    root, registry, store, create = flow
    _, _, receipt = create(True)
    rid = receipt["request_id"]
    acknowledge(root, "research", "worker", rid, "no_change", "Reviewed")
    report(root, "research", "worker", rid, "conclusion", "Original result after host recovery.")
    original, attempts, sends = roundtrip.drain, [], []
    sent = threading.Event()
    provenance = roundtrip.recover_source_chat_provenance
    starts = []

    def discover(*args, **kwargs):
        starts.append(True)
        return provenance(*args, **kwargs)

    def failed_once(*args, **kwargs):
        attempts.append(True)
        if len(attempts) == 1:
            raise AssertionError("synthetic host failure")
        return original(*args, **kwargs)

    def transport(*_):
        sends.append(True)
        sent.set()
        return {"reply_verified": True, "idempotency_key": "sha256:synthetic-proof"}

    monkeypatch.setattr(roundtrip, "drain", failed_once)
    monkeypatch.setattr(roundtrip, "recover_source_chat_provenance", discover)
    service = ReturnService(root, registry, store, transport)
    service.start()
    service.start()
    with closing(service):
        assert sent.wait(10)
    drain(root, registry, store, transport)
    assert sends == [True]
    assert starts == [True], "Step recovery must retain its scope instead of replaying startup discovery"
    state = json.loads((_root(root) / "replies" / rid / "conclusion.delivery.json").read_text())
    assert state["status"] == "delivered"


def test_host_recovery_retains_the_queued_source_probe_backoff(flow, monkeypatch):
    from loopx.capabilities.manager_context import execution
    root, registry, store, _ = flow
    original = execution.QueuedSourcePump
    created, probes, deadlines = [], [], []
    recovered = threading.Event()

    def make_pump(*args):
        pump = original(*args)
        tick = pump.tick
        created.append(pump)

        def fail_after_first_probe(**kwargs):
            tick(**kwargs)
            probes.append(True)
            deadlines.append(pump.next_probe)
            if len(probes) == 1:
                raise AssertionError("synthetic host failure after a real bounded probe")
            recovered.set()

        pump.tick = fail_after_first_probe
        return pump

    monkeypatch.setattr(execution, "QueuedSourcePump", make_pump)
    service = ReturnService(root, registry, store, lambda *_: pytest.fail("No send is authorized"))
    service.start()
    with closing(service):
        assert recovered.wait(10)
    assert len(created) == 1 and deadlines[0] == deadlines[1]
    assert store.list_sessions() == [], "Host recovery cannot enroll a new Turn"


@pytest.mark.parametrize("project", [False, True], ids=["steward", "project"])
def test_registration_revocation_blocks_return_without_retargeting(flow, project, monkeypatch):
    root, registry, store, create = flow
    session, _, receipt = create(project=project)
    rid = receipt["request_id"]
    acknowledge(root, "research", "worker", rid, "adopt", "Assess correction")
    report(root, "research", "worker", rid, "conclusion", "Independent finding is ready.")
    payload = json.loads(registry.read_text())
    payload["goals"][0]["coordination"]["registered_agents"] = []
    registry.write_text(json.dumps(payload))

    def forbidden(*_args, **_kwargs):
        pytest.fail("an unregistered recipient must not require history or an external send")

    with monkeypatch.context() as patch:
        patch.setattr("loopx.capabilities.manager_context.roundtrip.original_return_turn", forbidden)
        drain(root, registry, store, forbidden)
    assert not [m for m in store.messages(session["session_id"])
                if m.get("origin") == "manager_followup"]
    result = reply_status(root, receipt)[0]
    assert result["status"] == "retry_pending"
    assert result["error"] == "return_authorization_unavailable"


def test_provider_write_without_a_locator_is_terminal_and_not_repeated(flow):
    """A write the provider took without a message id is never sent again.

    The canonical attempt contract holds "accepted, no locator" as a typed
    state. The pump has to converge there: a return whose only record names no
    readback target cannot stay retryable, because the retry would post text the
    reader may already have.
    """

    root, registry, store, create = flow
    session, _, receipt = create(True)
    rid = receipt["request_id"]
    _adopt_research_reply(root, rid)

    class Transport:
        def __init__(self):
            self.send_calls = 0
            self.verify_calls = 0

        def send_with_attempt(self, route, session, turn, text, record_attempt):
            self.send_calls += 1
            record_attempt(
                {
                    "schema_version": "manager_return_delivery_attempt_v0",
                    "provider": "lark",
                    "message_ref": None,
                    "intent_digest": "sha256:" + "a" * 64,
                    "provider_receipt": "sha256:" + "b" * 64,
                }
            )
            raise RuntimeError("synthetic process interruption after provider send")

        def verify(self, route, session, turn, text, attempt):
            self.verify_calls += 1
            raise AssertionError("a write with no locator has nothing to verify")

    transport = Transport()
    drain(root, registry, store, transport)
    first = reply_status(root, receipt)[0]

    # The write is recorded and the return settles as unverifiable in the same
    # pass: nothing can read it back, so it must not stay retryable.
    assert first["status"] == "explicit_unverified"
    assert first["error"] == "provider_locator_unavailable"
    assert transport.send_calls == 1

    state_path = next(
        (root / ".local" / "manager-context" / "replies").glob(
            f"{receipt['request_id']}/conclusion.delivery.json"
        )
    )
    state = json.loads(state_path.read_text())
    assert state["attempt"]["message_ref"] is None
    assert state["attempt"]["intent_digest"] == "sha256:" + "a" * 64

    drain(root, registry, ChatSessionStore(root), transport)
    again = reply_status(root, receipt)[0]
    assert again["status"] == "explicit_unverified"
    assert transport.send_calls == 1
    assert transport.verify_calls == 0


@pytest.mark.parametrize("project", [False, True], ids=["steward", "goal-chat"])
@pytest.mark.parametrize("decision", ["defer", "reject", "adopt", "no_change"])
def test_reply_delivery_does_not_replace_receiver_disposition(flow, project, decision):
    root, registry, store, create = flow
    brief = dict(
        schema_version="collaboration_brief_v0", purpose="Draft a community survey",
        context="Prepare a reviewable draft before publication.",
        constraints=["Do not publish"], inputs=[],
        acceptance=["A readable survey with concrete questions"],
        return_requirement="Return the draft or explain why it is deferred",
    )
    session, turn, receipt = create(project=project, brief=brief)
    rid = receipt["request_id"]
    reason = "Recipient assessment; private evidence at /Users/example/private/notes.md"
    acknowledge(root, "research", "worker", rid, decision, reason)
    report(root, "research", "worker", rid, "conclusion", "The assessment is available.")
    drain(root, registry, store, lambda *_: pytest.fail("private return sent externally"))
    snapshot = project_chat_session_snapshot(root, ChatSessionStore(root), session["session_id"], registry=registry)
    collaboration = next(row["collaboration"] for row in snapshot["messages"] if row.get("collaboration"))
    assert collaboration["decision"] == decision
    assert collaboration["goal_id"] == "research"
    assert "Recipient assessment" in collaboration["decision_reason"]
    assert "/Users/example" not in collaboration["decision_reason"]
    assert collaboration["returns"][0]["status"] == "delivered"
    reply = next(row for row in snapshot["messages"] if row.get("origin") == "manager_followup")
    assert reply["text"].startswith("The assessment is available.")
    assert reply["text"].endswith(f"协作回复 · worker · 委托 {rid[:8]}")
    assert "处理结论" not in reply["text"]
    assert "Recipient assessment" not in reply["text"]
    assert len(list((store.root / "sessions" / session["session_id"] / "turns").glob("*.json"))) == 1


def test_external_reply_never_exposes_private_receiver_reason(flow):
    root, registry, store, create = flow
    session, _, receipt = create(external=True)
    acknowledge(root, "research", "worker", receipt["request_id"], "defer", "Private receiver rationale")
    report(root, "research", "worker", receipt["request_id"], "conclusion", "This request is deferred.")
    sent = []
    def sender(_route, _session, _turn, payload):
        sent.append(payload)
        return {"ok": True, "reply_verified": True, "verification_performed": True}
    drain(root, registry, store, sender)
    snapshot = project_chat_session_snapshot(root, store, session["session_id"], registry=registry)
    assert "Private receiver rationale" not in json.dumps(snapshot)
    assert len(sent) == 1
    assert sent[0].startswith("This request is deferred.")
    assert sent[0].endswith(f"协作回复 · worker · 委托 {receipt['request_id'][:8]}")
    assert "Private receiver rationale" not in json.dumps(sent)
    assert all(not row.get("collaboration") for row in snapshot["messages"])


@pytest.mark.parametrize("external", [False, True], ids=["app", "provider"])
@pytest.mark.parametrize("body,remaining", [
    ("修复已通过原请求的验收。\n\n- 结果保存在原项目。\n- 后续无需用户操作。", None),
    ("新方案未通过验收，已保留原方案。\n\n本地耗时降低不代表实际结果更好；费用未知。", None),
    ("源码修复已提交，安装后的表现还未核验。", {"summary": "仍需在隔离安装中验证原失败场景。", "resume_when": "取得相应环境后继续；不操作生产会话。"}),
    ("当前结果未知。缺少的测量不能算作零，也不能据此认定成功。", None),
    ("本次无法执行：请求超出当前授权。\n\n已有成果保留，未扩大受众。", None),
    ("正在等待原始验收证据，当前尚无可确认的结论。", {"summary": "还欠原始证据核验。", "resume_when": "原证据可读取后继续，无需用户重复提出请求。"}),
    ("目前只能确认部分结果；反例与未知项仍保留。\n\n" + "- 完整证据：测试通过，实际采用尚未验证；不能混为一谈。\n" * 180, None),
], ids=["success", "negative", "partial", "unknown", "refusal", "waiting", "long"])
def test_reader_return_keeps_complete_authored_answer_and_original_route(flow, external, body, remaining):
    root, registry, store, create = flow
    session, _, receipt = create(external=external)
    rid = receipt["request_id"]
    acknowledge(root, "research", "worker", rid, "adopt", "Read original requirements")
    report(root, "research", "worker", rid, "conclusion", body, remaining_work=remaining)
    path = _root(root) / "replies" / rid / "conclusion.json"
    original = path.read_bytes()
    saved = json.loads(original)
    assert saved["return_format_version"] == 2
    assert saved["text"] == body.strip()
    expected = body.strip()
    if remaining:
        assert saved["remaining_work"] == remaining
        expected += f"\n\n{remaining['summary']}\n\n{remaining['resume_when']}"
    expected += f"\n\n协作回复 · worker · 委托 {rid[:8]}"
    sent = []

    def sender(route, actual_session, _, payload):
        assert route["session_id"] == actual_session["session_id"] == session["session_id"]
        assert actual_session["channel_id"] == session["channel_id"]
        sent.append(payload)
        return {"ok": True, "reply_verified": True, "verification_performed": True}

    assert drain(root, registry, store, sender) == 1
    snapshot = project_chat_session_snapshot(root, store, session["session_id"], registry=registry)
    returned = [row for row in snapshot["messages"] if row.get("origin") == "manager_followup"]
    assert len(returned) == 1 and returned[0]["text"] == expected
    assert sent == ([expected] if external else [])
    assert path.read_bytes() == original
    assert reply_status(root, receipt)[0]["status"] == "delivered"
    assert drain(root, registry, store, sender) == 0
    report(root, "research", "worker", rid, "conclusion", body, remaining_work=remaining)
    assert path.read_bytes() == original
    assert len(list((store.root / "sessions" / session["session_id"] / "turns").glob("*.json"))) == 1


def test_legacy_return_replay_keeps_published_text_and_rejects_unknown_format(flow):
    root, registry, store, create = flow
    session, _, receipt = create()
    rid = receipt["request_id"]
    acknowledge(root, "research", "worker", rid, "adopt", "Read original request")
    body = "此前发表的完整结论，费用仍未知。"
    remaining = {"summary": "原验收仍未完成。", "resume_when": "有原始证据时继续。"}
    report(root, "research", "worker", rid, "conclusion", body, remaining_work=remaining)
    path = _root(root) / "replies" / rid / "conclusion.json"
    legacy = json.loads(path.read_text())
    legacy.pop("return_format_version")
    _write(path, legacy)
    original = path.read_bytes()
    report(root, "research", "worker", rid, "conclusion", body, remaining_work=remaining)
    assert path.read_bytes() == original
    assert drain(root, registry, store, lambda *_: pytest.fail("private message sent externally")) == 1
    returned = next(row for row in project_chat_session_snapshot(root, store, session["session_id"], registry=registry)["messages"]
                    if row.get("origin") == "manager_followup")
    assert returned["text"] == (f"协作回复 · worker · 委托 {rid[:8]}\n\n{body}\n\n"
                               f"仍需完成 / Remaining work: {remaining['summary']}\n继续条件 / Continue when: {remaining['resume_when']}")
    report(root, "research", "worker", rid, "conclusion", "后续新增事实。", update_id="later-fact")
    update = path.with_name("conclusion-00000001.json")
    corrupt = json.loads(update.read_text())
    corrupt["return_format_version"] = 999
    _write(update, corrupt)
    drain(root, registry, store, lambda *_: pytest.fail("unknown format sent"))
    assert len([row for row in store.messages(session["session_id"]) if row.get("origin") == "manager_followup"]) == 1


@pytest.mark.parametrize("external", [False, True], ids=["app", "provider"])
@pytest.mark.parametrize("symbol", ["证", "😀"], ids=["bmp", "non-bmp"])
def test_cli_return_budget_uses_the_published_format_without_losing_content(flow, capsys, external, symbol):
    from loopx.cli import main
    from loopx.capabilities.manager_context.inspection import ManagerInspection, TOOL_NAME

    root, registry, store, create = flow
    session, turn, receipt = create(external=external)
    rid = receipt["request_id"]
    acknowledge(root, "research", "worker", rid, "adopt", "Read the original request")
    remaining = {"summary": "实际采用尚未核验。", "resume_when": "取得原始证据后继续。"}
    suffix = f"\n\n{remaining['summary']}\n\n{remaining['resume_when']}"
    body = symbol * (20000 - len(suffix))
    argv = ["--registry", str(registry), "--runtime-root", str(root), "--format", "json",
            "manager-inbox", "report", "--goal-id", "research", "--agent-id", "worker",
            "--request-id", rid, "--phase", "conclusion", "--remaining-work", remaining["summary"],
            "--resume-when", remaining["resume_when"]]
    path = _root(root) / "replies" / rid / "conclusion.json"
    assert main([*argv, "--reply-text", body + symbol]) == 1
    assert "result budget" in json.loads(capsys.readouterr().out)["error"]
    assert not path.exists(), "An oversized result must not be committed or queued"
    assert main([*argv, "--reply-text", body]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "queued_for_original_conversation"
    original = path.read_bytes()
    saved = json.loads(original)
    assert saved["return_format_version"] == 2 and saved["text"] == body
    assert saved["remaining_work"] == remaining and len(body + suffix) == 20000
    expected = body + suffix + f"\n\n协作回复 · worker · 委托 {rid[:8]}"
    sent = []

    def sender(route, actual_session, actual_turn, payload):
        assert route["session_id"] == actual_session["session_id"] == session["session_id"]
        assert actual_turn["turn_id"] == turn["turn_id"]
        sent.append(payload)
        return {"ok": True, "reply_verified": True, "verification_performed": True}

    assert drain(root, registry, store, sender) == 1
    returned = [row for row in store.messages(session["session_id"]) if row.get("origin") == "manager_followup"]
    assert len(returned) == 1 and returned[0]["text"] == expected
    assert sent == ([expected] if external else [])
    assert reply_status(root, receipt)[0]["status"] == "delivered"
    tool = ManagerInspection(context={"goals": [{"goal_id": "research"}]}, registry_path=registry,
        runtime_root=root, owner_scope=not external, channel_id=session["channel_id"],
        scope_valid=lambda: True, record=lambda _: None)
    inspected = tool.read(TOOL_NAME, {"view": "handoffs", "request_id": rid})
    assert inspected["ok"] and not inspected["unknown"]
    assert inspected["rows"][0]["remaining_work"] == remaining
    assert inspected["rows"][0]["inbox_state"] == "awaiting_conclusion"
    assert main([*argv, "--reply-text", body]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    assert path.read_bytes() == original
    assert drain(root, registry, ChatSessionStore(root), sender) == 0
    assert len(list((store.root / "sessions" / session["session_id"] / "turns").glob("*.json"))) == 1
    # Both compact observation codecs must retain the persisted version. An
    # unknown renderer is not an unversioned result and cannot be replayed.
    _write(path, {**saved, "return_format_version": 37})
    corrupt = path.read_bytes()
    assert main([*argv, "--reply-text", body]) == 1
    assert "return format" in json.loads(capsys.readouterr().out)["error"]
    assert path.read_bytes() == corrupt
    assert tool.read(TOOL_NAME, {"view": "handoffs", "request_id": rid})["unknown"] is True


def test_unresolvable_return_transport_records_retry_without_fake_receipt(flow):
    root, registry, store, create = flow
    session, _, receipt = create(True)
    rid = receipt["request_id"]
    acknowledge(root, "research", "worker", rid, "adopt", "Checked")
    report(
        root,
        "research",
        "worker",
        rid,
        "conclusion",
        "Checked with the current evidence and found no gap.",
    )

    class InertTransport:
        """Neither attempt-aware nor callable: cannot deliver anything."""

    drain(root, registry, store, InertTransport())
    state = json.loads(
        (_root(root) / "replies" / rid / "conclusion.delivery.json").read_text()
    )
    assert state["status"] == "retry_pending"
    assert state["error"] == "return_transport_unavailable"
    assert "delivered_at" not in state and "message_id" not in state
    projected = reply_status(root, receipt)[0]
    assert projected["status"] == "retry_pending"
    assert projected["error"] == "return_transport_unavailable"


def test_attempt_only_transport_still_delivers_without_call_protocol(flow):
    root, registry, store, create = flow
    session, _, receipt = create(True)
    rid = receipt["request_id"]
    acknowledge(root, "research", "worker", rid, "adopt", "Checked")
    report(
        root,
        "research",
        "worker",
        rid,
        "conclusion",
        "Recorded the validation result for the existing plan.",
    )

    class Transport:
        """Attempt-aware only: the instance itself is not callable."""

        def __init__(self):
            self.calls = 0

        def send_with_attempt(self, route, session, turn, text, record_attempt):
            self.calls += 1
            return {"reply_verified": True, "idempotency_key": "sha256:provider-proof"}

    transport = Transport()
    drain(root, registry, store, transport)
    assert transport.calls == 1
    state = json.loads(
        (_root(root) / "replies" / rid / "conclusion.delivery.json").read_text()
    )
    assert state["status"] == "delivered"
    assert state["provider_receipt"] == "sha256:provider-proof"
    assert reply_status(root, receipt)[0]["status"] == "delivered"


def test_private_channel_completes_transcript_only_without_sender(flow):
    root, registry, store, create = flow
    session, turn, receipt = create()
    rid = receipt["request_id"]
    acknowledge(root, "research", "worker", rid, "adopt", "Private deliberation")
    report(
        root,
        "research",
        "worker",
        rid,
        "conclusion",
        "Completed the private check against the existing plan.",
    )

    def unexpected(*_):
        raise AssertionError("private channel must deliver without any transport")

    drain(root, registry, store, unexpected)
    state = json.loads(
        (_root(root) / "replies" / rid / "conclusion.delivery.json").read_text()
    )
    assert state["status"] == "delivered"
    returned = [
        row
        for row in store.messages(session["session_id"])
        if row.get("origin") == "manager_followup"
    ]
    assert len(returned) == 1 and returned[0]["turn_id"] == turn["turn_id"]
    assert reply_status(root, receipt)[0]["status"] == "delivered"


def test_payload_conflict_records_terminal_state_without_retry(flow):
    root, registry, store, create = flow
    session, turn, receipt = create(True)
    rid = receipt["request_id"]
    acknowledge(root, "research", "worker", rid, "adopt", "Checked")
    report(
        root,
        "research",
        "worker",
        rid,
        "conclusion",
        "Checked with the current evidence and found no gap.",
    )
    # Pre-seed the transcript with the same handoff message_id carrying a
    # different payload. A payload conflict is a data fault, not a transport
    # fault: drain must stop in the existing explicit_unverified status with
    # the typed error code — no new status word, so every existing reader
    # keeps its semantics — instead of folding the conflict into the
    # transport retry path.
    conflicting_mid = "handoff." + _hash([rid, "conclusion"])
    store.append_message(
        session["session_id"],
        role="agent",
        text="An earlier, different version of this conclusion.",
        turn_id=turn["turn_id"],
        origin="manager_followup",
        message_id=conflicting_mid,
    )
    deliveries = []

    def recording_transport(route, session, turn, text):
        deliveries.append(text)
        return {"reply_verified": True, "idempotency_key": "sha256:provider-proof"}

    drain(root, registry, store, recording_transport)
    state_path = _root(root) / "replies" / rid / "conclusion.delivery.json"
    state = json.loads(state_path.read_text())
    assert state["status"] == "explicit_unverified"
    assert state["error"] == "manager_return_payload_conflict"
    assert "delivered_at" not in state and "message_id" not in state
    assert "attempts" not in state and "retry_at" not in state
    assert deliveries == []
    # The recorded state is terminal: a second pass neither retries the
    # transport nor rewrites the record.
    drain(root, registry, store, recording_transport)
    assert json.loads(state_path.read_text()) == state
    assert deliveries == []
    projected = reply_status(root, receipt)[0]
    assert projected["status"] == "explicit_unverified"
    assert projected["error"] == "manager_return_payload_conflict"


def test_stored_empty_attachments_list_replays_without_delivery_conflict(flow):
    root, registry, store, create = flow
    session, turn, receipt = create()
    rid = receipt["request_id"]
    acknowledge(root, "research", "worker", rid, "adopt", "Private deliberation")
    report(
        root,
        "research",
        "worker",
        rid,
        "conclusion",
        "Completed the private check against the existing plan.",
    )

    def unexpected(*_):
        raise AssertionError("private channel must deliver without any transport")

    # First pass writes the transcript row (no ``attachments`` key) and the
    # delivered receipt.
    drain(root, registry, store, unexpected)
    messages_path = (
        store.root / "sessions" / session["session_id"] / "messages.jsonl"
    )
    rows = [
        json.loads(line)
        for line in messages_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    handoff_rows = [row for row in rows if row.get("message_id", "").startswith("handoff.")]
    assert len(handoff_rows) == 1 and "attachments" not in handoff_rows[0]
    # An externally written or migrated row can carry a literal empty
    # ``attachments`` list where the delivery payload has no key at all:
    # field normalization folds both onto the canonical empty list, so the
    # same-id replay still delivers instead of reporting a phantom payload
    # conflict (a bare ``.get()`` comparison would raise one here).
    for row in rows:
        if row.get("message_id", "").startswith("handoff."):
            row["attachments"] = []
    messages_path.write_text(
        "".join(json.dumps(row) + "\n" for row in rows),
        encoding="utf-8",
    )
    state_path = _root(root) / "replies" / rid / "conclusion.delivery.json"
    state_path.unlink()
    drain(root, registry, store, unexpected)
    state = json.loads(state_path.read_text())
    assert state["status"] == "delivered"
    stored = [
        row
        for row in store.messages(session["session_id"])
        if row.get("message_id", "").startswith("handoff.")
    ]
    assert len(stored) == 1 and stored[0]["attachments"] == []


def test_exact_loop_payload_conflict_sets_terminal_state_without_retry(tmp_path):
    from loopx.control_plane.projects.registry_codec import source_session_registry_transaction

    registry = tmp_path / ".loopx" / "registry.json"
    with source_session_registry_transaction(registry, operation="test_exact_return", create=lambda: {
        "profile_id": "source_session_v1",
        "goals": [{"id": "research", "repo": str(tmp_path), "status": "active",
                   "goal_instance_id": "ginst_" + "a" * 32,
                   "coordination": {"registered_agents": ["worker"]}}],
        "session_bindings": [], "session_receipts": [], "lifetime_receipts": [],
    }) as transaction:
        transaction.commit(transaction.payload_copy())
    store = ChatSessionStore(tmp_path)
    session = store.create_session(goal_id="loopx-manager", agent_id="codex", adapter_kind="codex_app_server",
                                   upstream_thread_id="fixture", channel_id="manager")
    turn, _ = store.create_turn(session["session_id"], client_turn_id="original",
                                message="Review the evidence.", origin="web")
    receipt = deliver(tmp_path, registry, session=session, turn=turn,
                      request={"goal_id": "research", "agent_id": "worker"})
    store.update_turn(session["session_id"], turn["turn_id"], status="completing",
                       response={"context_handoff_receipt": receipt})
    store.finalize_managed_turn_completion(session["session_id"], turn["turn_id"])
    rid = receipt["request_id"]
    acknowledge(tmp_path, "research", "worker", rid, "adopt", "Checked", registry=registry)
    report(tmp_path, "research", "worker", rid, "conclusion", "Checked the evidence.", registry=registry)
    mid = "handoff." + _hash([rid, "conclusion"])
    store.append_message(session["session_id"], role="agent", text="An earlier, different conclusion.",
                         turn_id=turn["turn_id"], origin="manager_followup", message_id=mid)
    deliveries = []
    assert drain(tmp_path, registry, store, lambda *args: deliveries.append(args)) == 1
    assert deliveries == []
    state_path = _root(tmp_path) / "replies" / rid / "conclusion.delivery.json"
    state = json.loads(state_path.read_text())
    assert state["status"] == "explicit_unverified"
    assert state["error"] == "manager_return_payload_conflict"
    assert state["goal_ref"] == receipt["goal_ref"]
    assert drain(tmp_path, registry, ChatSessionStore(tmp_path), None) == 0
    assert json.loads(state_path.read_text()) == state


def test_explicit_channel_return_completes_transcript_only_without_sender(flow):
    root, registry, store, create = flow
    session, turn, receipt = create()
    assert session["channel_id"] == "manager"
    rid = receipt["request_id"]
    acknowledge(root, "research", "worker", rid, "adopt", "Checked")
    report(
        root,
        "research",
        "worker",
        rid,
        "conclusion",
        "Completed the check against the existing plan.",
    )

    def unexpected(*_):
        raise AssertionError(
            "explicit private channel must complete without any transport"
        )

    drain(root, registry, store, unexpected)
    state = json.loads(
        (_root(root) / "replies" / rid / "conclusion.delivery.json").read_text()
    )
    assert state["status"] == "delivered"
    returned = [
        row
        for row in store.messages(session["session_id"])
        if row.get("origin") == "manager_followup"
    ]
    assert len(returned) == 1 and returned[0]["turn_id"] == turn["turn_id"]
    assert reply_status(root, receipt)[0]["status"] == "delivered"


def test_return_scan_cache_skips_unchanged_terminal_records_and_invalidates_on_change(flow, monkeypatch):
    from loopx.capabilities.manager_context import roundtrip

    root, registry, store, create = flow
    _, _, r1 = create()
    _, _, r2 = create()
    for rid in (r1["request_id"], r2["request_id"]):
        acknowledge(root, "research", "worker", rid, "adopt", "Checked")
        report(root, "research", "worker", rid, "conclusion", f"Conclusion for {rid[:8]}.")

    cache = roundtrip._TerminalReturnScanCache()
    assert drain(root, registry, store, None, scan_cache=cache) == 2

    scan_batches = []
    original_rpc = roundtrip.effect_runtime_result

    def spy_rpc(name, payload, *args, **kwargs):
        if name == "manager.return_delivery.transact" and payload.get("phase") == "scan":
            scan_batches.append([(row["request_id"], row["result_key"]) for row in payload["candidates"]])
        return original_rpc(name, payload, *args, **kwargs)

    monkeypatch.setattr(roundtrip, "effect_runtime_result", spy_rpc)

    # First scan with cache sees both terminal .delivery.json files once and caches them.
    assert drain(root, registry, store, None, scan_cache=cache) == 0
    assert len(scan_batches) == 1 and len(scan_batches[0]) == 2

    # Subsequent scan skips TS scan completely for unchanged terminal records.
    scan_batches.clear()
    assert drain(root, registry, store, None, scan_cache=cache) == 0
    assert scan_batches == []

    # Direct drain() without scan_cache retains default-off full-scan parity.
    assert drain(root, registry, store, None) == 0
    assert len(scan_batches) == 1 and len(scan_batches[0]) == 2

    # Modifying r1's delivery file invalidates only r1 while leaving r2 cached.
    deliv1 = _root(root) / "replies" / r1["request_id"] / "conclusion.delivery.json"
    saved1 = json.loads(deliv1.read_text())
    deliv1.write_text(json.dumps({**saved1, "touched": True}))
    scan_batches.clear()
    assert drain(root, registry, store, None, scan_cache=cache) == 0
    assert scan_batches == [[(r1["request_id"], "conclusion")]]

    # Re-warmed r1 is cached again; unlinking r1 invalidates only r1 immediately.
    scan_batches.clear()
    assert drain(root, registry, store, None, scan_cache=cache) == 0
    assert scan_batches == []
    deliv1.unlink()
    assert drain(root, registry, store, None, scan_cache=cache) == 1
    assert scan_batches == [[(r1["request_id"], "conclusion")]]


def test_return_scan_gates_predecessor_blocked_followups_without_locking_or_caching(flow, monkeypatch):
    from loopx.capabilities.manager_context import roundtrip

    root, registry, store, create = flow
    _, _, receipt = create(external=True)
    rid = receipt["request_id"]
    acknowledge(root, "research", "worker", rid, "adopt", "Checked")
    report(root, "research", "worker", rid, "conclusion", "Initial external conclusion.")
    report(root, "research", "worker", rid, "conclusion", "Follow-up update.", update_id="u1")

    t0 = datetime(2026, 11, 20, 2, 0, 0, tzinfo=timezone.utc)
    cache = roundtrip._TerminalReturnScanCache()

    deliver_calls = []
    rpc_phases = []
    orig_deliver = roundtrip._deliver_return
    orig_rpc = roundtrip.effect_runtime_result

    def spy_deliver(*args, **kwargs):
        deliver_calls.append(args[1].name)
        return orig_deliver(*args, **kwargs)

    def spy_rpc(name, payload, *args, **kwargs):
        if name == "manager.return_delivery.transact":
            rpc_phases.append((payload.get("phase"), payload.get("result_key")))
        return orig_rpc(name, payload, *args, **kwargs)

    monkeypatch.setattr(roundtrip, "_deliver_return", spy_deliver)
    monkeypatch.setattr(roundtrip, "effect_runtime_result", spy_rpc)

    # Tick 1: conclusion fails without sender -> retry_pending; follow-up is gated before _deliver_return.
    assert drain(root, registry, store, None, now=t0, scan_cache=cache) == 1
    assert deliver_calls == ["conclusion.json"]

    # Tick 2 during retry backoff: neither entry invokes _deliver_return or "prepare" RPC.
    deliver_calls.clear()
    rpc_phases.clear()
    assert drain(root, registry, store, None, now=t0 + timedelta(seconds=2), scan_cache=cache) == 0
    assert deliver_calls == []
    assert rpc_phases == [("scan", None)]

    # Tick 3 once backoff elapses: conclusion delivers; Tick 4 delivers follow-up; then both cache as terminal.
    def sender(*_):
        return {"reply_verified": True, "idempotency_key": "sha256:followup-proof"}
    t2 = t0 + timedelta(seconds=15)
    assert drain(root, registry, store, sender, now=t2, scan_cache=cache) == 1
    assert drain(root, registry, store, sender, now=t2, scan_cache=cache) == 1
    assert drain(root, registry, store, sender, now=t2, scan_cache=cache) == 0
    rpc_phases.clear()
    assert drain(root, registry, store, sender, now=t2, scan_cache=cache) == 0
    assert rpc_phases == []


def test_visible_manager_tail_skips_history_until_messages_or_active_turn_change(
    private_snapshot, frozen_private_reply, monkeypatch,
):
    store, external, *_ = frozen_private_reply
    owner = store.create_session(goal_id="loopx-manager", channel_id="manager", agent_id="codex",
                                 adapter_kind="codex_app_server", upstream_thread_id="test-owner")
    sid = owner["session_id"]
    tail = {"session_id": sid, "message_order": "tail", "message_limit": "30"}
    empty = private_snapshot(**tail)
    store.append_message(sid, role="user", text="Another client")
    known = {"X-LoopX-If-Manager-Tail": empty["manager_tail"]}
    first = private_snapshot(**tail, headers=known)
    assert first["messages"][-1]["text"] == "Another client"
    known = {"X-LoopX-If-Manager-Tail": first["manager_tail"]}
    with monkeypatch.context() as patch:
        def reject_read(*args, **kwargs):
            raise AssertionError("unchanged tail must not materialize any messages")
        patch.setattr(store, "session_snapshot", reject_read)
        assert private_snapshot(**tail, headers=known) == {
            "ok": True, "session_id": sid, "unchanged_manager_tail": first["manager_tail"],
        }
    assert "manager_tail" not in private_snapshot(session_id=external["session_id"], message_order="tail",
                                                  message_limit="30")
    assert "manager_tail" not in private_snapshot(session_id=sid, headers=known, message_limit="30")
    assert private_snapshot(**tail, headers={"X-LoopX-If-Manager-Tail": "bad"})["messages"] == first["messages"]
    # The transcript file can remain untouched when a turn starts.
    turn, _ = store.create_turn(sid, client_turn_id="external-start", message="Check")
    running = private_snapshot(**tail, headers=known)
    assert running["active_turn"]["turn_id"] == turn["turn_id"]
    assert "unchanged_manager_tail" not in running
    store.release_active_turn(sid, turn["turn_id"])
    settled = private_snapshot(**tail, headers={"X-LoopX-If-Manager-Tail": running["manager_tail"]})
    assert settled["active_turn"] is None
    assert settled["manager_tail"] != running["manager_tail"]


def test_public_delivery_read_is_bounded_and_does_not_follow_redirects(monkeypatch):
    from loopx.capabilities.issue_fix.github_public import read_public_repository_delivery

    calls = []

    class Connection:
        status = 302

        def __init__(self, host, timeout):
            assert host == "api.github.com" and timeout == 5

        def request(self, method, path, headers):
            assert method == "GET" and set(headers) == {"User-Agent"}
            calls.append(path)

        def getresponse(self):
            return self

        def read(self, limit):
            assert self.status == 200 and limit == 2**20 + 1
            return b'{"html_url":"url","sha":"head"}'.ljust(limit, b" ")

        def close(self):
            calls.append("closed")

    monkeypatch.setattr("http.client.HTTPSConnection", Connection)
    for lookup in [{"repository": "example/.."}, {"repository": "example/widget", "pr": True}]:
        assert read_public_repository_delivery(lookup) is None
    assert not calls
    for status in (302, 200):
        Connection.status = status
        assert read_public_repository_delivery({"repository": "example/widget"}) is None
    assert calls == ["/repos/example/widget/commits/main", "closed"] * 2


def test_repository_submission_survives_local_results_until_public_head_readback(flow, monkeypatch, capsys):
    from loopx.capabilities.manager_context.inspection import ManagerInspection, TOOL_NAME
    from loopx.cli import main

    root, registry, store, create = flow
    repo, head = "example/widget", "a" * 40
    brief = {"schema_version": "collaboration_brief_v0", "purpose": "Fix the build",
             "context": "Authorized public change", "constraints": [], "inputs": [],
             "acceptance": ["Deliver the tested fix for review"], "return_requirement": "Show change and tests",
             "repository_delivery": repo}
    session, _, receipt = create(project=True, brief=brief)
    rid = receipt["request_id"]
    acknowledge(root, "research", "worker", rid, "adopt", "Implement the change")
    tool = ManagerInspection(context={"goals": [{"goal_id": "research"}]}, registry_path=registry,
                             runtime_root=root, owner_scope=True, channel_id=session["channel_id"],
                             scope_valid=lambda: True, record=lambda _: None)

    def handoff():
        page = tool.read(TOOL_NAME, {"view": "handoffs", "request_id": rid})
        row, = page["rows"]
        return row

    calls = []
    url = f"https://github.com/{repo}/pull/42"

    class PublicGitHub:
        def __init__(self, host, timeout):
            assert host == "api.github.com" and timeout <= 5

        def request(self, method, path, headers):
            assert (method, path) == ("GET", "/repos/example/widget/pulls/42")
            assert set(headers) == {"User-Agent"}
            calls.append(path)

        def getresponse(self):
            return self

        status = 200

        def read(self, limit):
            return json.dumps({"html_url": url, "number": 42, "head": {"sha": head},
                               "base": {"ref": "main"}, "state": "open", "merged": False, "draft": False}).encode()

        def close(self):
            pass

    monkeypatch.setattr("http.client.HTTPSConnection", PublicGitHub)
    args = (root, "research", "worker", rid, "conclusion", "Local checks passed.")
    work = {"summary": "Check runtime", "resume_when": "After upgrade"}
    for options in ({"remaining_work": work}, {"update_id": "local"}):
        pending = report(*args, **options)
        assert pending["repository_verified"] is None and "PR" in pending["remaining_work"]["summary"]
        assert report(*args, **options) == pending
        assert drain(root, registry, store, None) == 1
        row = handoff()
        assert row["inbox_state"] == "awaiting_conclusion"
        assert "PR" in row["remaining_work"]["summary"]
        assert row["agenda"]["remaining_work"] == row["remaining_work"]
        if not options.get("update_id"):
            assert "Check runtime" in row["remaining_work"]["summary"]
    assert not calls
    argv = ["--registry", str(registry), "--runtime-root", str(root), "--format", "json",
            "manager-inbox", "report", "--goal-id", "research", "--agent-id", "worker",
            "--request-id", rid, "--reply-text", "Submitted for review.", "--update-id", "submitted",
            "--repository-delivery", json.dumps({"repository": repo, "pr": 42, "head": head})]
    for _ in range(2):
        assert main(argv) == 0
        submitted = json.loads(capsys.readouterr().out)
        assert submitted["ok"] and submitted["repository_verified"] == "review"
        assert submitted["remaining_work"] is None
    assert drain(root, registry, store, None) == 1
    assert drain(root, registry, store, None) == 0
    assert handoff()["inbox_state"] == "settled"
    assert len(calls) == 1
    replies = [m["text"] for m in store.messages(session["session_id"]) if m.get("origin") == "manager_followup"]
    assert len(replies) == 3 and url in replies[-1] and head in replies[-1] and "待评审" in replies[-1]
