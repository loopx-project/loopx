"""CLI -> real native HTTP owner -> durable Session -> synthetic host/provider."""
import json
import threading
from types import SimpleNamespace

import pytest

from test_chat_ordinary_project import ordinary  # noqa: F401
from test_lark_private_conversations import Provider
from loopx.capabilities.native_chat.conversation_bindings import ChatConversationBindings
from loopx.chat_server import ChatHTTPServer, ChatRequestHandler
from loopx.cli import build_parser, main
from loopx.cli_commands.lark_bridge import NativeChatClient, run
from loopx.extensions.lark.conversation_identity import identity_ref, observe_lark_conversation_identity
from loopx.extensions.lark.cli_resolution import LarkCliResolution
from loopx.extensions.lark.private_conversations import LarkPrivateConversations


@pytest.fixture
def bridge(ordinary, monkeypatch):  # noqa: F811
    import loopx.chat.lark_api as api

    store, runtime, contexts, _, capture, _, _ = ordinary
    provider = Provider()
    contexts.conversation_bindings = ChatConversationBindings(
        root=store.root, project_contexts=contexts,
        observe=lambda profile: observe_lark_conversation_identity(profile=profile, runner=provider, cli_bin="lark-cli"))
    transport = LarkPrivateConversations(controller=runtime, runtime_root=store.root.parent,
                                         runner=provider, cli_bin="lark-cli")
    # Only external registry discovery is isolated. Real identity verification,
    # binding authority, HTTP handlers, host subprocess and journals are used.
    monkeypatch.setattr(api, "build_lark_goal_topic_runtime_snapshot", lambda **_: {"goals": []})
    refreshes = []
    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.chat_store, server.runtime_controller, server.verbose = store, runtime, False
    server.selected_goal_id = None
    server.lark_cli_resolution = LarkCliResolution(command="lark-cli", available=True,
                                                  source="explicit", version="fixture", error_code=None)
    server.registry_path, server.runtime_root_override = runtime.registry_path, store.root.parent
    server.lark_runner, server.lark_private_conversations = provider, transport
    server.lark_goal_topic_runtime = SimpleNamespace(refresh=lambda: refreshes.append(True),
                                                    health_snapshot=lambda: {}, close=lambda: None)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    endpoint = f"http://127.0.0.1:{server.server_port}"

    def arguments(action, *flags):
        return build_parser().parse_args(["lark-bridge", action, "--endpoint", endpoint, *flags])

    def connect(*flags):
        return run(arguments("connect", "--app-ref", "notes-app", "--project-ref",
                             contexts.available()[0]["project_ref"], *flags))

    yield SimpleNamespace(store=store, runtime=runtime, provider=provider, transport=transport,
                          capture=capture, endpoint=endpoint, args=arguments, connect=connect,
                          refreshes=refreshes, server=server, contexts=contexts)
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)
    runtime.close()


def test_cli_lists_native_projects_outside_checkout_with_two_registries(bridge, tmp_path, monkeypatch, capsys):
    from loopx import paths

    monkeypatch.delenv("LOOPX_REGISTRY", raising=False)
    monkeypatch.chdir(tmp_path)
    for name in ("DEFAULT_RUNTIME_ROOT", "LEGACY_RUNTIME_ROOT"):
        root = tmp_path / name.lower()
        root.mkdir()
        paths.global_registry_path(root).write_text("{}", encoding="utf-8")
        monkeypatch.setattr(paths, name, root)
    assert paths.default_runtime_route()["status"] == "conflict"

    assert main(["lark-bridge", "list", "--endpoint", bridge.endpoint, "--format", "json"]) == 0
    catalog = json.loads(capsys.readouterr().out)
    assert catalog["projects"]["projects"][0]["project_ref"] == bridge.contexts.available()[0]["project_ref"]


def test_cli_preview_connect_original_reply_duplicate_restart_and_revoke(bridge, capsys):
    b = bridge
    initial = b.contexts.conversation_bindings.read()
    assert b.connect()["execute"] is False
    assert b.contexts.conversation_bindings.read() == initial
    assert not b.refreshes and not b.store.list_sessions() and not b.capture.exists()
    assert main(["lark-bridge", "list", "--endpoint", b.endpoint, "--format", "json"]) == 0
    catalog = json.loads(capsys.readouterr().out)
    assert catalog["projects"]["projects"][0]["project_ref"] == b.contexts.available()[0]["project_ref"]
    assert b.connect("--execute")["ok"]
    status = run(b.args("status"))
    assert status["ok"]
    connection, = status["settings"]["connections"]
    assert connection["grant"] == "workspace_read" and connection["audience"] == "owner"
    assert status["diagnostics"]["revision"] == status["settings"]["revision"]
    assert status["diagnostics"]["connections"][0]["listener_status"] == "unknown"
    binding, = b.contexts.conversation_bindings.read()["bindings"]
    event = b.provider.event("notes-app", "bridge-source", "Read the authorized workspace")
    assert b.transport.admit("notes-app", event)["status"] == "durably_accepted"
    ref = identity_ref(binding["provider_ref"], event["message_id"])
    request = b.transport.core.read_request(ref)
    ended = b.runtime.wait_for_turn(session_id=request["session_id"], turn_id=request["turn_id"], timeout_sec=10)
    assert ended["status"] == "completed", ended
    path = b.transport.root / f"{ref}.json"
    b.transport.reconcile_request(path)
    assert b.provider.writes == [("notes-app", "Runtime response.")]
    reply = b.provider.messages[next(reversed(b.provider.delivery_ids.values()))]
    assert reply["chat_id"] == event["chat_id"]
    # DMs return to the original chat; threaded group replies are a separate
    # provider journey and must not be inferred from a private send.
    assert request["session_id"] == b.store.list_sessions()[0]["session_id"]
    before = b.capture.read_bytes(), list(b.provider.writes)
    restarted = LarkPrivateConversations(controller=b.runtime, runtime_root=b.store.root.parent,
                                         runner=b.provider, cli_bin="lark-cli")
    restarted.admit("notes-app", event)
    restarted.reconcile_request(path)
    assert (b.capture.read_bytes(), b.provider.writes) == before
    assert len(b.store.list_sessions()) == 1
    calls = [json.loads(line) for line in b.capture.read_text().splitlines()]
    assert sum(row.get("method") == "turn/start" for row in calls) == 1
    flags = ("--binding-id", connection["binding_id"], "--revision", str(status["settings"]["revision"]))
    assert run(b.args("disconnect", *flags))["execute"] is False
    assert run(b.args("disconnect", *flags, "--execute"))["ok"]
    assert run(b.args("status"))["settings"]["connections"] == []
    denied = b.provider.event("notes-app", "after-revoke", "Must not run")
    restarted.admit("notes-app", denied)
    assert (b.capture.read_bytes(), b.provider.writes) == before
    assert not run(b.args("disconnect", *flags, "--execute"))["ok"]


@pytest.mark.parametrize("lost_ack", [False, True])
def test_cli_connection_keeps_delivery_recovery_separate_from_host_execution(bridge, lost_ack):
    b = bridge
    assert b.connect("--execute")["ok"]
    binding, = b.contexts.conversation_bindings.read()["bindings"]
    event = b.provider.event("notes-app", "recover-source", "Answer once")
    b.transport.admit("notes-app", event)
    ref = identity_ref(binding["provider_ref"], event["message_id"])
    request = b.transport.core.read_request(ref)
    assert b.runtime.wait_for_turn(session_id=request["session_id"], turn_id=request["turn_id"], timeout_sec=10)["status"] == "completed"
    before = b.capture.read_bytes()
    b.provider.lose_next_reply = lost_ack
    b.provider.verify_replies = False
    path = b.transport.root / f"{ref}.json"
    b.transport.reconcile_request(path)
    sent = list(b.provider.writes)
    assert len(sent) == 1
    b.provider.verify_replies = True
    restarted = LarkPrivateConversations(controller=b.runtime, runtime_root=b.store.root.parent,
                                         runner=b.provider, cli_bin="lark-cli")
    for _ in range(2):
        restarted.reconcile_request(path)
    assert b.provider.writes == sent and b.capture.read_bytes() == before
    if not lost_ack:
        assert restarted.reconcile_request(path) == 0  # Readback recovered, no outstanding delivery.
    else:
        # No provider locator survived the crash: preserve uncertainty, do not
        # invent success or blindly send the answer again.
        assert restarted.health()[binding["binding_id"]]["recovery_count"] == 1


@pytest.mark.parametrize("fault", ["refresh", "readback"])
def test_mutation_failure_after_commit_is_not_retried_and_status_recovers(bridge, monkeypatch, fault):
    b = bridge
    if fault == "refresh":
        def fail_refresh():
            b.refreshes.append(True)
            raise OSError("synthetic private provider failure")
        b.server.lark_goal_topic_runtime.refresh = fail_refresh
    else:
        read = ChatRequestHandler._private_conversations
        reads = []

        def fail_readback(handler):
            reads.append(True)
            if len(reads) == 2:
                handler._send_error("synthetic private provider failure", status=503)
            else:
                read(handler)

        monkeypatch.setattr(ChatRequestHandler, "_private_conversations", fail_readback)
    result = b.connect("--execute")
    assert not result["ok"] and "may have applied" in result["next_action"]
    assert "synthetic private" not in json.dumps(result)
    assert b.refreshes == [True]
    assert len(run(b.args("status"))["settings"]["connections"]) == 1
    assert not b.store.list_sessions() and not b.capture.exists()


def test_identity_failure_and_unavailable_executor_cannot_publish_binding(bridge):
    b = bridge
    b.provider.owner_ready = False
    assert not b.connect("--execute")["ok"]
    b.provider.owner_ready = True
    assert not b.connect("--executor", "missing-executor", "--execute")["ok"]
    assert b.contexts.conversation_bindings.read()["bindings"] == []
    assert not b.refreshes and not b.store.list_sessions()


def test_cli_apply_issues_one_request_on_loopback_redirect(bridge, monkeypatch):
    mutations = []

    def redirect(handler):
        mutations.append(handler.path)
        handler.send_response(307)
        handler.send_header("Location", bridge.endpoint + handler.path)
        handler.send_header("Content-Length", "0")
        handler.end_headers()

    monkeypatch.setattr(ChatRequestHandler, "_private_conversation_connect", redirect)
    before = bridge.contexts.conversation_bindings.read()
    result = bridge.connect("--execute")
    assert not result["ok"] and "HTTP 307" in result["error"]
    assert "may have applied" in result["next_action"]
    assert len(mutations) == 1
    assert bridge.contexts.conversation_bindings.read() == before
    assert not bridge.refreshes


@pytest.mark.parametrize("endpoint", [
    "https://127.0.0.1:8767", "http://example.com", "http://192.0.2.1", "http://127.0.0.1@evil.invalid",
    "http://user:secret@localhost", "http://localhost/api", "http://localhost?x=1", "http://localhost#fragment",
])
def test_cli_rejects_nonlocal_or_ambiguous_endpoints(endpoint):
    with pytest.raises(ValueError, match="loopback HTTP origin"):
        NativeChatClient(endpoint)
