"""Recover the original Chat confirmation against the real Todo providers."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from http.client import HTTPConnection
import json
from threading import Event, Thread

import pytest

from canonical_authority_fixture import promoted_create_fixture
from loopx.capabilities.native_chat import steward_monitor, steward_monitor_scope
from loopx.chat import apply_todo_review_preview, build_todo_review_preview, todo_action_create, todo_creation
from loopx.chat.todo_source import ChatTodoSourceChanged
from loopx.control_plane.collaboration.action_store import ActionConflictError, ChatActionStore
from loopx.chat.actions import ChatActionService
from loopx.control_plane.coordination.local_authority import read_canonical_todos_if_promoted
from loopx.control_plane.todos import provider_create
from loopx.control_plane.todos.mutation_api import add_goal_todo, update_goal_todo

pytestmark = pytest.mark.usefixtures("shared_module_sqlite_runtime")


@pytest.fixture(params=["file", "sqlite"])
def confirmation(tmp_path, monkeypatch, request):
    registry, runtime, _ = promoted_create_fixture(
        tmp_path, provider=request.param, registered_agents=["agent-a", "agent-b"],
    )
    service = ChatActionService(store=ChatActionStore(runtime / "chat" / "actions"),
                                registry_path=registry)
    return service, registry, runtime, request.param


def _preview(service, kind, key, *, agent=None):
    parameters = {"goal_id": "goal-a"}
    if kind == "monitor.create":
        parameters.update(agent_id="agent-a", target="Review service availability",
                          target_key="service-health", cadence="2h", timezone="UTC",
                          stop_condition="watch_only")
    else:
        parameters.update(text="Review service availability", priority="P2")
        if agent:
            parameters["agent_id"] = agent
    return service.preview({
        "action_kind": kind, "summary": "Review service availability",
        "normalized_parameters": parameters, "context": {"kind": "goal", "goal_id": "goal-a"},
        "idempotency_key": key,
    })["proposal_id"]


def _snapshot(runtime):
    return read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="goal-a")


def _interrupt_after_create(service, monkeypatch, kind):
    lost = []
    if kind == "todo.create":
        checkpoint = service.store.save_checkpoint

        def save(proposal_id, *, step, receipt, **kwargs):
            if step == "todo_created" and not lost:
                lost.append(receipt["canonical_receipt"])
                raise OSError("interrupted after provider commit")
            return checkpoint(proposal_id, step=step, receipt=receipt, **kwargs)

        monkeypatch.setattr(service.store, "save_checkpoint", save)
    else:
        apply = service.store.apply

        def save(proposal_id, *, current_state_fingerprint, receipt, **kwargs):
            if receipt.get("outcome") == "monitor_created" and not lost:
                lost.append(receipt)
                raise OSError("interrupted after provider commit")
            return apply(proposal_id, current_state_fingerprint=current_state_fingerprint, receipt=receipt, **kwargs)

        monkeypatch.setattr(service.store, "apply", save)
    return lost


@pytest.mark.parametrize("kind", ["todo.create", "monitor.create"])
def test_lost_chat_confirmation_recovers_original_create(confirmation, monkeypatch, kind):
    service, registry, runtime, _ = confirmation
    proposal_id = _preview(service, kind, "original-confirmation")
    lost = _interrupt_after_create(service, monkeypatch, kind)
    confirmed_at = datetime.now(timezone.utc)
    monkeypatch.setattr("loopx.chat.actions.now_utc", lambda: confirmed_at)
    with pytest.raises(OSError, match="after provider commit"):
        service.apply(proposal_id)
    after_commit = _snapshot(runtime)
    assert len(after_commit["todos"]) == 1
    todo = after_commit["todos"][0]
    if kind == "monitor.create":
        assert todo["next_due_at"]

    # Advance the time and registration revision without changing the source.
    registry.write_text(registry.read_text() + "\n")
    monkeypatch.setattr("loopx.chat.actions.now_utc", lambda: confirmed_at + timedelta(minutes=5))
    reopened = ChatActionService(store=ChatActionStore(runtime / "chat" / "actions"),
                                 registry_path=registry)
    recovered = reopened.apply(proposal_id)["proposal"]
    assert recovered["status"] == "applied", recovered
    assert recovered["receipt"]["receipt_id"] == lost[0]["receipt_id"]
    assert recovered["receipt"]["outcome"] == lost[0]["outcome"]
    assert recovered["receipt"]["resource_ids"]["todo_id"] == todo["todo_id"]
    assert _snapshot(runtime) == after_commit
    assert reopened.apply(proposal_id)["proposal"]["receipt"] == recovered["receipt"]


def test_separate_confirmation_cannot_claim_the_original_create(confirmation, monkeypatch):
    service, _, runtime, _ = confirmation
    first = _preview(service, "todo.create", "first", agent="agent-a")
    competing = _preview(service, "todo.create", "competing", agent="agent-b")
    _interrupt_after_create(service, monkeypatch, "todo.create")
    with pytest.raises(OSError, match="after provider commit"):
        service.apply(first)
    saved = _snapshot(runtime)
    assert service.apply(competing)["proposal"]["status"] == "stale"
    assert _snapshot(runtime) == saved
    assert service.apply(first)["proposal"]["status"] == "applied"
    after_assignment = _snapshot(runtime)
    assert len(after_assignment["todos"]) == 1
    assert after_assignment["todos"][0]["claimed_by"] == "agent-a"
    assert service.apply(first)["proposal"]["status"] == "applied"
    assert _snapshot(runtime) == after_assignment


def test_duplicate_confirmation_keeps_the_running_owner(confirmation, monkeypatch):
    service, _, runtime, _ = confirmation
    proposal_id = _preview(service, "todo.create", "concurrent")
    entered, resume = Event(), Event()
    original_plan = todo_action_create.plan_reviewed_todo_create

    def plan(**arguments):
        entered.set()
        assert resume.wait(15), "the duplicate confirmer did not return"
        return original_plan(**arguments)

    monkeypatch.setattr(todo_action_create, "plan_reviewed_todo_create", plan)
    lost = _interrupt_after_create(service, monkeypatch, "todo.create")
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(service.apply, proposal_id)
        try:
            assert entered.wait(10)
            with pytest.raises(ActionConflictError, match="original confirmation is in progress"):
                service.apply(proposal_id)
            with pytest.raises(ActionConflictError, match="original confirmation is in progress"):
                service.regenerate(proposal_id)
        finally:
            resume.set()
        with pytest.raises(OSError, match="after provider commit"):
            pending.result(timeout=30)
    committed = _snapshot(runtime)
    recovered = service.apply(proposal_id)["proposal"]
    assert recovered["receipt"]["canonical_receipt"] == lost[0]
    assert len(committed["todos"]) == 1
    assert _snapshot(runtime) == committed


def test_interrupted_assignment_recovers_at_original_revision(confirmation, monkeypatch):
    service, _, runtime, _ = confirmation
    proposal_id = _preview(service, "todo.create", "assignment", agent="agent-a")
    original_save = service.store.save_checkpoint

    def save(proposal_id, *, step, receipt, **kwargs):
        if step == "todo_assigned":
            raise OSError("interrupted after assignment")
        return original_save(proposal_id, step=step, receipt=receipt, **kwargs)

    with monkeypatch.context() as faults:
        faults.setattr(service.store, "save_checkpoint", save)
        with pytest.raises(OSError, match="after assignment"):
            service.apply(proposal_id)
    assigned = _snapshot(runtime)
    assert assigned["todos"][0]["claimed_by"] == "agent-a"
    recovered = service.apply(proposal_id)["proposal"]
    assert recovered["status"] == "applied"
    saved = service.load(proposal_id)["checkpoint"]["steps"]["todo_created"]
    assert recovered["receipt"]["canonical_receipt"] == saved["canonical_receipt"]
    assert _snapshot(runtime) == assigned


@pytest.mark.parametrize("kind", ["todo.create", "monitor.create"])
def test_uncommitted_confirmation_rejects_changed_basis(confirmation, monkeypatch, kind):
    service, registry, runtime, _ = confirmation
    proposal_id = _preview(service, kind, "unfinished")
    original_save = service.store.save_checkpoint

    def save(proposal_id, *, step, receipt, **kwargs):
        saved = original_save(proposal_id, step=step, receipt=receipt, **kwargs)
        if step == "todo_create_prepared":
            raise OSError("interrupted before provider commit")
        return saved

    with monkeypatch.context() as faults:
        faults.setattr(service.store, "save_checkpoint", save)
        with pytest.raises(OSError, match="before provider commit"):
            service.apply(proposal_id)
    assert not _snapshot(runtime)["todos"]
    if kind == "todo.create":
        add_goal_todo(registry_path=registry, goal_id="goal-a", role="agent", text="Independent Todo")
    else:
        registry.write_text(registry.read_text() + "\n")
    before_retry = _snapshot(runtime)
    assert service.apply(proposal_id)["proposal"]["status"] == "stale"
    assert _snapshot(runtime) == before_retry


def test_unprepared_monitor_confirmation_rejects_a_new_revision(confirmation, monkeypatch):
    service, registry, runtime, _ = confirmation
    proposal_id = _preview(service, "monitor.create", "unprepared-monitor")
    with monkeypatch.context() as faults:
        def interrupted(*args, **kwargs):
            raise OSError("interrupted before the create plan")

        faults.setattr(service.store, "save_checkpoint", interrupted)
        with pytest.raises(OSError, match="before the create plan"):
            service.apply(proposal_id)
    assert service.load(proposal_id)["checkpoint"] is None
    assert not _snapshot(runtime)["todos"]
    add_goal_todo(registry_path=registry, goal_id="goal-a", role="agent", text="Independent Todo")
    before_retry = _snapshot(runtime)
    rejected = service.apply(proposal_id)["proposal"]
    assert rejected["status"] == "stale"
    assert _snapshot(runtime) == before_retry


def test_concurrent_monitor_confirmation_uses_one_schedule(confirmation, monkeypatch):
    service, _, runtime, _ = confirmation
    proposal_id = _preview(service, "monitor.create", "concurrent")
    entered, resume = Event(), Event()
    prepare = service.store.save_checkpoint

    def save(proposal_id, *, step, receipt, **kwargs):
        if step == "todo_create_prepared":
            entered.set()
            assert resume.wait(15), "the duplicate confirmer did not return"
        return prepare(proposal_id, step=step, receipt=receipt, **kwargs)

    monkeypatch.setattr(service.store, "save_checkpoint", save)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(service.apply, proposal_id)
        try:
            assert entered.wait(10)
            live = service.load(proposal_id)
            assert live["status"] == "applying" and live["checkpoint"] is None
            assert "creation_retry_available" not in live
            with pytest.raises(ActionConflictError, match="in progress"):
                service.apply(proposal_id)
        finally:
            resume.set()
        initial = pending.result(timeout=30)["proposal"]
    assert initial["receipt"] == service.apply(proposal_id)["proposal"]["receipt"]
    todos = _snapshot(runtime)["todos"]
    assert len(todos) == 1 and todos[0]["next_due_at"]


def test_retry_never_writes_a_replacement_runtime(confirmation, monkeypatch, tmp_path):
    service, registry, runtime, provider = confirmation
    proposal_id = _preview(service, "todo.create", "source-bound")
    _interrupt_after_create(service, monkeypatch, "todo.create")
    with pytest.raises(OSError, match="after provider commit"):
        service.apply(proposal_id)
    after_commit = _snapshot(runtime)
    alternate = tmp_path / "alternate"
    alternate.mkdir()
    _, alternate_runtime, _ = promoted_create_fixture(alternate, provider=provider)
    alternate_before = _snapshot(alternate_runtime)
    source = registry.read_text()
    registry.write_text(json.dumps({**json.loads(source), "common_runtime_root": str(alternate_runtime)}))
    with pytest.raises(ValueError, match="source changed"):
        service.apply(proposal_id)
    assert _snapshot(alternate_runtime) == alternate_before
    registry.write_text(source)
    assert service.apply(proposal_id)["proposal"]["status"] == "applied"
    assert _snapshot(runtime) == after_commit


@pytest.mark.parametrize("kind", ["todo.create", "monitor.create"])
def test_create_refuses_directory_retarget_at_provider_dispatch(confirmation, monkeypatch, tmp_path, kind):
    service, registry, runtime, provider = confirmation
    alternative_registry, alternative_runtime, _ = promoted_create_fixture(tmp_path / "alternative", provider=provider)
    directory = tmp_path / "directory.json"
    registration = json.loads(registry.read_text())
    registration["registry_role"] = "global-local"
    registration["goals"][0]["source_registry"] = str(registry)
    directory.write_text(json.dumps(registration))
    service.registry_path = directory
    proposal_id = _preview(service, kind, "directory-retarget")
    original, alternative = _snapshot(runtime), _snapshot(alternative_runtime)
    dispatch = provider_create.effect_runtime_result

    def retarget(name, request, **kwargs):
        if name == "coordination.local_authority.todo_create" and not request["dry_run"]:
            registration["goals"][0]["source_registry"] = str(alternative_registry)
            directory.write_text(json.dumps(registration))
        return dispatch(name, request, **kwargs)

    monkeypatch.setattr(provider_create, "effect_runtime_result", retarget)
    assert service.apply(proposal_id)["proposal"]["status"] == "stale"
    assert _snapshot(runtime) == original
    assert _snapshot(alternative_runtime) == alternative
    with pytest.raises(ActionConflictError, match="recover the original operation"):
        service.regenerate(proposal_id)


def test_witness_only_create_retains_existing_receipt_identity(confirmation):
    _, registry, runtime, _ = confirmation
    arguments = dict(registry_path=registry, goal_id="goal-a", role="agent", text="Existing reviewed write",
                     operation_id="chat-todo:prior-confirmation",
                     expected_provider_revision=_snapshot(runtime)["provider_revision"])
    applied = add_goal_todo(**arguments)
    saved = _snapshot(runtime)
    replayed = add_goal_todo(**arguments, expected_registry_sha256=sha256(registry.read_bytes()).hexdigest())
    assert (applied["status"], replayed["status"]) == ("applied", "replayed")
    assert replayed["todo_id"] == applied["todo_id"]
    assert _snapshot(runtime) == saved


def _preview_scoped_monitor(service, key, *, include_inbox=True, cadence="2h"):
    return service.preview({
        "action_kind": "monitor.create",
        "summary": "Review service availability",
        "normalized_parameters": {
            "goal_id": "goal-a",
            "agent_id": "agent-a",
            "target": "Review service availability",
            "target_key": "service-health",
            "cadence": cadence,
            "timezone": "UTC",
            "stop_condition": "watch_only",
            "signal_scope": {
                "schema_version": "steward_signal_monitor_scope_v0",
                "include_portfolio": True,
                "include_inbox": include_inbox,
            },
        },
        "context": {"kind": "goal", "goal_id": "goal-a"},
        "idempotency_key": key,
    })["proposal_id"]


def _preview_monitor_edit(service, todo_id, key, *, cadence="3h", include_inbox=False):
    return service.preview({
        "action_kind": "monitor.update",
        "summary": "Update monitor schedule and scope",
        "normalized_parameters": {
            "goal_id": "goal-a",
            "todo_id": todo_id,
            "agent_id": "agent-a",
            "operation": "edit",
            "target": "Review service availability",
            "target_key": "service-health",
            "cadence": cadence,
            "stop_condition": "watch_only",
            "signal_scope": {
                "schema_version": "steward_signal_monitor_scope_v0",
                "include_portfolio": True,
                "include_inbox": include_inbox,
            },
        },
        "context": {"kind": "goal", "goal_id": "goal-a"},
        "idempotency_key": key,
    })["proposal_id"]


@pytest.mark.parametrize(
    "interrupt_at",
    ["after_scope_checkpoint", "before_scope_checkpoint", "before_scope_write"],
)
def test_monitor_replay_preserves_later_confirmed_signal_scope_edit(
    confirmation, monkeypatch, interrupt_at
):
    service, registry, runtime, _ = confirmation
    create_id = _preview_scoped_monitor(service, f"create-{interrupt_at}", include_inbox=True, cadence="2h")
    with monkeypatch.context() as faults:
        if interrupt_at == "after_scope_checkpoint":
            original_apply = service.store.apply

            def fail_apply(proposal_id, *, current_state_fingerprint, receipt, **kwargs):
                if receipt.get("outcome") == "monitor_created":
                    raise OSError("interrupted after monitor scope checkpoint")
                return original_apply(
                    proposal_id, current_state_fingerprint=current_state_fingerprint, receipt=receipt, **kwargs
                )

            faults.setattr(service.store, "apply", fail_apply)
        elif interrupt_at == "before_scope_checkpoint":
            original_save = service.store.save_checkpoint

            def fail_scope_checkpoint(proposal_id, *, step, receipt, **kwargs):
                if step == "monitor_scope_written":
                    raise OSError("interrupted before monitor scope checkpoint")
                return original_save(proposal_id, step=step, receipt=receipt, **kwargs)

            faults.setattr(service.store, "save_checkpoint", fail_scope_checkpoint)
        else:
            def fail_scope_write(*args, **kwargs):
                raise OSError("interrupted before monitor scope write")

            faults.setattr(steward_monitor, "write_steward_monitor_scope_if", fail_scope_write)

        with pytest.raises(OSError, match="interrupted"):
            service.apply(create_id)

    after_create = _snapshot(runtime)
    assert len(after_create["todos"]) == 1
    todo_id = after_create["todos"][0]["todo_id"]
    if interrupt_at == "before_scope_write":
        assert steward_monitor.read_steward_monitor_scope(runtime, "goal-a", "service-health") is None
    else:
        assert steward_monitor.read_steward_monitor_scope(runtime, "goal-a", "service-health")["include_inbox"] is True

    edit_id = _preview_monitor_edit(service, todo_id, f"edit-{interrupt_at}", cadence="3h", include_inbox=False)
    edited = service.apply(edit_id)["proposal"]
    assert edited["status"] == "applied"
    after_edit = _snapshot(runtime)
    assert len(after_edit["todos"]) == 1
    assert after_edit["todos"][0]["todo_id"] == todo_id
    assert after_edit["todos"][0]["cadence"] == "3h"
    expected_scope = steward_monitor.read_steward_monitor_scope(runtime, "goal-a", "service-health")
    assert expected_scope is not None and expected_scope["include_inbox"] is False

    reopened = ChatActionService(store=ChatActionStore(runtime / "chat" / "actions"), registry_path=registry)
    first_replay = reopened.apply(create_id)["proposal"]
    second_replay = reopened.apply(create_id)["proposal"]
    for replayed in (first_replay, second_replay):
        assert replayed["status"] == "applied"
        assert replayed["receipt"]["outcome"] == "monitor_created"
        assert replayed["receipt"]["resource_ids"]["todo_id"] == todo_id
        assert replayed["receipt"]["signal_scope_status"] == "preserved_current"
        assert replayed["receipt"]["current_signal_scope"] == expected_scope
    assert second_replay["receipt"] == first_replay["receipt"]
    assert _snapshot(runtime) == after_edit
    assert steward_monitor.read_steward_monitor_scope(runtime, "goal-a", "service-health") == expected_scope


def test_monitor_replay_backfills_missing_initial_scope_when_unchanged(confirmation, monkeypatch):
    service, registry, runtime, _ = confirmation
    create_id = _preview_scoped_monitor(service, "create-missing-scope", include_inbox=True, cadence="2h")
    with monkeypatch.context() as faults:
        def fail_scope_write(*args, **kwargs):
            raise OSError("interrupted before initial scope write")

        faults.setattr(steward_monitor, "write_steward_monitor_scope_if", fail_scope_write)
        with pytest.raises(OSError, match="before initial scope write"):
            service.apply(create_id)

    after_create = _snapshot(runtime)
    assert len(after_create["todos"]) == 1
    todo_id = after_create["todos"][0]["todo_id"]
    assert steward_monitor.read_steward_monitor_scope(runtime, "goal-a", "service-health") is None

    reopened = ChatActionService(store=ChatActionStore(runtime / "chat" / "actions"), registry_path=registry)
    first_replay = reopened.apply(create_id)["proposal"]
    second_replay = reopened.apply(create_id)["proposal"]
    assert first_replay["status"] == "applied"
    assert first_replay["receipt"]["resource_ids"]["todo_id"] == todo_id
    assert first_replay["receipt"]["signal_scope_status"] == "applied"
    assert first_replay["receipt"]["current_signal_scope"]["include_inbox"] is True
    assert second_replay["receipt"] == first_replay["receipt"]
    assert _snapshot(runtime) == after_create
    persisted_scope = steward_monitor.read_steward_monitor_scope(runtime, "goal-a", "service-health")
    assert persisted_scope is not None and persisted_scope["include_inbox"] is True


def test_monitor_replay_preserves_scope_only_edit_at_same_revision(confirmation, monkeypatch):
    service, registry, runtime, _ = confirmation
    create_id = _preview_scoped_monitor(service, "create-scope-only", include_inbox=True, cadence="2h")
    original_save = service.store.save_checkpoint
    with monkeypatch.context() as faults:
        def fail_scope_checkpoint(proposal_id, *, step, receipt, **kwargs):
            if step == "monitor_scope_written":
                raise OSError("interrupted before scope checkpoint")
            return original_save(proposal_id, step=step, receipt=receipt, **kwargs)

        faults.setattr(service.store, "save_checkpoint", fail_scope_checkpoint)
        with pytest.raises(OSError, match="before scope checkpoint"):
            service.apply(create_id)

    after_create = _snapshot(runtime)
    todo_id = after_create["todos"][0]["todo_id"]
    edit_id = _preview_monitor_edit(service, todo_id, "edit-scope-only", cadence="2h", include_inbox=False)
    assert service.apply(edit_id)["proposal"]["status"] == "applied"
    expected_scope = steward_monitor.read_steward_monitor_scope(runtime, "goal-a", "service-health")
    assert expected_scope is not None and expected_scope["include_inbox"] is False

    reopened = ChatActionService(store=ChatActionStore(runtime / "chat" / "actions"), registry_path=registry)
    first_replay = reopened.apply(create_id)["proposal"]
    second_replay = reopened.apply(create_id)["proposal"]
    assert first_replay["status"] == "applied"
    assert first_replay["receipt"]["signal_scope_status"] == "preserved_current"
    assert first_replay["receipt"]["current_signal_scope"] == expected_scope
    assert second_replay["receipt"] == first_replay["receipt"]
    assert steward_monitor.read_steward_monitor_scope(runtime, "goal-a", "service-health") == expected_scope


@contextmanager
def _chat_http_server(service: ChatActionService):
    from loopx.chat.server import ChatHTTPServer, ChatRequestHandler, default_chat_assets_dir

    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.verbose = False
    server.assets_dir = default_chat_assets_dir()
    server.action_store = service.store
    server.action_service = service
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def _http_post_json(port: int, path: str, payload: dict | None = None) -> tuple[int, dict]:
    connection = HTTPConnection("127.0.0.1", port, timeout=45)
    try:
        body = json.dumps(payload if payload is not None else {})
        connection.request("POST", path, body=body, headers={"Content-Type": "application/json"})
        response = connection.getresponse()
        return response.status, json.loads(response.read().decode("utf-8"))
    finally:
        connection.close()


def _scoped_monitor_create_payload(key: str, *, include_inbox: bool = True, cadence: str = "2h") -> dict:
    return {
        "action_kind": "monitor.create",
        "summary": "Review service availability",
        "normalized_parameters": {
            "goal_id": "goal-a",
            "agent_id": "agent-a",
            "target": "Review service availability",
            "target_key": "service-health",
            "cadence": cadence,
            "timezone": "UTC",
            "stop_condition": "watch_only",
            "signal_scope": {
                "schema_version": "steward_signal_monitor_scope_v0",
                "include_portfolio": True,
                "include_inbox": include_inbox,
            },
        },
        "context": {"kind": "goal", "goal_id": "goal-a"},
        "idempotency_key": key,
    }


def _scoped_monitor_edit_payload(
    todo_id: str, key: str, *, cadence: str = "3h", include_inbox: bool = False
) -> dict:
    return {
        "action_kind": "monitor.update",
        "summary": "Update monitor schedule and scope",
        "normalized_parameters": {
            "goal_id": "goal-a",
            "todo_id": todo_id,
            "agent_id": "agent-a",
            "operation": "edit",
            "target": "Review service availability",
            "target_key": "service-health",
            "cadence": cadence,
            "stop_condition": "watch_only",
            "signal_scope": {
                "schema_version": "steward_signal_monitor_scope_v0",
                "include_portfolio": True,
                "include_inbox": include_inbox,
            },
        },
        "context": {"kind": "goal", "goal_id": "goal-a"},
        "idempotency_key": key,
    }


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_monitor_edit_requires_the_live_claim_and_preserves_the_poll_window(tmp_path, monkeypatch, provider):
    from loopx.control_plane.todos.list_readback import list_goal_todos
    from loopx.control_plane.work_items.task_lease import inspect_task_lease, release_task_lease

    registry, runtime, _ = promoted_create_fixture(
        tmp_path, provider=provider, registered_agents=["agent-a", "agent-b"], handoff_mode="hard_lease",
    )
    service = ChatActionService(store=ChatActionStore(runtime / "chat" / "actions"), registry_path=registry)
    with _chat_http_server(service) as port:
        def preview(payload):
            return _http_post_json(port, "/api/actions/preview", payload)

        def apply(proposal):
            return _http_post_json(port, "/api/actions/" + proposal["proposal_id"] + "/apply")

        code, created = preview(_scoped_monitor_create_payload("claimed-monitor", cadence="6h"))
        assert code == 201
        code, applied = apply(created["proposal"])
        assert code == 200
        todo_id = applied["proposal"]["receipt"]["resource_ids"]["todo_id"]
        route = dict(registry_path=registry, runtime_root=runtime, goal_id="goal-a", todo_id=todo_id)

        def snapshot():
            return list_goal_todos(registry_path=registry, runtime_root_arg=str(runtime),
                                   goal_id="goal-a", todo_id=todo_id, role="agent")["todo"]

        def scope():
            return steward_monitor_scope.read_steward_monitor_scope(runtime, "goal-a", "service-health")

        def edit(key, **changes):
            request = _scoped_monitor_edit_payload(todo_id, key)
            params = request["normalized_parameters"]
            for field in ("target", "cadence", "stop_condition"):
                params.pop(field)
            params.update(changes)
            return request

        def refused(payload, reason):
            status, error = preview(payload)
            assert status == 400 and error["error_code"] == reason

        original, previous = snapshot(), scope()
        refused(edit("no-proof"), "handoff_mode_requires_lease")
        claim = update_goal_todo(
            registry_path=registry, runtime_root_arg=str(runtime), goal_id="goal-a", todo_id=todo_id,
            agent_id="agent-a", claimed_by="agent-a", role="agent", claim_only=True,
            manage_execution=True, claim_operation_id="monitor-claim",
        )
        ref = claim["claim_operation_id"]
        lease = inspect_task_lease(**route)["lease"]
        refused(edit("wrong-claim", claim_operation_id="unknown"), "claim_execution_unavailable")
        refused(edit("wrong-actor", claim_operation_id=ref, agent_id="agent-b"), "claim_execution_unavailable")
        for bad in (True, None, ""):
            refused(edit("malformed", claim_operation_id=bad), "invalid_action_preview")
        for operation in ("stop", "pause", "resume", "run_now"):
            refused(edit(operation, operation=operation, claim_operation_id=ref), "invalid_action_preview")
        request = edit("matching-claim", claim_operation_id=ref)
        code, valid = preview(request)
        assert code == 201, valid
        assert valid["proposal"]["normalized_parameters"] == request["normalized_parameters"]
        assert scope() == previous and inspect_task_lease(**route)["lease"] == lease
        assert snapshot() == original
        code, done = apply(valid["proposal"])
        assert code == 200 and done["proposal"]["status"] == "applied", done
        receipt = done["proposal"]["receipt"]
        assert receipt["signal_scope_status"] == "applied"
        assert receipt["current_signal_scope"] == scope() == request["normalized_parameters"]["signal_scope"]
        assert scope() != previous
        after = snapshot()
        for key in ("todo_id", "text", "status", "claimed_by", "cadence", "next_due_at", "result_hash"):
            assert after.get(key) == original.get(key)
        retry = edit("revoked-claim", claim_operation_id=ref, signal_scope=previous)
        code, pending = preview(retry)
        assert code == 201
        release_task_lease(**route, owner="agent-a", idempotency_key=lease["idempotency_key"],
                           expected_version=lease["version"])
        code, stale = apply(pending["proposal"])
        assert code == 409 and stale["proposal"]["status"] == "stale"
        assert apply(valid["proposal"])[1]["proposal"]["receipt"] == receipt
        assert scope() == receipt["current_signal_scope"]
        assert not inspect_task_lease(**route)["active"]


def test_real_chat_http_monitor_create_replay_interleaving_preserves_later_edit(
    confirmation, monkeypatch
):
    service, _registry, runtime, provider = confirmation
    with _chat_http_server(service) as port:
        status, preview = _http_post_json(
            port, "/api/actions/preview", _scoped_monitor_create_payload(f"http-interleave-create-{provider}")
        )
        assert status == 201, preview
        create_id = preview["proposal"]["proposal_id"]

        with monkeypatch.context() as faults:
            def fail_initial_scope_write(*args, **kwargs):
                raise OSError("interrupted before initial monitor scope write")

            faults.setattr(steward_monitor_scope, "_write_steward_monitor_scope_file", fail_initial_scope_write)
            fail_status, failed = _http_post_json(port, f"/api/actions/{create_id}/apply")
            assert fail_status == 424, failed

        after_create = _snapshot(runtime)
        assert len(after_create["todos"]) == 1
        todo_id = after_create["todos"][0]["todo_id"]
        commit_revision = after_create["provider_revision"]
        assert steward_monitor.read_steward_monitor_scope(runtime, "goal-a", "service-health") is None

        edit_status, edit_preview = _http_post_json(
            port,
            "/api/actions/preview",
            _scoped_monitor_edit_payload(todo_id, f"http-interleave-edit-{provider}", cadence="3h", include_inbox=False),
        )
        assert edit_status == 201, edit_preview
        edit_id = edit_preview["proposal"]["proposal_id"]

        create_paused, edit_done = Event(), Event()
        observed_pre_lock: dict[str, object] = {}
        original_write_if = steward_monitor.write_steward_monitor_scope_if

        def pause_before_backfill_lock(*args, **kwargs):
            if kwargs.get("operation") == "monitor_create_backfill_scope":
                # Reproduce the exact TOCTOU window: old create retry observes
                # missing scope and the original commit revision, then pauses
                # while a different proposal edits the monitor.
                observed_pre_lock["scope"] = steward_monitor.read_steward_monitor_scope(
                    runtime, "goal-a", "service-health"
                )
                observed_pre_lock["revision"] = _snapshot(runtime)["provider_revision"]
                create_paused.set()
                assert edit_done.wait(15), "concurrent monitor edit did not finish"
            return original_write_if(*args, **kwargs)

        monkeypatch.setattr(steward_monitor, "write_steward_monitor_scope_if", pause_before_backfill_lock)
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending_replay = pool.submit(_http_post_json, port, f"/api/actions/{create_id}/apply")
            try:
                assert create_paused.wait(15), "old create replay did not reach backfill pause point"
                assert observed_pre_lock == {"scope": None, "revision": commit_revision}
                apply_edit_status, edited = _http_post_json(port, f"/api/actions/{edit_id}/apply")
                assert apply_edit_status == 200, edited
                assert edited["proposal"]["status"] == "applied"
                after_edit = _snapshot(runtime)
                assert len(after_edit["todos"]) == 1
                assert after_edit["todos"][0]["cadence"] == "3h"
                expected_scope = steward_monitor.read_steward_monitor_scope(runtime, "goal-a", "service-health")
                assert expected_scope is not None and expected_scope["include_inbox"] is False
            finally:
                edit_done.set()
            replay_status, replayed = pending_replay.result(timeout=30)

        assert replay_status == 200, replayed
        proposal = replayed["proposal"]
        assert proposal["status"] == "applied"
        assert proposal["receipt"]["outcome"] == "monitor_created"
        assert proposal["receipt"]["resource_ids"]["todo_id"] == todo_id
        assert proposal["receipt"]["signal_scope_status"] == "preserved_current"
        assert proposal["receipt"]["current_signal_scope"] == expected_scope
        assert _snapshot(runtime) == after_edit
        assert steward_monitor.read_steward_monitor_scope(runtime, "goal-a", "service-health") == expected_scope

        second_status, second_replay = _http_post_json(port, f"/api/actions/{create_id}/apply")
        assert second_status == 200, second_replay
        assert second_replay["proposal"]["receipt"] == proposal["receipt"]


def test_real_chat_http_monitor_scope_lock_serializes_backfill_and_concurrent_edit(
    confirmation, monkeypatch
):
    service, _registry, runtime, provider = confirmation
    with _chat_http_server(service) as port:
        status, preview = _http_post_json(
            port, "/api/actions/preview", _scoped_monitor_create_payload(f"http-lock-create-{provider}")
        )
        assert status == 201, preview
        create_id = preview["proposal"]["proposal_id"]

        with monkeypatch.context() as faults:
            def fail_initial_scope_write(*args, **kwargs):
                raise OSError("interrupted before initial monitor scope write")

            faults.setattr(steward_monitor_scope, "_write_steward_monitor_scope_file", fail_initial_scope_write)
            fail_status, failed = _http_post_json(port, f"/api/actions/{create_id}/apply")
            assert fail_status == 424, failed

        after_create = _snapshot(runtime)
        todo_id = after_create["todos"][0]["todo_id"]
        assert steward_monitor.read_steward_monitor_scope(runtime, "goal-a", "service-health") is None

        edit_status, edit_preview = _http_post_json(
            port,
            "/api/actions/preview",
            _scoped_monitor_edit_payload(todo_id, f"http-lock-edit-{provider}", cadence="3h", include_inbox=False),
        )
        assert edit_status == 201, edit_preview
        edit_id = edit_preview["proposal"]["proposal_id"]

        backfill_holding_lock = Event()
        edit_waiting_on_lock = Event()
        edit_entered_predicate = Event()
        write_order: list[bool] = []
        original_write_file = steward_monitor_scope._write_steward_monitor_scope_file
        original_write_if = steward_monitor.write_steward_monitor_scope_if

        def tracked_write_file(path, normalized):
            include_inbox = bool(normalized.get("include_inbox"))
            if include_inbox:
                backfill_holding_lock.set()
                assert edit_waiting_on_lock.wait(15), "concurrent edit did not reach shared scope lock"
                # While backfill holds the exclusive scope lock, the concurrent
                # edit must not enter its locked predicate.
                assert not edit_entered_predicate.wait(0.1)
            write_order.append(include_inbox)
            return original_write_file(path, normalized)

        def tracked_write_if(*args, **kwargs):
            if kwargs.get("operation") == "monitor_update_write_scope":
                edit_waiting_on_lock.set()
                inner_predicate = kwargs["predicate"]

                def marked_predicate(current_scope):
                    edit_entered_predicate.set()
                    return inner_predicate(current_scope)

                kwargs = {**kwargs, "predicate": marked_predicate}
            return original_write_if(*args, **kwargs)

        monkeypatch.setattr(steward_monitor_scope, "_write_steward_monitor_scope_file", tracked_write_file)
        monkeypatch.setattr(steward_monitor, "write_steward_monitor_scope_if", tracked_write_if)

        with ThreadPoolExecutor(max_workers=2) as pool:
            pending_replay = pool.submit(_http_post_json, port, f"/api/actions/{create_id}/apply")
            assert backfill_holding_lock.wait(15), "create backfill did not enter shared scope lock"
            pending_edit = pool.submit(_http_post_json, port, f"/api/actions/{edit_id}/apply")
            replay_status, replayed = pending_replay.result(timeout=30)
            edit_apply_status, edited = pending_edit.result(timeout=30)

        assert replay_status == 200, replayed
        assert edit_apply_status == 200, edited
        assert replayed["proposal"]["status"] == "applied"
        assert edited["proposal"]["status"] == "applied"
        assert write_order == [True, False]
        final_snapshot = _snapshot(runtime)
        assert len(final_snapshot["todos"]) == 1
        assert final_snapshot["todos"][0]["cadence"] == "3h"
        final_scope = steward_monitor.read_steward_monitor_scope(runtime, "goal-a", "service-health")
        assert final_scope is not None and final_scope["include_inbox"] is False


def test_real_chat_http_monitor_update_applies_scope_after_unrelated_goal_todo(
    confirmation, monkeypatch
):
    service, registry, runtime, provider = confirmation
    with _chat_http_server(service) as port:
        create_status, create_preview = _http_post_json(
            port,
            "/api/actions/preview",
            _scoped_monitor_create_payload(f"http-update-unrelated-create-{provider}", include_inbox=True, cadence="2h"),
        )
        assert create_status == 201, create_preview
        create_id = create_preview["proposal"]["proposal_id"]
        created_status, created = _http_post_json(port, f"/api/actions/{create_id}/apply")
        assert created_status == 200, created
        assert created["proposal"]["receipt"]["signal_scope_status"] == "applied"
        todo_id = created["proposal"]["receipt"]["resource_ids"]["todo_id"]
        assert steward_monitor.read_steward_monitor_scope(runtime, "goal-a", "service-health")["include_inbox"] is True

        edit_status, edit_preview = _http_post_json(
            port,
            "/api/actions/preview",
            _scoped_monitor_edit_payload(
                todo_id, f"http-update-unrelated-edit-{provider}", cadence="3h", include_inbox=False
            ),
        )
        assert edit_status == 201, edit_preview
        edit_id = edit_preview["proposal"]["proposal_id"]

        original_write_if = steward_monitor.write_steward_monitor_scope_if
        injected: dict[str, object] = {}

        def add_unrelated_todo_before_scope_write(*args, **kwargs):
            if kwargs.get("operation") == "monitor_update_write_scope" and not injected:
                before_unrelated = _snapshot(runtime)["provider_revision"]
                added = add_goal_todo(
                    registry_path=registry,
                    goal_id="goal-a",
                    role="agent",
                    text="Unrelated Goal Todo added between monitor update and scope write",
                )
                after_unrelated = _snapshot(runtime)["provider_revision"]
                injected["todo_id"] = added["todo_id"]
                injected["before_revision"] = before_unrelated
                injected["after_revision"] = after_unrelated
            return original_write_if(*args, **kwargs)

        monkeypatch.setattr(steward_monitor, "write_steward_monitor_scope_if", add_unrelated_todo_before_scope_write)
        apply_status, applied = _http_post_json(port, f"/api/actions/{edit_id}/apply")
        assert apply_status == 200, applied
        assert injected["todo_id"] != todo_id
        assert injected["after_revision"] != injected["before_revision"]

        proposal = applied["proposal"]
        assert proposal["status"] == "applied"
        assert proposal["receipt"]["outcome"] == "monitor_updated"
        assert proposal["receipt"]["projection_verified"] is True
        assert proposal["receipt"]["signal_scope_status"] == "applied"
        assert proposal["receipt"]["current_signal_scope"]["include_inbox"] is False

        persisted_scope = steward_monitor.read_steward_monitor_scope(runtime, "goal-a", "service-health")
        assert persisted_scope is not None and persisted_scope["include_inbox"] is False
        assert persisted_scope == proposal["receipt"]["current_signal_scope"]

        replay_status, replayed = _http_post_json(port, f"/api/actions/{edit_id}/apply")
        assert replay_status == 200, replayed
        assert replayed["proposal"]["receipt"] == proposal["receipt"]
        assert steward_monitor.read_steward_monitor_scope(runtime, "goal-a", "service-health") == persisted_scope


@pytest.mark.parametrize("supersede_kind", ["schedule_and_scope", "scope_only"])
def test_real_chat_http_monitor_update_preserves_superseding_monitor_edit_truthfully(
    confirmation, monkeypatch, supersede_kind
):
    service, _registry, runtime, provider = confirmation
    with _chat_http_server(service) as port:
        create_status, create_preview = _http_post_json(
            port,
            "/api/actions/preview",
            _scoped_monitor_create_payload(
                f"http-supersede-create-{provider}-{supersede_kind}", include_inbox=True, cadence="2h"
            ),
        )
        assert create_status == 201, create_preview
        create_id = create_preview["proposal"]["proposal_id"]
        created_status, created = _http_post_json(port, f"/api/actions/{create_id}/apply")
        assert created_status == 200, created
        todo_id = created["proposal"]["receipt"]["resource_ids"]["todo_id"]

        edit1_status, edit1_preview = _http_post_json(
            port,
            "/api/actions/preview",
            _scoped_monitor_edit_payload(
                todo_id, f"http-supersede-edit1-{provider}-{supersede_kind}", cadence="3h", include_inbox=False
            ),
        )
        assert edit1_status == 201, edit1_preview
        edit1_id = edit1_preview["proposal"]["proposal_id"]

        edit1_paused, edit2_done = Event(), Event()
        original_write_if = steward_monitor.write_steward_monitor_scope_if
        paused_once = False

        def pause_edit1_before_scope_lock(*args, **kwargs):
            nonlocal paused_once
            if kwargs.get("operation") == "monitor_update_write_scope" and not paused_once:
                paused_once = True
                edit1_paused.set()
                assert edit2_done.wait(15), "superseding monitor edit did not finish"
            return original_write_if(*args, **kwargs)

        monkeypatch.setattr(steward_monitor, "write_steward_monitor_scope_if", pause_edit1_before_scope_lock)
        edit2_payload = _scoped_monitor_edit_payload(
            todo_id,
            f"http-supersede-edit2-{provider}-{supersede_kind}",
            cadence="4h" if supersede_kind == "schedule_and_scope" else "3h",
            include_inbox=True,
        )
        edit2_payload["normalized_parameters"]["signal_scope"]["pr_filter"] = {"exclude_drafts": True}

        with ThreadPoolExecutor(max_workers=1) as pool:
            pending_edit1 = pool.submit(_http_post_json, port, f"/api/actions/{edit1_id}/apply")
            try:
                assert edit1_paused.wait(15), "edit1 did not reach pre-lock pause point"
                edit2_preview_status, edit2_preview = _http_post_json(port, "/api/actions/preview", edit2_payload)
                assert edit2_preview_status == 201, edit2_preview
                edit2_id = edit2_preview["proposal"]["proposal_id"]
                edit2_apply_status, edit2_applied = _http_post_json(port, f"/api/actions/{edit2_id}/apply")
                assert edit2_apply_status == 200, edit2_applied
                assert edit2_applied["proposal"]["status"] == "applied"
                assert edit2_applied["proposal"]["receipt"]["signal_scope_status"] == "applied"
                edit2_scope = steward_monitor.read_steward_monitor_scope(runtime, "goal-a", "service-health")
                assert edit2_scope is not None
                assert edit2_scope["include_inbox"] is True
                assert edit2_scope.get("pr_filter") == {"exclude_drafts": True}
            finally:
                edit2_done.set()
            edit1_status_out, edit1_applied = pending_edit1.result(timeout=30)

        assert edit1_status_out == 200, edit1_applied
        edit1_proposal = edit1_applied["proposal"]
        assert edit1_proposal["status"] == "applied"
        assert edit1_proposal["receipt"]["outcome"] == "monitor_updated"
        assert edit1_proposal["receipt"]["signal_scope_status"] == "preserved_current"
        assert edit1_proposal["receipt"]["current_signal_scope"] == edit2_scope
        assert steward_monitor.read_steward_monitor_scope(runtime, "goal-a", "service-health") == edit2_scope

        replay_status, replayed = _http_post_json(port, f"/api/actions/{edit1_id}/apply")
        assert replay_status == 200, replayed
        assert replayed["proposal"]["receipt"] == edit1_proposal["receipt"]
        assert steward_monitor.read_steward_monitor_scope(runtime, "goal-a", "service-health") == edit2_scope


def test_real_chat_http_monitor_update_unverified_scope_preserves_safe_recovery(
    confirmation, monkeypatch
):
    from loopx.chat import monitor_actions

    service, registry, runtime, provider = confirmation
    with _chat_http_server(service) as port:
        create_status, create_preview = _http_post_json(
            port,
            "/api/actions/preview",
            _scoped_monitor_create_payload(f"http-unverified-create-{provider}", include_inbox=True, cadence="2h"),
        )
        assert create_status == 201, create_preview
        create_id = create_preview["proposal"]["proposal_id"]
        created_status, created = _http_post_json(port, f"/api/actions/{create_id}/apply")
        assert created_status == 200, created
        todo_id = created["proposal"]["receipt"]["resource_ids"]["todo_id"]

        edit_status, edit_preview = _http_post_json(
            port,
            "/api/actions/preview",
            _scoped_monitor_edit_payload(
                todo_id, f"http-unverified-edit-{provider}", cadence="3h", include_inbox=False
            ),
        )
        assert edit_status == 201, edit_preview
        edit_id = edit_preview["proposal"]["proposal_id"]

        with monkeypatch.context() as faults:
            faults.setattr(monitor_actions, "check_canonical_todo_commit_current", lambda **kwargs: "unavailable")
            first_status, first = _http_post_json(port, f"/api/actions/{edit_id}/apply")

        assert first_status == 200, first
        failed_proposal = first["proposal"]
        assert failed_proposal["status"] == "failed"
        assert failed_proposal["receipt"] is None
        assert failed_proposal["failure"]["error_code"] == "monitor_signal_scope_unverified"
        assert failed_proposal["failure"]["retry_safe"] is True
        assert steward_monitor.read_steward_monitor_scope(runtime, "goal-a", "service-health")["include_inbox"] is True

        # Even if an unrelated Goal Todo is added before retry, recovery still applies the edit's scope.
        add_goal_todo(registry_path=registry, goal_id="goal-a", role="agent", text="Unrelated Todo before edit retry")

        retry_status, retried = _http_post_json(port, f"/api/actions/{edit_id}/apply")
        assert retry_status == 200, retried
        recovered = retried["proposal"]
        assert recovered["status"] == "applied"
        assert recovered["receipt"]["outcome"] == "monitor_updated"
        assert recovered["receipt"]["projection_verified"] is True
        assert recovered["receipt"]["signal_scope_status"] == "applied"
        assert recovered["receipt"]["current_signal_scope"]["include_inbox"] is False
        assert steward_monitor.read_steward_monitor_scope(runtime, "goal-a", "service-health")["include_inbox"] is False


def test_real_chat_http_monitor_create_replay_backfills_after_unrelated_goal_todo(
    confirmation, monkeypatch
):
    service, registry, runtime, provider = confirmation
    with _chat_http_server(service) as port:
        status, preview = _http_post_json(
            port,
            "/api/actions/preview",
            _scoped_monitor_create_payload(f"http-create-unrelated-{provider}", include_inbox=True, cadence="2h"),
        )
        assert status == 201, preview
        create_id = preview["proposal"]["proposal_id"]

        with monkeypatch.context() as faults:
            def fail_initial_scope_write(*args, **kwargs):
                raise OSError("interrupted before initial monitor scope write")

            faults.setattr(steward_monitor_scope, "_write_steward_monitor_scope_file", fail_initial_scope_write)
            fail_status, failed = _http_post_json(port, f"/api/actions/{create_id}/apply")
            assert fail_status == 424, failed

        after_create = _snapshot(runtime)
        assert len(after_create["todos"]) == 1
        todo_id = after_create["todos"][0]["todo_id"]
        assert steward_monitor.read_steward_monitor_scope(runtime, "goal-a", "service-health") is None

        # An unrelated Goal Todo advances Goal provider_revision without touching this Monitor.
        unrelated = add_goal_todo(
            registry_path=registry,
            goal_id="goal-a",
            role="agent",
            text="Unrelated Goal Todo before monitor create replay",
        )
        assert unrelated["todo_id"] != todo_id
        assert _snapshot(runtime)["provider_revision"] != after_create["provider_revision"]

        replay_status, replayed = _http_post_json(port, f"/api/actions/{create_id}/apply")
        assert replay_status == 200, replayed
        proposal = replayed["proposal"]
        assert proposal["status"] == "applied"
        assert proposal["receipt"]["outcome"] == "monitor_created"
        assert proposal["receipt"]["resource_ids"]["todo_id"] == todo_id
        assert proposal["receipt"]["signal_scope_status"] == "applied"
        assert proposal["receipt"]["current_signal_scope"]["include_inbox"] is True

        persisted_scope = steward_monitor.read_steward_monitor_scope(runtime, "goal-a", "service-health")
        assert persisted_scope is not None and persisted_scope["include_inbox"] is True
        assert persisted_scope == proposal["receipt"]["current_signal_scope"]

        second_status, second_replay = _http_post_json(port, f"/api/actions/{create_id}/apply")
        assert second_status == 200, second_replay
        assert second_replay["proposal"]["receipt"] == proposal["receipt"]


@pytest.mark.parametrize("edited_since_creation", [False, True])
def test_legacy_creation_recovers_only_the_receipt_from_the_reviewed_provider_history(
    confirmation, tmp_path, edited_since_creation,
):
    service, registry, runtime, provider = confirmation
    text = "Verify the release checklist"
    request = {"goal_id": "goal-a", "text": text}
    preview = build_todo_review_preview(registry_path=registry, **request)
    preview_id = preview["preview_id"]
    legacy = service.store.create_preview(action_kind="todo.create", summary=text,
        normalized_parameters=request, context={"kind": "goal", "goal_id": "goal-a"},
        expected_state_fingerprint=preview_id, permission_classification="durable_write",
        validation_evidence=[], available_transitions=["apply", "cancel"], idempotency_key="legacy-created")
    proposal_id = legacy["proposal_id"]
    service.store.start_apply(proposal_id)
    result = apply_todo_review_preview(registry_path=registry, **request, preview_id=preview_id)
    receipt = result["receipt"]
    todo_id = receipt["todo_id"]
    service.store.save_checkpoint(proposal_id, step="todo_created",
        receipt={"todo_id": todo_id, "canonical_receipt": receipt})
    committed = _snapshot(runtime)

    # An independent store can reuse the operation and Todo ID. Its receipt's
    # predecessor will still differ from the original reviewed revision.
    other_registry, other_runtime, _ = promoted_create_fixture(tmp_path / "replacement", provider=provider)
    replacement = add_goal_todo(registry_path=other_registry, **request, role="agent",
                               operation_id=f"chat-todo:{preview_id}")
    assert replacement["todo_id"] == todo_id
    other = _snapshot(other_runtime)
    reopened = ChatActionService(store=service.store, registry_path=other_registry)
    with pytest.raises(ChatTodoSourceChanged, match="Restore the original Goal source"):
        reopened.apply(proposal_id)
    assert _snapshot(other_runtime) == other
    assert _snapshot(runtime) == committed

    if edited_since_creation:
        update_goal_todo(registry_path=registry, goal_id="goal-a", todo_id=todo_id,
                         agent_id="agent-a", text="Review the updated release checklist")
        edited = _snapshot(runtime)
        assert edited["todos"][0]["todo_id"] == todo_id
        assert edited["todos"][0]["title"] == "Review the updated release checklist"
        assert edited["cursor"] != committed["cursor"]
        committed = edited

    reopened = ChatActionService(store=service.store, registry_path=registry)
    recovered = reopened.apply(proposal_id)["proposal"]
    assert recovered["status"] == "applied"
    assert recovered["receipt"]["projection_verified"] is True
    assert recovered["receipt"]["projection_delivery"] in {"current", "delivered"}
    assert recovered["receipt"]["canonical_receipt"] == receipt
    assert reopened.apply(proposal_id)["proposal"]["receipt"] == recovered["receipt"]
    assert _snapshot(runtime) == committed


@pytest.mark.parametrize("kind, assign", [
    ("todo.create", False), ("todo.create", True), ("monitor.create", False),
])
def test_pending_create_display_recovers_original_confirmation(confirmation, monkeypatch, kind, assign):
    from loopx.control_plane.todos import provider_projection

    service, registry, runtime, _ = confirmation
    record = json.loads(registry.read_text())["goals"][0]
    display = registry.parent / "project" / record["state_file"]
    proposal_id = _preview(service, kind, "display-pending", agent="agent-a" if assign else None)
    original_write = provider_projection.atomic_write_state_text
    writes = 0

    def write(path, text, **kwargs):
        nonlocal writes
        writes += 1
        if assign and writes == 1:
            return original_write(path, text, **kwargs)
        raise PermissionError("synthetic display failure")

    with monkeypatch.context() as faults:
        faults.setattr(provider_projection, "atomic_write_state_text", write)
        pending = service.apply(proposal_id)["proposal"]
        assert pending["status"] == "failed" and pending.get("receipt") is None
        failure = pending["failure"]
        assert failure["error_code"] == "canonical_create_projection_pending"
        details = failure["details"]
        assert details["canonical_committed"] is True and details["projection_delivery"] == "pending"
        todo_id = details["todo_id"]
        assert details["operation_id"] == f"{'chat-assign' if assign else 'chat-create'}:{proposal_id}"
        with pytest.raises(ActionConflictError, match="recover the original"):
            service.cancel(proposal_id)
        assert service.store.load(proposal_id)["failure"]["details"] == details
        committed = _snapshot(runtime)
        assert [row["todo_id"] for row in committed["todos"]] == [todo_id]
        if assign:
            assert committed["todos"][0]["claimed_by"] == "agent-a"
            assert "claimed_by=agent-a" not in display.read_text()
        else:
            assert todo_id not in display.read_text()
        with pytest.raises(ActionConflictError, match="recover the original operation"):
            service.regenerate(proposal_id)
        if kind == "monitor.create":
            def unexpected_create(**kwargs):
                pytest.fail("Display recovery re-entered the Monitor create writer")

            faults.setattr(todo_creation, "add_goal_todo", unexpected_create)
        retry = service.apply(proposal_id)["proposal"]
        assert retry["failure"]["details"] == details
        assert _snapshot(runtime) == committed

    reopened = ChatActionService(store=ChatActionStore(runtime / "chat" / "actions"),
                                 registry_path=registry)
    recovered = reopened.apply(proposal_id)["proposal"]
    assert recovered["status"] == "applied", recovered
    assert recovered["receipt"]["projection_verified"] is True
    assert recovered["receipt"]["projection_delivery"] in {"current", "delivered"}
    assert recovered["receipt"]["resource_ids"]["todo_id"] == todo_id
    assert todo_id in display.read_text()
    if assign:
        assert "claimed_by=agent-a" in display.read_text()
    assert reopened.apply(proposal_id)["proposal"]["receipt"] == recovered["receipt"]
    assert _snapshot(runtime) == committed


@pytest.mark.parametrize("scope_checkpoint_saved", [True, False])
def test_monitor_display_recovery_preserves_later_confirmed_signal_scope_edit(
    confirmation, monkeypatch, scope_checkpoint_saved,
):
    from loopx.control_plane.todos import provider_projection

    service, registry, runtime, _ = confirmation
    record = json.loads(registry.read_text())["goals"][0]
    display = registry.parent / "project" / record["state_file"]
    create_id = _preview_scoped_monitor(
        service, f"display-scope-{scope_checkpoint_saved}", include_inbox=True, cadence="2h",
    )
    original_save = service.store.save_checkpoint

    def fail_display(*_args, **_kwargs):
        raise PermissionError("synthetic display failure")

    def drop_scope_checkpoint(proposal_id, *, step, receipt, **kwargs):
        if step == "monitor_scope_written":
            raise OSError("interrupted before monitor scope checkpoint")
        return original_save(proposal_id, step=step, receipt=receipt, **kwargs)

    with monkeypatch.context() as faults:
        faults.setattr(provider_projection, "atomic_write_state_text", fail_display)
        if scope_checkpoint_saved:
            pending = service.apply(create_id)["proposal"]
            assert pending["status"] == "failed" and pending.get("receipt") is None
            assert pending["failure"]["error_code"] == "canonical_create_projection_pending"
            assert pending["failure"]["details"]["canonical_committed"] is True
        else:
            faults.setattr(service.store, "save_checkpoint", drop_scope_checkpoint)
            with pytest.raises(OSError, match="before monitor scope checkpoint"):
                service.apply(create_id)

    after_create = _snapshot(runtime)
    assert len(after_create["todos"]) == 1
    todo_id = after_create["todos"][0]["todo_id"]
    assert todo_id not in display.read_text()
    initial_scope = steward_monitor.read_steward_monitor_scope(runtime, "goal-a", "service-health")
    assert initial_scope is not None and initial_scope["include_inbox"] is True

    # Confirm a later edit changing schedule to 3h and disabling inbox signal.
    edit_id = _preview_monitor_edit(
        service, todo_id, f"display-edit-{scope_checkpoint_saved}", cadence="3h", include_inbox=False,
    )
    edited = service.apply(edit_id)["proposal"]
    assert edited["status"] == "applied"
    after_edit = _snapshot(runtime)
    assert len(after_edit["todos"]) == 1
    assert after_edit["todos"][0]["todo_id"] == todo_id
    assert after_edit["todos"][0]["cadence"] == "3h"
    expected_scope = steward_monitor.read_steward_monitor_scope(runtime, "goal-a", "service-health")
    assert expected_scope is not None and expected_scope["include_inbox"] is False

    # Replay the original creation confirmation twice consecutively. Display
    # recovery must never re-enter add_goal_todo or overwrite the later edit.
    reopened = ChatActionService(store=ChatActionStore(runtime / "chat" / "actions"), registry_path=registry)

    def unexpected_create(**_kwargs):
        pytest.fail("Monitor display recovery re-entered add_goal_todo")

    with monkeypatch.context() as guard:
        guard.setattr(todo_creation, "add_goal_todo", unexpected_create)
        first_replay = reopened.apply(create_id)["proposal"]
        second_replay = reopened.apply(create_id)["proposal"]

    for replayed in (first_replay, second_replay):
        assert replayed["status"] == "applied"
        assert replayed["receipt"]["outcome"] == "monitor_created"
        assert replayed["receipt"]["resource_ids"]["todo_id"] == todo_id
        assert replayed["receipt"]["projection_verified"] is True
        assert replayed["receipt"]["projection_delivery"] in {"current", "delivered"}
        assert replayed["receipt"]["signal_scope_status"] == "preserved_current"
        assert replayed["receipt"]["current_signal_scope"] == expected_scope
    assert second_replay["receipt"] == first_replay["receipt"]
    assert todo_id in display.read_text()
    assert _snapshot(runtime) == after_edit
    assert steward_monitor.read_steward_monitor_scope(runtime, "goal-a", "service-health") == expected_scope


def test_real_chat_http_monitor_display_recovery_interleaving_preserves_later_edit(
    confirmation, monkeypatch
):
    from loopx.control_plane.todos import provider_projection

    service, registry, runtime, provider = confirmation
    record = json.loads(registry.read_text())["goals"][0]
    display = registry.parent / "project" / record["state_file"]
    with _chat_http_server(service) as port:
        status, preview = _http_post_json(
            port,
            "/api/actions/preview",
            _scoped_monitor_create_payload(f"http-display-interleave-create-{provider}"),
        )
        assert status == 201, preview
        create_id = preview["proposal"]["proposal_id"]

        with monkeypatch.context() as faults:
            def fail_display(*_args, **_kwargs):
                raise PermissionError("synthetic display failure")

            def fail_initial_scope_write(*_args, **_kwargs):
                raise OSError("interrupted before initial monitor scope write")

            faults.setattr(provider_projection, "atomic_write_state_text", fail_display)
            faults.setattr(steward_monitor_scope, "_write_steward_monitor_scope_file", fail_initial_scope_write)
            fail_status, failed = _http_post_json(port, f"/api/actions/{create_id}/apply")
            assert fail_status == 424, failed

        after_create = _snapshot(runtime)
        assert len(after_create["todos"]) == 1
        todo_id = after_create["todos"][0]["todo_id"]
        commit_revision = after_create["provider_revision"]
        assert todo_id not in display.read_text()
        assert steward_monitor.read_steward_monitor_scope(runtime, "goal-a", "service-health") is None
        saved = service.store.load(create_id)
        assert saved is not None
        assert saved["checkpoint"]["steps"]["todo_created"]["projection_delivery"] == "pending"
        assert "monitor_scope_written" not in saved["checkpoint"]["steps"]

        edit_status, edit_preview = _http_post_json(
            port,
            "/api/actions/preview",
            _scoped_monitor_edit_payload(
                todo_id,
                f"http-display-interleave-edit-{provider}",
                cadence="3h",
                include_inbox=False,
            ),
        )
        assert edit_status == 201, edit_preview
        edit_id = edit_preview["proposal"]["proposal_id"]

        create_paused, edit_done = Event(), Event()
        observed_pre_lock: dict[str, object] = {}
        display_recovery_deliveries: list[str] = []
        original_recover_display = todo_creation.recover_create_display
        original_write_if = steward_monitor.write_steward_monitor_scope_if

        def unexpected_create(**_kwargs):
            pytest.fail("Monitor display recovery re-entered add_goal_todo")

        def tracked_recover_display(*args, **kwargs):
            delivery, op_result = original_recover_display(*args, **kwargs)
            display_recovery_deliveries.append(delivery)
            return delivery, op_result

        def pause_before_backfill_lock(*args, **kwargs):
            if kwargs.get("operation") == "monitor_create_backfill_scope":
                observed_pre_lock["scope"] = steward_monitor.read_steward_monitor_scope(
                    runtime, "goal-a", "service-health"
                )
                observed_pre_lock["revision"] = _snapshot(runtime)["provider_revision"]
                observed_pre_lock["display_contains_todo"] = todo_id in display.read_text()
                create_paused.set()
                assert edit_done.wait(15), "concurrent monitor edit did not finish"
            return original_write_if(*args, **kwargs)

        monkeypatch.setattr(todo_creation, "add_goal_todo", unexpected_create)
        monkeypatch.setattr(todo_creation, "recover_create_display", tracked_recover_display)
        monkeypatch.setattr(steward_monitor, "write_steward_monitor_scope_if", pause_before_backfill_lock)

        with ThreadPoolExecutor(max_workers=1) as pool:
            pending_replay = pool.submit(_http_post_json, port, f"/api/actions/{create_id}/apply")
            try:
                assert create_paused.wait(15), "display recovery replay did not reach backfill pause point"
                assert len(display_recovery_deliveries) == 1
                assert display_recovery_deliveries[0] in {"current", "delivered"}
                assert observed_pre_lock == {
                    "scope": None,
                    "revision": commit_revision,
                    "display_contains_todo": True,
                }
                apply_edit_status, edited = _http_post_json(port, f"/api/actions/{edit_id}/apply")
                assert apply_edit_status == 200, edited
                assert edited["proposal"]["status"] == "applied"
                after_edit = _snapshot(runtime)
                assert len(after_edit["todos"]) == 1
                assert after_edit["todos"][0]["todo_id"] == todo_id
                assert after_edit["todos"][0]["cadence"] == "3h"
                expected_scope = steward_monitor.read_steward_monitor_scope(runtime, "goal-a", "service-health")
                assert expected_scope is not None and expected_scope["include_inbox"] is False
            finally:
                edit_done.set()
            replay_status, replayed = pending_replay.result(timeout=30)

        assert replay_status == 200, replayed
        proposal = replayed["proposal"]
        assert proposal["status"] == "applied"
        assert proposal["receipt"]["outcome"] == "monitor_created"
        assert proposal["receipt"]["resource_ids"]["todo_id"] == todo_id
        assert proposal["receipt"]["projection_verified"] is True
        assert proposal["receipt"]["projection_delivery"] in {"current", "delivered"}
        assert proposal["receipt"]["signal_scope_status"] == "preserved_current"
        assert proposal["receipt"]["current_signal_scope"] == expected_scope
        assert proposal["receipt"]["current_signal_scope"]["include_inbox"] is False
        assert todo_id in display.read_text()
        assert _snapshot(runtime) == after_edit
        assert steward_monitor.read_steward_monitor_scope(runtime, "goal-a", "service-health") == expected_scope

        second_status, second_replay = _http_post_json(port, f"/api/actions/{create_id}/apply")
        assert second_status == 200, second_replay
        assert second_replay["proposal"]["receipt"] == proposal["receipt"]


def test_real_chat_http_monitor_display_recovery_backfills_scope_after_unrelated_goal_todo(
    confirmation, monkeypatch
):
    from loopx.control_plane.todos import provider_projection

    service, registry, runtime, provider = confirmation
    record = json.loads(registry.read_text())["goals"][0]
    display = registry.parent / "project" / record["state_file"]
    with _chat_http_server(service) as port:
        status, preview = _http_post_json(
            port,
            "/api/actions/preview",
            _scoped_monitor_create_payload(f"http-display-unrelated-{provider}", include_inbox=True, cadence="2h"),
        )
        assert status == 201, preview
        create_id = preview["proposal"]["proposal_id"]

        with monkeypatch.context() as faults:
            def fail_display(*_args, **_kwargs):
                raise PermissionError("synthetic display failure")

            def fail_initial_scope_write(*_args, **_kwargs):
                raise OSError("interrupted before initial monitor scope write")

            faults.setattr(provider_projection, "atomic_write_state_text", fail_display)
            faults.setattr(steward_monitor_scope, "_write_steward_monitor_scope_file", fail_initial_scope_write)
            fail_status, failed = _http_post_json(port, f"/api/actions/{create_id}/apply")
            assert fail_status == 424, failed

        after_create = _snapshot(runtime)
        assert len(after_create["todos"]) == 1
        todo_id = after_create["todos"][0]["todo_id"]
        assert todo_id not in display.read_text()
        assert steward_monitor.read_steward_monitor_scope(runtime, "goal-a", "service-health") is None
        saved = service.store.load(create_id)
        assert saved is not None
        assert saved["checkpoint"]["steps"]["todo_created"]["projection_delivery"] == "pending"
        assert "monitor_scope_written" not in saved["checkpoint"]["steps"]

        unrelated = add_goal_todo(
            registry_path=registry,
            goal_id="goal-a",
            role="agent",
            text="Unrelated Goal Todo before monitor display recovery",
        )
        assert unrelated["todo_id"] != todo_id
        assert _snapshot(runtime)["provider_revision"] != after_create["provider_revision"]

        def unexpected_create(**_kwargs):
            pytest.fail("Monitor display recovery re-entered add_goal_todo")

        with monkeypatch.context() as guard:
            guard.setattr(todo_creation, "add_goal_todo", unexpected_create)
            replay_status, replayed = _http_post_json(port, f"/api/actions/{create_id}/apply")

        assert replay_status == 200, replayed
        proposal = replayed["proposal"]
        assert proposal["status"] == "applied"
        assert proposal["receipt"]["outcome"] == "monitor_created"
        assert proposal["receipt"]["resource_ids"]["todo_id"] == todo_id
        assert proposal["receipt"]["projection_verified"] is True
        assert proposal["receipt"]["projection_delivery"] in {"current", "delivered"}
        assert proposal["receipt"]["signal_scope_status"] == "applied"
        assert proposal["receipt"]["current_signal_scope"]["include_inbox"] is True
        assert todo_id in display.read_text()
        persisted_scope = steward_monitor.read_steward_monitor_scope(runtime, "goal-a", "service-health")
        assert persisted_scope is not None and persisted_scope["include_inbox"] is True
        assert persisted_scope == proposal["receipt"]["current_signal_scope"]

        second_status, second_replay = _http_post_json(port, f"/api/actions/{create_id}/apply")
        assert second_status == 200, second_replay
        assert second_replay["proposal"]["receipt"] == proposal["receipt"]


def test_real_chat_http_monitor_display_recovery_unverified_scope_preserves_safe_recovery(
    confirmation, monkeypatch
):
    from loopx.control_plane.todos import provider_projection

    service, registry, runtime, provider = confirmation
    record = json.loads(registry.read_text())["goals"][0]
    display = registry.parent / "project" / record["state_file"]
    with _chat_http_server(service) as port:
        status, preview = _http_post_json(
            port,
            "/api/actions/preview",
            _scoped_monitor_create_payload(f"http-display-unverified-{provider}", include_inbox=True, cadence="2h"),
        )
        assert status == 201, preview
        create_id = preview["proposal"]["proposal_id"]

        with monkeypatch.context() as faults:
            def fail_display(*_args, **_kwargs):
                raise PermissionError("synthetic display failure")

            def fail_initial_scope_write(*_args, **_kwargs):
                raise OSError("interrupted before initial monitor scope write")

            faults.setattr(provider_projection, "atomic_write_state_text", fail_display)
            faults.setattr(steward_monitor_scope, "_write_steward_monitor_scope_file", fail_initial_scope_write)
            fail_status, failed = _http_post_json(port, f"/api/actions/{create_id}/apply")
            assert fail_status == 424, failed

        after_create = _snapshot(runtime)
        assert len(after_create["todos"]) == 1
        todo_id = after_create["todos"][0]["todo_id"]
        assert todo_id not in display.read_text()
        assert steward_monitor.read_steward_monitor_scope(runtime, "goal-a", "service-health") is None

        def unexpected_create(**_kwargs):
            pytest.fail("Monitor display recovery re-entered add_goal_todo")

        with monkeypatch.context() as faults:
            faults.setattr(todo_creation, "add_goal_todo", unexpected_create)
            faults.setattr(todo_creation, "check_canonical_todo_commit_current", lambda **kwargs: "unavailable")
            first_status, first = _http_post_json(port, f"/api/actions/{create_id}/apply")

        assert first_status == 200, first
        failed_proposal = first["proposal"]
        assert failed_proposal["status"] == "failed"
        assert failed_proposal["receipt"] is None
        assert failed_proposal["failure"]["error_code"] == "monitor_signal_scope_unverified"
        assert failed_proposal["failure"]["retry_safe"] is True
        assert failed_proposal["failure"]["details"]["canonical_committed"] is True
        assert failed_proposal["failure"]["details"]["signal_scope_status"] == "unverified"
        assert todo_id in display.read_text()
        assert steward_monitor.read_steward_monitor_scope(runtime, "goal-a", "service-health") is None

        # Even if an unrelated Goal Todo lands before the next retry, recovery
        # completes truthfully without duplicating the Monitor.
        add_goal_todo(registry_path=registry, goal_id="goal-a", role="agent", text="Unrelated Todo before retry")

        with monkeypatch.context() as guard:
            guard.setattr(todo_creation, "add_goal_todo", unexpected_create)
            retry_status, retried = _http_post_json(port, f"/api/actions/{create_id}/apply")

        assert retry_status == 200, retried
        recovered = retried["proposal"]
        assert recovered["status"] == "applied"
        assert recovered["receipt"]["outcome"] == "monitor_created"
        assert recovered["receipt"]["resource_ids"]["todo_id"] == todo_id
        assert recovered["receipt"]["projection_verified"] is True
        assert recovered["receipt"]["projection_delivery"] in {"current", "delivered"}
        assert recovered["receipt"]["signal_scope_status"] == "applied"
        assert recovered["receipt"]["current_signal_scope"]["include_inbox"] is True
        persisted_scope = steward_monitor.read_steward_monitor_scope(runtime, "goal-a", "service-health")
        assert persisted_scope is not None and persisted_scope["include_inbox"] is True
        assert persisted_scope == recovered["receipt"]["current_signal_scope"]


def test_pending_monitor_confirmation_preserves_the_registered_source_fence(confirmation, monkeypatch, tmp_path):
    from loopx import paths

    service, registry, runtime, _ = confirmation
    defaults = (tmp_path / "current", tmp_path / "legacy")
    for root in defaults:
        root.mkdir()
        (root / "machine.json").write_text("{}")
    monkeypatch.setattr(paths, "DEFAULT_RUNTIME_ROOT", defaults[0])
    monkeypatch.setattr(paths, "LEGACY_RUNTIME_ROOT", defaults[1])

    original_registry = registry.read_text()
    unbound = json.loads(original_registry)
    del unbound["common_runtime_root"]
    registry.write_text(json.dumps(unbound))
    service.runtime_root_override = str(runtime)
    display = tmp_path / "project" / unbound["goals"][0]["state_file"]
    original_display = display.read_bytes()
    proposal_id = _preview(service, "monitor.create", "unbound-display")

    pending = service.apply(proposal_id)["proposal"]
    todo_id = pending["failure"]["details"]["todo_id"]
    committed = _snapshot(runtime)
    assert [row["todo_id"] for row in committed["todos"]] == [todo_id]
    assert service.apply(proposal_id)["proposal"]["status"] == "failed"
    assert display.read_bytes() == original_display and _snapshot(runtime) == committed

    registry.write_text(original_registry)
    applied = service.apply(proposal_id)["proposal"]
    assert applied["status"] == "applied", applied
    assert applied["receipt"]["resource_ids"]["todo_id"] == todo_id
    assert todo_id in display.read_text() and _snapshot(runtime) == committed
    for root in defaults:
        assert list(root.iterdir()) == [root / "machine.json"]
        assert (root / "machine.json").read_text() == "{}"


@pytest.mark.parametrize("interrupted", [False, True])
@pytest.mark.parametrize("scope_only", [False, True])
def test_implicit_monitor_key_preserves_schedule_and_recovers_scope(confirmation, monkeypatch, interrupted, scope_only):
    service, _, runtime, _ = confirmation
    created = service.apply(_preview_scoped_monitor(service, "implicit-create"))["proposal"]
    todo_id = created["receipt"]["resource_ids"]["todo_id"]
    before = _snapshot(runtime)["todos"][0]
    request = _scoped_monitor_edit_payload(todo_id, "implicit-edit")
    params = request["normalized_parameters"]
    for key in ("target_key", "cadence", "stop_condition"):
        del params[key]
    if scope_only:
        params.pop("target", None)
    else:
        params["target"] = "Review service availability and recovery"
    edit_id = service.preview(request)["proposal_id"]
    if interrupted:
        with monkeypatch.context() as faults:
            def lose_write(*args, **kwargs):
                raise OSError("lost after Todo commit")
            faults.setattr(steward_monitor, "write_steward_monitor_scope_if", lose_write)
            with pytest.raises(OSError, match="lost after Todo commit"):
                service.apply(edit_id)
        assert steward_monitor.read_steward_monitor_scope(runtime, "goal-a", "service-health")["include_inbox"]
    applied = service.apply(edit_id)["proposal"]
    assert applied["status"] == "applied"
    assert applied["receipt"]["signal_scope_status"] == "applied"
    assert not steward_monitor.read_steward_monitor_scope(runtime, "goal-a", "service-health")["include_inbox"]
    after, = _snapshot(runtime)["todos"]
    for key in ("todo_id", "cadence", "next_due_at", "target_key"):
        assert after[key] == before[key]
    if scope_only:
        assert after["text"] == before["text"]
    else:
        assert params["target"] in after["text"]


@pytest.mark.parametrize("invalid", [None, {"todo_id": "other"}, {"task_class": "advancement_task"},
                                     {"target_key": ""}])
def test_implicit_monitor_key_rejects_unsafe_lookup_before_commit(confirmation, monkeypatch, invalid):
    from loopx.chat import monitor_actions

    service, _, runtime, _ = confirmation
    created = service.apply(_preview_scoped_monitor(service, "invalid-create"))["proposal"]
    todo_id = created["receipt"]["resource_ids"]["todo_id"]
    before = _snapshot(runtime)
    request = _scoped_monitor_edit_payload(todo_id, "invalid-edit")
    del request["normalized_parameters"]["target_key"]
    fake = None if invalid is None else dict(before["todos"][0], **invalid)
    monkeypatch.setattr(monitor_actions, "list_goal_todos", lambda **kwargs: {"todo": fake})
    with pytest.raises(ValueError, match="existing monitor target_key"):
        service.preview(request)
    assert _snapshot(runtime) == before
    assert steward_monitor.read_steward_monitor_scope(runtime, "goal-a", "service-health")["include_inbox"]
