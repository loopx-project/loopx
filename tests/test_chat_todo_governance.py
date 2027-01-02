"""HTTP tests for extended Todo creation, canonical detail metadata and archive updates."""

from __future__ import annotations

from http.client import HTTPConnection
import json
from pathlib import Path
import shutil
import subprocess
import threading

import pytest

from loopx.control_plane.collaboration.action_store import ChatActionStore
from loopx.chat.actions import ChatActionService
from loopx.chat.server import ChatHTTPServer, ChatRequestHandler
from loopx.control_plane.coordination.local_authority import read_canonical_todos_if_promoted
from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
from loopx.control_plane.todos.mutation_api import add_goal_todo, complete_goal_todo
from tests.control_plane.canonical_authority_fixture import (
    initialize_canonical_authority,
    managed_module_sqlite_runtime,
)


SEED_TODO_ID = "todo_001122334455"


@pytest.fixture(scope="module", autouse=True)
def _module_sqlite_runtime(tmp_path_factory):
    with managed_module_sqlite_runtime(tmp_path_factory, "chat-todo-gov-rt-"):
        yield


def _start_chat_server(tmp_path: Path, monkeypatch):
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


def test_todo_update_archive_rejects_open_and_archives_only_target_completed_todo(tmp_path, monkeypatch):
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

        # Pre-seed TWO completed Agent Todos (todo_a and todo_b) to verify single-card archive isolation.
        todo_a = SEED_TODO_ID
        todo_b = add_goal_todo(
            registry_path=registry,
            runtime_root_arg=str(runtime),
            goal_id="gov-goal",
            role="agent",
            text="Sibling completed task",
            claimed_by="codex",
        )["todo_id"]
        for todo_id in (todo_a, todo_b):
            complete_goal_todo(
                registry_path=registry,
                runtime_root_arg=str(runtime),
                goal_id="gov-goal",
                todo_id=todo_id,
                agent_id="codex",
                no_followup=True,
            )

        # Archive ONLY todo_a through preview -> apply.
        status, preview = _request(
            conn,
            "POST",
            "/api/actions/preview",
            {
                "action_kind": "todo.update",
                "summary": f"Archive completed task {todo_a}",
                "context": {"kind": "goal", "goal_id": "gov-goal"},
                "normalized_parameters": {
                    "goal_id": "gov-goal",
                    "todo_id": todo_a,
                    "operation": "archive",
                    "role": "agent",
                },
                "idempotency_key": "archive-done-a",
            },
        )
        assert status == 201, preview
        proposal_id = preview["proposal"]["proposal_id"]

        status, applied = _request(conn, "POST", f"/api/actions/{proposal_id}/apply", {})
        assert status == 200 and applied["proposal"]["status"] == "applied", applied
        assert applied["proposal"]["receipt"]["outcome"] == "todo_archived"
        assert applied["proposal"]["receipt"]["resource_ids"] == {"goal_id": "gov-goal", "todo_id": todo_a}

        saved = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="gov-goal")
        rows = {t["todo_id"]: t for t in saved["todos"]}
        assert rows[todo_a]["archive_state"] == "archive"
        assert rows[todo_b]["archive_state"] == "active", "sibling completed todo must remain unarchived"

        # Preview archiving todo_b, then mutate canonical authority before apply -> must fence as stale.
        status, preview_b = _request(
            conn,
            "POST",
            "/api/actions/preview",
            {
                "action_kind": "todo.update",
                "summary": f"Archive completed task {todo_b}",
                "context": {"kind": "goal", "goal_id": "gov-goal"},
                "normalized_parameters": {
                    "goal_id": "gov-goal",
                    "todo_id": todo_b,
                    "operation": "archive",
                    "role": "agent",
                },
                "idempotency_key": "archive-done-b-stale",
            },
        )
        assert status == 201, preview_b
        add_goal_todo(
            registry_path=registry,
            runtime_root_arg=str(runtime),
            goal_id="gov-goal",
            role="agent",
            text="Concurrent task advancing revision",
            claimed_by="codex",
        )
        status, stale_res = _request(
            conn, "POST", f"/api/actions/{preview_b['proposal']['proposal_id']}/apply", {}
        )
        assert status == 409 and stale_res["error_code"] == "action_stale" and stale_res["proposal"]["status"] == "stale", stale_res
        saved_after_stale = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="gov-goal")
        row_b = next(t for t in saved_after_stale["todos"] if t["todo_id"] == todo_b)
        assert row_b["archive_state"] == "active"
    finally:
        conn.close()
        server.shutdown()
        server.server_close()
        worker.join()


def _workbench_payloads(mutation_requests):
    module_path = (
        Path(__file__).resolve().parents[1]
        / "apps/workbench/packages/web/src/loopx/mutation-payload.ts"
    )
    node_bin = shutil.which("node")
    assert node_bin is not None, "node is required to execute Workbench payload builder"
    script = (
        "import { pathToFileURL } from 'node:url';"
        "const mod = await import(pathToFileURL(process.argv[1]).href);"
        "const rows = JSON.parse(process.argv[2]);"
        "console.log(JSON.stringify(rows.map(([name, req]) => [name, mod.buildTodoMutationPayload(req)])));"
    )
    built = subprocess.run(
        [node_bin, "--no-warnings", "--experimental-strip-types", "--input-type=module", "-e", script, str(module_path), json.dumps(mutation_requests)],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    payloads = json.loads(built.stdout)
    assert [name for name, _ in payloads] == [name for name, _ in mutation_requests]
    return payloads


def test_workbench_user_action_resume_conditions_against_real_core(tmp_path, monkeypatch):
    server, worker, conn, registry, runtime = _start_chat_server(tmp_path, monkeypatch)
    try:
        valid = [
            f"todo_done:{SEED_TODO_ID}",
            "pr_merged:example/project#42",
            "capacity_available:worker",
            "resume_at:2099-10-01T09:00:00Z",
        ]
        invalid = [
            "tomorrow", "owner_resume", "pr_merged:#0", "todo_done:",
            "monitor_changed:todo_monitor@", "monitor_changed:todo_monitor@../bad",
            "resume_at:2026-10-01",
        ]

        def create_action(text):
            return add_goal_todo(
                registry_path=registry, runtime_root_arg=str(runtime), goal_id="gov-goal",
                role="user", task_class="user_action", bound_agent="codex", text=text,
            )["todo_id"]

        invalid_target = create_action("Reject invalid pauses")
        requests = []
        for condition in invalid + valid:
            todo_id = invalid_target if condition in invalid else create_action(f"Review item {len(requests)}")
            requests.append((condition, {
                "goalId": "gov-goal", "todoId": todo_id, "role": "user", "taskClass": "user_action",
                "kind": "defer", "agentId": "codex", "summary": "Pause review", "resumeWhen": condition,
            }))

        def saved_todos():
            state = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="gov-goal")
            return {row["todo_id"]: row for row in state["todos"]}

        for idx, (condition, payload) in enumerate(_workbench_payloads(requests)):
            assert payload["normalized_parameters"]["resume_when"] == condition
            before = saved_todos()
            status, body = _request(conn, "POST", "/api/actions/preview", {
                **payload, "summary": "Pause review", "context": {"kind": "goal", "goal_id": "gov-goal"},
                "idempotency_key": f"wb-condition-{idx}",
            })
            assert saved_todos() == before, condition
            if condition in invalid:
                assert status == 400 and body["error_code"] == "invalid_action_preview", body
                assert "proposal" not in body
                continue

            assert status == 201, body
            proposal_id = body["proposal"]["proposal_id"]
            status, body = _request(conn, "POST", f"/api/actions/{proposal_id}/apply", {})
            assert status == 200 and body["proposal"]["status"] == "applied", body
            saved = saved_todos()[requests[idx][1]["todoId"]]
            assert saved["status"] == "deferred"
            assert saved["resume_when"] == condition
    finally:
        conn.close()
        server.shutdown()
        server.server_close()
        worker.join()


def test_workbench_todo_mutation_payloads_apply_cleanly_against_real_core(tmp_path, monkeypatch):
    """Execute the actual Workbench buildTodoMutationPayload output for every UI button against real Core."""
    server, worker, conn, registry, runtime = _start_chat_server(tmp_path, monkeypatch)
    try:
        def create_todo(**kwargs):
            return add_goal_todo(
                registry_path=registry,
                runtime_root_arg=str(runtime),
                goal_id="gov-goal",
                **kwargs,
            )["todo_id"]

        agent_unclaimed = create_todo(role="agent", text="Unclaimed work item")
        agent_claimed = SEED_TODO_ID
        user_action_complete = create_todo(
            role="user", text="Complete user action", task_class="user_action", bound_agent="codex",
        )
        user_action_defer = create_todo(
            role="user", text="Defer and resume user action", task_class="user_action", bound_agent="codex",
        )
        user_action_cancel = create_todo(
            role="user", text="Cancel user action", task_class="user_action", bound_agent="codex",
        )
        user_gate_approve = create_todo(
            role="user", text="Approve release gate", task_class="user_gate", blocks_agent="codex",
        )
        user_gate_reject = create_todo(
            role="user", text="Reject risky gate", task_class="user_gate", blocks_agent="codex",
        )
        user_gate_cancel = create_todo(
            role="user", text="Cancel obsolete gate", task_class="user_gate", blocks_agent="codex",
        )

        # Verify todo detail exposes bound_agent and blocks_agent for frontend actor selection.
        st_act, detail_act = _request(
            conn, "GET", f"/api/chat/todo/detail?goal_id=gov-goal&todo_id={user_action_complete}",
        )
        assert st_act == 200 and detail_act["bound_agent"] == "codex", detail_act
        st_gate, detail_gate = _request(
            conn, "GET", f"/api/chat/todo/detail?goal_id=gov-goal&todo_id={user_gate_approve}",
        )
        assert st_gate == 200 and detail_gate["blocks_agent"] == "codex", detail_gate

        mutation_requests = [
            ("claim_unclaimed", {"goalId": "gov-goal", "todoId": agent_unclaimed, "role": "agent", "kind": "claim", "summary": "Claim", "agentId": "codex"}),
            ("block_claimed", {"goalId": "gov-goal", "todoId": agent_claimed, "role": "agent", "kind": "block", "summary": "Block", "agentId": "codex", "note": "Blocked on CI"}),
            ("resume_blocked", {"goalId": "gov-goal", "todoId": agent_claimed, "role": "agent", "kind": "resume", "summary": "Resume", "agentId": "codex"}),
            ("defer_claimed", {"goalId": "gov-goal", "todoId": agent_claimed, "role": "agent", "kind": "defer", "summary": "Defer", "agentId": "codex", "resumeWhen": "resume_at:2027-01-01T09:00:00+00:00"}),
            ("resume_deferred", {"goalId": "gov-goal", "todoId": agent_claimed, "role": "agent", "kind": "resume", "summary": "Resume", "agentId": "codex"}),
            ("complete_claimed", {"goalId": "gov-goal", "todoId": agent_claimed, "role": "agent", "kind": "complete", "summary": "Complete", "agentId": "codex"}),
            ("archive_agent_done", {"goalId": "gov-goal", "todoId": agent_claimed, "role": "agent", "kind": "archive", "summary": "Archive agent"}),
            ("user_action_complete", {"goalId": "gov-goal", "todoId": user_action_complete, "role": "user", "taskClass": "user_action", "kind": "complete", "summary": "Complete user action", "agentId": "codex"}),
            ("user_action_defer", {"goalId": "gov-goal", "todoId": user_action_defer, "role": "user", "taskClass": "user_action", "kind": "defer", "summary": "Defer user action", "agentId": "codex", "resumeWhen": "resume_at:2027-01-01T09:00:00+00:00"}),
            ("user_action_resume", {"goalId": "gov-goal", "todoId": user_action_defer, "role": "user", "taskClass": "user_action", "kind": "resume", "summary": "Resume user action", "agentId": "codex"}),
            ("user_action_cancel", {"goalId": "gov-goal", "todoId": user_action_cancel, "role": "user", "taskClass": "user_action", "kind": "resolve", "decision": "cancel", "summary": "Cancel user action", "agentId": "codex"}),
            ("user_gate_approve", {"goalId": "gov-goal", "todoId": user_gate_approve, "role": "user", "taskClass": "user_gate", "kind": "resolve", "decision": "approve", "summary": "Approve gate", "agentId": "codex"}),
            ("user_gate_reject", {"goalId": "gov-goal", "todoId": user_gate_reject, "role": "user", "taskClass": "user_gate", "kind": "resolve", "decision": "reject", "summary": "Reject gate", "agentId": "codex"}),
            ("user_gate_cancel", {"goalId": "gov-goal", "todoId": user_gate_cancel, "role": "user", "taskClass": "user_gate", "kind": "resolve", "decision": "cancel", "summary": "Cancel gate", "agentId": "codex"}),
            ("archive_user_done", {"goalId": "gov-goal", "todoId": user_action_complete, "role": "user", "taskClass": "user_action", "kind": "archive", "summary": "Archive user"}),
        ]

        payloads = _workbench_payloads(mutation_requests)
        for idx, (name, payload) in enumerate(payloads):
            preview_status, preview_body = _request(
                conn,
                "POST",
                "/api/actions/preview",
                {
                    "action_kind": payload["action_kind"],
                    "summary": f"Contract check: {name}",
                    "context": {"kind": "goal", "goal_id": "gov-goal"},
                    "normalized_parameters": payload["normalized_parameters"],
                    "idempotency_key": f"wb-contract-{idx}-{name}",
                },
            )
            assert preview_status == 201, f"{name} preview failed: {preview_status} {preview_body}"
            proposal_id = preview_body["proposal"]["proposal_id"]
            apply_status, apply_body = _request(conn, "POST", f"/api/actions/{proposal_id}/apply", {})
            assert apply_status == 200, f"{name} apply failed: {apply_status} {apply_body}"
            assert apply_body["proposal"]["status"] == "applied", f"{name} not applied: {apply_body}"

        # Role-less detail lookup must still resolve an archived user Todo (matches openInspectorById fix).
        st_archived_user, detail_archived_user = _request(
            conn, "GET", f"/api/chat/todo/detail?goal_id=gov-goal&todo_id={user_action_complete}",
        )
        assert st_archived_user == 200, detail_archived_user
        assert detail_archived_user["role"] == "user"
        assert detail_archived_user["archive_state"] == "archive"
    finally:
        conn.close()
        server.shutdown()
        server.server_close()
        worker.join()
