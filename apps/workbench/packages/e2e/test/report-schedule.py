"""Explicit packaged integration: real managed SQLite Goal/Core configuration, synthetic hosts only."""
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime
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

ROOT = Path(__file__).resolve().parents[5]
sys.path.insert(0, str(ROOT / "tests"))
steward = importlib.import_module("test_native_steward_private").steward
configured_local_report = importlib.import_module("test_native_steward_reports").configured_local_report
setup_task = importlib.import_module("test_managed_session_calendar_tasks").setup_task


@pytest.mark.parametrize("kind,remote", [("report", False), ("task", False), ("report", True), ("weekday", False), ("weekday", True)])
def test_packaged_report_schedule(steward, tmp_path, monkeypatch, kind, remote):
    from loopx.chat_server import ChatHTTPServer, ChatRequestHandler
    import loopx.capabilities.native_chat.steward_reports as owner
    store, runtime, _, transport, *_ = steward
    if kind in ("report", "weekday"):
        session, _, config, _ = configured_local_report(steward, tmp_path, monkeypatch, start_date="2001-01-01" if kind == "weekday" else "2099-01-01", review_required=True)
        goal_id = session["goal_id"]
    else:
        session, actor, _, _, _, config = setup_task(steward, tmp_path, monkeypatch, "sqlite")
        goal_id = actor["goal_id"]
        assert configure_goal(registry_path=runtime.registry_path, goal_id=goal_id, periodic_report_configuration=config, execute=True)["ok"]
    original = deepcopy(config)
    other_goals = [g for g in json.loads(runtime.registry_path.read_text())["goals"] if g["id"] != goal_id]
    calls = []
    mode = {"partial": False, "mismatch": False, "pending": False}
    guard = owner.session_report_configuration_guard

    @contextmanager
    def pending_control(*args, **kwargs):
        if mode["pending"]:
            raise owner.PendingStewardReportError("The original frozen report still requires verified delivery.")
        with guard(*args, **kwargs) as value:
            yield value
    monkeypatch.setattr(owner, "session_report_configuration_guard", pending_control)

    class Handler(ChatRequestHandler):
        def do_GET(self):
            if self.path.startswith("/status.json"):
                self._send_json({"served_at": "2026-12-08T00:00:00Z", "run_history": {"goals": [{
                    "id": goal_id, "display_name": "Synthetic reporting Goal", "status": "active",
                    "activation_state": "active", "registered_agents": [session["managed_agent_id"]]}]}})
                return
            if self.path.startswith("/fixture/inspect"):
                current = configuration_summary(load_goal_from_registry(runtime.registry_path, goal_id))
                from loopx.capabilities.periodic_report.cadence import report_cadence_next_due_at
                self._send_json({"configuration": current, "calls": calls,
                    "next_due": report_cadence_next_due_at(current["schedule"], now=datetime.fromisoformat("2026-12-18T15:00:00+08:00")) if kind == "weekday" else None})
                return
            if "/goal-configuration" in self.path:
                calls.append({"method": "GET", "path": self.path})
            super().do_GET()

        def do_POST(self):
            if self.path == "/fixture/control":
                command = self._read_json()["command"]
                if command == "conflict":
                    current = configuration_summary(load_goal_from_registry(runtime.registry_path, goal_id))
                    current["schedule"]["rrule"] = "FREQ=DAILY;BYHOUR=11;BYMINUTE=0"
                    assert configure_goal(registry_path=runtime.registry_path, goal_id=goal_id, periodic_report_configuration=current, execute=True)["ok"]
                elif command in ("partial", "pending"):
                    mode[command] = True
                elif command == "recover":
                    mode.update(partial=False, mismatch=False, pending=False)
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
                if kwargs.get("execute") and mode["partial"]:
                    mode["mismatch"] = True
                return result
            return write

        def _read_public_goal_configuration(self, *args, **kwargs):
            read = super()._read_public_goal_configuration(*args, **kwargs)
            if mode["mismatch"]:
                for entry in read["capability_catalog"]["capabilities"]:
                    if entry["capability_id"] == "periodic_report":
                        entry["current"] = {"enabled": False}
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
    manifest.write_text(json.dumps({"origin": f"http://127.0.0.1:{server.server_port}", "goalId": goal_id, "kind": kind, "remote": remote}))
    try:
        run = subprocess.run(["node", "apps/workbench/packages/e2e/test/report-schedule.mjs", str(manifest)], cwd=ROOT, capture_output=True, text=True, timeout=240)
        assert run.returncode == 0, run.stdout + run.stderr
        current = configuration_summary(load_goal_from_registry(runtime.registry_path, goal_id))
        if kind == "task":
            assert current == original
        else:
            assert {k: v for k, v in current.items() if k != "schedule"} == {k: v for k, v in original.items() if k != "schedule"}
            assert current["schedule"]["schedule_id"] == original["schedule"]["schedule_id"]
        assert [g for g in json.loads(runtime.registry_path.read_text())["goals"] if g["id"] != goal_id] == other_goals
    finally:
        server.shutdown()
        del server.runtime_controller
        server.server_close()
        thread.join(timeout=5)
