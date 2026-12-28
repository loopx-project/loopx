"""Public synthetic provider/native Core journeys, never private credentials."""
from contextlib import closing
import json
import time
import http.client
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from io import BytesIO
from types import SimpleNamespace

import pytest
from test_chat_ordinary_project import make_ordinary_project, ordinary, serving_chat  # noqa: F401
from test_antigravity_steward_adapter import language_server  # noqa: F401

from loopx.capabilities.native_chat.conversation_bindings import ChatConversationBindings
from loopx.capabilities.native_chat.external_conversations import ChatExternalConversations
from loopx.extensions.lark.conversation_identity import identity_ref, lark_private_source, observe_lark_conversation_identity
from loopx.extensions.lark.private_conversations import LarkPrivateConversations
from loopx.extensions.lark.private_delivery_discovery import PrivateDeliveryDiscovery
from tests.control_plane.canonical_authority_fixture import managed_module_sqlite_runtime


@pytest.fixture(scope="module", autouse=True)
def _module_sqlite_runtime(tmp_path_factory):
    """Share one disposable SQLite-enabled Effect runtime across this module."""
    with managed_module_sqlite_runtime(tmp_path_factory, "lark-private-conversations-runtime"):
        yield





# Preserved fault/integration counterexamples for Lark Private Conversations.
# Core caller-visible contracts (VT-LARK-PRIV-01..05) are hosted in the private
# L2 `loopx-core-deep` pack (`loopx-project/loopx-verify-trees`), pinned in
# `tests/verify_tree/external_pack_bindings.json`.


@pytest.fixture
def fast_ordinary(tmp_path, monkeypatch):
    """Keep the native project and its authority checks without an idle HTTP server."""
    store, runtime, contexts, capture, fake, workspace = make_ordinary_project(tmp_path, monkeypatch)
    with closing(runtime):
        yield store, runtime, contexts, None, capture, fake, workspace


@pytest.mark.parametrize("change", ["revoked"])
def test_private_steward_admission_rechecks_same_owner_executor_publication(tmp_path, monkeypatch, change):
    from test_native_steward_private import finish, steward
    from loopx.chat import ingress
    from loopx.capabilities.native_chat import conversation_bindings
    from loopx.file_lock import exclusive_file_lock

    fixture = steward.__wrapped__(tmp_path)
    store, runtime, provider, transport, binding, capture, _ = next(fixture)
    with closing(fixture):
        def source_reads(message_id):
            return sum("+messages-mget" in args and message_id in args for args in provider.calls)

        original_event = provider.event("steward-app", "original-before-adoption", "Read the original conversation")
        assert transport.admit("steward-app", original_event)["status"] == "durably_accepted"
        assert source_reads(original_event["message_id"]) == 1
        original_ref = identity_ref(binding["provider_ref"], original_event["message_id"])
        original = transport.core.read_request(original_ref)
        assert finish(runtime, original)["status"] == "completed"
        original_path = transport.root / f"{original_ref}.json"
        assert transport.reconcile_request(original_path) == 1
        original_delivery = original_path.read_bytes()
        sid = original["session_id"]

        bindings = transport.bindings
        bindings.select_app_steward(binding["binding_id"], expected_revision=bindings.read()["revision"])
        adopted = bindings.read()
        stale = {**adopted, "bindings": [
            {**row, "executor_endpoint_id": "antigravity"} if row["binding_id"] == binding["binding_id"] else row
            for row in adopted["bindings"]]}
        bindings.path.write_text(json.dumps(stale))
        published = {**adopted, "revision": adopted["revision"] + 1}
        if change == "scope":
            published["bindings"] = [
                {**row, "goal_scope": "selected"} if row["binding_id"] == binding["binding_id"] else row
                for row in adopted["bindings"]]
        if change == "revoked":
            published = {**published, "app_steward_binding_id": None, "bindings": [
                row for row in adopted["bindings"] if row["binding_id"] != binding["binding_id"]]}
        observed_endpoints = []
        pending_event = provider.event("steward-app", "original-during-adoption", "Continue in this conversation")
        pending_id = pending_event["message_id"]
        pending_source = dict(provider.messages[pending_id])

        def publish_at_scope_fence(path, **kwargs):
            if path == bindings.path and kwargs.get("operation") == "configure_bound_delivery_scope":
                previous = next(row for row in bindings.read()["bindings"] if row["binding_id"] == binding["binding_id"])
                observed_endpoints.append(previous["executor_endpoint_id"])
                if len(observed_endpoints) == 1:
                    bindings.path.write_text(json.dumps(published))
                    if change == "source_unavailable":
                        provider.messages.pop(pending_id)
                    elif change == "source_changed":
                        provider.messages[pending_id]["content"] = "Edited after the first provider read"
                elif change == "second_publication":
                    bindings.path.write_text(json.dumps({**stale, "revision": adopted["revision"] + 2}))
                elif change == "closed":
                    assert runtime.close_session(sid)
            return exclusive_file_lock(path, **kwargs)

        monkeypatch.setattr(ingress, "exclusive_file_lock", publish_at_scope_fence)
        monkeypatch.setattr(conversation_bindings, "exclusive_file_lock", publish_at_scope_fence)
        pending_ref = identity_ref(binding["provider_ref"], pending_id)
        pending_path = transport.root / f"{pending_ref}.json"
        calls_before = capture.read_bytes()
        writes_before = list(provider.writes)
        admission = transport.admit("steward-app", pending_event)
        request = transport.core.read_request(pending_ref)
        if change == "source_unavailable":
            assert admission["status"] == "source_verification_failed"
            assert request["status"] == "prepared" and request["session_id"] == sid and request["turn_id"] is None
            assert json.loads(pending_path.read_text())["status"] == "captured"
            assert source_reads(pending_id) == 2 and observed_endpoints == ["antigravity"]
            assert not store.turn_for_client(sid, f"external-{pending_ref}")
            assert capture.read_bytes() == calls_before and provider.writes == writes_before
            provider.messages[pending_id] = pending_source
            transport.reconcile_request(pending_path)
            request = transport.core.read_request(pending_ref)
        if change not in {"executor", "source_unavailable"}:
            assert admission["status"] == "command_rejected"
            assert request["status"] == "rejected" and request["turn_id"] is None
            assert not store.turn_for_client(sid, f"external-{pending_ref}")
            assert capture.read_bytes() == calls_before and provider.writes == writes_before
            if change == "source_changed":
                assert source_reads(pending_id) == 2
            assert observed_endpoints == (["antigravity", "codex"] if change in {"second_publication", "closed"} else ["antigravity"])
            if change == "closed":
                assert request["session_id"] == sid and "response_code" not in request
        else:
            if change == "executor":
                assert admission["status"] == "durably_accepted"
                assert source_reads(pending_id) == 2
            assert observed_endpoints == ["antigravity", "codex"]
            assert request["status"] == "accepted" and request["session_id"] == sid
            assert request["binding_id"] == binding["binding_id"] and request["source"] == original["source"]
            assert finish(runtime, request)["status"] == "completed"
            if json.loads(pending_path.read_text())["status"] != "delivered":
                assert transport.reconcile_request(pending_path) == 1
            delivered = json.loads(pending_path.read_text())
            assert delivered["status"] == "delivered" and delivered["deliveries"]["terminal"]["verified"]
            assert delivered["event"]["message_id"] == pending_event["message_id"]
            assert store.turn_for_client(sid, f"external-{pending_ref}")["turn_id"] == request["turn_id"]
            writes_after = list(provider.writes)
            assert transport.reconcile_request(pending_path) == 0 and provider.writes == writes_after
            assert sum(json.loads(line)["method"] == "turn/start" for line in capture.read_text().splitlines()) == 2
        assert [row["session_id"] for row in store.list_sessions()] == [sid]
        assert original_path.read_bytes() == original_delivery


def test_historical_context_is_explicitly_bounded_and_never_decodes_unread_attachments():
    rows = [{"message_id": f"m-{i}", "created_at": f"2026-01-01T00:00:{i:02}+00:00",
        "role": "agent", "text": f"Complete original answer {i}"} for i in range(14)]
    rows[-1]["attachments"] = [{"data_url": "unread-image-bytes"}]
    def messages(sid):
        assert sid == "original-session"
        return rows
    reader = SimpleNamespace(controller=SimpleNamespace(store=SimpleNamespace(messages=messages)),
        read_request=lambda _: {"source_created_at": "2026-01-01T00:00:30+00:00"})
    view = ChatExternalConversations.history_answer_context(reader, {"session_id": "original-session"}, {"request_ref": "original"})
    assert view["earlier_messages_omitted"] and view["available_core_messages"] == 14
    assert len(view["messages"]) == 12 and view["messages"][-1]["text"] == rows[-1]["text"]
    assert view["messages"][-1]["attachments_unread"] and "unread-image-bytes" not in json.dumps(view)
    rows[-1]["text"] = "界" * 25_000
    view = ChatExternalConversations.history_answer_context(reader, {"session_id": "original-session"}, {"request_ref": "original"})
    assert view["messages"] == [] and "unavailable_reason" in view
    rows[-1]["created_at"] = "2026-01-01T00:00:13"
    with pytest.raises(ValueError, match="history time"):
        ChatExternalConversations.history_answer_context(reader, {"session_id": "original-session"}, {"request_ref": "original"})


@pytest.mark.parametrize("fault", ["stop"])
def test_original_worker_continues_proven_unstarted_argon_quota_on_codex(tmp_path, language_server, monkeypatch, fault):  # noqa: F811
    from copy import deepcopy
    from datetime import timedelta
    from pathlib import Path
    from test_native_steward_private import steward
    from test_chat_manager_model_adoption import configure
    from loopx.chat.manager import manager_executor_allocation
    import loopx.chat.manager as manager_module
    import loopx.chat.runtime as runtime_module
    from loopx.capabilities.native_chat import external_conversations, antigravity_adapter

    monkeypatch.setenv("LOOPX_MANAGER_MODEL", "gemini-4-argon-high")
    monkeypatch.setenv("LOOPX_MANAGER_REASONING_EFFORT", "high")
    fixture = steward.__wrapped__(tmp_path)
    store, runtime, provider, transport, binding, capture, _ = next(fixture)
    try:
        binding = transport.bindings.configure(transport_ref="steward-app", project_ref=binding["project_ref"],
            executor_endpoint_id="antigravity", context_kind="steward")
        language_server.update(quota_error_indices=[0], quota_fraction=0)
        event = provider.event("steward-app", "quota-before-execution", "Explain this change")
        transport.admit("steward-app", event)
        ref = identity_ref(binding["provider_ref"], event["message_id"])
        original = transport.core.read_request(ref)
        failed = runtime.wait_for_turn(session_id=original["session_id"], turn_id=original["turn_id"], timeout_sec=15)
        assert failed["status"] == "failed" and failed["error_code"] == "antigravity_step_error"
        original_bytes = store._turn_path(original["session_id"], original["turn_id"]).read_bytes()
        original_events = store.events_after(original["session_id"], original["turn_id"], None)
        path = transport.root / f"{ref}.json"
        transport.reconcile_request(path)  # Preserve original failure delivery.
        configure(runtime.coordination_runtime_root, model="gemini-4-argon-high", effort="high",
            endpoint="antigravity", policy="flexible")
        capabilities = [{"agent_id": name, "available": True, "adapter_kind": kind} for name, kind in
            [("antigravity", "antigravity_ls"), ("codex", "codex_app_server")]]
        monkeypatch.setattr(runtime, "capabilities", lambda: capabilities)
        allocation = manager_executor_allocation(runtime, environ={}, endpoint_capabilities=[
            {**item, "available": item["agent_id"] == "codex"} for item in capabilities])
        fake = Path(runtime.codex_bin)
        fake.write_text(fake.read_text().replace('result = {"thread": {"id": "durable-thread"}}',
            'result = {"thread": {"id": "durable-thread"}, "model": "gpt-6.1-sol"}'))
        def route(*_):
            return None if fault == "no-capacity" else {"allocation": allocation,
                "blocked_primary": None, "observed_at": time.time()}
        monkeypatch.setattr(manager_module, "manager_session_quota_route", route)
        monkeypatch.setattr(runtime_module, "manager_session_quota_route", route)
        class Ahead(datetime):
            @classmethod
            def now(cls, tz=None):
                return super().now(tz) + timedelta(seconds=65)
        monkeypatch.setattr(external_conversations, "datetime", Ahead)
        update_session = store.update_session
        transitions = []
        def checked_update(session_id, **changes):
            if changes.get("quota_recovery"):
                before = store.load_session(session_id)
                without_proof = {key: value for key, value in changes.items() if key != "quota_recovery"}
                with pytest.raises(ValueError, match="executor transition"):
                    update_session(session_id, **without_proof)
                assert store.load_session(session_id) == before
                transitions.append(session_id)
            return update_session(session_id, **changes)
        monkeypatch.setattr(store, "update_session", checked_update)
        if fault in {None, "later-source-after-discovery"}:
            source_controls = transport.core.source_controls
            scans = []
            def counted_controls():
                scans.append(True)
                return source_controls()
            monkeypatch.setattr(transport.core, "source_controls", counted_controls)
            discovery = transport.core.context_recovery_observer()
            assert discovery(ref) and discovery(ref)
            assert len(scans) == 1  # One complete source-control view per discovery pass.
        if fault in {"stop-after-discovery", "source-changed-after-discovery"}:
            assert path in transport.pending_delivery_paths()
        if fault in {"stop", "stop-after-discovery"}:
            store.append_event(original["session_id"], original["turn_id"], kind="turn.interrupt_requested", payload={})
            original_events = store.events_after(original["session_id"], original["turn_id"], None)
        elif fault in {"source-changed", "source-changed-after-discovery"}:
            provider.messages[event["message_id"]]["content"] = "Changed original input"
        elif fault in {"later-source", "later-source-after-discovery"}:
            transport.admit("steward-app", provider.event("steward-app", "source-correction", "/status"))
            # A later ordinary source is observed without creating model work.
            later = deepcopy(original)
            later.update(request_ref="e" * 24, created_at=(datetime.now().astimezone() + timedelta(seconds=1)).isoformat())
            from loopx.chat.store import _atomic_write_json
            _atomic_write_json(transport.core.root / f"{later['request_ref']}.json", later)
            if fault == "later-source-after-discovery":
                before_discovery = len(scans)
                assert discovery(ref)  # Retained hint, never permission to dispatch.
                assert len(scans) == before_discovery
                transport.core.context_recovery_observer()(ref)
                assert len(scans) == before_discovery + 1  # A new pass observes the new source input.
        elif fault == "native-tool":
            post = antigravity_adapter._rpc_post
            def with_tool(*args, **kwargs):
                result = post(*args, **kwargs)
                if args[2] == "GetCascadeTrajectorySteps":
                    result["steps"][0]["runCommand"] = {"commandLine": "unknown effects"}
                return result
            monkeypatch.setattr(antigravity_adapter, "_rpc_post", with_tool)
        transport.reconcile_request(path)
        recovered = transport.core.read_request(ref)
        assert store._turn_path(original["session_id"], original["turn_id"]).read_bytes() == original_bytes
        assert store.events_after(original["session_id"], original["turn_id"], None) == original_events
        if fault:
            assert recovered["turn_id"] == original["turn_id"]
            assert not recovered.get("context_recovery")
        else:
            assert recovered["context_recovery"]["quota_executor"] == "codex"
            done = runtime.wait_for_turn(session_id=recovered["session_id"], turn_id=recovered["turn_id"], timeout_sec=15)
            assert done["status"] == "completed", done
            transport.reconcile_request(path)
            assert transport.core.read_request(ref)["delivery_verified"]
            session = store.load_session(recovered["session_id"])
            assert session["agent_id"] == "codex" and session["agent_model_id"] == "gpt-6.1-sol"
            assert transitions == [session["session_id"]]
            after = capture.read_bytes()
            transport.reconcile_request(path)
            assert capture.read_bytes() == after  # Original worker reentry cannot dispatch twice.
        assert language_server["sent_count"] == 1  # The quota-failed Argon business is never sent again.
    finally:
        runtime.close()
        fixture.close()


class Provider:
    def __init__(self):
        self.messages = {}
        self.calls = []
        self.writes = []
        self.topic_writes = []
        self.delivery_ids = {}
        self.lose_next_reply = False
        self.verify_replies = True
        self.reactions = {}
        self.reaction_creates = []
        self.fail_reaction_create = False
        self.fail_reaction_delete = False
        self.owner_ready = True
        self.bot_ready = True
        self.profile_apps = {profile: f"cli_{profile.replace('-', '_')}"
                             for profile in ["notes-app", "steward-app"]}

    def event(self, profile, name, text, kind="text"):
        event = {"schema_version": "lark_event_inbox_event_v0", "event_id": f"event_{name}",
            "message_id": f"om_{name}", "chat_id": f"oc_{profile.replace('-', '_')}", "chat_type": "p2p",
            "sender_type": "user", "sender_id": f"ou_{profile.replace('-', '_')}", "message_type": kind,
            "content": text}
        self.messages[event["message_id"]] = {"message_id": event["message_id"], "chat_id": event["chat_id"],
            "sender": {"id": event["sender_id"], "sender_type": "user"}, "msg_type": kind, "content": text,
            "create_time": str(int(time.time() * 1000))}
        return event

    def topic(self, name, text, *, root=None, chat="oc_community", sender="ou_member", addressed=True):
        event = self.event("notes-app", name, text)
        event.update(chat_id=chat, chat_type="group", sender_id=sender)
        if root:
            event.update(root_id=root, parent_id=root, thread_id=f"omt_{root}")
        self.messages[event["message_id"]].update(chat_id=chat,
            sender={"id": sender, "sender_type": "user"},
            **{key: event[key] for key in ["root_id", "parent_id", "thread_id"] if key in event})
        if not root and addressed:
            self.messages[event["message_id"]]["mentions"] = [{"name": "notes-app", "id": {"open_id": "ou_notes_app_bot"}}]
        return event

    def __call__(self, args, cwd=None, timeout=None):
        self.calls.append(list(args))
        if args[1:] == ["profile", "list"]:
            return {"returncode": 0, "stdout": json.dumps([
                {"name": profile, "appId": app_id}
                for profile, app_id in self.profile_apps.items()]), "stderr": ""}
        profile = args[args.index("--profile") + 1]
        if "auth" in args:
            data = {"ok": True, "appId": self.profile_apps[profile], "identities": {
                "bot": {"available": self.bot_ready, "verified": self.bot_ready, "appName": profile,
                        "openId": f"ou_{profile.replace('-', '_')}_bot"},
                "user": {"available": self.owner_ready, "verified": self.owner_ready, "openId": f"ou_{profile.replace('-', '_')}"}}}
        elif "+chat-list" in args:
            data = {"ok": True, "data": {"chats": [{"chat_id": chat, "name": title}
                for chat, title in [("oc_community", "Community trial"), ("oc_second", "Second trial")]]}}
        elif "+chat-messages-list" in args:
            # Exercise the existing ingress owner against actual synthetic
            # history, including its time windows and continuation tokens.
            chat = args[args.index("--chat-id") + 1]
            if chat != f"oc_{profile.replace('-', '_')}":
                raise ValueError("synthetic private history belongs to another profile")
            start = args[args.index("--start") + 1] if "--start" in args else None
            end = args[args.index("--end") + 1]
            order = args[args.index("--order") + 1]
            if order not in {"asc", "desc"}:
                raise ValueError("unsupported synthetic history order")
            lower = datetime.fromisoformat(start).timestamp() * 1000 if start else float("-inf")
            upper = datetime.fromisoformat(end).timestamp() * 1000
            query = [profile, chat, start, end, order]
            offset = 0
            if "--page-token" in args:
                cursor = json.loads(args[args.index("--page-token") + 1])
                if (not isinstance(cursor, list) or len(cursor) != 6 or cursor[:5] != query
                        or type(cursor[5]) is not int or cursor[5] < 0):
                    raise ValueError("synthetic history cursor does not match its source window")
                offset = cursor[5]
            size = int(args[args.index("--page-size") + 1])
            if not 1 <= size <= 50:
                raise ValueError("invalid synthetic history page size")
            rows = [dict(row) for row in tuple(self.messages.values())
                    if row["chat_id"] == chat and lower <= int(row["create_time"]) <= upper]
            rows.sort(key=lambda row: (int(row["create_time"]), row["message_id"]), reverse=order == "desc")
            page = rows[offset:offset + size]
            more = offset + size < len(rows)
            data = {"ok": True, "identity": "bot", "data": {"messages": page, "has_more": more,
                "page_token": json.dumps([*query, offset + size]) if more else None}}
        elif "api" in args and "GET" in args:
            path = args[args.index("GET") + 1]
            assert path.startswith("/open-apis/im/v1/messages/")
            ids = (json.loads(args[args.index("--params") + 1])["message_ids"]
                   if path.endswith("/mget") else [path.rsplit("/", 1)[-1]])
            messages = [dict(self.messages[ref]) for ref in ids]
            for message in messages:
                if message.get("msg_type") == "text" and "content" in message and "body" not in message:
                    message["body"] = {"content": json.dumps({"text": message.pop("content")})}
            data = {"code": 0, "data": {"items": messages}}
        elif "+messages-mget" in args:
            refs = args[args.index("--message-ids") + 1].split(",")
            messages = [self.messages[ref] if self.verify_replies or not ref.startswith("om_out_") else
                {**self.messages[ref], "body": {"content": json.dumps({"text": "not yet visible"})}} for ref in refs]
            data = {"ok": True, "data": {"items": messages}}
        elif "+messages-edit" in args:
            ref = args[args.index("--message-id") + 1]
            content = args[args.index("--content") + 1]
            assert self.messages[ref]["sender"]["id"] == self.profile_apps[profile]
            if "--dry-run" in args:
                data = {"ok": True, "api": [{"body": {"content": content, "msg_type": "post"}}]}
            else:
                self.messages[ref]["body"] = {"content": content}
                data = {"ok": True}
        elif "+messages-send" in args or "+messages-reply" in args:
            kind = "post" if "--content" in args else "text"
            content = args[args.index("--content") + 1] if kind == "post" else json.dumps({"text": args[args.index("--text") + 1]})
            text = json.loads(content)["zh_cn"]["content"][0][0]["text"] if kind == "post" else json.loads(content)["text"]
            if "--dry-run" in args:
                data = {"ok": True, "api": [{"body": {"content": content, "msg_type": kind}}]}
            else:
                delivery_id = (profile, args[args.index("--idempotency-key") + 1])
                if delivery_id in self.delivery_ids:
                    return {"returncode": 0, "stdout": json.dumps({"ok": True,
                        "data": {"message_id": self.delivery_ids[delivery_id]}}), "stderr": ""}
                ref = f"om_out_{len(self.writes)}"
                self.delivery_ids[delivery_id] = ref
                self.writes.append((profile, text))
                target = self.messages[args[args.index("--message-id") + 1]] if "+messages-reply" in args else None
                self.messages[ref] = {"message_id": ref, "msg_type": kind, "body": {"content": content},
                    "chat_id": target["chat_id"] if target else args[args.index("--chat-id") + 1],
                    "sender": {"id": self.profile_apps[profile], "sender_type": "app"},
                    "create_time": str(int(time.time() * 1000))}
                if target:
                    assert "--reply-in-thread" in args
                    root = target.get("root_id") or target["message_id"]
                    self.messages[ref].update(root_id=root, parent_id=target["message_id"], thread_id=f"omt_{root}")
                    self.topic_writes.append((target["chat_id"], root, text))
                if self.lose_next_reply:
                    self.lose_next_reply = False
                    raise OSError("synthetic lost provider response after write")
                data = {"ok": True, "data": {"message_id": ref}}
        elif "reactions" in args:
            ref = args[args.index("--message-id") + 1]
            if "create" in args:
                if self.fail_reaction_create:
                    return {"returncode": 1, "stdout": '{"ok":false}'}
                emoji = json.loads(args[args.index("--data") + 1])["reaction_type"]["emoji_type"]
                reaction = f"reaction_{len(self.reaction_creates)}"
                self.reaction_creates.append((profile, ref, emoji))
                self.reactions[reaction] = (profile, ref, emoji)
                data = {"ok": True, "data": {"reaction_id": reaction}}
            elif "delete" in args:
                if self.fail_reaction_delete:
                    return {"returncode": 1, "stdout": '{"ok":false}'}
                reaction = args[args.index("--reaction-id") + 1]
                assert self.reactions[reaction][:2] == (profile, ref)
                self.reactions.pop(reaction)
                data = {"ok": True}
            else:
                data = {"ok": True, "data": {"items": [{"reaction_id": key} for key, row in self.reactions.items()
                                                        if row[:2] == (profile, ref)], "has_more": False}}
        else:
            pytest.fail(f"unnecessary provider operation: {args[2:5]}")
        return {"returncode": 0, "stdout": json.dumps(data), "stderr": ""}


def connect(fixture):
    store, runtime, contexts, _, _, _, _ = fixture
    provider = Provider()
    bindings = ChatConversationBindings(root=store.root, project_contexts=contexts,
        observe=lambda profile: observe_lark_conversation_identity(profile=profile, runner=provider, cli_bin="lark-cli"),
        observe_group=lambda profile: observe_lark_conversation_identity(profile=profile, runner=provider, cli_bin="lark-cli", audience="group"))
    contexts.conversation_bindings = bindings
    for profile in ["notes-app", "steward-app"]:
        bindings.configure(transport_ref=profile, project_ref=contexts.available()[0]["project_ref"], executor_endpoint_id="codex")
    return store, runtime, provider, LarkPrivateConversations(controller=runtime, runtime_root=store.root.parent,
                                                             runner=provider, cli_bin="lark-cli")


@pytest.fixture
def source_https(monkeypatch):
    from loopx.extensions import public_source_reader

    requests, resolutions = [], []

    def resolve(host):
        resolutions.append(host)
        return ["8.8.8.8"]

    def serve(response_for):
        class Socket:
            def settimeout(self, value):
                pass

            def makefile(self, *args):
                return BytesIO(self.wire_response)

        class Connection:
            def __init__(self, host, address, timeout):
                self.host = host
                self.sock = Socket()

            def request(self, method, path, *, headers):
                assert method == "GET"
                assert set(headers) == {"Accept-Encoding", "User-Agent"}
                url = f"https://{self.host}{path}"
                requests.append(url)
                redirect, mime, body = response_for(url)
                if redirect:
                    self.sock.wire_response = f"HTTP/1.1 302 Found\r\nLocation: {redirect}\r\nContent-Length: 0\r\n\r\n".encode()
                else:
                    headers = f"HTTP/1.1 200 OK\r\nContent-Type: {mime}\r\nContent-Length: {len(body)}\r\n\r\n"
                    self.sock.wire_response = headers.encode() + body

            def getresponse(self):
                response = http.client.HTTPResponse(self.sock)
                response.begin()
                return response

            def close(self):
                pass

        monkeypatch.setattr(public_source_reader, "public_addresses", resolve)
        monkeypatch.setattr(public_source_reader, "_PinnedHTTPS", Connection)
        return requests, resolutions

    return serve


@pytest.mark.parametrize("fault", ["foreign_source", "none", "corrupt_readback"])
def test_private_completed_answer_returns_image_bytes_instead_of_a_remote_placeholder(fast_ordinary, source_https, monkeypatch, fault):
    from test_chat_image_attachments import PNG_BYTES
    from test_lark_app_image_projection import ImageIO

    store, runtime, provider, transport = connect(fast_ordinary)
    capture, fake = fast_ordinary[4:6]
    url = ("https://unrelated.example" if fault == "foreign_source" else "https://source.example") + "/chart.png"
    authored = f'Original explanation.\n\n![Source chart](<{url}> "Figure 6")'
    script = fake.read_text()
    default = '"message": "Runtime response.",'
    assert default in script
    fake.write_text(script.replace(default,
        f'"message": {authored!r} if turn_count == 1 else "Next original reply.",', 1))
    article_url = "https://source.example/article"
    stopped = fault in ("stopped", "stopped_after_fetch", "stopped_on_upload_source_read", "stopped_before_upload_intent")
    closed = fault in ("closed_on_upload_preview", "closed_on_upload_source_read", "closed_on_source_controls_read",
                       "closed_before_upload_intent")
    redirect_targets = {
        "listed_redirect": "/canonical.png",
        "same_host_redirect": "/unlisted.png",
        "foreign_redirect": "https://unrelated.example/foreign.png",
        "foreign_round_trip": "https://unrelated.example/foreign.png",
        "query_redirect": "/chart.png?private=fixture",
    }

    def respond(target):
        if target == article_url and fault == "article_redirect":
            return "/other-article", None, b""
        if target in (article_url, "https://source.example/other-article"):
            basename = "different-chart.png" if fault == "unlisted_image" else "chart.png"
            listings = f'<img src="/{basename}">'
            if fault == "listed_redirect":
                listings += '<img src="/canonical.png">'
            return None, "text/html", listings.encode()
        if target == url and fault in redirect_targets:
            return redirect_targets[fault], None, b""
        if target == "https://unrelated.example/foreign.png" and fault == "foreign_round_trip":
            return "https://source.example/unlisted.png", None, b""
        if target == url and fault == "stopped_after_fetch":
            transport.admit("notes-app", provider.event("notes-app", "stop-during-image-fetch", "/stop"))
        return None, "image/png", PNG_BYTES

    fetched, resolutions = source_https(respond)
    images_delivered = fault in ("none", "listed_redirect")
    io = ImageIO(provider)
    io.corrupt_download = fault in ("corrupt_readback", "legacy_cached_readback")
    upload_previewed = False
    control_committed = False
    source_edited_after_intent = False
    if fault == "edited_after_upload_intent":
        from loopx.extensions.lark import return_files

        write_receipt = return_files._write

        def edit_after_upload_intent(path, value):
            nonlocal source_edited_after_intent
            write_receipt(path, value)
            if value.get("upload_started") and not source_edited_after_intent:
                assert json.loads(path.read_text())["upload_started"] is True
                provider.messages[source["message_id"]]["content"] = "The source changed after upload intent."
                source_edited_after_intent = True

        monkeypatch.setattr(return_files, "_write", edit_after_upload_intent)

    if fault in ("stopped_before_upload_intent", "closed_before_upload_intent"):
        from loopx.extensions.lark import return_files
        write_receipt = return_files._write

        def control_before_upload_intent(path, value):
            nonlocal control_committed
            if value.get("upload_started") and not control_committed:
                control_committed = True
                if stopped:
                    transport.admit("notes-app", provider.event("notes-app", "stop-before-resource-intent", "/stop"))
                    assert any(row.get("command") == "stop" for row in transport.core.source_controls())
                else:
                    assert runtime.close_session(sid)
                    assert store.load_session(sid)["status"] == "closed"
            return write_receipt(path, value)

        monkeypatch.setattr(return_files, "_write", control_before_upload_intent)

    if fault == "closed_on_source_controls_read":
        read_controls = transport.core.source_controls

        def close_during_control_read():
            nonlocal control_committed
            if upload_previewed and not control_committed:
                control_committed = True
                assert runtime.close_session(sid)
                assert store.load_session(sid)["status"] == "closed"
            return read_controls()

        monkeypatch.setattr(transport.core, "source_controls", close_during_control_read)

    def media(args, cwd=None, timeout=None):
        nonlocal upload_previewed, control_committed
        if "images" in args and "create" in args and "--dry-run" in args:
            upload_previewed = True
            if fault == "closed_on_upload_preview":
                runtime.close_session(sid)
        if (fault in ("stopped_on_upload_source_read", "closed_on_upload_source_read")
                and upload_previewed and not control_committed and (
                    ("+messages-mget" in args and source["message_id"] in args) or
                    f"/open-apis/im/v1/messages/{source['message_id']}" in args)):
            control_committed = True
            if stopped:
                transport.admit("notes-app", provider.event("notes-app", "stop-during-source-read", "/stop"))
                assert any(control.get("command") == "stop" for control in transport.core.source_controls())
            else:
                runtime.close_session(sid)
                assert store.load_session(sid)["status"] == "closed"
        if fault == "upload_denied" and "images" in args and "create" in args and "--dry-run" not in args:
            return {"returncode": 3, "stderr": '{"ok":false,"error":{"code":99991672}}'}
        return io(args, cwd, timeout)

    transport.runner = media
    with closing(runtime):
        source = provider.event("notes-app", "answer-with-original-image", "Read https://source.example/article")
        transport.admit("notes-app", source)
        original = transport.core.pending()[0]
        sid, tid, ref = (original[key] for key in ("session_id", "turn_id", "request_ref"))
        completed = runtime.wait_for_turn(session_id=sid, turn_id=tid, timeout_sec=10)
        assert completed["status"] == "completed"
        if fault == "changed_request":
            provider.messages[source["message_id"]]["content"] = "Source URL removed."
        path = transport.root / f"{ref}.json"
        assert path in transport.pending_body_paths()
        assert transport.reconcile_request(path) == 0
        text_only = json.loads(path.read_text())
        assert text_only["deliveries"]["terminal"]["verified"] is True
        assert transport.core.read_request(ref).get("delivery_verified", False) is False
        assert fetched == [] and io.uploads == 0
        assert path not in transport.pending_body_paths()
        assert path in transport.pending_delivery_paths() and transport.is_recovery_path(path)
        if fault == "stopped":
            transport.admit("notes-app", provider.event("notes-app", "stop-before-image-work", "/stop"))
        assert transport.reconcile_request(path) == int(images_delivered)
        saved = json.loads(path.read_text())
        assert saved["answer_images"]["status"] == ("delivered" if images_delivered else "unverified")
        out = [(mid, row, json.loads(row["body"]["content"])["zh_cn"]["content"])
               for mid, row in provider.messages.items() if mid.startswith("om_out_") and row["msg_type"] == "post"]
        assert all(row["chat_id"] == source["chat_id"] for _, row, _ in out)
        assert any("[Source chart](" in nodes[0][0]["text"] for _, _, nodes in out)
        assert all(not any("![Source chart]" in node.get("text", "") for line in nodes for node in line) for _, _, nodes in out)
        if fault in ("stopped_on_upload_source_read", "closed_on_upload_source_read", "closed_on_source_controls_read",
                     "stopped_before_upload_intent", "closed_before_upload_intent"):
            assert control_committed
        if fault in ("stopped_before_upload_intent", "closed_before_upload_intent"):
            from loopx.extensions.lark.return_files import _root
            assert list((_root(transport.runtime_root) / "lark-chat-images").glob("*.json")) == []
        if fault == "edited_after_upload_intent":
            from loopx.extensions.lark.return_files import _root

            assert source_edited_after_intent and io.uploads == 0
            assert list((_root(transport.runtime_root) / "lark-chat-images").glob("*.json")) == []
            assert "answer_images.terminal" not in saved["deliveries"]
        if stopped or closed:
            assert io.uploads == 0 and transport.core.read_request(ref).get("delivery_verified", False) is False
            assert not any(name.startswith(("answer_images.", "answer_image_notice.")) for name in saved["deliveries"])
            if stopped:
                assert any(control.get("command") == "stop" for control in transport.core.source_controls())
            else:
                assert store.load_session(sid)["status"] == "closed"
        assert transport.core.read_request(ref).get("delivery_verified", False) is images_delivered
        native_images = [node["image_key"] for _, _, nodes in out for line in nodes for node in line if node["tag"] == "img"]
        assert native_images == list(io.resources)
        assert all(io.resources[k] == PNG_BYTES for k in native_images)
        expected_requests = {
            "foreign_source": [], "changed_request": [], "stopped": [], "unlisted_image": [article_url],
            "article_redirect": [article_url], "listed_redirect": [article_url, url, "https://source.example/canonical.png"],
        }.get(fault, [article_url, url])
        assert fetched == expected_requests
        assert resolutions == ["source.example"] * len(expected_requests)
        if fault in {"same_host_redirect", "foreign_redirect", "foreign_round_trip", "query_redirect", "article_redirect"}:
            assert io.uploads == 0 and native_images == []
        assert ("图片尚未核验送达" in str(out)) == (not images_delivered and not stopped and not closed)
        if fault in ("corrupt_readback", "legacy_cached_readback"):
            io.corrupt_download = False
            from loopx.chat.store import _atomic_write_json
            restarted = LarkPrivateConversations(controller=runtime, runtime_root=transport.runtime_root,
                                                  runner=media, cli_bin="lark-cli")
            writes = list(provider.writes)
            assert path not in restarted.pending_body_paths()
            assert path not in restarted.pending_delivery_paths()
            assert restarted.reconcile_request(path) == 0
            assert provider.writes == writes and io.uploads == 1 and fetched == [article_url, url]
            saved["answer_images"]["next_check_at"] = 0
            if fault == "legacy_cached_readback":
                saved["answer_images"].pop("source_urls_verified")
            _atomic_write_json(path, saved)
            assert path in restarted.pending_delivery_paths()
            assert restarted.reconcile_request(path) == 1
            assert transport.core.read_request(ref)["delivery_verified"] is True
            assert provider.writes == writes and io.uploads == 1
            assert fetched == [article_url, url] * (2 if fault == "legacy_cached_readback" else 1)
        expected_turns = 1
        if fault == "upload_denied":
            followup = provider.event("notes-app", "text-after-image-denial", "Answer the next question")
            retry = transport.admit("notes-app", followup)
            assert retry["status"] == "durably_accepted"
            later_ref = identity_ref(transport._binding("notes-app")["provider_ref"], followup["message_id"])
            later = transport.core.read_request(later_ref)
            assert later["session_id"] == sid
            assert runtime.wait_for_turn(session_id=sid, turn_id=later["turn_id"], timeout_sec=10)["status"] == "completed"
            later_path = transport.root / f"{later_ref}.json"
            assert path not in transport.pending_body_paths() and path not in transport.pending_delivery_paths()
            assert later_path in transport.pending_body_paths()
            assert transport.reconcile_request(later_path) == 1
            assert transport.core.read_request(later_ref)["delivery_verified"] is True
            assert transport.core.read_request(ref).get("delivery_verified", False) is False
            expected_turns = 2
        packets = [json.loads(line) for line in capture.read_text().splitlines()]
        assert sum(packet.get("method") == "turn/start" for packet in packets) == expected_turns
        assert any(row["text"].endswith(authored) for row in store.messages(sid) if row["role"] == "agent")


def assert_recovered_reply_waits_for_original_source(transport, provider, path, source_id, fault, monkeypatch):
    original = provider.messages[source_id]
    change = ({"deleted": True} if fault == "source-recalled-at-send" else {"content": "Edited during preview"})
    changed = {**original, **change}
    reply = transport._reply_runner

    def preview_then_change(args):
        result = reply(args)
        if "--dry-run" in args and ("+messages-send" in args or "+messages-reply" in args):
            provider.messages[source_id] = changed
        return result

    writes = list(provider.writes)
    with monkeypatch.context() as send:
        send.setattr(transport, "_reply_runner", preview_then_change)
        delivered = transport.reconcile_request(path)
    assert provider.messages[source_id] is changed
    assert delivered == 0 and provider.writes == writes
    pending = transport.core.read_request(path.stem)["native_result_recovery"]
    assert pending["delivery_verified"] is False
    assert transport.reconcile_request(path) == 0 and provider.writes == writes
    provider.messages[source_id] = original
    assert transport.reconcile_request(path) == 1
    assert len(provider.writes) == len(writes) + 1


@pytest.mark.parametrize("case", ["source-changed", "lost-ack"])
def test_original_worker_recovers_native_result_without_replay(tmp_path, language_server, monkeypatch, case):  # noqa: F811
    from test_native_steward_private import steward
    from loopx.capabilities.native_chat.antigravity_adapter import AntigravityAdapter
    from loopx.chat.agent import CodexChatAgentError
    from loopx.chat.store import _read_json

    monkeypatch.setenv("LOOPX_MANAGER_MODEL", "gemini-4-argon-high")
    monkeypatch.setenv("LOOPX_MANAGER_REASONING_EFFORT", "high")
    fixture = steward.__wrapped__(tmp_path)
    store, runtime, provider, transport, binding, _, workspace = next(fixture)
    historical = case.startswith("historical")
    fault = case.removeprefix("historical-") if case != "historical" else "normal"
    with closing(fixture):
        binding = transport.bindings.configure(transport_ref="steward-app", project_ref=binding["project_ref"],
            executor_endpoint_id="antigravity", context_kind="steward")
        original = AntigravityAdapter.start_turn
        language_server["invalid_handoff"] = case in {"invalid-metadata", "metadata-only"}
        language_server["unfinished"] = case == "unfinished"
        def lost_core_terminal(adapter, message, event_sink):
            result = original(adapter, message, event_sink)
            if case == "metadata-only":
                return result
            raise CodexChatAgentError("Synthetic lost Core terminal commit", gate=None, error_code="antigravity_rpc_error")
        monkeypatch.setattr(AntigravityAdapter, "start_turn", lost_core_terminal)
        event = provider.event("steward-app", "native-original", "Complete the original request")
        transport.admit("steward-app", event)
        ref = identity_ref(binding["provider_ref"], event["message_id"])
        row = transport.core.read_request(ref)
        failed = runtime.wait_for_turn(session_id=row["session_id"], turn_id=row["turn_id"], timeout_sec=15)
        if case == "metadata-only":
            assert failed["status"] == "completed" and failed["response"]["gate"]["kind"] == "response_metadata_invalid"
            assert transport.reconcile() == 1
            assert transport.health()[row["binding_id"]]["pending_count"] == 1
            assert "Argon answer 1" in provider.writes[-1][1]
            assert "相关操作和委派尚未提交" in provider.writes[-1][1]
            assert transport.core.context_recovery_candidate(ref)
            plan = transport.core._context_recovery_plan(transport.core.read_request(ref), discovery_only=True)
            assert plan["metadata_review"] and not plan.get("recover_native_result")  # Format only, no business replay.
            assert language_server["sent_count"] == 1
            return
        assert failed["status"] == "failed" and failed["error_code"] == "antigravity_rpc_error"
        assert transport.reconcile_request(transport.root / f"{ref}.json") == 1
        path = transport.root / f"{ref}.json"
        old = _read_json(path)
        if case not in {"source-changed", "closed"}:
            assert transport.core.context_recovery_candidate(ref)
        if historical:
            monkeypatch.setattr(AntigravityAdapter, "start_turn", original)
            later = provider.event("steward-app", "later-separate-question", "An unrelated later question")
            transport.admit("steward-app", later)
            later_row = transport.core.read_request(identity_ref(binding["provider_ref"], later["message_id"]))
            assert runtime.wait_for_turn(session_id=later_row["session_id"], turn_id=later_row["turn_id"], timeout_sec=15)["status"] == "completed"
            transport.reconcile_request(transport.root / f"{later_row['request_ref']}.json")
        failed_bytes = store._turn_path(row["session_id"], row["turn_id"]).read_bytes()
        writes = len(provider.writes)
        monkeypatch.setattr(runtime, "enqueue_turn", lambda **_: pytest.fail("Result recovery enqueued work"))
        monkeypatch.setattr(runtime, "resume_session_queue", lambda **_: pytest.fail("Result recovery resumed work"))
        if fault == "source-changed":
            provider.messages[event["message_id"]]["content"] = "Edited source"
        elif fault == "stop":
            store.append_event(row["session_id"], row["turn_id"], kind="turn.interrupt_requested", payload={})
        elif case == "closed":
            store.update_session(row["session_id"], status="closed")
        elif case == "lost-ack":
            provider.lose_next_reply = True
        elif case == "message-crash":
            append = store.append_message
            def crash(*args, **kwargs):
                if str(kwargs.get("message_id", "")).startswith("native."):
                    raise OSError("Synthetic journal/message crash")
                return append(*args, **kwargs)
            monkeypatch.setattr(store, "append_message", crash)
            with pytest.raises(OSError, match="journal/message crash"):
                transport.reconcile()
            monkeypatch.setattr(store, "append_message", append)
            monkeypatch.setattr(ChatExternalConversations, "_native_result_text",
                                staticmethod(lambda _: pytest.fail("Frozen message intent was regenerated")))
        if case == "lost-ack":
            # The original intent owner retains/reconciles an uncertain write.
            try:
                transport.reconcile()
            except OSError:
                pass
        restarted = LarkPrivateConversations(controller=runtime, runtime_root=transport.runtime_root,
            runner=provider, cli_bin="lark-cli")
        if case in {"source-edited-at-send", "source-recalled-at-send"}:
            assert_recovered_reply_waits_for_original_source(
                restarted, provider, path, event["message_id"], case, monkeypatch)
        else:
            restarted.reconcile()
        native = restarted.core.read_request(ref)
        recovered = native.get("native_result_recovery")
        if fault in {"source-changed", "closed", "stop"}:
            assert recovered is None and len(provider.writes) == writes
        elif case == "lost-ack":
            assert recovered["delivery_verified"] is False
            receipt = _read_json(path)["deliveries"][f"native_result.{row['turn_id']}"]
            assert receipt["started"] and not receipt.get("attempt")
            assert receipt["blocker"] == "provider_delivery_receipt_unknown"
            assert len(provider.writes) == writes + 1
            restarted.reconcile()
            assert len(provider.writes) == writes + 1  # Unknown delivery remains owed.
            assert restarted.health()[row["binding_id"]]["pending_count"] == 1
        else:
            assert recovered["delivery_verified"] is True
            message = next(item for item in store.messages(row["session_id"]) if item["message_id"] == recovered["message_id"])
            receipt = _read_json(path)["deliveries"][f"native_result.{row['turn_id']}"]
            body = json.loads(provider.messages[receipt["attempt"]["message_ref"]]["body"]["content"])
            assert body["zh_cn"]["content"][0][0]["text"] == message["text"]
            assert "Argon answer 1" in message["text"]
            if historical:
                assert "历史答复" in message["text"] and "没有重新执行业务" in message["text"]
                assert "Argon answer 2" not in message["text"]
            assert len(provider.writes) == writes + 1
            assert restarted.health()[row["binding_id"]]["pending_count"] == (case in {"invalid-metadata", "unfinished"})
            if case == "unfinished":
                assert "Original work still owed" in message["text"]
            assert len([item for item in store.messages(row["session_id"]) if item["message_id"] == recovered["message_id"]]) == 1
        assert _read_json(path)["deliveries"]["terminal"] == old["deliveries"]["terminal"]
        assert store._turn_path(row["session_id"], row["turn_id"]).read_bytes() == failed_bytes
        assert len(list(store._turn_path(row["session_id"], row["turn_id"]).parent.glob("*.json"))) == (2 if historical else 1)
        assert len([1 for method, _ in language_server["calls"] if method == "SendUserCascadeMessage"]) == (2 if historical else 1)


@pytest.mark.parametrize("kind,content,error_code,fault", [
    ("post", "Inspect this diagram\n![Image](img_example)", "server_restarted", None),
    ("post", "Inspect this diagram\n![Image](img_example)", "upstream_transport_failure", None),
    ("image", "![Image](img_example)", "server_restarted", None),
    ("post", "Inspect this diagram\n![Image](img_example)", "server_restarted", "stop"),
    ("image", "![Image](img_example)", "server_restarted", "source-changed"),
])
def test_antigravity_attachment_turn_adopts_verified_native_result_without_replay(
    tmp_path, language_server, monkeypatch, kind, content, error_code, fault,  # noqa: F811
):
    from test_lark_private_images import image_runner
    from test_native_steward_private import steward
    from loopx.capabilities.native_chat.antigravity_adapter import AntigravityAdapter
    from loopx.chat.agent import CodexChatAgentError
    from loopx.control_plane import effect_runtime

    monkeypatch.setenv("LOOPX_MANAGER_MODEL", "gemini-4-argon-high")
    monkeypatch.setenv("LOOPX_MANAGER_REASONING_EFFORT", "high")
    fixture = steward.__wrapped__(tmp_path)
    store, runtime, provider, transport, binding, _, _ = next(fixture)
    with closing(fixture):
        transport.runner = image_runner(provider)
        binding = transport.bindings.configure(
            transport_ref="steward-app", project_ref=binding["project_ref"],
            executor_endpoint_id="antigravity", context_kind="steward",
        )
        original_start = AntigravityAdapter.start_turn

        def lost_core_terminal(adapter, message, event_sink, **kwargs):
            original_start(adapter, message, event_sink, **kwargs)
            raise CodexChatAgentError(f"Synthetic {error_code}", gate=None, error_code=error_code)

        monkeypatch.setattr(AntigravityAdapter, "start_turn", lost_core_terminal)
        event = provider.event("steward-app", f"native-img-{kind}-{error_code}-{fault}", content, kind=kind)
        transport.admit("steward-app", event)
        ref = identity_ref(binding["provider_ref"], event["message_id"])
        row = transport.core.read_request(ref)
        assert row.get("attachments")
        failed = runtime.wait_for_turn(session_id=row["session_id"], turn_id=row["turn_id"], timeout_sec=15)
        assert failed["status"] == "failed" and failed["error_code"] == error_code
        assert transport.reconcile_request(transport.root / f"{ref}.json") == 1
        assert transport.core.context_recovery_candidate(ref) is True

        seen_payloads: list[dict[str, object]] = []
        real_effect = effect_runtime.effect_runtime_result

        def inspect_effect(method, params, *args, **kwargs):
            if method == "collaboration.conversation.request" and "context_recovery" in params:
                seen_payloads.append(params)
            return real_effect(method, params, *args, **kwargs)

        monkeypatch.setattr(effect_runtime, "effect_runtime_result", inspect_effect)
        failed_bytes = store._turn_path(row["session_id"], row["turn_id"]).read_bytes()
        writes = len(provider.writes)
        monkeypatch.setattr(runtime, "enqueue_turn", lambda **_: pytest.fail("Result adoption enqueued replay"))
        monkeypatch.setattr(runtime, "resume_session_queue", lambda **_: pytest.fail("Result adoption resumed queue"))
        if fault == "stop":
            store.append_event(row["session_id"], row["turn_id"], kind="turn.interrupt_requested", payload={})
        elif fault == "source-changed":
            provider.messages[event["message_id"]]["content"] = content + "\nedited"

        restarted = LarkPrivateConversations(
            controller=runtime, runtime_root=transport.runtime_root, runner=provider, cli_bin="lark-cli",
        )
        restarted.reconcile()
        native = restarted.core.read_request(ref)
        recovered = native.get("native_result_recovery")
        assert seen_payloads
        for payload in seen_payloads:
            failed_attachments = payload["context_recovery"]["failed_turn"].get("attachments") or []
            assert failed_attachments and all("data_url" not in item for item in failed_attachments)
        if fault is not None:
            assert recovered is None and len(provider.writes) == writes
        else:
            assert recovered is not None and recovered["delivery_verified"] is True
            message = next(
                item for item in store.messages(row["session_id"])
                if item["message_id"] == recovered["message_id"]
            )
            assert "Argon answer 1" in message["text"]
            assert len(provider.writes) == writes + 1
            assert restarted.health()[row["binding_id"]]["pending_count"] == 0
        assert store._turn_path(row["session_id"], row["turn_id"]).read_bytes() == failed_bytes
        assert len(list(store._turn_path(row["session_id"], row["turn_id"]).parent.glob("*.json"))) == 1
        assert len([1 for method, _ in language_server["calls"] if method == "SendUserCascadeMessage"]) == 1



def test_active_original_reply_does_not_wait_for_older_native_result_probes(tmp_path, language_server, monkeypatch):  # noqa: F811
    from concurrent.futures import ThreadPoolExecutor
    from test_native_steward_private import steward
    from loopx.capabilities.native_chat.antigravity_adapter import AntigravityAdapter
    from loopx.chat.agent import CodexChatAgentError
    import time

    monkeypatch.setenv("LOOPX_MANAGER_MODEL", "gemini-4-argon-high")
    monkeypatch.setenv("LOOPX_MANAGER_REASONING_EFFORT", "high")
    fixture = steward.__wrapped__(tmp_path)
    store, runtime, provider, transport, binding, *_ = next(fixture)
    try:
        binding = transport.bindings.configure(transport_ref="steward-app", project_ref=binding["project_ref"],
            executor_endpoint_id="antigravity", context_kind="steward")
        start = AntigravityAdapter.start_turn

        def lose_commit(adapter, message, event_sink):
            start(adapter, message, event_sink)
            raise CodexChatAgentError("Synthetic lost Core commit", gate=None, error_code="antigravity_rpc_error")

        monkeypatch.setattr(AntigravityAdapter, "start_turn", lose_commit)
        first = provider.event("steward-app", "older-result", "Older original request")
        transport.admit("steward-app", first)
        ref = identity_ref(binding["provider_ref"], first["message_id"])
        row = transport.core.read_request(ref)
        assert runtime.wait_for_turn(session_id=row["session_id"], turn_id=row["turn_id"], timeout_sec=15)["status"] == "failed"
        assert transport.reconcile_request(transport.root / f"{ref}.json") == 1
        assert transport.core.context_recovery_candidate(ref)  # Idle discovery is preserved.
        monkeypatch.setattr(AntigravityAdapter, "start_turn", start)
        from loopx.capabilities.native_chat import antigravity_adapter
        post = antigravity_adapter._rpc_post

        def keep_new_request_running(url, token, method, payload, **kwargs):
            result = post(url, token, method, payload, **kwargs)
            if method == "SendUserCascadeMessage" and language_server["sent_count"] == 2:
                language_server["mode"] = "running"
            return result

        monkeypatch.setattr(antigravity_adapter, "_rpc_post", keep_new_request_running)
        later = provider.event("steward-app", "current-work", "Current original work")
        transport.admit("steward-app", later)
        current = transport.core.read_request(identity_ref(binding["provider_ref"], later["message_id"]))
        deadline = time.monotonic() + 5
        while not store.load_turn(current["session_id"], current["turn_id"]).get("upstream_turn_id"):
            assert time.monotonic() < deadline
            time.sleep(0.01)
        assert not transport.core.context_recovery_candidate(ref)
        monkeypatch.setattr(AntigravityAdapter, "completed_result_observation", staticmethod(
            lambda **_: pytest.fail("Historical native IO while current original work is active")))
        assert transport.reconcile_request(transport.root / f"{ref}.json") == 0
        with ThreadPoolExecutor(max_workers=1) as replies:
            try:
                replies.submit(transport.reconcile_request, transport.root / f"{current['request_ref']}.json").result(timeout=2)
                record = json.loads((transport.root / f"{current['request_ref']}.json").read_text())
                assert record["deliveries"]["progress"]["verified"]
                assert store.load_turn(current["session_id"], current["turn_id"])["status"] in {"starting", "running"}
            finally:
                language_server["mode"] = "complete"
        assert runtime.wait_for_turn(session_id=current["session_id"], turn_id=current["turn_id"], timeout_sec=15)["status"] == "completed"
        assert language_server["sent_count"] == 2
    finally:
        language_server["mode"] = "complete"
        fixture.close()


def connect_group(fixture):
    store, runtime, provider, transport = connect(fixture)
    runtime.codex_home = fixture[-1].parent / "isolated-native-account"
    runtime.codex_home.mkdir()
    fake = fixture[-2]
    fake.write_text(fake.read_text().replace('"thread": {"id": "durable-thread"},',
        '"thread": {"id": "durable-thread"}, '
        '"activePermissionProfile": {"id": request["params"].get("permissions")}, '
        '"runtimeWorkspaceRoots": [request["params"]["cwd"]],').replace(
            '        if "wait for interrupt" in json.dumps(request.get("params") or {}) or "wait for steer" in json.dumps(request.get("params") or {}):',
            # The synthetic host's wait trigger belongs to the current input,
            # not a preceding message quoted as context.
            '        current = json.dumps(request.get("params") or {}).rsplit("Current user message:", 1)[-1]\n'
            '        if "wait for interrupt" in current or "wait for steer" in current:'))
    binding = transport.bindings.read()["bindings"][0]
    refs = [identity_ref(binding["provider_ref"], chat) for chat in ["oc_community", "oc_second"]]
    transport.bindings.configure(transport_ref="notes-app", project_ref=binding["project_ref"],
        executor_endpoint_id="codex", audience="group", group_refs=refs, available_group_refs=refs)
    return store, runtime, provider, transport


@pytest.mark.parametrize("info, pending", [("usageLimitExceeded", 1)])
def test_delivered_quota_failure_stays_pending_across_restart_without_replaying(fast_ordinary, monkeypatch, info, pending):
    store, runtime, provider, transport = connect(fast_ordinary)
    fake = fast_ordinary[-2]
    fake.write_text(fake.read_text().replace('"codexErrorInfo": "cyberPolicy"',
        f'"codexErrorInfo": "{info}"').replace(
        '            print(json.dumps({"method": "item/agentMessage/delta", "params": {"threadId": "durable-thread", "turnId": active_turn, "delta": "Partial answer."}}), flush=True)\n', ''))
    with closing(runtime):
        event = provider.event("notes-app", "quota-pending",
            "typed terminal failure" if info else "A normal successful request")
        transport.admit("notes-app", event)
        row = transport.core.pending()[0]
        failed = runtime.wait_for_turn(session_id=row["session_id"], turn_id=row["turn_id"], timeout_sec=10)
        assert failed["status"] == ("failed" if info else "completed")
        assert (failed["error_code"] == "usage_limit_exceeded") == bool(pending)
        transport.reconcile()
        saved = json.loads((transport.root / f"{row['request_ref']}.json").read_text())
        assert saved["status"] == "delivered" and saved["deliveries"]["terminal"]["verified"]
        if not pending:
            # The typed owner can exclude completed/non-quota work without
            # scanning unrelated events or source-control journals.
            monkeypatch.setattr(store, "events_after", lambda *_: pytest.fail("not quota backlog"))
            monkeypatch.setattr(transport.core, "source_controls", lambda: pytest.fail("not quota backlog"))
        assert transport.health()[row["binding_id"]]["pending_count"] == pending
        before = fast_ordinary[4].read_bytes(), list(provider.writes)
        restarted = LarkPrivateConversations(controller=runtime, runtime_root=transport.runtime_root,
            runner=provider, cli_bin="lark-cli")
        assert restarted.health()[row["binding_id"]] == {"pending_count": pending, "recovery_count": 0}
        assert (fast_ordinary[4].read_bytes(), provider.writes) == before
        assert store.load_turn(row["session_id"], row["turn_id"]) == failed


@pytest.mark.parametrize("command", ["stop"])
@pytest.mark.parametrize("error_code", ["response_timeout"])
def test_delivered_timeout_stays_pending_without_replaying_and_honors_stop(fast_ordinary, monkeypatch, command, error_code):
    from loopx.chat.agent import CodexChatAgentError
    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter

    starts = []

    def timeout_after_start(_adapter, message, event_sink):
        starts.append(message)
        event_sink("turn.started", {"upstream_turn_id": "synthetic-timeout"})
        raise CodexChatAgentError("Synthetic upstream failure", gate=None, error_code=error_code)

    monkeypatch.setattr(CodexAppServerAdapter, "start_turn", timeout_after_start)
    store, runtime, provider, transport = connect(fast_ordinary)
    with closing(runtime):
        transport.admit("notes-app", provider.event("notes-app", "timeout-pending", "Complete this request."))
        row = transport.core.pending()[0]
        failed = runtime.wait_for_turn(session_id=row["session_id"], turn_id=row["turn_id"], timeout_sec=10)
        assert failed["status"] == "failed" and failed["error_code"] == error_code
        transport.reconcile()
        saved = json.loads((transport.root / f"{row['request_ref']}.json").read_text())
        assert saved["status"] == "delivered" and saved["deliveries"]["terminal"]["verified"]
        restarted = LarkPrivateConversations(controller=runtime, runtime_root=transport.runtime_root,
            runner=provider, cli_bin="lark-cli")
        before = fast_ordinary[4].read_bytes(), list(provider.writes), store.messages(row["session_id"])
        with monkeypatch.context() as observation_only:
            observation_only.setattr(runtime, "enqueue_turn", lambda **_: pytest.fail("health admitted work"))
            observation_only.setattr(transport.core, "recover_failed_request", lambda *_a, **_kw: pytest.fail("health replayed work"))
            assert transport.health()[row["binding_id"]] == {"pending_count": 1, "recovery_count": 0}
            assert restarted.health()[row["binding_id"]] == {"pending_count": 1, "recovery_count": 0}
        assert (fast_ordinary[4].read_bytes(), provider.writes, store.messages(row["session_id"])) == before
        assert store.load_turn(row["session_id"], row["turn_id"]) == failed
        assert len(starts) == 1 and "Complete this request." in starts[0]
        transport.admit("notes-app", provider.event("notes-app", "retire-timeout", f"/{command}"))
        transport.reconcile()
        assert transport.health()[row["binding_id"]]["pending_count"] == 0
        assert len(starts) == 1


@pytest.mark.parametrize("fault", ["pool-exhausted"])
def test_original_steward_quota_recovery_uses_its_api_pool_not_subscription(tmp_path, monkeypatch, fault):
    from datetime import timedelta, timezone
    from pathlib import Path
    from test_native_steward_private import steward, finish
    from test_chat_manager_model_adoption import configure
    from loopx.capabilities.native_chat import codex_auth, external_conversations
    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter
    from loopx.chat import manager as chat_manager

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "packages/loopx-codex-provider-routing/src"))
    from loopx_codex_provider_routing.native import NativeAccounts

    fixture = steward.__wrapped__(tmp_path)
    store, runtime, provider, transport, binding, capture, _ = next(fixture)
    fake = Path(runtime.codex_bin)
    marker = tmp_path / "failed-once"
    source = fake.read_text().replace('"codexErrorInfo": "cyberPolicy"', '"codexErrorInfo": "usageLimitExceeded"')
    source = source.replace('        if "typed terminal failure" in json.dumps(request.get("params") or {}):',
        f'        if "typed terminal failure" in json.dumps(request.get("params") or {{}}) and not __import__("os").path.exists({str(marker)!r}):\n'
        f'            open({str(marker)!r}, "w").close()')
    source = source.replace('            print(json.dumps({"method": "item/agentMessage/delta", "params": {"threadId": "durable-thread", "turnId": active_turn, "delta": "Partial answer."}}), flush=True)\n', '')
    fake.write_text(source)
    with closing(fixture):
        event = provider.event("steward-app", "api-quota-original", "typed terminal failure")
        transport.admit("steward-app", event)
        row = transport.core.read_request(identity_ref(binding["provider_ref"], event["message_id"]))
        failed = finish(runtime, row)
        assert failed["error_code"] == "usage_limit_exceeded" and failed["delta_count"] == 0
        original = store._turn_path(row["session_id"], row["turn_id"]).read_bytes()
        transport.reconcile_request(transport.root / f"{row['request_ref']}.json")
        configure(runtime.coordination_runtime_root, model="gemini-4-argon-high", effort="high",
            endpoint="antigravity", policy="flexible")
        monkeypatch.setattr(runtime, "capabilities", lambda: [
            {"agent_id": name, "available": True, "adapter_kind": kind} for name, kind in
            [("codex", "codex_app_server"), ("antigravity", "antigravity_ls")]])
        owner = NativeAccounts(runtime.coordination_runtime_root)
        keys = owner.api_keys()
        for index in range(2):
            keys.add(expected_revision=index, label=f"Synthetic {index}", api_key="sk-" + "synthetic-only-" * 3 + str(index))
        owner.configure(expected_revision=0, enabled=False, slots=[], steward_api_role="primary")
        rows = keys.status()["keys"]
        for key in rows if fault == "pool-exhausted" else rows[:1]:
            keys.record(key["id"], status=429, code="insufficient_quota", model="gpt-6.1-sol", headers={})
        # Only paid upstream IO is substituted; the account owner, selection,
        # canonical queue, original source, delivery and provider readback are real.
        monkeypatch.setattr(codex_auth, "prepare_api_transport", lambda *_a, **_kw: None)
        clock = datetime.now(timezone.utc) + timedelta(seconds=65)
        class Ahead(datetime):
            @classmethod
            def now(cls, tz=None):
                return clock
        monkeypatch.setattr(external_conversations, "datetime", Ahead)
        monkeypatch.setattr(CodexAppServerAdapter, "failed_request_observation", staticmethod(lambda **kw: None
            if fault == "unknown-native" else {"thread_id": "durable-thread", "turn_id": kw["turn_id"],
                "codex_error_info": "usageLimitExceeded", "only_original_user_item": fault != "native-effect",
                "quota_available": False, "quota_observed_at": clock.timestamp() - 1}))
        if fault == "stale-capacity":
            route = chat_manager.manager_session_quota_route
            monkeypatch.setattr(chat_manager, "manager_session_quota_route", lambda *a: {
                **route(*a), "observed_at": clock.timestamp() - 121})
        if fault == "source-changed":
            provider.messages[event["message_id"]]["content"] = "Changed original intent"
        elif fault == "stop":
            transport.admit("steward-app", provider.event("steward-app", "stop-api-quota", "/stop"))
        restarted = LarkPrivateConversations(controller=runtime, runtime_root=store.root.parent,
            runner=provider, cli_bin="lark-cli")
        restarted.reconcile()
        current = transport.core.read_request(row["request_ref"])
        assert store._turn_path(row["session_id"], row["turn_id"]).read_bytes() == original
        if fault is not None:
            assert current["turn_id"] == row["turn_id"] and not current.get("context_recovery")
            assert sum(json.loads(line)["method"] == "turn/start" for line in capture.read_text().splitlines()) == 1
            return
        assert current["turn_id"] != row["turn_id"] and current["context_recovery"]["quota_attempt"] == 1
        completed = finish(runtime, current)
        assert completed["status"] == "completed"
        restarted.reconcile_request(restarted.root / f"{row['request_ref']}.json")
        record = json.loads((restarted.root / f"{row['request_ref']}.json").read_text())
        delivery = record["deliveries"][f"terminal.recovery.{chat_manager.MANAGER_CONTEXT_VERSION}.quota.1"]
        assert delivery["verified"] and delivery["text"] == completed["response"]["message"]
        actual = provider.messages[delivery["attempt"]["message_ref"]]
        assert actual["chat_id"] == event["chat_id"] and actual["sender"]["id"] == provider.profile_apps["steward-app"]
        restarted.reconcile()
        assert sum(json.loads(line)["method"] == "turn/start" for line in capture.read_text().splitlines()) == 2


def _app_projection_journey(fixture):
    store, runtime, provider, transport = connect(fixture)
    event = provider.event("notes-app", "original-app-chat", "Original source conversation")
    transport.admit("notes-app", event)
    original = next(row for row in transport.core.pending() if row["message"] == event["content"])
    runtime.wait_for_turn(session_id=original["session_id"], turn_id=original["turn_id"], timeout_sec=10)
    transport.reconcile()
    before = len(provider.writes)
    turns = []
    for client in ["app-input-one", "app-input-two"]:
        status, result = fixture[3](f"/api/chat/sessions/{original['session_id']}/turns",
            {"message": "Same App input", "client_turn_id": client})
        assert status == 202
        assert runtime.wait_for_turn(session_id=original["session_id"],
            turn_id=result["turn_id"], timeout_sec=10)["status"] == "completed"
        turns.append(result["turn_id"])
    return store, runtime, provider, transport, original, turns, before


def _drain_app_projection(transport, predicate):
    deadline = time.monotonic() + 10
    while not predicate():
        assert time.monotonic() < deadline, transport.health()
        transport.reconcile()
        time.sleep(.02)


@pytest.mark.parametrize("faults", [
    pytest.param(("truncated_json", "vanished_during_scan", "invalid_utf8"), id="discovery"),
    pytest.param((
        {"deliveries": ["invalid"]}, {"deliveries": {"terminal": "invalid"}},
        {"context_recovery": {"version": 1, "presentation_key": "new"},
         "deliveries": {"terminal": {"verified": True}, "terminal.recovery.new": []}},
    ), id="receipt"),
    pytest.param(({"triage": False}, {"context_recovery": "invalid"}, {"answer_images": []}), id="metadata"),
])
def test_unreadable_private_delivery_does_not_hold_other_original_replies(fast_ordinary, monkeypatch, faults):
    from loopx.extensions.lark import private_delivery_discovery

    _store, runtime, provider, transport = connect(fast_ordinary)
    delivered = set()

    def verify(path, event):
        terminal = json.loads(path.read_text())["deliveries"]["terminal"]
        assert terminal["verified"]
        ref = terminal["attempt"]["message_ref"]
        assert provider.messages[ref]["chat_id"] == event["chat_id"]
        assert ref not in delivered
        delivered.add(ref)

    # Reuse the two conversations, but admit fresh requests and recover both
    # replies before the next fault. Old receipts must stay out of both scans.
    for index, fault in enumerate(faults):
        originals = {}
        for profile in ("notes-app", "steward-app"):
            event = provider.event(profile, f"independent-{profile}-{index}", f"Complete the original {profile} request")
            assert transport.admit(profile, event)["status"] == "durably_accepted"
            request = identity_ref(transport._binding(profile)["provider_ref"], event["message_id"])
            native = transport.core.read_request(request)
            result = runtime.wait_for_turn(session_id=native["session_id"], turn_id=native["turn_id"], timeout_sec=10)
            assert result["status"] == "completed"
            originals[profile] = (transport.root / f"{request}.json", event)

        held, held_event = originals["notes-app"]
        healthy, healthy_event = originals["steward-app"]
        saved = held.read_bytes()
        with monkeypatch.context() as damage:
            if fault == "vanished_during_scan":
                fingerprint = private_delivery_discovery.file_change_fingerprint

                def vanished(path):
                    if path == held:
                        raise FileNotFoundError(path)
                    return fingerprint(path)

                damage.setattr(private_delivery_discovery, "file_change_fingerprint", vanished)
            elif isinstance(fault, dict):
                held.write_text(json.dumps({**json.loads(saved), **fault}), encoding="utf-8")
            else:
                held.write_bytes(b'{"status":' if fault == "truncated_json" else b"\xff")
            unchanged = held.read_bytes()
            if isinstance(fault, dict):
                # A worker may have retained this path before corruption.
                for claim in (transport.is_recovery_path, transport.reconcile_request):
                    with pytest.raises(ValueError, match="invalid private"):
                        claim(held)
                assert held.read_bytes() == unchanged
            for discover in (transport.pending_body_paths, transport.pending_delivery_paths):
                assert discover() == [healthy], fault

            requests = fast_ordinary[4].read_bytes()
            writes_before = len(provider.writes)
            transport.reconcile()
            verify(healthy, healthy_event)
            assert held.read_bytes() == unchanged
            assert all(profile != "notes-app" for profile, _ in provider.writes[writes_before:])

        if fault != "vanished_during_scan":
            held.write_bytes(saved)
        transport.reconcile()
        verify(held, held_event)
        sent = list(provider.writes)
        transport.reconcile()
        assert provider.writes == sent
        assert fast_ordinary[4].read_bytes() == requests

    assert sum(json.loads(line)["method"] == "turn/start" for line in requests.splitlines()) == 2 * len(faults)


def test_app_projection_recovers_original_receipt_and_revocation_blocks_remaining_messages(ordinary):  # noqa: F811
    store, runtime, provider, transport, original, turns, before = _app_projection_journey(ordinary)
    provider.verify_replies = False
    with closing(runtime):
        _drain_app_projection(transport, lambda: len(provider.writes) > before)
        attempted = list(provider.writes)
        transport.reconcile()
        assert provider.writes == attempted
        provider.verify_replies = True
        transport.reconcile()
        # A verified old receipt may advance; the remaining canonical messages
        # retain the same grant and are denied after revocation.
        binding = transport._binding("notes-app")
        transport.bindings.disconnect(binding["binding_id"], expected_revision=transport.bindings.read()["revision"])
        revoked_writes = list(provider.writes)
        for _ in range(3):
            transport.reconcile()
        assert provider.writes == revoked_writes
        assert len(store.list_sessions()) == 1


def test_app_projection_refuses_a_replaced_provider_identity(ordinary):  # noqa: F811
    store, runtime, provider, transport, original, turns, before = _app_projection_journey(ordinary)
    provider.profile_apps["notes-app"] = "cli_replaced_app"
    with closing(runtime):
        restarted = LarkPrivateConversations(controller=runtime, runtime_root=transport.runtime_root,
            runner=provider, cli_bin="lark-cli")
        for _ in range(3):
            restarted.reconcile()
        assert len(provider.writes) == before
        assert len(store.list_sessions()) == 1


def finish_group_turn(runtime, transport, *, message):
    row = next(row for row in transport.core.pending() if row["message"] == message
               or row["message"].endswith(f"\n\nCurrent user message:\n{message}"))
    assert runtime.wait_for_turn(session_id=row["session_id"], turn_id=row["turn_id"], timeout_sec=10)["status"] == "completed"
    transport.reconcile()
    return row


@pytest.mark.parametrize("group", [False])
@pytest.mark.parametrize("revoked", [True])
def test_abandoned_capture_recovers_only_with_current_binding(fast_ordinary, monkeypatch, group, revoked):
    store, runtime, provider, transport = (connect_group if group else connect)(fast_ordinary)
    event = provider.topic("abandoned", "Explain this project") if group else provider.event(
        "notes-app", "abandoned", "Explain this project")
    core_admit = transport.core.admit

    def unavailable(**kwargs):
        raise OSError("owned failure before any Core admission")

    with closing(runtime):
        monkeypatch.setattr(transport.core, "admit", unavailable)
        with pytest.raises(OSError, match="before any Core admission"):
            transport.admit("notes-app", event)
        path = next(transport.root.glob("*.json"))
        captured = json.loads(path.read_text())
        assert captured["status"] == "captured" and store.list_sessions() == []
        monkeypatch.setattr(transport.core, "admit", core_admit)
        if revoked:
            transport.bindings.disconnect(captured["binding_id"], expected_revision=transport.bindings.read()["revision"])
            assert transport.reconcile_request(path) == 0
            assert store.list_sessions() == [] and transport.core.pending() == []
            assert provider.writes == [] and provider.reaction_creates == []
            assert json.loads(path.read_text())["status"] == "captured"
        else:
            transport.reconcile_request(path)
            row = transport.core.pending()[0]
            result = runtime.wait_for_turn(session_id=row["session_id"], turn_id=row["turn_id"], timeout_sec=10)
            assert result["status"] == "completed"
            transport.reconcile()
            assert len(store.list_sessions()) == 1
            delivered = json.loads(path.read_text())
            terminal = delivered["deliveries"]["terminal"]
            assert delivered["status"] == "delivered" and terminal["verified"] is True
            # Recovery can finish a draft by editing its existing message.
            # Provider-visible content, not creation history, proves the final.
            final = provider.messages[terminal["attempt"]["message_ref"]]
            assert final["chat_id"] == event["chat_id"]
            assert final["sender"] == {"id": provider.profile_apps["notes-app"], "sender_type": "app"}
            content = json.loads(final["body"]["content"])
            assert content["zh_cn"]["content"][0][0]["text"] == result["response"]["message"]
            assert sum(message.get("body") == final["body"] for message in provider.messages.values()) == 1
            assert all(profile == "notes-app" for profile, _ in provider.writes)
            assert [m["text"] for m in store.messages(row["session_id"]) if m["role"] == "user"] == [event["content"]]
            packets = [json.loads(line) for line in fast_ordinary[4].read_text().splitlines()]
            assert sum(packet["method"] == "turn/start" for packet in packets) == 1
            assert transport.reconcile() == 0


@pytest.mark.parametrize("change", ["source_sender_changed", "owner_changed"])
def test_unverified_owner_receipt_does_not_grant_later_execution(fast_ordinary, monkeypatch, change):
    store, runtime, provider, transport = connect(fast_ordinary)
    event = provider.event("notes-app", "unverified_boundary", "Explain this project")
    with closing(runtime):
        provider.owner_ready = False
        assert transport.admit("notes-app", event)["status"] == "owner_login_unavailable"
        path = next(transport.root.glob("*.json"))
        captured = json.loads(path.read_text())
        writes_during_outage = list(provider.writes)
        assert len(writes_during_outage) == 1 and provider.reaction_creates == []
        provider.owner_ready = True
        if change == "revoked":
            transport.bindings.disconnect(captured["binding_id"],
                expected_revision=transport.bindings.read()["revision"])
        elif change == "source_sender_changed":
            provider.messages[event["message_id"]]["sender"]["id"] = "ou_other"
        else:
            observe = transport.bindings.observe
            monkeypatch.setattr(transport.bindings, "observe", lambda profile: {
                **observe(profile), "operator_ref": "f" * 24})
        assert transport.reconcile_request(path) == 0
        assert store.list_sessions() == [] and transport.core.pending() == []
        assert provider.writes == writes_during_outage and provider.reaction_creates == []
        assert json.loads(path.read_text())["status"] == "captured"


def test_rejected_source_returns_notice_without_creating_core_execution(fast_ordinary, monkeypatch):
    store, runtime, provider, transport = connect(fast_ordinary)
    event = provider.event("notes-app", "rejected_before_core", "Explain this project")
    with closing(runtime):
        admit = transport.core.admit
        def reject(**_kwargs):
            raise ValueError("identity changed before Core admission")

        monkeypatch.setattr(transport.core, "admit", reject)
        assert transport.admit("notes-app", event)["status"] == "command_rejected"
        path = next(transport.root.glob("*.json"))
        captured = json.loads(path.read_text())
        native_path = transport.core.root / f"{captured['request_ref']}.json"
        assert not native_path.exists()
        assert transport.reconcile_request(path) == 1
        delivered = json.loads(path.read_text())
        assert delivered["status"] == "delivered"
        assert delivered["deliveries"]["terminal"]["verified"] is True
        assert len(provider.writes) == 1 and not native_path.exists()
        assert store.list_sessions() == []
        with pytest.raises(ValueError, match="request journal unavailable"):
            transport.core.record_delivery(captured["request_ref"], session_id=None, turn_id=None)
        assert not native_path.exists()
        monkeypatch.setattr(transport.core, "admit", admit)
        assert transport.admit("notes-app", event)["status"] == "command_rejected"
        assert not native_path.exists() and store.list_sessions() == []
        assert len(provider.writes) == 1


@pytest.mark.parametrize("group", [False])
def test_completion_during_processing_receipt_returns_final_without_stale_draft(fast_ordinary, monkeypatch, tmp_path, group):
    store, runtime, provider, transport = (connect_group if group else connect)(fast_ordinary)
    gate, ready = tmp_path / "complete", tmp_path / "native-waiting"
    fake = fast_ordinary[-2]
    marker = '        if "typed terminal failure" in json.dumps(request.get("params") or {}):'
    source = fake.read_text()
    assert marker in source
    fake.write_text(source.replace(marker,
        '        from pathlib import Path\n'
        f'        Path({str(ready)!r}).touch()\n'
        f'        while not Path({str(gate)!r}).exists():\n'
        '            time.sleep(.01)\n' + marker))
    event = provider.topic("receipt-completion", "Explain this project") if group else provider.event(
        "notes-app", "receipt-completion", "Explain this project")
    provider_call = provider.__call__
    completed = []

    def receipt(args, cwd=None, timeout=None):
        if "reactions" in args and "create" in args:
            emoji = json.loads(args[args.index("--data") + 1])["reaction_type"]["emoji_type"]
            if emoji == "OnIt":
                gate.touch()
                completed.append(runtime.wait_for_turn(session_id=row["session_id"], turn_id=row["turn_id"], timeout_sec=5))
                assert completed[-1]["status"] == "completed"
        return provider_call(args, cwd, timeout)

    monkeypatch.setattr(transport, "runner", receipt)
    try:
        assert transport.admit("notes-app", event)["status"] == "durably_accepted"
        row = transport.core.pending()[0]
        deadline = time.monotonic() + 5
        # Native stdout and the persisted Turn are separate observations.
        while time.monotonic() < deadline and (not ready.exists()
                or store.load_turn(row["session_id"], row["turn_id"])["status"] != "running"):
            time.sleep(.01)
        assert ready.exists() and store.load_turn(row["session_id"], row["turn_id"])["status"] == "running"
        path = transport.root / f"{row['request_ref']}.json"
        assert transport.reconcile_request(path) == 1
        assert completed and provider.writes == [("notes-app", completed[-1]["response"]["message"])]
        assert "progress" not in json.loads(path.read_text())["deliveries"]
        assert transport.reconcile() == 0
    finally:
        gate.touch()
        runtime.close()


def test_completed_group_queue_keeps_a_stopped_host_stopped(fast_ordinary):
    store, runtime, provider, transport = connect_group(fast_ordinary)
    with closing(runtime):
        event = provider.topic("idle-host", "Explain this project")
        assert transport.admit("notes-app", event)["status"] == "durably_accepted"
        row = transport.core.pending()[0]
        result = runtime.wait_for_turn(session_id=row["session_id"], turn_id=row["turn_id"], timeout_sec=10)
        assert result["status"] == "completed"
        with runtime.lock:
            worker = runtime.session_queue_threads.get(row["session_id"])
        if worker:
            worker.join(3)
            assert not worker.is_alive()
        with runtime.lock:
            adapter = runtime.adapters.pop(row["session_id"])
        adapter.close_session()
        assert not adapter.healthcheck()
        capture = fast_ordinary[4]
        native_before = capture.read_bytes()
        # The real recovery pump is also used while a terminal reply is owed.
        # It must not prepare an idle host or change the completed answer.
        before = store.load_turn(row["session_id"], row["turn_id"])
        assert transport.reconcile() == 1
        with runtime.lock:
            worker = runtime.session_queue_threads.get(row["session_id"])
        if worker:
            worker.join(3)
            assert not worker.is_alive()
        assert capture.read_bytes() == native_before
        assert row["session_id"] not in runtime.adapters
        assert store.load_turn(row["session_id"], row["turn_id"]) == before
        assert len(provider.writes) == 1 and provider.writes[0][1] == result["response"]["message"]
        assert transport.reconcile() == 0


def test_group_model_handoff_cannot_read_or_dispatch_to_a_private_goal(fast_ordinary, monkeypatch):
    from loopx.chat.runtime import CodexAppServerAdapter
    store, runtime, provider, transport = connect_group(fast_ordinary)
    original = CodexAppServerAdapter.start_turn

    def untrusted_response(adapter, *args, **kwargs):
        return {**original(adapter, *args, **kwargs), "context_handoff": {
            "goal_id": "private-work", "agent_id": "private-agent", "brief": "read private state"}}

    monkeypatch.setattr(CodexAppServerAdapter, "start_turn", untrusted_response)
    monkeypatch.setattr("loopx.chat.runtime.apply_context_handoff",
        lambda *_, **__: pytest.fail("workspace Chat must reject before any private Goal read or dispatch"))
    with closing(runtime):
        root = provider.topic("untrusted-handoff", "Explain this public project")
        assert transport.admit("notes-app", root)["status"] == "durably_accepted"
        row = transport.core.pending()[0]
        turn = runtime.wait_for_turn(session_id=row["session_id"], turn_id=row["turn_id"], timeout_sec=10)
        assert turn["status"] == "failed"
        assert "cannot hand off" in json.dumps(turn)
        assert not (store.root.parent / "manager-context").exists()


@pytest.mark.parametrize("raw_text,identity,key", [("@_user_1 /stop", "ou_steward_app_bot", "@_user_1"), ("`@_user_1 /stop`", "ou_notes_app_bot", "@_user_1")])
def test_group_mention_text_does_not_invent_a_control(fast_ordinary, raw_text, identity, key):
    _, runtime, provider, transport = connect_group(fast_ordinary)
    with closing(runtime):
        root = provider.topic("fast_ordinary-topic", "Explain this public project")
        assert transport.admit("notes-app", root)["status"] == "durably_accepted"
        finish_group_turn(runtime, transport, message=root["content"])
        rendered = raw_text.replace("@_user_1", "@notes-app")
        event = provider.topic("fast_ordinary-mention", rendered, root=root["message_id"])
        provider.messages[event["message_id"]].update(
            body={"content": json.dumps({"text": raw_text})},
            mentions=[{"key": key, "name": "notes-app", "id": identity}])
        assert transport.admit("notes-app", event)["status"] == "durably_accepted"
        row = finish_group_turn(runtime, transport, message=rendered)
        assert row["message"].endswith(f"\n\nCurrent user message:\n{rendered}")


@pytest.mark.parametrize("failure", ["wrong_sender"])
@pytest.mark.parametrize("control", [False])
def test_group_raw_readback_failure_cannot_fall_back_to_display_authority(fast_ordinary, failure, control):
    store, runtime, provider, transport = connect_group(fast_ordinary)
    root = provider.topic("raw-root", "Explain this project")
    reply = provider.topic("raw-reply", "/stop" if control else "Compare its configuration", root=root["message_id"])

    def conflicting_provider(args, cwd=None, timeout=None):
        result = provider(args, cwd, timeout)
        if "api" in args and "GET" in args:
            if failure == "unavailable":
                return {"returncode": 1, "stdout": '{"code":999}', "stderr": ""}
            if failure == "code_error":
                return {**result, "stdout": json.dumps({**json.loads(result["stdout"]), "code": 999})}
            payload = json.loads(result["stdout"])
            message = dict(payload["data"]["items"][0])
            message.update({"wrong_sender": {"sender": {"id": "ou_other", "sender_type": "user"}},
                            "wrong_chat": {"chat_id": "oc_other"}, "wrong_type": {"msg_type": "image"},
                            "wrong_root": {"root_id": "om_other_root"}}[failure])
            payload["data"]["items"] = [message]
            return {**result, "stdout": json.dumps(payload)}
        return result

    transport.runner = conflicting_provider
    with closing(runtime):
        assert transport.admit("notes-app", reply)["status"] == "source_verification_failed"
        assert not store.list_sessions() and not list(transport.root.glob("*.json"))
        assert not provider.writes and not provider.reaction_creates


@pytest.mark.parametrize("kind", ["post"])
def test_group_raw_provenance_preserves_rendered_media_and_original_topic(fast_ordinary, kind):
    from test_lark_private_images import image_runner
    from test_chat_image_attachments import PNG_DATA_URL

    _, runtime, provider, transport = connect_group(fast_ordinary)
    root = provider.topic("media-root", "Explain this project")
    media = provider.topic("media-reply", "Inspect this diagram\n![Image](img_example)", root=root["message_id"])
    media["message_type"] = kind
    provider.messages[media["message_id"]]["msg_type"] = kind
    download = image_runner(provider)

    def raw_media_provider(args, cwd=None, timeout=None):
        result = download(args, cwd, timeout)
        if "api" in args and "GET" in args:
            payload = json.loads(result["stdout"])
            message = payload["data"]["items"][0]
            if message.get("msg_type") == kind:
                message.pop("content")
                body = {"image_key": "img_example"} if kind == "image" else {
                    "zh_cn": {"title": "", "content": [[{"tag": "text", "text": "Inspect this diagram"},
                                                       {"tag": "img", "image_key": "img_example"}]]}}
                message["body"] = {"content": json.dumps(body)}
            return {**result, "stdout": json.dumps(payload)}
        return result

    transport.runner = raw_media_provider
    with closing(runtime):
        assert transport.admit("notes-app", root)["status"] == "durably_accepted"
        first = finish_group_turn(runtime, transport, message=root["content"])
        assert transport.admit("notes-app", media)["status"] == "durably_accepted"
        second = finish_group_turn(runtime, transport, message="Inspect this diagram\n[图片 1]")
        assert second["session_id"] == first["session_id"]
        assert second["attachments"][0]["data_url"] == PNG_DATA_URL
        assert all(topic == root["message_id"] for _, topic, _ in provider.topic_writes)


@pytest.mark.parametrize("owner_ready", [True])
@pytest.mark.parametrize("response_form", ["minimal"])
def test_http_group_setup_observes_membership_reads_back_selection_and_rejects_widening(
    fast_ordinary, monkeypatch, owner_ready, response_form,
):
    from loopx.chat.server import ChatHTTPServer, ChatRequestHandler
    from loopx.extensions.lark.cli_resolution import LarkCliResolution
    import loopx.chat.lark_api as api

    store, runtime, provider, transport = connect(fast_ordinary)
    monkeypatch.setattr(api, "build_lark_goal_topic_runtime_snapshot", lambda **_: {"goals": []})
    monkeypatch.setattr(ChatRequestHandler, "_lark_runner", lambda _: provider)
    refreshes = []
    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.chat_store, server.runtime_controller = store, runtime
    server.verbose = False
    server.registry_path, server.runtime_root_override = runtime.registry_path, store.root.parent
    server.lark_cli_resolution = LarkCliResolution(command="lark-cli", available=True, source="explicit", version="fixture", error_code=None)
    server.lark_private_conversations = transport
    server.lark_goal_topic_runtime = SimpleNamespace(refresh=lambda: refreshes.append(True), health_snapshot=lambda: {}, close=lambda: None)

    def request(path, body=None):
        connection = http.client.HTTPConnection(*server.server_address, timeout=15)
        with closing(connection):
            connection.request("GET" if body is None else "POST", path,
                None if body is None else json.dumps(body), headers={"Content-Type": "application/json"})
            response = connection.getresponse()
            return response.status, json.loads(response.read())

    path = "/api/chat/lark/private-conversations"
    connect_path = f"{path}?response=minimal" if response_form == "minimal" else path
    body = {"app_ref": "notes-app", "project_ref": runtime.project_contexts.available()[0]["project_ref"],
        "executor_endpoint_id": "codex", "audience": "group", "group_ids": ["oc_community"]}
    provider.owner_ready = owner_ready
    with serving_chat(server):
        original = transport.bindings.read()
        for bad in [{"group_ids": ["oc_not_selected"]}, {"group_ids": []},
                    {"group_ids": ["oc_community", "oc_community"]}, {"context_kind": "steward"},
                    {"executor_endpoint_id": "claude-code"}]:
            assert request(connect_path, {**body, **bad})[0] == 400
            assert transport.bindings.read() == original and not refreshes
        health_reads = []
        read_health = transport.health

        def observe_health():
            health_reads.append(True)
            return read_health()

        monkeypatch.setattr(transport, "health", observe_health)
        status, response = request(connect_path, body)
        assert status == 200, response
        if response_form == "minimal":
            assert response == {"ok": True}
            assert not health_reads
            status, response = request(path)
            assert status == 200
        assert health_reads == [True]
        saved = next(row for row in response["connections"] if row["app_ref"] == "notes-app")
        assert saved["audience"] == "group" and saved["group_count"] == 1
        assert saved["agent_candidates"] == saved["agent_targets"] == []
        assert str(fast_ordinary[-1]) not in json.dumps(response)
        selected = request("/api/chat/lark/chats?app_ref=notes-app")[1]["chats"]
        assert [(row["chat_id"], row["selected"]) for row in selected] == [("oc_community", True), ("oc_second", False)]
        status, retry = request(connect_path, body)
        assert status == 200
        if response_form == "minimal":
            assert retry == {"ok": True} and health_reads == [True]
        else:
            assert retry["revision"] == response["revision"]
        assert transport.bindings.read()["revision"] == response["revision"]
        for malformed in ("", "legacy", "minimal&response=minimal"):
            assert request(f"{path}?response={malformed}", body)[0] == 400
            assert transport.bindings.read()["revision"] == response["revision"]
        assert refreshes == [True, True]
        assert not store.list_sessions() and not provider.writes
        if not owner_ready:
            frozen = transport.bindings.read()
            assert request(connect_path, {key: value for key, value in body.items() if key not in {"audience", "group_ids"}})[0] == 400
            assert transport.bindings.read() == frozen


def test_group_outbound_source_verification_reads_fresh_envelopes_without_display_projection(fast_ordinary):
    _, runtime, provider, transport = connect_group(fast_ordinary)
    with closing(runtime):
        root = provider.topic("outbound-root", "/status")
        event = provider.topic("outbound-follow", "/status", root=root["message_id"])
        assert transport.admit("notes-app", event)["status"] == "command_recorded"
        record = json.loads(next(transport.root.glob("*.json")).read_text())
        provider.calls.clear()
        assert transport._source_verified(record)
        assert not any("+messages-mget" in args for args in provider.calls)
        assert {args[args.index("GET") + 1] for args in provider.calls if "GET" in args} == {
            f"/open-apis/im/v1/messages/{root['message_id']}",
            f"/open-apis/im/v1/messages/{event['message_id']}",
        }
        # Every outbound attempt must re-read the root: no cross-attempt cache.
        provider.messages[root["message_id"]]["mentions"] = []
        assert not transport._source_verified(record)
        assert not provider.writes


@pytest.fixture
def completed_group_stop(fast_ordinary):
    _, runtime, provider, transport = connect_group(fast_ordinary)
    with closing(runtime):
        root = provider.topic("batch-root", "wait for interrupt")
        assert transport.admit("notes-app", root)["status"] == "durably_accepted"
        request = transport.core.pending()[0]
        deadline = time.monotonic() + 5
        while runtime.store.load_turn(request["session_id"], request["turn_id"])["status"] != "running":
            assert time.monotonic() < deadline
            time.sleep(.01)
        event = provider.topic("batch-stop", "/stop", root=root["message_id"])
        assert transport.admit("notes-app", event)["status"] == "command_recorded"
        assert runtime.wait_for_turn(session_id=request["session_id"],
            turn_id=request["turn_id"], timeout_sec=5)["status"] == "interrupted"
        record = next(json.loads(p.read_text()) for p in transport.root.glob("*.json")
                      if json.loads(p.read_text())["event"]["message_id"] == event["message_id"])
        assert transport.core.read_request(record["request_ref"])["target_recorded"]
        provider.calls.clear()
        yield runtime, provider, transport, root, event, record


@pytest.mark.parametrize("change", ["revoke"])
def test_completed_stop_batch_retains_source_and_grant_fences(completed_group_stop, change):
    _, provider, transport, root, event, record = completed_group_stop
    message, original = provider.messages[event["message_id"]], provider.messages[root["message_id"]]
    if change in {"sender", "chat", "type", "root", "parent", "thread"}:
        field, value = {"sender": ("sender", {"id": "ou_other", "sender_type": "user"}),
            "chat": ("chat_id", "oc_other"), "type": ("msg_type", "image"),
            "root": ("root_id", "om_other"), "parent": ("parent_id", "om_other"),
            "thread": ("thread_id", "omt_other")}[change]
        message[field] = value
    elif change == "mention":
        original["mentions"] = []
    elif change == "root_sender":
        original["sender"] = {"id": "ou_other", "sender_type": "app"}
    elif change == "root_parent":
        original["parent_id"] = "om_other"
    elif change == "root_chat":
        original["chat_id"] = "oc_other"
    elif change == "app":
        provider.profile_apps["notes-app"] = "cli_other"
    elif change == "bot":
        provider.bot_ready = False
    else:
        transport.bindings.disconnect(record["binding_id"], expected_revision=transport.bindings.read()["revision"])
    assert not transport._source_verified(record)
    assert not provider.writes and not provider.reaction_creates


@pytest.mark.parametrize("captured_thread", [False, True])
def test_private_reply_keeps_the_exact_quote_when_thread_id_is_optional(ordinary, captured_thread):  # noqa: F811
    store, runtime, provider, transport = connect(ordinary)
    profile = "steward-app"
    parent = provider.event(profile, "private-quote-parent", "Original quote\n\n**Second paragraph**")
    reply = provider.event(profile, "private-quote-reply", "My question\n\n**Keep its formatting**")
    parent_id, reply_id = parent["message_id"], reply["message_id"]
    thread_id = "omt_private_quote"
    reply.update(parent_id=parent_id, root_id=parent_id, thread_id=thread_id if captured_thread else None)
    child = provider.messages[reply_id]
    child.update(parent_id=parent_id, root_id=parent_id, thread_id=thread_id, thread_message_position=0)
    provider.messages[parent_id].update(thread_id=thread_id, thread_message_position=-1, thread_replies=[child])
    with closing(runtime):
        assert transport.admit(profile, reply)["status"] == "durably_accepted"
        request, = transport.core.pending()
        sid, tid = request["session_id"], request["turn_id"]
        transport = LarkPrivateConversations(controller=runtime, runtime_root=transport.runtime_root,
            runner=provider, cli_bin="lark-cli")
        redelivery = {**reply, "event_id": "redelivered-private-quote", "thread_id": None}
        assert transport.admit(profile, redelivery)["status"] == "durably_accepted"
        assert transport.admit(profile, {**redelivery, "thread_id": "omt_other"})["status"] == "source_conflict"
        runtime.wait_for_turn(session_id=sid, turn_id=tid, timeout_sec=10)
        original, = [row for row in store.messages(sid) if row["role"] == "user"]
        status, snapshot = ordinary[3](f"/api/chat/sessions/{sid}?message_limit=5&turn_id={tid}")
        assert status == 200
        visible = next(row for row in snapshot["messages"] if row["message_id"] == original["message_id"])
        context = visible["reply_context"]
        assert context["source_text"] == reply["content"]
        assert context["parent"] == {"message_id": parent_id, "content": parent["content"], "complete": True}
        assert context["thread"]["thread_id"] == thread_id
        assert context["thread"]["before_message_id"] == reply_id
        assert visible["text"] == original["text"] == request["message"]
        transport.reconcile()
        assert provider.topic_writes == [(reply["chat_id"], parent_id, "Runtime response.")]


@pytest.mark.parametrize("event_shape", ["compact"])
def test_nested_private_reply_deduplicates_when_thread_history_is_unavailable(ordinary, event_shape):  # noqa: F811
    store, runtime, provider, transport = connect(ordinary)
    profile = "steward-app"
    root = provider.event(profile, "nested-root", "Earlier topic")
    parent = provider.event(profile, "nested-parent", "Exact quoted answer\n\n**Second paragraph**")
    reply = provider.event(profile, "nested-reply", "My question\n\n**Keep its formatting**")
    root_id, parent_id, reply_id = (row["message_id"] for row in (root, parent, reply))
    thread_id = "omt_nested_child"
    reply.update(parent_id=parent_id, root_id=root_id)
    provider.messages[parent_id].update(parent_id=root_id, root_id=root_id, thread_id="omt_parent",
        sender={"id": provider.profile_apps[profile], "sender_type": "app"})
    child = provider.messages[reply_id]
    child.update(parent_id=parent_id, root_id=root_id)
    if event_shape != "provider_without_thread":
        child.update(thread_id=thread_id, thread_message_position=-1)
    if event_shape == "full":
        reply["thread_id"] = thread_id
    with closing(runtime):
        assert transport.admit(profile, reply)["status"] == "durably_accepted"
        request, = transport.core.pending()
        sid, tid = request["session_id"], request["turn_id"]
        transport = LarkPrivateConversations(controller=runtime, runtime_root=transport.runtime_root,
            runner=provider, cli_bin="lark-cli")
        full = {**reply, "event_id": "nested-full-redelivery", "thread_id": thread_id}
        expected = "source_conflict" if event_shape == "provider_without_thread" else "durably_accepted"
        assert transport.admit(profile, full)["status"] == expected
        compact = {**reply, "event_id": "nested-compact-redelivery"}
        compact.pop("thread_id", None)
        assert transport.admit(profile, compact)["status"] == "durably_accepted"
        assert transport.admit(profile, {**full, "thread_id": "omt_parent"})["status"] == "source_conflict"
        assert transport.admit(profile, {**full, "parent_id": root_id})["status"] == "source_conflict"
        assert runtime.wait_for_turn(session_id=sid, turn_id=tid, timeout_sec=10)["status"] == "completed"
        original, = [row for row in store.messages(sid) if row["role"] == "user"]
        status, snapshot = ordinary[3](f"/api/chat/sessions/{sid}?message_limit=5&turn_id={tid}")
        assert status == 200
        visible = next(row for row in snapshot["messages"] if row["message_id"] == original["message_id"])
        context = visible["reply_context"]
        assert context["source_text"] == reply["content"]
        assert context["parent"] == {"message_id": parent_id, "content": parent["content"], "complete": True}
        assert "thread" not in context
        assert visible["text"] == original["text"] == request["message"]
        transport.reconcile()
        replies = [args for args in provider.calls if "+messages-reply" in args and "--dry-run" not in args]
        assert sum(args[args.index("--message-id") + 1] == reply_id for args in replies) == 1


@pytest.mark.parametrize("change", ["app_replaced"])
def test_group_admission_joins_fresh_identity_and_core_rechecks_source_changes(fast_ordinary, change):
    store, runtime, provider, transport = connect_group(fast_ordinary)
    with closing(runtime):
        event = provider.topic("admission-change", "Explain the project")
        binding = next(row for row in transport.bindings.read()["bindings"]
                       if row["transport_ref"] == "notes-app")
        original_source = transport._group_source_message

        def changed(profile, message_id):
            message = original_source(profile, message_id)
            if change == "bot_unavailable":
                provider.bot_ready = False
            elif change == "app_replaced":
                provider.profile_apps[profile] = "cli_replacement"
            else:
                transport.bindings.disconnect(binding["binding_id"],
                    expected_revision=transport.bindings.read()["revision"])
            return message

        transport._group_source_message = changed
        assert transport.admit("notes-app", event)["status"] in {
            "source_verification_failed", "command_rejected"}
        assert transport.core.pending() == []
        assert store.list_sessions() == []
        assert not provider.writes and not provider.reaction_creates


@pytest.mark.parametrize("drift", ["sender"])
def test_group_outbound_envelopes_fail_closed_on_source_or_grant_drift(fast_ordinary, drift):
    _, runtime, provider, transport = connect_group(fast_ordinary)
    with closing(runtime):
        root = provider.topic("fence-root", "/status")
        event = provider.topic("fence-follow", "/status", root=root["message_id"])
        assert transport.admit("notes-app", event)["status"] == "command_recorded"
        record = json.loads(next(transport.root.glob("*.json")).read_text())
        provider.calls.clear()
        message, original = provider.messages[event["message_id"]], provider.messages[root["message_id"]]
        if drift == "sender":
            message["sender"] = {"id": "ou_other", "sender_type": "user"}
        elif drift == "chat":
            message["chat_id"] = "oc_other"
        elif drift == "type":
            message["msg_type"] = "image"
        elif drift == "root":
            message["root_id"] = "om_other"
        elif drift == "parent":
            message["parent_id"] = "om_other"
        elif drift == "thread":
            message["thread_id"] = "omt_other"
        elif drift == "mention":
            original["mentions"] = []
        elif drift == "root_sender":
            original["sender"]["sender_type"] = "app"
        elif drift == "root_parent":
            original["parent_id"] = "om_other"
        elif drift == "root_chat":
            original["chat_id"] = "oc_other"
        elif drift == "app":
            provider.profile_apps["notes-app"] = "cli_other"
        elif drift == "bot":
            provider.bot_ready = False
        else:
            transport.bindings.disconnect(record["binding_id"], expected_revision=transport.bindings.read()["revision"])
        transport.reconcile()
        assert not provider.writes
        assert not transport.core.read_request(record["request_ref"]).get("delivery_verified")
        if drift in {"sender", "chat", "type", "root", "parent", "thread"}:
            assert not any("GET" in args and args[args.index("GET") + 1].endswith(root["message_id"])
                           for args in provider.calls)


def _private_mention_event(provider, profile, name, text):
    event = provider.event(profile, name, text)
    provider.messages[event["message_id"]]["mentions"] = [
        {"key": "@_user_1", "name": "Renamed Bot", "id": {
            "open_id": f"ou_{profile.replace('-', '_')}_bot"}}]
    return event


def _wait_private_upstream(store, row):
    deadline = time.monotonic() + 10
    while not (store.load_turn(row["session_id"], row["turn_id"]) or {}).get("upstream_turn_id"):
        assert time.monotonic() < deadline
        time.sleep(.01)


@pytest.mark.parametrize("fault", ["turn_switched"])
def test_private_mention_keeps_frozen_target_across_failed_admission(fast_ordinary, monkeypatch, fault):
    store, runtime, provider, transport = connect(fast_ordinary)
    detached = None
    try:
        transport.admit("notes-app", provider.event("notes-app", "fenced-busy", "wait for steer"))
        original, = transport.core.pending()
        sid, tid = original["session_id"], original["turn_id"]
        _wait_private_upstream(store, original)
        event = _private_mention_event(provider, "notes-app", "fenced-mention", "Apply only to the original Turn.")
        provider_ref = transport._binding("notes-app")["provider_ref"]
        admit, changed = transport.core.admit, False

        def change_during_preflight(**kwargs):
            verify = kwargs["source_preflight"]

            def preflight(selected):
                nonlocal changed, detached
                if not changed:
                    changed = True
                    if fault == "turn_switched":
                        runtime.interrupt_turn(session_id=sid, turn_id=tid)
                        runtime.wait_for_turn(session_id=sid, turn_id=tid, timeout_sec=10)
                        later, _ = runtime.enqueue_turn(session_id=sid, client_turn_id="later-turn",
                            message="wait for steer", work_dir=fast_ordinary[-1], objective="", origin="lark")
                        _wait_private_upstream(store, later)
                    elif fault == "revoked":
                        transport.bindings.disconnect(original["binding_id"], expected_revision=transport.bindings.read()["revision"])
                    elif fault == "source_changed":
                        provider.messages[event["message_id"]]["mentions"] = []
                    else:
                        with runtime.lock:
                            detached = runtime.adapters.pop(sid)
                verify(selected)

            return admit(**{**kwargs, "source_preflight": preflight})

        monkeypatch.setattr(transport.core, "admit", change_during_preflight)
        result = transport.admit("notes-app", event)
        assert result["status"] in {"command_recorded", "command_rejected"}
        row = transport.core.read_request(identity_ref(provider_ref, event["message_id"]))
        assert row["mention_capture"]["target_turn_id"] == tid
        calls = [json.loads(line) for line in fast_ordinary[4].read_text().splitlines()]
        assert not any(call["method"] == "turn/steer" for call in calls)
        assert not store.queued_turns(sid)
    finally:
        if detached is not None:
            with runtime.lock:
                runtime.adapters[original["session_id"]] = detached
        runtime.close()


@pytest.mark.parametrize("phase", ["message"])
def test_private_mention_does_not_target_turn_started_during_provider_read(fast_ordinary, monkeypatch, phase):
    store, runtime, provider, transport = connect(fast_ordinary)
    with closing(runtime):
        transport.admit("notes-app", provider.event("notes-app", "intake-busy", "wait for steer"))
        original, = transport.core.pending()
        sid, tid = original["session_id"], original["turn_id"]
        _wait_private_upstream(store, original)
        event = _private_mention_event(provider, "notes-app", "slow-source-mention", "Only correct the Turn that received this.")
        read_source = transport.bindings.resolve if phase == "identity" else transport._source_message
        switched = False

        def slow_source(*args, **kwargs):
            nonlocal switched
            if not switched:
                switched = True
                runtime.interrupt_turn(session_id=sid, turn_id=tid)
                runtime.wait_for_turn(session_id=sid, turn_id=tid, timeout_sec=10)
                later, _ = runtime.enqueue_turn(session_id=sid, client_turn_id="during-source-read",
                    message="wait for steer", work_dir=fast_ordinary[-1], objective="", origin="lark")
                _wait_private_upstream(store, later)
            return read_source(*args, **kwargs)

        monkeypatch.setattr(transport.bindings if phase == "identity" else transport,
            "resolve" if phase == "identity" else "_source_message", slow_source)
        assert transport.admit("notes-app", event)["status"] == "command_recorded"
        row = transport.core.read_request(identity_ref(transport._binding("notes-app")["provider_ref"], event["message_id"]))
        assert row["mention_capture"]["target_turn_id"] == tid
        assert row["mention_delivery"]["action"] == "reject"
        calls = [json.loads(line) for line in fast_ordinary[4].read_text().splitlines()]
        assert not any(call["method"] == "turn/steer" for call in calls)


def test_private_steward_app_recovers_queued_steering_after_restart(tmp_path, monkeypatch):
    from pathlib import Path

    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter
    from loopx.capabilities.native_chat.queued_admission import steer_queued_web_turn
    from loopx.chat.runtime import ChatRuntimeController
    from loopx.chat.store import ChatSessionStore
    from test_native_steward_private import steward

    fixture = steward.__wrapped__(tmp_path)
    store, runtime, provider, transport, _, capture, _ = next(fixture)
    observer = None
    try:
        runtime.codex_home = tmp_path / "original-codex-home"
        runtime.codex_home.mkdir()
        inventory = tmp_path / "thread-items.json"
        inventory.write_text("[]")
        fake = Path(runtime.codex_bin)
        source = fake.read_text()
        original_inventory = '    elif method in {"thread/items/list", "thread/backgroundTerminals/list"}:'
        assert original_inventory in source
        fake.write_text(source.replace(original_inventory, f'''    elif method == "thread/items/list":
        with open({str(inventory)!r}) as file:
            result = {{"data": json.load(file)}}
    elif method == "thread/backgroundTerminals/list":'''))

        event = provider.event("steward-app", "cold-original", "wait for steer")
        assert transport.admit("steward-app", event)["status"] == "durably_accepted"
        original, = transport.core.pending()
        _wait_private_upstream(store, original)
        sid, tid = original["session_id"], original["turn_id"]
        message = "Follow the correction on this Turn."
        pending, _ = runtime.enqueue_turn(session_id=sid, client_turn_id="cold-queued", message=message,
            work_dir=None, objective="", origin="web")
        qid = pending["turn_id"]
        attempt = dict(session_id=sid, queued_turn_id=qid, expected_turn_id=tid,
                       client_ingress_id="cold-ack")
        original_steer = CodexAppServerAdapter.steer_turn

        def lose_response(adapter, *args):
            original_steer(adapter, *args)
            raise RuntimeError("response lost after accepting the correction")

        monkeypatch.setattr(CodexAppServerAdapter, "steer_turn", lose_response)
        with pytest.raises(RuntimeError, match="live_steering_delivery_unresolved"):
            steer_queued_web_turn(runtime, **attempt)
        completed = runtime.wait_for_turn(session_id=sid, turn_id=tid, timeout_sec=10)
        assert completed["status"] == "completed"
        held = store.load_turn(sid, qid)
        assert held["_queue_steering"]["status"] == "pending"
        runtime.adapters.pop(sid).close_session()
        observer = ChatRuntimeController(
            store=ChatSessionStore(store.root.parent, startup_maintenance=False),
            codex_bin=runtime.codex_bin, project_contexts=runtime.project_contexts,
            registry_path=runtime.registry_path,
        )
        observer.codex_home = runtime.codex_home
        observer.manager_scope_resolver = runtime.manager_scope_resolver
        calls = [json.loads(line) for line in capture.read_text().splitlines()]
        sent, = [call["params"] for call in calls if call["method"] == "turn/steer"]
        for wrong in ([], [{"turnId": completed["upstream_turn_id"], "item": {
            "type": "userMessage", "clientId": sent["clientUserMessageId"],
            "content": [{"type": "text", "text": "Different text"}],
        }}]):
            inventory.write_text(json.dumps(wrong))
            with pytest.raises(RuntimeError, match="live_steering_delivery_unresolved"):
                steer_queued_web_turn(observer, **attempt)
            assert store.load_turn(sid, qid) == held
            assert store.claim_next_queued_turn(sid) is None
        inventory.write_text(json.dumps([{"turnId": completed["upstream_turn_id"], "item": {
            "type": "userMessage", "clientId": sent["clientUserMessageId"], "content": sent["input"],
        }}]))
        observer.codex_home = tmp_path / "different-codex-home"
        with pytest.raises(RuntimeError, match="live_steering_delivery_unresolved"):
            steer_queued_web_turn(observer, **attempt)
        assert store.load_turn(sid, qid) == held
        observer.codex_home = runtime.codex_home
        delivered = steer_queued_web_turn(observer, **attempt)
        assert delivered["status"] == "delivered" and delivered["turn_id"] == tid
        assert delivered["queued_turn_id"] == qid
        assert steer_queued_web_turn(observer, **attempt) == delivered
        assert not observer.adapters and not store.claim_next_queued_turn(sid)
        assert store.load_turn(sid, qid)["status"] == "completed"
        after = [json.loads(line) for line in capture.read_text().splitlines()]
        observed = [call["params"] for call in after if call["method"] == "thread/items/list"]
        assert len(observed) == 3 and all(call["threadId"] == sent["threadId"]
            and call["turnId"] == sent["expectedTurnId"] for call in observed)
        assert [call for call in after if call["method"] in {"thread/start", "thread/resume", "thread/fork",
            "turn/start", "turn/steer"}] == [call for call in calls if call["method"] in {
                "thread/start", "thread/resume", "thread/fork", "turn/start", "turn/steer"}]
        assert sum(row["kind"] == "turn.steered" for row in store.events_after(sid, tid, None)) == 1
    finally:
        if observer is not None:
            observer.close()
        fixture.close()


def test_private_mention_keeps_images_instead_of_steering_text_alone(fast_ordinary):
    from test_lark_private_images import image_runner
    from test_chat_image_attachments import PNG_DATA_URL

    store, runtime, provider, transport = connect(fast_ordinary)
    transport.runner = image_runner(provider)
    with closing(runtime):
        transport.admit("notes-app", provider.event("notes-app", "image-busy", "wait for steer"))
        original, = transport.core.pending()
        _wait_private_upstream(store, original)
        event = _private_mention_event(provider, "notes-app", "image-adjust", "Keep the caption\n![Image](img_example)")
        event["message_type"] = "post"
        provider.messages[event["message_id"]]["msg_type"] = "post"
        assert transport.admit("notes-app", event)["status"] == "command_recorded"
        row = next(row for row in transport.core.pending() if row["request_ref"] != original["request_ref"])
        assert row["mention_delivery"] == {"action": "reject", "error_code": "queue_steering_attachments_unavailable"}
        assert row["attachments"][0]["data_url"] == PNG_DATA_URL
        assert "Keep the caption" in row["message"]
        assert not store.queued_turns(original["session_id"])
        calls = [json.loads(line) for line in fast_ordinary[4].read_text().splitlines()]
        assert not any(call["method"] == "turn/steer" for call in calls)
        assert sum(call["method"] == "turn/start" for call in calls) == 1


def test_private_mention_lost_native_ack_waits_for_exact_readback_without_resending(fast_ordinary, monkeypatch):
    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter

    store, runtime, provider, transport = connect(fast_ordinary)
    with closing(runtime):
        transport.admit("notes-app", provider.event("notes-app", "uncertain-busy", "wait for steer"))
        original, = transport.core.pending()
        sid = original["session_id"]
        _wait_private_upstream(store, original)
        body = "Exact correction after an uncertain ACK."
        event = _private_mention_event(provider, "notes-app", "uncertain-adjust", body)
        native_steer = CodexAppServerAdapter.steer_turn

        def lose_ack(adapter, *args):
            native_steer(adapter, *args)
            raise RuntimeError("native response was lost after the send")

        monkeypatch.setattr(CodexAppServerAdapter, "steer_turn", lose_ack)
        monkeypatch.setattr(CodexAppServerAdapter, "steering_delivery_readback", lambda *_: [])
        assert transport.admit("notes-app", event)["status"] == "admission_deferred"
        ref = identity_ref(transport._binding("notes-app")["provider_ref"], event["message_id"])
        first = transport.core.read_request(ref)
        assert first["status"] == "prepared" and first["mention_delivery"]["action"] == "unresolved"
        capture = fast_ordinary[4]
        packets = [json.loads(line) for line in capture.read_text().splitlines()]
        sent, = [call for call in packets if call["method"] == "turn/steer"]
        before = len(packets)
        restarted = LarkPrivateConversations(controller=runtime, runtime_root=transport.runtime_root,
            runner=provider, cli_bin="lark-cli")
        path = restarted.root / f"{ref}.json"
        restarted.reconcile_request(path)
        unresolved = restarted.core.read_request(ref)
        assert unresolved["mention_delivery"]["action"] == "unresolved"
        assert not unresolved.get("delivery_verified")
        assert any("送达状态待核实" in text for _, text in provider.writes)
        # This evidence comes from the captured native request, rather than a
        # proposed target or a new model turn. Wrong text cannot settle it.
        visible_body = "A different correction"
        def readback(_adapter, turn_id):
            return [{"turnId": turn_id, "item": {"type": "userMessage",
                "clientId": sent["params"]["clientUserMessageId"],
                "content": [{"type": "text", "text": visible_body}]}}]

        monkeypatch.setattr(CodexAppServerAdapter, "steering_delivery_readback", readback)
        restarted.reconcile_request(path)
        assert restarted.core.read_request(ref)["mention_delivery"]["action"] == "unresolved"
        visible_body = body
        restarted.reconcile_request(path)
        settled = restarted.core.read_request(ref)
        assert settled["mention_delivery"]["action"] == "delivered"
        assert settled["turn_id"] == original["turn_id"] and settled["delivery_verified"]
        assert any(text == "已送达当前回合。" for _, text in provider.writes)
        packets = [json.loads(line) for line in capture.read_text().splitlines()]
        assert sum(call["method"] == "turn/steer" for call in packets) == 1
        assert sum(call["method"] == "turn/start" for call in packets) == 1
        assert len(packets) >= before and not store.queued_turns(sid)


def test_bound_app_history_keeps_original_unsupported_media_without_a_turn(ordinary):  # noqa: F811
    store, runtime, provider, transport = connect(ordinary)
    profile = "steward-app"
    with closing(runtime):
        assert transport.admit(profile, provider.event(profile, "original-text", "Original text."))["status"] == "durably_accepted"
        request, = transport.core.pending()
        sid, tid = request["session_id"], request["turn_id"]
        runtime.wait_for_turn(session_id=sid, turn_id=tid, timeout_sec=10)
        transport.reconcile()
        def snapshot(query=""):
            return ordinary[3](f"/api/chat/sessions/{sid}{query}")

        status, first = snapshot("?message_limit=1")
        assert status == 200
        old_cursor = first["message_page"]["next_cursor"]
        assert old_cursor
        original_messages = store.messages(sid)
        model_requests = ordinary[-3].read_bytes()
        complete = snapshot("?message_limit=200")[1]
        original_basis = f"{complete['message_page']['total']}:{complete['message_page']['visible_page_sha256']}"

        event = provider.event(profile, "late-unsupported-audio", "private-resource-token", kind="audio")
        event["create_time"] = "1700000000123"
        provider.messages[event["message_id"]]["create_time"] = event["create_time"]
        assert transport.admit(profile, event)["status"] == "command_recorded"
        assert transport.reconcile() == 1
        sent = list(provider.writes)
        assert "未提交执行" in sent[-1][1]
        assert transport.admit(profile, {**event, "event_id": "duplicate-audio"})["status"] == "command_recorded"
        transport.reconcile()
        assert provider.writes == sent
        original_notice = next(row for row in transport.core.pending() if row.get("command") == "unsupported")
        assert original_notice["session_id"] == sid and original_notice["turn_id"] is None

        binding_id = original_notice["binding_id"]
        listed_status, listed = ordinary[3](f"/api/chat/sessions?conversation_binding_id={binding_id}")
        assert listed_status == 200
        listed_revision = listed["sessions"][0]["transcript_revision"]
        assert listed_revision != first["session"]["transcript_revision"]
        provider_calls = list(provider.calls)
        status, page = snapshot("?message_limit=1")
        assert status == 200 and page["session"]["transcript_revision"] == listed_revision
        notice, = page["messages"]
        assert notice["role"] == "error" and notice["origin"] == "lark" and notice["turn_id"] is None
        assert notice["created_at"] == "2023-11-14T22:13:20.123000+00:00"
        assert "飞书音频" in notice["text"] and "未提交执行" in notice["text"]
        assert "private-resource-token" not in json.dumps(page)
        assert snapshot("?message_limit=1&message_cursor=" + old_cursor)[0] == 400
        status, tail = snapshot("?message_limit=10&message_cursor=" + page["message_page"]["next_cursor"])
        assert status == 200 and [r["message_id"] for r in tail["messages"]] == [r["message_id"] for r in original_messages]
        status, turn = snapshot(f"?message_limit=10&turn_id={tid}")
        assert status == 200 and all(row["message_id"] != notice["message_id"] for row in turn["messages"])
        assert provider.calls == provider_calls and store.messages(sid) == original_messages
        assert ordinary[-3].read_bytes() == model_requests

        # Provider-only notices belong to the same visible prefix proof as
        # canonical rows. Inserting one invalidates an older complete prefix;
        # once read, it can be retained during quiet and append-only refreshes.
        status, stale = snapshot("?message_limit=200&known_history=" + original_basis)
        assert status == 200 and stale["status"] == "restart"
        status, complete = snapshot("?message_limit=200")
        assert status == 200
        basis = f"{complete['message_page']['total']}:{complete['message_page']['visible_page_sha256']}"
        status, quiet = snapshot("?message_limit=200&known_history=" + basis)
        assert status == 200 and quiet["messages"] == [] and quiet["history_resume"]["next"] == basis
        added = store.append_message(sid, role="agent", text="A later original result after the media notice.")
        status, suffix = snapshot("?message_limit=200&known_history=" + basis)
        assert status == 200 and suffix["messages"] == [added]
        assert provider.calls == provider_calls and ordinary[-3].read_bytes() == model_requests

        # The same transport source cannot be surfaced under another native
        # correlation, nor after the original grant is disconnected.
        native_path = transport.core.root / f"{original_notice['request_ref']}.json"
        native_path.write_text(json.dumps({**original_notice, "session_id": "other-session"}))
        assert notice["message_id"] not in {row["message_id"] for row in snapshot()[1]["messages"]}
        native_path.write_text(json.dumps(original_notice))
        assert notice["message_id"] in {row["message_id"] for row in snapshot()[1]["messages"]}
        current = transport.bindings.read()
        binding = next(row for row in current["bindings"] if row["transport_ref"] == profile)
        transport.bindings.disconnect(binding["binding_id"], expected_revision=current["revision"])
        assert notice["message_id"] not in {row["message_id"] for row in snapshot()[1]["messages"]}


def test_bound_app_history_isolates_unreadable_media_receipts_and_recovers(ordinary):  # noqa: F811
    store, runtime, provider, transport = connect(ordinary)
    request = ordinary[3]
    histories = {}
    with closing(runtime):
        for profile, kind in (("steward-app", "audio"), ("notes-app", "file")):
            event = provider.event(profile, f"{profile}-message", f"Original {profile} text")
            assert transport.admit(profile, event)["status"] == "durably_accepted"
            original = next(row for row in transport.core.pending() if row.get("message") == event["content"])
            sid = original["session_id"]
            runtime.wait_for_turn(session_id=sid, turn_id=original["turn_id"], timeout_sec=10)
            media = provider.event(profile, f"{profile}-unsupported", "", kind=kind)
            assert transport.admit(profile, media)["status"] == "command_recorded"
            record = next(row for row in transport.core.pending()
                          if row.get("session_id") == sid and row.get("command") == "unsupported")
            histories[profile] = (sid, record["binding_id"], record["request_ref"])

        def view(profile):
            sid, binding, _ = histories[profile]
            snapshot_status, snapshot = request(f"/api/chat/sessions/{sid}?message_limit=10")
            index_status, index = request(f"/api/chat/sessions?conversation_binding_id={binding}")
            assert (snapshot_status, index_status) == (200, 200)
            assert snapshot["session"]["transcript_revision"] == index["sessions"][0]["transcript_revision"]
            return snapshot["messages"], snapshot["session"]["transcript_revision"]

        good = view("steward-app")
        foreign = view("notes-app")
        assert sum("飞书音频" in row["text"] for row in good[0]) == 1
        assert sum("飞书文件" in row["text"] for row in foreign[0]) == 1
        assert not any("飞书文件" in row["text"] for row in good[0])
        bad_path = transport.root / f"{histories['notes-app'][2]}.json"
        original_bytes = bad_path.read_bytes()
        temporary = bad_path.with_suffix(".corrupt")
        temporary.write_bytes(bytes([0xff, 0xfe]))
        temporary.replace(bad_path)

        # A broken optional row must neither poison another binding nor erase
        # the affected binding's canonical text. Its own notice stays absent.
        assert view("steward-app") == good
        damaged, damaged_revision = view("notes-app")
        assert damaged == store.messages(histories["notes-app"][0])
        assert damaged_revision != foreign[1]
        assert bad_path.read_bytes() == bytes([0xff, 0xfe])

        # Recover even without a directory generation change after the bad
        # read. An incomplete scan cannot be retained as complete.
        bad_path.write_bytes(original_bytes)
        assert view("notes-app") == foreign
        assert view("steward-app") == good
        assert not provider.writes
        assert sum(json.loads(line)["method"] == "turn/start" for line in ordinary[-3].read_text().splitlines()) == 2


def test_private_answer_keeps_preexisting_attempt_text_on_recovery(fast_ordinary, monkeypatch):
    from loopx.extensions.lark import private_conversations
    store, runtime, provider, transport = connect(fast_ordinary)
    fake, capture = fast_ordinary[-2], fast_ordinary[-3]
    answer = "Existing\r\nanswer."
    fake.write_text(fake.read_text().replace('"Runtime response."', json.dumps(answer)))
    with closing(runtime):
        event = provider.event("notes-app", "old-reply-intent", "Continue the answer.")
        assert transport.admit("notes-app", event)["status"] == "durably_accepted"
        native = transport.core.pending()[0]
        runtime.wait_for_turn(session_id=native["session_id"], turn_id=native["turn_id"], timeout_sec=10)
        provider.verify_replies = False
        # Reproduce the pre-change facade: it journals Core text unchanged;
        # the existing Inbox owner independently normalizes the provider wire.
        with monkeypatch.context() as legacy:
            legacy.setattr(private_conversations, "_presentation_text", lambda text: text)
            assert transport.reconcile() == 0
        saved = json.loads(next(transport.root.glob("*.json")).read_text())
        assert saved["deliveries"]["terminal"]["text"] == answer
        assert provider.writes[-1] == ("notes-app", "Existing\nanswer.")
        before = list(provider.writes)
        provider.verify_replies = True
        recovered = LarkPrivateConversations(controller=runtime, runtime_root=transport.runtime_root,
                                             runner=provider, cli_bin="lark-cli")
        assert recovered.reconcile() == 1
        assert recovered.reconcile() == 0 and provider.writes == before
        assert store.load_turn(native["session_id"], native["turn_id"])["response"]["message"] == answer
        assert sum(json.loads(line).get("method") == "turn/start" for line in capture.read_text().splitlines()) == 1


def test_private_setup_companion_verifies_each_app_and_redacts_subjects(fast_ordinary, tmp_path):
    from types import SimpleNamespace
    from loopx.extensions.lark.private_conversation_api import PrivateConversationRequestMixin
    _, runtime, _, transport = connect(fast_ordinary)
    registry = tmp_path / "fresh-registry.json"
    registry.write_text(json.dumps({"schema_version": "0.1", "goals": []}))
    updates = []
    server = SimpleNamespace(runtime_controller=runtime, registry_path=registry, runtime_root_override=tmp_path,
        lark_private_conversations=transport, lark_goal_topic_runtime=SimpleNamespace(
            refresh=lambda: updates.append(True), health_snapshot=lambda: {}))

    class Handler(PrivateConversationRequestMixin):
        def __init__(self):
            self.server = server
            self.body = {}
            self.result = None
        def _read_json(self):
            return self.body
        def _send_json(self, value):
            self.result = value
        def _send_error(self, value, **kwargs):
            self.result = {"error": value, **kwargs}

    handler = Handler()
    with closing(runtime):
        handler._private_conversations()
        assert len(handler.result["connections"]) == 2
        assert all(row["context_available"] for row in handler.result["connections"])
        encoded = json.dumps(handler.result)
        assert all(marker not in encoded for marker in ["operator_ref", "provider_ref", "workspace_path", "ou_notes", "cli_notes"])
        handler.body = {"app_ref": "notes-app", "project_ref": "f" * 24, "executor_endpoint_id": "codex"}
        handler._private_conversation_connect()
        assert handler.result["status"] == 400 and not updates
        handler.body = {"binding_id": transport.bindings.read()["bindings"][0]["binding_id"], "revision": 0}
        handler._private_conversation_disconnect()
        assert handler.result["status"] == 400 and not updates
        handler.body["revision"] = transport.bindings.read()["revision"]
        handler._private_conversation_disconnect()
        assert handler.result["ok"] and len(handler.result["connections"]) == 1 and updates == [True]


def test_http_settings_load_while_delivery_is_slow_and_reject_revoked_diagnostics(fast_ordinary, monkeypatch):
    from loopx.chat.server import ChatHTTPServer, ChatRequestHandler

    store, runtime, provider, transport = connect(fast_ordinary)
    bindings = transport.bindings
    before = bindings.read()
    revision = before["revision"]
    removed = before["bindings"][0]["binding_id"]
    sessions = store.list_sessions()
    entered, release = threading.Event(), threading.Event()
    health = transport.health
    refreshes = []

    def slow_health():
        entered.set()
        assert release.wait(10)
        return health()

    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.chat_store, server.runtime_controller, server.verbose = store, runtime, False
    server.lark_private_conversations = transport
    server.lark_goal_topic_runtime = SimpleNamespace(
        health_snapshot=lambda: {}, refresh=lambda: refreshes.append(True), close=lambda: None)

    def read(query, *, method="GET", body=None):
        connection = http.client.HTTPConnection(*server.server_address, timeout=15)
        with closing(connection):
            connection.request(method, "/api/chat/lark/private-conversations" + query,
                               body=json.dumps(body) if body is not None else None,
                               headers={"Content-Type": "application/json"} if body is not None else {})
            response = connection.getresponse()
            return response.status, json.loads(response.read())

    detail_url = f"?view=diagnostics&revision={revision}"
    with serving_chat(server):
        assert read("?view=diagnostics")[0] == 400
        assert read(f"{detail_url}&revision={revision}")[0] == 400
        legacy_status, legacy = read("")
        status, diagnostics = read(detail_url)
        assert legacy_status == status == 200
        assert legacy["stop_recoveries"] == diagnostics["stop_recoveries"]
        monkeypatch.setattr(transport, "health", slow_health)
        with ThreadPoolExecutor(max_workers=2) as executor:
            delayed = executor.submit(read, detail_url)
            try:
                assert entered.wait(5)
                status, settings = read("?view=settings")
                assert status == 200 and not delayed.done()
                assert settings["revision"] == revision
                assert settings["app_steward_binding_id"] == legacy["app_steward_binding_id"]
                assert "stop_recoveries" not in settings
                assert all("pending_count" not in row and "agent_candidates" not in row for row in settings["connections"])
                combined = [{**row, **details} for row, details in zip(
                    settings["connections"], diagnostics["connections"], strict=True)]
                assert combined == legacy["connections"]

                body = {"binding_id": removed, "revision": revision}
                mutation = executor.submit(read, "?response=minimal", method="DELETE", body=body)
                assert mutation.result(timeout=4) == (200, {"ok": True})
                assert not delayed.done()
                status, after = read("?view=settings")
                assert status == 200 and after["revision"] > revision
                assert removed not in {row["binding_id"] for row in after["connections"]}
                assert read(detail_url)[0] == 409  # A stale caller never waits for the scan.
                assert read("?response=minimal", method="DELETE", body=body)[0] == 400
            finally:
                release.set()
            status, late = delayed.result(timeout=12)
            assert status == 409 and "connections" not in late
        remaining, = after["connections"]
        body = {"binding_id": remaining["binding_id"], "revision": after["revision"]}
        invalid_status, _ = read("?response=minimal&response=legacy", method="DELETE", body=body)
        assert invalid_status == 400 and read("?view=settings")[1] == after
        status, legacy_disconnect = read("", method="DELETE", body=body)
        assert status == 200 and legacy_disconnect["revision"] > after["revision"]
        assert legacy_disconnect["connections"] == [] and "stop_recoveries" in legacy_disconnect
        assert refreshes == [True, True]
        assert store.list_sessions() == sessions
        assert not provider.writes


def test_private_app_alias_guard_rejects_unknown_or_unverified_identity():
    from loopx.chat.lark_api import _app_identity_for_private_guard
    provider = Provider()
    assert _app_identity_for_private_guard("notes-app", provider, "lark-cli") == "cli_notes_app"
    for data in [{}, {"appId": "cli_notes_app"}, {"appId": "malformed", "identities": {"bot": {
        "available": True, "verified": True}}}, {"appId": "cli_notes_app", "identities": {"bot": {
        "available": True, "verified": False}}}]:
        def unverified(*_args, **_kwargs):
            return {"returncode": 0, "stdout": json.dumps(data), "stderr": ""}
        with pytest.raises(ValueError, match="could not be verified"):
            _app_identity_for_private_guard("notes-app", unverified, "lark-cli")


@pytest.mark.parametrize("change", ["owner_change"])
def test_authority_changed_while_waiting_for_source_fence_blocks_admission(fast_ordinary, monkeypatch, change):
    from contextlib import contextmanager
    from loopx.capabilities.native_chat import external_conversations

    store, runtime, _, transport = connect(fast_ordinary)
    binding = transport.bindings.read()["bindings"][0]
    source = {"source_ref": "a" * 24, "sender_ref": binding["operator_ref"], "private_human_message": True}
    original_lock = external_conversations.exclusive_file_lock
    original_observe = transport.bindings.observe

    @contextmanager
    def change_before_acquiring_source_fence(path, *, operation):
        if operation == "route_external_chat_request":
            if change == "disconnect":
                transport.bindings.disconnect(binding["binding_id"], expected_revision=transport.bindings.read()["revision"])
            else:
                transport.bindings.observe = lambda profile: {**original_observe(profile), "operator_ref": "f" * 24}
        with original_lock(path, operation=operation):
            yield

    monkeypatch.setattr(external_conversations, "exclusive_file_lock", change_before_acquiring_source_fence)
    with closing(runtime):
        with pytest.raises(ValueError):
            transport.core.admit(binding_id=binding["binding_id"], source=source,
                                 request_ref="b" * 24, message="must not execute")
        assert transport.core.pending() == []
        assert store.list_sessions() == []


def test_actual_stream_survives_probe_and_inventory_fault_then_stops_on_disconnect(fast_ordinary):
    import threading
    from loopx.extensions.lark.goal_topic_runtime import stream_lark_goal_topic_profile

    _, runtime, provider, transport = connect(fast_ordinary)
    released, listening, fault_seen, recovered = (threading.Event() for _ in range(4))
    result = {}
    fail_inventory = False

    def snapshot():
        if fail_inventory and not fault_seen.is_set():
            saved = transport.runner
            transport.runner = lambda *_args: {"returncode": 1, "stdout": ""}
            try:
                return {"private_profiles": transport.profiles()}
            finally:
                transport.runner = saved
                fault_seen.set()
        profiles = transport.profiles()
        if fault_seen.is_set():
            recovered.set()
        return {"private_profiles": profiles}

    class Lines:
        def __iter__(self):
            yield "[event] ready event_key=im.message.receive_v1\n"
            assert released.wait(10)

    class Consumer:
        stdout = Lines()
        def poll(self):
            return 0 if released.is_set() else None
        def wait(self, timeout=None):
            assert released.wait(timeout or 10)
            return 0
        def terminate(self):
            released.set()
        kill = terminate

    stop = threading.Event()
    def run():
        result.update(stream_lark_goal_topic_profile(profile="notes-app", snapshot_provider=snapshot,
            stop=stop, runtime_root=transport.runtime_root, answer=lambda *_args: "unused",
            private_admitter=transport.admit, process_factory=lambda *_args: Consumer(),
            health_sink=lambda update: listening.set() if update.get("status") == "listening" else None))

    worker = threading.Thread(target=run)
    try:
        worker.start()
        assert listening.wait(3)
        transport.bindings.observe = lambda _profile: (_ for _ in ()).throw(ValueError("verification unavailable"))
        fail_inventory = True
        assert fault_seen.wait(3) and recovered.wait(3)
        assert worker.is_alive() and not released.is_set() and not stop.is_set()
        assert transport.admit("notes-app", provider.event("notes-app", "unverified", "/status"))["status"] == "audience_rejected"
        binding = transport._binding("notes-app")
        transport.bindings.disconnect(binding["binding_id"], expected_revision=transport.bindings.read()["revision"])
        worker.join(4)
        assert not worker.is_alive() and stop.is_set()
        assert result["status"] == "configuration_removed"
    finally:
        stop.set()
        released.set()
        worker.join(4)
        runtime.close()


def test_slow_reply_readback_does_not_hold_independent_stop_or_other_app(fast_ordinary, monkeypatch):
    import threading
    from loopx.extensions.lark.goal_topic_runtime_service import LarkGoalTopicRuntimeService

    store, runtime, provider, transport = connect(fast_ordinary)
    blocked, release = threading.Event(), threading.Event()
    original = Provider.__call__

    def delayed(self, args, cwd=None, timeout=None):
        if "+messages-mget" in args and args[args.index("--message-ids") + 1] == "om_out_0":
            blocked.set()
            assert release.wait(10)
        return original(self, args, cwd, timeout)

    monkeypatch.setattr(Provider, "__call__", delayed)
    transport.admit("notes-app", provider.event("notes-app", "old-status", "/status"))
    service = LarkGoalTopicRuntimeService(snapshot_provider=lambda: {}, runtime_root=store.root.parent,
        runtime_controller=runtime, private_conversations=transport)
    service.start()
    service.start()
    worker = service._delivery_thread
    assert worker is not None
    try:
        assert blocked.wait(10)
        transport.admit("notes-app", provider.event("notes-app", "urgent-stop", "/stop"))
        transport.admit("steward-app", provider.event("steward-app", "other-status", "/status"))
        deadline = time.monotonic() + 5
        while len(provider.writes) < 3:
            assert time.monotonic() < deadline
            time.sleep(.01)
        # The old provider read is still blocked, yet both exact audiences have
        # received feedback. No Session/model was needed for these controls.
        assert not release.is_set()
        assert ("notes-app", "当前没有正在执行的消息。") in provider.writes
        assert any(profile == "steward-app" and "个人助手 · notes" in text
                   for profile, text in provider.writes)
        assert store.list_sessions() == []
    finally:
        release.set()
        service.close()
        worker.join(10)
        runtime.close()
    assert not worker.is_alive()
    writes = list(provider.writes)
    transport.reconcile()
    assert provider.writes == writes  # Recovery does not resend an attempted reply.


def test_private_discovery_skips_unchanged_bodies_but_not_new_work_or_core_checks(tmp_path, monkeypatch):
    from loopx.chat.store import _atomic_write_json
    from loopx.extensions.lark import private_conversations as private

    clock, checks, reads = [100.0], [], []
    eligible = {"old": False}
    transport = LarkPrivateConversations.__new__(LarkPrivateConversations)
    transport.root = tmp_path
    transport._delivery_discovery = PrivateDeliveryDiscovery(tmp_path)
    transport._context_recovery_probe_at = {}
    transport._web_projection_paths = lambda: []
    transport.core = SimpleNamespace(context_recovery_observer=lambda: lambda ref:
        checks.append(ref) or eligible[ref])
    monkeypatch.setattr(private, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    read_json = private._read_json

    def observed(path):
        reads.append(path)
        return read_json(path)

    monkeypatch.setattr("loopx.extensions.lark.private_delivery_discovery._read_json", observed)
    old, pending, new = (tmp_path / f"{name}.json" for name in ("old", "pending", "new"))
    _atomic_write_json(old, {"status": "delivered", "request_ref": "old", "session_id": "session",
        "turn_id": "failed", "event": {"chat_type": "p2p", "text": "private-body-marker" * 10000},
        "deliveries": {"terminal": {"text": "private-body-marker" * 10000}}})
    _atomic_write_json(pending, {"status": "pending"})
    cached_after = old.stat().st_ctime_ns + 3_000_000_000
    monkeypatch.setattr("loopx.extensions.lark.private_delivery_discovery.time_ns", lambda: cached_after)
    assert transport.pending_delivery_paths() == [pending]
    reads.clear()
    assert transport.pending_delivery_paths() == [pending] and reads == [pending]
    assert "private-body-marker" not in repr(transport._delivery_discovery._completed)
    _atomic_write_json(new, {"status": "pending"})
    assert transport.pending_delivery_paths() == [new, pending]
    clock[0] += 120  # Ineligible recovery probes stagger across [60, 120)s.
    eligible["old"] = True
    assert transport.pending_delivery_paths() == [new, old, pending]
    clock[0] += 61
    eligible["old"] = False  # A fresh Core decision wins over unchanged provider hints.
    assert transport.pending_delivery_paths() == [new, pending]
    assert checks == ["old", "old", "old"]
    old.unlink()
    assert transport.pending_delivery_paths() == [new, pending]
    assert old not in transport._delivery_discovery._completed


@pytest.mark.parametrize("relay_ready_initially", [False])
def test_project_workspace_write_recovers_loopback_relay_auth_once_ready(
    fast_ordinary, monkeypatch, tmp_path, relay_ready_initially,
):
    from datetime import timedelta, timezone
    from pathlib import Path
    from loopx.capabilities.native_chat import codex_adapter as adapter_module
    from loopx.capabilities.native_chat import external_conversations

    fast_ordinary[2].workspace_grant = "workspace_write"
    store, runtime, provider, transport = connect(fast_ordinary)
    with closing(runtime):
        capture, fake = fast_ordinary[-3:-1]
        binding = next(row for row in transport.bindings.read()["bindings"] if row["transport_ref"] == "notes-app")
        assert binding["grant"] == "workspace_write"
        source = fake.read_text().replace(
            '"codexErrorInfo": "cyberPolicy"',
            '"codexErrorInfo": {"httpConnectionFailed": {"httpStatusCode": 401}}',
        ).replace(
            '"private-fixture-upstream-detail"',
            '"unexpected status 401 Unauthorized: OpenAI API fallback request could not complete., url: http://127.0.0.1:57500/v1/responses"',
        ).replace(
            '            print(json.dumps({"method": "item/agentMessage/delta", "params": {"threadId": "durable-thread", "turnId": active_turn, "delta": "Partial answer."}}), flush=True)\n',
            "",
        )
        fake.write_text(source)
        event = provider.event("notes-app", "relay-401", "typed terminal failure")
        transport.admit("notes-app", event)
        ref = identity_ref(binding["provider_ref"], event["message_id"])
        original = transport.core.read_request(ref)
        failed = runtime.wait_for_turn(session_id=original["session_id"], turn_id=original["turn_id"], timeout_sec=10)
        assert failed["status"] == "failed" and failed["error_code"] == "upstream_transport_failure" and failed["delta_count"] == 0
        transport.reconcile()
        delivery_path = transport.root / f"{ref}.json"
        old_notice = json.loads(delivery_path.read_text())["deliveries"]["terminal"]
        runtime.adapters.pop(original["session_id"]).close_session()
        Path(store.load_session(original["session_id"])["codex_home"]).mkdir(parents=True, exist_ok=True)
        inventory = tmp_path / "relay-inventory.json"
        inventory.write_text(json.dumps({
            "turns": [{"id": failed["upstream_turn_id"], "status": "failed", "error": {
                "codexErrorInfo": {"httpConnectionFailed": {"httpStatusCode": 401}},
                "message": "unexpected status 401 Unauthorized: OpenAI API fallback request could not complete., url: http://127.0.0.1:57500/v1/responses",
            }}],
            "items": [{"turnId": failed["upstream_turn_id"], "item": {"type": "userMessage", "id": "user-1"}}],
        }))
        begin = source.index('    elif method == "thread/turns/list":')
        end = source.index('    else:\n        result = {}', begin)
        reader = f'''    elif method in {{"thread/turns/list", "thread/items/list"}}:
        with open({str(inventory)!r}) as observed:
            snapshot = json.load(observed)
        result = {{"data": snapshot["turns" if method == "thread/turns/list" else "items"]}}
    elif method == "thread/backgroundTerminals/list":
        result = {{"data": []}}
'''
        fake.write_text((source[:begin] + reader + source[end:]).replace(
            'if "typed terminal failure" in json.dumps(request.get("params") or {}):',
            "if False:",
        ))
        clock = [datetime.now(timezone.utc) + timedelta(seconds=61)]

        class AfterBackoff(datetime):
            @classmethod
            def now(cls, tz=None):
                return clock[0]

        ready_state = [relay_ready_initially]
        monkeypatch.setattr(external_conversations, "datetime", AfterBackoff)
        monkeypatch.setattr(
            adapter_module,
            "_loopback_relay_transport_ready",
            lambda *_a, **_kw: (ready_state[0], int(clock[0].timestamp())),
        )
        from loopx.extensions.lark.private_progress import presentation_phase

        worker = LarkPrivateConversations(controller=runtime, runtime_root=store.root.parent,
            runner=provider, cli_bin="lark-cli")
        worker.reconcile()
        row = worker.core.read_request(ref)
        if not relay_ready_initially:
            assert row["turn_id"] == original["turn_id"] and not row.get("context_recovery")
            ready_state[0] = True
            clock[0] += timedelta(minutes=1)
            worker = LarkPrivateConversations(controller=runtime, runtime_root=store.root.parent,
                runner=provider, cli_bin="lark-cli")
            worker.reconcile()
            row = worker.core.read_request(ref)
        assert row["turn_id"] != original["turn_id"]
        assert row["context_recovery"]["routing_attempt"] == 1
        assert runtime.wait_for_turn(session_id=row["session_id"], turn_id=row["turn_id"], timeout_sec=10)["status"] == "completed"
        worker.reconcile()
        delivered = json.loads(delivery_path.read_text())
        assert delivered["deliveries"]["terminal"] == old_notice
        assert delivered["deliveries"][presentation_phase(row, "terminal")]["verified"]
        starts = [json.loads(line) for line in capture.read_text().splitlines() if json.loads(line).get("method") == "turn/start"]
        assert len(starts) == 2


def test_private_owner_login_unavailable_fails_closed_for_non_owner_app_drift_and_cooldown(fast_ordinary):
    store, runtime, provider, transport = connect(fast_ordinary)
    with closing(runtime):
        provider.owner_ready = False
        fail_next_send = [False]
        pause_send = threading.Event()
        send_entered = threading.Event()
        release_send = threading.Event()

        def guarded_runner(args, cwd=None, timeout=None):
            if ("+messages-send" in args or "+messages-reply" in args) and "--dry-run" not in args:
                if fail_next_send[0]:
                    fail_next_send[0] = False
                    return {"returncode": 1, "stdout": '{"ok": false}', "stderr": "transient send error"}
                if pause_send.is_set():
                    pause_send.clear()
                    send_entered.set()
                    assert release_send.wait(timeout=5)
            return provider(args, cwd, timeout)

        guarded = LarkPrivateConversations(controller=runtime, runtime_root=store.root.parent,
            runner=guarded_runner, cli_bin="lark-cli")

        # 1. Non-owner sender and rotated App stay rejected with zero unauthorized capture or bot writes.
        other = provider.event("notes-app", "non-owner-during-outage", "Explain this project")
        other["sender_id"] = "ou_other"
        provider.messages[other["message_id"]]["sender"]["id"] = "ou_other"
        assert guarded.admit("notes-app", other)["status"] == "audience_rejected"
        assert list(guarded.root.glob("*.json")) == [] and provider.writes == []
        provider.profile_apps["notes-app"] = "cli_rotated_app"
        rotated_ev = provider.event("notes-app", "rotated-outage", "Hello")
        assert guarded.admit("notes-app", rotated_ev)["status"] == "audience_rejected"
        assert provider.writes == []
        (guarded.root / f"{identity_ref(identity_ref('cli_notes_app'), rotated_ev['message_id'])}.json").unlink(missing_ok=True)
        provider.profile_apps["notes-app"] = "cli_notes_app"

        # 2. Deleted source or transient bot write failure releases the claim so later owner messages still notify.
        deleted = provider.event("notes-app", "deleted-outage", "Deleted before bot read")
        provider.messages[deleted["message_id"]]["deleted"] = True
        assert guarded.admit("notes-app", deleted)["status"] == "owner_login_unavailable"
        assert provider.writes == []
        gate_dir = guarded.root / "owner-login-notices"
        assert not gate_dir.exists() or list(gate_dir.glob("*.json")) == []

        failed_msg = provider.event("notes-app", "failed-send-outage", "Message during bot glitch")
        fail_next_send[0] = True
        assert guarded.admit("notes-app", failed_msg)["status"] == "owner_login_unavailable"
        assert provider.writes == []
        assert not gate_dir.exists() or list(gate_dir.glob("*.json")) == []

        # 3. Two concurrent owner messages claim atomically per binding: only one bot notice is sent while both stay captured.
        first = provider.event("notes-app", "owner-first-outage", "First message during outage")
        second = provider.event("notes-app", "owner-second-outage", "Second message during outage")
        pause_send.set()
        first_res: list[dict[str, str]] = []
        second_res: list[dict[str, str]] = []
        t1 = threading.Thread(target=lambda: first_res.append(guarded.admit("notes-app", first)))
        t1.start()
        assert send_entered.wait(timeout=5)
        t2 = threading.Thread(target=lambda: second_res.append(guarded.admit("notes-app", second)))
        t2.start()
        t2.join(timeout=5)
        assert not t2.is_alive()
        release_send.set()
        t1.join(timeout=5)
        assert first_res == [{"status": "owner_login_unavailable"}]
        assert second_res == [{"status": "owner_login_unavailable"}]
        assert len(provider.writes) == 1
        assert provider.writes[0][0] == "notes-app"
        assert "lark-cli --profile notes-app auth login" in provider.writes[0][1]
        assert len(list(gate_dir.glob("*.json"))) == 1

        # 4. Restart / fresh transport instance inherits the persisted 30-min cooldown without extra bot spam.
        restarted = LarkPrivateConversations(controller=runtime, runtime_root=store.root.parent,
            runner=provider, cli_bin="lark-cli")
        third = provider.event("notes-app", "owner-third-outage", "Third message after restart")
        assert restarted.admit("notes-app", third)["status"] == "owner_login_unavailable"
        assert len(provider.writes) == 1
        assert transport.core.pending() == []

        # 5. Once owner relogs in, cooldown gate clears and all valid captured messages complete & deliver automatically.
        provider.owner_ready = True
        restarted.reconcile()
        assert list(gate_dir.glob("*.json")) == []
        for row in restarted.core.pending():
            assert runtime.wait_for_turn(session_id=row["session_id"], turn_id=row["turn_id"], timeout_sec=10)["status"] == "completed"
        restarted.reconcile()
        for ev in (failed_msg, first, second, third):
            req_path = restarted.root / f"{identity_ref(identity_ref('cli_notes_app'), ev['message_id'])}.json"
            row = json.loads(req_path.read_text())
            assert row["status"] == "delivered" and row["deliveries"]["terminal"]["verified"] is True

        # 6. A subsequent OAuth drop after recovery triggers a fresh bot notice.
        writes_before_second_outage = len(provider.writes)
        provider.owner_ready = False
        fourth = provider.event("notes-app", "owner-fourth-outage", "Message during later outage")
        assert restarted.admit("notes-app", fourth)["status"] == "owner_login_unavailable"
        assert len(provider.writes) == writes_before_second_outage + 1


@pytest.mark.parametrize("auto_topic_lane", [True])
def test_private_progress_edit_and_close_preserve_auto_topic_lane_placement(fast_ordinary, auto_topic_lane):
    store, runtime, provider, transport = connect(fast_ordinary)
    with closing(runtime):
        ev = provider.event("notes-app", f"progress-lane-{int(auto_topic_lane)}", "Explain progress editing")
        assert transport.admit("notes-app", ev)["status"] == "durably_accepted"
        req_ref = identity_ref(identity_ref("cli_notes_app"), ev["message_id"])
        req_path = transport.root / f"{req_ref}.json"
        record = json.loads(req_path.read_text())
        if auto_topic_lane:
            record["auto_topic_lane"] = True
        else:
            record.pop("auto_topic_lane", None)
        req_path.write_text(json.dumps(record))

        def inbox():
            return transport._inbox(record)
        assert transport._deliver(req_path, record, "progress", "⏳ **正在读取当前工作状态**", inbox=inbox) is True
        progress = record["deliveries"]["progress"]
        record["stream"] = {
            "confirmed_text": progress["text"],
            "confirmed_attempt": progress["attempt"],
        }
        req_path.write_text(json.dumps(record))
        if auto_topic_lane:
            assert provider.topic_writes and provider.topic_writes[-1][1] == ev["message_id"]
        else:
            assert provider.topic_writes == []

        updated = "⏳ **正在思考**\n\n**思考摘要**\n• **Inspecting live progress**"
        assert transport._edit_progress(req_path, record, updated, inbox=inbox) is True
        saved = json.loads(req_path.read_text())
        assert saved["stream"]["blocker"] is None
        assert saved["stream"]["edit_attempts"] == 1
        assert "Inspecting live progress" in saved["stream"]["confirmed_text"]

        assert transport._close_progress(req_path, saved, inbox=inbox) is True
        closed = json.loads(req_path.read_text())
        assert closed["stream"]["blocker"] is None
        assert closed["stream"]["closed"] is True
        assert closed["stream"]["edit_attempts"] == 2
        assert closed["stream"]["confirmed_text"] == "回答已生成，完整结果将单独发送。"


def test_ordinary_group_flat_layout_and_three_point_voice_discipline(fast_ordinary):
    store, runtime, provider, transport = connect_group(fast_ordinary)
    with closing(runtime):
        flat_event = provider.topic("flat-root", "wait for interrupt")
        assert transport.admit("notes-app", flat_event)["status"] == "durably_accepted"
        row = next(
            item for item in transport.core.pending()
            if item["source"] == lark_private_source(
                provider_ref=transport._binding("notes-app")["provider_ref"],
                event=flat_event,
            )
        )
        deadline = time.monotonic() + 10
        while store.load_turn(row["session_id"], row["turn_id"])["status"] != "running":
            assert time.monotonic() < deadline
            time.sleep(.01)

        # Queued quote-reply without thread_id emits concise queued ack and stays flat.
        queued_quote = {
            **provider.topic("flat-quote", "Follow up without creating a thread"),
            "root_id": flat_event["message_id"],
            "parent_id": flat_event["message_id"],
            "chat_mode": "group",
        }
        provider.messages[queued_quote["message_id"]].update(
            root_id=flat_event["message_id"],
            parent_id=flat_event["message_id"],
        )
        assert transport.admit("notes-app", queued_quote)["status"] == "durably_accepted"

        # Intermediate delta/reasoning must be suppressed in flat fast_ordinary group mode.
        store.append_event(row["session_id"], row["turn_id"], kind="answer.delta", payload={"text": "Intermediate chatter"})
        store.append_event(row["session_id"], row["turn_id"], kind="agent.phase", payload={"method": "item/reasoning/textDelta", "label": "thinking"})
        transport.reconcile()
        assert all("Intermediate chatter" not in text for _, text in provider.writes)
        assert any(text == "已收到，这条已排队。" for _, text in provider.writes)
        assert all("--reply-in-thread" not in call for call in provider.calls)
        assert provider.topic_writes == []

        stop = {
            **provider.topic("flat-stop", "@notes-app /stop"),
            "root_id": flat_event["message_id"],
            "parent_id": flat_event["message_id"],
            "chat_mode": "group",
        }
        provider.messages[stop["message_id"]].update(
            root_id=flat_event["message_id"],
            parent_id=flat_event["message_id"],
            body={"content": json.dumps({"text": "@_user_1 /stop"})},
            mentions=[{"key": "@_user_1", "name": "notes-app", "id": "ou_notes_app_bot"}],
        )
        assert transport.admit("notes-app", stop)["status"] == "command_recorded"
        assert runtime.wait_for_turn(session_id=row["session_id"], turn_id=row["turn_id"], timeout_sec=10)["status"] == "interrupted"

        finish_group_turn(runtime, transport, message=queued_quote["content"])
        assert provider.topic_writes == []
        assert all("Intermediate chatter" not in text for _, text in provider.writes)
        assert any(text == "已收到，这条已排队。" for _, text in provider.writes)
        assert any(text == "本次执行已停止。" for _, text in provider.writes)
        assert any(text == "Runtime response." for _, text in provider.writes)

        # Explicit reply inside an existing thread (thread_id present) preserves thread placement + progress.
        threaded_event = provider.topic("threaded-follow", "wait for interrupt", root=flat_event["message_id"])
        assert transport.admit("notes-app", threaded_event)["status"] == "durably_accepted"
        t_row = next(
            item for item in transport.core.pending()
            if item["request_ref"] == identity_ref(
                transport._binding("notes-app")["provider_ref"],
                threaded_event["message_id"],
            )
        )
        deadline = time.monotonic() + 10
        while store.load_turn(t_row["session_id"], t_row["turn_id"])["status"] != "running":
            assert time.monotonic() < deadline
            time.sleep(.01)
        store.append_event(t_row["session_id"], t_row["turn_id"], kind="answer.delta", payload={"text": "Threaded progress"})
        transport.reconcile()
        assert any(root_id == flat_event["message_id"] and "Threaded progress" in text for _, root_id, text in provider.topic_writes)
        t_stop = provider.topic("threaded-stop", "/stop", root=flat_event["message_id"])
        assert transport.admit("notes-app", t_stop)["status"] == "command_recorded"
        assert runtime.wait_for_turn(session_id=t_row["session_id"], turn_id=t_row["turn_id"], timeout_sec=10)["status"] == "interrupted"


@pytest.mark.parametrize("case", ["antigravity_running", "antigravity_idle", "codex_idle"])
def test_resolve_private_steward_lane_auto_forks_when_antigravity_lobby_cascade_still_running(
    tmp_path, monkeypatch, case: str
) -> None:
    from loopx.capabilities.native_chat import antigravity_adapter
    from loopx.chat.store import ChatSessionStore
    from loopx.extensions.lark.private_topic_lanes import resolve_private_steward_lane

    store = ChatSessionStore(tmp_path / "runtime")
    binding = {
        "binding_id": "e0e2226022a24adf9209cbe7",
        "provider_ref": "7d897c3f22c11d077541a79f",
        "context_kind": "steward",
        "audience": "owner",
    }
    base_source = {
        "source_ref": "1d7bfce616a4704f963a70c0",
        "sender_ref": "343b6cf783ae0bd32dfc110e",
        "private_human_message": True,
    }
    lobby_channel = f"manager.external.native.{binding['binding_id']}.{base_source['source_ref']}"
    agent_id = "codex" if case == "codex_idle" else "antigravity"
    adapter_kind = "codex_app_server" if case == "codex_idle" else "antigravity_ls"
    session = store.create_session(
        goal_id="loopx-manager",
        agent_id=agent_id,
        adapter_kind=adapter_kind,
        upstream_thread_id="cascade-live-1",
        upstream_mode="default" if agent_id == "antigravity" else "chat",
        channel_id=lobby_channel,
    )
    assert session["status"] == "ready" and session.get("active_turn_id") is None

    probed: list[str] = []

    def fake_probe(cascade_id: str, **_kw) -> bool:
        probed.append(cascade_id)
        return case == "antigravity_running"

    monkeypatch.setattr(
        antigravity_adapter, "probe_cascade_running",
        lambda *_args, **_kwargs: pytest.fail("lane observation must not require the Workspace adapter"),
    )
    monkeypatch.setattr("loopx.capabilities.native_chat.antigravity_discovery.probe_cascade_running", fake_probe)
    event = {
        "chat_id": "oc_chat_1",
        "chat_type": "p2p",
        "message_id": "om_msg_concurrent_1",
        "message_type": "text",
        "content": "explain PR 10086",
    }
    source, auto_topic = resolve_private_steward_lane(
        controller=SimpleNamespace(store=store),
        binding=binding,
        base_source=base_source,
        event=event,
    )
    if case == "antigravity_running":
        assert probed == ["cascade-live-1"]
        assert auto_topic is True
        assert source["topic_ref"] == identity_ref(binding["provider_ref"], "oc_chat_1", "om_msg_concurrent_1")
    elif case == "antigravity_idle":
        assert probed == ["cascade-live-1"]
        assert auto_topic is False
        assert source == base_source
    else:
        assert probed == []
        assert auto_topic is False
        assert source == base_source

@pytest.mark.parametrize("stop", [False, True])
def test_bound_project_waits_for_native_quota_before_one_continuation(
    fast_ordinary, language_server, monkeypatch, stop,  # noqa: F811
):
    from datetime import timedelta, timezone
    from loopx.capabilities.native_chat import external_conversations

    store, runtime, provider, transport = connect(fast_ordinary)
    binding = transport.bindings.configure(transport_ref="notes-app",
        project_ref=runtime.project_contexts.available()[0]["project_ref"], executor_endpoint_id="antigravity")
    language_server.update(quota_error_indices=[0], quota_fraction=0)
    event = provider.event("notes-app", "project-quota", 'Inspect "this" project')
    transport.admit("notes-app", event)
    ref = identity_ref(binding["provider_ref"], event["message_id"])
    original = transport.core.read_request(ref)
    sid, tid = original["session_id"], original["turn_id"]
    failed = runtime.wait_for_turn(session_id=sid, turn_id=tid, timeout_sec=15)
    assert failed["status"] == "failed" and failed["error_code"] == "antigravity_step_error"
    path = transport.root / f"{ref}.json"
    transport.reconcile_request(path)

    class Ahead(datetime):
        @classmethod
        def now(cls, tz=None):
            return super().now(tz) + timedelta(seconds=65)

    monkeypatch.setattr(external_conversations, "datetime", Ahead)
    transport.reconcile_request(path)
    waiting = transport.core.read_request(ref)
    assert waiting.get("metadata_quota_wait") and language_server["sent_count"] == 1
    assert "额度" in provider.writes[-1][1] and "不会自动重放" not in provider.writes[-1][1]
    language_server.update(quota_fraction=1)
    transport.reconcile_request(path)
    assert language_server["sent_count"] == 1
    if stop:
        transport.admit("notes-app", provider.event("notes-app", "stop-before-reset", "/stop"))
    language_server.update(quota_reset=(datetime.now(timezone.utc) + timedelta(days=8)).isoformat())
    transport.reconcile_request(path)
    resumed = transport.core.read_request(ref)
    if stop:
        assert resumed["turn_id"] == tid and not resumed.get("context_recovery") and language_server["sent_count"] == 1
        return
    assert resumed["context_recovery"]["quota_attempt"] == 1
    assert runtime.wait_for_turn(session_id=sid, turn_id=resumed["turn_id"], timeout_sec=15)["status"] == "completed"
    transport.reconcile_request(path)
    assert transport.core.read_request(ref)["delivery_verified"]
    assert store.load_turn(sid, tid) == failed and language_server["sent_count"] == 2


def test_typed_quota_notice_never_exposes_diagnostics_or_changes_admission():
    from loopx.capabilities.native_chat.antigravity_observations import terminal_quota_notice
    from loopx.extensions.lark.manager_context import manager_failure_reply

    detail = {"@type": "type.googleapis.com/google.rpc.ErrorInfo", "domain": "cloudcode-pa.googleapis.com",
              "reason": "QUOTA_EXHAUSTED", "metadata": {"model": "private-model", "uiMessage": "PRIVATE",
              "quotaResetTimeStamp": "2026-01-02T03:04:05Z"}}
    error = {"errorCode": 429, "userErrorMessage": "Individual quota reached. PRIVATE",
             "rpcErrorDetails": [json.dumps(detail), json.dumps({"@type": "type.googleapis.com/google.rpc.RetryInfo"})]}
    notice = terminal_quota_notice(error)
    assert notice and "PRIVATE" not in str(notice) and "private-model" not in str(notice)
    events = [{"kind": "agent.phase", "payload": notice}]
    failed = {"error_code": "antigravity_step_error", "error": "PRIVATE"}
    kind, reply = manager_failure_reply(failed, phase_events=events)
    local = datetime.fromisoformat("2026-01-02T03:04:05Z").astimezone()
    assert kind == "processing_failed" and "PRIVATE" not in reply and local.strftime("%m-%d %H:%M %z") in reply
    events.append({"kind": "agent.phase", "payload": {"method": "native/error"}})
    assert "额度" not in manager_failure_reply(failed, phase_events=events)[1]
    for invalid in ([], ["bad"], [json.dumps(dict(detail, metadata="bad"))],
                    [json.dumps(dict(detail, domain="foreign.invalid"))], [json.dumps(detail)] * 2):
        assert terminal_quota_notice(dict(error, rpcErrorDetails=invalid)) is None
    assert terminal_quota_notice(dict(error, errorCode=503)) is None
    detail["metadata"]["quotaResetTimeStamp"] = "PRIVATE"
    assert "reset_at" not in terminal_quota_notice(dict(error, rpcErrorDetails=[json.dumps(detail)]))


def test_project_native_frame_binds_exact_source_message_and_suffix():
    from loopx.capabilities.native_chat.manager_input import project_input_matches, project_turn_input, manager_input_matches

    ref = "a" * 24
    message = 'Inspect "this"\nProject request ' + "b" * 24 + ' (JSON string):\n"other"'
    prompt = project_turn_input(message, request_ref=ref)
    assert project_input_matches(prompt, message=message, request_ref=ref)
    assert not manager_input_matches(prompt, message=message, request_ref=ref)
    assert not project_input_matches(prompt, message=message, request_ref="b" * 24)
    assert not project_input_matches(prompt, message="other", request_ref="b" * 24)
    assert not project_input_matches(prompt + "extra", message=message, request_ref=ref)
