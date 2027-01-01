"""Exact Task reading, from native CLI through the real loopback HTTP owner."""

import json
from pathlib import Path
import subprocess
import sys
import threading
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from loopx.chat.server import ChatHTTPServer, ChatRequestHandler
from loopx.control_plane.coordination.local_authority import read_canonical_todos_if_promoted
from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
from tests.control_plane.canonical_authority_fixture import managed_module_sqlite_runtime


@pytest.fixture(autouse=True, scope="module")
def _module_sqlite_runtime(tmp_path_factory):
    with managed_module_sqlite_runtime(tmp_path_factory, prefix="chat-todo-detail-"):
        yield


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_http_open_wait_preserves_scoped_monitor_and_successor(tmp_path, provider):
    from http.client import HTTPConnection
    from loopx.chat.actions import ChatActionService
    from loopx.control_plane.collaboration.action_store import ChatActionStore
    from tests.control_plane.test_todo_external_wait import (
        AGENT_ID, GOAL_ID, WAITING_ID, MONITOR_ID, FALLBACK_ID, _write_fixture,
    )
    from loopx.todos import update_goal_todo

    registry, runtime, _ = _write_fixture(tmp_path, provider=provider)
    update_goal_todo(registry_path=registry, goal_id=GOAL_ID, todo_id=WAITING_ID,
                     successor_todo_ids=[FALLBACK_ID], agent_id=AGENT_ID)
    original = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id=GOAL_ID)
    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.registry_path, server.runtime_root_override, server.verbose = registry, str(runtime), False
    server.action_service = ChatActionService(store=ChatActionStore(runtime / "chat/actions"),
        registry_path=registry, runtime_root_override=str(runtime))
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    connection = HTTPConnection(*server.server_address, timeout=30)

    def post(path, body):
        connection.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
        response = connection.getresponse()
        return response.status, json.loads(response.read())

    scope = f"monitor_changed:{MONITOR_ID}@suite:case-b/run-2"
    parameters = {"goal_id": GOAL_ID, "todo_id": WAITING_ID, "agent_id": AGENT_ID,
                  "operation": "edit", "status": "open", "resume_when": scope}
    request = {"action_kind": "todo.update", "summary": "Wait for the selected Monitor scope",
               "normalized_parameters": parameters, "context": {}, "idempotency_key": "scoped-open-wait"}
    try:
        code, preview = post("/api/actions/preview", request)
        assert code == 201, preview
        proposal_id = preview["proposal"]["proposal_id"]
        assert read_canonical_todos_if_promoted(runtime_root=runtime, goal_id=GOAL_ID) == original
        code, result = post(f"/api/actions/{proposal_id}/apply", {})
        assert code == 200 and result["proposal"]["status"] == "applied", result
        saved = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id=GOAL_ID)
        waiting = next(item for item in saved["todos"] if item["todo_id"] == WAITING_ID)
        assert waiting["status"] == "open" and waiting["resume_when"] == scope
        assert waiting["successor_todo_ids"] == [FALLBACK_ID]
        assert post(f"/api/actions/{proposal_id}/apply", {}) == (code, result)
        rejected, _ = post("/api/actions/preview", {**request, "idempotency_key": "invalid-deferred-wait",
            "normalized_parameters": {**parameters, "operation": "defer"}})
        assert rejected == 400
        assert read_canonical_todos_if_promoted(runtime_root=runtime, goal_id=GOAL_ID) == saved
    finally:
        connection.close()
        server.shutdown()
        server.server_close()
        worker.join()


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("idle", [True, False])
def test_handoff_requires_the_selected_claim_receiver_and_reviewed_source(tmp_path, monkeypatch, provider, idle):
    from urllib.parse import urlencode
    from loopx.chat.store import ChatSessionStore

    monkeypatch.syspath_prepend(str(Path(__file__).parent / "control_plane"))
    from canonical_authority_fixture import initialize_canonical_authority

    runtime, registry, state = tmp_path / "runtime", tmp_path / "registry.json", tmp_path / "state.md"
    goal = {"id": "reading-goal", "repo": str(tmp_path), "state_file": state.name, "status": "active",
            "coordination": {"handoff_mode": "hard_lease", "registered_agents": ["agent-a", "agent-b", "agent-c"],
                "thread_agent_bindings": [{"agent_id": "agent-a", "host_surface": "codex-app", "thread_id": "external"}]}}
    registry.write_text(json.dumps({"common_runtime_root": str(runtime), "goals": [goal]}))
    state.write_text("# Synthetic Goal\n\n## Agent Todo\n")
    records = [{"schema_version": "todo_item_v0", "todo_id": todo_id, "index": i + 1,
        "role": "agent", "status": "open", "done": False, "archive_state": "active", "text": "Same task title",
        "claimed_by": owner, "source_section": "Agent Todo", "task_class": "advancement_task",
        "note": "Original notes stay here", "excluded_agents": ["agent-c"]}
        for i, (todo_id, owner) in enumerate([("todo_other", "agent-a"), ("todo_selected", "agent-a"), ("todo_peer", "agent-b")])]
    initialize_canonical_authority(runtime, goal["id"], build_todo_runtime_shadow_projection(
        goal_id=goal["id"], todos=records, handoff_mode="hard_lease"), state_path=state, provider=provider)
    before = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id=goal["id"])
    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.registry_path, server.runtime_root_override, server.verbose = registry, str(runtime), False
    server.chat_store = ChatSessionStore(runtime)
    session = server.chat_store.create_session(goal_id=goal["id"], managed_agent_id="agent-a",
        managed_workspace_path=str(tmp_path.resolve()), channel_id="agent.agent-a", agent_id="codex",
        adapter_kind="codex_app_server", upstream_thread_id="other-thread", executor_endpoint_id="codex")
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()

    def read(path, query):
        url = f"http://127.0.0.1:{server.server_port}/api/chat/todo/{path}?" + urlencode(query, doseq=True)
        with urlopen(url, timeout=30) as response:
            return json.load(response)

    def denied(query):
        with pytest.raises(HTTPError) as error:
            read("handoff", query)
        assert error.value.code in (400, 409)
        assert "preview" not in json.load(error.value)

    try:
        task = {"goal_id": goal["id"], "todo_id": "todo_selected"}
        detail = read("detail", task)
        selected = {**task, **detail["review_basis"], "target_agent_id": "agent-b"}
        source = {"goal_id": goal["id"], "agent_id": "agent-a", "goal_instance_id": ""}
        attached = {**source, "host_surface": "codex-app", "session_id": "external"}
        managed = {**source, "if_session_updated_at": session["updated_at"], "session_id": session["session_id"]}
        for original in (attached, managed):
            summary = read("handoff", original)
            assert summary["claimed_count"] == 2 and summary["preview"] is None
            review = read("handoff", {**original, **selected})
            assert review["target_agent_id"] == "agent-b" and "claimed_count" not in review
            preview = review["preview"]
            assert preview["todo_id"] == "todo_selected" and preview["claimed_by"] == "agent-a"
            assert preview["provider_revision"] == detail["review_basis"]["provider_revision"]
            assert preview["execution_authority"]["allowed"] is False and preview["can_adopt"] is False
            assert not {"note", "text", "digest", "lease_proof", "session_id", "next_step", "availability"} & preview.keys()
            assert detail["note"] not in json.dumps(review) and str(tmp_path) not in json.dumps(review)
        for bad in [{"todo_id": ["todo_other", "todo_selected"]}, {"todo_id": "todo_peer"},
                    {"target_agent_id": "agent-a"}, {"target_agent_id": "agent-c"}, {"target_agent_id": "other"},
                    {"lease_proof": "fake"}, {"if_session_updated_at": "old"}, {"goal_instance_id": "other"},
                    *({key: "wrong"} for key in detail["review_basis"])]:
            denied({**managed, **selected, **bad})
        denied({**attached, **selected, "host_surface": "agy"})
        denied({**attached, **selected, "target_agent_id": ""})
        denied({**attached, **task, "target_agent_id": "agent-b"})
        # Cancel the selection. Nothing acquired, adopted, or edited, even when a new registry invalidates the read.
        registry.write_text(registry.read_text() + "\n")
        denied({**managed, **selected})
        assert read_canonical_todos_if_promoted(runtime_root=runtime, goal_id=goal["id"]) == before
        # A fresh owner session can request a transfer only after explicitly
        # preparing its own context and releasing execution between turns.
        import contextlib
        import io
        from loopx.cli import main

        def cli(*command):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                assert main(["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json", *command]) == 0
            return json.loads(out.getvalue())

        args = ["--goal-id", goal["id"], "--todo-id", task["todo_id"]]
        cli("todo", "claim", *args, "--agent-id", "agent-a", "--claimed-by", "agent-a")
        lease = cli("task-lease", "inspect", *args)["lease"]
        proof = ["--task-lease-idempotency-key", lease["idempotency_key"],
                 "--task-lease-expected-version", str(lease["version"])]
        report = tmp_path / "report.txt"
        report.write_text("First check")
        path = f"http://127.0.0.1:{server.server_port}/api/chat/todo/handoff?"
        headers = {"X-LoopX-Local-Owner": "1", "Content-Type": "application/json"}

        def request(query, body=None, *, owner=True, expected=200):
            req = Request(path + urlencode(query), headers=headers if owner else {},
                          data=None if body is None else json.dumps(body).encode())
            if expected != 200:
                with pytest.raises(HTTPError) as error:
                    urlopen(req, timeout=30)
                assert error.value.code == expected
                return
            with urlopen(req, timeout=30) as response:
                return json.load(response)

        def choice():
            return {**managed, **task, **read("detail", task)["review_basis"], "target_agent_id": "agent-b"}

        def draft_query():
            return {**managed, **task, **read("detail", task)["review_basis"]}

        if idle:
            preview_body = {"preview_draft": True, "context": {
                "files_touched": [{"path": report.name, "action": "edited"}], "next_steps": ["Verify the table"],
                "approaches_tried": [{"approach": "First attempt", "outcome": "failed", "reason": "No data"}]}}
            request(draft_query(), preview_body, expected=409)  # Never borrow the active lease.
        else:
            context = tmp_path / "context.json"
            context.write_text(json.dumps({"work_summary": detail["note"],
                "files_touched": [{"path": report.name, "action": "created"}, {"path": "old.txt", "action": "deleted"}],
                "approaches_tried": [{"approach": "First attempt", "outcome": "failed", "reason": "No data"}]}))
            cli("handoff", "prepare", *args, "--agent-id", "agent-a", "--session-id", session["session_id"],
                "--operation-id", "prepare-one", "--from-context", str(context), "--workspace", str(tmp_path),
                "--expected-revision", read("detail", task)["review_basis"]["provider_revision"], *proof)
            assert "review_id" not in request(choice())
        cli("task-lease", "release", *args, "--owner", "agent-a", "--idempotency-key", lease["idempotency_key"],
            "--expected-version", str(lease["version"]))
        if idle:
            query = draft_query()
            prior = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id=goal["id"])
            request(query, preview_body, owner=False, expected=403)
            request(choice(), preview_body, expected=409)
            request({**query, "provider_revision": "other"}, preview_body, expected=409)
            request({**attached, **task, **read("detail", task)["review_basis"]}, preview_body, expected=403)
            draft = request(query, preview_body)
            assert draft["work_summary"] == detail["note"] and draft["failed_attempt_count"] == 1
            assert draft["recorded_outputs"] == {"ready": True, "count": 1}
            assert not any(key in json.dumps(draft) for key in ("idempotency_key", report.name, "lease_proof"))
            save = {"confirm_prepare": True, "draft_id": draft["draft_id"], "review_id": draft["review_id"],
                    "context": preview_body["context"]}
            for change in [{"draft_id": "changed"}, {"review_id": "changed"}, {"context": {}},
                           {"context": {"work_summary": "replace"}}, {"lease_proof": {}}, {"confirm_transfer": True}]:
                request(query, {**save, **change}, expected=409)
            report.unlink()
            request(query, save, expected=409)
            report.write_text("First check")
            assert read_canonical_todos_if_promoted(runtime_root=runtime, goal_id=goal["id"]) == prior
            saved = request(query, save)
            assert saved["prepared"] and saved["claimed_by"] == "agent-a" and detail["note"] not in json.dumps(saved)
            assert cli("task-lease", "inspect", *args)["lease"]["status"] == "released"
            saved_state = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id=goal["id"])
            assert request(query, save)["prepared"]  # Lost response at the old provider revision.
            request(query, preview_body, expected=409)
            request(draft_query(), preview_body, expected=409)
            assert read_canonical_todos_if_promoted(runtime_root=runtime, goal_id=goal["id"]) == saved_state
            assert json.loads(read("detail", task)["note"])["next_steps"] == ["Verify the table"]
        picked = choice()
        review = request(picked)
        assert review["preview"]["next_action"] == "review_transfer"
        assert not review["preview"]["execution_authority"]["allowed"]
        assert review["preview"]["recorded_outputs"] == {"count": 1, "ready": True}
        assert "review_id" not in request(picked, owner=False)
        assert "review_id" not in request({**attached, **task, **read("detail", task)["review_basis"],
                                          "target_agent_id": "agent-b"})
        confirm = {"confirm_transfer": True, "review_id": review["review_id"]}
        prepared = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id=goal["id"])
        request(picked, confirm, owner=False, expected=403)
        for override in [{"todo_id": "todo_other"}, {"if_session_updated_at": "stale"}, {"target_agent_id": "agent-c"},
                         {"provider_revision": "stale"}, {"source_identity": "other"}, {"goal_instance_id": "changed"}]:
            request({**picked, **override}, confirm, expected=409)
        for change in [{"confirm_transfer": 1}, {"lease_proof": "other"}, {"workspace": "."}, {"review_id": "other"}]:
            request(picked, {**confirm, **change}, expected=409)
        from loopx.control_plane.quota import unsettled_host_turn

        with monkeypatch.context() as hold:
            hold.setattr(unsettled_host_turn, "owed_host_turn_recovery", lambda **_: {"todo_id": "todo_selected"})
            request(picked, confirm, expected=409)
        with monkeypatch.context() as hold:
            hold.setattr(server.chat_store, "queued_turns", lambda *args, **kwargs: [{}])
            request(picked, confirm, expected=409)
        report.unlink()
        incomplete = request(picked)
        assert "review_id" not in incomplete
        assert incomplete["preview"]["next_action"] == "restore_inputs"
        assert incomplete["preview"]["execution_authority"]["allowed"] is False
        assert incomplete["preview"]["recorded_outputs"] == {"count": 1, "ready": False}
        request(picked, confirm, expected=409)
        report.write_text("First check")
        assert read_canonical_todos_if_promoted(runtime_root=runtime, goal_id=goal["id"]) == prepared
        assert request(picked)["review_id"] == confirm["review_id"]
        sent = request(picked, confirm)
        assert sent["claimed_by"] == "agent-b" and sent["review_id"] == confirm["review_id"]
        assert not any(field in json.dumps(sent) for field in ("idempotency_key", detail["note"], report.name))
        current = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id=goal["id"])
        assert request(picked, confirm)["claimed_by"] == "agent-b"
        assert read_canonical_todos_if_promoted(runtime_root=runtime, goal_id=goal["id"]) == current
        assert read("detail", {**task, "todo_id": "todo_other"})["claimed_by"] == "agent-a"
        assert read("detail", task)["claimed_by"] == "agent-b"
        assert server.chat_store.load_session(session["session_id"]) == session
        receiver = cli("task-lease", "inspect", *args)["lease"]
        assert receiver["owner"] == "agent-b"
        inspect = cli("handoff", "inspect", *args, "--agent-id", "agent-b", "--session-id", "receiver",
                      "--task-lease-idempotency-key", receiver["idempotency_key"],
                      "--task-lease-expected-version", str(receiver["version"]))
        assert inspect["can_adopt"] and inspect["digest"]["work_summary"] == detail["note"]
        assert inspect["preview"]["failed_attempt_count"] == 1
    finally:
        server.shutdown()
        server.server_close()
        worker.join()


@pytest.mark.parametrize(("provider", "global_directory"), [("file", False), ("file", True), ("sqlite", True)])
def test_task_detail_follows_goal_source_instead_of_chat_storage(tmp_path, monkeypatch, provider, global_directory):
    monkeypatch.syspath_prepend(str(Path(__file__).parent / "control_plane"))
    from canonical_authority_fixture import initialize_canonical_authority

    project = tmp_path / "project"
    source = project / ".loopx" / "registry.json"
    source.parent.mkdir(parents=True)
    runtime, chat = project / ".loopx" / "runtime", tmp_path / "chat"
    text = "[P1] Keep every original requirement. " + "正文🙂 " * 240 + "Final acceptance must survive."
    goal = {"id": "reading-goal", "repo": str(project), "state_file": "state.md", "status": "active",
            "coordination": {"registered_agents": ["agent-a"], "thread_agent_bindings": [
                {"agent_id": "agent-a", "host_surface": "codex-app", "thread_id": "external"}]}}
    registration = {"common_runtime_root": ".loopx/runtime", "goals": [goal]}
    source.write_text(json.dumps(registration))

    def seed(root, body):
        state = root / "state.md"
        root.mkdir(parents=True, exist_ok=True)
        state.write_text("# Synthetic Goal\n\n## Agent Todo\n\n## Completed Work Archive\n")
        records = [{"schema_version": "todo_item_v0", "todo_id": todo_id, "index": index + 1,
            "role": "agent", "status": "done" if archived else "open", "done": archived,
            "archive_state": "archive" if archived else "active", "text": body,
            "source_section": "Completed Work Archive" if archived else "Agent Todo",
            "claimed_by": "agent-a", "task_class": "advancement_task", "priority": "P1"}
            for index, (todo_id, archived) in enumerate([("todo_current", False), ("todo_retained", True)])]
        initialize_canonical_authority(root, "reading-goal", build_todo_runtime_shadow_projection(
            goal_id="reading-goal", todos=records, handoff_mode="soft_claim"), state_path=state, provider=provider)
        state.unlink()
        return read_canonical_todos_if_promoted(runtime_root=root, goal_id="reading-goal")

    before = seed(runtime, text)
    if global_directory:
        # A source note with one failed approach and an unfinished alternative.
        # Public reads must not copy its instructions into either session.
        from loopx.control_plane.effect_runtime import effect_runtime_result
        prepared = effect_runtime_result("coordination.local_authority.todo_continuation", {
            "runtime_root": str(runtime), "goal_id": "reading-goal", "todo_id": "todo_current",
            "registered_agents": ["agent-a"], "agent_id": "agent-a", "session_id": "external",
            "action": "prepare", "operation_id": "source-note", "expected_provider_revision": before["provider_revision"],
            "context": {"work_summary": "Draft for the next run", "approaches_tried": [
                {"approach": "Original route", "outcome": "failed", "reason": "Missing data"},
                {"approach": "Alternative", "outcome": "partial", "reason": "Awaiting review"}]},
        })
        assert prepared["ok"], prepared
        before = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="reading-goal")
    decoy = seed(chat, "Unrelated Chat storage has the same Goal and Task ids.")
    registry = source
    if global_directory:
        registry = tmp_path / "registry.global.json"
        registry.write_text(json.dumps({"registry_role": "global-local", "common_runtime_root": str(chat),
            "goals": [{**goal, "source_registry": str(source)}]}))
    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.registry_path, server.runtime_root_override, server.verbose = registry, str(chat), False
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    from loopx.chat.store import ChatSessionStore
    from urllib.parse import urlencode

    server.chat_store = ChatSessionStore(chat)
    receiver = server.chat_store.create_session(goal_id="reading-goal", managed_agent_id="agent-a",
        managed_workspace_path=str(project.resolve()), channel_id="agent.agent-a", agent_id="codex",
        adapter_kind="codex_app_server", upstream_thread_id="other-thread", executor_endpoint_id="codex")
    handoff = f"http://127.0.0.1:{server.server_port}/api/chat/todo/handoff?"
    lane = {"goal_id": "reading-goal", "agent_id": "agent-a", "goal_instance_id": ""}
    attached = handoff + urlencode({**lane, "session_id": "external", "host_surface": "codex-app"})
    managed = handoff + urlencode({**lane, "session_id": receiver["session_id"], "if_session_updated_at": receiver["updated_at"]})

    base = f"http://127.0.0.1:{server.server_port}/api/chat/todo/detail?goal_id=reading-goal&todo_id="

    def read(todo_id="todo_current"):
        with urlopen(base + todo_id, timeout=30) as response:
            return json.load(response)

    try:
        for todo_id in ("todo_current", "todo_retained"):
            detail = read(todo_id)
            assert detail["text"] == text
            assert detail["review_basis"]["provider_revision"] == before["provider_revision"]
            assert detail["archive_state"] == ("archive" if todo_id == "todo_retained" else "active")
        with pytest.raises(HTTPError) as missing:
            read("todo_missing")
        assert missing.value.code == 404

        if global_directory:
            _check_task_returns(server, source, runtime, read, monkeypatch)

        for url in (attached, managed):
            with urlopen(url, timeout=30) as response:
                summary = json.load(response)
            assert summary["ok"] and summary["claimed_count"] == 1
            assert summary["provider_revision"] == before["provider_revision"]
            preview = summary["preview"]
            assert preview["todo_id"] == "todo_current" and preview["claimed_by"] == "agent-a"
            if global_directory:
                assert preview["note_state"] == "current" and preview["failed_attempt_count"] == 1
                assert preview["source_session_matches"] is (url == attached)
                assert preview["next_action"] == ("inspect_from_receiver" if url == attached else "review_adoption")
                assert "Original route" not in json.dumps(summary)
            else:
                assert preview["note_state"] == "missing" and preview["failed_attempt_count"] is None
                assert preview["next_action"] == "prepare_if_agreed"
            assert not {"text", "digest", "availability", "lease_proof", "next_step", "session_id"} & preview.keys()
            assert str(tmp_path) not in json.dumps(summary) and "requirements" not in json.dumps(summary)
        for url in (attached + "&agent_id=", attached + "&todo_id=todo_current", attached + "&if_session_updated_at=1",
                    attached.replace("external", "missing"), attached.replace("codex-app", "agy"),
                    managed.replace("agent-a", "agent-b"), managed.replace("goal_instance_id=", "goal_instance_id=old"),
                    managed.split("if_session_updated_at=")[0] + "if_session_updated_at=old"):
            with pytest.raises(HTTPError) as refused:
                urlopen(url, timeout=30)
            assert refused.value.code in (400, 409)
            assert "preview" not in json.load(refused.value)
        with pytest.raises(HTTPError) as denied:
            urlopen(Request(managed, headers={"Origin": "https://other.invalid"}), timeout=30)
        assert denied.value.code == 403

        # A source registration change takes effect on the next read, without
        # restarting Chat or substituting its still-valid decoy authority.
        replacement = tmp_path / "replacement"
        replacement_before = seed(replacement, text + " Preserve the revised source.")
        registration["common_runtime_root"] = str(replacement)
        source.write_text(json.dumps(registration))
        assert read()["text"] == text + " Preserve the revised source."
        for failure in ("missing", "unreadable", "wrong_goal"):
            source.unlink()
            if failure == "unreadable":
                source.mkdir()
            elif failure == "wrong_goal":
                source.write_text(json.dumps({**registration, "goals": []}))
            with pytest.raises(HTTPError) as unavailable:
                read()
            assert unavailable.value.code in {400, 503}
            error = json.load(unavailable.value)
            assert not error["ok"] and "text" not in error and "review_basis" not in error
            assert str(tmp_path) not in json.dumps(error)
            if source.is_dir():
                source.rmdir()
            source.write_text(json.dumps(registration))
            assert read()["text"] == text + " Preserve the revised source."
        assert read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="reading-goal") == before
        assert read_canonical_todos_if_promoted(runtime_root=chat, goal_id="reading-goal") == decoy
        assert read_canonical_todos_if_promoted(runtime_root=replacement, goal_id="reading-goal") == replacement_before
        assert not any((root / "state.md").exists() for root in (runtime, chat, replacement))
    finally:
        server.shutdown()
        server.server_close()
        worker.join()


def _check_task_returns(server, source, runtime, read, monkeypatch):
    from urllib.parse import urlencode
    from loopx.capabilities.manager_context import deliver, tracking
    from loopx.control_plane.collaboration.links import link

    rid = deliver(runtime, source, session={"session_id": "reader", "channel_id": "manager"},
        turn={"client_turn_id": "check", "origin": "web", "message": "Private instructions"},
        request={"goal_id": "reading-goal", "agent_id": "agent-a"})["request_id"]
    link(runtime, source, "reading-goal", "agent-a", rid, ["todo_current"], [])
    detail = read()
    assert rid not in json.dumps(detail)
    args = {"goal_id": "reading-goal", "todo_id": "todo_current", **detail["review_basis"]}
    path = f"http://127.0.0.1:{server.server_port}/api/chat/todo/returns?"

    def request(params=args, *, owner=True, error=None, suffix=""):
        headers = {"X-LoopX-Local-Owner": "1"} if owner else {}
        req = Request(path + urlencode(params) + suffix, headers=headers)
        if error:
            with pytest.raises(HTTPError) as failed:
                urlopen(req, timeout=15)
            assert failed.value.code == error
            assert rid not in failed.value.read().decode()
            return
        with urlopen(req, timeout=15) as response:
            assert response.headers["Cache-Control"] == "no-store"
            return json.load(response)

    request(owner=False, error=403)
    request(suffix="&todo_id=", error=400)
    request(dict(args, offset="-1"), error=400)
    request(dict(args, source_identity="old"), error=409)
    request(dict(args, provider_revision="old"), error=409)
    request(dict(args, todo_id="todo_missing"), error=409)
    other = request(dict(args, todo_id="todo_retained"))
    assert other["matched"] == 0 and other["rows"] == [] and other["coverage"]["scan_complete"]
    result = request()
    assert result["review_basis"] == detail["review_basis"]
    assert result["matched"] == 1 and result["todo_id"] == "todo_current"
    row, = result["rows"]
    assert row["request_id"] == rid and row["agent_id"] == "agent-a"
    assert row["return_replies"] == [] and row["decision"]["status"] == "not_recorded"
    assert not {"source_id", "brief", "linked_todos", "agenda"} & row.keys()
    assert "Private instructions" not in json.dumps(result)
    assert request(dict(args, offset=1))["rows"] == []
    original, registration = tracking.query, source.read_bytes()

    # Exercise the HTTP projection separately from inbox validation. Older
    # deliveries may have no disposition and private diagnostics stay local.
    def versions(*a, **kw):
        page = original(*a, **kw)
        replies = [{"phase": "conclusion", "result_key": f"conclusion-{n:08d}",
                    "status": "delivered", "error": "Private diagnostics"} for n in range(1, 18)]
        replies[-2]["requester_disposition"] = "accepted"
        replies[-1]["requester_disposition"] = "rejected"
        page["rows"][0].update(return_replies=replies, evidence_unavailable=True)
        return page

    with monkeypatch.context() as patch:
        patch.setattr(tracking, "query", versions)
        history, = request()["rows"]
        replies = history["return_replies"]
        assert history["has_warnings"] and history["return_count"] == 17 and len(replies) == 16
        assert replies[0]["result_key"] == "conclusion-00000002"
        assert "requester_disposition" not in replies[0] and "Private diagnostics" not in json.dumps(history)
        assert [v["requester_disposition"] for v in replies[-2:]] == ["accepted", "rejected"]

    def change_source(*a, **kw):
        page = original(*a, **kw)
        source.write_bytes(registration + b" ")
        return page

    try:
        with monkeypatch.context() as patch:
            patch.setattr(tracking, "query", change_source)
            request(error=409)
    finally:
        source.write_bytes(registration)
    assert request()["rows"] == result["rows"] and read() == detail


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_exact_task_cli_http_preserve_full_current_and_retained_request(tmp_path, monkeypatch, provider):
    monkeypatch.syspath_prepend(str(Path(__file__).parent / "control_plane"))
    from canonical_authority_fixture import initialize_canonical_authority

    tail = " FINAL_ACCEPTANCE: read every requirement and preserve the original opener."
    text = "Inspect the complete current requirements. " + "A" * 880 + tail
    records = [{
        "schema_version": "todo_item_v0", "todo_id": todo_id, "index": index + 1,
        "role": "agent", "status": "done" if archived else "open", "done": archived,
        "archive_state": "archive" if archived else "active", "text": text,
        "source_section": "Completed Work Archive" if archived else "Agent Todo",
        "claimed_by": "agent-a", "task_class": "advancement_task", "priority": "P0",
    } for index, (todo_id, archived) in enumerate([("todo_current", False), ("todo_retained", True)])]
    state, runtime, registry = tmp_path / "state.md", tmp_path / "runtime", tmp_path / "registry.json"
    state.write_text("# Synthetic Goal\n\n## User Todo / Owner Review Reading Queue\n\n## Agent Todo\n\n## Completed Work Archive\n")
    projection = build_todo_runtime_shadow_projection(goal_id="reading-goal", todos=records, handoff_mode="soft_claim")
    initialize_canonical_authority(runtime, "reading-goal", projection, state_path=state, provider=provider)
    # The authoritative reader must work without a stale display file.
    state.unlink()
    registry.write_text(json.dumps({"common_runtime_root": str(runtime), "goals": [
        {"id": "reading-goal", "repo": str(tmp_path), "state_file": "state.md",
         "coordination": {"registered_agents": ["agent-a"], "agent_model": "peer_v1"}}]}))
    before = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="reading-goal")

    def cli(*args, expected_code=0):
        process = subprocess.run([sys.executable, "-c", "from loopx.cli import main; raise SystemExit(main())",
            "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
            "todo", "list", "--goal-id", "reading-goal", *args], capture_output=True, text=True, timeout=60)
        assert process.returncode == expected_code, process.stdout + process.stderr
        return json.loads(process.stdout)

    hot = cli()
    assert len(hot["todos"]) == 1 and len(hot["todos"][0]["text"]) == 500
    assert tail not in hot["todos"][0]["text"]
    for todo_id in ("todo_current", "todo_retained"):
        exact = cli("--todo-id", todo_id)
        assert exact["matched"] and exact["todo"]["text"] == text
        assert tail in exact["todo"]["text"]
        rejected = cli("--todo-id", todo_id, "--thin", expected_code=1)
        assert rejected["ok"] is False
        assert "Exact Todo reads return full requirements" in rejected["error"]
        assert "remove --thin" in rejected["error"]
        assert "FINAL_ACCEPTANCE" not in rejected["error"]

    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.registry_path, server.runtime_root_override, server.verbose = registry, str(runtime), False
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    base = f"http://127.0.0.1:{server.server_port}/api/chat/todo/detail"
    try:
        for todo_id, archived in [("todo_current", False), ("todo_retained", True)]:
            with urlopen(f"{base}?goal_id=reading-goal&todo_id={todo_id}") as response:
                detail = json.load(response)
            assert detail["goal_id"] == "reading-goal" and detail["todo_id"] == todo_id
            assert detail["text"] == text and detail["archive_state"] == ("archive" if archived else "active")
            assert "state_file" not in detail and "required_capabilities" not in detail and "authority_read" not in detail
            assert detail["review_basis"]["provider_revision"] == before["provider_revision"]
        for query, expected in [("goal_id=other-goal&todo_id=todo_current", 400),
                                ("goal_id=reading-goal&todo_id=todo_missing", 404),
                                ("goal_id=reading-goal&todo_id=../state.md", 400),
                                ("goal_id=reading-goal&todo_id=todo_current&todo_id=todo_retained", 400)]:
            with pytest.raises(HTTPError) as failure:
                urlopen(f"{base}?{query}")
            assert failure.value.code == expected
        with pytest.raises(HTTPError) as denied:
            urlopen(Request(f"{base}?goal_id=reading-goal&todo_id=todo_current", headers={"Origin": "https://unrelated.example"}))
        assert denied.value.code == 403
        saved = registry.with_suffix(".saved")
        registry.rename(saved)
        with pytest.raises(HTTPError) as unavailable:
            urlopen(f"{base}?goal_id=reading-goal&todo_id=todo_current")
        assert unavailable.value.code == 503
        saved.rename(registry)
        with urlopen(f"{base}?goal_id=reading-goal&todo_id=todo_current") as response:
            assert json.load(response)["text"] == text
        after = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="reading-goal")
        assert after["provider_revision"] == before["provider_revision"] and after["todos"] == before["todos"]
        assert not state.exists()

    finally:
        server.shutdown()
        server.server_close()
        worker.join()


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_explicit_task_read_with_conflicting_defaults(tmp_path, monkeypatch, capsys, provider):
    from loopx import paths
    from loopx.cli import main
    from tests.control_plane.canonical_authority_fixture import (
        promoted_create_fixture,
    )

    defaults = (tmp_path / "current", tmp_path / "legacy")
    for root in defaults:
        root.mkdir()
        (root / "machine.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(paths, "DEFAULT_RUNTIME_ROOT", defaults[0])
    monkeypatch.setattr(paths, "LEGACY_RUNTIME_ROOT", defaults[1])

    registry, runtime, state = promoted_create_fixture(tmp_path, provider=provider)
    registration = json.loads(registry.read_text(encoding="utf-8"))
    del registration["common_runtime_root"]
    registry.write_text(json.dumps(registration), encoding="utf-8")
    initial_state = state.read_bytes()

    def cli(*args, explicit=True):
        override = ["--runtime-root", str(runtime)] if explicit else []
        code = main(["--registry", str(registry), *override, "--format", "json",
                     "todo", *args, "--goal-id", "goal-a"])
        return code, json.loads(capsys.readouterr().out)

    body = "[P1] Read the committed task when both machine roots contain state."
    code, created = cli("add", "--role", "agent", "--text", body)
    assert code == 0 and created["ok"], created
    todo_id = created["todo_id"]
    assert created["projection_delivery"] == "pending"
    assert created["projection_outbox"]["retry_business_mutation"] is False
    canonical = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="goal-a")

    code, refused = cli("list", "--todo-id", todo_id, explicit=False)
    assert code == 1 and not refused["ok"]
    assert "Both default LoopX runtime roots contain state" in refused["error"]

    code, listed = cli("list", "--todo-id", todo_id)
    assert code == 0 and listed["todo"]["text"] == body, listed
    assert listed["authority_read"]["provider_revision"] == canonical["provider_revision"]

    with ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler) as server:
        server.registry_path, server.runtime_root_override, server.verbose = registry, str(runtime), False
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        url = (f"http://127.0.0.1:{server.server_port}/api/chat/todo/detail"
               f"?goal_id=goal-a&todo_id={todo_id}")
        try:
            with urlopen(url, timeout=30) as response:
                detail = json.load(response)
            assert detail["todo_id"] == todo_id and detail["text"] == body
            assert detail["review_basis"]["provider_revision"] == canonical["provider_revision"]
        finally:
            server.shutdown()
            worker.join()

    assert read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="goal-a") == canonical
    assert state.read_bytes() == initial_state
    for root in defaults:
        assert list(root.iterdir()) == [root / "machine.json"]
        assert (root / "machine.json").read_text(encoding="utf-8") == "{}"


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_source_bound_requirements_use_real_canonical_writer(tmp_path, monkeypatch, provider):
    monkeypatch.syspath_prepend(str(Path(__file__).parent / "control_plane"))
    from canonical_authority_fixture import promoted_create_fixture
    from loopx.control_plane.collaboration.action_store import ChatActionStore
    from loopx.chat.actions import ChatActionService
    from loopx.todos import add_goal_todo
    registry, runtime, state = promoted_create_fixture(tmp_path, provider=provider, goal_id="reading-goal")
    tail = " FINAL_ACCEPTANCE: preserve every original requirement."
    text = "[P1] Complete current requirements. " + "A" * 900 + tail
    todo_id = add_goal_todo(registry_path=registry, goal_id="reading-goal", role="agent",
        text=text, claimed_by="agent-a", agent_id="agent-a", task_class="advancement_task")["todo_id"]
    before = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="reading-goal")
    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.action_service = ChatActionService(store=ChatActionStore(runtime / "chat/actions"), registry_path=registry, runtime_root_override=str(runtime))
    server.registry_path, server.runtime_root_override, server.verbose = registry, str(runtime), False
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    base = f"http://127.0.0.1:{server.server_port}/api/chat/todo/detail"
    try:
        # The source read, not the bounded list, supplies both text and CAS.
        with urlopen(f"{base}?goal_id=reading-goal&todo_id={todo_id}") as response:
            detail = json.load(response)
        updated_text = text + " Preserve this additional acceptance requirement."
        service = server.action_service
        request = {"action_kind": "todo.update", "summary": "Save task requirements",
            "context": {"kind": "todo", "goal_id": "reading-goal", "todo_id": todo_id},
            "idempotency_key": "save-requirements", "normalized_parameters": {
                "goal_id": "reading-goal", "todo_id": todo_id, "agent_id": "agent-a",
                "operation": "edit", "text": updated_text, "review_basis": detail["review_basis"]}}
        proposal = service.preview(request)
        assert read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="reading-goal")["provider_revision"] == before["provider_revision"]
        applied = service.apply(proposal["proposal_id"])["proposal"]
        assert applied["status"] == "applied", json.dumps(applied, ensure_ascii=False)
        with urlopen(f"{base}?goal_id=reading-goal&todo_id={todo_id}") as response:
            saved = json.load(response)
        assert saved["text"] == updated_text and tail in saved["text"]
        assert service.apply(proposal["proposal_id"])["proposal"] == applied
        assert read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="reading-goal")["provider_revision"] == saved["review_basis"]["provider_revision"]
        with pytest.raises(ValueError, match="changed"):
            service.preview({**request, "idempotency_key": "stale-source"})
        with pytest.raises(ValueError, match="complete current source basis"):
            service.preview({**request, "idempotency_key": "partial-basis",
                "normalized_parameters": {**request["normalized_parameters"], "review_basis": {"provider_revision": "unknown"}}})
        with pytest.raises(ValueError, match="bounded visible text"):
            service.preview({**request, "idempotency_key": "old-quick-edit-bound",
                "normalized_parameters": {key: value for key, value in request["normalized_parameters"].items() if key != "review_basis"}})
        with pytest.raises(ValueError, match="bounded visible text"):
            service.preview({**request, "idempotency_key": "no-source-truncation",
                "normalized_parameters": {**request["normalized_parameters"],
                    "review_basis": saved["review_basis"], "text": "A" * 8001}})
        current_request = {**request, "idempotency_key": "intervening-writer",
            "normalized_parameters": {**request["normalized_parameters"], "text": updated_text + " A new intent.",
                "review_basis": saved["review_basis"]}}
        pending = service.preview(current_request)
        from loopx.todos import update_goal_todo
        update_goal_todo(registry_path=registry, goal_id="reading-goal", todo_id=todo_id,
            agent_id="agent-a", note="Independent progress")
        assert service.apply(pending["proposal_id"])["proposal"]["status"] == "stale"
        assert service.apply(proposal["proposal_id"])["proposal"] == applied

        with urlopen(f"{base}?goal_id=reading-goal&todo_id={todo_id}") as response:
            assert json.load(response)["text"] == updated_text
    finally:
        server.shutdown()
        server.server_close()
        worker.join()


def test_task_detail_exposes_continuous_monitor_schedule_fields(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parent / "control_plane"))
    from canonical_authority_fixture import initialize_canonical_authority

    project = tmp_path / "project"
    registry = project / ".loopx" / "registry.json"
    registry.parent.mkdir(parents=True)
    runtime = project / ".loopx" / "runtime"
    runtime.mkdir(parents=True)
    goal = {"id": "mon-goal", "repo": str(project), "state_file": "state.md",
            "coordination": {"registered_agents": ["steward"]}}
    registry.write_text(json.dumps({"common_runtime_root": ".loopx/runtime", "goals": [goal]}))
    state = runtime / "state.md"
    state.write_text("# Monitor Goal\n\n## Agent Todo\n\n## Completed Work Archive\n")
    records = [{
        "schema_version": "todo_item_v0",
        "todo_id": "todo_mon_1",
        "index": 1,
        "role": "agent",
        "status": "open",
        "done": False,
        "archive_state": "active",
        "text": "Watch PR queue",
        "source_section": "Agent Todo",
        "claimed_by": "steward",
        "task_class": "continuous_monitor",
        "target_key": "steward-gpt-mergeable-pr-monitor",
        "cadence": "6h",
        "next_due_at": "2026-12-05T06:00:00Z",
        "last_checked_at": "2026-12-05T00:00:00Z",
        "watch_only": True,
    }]
    initialize_canonical_authority(
        runtime, "mon-goal",
        build_todo_runtime_shadow_projection(goal_id="mon-goal", todos=records, handoff_mode="soft_claim"),
        state_path=state, provider="sqlite",
    )
    state.unlink()

    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.registry_path, server.runtime_root_override, server.verbose = registry, str(runtime), False
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/api/chat/todo/detail?goal_id=mon-goal&todo_id=todo_mon_1"
        with urlopen(url, timeout=30) as response:
            detail = json.load(response)
        assert detail["task_class"] == "continuous_monitor"
        assert detail["target_key"] == "steward-gpt-mergeable-pr-monitor"
        assert detail["cadence"] == "6h"
        assert detail["next_due_at"] == "2026-12-05T06:00:00Z"
        assert detail["last_checked_at"] == "2026-12-05T00:00:00Z"
        assert detail["watch_only"] is True
    finally:
        server.shutdown()
        server.server_close()
        worker.join()
