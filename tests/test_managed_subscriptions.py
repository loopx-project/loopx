"""Managed account selection through HTTP, local store and the native process boundary."""
import http.client
import json
import threading
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest

from loopx.capabilities.native_chat import codex_auth, managed_subscription as pins
from loopx.chat.agent import CodexChatAgentError
from loopx.chat.store import public_chat_turn
from loopx.chat.server import ChatHTTPServer, ChatRequestHandler
from test_native_steward_turn_host import managed_fixture, finish, steward  # noqa: F401

pytestmark = pytest.mark.usefixtures("shared_module_sqlite_runtime")


def test_subscription_reference_is_an_exact_lowercase_bare_digest():
    reference = "10abcdef" * 8
    pin = {"slot": "approved", "account_ref": reference}
    assert pins.binding(pin) == pin
    for invalid in (reference.upper(), reference[:-1], reference + "0",
                    reference + "\n", "sha256:" + reference, None):
        with pytest.raises(ValueError, match="Invalid managed subscription binding"):
            pins.binding({**pin, "account_ref": invalid})


def test_start_observation_never_guesses_from_a_preference_or_epoch():
    saved = {"slot": "preferred", "account_ref": "a" * 64}
    for attrs in ({}, {"effective_slot": "openai-api"}, {"effective_slot": "bad/label"},
                  {"effective_slot": "alternate", "account_ref": "b" * 64},
                  {"effective_slot": "alternate", "slot": "other"}):
        broker = SimpleNamespace(epoch=("alternate", "private"), **{**saved, **attrs})
        process = SimpleNamespace(_host_model_auth=broker, current_turn_id="current")
        assert pins.started_slot(process, saved, "current") == {}

    broker = SimpleNamespace(**saved, effective_slot="alternate")
    process = SimpleNamespace(_host_model_auth=broker, current_turn_id="current")
    assert pins.started_slot(process, saved, "other") == {}
    assert pins.started_slot(process, saved, "current") == {"_managed_subscription_slot": "alternate"}


def _subscription_host(controller, capture, monkeypatch, selection):
    fake = Path(controller.codex_bin)
    source = fake.read_text().replace('active_turn = None', 'signed = False\nactive_turn = None', 1)
    source = source.replace('    elif method in {"thread/start", "thread/resume"}:', '''    elif method == "config/read":
        assert 'cli_auth_credentials_store="ephemeral"' in sys.argv
        assert 'model_provider="openai"' in sys.argv
        result = {"config": {"cli_auth_credentials_store": "ephemeral", "model_provider": "openai"}, "layers": []}
    elif method == "account/read":
        result = {"account": {"type": "chatgpt"} if signed else None}
    elif method == "account/login/start":
        signed = request["params"] == {"type": "chatgptAuthTokens", "chatgptAccountId": "synthetic",
                                      "accessToken": "synthetic-proof"}
        result = {"type": "chatgptAuthTokens"}
    elif method == "model/list":
        result = {"data": [{"id": "example", "supportedReasoningEfforts": [{"reasoningEffort": "high"}]}]}
    elif method in {"thread/start", "thread/resume"}:
        assert signed and request["params"]["modelProvider"] == "openai"''')
    source = source.replace('result = {"thread": {"id": "durable-thread"}}',
        'result = {"thread": {"id": "durable-thread"}, "model": "example", "modelProvider": "openai", "reasoningEffort": "high"}')
    if selection != "host":
        configured = "other" if selection == "explicit" else "example"
        effort = "high" if selection == "config" else "low"
        source = source.replace('"model_provider": "openai"}, "layers": []',
            f'"model_provider": "openai", "model": "{configured}", "model_reasoning_effort": "{effort}"}}, "layers": []')
    missing = source.replace('"id": "example", "supportedReasoningEfforts"', '"id": "unavailable", "supportedReasoningEfforts"')
    assert missing != source
    fake.write_text(source)

    def methods(offset):
        return [json.loads(line)["method"] for line in capture.read_bytes()[offset:].splitlines()]

    monkeypatch.setattr(codex_auth, "recorded_provider", lambda *_: "openai")
    monkeypatch.setattr(codex_auth, "prepare_api_transport", lambda *_a, **_kw: pytest.fail("default transport"))
    reference = "a" * 64
    active = [reference]
    calls = []

    class Owner:
        def __init__(self, root):
            assert root == controller.coordination_runtime_root

        def conversation_subscriptions(self, *, codex_home):
            return ["approved"]

        def conversation_subscription(self, *, codex_home, slot, account_ref):
            calls.append((slot, account_ref))
            if slot != "approved" or not active[0]:
                raise RuntimeError("synthetic-private-detail")
            effective = "standby" if selection == "explicit" and account_ref else slot
            return SimpleNamespace(slot=slot, account_ref=active[0], epoch=(effective, "one"), effective_slot=effective,
                read=lambda: {"accessToken": "synthetic-proof", "chatgptAccountId": "synthetic"})

    monkeypatch.setattr(pins, "import_module", lambda _: SimpleNamespace(NativeAccounts=Owner))
    return fake, source, missing, methods, reference, active, calls


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_conditional_member_launch_across_controllers(steward, tmp_path, monkeypatch, provider):  # noqa: F811
    from concurrent.futures import ThreadPoolExecutor

    from loopx.chat.runtime import ChatRuntimeController
    from test_native_steward_managed_mode import original, storage

    store, runtime, _, _, binding, capture, _ = steward
    sid, managed = original(steward)
    storage(runtime, provider)
    preview = managed.prepare(binding["binding_id"], session_id=sid)
    actor = managed.prepare(binding["binding_id"], session_id=sid,
        expected_plan_id=preview["plan"]["plan_id"], execute=True)["actor"]
    args = {"goal_id": actor["goal_id"], "managed_agent_id": actor["agent_id"], "agent_id": "codex",
            "agent_model_id": "example", "mode": "new", "subscription_slot": "approved",
            "if_no_managed_session": {"goal_instance_id": actor["goal_instance_id"]}}

    def request(controller, body):
        handler = ChatRequestHandler.__new__(ChatRequestHandler)
        handler.server = SimpleNamespace(registry_path=runtime.registry_path, chat_store=store,
                                         selected_goal_id=actor["goal_id"], runtime_controller=controller)
        data = json.dumps(body).encode()
        handler.headers = {"Content-Length": str(len(data))}
        handler.rfile = BytesIO(data)
        replies = []
        handler._send_json = lambda payload, status=200: replies.append((status, payload))
        handler._create_session()
        return replies[0]

    prior = capture.stat().st_size
    # An intentionally unpinned handoff uses the same lock. Dropping a pin or
    # mixing the two request forms must fail before invoking the executor.
    unpinned = {k: v for k, v in args.items() if k not in ("subscription_slot", "agent_model_id")}
    condition = {**args["if_no_managed_session"], "subscription_slot": None}
    unpinned["if_no_managed_session"] = condition
    assert request(runtime, {**args, "if_no_managed_session": condition})[0] == 400
    # A conditional launch must never take the server's currently selected Goal.
    assert request(runtime, {k: v for k, v in unpinned.items() if k != "goal_id"})[0] == 400
    assert request(runtime, {**unpinned, "agent_id": ""})[0] == 400
    assert request(runtime, {**unpinned, "mode": "resume_latest"})[0] == 400
    assert request(runtime, {**unpinned, "if_no_managed_session": {**condition, "subscription_slot": "other"}})[0] == 400
    assert capture.stat().st_size == prior
    status, opened = request(runtime, unpinned)
    assert status == 201 and "subscription_slot" not in opened["session"]
    assert request(runtime, unpinned)[0] == 409
    # A different executor must see the same member reservation before opening its own adapter.
    assert request(runtime, {**unpinned, "agent_id": "agy-cli"})[0] == 409
    assert request(runtime, args)[0] == 409
    assert store.close_managed_session(opened["session_id"])

    _, _, _, methods, reference, active, calls = _subscription_host(runtime, capture, monkeypatch, "host")
    before = len(capture.read_bytes())
    for invalid in (None, {}, {**args["if_no_managed_session"], "extra": True}):
        assert request(runtime, {**args, "if_no_managed_session": invalid})[0] == 400
    assert request(runtime, {k: v for k, v in args.items() if k != "subscription_slot"})[0] == 400
    assert request(runtime, {**args, "mode": "resume_latest"})[0] == 400
    assert request(runtime, {**args, "if_no_managed_session": {"goal_instance_id": "replaced"}})[0] == 409
    assert not calls and not methods(before)
    active[0] = ""
    assert request(runtime, args)[0] == 424
    active[0] = reference
    peer = ChatRuntimeController(store=store, registry_path=runtime.registry_path, codex_bin=runtime.codex_bin)
    barrier = threading.Barrier(2)

    def launch(controller):
        barrier.wait(timeout=10)
        return request(controller, args)

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = sorted(pool.map(launch, (runtime, peer)), key=lambda row: row[0])
        assert [status for status, _ in replies] == [201, 409], replies
        result, conflict = [data for _, data in replies]
        assert result["session"]["subscription_slot"] == "approved" and not result["resumed"]
        assert conflict["error_code"] == "managed_session_conflict" and "session" not in conflict
        assert request(peer, args)[0] == 409  # lost response, stale empty directory
        assert methods(before).count("thread/start") == 1 and "turn/start" not in methods(before)
        assert reference not in json.dumps(replies)
        rows = store.list_sessions(goal_id=actor["goal_id"], channel_id="agent." + actor["agent_id"])
        assert [row["session_id"] for row in rows if row["status"] != "closed"] == [result["session_id"]]
        assert request(peer, unpinned)[0] == 409
        # An explicit additional conversation is still allowed without the condition.
        explicit = {k: v for k, v in args.items() if k != "if_no_managed_session"}
        status, other = request(runtime, explicit)
        assert status == 201 and other["session_id"] != result["session_id"]
        assert store.close_managed_session(other["session_id"])
        assert request(peer, args)[0] == 409
        assert store.close_managed_session(result["session_id"])
        assert request(peer, args)[0] == 201
    finally:
        peer.close()


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("selection", ["explicit", "config", "effort", "host"])
def test_subscription_reaches_first_message_and_cold_managed_turn(steward, tmp_path, monkeypatch, provider, selection):  # noqa: F811
    original, other, actor, todo_id, _, capture = managed_fixture(steward, tmp_path, monkeypatch, provider)
    store, controller, *_ = steward
    fake, source, missing, methods, reference, active, calls = _subscription_host(controller, capture, monkeypatch, selection)
    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.runtime_controller, server.chat_store, server.verbose = controller, store, False
    server.registry_path, server.selected_goal_id = controller.registry_path, actor["goal_id"]
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def request(body=None):
        conn = http.client.HTTPConnection(*server.server_address, timeout=25)
        try:
            conn.request("GET" if body is None else "POST",
                "/api/chat/managed-subscriptions" if body is None else "/api/chat/sessions",
                None if body is None else json.dumps(body), headers={"Content-Type": "application/json"})
            result = conn.getresponse()
            return result.status, json.loads(result.read())
        finally:
            conn.close()

    try:
        before = capture.read_bytes()
        assert request() == (200, {"ok": True, "slots": ["approved"]})
        args = {"goal_id": actor["goal_id"], "managed_agent_id": actor["agent_id"], "mode": "new",
                "agent_id": "codex", "subscription_slot": "approved", "agent_model_id": "example",
                "agent_reasoning_effort": "high"}
        if selection != "explicit":
            args.pop("agent_model_id")
        if selection in ("config", "host"):
            args.pop("agent_reasoning_effort")
        for fields in ({"subscription_slot": None}, {"subscription_slot": "../wrong"}, {"agent_id": "other"},
                       {"mode": "resume_latest"}, {"managed_agent_id": None}, {"subscription_slot": "offline"}):
            code, result = request({**args, **fields})
            assert 400 <= code < 500 and "synthetic-private-detail" not in json.dumps(result)
        assert capture.read_bytes() == before
        unsupported = source.replace('"reasoningEffort": "high"}]}]', '"reasoningEffort": "low"}]}]')
        assert unsupported != source
        unconfirmed = source.replace("if signed else None", "if False else None")
        assert unconfirmed != source
        for unavailable_source, reason in ((unconfirmed, "confirm the account"), (missing, "selected model"),
                                           (unsupported, "reasoning effort")):
            fake.write_text(unavailable_source)
            code, data = request(args)
            denied = methods(len(before))
            assert code == 424 and data["error_code"] == "model_auth_unavailable"
            assert reason in data["error"] and "synthetic" not in json.dumps(data)
            assert ("model/list" in denied) == (unavailable_source != unconfirmed)
            assert "turn/start" not in denied
            if selection != "host" or unavailable_source == unconfirmed:
                assert "thread/start" not in denied
            before = capture.read_bytes()
        fake.write_text(source)
        code, data = request(args)
        assert code == 201, data
        sid = data["session_id"]
        assert sid != other["session_id"] and not data["resumed"]
        assert data["session"]["subscription_slot"] == "approved"
        assert reference not in json.dumps(data) and "synthetic-proof" not in json.dumps(data)
        saved = store.load_session(sid)
        assert saved["managed_subscription"] == {"slot": "approved", "account_ref": reference}
        assert "synthetic-proof" not in json.dumps(saved)
        with pytest.raises(ValueError):
            store.update_session(sid, managed_subscription=None)
        with pytest.raises(ValueError):
            store.update_session(sid, agent_id="other")
        assert "managed_subscription" not in store.load_session(other["session_id"])
        controller.adapters.pop(sid).close_session()
        original.configure_continuation(sid, agent_id=actor["agent_id"], continue_goal=True)
        # If the account observer is still starting, do not consume the automatic operation.
        # The identical attempt must be usable once the owner can confirm its binding.
        prior = capture.read_bytes()
        automatic = dict(agent_id=actor["agent_id"], operation_id="automatic", todo_id=todo_id, _automatic=True)
        for observed_ref in ("", "b" * 64):
            active[0] = observed_ref
            with pytest.raises(CodexChatAgentError) as error:
                original.submit(sid, **automatic)
            assert error.value.error_code == "model_auth_unavailable"
            assert store.turn_for_client(sid, "managed.automatic") is None
            assert store.load_session(sid)["active_turn_id"] is None
            assert capture.read_bytes() == prior
        initial = methods(len(before))
        active[0] = reference
        fake.write_text(missing)
        with pytest.raises(CodexChatAgentError) as unavailable:
            original.submit(sid, **automatic)
        assert unavailable.value.error_code == "model_auth_unavailable"
        denied = methods(len(prior))
        assert "model/list" in denied and "turn/start" not in denied
        if selection != "host":
            assert "thread/resume" not in denied
        # Model discovery runs after durable acceptance. Keep this failed
        # operation replayable without dispatch, then retry with a new wake.
        rejected = store.turn_for_client(sid, "managed.automatic")
        assert rejected["status"] == "failed" and store.load_session(sid)["active_turn_id"] is None
        assert rejected["error_code"] == "model_auth_unavailable"
        assert rejected["error"] == str(unavailable.value) and "selected model" in rejected["error"]
        assert "synthetic-proof" not in json.dumps(rejected) and reference not in rejected["error"]
        assert original.submit(sid, **automatic) == (rejected, False)
        assert "_managed_subscription_slot" not in store.load_turn(sid, rejected["turn_id"])
        automatic["operation_id"] = "available-again"
        restored = len(capture.read_bytes())
        if selection == "explicit":
            source = source.replace('    elif method == "account/read":', """    elif method == "account/read" and signed and request_id == 42:
        print(json.dumps({"id": request_id, "error": {
            "code": -32603, "message": "workspace routing discovery failed"}}), flush=True)
        continue
    elif method == "account/read":""")
            # Persistent routing failure must survive storage without another login or dispatch.
            fake.write_text(source.replace("signed and request_id == 42", "signed"))
            retry = {**automatic, "operation_id": "route-unavailable"}
            with pytest.raises(CodexChatAgentError) as failed:
                original.submit(sid, **retry)
            failure = store.turn_for_client(sid, "managed.route-unavailable")
            assert failure["status"] == "failed" and failure["started_at"] is None
            assert failure["error_code"] == failed.value.error_code == "model_auth_unavailable"
            assert "rechecking workspace routing" in failure["error"] == str(failed.value)
            assert reference not in failure["error"] and "synthetic-proof" not in json.dumps(failure)
            assert store.load_session(sid)["active_turn_id"] is None
            failed_calls = methods(restored)
            assert failed_calls.count("account/login/start") == 1 and failed_calls.count("account/read") == 3
            assert not set(failed_calls).intersection({"model/list", "thread/resume", "thread/start", "turn/start"})
            assert original.submit(sid, **retry) == (failure, False)
            assert methods(restored) == failed_calls
            restored = len(capture.read_bytes())
        fake.write_text(source)
        checkpoints = []
        if selection == "explicit":
            from loopx.control_plane.runtime.effect_client_errors import EffectRuntimeResponseAmbiguous

            checkpoint = store.checkpoint_turn_progress

            def lose_start_reply(session_id, turn_id, progress, *, force):
                if progress.get("initial_start"):
                    checkpoints.append(dict(progress))
                    # Exercise loss before persistence and after persistence.
                    if provider == "sqlite" or len(checkpoints) > 1:
                        checkpoint(session_id, turn_id, progress, force=force)
                    raise EffectRuntimeResponseAmbiguous("chat.store.transact", timeout=10)
                return checkpoint(session_id, turn_id, progress, force=force)

            monkeypatch.setattr(store, "checkpoint_turn_progress", lose_start_reply)
        turn, created = original.submit(sid, **automatic)
        completed = finish(controller, turn)
        assert created and completed["status"] == "completed", completed.get("error_code")
        assert completed["response"]["native_loopx"]["status"] == "committed"
        record = store.load_turn(sid, turn["turn_id"])
        assert record["upstream_turn_id"]
        if selection == "explicit":
            assert len(checkpoints) == (1 if provider == "sqlite" else 2)
            assert all(c == checkpoints[0] for c in checkpoints)
            assert checkpoints[0]["upstream_turn_id"] == record["upstream_turn_id"]
            assert checkpoints[0]["_managed_subscription_slot"] == "standby"
        assert record["_managed_subscription_slot"] == ("standby" if selection == "explicit" else "approved")
        assert store.load_session(sid)["managed_subscription"] == saved["managed_subscription"]
        assert "_managed_subscription_slot" not in public_chat_turn(record)
        assert "synthetic-proof" not in json.dumps(record)
        events = store.events_after(sid, turn["turn_id"], None)
        assert any(event["kind"] == "turn.started" for event in events)
        assert "_managed_subscription_slot" not in json.dumps(events)
        assert "standby" not in json.dumps(events)
        assert ("approved", reference) in calls
        assert methods(restored).count("account/read") == (3 if selection == "explicit" else 2)
        observed = initial + methods(restored)
        assert observed.count("model/list") == 2
        assert observed.count("account/login/start") == 2
        assert observed.count("thread/start") == observed.count("thread/resume") == observed.count("turn/start") == 1
        active[0] = "b" * 64
        with pytest.raises(CodexChatAgentError):
            controller._ensure_adapter(saved, work_dir=Path(saved["managed_workspace_path"]), objective="Resume")
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("fault", [
    "custom", "alias", "persistent", "alternate", "logged_in", "read", "rpc", "confirmation", "list", "missing", "effort",
])
def test_subscription_rejects_inherited_routes_and_unsupported_models_before_thread_or_turn(fault, caplog):
    config = {"config": {"model_provider": "openai", "cli_auth_credentials_store": "ephemeral"}, "layers": []}
    if fault == "custom":
        config["layers"].append({"config": {"openai_base_url": "https://example.invalid"}})
    if fault == "alias":
        config["layers"].append({"config": {"model_providers": {"openai": {}}}})
    if fault == "persistent":
        config["config"]["cli_auth_credentials_store"] = "file"
    if fault == "alternate":
        config["config"]["chatgpt_base_url"] = "https://example.invalid"
    seen = []

    def rpc(method, params, *, request_id):
        seen.append(method)
        if method == "account/read":
            if request_id == 42 and fault == "confirmation":
                raise RuntimeError("sensitive provider detail")
            return {"account": {"type": "chatgpt"} if fault == "logged_in" or request_id == 42 else None}
        if method == "account/login/start":
            if fault == "rpc":
                raise RuntimeError("sensitive provider detail")
            return {"type": "chatgptAuthTokens"}
        if method == "model/list":
            if fault == "list":
                raise RuntimeError("sensitive provider detail")
            return {"data": [] if fault == "missing" else [{"id": "example", "supportedReasoningEfforts": []}]}
        pytest.fail("unqualified invocation")

    session = SimpleNamespace(_request=rpc, _runtime_error=ValueError)

    def read():
        if fault == "read":
            raise RuntimeError("sensitive provider detail")
        return {}

    with pytest.raises(CodexChatAgentError, match="subscription") as failure:
        pins.authenticate(session, SimpleNamespace(read=read), config, "example", "high")
    assert failure.value.error_code == "model_auth_unavailable" and failure.value.gate is None
    assert "sensitive provider detail" not in str(failure.value) + caplog.text
    reason = {
        "logged_in": "initial account", "read": "read the selected subscription", "rpc": "log in",
        "confirmation": "confirm the account", "list": "read the model catalog",
        "missing": "selected model", "effort": "reasoning effort",
    }.get(fault, "configuration")
    assert reason in str(failure.value)
    if fault == "rpc":
        assert caplog.messages == ["Managed subscription preparation failed stage=login"]
    elif fault in ("confirmation", "list"):
        assert seen[-1] == ("account/read" if fault == "confirmation" else "model/list")
    elif fault not in ("missing", "effort"):
        assert "account/login/start" not in seen


def test_subscription_catalog_distinguishes_invalid_data_and_checks_all_matching_entries():
    with pytest.raises(CodexChatAgentError, match="invalid model catalog") as failure:
        pins.require_available({"data": "private-detail"}, "example", "high")
    assert failure.value.error_code == "model_auth_unavailable"
    assert "private-detail" not in str(failure.value)
    pins.require_available({"data": [
        {"model": "example", "supportedReasoningEfforts": []},
        {"id": "example", "supportedReasoningEfforts": [{"reasoningEffort": "high"}]},
    ]}, "example", "high")


@pytest.mark.parametrize("fault", ["failed", "timed out", "persistent", "wrong_type", "login",
                                   "before_login", "other_code", "suffix", "compact", "missing"])
def test_only_read_back_a_transient_subscription_route(fault, monkeypatch, caplog):
    from queue import Queue

    from loopx.chat.agent import CodexChatAgentSession

    session = CodexChatAgentSession(None, Queue(), "", Path.cwd())
    calls, ids = [], set()
    diagnostic = "workspace routing discovery " + ("timed out" if fault == "timed out" else "failed")
    if fault == "suffix":
        diagnostic += " private-provider-detail"
    if fault == "compact":
        diagnostic = "Error running remote compact task: " + diagnostic

    def respond(packet):
        method, number = packet["method"], packet["id"]
        assert number not in ids
        ids.add(number)
        calls.append(method)
        if method == "account/read":
            assert packet["params"] == {"refreshToken": False}
        index = {"before_login": 1, "login": 2}.get(fault, 3)
        if len(calls) == index or (fault == "persistent" and len(calls) == 4):
            if fault != "missing":
                session.messages.put({"id": number, "error": {
                    "code": -32600 if fault == "other_code" else -32603, "message": diagnostic}})
                return
        account = None if len(calls) <= 3 else {"type": "apiKey" if fault == "wrong_type" else "chatgpt"}
        session.messages.put({"id": number, "result": {"account": account, "type": "chatgptAuthTokens"}})

    monkeypatch.setattr(session, "_write", respond)
    config = {"config": {"model_provider": "openai", "cli_auth_credentials_store": "ephemeral"}, "layers": []}
    args = (session, SimpleNamespace(read=lambda: {}), config, None, None)
    if fault in ("failed", "timed out"):
        pins.authenticate(*args)
        assert calls == ["account/read", "account/login/start", "account/read", "account/read", "model/list"]
    else:
        with pytest.raises(CodexChatAgentError) as failure:
            pins.authenticate(*args)
        assert failure.value.error_code == "model_auth_unavailable"
        if fault in ("persistent", "wrong_type"):
            assert "rechecking workspace routing" in str(failure.value)
            assert caplog.messages[-1] == "Managed subscription preparation failed stage=account_route_recheck"
        assert "private-provider-detail" not in str(failure.value)
        assert "model/list" not in calls
        assert len(calls) == {"before_login": 1, "login": 2, "persistent": 4, "wrong_type": 4}.get(fault, 3)
    assert "private-provider-detail" not in caplog.text
