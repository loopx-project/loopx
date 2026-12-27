"""A Goal created through the global registry publishes its project route.

Host threads bind, and the ``/loopx`` command pack resolves a Goal, against the
project registry. A creation that only writes the global registry leaves the Goal
orphaned for both, so the creation declares the project registry as its source.
"""
import json
from pathlib import Path

import pytest

import loopx.bootstrap

from loopx.control_plane.collaboration.action_store import ChatActionStore
from loopx.chat.actions import ChatActionService, ProtectedActionGate
from tests.control_plane.canonical_authority_fixture import (
    isolate_sqlite_runtime,
    run_json_cli_inprocess,
)


@pytest.fixture
def served(tmp_path, monkeypatch):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    runtime = tmp_path / "runtime"
    project = tmp_path / "project"
    project.mkdir()
    served_registry = runtime / "registry.global.json"
    service = ChatActionService(
        store=ChatActionStore(runtime / "actions"), registry_path=served_registry,
        workspace_roots=[project], runtime_root_override=runtime,
    )
    return service, served_registry, project, runtime


def preview(service, **changes):
    parameters = {
        "goal_id": "route", "title": "Report", "objective": "Deliver the report.",
        "workspace_ref": "current", "agent_id": "claude-code", "open_session": False, **changes,
    }
    proposal = service.preview({
        "action_kind": "goal.create", "summary": "Create the report Goal", "idempotency_key": "route",
        "context": {"kind": "manager", "goal_id": None}, "normalized_parameters": parameters,
    })
    assert proposal["status"] == "preview_ready", proposal
    return proposal


def create(service, **changes):
    return service.apply(preview(service, **changes)["proposal_id"])["proposal"]


def entry(registry: Path, goal_id: str = "route"):
    return next(row for row in json.loads(registry.read_text())["goals"] if row["id"] == goal_id)


def test_creation_declares_the_project_registry_as_the_goal_source(served):
    service, served_registry, project, _ = served
    created = create(service)
    assert created["receipt"]["outcome"] == "goal_created"

    project_registry = project / ".loopx" / "registry.json"
    published = entry(project_registry)
    assert published["repo"] == str(project)
    assert published["creation_operation_id"] == created["proposal_id"]
    assert published["coordination"]["registered_agents"] == ["claude-code"]
    assert "source_registry" not in published

    projected = entry(served_registry)
    assert projected["source_registry"] == str(project_registry.resolve())
    assert projected["coordination"]["registered_agents"] == ["claude-code"]


def test_a_created_goal_binds_a_host_thread_and_is_not_orphaned(served):
    service, served_registry, project, runtime = served
    create(service)
    code, bound = run_json_cli_inprocess(
        "bind-agent-thread", "--goal-id", "route", "--thread-id", "thread-1",
        "--host-surface", "workbench", "--agent-id", "claude-code",
        registry_path=served_registry, runtime_root=runtime,
    )
    assert code == 0 and bound["ok"] is True, bound
    assert bound["binding"]["status"] == "bound"

    code, pack = run_json_cli_inprocess(
        "bootstrap-command-pack", "--project", str(project), "--goal-id", "route",
        "--host-surface", "claude-code", "--thread-id", "thread-1",
        registry_path=project / ".loopx" / "registry.json", runtime_root=runtime,
    )
    assert code == 0 and pack["ok"] is True, pack
    assert pack["project_connection"]["connection_state"] == "connected"
    assert pack["safety_contract"].get("orphaned_goal_state_blocks_continuation") is not True


def test_replaying_the_creation_keeps_a_later_project_change(served):
    service, served_registry, project, runtime = served
    created = create(service)
    project_registry = project / ".loopx" / "registry.json"
    # A member added after creation is written to the declared source.
    code, _ = run_json_cli_inprocess(
        "configure-goal", "--goal-id", "route", "--registered-agent", "claude-code",
        "--registered-agent", "reviewer", "--execute",
        registry_path=served_registry, runtime_root=runtime,
    )
    assert code == 0
    assert set(entry(project_registry)["coordination"]["registered_agents"]) == {"claude-code", "reviewer"}

    replayed = service.apply(created["proposal_id"])["proposal"]
    assert replayed["receipt"]["outcome"] == "goal_created"
    assert set(entry(project_registry)["coordination"]["registered_agents"]) == {"claude-code", "reviewer"}
    assert set(entry(served_registry)["coordination"]["registered_agents"]) == {"claude-code", "reviewer"}


def test_creation_leaves_a_foreign_project_entry_alone(served):
    service, served_registry, project, _ = served
    foreign = {"id": "route", "repo": "/elsewhere/another-project"}
    project_registry = project / ".loopx" / "registry.json"
    project_registry.parent.mkdir()
    project_registry.write_text(json.dumps({"schema_version": "0.1", "goals": [foreign]}))

    with pytest.raises(ProtectedActionGate) as refused:
        create(service)
    assert refused.value.gate["kind"] == "goal_bootstrap_blocked"
    assert "route" in str(refused.value)
    assert entry(project_registry) == foreign
    # The Goal itself was created; a later repair can publish it.
    assert entry(served_registry)["id"] == "route"


def test_a_project_entry_under_another_runtime_root_blocks_the_route_and_keeps_the_roster(served, tmp_path):
    service, served_registry, project, _ = served
    # The same checkout, earlier connected to another Core runtime, holds this Goal id with
    # that runtime's members. Publishing here would copy them into the roster being created.
    foreign = {"id": "route", "repo": str(project), "coordination": {"registered_agents": ["reviewer"]}}
    project_registry = project / ".loopx" / "registry.json"
    project_registry.parent.mkdir()
    project_registry.write_text(json.dumps({
        "schema_version": "0.1", "common_runtime_root": str(tmp_path / "other-runtime"), "goals": [foreign],
    }))

    with pytest.raises(ProtectedActionGate) as refused:
        create(service)
    assert refused.value.gate["kind"] == "goal_bootstrap_blocked"
    assert "routes its Goals to" in refused.value.gate["summary"]
    assert entry(project_registry) == foreign
    created = entry(served_registry)
    assert created["coordination"]["registered_agents"] == ["claude-code"]
    assert "source_registry" not in created


def test_creation_replay_revalidates_a_declared_source_entry(served):
    service, served_registry, project, runtime = served
    create(service)
    project_registry = project / ".loopx" / "registry.json"
    payload = json.loads(project_registry.read_text())
    payload["goals"] = []
    project_registry.write_text(json.dumps(payload))
    served_before = served_registry.read_bytes()

    with pytest.raises(ValueError, match="declared source registry has no entry"):
        loopx.bootstrap.publish_created_goal_route(
            registry=json.loads(served_before), registry_path=served_registry,
            runtime_root=runtime, project=project, goal_id="route",
        )
    assert served_registry.read_bytes() == served_before


def test_a_project_registry_service_keeps_its_single_registry(served):
    service, served_registry, project, _ = served
    # The same creation through a project registry needs no second route.
    project_registry = project / ".loopx" / "registry.json"
    local = ChatActionService(
        store=ChatActionStore(served_registry.parent / "local-actions"), registry_path=project_registry,
        workspace_roots=[project], runtime_root_override=served_registry.parent,
    )
    created = create(local)
    assert created["receipt"]["outcome"] == "goal_created"
    assert "source_registry" not in entry(project_registry)
    # A project registry that is the served registry has no global projection to write.
    global_goals = json.loads(served_registry.read_text())["goals"] if served_registry.exists() else []
    assert "route" not in [row["id"] for row in global_goals]


def test_an_unsynced_route_is_reported_and_published_on_retry(served, monkeypatch):
    service, served_registry, project, _ = served
    project_registry = project / ".loopx" / "registry.json"
    sync = loopx.bootstrap.sync_project_registry_to_global
    proposal_id = preview(service)["proposal_id"]

    monkeypatch.setattr(
        loopx.bootstrap, "sync_project_registry_to_global",
        lambda **options: {"ok": False, "wrote": False, "error": "shared registry is busy"},
    )
    with pytest.raises(ProtectedActionGate) as gated:
        service.apply(proposal_id)
    assert gated.value.gate["kind"] == "goal_bootstrap_blocked"
    assert "shared registry is busy" in gated.value.gate["summary"]
    # The project entry is durable; the Goal still has no route to bind against.
    assert entry(project_registry)["id"] == "route"
    assert "source_registry" not in entry(served_registry)

    # Replaying the creation resumes the registered Goal and syncs its route.
    monkeypatch.setattr(loopx.bootstrap, "sync_project_registry_to_global", sync)
    replayed = service.apply(proposal_id)["proposal"]
    assert replayed["receipt"]["outcome"] == "goal_created"
    assert entry(served_registry)["source_registry"] == str(project_registry.resolve())


def test_a_distinct_global_local_registry_cannot_publish_routes_to_the_default_file(served):
    service, served_registry, project, runtime = served
    create(service)
    alternate = runtime / "alternate.json"
    alternate.write_text(json.dumps(json.loads(served_registry.read_text()) | {"registry_role": "global-local"}))
    before = alternate.read_bytes()
    served_before = served_registry.read_bytes()

    with pytest.raises(ValueError, match="canonical shared registry"):
        loopx.bootstrap.publish_created_goal_route(
            registry=json.loads(before), registry_path=alternate,
            runtime_root=runtime, project=project, goal_id="route",
        )
    assert alternate.read_bytes() == before
    assert served_registry.read_bytes() == served_before
