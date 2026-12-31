"""Verify GET /api/attached-sessions exposes Core managed upstream IDs without leaking them in public_session."""

from __future__ import annotations

import json
import threading
from http.client import HTTPConnection
from pathlib import Path

from loopx.chat.server import ChatHTTPServer, ChatRequestHandler
from loopx.chat.store import CHAT_SESSION_MODE_ATTACHED, ChatSessionStore


def test_attached_sessions_reports_non_closed_managed_upstream_ids_without_public_session_leak(
    tmp_path: Path,
) -> None:
    store = ChatSessionStore(tmp_path / "chat")
    active = store.create_session(
        goal_id="goal-alpha",
        agent_id="agy-cli",
        adapter_kind="oar_runtime",
        upstream_thread_id="agy-upstream-live",
        managed_agent_id="worker-1",
        managed_workspace_path=str(tmp_path),
        channel_id="agent.worker-1",
    )

    closed = store.create_session(
        goal_id="goal-alpha",
        agent_id="codex",
        adapter_kind="codex_app_server",
        upstream_thread_id="codex-upstream-closed",
        managed_agent_id="worker-2",
        managed_workspace_path=str(tmp_path),
        channel_id="agent.worker-2",
    )
    store.update_session(closed["session_id"], status="closed")

    attached = store.create_session(
        goal_id="goal-alpha",
        agent_id="codex",
        adapter_kind="codex_app_server",
        upstream_thread_id="codex-upstream-attached",
        session_mode=CHAT_SESSION_MODE_ATTACHED,
        host_surface="workbench",
    )
    assert attached["session_id"]

    # public_session must continue omitting opaque upstream_thread_id.
    public = store.public_session(store.load_session(active["session_id"]) or {})
    assert "upstream_thread_id" not in public

    registry_path = tmp_path / "registry.json"
    registry_path.write_text(json.dumps({"goals": []}), encoding="utf-8")

    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.registry_path = registry_path
    server.chat_store = store
    server.verbose = False
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        conn = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        conn.request("GET", "/api/attached-sessions")
        resp = conn.getresponse()
        payload = json.loads(resp.read().decode("utf-8"))
        assert resp.status == 200
        assert payload["ok"] is True
        assert payload["bindings"] == []
        assert payload["managed_upstream_complete"] is True
        assert payload["managed_upstream_sessions"] == [
            {
                "session_id": "agy-upstream-live",
                "core_session_id": active["session_id"],
                "goal_id": "goal-alpha",
                "managed_agent_id": "worker-1",
                "executor_endpoint_id": "agy-cli",
                "adapter_kind": "oar_runtime",
            }
        ]

        # Corrupting a session metadata file must mark the snapshot incomplete
        # rather than presenting a misleadingly complete empty list.
        active_file = store.sessions_root / active["session_id"] / "session.json"
        saved_raw = active_file.read_bytes()
        active_file.write_text("{corrupt", encoding="utf-8")
        conn.request("GET", "/api/attached-sessions")
        degraded_resp = conn.getresponse()
        degraded = json.loads(degraded_resp.read().decode("utf-8"))
        assert degraded_resp.status == 200
        assert degraded["ok"] is True
        assert degraded["managed_upstream_complete"] is False
        assert degraded["managed_upstream_sessions"] == []

        bindings = [
            {"host_surface": surface, "thread_id": thread_id, "agent_id": "worker-1"}
            for surface, thread_id in [
                ("codex-app", "native"), ("workbench", "thread-1"), ("workbench", "thread-2")
            ]
        ]
        registry_path.write_text(json.dumps({"goals": [{
            "id": "goal-alpha",
            "coordination": {"registered_agents": ["worker-1"], "thread_agent_bindings": bindings},
        }]}), encoding="utf-8")

        # Restoring valid metadata recovers a complete snapshot.
        active_file.write_bytes(saved_raw)
        conn.request("GET", "/api/attached-sessions")
        recovered_resp = conn.getresponse()
        recovered = json.loads(recovered_resp.read().decode("utf-8"))
        assert recovered_resp.status == 200
        assert [
            (row["goal_id"], row["host_surface"], row["session_id"], row["agent_id"])
            for row in recovered["bindings"]
        ] == [
            ("goal-alpha", row["host_surface"], row["thread_id"], "worker-1")
            for row in bindings
        ]
        assert recovered["managed_upstream_complete"] is True
        assert [row["session_id"] for row in recovered["managed_upstream_sessions"]] == ["agy-upstream-live"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
