"""Packaged Workbench + real Core/typed quota owner; synthetic Goals and relay only."""
import importlib
import json
from pathlib import Path
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest

from loopx.agent_registry import load_goal_from_registry
from loopx.capabilities.periodic_report.goal_configuration import configuration_summary
from loopx.chat.server import ChatHTTPServer, ChatRequestHandler
from loopx.control_plane.effect_runtime import effect_runtime_result
from loopx.extensions.lark.cli_resolution import LarkCliResolution

ROOT = Path(__file__).resolve().parents[5]
sys.path.insert(0, str(ROOT / "tests"))
steward = importlib.import_module("test_native_steward_private").steward
configured_local_report = importlib.import_module("test_native_steward_reports").configured_local_report


@pytest.mark.parametrize("remote,script", [(False, "automation-cadence.mjs"), (True, "automation-cadence.mjs"), (False, "automation-cadence-context.mjs")])
def test_packaged_goal_cadence(steward, tmp_path, monkeypatch, remote, script):
    store, runtime, _, transport, *_ = steward
    session, _, _, _ = configured_local_report(steward, tmp_path, monkeypatch, start_date="2099-01-01", review_required=True)
    goal_id = session["goal_id"]
    report = configuration_summary(load_goal_from_registry(runtime.registry_path, goal_id))
    registry_before = runtime.registry_path.read_bytes()
    calls = []

    def owner(goal=goal_id, agent=None, **change):
        return effect_runtime_result("quota.automation_cadence.manage", {
            "runtime_root": str(runtime.coordination_runtime_root), "goal_id": goal,
            "agent_id": agent, "automation_id": None, "operation": "configure" if change else "read",
            **change,
        }, retry_safe=not change)

    def configure(goal=goal_id, agent=None, minutes=240):
        return owner(goal, agent, min_interval_minutes=minutes, expected_revision=owner(goal)["configuration_revision"],
                     owner_reference="Synthetic owner request", approve_reduction=True, execute=True)

    configure(agent="synthetic-agent", minutes=240)
    configure(goal="other-synthetic-goal", minutes=720)
    other_before = owner("other-synthetic-goal")

    class Handler(ChatRequestHandler):
        def do_GET(self):
            if self.path.startswith("/status.json"):
                self._send_json({"served_at": "2026-12-12T00:00:00Z", "run_history": {"goals": [{
                    "id": goal_id, "display_name": "Synthetic cadence Goal", "status": "active",
                    "activation_state": "active", "registered_agents": [session["managed_agent_id"]]}]}})
                return
            if self.path == "/fixture/inspect":
                self._send_json({"cadence": owner(), "agent": owner(agent="synthetic-agent"), "calls": calls})
                return
            if "/automation-cadence" in self.path:
                calls.append({"method": "GET", "path": self.path})
            super().do_GET()

        def do_POST(self):
            if self.path == "/fixture/conflict":
                configure(minutes=45)
                self._send_json({"ok": True})
                return
            calls.append({"method": "POST", "path": self.path})
            super().do_POST()

    server = ChatHTTPServer(("127.0.0.1", 0), Handler)
    server.chat_store, server.runtime_controller = store, runtime
    server.runtime_root, server.registry_path = runtime.coordination_runtime_root, runtime.registry_path
    server.runtime_root_override = store.root.parent
    server.lark_cli_resolution = LarkCliResolution(
        command=None, available=False, source="missing", version=None, error_code="lark_cli_not_installed",
    )
    server.action_service = transport.core.actions
    server.lark_goal_topic_runtime = SimpleNamespace(health_snapshot=lambda: {}, close=lambda: None)
    server.lark_private_conversations = transport
    server.selected_goal_id, server.scan_roots, server.limit, server.verbose = None, [], 10, False
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    manifest = tmp_path / "fixture.json"
    manifest.write_text(json.dumps({"origin": f"http://127.0.0.1:{server.server_port}", "goalId": goal_id, "remote": remote}))
    try:
        run = subprocess.run(["node", f"apps/workbench/packages/e2e/test/{script}", str(manifest)], cwd=ROOT, capture_output=True, text=True, timeout=240)
        assert run.returncode == 0, run.stdout + run.stderr
        assert configuration_summary(load_goal_from_registry(runtime.registry_path, goal_id)) == report
        assert runtime.registry_path.read_bytes() == registry_before
        assert owner("other-synthetic-goal") == other_before
        assert owner(agent="synthetic-agent")["min_interval_minutes"] == 240
        # Navigating to the existing Manager resumes an empty session; no turn is sent.
        assert all(c["path"] in ("/api/chat/automation-cadence/preview", "/api/chat/automation-cadence/apply", "/api/chat/sessions")
                   for c in calls if c["method"] == "POST"), sorted({c["path"] for c in calls if c["method"] == "POST"})
    finally:
        server.shutdown()
        del server.runtime_controller
        server.server_close()
        thread.join(timeout=5)
