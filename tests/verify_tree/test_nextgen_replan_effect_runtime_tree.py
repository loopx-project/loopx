"""Next-generation rewrite-portable black-box VerifyTree suite for Replan Semantic Actions & Effect Runtime Integration.

Exercises external public CLI contracts ONLY via subprocess invocations of
`LOOPX_VERIFY_BIN` (defaulting to `[sys.executable, "-m", "loopx.entrypoint"]`),
inspecting public JSON stdout, exit codes, and durable filesystem state.

Zero internal `loopx.*` imports, zero `monkeypatch`, zero `tests.*` imports,
and zero internal prose assertions so the exact suite can run unchanged against
a next-gen rewrite (TypeScript, Rust, or Go):

- VT-REPLAN-EFFECT-01: Replan semantic action end-to-end lifecycle (autonomous
  replan obligation projection, semantic action packet & writeback recording,
  successor/deferred transition, and settled replay idempotency).
- VT-REPLAN-EFFECT-02: Effect runtime public CLI contract & request-scope
  durability (effect execution receipts, idempotent operation keys, CAS version
  fencing, doctor/restart health, and canonical authority commit vs projection
  synchronization).
- VT-REPLAN-EFFECT-03: Fail-closed negative & recovery cases (stale/untyped
  replan obligation rejection, missing coverage contract, corrupt vision JSON,
  invalid effect runtime config fail-closed with zero writeback/spend, and
  clean recovery without duplicate side effects).
- VT-REPLAN-EFFECT-04: File vs SQLite storage-authority parity across replan
  semantic action transitions and effect runtime commit/readback.
"""

from __future__ import annotations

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
    return [sys.executable, "-m", "loopx.entrypoint"]


def _isolated_env(home_dir: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env["HOME"] = str(home_dir)
    env["LOOPX_CONTEXT_DELIVERY"] = "off"
    env.pop("LOOPX_REGISTRY", None)
    env.pop("LOOPX_RUNTIME_ROOT", None)
    env.pop("LOOPX_EFFECT_RUNTIME_IDLE_MS", None)
    env.pop("LOOPX_EFFECT_RUNTIME_TRANSPORT", None)
    env.pop("ANTIGRAVITY_CONVERSATION_ID", None)
    env.pop("CODEX_THREAD_ID", None)
    if extra:
        env.update(extra)
    return env


def _run_cli(
    *args: str,
    cwd: Path,
    home_dir: Path,
    env_extra: dict[str, str] | None = None,
    timeout: int = 30,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*_cli_executable(), *args],
        cwd=cwd,
        env=_isolated_env(home_dir, extra=env_extra),
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _run_json(
    *args: str,
    cwd: Path,
    home_dir: Path,
    env_extra: dict[str, str] | None = None,
    timeout: int = 30,
) -> tuple[int, dict[str, Any], subprocess.CompletedProcess[str]]:
    proc = _run_cli(
        "--format",
        "json",
        *args,
        cwd=cwd,
        home_dir=home_dir,
        env_extra=env_extra,
        timeout=timeout,
    )
    payload: dict[str, Any] = {}
    stdout = proc.stdout.strip()
    if stdout:
        decoded = json.loads(stdout)
        assert isinstance(decoded, dict), f"expected JSON object, got {type(decoded)}"
        payload = decoded
    return proc.returncode, payload, proc


def _bootstrap_goal(
    root: Path,
    *,
    goal_id: str,
    agents: tuple[str, ...] = ("worker-a",),
    provider: str = "sqlite",
    configure_storage: bool = False,
) -> tuple[Path, Path, Path, Path, Path, tuple[str, ...]]:
    home_dir = root / "home"
    home_dir.mkdir(parents=True, exist_ok=True)
    project_dir = root / "project"
    project_dir.mkdir(parents=True, exist_ok=True)
    runtime_root = home_dir / ".loopx"
    registry_path = project_dir / ".loopx" / "registry.json"

    if configure_storage or provider != "sqlite":
        cfg_file = root / f"goal-storage-{provider}.json"
        cfg_file.write_text(
            json.dumps(
                {
                    "schema_version": "loopx_goal_storage_defaults_v1",
                    "new_goal_provider": provider,
                    "canonical_creation": True,
                    "new_goal_handoff_mode": "hard_lease",
                }
            )
            + "\n",
            encoding="utf-8",
        )
        rc_prev, prev, proc_prev = _run_json(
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
        assert rc_prev == 0 and prev.get("ok") is True, (prev, proc_prev.stderr)
        rc_apply, applied, proc_apply = _run_json(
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
        assert rc_apply == 0 and applied.get("ok") is True, (applied, proc_apply.stderr)

    rc_boot, boot, proc_boot = _run_json(
        "--runtime-root",
        str(runtime_root),
        "bootstrap",
        "--project",
        str(project_dir),
        "--goal-id",
        goal_id,
        "--objective",
        "VerifyTree replan semantic action and effect runtime portable contract",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_boot == 0, (boot, proc_boot.stderr)
    assert boot["storage_selection"]["ok"] is True
    assert boot["storage_selection"]["provider"] == provider
    assert boot["storage_selection"]["handoff_mode"] == "hard_lease"

    base_args = ("--registry", str(registry_path), "--runtime-root", str(runtime_root))
    for agent_id in agents:
        rc_reg, reg_payload, proc_reg = _run_json(
            *base_args,
            "register-agent",
            "--goal-id",
            goal_id,
            "--agent-id",
            agent_id,
            "--execute",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_reg == 0 and reg_payload.get("ok") is True, (reg_payload, proc_reg.stderr)

    raw_state_file = boot.get("state_file")
    if isinstance(raw_state_file, str) and raw_state_file:
        state_path = Path(raw_state_file)
        if not state_path.is_absolute():
            state_path = project_dir / state_path
    else:
        state_path = project_dir / ".loopx" / "goals" / goal_id / "ACTIVE_GOAL_STATE.md"

    return project_dir, home_dir, registry_path, runtime_root, state_path, base_args


def _read_run_rows(runtime_root: Path, goal_id: str) -> list[dict[str, Any]]:
    index_path = runtime_root / "goals" / goal_id / "runs" / "index.jsonl"
    if not index_path.is_file():
        return []
    return [
        json.loads(line)
        for line in index_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _spent_count(runtime_root: Path, goal_id: str) -> int:
    return sum(
        1
        for row in _read_run_rows(runtime_root, goal_id)
        if row.get("classification") == "quota_slot_spent"
    )


def _extract_cli_args(
    command: str,
    *,
    registry_path: Path,
    runtime_root: Path,
) -> list[str]:
    tokens = shlex.split(command)
    idx = 0
    if tokens and Path(tokens[0]).name.startswith("loopx"):
        idx = 1
    elif len(tokens) >= 3 and tokens[1] == "-m":
        idx = 3
    sub: list[str] = []
    skip_next = False
    for token in tokens[idx:]:
        if skip_next:
            skip_next = False
            continue
        if token in {"--format", "--registry", "--runtime-root"}:
            skip_next = True
            continue
        sub.append(token)
    return ["--registry", str(registry_path), "--runtime-root", str(runtime_root), *sub]


def _add_claim_complete_seed_todo(
    base_args: tuple[str, ...],
    *,
    goal_id: str,
    agent_id: str,
    operation_id: str,
    lease_key: str,
    cwd: Path,
    home_dir: Path,
) -> str:
    rc_add, add_payload, proc_add = _run_json(
        *base_args,
        "todo",
        "add",
        "--goal-id",
        goal_id,
        "--role",
        "agent",
        "--task-class",
        "advancement_task",
        "--action-kind",
        "validate",
        "--target-key",
        "surface:seed-contract",
        "--text",
        "[P0] Complete seed verification slice",
        "--operation-id",
        operation_id,
        "--execute",
        cwd=cwd,
        home_dir=home_dir,
    )
    assert rc_add == 0 and add_payload.get("ok") is True, (add_payload, proc_add.stderr)
    todo_id = str(add_payload["todo_id"])

    rc_claim, claim_payload, proc_claim = _run_json(
        *base_args,
        "todo",
        "claim",
        "--goal-id",
        goal_id,
        "--todo-id",
        todo_id,
        "--agent-id",
        agent_id,
        "--claimed-by",
        agent_id,
        "--task-lease-idempotency-key",
        lease_key,
        cwd=cwd,
        home_dir=home_dir,
    )
    assert rc_claim == 0 and claim_payload.get("ok") is True, (claim_payload, proc_claim.stderr)

    rc_comp, comp_payload, proc_comp = _run_json(
        *base_args,
        "todo",
        "complete",
        "--goal-id",
        goal_id,
        "--todo-id",
        todo_id,
        "--agent-id",
        agent_id,
        "--task-lease-idempotency-key",
        lease_key,
        "--task-lease-expected-version",
        "1",
        "--evidence",
        "Seed verification slice completed",
        "--execute",
        cwd=cwd,
        home_dir=home_dir,
    )
    assert rc_comp == 0 and comp_payload.get("ok") is True, (comp_payload, proc_comp.stderr)
    return todo_id


def _resolve_replan_stride_control(
    quota_payload: dict[str, Any],
    *,
    base_args: tuple[str, ...],
    cwd: Path,
    home_dir: Path,
) -> dict[str, Any]:
    action_packet = quota_payload.get("replan_action_packet")
    assert isinstance(action_packet, dict), quota_payload
    control = action_packet.get("stride_control")
    if isinstance(control, dict) and control.get("reference_context_id"):
        return control
    writeback_cmd = action_packet.get("writeback")
    if isinstance(writeback_cmd, str) and writeback_cmd.strip():
        tokens = shlex.split(writeback_cmd)
        # Drop leading binary and pass through our isolated base_args cleanly.
        idx = 0
        if tokens and Path(tokens[0]).name.startswith("loopx"):
            idx = 1
        elif len(tokens) >= 3 and tokens[1] == "-m":
            idx = 3
        sub_tokens = [t for t in tokens[idx:] if t not in {"--format", "json"}]
        rc_wb, wb_payload, proc_wb = _run_json(
            *base_args,
            *sub_tokens,
            cwd=cwd,
            home_dir=home_dir,
        )
        assert rc_wb == 0, (wb_payload, proc_wb.stderr)
        control = wb_payload.get("stride_control")
        if isinstance(control, dict) and control.get("reference_context_id"):
            return control
    return {}


def _write_vision_payload(
    path: Path,
    *,
    obligation_id: str,
    stride_control: dict[str, Any],
    exhausted: bool = False,
    retain_todo_id: str | None = None,
) -> Path:
    decision: dict[str, Any] = {
        "schema_version": "goal_vision_replan_contract_v0",
        "state": "no_followup" if exhausted else "vision_patch_proposed",
        "vision_patch": {
            "acceptance_summary": (
                "Bounded frontier coverage exhausted."
                if exhausted
                else "Verified successor slice binds next semantic outcome."
            ),
            "advancement_policy": "as_needed",
        },
        "path_delta": {
            "outcome": "stop" if exhausted else "continue",
            "prior_assumption": "Initial bounded slice completed.",
            "observed_reality": (
                "No remaining uncovered surface in bounded scope."
                if exhausted
                else "Next bounded surface identified and scheduled."
            ),
            ("stopped" if exhausted else "retained"): ["Bounded contract verification"],
            "evidence_refs": [
                "evidence-vt-exhausted" if exhausted else "evidence-vt-successor"
            ],
        },
    }
    if retain_todo_id:
        decision["todo_delta"] = [f"retain:{retain_todo_id}"]
    if stride_control.get("reference_context_id"):
        decision["stride_decision"] = {
            "schema_version": "stride_decision_v2",
            "strategy_version": "evidence_conditioned_v1",
            "reference_context_id": stride_control["reference_context_id"],
            "reference_obligation_id": stride_control.get(
                "reference_obligation_id", obligation_id
            ),
            "basis": "uncertain_evidence",
            "action": "verify",
            "axes": {
                "work_slice": {
                    "plan": "Execute bounded verification slice.",
                    "reason": "Direct evidence determines next action.",
                },
                "route_distance": {
                    "plan": "Keep direct verification route.",
                    "reason": "No detour is justified.",
                },
                "validation_scope": {
                    "plan": "Validate exact contract surface.",
                    "reason": "Avoid repeated ungrounded checks.",
                },
            },
            "next_probe": {
                "scope": "Bounded contract surface.",
                "prediction": "Contract holds under black-box readback.",
                "minimum_evidence": "Durable CLI writeback and readback receipts.",
                "adoption_criterion": "Reentry readback confirms closed obligation.",
                "cost_bound": "Single turn settlement.",
            },
        }
    path.write_text(json.dumps(decision, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def test_vt_replan_effect_01_replan_semantic_action_lifecycle_and_idempotent_settlement(
    tmp_path: Path,
) -> None:
    """VT-REPLAN-EFFECT-01: Autonomous replan obligation -> semantic action writeback -> successor/supersede transition -> idempotent settlement."""
    goal_id = "vt-replan-eff-01"
    project_dir, home_dir, registry_path, runtime_root, _state_path, base_args = _bootstrap_goal(
        tmp_path, goal_id=goal_id, agents=("worker-a",)
    )
    _add_claim_complete_seed_todo(
        base_args,
        goal_id=goal_id,
        agent_id="worker-a",
        operation_id="vt-r01-seed-add",
        lease_key="vt-r01-seed-lease",
        cwd=project_dir,
        home_dir=home_dir,
    )

    # 1. Quota guard projects an autonomous replan obligation and semantic action packet.
    turn_id = "vt-r01-replan-turn-1"
    rc_q1, q1, proc_q1 = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--goal-id",
        goal_id,
        "--agent-id",
        "worker-a",
        "--turn-instance-id",
        turn_id,
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_q1 == 0, (q1, proc_q1.stderr)
    assert q1["decision"] == "autonomous_replan_required"
    assert q1["effective_action"] == "autonomous_replan_required"
    obligation = q1["autonomous_replan_obligation"]
    assert isinstance(obligation, dict)
    obligation_id = str(obligation["obligation_id"])
    assert obligation_id.startswith("replan-")
    action_packet = q1["replan_action_packet"]
    assert isinstance(action_packet, dict)
    assert action_packet["obligation_id"] == obligation_id

    stride_control = _resolve_replan_stride_control(
        q1, base_args=base_args, cwd=project_dir, home_dir=home_dir
    )

    # 2. Materialize bound runnable successor Todo and also exercise a deferred transition.
    rc_succ, succ, proc_succ = _run_json(
        *base_args,
        "todo",
        "add",
        "--goal-id",
        goal_id,
        "--role",
        "agent",
        "--task-class",
        "advancement_task",
        "--action-kind",
        "validate",
        "--task-domain",
        "engineering",
        "--target-key",
        "surface:vt-next-slice",
        "--text",
        "[P0] Validate bounded replan successor slice",
        "--claimed-by",
        "worker-a",
        "--replan-obligation-id",
        obligation_id,
        "--turn-instance-id",
        turn_id,
        "--operation-id",
        "vt-r01-succ-add",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_succ == 0 and succ.get("ok") is True, (succ, proc_succ.stderr)
    successor_id = str(succ["todo_id"])
    assert successor_id.startswith("todo_")
    assert succ.get("replan_transition", {}).get("recorded") is True

    # Add a secondary backlog item and supersede it onto the bound successor cleanly.
    rc_aux, aux, proc_aux = _run_json(
        *base_args,
        "todo",
        "add",
        "--goal-id",
        goal_id,
        "--role",
        "agent",
        "--task-class",
        "advancement_task",
        "--action-kind",
        "inspect",
        "--target-key",
        "surface:vt-superseded-slice",
        "--text",
        "[P2] Secondary backlog item superseded by bound successor",
        "--operation-id",
        "vt-r01-aux-add",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_aux == 0 and aux.get("ok") is True, (aux, proc_aux.stderr)
    aux_todo_id = str(aux["todo_id"])
    rc_aux_cl, aux_cl, proc_aux_cl = _run_json(
        *base_args,
        "todo",
        "claim",
        "--goal-id",
        goal_id,
        "--todo-id",
        aux_todo_id,
        "--agent-id",
        "worker-a",
        "--claimed-by",
        "worker-a",
        "--task-lease-idempotency-key",
        "vt-r01-aux-lease",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_aux_cl == 0 and aux_cl.get("ok") is True, (aux_cl, proc_aux_cl.stderr)
    rc_sup, sup_out, proc_sup = _run_json(
        *base_args,
        "todo",
        "supersede",
        "--goal-id",
        goal_id,
        "--todo-id",
        aux_todo_id,
        "--role",
        "agent",
        "--agent-id",
        "worker-a",
        "--task-lease-idempotency-key",
        "vt-r01-aux-lease",
        "--task-lease-expected-version",
        "1",
        "--successor-todo-id",
        successor_id,
        "--reason",
        "Superseded by replan successor slice",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_sup == 0 and sup_out.get("ok") is True, (sup_out, proc_sup.stderr)

    # 3. Record semantic action writeback bound to the open replan obligation and turn.
    vision_path = _write_vision_payload(
        project_dir / "vt-replan-vision.json",
        obligation_id=obligation_id,
        stride_control=stride_control,
        exhausted=False,
        retain_todo_id=successor_id,
    )
    rc_ref, ref, proc_ref = _run_json(
        *base_args,
        "refresh-state",
        "--goal-id",
        goal_id,
        "--agent-id",
        "worker-a",
        "--progress-scope",
        "agent_lane",
        "--classification",
        "bounded_replan_progress",
        "--recommended-action",
        "Execute the bound successor validation slice",
        "--delivery-batch-scale",
        "single_surface",
        "--delivery-outcome",
        "outcome_progress",
        "--delivery-boundary",
        "semantic_closeout",
        "--progress-result-class",
        "advanced",
        "--progress-surface-id",
        "surface:vt-next-slice",
        "--progress-hypothesis-id",
        "hypothesis-vt-replan",
        "--progress-probe-kind",
        "contract-validation",
        "--progress-evidence-id",
        "evidence-vt-successor",
        "--agent-vision-json",
        str(vision_path),
        "--replan-obligation-id",
        obligation_id,
        "--turn-instance-id",
        turn_id,
        "--no-global-sync",
        "--suppress-external-sinks",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_ref == 0 and ref.get("ok") is True, (ref, proc_ref.stderr)

    # 4. Settle original Turn via projected settlement_owed command and confirm replay idempotency.
    owed = ref.get("settlement_owed")
    assert isinstance(owed, dict) and isinstance(owed.get("command"), str), ref
    spend_cmd = _extract_cli_args(
        owed["command"], registry_path=registry_path, runtime_root=runtime_root
    )
    rc_sp1, sp1, proc_sp1 = _run_json(*spend_cmd, cwd=project_dir, home_dir=home_dir)
    assert rc_sp1 == 0 and sp1.get("ok") is True, (sp1, proc_sp1.stderr)
    assert sp1.get("appended") is True
    assert _spent_count(runtime_root, goal_id) == 1

    rc_sp2, sp2, proc_sp2 = _run_json(*spend_cmd, cwd=project_dir, home_dir=home_dir)
    assert rc_sp2 == 0 and sp2.get("ok") is True, (sp2, proc_sp2.stderr)
    assert sp2.get("appended") is False
    assert _spent_count(runtime_root, goal_id) == 1

    # 5. Re-entry closes the replan obligation and selects the bound runnable successor.
    rc_q2, q2, proc_q2 = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--goal-id",
        goal_id,
        "--agent-id",
        "worker-a",
        "--turn-instance-id",
        "vt-r01-reentry-turn-2",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_q2 == 0, (q2, proc_q2.stderr)
    assert q2["decision"] == "run"
    assert q2["effective_action"] == "normal_run"
    assert q2.get("selected_todo", {}).get("todo_id") == successor_id
    assert not q2.get("autonomous_replan_obligation")


def test_vt_replan_effect_02_effect_runtime_cli_contract_cas_and_projection_sync(
    tmp_path: Path,
) -> None:
    """VT-REPLAN-EFFECT-02: Effect runtime public CLI health/restart, idempotent op keys, CAS fencing, and projection sync."""
    goal_id = "vt-replan-eff-02"
    project_dir, home_dir, _registry, runtime_root, state_path, base_args = _bootstrap_goal(
        tmp_path, goal_id=goal_id, agents=("worker-a", "worker-b")
    )

    # 1. Public doctor --installation-only --deep verifies effect runtime readiness without internal imports.
    _rc_doc, doc, proc_doc = _run_json(
        *base_args,
        "doctor",
        "--installation-only",
        "--deep",
        cwd=project_dir,
        home_dir=home_dir,
        timeout=45,
    )
    ts_plane = doc.get("typescript_control_plane")
    assert isinstance(ts_plane, dict), (doc, proc_doc.stderr)
    assert ts_plane.get("ready") is True, ts_plane
    assert ts_plane.get("semantic_probe") == "passed", ts_plane
    checks = doc.get("checks")
    assert isinstance(checks, list) and any(
        c.get("id") == "typescript_effect_runtime_ready" and c.get("ok") is True
        for c in checks
        if isinstance(c, dict)
    ), checks

    # 2. Idempotent operation keys on todo add return the same durable entity without duplication.
    add_cmd = (
        *base_args,
        "todo",
        "add",
        "--goal-id",
        goal_id,
        "--role",
        "agent",
        "--task-class",
        "advancement_task",
        "--action-kind",
        "implement",
        "--target-key",
        "surface:effect-idempotency",
        "--text",
        "[P1] Verify idempotent effect commit",
        "--operation-id",
        "vt-eff02-op-add-1",
        "--execute",
    )
    rc_a1, a1, proc_a1 = _run_json(*add_cmd, cwd=project_dir, home_dir=home_dir)
    assert rc_a1 == 0 and a1.get("ok") is True, (a1, proc_a1.stderr)
    todo_id = str(a1["todo_id"])

    rc_a2, a2, proc_a2 = _run_json(*add_cmd, cwd=project_dir, home_dir=home_dir)
    assert rc_a2 == 0 and a2.get("ok") is True, (a2, proc_a2.stderr)
    assert str(a2["todo_id"]) == todo_id

    # 3. Idempotent lease claim + CAS version fencing on terminal completion.
    claim_cmd = (
        *base_args,
        "todo",
        "claim",
        "--goal-id",
        goal_id,
        "--todo-id",
        todo_id,
        "--agent-id",
        "worker-a",
        "--claimed-by",
        "worker-a",
        "--task-lease-idempotency-key",
        "vt-eff02-lease-1",
    )
    rc_c1, c1, proc_c1 = _run_json(*claim_cmd, cwd=project_dir, home_dir=home_dir)
    assert rc_c1 == 0 and c1.get("ok") is True, (c1, proc_c1.stderr)
    rc_c2, c2, proc_c2 = _run_json(*claim_cmd, cwd=project_dir, home_dir=home_dir)
    assert rc_c2 == 0 and c2.get("ok") is True, (c2, proc_c2.stderr)

    # Stale CAS version must fail closed without mutating canonical authority.
    rc_stale, stale_out, _ = _run_json(
        *base_args,
        "todo",
        "complete",
        "--goal-id",
        goal_id,
        "--todo-id",
        todo_id,
        "--agent-id",
        "worker-a",
        "--task-lease-idempotency-key",
        "vt-eff02-lease-1",
        "--task-lease-expected-version",
        "99",
        "--evidence",
        "Must fail on stale version",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_stale != 0 or stale_out.get("ok") is False

    # Matching CAS version commits cleanly.
    rc_ok, ok_out, proc_ok = _run_json(
        *base_args,
        "todo",
        "complete",
        "--goal-id",
        goal_id,
        "--todo-id",
        todo_id,
        "--agent-id",
        "worker-a",
        "--task-lease-idempotency-key",
        "vt-eff02-lease-1",
        "--task-lease-expected-version",
        "1",
        "--evidence",
        "Committed with matching CAS lease version",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_ok == 0 and ok_out.get("ok") is True, (ok_out, proc_ok.stderr)

    # 4. machine-config CAS revision fencing rejects stale expected-plan-revision.
    cfg_file = tmp_path / "storage-cas-check.json"
    cfg_file.write_text(
        json.dumps(
            {
                "schema_version": "loopx_goal_storage_defaults_v1",
                "new_goal_provider": "sqlite",
                "canonical_creation": True,
                "new_goal_handoff_mode": "hard_lease",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    rc_cfg_stale, cfg_stale, _ = _run_json(
        "--runtime-root",
        str(runtime_root),
        "machine-config",
        "apply",
        "--namespace",
        "goal_storage",
        "--config-json",
        str(cfg_file),
        "--expected-plan-revision",
        "sha256:" + "0" * 64,
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_cfg_stale != 0 or cfg_stale.get("ok") is False

    # 5. Restart effect runtime via public doctor --installation-only --restart-runtime in an isolated temp dir
    # and confirm readback & projection sync remain consistent.
    restart_tmp = tmp_path / "restart-runtime-tmp"
    restart_tmp.mkdir(parents=True, exist_ok=True)
    _rc_rst, rst, proc_rst = _run_json(
        *base_args,
        "doctor",
        "--installation-only",
        "--restart-runtime",
        cwd=project_dir,
        home_dir=home_dir,
        env_extra={
            "TMPDIR": str(restart_tmp),
            "TEMP": str(restart_tmp),
            "TMP": str(restart_tmp),
        },
        timeout=45,
    )
    assert isinstance(rst.get("typescript_control_plane"), dict), (rst, proc_rst.stderr)
    assert rst["typescript_control_plane"].get("ready") is True, rst

    rc_list, listed, proc_list = _run_json(
        *base_args,
        "todo",
        "list",
        "--goal-id",
        goal_id,
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_list == 0, (listed, proc_list.stderr)
    todos = listed.get("todos") or listed.get("items") or []
    matching = [item for item in todos if item.get("todo_id") == todo_id]
    assert len(matching) == 1
    assert matching[0]["status"] == "done"

    rc_status, status_out, proc_status = _run_json(
        *base_args,
        "status",
        "--goal-id",
        goal_id,
        "--agent-id",
        "worker-a",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_status == 0, (status_out, proc_status.stderr)
    state_text = state_path.read_text(encoding="utf-8")
    assert todo_id in state_text
    assert "[x]" in state_text


def test_vt_replan_effect_03_fail_closed_negative_guards_and_clean_recovery(
    tmp_path: Path,
) -> None:
    """VT-REPLAN-EFFECT-03: Stale/untyped obligation, missing coverage, corrupt vision, invalid runtime config fail closed; clean recovery succeeds once."""
    goal_id = "vt-replan-eff-03"
    project_dir, home_dir, registry_path, runtime_root, state_path, base_args = _bootstrap_goal(
        tmp_path, goal_id=goal_id, agents=("worker-a",)
    )
    _add_claim_complete_seed_todo(
        base_args,
        goal_id=goal_id,
        agent_id="worker-a",
        operation_id="vt-r03-seed-add",
        lease_key="vt-r03-seed-lease",
        cwd=project_dir,
        home_dir=home_dir,
    )

    turn_id = "vt-r03-neg-turn-1"
    rc_q1, q1, proc_q1 = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--goal-id",
        goal_id,
        "--agent-id",
        "worker-a",
        "--turn-instance-id",
        turn_id,
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_q1 == 0, (q1, proc_q1.stderr)
    assert q1["decision"] == "autonomous_replan_required"
    obligation_id = str(q1["autonomous_replan_obligation"]["obligation_id"])
    stride_control = _resolve_replan_stride_control(
        q1, base_args=base_args, cwd=project_dir, home_dir=home_dir
    )

    state_before = state_path.read_text(encoding="utf-8")
    runs_before = _read_run_rows(runtime_root, goal_id)

    # 1. Stale replan obligation is rejected before any Todo mutation.
    rc_stale, stale_payload, _ = _run_json(
        *base_args,
        "todo",
        "add",
        "--goal-id",
        goal_id,
        "--role",
        "agent",
        "--task-class",
        "advancement_task",
        "--action-kind",
        "validate",
        "--target-key",
        "surface:stale-target",
        "--text",
        "[P0] Stale obligation must fail closed",
        "--claimed-by",
        "worker-a",
        "--replan-obligation-id",
        "replan-0000000000000000",
        "--turn-instance-id",
        turn_id,
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_stale != 0 or stale_payload.get("ok") is False
    assert state_path.read_text(encoding="utf-8") == state_before

    # 2. Untyped successor missing --action-kind is rejected before any Todo mutation.
    rc_untyped, untyped_payload, _ = _run_json(
        *base_args,
        "todo",
        "add",
        "--goal-id",
        goal_id,
        "--role",
        "agent",
        "--task-class",
        "advancement_task",
        "--text",
        "[P0] Untyped successor must fail closed",
        "--claimed-by",
        "worker-a",
        "--replan-obligation-id",
        obligation_id,
        "--turn-instance-id",
        turn_id,
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_untyped != 0 or untyped_payload.get("ok") is False
    assert state_path.read_text(encoding="utf-8") == state_before

    # 3. Missing coverage contract on exploration_exhausted fails closed with zero writeback.
    proc_missing_cov = _run_cli(
        "--format",
        "json",
        *base_args,
        "refresh-state",
        "--goal-id",
        goal_id,
        "--agent-id",
        "worker-a",
        "--progress-scope",
        "agent_lane",
        "--classification",
        "bounded_replan_exhausted",
        "--progress-result-class",
        "exploration_exhausted",
        "--progress-evidence-id",
        "evidence-vt-exhausted",
        "--replan-obligation-id",
        obligation_id,
        "--turn-instance-id",
        turn_id,
        "--no-global-sync",
        "--suppress-external-sinks",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert proc_missing_cov.returncode != 0
    assert _read_run_rows(runtime_root, goal_id) == runs_before

    # 4. Corrupt vision JSON fails closed with zero writeback and zero spend.
    corrupt_vision = project_dir / "corrupt-vision.json"
    corrupt_vision.write_text("{not-valid-json", encoding="utf-8")
    proc_corrupt = _run_cli(
        "--format",
        "json",
        *base_args,
        "refresh-state",
        "--goal-id",
        goal_id,
        "--agent-id",
        "worker-a",
        "--progress-scope",
        "agent_lane",
        "--classification",
        "bounded_replan_exhausted",
        "--progress-result-class",
        "exploration_exhausted",
        "--progress-coverage-scope-id",
        "coverage-vt-03",
        "--progress-coverage-complete",
        "--progress-evidence-id",
        "evidence-vt-exhausted",
        "--agent-vision-json",
        str(corrupt_vision),
        "--replan-obligation-id",
        obligation_id,
        "--turn-instance-id",
        turn_id,
        "--no-global-sync",
        "--suppress-external-sinks",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert proc_corrupt.returncode != 0
    assert _read_run_rows(runtime_root, goal_id) == runs_before
    assert _spent_count(runtime_root, goal_id) == 0

    # 5. Invalid effect runtime config fails closed in an isolated temp dir without corrupting state.
    bad_tmp = tmp_path / "bad-runtime-tmp"
    bad_tmp.mkdir(parents=True, exist_ok=True)
    proc_bad_env = _run_cli(
        "--format",
        "json",
        *base_args,
        "todo",
        "add",
        "--goal-id",
        goal_id,
        "--role",
        "agent",
        "--task-class",
        "advancement_task",
        "--action-kind",
        "inspect",
        "--target-key",
        "surface:must-not-write",
        "--text",
        "[P1] Must fail under invalid effect runtime idle timeout",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
        env_extra={
            "TMPDIR": str(bad_tmp),
            "TEMP": str(bad_tmp),
            "TMP": str(bad_tmp),
            "LOOPX_EFFECT_RUNTIME_IDLE_MS": "not-a-number",
        },
    )
    assert proc_bad_env.returncode != 0
    assert "LOOPX_EFFECT_RUNTIME_IDLE_MS" in (proc_bad_env.stderr + proc_bad_env.stdout)
    assert state_path.read_text(encoding="utf-8") == state_before

    # 6. Clean recovery creates a bound successor, records semantic writeback, settles once, and closes replan.
    rc_succ, succ, proc_succ = _run_json(
        *base_args,
        "todo",
        "add",
        "--goal-id",
        goal_id,
        "--role",
        "agent",
        "--task-class",
        "advancement_task",
        "--action-kind",
        "validate",
        "--target-key",
        "surface:vt-r03-recovery",
        "--text",
        "[P0] Clean recovery successor after fail-closed rejections",
        "--claimed-by",
        "worker-a",
        "--replan-obligation-id",
        obligation_id,
        "--turn-instance-id",
        turn_id,
        "--operation-id",
        "vt-r03-recovery-succ",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_succ == 0 and succ.get("ok") is True, (succ, proc_succ.stderr)
    recovery_todo_id = str(succ["todo_id"])

    valid_vision = _write_vision_payload(
        project_dir / "valid-recovery-vision.json",
        obligation_id=obligation_id,
        stride_control=stride_control,
        exhausted=False,
        retain_todo_id=recovery_todo_id,
    )
    rc_rec, rec, proc_rec = _run_json(
        *base_args,
        "refresh-state",
        "--goal-id",
        goal_id,
        "--agent-id",
        "worker-a",
        "--progress-scope",
        "agent_lane",
        "--classification",
        "bounded_replan_progress",
        "--recommended-action",
        "Execute clean recovery successor slice",
        "--delivery-batch-scale",
        "single_surface",
        "--delivery-outcome",
        "outcome_progress",
        "--delivery-boundary",
        "semantic_closeout",
        "--progress-result-class",
        "advanced",
        "--progress-surface-id",
        "surface:vt-r03-recovery",
        "--progress-hypothesis-id",
        "hypothesis-vt-r03-recovery",
        "--progress-probe-kind",
        "contract-validation",
        "--progress-evidence-id",
        "evidence-vt-successor",
        "--agent-vision-json",
        str(valid_vision),
        "--replan-obligation-id",
        obligation_id,
        "--turn-instance-id",
        turn_id,
        "--no-global-sync",
        "--suppress-external-sinks",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_rec == 0 and rec.get("ok") is True, (rec, proc_rec.stderr)

    owed = rec.get("settlement_owed")
    assert isinstance(owed, dict) and isinstance(owed.get("command"), str), rec
    spend_args = _extract_cli_args(
        owed["command"], registry_path=registry_path, runtime_root=runtime_root
    )
    rc_sp, sp, proc_sp = _run_json(*spend_args, cwd=project_dir, home_dir=home_dir)
    assert rc_sp == 0 and sp.get("ok") is True, (sp, proc_sp.stderr)
    assert sp.get("appended") is True
    assert _spent_count(runtime_root, goal_id) == 1

    # Replaying settlement after recovery produces zero duplicate debit.
    rc_sp2, sp2, proc_sp2 = _run_json(*spend_args, cwd=project_dir, home_dir=home_dir)
    assert rc_sp2 == 0 and sp2.get("ok") is True, (sp2, proc_sp2.stderr)
    assert sp2.get("appended") is False
    assert _spent_count(runtime_root, goal_id) == 1

    # Re-entry confirms closed replan obligation and selects the recovery successor cleanly.
    rc_q2, q2, proc_q2 = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--goal-id",
        goal_id,
        "--agent-id",
        "worker-a",
        "--turn-instance-id",
        "vt-r03-reentry-turn-2",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_q2 == 0, (q2, proc_q2.stderr)
    assert q2["decision"] == "run"
    assert q2["effective_action"] == "normal_run"
    assert q2.get("selected_todo", {}).get("todo_id") == recovery_todo_id
    assert not q2.get("autonomous_replan_obligation")


def test_vt_replan_effect_04_file_vs_sqlite_storage_authority_parity(
    tmp_path: Path,
) -> None:
    """VT-REPLAN-EFFECT-04: Identical replan semantic action & effect runtime commit/readback parity across File and SQLite."""
    observed: dict[str, dict[str, Any]] = {}

    for provider in ("file", "sqlite"):
        goal_id = f"vt-replan-parity-{provider}"
        project_dir, home_dir, registry_path, runtime_root, _state_path, base_args = _bootstrap_goal(
            tmp_path / provider,
            goal_id=goal_id,
            agents=("worker-a",),
            provider=provider,
            configure_storage=True,
        )

        # Effect runtime idempotent add + claim + stale CAS rejection + valid CAS complete.
        add_cmd = (
            *base_args,
            "todo",
            "add",
            "--goal-id",
            goal_id,
            "--role",
            "agent",
            "--task-class",
            "advancement_task",
            "--action-kind",
            "validate",
            "--target-key",
            "surface:parity-seed",
            "--text",
            "[P0] Parity seed task",
            "--operation-id",
            f"vt-parity-seed-{provider}",
            "--execute",
        )
        rc_a1, a1, proc_a1 = _run_json(*add_cmd, cwd=project_dir, home_dir=home_dir)
        assert rc_a1 == 0 and a1.get("ok") is True, (a1, proc_a1.stderr)
        rc_a2, a2, proc_a2 = _run_json(*add_cmd, cwd=project_dir, home_dir=home_dir)
        assert rc_a2 == 0 and a2.get("ok") is True, (a2, proc_a2.stderr)
        seed_id = str(a1["todo_id"])

        rc_cl, cl, proc_cl = _run_json(
            *base_args,
            "todo",
            "claim",
            "--goal-id",
            goal_id,
            "--todo-id",
            seed_id,
            "--agent-id",
            "worker-a",
            "--claimed-by",
            "worker-a",
            "--task-lease-idempotency-key",
            f"vt-parity-lease-{provider}",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_cl == 0 and cl.get("ok") is True, (cl, proc_cl.stderr)

        rc_stale, stale_out, _ = _run_json(
            *base_args,
            "todo",
            "complete",
            "--goal-id",
            goal_id,
            "--todo-id",
            seed_id,
            "--agent-id",
            "worker-a",
            "--task-lease-idempotency-key",
            f"vt-parity-lease-{provider}",
            "--task-lease-expected-version",
            "42",
            "--evidence",
            "Stale version check",
            "--execute",
            cwd=project_dir,
            home_dir=home_dir,
        )
        stale_cas_rejected = rc_stale != 0 or stale_out.get("ok") is False

        rc_comp, comp, proc_comp = _run_json(
            *base_args,
            "todo",
            "complete",
            "--goal-id",
            goal_id,
            "--todo-id",
            seed_id,
            "--agent-id",
            "worker-a",
            "--task-lease-idempotency-key",
            f"vt-parity-lease-{provider}",
            "--task-lease-expected-version",
            "1",
            "--evidence",
            "Parity seed verified",
            "--execute",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_comp == 0 and comp.get("ok") is True, (comp, proc_comp.stderr)

        # Replan obligation -> bound successor -> semantic writeback -> idempotent spend -> reentry.
        turn_id = f"vt-parity-turn-{provider}-1"
        rc_q1, q1, proc_q1 = _run_json(
            *base_args,
            "quota",
            "should-run",
            "--goal-id",
            goal_id,
            "--agent-id",
            "worker-a",
            "--turn-instance-id",
            turn_id,
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_q1 == 0, (q1, proc_q1.stderr)
        obligation_id = str(q1["autonomous_replan_obligation"]["obligation_id"])
        stride_control = _resolve_replan_stride_control(
            q1, base_args=base_args, cwd=project_dir, home_dir=home_dir
        )

        rc_succ, succ, proc_succ = _run_json(
            *base_args,
            "todo",
            "add",
            "--goal-id",
            goal_id,
            "--role",
            "agent",
            "--task-class",
            "advancement_task",
            "--action-kind",
            "validate",
            "--target-key",
            "surface:parity-successor",
            "--text",
            "[P0] Parity successor slice",
            "--claimed-by",
            "worker-a",
            "--replan-obligation-id",
            obligation_id,
            "--turn-instance-id",
            turn_id,
            "--operation-id",
            f"vt-parity-succ-{provider}",
            "--execute",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_succ == 0 and succ.get("ok") is True, (succ, proc_succ.stderr)
        successor_id = str(succ["todo_id"])

        vision_path = _write_vision_payload(
            project_dir / "parity-vision.json",
            obligation_id=obligation_id,
            stride_control=stride_control,
            exhausted=False,
            retain_todo_id=successor_id,
        )
        rc_ref, ref, proc_ref = _run_json(
            *base_args,
            "refresh-state",
            "--goal-id",
            goal_id,
            "--agent-id",
            "worker-a",
            "--progress-scope",
            "agent_lane",
            "--classification",
            "bounded_replan_progress",
            "--recommended-action",
            "Continue with parity successor slice",
            "--delivery-batch-scale",
            "single_surface",
            "--delivery-outcome",
            "outcome_progress",
            "--delivery-boundary",
            "semantic_closeout",
            "--progress-result-class",
            "advanced",
            "--progress-surface-id",
            "surface:parity-successor",
            "--progress-hypothesis-id",
            "hypothesis-parity",
            "--progress-probe-kind",
            "contract-validation",
            "--progress-evidence-id",
            "evidence-vt-successor",
            "--agent-vision-json",
            str(vision_path),
            "--replan-obligation-id",
            obligation_id,
            "--turn-instance-id",
            turn_id,
            "--no-global-sync",
            "--suppress-external-sinks",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_ref == 0 and ref.get("ok") is True, (ref, proc_ref.stderr)

        owed = ref.get("settlement_owed")
        assert isinstance(owed, dict) and isinstance(owed.get("command"), str), ref
        spend_cmd = _extract_cli_args(
            owed["command"], registry_path=registry_path, runtime_root=runtime_root
        )
        rc_sp1, sp1, proc_sp1 = _run_json(*spend_cmd, cwd=project_dir, home_dir=home_dir)
        assert rc_sp1 == 0 and sp1.get("ok") is True, (sp1, proc_sp1.stderr)
        assert sp1.get("appended") is True
        rc_sp2, sp2, proc_sp2 = _run_json(*spend_cmd, cwd=project_dir, home_dir=home_dir)
        assert rc_sp2 == 0 and sp2.get("ok") is True, (sp2, proc_sp2.stderr)
        assert sp2.get("appended") is False

        rc_q2, q2, proc_q2 = _run_json(
            *base_args,
            "quota",
            "should-run",
            "--goal-id",
            goal_id,
            "--agent-id",
            "worker-a",
            "--turn-instance-id",
            f"vt-parity-turn-{provider}-2",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_q2 == 0, (q2, proc_q2.stderr)

        rc_list, listed, proc_list = _run_json(
            *base_args,
            "todo",
            "list",
            "--goal-id",
            goal_id,
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_list == 0, (listed, proc_list.stderr)
        todos = listed.get("todos") or listed.get("items") or []
        statuses = sorted(str(item.get("status")) for item in todos)

        observed[provider] = {
            "idempotent_add_same_id": str(a2["todo_id"]) == seed_id,
            "stale_cas_rejected": stale_cas_rejected,
            "replan_decision": q1["decision"],
            "replan_effective_action": q1["effective_action"],
            "successor_recorded": bool(succ.get("replan_transition", {}).get("recorded")),
            "writeback_ok": bool(ref.get("ok")),
            "spend_count": _spent_count(runtime_root, goal_id),
            "reentry_decision": q2["decision"],
            "reentry_effective_action": q2["effective_action"],
            "reentry_selects_successor": q2.get("selected_todo", {}).get("todo_id") == successor_id,
            "reentry_replan_closed": not bool(q2.get("autonomous_replan_obligation")),
            "todo_statuses": statuses,
        }

    assert observed["file"] == observed["sqlite"] == {
        "idempotent_add_same_id": True,
        "stale_cas_rejected": True,
        "replan_decision": "autonomous_replan_required",
        "replan_effective_action": "autonomous_replan_required",
        "successor_recorded": True,
        "writeback_ok": True,
        "spend_count": 1,
        "reentry_decision": "run",
        "reentry_effective_action": "normal_run",
        "reentry_selects_successor": True,
        "reentry_replan_closed": True,
        "todo_statuses": ["done", "open"],
    }, observed
