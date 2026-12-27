"""Exercise ordinary task input and unsaved drafts in packaged Workbench."""
import json
from pathlib import Path
import subprocess
import threading

import pytest

from loopx.chat.actions import ChatActionService
from loopx.control_plane.collaboration.action_store import ChatActionStore
from loopx.chat.server import ChatHTTPServer, ChatRequestHandler
from loopx.control_plane.coordination.local_authority import read_canonical_todos_if_promoted
from loopx.todos import add_goal_todo
from tests.control_plane.canonical_authority_fixture import managed_module_sqlite_runtime, promoted_create_fixture

ROOT = Path(__file__).resolve().parents[5]


@pytest.mark.parametrize("scenario", ["input", "draft"])
def test_packaged_task_edit_input(tmp_path, tmp_path_factory, scenario):
    with managed_module_sqlite_runtime(tmp_path_factory, prefix="workbench-task-edit-input-"):
        goal = "goal-a"
        registry, runtime, _ = promoted_create_fixture(tmp_path, provider="sqlite", goal_id=goal, registered_agents=["agent-alpha"])
        todo = add_goal_todo(registry_path=registry, goal_id=goal, role="agent", text="Original requirement", priority="P2", agent_id="agent-alpha")["todo_id"]
        other = add_goal_todo(registry_path=registry, goal_id=goal, role="agent", text="Other requirement", priority="P2", agent_id="agent-alpha")["todo_id"]
        calls = []
        def canonical():
            return read_canonical_todos_if_promoted(runtime_root=runtime, goal_id=goal)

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
                    self._send_json({"calls": calls})
                    return
                if not self.path.startswith("/api/chat/todo/detail?"):
                    self._send_json({"ok": False, "error": "Outside this synthetic task-input fixture"}, status=503)
                    return
                calls.append({"method": "GET", "path": self.path})
                super().do_GET()

            def do_POST(self):
                calls.append({"method": "POST", "path": self.path})
                super().do_POST()

        server = ChatHTTPServer(("127.0.0.1", 0), Handler)
        server.registry_path, server.runtime_root_override, server.verbose = registry, str(runtime), False
        server.action_service = ChatActionService(store=ChatActionStore(runtime / "chat/actions"), registry_path=registry, runtime_root_override=str(runtime))
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        manifest = tmp_path / "fixture.json"
        manifest.write_text(json.dumps({"origin": f"http://127.0.0.1:{server.server_port}", "goalId": goal, "todoId": todo, "otherTodoId": other}))
        try:
            run = subprocess.run(["node", f"apps/workbench/packages/e2e/test/task-edit-{scenario}.mjs", str(manifest)], cwd=ROOT, capture_output=True, text=True, timeout=240)
            print(run.stdout, end="")
            assert run.returncode == 0, run.stdout + run.stderr
            assert all(c["path"] == "/api/actions/preview" for c in calls if c["method"] == "POST")
        finally:
            server.shutdown()
            server.server_close()
            worker.join(timeout=5)
