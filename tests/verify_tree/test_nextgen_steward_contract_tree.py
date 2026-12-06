"""Next-generation rewrite-portable black-box VerifyTree suite for Native Steward contracts.

Exercises external public CLI contracts ONLY via subprocess invocations of
`LOOPX_VERIFY_BIN` (defaulting to `[sys.executable, "-m", "loopx.cli"]`),
inspecting public JSON stdout, exit codes, and durable workspace artifacts.

Covers the four core Steward invariants:
- VT-STEWARD-REPORT-01: Periodic report profile, machine-default CAS/rollback,
  and executor delivery-plan selection / failover.
- VT-STEWARD-MONITOR-01: Continuous watch-only monitor declaration, cadence/
  pause transitions, and owner stopped-goal fence on turn/quota admission.
- VT-STEWARD-CALENDAR-01: Repeatable task validation-command declaration,
  decision-scope user-gate blocking/approval, and archived task readback.
- VT-STEWARD-TURNHOST-01: Goal-acceptance CAS configuration, preview vs
  execute verification, and fail-closed checker sha256 tamper fencing.

Zero internal `loopx.*` imports, zero monkeypatches, and zero internal prose
assertions so the exact suite can run unchanged against a next-gen rewrite
(TypeScript, Rust, or Go).
"""
from __future__ import annotations

import hashlib
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any


def _cli_executable() -> list[str]:
    override = os.environ.get("LOOPX_VERIFY_BIN", "").strip()
    if override:
        parts = shlex.split(override)
        if parts:
            return parts
    return [sys.executable, "-m", "loopx.cli"]


def _isolated_env(home_dir: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["HOME"] = str(home_dir)
    env.pop("LOOPX_REGISTRY", None)
    env.pop("LOOPX_RUNTIME_ROOT", None)
    return env


def _run_cli(
    *args: str,
    cwd: Path,
    home_dir: Path,
    timeout: int = 30,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*_cli_executable(), *args],
        cwd=cwd,
        env=_isolated_env(home_dir),
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _run_json(
    *args: str,
    cwd: Path,
    home_dir: Path,
    timeout: int = 30,
) -> tuple[int, dict[str, Any], subprocess.CompletedProcess[str]]:
    proc = _run_cli("--format", "json", *args, cwd=cwd, home_dir=home_dir, timeout=timeout)
    payload = json.loads(proc.stdout)
    assert isinstance(payload, dict)
    return proc.returncode, payload, proc


def _bootstrap_isolated_goal(
    tmp_path: Path,
    *,
    goal_id: str = "vt-steward-goal",
    agents: tuple[str, ...] = ("worker-a",),
) -> tuple[Path, Path, Path, Path]:
    home_dir = tmp_path / "home"
    home_dir.mkdir(parents=True, exist_ok=True)
    project_dir = tmp_path / "project"
    project_dir.mkdir(parents=True, exist_ok=True)
    rc, boot, proc = _run_json(
        "bootstrap",
        "--project",
        str(project_dir),
        "--goal-id",
        goal_id,
        "--objective",
        "VerifyTree steward portable contract",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc == 0, proc.stderr
    assert boot["storage_selection"]["ok"] is True

    registry_path = project_dir / ".loopx" / "registry.json"
    runtime_root = home_dir / ".loopx"
    assert registry_path.is_file()

    for agent_id in agents:
        rc_reg, reg_payload, reg_proc = _run_json(
            "--registry",
            str(registry_path),
            "--runtime-root",
            str(runtime_root),
            "register-agent",
            "--goal-id",
            goal_id,
            "--agent-id",
            agent_id,
            "--execute",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_reg == 0, reg_proc.stderr
        assert reg_payload["ok"] is True

    return project_dir, home_dir, registry_path, runtime_root


def test_vt_steward_report_01_machine_defaults_cas_delivery_plan_and_rollback(tmp_path: Path) -> None:
    """VT-STEWARD-REPORT-01: Profile inspection, CAS machine defaults, delivery-plan failover, and rollback."""
    project_dir, home_dir, registry_path, runtime_root = _bootstrap_isolated_goal(
        tmp_path, agents=("agent-a", "agent-b")
    )
    base_args = ("--registry", str(registry_path), "--runtime-root", str(runtime_root))

    # 1. Built-in profile inspection is read-only and returns deterministic digest.
    rc_prof, prof, proc_prof = _run_json(
        *base_args,
        "periodic-report",
        "inspect-profile",
        "--preset",
        "weekly-progress",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_prof == 0, proc_prof.stderr
    assert prof["ok"] is True
    assert prof["generation_allowed"] is True
    assert str(prof["profile_digest"]).startswith("sha256:")
    assert len(str(prof["profile_digest"]).removeprefix("sha256:")) == 64

    # 2. Machine defaults preview -> stale CAS rejected -> exact plan revision applied -> readback verified.
    defaults_doc = {
        "schema_version": "loopx_machine_configuration_v0",
        "namespaces": {
            "periodic_report": {
                "schema_version": "periodic_report_machine_defaults_v0",
                "enabled": True,
                "inheritance": "live_machine_default",
                "timezone": "UTC",
                "profile_preset": "weekly-progress",
                "route_ref": "loopx-concierge",
            }
        },
    }
    cfg_path = tmp_path / "machine-defaults.json"
    cfg_path.write_text(json.dumps(defaults_doc), encoding="utf-8")

    rc_prev, prev, proc_prev = _run_json(
        *base_args,
        "periodic-report",
        "configure-machine-defaults",
        "--config-json",
        str(cfg_path),
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_prev == 0, proc_prev.stderr
    assert prev["ok"] is True
    plan_rev = prev["plan_revision"]
    assert plan_rev

    # Stale plan revision must fail closed without applying.
    rc_stale, stale, _ = _run_json(
        *base_args,
        "periodic-report",
        "configure-machine-defaults",
        "--config-json",
        str(cfg_path),
        "--expected-plan-revision",
        "stale-revision-000",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_stale != 0
    assert stale["ok"] is False

    rc_apply, applied, proc_apply = _run_json(
        *base_args,
        "periodic-report",
        "configure-machine-defaults",
        "--config-json",
        str(cfg_path),
        "--expected-plan-revision",
        plan_rev,
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_apply == 0, proc_apply.stderr
    assert applied["ok"] is True
    assert applied["readback_verified"] is True
    tx_id = applied["transaction_id"]
    assert tx_id

    rc_insp, insp, proc_insp = _run_json(
        *base_args,
        "periodic-report",
        "inspect-machine-defaults",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_insp == 0, proc_insp.stderr
    assert insp["ok"] is True
    pr_ns = insp["machine_configuration"]["namespaces"]["periodic_report"]
    assert pr_ns["enabled"] is True
    assert pr_ns["route_ref"] == "loopx-concierge"

    # 3. Goal delivery plan prefers candidate reporting agent and fails over when unavailable.
    plan_req = tmp_path / "delivery-plan-req.json"
    goal_stub = {
        "id": "vt-steward-goal",
        "repo": str(project_dir),
        "state_file": ".loopx/goals/vt-steward-goal/ACTIVE_GOAL_STATE.md",
        "status": "active",
    }
    plan_req.write_text(
        json.dumps(
            {
                "schema_version": "periodic_report_goal_delivery_plan_request_v0",
                "goal": goal_stub,
                "period_window": {
                    "start_at": "2026-08-24T00:00:00Z",
                    "end_at": "2026-08-31T00:00:00Z",
                },
                "reporting_agent_id": "agent-b",
                "eligible_agent_ids": ["agent-a", "agent-b"],
            }
        ),
        encoding="utf-8",
    )
    rc_dp, dp, proc_dp = _run_json(
        *base_args,
        "periodic-report",
        "plan-goal-delivery",
        "--request-json",
        str(plan_req),
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_dp == 0, proc_dp.stderr
    assert dp["ok"] is True
    assert dp["status"] == "ready"
    assert dp["executor"]["selected_agent_id"] == "agent-b"
    assert "agent_id" not in dp["delivery_identity"]

    # Failover when preferred agent is not in eligible_agent_ids.
    plan_req_failover = tmp_path / "delivery-plan-failover.json"
    plan_req_failover.write_text(
        json.dumps(
            {
                "schema_version": "periodic_report_goal_delivery_plan_request_v0",
                "goal": goal_stub,
                "period_window": {
                    "start_at": "2026-08-24T00:00:00Z",
                    "end_at": "2026-08-31T00:00:00Z",
                },
                "reporting_agent_id": "agent-b",
                "eligible_agent_ids": ["agent-a"],
            }
        ),
        encoding="utf-8",
    )
    rc_fo, fo, proc_fo = _run_json(
        *base_args,
        "periodic-report",
        "plan-goal-delivery",
        "--request-json",
        str(plan_req_failover),
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_fo == 0, proc_fo.stderr
    assert fo["ok"] is True
    assert fo["status"] == "ready"
    assert fo["executor"]["selected_agent_id"] == "agent-a"

    # 4. Rollback preview + exact CAS execute restores unconfigured defaults; delivery plan no longer activates goal.
    rc_rb_prev, rb_prev, proc_rb_prev = _run_json(
        *base_args,
        "periodic-report",
        "rollback-machine-defaults",
        "--transaction-id",
        tx_id,
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_rb_prev == 0, proc_rb_prev.stderr
    assert rb_prev["ok"] is True
    rb_plan_rev = rb_prev["plan_revision"]
    assert rb_plan_rev

    rc_rb, rb, proc_rb = _run_json(
        *base_args,
        "periodic-report",
        "rollback-machine-defaults",
        "--transaction-id",
        tx_id,
        "--expected-plan-revision",
        rb_plan_rev,
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_rb == 0, proc_rb.stderr
    assert rb["ok"] is True

    rc_dp_after, dp_after, _ = _run_json(
        *base_args,
        "periodic-report",
        "plan-goal-delivery",
        "--request-json",
        str(plan_req),
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_dp_after == 0
    assert dp_after["status"] != "ready"


def test_vt_steward_monitor_01_watch_cadence_pause_and_stopped_goal_fence(tmp_path: Path) -> None:
    """VT-STEWARD-MONITOR-01: Watch-only monitor cadence, pause, and stopped-goal turn/quota fence."""
    project_dir, home_dir, registry_path, runtime_root = _bootstrap_isolated_goal(tmp_path)
    base_args = ("--registry", str(registry_path), "--runtime-root", str(runtime_root))

    # 1. Add a due watch-only continuous_monitor todo and verify durable fields.
    rc_add, added, proc_add = _run_json(
        *base_args,
        "todo",
        "add",
        "--goal-id",
        "vt-steward-goal",
        "--role",
        "agent",
        "--text",
        "Observe goal state without starting business work",
        "--claimed-by",
        "worker-a",
        "--task-class",
        "continuous_monitor",
        "--action-kind",
        "local_runtime_observe",
        "--continuation-policy",
        "same_agent_non_delivery",
        "--target-key",
        "managed-session-watch.vt-session",
        "--watch-only",
        "--cadence",
        "30m",
        "--next-due-at",
        "2020-01-01T00:00:00+00:00",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_add == 0, proc_add.stderr
    assert added["ok"] is True
    watch_id = added["todo_id"]
    assert added["todo"]["task_class"] == "continuous_monitor"
    assert added["todo"]["cadence"] == "30m"
    assert added["todo"]["target_key"] == "managed-session-watch.vt-session"

    # 2. Add an open advancement task; due watch-only monitor must not displace open advancement selection.
    rc_adv, adv, proc_adv = _run_json(
        *base_args,
        "todo",
        "add",
        "--goal-id",
        "vt-steward-goal",
        "--role",
        "agent",
        "--text",
        "Execute primary advancement work",
        "--claimed-by",
        "worker-a",
        "--task-class",
        "advancement_task",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_adv == 0, proc_adv.stderr
    adv_id = adv["todo_id"]

    rc_tp, tp, proc_tp = _run_json(
        *base_args,
        "turn",
        "plan",
        "--goal-id",
        "vt-steward-goal",
        "--agent-id",
        "worker-a",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_tp == 0, proc_tp.stderr
    assert tp["ok"] is True
    assert tp["route"]["selected_todo"]["todo_id"] == adv_id
    assert tp["route"]["would_invoke_host"] is False

    # 3. Owner pause transitions the watch to blocked cleanly.
    rc_pause, paused, proc_pause = _run_json(
        *base_args,
        "todo",
        "update",
        "--goal-id",
        "vt-steward-goal",
        "--todo-id",
        watch_id,
        "--role",
        "agent",
        "--agent-id",
        "worker-a",
        "--status",
        "blocked",
        "--clear-resume-when",
        "--update-operation-id",
        "vt-watch-pause-1",
        "--reason",
        "Owner paused monitor",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_pause == 0, proc_pause.stderr
    assert paused["ok"] is True

    rc_list, listed, _ = _run_json(
        *base_args,
        "todo",
        "list",
        "--goal-id",
        "vt-steward-goal",
        "--todo-id",
        watch_id,
        "--role",
        "agent",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_list == 0
    assert listed["todo"]["status"] == "blocked"

    # 4. Owner stopping the Goal fences both `quota should-run` and `turn plan`; resume restores eligibility.
    rc_stop, stopped, proc_stop = _run_json(
        *base_args,
        "goal-lifecycle",
        "--goal-id",
        "vt-steward-goal",
        "--operation",
        "stop",
        "--actor-kind",
        "owner",
        "--reason",
        "VerifyTree stop fence",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_stop == 0, proc_stop.stderr
    assert stopped["ok"] is True
    assert stopped["activation"]["state"] == "stopped"

    rc_q_stop, q_stop, _ = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--goal-id",
        "vt-steward-goal",
        "--agent-id",
        "worker-a",
        "--runtime-profile",
        "generic_cli",
        "--context-delivery",
        "off",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_q_stop == 0
    assert q_stop["should_run"] is False

    rc_tp_stop, tp_stop, _ = _run_json(
        *base_args,
        "turn",
        "plan",
        "--goal-id",
        "vt-steward-goal",
        "--agent-id",
        "worker-a",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_tp_stop == 0
    assert tp_stop["route"]["selected_todo"] is None
    assert tp_stop["work_contract"]["should_run"] is False

    rc_res, resumed, proc_res = _run_json(
        *base_args,
        "goal-lifecycle",
        "--goal-id",
        "vt-steward-goal",
        "--operation",
        "resume",
        "--actor-kind",
        "owner",
        "--reason",
        "VerifyTree resume",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_res == 0, proc_res.stderr
    assert resumed["ok"] is True
    assert resumed["activation"]["state"] == "active"

    rc_tp_res, tp_res, _ = _run_json(
        *base_args,
        "turn",
        "plan",
        "--goal-id",
        "vt-steward-goal",
        "--agent-id",
        "worker-a",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_tp_res == 0
    assert tp_res["route"]["selected_todo"]["todo_id"] == adv_id


def test_vt_steward_calendar_01_decision_scope_validation_declaration_and_archive(tmp_path: Path) -> None:
    """VT-STEWARD-CALENDAR-01: Decision-scope user gate, validation command hash, and archived readback."""
    project_dir, home_dir, registry_path, runtime_root = _bootstrap_isolated_goal(tmp_path)
    base_args = ("--registry", str(registry_path), "--runtime-root", str(runtime_root))

    # 1. Malformed decision_scope fails closed; canonical kind:granularity:scope_key user_gate blocks until approved.
    rc_bad_scope, bad_scope, _ = _run_json(
        *base_args,
        "todo",
        "add",
        "--goal-id",
        "vt-steward-goal",
        "--role",
        "user",
        "--text",
        "Malformed decision scope should fail closed",
        "--task-class",
        "user_gate",
        "--blocks-agent",
        "worker-a",
        "--decision-scope",
        "invalid-scope-token",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_bad_scope != 0
    assert bad_scope["ok"] is False

    scope_key = "private_read:project:vt_steward_scope"
    rc_gate, gate, proc_gate = _run_json(
        *base_args,
        "todo",
        "add",
        "--goal-id",
        "vt-steward-goal",
        "--role",
        "user",
        "--text",
        "Approve recurring calendar task scope",
        "--task-class",
        "user_gate",
        "--blocks-agent",
        "worker-a",
        "--decision-scope",
        scope_key,
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_gate == 0, proc_gate.stderr
    gate_id = gate["todo_id"]

    validator = [sys.executable, "-c", "print('ok')"]
    rc_task, task, proc_task = _run_json(
        *base_args,
        "todo",
        "add",
        "--goal-id",
        "vt-steward-goal",
        "--role",
        "agent",
        "--text",
        "Run repeatable validated calculation",
        "--claimed-by",
        "worker-a",
        "--task-class",
        "advancement_task",
        "--action-kind",
        "calculate_total",
        "--validation-command-json",
        json.dumps(validator),
        "--required-decision-scope",
        scope_key,
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_task == 0, proc_task.stderr
    task_id = task["todo_id"]
    val_sha = task["todo"]["completion_validation_sha256"]
    assert len(val_sha) == 64

    # While gate is open, quota should-run refuses automatic execution.
    rc_q_blk, q_blk, _ = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--goal-id",
        "vt-steward-goal",
        "--agent-id",
        "worker-a",
        "--runtime-profile",
        "generic_cli",
        "--context-delivery",
        "off",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_q_blk == 0
    assert q_blk["should_run"] is False

    # Approve the user gate -> task becomes runnable under the approved scope.
    rc_app, app_payload, proc_app = _run_json(
        *base_args,
        "todo",
        "complete",
        "--goal-id",
        "vt-steward-goal",
        "--role",
        "user",
        "--todo-id",
        gate_id,
        "--agent-id",
        "worker-a",
        "--decision-outcome",
        "approve",
        "--evidence",
        "Owner approved recurring scope",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_app == 0, proc_app.stderr
    assert app_payload["changed"] is True

    rc_q_ok, q_ok, _ = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--goal-id",
        "vt-steward-goal",
        "--agent-id",
        "worker-a",
        "--runtime-profile",
        "generic_cli",
        "--context-delivery",
        "off",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_q_ok == 0
    assert q_ok["should_run"] is True

    # 2. Claim, complete, and archive source task -> archived readback preserves declaration without resurfacing active work.
    rc_cl, _, proc_cl = _run_json(
        *base_args,
        "todo",
        "claim",
        "--goal-id",
        "vt-steward-goal",
        "--todo-id",
        task_id,
        "--agent-id",
        "worker-a",
        "--claimed-by",
        "worker-a",
        "--task-lease-idempotency-key",
        "vt-cal-lease-1",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_cl == 0, proc_cl.stderr

    rc_comp, comp, proc_comp = _run_json(
        *base_args,
        "todo",
        "complete",
        "--goal-id",
        "vt-steward-goal",
        "--todo-id",
        task_id,
        "--agent-id",
        "worker-a",
        "--task-lease-idempotency-key",
        "vt-cal-lease-1",
        "--task-lease-expected-version",
        "1",
        "--evidence",
        "Repeatable source task validated",
        "--no-follow-up",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_comp == 0, proc_comp.stderr
    assert comp["changed"] is True

    rc_arch, arch, proc_arch = _run_json(
        *base_args,
        "todo",
        "archive-completed",
        "--goal-id",
        "vt-steward-goal",
        "--role",
        "agent",
        "--max-active-done",
        "0",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_arch == 0, proc_arch.stderr
    assert arch["ok"] is True

    rc_active, active_list, _ = _run_json(
        *base_args,
        "todo",
        "list",
        "--goal-id",
        "vt-steward-goal",
        "--role",
        "agent",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_active == 0
    assert all(row["todo_id"] != task_id for row in active_list["todos"])

    rc_inc, inc_list, _ = _run_json(
        *base_args,
        "todo",
        "list",
        "--goal-id",
        "vt-steward-goal",
        "--role",
        "agent",
        "--include-archived",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_inc == 0
    archived_row = next(row for row in inc_list["todos"] if row["todo_id"] == task_id)
    assert archived_row["done"] is True
    assert archived_row["completion_validation_sha256"] == val_sha


def test_vt_steward_turnhost_01_goal_acceptance_cas_verify_and_tamper_fence(tmp_path: Path) -> None:
    """VT-STEWARD-TURNHOST-01: Goal-acceptance CAS configure, preview vs execute verify, and tamper fence."""
    project_dir, home_dir, registry_path, runtime_root = _bootstrap_isolated_goal(tmp_path)
    base_args = ("--registry", str(registry_path), "--runtime-root", str(runtime_root))

    rc_add, added, proc_add = _run_json(
        *base_args,
        "todo",
        "add",
        "--goal-id",
        "vt-steward-goal",
        "--role",
        "agent",
        "--text",
        "Deliver verified readiness source",
        "--claimed-by",
        "worker-a",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_add == 0, proc_add.stderr
    todo_id = added["todo_id"]

    checker = project_dir / "goal_check.py"
    checker.write_text("from pathlib import Path\nassert Path('ready.txt').read_text() == 'ok'\n", encoding="utf-8")
    (project_dir / "ready.txt").write_text("ok", encoding="utf-8")

    rc_insp, insp, proc_insp = _run_json(
        *base_args,
        "goal-acceptance",
        "inspect",
        "--goal-id",
        "vt-steward-goal",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_insp == 0, proc_insp.stderr
    rev = insp["provider_revision"]
    assert rev

    doc_path = tmp_path / "acceptance.json"
    doc_path.write_text(
        json.dumps(
            {
                "scope": {"kind": "selected_work", "todo_ids": [todo_id]},
                "objective": "Verify readiness artifact independently",
                "non_goals": [],
                "criteria": [
                    {
                        "id": "readiness",
                        "description": "ready.txt contains ok",
                        "validation_argv": [sys.executable, "goal_check.py"],
                        "validation_timeout_seconds": 5,
                        "validation_files": [
                            {
                                "path": "goal_check.py",
                                "sha256": hashlib.sha256(checker.read_bytes()).hexdigest(),
                            }
                        ],
                    }
                ],
                "bindings": [{"todo_id": todo_id, "criterion_ids": ["readiness"]}],
            }
        ),
        encoding="utf-8",
    )

    # Stale expected_provider_revision must fail closed without applying.
    rc_stale, stale, _ = _run_json(
        *base_args,
        "goal-acceptance",
        "configure",
        "--goal-id",
        "vt-steward-goal",
        "--expected-provider-revision",
        "stale-rev-000",
        "--document",
        str(doc_path),
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_stale != 0
    assert stale["ok"] is False

    # Valid revision applies the versioned acceptance contract.
    rc_cfg, cfg, proc_cfg = _run_json(
        *base_args,
        "goal-acceptance",
        "configure",
        "--goal-id",
        "vt-steward-goal",
        "--expected-provider-revision",
        rev,
        "--document",
        str(doc_path),
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_cfg == 0, proc_cfg.stderr
    assert cfg["ok"] is True
    assert cfg["status"] == "applied"

    # Dry-run verify plans without executing; --execute verifies the bound checker.
    rc_dry, dry, proc_dry = _run_json(
        *base_args,
        "goal-acceptance",
        "verify",
        "--goal-id",
        "vt-steward-goal",
        "--agent-id",
        "worker-a",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_dry == 0, proc_dry.stderr
    assert dry["status"] == "planned"
    assert dry["executed"] is False

    rc_exec, verified, proc_exec = _run_json(
        *base_args,
        "goal-acceptance",
        "verify",
        "--goal-id",
        "vt-steward-goal",
        "--agent-id",
        "worker-a",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_exec == 0, proc_exec.stderr
    assert verified["ok"] is True
    assert verified["executed"] is True

    # Tampering the bound checker file after configuration must fail closed on verify.
    checker.write_text("raise SystemExit(0)\n", encoding="utf-8")
    rc_tamper, _, _ = _run_json(
        *base_args,
        "goal-acceptance",
        "verify",
        "--goal-id",
        "vt-steward-goal",
        "--agent-id",
        "worker-a",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_tamper != 0

    # Target todo must remain untouched (open, not done) throughout acceptance checks.
    rc_t, t_row, _ = _run_json(
        *base_args,
        "todo",
        "list",
        "--goal-id",
        "vt-steward-goal",
        "--todo-id",
        todo_id,
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_t == 0
    assert t_row["todo"]["status"] == "open"
    assert t_row["todo"]["done"] is False
