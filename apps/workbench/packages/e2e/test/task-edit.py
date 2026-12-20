"""Edit an existing Task through packaged Workbench and the real SQLite Core owner."""
import json
from pathlib import Path
import subprocess
import threading

import pytest

from loopx.chat.actions import ChatActionService
from loopx.control_plane.collaboration.action_store import ChatActionStore
from loopx.chat.server import ChatHTTPServer, ChatRequestHandler
from loopx.control_plane.coordination.local_authority import read_canonical_todos_if_promoted
from loopx.todos import add_goal_todo, update_goal_todo
from tests.control_plane.canonical_authority_fixture import managed_module_sqlite_runtime, promoted_create_fixture

ROOT = Path(__file__).resolve().parents[5]


@pytest.mark.parametrize("remote", [False, True])
def test_packaged_task_edit(tmp_path, tmp_path_factory, remote):
    with managed_module_sqlite_runtime(tmp_path_factory, prefix="workbench-task-edit-"):
        goal = "goal-a"
        registry, runtime, _ = promoted_create_fixture(tmp_path, provider="sqlite", goal_id=goal, registered_agents=["agent-alpha"])
        dependency = add_goal_todo(registry_path=registry, goal_id=goal, role="agent", text="Keep the prerequisite", agent_id="agent-alpha")["todo_id"]
        text = "Keep the complete task requirement. " + "Full acceptance detail stays intact. " * 12
        todo = add_goal_todo(registry_path=registry, goal_id=goal, role="agent", text=text, priority="P2", agent_id="agent-alpha", resume_when=f"todo_done:{dependency}")["todo_id"]
        calls = []
        def canonical():
            return read_canonical_todos_if_promoted(runtime_root=runtime, goal_id=goal)
        original = canonical()
        original_task = next(item for item in original["todos"] if item["todo_id"] == todo)

        class Handler(ChatRequestHandler):
            def do_GET(self):
                if self.path.startswith("/status.json"):
                    rows = canonical()["todos"]
                    self._send_json({"goal_filter": goal, "served_at": "2026-12-19T07:00:00Z",
                        "run_history": {"goals": [{"id": goal, "display_name": "Synthetic task editing", "status": "active", "registered_agents": ["agent-alpha"]}]},
                        "attention_queue": {"items": [{"goal_id": goal, "status": "ok", "registered_agents": ["agent-alpha"],
                            "agent_todos": {"items": rows, "total_count": len(rows), "open_count": len(rows)}, "user_todos": {"items": []}}]}})
                    return
                if self.path == "/fixture/inspect":
                    self._send_json({"state": canonical(), "calls": calls})
                    return
                if "/lark/" in self.path:
                    self._send_json({"ok": False, "error": "Synthetic fixture has no Lark service"}, status=503)
                    return
                calls.append({"method": "GET", "path": self.path})
                super().do_GET()

            def do_POST(self):
                if self.path == "/fixture/reset":
                    update_goal_todo(registry_path=registry, goal_id=goal, todo_id=todo, text=text, priority="P2", agent_id="agent-alpha")
                    self._send_json({"ok": True})
                    return
                if self.path == "/fixture/conflict":
                    update_goal_todo(registry_path=registry, goal_id=goal, todo_id=todo, text="A newer owner requirement", agent_id="agent-alpha")
                    self._send_json({"ok": True})
                    return
                calls.append({"method": "POST", "path": self.path})
                super().do_POST()

        server = ChatHTTPServer(("127.0.0.1", 0), Handler)
        server.registry_path, server.runtime_root_override, server.verbose = registry, str(runtime), False
        server.action_service = ChatActionService(store=ChatActionStore(runtime / "chat/actions"), registry_path=registry, runtime_root_override=str(runtime))
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        manifest = tmp_path / "fixture.json"
        manifest.write_text(json.dumps({"origin": f"http://127.0.0.1:{server.server_port}", "goalId": goal, "todoId": todo, "remote": remote}))
        try:
            run = subprocess.run(["node", "apps/workbench/packages/e2e/test/task-edit.mjs", str(manifest)], cwd=ROOT, capture_output=True, text=True, timeout=240)
            assert run.returncode == 0, run.stdout + run.stderr
            after = canonical()
            final_task = next(item for item in after["todos"] if item["todo_id"] == todo)
            for key in ("todo_id", "status", "archive_state", "claimed_by", "resume_when", "task_class"):
                assert final_task.get(key) == original_task.get(key), key
            assert next(item for item in after["todos"] if item["todo_id"] == dependency) == next(item for item in original["todos"] if item["todo_id"] == dependency)
            assert all(c["path"] == "/api/actions/preview" or c["path"].endswith("/apply") for c in calls if c["method"] == "POST"), sorted({c["path"] for c in calls if c["method"] == "POST" and c["path"] != "/api/actions/preview" and not c["path"].endswith("/apply")})
        finally:
            server.shutdown()
            server.server_close()
            worker.join(timeout=5)
