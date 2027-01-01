from __future__ import annotations

import ast
from pathlib import Path

import pytest

from tests.architecture._repo_ast_cache import (
    iter_python_sources,
    parse_python_cached,
    read_text_cached,
)


REPO_ROOT = Path(__file__).resolve().parents[2]
DIRECT_LOADER_ALLOWLIST = {
    "loopx/extensions/lark/event_collector_routes.py",
    "loopx/runtime.py",
    "loopx/quota.py",
    "loopx/authority.py",
    "loopx/control_plane/coordination/new_goal_storage_transport.py",
    "loopx/chat/server.py",
    "loopx/presentation/goal_direction_api.py",
    "loopx/chat/status_api.py",
    "loopx/control_plane/goals/goal_amendment_runtime.py",
    "loopx/control_plane/goals/source_session_registration.py",
    "loopx/presentation/goal_amendment_api.py",
    "loopx/presentation/goal_source_routing.py",
    "loopx/attached_session.py",
    "loopx/bootstrap.py",
    "loopx/capabilities/manager_context/__init__.py",
    "loopx/capabilities/manager_context/roundtrip.py",
    "loopx/capabilities/issue_fix/correction_settlement.py",
    "loopx/capabilities/native_chat/project_context.py",
    "loopx/hosts/claude_goal_mode/scripts/connect.py",
    "loopx/cli_runtime.py",
    "loopx/cli_commands/coordination_shadow.py",
    "loopx/cli_commands/manager_inbox.py",
    "loopx/cli_commands/registry_authority_metadata.py",
    "loopx/cli_commands/registry_authority_read.py",
    "loopx/configure_goal.py",
    "loopx/control_plane/collaboration/goal_instance_scope.py",
    "loopx/control_plane/collaboration/peers.py",
    "loopx/control_plane/collaboration/request_control_source.py",
    "loopx/presentation/request_control_api.py",
    "loopx/control_plane/collaboration/source_grant_observation.py",
    "loopx/control_plane/goals/first_party_host_admission.py",
    "loopx/control_plane/goals/direction_runtime.py",
    "loopx/control_plane/goals/source_session_recreation.py",
    "loopx/control_plane/goals/source_session_turn_effects.py",
    "loopx/control_plane/goals/turn_publication.py",
    "loopx/control_plane/coordination/authority_source_capture.py",
    "loopx/control_plane/coordination/shadow_goal_scope.py",
    "loopx/control_plane/projects/registry.py",
    "loopx/control_plane/quota/execution_preparation.py",
    "loopx/control_plane/turn_driver/codex_sessions.py",
    "loopx/hosts/kunluncode_goal_mode/cli.py",
    "loopx/state_migration.py",
    "loopx/hosts/agy/host_runtime.py",
    "loopx/hosts/managed_service_runtime.py",
}


# Storage-location readers grant no runtime action. Exceptions name the exact
# functions; another direct loader in any listed module must still fail.
METADATA_READER_FUNCTIONS = {
    "loopx/runtime.py": {"_archive_source_goal_refs"},
    "loopx/capabilities/native_chat/project_context.py": {"coordination_runtime_root", "native_goal_source"},
    "loopx/control_plane/goals/source_session_recreation.py": {"_canonical_runtime_root"},
    "loopx/capabilities/issue_fix/correction_settlement.py": {"_require_origin_registry"},
    # The watchdog reads the bound route. Core quota still owns wake admission.
    "loopx/hosts/agy/host_runtime.py": {"_watchdog_route"},
    "loopx/hosts/managed_service_runtime.py": {"_chat_account_root"},
    "loopx/cli_commands/registry_authority_read.py": {"list_authority_sources"},
}


def _calls(node: ast.AST, name: str) -> bool:
    """Include lazy imports without counting a declaration or an unused lookup as a call."""
    if not isinstance(node, ast.Call):
        return False
    fn = node.func
    if isinstance(fn, ast.Name):
        return fn.id == name
    return (isinstance(fn, ast.Call) and isinstance(fn.func, ast.Name)
            and fn.func.id in {"_lazy", "_resolve"} and len(fn.args) == 1
            and isinstance(fn.args[0], ast.Constant) and fn.args[0].value == name)


def _assert_direct_loader_functions(tree: ast.Module, expected: set[str]) -> None:
    loader_functions = {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
        and any(_calls(call, "load_project_registry") for call in ast.walk(node))
    }
    assert loader_functions == expected


def _assert_recreation_reader_is_location_only(tree: ast.Module) -> None:
    reader = next(node for node in tree.body
                  if isinstance(node, ast.FunctionDef) and node.name == "_canonical_runtime_root")
    calls = [node for node in ast.walk(reader) if isinstance(node, ast.Call)]
    assert {node.func.id for node in calls if isinstance(node.func, ast.Name)} == {
        "load_project_registry", "resolve_runtime_root",
    }
    attributes = [node for node in calls if isinstance(node.func, ast.Attribute)]
    assert len(attributes) == 1
    assert attributes[0].func.attr == "resolve"
    assert isinstance(attributes[0].func.value, ast.Call)
    assert attributes[0].func.value.func.id == "resolve_runtime_root"
    returned = [node.value for node in ast.walk(reader) if isinstance(node, ast.Return)]
    assert returned == [attributes[0]]
    guard = next(node for node in tree.body
                 if isinstance(node, ast.FunctionDef) and node.name == "_canonical_writer_guard_path")
    guard_calls = [node for node in ast.walk(guard) if isinstance(node, ast.Call)]
    assert all(isinstance(node.func, ast.Name) for node in guard_calls)
    assert {node.func.id for node in guard_calls} == {
        "shadow_maintenance_lock_target", "_canonical_runtime_root",
    }


def test_direct_project_registry_loaders_have_source_session_denial() -> None:
    callers: set[str] = set()
    for path in iter_python_sources(REPO_ROOT / "loopx"):
        if path.name == "registry_codec.py":
            continue
        source = read_text_cached(path)
        if source.isascii() and "load_project_registry" not in source:
            continue
        tree = parse_python_cached(path)
        if any(_calls(node, "load_project_registry") for node in ast.walk(tree)):
            callers.add(path.relative_to(REPO_ROOT).as_posix())

    assert callers == DIRECT_LOADER_ALLOWLIST
    # Binding sync validates the registry before preview and verifies its own write.
    # Keep the general runtime-compatibility check below as well.
    routes = REPO_ROOT / "loopx/extensions/lark/event_collector_routes.py"
    _assert_direct_loader_functions(ast.parse(routes.read_text(encoding="utf-8")), {
        "_reconcile_lark_event_collector_route_once",
        "_apply_route_reconcile_with_registry_sync",
    })
    source_session_owners = {
        "loopx/control_plane/goals/goal_amendment_runtime.py",
        "loopx/control_plane/goals/source_session_registration.py",
        "loopx/attached_session.py",
        "loopx/capabilities/manager_context/__init__.py",
        "loopx/capabilities/manager_context/roundtrip.py",
        "loopx/cli_runtime.py",
        "loopx/cli_commands/coordination_shadow.py",
        "loopx/cli_commands/manager_inbox.py",
        "loopx/control_plane/collaboration/goal_instance_scope.py",
        "loopx/control_plane/collaboration/peers.py",
        "loopx/control_plane/goals/first_party_host_admission.py",
        "loopx/control_plane/goals/source_session_recreation.py",
        "loopx/control_plane/goals/source_session_turn_effects.py",
        "loopx/control_plane/coordination/authority_source_capture.py",
        "loopx/control_plane/coordination/shadow_goal_scope.py",
        "loopx/control_plane/projects/registry.py",
        "loopx/control_plane/quota/execution_preparation.py",
    }
    # Closeout admits the exact source-session GoalRef through quota accounting
    # before handing the registry snapshots to the typed writer.
    closeout_tree = ast.parse(
        (REPO_ROOT / "loopx/control_plane/quota/execution_preparation.py").read_text(encoding="utf-8")
    )
    _assert_direct_loader_functions(closeout_tree, {"_run_administrative_closeout_commit"})
    # Metadata discovery and named lifecycle/settings owners grant no generic
    # runtime admission. Keep every exception at its exact function; HTTP and
    # native creation tests additionally prove the executable refusal boundary.
    metadata_readers = {
        **METADATA_READER_FUNCTIONS,
        "loopx/control_plane/collaboration/request_control_source.py": {"_locked_request"},
        "loopx/presentation/request_control_api.py": {"_request_control_source"},
        "loopx/chat/server.py": {"serve_chat"},
        "loopx/presentation/goal_direction_api.py": {"_direction_route"},
        "loopx/chat/status_api.py": {"_discovery_registry"},
        "loopx/control_plane/goals/direction_runtime.py": {"_source"},
        "loopx/control_plane/coordination/new_goal_storage_transport.py": {"initialize_goal_storage_target"},
        "loopx/presentation/goal_amendment_api.py": {"_amendment_inspect"},
        "loopx/presentation/goal_source_routing.py": {"source_registry_for_goal"},
    }
    for relative, expected in metadata_readers.items():
        tree = ast.parse((REPO_ROOT / relative).read_text(encoding="utf-8"))
        _assert_direct_loader_functions(tree, expected)
        if relative == "loopx/control_plane/goals/source_session_recreation.py":
            _assert_recreation_reader_is_location_only(tree)
    for relative in callers - source_session_owners - metadata_readers.keys():
        tree = parse_python_cached(REPO_ROOT / relative)
        assert any(_calls(node, "require_runtime_compatible_project_registry") for node in ast.walk(tree)), relative
    attached_owner = (REPO_ROOT / "loopx/attached_session.py").read_text(
        encoding="utf-8"
    )
    assert "SOURCE_SESSION_PROFILE_ID" in attached_owner
    assert "source_session_goal_lifetime" in attached_owner


@pytest.mark.parametrize("loader", ["load_project_registry", '_lazy("load_project_registry")', '_resolve("load_project_registry")'])
@pytest.mark.parametrize("relative", tuple(METADATA_READER_FUNCTIONS))
def test_metadata_exception_rejects_another_direct_loader(relative: str, loader: str) -> None:
    source = (REPO_ROOT / relative).read_text(encoding="utf-8")
    tree = ast.parse(source + f"\n\ndef execute_goal(registry_path):\n    return {loader}(registry_path)\n")
    with pytest.raises(AssertionError):
        _assert_direct_loader_functions(tree, METADATA_READER_FUNCTIONS[relative])


@pytest.mark.parametrize("reader_name", ["_canonical_runtime_root", "_canonical_writer_guard_path"])
@pytest.mark.parametrize("authority_call", ["effect_runtime_result", "mutate_project_registry"])
def test_recreation_metadata_exception_rejects_authority_calls(authority_call: str, reader_name: str) -> None:
    relative = "loopx/control_plane/goals/source_session_recreation.py"
    tree = ast.parse((REPO_ROOT / relative).read_text(encoding="utf-8"))
    reader = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == reader_name
    )
    reader.body.insert(0, ast.parse(f"{authority_call}()").body[0])
    with pytest.raises(AssertionError):
        _assert_recreation_reader_is_location_only(tree)


def test_quota_preview_denies_unbound_source_session(tmp_path: Path) -> None:
    from loopx.control_plane.projects.registry_codec import ProjectRegistryProtocolError
    from loopx.quota import build_quota_slot_preview

    registry = tmp_path / "project.json"
    registry.write_text('{"profile_id":"source_session_v1","goals":[]}', encoding="utf-8")
    with pytest.raises(ProjectRegistryProtocolError, match="quota slot preview rejects lifecycle-only"):
        build_quota_slot_preview({}, goal_id="goal-one", registry_path=registry)


def test_generic_registry_decoder_enforces_source_session_denial() -> None:
    source = (REPO_ROOT / "loopx/control_plane/projects/registry_codec.py").read_text(
        encoding="utf-8"
    )
    tree = ast.parse(source)
    decoder = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "decode_registry_snapshot"
    )
    calls = {
        node.func.id
        for node in ast.walk(decoder)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert "require_runtime_compatible_project_registry" in calls


@pytest.mark.parametrize("recovering", [False, True])
def test_legacy_publication_rechecks_registry_profile(tmp_path: Path, recovering: bool) -> None:
    from loopx.control_plane.goals.first_party_host_admission import FirstPartyHostGoalAdmission
    from loopx.control_plane.goals.turn_publication import check_turn_publication, turn_publication_scope
    from loopx.control_plane.projects.registry_codec import (
        SOURCE_SESSION_PROFILE_ID,
        ProjectRegistryProtocolError,
        source_session_registry_transaction,
    )

    registry = tmp_path / "registry.json"
    admission = FirstPartyHostGoalAdmission(registry, "fixture", None, source_profile=False)
    source = {"profile_id": SOURCE_SESSION_PROFILE_ID, "common_runtime_root": str(tmp_path / "runtime"),
              "goals": [{"id": "fixture"}]}
    with source_session_registry_transaction(registry, operation="test", create=lambda: source) as tx:
        tx.commit(source)
    with pytest.raises(ProjectRegistryProtocolError, match="lifecycle-only"):
        with turn_publication_scope(admission, recovering=recovering):
            assert not recovering
            check_turn_publication("fixture")


def test_native_steward_route_does_not_admit_lifecycle_only_todo_write(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from loopx.capabilities.native_chat.steward_commands import (
        NativeStewardCommandError,
        native_command,
        native_goal_source,
    )
    from loopx.control_plane.projects.registry_codec import (
        SOURCE_SESSION_PROFILE_ID,
        source_session_registry_transaction,
    )

    registry = tmp_path / "registry.json"
    runtime_root = tmp_path / "runtime"
    source = {
        "profile_id": SOURCE_SESSION_PROFILE_ID,
        "common_runtime_root": str(runtime_root),
        "goals": [{"id": "fixture"}],
    }
    with source_session_registry_transaction(registry, operation="test", create=lambda: source) as transaction:
        transaction.commit(source)
    before = registry.read_bytes()
    # The registry owns the route even when the Steward has its own runtime.
    controller = SimpleNamespace(registry_path=registry, coordination_runtime_root=tmp_path / "chat")
    assert native_goal_source(controller, "fixture") == (registry, runtime_root)
    with pytest.raises(NativeStewardCommandError, match=f"lifecycle-only profile {SOURCE_SESSION_PROFILE_ID}"):
        native_command(controller, [
            "todo", "add", "--goal-id", "fixture", "--role", "agent", "--text", "Validate owner routing.",
            "--operation-id", "fixture-add", "--execute",
        ])
    assert registry.read_bytes() == before
    assert not runtime_root.exists()


def test_cold_snapshot_rejects_routed_source_session_registry(tmp_path: Path) -> None:
    import json
    from types import SimpleNamespace

    from loopx.control_plane.projects.registry_codec import (
        ProjectRegistryProtocolError,
        SOURCE_SESSION_PROFILE_ID,
    )
    from loopx.presentation.goal_storage_api import GoalStorageRequestMixin

    invoked_registry = tmp_path / "global" / "registry.global.json"
    invoked_registry.parent.mkdir(mode=0o700, parents=True)
    source_registry = tmp_path / "source" / "registry.json"
    source_registry.parent.mkdir(mode=0o700, parents=True)
    source_registry.write_text(
        json.dumps(
            {
                "profile_id": SOURCE_SESSION_PROFILE_ID,
                "goals": [
                    {
                        "id": "cold",
                        "repo": str(tmp_path / "project"),
                        "state_file": str(tmp_path / "project" / "STATE.md"),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    handler = GoalStorageRequestMixin()
    handler.server = SimpleNamespace(
        registry_path=invoked_registry,
        runtime_root=tmp_path / "runtime",
    )
    with pytest.raises(ProjectRegistryProtocolError, match=SOURCE_SESSION_PROFILE_ID):
        handler._storage_cold_snapshot(
            "cold",
            {},
            {"id": "cold"},
            tmp_path / "runtime",
            source_registry,
        )


def test_registered_request_root_rejects_unregistered_storage(tmp_path: Path) -> None:
    import json

    from loopx.control_plane.collaboration.goal_instance_scope import registered_request_root

    registry = tmp_path / "registry.json"
    root = tmp_path / "runtime"
    registry.write_text(json.dumps({"common_runtime_root": str(root)}), encoding="utf-8")
    assert registered_request_root(registry, None) == root.resolve()
    assert registered_request_root(registry, root) == root.resolve()
    with pytest.raises(ValueError, match="runtime differs"):
        registered_request_root(registry, tmp_path / "other")

    registry.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="registered runtime root"):
        registered_request_root(registry, root)
