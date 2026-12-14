from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from loopx.cli import main
from loopx.cli_commands.turn_decision import (
    TurnQuotaDecisionError,
    build_fresh_envelope_for_managed_step,
)


def _write_empty_registry(tmp_path: Path) -> tuple[Path, Path]:
    project_root = tmp_path / "project"
    registry_path = project_root / ".loopx" / "registry.json"
    runtime_root = project_root / ".loopx" / "runtime"
    registry_path.parent.mkdir(parents=True, exist_ok=True)
    runtime_root.mkdir(parents=True, exist_ok=True)
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": "loopx_registry_v0",
                "common_runtime_root": str(runtime_root),
                "goals": [],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return registry_path, runtime_root


def test_turn_quota_decision_error_extracts_public_safe_fields_and_fallbacks() -> None:
    err = TurnQuotaDecisionError(
        {
            "ok": False,
            "status": "goal_not_found",
            "state": "unknown",
            "reason": "goal is not present in the registered quota plan",
            "recommended_action": "run `loopx registry`",
        }
    )
    assert err.code == "goal_not_found"
    assert str(err) == "goal is not present in the registered quota plan"
    assert err.payload == {
        "status": "goal_not_found",
        "state": "unknown",
        "recommended_action": "run `loopx registry`",
    }

    explicit_code = TurnQuotaDecisionError(
        {
            "ok": False,
            "error_code": "QUOTA_VALIDATION_FAILED",
            "status": "quota_validation_failed",
            "error": "bad quota request",
            "state": "   ",
            "recommended_action": None,
        }
    )
    assert explicit_code.code == "QUOTA_VALIDATION_FAILED"
    assert str(explicit_code) == "bad quota request"
    assert explicit_code.payload == {"status": "quota_validation_failed"}

    minimal = TurnQuotaDecisionError({"ok": False})
    assert minimal.code == "quota_decision_failed"
    assert str(minimal) == "quota decision failed (quota_decision_failed)"
    assert minimal.payload == {}


def test_turn_plan_surfaces_goal_not_found_instead_of_missing_interaction_contract(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    registry_path, runtime_root = _write_empty_registry(tmp_path)
    rc = main(
        [
            "--registry",
            str(registry_path),
            "--runtime-root",
            str(runtime_root),
            "--format",
            "json",
            "turn",
            "plan",
            "--goal-id",
            "nonexistent-goal-xyz",
            "--agent-id",
            "codex",
        ]
    )
    assert rc == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["schema_version"] == "loopx_turn_plan_v0"
    assert payload["mode"] == "plan"
    assert payload["error_code"] == "goal_not_found"
    assert payload["status"] == "goal_not_found"
    assert payload["state"] == "unknown"
    assert "goal is not present in the registered quota plan" in payload["error"]
    assert "interaction_contract must be an object" not in payload["error"]
    assert payload.get("recommended_action")
    assert payload["effects"] == {
        "host_invoked": False,
        "state_written": False,
        "scheduler_acknowledged": False,
        "quota_spent": False,
    }


def test_turn_run_once_preview_surfaces_goal_not_found_instead_of_missing_interaction_contract(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    registry_path, runtime_root = _write_empty_registry(tmp_path)
    project_root = tmp_path / "project"
    rc = main(
        [
            "--registry",
            str(registry_path),
            "--runtime-root",
            str(runtime_root),
            "--format",
            "json",
            "turn",
            "run-once",
            "--goal-id",
            "nonexistent-goal-xyz",
            "--agent-id",
            "codex",
            "--project",
            str(project_root),
        ]
    )
    assert rc == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["mode"] == "run_once"
    assert payload["error_code"] == "goal_not_found"
    assert payload["status"] == "goal_not_found"
    assert "goal is not present in the registered quota plan" in payload["error"]
    assert "interaction_contract must be an object" not in payload["error"]
    assert payload["effects"] == {
        "host_invoked": False,
        "state_written": False,
        "scheduler_acknowledged": False,
        "quota_spent": False,
    }


def test_managed_step_fresh_envelope_raises_turn_quota_decision_error_for_missing_goal(
    tmp_path: Path,
) -> None:
    registry_path, runtime_root = _write_empty_registry(tmp_path)
    args = argparse.Namespace(
        goal_id="nonexistent-goal-xyz",
        agent_id="codex",
        limit=10,
        available_capabilities=[],
        host="generic-cli",
        execution_mode="isolated_headless",
        scheduler_owner="outer_controller",
        turn_command="managed-step",
    )
    with pytest.raises(TurnQuotaDecisionError) as exc_info:
        build_fresh_envelope_for_managed_step(
            args,
            registry_path=registry_path,
            runtime_root=runtime_root,
            runtime_root_arg=str(runtime_root),
        )
    assert exc_info.value.code == "goal_not_found"
    assert "goal is not present in the registered quota plan" in str(exc_info.value)


def test_turn_plan_preserves_normal_planning_for_healthy_registered_goal(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project_root = tmp_path / "project"
    project_root.mkdir(parents=True, exist_ok=True)
    registry_path = project_root / ".loopx" / "registry.json"
    runtime_root = project_root / ".loopx" / "runtime"
    goal_id = "goal-turn-healthy"

    assert (
        main(
            [
                "--registry",
                str(registry_path),
                "--runtime-root",
                str(runtime_root),
                "--format",
                "json",
                "bootstrap",
                "--project",
                str(project_root),
                "--goal-id",
                goal_id,
                "--objective",
                "Verify normal turn planning parity.",
            ]
        )
        == 0
    )
    capsys.readouterr()

    assert (
        main(
            [
                "--registry",
                str(registry_path),
                "--runtime-root",
                str(runtime_root),
                "--format",
                "json",
                "configure-goal",
                "--goal-id",
                goal_id,
                "--registered-agent",
                "codex-a",
                "--execute",
            ]
        )
        == 0
    )
    capsys.readouterr()

    assert (
        main(
            [
                "--registry",
                str(registry_path),
                "--runtime-root",
                str(runtime_root),
                "--format",
                "json",
                "todo",
                "add",
                "--goal-id",
                goal_id,
                "--role",
                "agent",
                "--priority",
                "P1",
                "--text",
                "Verify normal turn planning parity.",
            ]
        )
        == 0
    )
    todo_id = json.loads(capsys.readouterr().out)["todo_id"]

    rc_select = main(
        [
            "--registry",
            str(registry_path),
            "--runtime-root",
            str(runtime_root),
            "--format",
            "json",
            "turn",
            "plan",
            "--goal-id",
            goal_id,
            "--agent-id",
            "codex-a",
        ]
    )
    assert rc_select == 1
    select_payload = json.loads(capsys.readouterr().out)
    assert select_payload["error_code"] == "action_selection_required"

    rc = main(
        [
            "--registry",
            str(registry_path),
            "--runtime-root",
            str(runtime_root),
            "--format",
            "json",
            "turn",
            "plan",
            "--goal-id",
            goal_id,
            "--agent-id",
            "codex-a",
            "--todo-id",
            todo_id,
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["schema_version"] == "loopx_turn_plan_v1"
    assert payload["work_contract"]["goal_id"] == goal_id


def test_turn_plan_does_not_intercept_non_ok_decision_with_interaction_contract(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project_root = tmp_path / "project"
    project_root.mkdir(parents=True, exist_ok=True)
    registry_path = project_root / ".loopx" / "registry.json"
    runtime_root = project_root / ".loopx" / "runtime"
    goal_id = "goal-turn-blocked-health"

    assert (
        main(
            [
                "--registry",
                str(registry_path),
                "--runtime-root",
                str(runtime_root),
                "--format",
                "json",
                "bootstrap",
                "--project",
                str(project_root),
                "--goal-id",
                goal_id,
                "--objective",
                "Verify blocked_health contract parity.",
            ]
        )
        == 0
    )
    capsys.readouterr()

    assert (
        main(
            [
                "--registry",
                str(registry_path),
                "--runtime-root",
                str(runtime_root),
                "--format",
                "json",
                "configure-goal",
                "--goal-id",
                goal_id,
                "--registered-agent",
                "codex-a",
                "--execute",
            ]
        )
        == 0
    )
    capsys.readouterr()

    # Remove the active state file so status health fails while Quota still emits an interaction_contract.
    state_file = project_root / ".loopx" / "goals" / goal_id / "ACTIVE_GOAL_STATE.md"
    state_file.unlink()

    rc = main(
        [
            "--registry",
            str(registry_path),
            "--runtime-root",
            str(runtime_root),
            "--format",
            "json",
            "turn",
            "plan",
            "--goal-id",
            goal_id,
            "--agent-id",
            "codex-a",
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema_version"] == "loopx_turn_plan_v1"
    assert payload.get("error_code") != "goal_not_found"
    assert "interaction_contract must be an object" not in str(payload.get("error") or "")
    assert rc in {0, 1}
