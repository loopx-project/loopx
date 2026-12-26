from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

from loopx.bootstrap import bootstrap_project
from loopx.cli import main as loopx_cli_main
from loopx.cli_commands.turn_todo_writeback import write_turn_stop_resume_when
from loopx.control_plane.quota.settlement import SettlementIdentity
from loopx.control_plane.todos.list_readback import list_goal_todos
from loopx.control_plane.todos.mutation_api import add_goal_todo, update_goal_todo
from loopx.control_plane.turn_driver.codex_cli import codex_cli_result_schema, normalize_codex_result
from loopx.control_plane.turn_driver.executor import (
    run_loopx_turn_once,
    validate_loopx_turn_host_result,
)
from loopx.control_plane.turn_driver.host_candidate import build_result
from loopx.control_plane.turn_driver.transaction import (
    LOOPX_TURN_RESULT_SCHEMA_VERSION,
    build_loopx_turn_transaction_plan,
)


def _sample_plan(*, todo_id: str = "todo_111111111111") -> dict[str, object]:
    tx = build_loopx_turn_transaction_plan(
        planned=True,
        lineage={"goal_id": "demo-goal", "agent_id": "worker-a", "todo_id": todo_id},
        host="generic-cli",
        execution_mode="isolated-headless",
        session_action="resume",
        turn_instance_id="stop-resume-when-test-1",
    )
    return {
        "ok": True,
        "schema_version": "loopx_turn_plan_v0",
        "route": {
            "kind": "normal_run",
            "would_invoke_host": True,
            "selected_todo": {"todo_id": todo_id, "claimed_by": "worker-a"},
        },
        "host": {
            "kind": "generic-cli",
            "execution_mode": "isolated-headless",
            "session_action": "resume",
        },
        "session": {"action": "resume", "binding_status": "compatible"},
        "turn_envelope": {
            "schema_version": "loopx_turn_envelope_v0",
            "goal_id": "demo-goal",
            "agent_id": "worker-a",
            "action": {
                "selected_todo": {"todo_id": todo_id, "claimed_by": "worker-a"},
            },
        },
        "transaction": tx,
    }


def _stop_candidate(
    turn_key: str,
    *,
    result_kind: str = "wait",
    resume_when: object = "pr_merged:owner/repo#42",
) -> dict[str, object]:
    payload: dict[str, object] = {
        "schema_version": LOOPX_TURN_RESULT_SCHEMA_VERSION,
        "turn_key": turn_key,
        "result_kind": result_kind,
        "completed_phases": ["host_execute", "typed_result"],
        "summary": "Waiting for external PR merge.",
        "next_action": "Resume after owner/repo#42 merges.",
    }
    if resume_when is not None:
        payload["resume_when"] = resume_when
    return payload


@pytest.mark.parametrize(
    ("result_kind", "raw_resume", "expected_resume"),
    [
        ("wait", "pr_merged:owner/repo#42", "pr_merged:owner/repo#42"),
        ("user_action_required", "resume_at:2099-01-01T00:00:00Z", "resume_at:2099-01-01T00:00:00Z"),
        ("wait", "todo_done:todo_222222222222", "todo_done:todo_222222222222"),
        ("wait", "monitor_changed:todo_333333333333", "monitor_changed:todo_333333333333"),
        ("wait", "capacity_available:codex", "capacity_available:codex"),
    ],
)
def test_validate_host_result_accepts_core_resume_when_on_stop_results(
    result_kind: str, raw_resume: str, expected_resume: str
) -> None:
    plan = _sample_plan()
    turn_key = str(plan["transaction"]["turn_key"])
    validated = validate_loopx_turn_host_result(
        plan,
        _stop_candidate(turn_key, result_kind=result_kind, resume_when=raw_resume),
    )
    assert validated["ok"] is True, validated["errors"]
    assert validated["result"]["resume_when"] == expected_resume


@pytest.mark.parametrize(
    ("result_kind", "raw_resume", "error_fragment"),
    [
        ("validated_progress", "pr_merged:owner/repo#42", "only allowed for wait or user_action_required"),
        ("iteration_failed", "pr_merged:owner/repo#42", "only allowed for wait or user_action_required"),
        ("wait", "not_a_valid_condition", "valid Core resume condition"),
        ("wait", 123, "resume_when must be a string"),
        ("wait", "pr_merged:owner/repo#1" + "0" * 240, "at most 240 characters"),
    ],
)
def test_validate_host_result_rejects_invalid_or_misplaced_resume_when(
    result_kind: str, raw_resume: object, error_fragment: str
) -> None:
    plan = _sample_plan()
    turn_key = str(plan["transaction"]["turn_key"])
    candidate: dict[str, object] = {
        "schema_version": LOOPX_TURN_RESULT_SCHEMA_VERSION,
        "turn_key": turn_key,
        "result_kind": result_kind,
        "completed_phases": ["host_execute", "typed_result"],
        "classification": result_kind,
        "recommended_action": "next",
        "next_action": "next",
        "resume_when": raw_resume,
    }
    if result_kind == "validated_progress":
        candidate.update(
            delivery_batch_scale="single_surface",
            delivery_outcome="outcome_progress",
            path_delta_mode="unchanged",
            vision_unchanged_reason="still on same path",
        )
    validated = validate_loopx_turn_host_result(plan, candidate)
    assert validated["ok"] is False
    assert any(error_fragment in err for err in validated["errors"]), validated["errors"]


def test_host_candidate_and_codex_schema_preserve_and_normalize_resume_when() -> None:
    plan = _sample_plan()
    turn_key = str(plan["transaction"]["turn_key"])
    request = {"turn_key": turn_key}

    built = build_result(
        request,
        {
            "result_kind": "wait",
            "summary": "waiting",
            "next_action": "resume after merge",
            "resume_when": "pr_merged:owner/repo#42",
        },
    )
    assert built["resume_when"] == "pr_merged:owner/repo#42"

    schema = codex_cli_result_schema(request)
    assert schema["properties"]["resume_when"] == {"type": "string", "maxLength": 240}
    assert "resume_when" in schema["required"]

    stripped = normalize_codex_result(
        request,
        {"result_kind": "validated_progress", "resume_when": "", "work_evidence": ["ev1"]},
    )
    assert "resume_when" not in stripped

    kept = normalize_codex_result(
        request,
        {"result_kind": "wait", "resume_when": "pr_merged:owner/repo#42", "work_evidence": None},
    )
    assert kept["resume_when"] == "pr_merged:owner/repo#42"


def test_run_loopx_turn_once_invokes_stop_writeback_only_when_resume_when_declared(
    tmp_path: Path,
) -> None:
    plan_with = _sample_plan(todo_id="todo_111111111111")
    turn_key_with = str(plan_with["transaction"]["turn_key"])
    recorded_calls: list[dict[str, object]] = []

    def stop_wb(res: dict[str, object]) -> dict[str, object]:
        recorded_calls.append(dict(res))
        return {
            "ok": True,
            "changed": True,
            "status": "resume_when_written",
            "todo_id": "todo_111111111111",
            "resume_when": str(res["resume_when"]),
        }

    out_with = run_loopx_turn_once(
        plan_with,
        host_runner=lambda _req: _stop_candidate(turn_key_with, result_kind="wait", resume_when="pr_merged:owner/repo#42"),
        project=tmp_path,
        runtime_root=tmp_path / ".loopx-runtime",
        goal_id="demo-goal",
        timeout_seconds=10.0,
        execute=True,
        stop_writeback=stop_wb,
        writeback=lambda *_a, **_kw: pytest.fail("material writeback must not run on stop"),
        spend=lambda *_a, **_kw: pytest.fail("quota spend must not run on stop"),
        scheduler=lambda *_a, **_kw: pytest.fail("scheduler ack must not run on stop"),
    )
    assert len(recorded_calls) == 1
    assert out_with["ok"] is True
    assert out_with["status"] == "stopped"
    assert out_with["quota_slot_spend_count"] == 0
    assert out_with["effects"]["state_written"] is True
    assert out_with["effects"]["quota_spent"] is False
    assert out_with["stop_writeback"] == {
        "ok": True,
        "changed": True,
        "status": "resume_when_written",
        "todo_id": "todo_111111111111",
        "resume_when": "pr_merged:owner/repo#42",
    }

    # Without resume_when, stop_writeback is not called and legacy state_written=False parity holds.
    plan_without = _sample_plan(todo_id="todo_222222222222")
    turn_key_without = str(plan_without["transaction"]["turn_key"])
    out_without = run_loopx_turn_once(
        plan_without,
        host_runner=lambda _req: _stop_candidate(turn_key_without, result_kind="wait", resume_when=None),
        project=tmp_path,
        runtime_root=tmp_path / ".loopx-runtime",
        goal_id="demo-goal",
        timeout_seconds=10.0,
        execute=True,
        stop_writeback=lambda _res: pytest.fail("stop_writeback must not run when resume_when is omitted"),
        writeback=lambda *_a, **_kw: pytest.fail("material writeback must not run on stop"),
        spend=lambda *_a, **_kw: pytest.fail("quota spend must not run on stop"),
        scheduler=lambda *_a, **_kw: pytest.fail("scheduler ack must not run on stop"),
    )
    assert out_without["ok"] is True
    assert out_without["status"] == "stopped"
    assert out_without["quota_slot_spend_count"] == 0
    assert out_without["effects"]["state_written"] is False
    assert "stop_writeback" not in out_without


def _setup_goal(
    tmp_path: Path, *, storage_provider: str, capsys: pytest.CaptureFixture[str] | None = None,
) -> tuple[Path, Path, Path, str, str]:
    project = tmp_path / "repo"
    project.mkdir()
    runtime_root = tmp_path / "runtime"
    registry_path = project / ".loopx" / "registry.json"
    goal_id = f"stop-resume-{storage_provider}"
    state_file = project / ".loopx" / "goals" / goal_id / "ACTIVE_GOAL_STATE.md"
    if storage_provider == "file":
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text(
            f"# {goal_id}\n\n## Agent Todos\n\n## User Todos\n",
            encoding="utf-8",
        )
    bootstrap_project(
        project=project,
        registry_path=registry_path,
        runtime_root=runtime_root,
        goal_id=goal_id,
        objective="Verify direct Core resume_when stop writeback.",
        domain="software",
        role="primary",
        parent_goal_id=None,
        state_file=state_file if storage_provider == "file" else None,
        goal_doc=None,
        adapter_kind="generic_project_goal_v0",
        adapter_status="connected",
        next_probe=None,
        spawn_allowed=False,
        max_children=0,
        allowed_domains=None,
        write_scope=None,
        force=False,
        dry_run=False,
        sync_global=False,
        creation_operation_id=f"create:{goal_id}" if storage_provider == "sqlite" else None,
        initial_agent_id="worker-a" if storage_provider == "sqlite" else None,
    )
    if storage_provider == "file":
        rc = loopx_cli_main(
            [
                "--registry",
                str(registry_path),
                "--runtime-root",
                str(runtime_root),
                "--format",
                "json",
                "agent",
                "register",
                "--goal-id",
                goal_id,
                "--agent-id",
                "worker-a",
            ]
        )
        assert rc == 0
        if capsys is not None:
            capsys.readouterr()
    added = add_goal_todo(
        registry_path=registry_path,
        runtime_root_arg=str(runtime_root),
        goal_id=goal_id,
        role="agent",
        claimed_by="worker-a",
        agent_id="worker-a",
        task_class="advancement_task",
        action_kind="implement",
        text="Deliver stop writeback test slice",
        priority="P1",
        project=None,
        dry_run=False,
    )
    todo_id = str(added["todo_id"])
    update_goal_todo(
        registry_path=registry_path,
        runtime_root_arg=str(runtime_root),
        goal_id=goal_id,
        todo_id=todo_id,
        role="agent",
        agent_id="worker-a",
        claimed_by="worker-a",
        claim_only=True,
        claim_operation_id=f"claim-{goal_id}-1",
        task_lease_idempotency_key=f"lease-{goal_id}-1",
    )
    return project, runtime_root, registry_path, goal_id, todo_id


def _write_fake_stop_host(tmp_path: Path, *, result_kind: str, resume_when: str) -> Path:
    script = tmp_path / "fake_stop_host.py"
    script.write_text(
        "\n".join(
            [
                "import json, sys",
                "req = json.load(sys.stdin)",
                "out = {",
                f"  'schema_version': {LOOPX_TURN_RESULT_SCHEMA_VERSION!r},",
                "  'turn_key': req['turn_key'],",
                f"  'result_kind': {result_kind!r},",
                "  'completed_phases': ['host_execute', 'typed_result'],",
                "  'summary': 'Paused pending external condition.',",
                "  'next_action': 'Resume automatically when Core condition clears.',",
                f"  'resume_when': {resume_when!r},",
                "}",
                "print(json.dumps(out))",
            ]
        ),
        encoding="utf-8",
    )
    return script


@pytest.mark.parametrize(
    ("result_kind", "resume_when"),
    [
        ("wait", "pr_merged:owner/repo#42"),
        ("user_action_required", "resume_at:2099-01-01T00:00:00Z"),
    ],
)
def test_turn_run_once_writes_stop_resume_when_directly_to_core_and_excludes_todo(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    result_kind: str,
    resume_when: str,
) -> None:
    project, runtime_root, registry_path, goal_id, todo_id = _setup_goal(
        tmp_path, storage_provider="sqlite", capsys=capsys
    )
    host_script = _write_fake_stop_host(
        tmp_path, result_kind=result_kind, resume_when=resume_when
    )
    capsys.readouterr()
    rc = loopx_cli_main(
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
            goal_id,
            "--agent-id",
            "worker-a",
            "--project",
            str(project),
            "--host",
            "generic-cli",
            "--host-command-json",
            json.dumps([sys.executable, str(host_script)]),
            "--host-adapter-request-schema",
            "loopx_turn_host_request_v1",
            "--todo-id",
            todo_id,
            "--turn-instance-id",
            f"stop-e2e-sqlite-{result_kind}",
            "--no-global-sync",
            "--execute",
        ]
    )
    assert rc == 0
    execution = json.loads(capsys.readouterr().out)
    assert execution["ok"] is True
    assert execution["status"] == "stopped"
    assert execution["result_kind"] == result_kind
    assert execution["quota_slot_spend_count"] == 0
    assert execution["effects"]["state_written"] is True
    assert execution["effects"]["quota_spent"] is False
    assert execution["stop_writeback"]["ok"] is True
    assert execution["stop_writeback"]["changed"] is True
    assert execution["stop_writeback"]["todo_id"] == todo_id
    assert execution["stop_writeback"]["resume_when"] == resume_when

    # Core Todo authority now holds resume_when directly (no shadow ledger needed).
    listed = list_goal_todos(
        registry_path=registry_path,
        runtime_root_arg=str(runtime_root),
        goal_id=goal_id,
        role="agent",
        todo_id=todo_id,
    )
    todo_row = listed.get("todo") or next(
        row for row in listed.get("todos") or [] if row.get("todo_id") == todo_id
    )
    assert todo_row["status"] == "open"
    assert todo_row["resume_when"] == resume_when

    # Next Core quota evaluation immediately excludes the waiting Todo (0-token Core exclusion).
    capsys.readouterr()
    rc = loopx_cli_main(
        [
            "--registry",
            str(registry_path),
            "--runtime-root",
            str(runtime_root),
            "--format",
            "json",
            "quota",
            "should-run",
            "--goal-id",
            goal_id,
            "--agent-id",
            "worker-a",
            "--dry-run",
            "--context-delivery",
            "off",
        ]
    )
    assert rc == 0
    decision = json.loads(capsys.readouterr().out)
    selected = decision.get("selected_todo") or {}
    assert selected.get("todo_id") != todo_id


def test_write_turn_stop_resume_when_is_idempotent_and_rejects_self_reference(
    tmp_path: Path,
) -> None:
    _project, runtime_root, registry_path, goal_id, todo_id = _setup_goal(
        tmp_path, storage_provider="sqlite"
    )
    identity = SettlementIdentity(
        goal_id=goal_id,
        agent_id="worker-a",
        todo_id=todo_id,
        turn_instance_id="stop-idempotency-1",
    )
    self_ref = write_turn_stop_resume_when(
        registry_path=registry_path,
        runtime_root_arg=str(runtime_root),
        settlement_identity=identity,
        todo_id=todo_id,
        resume_when=f"todo_done:{todo_id}",
    )
    assert self_ref["ok"] is False
    assert self_ref["changed"] is False
    assert self_ref["reason_code"] == "self_reference_resume_when"

    lease_key = f"lease-{goal_id}-1"
    lease_ver = 1

    first = write_turn_stop_resume_when(
        registry_path=registry_path,
        runtime_root_arg=str(runtime_root),
        settlement_identity=identity,
        todo_id=todo_id,
        resume_when="pr_merged:owner/repo#99",
        task_lease_idempotency_key=lease_key,
        task_lease_expected_version=lease_ver,
    )
    assert first["ok"] is True, first
    assert first["changed"] is True

    second = write_turn_stop_resume_when(
        registry_path=registry_path,
        runtime_root_arg=str(runtime_root),
        settlement_identity=identity,
        todo_id=todo_id,
        resume_when="pr_merged:owner/repo#99",
        task_lease_idempotency_key=lease_key,
        task_lease_expected_version=lease_ver,
    )
    assert second["ok"] is True
    assert second["changed"] is False
    assert second["status"] == "already_waiting"
