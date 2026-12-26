"""Goal configuration preserves unrelated peer settings and checks reviewed changes."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from loopx.cli import main as cli_main
from loopx.configure_goal import configure_goal
from loopx.control_plane.testing.canary_harness import write_fixture_registry


def _registry(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    project.mkdir(parents=True)
    state = project / "state.md"
    state.write_text("---\nstatus: active\n---\n# Example\n", encoding="utf-8")
    registry = tmp_path / "registry.json"
    write_fixture_registry(project=project, runtime_root=tmp_path / "runtime", registry_path=registry,
                           goal_id="selected", domain="engineering", adapter_kind="generic_project_goal_v0",
                           state_file=str(state), registered_agents=["agent-a", "agent-b"])
    return registry


def _roster(registry: Path) -> list[str]:
    return json.loads(registry.read_text())["goals"][0].get("coordination", {}).get("registered_agents", [])


def _preferences(capsys, registry, patch, *options, ok=True, runtime=None):
    runtime = runtime or json.loads(registry.read_bytes())["common_runtime_root"]
    code = cli_main(["--registry", str(registry), "--runtime-root", str(runtime),
                     "--format", "json", "configure-goal", "--goal-id", "selected",
                     "--agent-preferences-json", json.dumps(patch), *options])
    result = json.loads(capsys.readouterr().out)
    assert (code == 0) is ok and result["ok"] is ok, result.get("error")
    return result


def test_preference_preview_and_apply_preserve_every_unrelated_field(tmp_path, capsys, monkeypatch):
    from loopx.control_plane import effect_runtime

    calls = []
    runtime_result = effect_runtime.effect_runtime_result

    def count_plans(method, *args, **kwargs):
        if method == "agents.profile.patch_preferences":
            calls.append(method)
        return runtime_result(method, *args, **kwargs)

    monkeypatch.setattr(effect_runtime, "effect_runtime_result", count_plans)
    registry = _registry(tmp_path)
    configure_goal(registry_path=registry, goal_id="selected", execute=True, agent_profiles=[
        {"agent_id": "agent-a", "profile_role": "author", "scope_summary": "docs",
         "vision_requirement": "required", "preferred_action_kinds": ["docs"], "avoid_action_kinds": ["release"]},
        {"agent_id": "agent-b", "profile_role": "test"},
    ])
    assert not calls
    before = registry.read_bytes()
    patch = {"agent_id": "agent-a", "preferred_action_kinds": ["Test", "test"]}
    preview = _preferences(capsys, registry, patch)
    assert not {"codex_host_capacity", "host_loop_activation", "before", "after"}.intersection(preview)
    plan = preview["agent_preference_plan"]
    assert len(calls) == 1
    assert plan["changed_fields"] == ["preferred_action_kinds"]
    assert plan["changes"] == {"preferred_action_kinds": {"before": ["docs"], "after": ["test"]}}
    assert "agent_profile" not in plan
    assert registry.read_bytes() == before
    args = ("--expected-preference-revision", plan["plan_revision"], "--execute")
    applied = _preferences(capsys, registry, patch, *args)
    assert len(calls) == 2
    assert applied["written"] and applied["global_sync"]["readback"]["verified"]
    expected = json.loads(before)["goals"][0]
    expected["coordination"]["agent_profiles"]["agent-a"]["preferred_action_kinds"] = ["test"]
    assert json.loads(registry.read_bytes())["goals"][0] == expected
    assert _preferences(capsys, registry, patch)["agent_preference_plan"]["action"] == "unchanged"
    clear = {"agent_id": "agent-a", "avoid_action_kinds": []}
    updated = _preferences(capsys, registry, clear)["agent_preference_plan"]
    _preferences(capsys, registry, clear, "--expected-preference-revision", updated["plan_revision"], "--execute")
    del expected["coordination"]["agent_profiles"]["agent-a"]["avoid_action_kinds"]
    assert json.loads(registry.read_bytes())["goals"][0] == expected


def test_new_preferences_reach_quota_only_inside_the_claim_bucket(tmp_path, capsys):
    from loopx.control_plane.agents.identity import build_quota_agent_identity
    from loopx.control_plane.todos.quota_selection import project_quota_planning

    registry = _registry(tmp_path)
    patch = {"agent_id": "agent-a", "preferred_action_kinds": ["check_*"]}

    def order():
        goal = json.loads(registry.read_bytes())["goals"][0]
        rows = [
            {"index": i, "todo_id": f"todo_{i}", "text": "[P1] Check output", "status": "open",
             "action_kind": action, "task_class": "advancement_task", "claimed_by": owner}
            for i, (owner, action) in enumerate([
                (None, "build"), (None, "check_result"), ("agent-a", "build"), ("agent-b", "check_result"),
            ], start=1)
        ]
        planning = project_quota_planning(
            {}, all_open_items=rows, source_open_count=len(rows),
            agent_identity=build_quota_agent_identity(goal, agent_id="agent-a"),
            filter_user_gate_blocks_agent=False, available_capabilities=None,
        )
        return [item["todo_id"] for item in planning["lanes"]["open_items"]]

    plan = _preferences(capsys, registry, patch)["agent_preference_plan"]
    assert plan["action"] == "create"
    assert order() == ["todo_3", "todo_1", "todo_2"]
    _preferences(capsys, registry, patch, "--expected-preference-revision", plan["plan_revision"], "--execute")
    assert order() == ["todo_3", "todo_2", "todo_1"]


def test_preference_plans_bind_to_source_and_serialize_competing_edits(tmp_path, capsys):
    registry = _registry(tmp_path)
    first = {"agent_id": "agent-a", "preferred_action_kinds": ["build"]}
    second = {"agent_id": "agent-a", "avoid_action_kinds": ["review"]}

    def args(request):
        plan = _preferences(capsys, registry, request)["agent_preference_plan"]
        return "--expected-preference-revision", plan["plan_revision"], "--execute"

    winner, stale = args(first), args(second)
    redirected = tmp_path / "redirected"
    _preferences(capsys, registry, first, *winner, runtime=redirected, ok=False)
    assert not (redirected / "registry.global.json").exists()
    other = _registry(tmp_path / "other")
    before = other.read_bytes()
    _preferences(capsys, other, first, *winner, ok=False)
    assert other.read_bytes() == before
    _preferences(capsys, registry, first, *winner)
    source = registry.read_bytes()
    mirror = tmp_path / "runtime" / "registry.global.json"
    shared = mirror.read_bytes()
    assert "preview again" in _preferences(capsys, mirror, second, *stale, ok=False)["error"]
    assert source == registry.read_bytes() and shared == mirror.read_bytes()
    _preferences(capsys, mirror, second, *args(second))
    for path in (registry, mirror):
        profile = json.loads(path.read_bytes())["goals"][0]["coordination"]["agent_profiles"]["agent-a"]
        assert profile["preferred_action_kinds"] == ["build"] and profile["avoid_action_kinds"] == ["review"]


def test_preference_apply_rechecks_exact_change_and_current_profile(tmp_path, capsys):
    registry = _registry(tmp_path)
    before = registry.read_bytes()
    patch = {"agent_id": "agent-a", "preferred_action_kinds": ["test"]}
    plan = _preferences(capsys, registry, patch)["agent_preference_plan"]
    args = ("--expected-preference-revision", plan["plan_revision"], "--execute")
    for request, options in [
        (patch, ("--execute",)), ({**patch, "agent_id": "agent-b"}, args),
        ({**patch, "preferred_action_kinds": ["build"]}, args),
        (patch, (*args, "--quota-compute", "5")),
        (patch, (*args, "--clear-agent-profile", "agent-b")),
    ]:
        assert _preferences(capsys, registry, request, *options, ok=False)["written"] is False
        assert registry.read_bytes() == before
    configure_goal(registry_path=registry, goal_id="selected", execute=True,
                   agent_profiles=[{"agent_id": "agent-a", "scope_summary": "concurrent edit"}])
    current = registry.read_bytes()
    refused = _preferences(capsys, registry, patch, *args, ok=False)
    assert "preview again" in refused["error"] and registry.read_bytes() == current


def test_preference_apply_preserves_partial_sync_receipt(tmp_path, capsys, monkeypatch):
    from loopx.control_plane.goals import configure_goal_service

    registry = _registry(tmp_path)
    patch = {"agent_id": "agent-a", "preferred_action_kinds": ["test"]}
    plan = _preferences(capsys, registry, patch)["agent_preference_plan"]
    sync = configure_goal_service.sync_project_registry_to_global

    def fail_after_source_commit(**kwargs):
        if kwargs["dry_run"]:
            return sync(**kwargs)
        return {"ok": False, "recommended_action": "repair sync"}

    monkeypatch.setattr(configure_goal_service, "sync_project_registry_to_global", fail_after_source_commit)
    args = ("--expected-preference-revision", plan["plan_revision"], "--execute")
    partial = _preferences(capsys, registry, patch, *args, ok=False)
    assert partial["written"] and partial["partial_write"]
    assert not partial["global_sync"]["readback"]["verified"]
    assert partial["recommended_action"] == "repair sync"
    assert "preview again" in _preferences(capsys, registry, patch, *args, ok=False)["error"]


@pytest.mark.parametrize("patch", [
    {"vision_requirement": "optional"}, {"profile_role": "author"}, {"agent_id": "unregistered"},
    {"default_task_classes": []}, {"preferred_action_kinds": None}, {"preferred_action_kinds": [42]},
    {"preferred_action_kinds": ["unsafe / pattern"]}, {"avoid_action_kinds": ["docs"]},
])
def test_preference_refuses_expansion_and_malformed_values(tmp_path, capsys, patch):
    registry = _registry(tmp_path)
    before = registry.read_bytes()
    _preferences(capsys, registry, {"agent_id": "agent-a", "preferred_action_kinds": ["docs"], **patch}, ok=False)
    assert registry.read_bytes() == before


@pytest.mark.parametrize("values", [[""], [","], [" , "], ["", ","]])
@pytest.mark.parametrize("execute", [False, True])
def test_empty_or_delimiter_only_values_are_rejected(tmp_path: Path, values: list[str], execute: bool) -> None:
    registry = _registry(tmp_path)
    before = registry.read_bytes()
    with pytest.raises(ValueError, match="delimiter-only values"):
        configure_goal(registry_path=registry, goal_id="selected", registered_agents=values, execute=execute)
    assert registry.read_bytes() == before


def test_valid_ids_and_explicit_clear_keep_working(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    configure_goal(registry_path=registry, goal_id="selected", registered_agents=["agent-a,,agent-c"], execute=True)
    assert _roster(registry) == ["agent-a", "agent-c"]
    configure_goal(registry_path=registry, goal_id="selected", clear_registered_agents=True, execute=True)
    assert _roster(registry) == []


def _domains(registry: Path) -> list[str]:
    return json.loads(registry.read_text())["goals"][0].get("spawn_policy", {}).get("allowed_domains", [])


@pytest.mark.parametrize("values", [[""], [","], [" , "]])
def test_empty_or_delimiter_only_allowed_domains_are_rejected(tmp_path: Path, values: list[str]) -> None:
    registry = _registry(tmp_path)
    configure_goal(registry_path=registry, goal_id="selected", allowed_domains=["docs"], execute=True)
    before = registry.read_bytes()
    with pytest.raises(ValueError, match="--allowed-domain contained only empty"):
        configure_goal(registry_path=registry, goal_id="selected", allowed_domains=values, execute=True)
    assert registry.read_bytes() == before and _domains(registry) == ["docs"]
    configure_goal(registry_path=registry, goal_id="selected", clear_allowed_domains=True, execute=True)
    assert _domains(registry) == []


def _write_scope(registry: Path) -> list[str]:
    return json.loads(registry.read_text())["goals"][0].get("coordination", {}).get("write_scope", [])


@pytest.mark.parametrize("values", [[""], [","], [" , "]])
@pytest.mark.parametrize("execute", [False, True])
def test_empty_or_delimiter_only_replacement_write_scopes_are_rejected(tmp_path: Path, values: list[str], execute: bool) -> None:
    registry = _registry(tmp_path)
    configure_goal(
        registry_path=registry, goal_id="selected",
        write_scope=["src/"], replace_write_scope=True, execute=True,
    )
    assert _write_scope(registry) == ["src/"]
    before = registry.read_bytes()
    with pytest.raises(ValueError, match="--write-scope contained only empty"):
        configure_goal(
            registry_path=registry, goal_id="selected",
            write_scope=values, replace_write_scope=True, execute=execute,
        )
    assert registry.read_bytes() == before
    assert _write_scope(registry) == ["src/"]


def test_explicit_clear_write_scope_keeps_working(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    configure_goal(
        registry_path=registry, goal_id="selected",
        write_scope=["src/"], replace_write_scope=True, execute=True,
    )
    assert _write_scope(registry) == ["src/"]
    configure_goal(registry_path=registry, goal_id="selected", clear_write_scope=True, execute=True)
    assert _write_scope(registry) == []


@pytest.mark.parametrize(
    ("kwarg", "expected_flag", "bad_values", "execute"),
    [
        ("clear_agent_profiles", "--clear-agent-profile", [","], True),
        ("clear_agent_work_modes", "--clear-agent-work-mode", [","], True),
        ("clear_todo_lifecycle_authority", "--clear-todo-lifecycle-authority", [","], True),
        ("clear_agent_profiles", "--clear-agent-profile", [""], True),
        ("clear_agent_profiles", "--clear-agent-profile", [" , "], True),
        ("clear_agent_profiles", "--clear-agent-profile", [","], False),
    ],
)
def test_delimiter_only_clear_agent_lists_are_rejected(
    tmp_path: Path, kwarg: str, expected_flag: str, bad_values: list[str], execute: bool
) -> None:
    registry = _registry(tmp_path)
    before = registry.read_bytes()
    with pytest.raises(
        ValueError, match=f"{expected_flag} contained only empty or delimiter-only values"
    ):
        configure_goal(
            registry_path=registry, goal_id="selected", execute=execute, **{kwarg: bad_values}
        )
    assert registry.read_bytes() == before


@pytest.mark.parametrize(
    ("bad_values", "execute"),
    [
        ([","], True),
        ([""], False),
        ([" , "], True),
    ],
)
def test_delimiter_only_append_write_scope_is_rejected(
    tmp_path: Path, bad_values: list[str], execute: bool
) -> None:
    registry = _registry(tmp_path)
    configure_goal(
        registry_path=registry, goal_id="selected",
        write_scope=["src/"], replace_write_scope=True, execute=True,
    )
    assert _write_scope(registry) == ["src/"]
    before = registry.read_bytes()
    with pytest.raises(ValueError, match="--write-scope contained only empty"):
        configure_goal(
            registry_path=registry, goal_id="selected",
            write_scope=bad_values, replace_write_scope=False, execute=execute,
        )
    assert registry.read_bytes() == before
    assert _write_scope(registry) == ["src/"]
