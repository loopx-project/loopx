"""Bound external project Chat uses Core Session, queue, and exact stop."""
from contextlib import closing
import time
import json
import uuid

import pytest

from extensions.test_lark_private_manager_returns import private_return, return_root  # noqa: F401
from test_chat_ordinary_project import ordinary  # noqa: F401, F811
from test_native_steward_private import steward  # noqa: F401
from test_manager_context_roundtrip import flow  # noqa: F401
from loopx.capabilities.native_chat.conversation_bindings import ChatConversationBindings
from loopx.extensions.lark.conversation_identity import identity_ref
from tests.control_plane.canonical_authority_fixture import managed_module_sqlite_runtime


@pytest.fixture(autouse=True, scope="module")
def _module_sqlite_runtime(tmp_path_factory):
    with managed_module_sqlite_runtime(tmp_path_factory, prefix="chat-conv-bind-rt-"):
        yield


def _with_result_inventory(code, inventory):
    start = code.index('    elif method == "thread/turns/list":')
    end = code.index('    else:\n        result = {}', start)
    return code[:start] + f'''    elif method in {{"thread/turns/list", "thread/items/list", "thread/backgroundTerminals/list"}}:
        data = json.load(open({str(inventory)!r})) if __import__("os").path.exists({str(inventory)!r}) else {{}}
        result = {{"data": data.get(method, [])}}
''' + code[end:]


@pytest.mark.parametrize("fault", ["revoked", "reservation-crash"])
def test_original_project_worker_reviews_existing_partial_results_without_business_replay(ordinary, monkeypatch, fault):  # noqa: F811
    from datetime import datetime, timedelta, timezone
    from pathlib import Path
    from loopx.extensions.lark.private_conversations import LarkPrivateConversations
    from loopx.extensions.lark.private_progress import presentation_phase
    from test_lark_private_conversations import connect

    store, runtime, _, _, capture, fake, workspace = ordinary
    work = {"remaining": "Confirm the existing update", "dependency": "Original source outage", "effects_settled": True}
    partial = "Only part was confirmed.\n<loopx-review-json>" + json.dumps({
        "message": "", "unfinished_work": work}) + "</loopx-review-json>"
    inventory = workspace / "native-result-inventory.json"
    code = fake.read_text().replace("turn_count = 0", f"turn_count = 100 if __import__('os').path.exists({str(inventory)!r}) else 0")
    start = code.index("        response = 'Visible runtime response.")
    end = code.index('        print(json.dumps({"method": "item/agentMessage/delta"', start)
    code = code[:start] + f'''        response = {partial!r} if "Core admitted ONE read-only review" not in json.dumps(request["params"]) or {fault == 'review-metadata'!r} else "Existing local result verified; no business operation was repeated."
''' + code[end:]
    marker = '        result = {"thread": {"id": "durable-thread"},'
    code = code.replace(marker, '''        permissions = request.get("params", {}).get("permissions")
        result = {**({"activePermissionProfile": {"id": permissions}, "runtimeWorkspaceRoots": [request["params"]["cwd"]]} if permissions else {}), "thread": {"id": "durable-thread"},''')
    code = _with_result_inventory(code, inventory)
    fake.write_text(code)
    store, runtime, provider, transport = connect(ordinary)
    with closing(runtime):
        event = provider.event("notes-app", "old-partial-result", "Confirm the requested update")
        transport.admit("notes-app", event)
        binding = next(row for row in transport.bindings.read()["bindings"] if row["transport_ref"] == "notes-app")
        ref = identity_ref(binding["provider_ref"], event["message_id"])
        original = transport.core.read_request(ref)
        sid = original["session_id"]
        ended = runtime.wait_for_turn(session_id=sid, turn_id=original["turn_id"], timeout_sec=10)
        assert ended["status"] == "completed" and ended["response"]["unfinished_work"] == work
        transport.reconcile()
        path = transport.root / f"{ref}.json"
        old_delivery = json.loads(path.read_text())["deliveries"]["terminal"]
        store.update_turn(sid, original["turn_id"],
            completed_at=(datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat())
        ended = store.load_turn(sid, original["turn_id"])
        old_bytes = store._turn_path(sid, original["turn_id"]).read_bytes()
        native = ended["upstream_turn_id"]
        inventory.write_text(json.dumps({"thread/turns/list": [{"id": native, "status": "completed"}],
            "thread/items/list": [{"turnId": native, "item": {"id": "user", "type": "userMessage"}},
                {"turnId": native, "item": {"id": "effect", "type": "commandExecution", "status": "failed", "exitCode": 130}},
                {"turnId": native, "item": {"id": "answer", "type": "agentMessage", "phase": "final_answer", "text": partial}}],
            "thread/backgroundTerminals/list": [{"itemId": "effect", "processId": "owned"}] if fault == "background" else []}))
        artifact = workspace / "existing-result.md"
        artifact.write_text("Already produced by the original execution.\n")
        retained = artifact.read_bytes()
        if fault not in {"owned-adapter", "background"}:
            runtime.adapters.pop(sid).close_session()
        owner = runtime.adapters.get(sid)
        Path(store.load_session(sid)["codex_home"]).mkdir(parents=True, exist_ok=True)
        if fault == "source-changed":
            provider.messages[event["message_id"]]["content"] = "Revised request"
        elif fault == "stop":
            transport.admit("notes-app", provider.event("notes-app", "later-stop", "/stop"))
        elif fault == "revoked":
            transport.bindings.disconnect(original["binding_id"], expected_revision=transport.bindings.read()["revision"])
        elif fault == "queued":
            store.create_queued_turn(sid, client_turn_id="newer-input", message="New input first", origin="web")

        def worker():
            return LarkPrivateConversations(controller=runtime, runtime_root=store.root.parent,
                runner=provider, cli_bin="lark-cli")

        selected = worker()
        if fault == "reservation-crash":
            enqueue = runtime.enqueue_turn
            with monkeypatch.context() as crash:
                crash.setattr(runtime, "enqueue_turn", lambda **_: (_ for _ in ()).throw(OSError("reservation crash")))
                with pytest.raises(OSError, match="reservation crash"):
                    selected.reconcile_request(path)
            assert runtime.enqueue_turn == enqueue
            selected = worker()
        if fault == "revoked":
            selected.reconcile()  # The original service contains a revoked-source read failure.
        else:
            selected.reconcile_request(path)
        recovered = selected.core.read_request(ref)
        if fault in {"owned-adapter", "background", "source-changed", "stop", "revoked", "queued"}:
            assert recovered["turn_id"] == original["turn_id"] and not recovered.get("context_recovery")
            if fault == "owned-adapter":
                assert runtime.adapters[sid] is owner and owner.healthcheck()
                calls = [json.loads(line) for line in capture.read_text().splitlines()]
                assert sum(row.get("method") == "turn/start" for row in calls) == 1
        else:
            assert recovered["turn_id"] != original["turn_id"]
            assert recovered["context_recovery"]["read_only_review"] is True
            assert recovered["context_recovery"]["unfinished_work"] == work
            assert not any(recovered["context_recovery"].get(k) for k in ["work_attempt", "quota_attempt", "routing_attempt", "answer_review"])
            result = runtime.wait_for_turn(session_id=sid, turn_id=recovered["turn_id"], timeout_sec=10)
            assert result["status"] == ("failed" if fault == "review-metadata" else "completed"), result
            selected.reconcile_request(path)
            delivered = json.loads(path.read_text())
            assert delivered["deliveries"]["terminal"] == old_delivery
            assert delivered["deliveries"][presentation_phase(recovered, "terminal")]["verified"]
            assert selected.health()[original["binding_id"]]["pending_count"] == 1
            assert not selected.core.context_recovery_candidate(ref)
            writes = list(provider.writes)
            selected.reconcile_request(path)
            assert provider.writes == writes
            calls = [json.loads(line) for line in capture.read_text().splitlines()]
            starts = [row["params"] for row in calls if row.get("method") == "turn/start"]
            assert len(starts) == 2 and starts[-1]["permissions"] == "loopx_workspace_only_read"
            assert "Core admitted ONE read-only review" in starts[-1]["input"][0]["text"]
            assert not any(row.get("method") in {"thread/fork", "thread/inject_items"} for row in calls)
        assert store._turn_path(sid, original["turn_id"]).read_bytes() == old_bytes
        assert artifact.read_bytes() == retained


def test_quota_backlog_observes_a_later_source_stop_before_new_admission(ordinary, monkeypatch):  # noqa: F811
    command = "stop"
    from datetime import datetime, timedelta, timezone
    from loopx.capabilities.native_chat import external_conversations
    from test_lark_private_conversations import connect

    store, runtime, provider, transport = connect(ordinary)
    fake = ordinary[-2]
    fake.write_text(fake.read_text().replace('"codexErrorInfo": "cyberPolicy"',
        '"codexErrorInfo": "usageLimitExceeded"').replace(
        '            print(json.dumps({"method": "item/agentMessage/delta", "params": {"threadId": "durable-thread", "turnId": active_turn, "delta": "Partial answer."}}), flush=True)\n', ''))
    with closing(runtime):
        transport.admit("notes-app", provider.event("notes-app", "quota-stop", "typed terminal failure"))
        row = transport.core.pending()[0]
        failed = runtime.wait_for_turn(session_id=row["session_id"], turn_id=row["turn_id"], timeout_sec=10)
        assert failed["error_code"] == "usage_limit_exceeded"
        transport.reconcile()
        clock = datetime.now(timezone.utc) + timedelta(seconds=61)
        class AfterBackoff(datetime):
            @classmethod
            def now(cls, tz=None):
                return clock
        monkeypatch.setattr(external_conversations, "datetime", AfterBackoff)
        original = transport.core.read_request(row["request_ref"])
        assert transport.core._context_recovery_plan(original, discovery_only=True)["recovery_candidate"]
        transport.admit("steward-app", provider.event("steward-app", "unrelated-stop", "/stop"))
        assert transport.core._context_recovery_plan(original, discovery_only=True)["recovery_candidate"]
        assert transport.health()[row["binding_id"]]["pending_count"] == 1
        transport.admit("notes-app", provider.event("notes-app", "later-stop", f"/{command}"))
        transport.reconcile()
        assert transport.health()[row["binding_id"]]["pending_count"] == 0
        calls = ordinary[4].read_bytes()
        assert not transport.core._context_recovery_plan(original, discovery_only=True)["recovery_candidate"]
        assert ordinary[4].read_bytes() == calls
        assert store.load_turn(row["session_id"], row["turn_id"]) == failed
        transport.admit("notes-app", provider.event("notes-app", "future-request", "A new independent request"))
        newer = next(x for x in transport.core.pending() if x.get("message") == "A new independent request")
        completed = runtime.wait_for_turn(session_id=newer["session_id"], turn_id=newer["turn_id"], timeout_sec=10)
        assert completed["status"] == "completed"
        transport.reconcile()
        from loopx.extensions.lark.private_conversations import LarkPrivateConversations
        restarted = LarkPrivateConversations(controller=runtime, runtime_root=transport.runtime_root,
            runner=provider, cli_bin="lark-cli")
        before = ordinary[4].read_bytes(), list(provider.calls)
        assert restarted.health()[row["binding_id"]]["pending_count"] == 0
        assert (ordinary[4].read_bytes(), provider.calls) == before
        assert store.load_turn(row["session_id"], row["turn_id"]) == failed


def test_original_retry_yields_to_a_newer_equivalent_lark_request(ordinary, monkeypatch):  # noqa: F811
    lost_receipt = True
    from datetime import datetime, timedelta, timezone

    from loopx.capabilities.native_chat import external_conversations
    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter
    from test_lark_private_conversations import connect

    store, runtime, provider, transport = connect(ordinary)
    capture, fake = ordinary[4:6]
    fake.write_text(fake.read_text().replace(
        'if "typed terminal failure" in json.dumps(request.get("params") or {}):',
        'if turn_count == 1 and "typed terminal failure" in json.dumps(request.get("params") or {}):',
    ).replace('"codexErrorInfo": "cyberPolicy"',
        '"codexErrorInfo": "usageLimitExceeded"').replace(
        '            print(json.dumps({"method": "item/agentMessage/delta", "params": {"threadId": "durable-thread", "turnId": active_turn, "delta": "Partial answer."}}), flush=True)\n', ''))

    def admit(profile, name, text):
        event = provider.event(profile, name, text)
        transport.admit(profile, event)
        provider_ref = transport._binding(profile)["provider_ref"]
        return transport.core.read_request(identity_ref(provider_ref, event["message_id"]))

    text = "typed terminal failure"
    with closing(runtime):
        original = admit("notes-app", "quota-original", text)
        sid, tid = original["session_id"], original["turn_id"]
        failed = runtime.wait_for_turn(session_id=sid, turn_id=tid, timeout_sec=10)
        assert failed["error_code"] == "usage_limit_exceeded" and failed["delta_count"] == 0
        transport.reconcile()
        original = transport.core.read_request(original["request_ref"])
        original_path = transport.root / f"{original['request_ref']}.json"
        failure_notice = json.loads(original_path.read_text())["deliveries"]["terminal"]
        failed_bytes = store._turn_path(sid, tid).read_bytes()
        lark_failure_writes = list(provider.writes)
        assert original["delivery_verified"] and lark_failure_writes

        # Leave new source inputs in the real FIFO before they become native Turns.
        resume = runtime.resume_session_queue
        queue_route = {}

        def hold_queue(**route):
            queue_route[route["session_id"]] = route

        monkeypatch.setattr(runtime, "resume_session_queue", hold_queue)
        unrelated = admit("steward-app", "other-source", text)
        distinct = admit("notes-app", "different-text", "Another request")
        assert unrelated["session_id"] != sid and distinct["session_id"] == sid

        class AfterBackoff(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.now(timezone.utc) + timedelta(seconds=61)

        monkeypatch.setattr(external_conversations, "datetime", AfterBackoff)
        monkeypatch.setattr(CodexAppServerAdapter, "failed_request_observation", staticmethod(lambda **_: {
            "thread_id": "durable-thread", "turn_id": failed["upstream_turn_id"],
            "only_original_user_item": True, "codex_error_info": "usageLimitExceeded",
            "quota_available": True, "quota_observed_at": AfterBackoff.now().timestamp() - 1}))
        assert transport.core.context_recovery_candidate(original["request_ref"])

        resend = provider.event("notes-app", "same-source-resend", text)
        resend_ref = identity_ref(transport._binding("notes-app")["provider_ref"], resend["message_id"])
        resend_client = f"external-{resend_ref}"
        if lost_receipt:
            def fail_before_queue(**_):
                raise OSError("Core queue unavailable")

            with monkeypatch.context() as fault:
                fault.setattr(runtime, "enqueue_turn", fail_before_queue)
                with pytest.raises(OSError, match="Core queue unavailable"):
                    transport.admit("notes-app", resend)
            assert transport.core.read_request(resend_ref)["session_id"] == sid
            assert store.turn_for_client(sid, resend_client) is None
            assert transport.core.context_recovery_candidate(original["request_ref"])

            write = external_conversations._atomic_write_json

            def lose_outer_receipt(path, row, **kwargs):
                if path.stem == resend_ref and row.get("status") == "accepted":
                    raise OSError("outer receipt unavailable")
                write(path, row, **kwargs)

            with monkeypatch.context() as fault:
                fault.setattr(external_conversations, "_atomic_write_json", lose_outer_receipt)
                with pytest.raises(OSError, match="outer receipt unavailable"):
                    transport.admit("notes-app", resend)
            prepared = transport.core.read_request(resend_ref)
            assert prepared["status"] == "prepared" and prepared["turn_id"] is None
        else:
            transport.admit("notes-app", resend)
            assert transport.core.read_request(resend_ref)["status"] == "accepted"

        resent = store.turn_for_client(sid, resend_client)
        assert resent["session_id"] == sid and resent["status"] == "queued"
        assert any(item["kind"] == "turn.queued" for item in store.events_after(sid, resent["turn_id"], None))
        expected_queue = {distinct["turn_id"], resent["turn_id"]}
        assert {row["turn_id"] for row in store.queued_turns(sid)} == expected_queue
        transport.reconcile_request(original_path)
        assert transport.core.read_request(original["request_ref"]) == original
        assert not transport.core.context_recovery_candidate(original["request_ref"])
        assert {row["turn_id"] for row in store.queued_turns(sid)} == expected_queue
        assert store._turn_path(sid, tid).read_bytes() == failed_bytes
        assert provider.writes == lark_failure_writes
        transport.admit("notes-app", resend)
        assert transport.core.read_request(resend_ref)["turn_id"] == resent["turn_id"]
        assert {row["turn_id"] for row in store.queued_turns(sid)} == expected_queue

        resume(**queue_route[sid])
        for request in (distinct, resent):
            finished = runtime.wait_for_turn(session_id=sid, turn_id=request["turn_id"], timeout_sec=10)
            assert finished["status"] == "completed"
        resend_path = transport.root / f"{resend_ref}.json"
        assert transport.reconcile_request(resend_path) == 1
        reply = json.loads(resend_path.read_text())["deliveries"]["terminal"]
        actual = provider.messages[reply["attempt"]["message_ref"]]
        assert reply["verified"] and actual["chat_id"] == resend["chat_id"]
        assert json.loads(actual["body"]["content"])["zh_cn"]["content"][0][0]["text"] == reply["text"]
        assert sum(call["method"] == "turn/start" for call in map(json.loads, capture.read_text().splitlines())) == 3
        assert transport.reconcile_request(resend_path) == 0
        assert json.loads(original_path.read_text())["deliveries"]["terminal"] == failure_notice
        assert store._turn_path(sid, tid).read_bytes() == failed_bytes


@pytest.fixture
def recorded_return_continuation(private_return, monkeypatch):  # noqa: F811
    """Use the real admission/recovery owners; only model/provider IO is fake."""
    from datetime import datetime, timedelta, timezone
    from pathlib import Path
    from loopx.capabilities import manager_context
    from loopx.capabilities.native_chat import external_conversations
    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter

    sender, session, _, route, _, provider, transport, _ = private_return
    runtime = transport.core.controller
    store = transport.core.controller.store
    runtime.adapters.pop(session["session_id"]).close_session()
    fake = Path(runtime.codex_bin)
    marker = fake.with_name("quota-failed-once")
    source = fake.read_text().replace('"codexErrorInfo": "cyberPolicy"', '"codexErrorInfo": "usageLimitExceeded"')
    source = source.replace('        if "typed terminal failure" in json.dumps(request.get("params") or {}):',
        f'        if "typed terminal failure" in json.dumps(request.get("params") or {{}}) and not __import__("os").path.exists({str(marker)!r}):\n'
        f'            open({str(marker)!r}, "w").close()')
    source = source.replace('            print(json.dumps({"method": "item/agentMessage/delta", "params": {"threadId": "durable-thread", "turnId": active_turn, "delta": "Partial answer."}}), flush=True)\n', '')
    fake.write_text(source)
    transport.runner = provider
    event = provider.event("steward-app", "quota-original", "typed terminal failure")
    if route["source_id"].startswith("lark:"):
        register = manager_context.register_ingress
        def legacy_ingress(root, **kwargs):
            if kwargs["message"] == event["content"]:
                kwargs["source_id"] = "lark:" + event["message_id"]
            return register(root, **kwargs)
        monkeypatch.setattr(manager_context, "register_ingress", legacy_ingress)
    transport.admit("steward-app", event)
    ref = identity_ref(session["steward_context"]["provider_ref"], event["message_id"])
    row = transport.core.read_request(ref)
    failed = runtime.wait_for_turn(session_id=row["session_id"], turn_id=row["turn_id"], timeout_sec=10)
    assert failed["status"] == "failed" and failed["delta_count"] == 0
    failed_path = store._turn_path(row["session_id"], row["turn_id"])
    failed_bytes = failed_path.read_bytes()
    transport.reconcile()
    clock = datetime.now(timezone.utc) + timedelta(seconds=61)
    class AfterBackoff(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock
    monkeypatch.setattr(external_conversations, "datetime", AfterBackoff)
    monkeypatch.setattr(CodexAppServerAdapter, "failed_request_observation", staticmethod(lambda **_: {
        "thread_id": "durable-thread", "turn_id": failed["upstream_turn_id"],
        "only_original_user_item": True, "codex_error_info": "usageLimitExceeded",
        "quota_available": True, "quota_observed_at": clock.timestamp() - 1}))
    # A restarted reply worker has no previous monotonic discovery hint.
    transport._context_recovery_probe_at.clear()
    transport.reconcile()
    row = transport.core.read_request(ref)
    assert row["turn_id"] != failed["turn_id"]
    turn = runtime.wait_for_turn(session_id=row["session_id"], turn_id=row["turn_id"], timeout_sec=10)
    assert turn["status"] == "completed" and turn["client_turn_id"].endswith("-quota-1")
    transport.reconcile()
    session = store.load_session(row["session_id"])
    delivered = manager_context.deliver(sender.root, runtime.registry_path,
        session=session, turn=turn, request={k: route[k] for k in ("goal_id", "agent_id")},
        source_store=store)
    route = {**route, "source_id": "lark:" + event["message_id"] if route["source_id"].startswith("lark:") else ref,
             "request_id": delivered["request_id"]}
    replies = []
    def runner(args, cwd=None, timeout=None):
        if "+messages-reply" not in args and not ("+messages-send" in args and "--content" in args):
            return provider(args, cwd, timeout)
        provider.calls.append(list(args))
        assert args[args.index("--profile") + 1] == "steward-app"
        if "--message-id" in args:
            assert args[args.index("--message-id") + 1] == event["message_id"]
        else:
            assert args[args.index("--chat-id") + 1] == event["chat_id"]
        content = args[args.index("--content") + 1]
        if "--dry-run" in args:
            data = {"api": [{"body": {"msg_type": "post", "content": content}}]}
        else:
            replies.append(list(args))
            provider.messages["om_out_recovered_worker"] = {
                "message_id": "om_out_recovered_worker",
                "msg_type": "post",
                "chat_id": event["chat_id"],
                "body": {"content": content},
            }
            if "+messages-reply" in args:
                provider.messages["om_out_recovered_worker"].update(
                    parent_id=event["message_id"],
                    root_id=event.get("root_id") or event["message_id"],
                )
            data = {"data": {"message_id": "om_out_recovered_worker"}}
        return {"returncode": 0, "stdout": json.dumps(data)}
    transport.runner = runner
    yield sender, session, turn, route, row, provider, transport, replies
    assert failed_path.read_bytes() == failed_bytes


def test_recorded_continuation_returns_original_worker_result_once_and_rejects_tampered_source(
    recorded_return_continuation,
):
    from datetime import datetime, timedelta, timezone
    from loopx.capabilities.manager_context import acknowledge
    from loopx.capabilities.manager_context.roundtrip import drain, report, reply_status
    from loopx.chat.store import ChatSessionStore, _atomic_write_json, _read_json

    sender, session, turn, route, row, provider, transport, replies = recorded_return_continuation
    controller = transport.core.controller
    store = controller.store

    # 1. Tampered continuation metadata or wrong sender must fail closed with zero replies.
    for fault in ("unrecorded", "review-policy", "source"):
        saved_files: list[tuple[object, bytes]] = []
        saved_sender = None
        if fault in {"unrecorded", "review-policy"}:
            roots = (transport.root, transport.core.root) if fault == "unrecorded" else (transport.core.root,)
            for root in roots:
                path = root / f"{row['request_ref']}.json"
                saved_files.append((path, path.read_bytes()))
                value = _read_json(path)
                if fault == "unrecorded":
                    value.pop("context_recovery")
                else:
                    value["context_recovery"]["read_only_review"] = True
                _atomic_write_json(path, value)
        else:
            record = _read_json(transport.root / f"{row['request_ref']}.json")
            msg_id = record["event"]["message_id"]
            saved_sender = (msg_id, provider.messages[msg_id]["sender"]["id"])
            provider.messages[msg_id]["sender"]["id"] = "ou_other"
        try:
            try:
                result = sender(route, session, turn, "Must stay with the original authorized source")
                assert not result["reply_verified"]
            except ValueError:
                pass
            assert replies == []
        finally:
            for path, raw in saved_files:
                path.write_bytes(raw)
            if saved_sender is not None:
                provider.messages[saved_sender[0]]["sender"]["id"] = saved_sender[1]

    # 2. Valid continuation returns worker conclusion once across cold store restart.
    capture = store.root.parent.parent / "requests.jsonl"
    before_host_calls = capture.read_bytes()
    before_turns = sorted(store._session_dir(session["session_id"]).glob("turns/*.json"))
    acknowledge(sender.root, route["goal_id"], route["agent_id"], route["request_id"], "adopt", "Use the original audience")
    report(sender.root, route["goal_id"], route["agent_id"], route["request_id"], "conclusion", "Verified worker conclusion")
    provider.verify_replies = False
    drain(sender.root, controller.registry_path, store, sender)
    assert len(replies) == 1
    assert reply_status(sender.root, route)[0]["status"] == "verification_required"
    provider.verify_replies = True
    cold = ChatSessionStore(store.root.parent)
    drain(sender.root, controller.registry_path, cold, sender,
          now=datetime.now(timezone.utc) + timedelta(minutes=10))
    assert reply_status(sender.root, route)[0]["status"] == "delivered"
    assert len(replies) == 1
    returned = [r for r in cold.messages(session["session_id"]) if r.get("origin") == "manager_followup"]
    assert len(returned) == 1 and returned[0]["turn_id"] == turn["turn_id"]
    assert "Verified worker conclusion" in returned[0]["text"]
    assert sorted(store._session_dir(session["session_id"]).glob("turns/*.json")) == before_turns
    assert capture.read_bytes() == before_host_calls

    # 3. Revoking the binding blocks any subsequent return send.
    transport.bindings.disconnect(row["binding_id"], expected_revision=transport.bindings.read()["revision"])
    try:
        post_revoke = sender(route, session, turn, "Must not send after disconnect")
        assert not post_revoke["reply_verified"]
    except ValueError:
        pass
    assert len(replies) == 1


def _history_page_brief():
    return {"schema_version": "collaboration_brief_v0", "purpose": "Inspect original history",
        "context": "Keep the original conversation", "constraints": ["Do not publish"],
        "inputs": [], "acceptance": ["Return the original conclusion"], "return_requirement": "Return here"}


def test_original_worker_recovers_disconnected_user_only_interruption(steward, monkeypatch):  # noqa: F811
    fault = None
    from datetime import datetime, timedelta, timezone
    from pathlib import Path
    from loopx.capabilities.native_chat import external_conversations

    store, runtime, provider, transport, binding, capture, _ = steward
    Path(runtime.codex_home).mkdir(parents=True, exist_ok=True)
    fake = Path(runtime.codex_bin)
    marker = fake.with_name("interrupted-native-input.json")
    source = fake.read_text()
    source = source.replace('turn_count = 0', f'turn_count = 1 if __import__("os").path.exists({str(marker)!r}) else 0')
    begin = '        if "typed terminal failure" in json.dumps(request.get("params") or {}):'
    assert begin in source
    source = source.replace(begin,
        begin[:-1] + f' and not __import__("os").path.exists({str(marker)!r}):\n'
        f'            open({str(marker)!r}, "w").write(json.dumps({{"turn_id": active_turn}}))\n'
        '            raise SystemExit(0)')
    branch = '    elif method == "thread/turns/list":'
    assert branch in source
    source = source.replace(branch,
        f'    elif method == "thread/turns/list" and __import__("os").path.exists({str(marker)!r}):\n'
        f'        result = {{"data": [{{"id": json.load(open({str(marker)!r}))["turn_id"], "status": "interrupted"}}]}}\n'
        '    elif method == "thread/items/list":\n'
        '        result = {"data": [{"turnId": request["params"]["turnId"], "item": {"id": "user", "type": "userMessage"}}]}\n'
        + branch)
    fake.write_text(source)
    event = provider.event("steward-app", "lost-server", "typed terminal failure")
    transport.admit("steward-app", event)
    ref = identity_ref(binding["provider_ref"], event["message_id"])
    row = transport.core.read_request(ref)
    failed = runtime.wait_for_turn(session_id=row["session_id"], turn_id=row["turn_id"], timeout_sec=10)
    assert failed["error_code"] == "host_gate" and failed["delta_count"] == 0
    deadline = time.monotonic() + 2
    while store.load_session(row["session_id"])["status"] != "stale":
        assert time.monotonic() < deadline
        time.sleep(.01)
    assert store.load_session(row["session_id"])["last_error_code"] == "transport_disconnected"
    failed_bytes = store._turn_path(row["session_id"], row["turn_id"]).read_bytes()
    assert transport.reconcile() == 1  # Keep the original failure notice.
    clock = datetime.now(timezone.utc) + timedelta(seconds=61)
    class AfterBackoff(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock
    monkeypatch.setattr(external_conversations, "datetime", AfterBackoff)
    if fault == "stop":
        transport.admit("steward-app", provider.event("steward-app", "later-stop", "/stop"))
    elif fault == "edited-source":
        provider.messages[event["message_id"]]["content"] = "Changed original source"
    elif fault == "revoked":
        transport.bindings.disconnect(binding["binding_id"], expected_revision=transport.bindings.read()["revision"])
    elif fault == "unknown-native":
        fake.write_text(fake.read_text().replace('"type": "userMessage"', '"type": "unknownItem"'))
    elif fault == "other-stale":
        store.update_session(row["session_id"], last_error_code="unverified")
    before = [json.loads(line) for line in capture.read_text().splitlines()]
    transport._context_recovery_probe_at.clear()
    transport.reconcile()
    current = transport.core.read_request(ref)
    if fault is None:
        assert current["turn_id"] != row["turn_id"] and current["session_id"] == row["session_id"]
        completed = runtime.wait_for_turn(session_id=row["session_id"], turn_id=current["turn_id"], timeout_sec=10)
        assert completed["status"] == "completed"
        assert completed["client_turn_id"].endswith("-routing-1")
        assert current["context_recovery"]["native_observation"]["interrupted_before_execution"] is True
        transport.reconcile()
        assert transport.core.read_request(ref)["delivery_verified"] is True
        after = capture.read_bytes()
        transport.reconcile()
        assert capture.read_bytes() == after  # No second model dispatch after verified return.
    else:
        assert current["turn_id"] == row["turn_id"] and not current.get("context_recovery")
    after = [json.loads(line) for line in capture.read_text().splitlines()]
    def count(calls):
        return sum(p.get("method") == "turn/start" for p in calls)
    assert count(after) == count(before) + (fault is None)
    assert store._turn_path(row["session_id"], row["turn_id"]).read_bytes() == failed_bytes


@pytest.mark.parametrize("change", ["status", "revoked"])
def test_slow_failed_request_probe_does_not_hold_the_source_route(steward, monkeypatch, change):  # noqa: F811
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from pathlib import Path
    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter

    store, runtime, provider, transport, binding, capture, _ = steward
    fake = Path(runtime.codex_bin)
    fake.write_text(fake.read_text().replace('"codexErrorInfo": "cyberPolicy"',
        '"codexErrorInfo": "contextWindowExceeded"').replace(
        '            print(json.dumps({"method": "item/agentMessage/delta", "params": {"threadId": "durable-thread", "turnId": active_turn, "delta": "Partial answer."}}), flush=True)\n', ''))
    event = provider.event("steward-app", "slow-native-read", "typed terminal failure")
    transport.admit("steward-app", event)
    ref = identity_ref(binding["provider_ref"], event["message_id"])
    row = transport.core.read_request(ref)
    failed = runtime.wait_for_turn(session_id=row["session_id"], turn_id=row["turn_id"], timeout_sec=10)
    assert failed["status"] == "failed" and failed["delta_count"] == 0
    store.update_session(row["session_id"], manager_context_version=20)
    assert transport.reconcile() == 1
    original = store._turn_path(row["session_id"], row["turn_id"]).read_bytes()
    before = capture.read_bytes()
    started, release = threading.Event(), threading.Event()

    def slow_probe(**_):
        started.set()
        assert release.wait(10)
        # Even a valid read cannot override input or revocation during IO.
        return None if change == "unknown-native" else {"thread_id": "durable-thread",
            "turn_id": failed["upstream_turn_id"], "only_original_user_item": True,
            "codex_error_info": "contextWindowExceeded"}

    monkeypatch.setattr(CodexAppServerAdapter, "failed_request_observation", staticmethod(slow_probe))

    def source_observation(_):
        if change == "source-read-input":
            store.create_queued_turn(row["session_id"], client_turn_id="input-during-source-read",
                message="A correction while reading the provider", origin="web")
        return {"verified": True}

    with ThreadPoolExecutor(max_workers=1) as pool:
        recovery = pool.submit(transport.core.recover_failed_request, ref,
            source_observation=source_observation)
        try:
            assert started.wait(5)
            if change in {"status", "unknown-native"}:
                begin = time.monotonic()
                admitted = transport.admit("steward-app", provider.event("steward-app", "during-native-read", "/status"))
                assert admitted["status"] == "command_recorded"
                assert time.monotonic() - begin < 1, "Native readback must not block fresh source admission"
            elif change == "new-input":
                store.create_queued_turn(row["session_id"], client_turn_id="later-correction",
                    message="A later original correction", origin="lark")
            elif change == "unrelated-source":
                assert transport.admit("notes-app", provider.event("notes-app", "other-original-source", "/status"))["status"] == "command_recorded"
            elif change == "revoked":
                transport.bindings.disconnect(binding["binding_id"], expected_revision=transport.bindings.read()["revision"])
        finally:
            release.set()
        if change == "revoked":
            with pytest.raises(ValueError):
                recovery.result(timeout=10)
        elif change in {"unchanged", "unrelated-source"}:
            continued = recovery.result(timeout=10)
            assert continued["turn_id"] != row["turn_id"]
            assert continued["session_id"] == row["session_id"]
            runtime.wait_for_turn(session_id=row["session_id"], turn_id=continued["turn_id"], timeout_sec=10)
            assert transport.core.recover_failed_request(ref, source_observation=lambda _: pytest.fail("duplicate recovery"))["turn_id"] == continued["turn_id"]
        else:
            assert recovery.result(timeout=10)["turn_id"] == row["turn_id"]
    assert bool(transport.core.read_request(ref).get("context_recovery")) is (change in {"unchanged", "unrelated-source"})
    assert store._turn_path(row["session_id"], row["turn_id"]).read_bytes() == original
    if change not in {"unchanged", "unrelated-source"}:
        assert capture.read_bytes() == before, "Unknown or changed state cannot create or resume model work"


def test_history_batches_only_visible_collaboration_carriers(flow, monkeypatch):  # noqa: F811
    from loopx.capabilities.manager_context.presentation import project_collaboration

    root, registry, store, create = flow
    session, _, _ = create(brief=_history_page_brief())
    sid = session["session_id"]
    calls = []

    def batch(session_id, turn_ids):
        calls.append((session_id, list(turn_ids)))
        return {tid: {"response": {}} for tid in turn_ids}

    monkeypatch.setattr(store, "collaboration_turns", batch)
    history = [
        {"turn_id": tid, "message_id": str(index), "role": "agent"}
        for index, tid in enumerate(("hidden", "first", "second", "first"))
    ]
    project_collaboration(store, root, sid, history[1:], registry=registry, context_messages=history)
    # The earlier answer for first is superseded. Read both visible carriers in one batch.
    assert calls == [(sid, ["second", "first"])]


def _seed_history(store, sid, rows, *, turn_id=None):
    # Only the disposable, single-writer prefix is synthetic. Use a real row
    # for the journal format and the store for every append after paging starts.
    role, text = rows[0]
    sample = store.append_message(sid, role=role, text=text, turn_id=turn_id)
    with (store.sessions_root / sid / "messages.jsonl").open("a", encoding="utf-8") as journal:
        for role, text in rows[1:]:
            row = {**sample, "message_id": uuid.uuid4().hex, "role": role, "text": text}
            print(json.dumps(row, ensure_ascii=False), file=journal)


def test_history_page_keeps_one_original_collaboration_carrier(flow, monkeypatch):  # noqa: F811
    from loopx.capabilities.manager_context.roundtrip import project_chat_session_snapshot

    root, registry, store, create = flow
    session, turn, _ = create(brief=_history_page_brief())
    sid, tid = session["session_id"], turn["turn_id"]
    padding = [("user", f"Independent history row {i}") for i in range(200 - len(store.messages(sid)))]
    _seed_history(store, sid, padding)
    answer = store.append_message(sid, role="agent", text="Original answer", turn_id=tid)
    load_turn, collab_turns, reads = store.load_turn, store.collaboration_turns, []
    def observed(*args):
        reads.append(args)
        return load_turn(*args)
    def observed_batch(session_id, turn_ids):
        reads.extend((session_id, turn_id) for turn_id in turn_ids)
        return collab_turns(session_id, turn_ids)
    monkeypatch.setattr(store, "load_turn", observed)
    monkeypatch.setattr(store, "collaboration_turns", observed_batch)
    first = project_chat_session_snapshot(root, store, sid, registry=registry, message_limit=200)
    assert reads == [], "A page without the original carrier must not project off-page Turns"
    assert len(first["messages"]) == 200
    assert [(r["role"], r["text"]) for r in first["messages"][-len(padding):]] == padding
    assert not any(row.get("collaboration") for row in first["messages"])
    store.append_message(sid, role="agent", text="Later answer outside frozen prefix", turn_id=tid)
    second = project_chat_session_snapshot(root, store, sid, registry=registry,
        message_limit=200, message_cursor=first["message_page"]["next_cursor"])
    assert len(second["messages"]) == 1 and second["message_page"]["next_cursor"] is None
    assert second["messages"][0]["message_id"] == answer["message_id"]
    assert second["messages"][0]["collaboration"]["agent_id"] == "worker"
    assert reads == [(sid, tid)]


def test_turn_history_matches_full_history_collaboration_and_returns(flow):  # noqa: F811
    from loopx.capabilities.manager_context import acknowledge
    from loopx.capabilities.manager_context.roundtrip import drain, report, project_chat_session_snapshot

    root, registry, store, create = flow
    session, turn, receipt = create(brief=_history_page_brief())
    sid, tid = session["session_id"], turn["turn_id"]
    store.append_message(sid, role="agent", text="Original commitment", turn_id=tid)
    acknowledge(root, "research", "worker", receipt["request_id"], "adopt", "Keep original audience")
    report(root, "research", "worker", receipt["request_id"], "conclusion", "Original conclusion")
    drain(root, registry, store, lambda *_: pytest.fail("A private App return cannot send to a provider"))
    store.append_message(sid, role="user", text="Unrelated history")
    whole = project_chat_session_snapshot(root, store, sid, registry=registry)
    expected = [row for row in whole["messages"] if row.get("turn_id") == tid]
    cursor, rows = None, []
    while True:
        page = project_chat_session_snapshot(root, store, sid, registry=registry,
            message_limit=1, message_cursor=cursor, turn_id=tid)
        rows.extend(page["messages"])
        cursor = page["message_page"]["next_cursor"]
        if cursor is None:
            break
    # A one-message page cannot show the original card alongside its reply.
    # Only the public status and purpose may follow the reply onto that page.
    card, = [row["collaboration"] for row in expected if row.get("collaboration")]
    delivery = expected[-1]["return_delivery"]
    assert "collaboration" not in delivery
    relay = {key: card[key] for key in (
        "schema_version", "goal_id", "request_id", "agent_id", "decision", "read_status", "returns",
    )}
    relay["brief"] = {"purpose": _history_page_brief()["purpose"]}
    assert rows == [*expected[:-1], {**expected[-1], "return_delivery": {**delivery, "collaboration": relay}}]


def test_original_history_and_turn_pages_freeze_boundaries_and_scope_fences(ordinary, monkeypatch):  # noqa: F811
    from urllib.parse import urlencode
    from loopx.chat.server import ChatHTTPServer

    store, runtime, contexts, request, capture, _, _ = ordinary
    monkeypatch.setattr(ChatHTTPServer, "runtime_root", store.root.parent, raising=False)
    monkeypatch.setattr(ChatHTTPServer, "registry_path", runtime.registry_path, raising=False)
    status, opened = request("/api/chat/sessions", {
        "context_kind": "project", "project_ref": contexts.available()[0]["project_ref"],
    })
    assert status == 201
    sid = opened["session_id"]
    history = [
        ("user" if i % 2 == 0 else "agent", "完整正文" * 3000 if i == 201 else f"Unrelated history {i}")
        for i in range(430)
    ]
    _seed_history(store, sid, history)
    turn, _ = store.create_turn(sid, client_turn_id="selected-original", message="完整原始要求" * 3000, origin="web")
    tid = turn["turn_id"]
    _seed_history(store, sid, [("agent", f"Original response {i}") for i in range(201)], turn_id=tid)
    attachments = [{"name": "original.png", "data_url": "data:image/png;base64,AA=="}]
    store.append_message(sid, role="agent", text="Original response 201", turn_id=tid, attachments=attachments)
    store.update_turn(sid, tid, status="completed", response={"message": "Original response 201"})
    later, _ = store.create_turn(sid, client_turn_id="later-correction", message="Check another case", origin="web")
    store.update_turn(sid, later["turn_id"], status="running")
    store.update_session(sid, active_turn_id=later["turn_id"])
    path = f"/api/chat/sessions/{sid}"
    before = capture.read_bytes()

    # 1. Session-wide cursor paging freezes append boundary and rejects invalid bounds / unreadable journal.
    code, page1 = request(path + "?message_limit=200")
    assert code == 200 and len(page1["messages"]) == 200
    total_before = page1["message_page"]["total"]
    for bad_query in ("message_limit=0", "message_limit=201", "message_cursor=invalid"):
        assert request(path + "?" + bad_query)[0] == 400
    def unreadable(*_, **__):
        raise PermissionError("private journal path")
    with monkeypatch.context() as patch:
        patch.setattr(store, "session_snapshot", unreadable)
        code, unavailable = request(path + "?message_limit=200")
    assert code == 503 and "private journal path" not in json.dumps(unavailable)

    # 2. Turn-scoped paging isolates active_turn, avoids active recovery, and rejects corrupt journal.
    whole = request(path)[1]
    assert whole["active_turn"]["turn_id"] == later["turn_id"] and len(whole["messages"]) == total_before
    assert "selected_turn" not in whole
    expected = [row for row in whole["messages"] if row.get("turn_id") == tid]
    assert len({r["message_id"] for r in whole["messages"]}) == total_before == 634
    assert [(r["role"], r["text"]) for r in whole["messages"][:430]] == history
    assert [r["text"] for r in expected[1:]] == [f"Original response {i}" for i in range(202)]
    assert expected[-1]["attachments"] == attachments
    recovered, recover = [], runtime.recover_exited_turn
    def observe_recovery(source):
        recovered.append(source)
        return recover(source)
    monkeypatch.setattr(runtime, "recover_exited_turn", observe_recovery)
    query = {"message_limit": 200, "turn_id": tid}
    code, first = request(path + "?" + urlencode(query))
    assert code == 200 and first["message_page"]["turn_id"] == tid
    assert first["selected_turn"] == {"turn_id": tid, "status": "completed", "terminal": True}
    assert first["active_turn"] is None, "The scoped response must not carry another Turn's details"
    # The client can lose the POST acknowledgement even after the answer was saved.
    by_client = {"message_limit": 8, "message_order": "tail", "client_turn_id": "selected-original"}
    status, back = request(path + "?" + urlencode(by_client))
    assert status == 200 and back["selected_turn"] == first["selected_turn"]
    assert back["active_turn"] is None and back["messages"] == expected[-8:]
    for mismatch in ({"session_id": "other"}, {"client_turn_id": "other"}):
        with monkeypatch.context() as patch:
            patch.setattr(store, "turn_for_client", lambda *_: {**turn, **mismatch})
            assert request(path + "?" + urlencode(by_client))[0] == 400
    for bad in ({"client_turn_id": "missing"}, {"turn_id": tid}, {"report_message_id": "a"},
                {"task_goal_id": "g", "task_todo_id": "t"}, {"known_history": "1:" + "a" * 64}):
        assert request(path + "?" + urlencode({**by_client, **bad}))[0] == 400
    with monkeypatch.context() as patch:
        patch.setattr(store, "turn_for_client", lambda *_: pytest.fail("invalid history must not read the Session"))
        for invalid in ("client_turn_id=selected-original", "message_limit=1&client_turn_id=&client_turn_id=other",
                        "message_limit=201&client_turn_id=other", "message_limit=8&message_order=wrong&client_turn_id=other"):
            assert request(path + "?" + invalid)[0] == 400

    assert len(first["messages"]) == 200 and first["message_page"]["total"] == len(expected) == 203
    cursor = first["message_page"]["next_cursor"]
    store.append_message(sid, role="agent", text="Outside the frozen original prefix", turn_id=tid)
    code, rest = request(path + "?" + urlencode({**query, "message_cursor": cursor}))
    assert code == 200 and rest["message_page"]["next_cursor"] is None
    assert first["messages"] + rest["messages"] == expected
    _, current = request(path + "?" + urlencode({**query, "turn_id": later["turn_id"]}))
    assert current["selected_turn"] == {"turn_id": later["turn_id"], "status": "running", "terminal": False}
    assert recovered == [], "A historical Turn read must not recover the Session's active execution"
    assert capture.read_bytes() == before, "A scoped read cannot execute or recover model work"
    assert "turn_id" not in request(path + "?message_limit=200")[1]["message_page"]
    assert recovered == [sid], "An unscoped Chat refresh keeps its ordinary recovery behavior"
    page = page1
    for start in range(0, total_before, 200):
        if start:
            params = {"message_limit": 200, "message_cursor": page["message_page"]["next_cursor"]}
            code, page = request(path + "?" + urlencode(params))
            assert code == 200
        assert page["message_page"]["total"] == total_before
        assert page["messages"] == whole["messages"][start:start + 200]
    assert page["message_page"]["next_cursor"] is None
    for selected in [None, later["turn_id"]]:
        wrong = {"message_limit": 200, "message_cursor": cursor, **({"turn_id": selected} if selected else {})}
        assert request(path + "?" + urlencode(wrong))[0] == 400
    for invalid in ["turn_id=missing", "message_limit=200&turn_id=..", "message_limit=200&turn_id="]:
        assert request(path + "?" + invalid)[0] == 400
    journal = store._session_dir(sid) / "messages.jsonl"
    original = journal.read_bytes()
    journal.write_bytes(original + b'{invalid record}\n')
    assert request(path + "?" + urlencode(query))[0] == 400
    journal.write_bytes(original)
    assert request(path + "?" + urlencode(query))[1]["message_page"]["total"] == 204


def test_report_feedback_checks_current_app_steward_scope(steward):  # noqa: F811
    from loopx.capabilities.periodic_report.review import project_report_feedback_route

    store, runtime, provider, transport, binding, capture, workspace = steward
    registry = json.loads(runtime.registry_path.read_text())
    registry["goals"] = [{"id": "review", "repo": str(workspace), "status": "active",
                         "coordination": {"registered_agents": ["writer"]}}]
    runtime.registry_path.write_text(json.dumps(registry))
    bindings = transport.bindings
    bindings.configure(transport_ref="steward-app", project_ref=binding["project_ref"],
                       executor_endpoint_id="codex", context_kind="steward", goal_scope="all_registered")
    event = provider.event("steward-app", "report-feedback-scope", "Read the reports")
    transport.admit("steward-app", event)
    request = transport.core.read_request(identity_ref(binding["provider_ref"], event["message_id"]))
    sid = request["session_id"]
    assert runtime.wait_for_turn(session_id=sid, turn_id=request["turn_id"], timeout_sec=10)["status"] == "completed"
    bindings.select_app_steward(binding["binding_id"], expected_revision=bindings.read()["revision"])
    before = capture.read_bytes(), store.messages(sid)
    args = {"registry_path": runtime.registry_path, "goal_id": "review", "agent_id": "writer",
            "source_session_id": None, "session_store": store, "bindings": bindings}
    assert project_report_feedback_route(**args)["feedback_route"] == {
        "kind": "bound", "session_id": sid, "binding_id": binding["binding_id"],
    }
    assert project_report_feedback_route(**{**args, "goal_id": "outside"})["feedback_route"] is None
    assert project_report_feedback_route(**{**args, "source_session_id": "a" * 32})["feedback_route"] is None

    registry["goals"][0]["control_plane"] = {"periodic_report": {"route_ref": "another-channel"}}
    runtime.registry_path.write_text(json.dumps(registry))
    assert project_report_feedback_route(**args)["feedback_route"] is None
    registry["goals"][0].pop("control_plane")
    runtime.registry_path.write_text(json.dumps(registry))

    bindings.configure(transport_ref="steward-app", project_ref=binding["project_ref"],
                       executor_endpoint_id="codex", context_kind="steward", goal_scope="selected")
    assert project_report_feedback_route(**args) == {}
    assert capture.read_bytes() == before[0] and store.messages(sid) == before[1]


def test_report_review_delivery_checks_edition_and_current_steward(steward, tmp_path, monkeypatch):  # noqa: F811
    import argparse
    import threading
    from urllib.error import HTTPError
    from urllib.request import Request, urlopen

    from loopx.capabilities.periodic_report.cli import handle_periodic_report_command
    from loopx.capabilities.periodic_report.review import read_report_review, request_report_review
    from loopx.chat.server import ChatHTTPServer, ChatRequestHandler
    from loopx.control_plane.collaboration.peers import request_local_chat_collaboration
    from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
    from tests.capabilities.test_periodic_report_review import review_bundle
    from tests.control_plane.canonical_authority_fixture import initialize_canonical_authority

    store, runtime, provider, transport, binding, capture, workspace = steward
    root = runtime.coordination_runtime_root
    state = workspace / "state.md"
    state.write_text("# Research\n\n## User Todo\n\n## Agent Todo\n")
    goal_ref = {"goal_id": "research"}
    registry = {
        "common_runtime_root": str(root),
        "goals": [{"id": "research", "status": "active",
                   "repo": str(workspace), "state_file": state.name,
                   "coordination": {"registered_agents": ["writer", "another-writer"]}}],
    }
    runtime.registry_path.write_text(json.dumps(registry))
    initialize_canonical_authority(root, "research", build_todo_runtime_shadow_projection(
        goal_id="research", handoff_mode="soft_claim", todos=[]), state_path=state, provider="sqlite")
    scope = {"registry_path": runtime.registry_path, "runtime_root": root, "goal_id": "research"}
    first = request_report_review(**scope, agent_id="writer", bundle=review_bundle("One exact edition"), execute=True)

    bindings = transport.bindings
    bindings.configure(transport_ref="steward-app", project_ref=binding["project_ref"],
                       executor_endpoint_id="codex", context_kind="steward", goal_scope="all_registered")
    event = provider.event("steward-app", "report-publication", "Read the reports")
    transport.admit("steward-app", event)
    request = transport.core.read_request(identity_ref(binding["provider_ref"], event["message_id"]))
    sid = request["session_id"]
    assert runtime.wait_for_turn(session_id=sid, turn_id=request["turn_id"], timeout_sec=10)["status"] == "completed"
    bindings.select_app_steward(binding["binding_id"], expected_revision=bindings.read()["revision"])
    before = capture.read_bytes(), store.messages(sid)

    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.registry_path = runtime.registry_path
    server.runtime_controller = runtime
    server.runtime_root_override = str(root)
    server.verbose = False
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def deliver(*, agent_id="writer", digest=first["bundle_sha256"], caller_goal_ref=goal_ref):
        return request_local_chat_collaboration(root,
            operation="deliver_report_review", parameters={"todo_id": first["todo_id"], "bundle_sha256": digest},
            chat_url=f"http://127.0.0.1:{server.server_port}",
            requester={"agent_id": agent_id, "goal_ref": caller_goal_ref})

    def feedback(*, digest=first["bundle_sha256"], text="Check the report's assumptions"):
        url = f"http://127.0.0.1:{server.server_port}/api/chat/report-reviews/{first['todo_id']}/feedback?goal_id=research"
        request = Request(url, data=json.dumps({"bundle_sha256": digest, "session_id": sid,
            "binding_id": binding["binding_id"], "feedback": text}).encode(),
            method="POST", headers={"Content-Type": "application/json"})
        with urlopen(request) as response:
            assert response.status == 202
            return json.load(response)

    def read_feedback_route():
        url = f"http://127.0.0.1:{server.server_port}/api/chat/report-reviews/{first['todo_id']}?goal_id=research"
        with urlopen(url, timeout=10) as response:
            return json.load(response)

    try:
        assert read_feedback_route()["feedback_route"] == {
            "kind": "bound", "binding_id": binding["binding_id"], "session_id": sid,
        }
        with pytest.raises(ValueError, match="edition or its producer changed"):
            deliver(agent_id="another-writer")
        with pytest.raises(ValueError, match="edition or its producer changed"):
            deliver(digest="b" * 64)
        with pytest.raises(ValueError, match="Goal lifetime changed"):
            deliver(caller_goal_ref={**goal_ref, "goal_instance_id": "ginst_" + "b" * 32})
        assert store.messages(sid) == before[1]
        bundle_path = tmp_path / "report-bundle.json"
        bundle_path.write_text(json.dumps(review_bundle("One exact edition")))
        result = {}
        assert handle_periodic_report_command(argparse.Namespace(command="periodic-report",
            periodic_report_command="request-review", goal_id="research", agent_id="writer",
            bundle_json=str(bundle_path), max_input_bytes=1024 * 1024, session_id=None, execute=True,
            chat_url=f"http://127.0.0.1:{server.server_port}"), runtime_root_arg=str(root),
            registry_path=runtime.registry_path, output_format=lambda _: "json",
            print_payload=lambda payload, *_: result.update(payload)) == 0
        receipt = result["delivery"]
        assert receipt["status"] == "delivered_to_steward" and receipt["delivered"] is True
        assert deliver() == receipt
        messages = store.messages(sid)
        assert len(messages) == len(before[1]) + 1
        assert messages[-1]["message_id"] == receipt["message_id"] and "One exact edition" in messages[-1]["text"]
        assert messages[-1]["role"] == "agent" and messages[-1]["origin"] == "periodic_report"
        assert read_report_review(**scope, todo_id=first["todo_id"])["review"]["status"] == "open"
        assert capture.read_bytes() == before[0]
        with pytest.raises(HTTPError) as changed:
            feedback(digest="b" * 64)
        assert changed.value.code == 409
        accepted = feedback()
        assert feedback() == accepted
        assert runtime.wait_for_turn(session_id=sid, turn_id=accepted["turn_id"], timeout_sec=10)["status"] == "completed"
        messages = store.messages(sid)
        feedback_rows = [row for row in messages if row["role"] == "user" and "Report feedback" in row["text"]]
        assert len(feedback_rows) == 1 and first["bundle_sha256"] in feedback_rows[0]["text"]

        # Reproduce a writer claiming the Session exactly as a replay checks its route.
        with monkeypatch.context() as patch:
            select = bindings.app_steward_session

            def busy_once():
                patch.setattr(bindings, "app_steward_session", select)
                with store._session_lock(sid):
                    return select()

            patch.setattr(bindings, "app_steward_session", busy_once)
            assert feedback() == accepted

        from loopx.file_lock import exclusive_file_lock
        with exclusive_file_lock(store._session_path(sid), operation="hold_session_update"):
            assert "feedback_route" not in read_feedback_route()
            with pytest.raises(HTTPError) as busy:
                feedback(text="Do not enqueue while the destination is busy")
            assert busy.value.code == 503
        assert store.messages(sid) == messages
        bindings.configure(transport_ref="steward-app", project_ref=binding["project_ref"],
                           executor_endpoint_id="codex", context_kind="steward", goal_scope="selected")
        with pytest.raises(ValueError, match="authorized report conversation is unavailable"):
            deliver()
        with pytest.raises(HTTPError) as revoked:
            feedback(text="A new message after the grant changes")
        assert revoked.value.code == 409 and store.messages(sid) == messages
        assert "feedback_route" not in read_feedback_route()

        registry["goals"][0]["control_plane"] = {"periodic_report": {"route_ref": "another-channel"}}
        runtime.registry_path.write_text(json.dumps(registry))
        assert read_feedback_route()["feedback_route"] is None
        assert store.messages(sid) == messages
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_calendar_review_delivers_to_default_steward_and_advances_original_window(steward, tmp_path, monkeypatch):  # noqa: F811
    import argparse
    import threading
    from datetime import datetime
    from urllib.request import urlopen

    from loopx.capabilities.periodic_report.cadence_journal import read_cadence_journal
    from loopx.capabilities.periodic_report.cadence_runtime import extend_cadence_turn_start_dispatch
    from loopx.capabilities.periodic_report.cli import handle_periodic_report_command
    from loopx.capabilities.periodic_report.incremental import read_periodic_report_publication_cursor
    from loopx.capabilities.periodic_report.pending_intent import periodic_report_pending_intent_interaction_hook
    from loopx.capabilities.periodic_report.post_writeback_hook import periodic_report_post_writeback_hooks_for_goal
    from loopx.capabilities.periodic_report.review import report_review_inventory, request_steward_delivery
    from loopx.control_plane.capability_hooks import dispatch_interaction_projection_hooks
    from loopx.control_plane.quota.live_decision import _apply_pending_capability_intent_precedence
    from loopx.chat.server import ChatHTTPServer, ChatRequestHandler
    from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
    from tests.capabilities.test_periodic_report_pending_intent import _write_editorial_response
    from tests.control_plane.canonical_authority_fixture import initialize_canonical_authority

    store, runtime, provider, transport, binding, capture, workspace = steward
    root = runtime.coordination_runtime_root
    state = workspace / "state.md"
    state.write_text("# Research\n\n## User Todo\n\n## Agent Todo\n")
    registry = {"common_runtime_root": str(root), "goals": [
        {"id": "research", "status": "active", "repo": str(workspace), "state_file": state.name,
         "coordination": {"registered_agents": ["researcher", "observer"]}, "control_plane": {
             "periodic_report": {"enabled": False, "profile_preset": "weekly-progress", "review_required": True,
                 "timezone": "Asia/Shanghai", "schedule": {"schedule_id": "morning-review", "timezone": "Asia/Shanghai",
                     "rrule": "FREQ=DAILY;BYHOUR=8;BYMINUTE=50", "start_date": "2026-07-20"}},
         }},
    ]}
    config = registry["goals"][0]["control_plane"]["periodic_report"]
    runtime.registry_path.write_text(json.dumps(registry))
    initialize_canonical_authority(root, "research", build_todo_runtime_shadow_projection(
        goal_id="research", handoff_mode="soft_claim", todos=[]), state_path=state, provider="sqlite")
    scope = {"registry_path": runtime.registry_path, "runtime_root": root, "goal_id": "research"}

    def set_enabled(enabled):
        config["enabled"] = enabled
        runtime.registry_path.write_text(json.dumps(registry))

    def check_clock(now, agent_id="researcher"):
        return extend_cadence_turn_start_dispatch({}, **scope, agent_id=agent_id, now=datetime.fromisoformat(now))

    def projected_intent(agent_id="researcher"):
        hook = periodic_report_pending_intent_interaction_hook(**scope, agent_id=agent_id)
        return dispatch_interaction_projection_hooks([hook])["projections"].get("pending_capability_intent")

    assert not check_clock("2026-07-20T08:50:00+08:00").get("required_reads")
    assert read_cadence_journal(runtime_root=root, goal_id="research") is None
    set_enabled(True)
    assert not check_clock("2026-07-20T08:49:00+08:00").get("required_reads")
    assert not check_clock("2026-07-20T08:50:00+08:00", "observer").get("required_reads")
    assert read_cadence_journal(runtime_root=root, goal_id="research") is None
    assert projected_intent() is None
    assert periodic_report_post_writeback_hooks_for_goal(**scope) == ()
    check_clock("2026-07-20T08:50:00+08:00")
    assert projected_intent("observer") is None
    intent = projected_intent()
    assert intent["generation_authorized"] is True
    assert intent["agent_read_required"] is True
    assert intent["external_delivery_authorized"] is False
    assert "authorized private LoopX Steward" in intent["action_summary"]
    decision = {
        "decision": "skip", "effective_action": "terminal_no_followup",
        "interaction_contract": {"mode": "terminal_no_followup", "agent_channel": {}},
    }
    _apply_pending_capability_intent_precedence(decision, intent)
    assert decision["effective_action"] == "governed_capability_intent"
    original = read_cadence_journal(runtime_root=root, goal_id="research")["window"]
    assert original["agent_id"] == "researcher" and original["due_at"] == "2026-07-20T00:50:00Z"

    bindings = transport.bindings
    bindings.configure(transport_ref="steward-app", project_ref=binding["project_ref"],
                       executor_endpoint_id="codex", context_kind="steward", goal_scope="selected")
    event = provider.event("steward-app", "scheduled-review", "Check the reports")
    transport.admit("steward-app", event)
    request = transport.core.read_request(identity_ref(binding["provider_ref"], event["message_id"]))
    sid = request["session_id"]
    assert runtime.wait_for_turn(session_id=sid, turn_id=request["turn_id"], timeout_sec=10)["status"] == "completed"
    bindings.select_app_steward(binding["binding_id"], expected_revision=bindings.read()["revision"])
    before = capture.read_bytes(), store.messages(sid)
    delivery_time = "2026-07-20T00:51:00Z"
    monkeypatch.setattr("loopx.chat.store.utc_now", lambda: delivery_time)

    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.registry_path = runtime.registry_path
    server.runtime_controller = runtime
    server.runtime_root_override = str(root)
    server.verbose = False
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}"

    def consume(*, execute=True):
        result = {}
        code = handle_periodic_report_command(argparse.Namespace(command="periodic-report",
            periodic_report_command="consume-pending", goal_id="research", agent_id="researcher",
            execute=execute, extension_state_file=None, chat_url=url), runtime_root_arg=str(root),
            registry_path=runtime.registry_path, output_format=lambda _: "json",
            print_payload=lambda payload, *_: result.update(payload))
        assert code == 0, result
        return result

    def cursor():
        return read_periodic_report_publication_cursor(runtime_root=root, goal_id="research", agent_id="researcher")

    def destination():
        with urlopen(f"{url}/api/chat/report-review-destination?goal_id=research", timeout=5) as response:
            return json.load(response)

    try:
        assert destination()["available"] is False
        assert destination()["enabled"] is True
        prepared = consume()
        assert prepared["status"] == "editorial_required"
        _write_editorial_response(prepared)
        preview = consume(execute=False)
        assert preview["status"] == "preview" and preview["external_delivery_authorized"] is False
        assert report_review_inventory(**scope) == []
        refused = consume()
        assert refused["status"] == "review_delivery_unavailable"
        assert cursor() is None and store.messages(sid) == before[1]
        reviews = report_review_inventory(**scope)
        assert len(reviews) == 1 and reviews[0]["todo_id"] == refused["review_todo_id"]
        with pytest.raises(ValueError, match="original scheduled review window changed"):
            request_steward_delivery(**scope, agent_id="researcher", todo_id=reviews[0]["todo_id"],
                bundle_sha256=reviews[0]["bundle_sha256"], chat_url=url)
        set_enabled(False)
        assert destination()["configured"] is True and destination()["enabled"] is False
        assert projected_intent() is None
        assert consume()["status"] == "no_pending_intent"
        assert cursor() is None and store.messages(sid) == before[1]
        set_enabled(True)
        assert read_cadence_journal(runtime_root=root, goal_id="research")["window"] == original

        bindings.configure(transport_ref="steward-app", project_ref=binding["project_ref"],
                           executor_endpoint_id="codex", context_kind="steward", goal_scope="all_registered")
        assert destination()["available"] is True
        from loopx.capabilities.periodic_report import scheduled_review
        commit = scheduled_review.commit_periodic_report_publication_cursor
        with monkeypatch.context() as fault:
            def interrupt_cursor_write(**_):
                raise OSError("interrupted before cursor commit")
            fault.setattr(scheduled_review, "commit_periodic_report_publication_cursor", interrupt_cursor_write)
            with pytest.raises(AssertionError, match="interrupted before cursor commit"):
                consume()
        assert scheduled_review.commit_periodic_report_publication_cursor is commit
        assert len(store.messages(sid)) == len(before[1]) + 1 and cursor() is None

        delivered = consume()
        assert delivered["status"] == "review_delivered" and delivered["review_todo_id"] == refused["review_todo_id"]
        assert delivered["delivery"]["message_id"] == store.messages(sid)[-1]["message_id"]
        assert cursor()["covered_until"] == original["due_at"]
        assert cursor()["delivered_at"] == delivery_time and delivery_time < "2026-07-20T01:00:00Z"
        assert consume()["status"] == "no_pending_intent"
        assert len(store.messages(sid)) == len(before[1]) + 1 and len(report_review_inventory(**scope)) == 1

        check_clock("2026-07-21T08:50:00+08:00")
        next_window = read_cadence_journal(runtime_root=root, goal_id="research")["window"]
        assert next_window["window_id"] != original["window_id"]
        delivery_time = "2026-07-21T00:51:00Z"
        _write_editorial_response(consume())
        second = consume()
        assert second["status"] == "review_delivered" and second["review_todo_id"] != delivered["review_todo_id"]
        assert cursor()["covered_until"] == next_window["due_at"]
        assert len(store.messages(sid)) == len(before[1]) + 2 and len(report_review_inventory(**scope)) == 2
        assert capture.read_bytes() == before[0]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_app_steward_snapshot_lock_fences_and_nonblocking_discovery(steward):  # noqa: F811
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from loopx.file_lock import exclusive_file_lock

    store, runtime, provider, transport, binding, capture, _ = steward
    event = provider.event("steward-app", "snapshot-original", "Read the workspace")
    transport.admit("steward-app", event)
    request = transport.core.read_request(identity_ref(binding["provider_ref"], event["message_id"]))
    sid = request["session_id"]
    assert runtime.wait_for_turn(session_id=sid, turn_id=request["turn_id"], timeout_sec=10)["status"] == "completed"
    bindings = transport.bindings
    bindings.select_app_steward(binding["binding_id"], expected_revision=bindings.read()["revision"])
    expected = {"binding_id": binding["binding_id"], "session_id": sid}
    assert bindings.app_steward_target() == expected
    before = capture.read_bytes(), store.messages(sid), bindings.path.read_bytes(), store.load_session(sid)

    # 1. Background runtime + binding lock does not block app_steward_target() snapshot discovery.
    held, release = threading.Event(), threading.Event()
    def background_inspection():
        with runtime.lock, exclusive_file_lock(bindings.path, operation="inspect_native_steward_turn"):
            held.set()
            assert release.wait(10)

    with ThreadPoolExecutor(max_workers=2) as workers:
        inspection = workers.submit(background_inspection)
        try:
            assert held.wait(2)
            target = workers.submit(bindings.app_steward_target)
            assert target.result(timeout=.75) == expected
            assert not release.is_set(), "Snapshot discovery must complete while inspection is blocked"
        finally:
            release.set()
            inspection.result(timeout=2)

    # 2. Active session file writer fails fast with "changing" and succeeds after release.
    held2, release2 = threading.Event(), threading.Event()
    def existing_writer():
        with exclusive_file_lock(store._session_path(sid), operation="hold_session_update"):
            held2.set()
            assert release2.wait(5)

    with ThreadPoolExecutor(max_workers=2) as workers:
        writer = workers.submit(existing_writer)
        try:
            assert held2.wait(2)
            opened = workers.submit(bindings.app_steward_target)
            with pytest.raises(ValueError, match="changing"):
                opened.result(timeout=.75)
        finally:
            release2.set()
            writer.result(timeout=2)
    assert bindings.app_steward_target() == expected
    assert (capture.read_bytes(), store.messages(sid), bindings.path.read_bytes(), store.load_session(sid)) == before


def test_startup_reconciles_only_an_adopted_steward_executor(steward, monkeypatch):  # noqa: F811
    hold = "publication"
    from test_chat_manager_model_adoption import configure
    from loopx.capabilities.machine_configuration.builtins import build_builtin_machine_configuration_registry
    from loopx.capabilities.machine_configuration.store import machine_configuration_revision, read_machine_configuration

    store, runtime, provider, transport, binding, capture, _ = steward
    bindings = transport.bindings
    event = provider.event("steward-app", "old-steward-request", "Read the original conversation")
    transport.admit("steward-app", event)
    request_ref = identity_ref(binding["provider_ref"], event["message_id"])
    request = transport.core.read_request(request_ref)
    sid = request["session_id"]
    assert runtime.wait_for_turn(session_id=sid, turn_id=request["turn_id"], timeout_sec=10)["status"] == "completed"
    transport.reconcile()
    bindings.select_app_steward(binding["binding_id"], expected_revision=bindings.read()["revision"])
    before = bindings.read()
    stale = {**before, "bindings": [
        {**row, "executor_endpoint_id": "antigravity"} if row["binding_id"] == binding["binding_id"] else row
        for row in before["bindings"]]}
    bindings.path.write_text(json.dumps(stale))
    configure(store.root.parent, model="gpt-6.1-sol", effort="xhigh")
    revision = runtime.steward_executor_defaults()["configuration_revision"]
    configuration = read_machine_configuration(store.root.parent, registry=build_builtin_machine_configuration_registry())
    transaction_revision = machine_configuration_revision(configuration)
    assert transaction_revision != revision
    session = store.update_session(sid, agent_model_id="gpt-6.1-sol", agent_reasoning_effort="xhigh")
    session_path = store._session_path(sid)
    # A partial previous adoption persisted the endpoint but did not finish the
    # binding or write a usable allocation. The actual Session already exists.
    session["manager_executor_allocation"] = {
        "schema_version": 1, "configuration_revision": transaction_revision if hold != "configuration" else "old",
        "selection_policy": "preferred",
    }
    if hold == "default-only":
        session.update(agent_id="antigravity", executor_endpoint_id="antigravity")
    session_path.write_text(json.dumps(session))
    if hold == "queue":
        store.create_queued_turn(sid, client_turn_id="queued-before-adoption", message="Keep the existing queue", origin="web")
    if hold == "operator":
        original_observe = bindings.observe
        monkeypatch.setattr(bindings, "observe", lambda profile: {**original_observe(profile), "operator_ref": "f" * 24})
    original_turn = store._turn_path(sid, request["turn_id"]).read_bytes()
    messages = store.messages(sid)
    starts = capture.read_bytes()
    writes = list(provider.writes)

    if hold in {None, "publication"}:
        with pytest.raises(ValueError, match="canonical bound Session identity changed"):
            bindings.app_steward_target()
        pending = provider.event("steward-app", "prepared-before-adoption", "Continue in the same conversation")
        pending_ref = identity_ref(binding["provider_ref"], pending["message_id"])

        def interrupt_preparation(*args, **kwargs):
            raise OSError("admission interrupted before a Turn")

        with monkeypatch.context() as interruption:
            interruption.setattr(transport.core, "_admit_prepared", interrupt_preparation)
            with pytest.raises(OSError, match="before a Turn"):
                transport.admit("steward-app", pending)
        assert transport.core.read_request(pending_ref)["status"] == "prepared"

    if hold == "publication":
        from loopx.capabilities.native_chat import conversation_bindings

        def interrupted_publication(*args, **kwargs):
            raise OSError("binding publication interrupted")

        with monkeypatch.context() as interruption:
            interruption.setattr(conversation_bindings, "_atomic_write_json", interrupted_publication)
            bindings.reconcile_steward_executors()
        assert bindings.read() == stale
        assert store.load_session(sid)["manager_executor_allocation"]["schema_version"] == "manager_executor_allocation_v0"
        assert transport.core.read_request(pending_ref)["status"] == "prepared"

    bindings.reconcile_steward_executors()

    assert store.messages(sid) == messages
    assert store._turn_path(sid, request["turn_id"]).read_bytes() == original_turn
    assert capture.read_bytes() == starts and provider.writes == writes
    if hold not in {None, "publication"}:
        assert bindings.read() == stale
        assert store.load_session(sid)["manager_executor_allocation"] == session["manager_executor_allocation"]
        return
    assert bindings.read() == {**before, "revision": before["revision"] + 1}
    assert bindings.app_steward_target() == {"binding_id": binding["binding_id"], "session_id": sid}
    updated = store.load_session(sid)
    allocation = updated["manager_executor_allocation"]
    assert allocation["schema_version"] == "manager_executor_allocation_v0"
    assert allocation["configuration_revision"] == revision
    assert updated["steward_context"] == session["steward_context"]
    assert updated["upstream_thread_id"] == session["upstream_thread_id"]
    snapshot = bindings.path.read_bytes(), session_path.read_bytes()
    bindings.reconcile_steward_executors()
    assert (bindings.path.read_bytes(), session_path.read_bytes()) == snapshot

    path = transport.root / f"{pending_ref}.json"
    transport.reconcile_request(path)
    resumed = transport.core.read_request(pending_ref)
    assert resumed["status"] == "accepted" and resumed["session_id"] == sid
    turn = runtime.wait_for_turn(session_id=sid, turn_id=resumed["turn_id"], timeout_sec=10)
    assert turn["status"] == "completed" and turn["client_turn_id"] == f"external-{pending_ref}"
    transport.reconcile_request(path)
    assert json.loads(path.read_text())["deliveries"]["terminal"]["verified"] is True
    transport.reconcile_request(path)
    calls = [json.loads(line) for line in capture.read_text().splitlines()]
    assert sum(call.get("method") == "turn/start" for call in calls) == 2


def test_startup_reconciles_flexible_steward_executor_primary(steward, monkeypatch, caplog):  # noqa: F811
    from test_chat_manager_model_adoption import configure

    store, runtime, provider, transport, binding, _, _ = steward
    bindings = transport.bindings
    event = provider.event("steward-app", "flexible-steward-request", "Read the original conversation")
    transport.admit("steward-app", event)
    request_ref = identity_ref(binding["provider_ref"], event["message_id"])
    request = transport.core.read_request(request_ref)
    sid = request["session_id"]
    assert runtime.wait_for_turn(session_id=sid, turn_id=request["turn_id"], timeout_sec=10)["status"] == "completed"
    transport.reconcile()

    before = bindings.read()
    stale = {
        **before,
        "bindings": [
            {**row, "executor_endpoint_id": "antigravity"} if row["binding_id"] == binding["binding_id"] else row
            for row in before["bindings"]
        ],
    }
    bindings.path.write_text(json.dumps(stale))
    configure(store.root.parent, endpoint="codex", model="gpt-6.1-sol", effort="xhigh", policy="flexible")
    defaults = runtime.steward_executor_defaults()
    assert defaults["selection_policy"] == "flexible"
    revision = defaults["configuration_revision"]
    session = store.update_session(sid, agent_model_id="gpt-6.1-sol", agent_reasoning_effort="xhigh")
    session["manager_executor_allocation"] = {
        "schema_version": "manager_executor_allocation_v0",
        "selection_policy": "flexible",
        "allocation_reason": "flexible_primary_available",
        "executor_endpoint": "codex",
        "executor_endpoint_source": "flexible_pool",
        "executor_endpoint_default_reason": "",
        "configured_endpoint": "codex",
        "eligible_endpoints": ["codex", "antigravity"],
        "configuration_revision": revision,
        "available": True,
        "model": "gpt-6.1-sol",
        "model_source": "machine_configuration",
        "reasoning_effort": "xhigh",
        "configured_model": "gpt-6.1-sol",
        "configured_reasoning_effort": "xhigh",
    }
    # A legacy binding can outlive its transport. Merely changing machine
    # defaults must not probe a provider before this session adopts them.
    prior = {**session, "manager_executor_allocation": {
        **session["manager_executor_allocation"], "selection_policy": "preferred",
    }}
    store._session_path(sid).write_text(json.dumps(prior))
    with monkeypatch.context() as patch:
        patch.setattr(bindings, "observe", lambda *_: pytest.fail("unadopted session probed a provider"))
        bindings.reconcile_steward_executors()
    assert bindings.read() == stale
    assert store.load_session(sid) == prior
    store._session_path(sid).write_text(json.dumps(session))

    # Queued work must hold startup reconciliation until the queue clears.
    queued_hold, _ = store.create_queued_turn(
        sid, client_turn_id="queued-before-flexible-adoption", message="Keep the existing queue", origin="web"
    )
    bindings.reconcile_steward_executors()
    assert bindings.read() == stale
    store.update_turn(sid, queued_hold["turn_id"], status="interrupted")

    def unavailable(ref):
        raise ValueError("private provider detail")

    with monkeypatch.context() as patch:
        patch.setattr(bindings, "observe", unavailable)
        bindings.reconcile_steward_executors()
    assert "Steward executor reconciliation held (ValueError)" in caplog.text
    assert "private provider detail" not in caplog.text
    assert bindings.read() == stale

    # Identity verification can race with new work. Revalidate before
    # attempting adoption, even when the returned identity is correct.
    observe = bindings.observe

    def enqueue_during_probe(ref):
        store.create_queued_turn(sid, client_turn_id="during-probe", message="New work", origin="web")
        return observe(ref)

    with monkeypatch.context() as patch:
        patch.setattr(bindings, "observe", enqueue_during_probe)
        patch.setattr(bindings, "_core", lambda *_: pytest.fail("queued work reached adoption"))
        bindings.reconcile_steward_executors()
    assert bindings.read() == stale
    pending, = store.queued_turns(sid)
    store.update_turn(sid, pending["turn_id"], status="interrupted")

    # A private topic is a different thread under the same binding. It must
    # remain usable without voting for the root's executor or losing its work.
    topic_ref = "a" * 24
    topic = store.create_session(
        goal_id="loopx-manager", agent_id="codex", adapter_kind=session["adapter_kind"],
        upstream_thread_id="historical-topic", executor_endpoint_id="codex",
        channel_id=f"{session['channel_id']}.topic.{topic_ref}",
        steward_context={**session["steward_context"], "topic_ref": topic_ref},
    )
    topic_id = topic["session_id"]
    store.append_message(topic_id, role="user", text="Keep this topic separate")
    queued, _ = store.create_queued_turn(
        topic_id, client_turn_id="topic-before-adoption", message="Topic work", origin="web"
    )
    bindings.reconcile_steward_executors()
    assert bindings.read() == stale
    store.update_turn(topic_id, queued["turn_id"], status="interrupted")
    # Even work admitted while Core validates the snapshot must hold publication.
    core = bindings._core

    def enqueue_during_validation(*args, **kwargs):
        result = core(*args, **kwargs)
        store.create_queued_turn(
            topic_id, client_turn_id="late-topic", message="New topic work", origin="web"
        )
        return result

    with monkeypatch.context() as patch:
        patch.setattr(bindings, "_core", enqueue_during_validation)
        bindings.reconcile_steward_executors()
    assert bindings.read() == stale
    late, = store.queued_turns(topic_id)
    store.update_turn(topic_id, late["turn_id"], status="interrupted")
    topic_before = store.load_session(topic_id), store.messages(topic_id)
    bindings.reconcile_steward_executors()
    reconciled = bindings.read()
    reconciled_binding = next(row for row in reconciled["bindings"] if row["binding_id"] == binding["binding_id"])
    assert reconciled_binding["executor_endpoint_id"] == "codex"
    assert reconciled["revision"] == before["revision"] + 1
    assert (store.load_session(topic_id), store.messages(topic_id)) == topic_before
    assert {item["session_id"] for item in bindings.local_sessions(binding["binding_id"])} == {sid, topic_id}
    bindings.reconcile_steward_executors()
    assert bindings.read() == reconciled


def test_fresh_steward_topic_opens_on_flexible_primary_without_throwaway_codex(
    steward, monkeypatch,  # noqa: F811
):
    root_state = "busy"
    from pathlib import Path
    from test_chat_manager_model_adoption import Adapter, configure

    store, runtime, provider, transport, binding, capture, workspace = steward
    bindings = transport.bindings
    assert binding["executor_endpoint_id"] == "codex"
    configure(
        store.root.parent,
        endpoint="antigravity",
        model="gemini-4-argon-high",
        effort="high",
        policy="flexible",
    )
    capabilities = [
        {"agent_id": "antigravity", "available": True, "adapter_kind": "antigravity_ls"},
        {"agent_id": "codex", "available": True, "adapter_kind": "codex_app_server"},
    ]
    monkeypatch.setattr(runtime, "capabilities", lambda: capabilities)
    orig_start = runtime._start_adapter
    started_agents: list[str] = []

    def start_adapter(**kwargs):
        agent_id = kwargs["agent_id"]
        started_agents.append(agent_id)
        if agent_id == "antigravity":
            adapter = Adapter(len(started_agents))
            adapter.current_model_id = kwargs["executor_model"]["model"]
            return adapter
        return orig_start(**kwargs)

    monkeypatch.setattr(runtime, "_start_adapter", start_adapter)
    monkeypatch.setattr(runtime, "resume_session_queue", lambda **_: None)

    baseline_codex_starts = 0
    if root_state == "busy":
        root_session, _ = runtime.open_session(
            goal_id=None,
            agent_id="codex",
            work_dir=Path("."),
            objective="",
            mode="resume_latest",
            conversation_binding_id=binding["binding_id"],
            source_context={
                "source_ref": identity_ref(binding["provider_ref"], "oc_steward_app"),
                "sender_ref": binding["operator_ref"],
                "private_human_message": True,
            },
        )
        busy_turn, _ = store.create_turn(root_session["session_id"], client_turn_id="root-busy-turn", message="Busy")
        store.update_turn(root_session["session_id"], busy_turn["turn_id"], status="running")
        store.update_session(root_session["session_id"], status="busy", active_turn_id=busy_turn["turn_id"])
        bindings.reconcile_steward_executors()
        assert next(row for row in bindings.read()["bindings"] if row["binding_id"] == binding["binding_id"])[
            "executor_endpoint_id"
        ] == "codex"
        baseline_codex_starts = sum(agent == "codex" for agent in started_agents)
        assert baseline_codex_starts == 1

    root_event = provider.event("steward-app", "fresh-topic-root", "Topic root message")

    def topic_event(name: str, text: str) -> dict[str, object]:
        ev = {
            **provider.event("steward-app", name, text),
            "thread_id": "omt-fresh-topic-1",
            "root_id": root_event["message_id"],
            "parent_id": root_event["message_id"],
        }
        provider.messages[ev["message_id"]].update(
            thread_id=ev["thread_id"], root_id=ev["root_id"], parent_id=ev["parent_id"],
        )
        return ev

    first_event = topic_event("fresh-topic-turn-1", "First message in a fresh topic")
    admitted_first = transport.admit("steward-app", first_event)
    assert admitted_first["status"] == "durably_accepted", admitted_first
    first_ref = identity_ref(binding["provider_ref"], first_event["message_id"])
    first_request = transport.core.read_request(first_ref)
    assert first_request["status"] == "accepted"

    topic_session = store.load_session(first_request["session_id"])
    assert topic_session["agent_id"] == "antigravity"
    assert topic_session["executor_endpoint_id"] == "antigravity"
    allocation = topic_session["manager_executor_allocation"]
    assert allocation["selection_policy"] == "flexible"
    assert allocation["allocation_reason"] == "flexible_primary_available"
    assert allocation["executor_endpoint_source"] == "flexible_pool"
    assert allocation["executor_endpoint"] == "antigravity"
    assert not topic_session.get("upstream_context_history")
    assert sum(agent == "codex" for agent in started_agents) == baseline_codex_starts
    codex_thread_starts = (
        [json.loads(line) for line in capture.read_text().splitlines() if json.loads(line).get("method") == "thread/start"]
        if capture.exists()
        else []
    )
    assert len(codex_thread_starts) == baseline_codex_starts
    bindings.session_context(topic_session["steward_context"], session=topic_session)

    second_event = topic_event("fresh-topic-turn-2", "Follow-up in the same topic")
    admitted_second = transport.admit("steward-app", second_event)
    assert admitted_second["status"] == "durably_accepted", admitted_second
    second_ref = identity_ref(binding["provider_ref"], second_event["message_id"])
    second_request = transport.core.read_request(second_ref)
    assert second_request["status"] == "accepted"
    assert second_request["session_id"] == first_request["session_id"]
    assert sum(agent == "codex" for agent in started_agents) == baseline_codex_starts


def test_reconciled_flexible_steward_retains_existing_codex_topics_and_same_endpoint_allocation(
    steward, monkeypatch,  # noqa: F811
):
    from test_chat_manager_model_adoption import Adapter, configure

    store, runtime, provider, transport, binding, _, _ = steward
    bindings = transport.bindings
    capabilities = [
        {"agent_id": "antigravity", "available": True, "adapter_kind": "antigravity_ls"},
        {"agent_id": "codex", "available": True, "adapter_kind": "codex_app_server"},
    ]
    monkeypatch.setattr(runtime, "capabilities", lambda: capabilities)
    orig_start = runtime._start_adapter

    def start_adapter(**kwargs):
        if kwargs["agent_id"] == "antigravity":
            adapter = Adapter(1)
            adapter.current_model_id = (kwargs.get("executor_model") or {}).get("model") or "gemini-4-argon-high"
            return adapter
        return orig_start(**kwargs)

    monkeypatch.setattr(runtime, "_start_adapter", start_adapter)
    monkeypatch.setattr(runtime, "resume_session_queue", lambda **_: None)

    configure(store.root.parent, endpoint="codex", model="gpt-6.1-sol", effort="high", policy="flexible")

    def make_topic_event(thread_id: str, root_name: str, msg_name: str, text: str) -> dict[str, object]:
        root_ev = provider.event("steward-app", root_name, "Topic root")
        ev = {
            **provider.event("steward-app", msg_name, text),
            "thread_id": thread_id,
            "root_id": root_ev["message_id"],
            "parent_id": root_ev["message_id"],
        }
        provider.messages[ev["message_id"]].update(
            thread_id=ev["thread_id"], root_id=ev["root_id"], parent_id=ev["parent_id"],
        )
        return ev

    # 1) Same-endpoint flexible open still records flexible_primary_available (never None / user_explicit).
    same_ep_event = make_topic_event("omt-flex-same-ep", "root-same-ep", "msg-same-ep-1", "Open on codex primary")
    assert transport.admit("steward-app", same_ep_event)["status"] == "durably_accepted"
    same_ep_req = transport.core.read_request(identity_ref(binding["provider_ref"], same_ep_event["message_id"]))
    same_ep_sid = same_ep_req["session_id"]
    same_ep_session = store.load_session(same_ep_sid)
    assert same_ep_session["manager_executor_allocation"]["allocation_reason"] == "flexible_primary_available"

    # Seed historical explicit-intent flexible topic and pre-allocation legacy topic on codex.
    explicit_event = make_topic_event("omt-flex-explicit", "root-explicit", "msg-explicit-1", "Explicit codex topic")
    assert transport.admit("steward-app", explicit_event)["status"] == "durably_accepted"
    explicit_sid = transport.core.read_request(
        identity_ref(binding["provider_ref"], explicit_event["message_id"])
    )["session_id"]
    explicit_session = store.load_session(explicit_sid)
    explicit_session["manager_executor_allocation"] = {
        **explicit_session["manager_executor_allocation"],
        "allocation_reason": "user_explicit",
        "executor_endpoint_source": "explicit_user_intent",
    }
    store._session_path(explicit_sid).write_text(json.dumps(explicit_session))

    legacy_event = make_topic_event("omt-flex-legacy", "root-legacy", "msg-legacy-1", "Legacy codex topic")
    assert transport.admit("steward-app", legacy_event)["status"] == "durably_accepted"
    legacy_sid = transport.core.read_request(
        identity_ref(binding["provider_ref"], legacy_event["message_id"])
    )["session_id"]
    legacy_session = store.load_session(legacy_sid)
    legacy_session.pop("manager_executor_allocation", None)
    store._session_path(legacy_sid).write_text(json.dumps(legacy_session))

    # 2) Reconcile binding executor_endpoint_id to antigravity under flexible policy.
    configure(store.root.parent, endpoint="antigravity", model="gemini-4-argon-high", effort="high", policy="flexible")
    current = bindings.read()
    bindings.path.write_text(json.dumps({
        **current,
        "bindings": [
            {**row, "executor_endpoint_id": "antigravity"} if row["binding_id"] == binding["binding_id"] else row
            for row in current["bindings"]
        ],
    }))

    # 3) Local session discovery and follow-up replies in all three codex topics succeed without command rejection.
    discovered_ids = {row["session_id"] for row in bindings.local_sessions(binding["binding_id"])}
    assert {same_ep_sid, explicit_sid, legacy_sid}.issubset(discovered_ids)

    for thread_id, root_name, msg_name, expected_sid in [
        ("omt-flex-same-ep", "root-same-ep", "msg-same-ep-2", same_ep_sid),
        ("omt-flex-explicit", "root-explicit", "msg-explicit-2", explicit_sid),
        ("omt-flex-legacy", "root-legacy", "msg-legacy-2", legacy_sid),
    ]:
        root_msg = next(m for m in provider.messages.values() if m.get("thread_id") == thread_id)
        follow = {
            **provider.event("steward-app", msg_name, "Follow up after flexible reconciliation"),
            "thread_id": thread_id,
            "root_id": root_msg["root_id"],
            "parent_id": root_msg["root_id"],
        }
        provider.messages[follow["message_id"]].update(
            thread_id=thread_id, root_id=root_msg["root_id"], parent_id=root_msg["root_id"],
        )
        admitted_follow = transport.admit("steward-app", follow)
        assert admitted_follow["status"] == "durably_accepted", admitted_follow
        follow_req = transport.core.read_request(identity_ref(binding["provider_ref"], follow["message_id"]))
        assert follow_req["status"] == "accepted"
        assert follow_req["session_id"] == expected_sid



def test_app_steward_discovery_grant_and_close_races(steward, monkeypatch):  # noqa: F811
    import threading
    from concurrent.futures import ThreadPoolExecutor

    store, runtime, provider, transport, binding, capture, _ = steward
    event = provider.event("steward-app", "final-live-decision", "Read the original workspace")
    transport.admit("steward-app", event)
    request = transport.core.read_request(identity_ref(binding["provider_ref"], event["message_id"]))
    sid = request["session_id"]
    assert runtime.wait_for_turn(session_id=sid, turn_id=request["turn_id"], timeout_sec=10)["status"] == "completed"
    bindings = transport.bindings
    bindings.select_app_steward(binding["binding_id"], expected_revision=bindings.read()["revision"])
    before = capture.read_bytes(), store.messages(sid), len(store.list_sessions())

    # 1. Selection cleared after Core discovery fails closed during recheck.
    core = bindings._core
    def clear_after_discovery(operation, params, **kwargs):
        result = core(operation, params, **kwargs)
        if operation == "collaboration.conversation.local_sessions":
            bindings.select_app_steward(None, expected_revision=bindings.read()["revision"])
        return result
    with monkeypatch.context() as patch:
        patch.setattr(bindings, "_core", clear_after_discovery)
        with pytest.raises(ValueError, match="changed"):
            bindings.app_steward_target()

    # Restore selection, then verify concurrent close is fenced until final live grant decision finishes.
    bindings.select_app_steward(binding["binding_id"], expected_revision=bindings.read()["revision"])
    recheck, close = bindings._recheck_local_bindings, store.close_managed_session
    close_entered, close_completed = threading.Event(), threading.Event()
    def close_original(session_id):
        close_entered.set()
        try:
            return close(session_id)
        finally:
            close_completed.set()
    monkeypatch.setattr(store, "close_managed_session", close_original)
    with ThreadPoolExecutor(max_workers=1) as workers:
        pending = []
        def before_final_decision(observed):
            pending.append(workers.submit(runtime.close_session, sid))
            assert close_entered.wait(2)
            assert not close_completed.wait(.15), "Close committed inside the final live Session decision"
            recheck(observed)
        with monkeypatch.context() as patch:
            patch.setattr(bindings, "_recheck_local_bindings", before_final_decision)
            assert bindings.app_steward_target() == {"binding_id": binding["binding_id"], "session_id": sid}
        assert pending[0].result(timeout=2) is True
        assert store.load_session(sid)["status"] == "closed"
        with pytest.raises(ValueError):
            bindings.app_steward_target()
    assert (capture.read_bytes(), store.messages(sid), len(store.list_sessions())) == before


def _request_for_event(transport, event):
    binding = transport._binding("notes-app")
    return transport.core.read_request(
        identity_ref(binding["provider_ref"], event["message_id"])
    )


def _wait_for_native_turn(store, session_id, turn_id):
    deadline = time.monotonic() + 10
    while True:
        turn = store.load_turn(session_id, turn_id)
        if turn["status"] == "running" and turn.get("upstream_turn_id"):
            return
        assert time.monotonic() < deadline, turn
        time.sleep(.01)


def _listener_private_admitter(transport, runtime, monkeypatch):
    """Use the shipped listener callback, without opening a provider stream."""
    import threading
    from pathlib import Path
    from loopx.extensions.lark import goal_topic_runtime
    from loopx.extensions.lark.goal_topic_runtime_service import LarkGoalTopicRuntimeService

    stop, callbacks = threading.Event(), []
    monkeypatch.setattr(Path, "home", lambda: runtime.store.root.parent / "listener-home")
    def stream(**kwargs):
        callbacks.append(kwargs["private_admitter"])
        stop.set()
        return {"status": "stopped"}
    monkeypatch.setattr(goal_topic_runtime, "stream_lark_goal_topic_profile", stream)
    service = LarkGoalTopicRuntimeService(
        # Capture one listener callback. Remove its synthetic profile when the
        # stream stops, so the real finally/refresh path cannot start replacement
        # consumers that outlive this helper and race later tests.
        snapshot_provider=lambda: {} if stop.is_set() else {"private_profiles": transport.profiles()},
        runtime_root=transport.runtime_root, runtime_controller=runtime,
        private_conversations=transport)
    service._poll_profile("notes-app", stop)
    assert len(callbacks) == 1
    return callbacks[0]


def _listener_background_stop_journey(fixture, monkeypatch, failure, *, owner=False):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from test_chat_completed_background_stop import BackgroundWire, _completed_with_later_answer
    from test_lark_private_conversations import connect, finish_group_turn
    from loopx.capabilities.native_chat.external_conversations import ChatExternalConversations
    from loopx.extensions.lark.goal_topic_runtime_service import LarkGoalTopicRuntimeService
    import loopx.extensions.lark.private_conversations as private

    if owner:
        store, runtime, provider, transport = connect(fixture)
        root = provider.event("notes-app", "background-root", "Start bounded background work")
        transport.admit("notes-app", root)
        first = finish_group_turn(runtime, transport, message=root["content"])
        sid = first["session_id"]
        wire = BackgroundWire(runtime.adapters[sid].session,
            store.load_turn(sid, first["turn_id"])["upstream_turn_id"], monkeypatch)
        later = provider.event("notes-app", "later-answer", "Keep the corrected filename")
        transport.admit("notes-app", later)
        finish_group_turn(runtime, transport, message=later["content"])
    else:
        store, runtime, provider, transport, root, first, wire = _completed_with_later_answer(fixture, monkeypatch)
    def event(name, text):
        return (provider.event("notes-app", name, text) if owner else
                provider.topic(name, text, root=root["message_id"]))
    sid = first["session_id"]
    completed = {row["turn_id"]: store.load_turn(sid, row["turn_id"])
                 for row in transport.core.pending() if row.get("turn_id")}
    admit = _listener_private_admitter(transport, runtime, monkeypatch)
    stop = event("deferred-background-stop", "/stop")
    service, worker = None, None
    entered, release, duplicate_started = threading.Event(), threading.Event(), threading.Event()
    callers = ThreadPoolExecutor(max_workers=2)
    try:
        wire.calls.clear()
        if failure == "transport-journal":
            write = private._atomic_write_json
            def interrupted(path, value):
                if path.parent == transport.root and value.get("status") == "captured" and value.get("session_id"):
                    raise OSError("transport journal interrupted after Core freeze")
                write(path, value)
            with monkeypatch.context() as patch:
                patch.setattr(private, "_atomic_write_json", interrupted)
                with pytest.raises(OSError, match="after Core freeze"):
                    admit("notes-app", stop)
        else:
            assert admit("notes-app", stop)["status"] == "command_recorded"
        frozen = next(r for r in transport.core.pending() if r["command"] == "stop")
        assert frozen["status"] == "prepared" and frozen["target_recorded"]
        assert json.loads((transport.root / f"{frozen['request_ref']}.json").read_text())["status"] == "captured"
        assert set(frozen["background_turn_ids"]) == set(completed)
        assert not wire.calls and wire.children["owned"].poll() is None
        if failure and failure != "transport-journal":
            if failure == "identity":
                provider.bot_ready = False
            else:
                wire.failure = failure
            # Existing recovery retains the exact pending request on native
            # failure. It must neither report success nor select another Turn.
            transport.reconcile()
            pending = transport.core.read_request(frozen["request_ref"])
            assert pending["status"] == "prepared"
            assert first["turn_id"] in pending["background_turn_ids"]
            assert set(pending["background_turn_ids"]) <= set(frozen["background_turn_ids"])
            assert wire.children["owned"].poll() is None
            assert not any("停止" in text for _, text in provider.writes)
            provider.bot_ready = True
        # Reopen the journal owner as after a service restart. No new queue,
        # reconstructed target or replacement model request is supplied.
        transport.core = ChatExternalConversations(runtime)
        wire.failure = None
        write = wire.session._write
        def delayed(packet):
            if packet["method"] == "thread/backgroundTerminals/list" and not release.is_set():
                # Block inside the native RPC, with its adapter lock held.
                # New admission must persist without waiting for native IO.
                entered.set()
                assert release.wait(10)
            return write(packet)
        monkeypatch.setattr(wire.session, "_write", delayed)
        service = LarkGoalTopicRuntimeService(snapshot_provider=lambda: {},
            runtime_root=transport.runtime_root, runtime_controller=runtime,
            private_conversations=transport)
        worker = threading.Thread(target=service._reconcile_private)
        worker.start()
        assert entered.wait(5)
        def duplicate():
            duplicate_started.set()
            return transport.core.admit(**{key: frozen[key] for key in
                ["binding_id", "source", "request_ref", "message", "command", "attachments", "origin"]})
        repeated = callers.submit(duplicate)
        assert duplicate_started.wait(2)
        newer_event = event("newer-during-background-stop", "wait for interrupt")
        accepted = callers.submit(admit, "notes-app", newer_event)
        assert accepted.result(timeout=5)["status"] == "durably_accepted"
        newer = _request_for_event(transport, newer_event)
        assert newer["session_id"] == sid
        assert store.load_turn(sid, newer["turn_id"])["status"] in {"queued", "starting", "running"}
        assert newer["turn_id"] not in frozen["background_turn_ids"]
        assert not release.is_set() and not repeated.done()
        assert wire.children["owned"].poll() is None
        assert not any("停止" in text for _, text in provider.writes)
        release.set()
        assert repeated.result(timeout=10)["status"] == "command_completed"
        _wait_for_native_turn(store, sid, newer["turn_id"])
        newer_native = store.load_turn(sid, newer["turn_id"])["upstream_turn_id"]
        deadline = time.monotonic() + 10
        while True:
            record = json.loads((transport.root / f"{frozen['request_ref']}.json").read_text())
            if record["status"] == "delivered":
                break
            assert time.monotonic() < deadline, record
            time.sleep(.01)
        service._closed.set()
        worker.join(10)
        assert not worker.is_alive()
        recovered = transport.core.read_request(frozen["request_ref"])
        assert recovered["status"] == "command_completed"
        assert recovered["background_turn_ids"] == [first["turn_id"]]
        assert recovered["session_id"] == sid and recovered["turn_id"] is None
        assert wire.children["owned"].poll() is not None and wire.children["unowned"].poll() is None
        assert store.load_turn(sid, newer["turn_id"])["status"] == "running"
        assert not any(method == "turn/interrupt" and params["turnId"] == newer_native
                       for method, params in wire.calls)
        assert all(store.load_turn(sid, key) == value for key, value in completed.items())
        replies = list(provider.writes)
        assert sum("停止" in text for _, text in replies) == 1
        terminal = dict(record["deliveries"]["terminal"])
        stop_reply = ("notes-app", terminal["text"])
        assert provider.writes.count(stop_reply) == 1
        if not owner:
            assert any(topic == root["message_id"] and "停止" in text for _, topic, text in provider.topic_writes)
        terminations = [call for call in wire.calls if call[0].endswith("/terminate")]
        admit("notes-app", stop)
        transport.reconcile()
        # The newly admitted Turn may emit its own first progress now. Only
        # the original stop's frozen reply/effect must remain unchanged.
        assert provider.writes.count(stop_reply) == 1
        assert json.loads((transport.root / f"{frozen['request_ref']}.json").read_text())["deliveries"]["terminal"] == terminal
        assert [call for call in wire.calls if call[0].endswith("/terminate")] == terminations
    finally:
        release.set()
        callers.shutdown(wait=True)
        if service:
            service._closed.set()
        if worker:
            worker.join(10)
        wire.close()
        runtime.close()


def test_listener_background_stop_freezes_then_accepts_new_native_work_before_recovery(ordinary, monkeypatch):  # noqa: F811
    _listener_background_stop_journey(ordinary, monkeypatch, "thread/backgroundTerminals/terminate")


def test_listener_active_stop_keeps_immediate_exact_interruption(ordinary, monkeypatch):  # noqa: F811
    from test_lark_private_conversations import connect_group
    import loopx.capabilities.native_chat.codex_background_control as background

    store, runtime, provider, transport = connect_group(ordinary)
    root = provider.topic("active-listener-stop", "wait for interrupt")
    admit = _listener_private_admitter(transport, runtime, monkeypatch)
    with closing(runtime):
        admit("notes-app", root)
        first = transport.core.pending()[0]
        _wait_for_native_turn(store, first["session_id"], first["turn_id"])
        monkeypatch.setattr(background, "completed_turn_ids", lambda *_: pytest.fail("active stop cannot wait on history"))
        stop = provider.topic("stop-active-listener", "/stop", root=root["message_id"])
        assert admit("notes-app", stop)["status"] == "command_recorded"
        row = next(r for r in transport.core.pending() if r["command"] == "stop")
        assert row["status"] == "command_completed" and row["turn_id"] == first["turn_id"]
        assert runtime.wait_for_turn(session_id=first["session_id"], turn_id=first["turn_id"], timeout_sec=10)["status"] == "interrupted"


def test_prepared_stop_recovery_waits_for_route_fence_before_its_identity_probe(ordinary, monkeypatch):  # noqa: F811
    revoke = True
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from test_chat_completed_background_stop import _completed_with_later_answer
    from loopx.file_lock import exclusive_file_lock

    store, runtime, provider, transport, root, first, wire = _completed_with_later_answer(ordinary, monkeypatch)
    stop = provider.topic("fenced-recovery-stop", "/stop", root=root["message_id"])
    transport.admit("notes-app", stop, defer_background_stop=True)
    frozen = next(row for row in transport.core.pending() if row["command"] == "stop")
    assert frozen["status"] == "prepared" and frozen["target_recorded"]
    fence = transport.core.root / "source-fences" / f"{frozen['binding_id']}.{frozen['source']['source_ref']}.json"
    started, observed = threading.Event(), threading.Event()
    observe, finish = transport.bindings.observe, transport.core._finish_background_stop
    before_native = []

    def observing(*args, **kwargs):
        observed.set()
        return observe(*args, **kwargs)

    def finishing(*args, **kwargs):
        before_native.append(sum("auth" in call for call in provider.calls))
        return finish(*args, **kwargs)

    def recover():
        started.set()
        transport.core.recover(request_ref=frozen["request_ref"])

    monkeypatch.setattr(transport.bindings, "observe", observing)
    monkeypatch.setattr(transport.core, "_finish_background_stop", finishing)
    provider.calls.clear()
    writes_before = list(provider.writes)
    receipts = {turn_id: store.load_turn(first["session_id"], turn_id)
                for turn_id in frozen["background_turn_ids"]}
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            with exclusive_file_lock(fence, operation="hold_original_source_route"):
                future = pool.submit(recover)
                assert started.wait(5)
                assert not observed.wait(.1), "A pre-fence probe cannot authorize prepared recovery"
                if revoke:
                    transport.bindings.disconnect(frozen["binding_id"], expected_revision=transport.bindings.read()["revision"])
            future.result(timeout=10)
        current = transport.core.read_request(frozen["request_ref"])
        if revoke:
            assert current["status"] == "prepared" and current["background_turn_ids"] == frozen["background_turn_ids"]
            assert not before_native and wire.children["owned"].poll() is None
            assert provider.writes == writes_before
        else:
            assert before_native == [1], "The fenced admission already owns the fresh identity proof"
            assert current["status"] == "command_completed" and current["background_turn_ids"] == [first["turn_id"]]
            assert wire.children["owned"].poll() is not None
            transport.reconcile()
            assert sum("停止" in text for _, text in provider.writes) == 1
        assert wire.children["unowned"].poll() is None
        assert all(store.load_turn(first["session_id"], turn_id) == receipt
                   for turn_id, receipt in receipts.items())
    finally:
        wire.close()
        runtime.close()


def test_group_disconnect_stops_running_and_queued_turns_without_stopping_other_session(ordinary):  # noqa: F811
    resumed = False
    from test_lark_private_conversations import connect_group

    store, runtime, provider, transport = connect_group(ordinary)
    workspace = ordinary[-1]
    root = provider.topic("root", "first request" if resumed else "wait for interrupt")
    assert transport.admit("notes-app", root)["status"] == "durably_accepted"
    first = _request_for_event(transport, root)
    if resumed:
        runtime.wait_for_turn(session_id=first["session_id"], turn_id=first["turn_id"], timeout_sec=10)
        followup = provider.topic("running", "wait for interrupt", root=root["message_id"])
        assert transport.admit("notes-app", followup)["status"] == "durably_accepted"
        active = _request_for_event(transport, followup)
        assert active["session_id"] == first["session_id"]
    else:
        active = first
    sid, tid = active["session_id"], active["turn_id"]
    _wait_for_native_turn(store, sid, tid)
    queued_event = provider.topic("queued", "must never run", root=root["message_id"])
    assert transport.admit("notes-app", queued_event)["status"] == "durably_accepted"
    queued = _request_for_event(transport, queued_event)
    assert store.load_turn(sid, queued["turn_id"])["status"] == "queued"
    peer, _ = runtime.open_session(goal_id=None, agent_id="codex", work_dir=workspace,
        objective="", mode="new", project_ref=ordinary[2].available()[0]["project_ref"])
    peer_turn, _ = runtime.enqueue_turn(session_id=peer["session_id"], client_turn_id="peer",
        message="wait for interrupt", work_dir=workspace, objective="", origin="web")
    _wait_for_native_turn(store, peer["session_id"], peer_turn["turn_id"])
    binding = transport._binding("notes-app")
    transport.bindings.disconnect(binding["binding_id"], expected_revision=transport.bindings.read()["revision"])
    assert runtime.wait_for_turn(session_id=sid, turn_id=tid, timeout_sec=10)["status"] == "interrupted"
    assert store.load_turn(sid, queued["turn_id"])["status"] == "interrupted"
    assert not store.load_turn(sid, queued["turn_id"]).get("upstream_turn_id")
    assert store.load_turn(peer["session_id"], peer_turn["turn_id"])["status"] == "running"
    transport.reconcile()
    assert provider.writes == []
    assert transport.admit("notes-app", queued_event)["status"] == "audience_rejected"
    runtime.interrupt_turn(session_id=peer["session_id"], turn_id=peer_turn["turn_id"])


def _bound_project(fixture):
    from loopx.capabilities.native_chat.external_conversations import ChatExternalConversations
    store, runtime, contexts, _, _, _, workspace = fixture
    observation = {"transport_ref": "notes-app", "provider_ref": "c" * 24,
                   "operator_ref": "d" * 24, "verified": True}
    bindings = ChatConversationBindings(root=store.root, project_contexts=contexts, observe=lambda _: observation)
    contexts.conversation_bindings = bindings
    ChatExternalConversations(runtime)
    args = dict(transport_ref="notes-app", project_ref=contexts.available()[0]["project_ref"],
                executor_endpoint_id="codex", project_grant="workspace_read")
    binding = bindings.configure(**args)
    session, _ = runtime.open_session(goal_id=None, agent_id="codex", work_dir=workspace,
        objective="", mode="resume_latest", conversation_binding_id=binding["binding_id"],
        source_context={"source_ref": "a" * 24, "sender_ref": observation["operator_ref"],
                        "private_human_message": True})
    turn, _ = runtime.enqueue_turn(session_id=session["session_id"], client_turn_id="running",
        message="wait for interrupt", work_dir=workspace, objective="", origin="lark")
    _wait_for_native_turn(store, session["session_id"], turn["turn_id"])
    return bindings, args, binding, session, turn


def test_bound_history_http_utc_ordering_and_key_reordered_continuation(ordinary, monkeypatch):  # noqa: F811
    from loopx.capabilities.native_chat.external_conversations import ChatExternalConversations
    from loopx.chat.store import _atomic_write_json

    store, runtime, contexts, request, capture, _fake, workspace = ordinary
    observation = {"transport_ref": "notes-app", "provider_ref": "c" * 24,
                   "operator_ref": "d" * 24, "verified": True}
    bindings = ChatConversationBindings(
        root=store.root, project_contexts=contexts, observe=lambda _: observation,
    )
    contexts.conversation_bindings = bindings
    ChatExternalConversations(runtime)
    binding = bindings.configure(
        transport_ref="notes-app", project_ref=contexts.available()[0]["project_ref"],
        executor_endpoint_id="codex", project_grant="workspace_read",
    )

    with closing(runtime):
        with monkeypatch.context() as clock:
            clock.setattr("loopx.chat.store.utc_now", lambda: "2026-02-03T10:00:00Z")
            older, _ = runtime.open_session(
                goal_id=None, agent_id="codex", work_dir=workspace, objective="",
                mode="resume_latest", conversation_binding_id=binding["binding_id"],
                source_context={"source_ref": "a" * 24, "sender_ref": observation["operator_ref"],
                                "private_human_message": True},
            )
        for session_id, timestamp in (
            ("session-offset-tie", "2026-02-03T18:00:00+08:00"),
            ("session-later", "2026-02-03T10:00:00.000001Z"),
        ):
            with monkeypatch.context() as clock:
                clock.setattr("loopx.chat.store.utc_now", lambda: timestamp)
                store.create_session(
                    goal_id=None, agent_id="codex", adapter_kind="codex_app_server",
                    upstream_thread_id=f"fixture-{session_id}", session_id=session_id,
                    channel_id=older["channel_id"], project_context=older["project_context"],
                )
        expected = ["session-later", "session-offset-tie", older["session_id"]]
        before = {session_id: store.load_session(session_id) for session_id in expected}
        before_calls = capture.read_bytes()

        status, history = request(
            f"/api/chat/sessions?conversation_binding_id={binding['binding_id']}"
        )
        assert status == 200, history
        assert history["conversation_binding_id"] == binding["binding_id"]
        assert [row["session_id"] for row in history["sessions"]] == expected
        assert [row["updated_at"] for row in history["sessions"]] == [
            before[session_id]["updated_at"] for session_id in expected
        ]
        assert {session_id: store.load_session(session_id) for session_id in expected} == before
        assert capture.read_bytes() == before_calls

        # Re-serialize project_context with reversed JSON keys and verify HTTP continuation + replay + disconnect fence.
        sid = older["session_id"]
        original_thread = store.load_session(sid)["upstream_thread_id"]
        saved = dict(reversed(list(older["project_context"].items())))
        _atomic_write_json(store._session_path(sid), {**store.load_session(sid), "project_context": saved})
        body = {"message": "Continue in the original project", "client_turn_id": "reordered-context", "delivery": "queue"}
        status, accepted = request(f"/api/chat/sessions/{sid}/turns", body)
        assert status == 202, accepted
        assert runtime.wait_for_turn(session_id=sid, turn_id=accepted["turn_id"], timeout_sec=10)["status"] == "completed"
        status, replay = request(f"/api/chat/sessions/{sid}/turns", body)
        assert status == 202 and not replay["created"] and replay["turn_id"] == accepted["turn_id"]
        current = store.load_session(sid)
        assert current["goal_id"] is None and current["upstream_thread_id"] == original_thread
        assert current["project_context"] == saved
        inputs = [row for row in store.messages(sid) if row["turn_id"] == accepted["turn_id"] and row["role"] == "user"]
        assert len(inputs) == 1 and inputs[0]["origin"] == "web"
        calls = [json.loads(line) for line in capture.read_text().splitlines()]
        assert sum(row.get("method") == "turn/start" for row in calls) == 1
        bindings.disconnect(binding["binding_id"], expected_revision=bindings.read()["revision"])
        status, _ = request(f"/api/chat/sessions/{sid}/turns", {**body, "client_turn_id": "revoked-context"})
        assert status == 400 and store.turn_for_client(sid, "revoked-context") is None


def test_http_queue_retry_retains_original_managed_acceptance(ordinary, monkeypatch):  # noqa: F811
    import os
    store, runtime, contexts, request, capture, _fake, _workspace = ordinary
    status, session = request("/api/chat/sessions", {
        "context_kind": "project", "project_ref": contexts.available()[0]["project_ref"]})
    assert status == 201
    sid = session["session_id"]
    thread = store.load_session(sid)["upstream_thread_id"]
    body = {"message": "Continue the original request 原文", "client_turn_id": "original-managed-input"}
    messages_path = store.sessions_root / sid / "messages.jsonl"
    messages_path.touch(exist_ok=True)
    hardlink = messages_path.with_name(f"{messages_path.name}.hardlink")

    with closing(runtime):
        os.link(messages_path, hardlink)
        try:
            status, failed = request(f"/api/chat/sessions/{sid}/turns", body)
            assert status == 503 and failed["error_code"] == "chat_turn_acceptance_unavailable"
        finally:
            if hardlink.exists():
                hardlink.unlink()
        prepared = store.turn_for_client(sid, body["client_turn_id"])
        message_id = prepared["_acceptance"]["message_id"]
        inputs = store.messages(sid)
        for _ in range(2):
            status, replay = request(f"/api/chat/sessions/{sid}/turns", {**body, "delivery": "queue"})
            assert status == 202 and not replay["created"] and replay["turn_id"] == prepared["turn_id"]
        assert store.messages(sid) == inputs
        assert store.events_after(sid, prepared["turn_id"], None) == []
        assert request(f"/api/chat/sessions/{sid}/turns", {**body, "message": "Changed", "delivery": "queue"})[0] == 400
        status, accepted = request(f"/api/chat/sessions/{sid}/turns", body)
        assert status == 202 and not accepted["created"] and accepted["turn_id"] == prepared["turn_id"]
        result = runtime.wait_for_turn(session_id=sid, turn_id=prepared["turn_id"], timeout_sec=10)
        assert result["status"] == "completed" and "_acceptance" not in result
        assert store.load_session(sid)["upstream_thread_id"] == thread
        assert store.load_session(sid)["goal_id"] is None
        inputs = [row for row in store.messages(sid) if row["role"] == "user"]
        assert len(inputs) == 1 and inputs[0]["message_id"] == message_id and inputs[0]["text"] == body["message"]
        calls = [json.loads(line) for line in capture.read_text().splitlines()]
        assert sum(row.get("method") == "turn/start" for row in calls) == 1


def test_bound_http_retry_repairs_interrupted_queue_input_and_enforces_revocation(ordinary):  # noqa: F811
    store, runtime, _contexts, request, capture, _fake, workspace = ordinary
    bindings, _args, binding, session, active = _bound_project(ordinary)
    sid = session["session_id"]
    original_thread = store.load_session(sid)["upstream_thread_id"]
    message = "Continue with the complete original input: 原文\nsecond line"

    # 1. Interrupted queued input (missing turn.queued on disk) repairs once on HTTP retry and completes cleanly.
    original, _ = runtime.enqueue_turn(session_id=sid, client_turn_id="original-input", message=message,
                                       work_dir=workspace, objective="", origin="web")
    store._event_path(sid, original["turn_id"]).unlink()
    original = store.turn_for_client(sid, "original-input")
    assert original["status"] == "queued"
    assert store.load_session(sid)["active_turn_id"] == active["turn_id"]
    body = {"message": message, "client_turn_id": "original-input", "delivery": "queue"}
    for _ in range(2):
        status, recovered = request(f"/api/chat/sessions/{sid}/turns", body)
        assert status == 202 and not recovered["created"]
        assert recovered["turn_id"] == original["turn_id"]
    assert [row for row in store.messages(sid) if row["turn_id"] == original["turn_id"] and row["role"] == "user"] == []
    assert sum(row["kind"] == "turn.queued" for row in store.events_after(sid, original["turn_id"], None)) == 1
    assert store.load_session(sid)["active_turn_id"] == active["turn_id"]
    runtime.interrupt_turn(session_id=sid, turn_id=active["turn_id"])
    assert runtime.wait_for_turn(session_id=sid, turn_id=original["turn_id"], timeout_sec=10)["status"] == "completed"
    inputs = [row for row in store.messages(sid) if row["turn_id"] == original["turn_id"] and row["role"] == "user"]
    assert len(inputs) == 1 and inputs[0]["text"] == message and inputs[0]["origin"] == "web"
    assert store.load_session(sid)["upstream_thread_id"] == original_thread
    assert store.load_session(sid)["goal_id"] is None
    calls = [json.loads(line) for line in capture.read_text().splitlines()]
    assert sum(row.get("method") == "turn/start" for row in calls) == 2
    status, replay = request(f"/api/chat/sessions/{sid}/turns", body)
    assert status == 202 and not replay["created"] and replay["turn_id"] == original["turn_id"]
    assert [row for row in store.messages(sid) if row["turn_id"] == original["turn_id"] and row["role"] == "user"] == inputs

    # 2. Interrupted queued input cannot bypass a subsequently revoked binding.
    running2, _ = runtime.enqueue_turn(session_id=sid, client_turn_id="hold-for-revoke",
                                       message="wait for interrupt", work_dir=workspace, objective="", origin="lark")
    _wait_for_native_turn(store, sid, running2["turn_id"])
    revoked_turn, _ = runtime.enqueue_turn(session_id=sid, client_turn_id="revoked-input", message="Original queued request",
                                           work_dir=workspace, objective="", origin="web")
    store._event_path(sid, revoked_turn["turn_id"]).unlink()
    revoked_turn = store.turn_for_client(sid, "revoked-input")
    bindings.disconnect(binding["binding_id"], expected_revision=bindings.read()["revision"])
    before = store.messages(sid)
    status, _ = request(f"/api/chat/sessions/{sid}/turns", {
        "message": "Original queued request", "client_turn_id": "revoked-input", "delivery": "queue"})
    assert status == 400
    assert store.messages(sid) == before
    assert store.load_turn(sid, revoked_turn["turn_id"])["status"] == "interrupted"
    assert not store.load_turn(sid, revoked_turn["turn_id"]).get("upstream_turn_id")


def test_bound_session_identity_is_checked_before_input_or_runtime_resolution(ordinary, monkeypatch):  # noqa: F811
    from loopx.capabilities.native_chat.external_conversations import ChatExternalConversations

    store, runtime, contexts, request, capture, _, workspace = ordinary
    observation = {"transport_ref": "notes-app", "provider_ref": "c" * 24,
                   "operator_ref": "d" * 24, "verified": True}
    bindings = ChatConversationBindings(root=store.root, project_contexts=contexts,
                                        observe=lambda _: observation)
    contexts.conversation_bindings = bindings
    ChatExternalConversations(runtime)
    binding = bindings.configure(transport_ref="notes-app",
        project_ref=contexts.available()[0]["project_ref"], executor_endpoint_id="codex")
    session, _ = runtime.open_session(goal_id=None, agent_id="codex", work_dir=workspace,
        objective="", mode="resume_latest", conversation_binding_id=binding["binding_id"],
        source_context={"source_ref": "a" * 24, "sender_ref": observation["operator_ref"],
                        "private_human_message": True})
    # The canonical store accepts an executor endpoint separately from its
    # agent id. A retained Session must still match the current binding.
    changed = store.create_session(goal_id=None, agent_id="codex",
        executor_endpoint_id="kiro-cli", adapter_kind="codex_app_server",
        upstream_thread_id="retained-thread", channel_id=session["channel_id"],
        project_context=session["project_context"])
    sid = changed["session_id"]
    with pytest.raises(ValueError, match="canonical bound Session identity"):
        bindings.local_sessions(binding["binding_id"])
    before_messages = store.messages(sid)
    before_requests = capture.read_text() if capture.exists() else ""
    resume = runtime.resume_session_queue
    dispatches = []
    monkeypatch.setattr(runtime, "resume_session_queue", lambda **args: dispatches.append(args))
    status, _ = request(f"/api/chat/sessions/{sid}/turns",
                        {"message": "Continue here", "client_turn_id": "wrong-recipient"})
    assert status == 400
    with pytest.raises(ValueError, match="canonical bound Session identity"):
        contexts.session_context(changed)
    assert store.turn_for_client(sid, "wrong-recipient") is None
    assert dispatches == []
    assert store.messages(sid) == before_messages
    assert (capture.read_text() if capture.exists() else "") == before_requests
    # Select the original valid recipient to recover through the same shipped
    # HTTP path. No replacement conversation or Goal registration is needed.
    monkeypatch.setattr(runtime, "resume_session_queue", resume)
    original = session["session_id"]
    body = {"message": "Continue here", "client_turn_id": "original-recipient"}
    status, accepted = request(f"/api/chat/sessions/{original}/turns", body)
    assert status == 202 and accepted["created"] is True
    assert runtime.wait_for_turn(session_id=original,
        turn_id=accepted["turn_id"], timeout_sec=10)["status"] == "completed"
    status, replay = request(f"/api/chat/sessions/{original}/turns", body)
    assert status == 202 and replay["created"] is False and replay["turn_id"] == accepted["turn_id"]
    assert store.load_session(original)["goal_id"] is None


def test_http_revoked_stop_recovery_survives_refresh_and_reopen_without_restoring_grant(ordinary, monkeypatch):  # noqa: F811
    replacement = True
    import http.client
    import threading
    from types import SimpleNamespace
    from loopx.chat.server import ChatHTTPServer, ChatRequestHandler
    import loopx.chat.lark_api as api

    store, runtime, contexts, _, _, _, workspace = ordinary
    bindings, args, binding, session, turn = _bound_project(ordinary)
    # Same-grant reconfig and stale-revision disconnect keep the running turn undisturbed.
    assert bindings.configure(**args)["binding_id"] == binding["binding_id"]
    assert store.load_turn(session["session_id"], turn["turn_id"])["status"] == "running"
    with pytest.raises(ValueError, match="revision"):
        bindings.disconnect(binding["binding_id"], expected_revision=0)
    assert store.load_turn(session["session_id"], turn["turn_id"])["status"] == "running"
    peer, _ = runtime.open_session(goal_id=None, agent_id="codex", work_dir=workspace,
        objective="", mode="new", project_ref=args["project_ref"])
    peer_turn, _ = runtime.enqueue_turn(session_id=peer["session_id"], client_turn_id="peer",
        message="wait for interrupt", work_dir=workspace, objective="", origin="web")
    _wait_for_native_turn(store, peer["session_id"], peer_turn["turn_id"])
    monkeypatch.setattr(api, "build_lark_goal_topic_runtime_snapshot", lambda **_: {"goals": []})
    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.chat_store, server.runtime_controller, server.verbose = store, runtime, False
    server.registry_path, server.runtime_root_override = runtime.registry_path, store.root.parent
    server.lark_private_conversations = SimpleNamespace(health=lambda: {}, close=lambda: None)
    server.lark_goal_topic_runtime = SimpleNamespace(refresh=lambda: None, health_snapshot=lambda: {}, close=lambda: None)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    def request(method="GET", body=None):
        connection = http.client.HTTPConnection(*server.server_address, timeout=15)
        with closing(connection):
            connection.request(method, "/api/chat/lark/private-conversations",
                None if body is None else json.dumps(body), {"Content-Type": "application/json"})
            response = connection.getresponse()
            return response.status, json.loads(response.read())
    interrupt = runtime.interrupt_turn
    def unavailable(**kwargs):
        raise RuntimeError("private transport detail")
    monkeypatch.setattr(runtime, "interrupt_turn", unavailable)
    revision = bindings.read()["revision"]
    body = {"binding_id": binding["binding_id"], "revision": revision}
    connect = {"app_ref": "notes-app", "project_ref": args["project_ref"],
        "executor_endpoint_id": "codex", "project_grant": "workspace_write"}
    try:
        contexts.workspace_grant = "workspace_write"
        status, error = request("POST" if replacement else "DELETE", connect if replacement else body)
        assert status == 400 and "not confirmed" in error["error"]
        assert "private transport detail" not in json.dumps(error)
        for _ in range(2):
            status, refreshed = request()
            assert status == 200
            assert refreshed["stop_recoveries"] == [{"binding_id": binding["binding_id"],
                "project_ref": args["project_ref"], "project_title": "notes", "pending_count": 1}]
            assert not any(row["binding_id"] == binding["binding_id"] for row in refreshed["connections"])
            assert all(marker not in json.dumps(refreshed) for marker in
                ["operator_ref", "provider_ref", "workspace_path", "private transport detail", "wait for interrupt"])
        reopened = ChatConversationBindings(root=store.root, project_contexts=contexts, observe=bindings._observe_owner)
        reopened.controller = runtime
        assert reopened.stop_recoveries(reopened.read())[0]["binding_id"] == binding["binding_id"]
        assert request("DELETE", body)[0] == 400  # stale revision cannot mutate
        if replacement:
            status, repeated = request("POST", connect)
            assert status == 200 and repeated["stop_recoveries"] == refreshed["stop_recoveries"]
            assert repeated["connections"][0]["binding_id"] != binding["binding_id"]
        with pytest.raises(ValueError, match="no longer authorized"):
            runtime.enqueue_turn(session_id=session["session_id"], client_turn_id="revoked",
                message="must not run", work_dir=workspace, objective="", origin="lark")
        assert store.load_turn(session["session_id"], turn["turn_id"])["status"] == "running"
        frozen_grants = bindings.read()["bindings"]
        monkeypatch.setattr(runtime, "interrupt_turn", interrupt)
        status, recovered = request("DELETE", {**body, "revision": request()[1]["revision"]})
        assert status == 200 and recovered["stop_recoveries"] == []
        assert runtime.wait_for_turn(session_id=session["session_id"], turn_id=turn["turn_id"], timeout_sec=10)["status"] == "interrupted"
        assert store.load_turn(peer["session_id"], peer_turn["turn_id"])["status"] == "running"
        assert bindings.read()["bindings"] == frozen_grants
    finally:
        monkeypatch.setattr(runtime, "interrupt_turn", interrupt)
        runtime.interrupt_turn(session_id=peer["session_id"], turn_id=peer_turn["turn_id"])
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_revocation_in_attached_host_drops_only_its_work_and_reports_unavailable_active_stop(ordinary):  # noqa: F811
    external_active = True
    store, runtime, _, _, _, _, _ = ordinary
    bindings, _, binding, managed, managed_turn = _bound_project(ordinary)
    attached = store.create_session(goal_id="example-goal", agent_id="codex",
        adapter_kind="attached_host", upstream_thread_id="existing-host", session_mode="attached_host",
        host_surface="codex-app")
    sid = attached["session_id"]
    target = {"context": {"binding_id": binding["binding_id"]}, "target": {"session_id": sid}}
    # Canonical store state represents a Turn already claimed by its host;
    # this tests revocation/control IO, not broker admission or live host stop.
    active, _ = store.create_queued_turn(sid, client_turn_id="claimed", message="host work",
        origin="external" if external_active else "web", external_agent_target=target if external_active else None)
    assert store.claim_next_queued_turn(sid, host_claim_id="host-claim")["turn_id"] == active["turn_id"]
    pending, _ = store.create_queued_turn(sid, client_turn_id="external-pending",
        message="pending external work", origin="external", external_agent_target=target)
    local, _ = store.create_queued_turn(sid, client_turn_id="local-pending", message="local work", origin="web")
    if external_active:
        with pytest.raises(OSError, match="stop.*not confirmed"):
            bindings.disconnect(binding["binding_id"], expected_revision=bindings.read()["revision"])
    else:
        bindings.disconnect(binding["binding_id"], expected_revision=bindings.read()["revision"])
    assert not bindings.read()["bindings"]
    assert store.load_turn(sid, active["turn_id"])["status"] == "running"
    assert store.load_turn(sid, pending["turn_id"])["status"] == "interrupted"
    assert store.load_turn(sid, local["turn_id"])["status"] == "queued"
    recoveries = bindings.stop_recoveries(bindings.read())
    assert [row["binding_id"] for row in recoveries] == ([binding["binding_id"]] if external_active else [])
    assert runtime.wait_for_turn(session_id=managed["session_id"], turn_id=managed_turn["turn_id"], timeout_sec=10)["status"] == "interrupted"


def test_explicit_project_write_reaches_native_host_and_resume_without_goal_and_revokes_old_session(ordinary):  # noqa: F811
    from loopx.chat.runtime import ChatRuntimeController
    from loopx.chat.store import ChatSessionStore

    store, runtime, contexts, _, capture, fake, workspace = ordinary
    observations = {profile: {"transport_ref": profile, "provider_ref": provider * 24,
        "operator_ref": operator * 24, "verified": True}
        for profile, provider, operator in [("notes-app", "c", "d"), ("other-app", "e", "f")]}
    bindings = ChatConversationBindings(root=store.root, project_contexts=contexts, observe=lambda p: observations[p])
    contexts.conversation_bindings = bindings
    ref = contexts.available()[0]["project_ref"]
    def configure(profile, grant="workspace_read"):
        return bindings.configure(transport_ref=profile, project_ref=ref, executor_endpoint_id="codex", project_grant=grant)
    def open_bound(controller, row):
        return controller.open_session(goal_id=None, agent_id="codex", work_dir=workspace, objective="untrusted",
            mode="resume_latest", conversation_binding_id=row["binding_id"], source_context={
                "source_ref": "a" * 24, "sender_ref": row["operator_ref"], "private_human_message": True})[0]
    read = configure("notes-app")
    old = open_bound(runtime, read)
    other = open_bound(runtime, configure("other-app"))
    contexts.workspace_grant = "workspace_write"
    write = configure("notes-app", "workspace_write")
    assert write["binding_id"] != read["binding_id"]
    assert configure("notes-app", "workspace_write")["binding_id"] == write["binding_id"]
    with pytest.raises(ValueError, match="no longer authorized"):
        runtime.enqueue_turn(session_id=old["session_id"], client_turn_id="stale", message="edit",
            work_dir=workspace, objective="ignored", origin="lark")
    one = open_bound(runtime, write)
    assert one["session_id"] != old["session_id"] and one["goal_id"] is None
    assert one["project_context"]["grant"] == "workspace_write"
    adapter = runtime.adapters[one["session_id"]]
    assert not adapter.session.execution_mode and adapter.session.runtime_profile == "restricted"
    assert adapter.session.sandbox == "workspace-write"
    turn, _ = runtime.enqueue_turn(session_id=one["session_id"], client_turn_id="edit", message="整理笔记：更新明确指定的文件",
        work_dir=workspace, objective="ignored", origin="lark")
    assert runtime.wait_for_turn(session_id=one["session_id"], turn_id=turn["turn_id"], timeout_sec=10)["status"] == "completed"
    original = one["upstream_thread_id"]
    runtime.close()
    restarted = ChatRuntimeController(store=ChatSessionStore(store.root.parent), codex_bin=str(fake),
        project_contexts=contexts, registry_path=workspace / "no-registry.json")
    with closing(restarted):
        resumed = open_bound(restarted, write)
        assert resumed["session_id"] == one["session_id"] and resumed["upstream_thread_id"] == original
        requests = [json.loads(line) for line in capture.read_text().splitlines()]
        starts = [r["params"] for r in requests if r.get("method") == "thread/start"]
        assert [r["sandbox"] for r in starts] == ["read-only", "read-only", "workspace-write"]
        resumes = [r["params"] for r in requests if r.get("method") == "thread/resume"]
        assert resumes[-1]["sandbox"] == "workspace-write" and resumes[-1]["threadId"] == original
        prompts = [r["params"]["input"][0]["text"] for r in requests if r.get("method") == "turn/start"]
        assert "project assistant" in prompts[-1] and "Do not edit files" not in prompts[-1]
        assert "AGENTS.md" in prompts[-1] and "hidden Goal" in prompts[-1]
        assert other["project_context"]["grant"] == "workspace_read"
        downgraded = configure("notes-app")
        assert downgraded["binding_id"] != write["binding_id"]
        with pytest.raises(ValueError, match="no longer authorized"):
            open_bound(restarted, write)
        assert open_bound(restarted, downgraded)["session_id"] != one["session_id"]
        assert store.turn_for_client(old["session_id"], "stale") is None
        assert not (workspace / "ACTIVE_GOAL_STATE.md").exists()


def test_two_bound_audiences_continue_independently_and_use_core_queue_and_stop(ordinary):  # noqa: F811
    store, runtime, contexts, _, _, _, workspace = ordinary
    observations = {
        "notes-app": {"transport_ref": "notes-app", "provider_ref": "c" * 24,
                      "operator_ref": "d" * 24, "verified": True},
        "other-app": {"transport_ref": "other-app", "provider_ref": "e" * 24,
                      "operator_ref": "f" * 24, "verified": True},
    }
    bindings = ChatConversationBindings(root=store.root, project_contexts=contexts,
                                        observe=lambda profile: observations[profile])
    contexts.conversation_bindings = bindings
    ref = contexts.available()[0]["project_ref"]
    first = bindings.configure(transport_ref="notes-app", project_ref=ref, executor_endpoint_id="codex")
    second = bindings.configure(transport_ref="other-app", project_ref=ref, executor_endpoint_id="codex")
    assert bindings.configure(transport_ref="notes-app", project_ref=ref,
                              executor_endpoint_id="codex")["binding_id"] == first["binding_id"]

    def open_bound(row):
        return runtime.open_session(goal_id=None, agent_id="codex", work_dir=workspace, objective="ignored",
            mode="resume_latest", conversation_binding_id=row["binding_id"], source_context={
                "source_ref": "a" * 24, "sender_ref": row["operator_ref"], "private_human_message": True})[0]

    with closing(runtime):
        one, two = open_bound(first), open_bound(second)
        assert one["session_id"] != two["session_id"] and one["channel_id"] != two["channel_id"]
        assert one["goal_id"] is None and two["goal_id"] is None
        assert open_bound(first)["session_id"] == one["session_id"]
        blocked, _ = runtime.enqueue_turn(session_id=one["session_id"], client_turn_id="slow", message="wait for interrupt",
            work_dir=workspace, objective="ignored", origin="lark")
        deadline = time.monotonic() + 10
        while store.load_session(one["session_id"])["active_turn_id"] != blocked["turn_id"]:
            assert time.monotonic() < deadline
            time.sleep(.01)
        started = time.monotonic()
        queued, created = runtime.enqueue_turn(session_id=one["session_id"], client_turn_id="later", message="follow-up",
            work_dir=workspace, objective="ignored", origin="lark")
        assert created and time.monotonic() - started < 3
        assert store.load_turn(one["session_id"], queued["turn_id"])["status"] == "queued"
        assert store.turn_for_client(one["session_id"], "later")["turn_id"] == queued["turn_id"]
        assert runtime.enqueue_turn(session_id=one["session_id"], client_turn_id="later", message="follow-up",
            work_dir=workspace, objective="ignored", origin="lark")[1] is False
        independent, _ = runtime.enqueue_turn(session_id=two["session_id"], client_turn_id="independent", message="other audience",
            work_dir=workspace, objective="ignored", origin="lark")
        assert runtime.wait_for_turn(session_id=two["session_id"], turn_id=independent["turn_id"], timeout_sec=10)["status"] == "completed"
        assert store.load_turn(one["session_id"], blocked["turn_id"])["status"] not in {"completed", "interrupted"}
        runtime.interrupt_turn(session_id=one["session_id"], turn_id=blocked["turn_id"])
        assert runtime.wait_for_turn(session_id=one["session_id"], turn_id=queued["turn_id"], timeout_sec=10)["status"] == "completed"
        assert store.load_turn(one["session_id"], blocked["turn_id"])["status"] == "interrupted"
        assert "other audience" not in str(store.messages(one["session_id"]))
        assert "follow-up" not in str(store.messages(two["session_id"]))
        with pytest.raises(ValueError, match="source"):
            runtime.submit_turn(session_id=one["session_id"], client_turn_id="web", message="wrong source",
                                work_dir=workspace, objective="ignored")
        bindings.disconnect(first["binding_id"], expected_revision=bindings.read()["revision"])
        with pytest.raises(ValueError, match="no longer authorized"):
            runtime.enqueue_turn(session_id=one["session_id"], client_turn_id="revoked", message="old grant",
                                 work_dir=workspace, objective="ignored", origin="lark")
        assert store.turn_for_client(one["session_id"], "revoked") is None


def test_read_only_bound_project_rejects_write_scoped_executor_before_session_creation(
    ordinary, monkeypatch  # noqa: F811
):
    store, runtime, contexts, _, _, _, workspace = ordinary
    observations = {
        "notes-app": {
            "transport_ref": "notes-app",
            "provider_ref": "c" * 24,
            "operator_ref": "d" * 24,
            "verified": True,
        }
    }
    bindings = ChatConversationBindings(
        root=store.root, project_contexts=contexts, observe=lambda profile: observations[profile]
    )
    contexts.conversation_bindings = bindings
    project_ref = contexts.available()[0]["project_ref"]
    binding = bindings.configure(
        transport_ref="notes-app",
        project_ref=project_ref,
        executor_endpoint_id="kiro-cli",
        project_grant="workspace_read",
    )
    monkeypatch.setattr(
        "loopx.chat.endpoint_catalog.shutil.which",
        lambda executable: executable if executable == "kiro-cli" else None,
    )
    starts = []

    class FakeWriteScopedAdapter:
        upstream_thread_id = "must-not-be-started"

        def close_session(self):
            pass

    start_adapter = runtime._start_adapter
    runtime._start_adapter = lambda **kwargs: starts.append(kwargs) or FakeWriteScopedAdapter()
    source_context = {
        "source_ref": "a" * 24,
        "sender_ref": binding["operator_ref"],
        "private_human_message": True,
    }

    with pytest.raises(ValueError, match="read-only"):
        runtime.open_session(
            goal_id=None,
            agent_id="kiro-cli",
            work_dir=workspace,
            objective="untrusted",
            mode="resume_latest",
            conversation_binding_id=binding["binding_id"],
            source_context=source_context,
        )

    assert starts == []
    assert store.latest_session(
        goal_id=None, agent_id="kiro-cli", channel_id=f"project.{project_ref}"
    ) is None

    # Selecting an actually read-only executor still lets the bound conversation
    # start, complete a request, and replay its idempotency key.
    read_only_binding = bindings.configure(
        transport_ref="notes-app",
        project_ref=project_ref,
        executor_endpoint_id="codex",
        project_grant="workspace_read",
    )
    monkeypatch.setattr(
        "loopx.chat.endpoint_catalog.shutil.which",
        lambda executable: executable
        if executable in {"kiro-cli", runtime.codex_bin}
        else None,
    )
    runtime._start_adapter = start_adapter
    session, resumed = runtime.open_session(
        goal_id=None,
        agent_id="codex",
        work_dir=workspace,
        objective="untrusted",
        mode="resume_latest",
        conversation_binding_id=read_only_binding["binding_id"],
        source_context=source_context,
    )
    assert not resumed
    turn, created = runtime.enqueue_turn(
        session_id=session["session_id"],
        client_turn_id="read-only-bound-project-turn",
        message="summarize the workspace",
        work_dir=workspace,
        objective="untrusted",
        origin="lark",
    )
    assert created
    assert runtime.wait_for_turn(
        session_id=session["session_id"], turn_id=turn["turn_id"], timeout_sec=10
    )["status"] == "completed"
    replay, replayed = runtime.enqueue_turn(
        session_id=session["session_id"],
        client_turn_id="read-only-bound-project-turn",
        message="summarize the workspace",
        work_dir=workspace,
        objective="untrusted",
        origin="lark",
    )
    assert not replayed and replay["turn_id"] == turn["turn_id"]


def test_external_transport_preserves_native_request_identity_and_session(ordinary, monkeypatch):  # noqa: F811
    from loopx.chat.runtime import ChatRuntimeController
    from loopx.chat.store import ChatSessionStore
    from loopx.capabilities.native_chat.external_conversations import ChatExternalConversations
    store, runtime, contexts, _, capture, fake, workspace = ordinary
    observation = {"transport_ref": "external-owner", "provider_ref": "c" * 24,
                   "operator_ref": "d" * 24, "verified": True}
    bindings = ChatConversationBindings(root=store.root, project_contexts=contexts,
                                        observe=lambda _: observation)
    contexts.conversation_bindings = bindings
    binding = bindings.configure(transport_ref="external-owner", project_ref=contexts.available()[0]["project_ref"],
                                 executor_endpoint_id="codex")
    core = ChatExternalConversations(runtime)
    args = {"binding_id": binding["binding_id"], "source": {"source_ref": "a" * 24,
            "sender_ref": observation["operator_ref"], "private_human_message": True},
            "request_ref": "e" * 24, "message": "Explain the current project", "origin": "external"}
    enqueue = runtime.enqueue_turn
    def crash_after_enqueue(**kwargs):
        enqueue(**kwargs)
        raise OSError("crash before request journal settles")
    monkeypatch.setattr(runtime, "enqueue_turn", crash_after_enqueue)
    try:
        with pytest.raises(OSError, match="crash"):
            core.admit(**args)
        prepared = core.read_request(args["request_ref"])
        assert prepared["status"] == "prepared"
        original = store.turn_for_client(prepared["session_id"], "external-" + args["request_ref"])
        turn = runtime.wait_for_turn(session_id=prepared["session_id"], turn_id=original["turn_id"], timeout_sec=10)
        assert turn["status"] == "completed" and turn["origin"] == "external"
        upstream = store.load_session(prepared["session_id"])["upstream_thread_id"]
        runtime.close()
        runtime = ChatRuntimeController(store=ChatSessionStore(store.root.parent), codex_bin=str(fake),
                                       project_contexts=contexts, registry_path=runtime.registry_path)
        core = ChatExternalConversations(runtime)
        core.recover(request_ref=args["request_ref"])
        admitted = core.read_request(args["request_ref"])
        assert admitted["status"] == "accepted" and admitted["turn_id"] == original["turn_id"]
        assert store.load_session(admitted["session_id"])["upstream_thread_id"] == upstream
        assert core.admit(**args) == admitted
        with pytest.raises(ValueError, match="identity"):
            core.admit(**{**args, "origin": "lark"})
        with pytest.raises(ValueError, match="origin"):
            core.admit(**{**args, "request_ref": "f" * 24, "origin": "web"})
        with pytest.raises(ValueError, match="audience"):
            core.admit(**{**args, "request_ref": "f" * 24,
                "source": {**args["source"], "sender_ref": "b" * 24}})
        assert len(store.list_sessions()) == 1
        assert store.load_session(admitted["session_id"])["project_context"]["binding_id"] == binding["binding_id"]
        requests = [json.loads(line) for line in capture.read_text().splitlines()]
        assert len([row for row in requests if row.get("method") == "thread/start"]) == 1
        assert len([row for row in requests if row.get("method") == "turn/start"]) == 1
        assert not (workspace / "ACTIVE_GOAL_STATE.md").exists()
    finally:
        runtime.close()


def test_external_steward_reuses_machine_grant_and_original_delegation(steward, monkeypatch):  # noqa: F811
    from loopx.capabilities.manager_context import authority, deliver, pending
    from test_native_steward_runtime import apply_profile
    store, runtime, _, transport, binding, _, workspace = steward
    apply_profile(store.root.parent, "trusted_owner")
    runtime.registry_path.write_text(json.dumps({"runtime_root": str(store.root.parent), "goals": [
        {"id": "registered-work", "repo": str(workspace), "coordination": {"registered_agents": ["worker"]}}]}))
    monkeypatch.setattr(runtime, "resume_session_queue", lambda **_: None)
    args = {"binding_id": binding["binding_id"], "source": {"source_ref": "a" * 24,
            "sender_ref": binding["operator_ref"], "private_human_message": True},
            "request_ref": "e" * 24, "message": "Ask the registered worker to inspect the project", "origin": "external"}
    row = transport.core.admit(**args)
    assert row["status"] == "accepted"
    session = store.load_session(row["session_id"])
    turn = store.load_turn(row["session_id"], row["turn_id"])
    assert turn["origin"] == "external" and turn["status"] == "queued"
    assert session["manager_runtime_profile"] == "trusted_owner"
    assert session["manager_runtime_sandbox"] == "danger-full-access"
    target = {"goal_id": "registered-work", "agent_id": "worker"}
    assert authority(store.root.parent, runtime.registry_path, session, turn)["targets"] == [target]
    receipt = deliver(store.root.parent, runtime.registry_path, session=session, turn=turn, request=target)
    assert pending(store.root.parent, **target)["items"][0]["message"] == args["message"]
    assert deliver(store.root.parent, runtime.registry_path, session=session, turn=turn, request=target) == {**receipt, "replayed": True}
    assert transport.core.admit(**args)["turn_id"] == row["turn_id"]
    assert not authority(store.root.parent, runtime.registry_path, session, {**turn, "origin": "web"})["targets"]
    assert not authority(store.root.parent, runtime.registry_path, session, {**turn, "message": "changed"})["targets"]
    unbound = {**session, "steward_context": None}
    assert not authority(store.root.parent, runtime.registry_path, unbound, turn)["targets"]
    transport.bindings.disconnect(binding["binding_id"], expected_revision=transport.bindings.read()["revision"])
    with pytest.raises(ValueError, match="no longer authorized"):
        transport.core.admit(**{**args, "request_ref": "f" * 24})


@pytest.fixture
def private_lobby_tail(steward):  # noqa: F811
    import http.client
    import threading
    from loopx.chat.server import ChatHTTPServer, ChatRequestHandler

    store, runtime, provider, transport, binding, *_ = steward
    bindings = transport.bindings
    event = provider.event("steward-app", "lobby-tail", "Review the current chapter")
    transport.admit("steward-app", event)
    request = transport.core.read_request(identity_ref(binding["provider_ref"], event["message_id"]))
    sid = request["session_id"]
    assert runtime.wait_for_turn(session_id=sid, turn_id=request["turn_id"], timeout_sec=15)["status"] == "completed"
    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.chat_store, server.runtime_controller, server.verbose = store, runtime, False
    server.registry_path, server.runtime_root = runtime.registry_path, store.root.parent
    server.selected_goal_id = ""
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()

    def read(known=None, status=200, *, opening=None, message=None, target=False):
        headers = {"X-LoopX-If-Manager-Tail": known} if known else {}
        with closing(http.client.HTTPConnection(*server.server_address, timeout=15)) as connection:
            if target:
                connection.request("GET", "/api/chat/app-steward")
            elif message is not None:
                connection.request("POST", f"/api/chat/sessions/{sid}/turns", json.dumps({
                    "message": message, "client_turn_id": "local-steward-turn",
                }), headers)
            elif opening is None:
                connection.request("GET", f"/api/chat/sessions/{sid}?message_order=tail&message_limit=30", headers=headers)
            else:
                if opening:
                    headers["X-LoopX-Manager-Tail"] = "30"
                connection.request("POST", "/api/chat/sessions", json.dumps({"context_kind": "manager"}), headers)
            response = connection.getresponse()
            payload = json.loads(response.read())
            assert response.status == status, payload
            return payload

    try:
        yield store, bindings, binding["binding_id"], sid, read
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_private_lobby_without_transport_follows_local_grant(private_lobby_tail, steward, monkeypatch):  # noqa: F811
    from types import SimpleNamespace
    from unittest.mock import Mock
    from loopx.capabilities.native_chat.transports import install_conversation_transports

    store, bindings, binding_id, sid, read = private_lobby_tail
    _, runtime, *_ = steward
    bindings.select_app_steward(binding_id, expected_revision=bindings.read()["revision"])
    unavailable = Mock(side_effect=ValueError("no transport installed"))
    server = SimpleNamespace(chat_store=store, runtime_controller=runtime)
    install_conversation_transports(server, observe_default=unavailable, factories=())
    local = runtime.project_contexts.conversation_bindings
    monkeypatch.setattr(runtime, "manager_scope_resolver", local.steward_scope)
    assert read(target=True) == {"ok": True, "binding_id": binding_id, "session_id": sid}
    assert read(opening=True)["session_id"] == sid
    submitted = read(status=202, message="Continue the chapter")
    turn = runtime.wait_for_turn(session_id=sid, turn_id=submitted["turn_id"], timeout_sec=15)
    assert turn["status"] == "completed"
    assert read(opening=True)["history"]["messages"][-1]["text"] == turn["response"]["message"]

    local.disconnect(binding_id, expected_revision=local.read()["revision"])
    for rejected in (read(target=True, status=409), read(opening=True, status=409)):
        assert rejected["error_code"] == "wrong_manager_session"
        assert "session_id" not in rejected and "history" not in rejected
    assert len(store.list_sessions()) == 1
    unavailable.assert_not_called()


def test_offline_selected_steward_continues_and_syncs_once(private_lobby_tail, steward, monkeypatch):  # noqa: F811
    from unittest.mock import Mock
    from loopx.extensions.lark.private_conversations import LarkPrivateConversations

    store, bindings, binding_id, sid, read = private_lobby_tail
    _, runtime, provider, transport, _, capture, _ = steward
    original = store.load_session(sid)
    bindings.select_app_steward(binding_id, expected_revision=bindings.read()["revision"])
    transport.reconcile()
    before = list(provider.writes)
    message = "Summarize the same chapter offline"
    with monkeypatch.context() as offline:
        unavailable = Mock(side_effect=ValueError("provider offline"))
        offline.setattr(bindings, "observe", unavailable)
        assert read(opening=True)["session_id"] == sid
        submitted = read(status=202, message=message)
        turn = runtime.wait_for_turn(session_id=sid, turn_id=submitted["turn_id"], timeout_sec=15)
        assert turn["status"] == "completed", turn.get("error")
        answer = turn["response"]["message"]
        history = read(opening=True)["history"]["messages"]
        assert [entry["text"] for entry in history][-2:] == [message, answer]
        unavailable.assert_not_called()
        transport._web_projection_scan_at = 0
        transport.reconcile()
        assert unavailable.called
        assert provider.writes == before
    resumed = store.load_session(sid)
    for field in ("channel_id", "steward_context", "agent_id", "manager_runtime_profile",
                  "manager_runtime_sandbox", "upstream_thread_id"):
        assert resumed[field] == original[field]
    requests = capture.read_bytes()
    restarted = LarkPrivateConversations(controller=runtime, runtime_root=transport.runtime_root,
                                         runner=provider, cli_bin="lark-cli")
    with monkeypatch.context() as switched:
        switched.setitem(provider.profile_apps, "steward-app", "cli_replaced_app")
        restarted.reconcile()
        assert provider.writes == before
    for _ in range(3):
        restarted.reconcile()
    sent = provider.writes[len(before):]
    assert [profile for profile, _ in sent] == ["steward-app", "steward-app"]
    assert message in sent[0][1] and answer in sent[1][1]
    assert capture.read_bytes() == requests
    assert len(store.list_sessions()) == 1
    assert read(opening=True)["session_id"] == sid


def test_selected_steward_tail_follows_only_the_current_private_lobby(private_lobby_tail, monkeypatch):
    from loopx.capabilities.manager_context.chat_history import manager_tail_marker

    store, bindings, binding_id, sid, read = private_lobby_tail
    assert "manager_tail" not in read()
    bindings.select_app_steward(binding_id, expected_revision=bindings.read()["revision"])
    first = read()
    marker = first["manager_tail"]
    owner = store.load_session(sid)
    selection = dict(message_order="tail", message_limit=30, message_cursor=None, turn_id=None, report_message_id=None)
    for mismatch in ({"goal_id": "work"}, {"managed_agent_id": "member"}, {"status": "closed"},
                     {"steward_context": None}, {"steward_context": {**owner["steward_context"], "topic_ref": "topic"}}):
        assert manager_tail_marker(store, sid, {**owner, **mismatch}, selection, bindings=bindings) is None
    with monkeypatch.context() as patch:
        def unexpected(*args, **kwargs):
            pytest.fail("an idle pulse must not rediscover sessions, observe a provider or read history")
        patch.setattr(bindings, "observe", unexpected)
        patch.setattr(store, "iter_session_metadata", unexpected)
        patch.setattr(store, "session_snapshot", unexpected)
        assert read(marker) == {"ok": True, "session_id": sid, "unchanged_manager_tail": marker}
    store.append_message(sid, role="agent", text="Chapter reviewed")
    changed = read(marker)
    assert changed["manager_tail"] != marker
    assert changed["messages"][-1]["text"] == "Chapter reviewed"
    with monkeypatch.context() as patch:
        grant = bindings.read()
        for row in grant["bindings"]:
            if row["binding_id"] == binding_id:
                row["operator_ref"] = "f" * 24
        patch.setattr(bindings, "read", lambda: grant)
        assert "manager_tail" not in read()
    with monkeypatch.context() as patch:
        selected = bindings.app_steward_session()
        patch.setattr(bindings, "app_steward_session", lambda: {**selected, "session_id": "other"})
        assert "manager_tail" not in read()
    bindings.disconnect(binding_id, expected_revision=bindings.read()["revision"])
    revoked = read(changed["manager_tail"], status=409)
    assert "messages" not in revoked and "manager_tail" not in revoked and "unchanged_manager_tail" not in revoked
    assert "manager_tail" not in read()



@pytest.mark.parametrize(("action", "conditional"), [
    ("deselect", True), ("disconnect", True), ("reselect", True), ("deselect", False),
    ("wrong-channel", True), ("append", True),
])
def test_private_steward_tail_rechecks_binding_after_projection(private_lobby_tail, monkeypatch, action, conditional):
    from unittest.mock import Mock
    from loopx.chat import server as chat_server

    store, bindings, binding_id, sid, read = private_lobby_tail
    bindings.select_app_steward(binding_id, expected_revision=bindings.read()["revision"])
    marker = read()["manager_tail"]
    store.append_message(sid, role="agent", text="Before projection")
    project = chat_server.read_chat_history_selection
    resolve = Mock(wraps=bindings.app_steward_session)
    calls = []

    def delayed(*args, **kwargs):
        calls.append(True)
        if action == "disconnect":
            bindings.disconnect(binding_id, expected_revision=bindings.read()["revision"])
        elif action in ("deselect", "reselect"):
            bindings.select_app_steward(None, expected_revision=bindings.read()["revision"])
            if action == "reselect":
                bindings.select_app_steward(binding_id, expected_revision=bindings.read()["revision"])
        store.append_message(sid, role="agent", text="During projection")
        page = project(*args, **kwargs)
        if action == "wrong-channel":
            page["session"]["channel_id"] = "other"
        return page

    with monkeypatch.context() as patch:
        patch.setattr(chat_server, "read_chat_history_selection", delayed)
        patch.setattr(bindings, "app_steward_session", resolve)
        denied = conditional and action != "append"
        page = read(marker if conditional else None, status=409 if denied else 200)
    assert len(calls) == resolve.call_count == 1
    if denied:
        assert "messages" not in page and "During projection" not in json.dumps(page)
    else:
        assert page["messages"][-1]["text"] == "During projection"
    if action == "append":
        assert read(page["manager_tail"])["messages"][-1]["text"] == "During projection"
    else:
        assert "manager_tail" not in page and "unchanged_manager_tail" not in page


def test_private_steward_open_can_include_one_verified_tail(private_lobby_tail, monkeypatch):
    from unittest.mock import Mock

    store, bindings, binding_id, sid, read = private_lobby_tail
    bindings.select_app_steward(binding_id, expected_revision=bindings.read()["revision"])
    for i in range(32):
        store.append_message(sid, role="agent", text=f"Chapter {i}")
    provider = Mock(wraps=bindings.observe)
    monkeypatch.setattr(bindings, "observe", provider)
    opened = read(opening=True)
    assert opened["session_id"] == sid and opened["resumed"] is True
    page = opened["history"]
    assert [m["text"] for m in page["messages"]] == [f"Chapter {i}" for i in range(2, 32)]
    assert read(page["manager_tail"])["unchanged_manager_tail"] == page["manager_tail"]
    assert page == read()
    assert "history" not in read(opening=False)
    provider.side_effect = ValueError("provider offline")
    assert read(opening=True)["history"] == page
    provider.assert_not_called()
    with pytest.raises(ValueError, match="provider offline"):
        bindings.local_sessions(binding_id)


@pytest.mark.parametrize("action", ["disconnect", "reselect", "wrong-channel"])
def test_bound_open_drops_the_entire_page_if_authority_changes(private_lobby_tail, monkeypatch, action):
    from loopx.chat import server as chat_server

    store, bindings, binding_id, sid, read = private_lobby_tail
    bindings.select_app_steward(binding_id, expected_revision=bindings.read()["revision"])
    project = chat_server.read_chat_history_selection

    def change(*args, **kwargs):
        if action == "disconnect":
            bindings.disconnect(binding_id, expected_revision=bindings.read()["revision"])
        elif action == "reselect":
            bindings.select_app_steward(None, expected_revision=bindings.read()["revision"])
            bindings.select_app_steward(binding_id, expected_revision=bindings.read()["revision"])
        store.append_message(sid, role="agent", text="After revocation")
        page = project(*args, **kwargs)
        if action == "wrong-channel":
            page["session"]["channel_id"] = "different"
        return page

    monkeypatch.setattr(chat_server, "read_chat_history_selection", change)
    rejected = read(opening=True, status=409)
    assert "history" not in rejected and "After revocation" not in json.dumps(rejected)


@pytest.mark.parametrize("stop", [False, True])
def test_trusted_steward_resumes_only_settled_work_on_original_queue(steward, stop):  # noqa: F811
    from datetime import datetime, timedelta, timezone
    from pathlib import Path
    from test_chat_manager_context import _apply_manager_runtime_profile
    from test_native_steward_private import finish

    store, runtime, provider, transport, binding, capture, workspace = steward
    _apply_manager_runtime_profile(runtime.coordination_runtime_root, "trusted_owner")
    work = {"remaining": "Read back the update", "dependency": "Source was unavailable", "effects_settled": True}
    partial = 'Pending readback.\n<loopx-review-json>' + json.dumps({
        "message": "", "unfinished_work": work}) + '</loopx-review-json>'
    fake = Path(runtime.codex_bin)
    inventory = workspace / "inventory.json"
    code = fake.read_text()
    start = code.index("        response = 'Visible runtime response.")
    end = code.index('        print(json.dumps({"method": "item/agentMessage/delta"', start)
    code = code[:start] + f'''        response = {partial!r} if turn_count == 1 else "Readback complete."
''' + code[end:]
    fake.write_text(_with_result_inventory(code, inventory))
    event = provider.event("steward-app", "recover-once", "Verify the update")
    transport.admit("steward-app", event)
    ref = identity_ref(binding["provider_ref"], event["message_id"])
    original = transport.core.read_request(ref)
    sid = original["session_id"]
    ended = finish(runtime, original)
    assert ended["response"]["unfinished_work"] == work
    transport.reconcile()
    store.update_turn(sid, original["turn_id"], completed_at=(datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat())
    native = ended["upstream_turn_id"]
    inventory.write_text(json.dumps({"thread/turns/list": [{"id": native, "status": "completed"}],
        "thread/items/list": [{"turnId": native, "item": {"id": "user", "type": "userMessage"}},
            {"turnId": native, "item": {"id": "done", "type": "commandExecution", "status": "completed"}},
            {"turnId": native, "item": {"id": "answer", "type": "agentMessage", "phase": "final_answer", "text": partial}}]}))
    path = transport.root / f"{ref}.json"
    if stop:
        transport.admit("steward-app", provider.event("steward-app", "later-stop", "/stop"))
        transport.reconcile_request(path)
        assert not transport.core.read_request(ref).get("context_recovery")
        return
    transport.reconcile_request(path)
    recovered = transport.core.read_request(ref)
    assert recovered["session_id"] == sid and recovered["turn_id"] != original["turn_id"]
    assert recovered["context_recovery"]["work_attempt"] == 1
    assert finish(runtime, recovered)["status"] == "completed"
    transport.reconcile_request(path)
    assert not transport.core.context_recovery_candidate(ref)
    calls = [json.loads(line) for line in capture.read_text().splitlines()]
    starts = [item for item in calls if item.get("method") == "turn/start"]
    assert len(starts) == 2 and "Do only the remaining authorized work" in json.dumps(starts[-1])
