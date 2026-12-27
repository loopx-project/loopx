"""Reviewed App creates must retain their revision through the actual write."""
import json
from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection
from threading import Thread

import pytest

import loopx.chat as chat
from canonical_authority_fixture import (
    change_unrelated_goal_title,
    ensure_unrelated_goal_in_registry,
    initialize_canonical_authority,
    managed_module_sqlite_runtime,
    promoted_create_fixture,
)
from loopx.control_plane.collaboration.action_store import ChatActionStore
from loopx.chat.actions import ChatActionService
from loopx.chat.server import ChatHTTPServer, ChatRequestHandler
from loopx.control_plane.coordination.local_authority import read_canonical_todos_if_promoted
from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
from loopx.control_plane.todos.mutation_api import add_goal_todo, update_goal_todo


@pytest.fixture(autouse=True, scope="module")
def _module_sqlite_runtime(tmp_path_factory):
    with managed_module_sqlite_runtime(tmp_path_factory, prefix="chat-reviewed-create-"):
        yield


@pytest.mark.parametrize(
    ("provider", "route", "kind"),
    [
        ("file", "serving", "todo.create"),
        ("sqlite", "registered", "monitor.create"),
        ("file", "shared-directory", "todo-review"),
        ("sqlite", "shared-unbound", "todo.create"),
        ("file", "registered", "monitor.create"),
        ("sqlite", "serving", "todo-review"),
    ],
)
def test_http_create_uses_goal_runtime(tmp_path, monkeypatch, provider, route, kind):
    source_registry, runtime, state = promoted_create_fixture(tmp_path, provider=provider)
    registry = source_registry
    monkeypatch.setattr("loopx.paths.DEFAULT_RUNTIME_ROOT", tmp_path / "ambient-current")
    monkeypatch.setattr("loopx.paths.LEGACY_RUNTIME_ROOT", tmp_path / "ambient-legacy")
    serving_root = runtime
    decoy = None
    if route == "serving":
        registration = json.loads(registry.read_text())
        del registration["common_runtime_root"]
        registry.write_text(json.dumps(registration))
    else:
        (tmp_path / "other").mkdir()
        _, decoy_root, _ = promoted_create_fixture(tmp_path / "other", provider=provider)
        decoy = read_canonical_todos_if_promoted(runtime_root=decoy_root, goal_id="goal-a")
        serving_root = decoy_root if route == "registered" else tmp_path / "chat-storage"
    if route.startswith("shared"):
        registration = json.loads(registry.read_text())
        registration.update(registry_role="global-local", common_runtime_root=str(decoy_root))
        if route == "shared-unbound":
            del registration["common_runtime_root"]
        registration["goals"][0]["source_registry"] = str(source_registry)
        registry = tmp_path / "directory.json"
        registry.write_text(json.dumps(registration))
    before = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="goal-a")
    store = ChatActionStore(serving_root / "chat" / "actions")
    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.registry_path, server.runtime_root_override, server.verbose = registry, str(serving_root), False
    server.action_store = store
    server.action_service = ChatActionService(store=store, registry_path=registry,
        runtime_root_override=str(serving_root))
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    connection = HTTPConnection(*server.server_address, timeout=30)

    def request(method, path, body=None):
        connection.request(method, path, None if body is None else json.dumps(body),
                           {"Content-Type": "application/json"})
        response = connection.getresponse()
        return response.status, json.loads(response.read())

    text = "Review the project index"
    after_interrupted_create = None
    try:
        if kind == "todo-review":
            intent = {"goal_id": "goal-a", "text": text}
            code, preview = request("POST", "/api/chat/todo/dry-run", intent)
            assert code == 200, preview
            apply_path, confirmation = "/api/chat/todo/apply", {**intent, "preview_id": preview["preview_id"]}
        else:
            parameters = {"goal_id": "goal-a", "agent_id": "agent-a"}
            if kind == "monitor.create":
                parameters.update(target=text, target_key="index-check", cadence="2h",
                                  timezone="UTC", stop_condition="watch_only")
            else:
                parameters.update(text=text, priority="P2")
            code, preview = request("POST", "/api/actions/preview", {
                "action_kind": kind, "summary": text, "normalized_parameters": parameters,
                "context": {"kind": "goal", "goal_id": "goal-a"}, "idempotency_key": "review-index",
            })
            assert code == 201, preview
            action_path = f"/api/actions/{preview['proposal']['proposal_id']}"
            if kind == "todo.create" and route == "shared-directory":
                original = source_registry.read_text()
                changed = json.loads(original)
                changed["goals"][0]["coordination"]["registered_agents"] = ["another-agent"]
                source_registry.write_text(json.dumps(changed))
                refused_code, refused = request("POST", f"{action_path}/apply", {})
                assert refused_code == 400 and "no longer registered" in refused["error"], refused
                assert read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="goal-a") == before
                source_registry.write_text(original)
            if kind == "monitor.create" and route == "shared-directory":
                original = source_registry.read_text()
                source_registry.unlink()
                unavailable_code, unavailable = request("POST", f"{action_path}/apply", {})
                assert unavailable_code == 400 and unavailable["error_code"] == "invalid_action_apply", unavailable
                assert str(tmp_path) not in json.dumps(unavailable)
                assert read_canonical_todos_if_promoted(runtime_root=decoy_root, goal_id="goal-a") == decoy
                source_registry.write_text(json.dumps({**json.loads(original),
                    "common_runtime_root": str(decoy_root)}))
                refused_code, refused = request("POST", f"{action_path}/apply", {})
                assert refused_code == 409 and refused["proposal"]["status"] == "stale", refused
                assert read_canonical_todos_if_promoted(runtime_root=decoy_root, goal_id="goal-a") == decoy
                source_registry.write_text(original)
                code, preview = request("POST", f"{action_path}/regenerate", {})
                assert code == 201, preview
                action_path = f"/api/actions/{preview['proposal']['proposal_id']}"
            apply_path, confirmation = f"{action_path}/apply", {}

        assert read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="goal-a") == before
        assert text not in state.read_text()
        if kind == "monitor.create" and route == "registered":
            original_registration = registry.read_text()

            def retarget_at_write(**kwargs):
                changed = json.loads(original_registration)
                changed["common_runtime_root"] = str(decoy_root)
                registry.write_text(json.dumps(changed))
                return add_goal_todo(**kwargs)

            with monkeypatch.context() as fault:
                fault.setattr("loopx.chat.todo_creation.add_goal_todo", retarget_at_write)
                code, refused = request("POST", apply_path, confirmation)
            assert code == 409 and refused["proposal"]["status"] == "stale", refused
            assert read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="goal-a") == before
            assert read_canonical_todos_if_promoted(runtime_root=decoy_root, goal_id="goal-a") == decoy
            registry.write_text(original_registration)
            assert request("POST", f"{action_path}/regenerate", {})[0] == 409
            code, preview = request("POST", "/api/actions/preview", {
                "action_kind": kind, "summary": text, "normalized_parameters": parameters,
                "context": {"kind": "goal", "goal_id": "goal-a"}, "idempotency_key": "new-reviewed-index",
            })
            assert code == 201, preview
            apply_path = f"/api/actions/{preview['proposal']['proposal_id']}/apply"

            def interrupt_after_create(*args, **kwargs):
                raise OSError("Interrupted after the reviewed Monitor was created")

            monitor_time = datetime.now(timezone.utc).replace(microsecond=0)
            monkeypatch.setattr("loopx.chat.actions.now_utc", lambda: monitor_time)
            monkeypatch.setattr("loopx.control_plane.todos.provider_create.now_local", lambda: monitor_time.isoformat())
            with monkeypatch.context() as fault:
                fault.setattr(store, "apply", interrupt_after_create)
                code, interrupted = request("POST", apply_path, confirmation)
            assert code == 424 and interrupted["error_code"] == "canonical_action_failed", interrupted
            after_interrupted_create = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="goal-a")
            assert int(after_interrupted_create["cursor"]) == int(before["cursor"]) + 1
            created, = after_interrupted_create["todos"]
            assert datetime.fromisoformat(created["next_due_at"]) == monitor_time + timedelta(hours=2)
            monitor_time += timedelta(minutes=1)
        code, applied = request("POST", apply_path, confirmation)
        assert code == 200, applied
        receipt = applied["receipt"] if kind == "todo-review" else applied["proposal"]["receipt"]
        todo_id = receipt["todo_id"] if kind == "todo-review" else receipt["resource_ids"]["todo_id"]
        saved = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="goal-a")
        if after_interrupted_create is not None:
            assert saved == after_interrupted_create
        assert len(saved["todos"]) == 1
        todo = saved["todos"][0]
        assert todo["todo_id"] == todo_id and text in todo["text"]
        assert text in state.read_text()
        if kind != "todo-review":
            assert todo["claimed_by"] == "agent-a"
            if kind == "monitor.create":
                assert (todo["task_class"], todo["cadence"], todo["target_key"]) == (
                    "continuous_monitor", "2h", "index-check")
                assert todo["next_due_at"]
            else:
                assert todo["priority"] == "P2"
            assert request("POST", apply_path, confirmation) == (code, applied)
            assert read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="goal-a") == saved
        detail_code, detail = request("GET", f"/api/chat/todo/detail?goal_id=goal-a&todo_id={todo_id}")
        assert detail_code == 200, detail
        assert detail["review_basis"]["provider_revision"] == saved["provider_revision"]
        if decoy is not None:
            assert read_canonical_todos_if_promoted(runtime_root=decoy_root, goal_id="goal-a") == decoy
    finally:
        connection.close()
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)


@pytest.mark.parametrize(
    ("provider", "timing"),
    [
        ("file", "before-confirmation"),
        ("sqlite", "between-preview-reads"),
        ("file", "after-final-preview"),
    ],
)
def test_concurrent_create_refuses_reviewed_intent(tmp_path, monkeypatch, provider, timing):
    registry, runtime, _ = promoted_create_fixture(tmp_path, provider=provider)
    preview = chat.build_todo_review_preview(
        registry_path=registry, goal_id="goal-a", text="Reviewed request")

    def independent_write():
        add_goal_todo(registry_path=registry, goal_id="goal-a", role="agent",
            text="Independent accepted request")

    if timing == "before-confirmation":
        independent_write()
    else:
        original = chat._add_review_todo

        def interleaved(**kwargs):
            if (timing == "after-final-preview" and not kwargs["dry_run"]) or (
                timing == "between-preview-reads" and kwargs["dry_run"] and kwargs.get("operation_id")
            ):
                independent_write()
            return original(**kwargs)

        monkeypatch.setattr(chat, "_add_review_todo", interleaved)
    with pytest.raises(chat.TodoReviewPreviewConflict) as conflict:
        chat.apply_todo_review_preview(registry_path=registry, goal_id="goal-a",
            text="Reviewed request", preview_id=preview["preview_id"])
    assert conflict.value.receipt["status"] == "not_applied"
    assert conflict.value.receipt["write_attempted"] is (timing == "after-final-preview")
    assert ("current_preview_id" in conflict.value.receipt) is (timing == "before-confirmation")
    snapshot = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="goal-a")
    assert [todo["text"] for todo in snapshot["todos"]] == ["[P1] Independent accepted request"]
    if timing != "before-confirmation":
        monkeypatch.setattr(chat, "_add_review_todo", original)
    refreshed = chat.build_todo_review_preview(
        registry_path=registry, goal_id="goal-a", text="Reviewed request")
    applied = chat.apply_todo_review_preview(registry_path=registry, goal_id="goal-a",
        text="Reviewed request", preview_id=refreshed["preview_id"])
    assert applied["todo"]["todo_id"] == refreshed["todo"]["todo_id"]
    snapshot = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="goal-a")
    assert {todo["text"] for todo in snapshot["todos"]} == {"[P1] Independent accepted request", "[P1] Reviewed request"}


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_current_review_creates_once_and_duplicate_remains_noop(tmp_path, provider):
    registry, runtime, _ = promoted_create_fixture(tmp_path, provider=provider)
    for _ in range(2):
        before = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="goal-a")
        preview = chat.build_todo_review_preview(
            registry_path=registry, goal_id="goal-a", text="Reviewed request")
        assert chat.build_todo_review_preview(
            registry_path=registry, goal_id="goal-a", text="Reviewed request") == preview
        assert read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="goal-a") == before
        result = chat.apply_todo_review_preview(registry_path=registry, goal_id="goal-a",
            text="Reviewed request", preview_id=preview["preview_id"])
        assert result["applied"] is True
        assert result["todo"]["todo_id"] == preview["todo"]["todo_id"]
    snapshot = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="goal-a")
    assert [todo["text"] for todo in snapshot["todos"]] == ["[P1] Reviewed request"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_changed_intent_cannot_apply_another_preview(tmp_path, provider):
    registry, runtime, _ = promoted_create_fixture(tmp_path, provider=provider)
    preview = chat.build_todo_review_preview(
        registry_path=registry, goal_id="goal-a", text="Reviewed request")
    before = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="goal-a")
    for changed in ({"text": "Different request"}, {"text": "Reviewed request", "priority": "P0"}):
        with pytest.raises(chat.TodoReviewPreviewConflict):
            chat.apply_todo_review_preview(registry_path=registry, goal_id="goal-a",
                preview_id=preview["preview_id"], **changed)
        assert read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="goal-a") == before


@pytest.mark.parametrize(
    ("provider", "change"),
    [
        ("file", "same"),
        ("sqlite", "directory"),
        ("file", "runtime"),
        ("sqlite", "registration"),
        ("file", "store"),
        ("sqlite", "unrelated_todo"),
        ("file", "edited_todo"),
        ("sqlite", "lost_assignment_checkpoint"),
        ("file", "directory_during_assignment"),
        ("sqlite", "unrelated_goal"),
        ("file", "legacy_same"),
        ("sqlite", "legacy_runtime"),
        ("file", "legacy_registration"),
        ("sqlite", "legacy_store"),
        ("file", "legacy_unrelated_todo"),
        ("sqlite", "legacy_edited_todo"),
        ("file", "legacy_saved_assignment"),
        ("sqlite", "legacy_unrelated_goal"),
        ("file", "legacy_wrong_assignment"),
        ("sqlite", "legacy_assigned_store"),
        ("file", "legacy_lost_assignment_checkpoint"),
        ("sqlite", "legacy_independent_reassignment"),
        ("file", "legacy_creation_only_note"),
    ],
)
def test_interrupted_assignment_keeps_the_created_todo_source(tmp_path, monkeypatch, provider, change):
    legacy = change.startswith("legacy_")
    change = change.removeprefix("legacy_")
    creation_only = change == "creation_only_note"
    legacy_saved = change in {"saved_assignment", "wrong_assignment", "assigned_store"}
    legacy_unverified_assignment = legacy and change in {"lost_assignment_checkpoint", "independent_reassignment"}
    legacy_assigned = legacy_saved or legacy_unverified_assignment
    if change == "assigned_store":
        change = "store"
    goal_id = "goal-a"
    original_registry, original_root, _ = promoted_create_fixture(
        tmp_path / "original", provider=provider, registered_agents=["agent-a", "agent-b"],
    )
    if change == "unrelated_goal":
        ensure_unrelated_goal_in_registry(original_registry, goal_id)
    original_registration = original_registry.read_text()
    replacement_root = tmp_path / "replacement" / "runtime"
    replacement_state = replacement_root.parent / "state.md"
    replacement_state.parent.mkdir()
    replacement_state.write_text("# Other Goal\n\n## Agent Todo\n\n## Completed Work Archive\n")
    replacement_registry = replacement_root.parent / "registry.json"
    replacement_doc = json.loads(original_registration)
    replacement_doc["common_runtime_root"] = str(replacement_root)
    replacement_doc["goals"][0].update(repo=str(replacement_state.parent), state_file=replacement_state.name)
    replacement_registry.write_text(json.dumps(replacement_doc))
    directory = tmp_path / "directory.json"
    directory_doc = json.loads(replacement_registry.read_text())
    directory_doc["registry_role"] = "global-local"
    directory_doc["goals"][0]["source_registry"] = str(original_registry)
    original_directory = json.dumps(directory_doc)
    directory.write_text(original_directory)
    store = ChatActionStore(tmp_path / "chat" / "actions")
    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.registry_path, server.runtime_root_override, server.verbose = directory, str(tmp_path / "chat"), False
    server.action_store = store
    server.action_service = ChatActionService(store=store, registry_path=directory)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    connection = HTTPConnection(*server.server_address, timeout=40)
    checkpoint = store.save_checkpoint

    def write_checkpoint(proposal_id, *, step, receipt, **kwargs):
        saved = checkpoint(proposal_id, step=step, receipt=receipt, **kwargs)
        if step == "todo_created":
            raise OSError("Interrupted after creating the Todo and before assigning it")
        return saved

    def post(path, body):
        connection.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
        response = connection.getresponse()
        return response.status, json.loads(response.read())

    def read(runtime):
        return read_canonical_todos_if_promoted(runtime_root=runtime, goal_id=goal_id)

    try:
        text = "Prepare the original delivery"
        request = {
            "action_kind": "todo.create",
            "summary": text,
            "normalized_parameters": {"goal_id": goal_id, "text": text},
            "context": {"kind": "goal", "goal_id": goal_id}, "idempotency_key": "reviewed-original",
        }
        if not creation_only:
            request["normalized_parameters"]["agent_id"] = "agent-a"
        if legacy:
            # Use the original operation identity and checkpoint format.
            preview = chat.build_todo_review_preview(registry_path=original_registry, goal_id=goal_id, text=text)
            proposal = store.create_preview(**request, expected_state_fingerprint=preview["preview_id"],
                permission_classification="durable_write", validation_evidence=[], available_transitions=["apply", "cancel"])
            proposal_id = proposal["proposal_id"]
            store.start_apply(proposal_id)
            receipt = chat.apply_todo_review_preview(registry_path=original_registry, goal_id=goal_id,
                text=text, preview_id=preview["preview_id"])["receipt"]
            checkpoint(proposal_id, step="todo_created", receipt={"todo_id": receipt["todo_id"], "canonical_receipt": receipt})
            if change == "lost_assignment_checkpoint":
                add_goal_todo(registry_path=original_registry, goal_id=goal_id,
                    role="agent", text="Independent work in the same Goal")
            if legacy_assigned:
                # An independently authorized update can have the same assignee,
                # actor and authority reason as the legacy confirmation.
                operation_id = "independent-assignment" if change == "independent_reassignment" else None
                update_goal_todo(registry_path=original_registry, goal_id=goal_id,
                    todo_id=receipt["todo_id"], claimed_by="agent-a", agent_id="agent-a",
                    authority_reason="owner-confirmed typed Chat action", update_operation_id=operation_id)
            if change == "independent_reassignment":
                update_goal_todo(registry_path=original_registry, goal_id=goal_id, todo_id=receipt["todo_id"],
                    claimed_by="agent-b", agent_id="agent-a", update_operation_id="independent-reassignment")
            if legacy_saved:
                checkpoint(proposal_id, step="todo_assigned", receipt={
                    "todo_id": receipt["todo_id"],
                    "agent_id": "another-agent" if change == "wrong_assignment" else "agent-a",
                })
            store.mark_failed(proposal_id, error_code="canonical_action_failed", message="Interrupted before confirmation")
        else:
            code, preview = post("/api/actions/preview", request)
            assert code == 201, preview
            proposal_id = preview["proposal"]["proposal_id"]
            with monkeypatch.context() as fault:
                fault.setattr(store, "save_checkpoint", write_checkpoint)
                code, interrupted = post(f"/api/actions/{proposal_id}/apply", {})
            assert code == 424 and interrupted["error_code"] == "canonical_action_failed", interrupted
        path = f"/api/actions/{proposal_id}/apply"
        created = store.load(proposal_id)["checkpoint"]["steps"]["todo_created"]
        todo_id = created["todo_id"]
        if change == "unrelated_goal":
            change_unrelated_goal_title(original_registry)
        original = read(original_root)
        original_todo = next(row for row in original["todos"] if row["todo_id"] == todo_id)
        expected_assignee = "agent-b" if change == "independent_reassignment" else ("agent-a" if legacy_assigned else None)
        assert original_todo.get("claimed_by") == expected_assignee
        if creation_only:
            note = "The export now includes the backup manifest."
            update_goal_todo(registry_path=original_registry, goal_id=goal_id, todo_id=todo_id,
                agent_id="agent-a", note=note)
            edited = read(original_root)
            assert edited["todos"][0]["note"] == note
            for _ in range(2):
                code, applied = post(path, {})
                assert code == 200 and applied["proposal"]["status"] == "applied", applied
                receipt = applied["proposal"]["receipt"]
                assert receipt["canonical_receipt"] == created["canonical_receipt"]
                assert receipt["resource_ids"] == {"goal_id": goal_id, "todo_id": todo_id}
                assert "todo_assigned" not in applied["proposal"]["checkpoint"]["steps"]
                assert read(original_root) == edited
            return
        if change == "saved_assignment":
            from loopx.control_plane.todos import provider_projection

            def display_unavailable(**kwargs):
                raise OSError("synthetic display outage")

            with monkeypatch.context() as fault:
                fault.setattr(provider_projection, "project_current_canonical_todos", display_unavailable)
                _, result = post(path, {})
                failure = result["proposal"]["failure"]
                assert failure["error_code"] == "canonical_create_projection_pending"
                assert failure["details"]["operation_id"] == f"chat-todo:{created['canonical_receipt']['preview_id']}"
                assert read(original_root) == original
            code, refused = post(f"/api/actions/{proposal_id}/regenerate", {})
            assert code == 409 and refused["error_code"] == "action_conflict", refused
            assert read(original_root) == original

        # Same public ids, independently initialized authority and different content.
        replacement_record = {**original_todo, "text": "[P1] Unrelated replacement work",
                              "title": "Unrelated replacement work"}
        initialize_canonical_authority(replacement_root, goal_id,
            build_todo_runtime_shadow_projection(goal_id=goal_id, todos=[replacement_record],
                                                 handoff_mode="soft_claim"),
            state_path=replacement_state, provider=provider)
        replacement = read(replacement_root)
        saved_root = original_root.with_name("saved-runtime")
        if change == "directory":
            directory_doc["goals"][0]["source_registry"] = str(replacement_registry)
            directory.write_text(json.dumps(directory_doc))
        elif change == "runtime":
            changed = json.loads(original_registration)
            changed["common_runtime_root"] = str(replacement_root)
            original_registry.write_text(json.dumps(changed))
        elif change == "registration":
            revoked = json.loads(original_registration)
            revoked["goals"][0]["coordination"]["registered_agents"] = ["another-agent"]
            original_registry.write_text(json.dumps(revoked))
        elif change == "store":
            original_root.rename(saved_root)
            replacement_root.rename(original_root)
        if change in {"directory", "runtime", "registration", "store"}:
            code, denied = post(path, {})
            if legacy:
                assert code == 409 and denied["error_code"] == "protected_action", denied
                assert denied["proposal"]["checkpoint"]["steps"]["todo_created"] == created
                assert todo_id in denied["gate"]["summary"]
            else:
                assert code == 400 and "receipt" not in denied, denied
            if change == "store":
                assert read(original_root) == replacement
                original_root.rename(replacement_root)
                saved_root.rename(original_root)
            assert read(original_root) == original and read(replacement_root) == replacement
            saved_steps = store.load(proposal_id)["checkpoint"]["steps"]
            expected_steps = {"todo_created"} if legacy else {"todo_create_prepared", "todo_created"}
            if legacy_saved:
                expected_steps.add("todo_assigned")
            assert set(saved_steps) == expected_steps
            assert saved_steps["todo_created"] == created
            directory.write_text(original_directory)
            original_registry.write_text(original_registration)
        if change == "directory_during_assignment":
            from loopx.control_plane.todos import provider_update

            dispatch = provider_update._dispatch_canonical_todo_update

            def retarget_before_dispatch(request, *, registry_path):
                directory_doc["goals"][0]["source_registry"] = str(replacement_registry)
                directory.write_text(json.dumps(directory_doc))
                return dispatch(request, registry_path=registry_path)

            with monkeypatch.context() as fault:
                fault.setattr(provider_update, "_dispatch_canonical_todo_update", retarget_before_dispatch)
                code, denied = post(path, {})
            assert code == 400 and "receipt" not in denied, denied
            assert directory.read_text() != original_directory
            assert read(original_root) == original and read(replacement_root) == replacement
            directory.write_text(original_directory)
        if change == "edited_todo":
            update_goal_todo(registry_path=original_registry, goal_id=goal_id, todo_id=todo_id,
                agent_id="agent-a", text="A different assignment")
            edited = read(original_root)
            code, denied = post(path, {})
            if legacy:
                assert code == 409 and denied["error_code"] == "protected_action", denied
                assert denied["proposal"]["checkpoint"]["steps"]["todo_created"] == created
            else:
                assert code == 400 and "receipt" not in denied, denied
                assert "original receipt" in str(denied)
            assert read(original_root) == edited and read(replacement_root) == replacement
            return
        if not legacy_unverified_assignment and change in {"unrelated_todo", "lost_assignment_checkpoint"}:
            added = add_goal_todo(registry_path=original_registry, goal_id=goal_id,
                role="agent", text="Independent work in the same Goal")
            original = read(original_root)
            unrelated_todo = next(row for row in original["todos"] if row["todo_id"] == added["todo_id"])
        if not legacy and change == "lost_assignment_checkpoint":
            def lose_assignment_checkpoint(proposal_id, *, step, receipt, **kwargs):
                if step == "todo_assigned":
                    raise OSError("Interrupted after assigning the original Todo")
                return checkpoint(proposal_id, step=step, receipt=receipt, **kwargs)

            with monkeypatch.context() as fault:
                fault.setattr(store, "save_checkpoint", lose_assignment_checkpoint)
                code, failed = post(path, {})
            assert code == 424 and failed["error_code"] == "canonical_action_failed", failed
            assigned_without_checkpoint = read(original_root)
            assert int(assigned_without_checkpoint["cursor"]) == int(original["cursor"]) + 1
        if legacy_unverified_assignment:
            for _ in range(2):
                code, result = post(path, {})
                assert code == 409 and result["error_code"] == "protected_action", result
                assert f"created Todo {todo_id}" in result["gate"]["summary"], result
                assert f"current assignee is {expected_assignee}" in result["gate"]["summary"], result
                assert result["proposal"]["checkpoint"]["steps"] == {"todo_created": created}
                assert not result["proposal"].get("receipt")
                assert read(original_root) == original and read(replacement_root) == replacement
            return
        code, applied = post(path, {})
        if change == "wrong_assignment":
            assert code == 409 and applied["error_code"] == "protected_action", applied
            assert read(original_root) == original and read(replacement_root) == replacement
            return
        assert code == 200 and applied["proposal"]["status"] == "applied", applied
        assert applied["proposal"]["receipt"]["canonical_receipt"] == created["canonical_receipt"]
        final = read(original_root)
        assigned = next(row for row in final["todos"] if row["todo_id"] == todo_id)
        assert assigned["claimed_by"] == "agent-a"
        assert len(final["todos"]) == len(original["todos"])
        if change in {"unrelated_todo", "lost_assignment_checkpoint"}:
            assert next(row for row in final["todos"] if row["todo_id"] == unrelated_todo["todo_id"]) == unrelated_todo
        if not legacy and change == "lost_assignment_checkpoint":
            assert final == assigned_without_checkpoint
        assert int(final["cursor"]) == int(original["cursor"]) + (0 if legacy_assigned else 1)
        assert post(path, {}) == (code, applied)
        assert read(original_root) == final and read(replacement_root) == replacement
    finally:
        connection.close()
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)


@pytest.mark.parametrize(
    ("provider", "operation"),
    [
        ("file", "edit"),
        ("sqlite", "complete"),
        ("file", "monitor.stop"),
        ("sqlite", "gate.resolve"),
    ],
)
def test_existing_chat_actions_and_detail_follow_the_same_goal_source(tmp_path, provider, operation):
    goal_id = "goal-a"
    source, root, _ = promoted_create_fixture(tmp_path / "source", provider=provider)
    shared, shared_root, _ = promoted_create_fixture(tmp_path / "shared", provider=provider)
    kind = {"monitor.stop": "monitor.update", "gate.resolve": "gate.resolve"}.get(operation, "todo.update")

    def add(registry, text):
        if kind == "monitor.update":
            intent = {"task_class": "continuous_monitor", "claimed_by": "agent-a",
                "monitor_metadata": {"cadence": "2h", "target_key": text, "watch_only": "true"}}
        elif kind == "gate.resolve":
            intent = {"task_class": "user_gate", "blocks_agent": "agent-a"}
        else:
            intent = {"task_class": "advancement_task", "claimed_by": "agent-a"}
        return add_goal_todo(registry_path=registry, goal_id=goal_id, text=text,
            role="user" if kind == "gate.resolve" else "agent", **intent)["todo_id"]

    todo_id = add(source, "Review source task")
    shared_id = add(shared, "Shared decoy task")
    def read(runtime):
        return read_canonical_todos_if_promoted(runtime_root=runtime, goal_id=goal_id)

    source_before, shared_before = read(root), read(shared_root)
    directory = tmp_path / "directory.json"
    doc = json.loads(shared.read_text())
    doc["registry_role"] = "global-local"
    doc["goals"][0]["source_registry"] = str(source)
    directory.write_text(json.dumps(doc))
    store = ChatActionStore(tmp_path / "chat" / "actions")
    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.registry_path, server.runtime_root_override, server.verbose = directory, str(tmp_path / "chat"), False
    server.action_store = store
    server.action_service = ChatActionService(store=store, registry_path=directory)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    connection = HTTPConnection(*server.server_address, timeout=40)

    def request(method, path, body=None):
        connection.request(method, path, None if body is None else json.dumps(body),
                           {"Content-Type": "application/json"})
        response = connection.getresponse()
        return response.status, json.loads(response.read())

    def detail(task_id):
        return request("GET", f"/api/chat/todo/detail?goal_id={goal_id}&todo_id={task_id}")

    def preview(task_id, key, review_basis=None):
        intent = {"goal_id": goal_id, "todo_id": task_id, "agent_id": "agent-a"}
        if kind == "gate.resolve":
            intent.update(decision="approve")
        elif kind == "monitor.update":
            intent.update(operation="stop")
        else:
            intent.update(operation=operation)
            if operation == "edit":
                intent.update(text="Reviewed authoritative requirements")
                if review_basis:
                    intent["review_basis"] = review_basis
            else:
                intent.update(note="Completed the selected task")
        return request("POST", "/api/actions/preview", {
            "action_kind": kind, "summary": "Apply a source Task action",
            "context": {"kind": "goal", "goal_id": goal_id},
            "normalized_parameters": intent, "idempotency_key": key,
        })

    try:
        basis = None
        if kind != "gate.resolve":
            code, shown = detail(todo_id)
            assert code == 200, shown
            basis = shown["review_basis"]
            assert shown["text"] == source_before["todos"][0]["text"]
            assert detail(shared_id)[0] == 404
        code, refused = preview(shared_id, "shared-only")
        assert code == 400 and refused.get("ok") is False, refused

        code, proposal = preview(todo_id, "authoritative", basis)
        assert code == 201, proposal
        preview_basis = proposal["proposal"]["canonical_update_basis"]
        assert preview_basis["provider_revision"] == source_before["provider_revision"]
        if basis is not None:
            assert preview_basis["source_identity"] == basis["source_identity"]
        assert read(root) == source_before and read(shared_root) == shared_before
        path = f"/api/actions/{proposal['proposal']['proposal_id']}/apply"
        code, response = request("POST", path, {})
        assert code == 200 and response["proposal"]["status"] == "applied", response
        after = read(root)
        assert int(after["cursor"]) == int(source_before["cursor"]) + 1
        (updated,) = after["todos"]
        if operation == "edit":
            assert updated["text"] == "[P1] Reviewed authoritative requirements"
            assert detail(todo_id)[1]["text"] == updated["text"]
        else:
            assert updated["status"] == "done"
        assert request("POST", path, {}) == (code, response)
        assert read(root) == after and read(shared_root) == shared_before
    finally:
        connection.close()
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)
