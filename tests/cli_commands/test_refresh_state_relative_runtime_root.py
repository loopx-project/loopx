from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from loopx.cli_commands import (
    post_writeback,
    project_lifecycle_refresh_state,
    project_lifecycle_sinks,
    refresh_settlement,
)
from loopx.control_plane.capability_hooks import PostWritebackHookRegistration
from loopx.control_plane.work_items.semantic_replan_writeback import (
    ReplanWritebackRejected,
)
from loopx.extensions.runtime import default_extension_state_file
from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime
from tests.control_plane.test_quota_settlement_cli import (
    AGENT_ID,
    GOAL_ID,
    TODO_ID,
    TURN_ID,
    _configure_read_only_todo,
    _initialize_fixture_authority,
    _write_fixture,
)


def _write_relative_runtime_registry(
    project: Path,
    *,
    relative_runtime_root: str = "runtime-state",
    nested_loopx_dir: bool = True,
) -> tuple[Path, Path]:
    registry_path = (
        project / ".loopx" / "registry.json"
        if nested_loopx_dir
        else project / "registry.json"
    )
    registry_path.parent.mkdir(parents=True, exist_ok=True)
    registry_path.write_text(
        json.dumps(
            {
                "common_runtime_root": relative_runtime_root,
                "goals": [
                    {
                        "id": GOAL_ID,
                        "repo": str(project),
                        "state_file": f".loopx/goals/{GOAL_ID}/ACTIVE_GOAL_STATE.md",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return registry_path, project / relative_runtime_root


def _run_loopx_cli(
    *argv: str,
    cwd: Path,
) -> tuple[int, dict[str, Any]]:
    completed = subprocess.run(
        [sys.executable, "-m", "loopx.cli", "--format", "json", *argv],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )
    raw = (completed.stdout or "").strip()
    assert raw, f"expected JSON stdout, rc={completed.returncode}, stderr={completed.stderr}"
    return completed.returncode, json.loads(raw)


def test_refresh_state_cli_anchors_relative_common_runtime_root_for_settlement_and_settle_turn(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_fixture(tmp_path / "proj")
    _configure_read_only_todo(project)
    _initialize_fixture_authority(project, runtime, provider="sqlite")

    # Convert common_runtime_root to a project-relative path while keeping the
    # initialized SQLite authority and run history under <project>/runtime.
    relative_root = os.path.relpath(runtime, project)
    assert not Path(relative_root).is_absolute()
    reg_data = json.loads(registry.read_text(encoding="utf-8"))
    reg_data["common_runtime_root"] = relative_root
    registry.write_text(json.dumps(reg_data), encoding="utf-8")

    caller_cwd = tmp_path / "external-cwd"
    caller_cwd.mkdir()

    rc, guard = _run_loopx_cli(
        "--registry",
        str(registry),
        "quota",
        "should-run",
        "--context-delivery",
        "off",
        "--runtime-profile",
        "generic_cli",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--todo-id",
        TODO_ID,
        "--turn-instance-id",
        TURN_ID,
        cwd=caller_cwd,
    )
    assert rc == 0, guard
    assert guard["should_run"] is True

    rc, refreshed = _run_loopx_cli(
        "--registry",
        str(registry),
        "refresh-state",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--todo-id",
        TODO_ID,
        "--turn-instance-id",
        TURN_ID,
        "--classification",
        "relative_runtime_root_verified",
        "--delivery-batch-scale",
        "single_surface",
        "--delivery-outcome",
        "outcome_progress",
        "--progress-result-class",
        "advanced",
        "--progress-evidence-id",
        "evidence:relative-runtime-root",
        "--delivery-boundary",
        "in_flight_continuation",
        "--settle-turn",
        "--settlement-receipt",
        "--no-global-sync",
        "--suppress-external-sinks",
        cwd=caller_cwd,
    )
    assert rc == 0, refreshed
    assert refreshed["ok"] is True, refreshed
    assert refreshed["settlement_progress"]["state"] == "settled"
    assert not (caller_cwd / relative_root).exists()


def test_refresh_state_replan_context_recovery_anchors_relative_runtime_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if os.name != "posix":
        pytest.skip("capture_context_recovery is posix-only")

    project = tmp_path / "proj"
    registry_path, expected_runtime = _write_relative_runtime_registry(project)
    caller_cwd = tmp_path / "other-cwd"
    caller_cwd.mkdir()
    monkeypatch.chdir(caller_cwd)

    rejection = ReplanWritebackRejected(
        "replan delta required",
        obligation={"triggers": []},
        semantic_delta={},
    )
    captured_roots: list[Path] = []

    monkeypatch.setattr(
        project_lifecycle_refresh_state,
        "refresh_state_run",
        lambda **kwargs: (_ for _ in ()).throw(rejection),
    )
    monkeypatch.setattr(
        project_lifecycle_refresh_state,
        "attach_refresh_settlement_recovery",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        project_lifecycle_refresh_state,
        "project_replan_writeback_rejection",
        lambda *args, **kwargs: {
            "host_action": "read_current_replan_context",
            "next_cli_actions": [],
            "context_recovery": {
                "received_context_id": "ctx-old",
                "replan_context": {"context_id": "ctx-new"},
                "instruction": "re-read context",
            },
        },
    )

    import loopx.cli_commands.context_machine as context_machine

    def fake_capture(recovery: dict[str, Any], *, runtime_root: Path) -> dict[str, Any]:
        captured_roots.append(runtime_root)
        return {"reference_file": str(runtime_root / "ref.json")}

    monkeypatch.setattr(context_machine, "capture_context_recovery", fake_capture)

    args = argparse.Namespace(
        command="refresh-state",
        registry=str(registry_path),
        runtime_root=None,
        goal_id=GOAL_ID,
        goal_instance_id=None,
        agent_id=AGENT_ID,
        agent_lane=None,
        todo_id=TODO_ID,
        turn_instance_id=TURN_ID,
        replan_obligation_id=None,
        completion_todo_id=None,
        completion_turn_key=None,
        project=None,
        state_file=None,
        classification="state_refreshed",
        recommended_action=None,
        next_action=None,
        next_action_basis=None,
        delivery_batch_scale=None,
        delivery_outcome=None,
        delivery_boundary=None,
        delivery_workspace_path=None,
        progress_scope=None,
        autonomous_replan_recorded=False,
        repair_delta_kinds=None,
        agent_vision_json=None,
        agent_vision_patch_json=None,
        vision_unchanged_reason=None,
        checkpoint_read_context=None,
        progress_observation_json=None,
        progress_result_class=None,
        progress_evidence_id=None,
        progress_blocker_code=None,
        progress_blocker_summary=None,
        progress_next_step=None,
        explore_result_json=None,
        reward_memory_reflection_json=None,
        usage_measurement_json=None,
        usage_codex_session=None,
        goal_outcome_update_json=None,
        available_capabilities=None,
        dry_run=False,
        no_global_sync=True,
        suppress_external_sinks=True,
        resume_external_sinks=None,
        archive_unsettled_turn=False,
        execution_loss_closeout=False,
        task_lease_idempotency_key=None,
        task_lease_expected_version=None,
        settle_turn=False,
        settlement_receipt=False,
        format="json",
        subcommand_format=None,
    )

    rc = project_lifecycle_refresh_state.handle_refresh_state_command(
        args,
        registry_path=registry_path,
        print_payload=lambda *a, **k: None,
        output_format=lambda _a: "json",
        append_cli_rollout_event=lambda payload, **k: payload,
    )
    assert rc == 1
    assert captured_roots == [expected_runtime]


def test_refresh_state_reward_memory_staging_anchors_relative_runtime_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path / "proj"
    registry_path, expected_runtime = _write_relative_runtime_registry(project)
    caller_cwd = tmp_path / "other-cwd"
    caller_cwd.mkdir()
    monkeypatch.chdir(caller_cwd)

    staged_roots: list[Path] = []
    reflection_path = tmp_path / "reflection.json"
    reflection_path.write_text(json.dumps({"summary": "ok"}), encoding="utf-8")

    monkeypatch.setattr(
        project_lifecycle_refresh_state,
        "refresh_state_run",
        lambda **kwargs: {
            "ok": True,
            "appended": True,
            "dry_run": False,
            "goal_id": GOAL_ID,
            "project": str(project),
            "runtime_root": str(expected_runtime),
            "classification": "validated_progress",
            "generated_at": "2026-12-14T10:00:00Z",
        },
    )
    monkeypatch.setattr(
        project_lifecycle_refresh_state,
        "stage_reward_memory_outcome_candidate",
        lambda payload, **kwargs: staged_roots.append(kwargs["runtime_root"]),
    )
    monkeypatch.setattr(
        project_lifecycle_refresh_state,
        "read_heartbeat_settlement",
        lambda *args, **kwargs: SimpleNamespace(
            identity=SimpleNamespace(value=None),
            delivery=SimpleNamespace(failure=None),
            spend=SimpleNamespace(failure=None),
            heartbeat_receipt=None,
            progress={
                "schema_version": "quota_settlement_progress_v0",
                "state": "settled",
                "next_step": None,
                "quota_spend_source": "heartbeat",
            },
        ),
    )
    monkeypatch.setattr(
        project_lifecycle_refresh_state,
        "attach_settlement_progress",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        project_lifecycle_refresh_state,
        "settlement_result_payload",
        lambda _result: {"status": "settled"},
    )
    monkeypatch.setattr(
        project_lifecycle_refresh_state,
        "attach_settled_replan_scheduler_handoff",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        project_lifecycle_refresh_state,
        "sync_explore_graph_after_material_refresh",
        lambda **kwargs: {"enabled": False},
    )
    monkeypatch.setattr(
        project_lifecycle_sinks,
        "sync_human_gate_after_refresh",
        lambda **kwargs: {"enabled": False},
    )
    monkeypatch.setattr(
        project_lifecycle_sinks,
        "sync_blocked_notice_after_refresh",
        lambda **kwargs: {"enabled": False},
    )
    monkeypatch.setattr(
        project_lifecycle_refresh_state,
        "attach_refresh_settlement_recovery",
        lambda *args, **kwargs: None,
    )

    args = argparse.Namespace(
        command="refresh-state",
        registry=str(registry_path),
        runtime_root=None,
        goal_id=GOAL_ID,
        goal_instance_id=None,
        agent_id=AGENT_ID,
        agent_lane=None,
        todo_id=TODO_ID,
        turn_instance_id=TURN_ID,
        replan_obligation_id=None,
        completion_todo_id=None,
        completion_turn_key=None,
        project=str(project),
        state_file=None,
        classification="validated_progress",
        recommended_action=None,
        next_action=None,
        next_action_basis=None,
        delivery_batch_scale=None,
        delivery_outcome=None,
        delivery_boundary=None,
        delivery_workspace_path=str(project),
        progress_scope=None,
        autonomous_replan_recorded=False,
        repair_delta_kinds=None,
        agent_vision_json=None,
        agent_vision_patch_json=None,
        vision_unchanged_reason=None,
        checkpoint_read_context=None,
        progress_observation_json=None,
        progress_result_class=None,
        progress_evidence_id=None,
        progress_blocker_code=None,
        progress_blocker_summary=None,
        progress_next_step=None,
        explore_result_json=None,
        reward_memory_reflection_json=str(reflection_path),
        usage_measurement_json=None,
        usage_codex_session=None,
        goal_outcome_update_json=None,
        available_capabilities=None,
        dry_run=False,
        no_global_sync=True,
        suppress_external_sinks=True,
        resume_external_sinks=None,
        archive_unsettled_turn=False,
        execution_loss_closeout=False,
        task_lease_idempotency_key=None,
        task_lease_expected_version=None,
        settle_turn=False,
        settlement_receipt=False,
        format="json",
        subcommand_format=None,
    )

    rc = project_lifecycle_refresh_state.handle_refresh_state_command(
        args,
        registry_path=registry_path,
        print_payload=lambda *a, **k: None,
        output_format=lambda _a: "json",
        append_cli_rollout_event=lambda payload, **k: payload,
    )
    assert rc == 0
    assert staged_roots == [expected_runtime]


@pytest.mark.parametrize("nested_loopx_dir", [True, False])
def test_settle_requested_refresh_anchors_relative_runtime_root_and_honors_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    nested_loopx_dir: bool,
) -> None:
    project = tmp_path / "proj"
    registry_path, expected_runtime = _write_relative_runtime_registry(
        project, nested_loopx_dir=nested_loopx_dir
    )
    caller_cwd = tmp_path / "other-cwd"
    caller_cwd.mkdir()
    monkeypatch.chdir(caller_cwd)

    observed_roots: list[Path] = []
    monkeypatch.setattr(
        refresh_settlement,
        "settle_refreshed_turn",
        lambda payload, **kwargs: observed_roots.append(kwargs["runtime_root"]),
    )

    args = argparse.Namespace(
        settle_turn=True,
        settlement_receipt=False,
        runtime_root=None,
        goal_id=GOAL_ID,
        agent_id=AGENT_ID,
        todo_id=TODO_ID,
        replan_obligation_id=None,
        turn_instance_id=TURN_ID,
        delivery_workspace_path=None,
    )
    refresh_settlement.settle_requested_refresh(
        {"ok": True, "dry_run": False},
        args,
        registry_path,
        None,
    )
    assert observed_roots == [expected_runtime]

    explicit_override = tmp_path / "explicit-runtime"
    args.runtime_root = str(explicit_override)
    refresh_settlement.settle_requested_refresh(
        {"ok": True, "dry_run": False},
        args,
        registry_path,
        None,
    )
    assert observed_roots[-1] == explicit_override


def test_post_writeback_hooks_anchor_relative_runtime_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path / "proj"
    registry_path, expected_runtime = _write_relative_runtime_registry(project)
    caller_cwd = tmp_path / "other-cwd"
    caller_cwd.mkdir()
    monkeypatch.chdir(caller_cwd)

    projection_roots: list[Path] = []
    dispatch_roots: list[Path] = []

    def fake_projection_builder(**kwargs: Any) -> dict[str, object]:
        projection_roots.append(kwargs["runtime_root"])
        return {"ok": True}

    def fake_dispatch(_hooks: Any, **kwargs: Any) -> dict[str, Any]:
        dispatch_roots.append(kwargs["runtime_root"])
        return {
            "schema_version": "loopx_post_writeback_hook_dispatch_v0",
            "invoked_count": 0,
            "results": [],
            "intents": [],
            "failures": [],
        }

    monkeypatch.setattr(post_writeback, "dispatch_post_writeback_hooks", fake_dispatch)

    hook = PostWritebackHookRegistration(
        hook_id="test.hook",
        capability_id="test.capability",
        event_kinds=("refresh_state",),
        intent_kinds=(),
        requested_read_scope=(),
        producer=lambda _inp: {},
    )
    result = post_writeback.dispatch_committed_cli_post_writeback_hooks(
        payload={"ok": True},
        registry_path=registry_path,
        runtime_root_arg=None,
        goal_id=GOAL_ID,
        event_kind="refresh_state",
        identity={"agent_id": AGENT_ID},
        state_version="v1",
        committed_at="2026-12-14T10:00:00Z",
        hooks=(hook,),
        projection_builder=fake_projection_builder,
    )
    assert result["failures"] == []
    assert projection_roots == [expected_runtime]
    assert dispatch_roots == [expected_runtime]
    assert not (caller_cwd / "runtime-state").exists()


def test_lark_explore_graph_syncer_anchors_relative_runtime_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path / "proj"
    registry_path, expected_runtime = _write_relative_runtime_registry(project)
    caller_cwd = tmp_path / "other-cwd"
    caller_cwd.mkdir()
    monkeypatch.chdir(caller_cwd)

    implementation = SimpleNamespace(
        sync_issue_fix_explore_on_material_change=lambda **kwargs: {
            "ok": True,
            "status": "synced" if kwargs.get("execute") else "would_sync",
            "projection": {},
        }
    )
    provider = SimpleNamespace(
        LARK_EXTENSION_ID="loopx-lark",
        LARK_PROJECTION_SINK_PERMISSION="lark.projection_sink.use",
    )
    monkeypatch.setattr(
        project_lifecycle_sinks,
        "import_module",
        lambda name: implementation if "explore_results" in name else provider,
    )

    state_files: list[Path] = []

    def fake_activate(*args: Any, **kwargs: Any) -> dict[str, Any]:
        state_files.append(kwargs["state_file"])
        return {"status": "active"}

    monkeypatch.setattr(
        project_lifecycle_sinks,
        "resolve_extension_activation",
        fake_activate,
    )

    sync = project_lifecycle_sinks.lark_explore_graph_syncer(
        None,
        registry_path=registry_path,
    )
    result = sync(execute=True)
    assert result["status"] == "synced"
    assert state_files == [default_extension_state_file(expected_runtime)]

    explicit_override = tmp_path / "explicit-runtime"
    sync_override = project_lifecycle_sinks.lark_explore_graph_syncer(
        str(explicit_override),
        registry_path=registry_path,
    )
    sync_override(execute=True)
    assert state_files[-1] == default_extension_state_file(explicit_override)
