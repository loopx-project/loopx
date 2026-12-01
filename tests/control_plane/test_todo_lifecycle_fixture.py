from __future__ import annotations

from pathlib import Path

from examples.control_plane.todo_lifecycle_fixtures import (
    GOAL_ID,
    run_cli,
    write_fixture,
)


def test_fixture_cli_runner_restores_cwd_and_returns_json(tmp_path: Path) -> None:
    registry_path, _ = write_fixture(tmp_path)
    original_cwd = Path.cwd()

    payload = run_cli(
        registry_path,
        "todo",
        "add",
        "--goal-id",
        GOAL_ID,
        "--role",
        "agent",
        "--text",
        "Exercise the fixture CLI runner.",
        "--task-class",
        "advancement_task",
    )

    assert payload["ok"] is True
    assert Path.cwd() == original_cwd


def test_build_goal_action_catalog_pins_request_runtime_revision(
    tmp_path: Path, monkeypatch
) -> None:
    from types import SimpleNamespace

    from loopx.control_plane import effect_runtime
    from loopx.control_plane.goals import operator_actions

    registry_path, _ = write_fixture(tmp_path)
    revisions: list[object] = []

    def _spy(method: str, params: dict, **kwargs):
        revisions.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        return {
            "ok": True,
            "schema_version": operator_actions.GOAL_ACTION_CATALOG_SCHEMA_VERSION,
            "goal_id": GOAL_ID,
            "activation_state": "active",
            "actions": [],
        }

    monkeypatch.setattr(
        operator_actions,
        "_source_and_target",
        lambda **kwargs: SimpleNamespace(
            source_registry=registry_path,
            source_status=operator_actions.GoalActivationSourceStatus.AVAILABLE,
            sync_runtime_root=str(tmp_path),
            mode=operator_actions.GoalActivationAuthorityRouteMode.REQUESTED_TO_GLOBAL,
        ),
    )
    monkeypatch.setattr(operator_actions, "effect_runtime_result", _spy)
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    catalog = operator_actions.build_goal_action_catalog(
        registry_path=registry_path, goal_id=GOAL_ID
    )
    assert catalog["ok"] is True
    assert len(revisions) == 1 and revisions[0] is not None
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
