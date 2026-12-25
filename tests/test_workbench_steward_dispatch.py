"""End-to-end Python Steward Slice 1 (dispatch & control) tests over AF_UNIX Workbench socket."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import socketserver
import threading
from typing import Any

import pytest

from loopx.capabilities.manager_context.inspection import (
    ManagerInspection,
    STEWARD_ACTION_TOOL_NAMES,
    STEWARD_AGENT_INTERRUPT_TOOL_NAME,
    STEWARD_AGENT_SEND_TOOL_NAME,
    STEWARD_CONCERN_CREATE_TOOL_NAME,
    STEWARD_CONCERN_LIST_TOOL_NAME,
    STEWARD_CONCERN_REPORT_TOOL_NAME,
    STEWARD_FOLLOWUP_CANCEL_TOOL_NAME,
    STEWARD_FOLLOWUP_LIST_TOOL_NAME,
    STEWARD_FOLLOWUP_SCHEDULE_TOOL_NAME,
    STEWARD_LEDGER_TOOLS,
    STEWARD_MEMORY_LIST_TOOL_NAME,
    STEWARD_MEMORY_RECORD_TOOL_NAME,
    STEWARD_PLAN_APPROVE_TOOL_NAME,
    STEWARD_PLAN_REJECT_TOOL_NAME,
    STEWARD_SESSION_HANDOFF_TOOL_NAME,
    STEWARD_SUPERVISION_STATUS_TOOL_NAME,
    STEWARD_SUPERVISION_TICK_TOOL_NAME,
    STEWARD_TASK_LIST_TOOL_NAME,
    STEWARD_TASK_PLAN_TOOL_NAME,
    STEWARD_TASK_REVIEW_TOOL_NAME,
    STEWARD_TASK_REVIEWS_LIST_TOOL_NAME,
    STEWARD_WORKBENCH_TOOLS,
)
from loopx.capabilities.manager_context.workbench_ledger import (
    WORKBENCH_STEWARD_CREDENTIAL_ENV,
)


class _UnixStreamServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


def _start_fake_dispatch_socket(sock_dir: Path, expected_token: str):
    socket_path = sock_dir / "calli.sock"
    calls: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:  # noqa: N802
            auth = self.headers.get("Authorization", "")
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            calls.append({"auth": auth, "payload": payload})
            if auth != f"Bearer {expected_token}":
                self._send(403, {"ok": False, "error": "unauthorized_caller_role"})
                return

            method = payload.get("method")
            params = payload.get("params") or {}
            if method == "steward_task_plan":
                self._send(
                    200,
                    {
                        "ok": True,
                        "result": {
                            "planId": "plan_abc123",
                            "status": "started",
                            "requiresApproval": False,
                            "tasks": [
                                {
                                    "id": "task_1",
                                    "threadId": "th-1",
                                    "status": "running",
                                    "doneWhen": params["tasks"][0].get("done_when", []),
                                }
                            ],
                        },
                    },
                )
            elif method == "steward_session_handoff":
                if params.get("expected_last_turn_id") == "stale":
                    self._send(409, {"ok": False, "error": "user_intervened"})
                    return
                self._send(
                    200,
                    {
                        "ok": True,
                        "result": {"mode": params.get("mode"), "threadId": "th-2", "turnId": "turn-9", "imported": False},
                    },
                )
            elif method == "steward_agent_send":
                if params.get("expectedLastTurnId") == "stale":
                    self._send(409, {"ok": False, "error": "user_intervened"})
                    return
                self._send(200, {"ok": True, "result": {"threadId": params["threadId"], "turnId": "turn-10"}})
            elif method == "steward_agent_interrupt":
                self._send(
                    200,
                    {
                        "ok": True,
                        "result": {
                            "threadId": params["threadId"],
                            "wasRunning": True,
                            "dequeuedTaskId": "task_next",
                        },
                    },
                )
            elif method == "steward_task_list":
                self._send(200, {"ok": True, "result": {"tasks": [{"id": "task_1", "status": "running"}]}})
            elif method == "steward_plan_approve":
                self._send(200, {"ok": True, "result": {"id": params["id"], "tasks": [{"id": "task_1", "status": "running"}]}})
            elif method == "steward_plan_reject":
                self._send(200, {"ok": True, "result": {"id": params["id"], "cancelledCount": 1}})
            elif method == "steward_concern_create":
                self._send(200, {"ok": True, "result": {"id": "concern_1", "status": "open", "title": params["title"]}})
            elif method == "steward_concern_report":
                self._send(200, {"ok": True, "result": {"id": params["id"], "status": "reported", "reportText": params["summary"]}})
            elif method == "steward_concern_list":
                self._send(200, {"ok": True, "result": {"concerns": [{"id": "concern_1", "status": "reported"}]}})
            elif method == "steward_followup_schedule":
                self._send(200, {"ok": True, "result": {"id": "followup_1", "status": "scheduled", "prompt": params["prompt"]}})
            elif method == "steward_followup_list":
                self._send(200, {"ok": True, "result": {"followups": [{"id": "followup_1", "status": "scheduled"}]}})
            elif method == "steward_followup_cancel":
                self._send(200, {"ok": True, "result": {"id": params["id"], "status": "cancelled"}})
            elif method == "steward_supervision_status":
                self._send(200, {"ok": True, "result": {"enabled": True, "activeAlerts": [], "escalatedReviews": []}})
            elif method == "steward_supervision_tick":
                self._send(200, {"ok": True, "result": {"checkedAt": "2026-12-01T12:00:00Z", "reviewsRun": 1}})
            elif method == "steward_task_review":
                self._send(200, {"ok": True, "result": {"id": "review_1", "taskId": params["task_id"], "verdict": "accepted"}})
            elif method == "steward_task_reviews_list":
                self._send(200, {"ok": True, "result": {"reviews": [{"id": "review_1", "verdict": "accepted"}]}})
            elif method == "steward_memory_record":
                self._send(200, {"ok": True, "result": {"deduplicated": False, "entry": {"id": "mem_1", "kind": params["kind"]}}})
            elif method == "steward_memory_list":
                self._send(200, {"ok": True, "result": {"entries": [{"id": "mem_1", "kind": "pitfall"}]}})
            else:
                self._send(400, {"ok": False, "error": f"unsupported:{method}"})

        def _send(self, code: int, body_obj: dict[str, Any]) -> None:
            body = json.dumps(body_obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = _UnixStreamServer(str(socket_path), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, socket_path, calls


def _make_inspector(tmp_path: Path, *, owner_scope: bool = True, scope: str = "owner_portfolio"):
    records: list[dict[str, Any]] = []
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"goals": [{"id": "alpha"}]}), encoding="utf-8")
    inspector = ManagerInspection(
        context={"snapshot_id": "snap-1", "scope": scope, "goals": [{"goal_id": "alpha"}]},
        registry_path=registry,
        runtime_root=tmp_path,
        owner_scope=owner_scope,
        scope_valid=lambda: True,
        record=records.append,
    )
    return inspector, records


def test_private_owner_steward_dispatches_controls_and_surfaces_409_conflict(monkeypatch, tmp_path):
    sock_dir = Path("/tmp") / f"wb-dispatch-{os.getpid()}"
    sock_dir.mkdir(parents=True, exist_ok=True)
    server, socket_path, calls = _start_fake_dispatch_socket(sock_dir, "sup-secret")
    cred_path = tmp_path / "credential.json"
    cred_path.write_text(json.dumps({"socketPath": str(socket_path), "token": "sup-secret"}), encoding="utf-8")
    os.chmod(cred_path, 0o600)
    monkeypatch.setenv(WORKBENCH_STEWARD_CREDENTIAL_ENV, str(cred_path))

    try:
        inspector, records = _make_inspector(tmp_path, owner_scope=True, scope="owner_portfolio")

        planned = inspector.read(
            STEWARD_TASK_PLAN_TOOL_NAME,
            {
                "tasks": [
                    {
                        "title": "Fix bug",
                        "objective": "Patch race condition",
                        "done_when": ["pytest passes"],
                    }
                ]
            },
        )
        assert planned["ok"] is True
        assert planned["planId"] == "plan_abc123"
        assert planned["status"] == "started"

        handoff = inspector.read(
            STEWARD_SESSION_HANDOFF_TOOL_NAME,
            {"mode": "continue", "target_kind": "workbench_thread", "target_id": "th-2", "message": "keep going"},
        )
        assert handoff["ok"] is True
        assert handoff["turnId"] == "turn-9"

        conflict = inspector.read(
            STEWARD_AGENT_SEND_TOOL_NAME,
            {"thread_id": "th-2", "message": "follow up", "expected_last_turn_id": "stale"},
        )
        assert conflict["ok"] is False
        assert conflict["status_code"] == 409
        assert conflict["error"] == "user_intervened"

        interrupted = inspector.read(STEWARD_AGENT_INTERRUPT_TOOL_NAME, {"thread_id": "th-1"})
        assert interrupted["ok"] is True
        assert interrupted["dequeuedTaskId"] == "task_next"

        listed = inspector.read(
            STEWARD_TASK_LIST_TOOL_NAME,
            {
                "status": "running",
                "delegation_request_id": "a" * 64,
                "delegation_revision": 2,
                "limit": 10,
            },
        )
        assert listed["ok"] is True
        assert listed["tasks"][0]["id"] == "task_1"
        assert calls[-1]["payload"]["params"]["delegationRequestId"] == "a" * 64
        assert calls[-1]["payload"]["params"]["delegationRevision"] == 2

        approved = inspector.read(STEWARD_PLAN_APPROVE_TOOL_NAME, {"id": "plan_abc123"})
        assert approved["ok"] is True

        rejected = inspector.read(STEWARD_PLAN_REJECT_TOOL_NAME, {"id": "plan_abc123", "reason": "skip"})
        assert rejected["ok"] is True
        assert rejected["cancelledCount"] == 1

        c_new = inspector.read(STEWARD_CONCERN_CREATE_TOOL_NAME, {"title": "盯导出测试"})
        assert c_new["ok"] is True and c_new["status"] == "open"
        c_rep = inspector.read(STEWARD_CONCERN_REPORT_TOOL_NAME, {"id": "concern_1", "summary": "14/14 passed"})
        assert c_rep["ok"] is True and c_rep["status"] == "reported"
        c_list = inspector.read(STEWARD_CONCERN_LIST_TOOL_NAME, {"status": "reported"})
        assert c_list["ok"] is True and len(c_list["concerns"]) == 1

        f_new = inspector.read(STEWARD_FOLLOWUP_SCHEDULE_TOOL_NAME, {"prompt": "check CI", "after_minutes": 15})
        assert f_new["ok"] is True and f_new["status"] == "scheduled"
        f_list = inspector.read(STEWARD_FOLLOWUP_LIST_TOOL_NAME, {})
        assert f_list["ok"] is True and len(f_list["followups"]) == 1
        f_cancel = inspector.read(STEWARD_FOLLOWUP_CANCEL_TOOL_NAME, {"id": "followup_1"})
        assert f_cancel["ok"] is True and f_cancel["status"] == "cancelled"

        sup_status = inspector.read(STEWARD_SUPERVISION_STATUS_TOOL_NAME, {})
        assert sup_status["ok"] is True and sup_status["enabled"] is True
        sup_tick = inspector.read(STEWARD_SUPERVISION_TICK_TOOL_NAME, {})
        assert sup_tick["ok"] is True and sup_tick["reviewsRun"] == 1
        reviewed = inspector.read(
            STEWARD_TASK_REVIEW_TOOL_NAME,
            {"task_id": "task_1", "expected_last_turn_id": "turn_1", "verdict": "accepted"},
        )
        assert calls[-1]["payload"]["params"]["expected_last_turn_id"] == "turn_1"
        assert reviewed["ok"] is True and reviewed["verdict"] == "accepted"
        rev_list = inspector.read(STEWARD_TASK_REVIEWS_LIST_TOOL_NAME, {"task_id": "task_1"})
        assert rev_list["ok"] is True and len(rev_list["reviews"]) == 1
        mem_rec = inspector.read(
            STEWARD_MEMORY_RECORD_TOOL_NAME,
            {"project_root": "/repo/app", "kind": "pitfall", "summary": "Needs local redis"},
        )
        assert mem_rec["ok"] is True and mem_rec["entry"]["kind"] == "pitfall"
        mem_list = inspector.read(STEWARD_MEMORY_LIST_TOOL_NAME, {"project_root": "/repo/app"})
        assert mem_list["ok"] is True and len(mem_list["entries"]) == 1

        assert len(calls) == 19
        assert len(records) == 19
        assert len(STEWARD_WORKBENCH_TOOLS) == len(STEWARD_LEDGER_TOOLS) + len(STEWARD_ACTION_TOOL_NAMES)
    finally:
        server.shutdown()
        server.server_close()
        if socket_path.exists():
            socket_path.unlink()
        sock_dir.rmdir()


@pytest.mark.parametrize(
    "owner_scope, scope",
    [
        (False, "external_audience"),
        (True, "owner_goal"),
        (False, "owner_goal"),
    ],
)
def test_steward_action_tools_fail_closed_outside_private_owner_scope(monkeypatch, tmp_path, owner_scope, scope):
    monkeypatch.setenv(WORKBENCH_STEWARD_CREDENTIAL_ENV, str(tmp_path / "never-opened.json"))
    inspector, records = _make_inspector(tmp_path, owner_scope=owner_scope, scope=scope)
    for tool_name, args in [
        (STEWARD_TASK_PLAN_TOOL_NAME, {"tasks": [{"title": "x", "objective": "y"}]}),
        (STEWARD_SESSION_HANDOFF_TOOL_NAME, {"mode": "spawn", "objective": "y"}),
        (STEWARD_AGENT_SEND_TOOL_NAME, {"thread_id": "th-1", "message": "hi"}),
        (STEWARD_AGENT_INTERRUPT_TOOL_NAME, {"thread_id": "th-1"}),
        (STEWARD_PLAN_APPROVE_TOOL_NAME, {"id": "plan_1"}),
        (STEWARD_PLAN_REJECT_TOOL_NAME, {"id": "plan_1"}),
        (STEWARD_SUPERVISION_STATUS_TOOL_NAME, {}),
        (STEWARD_SUPERVISION_TICK_TOOL_NAME, {}),
        (STEWARD_TASK_REVIEW_TOOL_NAME, {"task_id": "task_1"}),
        (STEWARD_MEMORY_RECORD_TOOL_NAME, {"project_root": "/repo", "kind": "pitfall", "summary": "x"}),
    ]:
        res = inspector.read(tool_name, args)
        assert res == {"ok": False, "error": "workbench_sessions_require_private_owner_scope"}
    assert not records


def test_offline_workbench_action_fails_closed_and_invalid_arguments_report_repairs(monkeypatch, tmp_path):
    monkeypatch.delenv(WORKBENCH_STEWARD_CREDENTIAL_ENV, raising=False)
    monkeypatch.delenv("LOOPX_WORKBENCH_DATA_DIR", raising=False)
    monkeypatch.delenv("LOOCHAT_DATA_DIR", raising=False)
    monkeypatch.delenv("WORKBENCH_STATE_DIR", raising=False)
    inspector, records = _make_inspector(tmp_path, owner_scope=True, scope="owner_portfolio")

    offline = inspector.read(STEWARD_AGENT_INTERRUPT_TOOL_NAME, {"thread_id": "th-1"})
    assert offline["ok"] is False
    assert offline["available"] is False
    assert offline["error"] == "workbench_steward_socket_unconfigured"

    bad = inspector.read(STEWARD_TASK_PLAN_TOOL_NAME, {"tasks": [], "require_approval": "yes", "bogus": 1})
    assert bad["ok"] is False
    assert bad["error"] == "invalid_arguments"
    assert "unknown_argument:bogus" in bad["rejected_arguments"]
    assert "tasks:must_have_at_least_1_items" in bad["rejected_arguments"]
    assert "require_approval:must_be_a_boolean" in bad["rejected_arguments"]
    assert len(records) == 1
