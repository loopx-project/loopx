"""Packaged Workbench + actual Core preparation, SQLite and synthetic transport only."""
from copy import deepcopy
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[5]
sys.path.insert(0, str(ROOT / "tests"))
fixture = importlib.import_module("test_native_steward_managed_mode")
steward = fixture.steward


@pytest.mark.parametrize("remote,width,original", [(False, 1280, True), (True, 390, True), (True, 1280, True), (False, 390, False)])
def test_packaged_steward_preparation(steward, tmp_path, monkeypatch, remote, width, original):
    from loopx.chat_server import ChatHTTPServer, ChatRequestHandler
    from loopx.control_plane.todos.list_readback import list_goal_todos
    from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    store, runtime, provider, transport, binding, capture, _ = steward
    session_id = fixture.original(steward)[0] if original else None
    fixture.storage(runtime, "sqlite")
    def retained():
        return (store.load_session(session_id), store.messages(session_id)) if session_id else None

    before = retained(), capture.read_bytes() if capture.exists() else b"", deepcopy(provider.messages)
    posts = []

    class Handler(ChatRequestHandler):
        def do_GET(self):
            if self.path.startswith("/status.json"):
                self._send_json({"served_at": "2026-12-10T00:00:00Z", "run_history": {"goals": []}})
                return
            if self.path == "/fixture/inspect":
                self._send_json({"goals": json.loads(runtime.registry_path.read_text())["goals"], "posts": posts})
                return
            super().do_GET()

        def do_POST(self):
            if self.path == "/fixture/change-scope":
                transport.bindings.configure(transport_ref="steward-app", project_ref=binding["project_ref"],
                    executor_endpoint_id="codex", context_kind="steward", goal_scope="selected")
                self._send_json({"ok": True})
                return
            if self.path.endswith("/managed-steward"):
                body = self._read_json()
                posts.append(body)
                self._read_json = lambda: body
            super().do_POST()

    server = ChatHTTPServer(("127.0.0.1", 0), Handler)
    server.chat_store, server.runtime_controller = store, runtime
    server.runtime_root, server.registry_path = runtime.coordination_runtime_root, runtime.registry_path
    server.runtime_root_override = store.root.parent
    server.action_service = transport.core.actions
    server.lark_goal_topic_runtime = SimpleNamespace(health_snapshot=lambda: {}, close=lambda: None)
    server.lark_private_conversations = transport
    server.selected_goal_id, server.scan_roots, server.limit, server.verbose = None, [], 10, False
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    manifest = tmp_path / "fixture.json"
    manifest.write_text(json.dumps({"origin": f"http://127.0.0.1:{server.server_port}",
        "bindingId": binding["binding_id"], "sessionId": session_id, "remote": remote, "width": width}))
    try:
        result = subprocess.run(["node", "apps/workbench/packages/e2e/test/steward-preparation.mjs", str(manifest)],
            cwd=ROOT, capture_output=True, text=True, timeout=200)
        assert result.returncode == 0, result.stdout + result.stderr
        print(result.stdout)
        if original and not os.environ.get("LOOPX_PREPARE_BASELINE"):
            actor = transport.managed_steward.health(binding["binding_id"])
            assert actor["prepared"] and not actor["scheduling_enabled"]
            assert actor["session_id"] == session_id and actor["agent_id"] == "steward"
            assert not actor["report"]["configured"]
            todos = list_goal_todos(registry_path=runtime.registry_path, goal_id=actor["goal_id"],
                agent_id="steward", role="agent", runtime_root_arg=str(runtime.coordination_runtime_root))
            assert todos["todo_count"] == 0 and todos["authority_read"]["source_authority"] == "sqlite_v0"
            assert len(json.loads(runtime.registry_path.read_text())["goals"]) == 1
        assert (retained(), capture.read_bytes() if capture.exists() else b"", provider.messages) == before
    finally:
        server.shutdown()
        del server.runtime_controller
        server.server_close()
        thread.join(timeout=5)
