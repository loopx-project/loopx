"""Regression tests for Turn settlement workspace causality on multi-agent Goals."""
from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from loopx.control_plane.effect_program import SettlementIdentity
from loopx.control_plane.quota.heartbeat_receipt import (
    ensure_turn_heartbeat_settlement_receipt,
)
from loopx.control_plane.quota.settlement import read_heartbeat_settlement
from loopx.entrypoint import main as entrypoint_main


def _run_entrypoint(argv: list[str], *, cwd: Path) -> tuple[int, dict]:
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    prev = Path.cwd()
    try:
        os.chdir(cwd)
        with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
            try:
                rc = entrypoint_main(argv)
            except SystemExit as exc:
                rc = 0 if exc.code is None else (exc.code if isinstance(exc.code, int) else 1)
    finally:
        os.chdir(prev)
    out = stdout_buf.getvalue().strip()
    assert out, f"empty stdout (rc={rc}): {stderr_buf.getvalue()}"
    return int(rc), json.loads(out)


def test_ensure_turn_heartbeat_receipt_records_and_backfills_non_delivery_causality(
    tmp_path: Path,
) -> None:
    runtime = tmp_path / "runtime"
    runtime.mkdir()

    # 1. Fresh Turn admission for a same_agent_non_delivery Todo records requirement=not_required.
    non_delivery_todo = {
        "todo_id": "todo_report_001",
        "action_kind": "generate_periodic_report",
        "continuation_policy": "same_agent_non_delivery",
    }
    identity = SettlementIdentity(
        goal_id="goal-ma",
        agent_id="worker-a",
        todo_id="todo_report_001",
        turn_instance_id="turn-report-1",
    )
    receipt = ensure_turn_heartbeat_settlement_receipt(
        runtime,
        identity,
        semantic_replan_guard_scoped=False,
        semantic_replan_obligation_id=None,
        selected_todo_at_admission=non_delivery_todo,
    )
    assert receipt["details"]["delivery_workspace_requirement"] == "not_required"
    readback = read_heartbeat_settlement(
        runtime,
        goal_id="goal-ma",
        agent_id="worker-a",
        todo_id="todo_report_001",
        turn_instance_id="turn-report-1",
    )
    assert readback is not None
    assert readback.workspace_causality is not None
    assert readback.workspace_causality["requirement"] == "not_required"

    # 2. Pre-upgrade Turn receipt missing delivery_workspace_requirement backfills cleanly on retry.
    legacy_identity = SettlementIdentity(
        goal_id="goal-ma",
        agent_id="worker-a",
        todo_id="todo_report_002",
        turn_instance_id="turn-report-legacy",
    )
    legacy = ensure_turn_heartbeat_settlement_receipt(
        runtime,
        legacy_identity,
        semantic_replan_guard_scoped=False,
        semantic_replan_obligation_id=None,
        selected_todo_at_admission=None,
    )
    assert "delivery_workspace_requirement" not in legacy["details"]
    backfilled = ensure_turn_heartbeat_settlement_receipt(
        runtime,
        legacy_identity,
        semantic_replan_guard_scoped=False,
        semantic_replan_obligation_id=None,
        selected_todo_at_admission={
            "todo_id": "todo_report_002",
            "action_kind": "generate_periodic_report",
            "continuation_policy": "same_agent_non_delivery",
        },
    )
    assert backfilled["details"]["delivery_workspace_requirement"] == "not_required"

    # 3. Code-delivery Todo with required_write_scopes records requirement=required.
    code_identity = SettlementIdentity(
        goal_id="goal-ma",
        agent_id="worker-a",
        todo_id="todo_code_001",
        turn_instance_id="turn-code-1",
    )
    code_receipt = ensure_turn_heartbeat_settlement_receipt(
        runtime,
        code_identity,
        semantic_replan_guard_scoped=False,
        semantic_replan_obligation_id=None,
        selected_todo_at_admission={
            "todo_id": "todo_code_001",
            "action_kind": "implement",
            "required_write_scopes": ["loopx/"],
        },
    )
    assert code_receipt["details"]["delivery_workspace_requirement"] == "required"


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_multi_agent_turn_run_once_non_delivery_todo_settles_in_primary_git_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    from canonical_authority_fixture import initialize_canonical_authority, isolate_sqlite_runtime
    from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
    from loopx.control_plane.todos.active_state_todo_parser import parse_active_state_todos
    from tests.control_plane.test_quota_settlement_cli import AGENT_ID, GOAL_ID, _spend_run_count, _write_fixture

    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry_path = _write_fixture(tmp_path)
    subprocess.run(["git", "init", "--quiet"], cwd=project, check=True)
    # A checkout without an origin can legitimately settle as a local Goal.
    # Give both operations the same repository identity, without network I/O.
    subprocess.run(
        ["git", "remote", "add", "origin", "https://example.invalid/team/project.git"],
        cwd=project, check=True,
    )
    subprocess.run(
        ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.com", "commit", "--quiet", "--allow-empty", "-m", "init"],
        cwd=project,
        check=True,
    )
    registry = json.loads(registry_path.read_text(encoding="utf-8"))
    registry["goals"][0]["coordination"]["registered_agents"].append("peer-agent")
    registry["goals"][0]["coordination"]["handoff_mode"] = "hard_lease"
    registry_path.write_text(json.dumps(registry), encoding="utf-8")

    goal = registry["goals"][0]
    state_file = project / goal["state_file"]
    parsed = parse_active_state_todos(state_file.read_text(encoding="utf-8"), goal=goal, item_limit=None)
    projection = build_todo_runtime_shadow_projection(
        goal_id=GOAL_ID,
        todos=parsed["agent_todos"]["items"] + parsed.get("user_todos", {}).get("items", []),
        handoff_mode="hard_lease",
    )
    initialize_canonical_authority(runtime, GOAL_ID, projection, state_path=state_file, provider=provider)

    base = ["--registry", str(registry_path), "--runtime-root", str(runtime), "--format", "json"]
    rc, created = _run_entrypoint(
        [
            *base,
            "todo",
            "add",
            "--goal-id",
            GOAL_ID,
            "--role",
            "agent",
            "--claimed-by",
            AGENT_ID,
            "--text",
            "[P1] Author periodic report in primary checkout on multi-agent Goal.",
            "--action-kind",
            "generate_periodic_report",
            "--continuation-policy",
            "same_agent_non_delivery",
            "--execute",
        ],
        cwd=project,
    )
    assert rc == 0 and created.get("added") is True, created
    report_todo_id = str(created["todo_id"])
    rc_claim, claimed = _run_entrypoint(
        [
            *base,
            "todo",
            "claim",
            "--goal-id",
            GOAL_ID,
            "--todo-id",
            report_todo_id,
            "--agent-id",
            AGENT_ID,
            "--claimed-by",
            AGENT_ID,
        ],
        cwd=project,
    )
    assert rc_claim == 0 and claimed.get("ok") is True, claimed

    fake_host = tmp_path / "fake-host.py"
    fake_host.write_text(
        "import json, sys\n"
        "req = json.loads(sys.stdin.read())\n"
        "print(json.dumps({\n"
        "  'schema_version': 'loopx_turn_result_v0',\n"
        "  'turn_key': req['turn_key'],\n"
        "  'result_kind': 'validated_completion',\n"
        "  'completed_phases': ['host_execute', 'typed_result'],\n"
        "  'classification': 'periodic_report_editorial_generated',\n"
        "  'summary': 'Generated periodic report without repository writes.',\n"
        "  'recommended_action': 'Retain monitoring.',\n"
        "  'next_action': 'Await next window.',\n"
        "  'delivery_batch_scale': 'single_surface',\n"
        "  'delivery_outcome': 'outcome_progress',\n"
        "  'path_delta_mode': 'unchanged',\n"
        "  'vision_unchanged_reason': 'Periodic report generation does not change Goal path.',\n"
        "  'work_evidence': ['Generated frozen report artifacts'],\n"
        "  'validation_evidence': ['Independent report validation passed'],\n"
        "}))\n",
        encoding="utf-8",
    )
    validator_json = json.dumps([sys.executable, "-c", "print('validated ok')"])
    rc_run, run_out = _run_entrypoint(
        [
            *base,
            "turn",
            "run-once",
            "--project",
            str(project),
            "--goal-id",
            GOAL_ID,
            "--agent-id",
            AGENT_ID,
            "--todo-id",
            report_todo_id,
            "--turn-instance-id",
            f"turn-ma-report-{provider}",
            "--host",
            "generic-cli",
            "--host-adapter-request-schema",
            "loopx_turn_host_request_v1",
            "--host-command-json",
            json.dumps([sys.executable, str(fake_host)]),
            "--validation-command-json",
            validator_json,
            "--execute",
        ],
        cwd=project,
    )
    assert rc_run == 0 and run_out.get("ok") is True, run_out
    assert run_out.get("status") == "committed", run_out
    assert run_out["effects"]["state_written"] is True
    assert run_out["effects"]["quota_spent"] is True

    assert run_out["receipt"]["lineage"]["todo_id"] == report_todo_id
    settled = read_heartbeat_settlement(
        runtime, goal_id=GOAL_ID, agent_id=AGENT_ID, todo_id=report_todo_id,
        turn_instance_id=f"turn-ma-report-{provider}",
    )
    assert settled is not None and settled.spend_event is not None
    assert settled.workspace_causality and settled.workspace_causality["requirement"] == "not_required"
    assert _spend_run_count(runtime) == 1

    # The same checkout still blocks a repository write before launching a host.
    rc_code, code_todo = _run_entrypoint(
        [
            *base,
            "todo",
            "add",
            "--goal-id",
            GOAL_ID,
            "--role",
            "agent",
            "--claimed-by",
            AGENT_ID,
            "--text",
            "[P1] Implement code change in repository.",
            "--action-kind",
            "implement",
            "--required-write-scope",
            "src/",
            "--execute",
        ],
        cwd=project,
    )
    assert rc_code == 0 and code_todo.get("added") is True, code_todo
    rc_code_claim, code_claimed = _run_entrypoint(
        [
            *base,
            "todo",
            "claim",
            "--goal-id",
            GOAL_ID,
            "--todo-id",
            str(code_todo["todo_id"]),
            "--agent-id",
            AGENT_ID,
            "--claimed-by",
            AGENT_ID,
        ],
        cwd=project,
    )
    assert rc_code_claim == 0 and code_claimed.get("ok") is True, code_claimed
    rc_code_run, code_run_out = _run_entrypoint(
        [
            *base,
            "turn",
            "run-once",
            "--project",
            str(project),
            "--goal-id",
            GOAL_ID,
            "--agent-id",
            AGENT_ID,
            "--todo-id",
            str(code_todo["todo_id"]),
            "--turn-instance-id",
            f"turn-ma-code-{provider}",
            "--host",
            "generic-cli",
            "--host-adapter-request-schema",
            "loopx_turn_host_request_v1",
            "--host-command-json",
            json.dumps([sys.executable, str(fake_host)]),
            "--validation-command-json",
            validator_json,
            "--execute",
        ],
        cwd=project,
    )
    assert rc_code_run != 0 and code_run_out.get("ok") is False, code_run_out
    assert code_run_out.get("status") != "committed", code_run_out
    assert code_run_out["error_code"] == "agent_workspace_repair", code_run_out
    for effect in ("host_invoked", "state_written", "quota_spent"):
        assert code_run_out["effects"][effect] is False
    assert _spend_run_count(runtime) == 1
