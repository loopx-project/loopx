"""New-Goal defaults are creation-time intent, never live provider inheritance."""
import hashlib
import http.client
import json
import subprocess
import sys
import threading
from pathlib import Path
from unittest.mock import patch

import pytest

from loopx.capabilities.machine_configuration.builtins import build_builtin_machine_configuration_registry
from loopx.capabilities.configuration_ui import build_capability_configuration_catalog
from loopx.capabilities.machine_configuration.goal_storage import normalize_goal_storage_defaults
from loopx.control_plane import effect_runtime
from loopx.control_plane.coordination import goal_storage_initialization
from loopx.control_plane.effect_runtime import restart_effect_runtime
from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime


@pytest.fixture
def environment(tmp_path, monkeypatch):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    runtime = tmp_path / "runtime"
    project = tmp_path / "project"
    project.mkdir()
    config = runtime / "machine/configuration.json"
    config.parent.mkdir(parents=True)
    def configure(provider, *, mode="hard_lease"):
        defaults = {
            "schema_version": "loopx_goal_storage_defaults_v1",
            "new_goal_provider": provider,
            "canonical_creation": True,
            "new_goal_handoff_mode": mode,
        }
        config.write_text(json.dumps({"schema_version": "loopx_machine_configuration_v0", "namespaces": {
            "goal_storage": defaults}}))
    def bootstrap(goal="first", *extra, expected_code=0):
        result = subprocess.run([sys.executable, "-m", "loopx.entrypoint", "--registry", str(project / ".loopx/registry.json"),
            "--runtime-root", str(runtime), "--format", "json", "bootstrap", "--project", str(project), "--goal-id", goal,
            "--objective", "Validate a new project", "--no-global-sync", *extra], capture_output=True, text=True, timeout=60)
        assert result.returncode == expected_code, result.stdout + result.stderr
        return json.loads(result.stdout)
    def marker(goal="first"):
        return runtime / "authority" / f"provider-{hashlib.sha256(goal.encode()).hexdigest()}.json"
    yield configure, bootstrap, marker, project, runtime
    restart_effect_runtime()


def test_creation_freezes_target_and_reconnect_does_not_follow_changed_defaults(environment):
    configure, bootstrap, marker, _, _ = environment
    configure("sqlite")
    preview = bootstrap("first", "--dry-run")
    assert preview["storage_target"]["provider"] == "sqlite"
    assert not marker().exists()
    actual = bootstrap()
    assert actual["storage_selection"]["promotion_performed"] is False
    assert json.loads(marker().read_text())["provider"] == "sqlite"
    configure("file")
    assert bootstrap()["storage_selection"]["provider"] == "sqlite"
    assert bootstrap("second")["storage_selection"]["provider"] == "file"
    assert not marker("second").exists()  # An explicit File selector requires a committed head.


def test_existing_implicit_file_goal_is_not_retargeted(environment):
    configure, bootstrap, marker, project, _ = environment
    # A supported historical Goal has no creation target, independently of the
    # current release's default for a new Goal.
    configure("file")
    bootstrap()
    registry = project / ".loopx/registry.json"
    data = json.loads(registry.read_text())
    data["goals"][0]["coordination"].pop("storage_target")
    registry.write_text(json.dumps(data))
    configure("sqlite")
    assert bootstrap("first", "--dry-run")["storage_target"] is None
    assert bootstrap()["storage_selection"] is None
    assert not marker().exists()


@pytest.mark.parametrize("configuration_present", [False, True])
def test_unconfigured_new_goal_defaults_to_canonical_sqlite_and_retains_later_writes(environment, configuration_present):
    from loopx.control_plane.coordination.local_authority import read_canonical_todos_if_promoted

    configure, bootstrap, _, project, runtime = environment
    configuration = runtime / "machine/configuration.json"
    if configuration_present:
        configuration.write_text(json.dumps({"schema_version": "loopx_machine_configuration_v0", "namespaces": {
            "todo_replan_cadence": {"schema_version": "todo_replan_cadence_machine_defaults_v1", "count_unit": "completed_todos", "count": 5}}}))
    target = {"schema_version": "loopx_new_goal_storage_target_v1", "provider": "sqlite", "handoff_mode": "hard_lease"}
    assert bootstrap("first", "--dry-run")["storage_target"] == target
    assert not (runtime / "authority-transition").exists()
    created = bootstrap()
    assert created["storage_target"] == target
    assert created["storage_selection"]["authority_initialized"] is True
    added = subprocess.run([sys.executable, "-m", "loopx.entrypoint", "--registry", str(project / ".loopx/registry.json"),
        "--runtime-root", str(runtime), "--format", "json", "todo", "add", "--goal-id", "first", "--role", "agent",
        "--text", "Retain the default Goal's later work"], capture_output=True, text=True, timeout=60)
    assert added.returncode == 0, added.stdout + added.stderr
    before = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="first", include_leases=True)
    assert before["source_authority"] == "sqlite_v0"
    assert before["handoff_mode"] == "hard_lease"
    assert len(before["todos"]) == 1
    configure("file", mode="soft_claim")
    Path(created["state_file"]).unlink()
    restart_effect_runtime()
    retried = bootstrap()
    assert retried["storage_selection"]["creation_operation_id"] == created["storage_selection"]["creation_operation_id"]
    assert retried["storage_target"] == target
    assert read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="first", include_leases=True) == before


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_explicit_canonical_creation_disabled_is_rejected(environment, provider):
    _, bootstrap, _, project, runtime = environment
    configuration = runtime / "machine/configuration.json"
    configuration.write_text(json.dumps({"schema_version": "loopx_machine_configuration_v0", "namespaces": {
        "goal_storage": {"schema_version": "loopx_goal_storage_defaults_v1", "new_goal_provider": provider,
                         "canonical_creation": False, "new_goal_handoff_mode": "soft_claim"}}}))
    rejected = bootstrap(expected_code=1)
    assert rejected["error_code"] == "canonical_authority_required"
    assert rejected["operation"] == "goal_create"
    assert rejected["write_admitted"] is False
    assert rejected["decision_read_from_provider"] is False
    assert rejected["legacy_fallback_used"] is False
    assert rejected["recovery"] == {
        "action": "migrate_goal_authority",
        "backup_required": True,
    }
    assert not (project / ".loopx/registry.json").exists()


@pytest.mark.parametrize("invalid_configuration", ["invalid_json", "invalid_namespace", "directory", "broken_symlink"])
def test_invalid_configuration_does_not_become_an_unconfigured_default(environment, invalid_configuration):
    _, bootstrap, _, project, runtime = environment
    configuration = runtime / "machine/configuration.json"
    if invalid_configuration == "directory":
        configuration.mkdir()
    elif invalid_configuration == "broken_symlink":
        configuration.symlink_to(configuration.parent / "missing-configuration.json")
    else:
        configuration.write_text("{" if invalid_configuration == "invalid_json" else json.dumps({
            "schema_version": "loopx_machine_configuration_v0", "namespaces": {"goal_storage": None}}))
    rejected = bootstrap(expected_code=1)
    assert rejected["ok"] is False
    assert not (project / ".loopx/registry.json").exists()
    assert not (runtime / "authority-transition").exists()


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("mode", ["soft_claim", "hard_lease"])
def test_opted_in_creation_has_complete_canonical_authority_and_frozen_policy(environment, provider, mode):
    from loopx.control_plane.coordination.local_authority import read_canonical_todos_if_promoted

    configure, bootstrap, _, _, runtime = environment
    configuration = runtime / "machine/configuration.json"
    configuration.write_text(json.dumps({"schema_version": "loopx_machine_configuration_v0", "namespaces": {
        "goal_storage": {"schema_version": "loopx_goal_storage_defaults_v1", "new_goal_provider": provider,
                         "canonical_creation": True, "new_goal_handoff_mode": mode}}}))
    preview = bootstrap("native", "--dry-run")
    assert not (runtime / "authority-transition").exists()
    actual = bootstrap("native")
    source = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="native", include_leases=True)
    assert source is not None
    assert source["source_authority"] == f"{provider}_v0"
    assert source["handoff_mode"] == mode
    assert source["todos"] == []
    assert actual["storage_selection"]["authority_initialized"] is True
    assert actual["storage_target"] == preview["storage_target"]
    configure("file" if provider == "sqlite" else "sqlite")
    restart_effect_runtime()
    reconnect = bootstrap("native")
    assert reconnect["storage_selection"]["authority_initialized"] is True
    assert reconnect["storage_selection"]["handoff_mode"] == mode


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("mode", ["soft_claim", "hard_lease"])
@pytest.mark.parametrize("compatibility_source", ["missing", "unreadable"])
def test_completed_cli_creation_replays_without_compatibility_source(environment, provider, mode, compatibility_source):
    from loopx.control_plane.coordination.local_authority import read_canonical_todos_if_promoted

    configure, bootstrap, _, project, runtime = environment
    configure(provider, mode=mode)
    created = bootstrap()
    registry = project / ".loopx/registry.json"
    added = subprocess.run([sys.executable, "-m", "loopx.entrypoint", "--registry", str(registry),
        "--runtime-root", str(runtime), "--format", "json", "todo", "add", "--goal-id", "first",
        "--role", "agent", "--text", "Preserve a later native Todo"], capture_output=True, text=True, timeout=60)
    assert added.returncode == 0, added.stdout + added.stderr
    before = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="first", include_leases=True)
    assert len(before["todos"]) == 1
    state = Path(created["state_file"])
    if compatibility_source == "missing":
        state.unlink()
    else:
        state.write_bytes(b"\xff")
    configure("file" if provider == "sqlite" else "sqlite", mode="hard_lease" if mode == "soft_claim" else "soft_claim")
    restart_effect_runtime()
    recovered = bootstrap()
    selection = recovered["storage_selection"]
    assert selection["creation_operation_id"] == created["storage_selection"]["creation_operation_id"]
    assert selection["provider_revision"] == created["storage_selection"]["provider_revision"]
    assert selection["handoff_mode"] == mode
    assert selection["provider"] == provider
    assert selection["legacy_fallback_used"] is False
    assert recovered["state_action"] == "kept-existing"
    assert next(action for action in recovered["actions"] if action["path"] == str(state))["action"] == "kept-existing"
    assert read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="first", include_leases=True) == before
    assert not state.exists() if compatibility_source == "missing" else state.read_bytes() == b"\xff"
    assert bootstrap("first", "--dry-run")["state_action"] == "kept-existing"
    rejected = bootstrap("first", "--force", expected_code=1)
    assert "cannot rebuild" in rejected["error"]
    assert read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="first", include_leases=True) == before


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("failure", ["missing_authority", "changed_operation", "changed_source"])
def test_cli_creation_recovery_cannot_recreate_or_adopt_authority(environment, provider, failure):
    configure, bootstrap, _, project, runtime = environment
    configure(provider, mode="hard_lease")
    created = bootstrap()
    restart_effect_runtime()
    state = Path(created["state_file"])
    state.unlink()
    digest = hashlib.sha256(b"first").hexdigest()
    authority = runtime / "authority" / f"{provider}-v0" / (
        f"authority-{digest}.sqlite" if provider == "sqlite" else f"authority-store-{digest[:16]}.json")
    before = authority.read_bytes()
    if failure == "missing_authority":
        authority.rename(authority.with_suffix(".unavailable"))
    elif failure == "changed_operation":
        registry = project / ".loopx/registry.json"
        data = json.loads(registry.read_text())
        data["goals"][0]["creation_operation_id"] = "another-creation-operation"
        registry.write_text(json.dumps(data))
    wrong_source = project / "another-source.md"
    rejected = bootstrap("first", *( ["--state-file", str(wrong_source)] if failure == "changed_source" else []), expected_code=1)
    assert rejected["ok"] is False
    expected_error = {"missing_authority": "restore", "changed_operation": "different operation", "changed_source": "not bound"}[failure]
    assert expected_error in rejected["error"], rejected
    assert not authority.exists() if failure == "missing_authority" else authority.read_bytes() == before
    assert not state.exists()
    assert not wrong_source.exists()


def test_interrupted_cli_creation_resumes_the_registered_operation(environment, monkeypatch):
    """An interrupted create must resume, not become an unretryable registration."""
    from loopx import bootstrap as bootstrap_owner
    from loopx.control_plane.coordination.local_authority import read_canonical_todos_if_promoted

    configure, _, _, project, runtime = environment
    configure("sqlite")
    registry = project / ".loopx/registry.json"
    options = dict(
        project=project,
        registry_path=registry,
        runtime_root=runtime,
        goal_id="first",
        objective="Validate a new project",
        domain="project-goal-control-plane",
        role="controller",
        parent_goal_id=None,
        state_file=None,
        goal_doc=None,
        adapter_kind="generic_project_goal_v0",
        adapter_status="connected",
        next_probe=None,
        spawn_allowed=False,
        max_children=3,
        allowed_domains=None,
        write_scope=None,
        force=False,
        dry_run=False,
        sync_global=False,
    )
    real_initialize = bootstrap_owner.initialize_goal_storage_target

    def interrupted(*args, **kwargs):
        raise RuntimeError("simulated interruption after registry publication")

    monkeypatch.setattr(bootstrap_owner, "initialize_goal_storage_target", interrupted)
    with pytest.raises(RuntimeError, match="simulated interruption"):
        bootstrap_owner.bootstrap_project(**options)
    registered = json.loads(registry.read_text(encoding="utf-8"))["goals"][0]
    assert registered["coordination"]["storage_target"]["provider"] == "sqlite"
    operation = registered["creation_operation_id"]

    monkeypatch.setattr(bootstrap_owner, "initialize_goal_storage_target", real_initialize)
    resumed = bootstrap_owner.bootstrap_project(**options)

    assert resumed["ok"] is True
    assert resumed["state_action"] == "kept-existing"
    assert resumed["storage_selection"]["authority_initialized"] is True
    assert resumed["storage_selection"]["creation_operation_id"] == operation
    source = read_canonical_todos_if_promoted(
        runtime_root=runtime, goal_id="first", include_leases=True,
    )
    assert source is not None
    assert source["source_authority"] == "sqlite_v0"
    assert source["todos"] == []


def test_completed_canonical_creation_ignores_stale_v0_target(environment):
    from loopx.control_plane.coordination.local_authority import (
        read_canonical_todos_if_promoted,
    )

    configure, bootstrap, marker, project, runtime = environment
    configure("file")
    bootstrap()
    before = read_canonical_todos_if_promoted(
        runtime_root=runtime, goal_id="first", include_leases=True,
    )
    registry = project / ".loopx/registry.json"
    data = json.loads(registry.read_text())
    data["goals"][0].setdefault("coordination", {})["storage_target"] = {
        "schema_version": "loopx_new_goal_storage_target_v0", "provider": "sqlite"}
    registry.write_text(json.dumps(data))
    configure("file")
    assert bootstrap()["storage_selection"] is None
    assert not marker().exists()
    assert read_canonical_todos_if_promoted(
        runtime_root=runtime, goal_id="first", include_leases=True,
    ) == before


@pytest.fixture
def app(environment):
    from loopx.chat_action_store import ChatActionStore
    from loopx.chat_actions import ChatActionService
    from loopx.chat_server import ChatHTTPServer, ChatRequestHandler

    _, bootstrap, _, project, runtime = environment
    bootstrap("workspace")
    registry = project / ".loopx/registry.json"
    store = ChatActionStore(runtime / "actions")
    service = ChatActionService(store=store, registry_path=registry)
    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.verbose = False
    server.action_store = store
    server.action_service = service
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def request(path, body=None):
        connection = http.client.HTTPConnection(*server.server_address, timeout=30)
        try:
            if body is None:
                connection.request("GET", path)
            else:
                connection.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    try:
        yield store, request, service
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("context_goal", [None, "workspace"])
def test_app_creation_recovers_post_commit_host_failure(environment, app, monkeypatch, provider, context_goal):
    from loopx.chat_actions import ChatActionService
    from loopx.control_plane.coordination.local_authority import read_canonical_todos_if_promoted

    configure, _, _, project, runtime = environment
    store, request, service = app
    configure(provider, mode="hard_lease")
    code, preview = request("/api/actions/preview", {
        "action_kind": "goal.create", "summary": "Create a Goal",
        "normalized_parameters": {"goal_id": "host-recovery", "title": "Host recovery",
            "objective": "Recover the original creation", "workspace_ref": "current", "agent_id": "codex",
            "heartbeat": {"enabled": False}, "initial_todos": ["First task", "Second task"]},
        "context": {"kind": "goal_channel", **({"goal_id": context_goal} if context_goal else {})},
        "idempotency_key": "host-recovery",
    })
    assert code == 201, preview
    proposal_id = preview["proposal"]["proposal_id"]
    registry = project / ".loopx/registry.json"
    original_goal = ChatActionService._goal

    def fail_after_todos(self, goal_id):
        if goal_id == "host-recovery" and "todos_created" in (store.load(proposal_id).get("checkpoint") or {}).get("steps", {}):
            raise RuntimeError("First Host startup interrupted after durable creation")
        return original_goal(self, goal_id)

    monkeypatch.setattr(ChatActionService, "_goal", fail_after_todos)
    apply_path = f"/api/actions/{proposal_id}/apply"
    code, failed = request(apply_path, {})
    assert code == 424, failed
    before = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="host-recovery", include_leases=True)
    assert len(before["todos"]) == 2
    ids = store.load(proposal_id)["checkpoint"]["steps"]["todos_created"]["todo_ids"]
    registration = next(g for g in json.loads(registry.read_text())["goals"] if g["id"] == "host-recovery")
    configure("sqlite" if provider == "file" else "file", mode="soft_claim")
    restart_effect_runtime()
    monkeypatch.setattr(ChatActionService, "_goal", original_goal)
    code, recovered = request(apply_path, {})
    assert code == 200, recovered
    assert recovered["proposal"]["receipt"]["resource_ids"]["todo_ids"] == ids
    assert next(g for g in json.loads(registry.read_text())["goals"] if g["id"] == "host-recovery") == registration
    assert read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="host-recovery", include_leases=True) == before
    assert request(apply_path, {})[1]["proposal"]["receipt"] == recovered["proposal"]["receipt"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_app_creation_recovers_todo_commit_before_response(environment, app, monkeypatch, provider):
    import loopx.chat_actions as actions
    from loopx.control_plane.coordination.local_authority import read_canonical_todos_if_promoted

    configure, _, _, project, runtime = environment
    store, request, service = app
    configure(provider, mode="hard_lease")
    code, preview = request("/api/actions/preview", {
        "action_kind": "goal.create", "summary": "Create a Goal",
        "normalized_parameters": {"goal_id": "todo-response", "title": "Todo recovery",
            "objective": "Retain an accepted Todo after response loss", "workspace_ref": "current",
            "agent_id": "codex", "heartbeat": {"enabled": False}, "initial_todos": ["One task"]},
        "context": {"kind": "goal_channel", "goal_id": "workspace"}, "idempotency_key": "todo-response",
    })
    assert code == 201, preview
    proposal_id = preview["proposal"]["proposal_id"]
    add = actions.add_goal_todo

    def lose_response(**kwargs):
        add(**kwargs)
        raise TimeoutError("Todo commit response lost")

    monkeypatch.setattr(actions, "add_goal_todo", lose_response)
    path = f"/api/actions/{proposal_id}/apply"
    assert request(path, {})[0] == 424
    before = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="todo-response", include_leases=True)
    assert len(before["todos"]) == 1
    restart_effect_runtime()
    monkeypatch.setattr(actions, "add_goal_todo", add)
    code, recovered = request(path, {})
    assert code == 200, recovered
    after = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="todo-response", include_leases=True)
    assert after == before
    assert recovered["proposal"]["receipt"]["resource_ids"]["todo_ids"] == [before["todos"][0]["todo_id"]]


@pytest.mark.parametrize("fault", ["session", "turn", "checkpoint"])
def test_app_creation_reuses_real_session_turn_after_response_loss(environment, app, monkeypatch, fault):
    import runpy
    from loopx.chat_runtime import ChatRuntimeController
    from loopx.chat_store import ChatSessionStore
    from loopx.capabilities.native_chat.project_context import ChatProjectContexts

    _, _, _, project, runtime_root = environment
    actions, request, service = app
    capture = runtime_root / "requests.jsonl"
    fake = runtime_root / "synthetic-codex"
    source = runpy.run_path(str(Path(__file__).parents[2] / "examples/loopx-chat-runtime-smoke.py"))["FAKE_CODEX"]
    source = source.replace('    method = request.get("method")',
        f'    with open({str(capture)!r}, "a") as output:\n        output.write(json.dumps(request) + "\\n")\n'
        '    method = request.get("method")')
    fake.write_text(source)
    fake.chmod(0o700)
    chat = ChatSessionStore(runtime_root / "chat")
    controller = ChatRuntimeController(store=chat, codex_bin=str(fake), registry_path=service.registry_path,
        project_contexts=ChatProjectContexts([project]))
    service.chat_store, service.runtime_controller = chat, controller
    try:
        code, preview = request("/api/actions/preview", {
            "action_kind": "goal.create", "summary": "Create a Goal",
            "normalized_parameters": {"goal_id": "host-response", "title": "Host response",
                "objective": "Recover the accepted first Turn", "workspace_ref": "current", "agent_id": "codex",
                "heartbeat": {"enabled": False}, "initial_todos": ["One task"]},
            "context": {"kind": "goal_channel"}, "idempotency_key": "host-response",
        })
        assert code == 201, preview
        proposal_id = preview["proposal"]["proposal_id"]
        target, method = (actions, "save_checkpoint") if fault == "checkpoint" else (controller, "open_session" if fault == "session" else "submit_turn")
        original = getattr(target, method)
        def lose_response(*args, **kwargs):
            result = original(*args, **kwargs)
            if fault != "checkpoint" or kwargs.get("step") == "first_turn_started":
                raise TimeoutError("Accepted Host response lost")
            return result
        monkeypatch.setattr(target, method, lose_response)
        path = f"/api/actions/{proposal_id}/apply"
        code, failure = request(path, {})
        assert code == 424, failure
        monkeypatch.setattr(target, method, original)
        sessions = chat.list_sessions(goal_id="host-response")
        assert len(sessions) == 1
        session_id = sessions[0]["session_id"]
        accepted_turn = chat.turn_for_client(session_id, f"goal-start-{proposal_id}")
        accepted = [accepted_turn] if accepted_turn else []
        if fault != "session":
            assert len(accepted) == 1
            controller.wait_for_turn(session_id=session_id, turn_id=accepted[0]["turn_id"], timeout_sec=10)
        assert request(f"/api/actions/{proposal_id}/regenerate", {})[0] == 409
        controller.close()
        restart_effect_runtime()
        controller = ChatRuntimeController(store=chat, codex_bin=str(fake), registry_path=service.registry_path,
            project_contexts=ChatProjectContexts([project]))
        service.runtime_controller = controller
        code, recovered = request(path, {})
        assert code == 202, recovered
        resources = recovered["proposal"]["receipt"]["resource_ids"]
        assert resources["session_id"] == session_id
        if accepted:
            assert resources["turn_id"] == accepted[0]["turn_id"]
        controller.wait_for_turn(session_id=session_id, turn_id=resources["turn_id"], timeout_sec=10)
        assert len(chat.list_sessions(goal_id="host-response")) == len(list((chat.root / "sessions" / session_id / "turns").glob("*.json"))) == 1
        assert len([json.loads(line) for line in capture.read_text().splitlines() if json.loads(line).get("method") == "turn/start"]) == 1
    finally:
        controller.close()


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("refusal", ["resume", "missing_host", "foreign_session", "terminal_before_start"])
def test_original_creation_waits_for_its_host_before_first_turn(environment, app, monkeypatch, provider, refusal):
    """An empty upstream thread is not authority to replace accepted work.

    Real canonical stores and the production HTTP/controller persist the
    original operation. The protocol fixture independently refuses resume;
    restoring that same Host then dispatches the original queued request once.
    This is transport characterization, not actual model qualification.
    """
    import runpy
    from loopx.chat_runtime import ChatRuntimeController
    from loopx.chat_store import ChatSessionStore
    from loopx.capabilities.native_chat.project_context import ChatProjectContexts
    from loopx.control_plane.coordination.local_authority import read_canonical_todos_if_promoted

    configure, _, _, project, runtime = environment
    actions, request, service = app
    configure(provider, mode="hard_lease")
    capture, refuse = runtime / "requests.jsonl", runtime / "resume-unavailable"
    fake = runtime / "synthetic-codex"
    source = runpy.run_path(str(Path(__file__).parents[2] / "examples/loopx-chat-runtime-smoke.py"))["FAKE_CODEX"]
    source = source.replace('    method = request.get("method")',
        f'    with open({str(capture)!r}, "a") as output:\n        output.write(json.dumps(request) + "\\n")\n'
        '    method = request.get("method")\n'
        f'    if method == "thread/resume" and __import__("os").path.exists({str(refuse)!r}):\n'
        '        print(json.dumps({"id": request["id"], "error": {"code": -32600, "message": "Synthetic upstream refuses this empty thread"}}), flush=True)\n'
        '        continue')
    fake.write_text(source)
    fake.chmod(0o700)
    chat = ChatSessionStore(runtime / "chat")

    def controller_for(binary):
        return ChatRuntimeController(store=chat, codex_bin=str(binary), registry_path=service.registry_path,
            project_contexts=ChatProjectContexts([project]))

    controller = controller_for(fake)
    service.chat_store, service.runtime_controller = chat, controller
    try:
        code, preview = request("/api/actions/preview", {
            "action_kind": "goal.create", "summary": "Create a recoverable Goal",
            "normalized_parameters": {"goal_id": "pre-first-turn", "title": "Original creation",
                "objective": "Retain the original work before Host dispatch", "workspace_ref": "current",
                "agent_id": "codex", "heartbeat": {"enabled": False}, "initial_todos": ["Original task"]},
            "context": {"kind": "goal_channel"}, "idempotency_key": "pre-first-turn",
        })
        assert code == 201, preview
        proposal_id = preview["proposal"]["proposal_id"]
        path = f"/api/actions/{proposal_id}/apply"
        save = actions.save_checkpoint

        def interrupt_after_session(*args, **kwargs):
            result = save(*args, **kwargs)
            if kwargs.get("step") == "first_session_opened":
                raise TimeoutError("Interrupted after the original Session checkpoint")
            return result

        monkeypatch.setattr(actions, "save_checkpoint", interrupt_after_session)
        assert request(path, {})[0] == 424
        monkeypatch.setattr(actions, "save_checkpoint", save)
        proposal = actions.load(proposal_id)
        session_id = proposal["checkpoint"]["steps"]["first_session_opened"]["session_id"]
        session = chat.load_session(session_id)
        client_turn_id = f"goal-start-{proposal_id}"
        assert chat.turn_for_client(session_id, client_turn_id) is None
        canonical = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="pre-first-turn", include_leases=True)
        goal = next(g for g in json.loads(service.registry_path.read_text())["goals"] if g["id"] == "pre-first-turn")
        assert canonical["source_authority"] == f"{provider}_v0"
        assert len(canonical["todos"]) == 1
        controller.close()
        restart_effect_runtime()
        configure("sqlite" if provider == "file" else "file", mode="soft_claim")
        if refusal in {"resume", "terminal_before_start"}:
            refuse.touch()
        elif refusal == "foreign_session":
            # The public store forbids rebinding a Goal Session. Model an
            # independently corrupted file in this disposable fixture only.
            with pytest.raises(ValueError, match="a registered Agent Session cannot change its original Goal"):
                chat.update_session(session_id, goal_id="another-goal")
            chat._session_path(session_id).write_text(json.dumps({**session, "goal_id": "another-goal"}))
        controller = controller_for(runtime / "missing-codex" if refusal == "missing_host" else fake)
        service.runtime_controller = controller
        pending = None
        if refusal == "terminal_before_start":
            # Preserve a failure already recorded by an older interrupted
            # controller. Same-client terminal replay cannot mean startup.
            assert request(path, {})[0] == 424
            original = chat.turn_for_client(session_id, client_turn_id)
            pending = chat.update_turn(session_id, original["turn_id"], status="failed", error_code="server_restarted")
            chat.release_active_turn(session_id, original["turn_id"], last_activity_at=pending["last_activity_at"], last_error_code="server_restarted")
        for _ in range(2):
            code, failed = request(path, {})
            assert code == (424 if refusal == "resume" else 400), failed
            current = chat.turn_for_client(session_id, client_turn_id)
            if refusal == "resume":
                assert current["status"] == "queued"
                assert current["started_at"] is None and current["upstream_turn_id"] is None
                assert chat.load_session(session_id)["last_error_code"] == "resume_failed"
                if pending is not None:
                    assert current == pending
                pending = current
                # Packaged App session readback resumes this same Session before
                # the user retries creation. It must not settle unstarted work.
                from loopx.chat_agent import CodexChatAgentError
                with pytest.raises(CodexChatAgentError, match="could not be restored"):
                    controller.resume_session(session_id=session_id, work_dir=project, objective=preview["proposal"]["normalized_parameters"]["objective"])
                assert chat.turn_for_client(session_id, client_turn_id) == pending
                # Opening the existing conversation is another packaged App
                # readback route through the same adapter preparation boundary.
                with pytest.raises(CodexChatAgentError, match="could not be restored"):
                    controller.open_session(goal_id="pre-first-turn", agent_id="codex",
                        goal_instance_id=session.get("goal_instance_id"), work_dir=project,
                        objective=preview["proposal"]["normalized_parameters"]["objective"],
                        mode="resume_latest", channel_id=session["channel_id"],
                        managed_agent_id=session["managed_agent_id"])
                assert chat.turn_for_client(session_id, client_turn_id) == pending
                assert len(chat.list_sessions(goal_id="pre-first-turn")) == 1
            elif refusal == "terminal_before_start":
                assert "ended before Host dispatch" in failed["error"]
                assert current == pending
                assert current["status"] == "failed" and current["started_at"] is None
            else:
                assert current is None
            assert read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="pre-first-turn", include_leases=True) == canonical
            assert next(g for g in json.loads(service.registry_path.read_text())["goals"] if g["id"] == "pre-first-turn") == goal
            assert actions.load(proposal_id)["checkpoint"]["steps"] == proposal["checkpoint"]["steps"]
            assert chat.load_session(session_id)["upstream_thread_id"] == session["upstream_thread_id"]
        assert len(chat.list_sessions()) == 1
        assert request(f"/api/actions/{proposal_id}/regenerate", {})[0] == 409
        before_dispatch = [json.loads(line) for line in capture.read_text().splitlines()]
        assert sum(r.get("method") == "thread/start" for r in before_dispatch) == 1
        assert not any(r.get("method") == "turn/start" for r in before_dispatch)

        if refusal == "terminal_before_start":
            assert actions.load(proposal_id)["status"] == "failed"
            assert actions.load(proposal_id)["receipt"] is None
            return

        # Restore the original Host/identity, without changing the creation,
        # provider, Session or client request. A refusal is not terminal success.
        controller.close()
        restart_effect_runtime()
        refuse.unlink(missing_ok=True)
        if refusal == "foreign_session":
            chat._session_path(session_id).write_text(json.dumps(session))
        controller = controller_for(fake)
        service.runtime_controller = controller
        code, recovered = request(path, {})
        assert code == 202, recovered
        resources = recovered["proposal"]["receipt"]["resource_ids"]
        assert resources["session_id"] == session_id
        if pending is not None:
            assert resources["turn_id"] == pending["turn_id"]
        completed = controller.wait_for_turn(session_id=session_id, turn_id=resources["turn_id"], timeout_sec=10)
        assert completed["status"] == "completed"
        assert request(path, {})[1]["proposal"]["receipt"] == recovered["proposal"]["receipt"]
        assert read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="pre-first-turn", include_leases=True) == canonical
        rpc = [json.loads(line) for line in capture.read_text().splitlines()]
        assert sum(r.get("method") == "thread/start" for r in rpc) == 1
        assert sum(r.get("method") == "turn/start" for r in rpc) == 1
        assert len(list((chat.root / "sessions" / session_id / "turns").glob("*.json"))) == 1
    finally:
        controller.close()


@pytest.mark.parametrize("seed_count", [0, 2])
def test_app_creation_selects_server_configured_non_git_workspace(environment, app, seed_count):
    _, bootstrap, _, project, _ = environment
    _, request, service = app
    if seed_count == 0:
        data = json.loads(service.registry_path.read_text())
        data["goals"] = []
        service.registry_path.write_text(json.dumps(data))
    else:
        bootstrap("other")
    service.workspace_roots = [project]
    assert not (project / ".git").exists()
    code, preview = request("/api/actions/preview", {
        "action_kind": "goal.create", "summary": "Create a Goal",
        "normalized_parameters": {"goal_id": "non-git", "title": "Ordinary workspace",
            "objective": "Create without a Git repository", "workspace_ref": "current", "agent_id": "codex",
            "heartbeat": {"enabled": False}, "initial_todos": ["First task"]},
        "context": {"kind": "goal_channel"}, "idempotency_key": "non-git",
    })
    assert code == 201, preview
    assert preview["proposal"]["status"] == "preview_ready"
    code, actual = request(f"/api/actions/{preview['proposal']['proposal_id']}/apply", {})
    assert code == 200, actual
    goal = next(g for g in json.loads(service.registry_path.read_text())["goals"] if g["id"] == "non-git")
    assert Path(goal["repo"]) == project


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("relative_runtime", [False, True])
@pytest.mark.parametrize("mode", ["soft_claim", "hard_lease"])
def test_app_creation_retries_storage_before_reporting_success(environment, app, monkeypatch, provider, relative_runtime, mode):
    from loopx.control_plane.coordination import new_goal_storage_transport as goal_storage
    from loopx.todos import add_goal_todo

    configure, _, marker, project, runtime = environment
    store, request, service = app
    configure(provider, mode=mode)
    registry = project / ".loopx/registry.json"
    # Registry-relative runtime routing must agree with CLI bootstrap, regardless
    # of the HTTP server process's working directory.
    if relative_runtime:
        data = json.loads(registry.read_text())
        data["common_runtime_root"] = "../runtime"
        from loopx.paths import resolve_runtime_root
        assert resolve_runtime_root(data, registry_path=registry).resolve() == runtime.resolve()
        registry.write_text(json.dumps(data))
    unavailable = True
    selections = []
    effect = goal_storage.effect_runtime_result

    def storage_effect(method, payload):
        if payload.get("action") == "initialize":
            if unavailable:
                raise TimeoutError("storage initialization interrupted")
            result = effect(method, payload)
            selections.append(result)
            return result
        return effect(method, payload)

    monkeypatch.setattr(
        goal_storage,
        "effect_runtime_result",
        storage_effect,
    )
    code, preview = request("/api/actions/preview", {
        "action_kind": "goal.create", "summary": "Create a Goal",
        "normalized_parameters": {
            "goal_id": "recovery", "title": "Creation recovery",
            "objective": "Resume interrupted storage initialization",
            "workspace_ref": "current", "agent_id": "codex",
            "heartbeat": {"enabled": False}, "initial_todos": ["Verify recovery"],
        },
        "context": {"kind": "goal_channel", "goal_id": "workspace"},
        "idempotency_key": "storage-recovery",
    })
    assert code == 201, preview
    proposal_id = preview["proposal"]["proposal_id"]
    apply_path = f"/api/actions/{proposal_id}/apply"
    with patch("loopx.chat_actions.add_goal_todo", wraps=add_goal_todo) as add:
        for _ in range(2):
            code, failure = request(apply_path, {})
            assert code == 424, failure
            assert failure["error_code"] == "canonical_action_failed"
            proposal = store.load(proposal_id)
            assert proposal["status"] == "failed"
            assert "goal_bootstrapped" not in proposal["checkpoint"]["steps"]
            assert not marker("recovery").exists(), failure
            add.assert_not_called()

        goals = json.loads(registry.read_text())["goals"]
        assert any(g["id"] == "recovery" for g in goals), failure
        goal = next(g for g in goals if g["id"] == "recovery")
        assert goal["coordination"]["storage_target"]["provider"] == provider
        assert goal["creation_operation_id"] == proposal_id
        configure("file" if provider == "sqlite" else "sqlite")
        unavailable = False
        code, recovered = request(apply_path, {})
        assert code == 200, recovered
        assert recovered["proposal"]["status"] == "applied"
        assert recovered["proposal"]["receipt"]["outcome"] == "goal_created"
        assert selections[-1]["provider"] == provider
        assert selections[-1]["promotion_performed"] is False
        from loopx.control_plane.coordination.local_authority import read_canonical_todos_if_promoted
        source = read_canonical_todos_if_promoted(runtime_root=project.parent / "runtime", goal_id="recovery", include_leases=True)
        assert source["handoff_mode"] == mode
        assert len(source["todos"]) == 1
        assert (source["todos"][0]["text"], source["todos"][0]["priority"]) == ("[P1] Verify recovery", "P1")
        assert source["source_authority"] == f"{provider}_v0"
        assert selections[-1]["authority_initialized"] is True
        if provider == "sqlite":
            assert json.loads(marker("recovery").read_text())["provider"] == provider
        else:
            assert not marker("recovery").exists()
        assert add.call_count == 1
        assert request(apply_path, {})[1]["proposal"]["receipt"] == recovered["proposal"]["receipt"]
        assert add.call_count == 1
        assert len(selections) == 2


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_canonical_creation_force_rebuild_is_rejected_without_changing_todos(environment, provider):
    configure, bootstrap, _, project, runtime = environment
    configure(provider, mode="hard_lease")
    created = bootstrap()
    state = Path(created["state_file"])
    before = state.read_bytes()
    rejected = bootstrap("first", "--force", expected_code=1)
    assert "cannot rebuild" in rejected["error"]
    assert state.read_bytes() == before
    assert created["storage_selection"]["legacy_writer_fenced"] is True


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("collision", ["other_workspace", "same_workspace", "during_bootstrap"])
def test_app_creation_cannot_adopt_a_competing_goal(environment, app, monkeypatch, provider, collision):
    from loopx import chat_actions

    configure, bootstrap, marker, project, _ = environment
    store, request, service = app
    registry = project / ".loopx/registry.json"
    other_project = project if collision == "same_workspace" else project.parent / "other"
    other_project.mkdir(exist_ok=True)
    code, preview = request("/api/actions/preview", {
        "action_kind": "goal.create", "summary": "Create a Goal",
        "normalized_parameters": {
            "goal_id": "competing", "title": "Requested Goal",
            "workspace_ref": "current", "agent_id": "codex",
            "initial_todos": ["Only the original creation may add this Todo"],
        },
        "context": {"kind": "goal_channel", "goal_id": "workspace"},
        "idempotency_key": "competing-creation",
    })
    assert code == 201, preview
    proposal_id = preview["proposal"]["proposal_id"]
    before = {}

    def create_competitor():
        # Real CLI registration, then model its durable pre-initialization
        # boundary independently. No fake success receipt or provider is used.
        configure("file")
        bootstrap("competing", "--project", str(other_project))
        data = json.loads(registry.read_text())
        goal = next(g for g in data["goals"] if g["id"] == "competing")
        goal.setdefault("coordination", {})["storage_target"] = {
            "schema_version": "loopx_new_goal_storage_target_v0", "provider": provider}
        registry.write_text(json.dumps(data))
        before["registry"] = registry.read_bytes()
        before["files"] = {str(p): p.read_bytes() for p in other_project.rglob("*.md")}

    if collision == "during_bootstrap":
        from loopx import bootstrap as bootstrap_owner
        real_bootstrap = bootstrap_owner.bootstrap_project
        def race(**kwargs):
            create_competitor()
            return real_bootstrap(**kwargs)
        monkeypatch.setattr(bootstrap_owner, "bootstrap_project", race)
    else:
        create_competitor()

    with patch("loopx.chat_actions.initialize_goal_storage_target", wraps=chat_actions.initialize_goal_storage_target) as initialize, patch("loopx.chat_actions.add_goal_todo", wraps=chat_actions.add_goal_todo) as add:
        code, rejected = request(f"/api/actions/{proposal_id}/apply", {})
        assert code == 409, rejected
        assert rejected["proposal"]["gate"]["kind"] == "goal_id_conflict"
        initialize.assert_not_called()
        add.assert_not_called()
    assert registry.read_bytes() == before["registry"]
    assert {str(p): p.read_bytes() for p in other_project.rglob("*.md")} == before["files"]
    assert not marker("competing").exists()
    assert not (project / ".codex/goals/competing").exists() or collision == "same_workspace"
    checkpoint = store.load(proposal_id).get("checkpoint") or {}
    assert "goal_bootstrapped" not in checkpoint.get("steps", {})
    if collision != "during_bootstrap":
        assert not checkpoint  # Reject before even a workspace success checkpoint.


def test_machine_editor_is_machine_only_and_configuration_rejects_activation():
    namespaces = build_builtin_machine_configuration_registry().public_catalog()["namespaces"]
    catalog = build_capability_configuration_catalog(machine_namespaces=namespaces)
    item = next(row for row in catalog["capabilities"] if row["capability_id"] == "goal_storage")
    assert item["available_scopes"] == ["machine"]
    assert item["configuration_editor"]["fields"][0]["options"] == ["file", "sqlite"]
    with pytest.raises(ValueError):
        normalize_goal_storage_defaults({"schema_version": "loopx_goal_storage_defaults_v0", "new_goal_provider": "sqlite", "promote": True})


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_created_target_is_canonical_and_rejects_legacy_bootstrap(environment, provider):
    from loopx.control_plane.coordination.local_authority import read_canonical_todos_if_promoted
    from tests.control_plane.shadow_e2e_fixture import ShadowWorkspace
    configure, bootstrap, _, project, runtime = environment
    configure(provider)
    bootstrap()
    registry = project / ".loopx/registry.json"
    state = project / ".codex/goals/first/ACTIVE_GOAL_STATE.md"
    ws = ShadowWorkspace(registry, runtime, state, "first")
    configured = ws.cli("configure-goal", "--coordination-runtime-shadow-file", "--execute")
    assert configured["ok"] is True
    rejected = ws.cli("coordination-shadow", "bootstrap", "--execute", success=False)
    assert rejected["bootstrap"]["status"] == "failed"
    assert rejected["bootstrap"]["reason_code"] == "legacy_authority_already_promoted"
    source = read_canonical_todos_if_promoted(
        runtime_root=runtime,
        goal_id="first",
        include_leases=True,
    )
    assert source["source_authority"] == f"{provider}_v0"
    reconnected = bootstrap()["storage_selection"]
    assert reconnected["provider"] == provider
    assert reconnected["authority_initialized"] is True
    created = ws.add("Continue on selected provider")
    assert ws.cli("todo", "list", "--todo-id", created["todo_id"])["authority_read"]["source_authority"] == f"{provider}_v0"
    # The initializer must not override a promoted selection. The separate legacy
    # bootstrap command still rejects a fenced Goal before reaching this helper.
    from loopx.control_plane.coordination.new_goal_storage_transport import initialize_goal_storage_target
    goal = json.loads(registry.read_text())["goals"][0]
    replayed = initialize_goal_storage_target(
        runtime,
        goal,
        registry_path=registry,
    )
    assert replayed["status"] == "replayed"
    assert replayed["provider"] == provider


def test_initialize_goal_storage_target_enters_effect_runtime_request_scope(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    entered: list[bool] = []

    def stub(_method: str, _params: dict[str, object]) -> object:
        entered.append(effect_runtime._REQUEST_RUNTIME_REVISION.get() is not None)
        return {"status": "initialized"}

    monkeypatch.setattr(goal_storage_initialization, "effect_runtime_result", stub)
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None

    assert (
        goal_storage_initialization.initialize_goal_storage_target(
            tmp_path, {"id": "goal-1"}
        )
        is None
    )
    assert entered == []

    result = goal_storage_initialization.initialize_goal_storage_target(
        tmp_path,
        {"id": "goal-1", "coordination": {"storage_target": {"schema_version": "legacy"}}},
    )

    assert result == {"status": "initialized"}
    assert entered == [True]
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
