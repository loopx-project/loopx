"""Next-generation rewrite-portable black-box VerifyTree contract suite.

Exercises external public CLI contracts ONLY via subprocess invocations of
`LOOPX_VERIFY_BIN` (defaulting to `[sys.executable, "-m", "loopx.cli"]`),
inspecting public JSON stdout, exit codes, and durable workspace artifacts.

Zero internal `loopx.*` imports, zero monkeypatches, and zero internal prose
assertions so the exact suite can run unchanged against a next-gen rewrite
(TypeScript, Rust, or Go).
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
    return [sys.executable, "-m", "loopx.cli"]


def _isolated_env(home_dir: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["HOME"] = str(home_dir)
    # A checkout above the fixture must not turn a plain project into a Git workspace.
    env["GIT_CEILING_DIRECTORIES"] = str(home_dir.parent.resolve())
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
    goal_id: str = "vt-goal",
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
        "VerifyTree portable external contract",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc == 0, proc.stderr
    assert boot["storage_selection"]["ok"] is True
    assert boot["storage_selection"]["handoff_mode"] == "hard_lease"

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


def test_vt_preflight_01_version_and_isolated_doctor(tmp_path: Path) -> None:
    """VT-PREFLIGHT-01: `--version` and isolated `doctor` external contract."""
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    work_dir = tmp_path / "work"
    work_dir.mkdir()

    ver = _run_cli("--version", cwd=work_dir, home_dir=home_dir)
    assert ver.returncode == 0, ver.stderr
    tokens = ver.stdout.strip().split()
    assert len(tokens) >= 2
    assert any(ch.isdigit() for ch in tokens[-1])

    rc, payload, proc = _run_json(
        "doctor",
        "--installation-only",
        cwd=work_dir,
        home_dir=home_dir,
    )
    assert rc == 0, proc.stderr
    assert payload["scope"] == "installation_only"
    checks = {item["id"]: item for item in payload["checks"]}
    assert checks["command_available"]["required"] is True
    assert checks["command_available"]["ok"] is True


def test_vt_boundary_01_public_private_scan_fail_closed(tmp_path: Path) -> None:
    """VT-BOUNDARY-01: `check --scan-path` rejects leaked paths/tokens and passes clean fixtures."""
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    scan_dir = tmp_path / "scan"
    scan_dir.mkdir()

    clean_file = scan_dir / "clean.md"
    clean_file.write_text("# Public Contract\n\nNo private paths or credentials.\n", encoding="utf-8")

    rc_clean, clean_payload, clean_proc = _run_json(
        "check",
        "--scan-path",
        str(clean_file),
        cwd=scan_dir,
        home_dir=home_dir,
    )
    assert rc_clean == 0, clean_proc.stderr
    assert clean_payload["ok"] is True
    assert clean_payload["summary"]["errors"] == 0
    assert clean_payload["error_diagnostics"] == []

    # Construct synthetic leaks dynamically so this test file itself remains clean.
    synthetic_home = "/" + "Users" + "/synthetic-fixture/" + "Documents/private-notes"
    synthetic_token = "gh" + "p_" + ("Ab12" * 9)

    leaked_home_file = scan_dir / "leaked_home.md"
    leaked_home_file.write_text(f"Local path: {synthetic_home}\n", encoding="utf-8")
    rc_home, home_payload, _ = _run_json(
        "check",
        "--scan-path",
        str(leaked_home_file),
        cwd=scan_dir,
        home_dir=home_dir,
    )
    assert rc_home != 0
    assert home_payload["ok"] is False
    assert home_payload["summary"]["errors"] >= 1
    assert any(diag["severity"] == "error" for diag in home_payload["error_diagnostics"])

    leaked_token_file = scan_dir / "leaked_token.txt"
    leaked_token_file.write_text(f"{'tok'}en={synthetic_token}\n", encoding="utf-8")
    rc_tok, tok_payload, _ = _run_json(
        "check",
        "--scan-path",
        str(leaked_token_file),
        cwd=scan_dir,
        home_dir=home_dir,
    )
    assert rc_tok != 0
    assert tok_payload["ok"] is False
    assert tok_payload["summary"]["errors"] >= 1
    assert any(diag["severity"] == "error" for diag in tok_payload["error_diagnostics"])


def test_vt_todo_01_goal_todo_lifecycle_and_boundary_validation(tmp_path: Path) -> None:
    """VT-TODO-01: Goal bootstrap + todo add/list/update/complete + invalid text rejection."""
    project_dir, home_dir, registry_path, runtime_root = _bootstrap_isolated_goal(tmp_path)
    base_args = ("--registry", str(registry_path), "--runtime-root", str(runtime_root))

    # Empty / whitespace-only text must fail closed before mutating state.
    rc_bad, bad_payload, _ = _run_json(
        *base_args,
        "todo",
        "add",
        "--goal-id",
        "vt-goal",
        "--role",
        "agent",
        "--text",
        "  \t\u2003\n ",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_bad != 0
    assert bad_payload["ok"] is False

    rc_add, add_payload, add_proc = _run_json(
        *base_args,
        "todo",
        "add",
        "--goal-id",
        "vt-goal",
        "--role",
        "agent",
        "--text",
        "  Portable\u2003contract   task  ",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_add == 0, add_proc.stderr
    assert add_payload["ok"] is True
    todo_id = add_payload["todo_id"]
    assert add_payload["todo"]["title"] == "Portable contract task"
    assert add_payload["todo"]["status"] == "open"

    rc_claim, claim_payload, claim_proc = _run_json(
        *base_args,
        "todo",
        "claim",
        "--goal-id",
        "vt-goal",
        "--todo-id",
        todo_id,
        "--agent-id",
        "worker-a",
        "--claimed-by",
        "worker-a",
        "--task-lease-idempotency-key",
        "vt-todo-lease-1",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_claim == 0, claim_proc.stderr
    assert claim_payload["ok"] is True
    assert claim_payload["lease"]["version"] == 1

    # Invalid update text must be rejected without mutating existing Todo text.
    rc_bad_upd, bad_upd, _ = _run_json(
        *base_args,
        "todo",
        "update",
        "--goal-id",
        "vt-goal",
        "--todo-id",
        todo_id,
        "--agent-id",
        "worker-a",
        "--text",
        "   \n\t ",
        "--update-operation-id",
        "vt-upd-invalid",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_bad_upd != 0
    assert bad_upd["ok"] is False

    rc_upd, upd_payload, upd_proc = _run_json(
        *base_args,
        "todo",
        "update",
        "--goal-id",
        "vt-goal",
        "--todo-id",
        todo_id,
        "--agent-id",
        "worker-a",
        "--text",
        "Updated\u2003portable   contract",
        "--update-operation-id",
        "vt-upd-1",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_upd == 0, upd_proc.stderr
    assert upd_payload["ok"] is True

    rc_comp, comp_payload, comp_proc = _run_json(
        *base_args,
        "todo",
        "complete",
        "--goal-id",
        "vt-goal",
        "--todo-id",
        todo_id,
        "--agent-id",
        "worker-a",
        "--task-lease-idempotency-key",
        "vt-todo-lease-1",
        "--task-lease-expected-version",
        "1",
        "--evidence",
        "Verified via black-box CLI contract",
        "--next-agent-todo",
        "Follow-up verification item",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_comp == 0, comp_proc.stderr
    assert comp_payload["changed"] is True

    rc_list, list_payload, list_proc = _run_json(
        *base_args,
        "todo",
        "list",
        "--goal-id",
        "vt-goal",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_list == 0, list_proc.stderr
    assert list_payload["ok"] is True
    by_id = {row["todo_id"]: row for row in list_payload["todos"]}
    assert by_id[todo_id]["done"] is True
    assert by_id[todo_id]["status"] == "done"
    assert by_id[todo_id]["title"] == "Updated portable contract"
    assert any(
        row["status"] == "open" and row["done"] is False and row["title"] == "Follow-up verification item"
        for row in list_payload["todos"]
    )
    state_md = (project_dir / ".loopx" / "goals" / "vt-goal" / "ACTIVE_GOAL_STATE.md").read_text(
        encoding="utf-8"
    )
    assert "Updated portable contract" in state_md
    assert "Follow-up verification item" in state_md


def test_vt_lease_01_hard_lease_cas_and_owner_isolation(tmp_path: Path) -> None:
    """VT-LEASE-01: Hard-lease acquire -> CAS/owner rejection -> renew/release readback."""
    project_dir, home_dir, registry_path, runtime_root = _bootstrap_isolated_goal(
        tmp_path, agents=("worker-a", "worker-b")
    )
    base_args = ("--registry", str(registry_path), "--runtime-root", str(runtime_root))

    rc_add, add_payload, add_proc = _run_json(
        *base_args,
        "todo",
        "add",
        "--goal-id",
        "vt-goal",
        "--role",
        "agent",
        "--text",
        "Lease CAS verification target",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_add == 0, add_proc.stderr
    todo_id = add_payload["todo_id"]

    rc_acq, acq_payload, acq_proc = _run_json(
        *base_args,
        "task-lease",
        "acquire",
        "--goal-id",
        "vt-goal",
        "--todo-id",
        todo_id,
        "--owner",
        "worker-a",
        "--idempotency-key",
        "lease-gen-1",
        "--ttl-seconds",
        "600",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_acq == 0, acq_proc.stderr
    assert acq_payload["changed"] is True
    assert acq_payload["handoff_mode"] == "hard_lease"
    assert acq_payload["lease"]["version"] == 1
    assert acq_payload["lease"]["lease_epoch"] == 1
    assert acq_payload["lease"]["owner"] == "worker-a"
    assert acq_payload["lease"]["status"] == "active"

    # Wrong expected version must fail closed without advancing lease version.
    rc_bad_ver, bad_ver_payload, _ = _run_json(
        *base_args,
        "task-lease",
        "renew",
        "--goal-id",
        "vt-goal",
        "--todo-id",
        todo_id,
        "--owner",
        "worker-a",
        "--idempotency-key",
        "lease-gen-1",
        "--expected-version",
        "99",
        "--ttl-seconds",
        "600",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_bad_ver != 0
    assert bad_ver_payload["ok"] is False
    assert bad_ver_payload["actual_version"] == 1

    # Wrong owner must fail closed even with matching version.
    rc_bad_owner, bad_owner_payload, _ = _run_json(
        *base_args,
        "task-lease",
        "renew",
        "--goal-id",
        "vt-goal",
        "--todo-id",
        todo_id,
        "--owner",
        "worker-b",
        "--idempotency-key",
        "lease-gen-1",
        "--expected-version",
        "1",
        "--ttl-seconds",
        "600",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_bad_owner != 0
    assert bad_owner_payload["ok"] is False
    assert bad_owner_payload["actual_version"] == 1

    # Matching version + owner renew advances version within same epoch.
    rc_ren, ren_payload, ren_proc = _run_json(
        *base_args,
        "task-lease",
        "renew",
        "--goal-id",
        "vt-goal",
        "--todo-id",
        todo_id,
        "--owner",
        "worker-a",
        "--idempotency-key",
        "lease-gen-1",
        "--expected-version",
        "1",
        "--ttl-seconds",
        "600",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_ren == 0, ren_proc.stderr
    assert ren_payload["ok"] is True
    assert ren_payload["lease"]["version"] == 2
    assert ren_payload["lease"]["lease_epoch"] == 1

    # Matching version release transitions lease cleanly; stale version is rejected.
    rc_rel, rel_payload, rel_proc = _run_json(
        *base_args,
        "task-lease",
        "release",
        "--goal-id",
        "vt-goal",
        "--todo-id",
        todo_id,
        "--owner",
        "worker-a",
        "--idempotency-key",
        "lease-gen-1",
        "--expected-version",
        "2",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_rel == 0, rel_proc.stderr
    assert rel_payload["ok"] is True
    assert rel_payload["lease"]["status"] == "released"
    assert rel_payload["lease"]["version"] == 2

    rc_insp, insp_payload, insp_proc = _run_json(
        *base_args,
        "task-lease",
        "inspect",
        "--goal-id",
        "vt-goal",
        "--todo-id",
        todo_id,
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_insp == 0, insp_proc.stderr
    assert insp_payload["ok"] is True
    assert insp_payload["active"] is False
    assert insp_payload["lease"]["status"] == "released"
    assert insp_payload["lease"]["version"] == 2

    rc_post_rel, post_rel_payload, _ = _run_json(
        *base_args,
        "task-lease",
        "renew",
        "--goal-id",
        "vt-goal",
        "--todo-id",
        todo_id,
        "--owner",
        "worker-a",
        "--idempotency-key",
        "lease-gen-1",
        "--expected-version",
        "2",
        "--ttl-seconds",
        "600",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_post_rel != 0
    assert post_rel_payload["ok"] is False


def test_vt_turn_01_quota_admission_replay_and_settlement_binding(tmp_path: Path) -> None:
    """VT-TURN-01: `quota should-run` admission -> idempotent replay -> settlement binding safety."""
    project_dir, home_dir, registry_path, runtime_root = _bootstrap_isolated_goal(tmp_path)
    base_args = ("--registry", str(registry_path), "--runtime-root", str(runtime_root))

    rc_add, add_payload, add_proc = _run_json(
        *base_args,
        "todo",
        "add",
        "--goal-id",
        "vt-goal",
        "--role",
        "agent",
        "--text",
        "Turn settlement contract item",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_add == 0, add_proc.stderr
    todo_id = add_payload["todo_id"]

    rc_claim, claim_payload, claim_proc = _run_json(
        *base_args,
        "todo",
        "claim",
        "--goal-id",
        "vt-goal",
        "--todo-id",
        todo_id,
        "--agent-id",
        "worker-a",
        "--claimed-by",
        "worker-a",
        "--task-lease-idempotency-key",
        "vt-turn-lease-1",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_claim == 0, claim_proc.stderr
    assert claim_payload["ok"] is True

    turn_id = "vt-turn-001"
    rc_q1, q1_payload, q1_proc = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--goal-id",
        "vt-goal",
        "--agent-id",
        "worker-a",
        "--runtime-profile",
        "generic_cli",
        "--turn-instance-id",
        turn_id,
        "--todo-id",
        todo_id,
        "--context-delivery",
        "off",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_q1 == 0, q1_proc.stderr
    assert q1_payload["ok"] is True
    assert q1_payload["should_run"] is True
    r1 = q1_payload["heartbeat_receipt"]
    assert r1["status"] == "committed"
    assert r1["turn_instance_id"] == turn_id
    assert r1["settlement_identity"]["effect_id"] == f"vt-goal:worker-a:{todo_id}:{turn_id}"

    # Replay under identical turn-instance-id must preserve identity without minting a second event.
    rc_q2, q2_payload, q2_proc = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--goal-id",
        "vt-goal",
        "--agent-id",
        "worker-a",
        "--runtime-profile",
        "generic_cli",
        "--turn-instance-id",
        turn_id,
        "--todo-id",
        todo_id,
        "--context-delivery",
        "off",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_q2 == 0, q2_proc.stderr
    assert q2_payload["ok"] is True
    r2 = q2_payload["heartbeat_receipt"]
    assert r2["status"] == "replayed"
    assert r2["event_id"] == r1["event_id"]
    assert r2["settlement_identity"] == r1["settlement_identity"]

    # Negative settlement binding: terminal no-follow-up completion before writeback fails closed.
    rc_pre, pre_payload, _ = _run_json(
        *base_args,
        "todo",
        "complete",
        "--goal-id",
        "vt-goal",
        "--todo-id",
        todo_id,
        "--agent-id",
        "worker-a",
        "--task-lease-idempotency-key",
        "vt-turn-lease-1",
        "--task-lease-expected-version",
        "1",
        "--turn-instance-id",
        turn_id,
        "--evidence",
        "Premature completion before writeback",
        "--no-follow-up",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_pre != 0
    assert pre_payload["ok"] is False
    assert pre_payload["settlement_blocked_completion"] is True
    assert pre_payload["settlement_result"]["failure"]["kind"] == "writeback_missing"

    # Accountable semantic closeout binds writeback + quota spend to the exact Turn identity.
    vision_path = tmp_path / "vision.json"
    vision_path.write_text(
        json.dumps(
            {
                "schema_version": "goal_vision_replan_contract_v0",
                "state": "no_followup",
                "vision_patch": {"acceptance_summary": "Verified portable contract item."},
                "path_delta": {
                    "schema_version": "goal_path_delta_v0",
                    "outcome": "continue",
                    "prior_assumption": "Viable route.",
                    "observed_reality": "Contract verified.",
                    "retained": ["Route"],
                    "evidence_refs": [f"evidence:{turn_id}"],
                },
            }
        ),
        encoding="utf-8",
    )
    rc_rs, rs_payload, rs_proc = _run_json(
        *base_args,
        "refresh-state",
        "--goal-id",
        "vt-goal",
        "--classification",
        "Verified portable contract",
        "--delivery-outcome",
        "outcome_progress",
        "--delivery-batch-scale",
        "implementation",
        "--progress-result-class",
        "advanced",
        "--delivery-boundary",
        "semantic_closeout",
        "--todo-id",
        todo_id,
        "--turn-instance-id",
        turn_id,
        "--agent-id",
        "worker-a",
        "--task-lease-idempotency-key",
        "vt-turn-lease-1",
        "--task-lease-expected-version",
        "1",
        "--agent-vision-json",
        str(vision_path),
        "--settle-turn",
        "--settlement-receipt",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_rs == 0, rs_proc.stderr
    assert rs_payload["ok"] is True
    assert rs_payload["appended"] is True

    rc_comp, comp_payload, comp_proc = _run_json(
        *base_args,
        "todo",
        "complete",
        "--goal-id",
        "vt-goal",
        "--todo-id",
        todo_id,
        "--agent-id",
        "worker-a",
        "--task-lease-idempotency-key",
        "vt-turn-lease-1",
        "--task-lease-expected-version",
        "1",
        "--turn-instance-id",
        turn_id,
        "--evidence",
        "Verified portable contract",
        "--no-follow-up",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_comp == 0, comp_proc.stderr
    assert comp_payload["changed"] is True
    assert comp_payload["completion_identity_source"] == "turn_settlement"

    rc_rec, rec_payload, rec_proc = _run_json(
        *base_args,
        "quota",
        "receipt",
        "--goal-id",
        "vt-goal",
        "--agent-id",
        "worker-a",
        "--turn-instance-id",
        turn_id,
        "--include-settlement",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_rec == 0, rec_proc.stderr
    assert rec_payload["ok"] is True
    assert rec_payload["settlement_verified"] is True
    assert rec_payload["completion_receipt"] is not None


def test_vt_handoff_01_mode_switch_obsolete_lease_ignore_and_transfer(tmp_path: Path) -> None:
    """VT-HANDOFF-01: Canonical handoff-mode switch, obsolete lease/display isolation, transfer replay, and release."""
    goal_id = "vt-handoff"
    project_dir, home_dir, registry_path, runtime_root = _bootstrap_isolated_goal(
        tmp_path,
        goal_id=goal_id,
        agents=("agent-a", "agent-b"),
    )
    base_args = ("--registry", str(registry_path), "--runtime-root", str(runtime_root))
    reg_goal = json.loads(registry_path.read_text(encoding="utf-8"))["goals"][0]
    raw_state = Path(str(reg_goal["state_file"]))
    state_file = raw_state if raw_state.is_absolute() else (project_dir / raw_state)

    rc_s0, show0, p_s0 = _run_json(
        *base_args, "handoff-mode", "show", "--goal-id", goal_id, cwd=project_dir, home_dir=home_dir,
    )
    assert rc_s0 == 0 and show0["handoff_mode"] == "hard_lease", p_s0.stderr
    assert show0["source"] == "canonical_provider"

    rc_soft, set_soft, p_soft = _run_json(
        *base_args,
        "handoff-mode",
        "set",
        "--goal-id",
        goal_id,
        "--mode",
        "soft_claim",
        "--operation-id",
        "vt-mode-soft",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_soft == 0 and set_soft["changed"] is True, p_soft.stderr
    rc_s1, show1, _ = _run_json(
        *base_args, "handoff-mode", "show", "--goal-id", goal_id, cwd=project_dir, home_dir=home_dir,
    )
    assert rc_s1 == 0 and show1["handoff_mode"] == "soft_claim"

    rc_hard, set_hard, p_hard = _run_json(
        *base_args,
        "handoff-mode",
        "set",
        "--goal-id",
        goal_id,
        "--mode",
        "hard_lease",
        "--operation-id",
        "vt-mode-hard",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_hard == 0 and set_hard["changed"] is True, p_hard.stderr

    rc_add, added, p_add = _run_json(
        *base_args,
        "todo",
        "add",
        "--goal-id",
        goal_id,
        "--role",
        "agent",
        "--priority",
        "P1",
        "--text",
        "Verify canonical handoff and lease inspection",
        "--claimed-by",
        "agent-a",
        "--operation-id",
        "vt-handoff-add",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_add == 0 and added["ok"] is True, p_add.stderr
    todo_id = str(added["todo_id"])

    rc_acq, acq, p_acq = _run_json(
        *base_args,
        "task-lease",
        "acquire",
        "--goal-id",
        goal_id,
        "--todo-id",
        todo_id,
        "--owner",
        "agent-a",
        "--idempotency-key",
        "vt-h-a1",
        "--expected-version",
        "0",
        "--ttl-seconds",
        "600",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_acq == 0 and acq["acquired"] is True and acq["lease"]["version"] == 1, p_acq.stderr

    obsolete_lease = runtime_root / "goals" / goal_id / "task-leases" / f"{todo_id}.json"
    obsolete_lease.parent.mkdir(parents=True, exist_ok=True)
    obsolete_bytes = json.dumps({"owner": "stale-agent", "version": 999}).encode("utf-8")
    obsolete_lease.write_bytes(obsolete_bytes)
    state_file.unlink()

    rc_insp, insp, p_insp = _run_json(
        *base_args,
        "task-lease",
        "inspect",
        "--goal-id",
        goal_id,
        "--todo-id",
        todo_id,
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_insp == 0 and insp["active"] is True, p_insp.stderr
    assert insp["lease"]["owner"] == "agent-a" and insp["lease"]["version"] == 1
    assert insp["lease_path"] is None and insp["legacy_fallback_used"] is False
    assert obsolete_lease.read_bytes() == obsolete_bytes
    assert not state_file.exists()

    state_file.write_text("---\nhandoff_mode: soft_claim\n", encoding="utf-8")
    rc_s2, show2, _ = _run_json(
        *base_args, "handoff-mode", "show", "--goal-id", goal_id, cwd=project_dir, home_dir=home_dir,
    )
    assert rc_s2 == 0 and show2["handoff_mode"] == "hard_lease"

    transfer_args = (
        *base_args,
        "task-lease",
        "transfer",
        "--goal-id",
        goal_id,
        "--todo-id",
        todo_id,
        "--owner",
        "agent-a",
        "--idempotency-key",
        "vt-h-a1",
        "--expected-version",
        "1",
        "--new-owner",
        "agent-b",
        "--new-idempotency-key",
        "vt-h-b1",
        "--transfer-claim",
        "--ttl-seconds",
        "600",
    )
    rc_tr, transferred, p_tr = _run_json(*transfer_args, cwd=project_dir, home_dir=home_dir)
    assert rc_tr == 0 and transferred["transferred"] is True and transferred["transfer_claim"] is True, p_tr.stderr
    assert transferred["claimed_by"] == "agent-b"
    assert transferred["lease"]["version"] == 2 and transferred["lease"]["lease_epoch"] == 2

    rc_rep, replayed, p_rep = _run_json(*transfer_args, cwd=project_dir, home_dir=home_dir)
    assert rc_rep == 0 and replayed["status"] == "replayed", p_rep.stderr
    assert replayed["original_receipt"] == transferred["original_receipt"]
    assert replayed["lease"]["version"] == 2

    rc_rel, released, p_rel = _run_json(
        *base_args,
        "task-lease",
        "release",
        "--goal-id",
        goal_id,
        "--todo-id",
        todo_id,
        "--owner",
        "agent-b",
        "--idempotency-key",
        "vt-h-b1",
        "--expected-version",
        "2",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_rel == 0 and released["released"] is True and released["lease"]["status"] == "released", p_rel.stderr
def test_vt_portable_05_quota_selection_claim_exclusion_and_user_gate_parity(
    tmp_path: Path,
) -> None:
    """VT-PORTABLE-05: File vs SQLite parity across multi-agent claim isolation and scoped user_gate unblocking."""
    from concurrent.futures import ThreadPoolExecutor

    goal_id = "vt-portable-05-goal"

    def _run_provider_gate_parity(provider: str) -> dict[str, Any]:
        root = tmp_path / provider
        home_dir = root / "home"
        home_dir.mkdir(parents=True, exist_ok=True)
        project_dir = root / "project"
        project_dir.mkdir(parents=True, exist_ok=True)
        runtime_root = home_dir / ".loopx"

        if provider != "sqlite":
            cfg_file = root / "goal-storage.json"
            cfg_file.write_text(
                json.dumps(
                    {
                        "schema_version": "loopx_goal_storage_defaults_v1",
                        "new_goal_provider": provider,
                        "canonical_creation": True,
                        "new_goal_handoff_mode": "soft_claim",
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            rc_p, prev, p_p = _run_json(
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
            assert rc_p == 0 and prev["ok"] is True, (prev, p_p.stderr)
            rc_a, applied, p_a = _run_json(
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
            assert rc_a == 0 and applied["ok"] is True, (applied, p_a.stderr)

        rc_b, boot, proc_b = _run_json(
            "--runtime-root",
            str(runtime_root),
            "bootstrap",
            "--project",
            str(project_dir),
            "--goal-id",
            goal_id,
            "--objective",
            "Verify portable multi-agent quota selection and user_gate resolution.",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_b == 0 and boot["storage_selection"]["provider"] == provider, (boot, proc_b.stderr)
        registry_path = project_dir / ".loopx" / "registry.json"
        base_args = ("--registry", str(registry_path), "--runtime-root", str(runtime_root))

        def _call(*args: str) -> dict[str, Any]:
            rc, payload, proc = _run_json(*base_args, *args, cwd=project_dir, home_dir=home_dir)
            assert rc == 0 and payload["ok"] is True, (args, payload, proc.stderr)
            return payload

        _call(
            "configure-goal",
            "--goal-id",
            goal_id,
            "--quota-compute",
            "1",
            "--agent-model",
            "peer_v1",
            "--registered-agent",
            "worker-a",
            "--registered-agent",
            "worker-b",
            "--execute",
        )

        blocked_a = _call(
            "todo",
            "add",
            "--goal-id",
            goal_id,
            "--role",
            "agent",
            "--text",
            "Implement worker-a gated task",
            "--status",
            "blocked",
            "--claimed-by",
            "worker-a",
        )["todo_id"]
        gate_a = _call(
            "todo",
            "add",
            "--goal-id",
            goal_id,
            "--role",
            "user",
            "--text",
            "Approve worker-a deliverable",
            "--task-class",
            "user_gate",
            "--agent-id",
            "worker-a",
            "--blocks-agent",
            "worker-a",
            "--unblocks-todo-id",
            blocked_a,
        )["todo_id"]
        peer_b = _call(
            "todo",
            "add",
            "--goal-id",
            goal_id,
            "--role",
            "agent",
            "--text",
            "Execute independent worker-b task",
            "--claimed-by",
            "worker-b",
        )["todo_id"]

        guard_a_blocked = _call(
            "quota",
            "should-run",
            "--goal-id",
            goal_id,
            "--agent-id",
            "worker-a",
            "--context-delivery",
            "off",
        )
        assert guard_a_blocked["requires_user_action"] is True
        summary_a = guard_a_blocked["user_todo_summary"]
        gate_items_a = (
            summary_a["first_open_items"]
            if "gate_open_items_ref" in summary_a
            else summary_a["gate_open_items"]
        )
        assert [row["todo_id"] for row in gate_items_a] == [gate_a]

        guard_b = _call(
            "quota",
            "should-run",
            "--goal-id",
            goal_id,
            "--agent-id",
            "worker-b",
            "--context-delivery",
            "off",
        )
        assert guard_b["should_run"] is True
        assert guard_b["selected_todo"]["todo_id"] == peer_b

        completed = _call(
            "todo",
            "complete",
            "--goal-id",
            goal_id,
            "--role",
            "user",
            "--todo-id",
            gate_a,
            "--agent-id",
            "worker-a",
            "--decision-outcome",
            "approve",
            "--evidence",
            "Approved worker-a task",
        )
        assert completed["completed"] is True
        assert completed["unblock_resume"]["state"] == "resumed"

        blocked_after = _call("todo", "list", "--goal-id", goal_id, "--todo-id", blocked_a)
        assert blocked_after["authority_read"]["source_authority"] == f"{provider}_v0"
        assert blocked_after["todo"]["status"] == "open"

        guard_a_resumed = _call(
            "quota",
            "should-run",
            "--goal-id",
            goal_id,
            "--agent-id",
            "worker-a",
            "--context-delivery",
            "off",
        )
        assert guard_a_resumed["should_run"] is True
        assert guard_a_resumed["selected_todo"]["todo_id"] == blocked_a

        index_path = runtime_root / "goals" / goal_id / "runs" / "index.jsonl"
        index_rows = (
            [
                json.loads(line)
                for line in index_path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            if index_path.is_file()
            else []
        )
        assert not any(row.get("classification") == "quota_slot_spent" for row in index_rows)

        return {
            "a_blocked_requires_user": guard_a_blocked["requires_user_action"],
            "a_gate_count": len(gate_items_a),
            "b_selected_own": guard_b["selected_todo"]["todo_id"] == peer_b,
            "b_should_run": guard_b["should_run"],
            "a_resumed_status": blocked_after["todo"]["status"],
            "a_resumed_selected": guard_a_resumed["selected_todo"]["todo_id"] == blocked_a,
            "zero_spend": True,
        }

    observed: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_file = pool.submit(_run_provider_gate_parity, "file")
        f_sqlite = pool.submit(_run_provider_gate_parity, "sqlite")
        observed["file"] = f_file.result()
        observed["sqlite"] = f_sqlite.result()

    assert observed["file"] == observed["sqlite"], observed
