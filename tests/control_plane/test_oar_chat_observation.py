"""Public Chat readback for the currently attached OAR session."""
import http.client
import json
import threading

from loopx.chat import server as chat_server
from loopx.chat.oar_chat_adapter import OarChatAdapter
from loopx.chat.runtime import ChatRuntimeController
from loopx.chat.store import ChatSessionStore
from loopx.hosts.oar_client import OarSessionClient


def test_http_observation_uses_only_the_bound_chat_session(tmp_path, monkeypatch):
    store = ChatSessionStore(tmp_path / "chat")
    registry = tmp_path / "registry.json"
    controller = ChatRuntimeController(store=store, codex_bin="codex", registry_path=registry)
    client = OarSessionClient(runtime_dir=tmp_path / "oar", allow_scripted_runtime=True)
    adapter = OarChatAdapter.start(
        runtime_id="scripted", display_name="Fixture", work_dir=tmp_path, oar_client=client,
        oar_scripted_turns=[{"text": "A reply visible only in normal history."}],
    )
    active = store.create_session(goal_id="test", agent_id="oar-scripted", adapter_kind="oar_runtime",
                                  upstream_thread_id=adapter.upstream_thread_id)["session_id"]
    detached = store.create_session(goal_id="test", agent_id="oar-scripted", adapter_kind="oar_runtime",
                                    upstream_thread_id=adapter.upstream_thread_id)["session_id"]
    controller.adapters[active] = adapter
    monkeypatch.setattr(chat_server.ChatRequestHandler, "_session_context", lambda _self, _session: {})
    server = chat_server.ChatHTTPServer(("127.0.0.1", 0), chat_server.ChatRequestHandler)
    server.verbose = False
    server.registry_path = registry
    server.chat_store, server.runtime_controller = store, controller
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def observe(session_id):
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        try:
            conn.request("GET", f"/api/chat/sessions/{session_id}/oar-status")
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    try:
        assert observe(detached) == (200, {"ok": True, "session_id": detached, "observation": None})
        assert observe("missing")[0] == 404
        assert observe(active) == (200, {"ok": True, "session_id": active, "observation": {"kind": "idle", "model": "scripted-1"}})
        # A Workbench detail can stay open while the Agent registration or Goal lifetime changes.
        goal = {"id": "test", "repo": str(tmp_path), "status": "active", "goal_instance_id": "first",
                "coordination": {"registered_agents": ["writer"]}}
        registry.write_text(json.dumps({"goals": [goal]}))
        managed = store.create_session(goal_id="test", agent_id="codex", adapter_kind="codex_app_server",
                                       executor_endpoint_id="codex", channel_id="agent.writer",
                                       goal_instance_id="first", managed_agent_id="writer",
                                       managed_workspace_path=str(tmp_path), upstream_thread_id="managed-thread")["session_id"]
        for replacement in [{"goal_instance_id": "second"}, {"goal_instance_id": None},
                            {"coordination": {"registered_agents": []}}]:
            registry.write_text(json.dumps({"goals": [{**goal, **replacement}]}))
            status, error = observe(managed)
            assert status == 409
            assert "observation" not in error
        registry.write_text(json.dumps({"goals": [goal]}))
        assert observe(managed) == (200, {"ok": True, "session_id": managed, "goal_id": "test",
                                          "managed_agent_id": "writer", "goal_instance_id": "first", "observation": None})
        adapter.start_turn("Read status.", lambda *_: None)
        status, result = observe(active)
        assert status == 200
        percent = result["observation"].pop("context_percent")
        assert 0 < percent <= 100
        assert result == {"ok": True, "session_id": active, "observation": {"kind": "idle", "last_outcome": "completed", "model": "scripted-1"}}
        telemetry = client.session_telemetry
        with monkeypatch.context() as patch:
            def with_storage_failure(key, *, status_only, timeout=None):
                assert status_only
                assert timeout == 5.0
                return {**telemetry(key, status_only=True), "persistence": {
                    "degraded": True, "failed_record_count": 2, "failed_record_seqs": [3, 4], "last_error": "private",
                }}

            patch.setattr(client, "session_telemetry", with_storage_failure)
            status, degraded = observe(active)
            assert status == 200
            assert degraded["observation"] == {**result["observation"], "context_percent": percent,
                                               "persistence_degraded": True, "failed_record_count": 2}
        for ended_payload in (
            {"session_key": adapter._oar_session_key, "status": "closed"},
            {"session_key": adapter._oar_session_key, "status": "released"},
            {"session_key": adapter._oar_session_key, "status": {"kind": "idle", "released": True}},
            {"session_key": adapter._oar_session_key, "status": {"kind": "idle"}, "exited": True},
        ):
            with monkeypatch.context() as patch:
                patch.setattr(
                    client,
                    "session_telemetry",
                    lambda key, *, status_only, timeout=None, payload=ended_payload: (
                        payload if (status_only and timeout == 5.0 and key == adapter._oar_session_key) else {}
                    ),
                )
                assert observe(active) == (200, {"ok": True, "session_id": active, "observation": None})
        client.close_session(adapter._oar_session_key)
        assert observe(active) == (200, {"ok": True, "session_id": active, "observation": None})
        with monkeypatch.context() as patch:
            def transport_failure(key, *, status_only, timeout=None):
                del key, status_only, timeout
                raise OSError(f"daemon socket dropped for {adapter._oar_session_key}")

            patch.setattr(client, "session_telemetry", transport_failure)
            status, error = observe(active)
            assert status == 503
            assert adapter._oar_session_key not in json.dumps(error)
        assert observe(detached)[1]["observation"] is None
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
        client.shutdown()
        client.close_transport()
