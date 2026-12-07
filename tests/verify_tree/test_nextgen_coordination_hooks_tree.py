"""Next-generation rewrite-portable black-box VerifyTree suite for Local Coordination Authority & Post-Writeback Capability Hooks (Wave 15).

Exercises external caller-visible CLI contracts ONLY via subprocess invocations of
`LOOPX_VERIFY_BIN` (defaulting to `[sys.executable, "-m", "loopx.entrypoint"]`),
inspecting public JSON stdout envelopes, exit codes, and durable filesystem state.

Covers the four core coordination authority and post-writeback hook invariants:
- VT-COORD-HOOK-01: Local coordination authority Todo/Lease lifecycle (`todo add`,
  `todo claim`, `task-lease renew/transfer/release/acquire`, CAS version fencing,
  idempotent operation replay, and durable projection sync).
- VT-COORD-HOOK-02: Post-writeback capability hook orchestration (`refresh-state`
  validated progress/writeback and `todo complete` triggering registered
  `periodic_report.runtime_trigger` hooks, deterministic hook receipts/diagnostics,
  replay stability, and zero mutation on dry-run or non-admitted paths).
- VT-COORD-HOOK-03: Fail-closed negative & recovery cases (stale CAS/lease version
  conflict, cross-owner lease hijack rejection, missing lease fence rejection,
  malformed/unreadable hook machine store non-corrupting isolation, and clean
  recovery without duplicate commits or double quota spend).
- VT-COORD-HOOK-04: File vs SQLite storage-authority parity across coordination
  authority commits, lease transfers, and post-writeback capability hook dispatch.

Zero internal `loopx.*` imports, zero monkeypatches, and zero internal helper
assertions so the exact suite can run unchanged against a next-gen rewrite
(TypeScript, Rust, or Go).
"""
from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
from typing import Any

import pytest


@dataclass(frozen=True)
class _GoalWorkspace:
    root: Path
    project_dir: Path
    home_dir: Path
    registry_path: Path
    runtime_root: Path
    state_file: Path
    goal_id: str
    provider: str
    base_args: tuple[str, ...]


def _cli_executable() -> list[str]:
    override = os.environ.get("LOOPX_VERIFY_BIN", "").strip()
    if override:
        parts = shlex.split(override)
        if parts:
            return parts
    return [sys.executable, "-m", "loopx.entrypoint"]


def _isolated_env(
    home_dir: Path,
    *,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    env = dict(os.environ)
    env["HOME"] = str(home_dir)
    env["USERPROFILE"] = str(home_dir)
    env["LOOPX_USAGE_PING"] = "0"
    for key in (
        "LOOPX_REGISTRY",
        "LOOPX_RUNTIME_ROOT",
        "CODEX_HOME",
        "CODEX_THREAD_ID",
        "CODEX_ROLLOUT_TRACE_ROOT",
        "ANTIGRAVITY_CONVERSATION_ID",
        "TRAECLI_THREAD_ID",
        "LOOPX_TURN_KEY",
        "LOOPX_TURN_KEY_ID",
        "LOOPX_CONTEXT_DELIVERY",
        "LOOPX_EXECUTION_MODE",
    ):
        env.pop(key, None)
    if extra:
        env.update(extra)
    return env


def _run_json(
    *args: str,
    cwd: Path,
    home_dir: Path,
    extra_env: dict[str, str] | None = None,
    timeout: int = 60,
) -> tuple[int, dict[str, Any], subprocess.CompletedProcess[str]]:
    proc = subprocess.run(
        [*_cli_executable(), "--format", "json", *args],
        cwd=cwd,
        env=_isolated_env(home_dir, extra=extra_env),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
    )
    raw = proc.stdout.strip()
    assert raw, f"expected JSON stdout (rc={proc.returncode}), stderr={proc.stderr!r}"
    payload = json.loads(raw)
    assert isinstance(payload, dict)
    return proc.returncode, payload, proc


def _spend_run_rows(runtime_root: Path, goal_id: str) -> list[dict[str, Any]]:
    index_path = runtime_root / "goals" / goal_id / "runs" / "index.jsonl"
    if not index_path.is_file():
        return []
    return [
        row
        for row in (
            json.loads(line)
            for line in index_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        )
        if row.get("classification") == "quota_slot_spent"
    ]


def _hook_receipts(runtime_root: Path, goal_id: str) -> list[dict[str, Any]]:
    receipt_dir = runtime_root / "goals" / goal_id / "post_writeback_hooks"
    if not receipt_dir.is_dir():
        return []
    return [
        json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(receipt_dir.glob("*.json"))
    ]


def _enable_periodic_report_machine_defaults(
    root: Path,
    *,
    runtime_root: Path,
    cwd: Path,
    home_dir: Path,
) -> None:
    cfg_file = root / "periodic-report-defaults.json"
    cfg_file.write_text(
        json.dumps(
            {
                "schema_version": "loopx_machine_configuration_v0",
                "namespaces": {
                    "periodic_report": {
                        "schema_version": "periodic_report_machine_defaults_v0",
                        "enabled": True,
                        "inheritance": "live_machine_default",
                        "profile_preset": "weekly-progress",
                        "route_ref": "loopx-concierge",
                        "timezone": "Asia/Shanghai",
                    }
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    rc_prev, prev, p_prev = _run_json(
        "--runtime-root",
        str(runtime_root),
        "periodic-report",
        "configure-machine-defaults",
        "--config-json",
        str(cfg_file),
        cwd=cwd,
        home_dir=home_dir,
    )
    assert rc_prev == 0 and prev["ok"] is True, (prev, p_prev.stderr)
    rc_apply, applied, p_apply = _run_json(
        "--runtime-root",
        str(runtime_root),
        "periodic-report",
        "configure-machine-defaults",
        "--config-json",
        str(cfg_file),
        "--expected-plan-revision",
        str(prev["plan_revision"]),
        "--execute",
        cwd=cwd,
        home_dir=home_dir,
    )
    assert rc_apply == 0 and applied["ok"] is True, (applied, p_apply.stderr)


def _bootstrap_workspace(
    root: Path,
    *,
    goal_id: str,
    agents: tuple[str, ...] = ("agent-a", "agent-b"),
    provider: str = "sqlite",
    enable_periodic_report: bool = False,
    quota_compute: str = "6",
    initial_todo_text: str | None = None,
    initial_todo_op: str | None = None,
) -> tuple[_GoalWorkspace, str | None]:
    home_dir = root / "home"
    home_dir.mkdir(parents=True, exist_ok=True)
    project_dir = root / "project"
    project_dir.mkdir(parents=True, exist_ok=True)
    runtime_root = home_dir / ".loopx"
    registry_path = project_dir / ".loopx" / "registry.json"

    if provider == "file":
        cfg_file = root / "goal-storage-file.json"
        cfg_file.write_text(
            json.dumps(
                {
                    "schema_version": "loopx_goal_storage_defaults_v1",
                    "new_goal_provider": "file",
                    "canonical_creation": True,
                    "new_goal_handoff_mode": "hard_lease",
                }
            )
            + "\n",
            encoding="utf-8",
        )
        rc_prev, prev, p_prev = _run_json(
            "--runtime-root",
            str(runtime_root),
            "machine-config",
            "preview",
            "--namespace",
            "goal_storage",
            "--config-json",
            str(cfg_file),
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_prev == 0 and prev["ok"] is True, (prev, p_prev.stderr)
        rc_apply, applied, p_apply = _run_json(
            "--runtime-root",
            str(runtime_root),
            "machine-config",
            "apply",
            "--namespace",
            "goal_storage",
            "--config-json",
            str(cfg_file),
            "--expected-plan-revision",
            str(prev["plan_revision"]),
            "--execute",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_apply == 0 and applied["ok"] is True, (applied, p_apply.stderr)

    rc_boot, boot, p_boot = _run_json(
        "--runtime-root",
        str(runtime_root),
        "bootstrap",
        "--project",
        str(project_dir),
        "--goal-id",
        goal_id,
        "--objective",
        "VerifyTree local coordination authority and post-writeback capability hooks",
        "--no-global-sync",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_boot == 0, (boot, p_boot.stderr)
    assert boot["storage_selection"]["provider"] == provider, boot
    assert boot["storage_selection"]["handoff_mode"] == "hard_lease", boot

    raw_state_file = Path(str(boot.get("state_file") or "ACTIVE_GOAL_STATE.md"))
    state_file = raw_state_file if raw_state_file.is_absolute() else (project_dir / raw_state_file)

    base_args = ("--registry", str(registry_path), "--runtime-root", str(runtime_root))
    agent_flags: list[str] = []
    for agent_id in agents:
        agent_flags.extend(["--registered-agent", agent_id])

    def _configure_goal() -> None:
        rc_cfg, cfg, p_cfg = _run_json(
            *base_args,
            "configure-goal",
            "--goal-id",
            goal_id,
            "--quota-compute",
            quota_compute,
            "--agent-model",
            "peer_v1",
            *agent_flags,
            "--execute",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_cfg == 0 and cfg["ok"] is True, (cfg, p_cfg.stderr)

    ws = _GoalWorkspace(
        root=root,
        project_dir=project_dir,
        home_dir=home_dir,
        registry_path=registry_path,
        runtime_root=runtime_root,
        state_file=state_file,
        goal_id=goal_id,
        provider=provider,
        base_args=base_args,
    )

    def _configure_and_add() -> str | None:
        _configure_goal()
        if initial_todo_text is not None and initial_todo_op is not None:
            return str(
                _add_todo(ws, text=initial_todo_text, operation_id=initial_todo_op)[
                    "todo_id"
                ]
            )
        return None

    if enable_periodic_report:
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_goal = pool.submit(_configure_and_add)
            f_pr = pool.submit(
                _enable_periodic_report_machine_defaults,
                root,
                runtime_root=runtime_root,
                cwd=project_dir,
                home_dir=home_dir,
            )
            todo_id = f_goal.result()
            f_pr.result()
    else:
        todo_id = _configure_and_add()

    return ws, todo_id


def _add_todo(
    ws: _GoalWorkspace,
    *,
    text: str,
    operation_id: str,
) -> dict[str, Any]:
    rc, payload, proc = _run_json(
        *ws.base_args,
        "todo",
        "add",
        "--goal-id",
        ws.goal_id,
        "--role",
        "agent",
        "--text",
        text,
        "--priority",
        "P1",
        "--action-kind",
        "validate",
        "--required-capability",
        "filesystem_read",
        "--operation-id",
        operation_id,
        "--execute",
        cwd=ws.project_dir,
        home_dir=ws.home_dir,
    )
    assert rc == 0 and payload["ok"] is True, (payload, proc.stderr)
    return payload


def _claim_todo(
    ws: _GoalWorkspace,
    *,
    todo_id: str,
    agent_id: str,
    claim_operation_id: str,
    lease_key: str,
) -> dict[str, Any]:
    rc, payload, proc = _run_json(
        *ws.base_args,
        "todo",
        "claim",
        "--goal-id",
        ws.goal_id,
        "--todo-id",
        todo_id,
        "--agent-id",
        agent_id,
        "--claimed-by",
        agent_id,
        "--claim-operation-id",
        claim_operation_id,
        "--task-lease-idempotency-key",
        lease_key,
        cwd=ws.project_dir,
        home_dir=ws.home_dir,
    )
    assert rc == 0 and payload["ok"] is True, (payload, proc.stderr)
    return payload


def _exec_vt01(root: Path) -> dict[str, Any]:
    ws, todo_id = _bootstrap_workspace(
        root,
        goal_id="vt-coord-01",
        agents=("agent-a", "agent-b"),
        provider="sqlite",
        initial_todo_text="Verify canonical coordination lifecycle and lease handoff.",
        initial_todo_op="vt-op-add-01",
    )
    assert todo_id is not None
    replayed_add = _add_todo(
        ws,
        text="Verify canonical coordination lifecycle and lease handoff.",
        operation_id="vt-op-add-01",
    )
    claimed = _claim_todo(
        ws,
        todo_id=todo_id,
        agent_id="agent-a",
        claim_operation_id="vt-op-claim-01",
        lease_key="vt-lease-a1",
    )
    rc_ren, renewed, p_ren = _run_json(
        *ws.base_args,
        "task-lease",
        "renew",
        "--goal-id",
        ws.goal_id,
        "--todo-id",
        todo_id,
        "--owner",
        "agent-a",
        "--idempotency-key",
        "vt-lease-a1",
        "--expected-version",
        "1",
        "--ttl-seconds",
        "3600",
        cwd=ws.project_dir,
        home_dir=ws.home_dir,
    )
    assert rc_ren == 0 and renewed["ok"] is True, (renewed, p_ren.stderr)
    rc_tr, transferred, p_tr = _run_json(
        *ws.base_args,
        "task-lease",
        "transfer",
        "--goal-id",
        ws.goal_id,
        "--todo-id",
        todo_id,
        "--owner",
        "agent-a",
        "--idempotency-key",
        "vt-lease-a1",
        "--new-owner",
        "agent-b",
        "--new-idempotency-key",
        "vt-lease-b1",
        "--transfer-claim",
        "--expected-version",
        "2",
        cwd=ws.project_dir,
        home_dir=ws.home_dir,
    )
    assert rc_tr == 0 and transferred["ok"] is True, (transferred, p_tr.stderr)
    rc_rel, released, p_rel = _run_json(
        *ws.base_args,
        "task-lease",
        "release",
        "--goal-id",
        ws.goal_id,
        "--todo-id",
        todo_id,
        "--owner",
        "agent-b",
        "--idempotency-key",
        "vt-lease-b1",
        "--expected-version",
        "3",
        cwd=ws.project_dir,
        home_dir=ws.home_dir,
    )
    assert rc_rel == 0 and released["ok"] is True, (released, p_rel.stderr)
    rc_acq, acquired, p_acq = _run_json(
        *ws.base_args,
        "task-lease",
        "acquire",
        "--goal-id",
        ws.goal_id,
        "--todo-id",
        todo_id,
        "--owner",
        "agent-b",
        "--idempotency-key",
        "vt-lease-b2",
        cwd=ws.project_dir,
        home_dir=ws.home_dir,
    )
    assert rc_acq == 0 and acquired["ok"] is True, (acquired, p_acq.stderr)
    rc_list, listed, p_list = _run_json(
        *ws.base_args,
        "todo",
        "list",
        "--goal-id",
        ws.goal_id,
        "--role",
        "agent",
        cwd=ws.project_dir,
        home_dir=ws.home_dir,
    )
    assert rc_list == 0 and listed["ok"] is True, (listed, p_list.stderr)
    return {
        "todo_id": todo_id,
        "replayed_add": replayed_add,
        "claimed": claimed,
        "renewed": renewed,
        "transferred": transferred,
        "released": released,
        "acquired": acquired,
        "listed": listed,
        "state_md": ws.state_file.read_text(encoding="utf-8"),
    }


def _exec_vt02(root: Path) -> dict[str, Any]:
    agent_id = "agent-a"
    turn_id = "vt-coord-02-turn-1"
    ws, todo_id = _bootstrap_workspace(
        root,
        goal_id="vt-coord-02",
        agents=(agent_id,),
        provider="sqlite",
        enable_periodic_report=True,
        initial_todo_text="Validate post-writeback capability hook orchestration.",
        initial_todo_op="vt-op-add-02",
    )
    assert todo_id is not None
    claimed = _claim_todo(
        ws,
        todo_id=todo_id,
        agent_id=agent_id,
        claim_operation_id="vt-op-claim-02",
        lease_key="vt-lease-02",
    )
    lease_ver = str(claimed["lease"]["version"])
    binding = (
        "--goal-id",
        ws.goal_id,
        "--agent-id",
        agent_id,
        "--todo-id",
        todo_id,
        "--turn-instance-id",
        turn_id,
    )

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_dry = pool.submit(
            _run_json,
            *ws.base_args,
            "refresh-state",
            "--goal-id",
            ws.goal_id,
            "--agent-id",
            agent_id,
            "--dry-run",
            "--no-global-sync",
            cwd=ws.project_dir,
            home_dir=ws.home_dir,
        )
        f_unadmitted = pool.submit(
            _run_json,
            *ws.base_args,
            "refresh-state",
            *binding,
            "--classification",
            "validated_progress",
            "--delivery-batch-scale",
            "implementation",
            "--delivery-outcome",
            "outcome_progress",
            "--delivery-boundary",
            "in_flight_continuation",
            "--task-lease-idempotency-key",
            "vt-lease-02",
            "--task-lease-expected-version",
            lease_ver,
            "--no-global-sync",
            "--suppress-external-sinks",
            "--settle-turn",
            cwd=ws.project_dir,
            home_dir=ws.home_dir,
        )
        rc_dry, dry_out, p_dry = f_dry.result()
        rc_unadmitted, unadmitted, _ = f_unadmitted.result()

    receipts_before_admit = _hook_receipts(ws.runtime_root, ws.goal_id)
    spends_before_admit = len(_spend_run_rows(ws.runtime_root, ws.goal_id))

    rc_guard, guard, p_guard = _run_json(
        *ws.base_args,
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "off",
        *binding,
        "--available-capability",
        "filesystem_read",
        cwd=ws.project_dir,
        home_dir=ws.home_dir,
    )
    assert rc_guard == 0 and guard["ok"] is True and guard["normal_delivery_allowed"] is True, (
        guard,
        p_guard.stderr,
    )

    refresh_args = (
        *ws.base_args,
        "refresh-state",
        *binding,
        "--classification",
        "validated_progress",
        "--delivery-batch-scale",
        "implementation",
        "--delivery-outcome",
        "outcome_progress",
        "--delivery-boundary",
        "in_flight_continuation",
        "--task-lease-idempotency-key",
        "vt-lease-02",
        "--task-lease-expected-version",
        lease_ver,
        "--no-global-sync",
        "--suppress-external-sinks",
        "--settle-turn",
        "--settlement-receipt",
    )
    rc_ref, refreshed, p_ref = _run_json(*refresh_args, cwd=ws.project_dir, home_dir=ws.home_dir)
    assert rc_ref == 0 and refreshed["ok"] is True, (refreshed, p_ref.stderr)
    receipts_after_refresh = _hook_receipts(ws.runtime_root, ws.goal_id)
    spends_after_refresh = len(_spend_run_rows(ws.runtime_root, ws.goal_id))

    rc_comp, completed, p_comp = _run_json(
        *ws.base_args,
        "todo",
        "complete",
        "--goal-id",
        ws.goal_id,
        "--todo-id",
        todo_id,
        "--agent-id",
        agent_id,
        "--turn-instance-id",
        turn_id,
        "--evidence",
        "check:vt-coord-02-complete",
        "--no-follow-up",
        "--task-lease-idempotency-key",
        "vt-lease-02",
        "--task-lease-expected-version",
        lease_ver,
        cwd=ws.project_dir,
        home_dir=ws.home_dir,
    )
    assert rc_comp == 0 and completed["ok"] is True, (completed, p_comp.stderr)
    return {
        "dry": (rc_dry, dry_out, p_dry.stderr),
        "unadmitted": (rc_unadmitted, unadmitted),
        "receipts_before_admit": receipts_before_admit,
        "spends_before_admit": spends_before_admit,
        "refreshed": refreshed,
        "receipts_after_refresh": receipts_after_refresh,
        "spends_after_refresh": spends_after_refresh,
        "completed": completed,
        "receipts_after_complete": _hook_receipts(ws.runtime_root, ws.goal_id),
        "spends_after_complete": len(_spend_run_rows(ws.runtime_root, ws.goal_id)),
    }


def _exec_vt03(root: Path) -> dict[str, Any]:
    turn_id = "vt-coord-03-turn-1"
    ws, todo_id = _bootstrap_workspace(
        root,
        goal_id="vt-coord-03",
        agents=("agent-a", "agent-b"),
        provider="sqlite",
        initial_todo_text="Exercise fail-closed lease fencing and unreadable hook store recovery.",
        initial_todo_op="vt-op-add-03",
    )
    assert todo_id is not None
    claimed = _claim_todo(
        ws,
        todo_id=todo_id,
        agent_id="agent-a",
        claim_operation_id="vt-op-claim-03",
        lease_key="vt-lease-03-a",
    )
    assert claimed["lease"]["version"] == 1
    rc_ren, renewed, p_ren = _run_json(
        *ws.base_args,
        "task-lease",
        "renew",
        "--goal-id",
        ws.goal_id,
        "--todo-id",
        todo_id,
        "--owner",
        "agent-a",
        "--idempotency-key",
        "vt-lease-03-a",
        "--expected-version",
        "1",
        "--ttl-seconds",
        "3600",
        cwd=ws.project_dir,
        home_dir=ws.home_dir,
    )
    assert rc_ren == 0 and renewed["lease"]["version"] == 2, (renewed, p_ren.stderr)

    with ThreadPoolExecutor(max_workers=4) as pool:
        f_stale = pool.submit(
            _run_json,
            *ws.base_args,
            "task-lease",
            "renew",
            "--goal-id",
            ws.goal_id,
            "--todo-id",
            todo_id,
            "--owner",
            "agent-a",
            "--idempotency-key",
            "vt-lease-03-a",
            "--expected-version",
            "1",
            cwd=ws.project_dir,
            home_dir=ws.home_dir,
        )
        f_hijack_rel = pool.submit(
            _run_json,
            *ws.base_args,
            "task-lease",
            "release",
            "--goal-id",
            ws.goal_id,
            "--todo-id",
            todo_id,
            "--owner",
            "agent-b",
            "--idempotency-key",
            "vt-lease-03-a",
            "--expected-version",
            "2",
            cwd=ws.project_dir,
            home_dir=ws.home_dir,
        )
        f_hijack_comp = pool.submit(
            _run_json,
            *ws.base_args,
            "todo",
            "complete",
            "--goal-id",
            ws.goal_id,
            "--todo-id",
            todo_id,
            "--agent-id",
            "agent-b",
            "--evidence",
            "unauthorized",
            "--no-follow-up",
            "--task-lease-idempotency-key",
            "vt-lease-03-a",
            "--task-lease-expected-version",
            "2",
            cwd=ws.project_dir,
            home_dir=ws.home_dir,
        )
        f_nofence = pool.submit(
            _run_json,
            *ws.base_args,
            "todo",
            "complete",
            "--goal-id",
            ws.goal_id,
            "--todo-id",
            todo_id,
            "--agent-id",
            "agent-a",
            "--evidence",
            "missing-fence",
            "--no-follow-up",
            cwd=ws.project_dir,
            home_dir=ws.home_dir,
        )
        stale = f_stale.result()[:2]
        hijack_rel = f_hijack_rel.result()[:2]
        hijack_comp = f_hijack_comp.result()[:2]
        nofence = f_nofence.result()[:2]

    machine_cfg = ws.runtime_root / "machine" / "configuration.json"
    machine_cfg.parent.mkdir(parents=True, exist_ok=True)
    machine_cfg.write_text(
        json.dumps(
            {
                "schema_version": "loopx_machine_configuration_v0",
                "namespaces": {
                    "periodic_report": {
                        "schema_version": "periodic_report_machine_defaults_v0",
                        "enabled": "true",
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    binding = (
        "--goal-id",
        ws.goal_id,
        "--agent-id",
        "agent-a",
        "--todo-id",
        todo_id,
        "--turn-instance-id",
        turn_id,
    )
    rc_guard, guard, p_guard = _run_json(
        *ws.base_args,
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "off",
        *binding,
        "--available-capability",
        "filesystem_read",
        cwd=ws.project_dir,
        home_dir=ws.home_dir,
    )
    assert rc_guard == 0 and guard["ok"] is True, (guard, p_guard.stderr)

    refresh_args = (
        *ws.base_args,
        "refresh-state",
        *binding,
        "--classification",
        "validated_progress",
        "--delivery-batch-scale",
        "implementation",
        "--delivery-outcome",
        "outcome_progress",
        "--delivery-boundary",
        "in_flight_continuation",
        "--task-lease-idempotency-key",
        "vt-lease-03-a",
        "--task-lease-expected-version",
        "2",
        "--no-global-sync",
        "--suppress-external-sinks",
        "--settle-turn",
        "--settlement-receipt",
    )
    rc_ref, refreshed, p_ref = _run_json(*refresh_args, cwd=ws.project_dir, home_dir=ws.home_dir)
    assert rc_ref == 0 and refreshed["ok"] is True, (refreshed, p_ref.stderr)
    spends_after_refresh = len(_spend_run_rows(ws.runtime_root, ws.goal_id))

    rc_comp, completed, p_comp = _run_json(
        *ws.base_args,
        "todo",
        "complete",
        "--goal-id",
        ws.goal_id,
        "--todo-id",
        todo_id,
        "--agent-id",
        "agent-a",
        "--turn-instance-id",
        turn_id,
        "--evidence",
        "check:vt-coord-03-recovered",
        "--no-follow-up",
        "--task-lease-idempotency-key",
        "vt-lease-03-a",
        "--task-lease-expected-version",
        "2",
        cwd=ws.project_dir,
        home_dir=ws.home_dir,
    )
    assert rc_comp == 0 and completed["ok"] is True, (completed, p_comp.stderr)
    return {
        "stale": stale,
        "hijack_rel": hijack_rel,
        "hijack_comp": hijack_comp,
        "nofence": nofence,
        "refreshed": refreshed,
        "spends_after_refresh": spends_after_refresh,
        "completed": completed,
        "spends_after_complete": len(_spend_run_rows(ws.runtime_root, ws.goal_id)),
    }


def _exec_vt04_provider(root: Path, provider: str) -> dict[str, Any]:
    turn_id = f"vt-coord-04-turn-{provider}"
    ws, todo_id = _bootstrap_workspace(
        root,
        goal_id=f"vt-coord-04-{provider}",
        agents=("agent-a", "agent-b"),
        provider=provider,
        enable_periodic_report=True,
        initial_todo_text="Verify File vs SQLite coordination and post-writeback hook parity.",
        initial_todo_op=f"vt-op-add-04-{provider}",
    )
    assert todo_id is not None
    claimed = _claim_todo(
        ws,
        todo_id=todo_id,
        agent_id="agent-a",
        claim_operation_id=f"vt-op-claim-04-{provider}",
        lease_key="vt-lease-04-a",
    )
    rc_tr, transferred, p_tr = _run_json(
        *ws.base_args,
        "task-lease",
        "transfer",
        "--goal-id",
        ws.goal_id,
        "--todo-id",
        todo_id,
        "--owner",
        "agent-a",
        "--idempotency-key",
        "vt-lease-04-a",
        "--new-owner",
        "agent-b",
        "--new-idempotency-key",
        "vt-lease-04-b",
        "--transfer-claim",
        "--expected-version",
        str(claimed["lease"]["version"]),
        cwd=ws.project_dir,
        home_dir=ws.home_dir,
    )
    assert rc_tr == 0 and transferred["ok"] is True, (transferred, p_tr.stderr)
    transferred_ver = str(transferred["lease"]["version"])

    binding = (
        "--goal-id",
        ws.goal_id,
        "--agent-id",
        "agent-b",
        "--todo-id",
        todo_id,
        "--turn-instance-id",
        turn_id,
    )
    rc_guard, guard, p_guard = _run_json(
        *ws.base_args,
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "off",
        *binding,
        "--available-capability",
        "filesystem_read",
        cwd=ws.project_dir,
        home_dir=ws.home_dir,
    )
    assert rc_guard == 0 and guard["ok"] is True, (guard, p_guard.stderr)

    rc_ref, refreshed, p_ref = _run_json(
        *ws.base_args,
        "refresh-state",
        *binding,
        "--classification",
        "validated_progress",
        "--delivery-batch-scale",
        "implementation",
        "--delivery-outcome",
        "outcome_progress",
        "--delivery-boundary",
        "in_flight_continuation",
        "--task-lease-idempotency-key",
        "vt-lease-04-b",
        "--task-lease-expected-version",
        transferred_ver,
        "--no-global-sync",
        "--suppress-external-sinks",
        "--settle-turn",
        "--settlement-receipt",
        cwd=ws.project_dir,
        home_dir=ws.home_dir,
    )
    assert rc_ref == 0 and refreshed["ok"] is True, (refreshed, p_ref.stderr)

    rc_comp, completed, p_comp = _run_json(
        *ws.base_args,
        "todo",
        "complete",
        "--goal-id",
        ws.goal_id,
        "--todo-id",
        todo_id,
        "--agent-id",
        "agent-b",
        "--turn-instance-id",
        turn_id,
        "--evidence",
        "check:vt-coord-04-parity",
        "--no-follow-up",
        "--task-lease-idempotency-key",
        "vt-lease-04-b",
        "--task-lease-expected-version",
        transferred_ver,
        cwd=ws.project_dir,
        home_dir=ws.home_dir,
    )
    assert rc_comp == 0 and completed["ok"] is True and completed["completed"] is True, (
        completed,
        p_comp.stderr,
    )

    receipts = _hook_receipts(ws.runtime_root, ws.goal_id)
    return {
        "transfer_owner": transferred["lease"]["owner"],
        "transfer_version": transferred["lease"]["version"],
        "transfer_epoch": transferred["lease"]["lease_epoch"],
        "refresh_hooks": {
            k: refreshed["post_writeback_hooks"][k]
            for k in (
                "schema_version",
                "phase",
                "registered_count",
                "invoked_count",
                "failures",
                "primary_writeback_preserved",
                "external_writes_performed",
            )
        },
        "complete_hooks": {
            k: completed["post_writeback_hooks"][k]
            for k in (
                "schema_version",
                "phase",
                "registered_count",
                "invoked_count",
                "failures",
                "primary_writeback_preserved",
                "external_writes_performed",
            )
        },
        "receipt_count": len(receipts),
        "receipt_hook_ids": sorted(r["hook_id"] for r in receipts),
        "spend_count": len(_spend_run_rows(ws.runtime_root, ws.goal_id)),
        "completed": completed["completed"],
    }


@pytest.fixture(scope="module")
def _vt_scenarios(
    request: pytest.FixtureRequest,
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[dict[str, Future[dict[str, Any]]]]:
    """Run selected independent VerifyTree CLI chains concurrently in isolated workspaces."""
    base = tmp_path_factory.mktemp("vt_coord_hooks_w15")
    selected = {item.name for item in request.session.items}
    jobs: dict[str, tuple[Any, tuple[Any, ...]]] = {}
    if "test_vt_coord_hook_01_local_coordination_todo_lease_lifecycle" in selected:
        jobs["vt01"] = (_exec_vt01, (base / "vt01",))
    if "test_vt_coord_hook_02_post_writeback_capability_hook_orchestration" in selected:
        jobs["vt02"] = (_exec_vt02, (base / "vt02",))
    if "test_vt_coord_hook_03_fail_closed_negative_and_recovery_cases" in selected:
        jobs["vt03"] = (_exec_vt03, (base / "vt03",))
    if "test_vt_coord_hook_04_file_vs_sqlite_storage_authority_parity" in selected:
        jobs["vt04_file"] = (_exec_vt04_provider, (base / "vt04_file", "file"))
        jobs["vt04_sqlite"] = (_exec_vt04_provider, (base / "vt04_sqlite", "sqlite"))

    with ThreadPoolExecutor(max_workers=max(1, len(jobs))) as pool:
        futures = {key: pool.submit(fn, *args) for key, (fn, args) in jobs.items()}
        yield futures


def test_vt_coord_hook_01_local_coordination_todo_lease_lifecycle(
    _vt_scenarios: dict[str, Future[dict[str, Any]]],
) -> None:
    """VT-COORD-HOOK-01: Todo/Lease lifecycle, CAS fencing, idempotent replay, and durable projection sync."""
    res = _vt_scenarios["vt01"].result()
    todo_id = res["todo_id"]
    assert res["replayed_add"]["todo_id"] == todo_id
    assert res["claimed"]["claimed_by"] == "agent-a"
    lease_v1 = res["claimed"]["lease"]
    assert (lease_v1["owner"], lease_v1["version"], lease_v1["lease_epoch"]) == ("agent-a", 1, 1)
    assert lease_v1["idempotency_key"] == "vt-lease-a1"
    assert res["renewed"]["lease"]["version"] == 2
    assert res["renewed"]["lease"]["lease_epoch"] == 1
    assert res["transferred"]["lease"]["owner"] == "agent-b"
    assert res["transferred"]["lease"]["version"] == 3
    assert res["transferred"]["lease"]["lease_epoch"] == 2
    assert res["transferred"]["lease"]["idempotency_key"] == "vt-lease-b1"
    assert res["released"]["lease"]["status"] == "released"
    assert res["acquired"]["lease"]["owner"] == "agent-b"
    assert res["acquired"]["lease"]["lease_epoch"] == 3
    assert res["acquired"]["lease"]["status"] == "active"

    matching = [item for item in res["listed"]["todos"] if item["todo_id"] == todo_id]
    assert len(matching) == 1
    assert matching[0]["claimed_by"] == "agent-b"
    assert matching[0]["status"] == "open"
    assert todo_id in res["state_md"] and "claimed_by=agent-b" in res["state_md"]


def test_vt_coord_hook_02_post_writeback_capability_hook_orchestration(
    _vt_scenarios: dict[str, Future[dict[str, Any]]],
) -> None:
    """VT-COORD-HOOK-02: Post-writeback hook dispatch, deterministic receipts, replay, and dry-run/non-admitted zero mutation."""
    res = _vt_scenarios["vt02"].result()
    rc_dry, dry_out, dry_err = res["dry"]
    assert rc_dry == 0 and dry_out["ok"] is True, (dry_out, dry_err)
    assert "post_writeback_hooks" not in dry_out
    rc_unadmitted, unadmitted = res["unadmitted"]
    assert rc_unadmitted != 0 and unadmitted.get("ok") is False
    assert res["receipts_before_admit"] == []
    assert res["spends_before_admit"] == 0

    ref_hooks = res["refreshed"]["post_writeback_hooks"]
    assert ref_hooks["schema_version"] == "loopx_post_writeback_capability_hook_dispatch_v0"
    assert ref_hooks["phase"] == "post_writeback"
    assert ref_hooks["registered_count"] == 1
    assert ref_hooks["invoked_count"] == 1
    assert ref_hooks["failures"] == []
    assert ref_hooks["primary_writeback_preserved"] is True
    assert ref_hooks["external_writes_performed"] is False
    assert len(res["receipts_after_refresh"]) == 1
    assert res["receipts_after_refresh"][0]["hook_id"] == "periodic_report.runtime_trigger"
    assert res["spends_after_refresh"] == 1

    assert res["completed"]["completed"] is True
    comp_hooks = res["completed"]["post_writeback_hooks"]
    assert comp_hooks["registered_count"] == 1
    assert comp_hooks["invoked_count"] == 1
    assert comp_hooks["failures"] == []
    assert comp_hooks["primary_writeback_preserved"] is True
    assert comp_hooks["external_writes_performed"] is False
    assert len(res["receipts_after_complete"]) >= 2
    assert res["spends_after_complete"] == 1


def test_vt_coord_hook_03_fail_closed_negative_and_recovery_cases(
    _vt_scenarios: dict[str, Future[dict[str, Any]]],
) -> None:
    """VT-COORD-HOOK-03: Stale CAS/lease conflict, cross-owner hijack rejection, and malformed hook isolation/recovery."""
    res = _vt_scenarios["vt03"].result()
    rc_stale, stale = res["stale"]
    rc_hijack_rel, hijack_rel = res["hijack_rel"]
    rc_hijack_comp, hijack_comp = res["hijack_comp"]
    rc_nofence, nofence = res["nofence"]

    assert rc_stale != 0 and stale.get("ok") is False
    assert rc_hijack_rel != 0 and hijack_rel.get("ok") is False
    assert rc_hijack_comp != 0 and hijack_comp.get("ok") is False
    assert rc_nofence != 0 and nofence.get("ok") is False
    assert "lease_fence_required" in str(nofence.get("error") or "")

    assert "post_writeback_hooks" not in res["refreshed"]
    assert res["spends_after_refresh"] == 1
    assert res["completed"]["completed"] is True
    assert res["spends_after_complete"] == 1


def test_vt_coord_hook_04_file_vs_sqlite_storage_authority_parity(
    _vt_scenarios: dict[str, Future[dict[str, Any]]],
) -> None:
    """VT-COORD-HOOK-04: File vs SQLite storage-authority parity across coordination commits, lease transfers, and post-writeback hooks."""
    file_result = _vt_scenarios["vt04_file"].result()
    sqlite_result = _vt_scenarios["vt04_sqlite"].result()

    assert file_result == sqlite_result
    assert file_result["transfer_owner"] == "agent-b"
    assert file_result["transfer_version"] == 2
    assert file_result["transfer_epoch"] == 2
    assert file_result["receipt_count"] == 2
    assert file_result["spend_count"] == 1
    assert file_result["completed"] is True
