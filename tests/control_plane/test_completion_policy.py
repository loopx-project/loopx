from __future__ import annotations

import json
from pathlib import Path

import pytest

from loopx.control_plane.coordination.goal_storage_initialization import (
    initialize_goal_storage_target,
)
from loopx.control_plane.todos.provider_terminal_lifecycle import (
    require_completion_successor_todo_ids,
)
from loopx.control_plane.testing.canary_harness import (
    run_json_cli,
    run_json_cli_result,
    write_fixture_registry,
)


GOAL_ID = "completion-policy-fixture"
AGENT_ID = "codex-quality-qualification"


def test_completion_policy_and_transaction_python_twins_are_retired() -> None:
    todos_dir = Path(__file__).resolve().parents[2] / "loopx" / "control_plane" / "todos"
    for stem in ("completion_policy", "completion_transaction"):
        assert not (todos_dir / f"{stem}.py").exists()
        assert (todos_dir / f"{stem}.ts").is_file()


def test_require_completion_successor_todo_ids_validates_tokens() -> None:
    assert require_completion_successor_todo_ids(None) == []
    assert require_completion_successor_todo_ids([]) == []
    assert require_completion_successor_todo_ids(["todo_alpha1", "todo_beta-2"]) == [
        "todo_alpha1",
        "todo_beta-2",
    ]
    with pytest.raises(ValueError, match="successor_todo_ids must contain public"):
        require_completion_successor_todo_ids(["not-a-todo-id"])


def test_completion_rejects_unknown_runtime_model_before_write(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    runtime = tmp_path / "runtime"
    state_file = project / ".codex" / "goals" / GOAL_ID / "ACTIVE_GOAL_STATE.md"
    registry_path = project / ".loopx" / "registry.json"
    state_file.parent.mkdir(parents=True)
    state_file.write_text(
        "---\nstatus: active\n---\n\n# Active Goal State\n\n## Agent Todo\n",
        encoding="utf-8",
    )
    write_fixture_registry(
        project=project,
        runtime_root=runtime,
        registry_path=registry_path,
        goal_id=GOAL_ID,
        domain="loopx-platform",
        adapter_kind="harness_self_improvement",
        registered_agents=[AGENT_ID, "codex-main-control"],
        quota_allowed_slots=None,
        extra_goal_fields={
            "creation_operation_id": f"goal-create:{GOAL_ID}",
            "coordination": {
                "registered_agents": [AGENT_ID, "codex-main-control"],
                "agent_model": "peer_v1",
                "storage_target": {
                    "schema_version": "loopx_new_goal_storage_target_v1",
                    "provider": "file",
                    "handoff_mode": "soft_claim",
                },
            },
        },
    )
    registry = json.loads(registry_path.read_text(encoding="utf-8"))
    initialized = initialize_goal_storage_target(
        runtime,
        registry["goals"][0],
        registry_path=registry_path,
    )
    assert initialized is not None
    assert initialized["authority_initialized"] is True
    source = run_json_cli(
        "todo",
        "add",
        "--goal-id",
        GOAL_ID,
        "--role",
        "agent",
        "--text",
        "Validate the completion boundary.",
        "--claimed-by",
        AGENT_ID,
        registry_path=registry_path,
    )
    registry["goals"][0]["coordination"]["agent_model"] = "hierarchy_v2"
    registry_path.write_text(json.dumps(registry), encoding="utf-8")
    before = state_file.read_text(encoding="utf-8")

    returncode, result = run_json_cli_result(
        "todo",
        "complete",
        "--goal-id",
        GOAL_ID,
        "--todo-id",
        source["todo_id"],
        "--claimed-by",
        AGENT_ID,
        "--agent-id",
        AGENT_ID,
        "--evidence",
        "must remain atomic",
        "--no-follow-up",
        registry_path=registry_path,
    )

    assert returncode == 1
    assert "coordination.agent_model must be peer_v1" in result["error"]
    assert state_file.read_text(encoding="utf-8") == before


def test_initialize_goal_storage_target_shares_single_effect_runtime_request_scope(
    tmp_path: Path, monkeypatch
) -> None:
    import loopx.control_plane.coordination.authority_source_capture as source_capture
    import loopx.control_plane.coordination.new_goal_storage_transport as transport
    import loopx.control_plane.effect_runtime as effect_runtime

    project = tmp_path / "project"
    runtime = tmp_path / "runtime"
    project.mkdir()
    state_file = project / "ACTIVE_GOAL_STATE.md"
    state_file.write_text("# Active Goal State\n\n## Agent Todo\n", encoding="utf-8")
    registry_path = project / ".loopx" / "registry.json"
    registry_path.parent.mkdir()
    goal = {
        "id": "fixture-goal",
        "repo": str(project),
        "state_file": state_file.name,
        "coordination": {
            "registered_agents": ["agent-a"],
            "storage_target": {
                "schema_version": "loopx_new_goal_storage_target_v1",
                "provider": "file",
                "handoff_mode": "soft_claim",
            },
        },
    }
    registry_path.write_text(json.dumps({"common_runtime_root": str(runtime), "goals": [goal]}), encoding="utf-8")

    observed_scopes = []

    def spy_result(method, request):
        observed_scopes.append((method, "projection" in request, effect_runtime._REQUEST_RUNTIME_REVISION.get()))
        if "projection" not in request:
            return {"source_capture_required": True}
        return {"authority_initialized": True}

    def spy_snapshot(**_kwargs):
        observed_scopes.append(("build_runtime_shadow_source_snapshot", None, effect_runtime._REQUEST_RUNTIME_REVISION.get()))
        return {"todos": []}, {"source": "snapshot"}

    monkeypatch.setattr(transport, "effect_runtime_result", spy_result)
    monkeypatch.setattr(source_capture, "build_runtime_shadow_source_snapshot", spy_snapshot)

    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    result = transport.initialize_goal_storage_target(runtime, goal, registry_path=registry_path)
    assert result == {"authority_initialized": True}
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    assert [(step, has_proj) for step, has_proj, _ in observed_scopes] == [
        (transport.NEW_GOAL_STORAGE_METHOD, False),
        ("build_runtime_shadow_source_snapshot", None),
        (transport.NEW_GOAL_STORAGE_METHOD, True),
    ]
    scopes = [scope for _, _, scope in observed_scopes]
    assert all(scope is not None for scope in scopes)
    assert len({id(scope) for scope in scopes}) == 1
