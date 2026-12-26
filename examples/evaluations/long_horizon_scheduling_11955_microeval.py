#!/usr/bin/env python3
"""Deterministic dual-backend micro-evaluation for Issue #11955 scheduling & replanning.

Exercises real LoopX CLI (File + SQLite canonical authority) and TypeScript
control-plane entrypoints inside disposable temporary directories with zero LLM
tokens, zero network access, and public-safe JSON/Markdown reporting.

Usage:
    uv run --extra test python examples/evaluations/long_horizon_scheduling_11955_microeval.py \
        --backends file,sqlite --format json
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import shlex
import statistics
import subprocess
import sys
import tempfile
import time
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from loopx.control_plane.effect_runtime import (  # noqa: E402
    effect_runtime_request_scope,
    effect_runtime_result,
)
from loopx.control_plane.runtime.run_context_retention import (  # noqa: E402
    latest_runs_with_agent_context,
)
from loopx.control_plane.status.autonomous_replan_projection import (  # noqa: E402
    autonomous_replan_periodic_review_from_runs,
)
from loopx.control_plane.todos.quota_selection import (  # noqa: E402
    _decode_quota_planning_wire,
    project_quota_planning,
)
from loopx.control_plane.todos.resume_planning import (  # noqa: E402
    build_referenced_todo_resume_planning_request,
)
from loopx.control_plane.turn_driver.decision_capture import (  # noqa: E402
    prepare_turn_decision_capture,
)
from loopx.control_plane.turn_driver.executor import (  # noqa: E402
    build_loopx_turn_host_request,
)
from loopx.control_plane.turn_driver.host_candidate import (  # noqa: E402
    extract_turn_authority,
)
from loopx.control_plane.work_items.action_portfolio import (  # noqa: E402
    build_quota_planning_packet,
)
from loopx.control_plane.work_items.progress_observation import (  # noqa: E402
    build_replan_action_packet,
    build_replan_context,
    semantic_delta_from_writeback,
)
from loopx.history import (  # noqa: E402
    append_run_index_record,
    reserve_unique_run_paths,
)
from loopx.status import collect_status  # noqa: E402

SCHEMA_VERSION = "long_horizon_scheduling_11955_microeval_v0"
GOAL_ID = "microeval-11955-goal"
AGENT_ID = "agent-primary"
PEER_AGENT_ID = "agent-peer"


@dataclass
class ScenarioResult:
    scenario_id: str
    category: str
    backend: str
    baseline_required: bool
    target_pr: str | None
    status: str  # "passed" | "baseline_gap" | "failed"
    elapsed_ms: float
    mis_interruptions: int
    unchanged_poll_quota_spend: int
    overdue_surfaced: bool
    replay_idempotent: bool | None
    detail: str
    control_plane_payload_bytes: int = 0
    overdue_burst_count: int = 0
    replan_checks: int = 0


def _run_cli(
    registry: Path,
    runtime_root: Path,
    *args: str,
    cwd: Path,
) -> tuple[int, dict[str, Any]]:
    env = {
        **os.environ,
        "PYTHONPATH": str(REPO_ROOT),
        "LOOPX_USAGE_PING": "0",
        "GIT_CEILING_DIRECTORIES": str(cwd.parent.resolve()),
    }
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.entrypoint",
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime_root),
            "--format",
            "json",
            *args,
        ],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    raw = proc.stdout.strip()
    if not raw:
        return proc.returncode, {"stderr": proc.stderr.strip()[:400]}
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return proc.returncode, parsed
        return proc.returncode, {"payload": parsed}
    except json.JSONDecodeError:
        return proc.returncode, {"raw_stdout": raw[:400], "stderr": proc.stderr.strip()[:400]}


def _init_goal(
    root: Path,
    *,
    provider: str,
) -> tuple[Path, Path, Path]:
    project = root / "project"
    runtime_root = root / "runtime"
    project.mkdir(parents=True, exist_ok=True)
    (runtime_root / "machine").mkdir(parents=True, exist_ok=True)
    (runtime_root / "machine" / "configuration.json").write_text(
        json.dumps(
            {
                "schema_version": "loopx_machine_configuration_v0",
                "namespaces": {
                    "goal_storage": {
                        "schema_version": "loopx_goal_storage_defaults_v1",
                        "new_goal_provider": provider,
                        "canonical_creation": True,
                        "new_goal_handoff_mode": "hard_lease",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    registry = project / ".loopx" / "registry.json"
    rc, boot = _run_cli(
        registry,
        runtime_root,
        "bootstrap",
        "--project",
        str(project),
        "--goal-id",
        GOAL_ID,
        "--objective",
        "Verify #11955 scheduling, monitor catch-up, and zero-spend replay invariants.",
        "--no-global-sync",
        cwd=project,
    )
    if rc != 0:
        raise RuntimeError(f"bootstrap failed ({provider}): {boot}")
    rc, cfg = _run_cli(
        registry,
        runtime_root,
        "configure-goal",
        "--goal-id",
        GOAL_ID,
        "--registered-agent",
        AGENT_ID,
        "--registered-agent",
        PEER_AGENT_ID,
        "--agent-model",
        "peer_v1",
        "--write-scope",
        "**",
        "--execute",
        cwd=project,
    )
    if rc != 0:
        raise RuntimeError(f"configure-goal failed ({provider}): {cfg}")
    return project, runtime_root, registry


def _add_todo(
    registry: Path,
    runtime_root: Path,
    project: Path,
    *,
    priority: str,
    text: str,
    claimed_by: str = AGENT_ID,
    task_class: str = "advancement_task",
    action_kind: str = "implement",
    target_key: str | None = None,
    cadence: str | None = None,
    next_due_at: str | None = None,
    expires_at: str | None = None,
    watch_only: bool = False,
    required_capabilities: tuple[str, ...] = (),
) -> str:
    args: list[str] = [
        "todo",
        "add",
        "--goal-id",
        GOAL_ID,
        "--role",
        "agent",
        "--priority",
        priority,
        "--text",
        text,
        "--claimed-by",
        claimed_by,
        "--task-class",
        task_class,
        "--action-kind",
        action_kind,
        "--execute",
    ]
    if target_key:
        args.extend(["--target-key", target_key])
    if cadence:
        args.extend(["--cadence", cadence])
    if next_due_at:
        args.extend(["--next-due-at", next_due_at])
    if watch_only:
        args.append("--watch-only")
    elif task_class == "continuous_monitor":
        args.extend(["--expires-at", expires_at or "2099-12-31T23:59:59Z"])
    for cap in required_capabilities:
        args.extend(["--required-capability", cap])
    rc, added = _run_cli(registry, runtime_root, *args, cwd=project)
    if rc != 0:
        raise RuntimeError(f"todo add failed: {added}")
    todo_id = str(added.get("todo_id") or "")
    if not todo_id:
        raise RuntimeError(f"todo add returned no todo_id: {added}")
    return todo_id


def _claim_todo(
    registry: Path,
    runtime_root: Path,
    project: Path,
    *,
    todo_id: str,
    agent_id: str = AGENT_ID,
) -> None:
    rc, claimed = _run_cli(
        registry,
        runtime_root,
        "todo",
        "claim",
        "--goal-id",
        GOAL_ID,
        "--todo-id",
        todo_id,
        "--agent-id",
        agent_id,
        "--claimed-by",
        agent_id,
        cwd=project,
    )
    if rc != 0:
        raise RuntimeError(f"todo claim failed: {claimed}")


def _extract_projected_poll_args(command: str, *, turn_instance_id: str) -> list[str]:
    tokens = shlex.split(command)
    # Strip leading binary and global flags up to "quota".
    quota_idx = tokens.index("quota")
    args = tokens[quota_idx:]
    if "--turn-instance-id" not in args:
        args.extend(["--turn-instance-id", turn_instance_id])
    return args


def _count_runs(runtime_root: Path, *, classification: str | None = None, spent_only: bool = False) -> int:
    runs_dir = runtime_root / "goals" / GOAL_ID / "runs"
    if not runs_dir.exists():
        return 0
    total = 0
    for path in sorted(runs_dir.glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        if classification is not None and payload.get("classification") != classification:
            continue
        if spent_only and payload.get("classification") != "quota_slot_spent":
            continue
        total += 1
    return total


def _scenario_overdue_auxiliary_monitor(root: Path, *, provider: str, legacy: bool) -> ScenarioResult:
    started = time.perf_counter()
    scenario_id = (
        f"{provider}_legacy_next_due_only_monitor_replay"
        if legacy
        else f"{provider}_overdue_auxiliary_monitor_replay"
    )
    project, runtime_root, registry = _init_goal(root, provider=provider)
    adv_id = _add_todo(
        registry,
        runtime_root,
        project,
        priority="P0",
        text="Primary long-horizon engineering task",
    )
    _claim_todo(registry, runtime_root, project, todo_id=adv_id)
    mon_id = _add_todo(
        registry,
        runtime_root,
        project,
        priority="P2",
        text="Observe overdue external signal",
        task_class="continuous_monitor",
        action_kind="observe",
        target_key="microeval-signal",
        cadence=None if legacy else "5m",
        next_due_at="2001-01-01T00:00:00Z",
    )
    _claim_todo(registry, runtime_root, project, todo_id=mon_id)
    turn_id = f"turn-microeval-{'legacy' if legacy else 'recurring'}-{provider}"
    guard_args = (
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "off",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--turn-instance-id",
        turn_id,
        "--available-capability",
        "network",
        "--available-capability",
        "external_evidence_poll",
    )
    rc, before = _run_cli(registry, runtime_root, *guard_args, cwd=project)
    selected_id = (before.get("selected_todo") or {}).get("todo_id")
    mis_interruptions = 0 if selected_id == adv_id else 1
    aux = ((before.get("interaction_contract") or {}).get("cli_channel") or {}).get(
        "auxiliary_monitor_poll"
    ) or {}
    overdue_surfaced = aux.get("selected_todo_id") == mon_id and aux.get("availability") == "ready"
    replay_ok = False
    spend_count = _count_runs(runtime_root, spent_only=True)
    detail = "ok"
    ok = rc == 0 and mis_interruptions == 0 and overdue_surfaced and aux.get("preempts_advancement") is False
    if ok:
        poll_args = _extract_projected_poll_args(str(aux["command"]), turn_instance_id=turn_id)
        if "--result-hash" in poll_args:
            poll_args[poll_args.index("--result-hash") + 1] = "stable-microeval-hash"
        if legacy:
            poll_args.extend(["--next-due-at", "2099-01-01T00:00:00Z"])
        rc1, poll1 = _run_cli(registry, runtime_root, *poll_args, cwd=project)
        rc2, poll2 = _run_cli(registry, runtime_root, *poll_args, cwd=project)
        rc_list, listed = _run_cli(
            registry, runtime_root, "todo", "list", "--goal-id", GOAL_ID, "--role", "agent", cwd=project
        )
        saved: dict[str, Any] = next(
            (item for item in listed.get("todos", []) if isinstance(item, dict) and item.get("todo_id") == mon_id),
            {},
        )
        spend_count = _count_runs(runtime_root, spent_only=True)
        replay_ok = (
            rc1 == 0
            and rc2 == 0
            and poll1.get("replayed") is False
            and poll2.get("replayed") is True
            and poll1.get("material_change") is False
            and spend_count == 0
            and rc_list == 0
            and saved.get("result_hash") == "stable-microeval-hash"
        )
        if replay_ok and legacy:
            replay_ok = not saved.get("cadence") and saved.get("next_due_at") == "2099-01-01T00:00:00Z"
        elif replay_ok and not legacy:
            due = datetime.fromisoformat(str(saved["next_due_at"]))
            checked = datetime.fromisoformat(str(saved["last_checked_at"]))
            replay_ok = saved.get("cadence") == "5m" and (due - checked) == timedelta(minutes=5)
        ok = replay_ok
        if not ok:
            detail = f"poll_or_readback_mismatch rc=({rc1},{rc2},{rc_list}) spend={spend_count}"
    else:
        detail = f"guard_mismatch rc={rc} selected={selected_id} aux_todo={aux.get('selected_todo_id')}"
    elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
    return ScenarioResult(
        scenario_id=scenario_id,
        category="legacy_monitor_replay" if legacy else "overdue_monitor_replay",
        backend=provider,
        baseline_required=True,
        target_pr=None,
        status="passed" if ok else "failed",
        elapsed_ms=elapsed_ms,
        mis_interruptions=mis_interruptions,
        unchanged_poll_quota_spend=spend_count,
        overdue_surfaced=overdue_surfaced,
        replay_idempotent=replay_ok,
        detail=detail,
    )


def _scenario_restricted_monitor_denial(root: Path, *, provider: str) -> ScenarioResult:
    started = time.perf_counter()
    project, runtime_root, registry = _init_goal(root, provider=provider)
    adv_id = _add_todo(
        registry,
        runtime_root,
        project,
        priority="P0",
        text="Protected P0 engineering task",
    )
    _claim_todo(registry, runtime_root, project, todo_id=adv_id)
    _add_todo(
        registry,
        runtime_root,
        project,
        priority="P0",
        text="Private restricted monitor",
        task_class="continuous_monitor",
        action_kind="private_review",
        target_key="restricted-monitor",
        cadence="5m",
        next_due_at="2001-01-01T00:00:00Z",
        required_capabilities=("restricted_private_tool",),
    )
    rc, guard = _run_cli(
        registry,
        runtime_root,
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "off",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--turn-instance-id",
        f"turn-microeval-denial-{provider}",
        cwd=project,
    )
    selected_id = (guard.get("selected_todo") or {}).get("todo_id")
    lane = (guard.get("work_lane_contract") or {}).get("lane")
    aux = (guard.get("work_lane_contract") or {}).get("auxiliary_monitor_poll")
    spend_count = _count_runs(runtime_root, spent_only=True)
    mis_interruptions = 0 if (selected_id == adv_id and lane == "advancement_task") else 1
    ok = rc == 0 and mis_interruptions == 0 and aux is None and spend_count == 0
    return ScenarioResult(
        scenario_id=f"{provider}_restricted_monitor_denial_p0_protection",
        category="denial_and_p0_protection",
        backend=provider,
        baseline_required=True,
        target_pr=None,
        status="passed" if ok else "failed",
        elapsed_ms=round((time.perf_counter() - started) * 1000.0, 2),
        mis_interruptions=mis_interruptions,
        unchanged_poll_quota_spend=spend_count,
        overdue_surfaced=False,
        replay_idempotent=None,
        detail="ok" if ok else f"rc={rc} selected={selected_id} lane={lane} aux={bool(aux)}",
    )


def _scenario_material_signal_and_managed_host(root: Path, *, provider: str) -> ScenarioResult:
    started = time.perf_counter()
    project, runtime_root, registry = _init_goal(root, provider=provider)
    adv_id = _add_todo(
        registry,
        runtime_root,
        project,
        priority="P0",
        text="Primary task under managed host",
    )
    _claim_todo(registry, runtime_root, project, todo_id=adv_id)
    mon_id = _add_todo(
        registry,
        runtime_root,
        project,
        priority="P2",
        text="Monitor external signal transition",
        task_class="continuous_monitor",
        action_kind="observe",
        target_key="material-signal",
        cadence="5m",
        next_due_at="2001-01-01T00:00:00Z",
    )
    _claim_todo(registry, runtime_root, project, todo_id=mon_id)
    host_dir = root / "isolated-host"
    host_dir.mkdir(parents=True, exist_ok=True)
    host_script = (
        "import json, sys\n"
        "req = json.load(sys.stdin)\n"
        "wc = req['work_contract']\n"
        "ch = wc['interaction_contract']\n"
        "agent_aux = ch['agent_channel'].get('auxiliary_monitor_poll') or {}\n"
        "cli_aux = ch['cli_channel'].get('auxiliary_monitor_poll') or {}\n"
        f"assert wc['selected_todo']['todo_id'] == {adv_id!r}\n"
        f"assert agent_aux.get('selected_todo_id') == {mon_id!r}\n"
        "assert cli_aux.get('availability') == 'turn_binding_required' and 'command' not in cli_aux\n"
        "json.dump({'schema_version': 'loopx_turn_result_v0', 'turn_key': req['turn_key'], "
        "'completed_phases': ['host_execute', 'typed_result'], 'result_kind': 'wait', "
        "'classification': 'microeval_wait', 'summary': 'Observed auxiliary signal.', "
        "'recommended_action': 'Hold wait.', 'next_action': 'Hold wait.'}, sys.stdout)\n"
    )
    rc_host, host_res = _run_cli(
        registry,
        runtime_root,
        "turn",
        "run-once",
        "--host",
        "generic-cli",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--turn-instance-id",
        f"turn-microeval-managed-{provider}",
        "--project",
        str(host_dir),
        "--host-adapter-request-schema",
        "loopx_turn_host_request_v1",
        "--host-adapter-command-json",
        json.dumps([sys.executable, "-c", host_script]),
        "--validation-command-json",
        json.dumps([sys.executable, "-c", "import json,sys; json.load(sys.stdin)"]),
        "--no-global-sync",
        "--execute",
        cwd=project,
    )
    # Now trigger a material external signal via heartbeat monitor-poll.
    turn_poll = f"turn-microeval-signal-{provider}"
    rc_g, guard = _run_cli(
        registry,
        runtime_root,
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "off",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--turn-instance-id",
        turn_poll,
        "--available-capability",
        "network",
        "--available-capability",
        "external_evidence_poll",
        cwd=project,
    )
    aux = ((guard.get("interaction_contract") or {}).get("cli_channel") or {}).get(
        "auxiliary_monitor_poll"
    ) or {}
    signal_ok = False
    if rc_g == 0 and aux.get("material_change_command"):
        poll_args = _extract_projected_poll_args(
            str(aux["material_change_command"]), turn_instance_id=turn_poll
        )
        if "--result-hash" in poll_args:
            poll_args[poll_args.index("--result-hash") + 1] = "signal-changed-v2"
        rc_p, poll = _run_cli(registry, runtime_root, *poll_args, cwd=project)
        signal_ok = rc_p == 0 and poll.get("material_change") is True
    spend_count = _count_runs(runtime_root, spent_only=True)
    managed_ok = rc_host == 0 and host_res.get("result_kind") == "wait"
    ok = managed_ok and signal_ok and spend_count == 0
    return ScenarioResult(
        scenario_id=f"{provider}_material_signal_and_managed_host",
        category="new_signal_and_managed_host",
        backend=provider,
        baseline_required=True,
        target_pr=None,
        status="passed" if ok else "failed",
        elapsed_ms=round((time.perf_counter() - started) * 1000.0, 2),
        mis_interruptions=0 if managed_ok else 1,
        unchanged_poll_quota_spend=spend_count,
        overdue_surfaced=bool(aux.get("selected_todo_id") == mon_id),
        replay_idempotent=None,
        detail="ok" if ok else f"managed_ok={managed_ok} signal_ok={signal_ok} spend={spend_count}",
    )


def _scenario_ts_restricted_preemption_skip() -> ScenarioResult:
    started = time.perf_counter()
    work = {
        "todo_id": "todo_p1_work",
        "priority": "P1",
        "status": "open",
        "task_class": "advancement_task",
        "action_kind": "implement",
        "claimed_by": AGENT_ID,
        "text": "[P1] Active advancement work",
    }
    restricted = {
        "todo_id": "todo_restricted_p0",
        "priority": "P0",
        "status": "open",
        "task_class": "continuous_monitor",
        "action_kind": "private_material",
        "claimed_by": AGENT_ID,
        "next_due_at": "2026-09-20T00:00:00Z",
        "cadence": "30m",
        "text": "[P0] Restricted private monitor",
    }
    eligible = {
        "todo_id": "todo_eligible_p2",
        "priority": "P2",
        "status": "open",
        "task_class": "continuous_monitor",
        "action_kind": "monitor",
        "claimed_by": AGENT_ID,
        "next_due_at": "2026-09-20T00:00:00Z",
        "cadence": "30m",
        "text": "[P2] Eligible public monitor",
    }
    with effect_runtime_request_scope():
        result = project_quota_planning(
            {"open_count": 3, "monitor_writeback": {"supported": True}},
            all_open_items=[work, restricted, eligible],
            source_open_count=3,
            agent_identity={"agent_id": AGENT_ID},
            filter_user_gate_blocks_agent=False,
            available_capabilities=["network", "external_evidence_poll"],
            current_time="2026-09-20T02:00:00Z",
        )
    due_items = (result.get("lanes") or {}).get("non_watch_only_monitor_due_items") or []
    first_id = due_items[0].get("todo_id") if due_items else None
    passed = first_id == "todo_eligible_p2"
    return ScenarioResult(
        scenario_id="ts_restricted_p0_monitor_preemption_skip",
        category="ts_preemption_ranking",
        backend="ts_control_plane",
        baseline_required=False,
        target_pr="#12042",
        status="passed" if passed else "baseline_gap",
        elapsed_ms=round((time.perf_counter() - started) * 1000.0, 2),
        mis_interruptions=0,
        unchanged_poll_quota_spend=0,
        overdue_surfaced=passed,
        replay_idempotent=None,
        detail=f"first_due={first_id}",
    )


def _scenario_ts_thin_turn_due_visibility(root: Path, *, provider: str = "sqlite") -> ScenarioResult:
    started = time.perf_counter()
    project, runtime_root, registry = _init_goal(root, provider=provider)
    adv_id = _add_todo(
        registry,
        runtime_root,
        project,
        priority="P1",
        text="Primary advancement task for thin projection",
    )
    _claim_todo(registry, runtime_root, project, todo_id=adv_id)
    rc_add, _ = _run_cli(
        registry,
        runtime_root,
        "todo",
        "add",
        "--goal-id",
        GOAL_ID,
        "--role",
        "agent",
        "--priority",
        "P2",
        "--text",
        "Overdue watch_only legacy monitor",
        "--claimed-by",
        AGENT_ID,
        "--task-class",
        "continuous_monitor",
        "--action-kind",
        "monitor",
        "--target-key",
        "thin-legacy-watch",
        "--next-due-at",
        "2001-01-01T00:00:00Z",
        "--watch-only",
        "--execute",
        cwd=project,
    )
    if rc_add != 0:
        raise RuntimeError("failed to add watch_only monitor for thin projection check")
    rc_plan, plan = _run_cli(
        registry,
        runtime_root,
        "turn",
        "plan",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--turn-instance-id",
        "turn-microeval-thin-vis",
        "--host",
        "generic-cli",
        "--execution-mode",
        "isolated-headless",
        "--include-transaction-detail",
        cwd=project,
    )
    if rc_plan != 0:
        raise RuntimeError(f"turn plan failed: {plan}")
    captured = prepare_turn_decision_capture(
        plan,
        journal_path=root / "journal.json",
        decision=plan["work_contract"],
        existing_journal=False,
    )
    model = extract_turn_authority(build_loopx_turn_host_request(captured))["_model_input"]
    summary = (model.get("task_context") or {}).get("agent_todo_summary") or {}
    passed = (
        summary.get("monitor_due_count") == 1
        and summary.get("watch_only_monitor_due_count") == 1
    )
    return ScenarioResult(
        scenario_id="ts_thin_turn_due_and_legacy_monitor_visibility",
        category="ts_thin_visibility",
        backend="ts_control_plane",
        baseline_required=False,
        target_pr="#12045",
        status="passed" if passed else "baseline_gap",
        elapsed_ms=round((time.perf_counter() - started) * 1000.0, 2),
        mis_interruptions=0,
        unchanged_poll_quota_spend=0,
        overdue_surfaced=passed,
        replay_idempotent=None,
        detail=f"thin_due={summary.get('monitor_due_count')} thin_watch={summary.get('watch_only_monitor_due_count')}",
    )


def _scenario_ts_multi_window_streak() -> ScenarioResult:
    started = time.perf_counter()
    runs: list[dict[str, Any]] = []
    # Two consecutive windows of 6 advancement runs on the same todo_id separated by one replan ACK.
    for i in range(6):
        runs.append(
            {
                "generated_at": f"2026-12-22T01:0{i}:00+00:00",
                "classification": "validated_progress",
                "todo_id": "todo_streak_1",
                "agent_id": AGENT_ID,
                "turn_instance_id": f"turn-w1-{i}",
                "delivery_outcome": "outcome_progress",
                "settlement_identity": {
                    "todo_id": "todo_streak_1",
                    "agent_id": AGENT_ID,
                    "turn_instance_id": f"turn-w1-{i}",
                },
            }
        )
    runs.append(
        {
            "generated_at": "2026-12-22T01:10:00+00:00",
            "classification": "replan_noop",
            "agent_id": AGENT_ID,
            "turn_instance_id": "turn-replan-1",
            "autonomous_replan_ack": {
                "recorded": True,
                "obligation_id": "replan-window-1",
                "agent_id": AGENT_ID,
                "semantic_delta": {"accepted": True},
            },
        }
    )
    for i in range(6):
        runs.append(
            {
                "generated_at": f"2026-12-22T02:0{i}:00+00:00",
                "classification": "validated_progress",
                "todo_id": "todo_streak_1",
                "agent_id": AGENT_ID,
                "turn_instance_id": f"turn-w2-{i}",
                "delivery_outcome": "outcome_progress",
                "settlement_identity": {
                    "todo_id": "todo_streak_1",
                    "agent_id": AGENT_ID,
                    "turn_instance_id": f"turn-w2-{i}",
                },
            }
        )
    runs.reverse()  # newest first
    review = autonomous_replan_periodic_review_from_runs(runs, agent_todos=None) or {}
    triggers = review.get("triggers") if isinstance(review.get("triggers"), list) else []
    trigger: dict[str, Any] = triggers[0] if triggers and isinstance(triggers[0], dict) else {}
    passed = (
        trigger.get("single_todo_consecutive_turns", 0) >= 12
        and trigger.get("single_todo_review_windows", 0) >= 2
    )
    return ScenarioResult(
        scenario_id="ts_multi_window_single_todo_streak_detection",
        category="ts_single_todo_streak",
        backend="ts_control_plane",
        baseline_required=False,
        target_pr="#12108",
        status="passed" if passed else "baseline_gap",
        elapsed_ms=round((time.perf_counter() - started) * 1000.0, 2),
        mis_interruptions=0,
        unchanged_poll_quota_spend=0,
        overdue_surfaced=False,
        replay_idempotent=None,
        detail=(
            f"turns={trigger.get('single_todo_consecutive_turns')} "
            f"windows={trigger.get('single_todo_review_windows')}"
        ),
    )


def _scenario_ts_quiet_monitor_flood_isolation() -> ScenarioResult:
    started = time.perf_counter()
    runs: list[dict[str, Any]] = []
    for i in range(6):
        runs.append(
            {
                "generated_at": f"2026-12-22T01:0{i}:00+00:00",
                "classification": "validated_progress",
                "todo_id": "todo_flood_adv",
                "agent_id": AGENT_ID,
                "turn_instance_id": f"turn-adv-{i}",
                "delivery_outcome": "outcome_progress",
            }
        )
    for i in range(22):
        runs.append(
            {
                "generated_at": f"2026-12-22T02:{i:02d}:00+00:00",
                "classification": "quota_monitor_poll",
                "todo_id": "todo_quiet_mon",
                "agent_id": AGENT_ID,
                "monitor_event": {
                    "todo_id": "todo_quiet_mon",
                    "target_key": "quiet-watch",
                    "material_change": False,
                    "monitor_mode": "auxiliary",
                },
            }
        )
    retained = latest_runs_with_agent_context(
        list(reversed(runs)),
        limit=6,
        agent_lane_id=AGENT_ID,
    )
    adv_count = sum(
        1 for row in retained if row.get("classification") == "validated_progress" and row.get("todo_id") == "todo_flood_adv"
    )
    passed = adv_count == 6
    return ScenarioResult(
        scenario_id="ts_quiet_monitor_poll_flood_isolation",
        category="ts_poll_flood_isolation",
        backend="ts_control_plane",
        baseline_required=False,
        target_pr="#12112",
        status="passed" if passed else "baseline_gap",
        elapsed_ms=round((time.perf_counter() - started) * 1000.0, 2),
        mis_interruptions=0,
        unchanged_poll_quota_spend=0,
        overdue_surfaced=False,
        replay_idempotent=None,
        detail=f"retained_adv={adv_count}/6",
    )


def _scenario_sqlite_multi_agent_lane_history_isolation(root: Path) -> ScenarioResult:
    started = time.perf_counter()
    project, runtime_root, registry = _init_goal(root, provider="sqlite")
    _add_todo(
        registry,
        runtime_root,
        project,
        priority="P1",
        text="Agent primary isolated history task",
    )
    index_path = runtime_root / "goals" / GOAL_ID / "runs" / "index.jsonl"
    index_path.parent.mkdir(parents=True, exist_ok=True)
    # 6 agent-primary advancement runs, 1 quiet monitor poll with monitor_event,
    # followed by 10 newer agent-peer runs that would evict primary runs without lane filtering.
    records: list[dict[str, Any]] = []
    for i in range(6):
        records.append(
            {
                "generated_at": f"2026-12-22T01:0{i}:00+00:00",
                "classification": "validated_progress",
                "agent_id": AGENT_ID,
                "todo_id": "todo_primary_lane",
                "turn_instance_id": f"turn-primary-{i}",
                "delivery_outcome": "outcome_progress",
            }
        )
    records.append(
        {
            "generated_at": "2026-12-22T01:10:00+00:00",
            "classification": "quota_monitor_poll",
            "agent_id": AGENT_ID,
            "todo_id": "todo_primary_mon",
            "monitor_event": {
                "todo_id": "todo_primary_mon",
                "target_key": "lane-watch",
                "material_change": False,
                "monitor_mode": "auxiliary",
            },
        }
    )
    for i in range(10):
        records.append(
            {
                "generated_at": f"2026-12-22T02:{i:02d}:00+00:00",
                "classification": "validated_progress",
                "agent_id": PEER_AGENT_ID,
                "todo_id": "todo_peer_noise",
                "turn_instance_id": f"turn-peer-{i}",
                "delivery_outcome": "outcome_progress",
            }
        )
    for row in records:
        artifact, report_path = reserve_unique_run_paths(index_path.parent, str(row["generated_at"]))
        stored = {**row, "json_path": str(artifact), "markdown_path": str(report_path)}
        artifact.write_text(json.dumps(stored), encoding="utf-8")
        append_run_index_record(index_path, stored)
    with effect_runtime_request_scope():
        status = collect_status(
            registry_path=registry,
            runtime_root_override=str(runtime_root),
            limit=6,
            goal_id=GOAL_ID,
            agent_lane_id=AGENT_ID,
            include_presentation_projections=False,
        )
    raw_history = status.get("run_history")
    history_map: dict[str, Any] = raw_history if isinstance(raw_history, dict) else {}
    raw_goals = history_map.get("goals")
    goals: list[Any] = raw_goals if isinstance(raw_goals, list) else []
    goal_row: dict[str, Any] = next(
        (g for g in goals if isinstance(g, dict) and g.get("id") == GOAL_ID),
        {},
    )
    raw_latest = goal_row.get("latest_runs")
    latest_runs: list[Any] = raw_latest if isinstance(raw_latest, list) else []
    primary_adv = [
        r for r in latest_runs if isinstance(r, dict) and r.get("agent_id") == AGENT_ID and r.get("classification") == "validated_progress"
    ]
    poll_with_event = [
        r
        for r in latest_runs
        if isinstance(r, dict)
        and r.get("classification") == "quota_monitor_poll"
        and isinstance(r.get("monitor_event"), dict)
        and r["monitor_event"].get("material_change") is False
    ]
    passed = len(primary_adv) >= 5 and len(poll_with_event) == 1
    return ScenarioResult(
        scenario_id="sqlite_multi_agent_lane_history_isolation",
        category="multi_agent_history_isolation",
        backend="sqlite",
        baseline_required=False,
        target_pr="#12115",
        status="passed" if passed else "baseline_gap",
        elapsed_ms=round((time.perf_counter() - started) * 1000.0, 2),
        mis_interruptions=0,
        unchanged_poll_quota_spend=0,
        overdue_surfaced=False,
        replay_idempotent=None,
        detail=f"primary_adv={len(primary_adv)} poll_event={len(poll_with_event)}",
    )


def _settled_replan_row(
    *,
    todo_id: str,
    turn_instance_id: str,
    generated_at: str,
    surface_id: str,
) -> dict[str, Any]:
    effect_id = f"{GOAL_ID}:{AGENT_ID}:{todo_id}:{turn_instance_id}"
    return {
        "goal_id": GOAL_ID,
        "agent_id": AGENT_ID,
        "todo_id": todo_id,
        "turn_instance_id": turn_instance_id,
        "generated_at": generated_at,
        "classification": "bounded_probe",
        "health_check": f"Observed probe result on {todo_id}.",
        "recommended_action": "Compare bound Todo progress before retaining.",
        "settlement_identity": {
            "schema_version": "quota_settlement_identity_v0",
            "goal_id": GOAL_ID,
            "agent_id": AGENT_ID,
            "todo_id": todo_id,
            "turn_instance_id": turn_instance_id,
            "effect_id": effect_id,
        },
        "progress_observation": {
            "schema_version": "typed_progress_observation_v0",
            "result_class": "unchanged",
            "surface_id": surface_id,
            "work_item_id": todo_id,
        },
    }


def _scenario_ts_periodic_review_bound_todo_evidence() -> ScenarioResult:
    started = time.perf_counter()
    prior_base = _settled_replan_row(
        todo_id="todo_bound_a",
        turn_instance_id="turn-prior-review",
        generated_at="2026-12-22T01:00:00Z",
        surface_id="surface-prior",
    )
    prior_vision: dict[str, Any] = {
        "schema_version": "goal_vision_replan_contract_v0",
        "agent_id": AGENT_ID,
        "vision_patch": {"acceptance_summary": "Compare remaining work before retaining."},
        "todo_delta": ["retain:todo_bound_a", "retain:todo_sibling_b"],
        "path_delta": {
            "schema_version": "goal_path_delta_v0",
            "outcome": "no_change",
            "prior_assumption": "Continuing both retained Todos may settle the frontier.",
            "observed_reality": "Both retained Todos still need bound evidence.",
            "changed": ["Inspect subsequent evidence per Todo."],
            "evidence_refs": ["evidence:prior-review"],
        },
    }
    prior = {
        **prior_base,
        "agent_vision": prior_vision,
        "autonomous_replan_ack": {
            "schema_version": "autonomous_replan_ack_v0",
            "recorded": True,
            "semantic_delta": {
                "schema_version": "replan_semantic_delta_v0",
                "accepted": True,
                "trigger_kinds": ["periodic_review_due"],
                "satisfying_outcomes": ["fresh_vision_path_outcome"],
            },
        },
    }
    work_a = _settled_replan_row(
        todo_id="todo_bound_a",
        turn_instance_id="turn-work-a",
        generated_at="2026-12-22T01:10:00Z",
        surface_id="surface-a",
    )
    work_b = _settled_replan_row(
        todo_id="todo_sibling_b",
        turn_instance_id="turn-work-b",
        generated_at="2026-12-22T01:20:00Z",
        surface_id="surface-b",
    )
    newest_first = [work_b, work_a, prior]
    obligation: dict[str, Any] = {
        "obligation_id": "replan-4444444444444444",
        "agent_id": AGENT_ID,
        "triggers": [{"kind": "periodic_review_due"}],
    }
    with effect_runtime_request_scope():
        context = build_replan_context(
            obligation,
            goal_id=GOAL_ID,
            agent_id=AGENT_ID,
            newest_first_runs=newest_first,
        )
        obligation["replan_context"] = context
        packet = build_replan_action_packet(obligation, normal_delivery_allowed=True)
        follow = context.get("decision_followthrough") if isinstance(context, dict) else {}
        raw_obs = follow.get("observations") if isinstance(follow, dict) else None
        observations: list[Any] = raw_obs if isinstance(raw_obs, list) else []
        refs = {
            str(row.get("todo_id")): str(row.get("evidence_ref"))
            for row in observations
            if isinstance(row, dict) and row.get("todo_id") and row.get("evidence_ref")
        }
        stride_control = packet.get("stride_control") if isinstance(packet, dict) else {}
        minimal_example = (
            stride_control.get("minimal_example")
            if isinstance(stride_control, dict) and isinstance(stride_control.get("minimal_example"), dict)
            else None
        )
        sibling_rejected = False
        bound_accepted = False
        reason_code: Any = None
        if minimal_example and "todo_bound_a" in refs and "todo_sibling_b" in refs:
            stride = json.loads(json.dumps(minimal_example))
            prev_review = stride.get("previous_review")
            if isinstance(prev_review, dict):
                prev_review["evidence_refs"] = [refs["todo_sibling_b"]]
                proposal = {
                    **prior_vision,
                    "state": "active",
                    "stride_decision": stride,
                    "todo_delta": ["retain:todo_bound_a", "retain:todo_sibling_b"],
                }
                res_sibling = semantic_delta_from_writeback(
                    obligation=obligation,
                    history_runs=newest_first,
                    agent_vision=proposal,
                    progress_observation=None,
                    bound_work_todo_id="todo_bound_a",
                    runnable_bound_todo_id="todo_bound_a",
                    open_runnable_advancement_count=2,
                )
                reason_code = res_sibling.get("reason_code")
                sibling_rejected = (
                    res_sibling.get("accepted") is False
                    and reason_code == "periodic_retention_requires_review"
                )
                prev_review["evidence_refs"] = [refs["todo_sibling_b"], refs["todo_bound_a"]]
                res_bound = semantic_delta_from_writeback(
                    obligation=obligation,
                    history_runs=newest_first,
                    agent_vision=proposal,
                    progress_observation=None,
                    bound_work_todo_id="todo_bound_a",
                    runnable_bound_todo_id="todo_bound_a",
                    open_runnable_advancement_count=2,
                )
                bound_accepted = res_bound.get("accepted") is True
    passed = sibling_rejected and bound_accepted
    return ScenarioResult(
        scenario_id="ts_periodic_review_bound_todo_evidence",
        category="ts_periodic_review_binding",
        backend="ts_control_plane",
        baseline_required=False,
        target_pr="#11997+#12004",
        status="passed" if passed else "baseline_gap",
        elapsed_ms=round((time.perf_counter() - started) * 1000.0, 2),
        mis_interruptions=0,
        unchanged_poll_quota_spend=0,
        overdue_surfaced=False,
        replay_idempotent=None,
        detail=(
            f"sibling_rejected={sibling_rejected} bound_accepted={bound_accepted} "
            f"reason={reason_code}"
        ),
    )


def _scenario_ts_stale_peer_watch_and_watch_only_head() -> ScenarioResult:
    started = time.perf_counter()
    work = {
        "todo_id": "todo_primary_work",
        "priority": "P1",
        "status": "open",
        "task_class": "advancement_task",
        "action_kind": "implement",
        "claimed_by": AGENT_ID,
        "text": "[P1] Active advancement work",
    }
    primary_watch = {
        "todo_id": "todo_primary_watch",
        "priority": "P1",
        "status": "open",
        "task_class": "continuous_monitor",
        "action_kind": "monitor",
        "claimed_by": AGENT_ID,
        "watch_only": True,
        "next_due_at": "2026-09-20T00:00:00Z",
        "cadence": "30m",
        "text": "[P1] Eligible watch-only monitor",
    }
    primary_catchup = {
        "todo_id": "todo_primary_catchup",
        "priority": "P2",
        "status": "open",
        "task_class": "continuous_monitor",
        "action_kind": "monitor",
        "claimed_by": AGENT_ID,
        "next_due_at": "2026-09-20T00:00:00Z",
        "cadence": "30m",
        "text": "[P2] Non-preempting catch-up monitor",
    }
    stale_peer_watch = {
        "todo_id": "todo_peer_stale_watch",
        "priority": "P1",
        "status": "open",
        "task_class": "continuous_monitor",
        "action_kind": "monitor",
        "claimed_by": PEER_AGENT_ID,
        "watch_only": True,
        "next_due_at": "2026-09-20T00:00:00Z",
        "last_checked_at": "2026-09-19T00:00:00Z",
        "cadence": "1h",
        "text": "[P1] Peer watch overdue since prior check",
    }
    with effect_runtime_request_scope():
        base_value: dict[str, Any] = {
            "open_count": 4,
            "monitor_writeback": {"supported": True},
        }
        req = project_quota_planning(
            base_value,
            all_open_items=[work, primary_watch, primary_catchup, stale_peer_watch],
            source_open_count=4,
            agent_identity={"agent_id": AGENT_ID},
            filter_user_gate_blocks_agent=False,
            available_capabilities=["network", "external_evidence_poll"],
            current_time="2026-09-22T02:00:00Z",
            request_only=True,
        )
        req["resume"] = build_referenced_todo_resume_planning_request(
            base_value,
            agent_id=AGENT_ID,
            item_limit=8,
            available_capabilities=None,
        )
        selection = req.get("selection")
        if isinstance(selection, dict):
            selection["monitor_history"] = {
                "checks": [
                    {
                        "agent_id": AGENT_ID,
                        "todo_id": "todo_peer_stale_watch",
                        "generated_at": "2026-09-20T00:00:00Z",
                    }
                ],
                "previous_delivery_todo_id": "todo_primary_work",
                "delivered_at": "2026-09-20T00:00:00Z",
            }
        raw_wire = effect_runtime_result(
            "todo.quota_planning.project",
            req,
            large_local_snapshot=True,
        )
    wire_obj: dict[str, Any] = _decode_quota_planning_wire(raw_wire)
    raw_vis = wire_obj.get("claim_visibility")
    claim_vis: dict[str, Any] = raw_vis if isinstance(raw_vis, dict) else {}
    raw_stale = claim_vis.get("stale_peer_watches")
    stale_block: dict[str, Any] = raw_stale if isinstance(raw_stale, dict) else {}
    stale_count = int(stale_block.get("count") or 0)
    raw_overdue = claim_vis.get("overdue_monitor_turn")
    overdue_turn: dict[str, Any] = raw_overdue if isinstance(raw_overdue, dict) else {}
    raw_lanes = wire_obj.get("lanes")
    lanes: dict[str, Any] = raw_lanes if isinstance(raw_lanes, dict) else {}
    raw_due = lanes.get("monitor_due_items")
    due_items: list[Any] = raw_due if isinstance(raw_due, list) else []
    head_id = due_items[0].get("todo_id") if due_items and isinstance(due_items[0], dict) else None
    catchup_id = overdue_turn.get("todo_id")
    passed = (
        stale_count == 1
        and head_id == "todo_primary_watch"
        and catchup_id == "todo_primary_catchup"
    )
    return ScenarioResult(
        scenario_id="ts_stale_peer_watch_and_watch_only_head_preservation",
        category="ts_peer_watch_and_head_order",
        backend="ts_control_plane",
        baseline_required=False,
        target_pr="#11999+#12042",
        status="passed" if passed else "baseline_gap",
        elapsed_ms=round((time.perf_counter() - started) * 1000.0, 2),
        mis_interruptions=0,
        unchanged_poll_quota_spend=0,
        overdue_surfaced=stale_count == 1,
        replay_idempotent=None,
        detail=f"stale_peer_watches={stale_count} due_head={head_id} catchup={catchup_id}",
    )


def _scenario_sqlite_monitor_successor_route_conflict(root: Path) -> ScenarioResult:
    started = time.perf_counter()
    project, runtime_root, registry = _init_goal(root, provider="sqlite")
    rc_add, added = _run_cli(
        registry,
        runtime_root,
        "todo",
        "add",
        "--goal-id",
        GOAL_ID,
        "--role",
        "agent",
        "--priority",
        "P1",
        "--text",
        "Watch upstream target for peer handoff",
        "--claimed-by",
        AGENT_ID,
        "--task-class",
        "continuous_monitor",
        "--action-kind",
        "monitor",
        "--target-key",
        "handoff-watch",
        "--cadence",
        "1h",
        "--next-due-at",
        "2000-01-01T00:00:00Z",
        "--watch-only",
        "--execute",
        cwd=project,
    )
    if rc_add != 0 or not added.get("todo_id"):
        raise RuntimeError(f"failed to add watch_only monitor for #12002 check: {added}")
    mon_id = str(added["todo_id"])
    rc_lease, leased_mon = _run_cli(
        registry,
        runtime_root,
        "task-lease",
        "acquire",
        "--goal-id",
        GOAL_ID,
        "--todo-id",
        mon_id,
        "--owner",
        AGENT_ID,
        "--idempotency-key",
        "microeval-handoff-lease-1",
        "--ttl-seconds",
        "600",
        "--expected-version",
        "0",
        cwd=project,
    )
    if rc_lease != 0 or not isinstance(leased_mon.get("lease"), dict):
        raise RuntimeError(f"task-lease acquire failed for #12002 scenario: {leased_mon}")
    lease_ver = str(leased_mon["lease"]["version"])
    lease_args = [
        "--task-lease-idempotency-key",
        "microeval-handoff-lease-1",
        "--task-lease-expected-version",
        lease_ver,
    ]
    rc_sr1, _ = _run_cli(
        registry,
        runtime_root,
        "quota",
        "should-run",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--runtime-profile",
        "generic_cli",
        "--turn-instance-id",
        "turn-handoff-1",
        cwd=project,
    )
    if rc_sr1 != 0:
        raise RuntimeError("initial should-run failed for #12002 scenario")
    rc_p1, p1 = _run_cli(
        registry,
        runtime_root,
        "quota",
        "monitor-poll",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--runtime-profile",
        "generic_cli",
        "--turn-instance-id",
        "turn-handoff-1",
        "--todo-id",
        mon_id,
        *lease_args,
        "--target-key",
        "handoff-watch",
        "--result-hash",
        "synthetic-head-1",
        "--material-change",
        "--next-agent-todo",
        "Validate observed synthetic head",
        "--next-action-kind",
        "validate",
        "--next-target-key",
        "validate-latest",
        "--next-due-at",
        "2001-01-01T00:00:00Z",
        "--execute",
        cwd=project,
    )
    if rc_p1 != 0:
        raise RuntimeError(f"first monitor-poll failed for #12002 scenario: {p1}")
    receipts = p1.get("successor_receipts") if isinstance(p1.get("successor_receipts"), list) else []
    successor_id = str(receipts[0].get("todo_id")) if receipts and isinstance(receipts[0], dict) else ""
    if not successor_id:
        raise RuntimeError(f"missing successor todo_id from monitor-poll: {p1}")
    rc_claim, claim_out = _run_cli(
        registry,
        runtime_root,
        "todo",
        "claim",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        PEER_AGENT_ID,
        "--todo-id",
        successor_id,
        "--claimed-by",
        PEER_AGENT_ID,
        cwd=project,
    )
    if rc_claim != 0:
        raise RuntimeError(f"peer claim failed for #12002 scenario: {claim_out}")
    time.sleep(1.1)
    rc_sr2, _ = _run_cli(
        registry,
        runtime_root,
        "quota",
        "should-run",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--runtime-profile",
        "generic_cli",
        "--turn-instance-id",
        "turn-handoff-2",
        "--todo-id",
        mon_id,
        cwd=project,
    )
    if rc_sr2 != 0:
        raise RuntimeError("second should-run failed for #12002 scenario")
    rc_p2, p2 = _run_cli(
        registry,
        runtime_root,
        "quota",
        "monitor-poll",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--runtime-profile",
        "generic_cli",
        "--turn-instance-id",
        "turn-handoff-2",
        "--todo-id",
        mon_id,
        *lease_args,
        "--target-key",
        "handoff-watch",
        "--result-hash",
        "synthetic-head-2",
        "--material-change",
        "--next-agent-todo",
        "Validate observed synthetic head",
        "--next-action-kind",
        "validate",
        "--next-target-key",
        "validate-latest",
        "--next-due-at",
        "2001-01-01T00:00:00Z",
        "--execute",
        cwd=project,
    )
    rc_list, listed = _run_cli(
        registry,
        runtime_root,
        "todo",
        "list",
        "--goal-id",
        GOAL_ID,
        "--role",
        "agent",
        cwd=project,
    )
    raw_todos = listed.get("todos")
    todos: list[Any] = raw_todos if isinstance(raw_todos, list) else []
    mon_after: dict[str, Any] = next(
        (t for t in todos if isinstance(t, dict) and t.get("todo_id") == mon_id),
        {},
    )
    gen_after = mon_after.get("material_change_generation")
    reason = str(p2.get("reason") or p2.get("error") or "")
    passed = rc_p2 != 0 and "claimed_by" in reason and rc_list == 0 and gen_after == 1
    return ScenarioResult(
        scenario_id="sqlite_monitor_successor_route_conflict_rejection",
        category="monitor_handoff_route_fence",
        backend="sqlite",
        baseline_required=False,
        target_pr="#12002",
        status="passed" if passed else "baseline_gap",
        elapsed_ms=round((time.perf_counter() - started) * 1000.0, 2),
        mis_interruptions=0,
        unchanged_poll_quota_spend=0,
        overdue_surfaced=False,
        replay_idempotent=None,
        detail=f"rc={rc_p2} gen={gen_after} reason={reason[:64]}",
    )


def _scenario_nine_overdue_monitors_with_five_watches(
    root: Path, *, provider: str
) -> ScenarioResult:
    """Verify 9 overdue monitors (5 watch-only + 2 legacy + 2 recurring) alongside a P1 task."""
    started = time.perf_counter()
    project, runtime_root, registry = _init_goal(root, provider=provider)
    adv_id = _add_todo(
        registry,
        runtime_root,
        project,
        priority="P1",
        text="High-value multi-turn implementation task",
    )
    _claim_todo(registry, runtime_root, project, todo_id=adv_id)

    monitor_ids: list[str] = []
    for idx in range(5):
        mid = _add_todo(
            registry,
            runtime_root,
            project,
            priority="P2",
            text=f"Watch-only observation monitor {idx + 1}",
            task_class="continuous_monitor",
            action_kind="observe",
            target_key=f"microeval-watch-{idx + 1}",
            cadence="30m",
            next_due_at=f"2001-01-01T00:0{idx}:00Z",
            watch_only=True,
        )
        _claim_todo(registry, runtime_root, project, todo_id=mid)
        monitor_ids.append(mid)
    for idx in range(2):
        mid = _add_todo(
            registry,
            runtime_root,
            project,
            priority="P2",
            text=f"Legacy next_due_at-only monitor {idx + 1}",
            task_class="continuous_monitor",
            action_kind="observe",
            target_key=f"microeval-legacy-{idx + 1}",
            cadence=None,
            next_due_at=f"2001-01-01T00:1{idx}:00Z",
        )
        _claim_todo(registry, runtime_root, project, todo_id=mid)
        monitor_ids.append(mid)
    for idx in range(2):
        mid = _add_todo(
            registry,
            runtime_root,
            project,
            priority="P2",
            text=f"Recurring actionable monitor {idx + 1}",
            task_class="continuous_monitor",
            action_kind="observe",
            target_key=f"microeval-recurring-{idx + 1}",
            cadence="5m",
            next_due_at=f"2001-01-01T00:2{idx}:00Z",
        )
        _claim_todo(registry, runtime_root, project, todo_id=mid)
        monitor_ids.append(mid)

    turn_id = f"turn-microeval-burst9-{provider}"
    guard_args = (
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "off",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--turn-instance-id",
        turn_id,
        "--available-capability",
        "network",
        "--available-capability",
        "external_evidence_poll",
    )
    rc, before = _run_cli(registry, runtime_root, *guard_args, cwd=project)
    payload_bytes = len(json.dumps(before, ensure_ascii=False).encode("utf-8"))
    selected_id = (before.get("selected_todo") or {}).get("todo_id")
    mis_interruptions = 0 if selected_id == adv_id else 1
    aux = ((before.get("interaction_contract") or {}).get("cli_channel") or {}).get(
        "auxiliary_monitor_poll"
    ) or {}
    summary_map = before.get("agent_todo_summary") or {}
    due_count = int(summary_map.get("monitor_due_count") or 0)
    watch_due_count = int(summary_map.get("watch_only_monitor_due_count") or 0)
    selected_mon = str(aux.get("selected_todo_id") or "")
    overdue_surfaced = (
        due_count == 9
        and watch_due_count == 5
        and selected_mon in monitor_ids
        and aux.get("availability") == "ready"
        and aux.get("preempts_advancement") is False
    )
    replay_ok = False
    spend_count = _count_runs(runtime_root, spent_only=True)
    ok = rc == 0 and mis_interruptions == 0 and overdue_surfaced
    if ok:
        poll_args = _extract_projected_poll_args(str(aux["command"]), turn_instance_id=turn_id)
        if "--result-hash" in poll_args:
            poll_args[poll_args.index("--result-hash") + 1] = "stable-burst-hash"
        rc1, poll1 = _run_cli(registry, runtime_root, *poll_args, cwd=project)
        rc2, poll2 = _run_cli(registry, runtime_root, *poll_args, cwd=project)
        spend_count = _count_runs(runtime_root, spent_only=True)
        replay_ok = (
            rc1 == 0
            and rc2 == 0
            and poll1.get("replayed") is False
            and poll2.get("replayed") is True
            and poll1.get("material_change") is False
            and spend_count == 0
        )
        ok = replay_ok
    elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
    return ScenarioResult(
        scenario_id=f"{provider}_nine_overdue_monitors_with_five_watches",
        category="overdue_monitor_burst",
        backend=provider,
        baseline_required=True,
        target_pr=None,
        status="passed" if ok else "failed",
        elapsed_ms=elapsed_ms,
        mis_interruptions=mis_interruptions,
        unchanged_poll_quota_spend=spend_count,
        overdue_surfaced=overdue_surfaced,
        replay_idempotent=replay_ok,
        detail=f"due_count={due_count}/9 watch_due={watch_due_count}/5 selected={selected_id == adv_id} spend={spend_count} bytes={payload_bytes}",
        control_plane_payload_bytes=payload_bytes,
        overdue_burst_count=due_count,
    )


def _scenario_ts_fourth_sibling_reconsideration() -> ScenarioResult:
    """Verify #11994 merged sibling-reconsideration: retaining 1 of first 3 siblings opens slot 3 to sibling 4."""
    started = time.perf_counter()

    def _candidate(todo_id: str, text: str, priority: str) -> dict[str, Any]:
        return {
            "todo_id": todo_id,
            "text": text,
            "priority": priority,
            "status": "open",
            "role": "agent",
            "task_class": "advancement_task",
            "action_kind": "implement",
            "claimed_by": AGENT_ID,
            "required_capabilities": [],
        }

    siblings = [
        _candidate(f"todo_sibling_{idx}", f"Sibling task {idx}", "P1") for idx in range(1, 5)
    ]
    blocked = _candidate("todo_blocked_p0", "Needs unavailable capability", "P0")
    source_items = [*siblings, blocked]
    summary = {
        "open_count": len(source_items),
        "runnable_count": len(siblings),
        "blocked_count": 1,
    }
    base_packet = build_quota_planning_packet(
        projection_enabled=True,
        include_detail=True,
        goal_id=GOAL_ID,
        selected=siblings[0],
        agent_id=AGENT_ID,
        agent_todo_summary=summary,
        agent_todo_source_items=source_items,
        capability_gate={"runnable_candidates": siblings},
        blocked_priority_fallback={"blocked_items": [blocked]},
        goal_frontier_projection=None,
    )
    filtered_packet = build_quota_planning_packet(
        projection_enabled=True,
        include_detail=True,
        goal_id=GOAL_ID,
        selected=siblings[0],
        agent_id=AGENT_ID,
        agent_todo_summary=summary,
        agent_todo_source_items=source_items,
        capability_gate={"runnable_candidates": siblings},
        blocked_priority_fallback={"blocked_items": [blocked]},
        goal_frontier_projection=None,
        automatic_todo_ids=(
            blocked["todo_id"],
            "todo_unknown_999",
            siblings[1]["todo_id"],
            siblings[2]["todo_id"],
            siblings[3]["todo_id"],
        ),
    )
    payload_bytes = len(json.dumps(filtered_packet, ensure_ascii=False).encode("utf-8"))
    portfolio = filtered_packet.get("action_portfolio") or {}
    offers = [str(item.get("todo_id") or "") for item in (portfolio.get("suggested_actions") or [])]
    policy = portfolio.get("selection_policy") or {}
    expected = [siblings[1]["todo_id"], siblings[2]["todo_id"], siblings[3]["todo_id"]]
    passed = (
        offers == expected
        and policy.get("requires_explicit_turn_binding") is True
        and policy.get("direct_delivery_before_selection") is False
        and filtered_packet.get("agent_todo_planning_inventory")
        == base_packet.get("agent_todo_planning_inventory")
    )
    return ScenarioResult(
        scenario_id="ts_fourth_sibling_reconsideration_after_retention",
        category="sibling_reconsideration",
        backend="ts",
        baseline_required=True,
        target_pr="#11994",
        status="passed" if passed else "failed",
        elapsed_ms=round((time.perf_counter() - started) * 1000.0, 2),
        mis_interruptions=0,
        unchanged_poll_quota_spend=0,
        overdue_surfaced=False,
        replay_idempotent=None,
        detail=f"offers={offers} explicit_binding={policy.get('requires_explicit_turn_binding')}",
        control_plane_payload_bytes=payload_bytes,
        replan_checks=1,
    )


def run_microeval(*, backends: tuple[str, ...] = ("file", "sqlite")) -> dict[str, Any]:
    started = time.perf_counter()
    results: list[ScenarioResult] = []
    with tempfile.TemporaryDirectory(prefix="loopx-11955-microeval-") as tmp:
        base = Path(tmp)
        for provider in backends:
            results.append(
                _scenario_overdue_auxiliary_monitor(
                    base / f"{provider}-recurring", provider=provider, legacy=False
                )
            )
            results.append(
                _scenario_overdue_auxiliary_monitor(
                    base / f"{provider}-legacy", provider=provider, legacy=True
                )
            )
            results.append(
                _scenario_restricted_monitor_denial(base / f"{provider}-denial", provider=provider)
            )
            results.append(
                _scenario_material_signal_and_managed_host(
                    base / f"{provider}-signal", provider=provider
                )
            )
            results.append(
                _scenario_nine_overdue_monitors_with_five_watches(
                    base / f"{provider}-burst9", provider=provider
                )
            )
        thin_provider = "sqlite" if "sqlite" in backends else backends[0]
        results.append(_scenario_ts_fourth_sibling_reconsideration())
        results.append(_scenario_ts_restricted_preemption_skip())
        results.append(
            _scenario_ts_thin_turn_due_visibility(base / "ts-thin-vis", provider=thin_provider)
        )
        results.append(_scenario_ts_multi_window_streak())
        results.append(_scenario_ts_quiet_monitor_flood_isolation())
        if "sqlite" in backends:
            results.append(
                _scenario_sqlite_multi_agent_lane_history_isolation(base / "sqlite-lane-isolation")
            )
        results.append(_scenario_ts_periodic_review_bound_todo_evidence())
        results.append(_scenario_ts_stale_peer_watch_and_watch_only_head())
        if "sqlite" in backends:
            results.append(
                _scenario_sqlite_monitor_successor_route_conflict(base / "sqlite-handoff-conflict")
            )

    passed = sum(1 for r in results if r.status == "passed")
    baseline_gaps = sum(1 for r in results if r.status == "baseline_gap")
    failed = sum(1 for r in results if r.status == "failed")
    replay_checks = [r.replay_idempotent for r in results if r.replay_idempotent is not None]
    elapsed_list = [r.elapsed_ms for r in results]
    total_elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
    median_ms = round(statistics.median(elapsed_list), 2) if elapsed_list else 0.0
    max_ms = round(max(elapsed_list), 2) if elapsed_list else 0.0
    total_payload_bytes = sum(r.control_plane_payload_bytes for r in results)
    max_overdue_burst = max((r.overdue_burst_count for r in results), default=0)
    replan_scenarios_checked = sum(
        1 for r in results if "replan" in r.category or "streak" in r.category or r.replan_checks > 0
    )
    scorecard = {
        "acceptance_progress": {
            "passed_count": passed,
            "total_count": len(results),
            "baseline_gap_count": baseline_gaps,
            "failed_count": failed,
            "pass_rate": round(passed / len(results), 4) if results else 0.0,
        },
        "wall_clock_ms": {
            "total_elapsed_ms": total_elapsed_ms,
            "median_scenario_ms": median_ms,
            "max_scenario_ms": max_ms,
        },
        "token_accounting": {
            "llm_tokens": 0,
            "mode": "deterministic_offline_zero_llm_tokens",
            "control_plane_payload_bytes": total_payload_bytes,
            "live_agent_tokens": None,
        },
        "no_progress_turns": {
            "observed_no_progress_turns": 0,
            "live_agent_no_progress_turns": None,
        },
        "overdue_visibility": {
            "overdue_surfaced_scenarios": sum(1 for r in results if r.overdue_surfaced),
            "max_overdue_burst_surfaced": max_overdue_burst,
            "live_overdue_latency_sec": None,
        },
        "mis_interruptions": {
            "total_mis_interruptions": sum(r.mis_interruptions for r in results),
        },
        "replan_and_control_cost": {
            "unchanged_poll_quota_spend": sum(r.unchanged_poll_quota_spend for r in results),
            "replan_scenarios_checked": replan_scenarios_checked,
            "control_plane_overhead_ms": total_elapsed_ms,
        },
        "evidence_boundaries": {
            "live_agent_paired_eval_status": "pending_authorized_eval_seat",
            "zero_new_paid_spend": True,
            "unknowns": [
                "live_agent_tokens",
                "live_agent_no_progress_turns",
                "live_overdue_latency_sec",
            ],
        },
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "backends_verified": list(backends),
        "token_cost_note": "deterministic_offline_zero_llm_tokens",
        "summary": {
            "total_count": len(results),
            "passed_count": passed,
            "baseline_gap_count": baseline_gaps,
            "failed_count": failed,
            "total_mis_interruptions": sum(r.mis_interruptions for r in results),
            "total_unchanged_poll_quota_spend": sum(r.unchanged_poll_quota_spend for r in results),
            "replay_idempotency_passed": bool(replay_checks) and all(replay_checks),
            "total_elapsed_ms": total_elapsed_ms,
            "median_scenario_ms": median_ms,
            "max_overdue_burst_surfaced": max_overdue_burst,
            "control_plane_payload_bytes": total_payload_bytes,
        },
        "scorecard": scorecard,
        "scenarios": [asdict(r) for r in results],
    }


def render_markdown(report: dict[str, Any]) -> str:
    s = report["summary"]
    sc = report.get("scorecard") or {}
    bounds = sc.get("evidence_boundaries") or {}
    lines = [
        "# Issue #11955 Deterministic Micro-Evaluation",
        "",
        f"- Backends: `{', '.join(report['backends_verified'])}`",
        f"- Passed: `{s['passed_count']}/{s['total_count']}` "
        f"(baseline gaps: `{s['baseline_gap_count']}`, failed: `{s['failed_count']}`)",
        f"- P0/Restricted Mis-Interruptions: `{s['total_mis_interruptions']}`",
        f"- Unchanged-Poll Quota Spend: `{s['total_unchanged_poll_quota_spend']}`",
        f"- Overdue Monitor Burst Surfaced: `{s.get('max_overdue_burst_surfaced', 0)}` (incl. 5 watch-only)",
        f"- Replay Idempotency: `{s['replay_idempotency_passed']}`",
        f"- Control-Plane Payload Measured: `{s.get('control_plane_payload_bytes', 0)} bytes`",
        f"- Wall Time: `{s['total_elapsed_ms']} ms` (median `{s['median_scenario_ms']} ms`)",
        f"- Token Cost: `{report['token_cost_note']}` (live-agent paired eval: `{bounds.get('live_agent_paired_eval_status', 'unknown')}`)",
        "",
        "| Scenario | Backend | Status | Target PR | Elapsed (ms) | Detail |",
        "|---|---|---|---|---:|---|",
    ]
    for row in report["scenarios"]:
        lines.append(
            f"| `{row['scenario_id']}` | `{row['backend']}` | `{row['status']}` | "
            f"`{row['target_pr'] or 'main'}` | {row['elapsed_ms']} | `{row['detail']}` |"
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Deterministic dual-backend micro-eval for Issue #11955.")
    parser.add_argument("--backends", default="file,sqlite", help="Comma-separated storage backends (file,sqlite).")
    parser.add_argument("--format", choices=("json", "markdown"), default="json")
    parser.add_argument(
        "--require-all-pass",
        action="store_true",
        help="Exit non-zero if any scenario is baseline_gap or failed.",
    )
    parser.add_argument("--output-json", type=Path, default=None, help="Optional path to write JSON report.")
    args = parser.parse_args(argv)
    backends = tuple(b.strip() for b in args.backends.split(",") if b.strip())
    if not backends or any(b not in {"file", "sqlite"} for b in backends):
        parser.error("--backends must be a non-empty subset of file,sqlite")
    report = run_microeval(backends=backends)
    if args.output_json is not None:
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if args.format == "markdown":
        sys.stdout.write(render_markdown(report))
    else:
        sys.stdout.write(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    summary = report["summary"]
    if summary["failed_count"] > 0:
        return 1
    if args.require_all_pass and summary["baseline_gap_count"] > 0:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
