"""HTTP tests for extended Todo creation, canonical detail metadata and archive updates."""

from __future__ import annotations

from http.client import HTTPConnection
import json
from pathlib import Path
import threading

from loopx.chat_action_store import ChatActionStore
from loopx.chat_actions import ChatActionService
from loopx.chat_server import ChatHTTPServer, ChatRequestHandler
from loopx.control_plane.coordination.local_authority import read_canonical_todos_if_promoted
from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
from loopx.control_plane.todos.mutation_api import complete_goal_todo
from tests.control_plane.canonical_authority_fixture import (
    initialize_canonical_authority,
    isolate_sqlite_runtime,
)


SEED_TODO_ID = "todo_001122334455"


def _start_chat_server(tmp_path: Path, monkeypatch):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project = tmp_path / "project"
    registry = project / ".loopx" / "registry.json"
    runtime = project / ".loopx" / "runtime"
    registry.parent.mkdir(parents=True)
    state_file = project / "state.md"
    state_file.write_text(
        "# Governance Goal\n\n## User Todo\n\n## Agent Todo\n\n## Completed Work Archive\n",
        encoding="utf-8",
    )
    registry.write_text(
        json.dumps(
            {
                "common_runtime_root": ".loopx/runtime",
                "goals": [
                    {
                        "id": "gov-goal",
                        "repo": str(project),
                        "state_file": "state.md",
                        "coordination": {"registered_agents": ["codex", "claude-code"]},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    initialize_canonical_authority(
        runtime,
        "gov-goal",
        build_todo_runtime_shadow_projection(
            goal_id="gov-goal",
            handoff_mode="soft_claim",
            todos=[
                {
                    "schema_version": "todo_item_v0",
                    "todo_id": SEED_TODO_ID,
                    "index": 1,
                    "role": "agent",
                    "status": "open",
                    "done": False,
                    "archive_state": "active",
                    "text": "[P1] Seed prerequisite task",
                    "title": "Seed prerequisite task",
                    "source_section": "Agent Todo",
                    "claimed_by": "codex",
                    "task_class": "advancement_task",
                    "priority": "P1",
                }
            ],
        ),
        state_path=state_file,
        provider="file",
    )

    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.registry_path = registry
    server.runtime_root_override = str(runtime)
    server.verbose = False
    server.action_service = ChatActionService(
        store=ChatActionStore(runtime / "chat" / "actions"),
        registry_path=registry,
        runtime_root_override=str(runtime),
    )
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    conn = HTTPConnection(*server.server_address, timeout=30)
    return server, worker, conn, registry, runtime


def _request(conn: HTTPConnection, method: str, path: str, body: dict | None = None):
    headers = {"Content-Type": "application/json"} if body is not None else {}
    conn.request(method, path, json.dumps(body) if body is not None else None, headers)
    resp = conn.getresponse()
    return resp.status, json.loads(resp.read())


def test_reviewed_todo_create_supports_role_priority_owner_and_dependency(tmp_path, monkeypatch):
    server, worker, conn, _, runtime = _start_chat_server(tmp_path, monkeypatch)
    try:
        # Agent todo with priority, claimed_by and prerequisite resume_when
        draft = {
            "goal_id": "gov-goal",
            "text": "Implement inspector view",
            "role": "agent",
            "priority": "P1",
            "claimed_by": "codex",
            "resume_when": f"todo_done:{SEED_TODO_ID}",
        }
        status, preview = _request(conn, "POST", "/api/chat/todo/dry-run", draft)
        assert status == 200 and preview["dry_run"] is True and preview["applied"] is False, preview
        assert preview["todo"]["priority"] == "P1"
        assert preview["todo"]["claimed_by"] == "codex"
        assert preview["todo"]["resume_when"] == f"todo_done:{SEED_TODO_ID}"
        preview_id = preview["preview_id"]
        assert preview_id

        # Applying with tampered priority must be rejected
        bad_status, _ = _request(
            conn,
            "POST",
            "/api/chat/todo/apply",
            {**draft, "priority": "P0", "preview_id": preview_id},
        )
        assert bad_status == 409

        # Applying exact preview succeeds
        status, applied = _request(
            conn,
            "POST",
            "/api/chat/todo/apply",
            {**draft, "preview_id": preview_id},
        )
        assert status == 200 and applied["applied"] is True and applied["added"] is True, applied
        agent_todo_id = applied["todo"]["todo_id"]

        # Exact detail returns public metadata without internal paths
        status, detail = _request(
            conn,
            "GET",
            f"/api/chat/todo/detail?goal_id=gov-goal&todo_id={agent_todo_id}",
        )
        assert status == 200, detail
        assert detail["role"] == "agent"
        assert detail["priority"] == "P1"
        assert detail["claimed_by"] == "codex"
        assert detail["resume_when"] == f"todo_done:{SEED_TODO_ID}"
        assert "state_file" not in detail
        assert "authority_read" not in detail

        # User todo creation + role-less detail lookup fallback
        user_draft = {
            "goal_id": "gov-goal",
            "text": "Approve release scope",
            "role": "user",
            "priority": "P0",
            "unblocks_todo_id": SEED_TODO_ID,
        }
        status, user_preview = _request(conn, "POST", "/api/chat/todo/dry-run", user_draft)
        assert status == 200 and user_preview["todo"]["role"] == "user", user_preview
        status, user_applied = _request(
            conn,
            "POST",
            "/api/chat/todo/apply",
            {**user_draft, "preview_id": user_preview["preview_id"]},
        )
        assert status == 200 and user_applied["applied"] is True, user_applied
        user_todo_id = user_applied["todo"]["todo_id"]

        status, user_detail = _request(
            conn,
            "GET",
            f"/api/chat/todo/detail?goal_id=gov-goal&todo_id={user_todo_id}",
        )
        assert status == 200 and user_detail["role"] == "user", user_detail
        assert user_detail["priority"] == "P0"
        assert user_detail["unblocks_todo_id"] == SEED_TODO_ID

        # Invalid role rejected
        bad_role, _ = _request(
            conn, "POST", "/api/chat/todo/dry-run", {"goal_id": "gov-goal", "text": "x", "role": "admin"}
        )
        assert bad_role == 400

        saved = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="gov-goal")
        assert any(t["todo_id"] == agent_todo_id and t["claimed_by"] == "codex" for t in saved["todos"])
        assert any(t["todo_id"] == user_todo_id and t["role"] == "user" for t in saved["todos"])
    finally:
        conn.close()
        server.shutdown()
        server.server_close()
        worker.join()


def test_todo_update_archive_rejects_open_and_archives_completed_todo(tmp_path, monkeypatch):
    server, worker, conn, registry, runtime = _start_chat_server(tmp_path, monkeypatch)
    try:
        # Open todo cannot be archived
        status, rejected = _request(
            conn,
            "POST",
            "/api/actions/preview",
            {
                "action_kind": "todo.update",
                "summary": "Archive open task",
                "context": {"kind": "goal", "goal_id": "gov-goal"},
                "normalized_parameters": {
                    "goal_id": "gov-goal",
                    "todo_id": SEED_TODO_ID,
                    "operation": "archive",
                    "role": "agent",
                },
                "idempotency_key": "archive-open-1",
            },
        )
        assert status == 400, rejected

        # Complete SEED_TODO_ID then archive it through preview -> apply
        complete_goal_todo(
            registry_path=registry,
            runtime_root_arg=str(runtime),
            goal_id="gov-goal",
            todo_id=SEED_TODO_ID,
            agent_id="codex",
            no_followup=True,
        )
        status, preview = _request(
            conn,
            "POST",
            "/api/actions/preview",
            {
                "action_kind": "todo.update",
                "summary": f"Archive completed task {SEED_TODO_ID}",
                "context": {"kind": "goal", "goal_id": "gov-goal"},
                "normalized_parameters": {
                    "goal_id": "gov-goal",
                    "todo_id": SEED_TODO_ID,
                    "operation": "archive",
                    "role": "agent",
                },
                "idempotency_key": "archive-done-1",
            },
        )
        assert status == 201, preview
        proposal_id = preview["proposal"]["proposal_id"]

        status, applied = _request(conn, "POST", f"/api/actions/{proposal_id}/apply", {})
        assert status == 200 and applied["proposal"]["status"] == "applied", applied
        assert applied["proposal"]["receipt"]["outcome"] == "todo_archived"

        saved = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="gov-goal")
        row = next(t for t in saved["todos"] if t["todo_id"] == SEED_TODO_ID)
        assert row["archive_state"] == "archive"
    finally:
        conn.close()
        server.shutdown()
        server.server_close()
        worker.join()
