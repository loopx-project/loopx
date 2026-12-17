"""Goal review policy via packaged Workbench, real Core/SQLite, isolated synthetic relay."""
import importlib
import json
from pathlib import Path
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest

from loopx.agent_registry import load_goal_from_registry
from loopx.configure_goal import configure_goal
from loopx.capabilities.periodic_report.goal_configuration import configuration_summary
from loopx.capabilities.pr_review_queue.goal_configuration import configuration_summary as review_summary
from loopx.chat_server import ChatHTTPServer, ChatRequestHandler

ROOT = Path(__file__).resolve().parents[5]
sys.path.insert(0, str(ROOT / "tests"))
steward = importlib.import_module("test_native_steward_private").steward
configured_local_report = importlib.import_module("test_native_steward_reports").configured_local_report


@pytest.mark.parametrize("remote", [False, True])
def test_packaged_review_policy(steward, tmp_path, monkeypatch, remote):
    store, runtime, _, transport, _, capture, _ = steward
    session, _, _, _ = configured_local_report(steward, tmp_path, monkeypatch, start_date="2099-01-01", review_required=True)
    goal_id = session["goal_id"]
    original = {"owner_logins": ["synthetic-owner"], "repositories": ["sample/project"],
                "agent_orders": {session["managed_agent_id"]: "reverse"}}
    assert configure_goal(registry_path=runtime.registry_path, goal_id=goal_id,
                          pull_request_review_configuration=original, execute=True)["ok"]
    report = configuration_summary(load_goal_from_registry(runtime.registry_path, goal_id))
    other = [row for row in json.loads(runtime.registry_path.read_text())["goals"] if row["id"] != goal_id]
    capture_before = capture.read_bytes() if capture.exists() else b""
    calls, modes = [], {"mismatch": False, "partial": False}

    class Handler(ChatRequestHandler):
        def do_GET(self):
            if self.path.startswith("/status.json"):
                self._send_json({"served_at": "2026-12-14T00:00:00Z", "run_history": {"goals": [{
                    "id": goal_id, "display_name": "Review a synthetic project", "status": "active",
                    "activation_state": "active", "registered_agents": [session["managed_agent_id"]]}]}})
                return
            if self.path == "/fixture/inspect":
                self._send_json({"calls": calls, "configuration": review_summary(load_goal_from_registry(runtime.registry_path, goal_id))})
                return
            if "/goal-configuration" in self.path:
                calls.append({"method": "GET", "path": self.path})
            super().do_GET()

        def do_POST(self):
            if self.path == "/fixture/control":
                command = self._read_json()["command"]
                if command == "conflict":
                    assert configure_goal(registry_path=runtime.registry_path, goal_id=goal_id,
                        pull_request_review_configuration={**original, "wait_for_ci": True, "review_order": "reverse"}, execute=True)["ok"]
                elif command == "simple":
                    assert configure_goal(registry_path=runtime.registry_path, goal_id=goal_id,
                        clear_pull_request_review_configuration=True, execute=True)["ok"]
                    assert configure_goal(registry_path=runtime.registry_path, goal_id=goal_id,
                        pull_request_review_configuration={"wait_for_ci": False, "review_order": "reverse"}, execute=True)["ok"]
                elif command == "partial":
                    modes["partial"] = True
                elif command == "reset":
                    assert configure_goal(registry_path=runtime.registry_path, goal_id=goal_id,
                        clear_pull_request_review_configuration=True, execute=True)["ok"]
                    modes.update(partial=False, mismatch=False)
                    assert configure_goal(registry_path=runtime.registry_path, goal_id=goal_id,
                        pull_request_review_configuration=original, execute=True)["ok"]
                else:
                    raise ValueError(command)
                self._send_json({"ok": True})
                return
            if "/goal-configuration" in self.path:
                calls.append({"method": "POST", "path": self.path})
            super().do_POST()

        def _goal_configuration_writer(self):
            writer = super()._goal_configuration_writer()
            def write(**kwargs):
                result = writer(**kwargs)
                if kwargs.get("execute") and modes["partial"]:
                    modes["mismatch"] = True
                return result
            return write

        def _read_public_goal_configuration(self, *args, **kwargs):
            read = super()._read_public_goal_configuration(*args, **kwargs)
            if modes["mismatch"]:
                for entry in read["capability_catalog"]["capabilities"]:
                    if entry["capability_id"] == "pull_request_review":
                        entry["current"] = {"wait_for_ci": True, "review_order": "forward"}
            return read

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
    manifest.write_text(json.dumps({"origin": f"http://127.0.0.1:{server.server_port}", "goalId": goal_id, "remote": remote}))
    try:
        result = subprocess.run(["node", "apps/workbench/packages/e2e/test/review-policy.mjs", str(manifest)], cwd=ROOT,
                                capture_output=True, text=True, timeout=240)
        assert result.returncode == 0, result.stdout + result.stderr
        print(result.stdout)
        assert configuration_summary(load_goal_from_registry(runtime.registry_path, goal_id)) == report
        assert [row for row in json.loads(runtime.registry_path.read_text())["goals"] if row["id"] != goal_id] == other
        captured = capture.read_bytes() if capture.exists() else b""
        assert captured.startswith(capture_before)
        # The existing Steward landing page may initialize its fake host when
        # changing machines. Initialization is not a model turn or Goal activation.
        appended = [json.loads(line) for line in captured[len(capture_before):].splitlines()]
        assert all(row.get("method") in {"initialize", "initialized", "thread/start", "thread/name/set"}
                   for row in appended), "policy UI must not start a model turn or activate a Goal"
    finally:
        server.shutdown()
        del server.runtime_controller
        server.server_close()
        thread.join(timeout=5)
