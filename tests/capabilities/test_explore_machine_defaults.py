"""Live preference, explicit override, and the actual Explore entrypoints."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

import pytest

from loopx.capabilities.explore.activation import sync_explore_graph_after_material_refresh
from loopx.capabilities.explore.result_log import (
    append_explore_result_event, build_explore_node_event, explore_result_log_path,
)
from loopx.capabilities.issue_fix.explore_projection import project_issue_fix_explore_graph
from loopx.capabilities.explore.machine_defaults import (
    EXPLORE_MACHINE_DEFAULTS_SCHEMA, apply_explore_machine_default,
    normalize_explore_machine_defaults, resolve_explore_goal,
)
from loopx.capabilities.explore.turn_context import (
    explore_turn_context, extend_turn_start_dispatch, project_settlement_attachment,
)
from loopx.capabilities.configuration_inspection import inspect_machine_namespaces, project_goal_configuration
from loopx.capabilities.machine_configuration.builtins import build_builtin_machine_configuration_registry
from loopx.capabilities.machine_configuration.store import configure_machine_configuration
from loopx.chat.goal_configuration_api import _goal_capability_options
from loopx.configure_goal import configure_goal
from loopx.control_plane.coordination.goal_storage_initialization import initialize_goal_storage_target
from loopx.history import collect_history
from loopx.rollout_event_log import append_rollout_event, build_rollout_event, rollout_event_log_path


def configure_machine(root: Path, mode: str):
    config = {"schema_version": "loopx_machine_configuration_v0", "namespaces": {
        "explore_harness": {"schema_version": EXPLORE_MACHINE_DEFAULTS_SCHEMA, "mode": mode},
    }}
    args = dict(runtime_root=root, configuration=config, registry=build_builtin_machine_configuration_registry())
    preview = configure_machine_configuration(**args)
    return configure_machine_configuration(**args, execute=True, expected_plan_revision=preview["plan_revision"])


@pytest.fixture
def setup(tmp_path, request):
    root = tmp_path / "runtime"
    (tmp_path / "goal.md").write_text("# Goal\n\n## Agent Todos\n")
    path = tmp_path / "registry.json"
    goal = {"id": "research", "creation_operation_id": "goal-create:research", "status": "active",
            "repo": str(tmp_path), "state_file": "goal.md",
            "spawn_policy": {"spawn_allowed": False, "max_children": 2},
            "coordination": {"registered_agents": ["worker"], "storage_target": {
                "schema_version": "loopx_new_goal_storage_target_v1", "provider": getattr(request, "param", "file"),
                "handoff_mode": "soft_claim"}}}
    path.write_text(json.dumps({"schema_version": 1, "common_runtime_root": str(root), "goals": [goal]}))
    initialize_goal_storage_target(root, goal, registry_path=path)
    return path, root, goal


@pytest.mark.parametrize("bad", [None, True, 1, "unknown", [], {}])
def test_invalid_mode_cannot_enable_planning(bad):
    with pytest.raises((ValueError, TypeError, RuntimeError)):
        normalize_explore_machine_defaults({"schema_version": EXPLORE_MACHINE_DEFAULTS_SCHEMA, "mode": bad})


def test_existing_and_new_goals_inherit_live_without_registry_writes(setup):
    path, root, goal = setup
    original = path.read_bytes()
    assert resolve_explore_goal(goal, root) == goal
    for mode, evidence, planning in [("planning", True, True), ("evidence", True, False), ("off", False, False)]:
        configure_machine(root, mode)
        for raw in (goal, {**goal, "id": "new-goal"}):
            effective = resolve_explore_goal(raw, root)
            assert effective["explore_graph"]["enabled"] is evidence
            assert effective["spawn_policy"]["explore_harness"]["enabled"] is planning
            assert effective["spawn_policy"]["spawn_allowed"] is False
            assert effective["spawn_policy"]["max_children"] == 2
        assert path.read_bytes() == original
        context = explore_turn_context(registry_path=path, runtime_root=root, goal_id="research", agent_id="worker")
        assert context["graph_enabled"] is evidence
        assert context["harness_enabled"] is planning
    assert apply_explore_machine_default(goal, None) == goal


def test_explicit_off_and_legacy_settings_override_machine(setup):
    _, root, goal = setup
    configure_machine(root, "planning")
    for override in ({"explore_graph": {"enabled": False}},
                     {"spawn_policy": {"explore_harness": {"enabled": False}}},
                     {"explore_graph": {"enabled": True}}):
        raw = {**goal, **override}
        assert resolve_explore_goal(raw, root) == raw
    metadata = deepcopy(goal)
    metadata["spawn_policy"]["explore_harness"] = {"profile": "generic", "composition_mode": "disabled"}
    effective = resolve_explore_goal(metadata, root)
    assert effective["spawn_policy"]["explore_harness"] == {
        "enabled": True, "profile": "generic", "composition_mode": "disabled"}
    assert "enabled" not in metadata["spawn_policy"]["explore_harness"]


def test_goal_override_clear_restores_inheritance_in_settings_and_runtime(setup):
    path, root, _ = setup
    configure_machine(root, "planning")
    def settings():
        packet = project_goal_configuration(
            configure_goal(registry_path=path, goal_id="research"),
            machine_namespaces=inspect_machine_namespaces(root))
        return next(c for c in packet["capability_catalog"]["capabilities"] if c["capability_id"] == "explore_harness")
    inherited = settings()
    assert inherited["effective_configuration"]["source"] == "machine_default"
    assert inherited["effective_configuration"]["configuration"]["mode"] == "planning"
    assert "current" not in inherited
    configure_goal(registry_path=path, goal_id="research", explore_mode="off", execute=True)
    assert settings()["effective_configuration"]["source"] == "goal_override"
    clear = _goal_capability_options("explore_harness", None)
    original = path.read_bytes()
    configure_goal(registry_path=path, goal_id="research", **clear)
    assert path.read_bytes() == original
    with pytest.raises(ValueError, match="Clear Explore"):
        configure_goal(registry_path=path, goal_id="research", explore_mode="planning", execute=True, **clear)
    assert path.read_bytes() == original
    configure_goal(registry_path=path, goal_id="research", execute=True, **clear)
    assert settings()["effective_configuration"]["source"] == "machine_default"
    goal = json.loads(path.read_text())["goals"][0]
    assert goal["spawn_policy"]["spawn_allowed"] is False
    assert "explore_harness" not in goal["spawn_policy"]
    assert "explore_graph" not in goal
    assert resolve_explore_goal(goal, root)["spawn_policy"]["explore_harness"]["enabled"] is True


def test_runtime_hooks_history_cli_and_material_refresh_use_same_default(setup):
    path, root, _ = setup
    configure_machine(root, "planning")
    history = collect_history(registry_path=path, runtime_root=root, goal_id="research", limit=1)
    assert history["goals"][0]["spawn_policy"]["explore_harness"]["enabled"] is True
    hooks = extend_turn_start_dispatch({}, registry_path=path, runtime_root=root, goal_id="research", agent_id="worker")
    assert any(read["kind"] == "explore_turn_context" for read in hooks["required_reads"])
    plan = {"identity": {"goal_id": "research", "agent_id": "worker", "todo_id": "todo-one"},
            "ordered_steps": [{"kind": "durable_writeback", "command_template": "loopx refresh-state"}]}
    assert project_settlement_attachment(plan, registry_path=path)["ordered_steps"][0]["optional_attachments"]
    calls = []
    def syncer(**kwargs):
        calls.append(kwargs)
        return {"ok": True, "status": "not_configured"}
    sync_explore_graph_after_material_refresh(registry_path=path, goal_id="research", syncer=syncer)
    assert calls
    assert calls[0]["external_sink_delivery_authorized"] is False
    for command in ("turn-context", "todo-branch-plan", "worker-branch-plan"):
        result = subprocess.run([sys.executable, "-m", "loopx.cli", "--registry", str(path),
                                 "--runtime-root", str(root), "--format", "json", "explore", command,
                                 "--goal-id", "research", "--agent-id", "worker"], capture_output=True, text=True)
        assert result.returncode == 0, result.stdout + result.stderr
        packet = json.loads(result.stdout)
        assert packet.get("harness_enabled", packet.get("enabled")) is True, packet


def test_runtime_roots_do_not_share_defaults_and_null_legacy_fields_are_absent(setup, tmp_path):
    _, root, goal = setup
    configure_machine(root, "planning")
    isolated = tmp_path / "isolated-runtime"
    assert resolve_explore_goal(goal, isolated) == goal
    legacy = {**goal, "spawn_policy": None, "explore_graph": None}
    assert resolve_explore_goal(legacy, root)["spawn_policy"]["explore_harness"]["enabled"] is True
    configure_machine(isolated, "off")
    assert resolve_explore_goal(goal, root)["spawn_policy"]["explore_harness"]["enabled"] is True
    assert resolve_explore_goal(goal, isolated)["spawn_policy"]["explore_harness"]["enabled"] is False


@pytest.mark.parametrize("registry_mode,selected_mode", [("off", "planning"), ("planning", "off")])
def test_todo_settlement_plan_uses_selected_runtime(setup, tmp_path, registry_mode, selected_mode):
    import argparse
    from loopx.cli_commands.todo import _todo_settlement_plan
    from loopx.control_plane.quota.settlement import SettlementIdentity

    path, root, _ = setup
    selected = tmp_path / "selected-runtime"
    configure_machine(root, registry_mode)
    configure_machine(selected, selected_mode)
    plan = _todo_settlement_plan(
        SettlementIdentity(goal_id="research", agent_id="worker", todo_id="todo-one", turn_instance_id="fixture-turn"),
        args=argparse.Namespace(), registry_path=path, runtime_root=selected, goal_ref=None,
    )
    writeback = next(step for step in plan["ordered_steps"] if step["kind"] == "durable_writeback")
    assert bool(writeback.get("optional_attachments")) is (selected_mode == "planning")
    assert str(selected) in writeback["command_template"]


@pytest.mark.parametrize("setup", ["file", "sqlite"], indirect=True)
@pytest.mark.parametrize("registry_mode,selected_mode", [("off", "planning"), ("planning", "off")])
def test_refresh_state_uses_selected_runtime_for_graph_activation(setup, tmp_path, registry_mode, selected_mode):
    path, selected, _ = setup
    root = tmp_path / "registry-runtime"
    registry = json.loads(path.read_text())
    registry["common_runtime_root"] = str(root)
    path.write_text(json.dumps(registry))
    configure_machine(root, registry_mode)
    configure_machine(selected, selected_mode)
    for runtime, label in [(selected, "selected"), (root, "other-runtime")]:
        for node_id in ("fix_pr_lane", f"{label}-evidence"):
            append_explore_result_event(explore_result_log_path(runtime, "research"),
                build_explore_node_event(goal_id="research", node_id=node_id, title=node_id))
        append_rollout_event(rollout_event_log_path(runtime, "research"),
            build_rollout_event(goal_id="research", event_kind="capability_gap", status="found",
                                summary=f"{label} observation", details={"target_capabilities": f"{label}-capability"}))
    # The oracle selects the intended source directly, without the new override
    # plumbing. Distinct persisted rows and rollout facts expose cross-root reads.
    oracle_registry = tmp_path / "oracle-registry.json"
    oracle_registry.write_text(json.dumps({**registry, "common_runtime_root": str(selected)}))
    expected = project_issue_fix_explore_graph(registry_path=oracle_registry, goal_id="research")
    graph = json.dumps(expected["projection"])
    assert "selected-evidence" in graph and "selected-capability" in graph
    assert "other-runtime-evidence" not in graph and "other-runtime-capability" not in graph
    other_before = {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}
    registry_before = path.read_bytes()

    result = subprocess.run(
        [sys.executable, "-m", "loopx.cli", "--registry", str(path),
         "--runtime-root", str(selected), "--format", "json", "refresh-state",
         "--goal-id", "research", "--suppress-external-sinks", "--no-global-sync"],
        capture_output=True, text=True, timeout=60, cwd=tmp_path,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    packet = json.loads(result.stdout)
    assert packet["appended"] is True
    assert Path(packet["runtime_root"]) == selected
    activation = packet["explore_graph_sync"]
    assert activation["enabled"] is (selected_mode == "planning")
    assert activation["status"] == ("not_configured" if selected_mode == "planning" else "disabled")
    if selected_mode == "planning":
        assert activation["semantic_digest"] == expected["semantic_digest"]
        assert activation["source_runtime_route"]["status"] == "explicit_override"
    assert activation["external_sink_delivery_authorized"] is False
    assert activation["delivery_postcondition"]["satisfied"] is True
    assert path.read_bytes() == registry_before
    assert not (root / "goals" / "research" / "runs" / "index.jsonl").exists()
    assert (selected / "goals" / "research" / "runs" / "index.jsonl").is_file()
    assert {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()} == other_before


@pytest.mark.parametrize("explicit_override", [False, True])
def test_material_refresh_preserves_source_route_without_runtime_override(setup, tmp_path, explicit_override):
    path, source, goal = setup
    shared = tmp_path / "shared-runtime"
    configure_machine(source, "planning")
    configure_machine(shared, "off")
    global_path = tmp_path / "registry.global.json"
    global_path.write_text(json.dumps({
        "schema_version": 1, "registry_role": "global-local", "common_runtime_root": str(shared),
        "goals": [{**goal, "source_registry": str(path)}],
    }))
    calls = []

    def syncer(**kwargs):
        calls.append(kwargs)
        return {"ok": True, "status": "not_configured"}

    result = sync_explore_graph_after_material_refresh(
        registry_path=global_path, goal_id="research", syncer=syncer,
        runtime_root_override=str(shared) if explicit_override else None,
    )
    assert result["enabled"] is not explicit_override
    assert result["status"] == ("disabled" if explicit_override else "not_configured")
    assert len(calls) == (0 if explicit_override else 1)
    if calls:
        assert calls[0]["external_sink_delivery_authorized"] is False


@pytest.mark.parametrize("explicit_override", [False, True])
@pytest.mark.parametrize("delivery_authorized", [False, True])
def test_material_sync_routes_populated_sources_and_sink_lock(setup, tmp_path, monkeypatch,
                                                            explicit_override, delivery_authorized):
    from loopx.extensions.lark.presentation.explore_results import sync_issue_fix_explore_on_material_change
    from loopx.file_lock import try_exclusive_file_lock

    _, source, goal = setup
    monkeypatch.chdir(tmp_path)
    shared = tmp_path / "shared-runtime"
    source_registry = tmp_path / "source" / ".loopx" / "registry.json"
    global_registry = tmp_path / "shared" / ".loopx" / "registry.global.json"
    for registry, runtime, source_ref in [(source_registry, source, None), (global_registry, shared, source_registry)]:
        registry.parent.mkdir(parents=True)
        registry.write_text(json.dumps({"schema_version": 1, "registry_role": "global-local" if source_ref else "project",
            "common_runtime_root": str(runtime), "goals": [{**goal, **({"source_registry": str(source_ref)} if source_ref else {})}]}))
        for node_id in ("fix_pr_lane", f"{runtime.name}-evidence"):
            append_explore_result_event(explore_result_log_path(runtime, "research"),
                build_explore_node_event(goal_id="research", node_id=node_id, title=node_id))
        (registry.parent / "lark-explore.json").write_text(json.dumps({
            "schema_version": "loopx_lark_explore_local_config_v0", "board": {
                "base_token": "BASE_FIXTURE", "tables": {"nodes": "tblNodes", "edges": "tblEdges", "findings": "tblFindings"},
                "cli_bin": "lark-cli", "identity": "user"}}))
    selected = shared if explicit_override else source
    excluded = source if explicit_override else shared
    selected_registry = global_registry if explicit_override else source_registry
    config = selected_registry.parent / "lark-explore.json"
    config_before = config.read_bytes()
    excluded_before = {p.relative_to(excluded): p.read_bytes() for p in excluded.rglob("*") if p.is_file()}

    def refuse_external_command(*args, **kwargs):
        raise AssertionError("mode selection does not authorize external delivery")

    with try_exclusive_file_lock(config.with_name(config.name + ".feishu-sync"), operation="fixture_sync") as lock:
        assert lock is not None
        result = sync_issue_fix_explore_on_material_change(
            registry_path=global_registry, goal_id="research", execute=True,
            runtime_root_override="shared-runtime" if explicit_override else None,
            external_sink_delivery_authorized=delivery_authorized, runner=refuse_external_command)
    if delivery_authorized:
        assert result["status"] == "sync_busy"
        assert result["external_write_performed"] is False
    else:
        assert result["status"] == "external_sink_suppressed"
        nodes = {node["node_id"] for node in result["projection"]["projection"]["nodes"]}
        assert f"{selected.name}-evidence" in nodes
        assert f"{excluded.name}-evidence" not in nodes
        expected = project_issue_fix_explore_graph(registry_path=selected_registry, goal_id="research",
                                                 runtime_root_override=str(selected))
        assert result["semantic_digest"] == expected["semantic_digest"]
        assert result["projection"]["source_runtime_route"]["status"] == ("explicit_override" if explicit_override else "source_registry")
    assert config.read_bytes() == config_before
    assert {p.relative_to(excluded): p.read_bytes() for p in excluded.rglob("*") if p.is_file()} == excluded_before


@pytest.mark.parametrize("override", [
    {"profile": "adaptive-resilient"},
    {"composition_mode": "explicit_only", "composition_scope_id": "bounded-scope"},
    {"mode": "evidence", "profile": "adaptive-resilient"},
    {"mode": "off"},
])
def test_sparse_goal_form_roundtrip_preserves_mode_intent(setup, override):
    path, root, _ = setup
    configure_machine(root, "planning")
    configure_goal(registry_path=path, goal_id="research", execute=True,
                   **_goal_capability_options("explore_harness", override))

    def settings():
        packet = project_goal_configuration(configure_goal(registry_path=path, goal_id="research"),
                                            machine_namespaces=inspect_machine_namespaces(root))
        return next(c for c in packet["capability_catalog"]["capabilities"] if c["capability_id"] == "explore_harness")

    before = settings()
    # Use the shipped form projector and writer, then the real configuration
    # handler. Neither the readback nor the submitted mode is hand-filled.
    module = Path(__file__).resolve().parents[2] / "apps/presentation/dashboard/src/data/capability-configuration.ts"
    script = """
import {goalExploreEditorValue, goalExploreWriteValue, projectEditableCapabilityConfiguration} from process.env.EDITOR_MODULE;
""".replace("from process.env.EDITOR_MODULE", f"from {json.dumps(module.as_uri())}") + """
const selected = JSON.parse(process.argv[1]);
const draft = projectEditableCapabilityConfiguration(selected.configuration_editor,
  goalExploreEditorValue(selected.current, selected.effective_configuration.configuration), selected.default);
console.log(JSON.stringify({mode: draft.mode, write: goalExploreWriteValue({...draft, profile: 'generic'},
  Object.hasOwn(selected.current ?? {}, 'mode'))}));
"""
    process = subprocess.run(["node", "--experimental-strip-types", "--input-type=module", "-e", script,
                              json.dumps(before)], capture_output=True, text=True, check=True)
    form = json.loads(process.stdout)
    assert form["mode"] == override.get("mode", "planning")
    assert ("mode" in form["write"]) is ("mode" in override)
    configure_goal(registry_path=path, goal_id="research", execute=True,
                   **_goal_capability_options("explore_harness", form["write"]))
    after = settings()["effective_configuration"]
    assert after["configuration"]["profile"] == "generic"
    assert after["configuration"]["mode"] == override.get("mode", "planning")
    assert after["source"] == ("goal_override" if "mode" in override else "machine_default")
    configure_machine(root, "off")
    assert settings()["effective_configuration"]["configuration"]["mode"] == override.get("mode", "off")


def test_initialize_goal_storage_target_source_capture_shares_single_effect_runtime_request_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contextlib import nullcontext
    import hashlib
    from loopx.control_plane import effect_runtime
    from loopx.control_plane.coordination import goal_storage_initialization

    state_file = tmp_path / "ACTIVE_GOAL_STATE.md"
    state_bytes = b"# Goal\n## Objective\nVerify storage initialization.\n"
    state_file.write_bytes(state_bytes)
    registry = tmp_path / "registry.json"
    registry.write_text("{}", encoding="utf-8")

    monkeypatch.setattr(
        goal_storage_initialization,
        "authority_registry_source",
        lambda _path: nullcontext({"registry_sha256": "a" * 64}),
    )
    monkeypatch.setattr(
        goal_storage_initialization,
        "build_runtime_shadow_source_snapshot",
        lambda **_kwargs: (
            {"todos": []},
            {"state_bytes_sha256": "sha256:" + hashlib.sha256(state_bytes).hexdigest()},
        ),
    )

    seen_revisions: list[str | None] = []
    calls = 0

    def spy_result(effect, request, **kwargs):
        nonlocal calls
        assert effect == goal_storage_initialization.NEW_GOAL_STORAGE_METHOD
        seen_revisions.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        calls += 1
        if calls == 1:
            return {"source_capture_required": True}
        return {"ok": True, "provider": "sqlite"}

    monkeypatch.setattr(goal_storage_initialization, "effect_runtime_result", spy_result)
    goal = {
        "id": "goal-a",
        "repo": str(tmp_path),
        "state_file": str(state_file),
        "coordination": {"storage_target": {"schema_version": "loopx_new_goal_storage_target_v1"}},
    }
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    result = goal_storage_initialization.initialize_goal_storage_target(
        tmp_path / "runtime",
        goal,
        registry_path=registry,
        validate_source=lambda _text: None,
    )
    assert result == {"ok": True, "provider": "sqlite"}
    assert len(seen_revisions) == 2
    assert all(revision is not None for revision in seen_revisions)
    assert len(set(seen_revisions)) == 1
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
