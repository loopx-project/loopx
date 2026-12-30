"""Worker returns use the original Core-bound private App, including recovery."""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from test_native_steward_private import steward, finish  # noqa: F401

from loopx.capabilities.manager_context import POLICY_SCHEMA, _root, _write, deliver
from loopx.chat.store import _atomic_write_json, _read_json
from loopx.extensions.lark.manager_returns import LarkManagerReturnTransport
from loopx.chat.store import ChatSessionStore
from loopx.capabilities.manager_context import acknowledge
from loopx.capabilities.manager_context.roundtrip import ReturnResolutionBlocked, drain, report, reply_status
from loopx.control_plane.collaboration.turn_context_observation import read_delegation_turn_context


@pytest.fixture(params=["shared"])
def return_root(steward, request):  # noqa: F811
    store, runtime, _, transport, _, _, _ = steward
    root = transport.runtime_root if request.param == "shared" else store.root.parent / "coordination"
    registry = json.loads(runtime.registry_path.read_text())
    registry["common_runtime_root"] = str(root)
    runtime.registry_path.write_text(json.dumps(registry))
    runtime.coordination_runtime_root = root
    return root


@pytest.fixture(params=["native"])
def private_return(steward, request, return_root, monkeypatch):  # noqa: F811
    store, runtime, provider, transport, binding, _, _ = steward
    if request.param == "legacy":
        # Exercise historical provider provenance through the ingress writer,
        # without rewriting a current receipt or changing the audience.
        from loopx.capabilities import manager_context
        register = manager_context.register_ingress

        def legacy_ingress(root, **kwargs):
            if kwargs["message"] == "Ask the authorized worker to assess the constraint":
                kwargs["source_id"] = "lark:om_original"
            register(root, **kwargs)

        monkeypatch.setattr(manager_context, "register_ingress", legacy_ingress)
    transport.admit("steward-app", provider.event("steward-app", "delegate", "/delegate --tokens 12000 Inspect README"))
    transport.reconcile()
    proposal = transport.core.actions.store.list()[0]
    transport.admit("steward-app", provider.event("steward-app", "confirm", "/confirm " + proposal["proposal_id"]))
    transport.reconcile()
    applied = transport.core.actions.load(proposal["proposal_id"])
    resources = applied["receipt"]["resource_ids"]
    assert finish(runtime, resources)["status"] == "completed"
    transport.reconcile()
    event = provider.event("steward-app", "original", "Ask the authorized worker to assess the constraint")
    assert transport.admit("steward-app", event)["status"] == "durably_accepted"
    row = next(r for r in transport.core.pending() if r["message"] == event["content"])
    assert finish(runtime, row)["status"] == "completed"
    transport.reconcile()
    session = store.load_session(row["session_id"])
    turn = store.load_turn(row["session_id"], row["turn_id"])
    target = {"goal_id": resources["goal_id"], "agent_id": "codex"}
    _write(_root(return_root) / "policy.json", {"schema_version": POLICY_SCHEMA, "sources": {
        session["channel_id"]: {"local_delivery_scope": "selected", "sender_ids": [binding["operator_ref"]], "targets": [target]}}})
    source_id = row["request_ref"] if request.param == "native" else "lark:" + event["message_id"]
    # Mirror Chat handoff: the trusted source store pins the original host.
    delivered = deliver(return_root, runtime.registry_path, session=session, turn=turn,
                        request=target, source_store=store)
    route = {**target, "request_id": delivered["request_id"], "session_id": session["session_id"], "source_id": source_id}
    original_runner = provider.__call__
    replies = []

    def runner(args, cwd=None, timeout=None):
        if "+messages-reply" not in args and not ("+messages-send" in args and "--content" in args):
            return original_runner(args, cwd, timeout)
        provider.calls.append(list(args))
        assert args[args.index("--profile") + 1] == "steward-app"
        if "--message-id" in args:
            assert args[args.index("--message-id") + 1] == event["message_id"]
        else:
            assert args[args.index("--chat-id") + 1] == event["chat_id"]
        content = args[args.index("--content") + 1]
        if "--dry-run" in args:
            data = {"api": [{"body": {"msg_type": "post", "content": content}}]}
            if getattr(provider, "revoke_before_send", False):
                _write(_root(return_root) / "policy.json", {"schema_version": POLICY_SCHEMA, "sources": {}})
        else:
            replies.append(list(args))
            ref = f"om_out_worker_{len(replies)}"
            provider.messages[ref] = {"message_id": ref, "msg_type": "post", "chat_id": event["chat_id"],
                                      "body": {"content": content}}
            if "+messages-reply" in args:
                provider.messages[ref].update(parent_id=event["message_id"], root_id=event.get("root_id") or event["message_id"])
            data = {"data": {"message_id": ref}}
        return {"returncode": 0, "stdout": json.dumps(data)}

    transport.runner = runner
    server = SimpleNamespace(registry_path=runtime.registry_path, lark_private_conversations=transport,
        lark_goal_topic_runtime=SimpleNamespace(snapshot_provider=lambda: pytest.fail("private return cannot use legacy Goal bindings")))
    sender = LarkManagerReturnTransport(server, return_root)
    # The production transport uses this same profile-aware CLI runner.
    yield sender, session, turn, route, row, provider, transport, replies


@pytest.mark.parametrize(
    ("private_return", "return_root"),
    [("native", "shared"), ("legacy", "separate")],
    indirect=True,
)
def test_original_private_result_and_saved_attempt_recovery(private_return):
    sender, session, turn, route, row, provider, transport, replies = private_return
    provider.verify_replies = False
    attempts = []
    result = sender.send_with_attempt(route, session, turn, "Concrete worker conclusion", attempts.append)
    assert not result["reply_verified"] and len(replies) == 1 and len(attempts) == 1
    # A later ordinary conversation does not redirect the saved worker result.
    transport.admit("steward-app", provider.event("steward-app", "new", "/new"))
    provider.verify_replies = True
    assert sender.verify(route, session, turn, "Concrete worker conclusion", attempts[0])["reply_verified"]
    assert len(replies) == 1
    assert not any("chats" in call or "+chat-members-list" in call for call in provider.calls)
    assert transport.core.read_request(row["request_ref"])["session_id"] == session["session_id"]


def test_private_return_rechecks_grant_after_preview(private_return):
    sender, session, turn, route, _, provider, _, replies = private_return
    provider.revoke_before_send = True
    with pytest.raises(ValueError):
        sender(route, session, turn, "Must not send after revocation")
    assert replies == []


def test_private_return_recovery_rechecks_binding_without_resending(private_return):
    sender, session, turn, route, row, provider, transport, replies = private_return
    provider.verify_replies = False
    attempts = []
    assert not sender.send_with_attempt(route, session, turn, "Worker conclusion", attempts.append)["reply_verified"]
    transport.bindings.disconnect(row["binding_id"], expected_revision=transport.bindings.read()["revision"])
    with pytest.raises(ValueError):
        sender.verify(route, session, turn, "Worker conclusion", attempts[0])
    assert len(replies) == 1


def test_private_return_rejects_changed_authority_or_original_source(private_return, monkeypatch):
    sender, session, turn, route, row, provider, transport, replies = private_return
    text = "Worker conclusion"

    # Restore each input before checking the next gate on the same request.
    policy = _root(sender.root) / "policy.json"
    original = _read_json(policy)
    _write(policy, {"schema_version": POLICY_SCHEMA, "sources": {}})
    try:
        with pytest.raises(ReturnResolutionBlocked) as revoked:
            sender(route, session, turn, text)
        assert revoked.value.reason == "return_authorization_unavailable"
        assert replies == []
    finally:
        _write(policy, original)

    with monkeypatch.context() as app:
        observe = transport.bindings.observe
        app.setattr(transport.bindings, "observe", lambda p: {**observe(p), "provider_ref": "f" * 24})
        with pytest.raises(ReturnResolutionBlocked) as changed:
            sender(route, session, turn, text)
        assert changed.value.reason == "original_route_unavailable"
        assert replies == []

    record = _read_json(transport.root / f"{row['request_ref']}.json")
    with monkeypatch.context() as source:
        source.setitem(provider.messages[record["event"]["message_id"]]["sender"], "id", "ou_other")
        denied = sender(route, session, turn, text)
        assert denied["blocker"] == "lark_inbox_reply_sender_not_in_configured_chat"
        assert not denied["reply_verified"] and not denied["external_write_performed"]
        assert replies == []

    assert sender(route, session, turn, text)["reply_verified"]
    assert len(replies) == 1


def test_private_return_rejects_disconnected_binding(private_return):
    sender, session, turn, route, row, _, transport, replies = private_return
    transport.bindings.disconnect(row["binding_id"], expected_revision=transport.bindings.read()["revision"])
    with pytest.raises(ReturnResolutionBlocked) as blocked:
        sender(route, session, turn, "Must not reach another audience")
    assert blocked.value.reason == "return_authorization_unavailable"
    assert replies == []


def test_private_return_rejects_excluded_goal(private_return):
    sender, session, turn, route, row, _, transport, replies = private_return
    binding = transport._binding("steward-app")
    transport.bindings.configure(transport_ref="steward-app", project_ref=binding["project_ref"],
        executor_endpoint_id=binding["executor_endpoint_id"], context_kind="steward", goal_scope="selected")
    # Empty goal_ids alone does not revoke the current all_registered default.
    value = transport.bindings.read()
    next(b for b in value["bindings"] if b["binding_id"] == row["binding_id"])["goal_ids"] = []
    _atomic_write_json(transport.bindings.path, value)
    with pytest.raises(ReturnResolutionBlocked) as blocked:
        sender(route, session, turn, "Must not reach another audience")
    assert blocked.value.reason == "original_route_unavailable"
    assert replies == []


@pytest.mark.parametrize(
    ("private_return", "return_root", "conclusion"),
    [
        ("native", "shared", "Verified worker result for the original private audience"),
        ("legacy", "separate", "Verified worker result: contact @contributor.\\nDetails: <at unsupported>quoted</at>"),
    ],
    indirect=["private_return", "return_root"],
)
def test_production_pump_returns_to_original_private_source_after_restart(private_return, conclusion):
    sender, session, turn, route, _, provider, transport, replies = private_return
    controller = transport.core.controller
    store = controller.store
    before_turns = sorted((store.root / "sessions" / session["session_id"] / "turns").glob("*.json"))
    capture = store.root.parent.parent / "requests.jsonl"
    before_host_calls = capture.read_bytes()
    rid = route["request_id"]
    acknowledge(sender.root, route["goal_id"], route["agent_id"], rid, "adopt", "Receiver independently accepts this scope")
    report(sender.root, route["goal_id"], route["agent_id"], rid, "conclusion", conclusion)
    provider.verify_replies = False
    drain(sender.root, controller.registry_path, store, sender)
    assert len(replies) == 1
    assert reply_status(sender.root, route)[0]["status"] == "verification_required"
    provider.verify_replies = True
    # Reload the actual Chat store; the persisted attempt drives read-only recovery.
    recovered = ChatSessionStore(store.root.parent)
    drain(sender.root, controller.registry_path, recovered, sender, now=datetime.now(timezone.utc) + timedelta(minutes=10))
    assert reply_status(sender.root, route)[0]["status"] == "delivered"
    assert len(replies) == 1
    returned = [r for r in recovered.messages(session["session_id"]) if r.get("origin") == "manager_followup"]
    assert len(returned) == 1 and returned[0]["turn_id"] == turn["turn_id"]
    assert conclusion in returned[0]["text"]
    if "@contributor" in conclusion:
        content = replies[0][replies[0].index("--content") + 1]
        assert "＠contributor" in content and "@contributor" not in content
        assert "‹at unsupported>quoted‹/at>" in content
        assert not any("+chat-members-list" in call for call in provider.calls)
    assert "Receiver independently" not in returned[0]["text"]
    assert sorted((store.root / "sessions" / session["session_id"] / "turns").glob("*.json")) == before_turns
    assert capture.read_bytes() == before_host_calls


@pytest.mark.parametrize("case", ["new", "recover", "conflict", "revoked"])
def test_scheduled_native_return_verifies_original_app_transcript(private_return, case):
    sender, session, _, original_route, _, provider, transport, replies = private_return
    from loopx.capabilities.manager_context import _hash, register_ingress
    from loopx.capabilities.manager_context.roundtrip import ReturnTransportUnavailable, project_chat_return_deliveries

    controller = transport.core.controller
    store = controller.store
    session_id = session["session_id"]
    target = {key: original_route[key] for key in ("goal_id", "agent_id")}
    client_id = "native-steward-advancement"
    message = "Advance the currently admitted native LoopX work."
    accepted = store.accept_managed_turn(
        session_id, client_turn_id=client_id, message=message, origin="native_loopx",
        loopx_execution=True,
    )
    turn = store.update_turn(session_id, accepted.turn["turn_id"], status="completed")
    register_ingress(
        sender.root, session_id=session_id, client_turn_id=client_id, channel=session["channel_id"],
        sender_id=session["steward_context"]["operator_ref"], message=message,
        source_id="native_steward:steward:advancement-fixture", origin="native_loopx",
    )
    route = deliver(sender.root, controller.registry_path, session=session, turn=turn,
                    request=target, source_store=store)
    rid = route["request_id"]
    acknowledge(sender.root, target["goal_id"], target["agent_id"], rid, "adopt", "Check the original request")
    conclusion = "The result remains available in the original Chat conversation."
    report(sender.root, target["goal_id"], target["agent_id"], rid, "conclusion", conclusion)
    result_folder = _root(sender.root) / "replies" / rid
    message_id = f"handoff.{_hash([rid, 'conclusion'])}"
    saved = None
    if case in {"recover", "conflict"}:
        # Model the old pump stopping after the original append, when the
        # provider adapter could not deliver a scheduled result.
        adapter_text = f"{conclusion}\n\n协作回复 · {target['agent_id']} · 委托 {rid[:8]}"
        saved = store.append_message(session_id, role="agent", turn_id=turn["turn_id"],
            text=adapter_text if case == "recover" else "A different result",
            origin="manager_followup", message_id=message_id)
        _write(result_folder / "conclusion.delivery.json", {
            "status": "retry_pending", "error": "return_transport_unavailable", "attempts": 1,
        })
    if case == "revoked":
        _write(_root(sender.root) / "policy.json", {"schema_version": POLICY_SCHEMA, "sources": {}})
    else:
        adapter_route = _read_json(_root(sender.root) / "roundtrips" / f"{rid}.json")
        with pytest.raises(ReturnTransportUnavailable):
            sender(adapter_route, session, turn, conclusion)
    provider_count = len(provider.calls)

    wrong_host = ChatSessionStore(store.root.parent / "unrelated-chat")
    assert drain(sender.root, controller.registry_path, wrong_host, sender) == 0
    assert wrong_host.messages(session_id) == []
    assert drain(sender.root, controller.registry_path, store, sender) == 1

    state = reply_status(sender.root, route)[0]
    restarted = ChatSessionStore(store.root.parent)
    assert drain(sender.root, controller.registry_path, restarted, sender,
                 now=datetime.now(timezone.utc) + timedelta(minutes=10)) == (1 if case == "revoked" else 0)
    assert replies == [] and len(provider.calls) == provider_count
    messages = project_chat_return_deliveries(sender.root, session_id, restarted.messages(session_id), source_store=restarted)
    followups = [item for item in messages if item.get("origin") == "manager_followup"]
    if case == "revoked":
        assert state["status"] == "retry_pending"
        assert state["error"] == "return_authorization_unavailable"
        assert not followups
        return
    if case == "conflict":
        assert state["status"] == "explicit_unverified"
        assert state["error"] == "manager_return_payload_conflict"
        assert len(followups) == 1 and followups[0]["text"] == saved["text"]
        return
    assert state["status"] == "delivered"
    delivery = _read_json(result_folder / "conclusion.delivery.json")
    assert delivery["message_id"] == message_id
    assert "provider_receipt" not in delivery and "reply_verified" not in delivery
    assert len(followups) == 1
    assert followups[0]["turn_id"] == turn["turn_id"]
    assert conclusion in followups[0]["text"]
    assert followups[0]["return_delivery"]["status"] == "delivered"
    assert delivery["delivered_at"] == followups[0]["created_at"]
    if saved is not None:
        assert followups[0]["created_at"] == saved["created_at"]


@pytest.mark.parametrize("revoke_before_recovery", [False, True])
def test_partial_return_survives_saved_attempt_recovery_until_final_delivery(private_return, revoke_before_recovery):
    sender, session, turn, route, _, provider, transport, replies = private_return
    controller = transport.core.controller
    store = controller.store
    capture = store.root.parent.parent / "requests.jsonl"
    before_host_calls = capture.read_bytes()
    original_turn = store._turn_path(session["session_id"], turn["turn_id"]).read_bytes()
    turns = sorted((store.root / "sessions" / session["session_id"] / "turns").glob("*.json"))
    remainder = {"summary": "Validate the installed repair", "resume_when": "The isolated package is available"}
    rid = route["request_id"]
    acknowledge(sender.root, route["goal_id"], route["agent_id"], rid, "adopt", "Repair and validate")
    report(sender.root, route["goal_id"], route["agent_id"], rid, "conclusion",
           "The source repair is ready.", remaining_work=remainder)
    partial = _root(sender.root) / "replies" / rid / "conclusion.json"
    original_result = partial.read_bytes()
    provider.verify_replies = False
    drain(sender.root, controller.registry_path, store, sender)
    assert len(replies) == 1
    assert reply_status(sender.root, route)[0]["status"] == "verification_required"
    partial_content = replies[0][replies[0].index("--content") + 1]
    assert all(value in partial_content for value in remainder.values())

    # Reload the saved attempt. Revocation still wins over that historical proof.
    recovered = ChatSessionStore(store.root.parent)
    resumed_sender = LarkManagerReturnTransport(sender.server, sender.root)
    provider.verify_replies = True
    clock = datetime.now(timezone.utc) + timedelta(minutes=10)
    if revoke_before_recovery:
        policy_path = _root(sender.root) / "policy.json"
        policy = policy_path.read_bytes()
        _write(policy_path, {"schema_version": POLICY_SCHEMA, "sources": {}})
        drain(sender.root, controller.registry_path, recovered, resumed_sender, now=clock)
        status = reply_status(sender.root, route)[0]
        assert (status["status"], status["error"]) == ("explicit_unverified", "return_authorization_unavailable")
        assert len(replies) == 1
        policy_path.write_bytes(policy)
        # Restoring access does not automatically resume a stopped publication.
        clock += timedelta(minutes=10)
    drain(sender.root, controller.registry_path, recovered, resumed_sender, now=clock)
    partial_status = "explicit_unverified" if revoke_before_recovery else "delivered"
    assert reply_status(sender.root, route)[0]["status"] == partial_status
    assert len(replies) == 1
    agenda = read_delegation_turn_context(sender.root, controller.registry_path,
                                          route["goal_id"], route["agent_id"])["unfinished_delegations"]
    assert [(item["request_id"], item["step"], item.get("remaining_work")) for item in agenda["items"]] == [
        (rid, "review_request_work", remainder)]

    report(sender.root, route["goal_id"], route["agent_id"], rid, "conclusion",
           "The isolated repair passed the agreed validation.", update_id="qualified-result")
    drain(sender.root, controller.registry_path, recovered, resumed_sender, now=clock + timedelta(minutes=20))
    drain(sender.root, controller.registry_path, ChatSessionStore(store.root.parent), resumed_sender,
          now=clock + timedelta(minutes=30))
    statuses = [item["status"] for item in reply_status(sender.root, route)]
    agenda = read_delegation_turn_context(sender.root, controller.registry_path,
        route["goal_id"], route["agent_id"])["unfinished_delegations"]["items"]
    returned = [item for item in recovered.messages(session["session_id"])
                if item.get("origin") == "manager_followup"]
    if revoke_before_recovery:
        # A newer result cannot overtake an uncertain predecessor, even after
        # access returns. Preserve the exact failure instead of resending it.
        assert len(replies) == 1 and statuses == ["explicit_unverified", "queued"]
        assert [(item["request_id"], item["step"], item["pending_return_count"]) for item in agenda] == [
            (rid, "await_return_delivery", 2)]
        assert len(returned) == 1
    else:
        assert len(replies) == 2 and statuses == ["delivered", "delivered"]
        assert agenda == []
        assert len(returned) == 2
        final_content = replies[1][replies[1].index("--content") + 1]
        assert "The isolated repair passed" in final_content
        assert "The isolated repair passed" in returned[1]["text"]
        assert remainder["summary"] not in returned[1]["text"]
    assert all(item["turn_id"] == turn["turn_id"] for item in returned)
    assert all(value in returned[0]["text"] for value in remainder.values())
    assert partial.read_bytes() == original_result
    assert store._turn_path(session["session_id"], turn["turn_id"]).read_bytes() == original_turn
    assert sorted((store.root / "sessions" / session["session_id"] / "turns").glob("*.json")) == turns
    assert capture.read_bytes() == before_host_calls


@pytest.fixture
def web_return(private_return):
    """Use the shipped HTTP input, File store, return pump and Lark outbox."""
    import http.client
    import threading
    from loopx.chat.server import ChatHTTPServer, ChatRequestHandler
    from loopx.extensions.lark.conversation_identity import identity_ref
    from test_lark_private_conversations import _drain_app_projection

    sender, session, _, original_route, _, provider, transport, _ = private_return
    runtime, store = transport.core.controller, transport.core.controller.store
    transport.runner = provider
    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.chat_store, server.runtime_controller = store, runtime
    server.runtime_root, server.registry_path = transport.runtime_root, runtime.registry_path
    server.selected_goal_id, server.verbose = None, False
    server.lark_private_conversations = transport
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def request(path, body=None):
        connection = http.client.HTTPConnection(*server.server_address, timeout=15)
        try:
            connection.request("GET" if body is None else "POST", path,
                None if body is None else json.dumps(body), headers={"Content-Type": "application/json"})
            result = connection.getresponse()
            return result.status, json.loads(result.read())
        finally:
            connection.close()

    try:
        path = f"/api/chat/sessions/{session['session_id']}"
        status, accepted = request(path + "/turns", {
            "message": "Ask the same worker from the App",
            "client_turn_id": "d9bf2f43-4c6c-48d0-a8c1-baf000000001"})
        assert status == 202
        turn = finish(runtime, {"session_id": session["session_id"], "turn_id": accepted["turn_id"]})
        assert turn["status"] == "completed" and turn["origin"] == "web"
        session = store.load_session(session["session_id"])
        target = {key: original_route[key] for key in ("goal_id", "agent_id")}
        result = deliver(sender.root, runtime.registry_path, session=session, turn=turn,
                         request=target, source_store=store)
        route = _read_json(_root(sender.root) / "roundtrips" / (result["request_id"] + ".json"))
        assert route["source_id"].startswith("web:")
        acknowledge(sender.root, target["goal_id"], target["agent_id"], route["request_id"], "adopt", "Inspect this request")
        mirror = transport.root / "web-projections" / (
            identity_ref(session["steward_context"]["binding_id"], session["session_id"]) + ".json")

        def flush(message_id=None):
            transport._web_projection_scan_at = 0
            ids = [message_id] if message_id else [item["message_id"] for item in store.messages(session["session_id"])
                                                   if item["turn_id"] == turn["turn_id"]]
            _drain_app_projection(transport, lambda: mirror.exists() and all(
                _read_json(mirror)["deliveries"].get("web." + ref, {}).get("verified") for ref in ids))

        flush()
        yield sender, session, turn, route, provider, transport, mirror, flush, request
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.parametrize(
    ("long_result", "legacy_result"),
    [(False, False), (True, True)],
)
def test_web_result_adopts_original_mirror_and_recovers_readback_without_send(
        web_return, monkeypatch, long_result, legacy_result):
    import threading
    import time
    from loopx.extensions.lark.goal_topic_runtime_service import LarkGoalTopicRuntimeService

    sender, session, turn, route, provider, transport, mirror, flush, request = web_return
    runtime, store = transport.core.controller, transport.core.controller.store
    capture = store.root.parent.parent / "requests.jsonl"
    starts = capture.read_bytes()
    frozen_turn = store._turn_path(session["session_id"], turn["turn_id"]).read_bytes()
    question = next(item for item in store.messages(session["session_id"])
                    if item["role"] == "user" and item["turn_id"] == turn["turn_id"])
    question_phase = _read_json(mirror)["deliveries"]["web." + question["message_id"]]
    question_ref = question_phase["attempt"]["message_ref"]
    question_link = ("https://applink.feishu.cn/client/chat/open?openChatId="
                     f"{provider.messages[question_ref]['chat_id']}&position=23")
    if not legacy_result:
        provider.messages[question_ref]["message_app_link"] = question_link
    remainder = {"summary": "Validate installation", "resume_when": "The same worker has the original installation proof"}
    body = ("完整结果与独立证据。\n" * 1200 if long_result else "Concrete original result.") + "UNIQUE_RESULT_END"
    report(sender.root, route["goal_id"], route["agent_id"], route["request_id"], "conclusion", body,
           remaining_work=remainder)
    result_path = _root(sender.root) / "replies" / route["request_id"] / "conclusion.json"
    published = _read_json(result_path)
    assert published["return_format_version"] == 2
    if legacy_result:
        # Characterize an existing publication, never migrate a frozen receipt.
        published.pop("return_format_version")
        _atomic_write_json(result_path, published)
    frozen_result = result_path.read_bytes()
    provenance = f"协作回复 · {route['agent_id']} · 委托 {route['request_id'][:8]}"
    if legacy_result:
        expected = (f"{provenance}\n\n{body}\n\n仍需完成 / Remaining work: {remainder['summary']}"
                    f"\n继续条件 / Continue when: {remainder['resume_when']}")
    else:
        expected = f"{body}\n\n{remainder['summary']}\n\n{remainder['resume_when']}\n\n{provenance}"
    writes = list(provider.writes)
    drain(sender.root, runtime.registry_path, store, sender)
    assert provider.writes == writes
    assert reply_status(sender.root, route)[0]["error"] == "initial_delivery_receipt_unavailable"
    message = next(item for item in store.messages(session["session_id"])
                   if item.get("origin") == "manager_followup" and item["turn_id"] == turn["turn_id"])
    assert message["text"] == expected
    # Run the actual bounded body worker, including current-body discovery and
    # prioritization, rather than manually flushing this message's outbox.
    service = LarkGoalTopicRuntimeService(snapshot_provider=lambda: {}, runtime_root=transport.runtime_root,
        runtime_controller=runtime, private_conversations=transport)
    worker = threading.Thread(target=service._reconcile_private, daemon=True)
    transport._web_projection_scan_at = 0
    worker.start()
    try:
        deadline = time.monotonic() + 20
        while not _read_json(mirror)["deliveries"].get("web." + message["message_id"], {}).get("verified"):
            assert time.monotonic() < deadline, "Original result remained undelivered by the body worker"
            time.sleep(.02)
    finally:
        service.close()
        worker.join(10)
    assert not worker.is_alive()
    sent = provider.writes[len(writes):]
    assert sent and all(profile == "steward-app" for profile, _ in sent)
    # Compare all provider-visible parts, so a retained tail marker cannot hide
    # a missing opening, reordered remainder or duplicate part.
    parts = [text for _, text in sent]
    if len(parts) > 1:
        for index, text in enumerate(parts, 1):
            marker = f"（{index}/{len(parts)}）\n\n"
            assert text.startswith(marker)
            parts[index - 1] = text[len(marker):]
    prefix = "**LoopX（App）**\n\n"
    if not legacy_result:
        prefix += f"[查看对应提问]({question_link})\n\n"
    remaining = prefix + expected
    for index, text in enumerate(parts):
        assert remaining.startswith(text)
        remaining = remaining[len(text):]
        if index < len(parts) - 1:
            # Separate provider messages supply the paragraph boundary; the
            # rich-post serializer removes trailing newlines from each part.
            remaining = remaining.lstrip("\n")
    assert remaining == ""
    original_mirror = mirror.read_bytes()
    phase = _read_json(mirror)["deliveries"]["web." + message["message_id"]]
    if not legacy_result:
        assert phase["question_link"] == question_link
        del provider.messages[question_ref]["message_app_link"]
    writes = list(provider.writes)
    runner = transport.runner

    def unavailable(args, cwd=None, timeout=None):
        if "+messages-mget" in args and args[args.index("--message-ids") + 1].startswith("om_out_"):
            return {"returncode": 1, "stdout": ""}
        return runner(args, cwd, timeout)

    monkeypatch.setattr(transport, "runner", unavailable)
    clock = datetime.now(timezone.utc) + timedelta(minutes=10)
    drain(sender.root, runtime.registry_path, store, sender, now=clock)
    state = _read_json(_root(sender.root) / "replies" / route["request_id"] / "conclusion.delivery.json")
    assert state["status"] == "verification_required" and state["attempt"] == phase["attempt"]
    assert provider.writes == writes
    monkeypatch.setattr(transport, "runner", runner)
    recovered = ChatSessionStore(store.root.parent)
    restarted = LarkManagerReturnTransport(sender.server, sender.root)
    drain(sender.root, runtime.registry_path, recovered, restarted, now=clock + timedelta(minutes=10))
    drain(sender.root, runtime.registry_path, recovered, restarted, now=clock + timedelta(minutes=20))
    status = reply_status(sender.root, route)[0]
    assert status["status"] == "delivered"
    assert provider.writes == writes and mirror.read_bytes() == original_mirror
    assert result_path.read_bytes() == frozen_result
    assert capture.read_bytes() == starts
    assert store._turn_path(session["session_id"], turn["turn_id"]).read_bytes() == frozen_turn
    returned = [item for item in recovered.messages(session["session_id"])
                if item.get("origin") == "manager_followup" and item["turn_id"] == turn["turn_id"]]
    assert len(returned) == 1 and all(value in returned[0]["text"] for value in remainder.values())
    agenda = read_delegation_turn_context(sender.root, runtime.registry_path,
        route["goal_id"], route["agent_id"])["unfinished_delegations"]["items"]
    assert next(item for item in agenda if item["request_id"] == route["request_id"])["remaining_work"] == remainder
    code, snapshot = request(f"/api/chat/sessions/{session['session_id']}")
    assert code == 200
    actual = next(item for item in snapshot["messages"] if item["message_id"] == message["message_id"])
    assert actual["text"] == returned[0]["text"] and actual["return_delivery"]["status"] == "delivered"


def test_web_result_recovers_negative_question_link_with_plain_text_downgrade(web_return, monkeypatch):
    import threading
    import time
    from loopx.extensions.lark.goal_topic_runtime_service import LarkGoalTopicRuntimeService

    sender, session, turn, route, provider, transport, mirror, _, request = web_return
    runtime, store = transport.core.controller, transport.core.controller.store
    question = next(item for item in store.messages(session["session_id"])
                    if item["role"] == "user" and item["turn_id"] == turn["turn_id"])
    question_ref = _read_json(mirror)["deliveries"]["web." + question["message_id"]]["attempt"]["message_ref"]
    question_link = ("https://applink.feishu.cn/client/chat/open?openChatId="
                     f"{provider.messages[question_ref]['chat_id']}&position=-1")
    provider.messages[question_ref]["message_app_link"] = question_link
    body = r"Concrete result for @contributor.\nDetails: <at unsupported>quoted</at>"
    downgraded = "Concrete result for ＠contributor.\nDetails: ‹at unsupported>quoted‹/at>"
    report(sender.root, route["goal_id"], route["agent_id"], route["request_id"], "conclusion", body)
    provenance = f"协作回复 · {route['agent_id']} · 委托 {route['request_id'][:8]}"
    writes = list(provider.writes)
    drain(sender.root, runtime.registry_path, store, sender)
    assert provider.writes == writes
    message = next(item for item in store.messages(session["session_id"])
                   if item.get("origin") == "manager_followup" and item["turn_id"] == turn["turn_id"])
    service = LarkGoalTopicRuntimeService(snapshot_provider=lambda: {}, runtime_root=transport.runtime_root,
        runtime_controller=runtime, private_conversations=transport)
    worker = threading.Thread(target=service._reconcile_private, daemon=True)
    transport._web_projection_scan_at = 0
    worker.start()
    try:
        deadline = time.monotonic() + 20
        while not _read_json(mirror)["deliveries"].get("web." + message["message_id"], {}).get("verified"):
            assert time.monotonic() < deadline
            time.sleep(.02)
    finally:
        service.close()
        worker.join(10)
    assert not worker.is_alive()
    expected_sent = f"**LoopX（App）**\n\n[查看对应提问]({question_link})\n\n{downgraded}\n\n{provenance}"
    assert provider.writes[len(writes):] == [("steward-app", expected_sent)]
    original_mirror = mirror.read_bytes()
    phase = _read_json(mirror)["deliveries"]["web." + message["message_id"]]
    assert phase["question_link"] == question_link and phase["text"] == expected_sent
    del provider.messages[question_ref]["message_app_link"]
    writes = list(provider.writes)
    runner = transport.runner

    def unavailable(args, cwd=None, timeout=None):
        if "+messages-mget" in args and args[args.index("--message-ids") + 1].startswith("om_out_"):
            return {"returncode": 1, "stdout": ""}
        return runner(args, cwd, timeout)

    monkeypatch.setattr(transport, "runner", unavailable)
    clock = datetime.now(timezone.utc) + timedelta(minutes=10)
    drain(sender.root, runtime.registry_path, store, sender, now=clock)
    state = _read_json(_root(sender.root) / "replies" / route["request_id"] / "conclusion.delivery.json")
    assert state["status"] == "verification_required" and state["attempt"] == phase["attempt"]
    monkeypatch.setattr(transport, "runner", runner)
    recovered = ChatSessionStore(store.root.parent)
    restarted = LarkManagerReturnTransport(sender.server, sender.root)
    drain(sender.root, runtime.registry_path, recovered, restarted, now=clock + timedelta(minutes=10))
    assert reply_status(sender.root, route)[0]["status"] == "delivered"
    assert provider.writes == writes and mirror.read_bytes() == original_mirror
    code, snapshot = request(f"/api/chat/sessions/{session['session_id']}")
    assert code == 200
    actual = next(item for item in snapshot["messages"] if item["message_id"] == message["message_id"])
    assert body in actual["text"] and actual["return_delivery"]["status"] == "delivered"


@pytest.mark.parametrize("fault", ["unknown", "revoked-after-read", "audience", "body"])
def test_web_result_keeps_unknown_or_revoked_mirror_without_duplicate_delivery(web_return, monkeypatch, fault):
    sender, session, turn, route, provider, transport, mirror, flush, _ = web_return
    store, registry = transport.core.controller.store, transport.core.controller.registry_path
    report(sender.root, route["goal_id"], route["agent_id"], route["request_id"], "conclusion", "Frozen worker result")
    drain(sender.root, registry, store, sender)
    message = next(item for item in store.messages(session["session_id"])
                   if item.get("origin") == "manager_followup" and item["turn_id"] == turn["turn_id"])
    if fault == "unknown":
        provider.lose_next_reply = True
        transport._web_projection_scan_at = 0
        transport.reconcile()
        phase = _read_json(mirror)["deliveries"]["web." + message["message_id"]]
        assert phase["started"] and not phase.get("attempt")
    else:
        flush(message["message_id"])
        phase = _read_json(mirror)["deliveries"]["web." + message["message_id"]]

        def narrow_scope():
            value = transport.bindings.read()
            binding = next(item for item in value["bindings"] if item["binding_id"] == session["steward_context"]["binding_id"])
            binding.update(goal_scope="selected", goal_ids=[])
            _atomic_write_json(transport.bindings.path, value)

        if fault == "revoked":
            transport.bindings.disconnect(session["steward_context"]["binding_id"],
                expected_revision=transport.bindings.read()["revision"])
        elif fault == "scope":
            narrow_scope()
        elif fault in {"revoked-after-read", "scope-after-read"}:
            runner = transport.runner

            def revoked_after_read(args, cwd=None, timeout=None):
                result = runner(args, cwd, timeout)
                if "+messages-mget" in args and args[args.index("--message-ids") + 1] == phase["attempt"]["message_ref"]:
                    if fault == "scope-after-read":
                        narrow_scope()
                    else:
                        transport.bindings.disconnect(session["steward_context"]["binding_id"],
                            expected_revision=transport.bindings.read()["revision"])
                return result

            monkeypatch.setattr(transport, "runner", revoked_after_read)
        elif fault == "receipt":
            row = _read_json(mirror)
            row["deliveries"]["web." + message["message_id"]]["attempt"] = next(
                item["attempt"] for key, item in row["deliveries"].items()
                if key != "web." + message["message_id"] and item.get("verified"))
            _atomic_write_json(mirror, row)
        else:
            target = provider.messages[phase["attempt"]["message_ref"]]
            if fault == "audience":
                target["chat_id"] = "oc_another_audience"
            else:
                target["body"] = {"content": json.dumps({"zh_cn": {"title": "", "content": [[{"tag": "text", "text": "Different result"}]]}})}
    writes = list(provider.writes)
    for minutes in [10, 20]:
        transport.reconcile()
        drain(sender.root, registry, ChatSessionStore(store.root.parent),
              LarkManagerReturnTransport(sender.server, sender.root),
              now=datetime.now(timezone.utc) + timedelta(minutes=minutes))
    assert provider.writes == writes
    assert reply_status(sender.root, route)[0]["status"] != "delivered"
    assert len([item for item in store.messages(session["session_id"])
                if item.get("origin") == "manager_followup" and item["turn_id"] == turn["turn_id"]]) == 1


def test_web_result_identical_updates_keep_distinct_mirrors_and_final_scope(web_return):
    sender, session, turn, route, provider, transport, mirror, flush, _ = web_return
    runtime, store = transport.core.controller, transport.core.controller.store
    capture = store.root.parent.parent / "requests.jsonl"
    starts = capture.read_bytes()
    remainder = {"summary": "Installation remains", "resume_when": "Original installation evidence is available"}
    ids, attempts = [], []
    for index, update in enumerate([None, "same-observation", "qualified-final"]):
        body = "Repeated original observation" if index < 2 else "Original installation independently verified"
        report(sender.root, route["goal_id"], route["agent_id"], route["request_id"], "conclusion", body,
               remaining_work=remainder if index < 2 else None, update_id=update)
        clock = datetime.now(timezone.utc) + timedelta(minutes=10 * (index + 1))
        drain(sender.root, runtime.registry_path, store, sender, now=clock)
        returned = [item for item in store.messages(session["session_id"])
                    if item.get("origin") == "manager_followup" and item["turn_id"] == turn["turn_id"]]
        assert len(returned) == index + 1
        message = returned[-1]
        ids.append(message["message_id"])
        flush(message["message_id"])
        writes = list(provider.writes)
        drain(sender.root, runtime.registry_path, store, sender, now=clock + timedelta(minutes=5))
        assert all(item["status"] == "delivered" for item in reply_status(sender.root, route))
        assert provider.writes == writes
        attempts.append(_read_json(mirror)["deliveries"]["web." + message["message_id"]]["attempt"]["provider_receipt"])
    assert len(set(ids)) == len(set(attempts)) == 3
    assert len([body for _, body in provider.writes if "Repeated original observation" in body]) == 2
    agenda = read_delegation_turn_context(sender.root, runtime.registry_path,
        route["goal_id"], route["agent_id"])["unfinished_delegations"]["items"]
    assert not any(item["request_id"] == route["request_id"] for item in agenda)
    assert capture.read_bytes() == starts


@pytest.mark.parametrize(("private_return", "return_root", "fault"), [
    ("native", "shared", "lost_once"),
    ("legacy", "separate", "lost_twice"),
    ("native", "shared", "revoked"),
    ("native", "shared", "rate_limit"),
    ("native", "shared", "at_retry_cutoff"),
], indirect=["private_return", "return_root"])
def test_worker_return_lost_response_does_not_republish_after_restart(private_return, fault, monkeypatch):
    sender, session, turn, route, _, provider, transport, replies = private_return
    controller = transport.core.controller
    store = controller.store
    capture = store.root.parent.parent / "requests.jsonl"
    starts = capture.read_bytes()
    provider.verify_replies = fault != "late_readback"
    original_runner = transport.runner
    clock = [1_800_000_000.0]
    monkeypatch.setattr("loopx.extensions.lark.inbox_reply.time", lambda: clock[0], raising=False)
    elapsed = [0.0]
    monkeypatch.setattr("loopx.extensions.lark.inbox_reply.monotonic", lambda: elapsed[0])
    clock_changes = {
        "expired": (3600, 3600), "just_inside_window": (3569.5, 3569.5),
        "at_retry_cutoff": (3570, 3570), "wall_clock_rewind": (-1, 1), "monotonic_cutoff": (1, 3570),
    }
    recovers_ack = {"lost_once", "late_readback", "just_inside_window"}
    suppresses_replay = {"revoked", "expired", "output_withheld", "at_retry_cutoff", "wall_clock_rewind", "monotonic_cutoff"}
    wire_calls = []
    accepted = {}

    def send_with_fault(args, cwd=None, timeout=None):
        if "--dry-run" in args or "--idempotency-key" not in args or "--content" not in args:
            return original_runner(args, cwd, timeout)
        key = args[args.index("--idempotency-key") + 1]
        wire_calls.append(tuple(args))
        if len(wire_calls) == 1 and fault == "rate_limit":
            return {"returncode": 1, "stderr": json.dumps({"error": {"type": "api", "subtype": "rate_limit", "code": 429}})}
        if key not in accepted:
            accepted[key] = original_runner(args, cwd, timeout)
        if fault == "output_withheld":
            return {"returncode": 1, "stderr": json.dumps({"error": {"type": "policy", "subtype": "content_safety"}})}
        if fault == "revoked":
            _write(_root(sender.root) / "policy.json", {"schema_version": POLICY_SCHEMA, "sources": {}})
        if len(wire_calls) == 1 and fault in clock_changes:
            wall_delta, elapsed_delta = clock_changes[fault]
            clock[0] += wall_delta
            elapsed[0] += elapsed_delta
        if fault == "lost_twice" or fault in suppresses_replay or (fault in recovers_ack and len(wire_calls) == 1):
            raise TimeoutError("connection closed after provider acceptance")
        return accepted[key]

    transport.runner = send_with_fault
    rid = route["request_id"]
    acknowledge(sender.root, route["goal_id"], route["agent_id"], rid, "adopt", "Inspect original request")
    report(sender.root, route["goal_id"], route["agent_id"], rid, "conclusion", "Verified late result")
    drain(sender.root, controller.registry_path, store, sender)
    state = reply_status(sender.root, route)[0]
    if fault == "rate_limit":
        assert state["status"] == "retry_pending" and len(replies) == 0 and len(wire_calls) == 1
    elif fault in recovers_ack:
        assert state["status"] == ("verification_required" if fault == "late_readback" else "delivered")
        assert len(wire_calls) == 2
        assert wire_calls[0] == wire_calls[1]
    else:
        assert (state["status"], state["error"]) == ("explicit_unverified", "provider_locator_unavailable")
        assert len(wire_calls) == (1 if fault in suppresses_replay else 2)
    if fault != "rate_limit":
        assert len(replies) == 1
    accepted.clear()  # The provider no longer remembers the original UUID.
    provider.verify_replies = True
    recovered = ChatSessionStore(store.root.parent)
    drain(sender.root, controller.registry_path, recovered, LarkManagerReturnTransport(sender.server, sender.root),
          now=datetime.now(timezone.utc) + timedelta(hours=2))
    after = reply_status(sender.root, route)[0]
    assert after["status"] == ("delivered" if fault in recovers_ack or fault == "rate_limit" else "explicit_unverified")
    assert len(replies) == 1 and len(wire_calls) == (1 if fault in suppresses_replay else 2)
    returned = [r for r in recovered.messages(session["session_id"]) if r.get("origin") == "manager_followup"]
    assert len(returned) == 1 and returned[0]["turn_id"] == turn["turn_id"]
    assert capture.read_bytes() == starts


@pytest.mark.parametrize(("private_return", "return_root", "interrupted_at"), [
    ("native", "shared", "accepted"),
    ("legacy", "separate", "preview"),
], indirect=["private_return", "return_root"])
def test_worker_restart_between_preview_and_locator(private_return, interrupted_at, monkeypatch):
    sender, session, turn, route, _, provider, transport, replies = private_return
    controller = transport.core.controller
    store = controller.store
    host_requests = store.root.parent.parent / "requests.jsonl"
    original_requests = host_requests.read_bytes()
    acknowledge(sender.root, route["goal_id"], route["agent_id"], route["request_id"], "adopt", "Inspect result")
    report(sender.root, route["goal_id"], route["agent_id"], route["request_id"], "conclusion", "Original result")
    provider.verify_replies = True
    original_runner = transport.runner

    class WorkerStopped(BaseException):
        """Interrupt without running the ordinary provider-error settlement."""

    def interrupt(args, *runner_args, **kwargs):
        result = original_runner(args, *runner_args, **kwargs)
        if "--content" in args and ("--dry-run" in args) == (interrupted_at == "preview"):
            raise WorkerStopped
        return result

    with monkeypatch.context() as patch:
        patch.setattr(transport, "runner", interrupt)
        with pytest.raises(WorkerStopped):
            drain(sender.root, controller.registry_path, store, sender)

    accepted = interrupted_at == "accepted"
    assert len(replies) == int(accepted)
    assert reply_status(sender.root, route)[0]["status"] == ("verification_required" if accepted else "queued")
    reopened = ChatSessionStore(store.root.parent)
    recovered = LarkManagerReturnTransport(sender.server, sender.root)
    for minutes in (120, 125):
        drain(sender.root, controller.registry_path, reopened, recovered,
              now=datetime.now(timezone.utc) + timedelta(minutes=minutes))
    final = reply_status(sender.root, route)[0]
    assert final["status"] == ("explicit_unverified" if accepted else "delivered")
    if accepted:
        assert final["error"] == "provider_locator_unavailable"
    assert len(replies) == 1
    returns = [message for message in reopened.messages(session["session_id"]) if message.get("origin") == "manager_followup"]
    assert [message["turn_id"] for message in returns] == [turn["turn_id"]]
    assert host_requests.read_bytes() == original_requests


@pytest.mark.parametrize(("private_return", "return_root", "accepted", "transport_outage"), [
    ("native", "shared", True, False),
    ("legacy", "separate", False, False),
], indirect=["private_return", "return_root"])
def test_upgrade_of_uncheckpointed_worker_preserves_original_return(private_return, accepted, transport_outage):
    sender, session, turn, route, _, provider, transport, replies = private_return
    controller = transport.core.controller
    store = controller.store
    acknowledge(sender.root, route["goal_id"], route["agent_id"], route["request_id"], "adopt", "Inspect receipt")
    report(sender.root, route["goal_id"], route["agent_id"], route["request_id"], "conclusion", "Original result")
    provider.verify_replies = True

    class WorkerStopped(BaseException):
        pass

    class PreviousTransport:
        # The old worker stored the transcript first and could post before its
        # first durable provider callback. Both interruptions left it queued.
        def send_with_attempt(self, route, session, turn, text, record):
            if accepted:
                def stop_before_locator(attempt):
                    raise WorkerStopped
                sender.send_with_attempt(route, session, turn, text, stop_before_locator)
            raise WorkerStopped

    with pytest.raises(WorkerStopped):
        drain(sender.root, controller.registry_path, store, PreviousTransport())
    before = [m for m in store.messages(session["session_id"]) if m.get("origin") == "manager_followup"]
    assert len(before) == 1 and "return_dispatch_provider" not in before[0]
    assert len(replies) == int(accepted)
    assert reply_status(sender.root, route)[0]["status"] == "queued"

    recovered = ChatSessionStore(store.root.parent)
    if transport_outage:
        def unavailable(*args):
            raise OSError("transport unavailable")
        drain(sender.root, controller.registry_path, recovered, unavailable)
        assert reply_status(sender.root, route)[0]["status"] == "retry_pending"
    for minutes in (120, 125):
        drain(sender.root, controller.registry_path, recovered, sender,
              now=datetime.now(timezone.utc) + timedelta(minutes=minutes))
    state = reply_status(sender.root, route)[0]
    assert (state["status"], state["error"]) == ("explicit_unverified", "provider_locator_unavailable")
    assert len(replies) == int(accepted)
    original = recovered.read_history_message(session["session_id"], before[0]["message_id"])
    assert original == before[0] and original["turn_id"] == turn["turn_id"]


@pytest.mark.parametrize(("private_return", "return_root"), [("native", "shared")], indirect=True)
def test_fresh_return_resumes_when_binding_observation_recovers(private_return, monkeypatch):
    from loopx.capabilities.native_chat.transports import ChatConversationTransports

    sender, session, _, route, _, provider, transport, replies = private_return
    controller = transport.core.controller
    store = controller.store
    composition = ChatConversationTransports(observe_default=transport.bindings.observe,
        transports=[SimpleNamespace(transport_ref="another-transport")])
    composition.bindings, composition.default_return = transport.bindings, sender
    provider.verify_replies = True
    acknowledge(sender.root, route["goal_id"], route["agent_id"], route["request_id"], "adopt", "Inspect receipt")
    report(sender.root, route["goal_id"], route["agent_id"], route["request_id"], "conclusion", "Original result")

    def unavailable(*args, **kwargs):
        raise OSError("provider observation unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(transport.bindings, "session_context", unavailable)
        drain(sender.root, controller.registry_path, store, composition)
    assert reply_status(sender.root, route)[0]["status"] in {"queued", "retry_pending"} and replies == []
    for minutes in (120, 125):
        drain(sender.root, controller.registry_path, store, composition,
              now=datetime.now(timezone.utc) + timedelta(minutes=minutes))
    assert reply_status(sender.root, route)[0]["status"] == "delivered" and len(replies) == 1
    assert len([m for m in store.messages(session["session_id"]) if m.get("origin") == "manager_followup"]) == 1


def test_fresh_return_resumes_when_binding_index_read_recovers(private_return, monkeypatch):
    from loopx.capabilities.native_chat.transports import ChatConversationTransports

    sender, session, _, route, _, provider, transport, replies = private_return
    controller = transport.core.controller
    store = controller.store
    composition = ChatConversationTransports(observe_default=transport.bindings.observe,
        transports=[SimpleNamespace(transport_ref="another-transport")])
    composition.bindings, composition.default_return = transport.bindings, sender
    provider.verify_replies = True
    acknowledge(sender.root, route["goal_id"], route["agent_id"], route["request_id"], "adopt", "Inspect receipt")
    report(sender.root, route["goal_id"], route["agent_id"], route["request_id"], "conclusion", "Original result")

    def unavailable(*args, **kwargs):
        raise OSError("binding index unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(composition, "return_dispatch_provider", unavailable)
        drain(sender.root, controller.registry_path, store, composition)
    assert reply_status(sender.root, route)[0]["status"] in {"queued", "retry_pending"} and replies == []
    assert not [m for m in store.messages(session["session_id"]) if m.get("origin") == "manager_followup"]

    for minutes in (120, 125):
        drain(sender.root, controller.registry_path, store, composition,
              now=datetime.now(timezone.utc) + timedelta(minutes=minutes))
    assert reply_status(sender.root, route)[0]["status"] == "delivered" and len(replies) == 1
    followups = [m for m in store.messages(session["session_id"]) if m.get("origin") == "manager_followup"]
    assert len(followups) == 1
    assert followups[0].get("return_dispatch_provider") == "lark"
