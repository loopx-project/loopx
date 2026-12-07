"""Next-generation rewrite-portable black-box VerifyTree suite for Delegation & Replan.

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
import time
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


def _bootstrap_goal(
    tmp_path: Path,
    *,
    goal_id: str = "vt-delegation",
    agents: tuple[str, ...] = ("worker-a",),
) -> tuple[Path, Path, Path, Path, tuple[str, ...]]:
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
        "VerifyTree delegation and replan portable contract",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc == 0, proc.stderr
    assert boot["storage_selection"]["ok"] is True
    assert boot["storage_selection"]["handoff_mode"] == "hard_lease"

    registry_path = project_dir / ".loopx" / "registry.json"
    runtime_root = home_dir / ".loopx"
    base_args = ("--registry", str(registry_path), "--runtime-root", str(runtime_root))

    for agent_id in agents:
        rc_reg, reg_payload, reg_proc = _run_json(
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
        assert rc_reg == 0, reg_proc.stderr
        assert reg_payload["ok"] is True

    return project_dir, home_dir, registry_path, runtime_root, base_args


def _add_and_claim_todo(
    base_args: tuple[str, ...],
    *,
    goal_id: str,
    agent_id: str,
    text: str,
    lease_key: str | None = None,
    cwd: Path,
    home_dir: Path,
) -> tuple[str, dict[str, Any]]:
    rc_add, add_payload, add_proc = _run_json(
        *base_args,
        "todo",
        "add",
        "--goal-id",
        goal_id,
        "--role",
        "agent",
        "--text",
        text,
        "--execute",
        cwd=cwd,
        home_dir=home_dir,
    )
    assert rc_add == 0, add_proc.stderr
    todo_id = add_payload["todo_id"]

    claim_cmd = [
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
    ]
    if lease_key is not None:
        claim_cmd.extend(["--task-lease-idempotency-key", lease_key])
    rc_claim, claim_payload, claim_proc = _run_json(*claim_cmd, cwd=cwd, home_dir=home_dir)
    assert rc_claim == 0, claim_proc.stderr
    assert claim_payload["ok"] is True
    return todo_id, claim_payload


def _write_delegation_fixture(
    tmp_path: Path,
    *,
    todo_id: str,
    hold_until_stopped: bool = False,
) -> tuple[Path, Path, Path, Path]:
    workspace = tmp_path / "analyst-workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    host_script = tmp_path / "portable_host.py"
    marker = tmp_path / "host-started"
    if hold_until_stopped:
        host_script.write_text(
            "import sys, time\n"
            "from pathlib import Path\n"
            "sys.stdin.read()\n"
            "Path(sys.argv[1]).write_text('started', encoding='utf-8')\n"
            "while True:\n"
            "    time.sleep(0.1)\n",
            encoding="utf-8",
        )
    else:
        host_script.write_text(
            "import sys\n"
            "from pathlib import Path\n"
            "Path(sys.argv[1]).write_text('invoked', encoding='utf-8')\n",
            encoding="utf-8",
        )
    config_path = tmp_path / "delegations.json"
    config_path.write_text(
        json.dumps(
            {
                "schema_version": "loopx_local_delegation_v0",
                "bindings": [
                    {
                        "id": "analysis",
                        "agent_id": "analyst",
                        "todo_id": todo_id,
                        "requesters": ["lead"],
                        "workspace": str(workspace),
                        "timeout_seconds": 30,
                        "output_refs": ["output.json"],
                        "host_args": [
                            "--host",
                            "generic-cli",
                            "--iteration-context",
                            "fresh",
                            "--host-adapter-request-schema",
                            "loopx_turn_host_request_v1",
                            "--host-command-json",
                            json.dumps([sys.executable, str(host_script), str(marker)]),
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    brief_path = tmp_path / "brief.json"
    brief_path.write_text(
        json.dumps(
            {
                "schema_version": "collaboration_brief_v0",
                "purpose": "Verify portable delegation contract",
                "context": "Synthetic black-box fixture.",
                "constraints": ["No external actions"],
                "inputs": [],
                "acceptance": ["Portable CLI invariants"],
                "return_requirement": "Return verified status",
            }
        ),
        encoding="utf-8",
    )
    return config_path, brief_path, marker, workspace


def test_vt_lease_epoch_01_reclaim_fences_stale_epoch_and_blocks_completion(tmp_path: Path) -> None:
    """VT-LEASE-EPOCH-01: Reclaim advances lease epoch and fences stale renew/release/complete."""
    project_dir, home_dir, _, _, base_args = _bootstrap_goal(
        tmp_path, goal_id="vt-lease", agents=("worker-a", "worker-b")
    )
    rc_add, add_payload, add_proc = _run_json(
        *base_args,
        "todo",
        "add",
        "--goal-id",
        "vt-lease",
        "--role",
        "agent",
        "--text",
        "Epoch fencing verification item",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_add == 0, add_proc.stderr
    todo_id = add_payload["todo_id"]

    rc_acq1, acq1, proc1 = _run_json(
        *base_args,
        "task-lease",
        "acquire",
        "--goal-id",
        "vt-lease",
        "--todo-id",
        todo_id,
        "--owner",
        "worker-a",
        "--idempotency-key",
        "epoch-key-1",
        "--ttl-seconds",
        "600",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_acq1 == 0, proc1.stderr
    assert acq1["lease"]["lease_epoch"] == 1
    assert acq1["lease"]["version"] == 1

    # Release generation 1 and reclaim as worker-b -> epoch must strictly advance.
    rc_rel1, rel1, proc_rel1 = _run_json(
        *base_args,
        "task-lease",
        "release",
        "--goal-id",
        "vt-lease",
        "--todo-id",
        todo_id,
        "--owner",
        "worker-a",
        "--idempotency-key",
        "epoch-key-1",
        "--expected-version",
        "1",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_rel1 == 0, proc_rel1.stderr
    assert rel1["lease"]["status"] == "released"

    rc_acq2, acq2, proc2 = _run_json(
        *base_args,
        "task-lease",
        "acquire",
        "--goal-id",
        "vt-lease",
        "--todo-id",
        todo_id,
        "--owner",
        "worker-b",
        "--idempotency-key",
        "epoch-key-2",
        "--expected-version",
        "1",
        "--ttl-seconds",
        "600",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_acq2 == 0, proc2.stderr
    assert acq2["lease"]["lease_epoch"] > acq1["lease"]["lease_epoch"]
    assert acq2["lease"]["owner"] == "worker-b"
    gen2_version = str(acq2["lease"]["version"])

    # Stale execution (worker-a / epoch-key-1) cannot renew, release, or complete.
    rc_stale_renew, stale_renew, _ = _run_json(
        *base_args,
        "task-lease",
        "renew",
        "--goal-id",
        "vt-lease",
        "--todo-id",
        todo_id,
        "--owner",
        "worker-a",
        "--idempotency-key",
        "epoch-key-1",
        "--expected-version",
        gen2_version,
        "--ttl-seconds",
        "600",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_stale_renew != 0
    assert stale_renew["ok"] is False

    rc_stale_rel, stale_rel, _ = _run_json(
        *base_args,
        "task-lease",
        "release",
        "--goal-id",
        "vt-lease",
        "--todo-id",
        todo_id,
        "--owner",
        "worker-a",
        "--idempotency-key",
        "epoch-key-1",
        "--expected-version",
        gen2_version,
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_stale_rel != 0
    assert stale_rel["ok"] is False

    rc_stale_comp, stale_comp, _ = _run_json(
        *base_args,
        "todo",
        "complete",
        "--goal-id",
        "vt-lease",
        "--todo-id",
        todo_id,
        "--agent-id",
        "worker-a",
        "--task-lease-idempotency-key",
        "epoch-key-1",
        "--task-lease-expected-version",
        "1",
        "--evidence",
        "Stale execution attempt",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_stale_comp != 0
    assert stale_comp["ok"] is False

    # Generation 2 lease remains active and Todo remains open.
    rc_insp, insp, proc_insp = _run_json(
        *base_args,
        "task-lease",
        "inspect",
        "--goal-id",
        "vt-lease",
        "--todo-id",
        todo_id,
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_insp == 0, proc_insp.stderr
    assert insp["active"] is True
    assert insp["lease"]["owner"] == "worker-b"
    assert insp["lease"]["idempotency_key"] == "epoch-key-2"
    assert insp["lease"]["lease_epoch"] == acq2["lease"]["lease_epoch"]

    rc_list, listed, proc_list = _run_json(
        *base_args, "todo", "list", "--goal-id", "vt-lease", cwd=project_dir, home_dir=home_dir
    )
    assert rc_list == 0, proc_list.stderr
    row = next(item for item in listed["todos"] if item["todo_id"] == todo_id)
    assert row["done"] is False and row["status"] == "open"


def test_vt_handoff_01_prepare_inspect_adopt_replay_and_revision_fence(tmp_path: Path) -> None:
    """VT-HANDOFF-01: Explicit cross-agent handoff CAS revision fence, adopt, and idempotent replay."""
    project_dir, home_dir, _, _, base_args = _bootstrap_goal(
        tmp_path, goal_id="vt-handoff", agents=("worker-a", "worker-b")
    )
    todo_id, _ = _add_and_claim_todo(
        base_args,
        goal_id="vt-handoff",
        agent_id="worker-a",
        text="Cross-agent handoff verification item",
        lease_key="handoff-lease-1",
        cwd=project_dir,
        home_dir=home_dir,
    )

    rc_insp0, insp0, proc0 = _run_json(
        *base_args,
        "handoff",
        "inspect",
        "--goal-id",
        "vt-handoff",
        "--todo-id",
        todo_id,
        "--agent-id",
        "worker-a",
        "--session-id",
        "vt-session-a",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_insp0 == 0, proc0.stderr
    rev0 = str(insp0["provider_revision"])

    # Wrong revision must fail closed on prepare.
    rc_bad_rev, bad_rev, _ = _run_json(
        *base_args,
        "handoff",
        "prepare",
        "--goal-id",
        "vt-handoff",
        "--todo-id",
        todo_id,
        "--agent-id",
        "worker-a",
        "--session-id",
        "vt-session-a",
        "--operation-id",
        "handoff-prep-bad",
        "--expected-revision",
        "stale-revision-000",
        "--rationale",
        "Transfer work to specialist",
        "--source-ref",
        "evidence:handoff-prep",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_bad_rev != 0
    assert bad_rev["ok"] is False

    rc_prep, prep, proc_prep = _run_json(
        *base_args,
        "handoff",
        "prepare",
        "--goal-id",
        "vt-handoff",
        "--todo-id",
        todo_id,
        "--agent-id",
        "worker-a",
        "--session-id",
        "vt-session-a",
        "--operation-id",
        "handoff-prep-1",
        "--expected-revision",
        rev0,
        "--rationale",
        "Transfer work to worker-b",
        "--source-ref",
        "evidence:handoff-prep",
        "--task-lease-idempotency-key",
        "handoff-lease-1",
        "--task-lease-expected-version",
        "1",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_prep == 0, proc_prep.stderr
    assert prep["ok"] is True

    # Inspect reflects the prepared handoff with a new revision.
    rc_insp1, insp1, proc1 = _run_json(
        *base_args,
        "handoff",
        "inspect",
        "--goal-id",
        "vt-handoff",
        "--todo-id",
        todo_id,
        "--agent-id",
        "worker-b",
        "--session-id",
        "vt-session-b",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_insp1 == 0, proc1.stderr
    rev1 = str(insp1["provider_revision"])
    assert rev1 != rev0

    # Cross-owner adopt BEFORE task-lease transfer must fail closed under hard_lease.
    rc_pre_adopt, pre_adopt, _ = _run_json(
        *base_args,
        "handoff",
        "adopt",
        "--goal-id",
        "vt-handoff",
        "--todo-id",
        todo_id,
        "--agent-id",
        "worker-b",
        "--session-id",
        "vt-session-b",
        "--target-agent-id",
        "worker-b",
        "--operation-id",
        "handoff-adopt-before-transfer",
        "--expected-revision",
        rev1,
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_pre_adopt != 0
    assert pre_adopt["ok"] is False
    assert pre_adopt["reason_code"] == "continuation_transfer_required"

    # Transfer hard lease + Todo claim atomically from worker-a to worker-b.
    rc_xfer, xfer, proc_xfer = _run_json(
        *base_args,
        "task-lease",
        "transfer",
        "--goal-id",
        "vt-handoff",
        "--todo-id",
        todo_id,
        "--owner",
        "worker-a",
        "--idempotency-key",
        "handoff-lease-1",
        "--new-owner",
        "worker-b",
        "--new-idempotency-key",
        "handoff-lease-2",
        "--expected-version",
        "1",
        "--transfer-claim",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_xfer == 0, proc_xfer.stderr
    assert xfer["ok"] is True
    assert xfer["lease"]["owner"] == "worker-b"
    xfer_ver = str(xfer["lease"]["version"])

    rc_insp2, insp2, proc2 = _run_json(
        *base_args,
        "handoff",
        "inspect",
        "--goal-id",
        "vt-handoff",
        "--todo-id",
        todo_id,
        "--agent-id",
        "worker-b",
        "--session-id",
        "vt-session-b",
        "--task-lease-idempotency-key",
        "handoff-lease-2",
        "--task-lease-expected-version",
        xfer_ver,
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_insp2 == 0, proc2.stderr
    assert insp2["can_adopt"] is True
    rev2 = str(insp2["provider_revision"])

    rc_adopt, adopt, proc_adopt = _run_json(
        *base_args,
        "handoff",
        "adopt",
        "--goal-id",
        "vt-handoff",
        "--todo-id",
        todo_id,
        "--agent-id",
        "worker-b",
        "--session-id",
        "vt-session-b",
        "--target-agent-id",
        "worker-b",
        "--operation-id",
        "handoff-adopt-1",
        "--expected-revision",
        rev2,
        "--task-lease-idempotency-key",
        "handoff-lease-2",
        "--task-lease-expected-version",
        xfer_ver,
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_adopt == 0, proc_adopt.stderr
    assert adopt["ok"] is True

    # Replay under identical operation-id must succeed idempotently without mutating ownership.
    rc_replay, replay, proc_replay = _run_json(
        *base_args,
        "handoff",
        "adopt",
        "--goal-id",
        "vt-handoff",
        "--todo-id",
        todo_id,
        "--agent-id",
        "worker-b",
        "--session-id",
        "vt-session-b",
        "--target-agent-id",
        "worker-b",
        "--operation-id",
        "handoff-adopt-1",
        "--expected-revision",
        rev2,
        "--task-lease-idempotency-key",
        "handoff-lease-2",
        "--task-lease-expected-version",
        xfer_ver,
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_replay == 0, proc_replay.stderr
    assert replay["ok"] is True

    rc_list, listed, proc_list = _run_json(
        *base_args, "todo", "list", "--goal-id", "vt-handoff", cwd=project_dir, home_dir=home_dir
    )
    assert rc_list == 0, proc_list.stderr
    row = next(item for item in listed["todos"] if item["todo_id"] == todo_id)
    assert row["claimed_by"] == "worker-b"
    assert row["status"] == "open"


def test_vt_delegation_gate_01_execute_gate_grant_fence_and_stopped_goal(tmp_path: Path) -> None:
    """VT-DELEGATION-GATE-01: Execute gate, grant isolation, invalid brief, and stopped-Goal fence."""
    project_dir, home_dir, _, _, base_args = _bootstrap_goal(
        tmp_path, goal_id="vt-del-gate", agents=("lead", "analyst", "reviewer")
    )
    todo_id, _ = _add_and_claim_todo(
        base_args,
        goal_id="vt-del-gate",
        agent_id="analyst",
        text="Delegation boundary target",
        cwd=project_dir,
        home_dir=home_dir,
    )
    config_path, brief_path, marker, _ = _write_delegation_fixture(
        tmp_path, todo_id=todo_id, hold_until_stopped=False
    )

    def del_json(action: str, *extra: str, actor: str = "lead") -> tuple[int, dict[str, Any]]:
        rc, payload, _ = _run_json(
            *base_args,
            "delegation",
            action,
            "--goal-id",
            "vt-del-gate",
            "--agent-id",
            actor,
            "--execution-config",
            str(config_path),
            *extra,
            cwd=project_dir,
            home_dir=home_dir,
        )
        return rc, payload

    rc_list, listing = del_json("list")
    assert rc_list == 0
    assert listing["bindings"] == [{"id": "analysis", "agent_id": "analyst", "todo_id": todo_id}]

    rc_ops, ops = del_json("operations")
    assert rc_ops == 0
    assert ops["items"] == [] and ops["page_readback_complete"] is True

    # Missing --execute must fail closed without creating any operation or starting host.
    rc_no_exec, no_exec = del_json(
        "start", "--binding-id", "analysis", "--operation-id", "op-gate", "--brief-file", str(brief_path)
    )
    assert rc_no_exec != 0 and no_exec.get("ok") is not True

    # Malformed brief JSON must fail closed.
    bad_brief = tmp_path / "bad-brief.json"
    bad_brief.write_text("{not-json", encoding="utf-8")
    rc_bad_brief, _ = del_json(
        "start",
        "--binding-id",
        "analysis",
        "--operation-id",
        "op-bad-brief",
        "--brief-file",
        str(bad_brief),
        "--execute",
    )
    assert rc_bad_brief != 0

    # Ungranted requester must fail closed.
    rc_denied, denied = del_json(
        "start",
        "--binding-id",
        "analysis",
        "--operation-id",
        "op-ungranted",
        "--brief-file",
        str(brief_path),
        "--execute",
        actor="reviewer",
    )
    assert rc_denied != 0 and denied.get("ok") is not True

    # Unknown operation stop/read must fail closed.
    rc_unk_stop, _ = del_json("stop", "--operation-id", "never-started", "--execute")
    assert rc_unk_stop != 0

    # Stop the Goal via public goal-lifecycle CLI; granted lead must now be blocked before launch.
    rc_stop_goal, stop_goal, proc_sg = _run_json(
        *base_args,
        "goal-lifecycle",
        "--goal-id",
        "vt-del-gate",
        "--operation",
        "stop",
        "--actor-kind",
        "owner",
        "--reason",
        "Verify stopped goal delegation fence",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_stop_goal == 0, proc_sg.stderr
    assert stop_goal["ok"] is True

    rc_stopped_start, stopped_start = del_json(
        "start",
        "--binding-id",
        "analysis",
        "--operation-id",
        "op-stopped-goal",
        "--brief-file",
        str(brief_path),
        "--execute",
    )
    assert rc_stopped_start != 0 and stopped_start.get("ok") is not True
    assert not marker.exists()
    rc_ops_after, ops_after = del_json("operations")
    assert rc_ops_after == 0 and ops_after["items"] == []


def test_vt_delegation_lifecycle_01_idempotent_start_conflict_stop_and_resume_fence(
    tmp_path: Path,
) -> None:
    """VT-DELEGATION-LIFECYCLE-01: Detached start, idempotent replay, conflict fence, settled stop."""
    project_dir, home_dir, _, _, base_args = _bootstrap_goal(
        tmp_path, goal_id="vt-del-life", agents=("lead", "analyst")
    )
    rc_add, add_payload, add_proc = _run_json(
        *base_args,
        "todo",
        "add",
        "--goal-id",
        "vt-del-life",
        "--role",
        "agent",
        "--claimed-by",
        "analyst",
        "--text",
        "Delegation stop lifecycle target",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_add == 0, add_proc.stderr
    todo_id = add_payload["todo_id"]
    config_path, brief_path, marker, _ = _write_delegation_fixture(
        tmp_path, todo_id=todo_id, hold_until_stopped=True
    )

    def del_json(action: str, *extra: str, actor: str = "lead") -> tuple[int, dict[str, Any]]:
        rc, payload, _ = _run_json(
            *base_args,
            "delegation",
            action,
            "--goal-id",
            "vt-del-life",
            "--agent-id",
            actor,
            "--execution-config",
            str(config_path),
            *extra,
            cwd=project_dir,
            home_dir=home_dir,
        )
        return rc, payload

    # Pin a valid Goal acceptance check via public CLI so detached Host launch is authorized.
    check_script = project_dir / "check.py"
    check_script.write_text("import sys\nsys.exit(0)\n", encoding="utf-8")
    rc_ga_insp, ga_insp, proc_ga_insp = _run_json(
        *base_args, "goal-acceptance", "inspect", "--goal-id", "vt-del-life", cwd=project_dir, home_dir=home_dir
    )
    assert rc_ga_insp == 0, proc_ga_insp.stderr
    acc_doc = tmp_path / "acceptance.json"
    acc_doc.write_text(
        json.dumps(
            {
                "scope": {"kind": "selected_work", "todo_ids": [todo_id]},
                "objective": "Verify portable delegation lifecycle",
                "non_goals": [],
                "criteria": [
                    {
                        "id": "portable-check",
                        "description": "Portable check",
                        "validation_argv": [sys.executable, str(check_script)],
                    }
                ],
                "bindings": [{"todo_id": todo_id, "criterion_ids": ["portable-check"]}],
            }
        ),
        encoding="utf-8",
    )
    rc_ga_cfg, ga_cfg, proc_ga_cfg = _run_json(
        *base_args,
        "goal-acceptance",
        "configure",
        "--goal-id",
        "vt-del-life",
        "--document",
        str(acc_doc),
        "--operation-id",
        "vt-pin-acc",
        "--expected-provider-revision",
        str(ga_insp["provider_revision"]),
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_ga_cfg == 0, proc_ga_cfg.stderr
    assert ga_cfg["ok"] is True

    rc_start, started = del_json(
        "start",
        "--binding-id",
        "analysis",
        "--operation-id",
        "vt-op-1",
        "--brief-file",
        str(brief_path),
        "--execute",
    )
    assert rc_start == 0, started
    request_id = started["request_id"]
    settled_ok = False
    try:
        deadline = time.monotonic() + 20
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert marker.exists(), "detached fixture host never started"

        # Identical brief under same operation-id replays without creating a second request.
        rc_replay, replayed = del_json(
            "start",
            "--binding-id",
            "analysis",
            "--operation-id",
            "vt-op-1",
            "--brief-file",
            str(brief_path),
            "--execute",
        )
        assert rc_replay == 0, replayed
        assert replayed["request_id"] == request_id

        # Mutated brief under same operation-id must fail closed (identity conflict).
        changed_brief = tmp_path / "changed-brief.json"
        payload = json.loads(brief_path.read_text(encoding="utf-8"))
        payload["purpose"] = "Mutated purpose must not reuse operation identity"
        changed_brief.write_text(json.dumps(payload), encoding="utf-8")
        rc_conflict, conflict = del_json(
            "start",
            "--binding-id",
            "analysis",
            "--operation-id",
            "vt-op-1",
            "--brief-file",
            str(changed_brief),
            "--execute",
        )
        assert rc_conflict != 0 and conflict.get("ok") is not True

        # Stop without --execute fails closed.
        rc_stop_preview, _ = del_json("stop", "--operation-id", "vt-op-1")
        assert rc_stop_preview != 0

        # Stop with --execute settles cleanly, releases execution lease, and is idempotent on replay.
        rc_stop, stopped = del_json("stop", "--operation-id", "vt-op-1", "--execute")
        assert rc_stop == 0, stopped
        assert stopped["phase"] == "settled"
        assert stopped["status"] == "stopped"
        assert stopped["stop"]["settled"]["lease"] == "released"
        settled_ok = True

        rc_lease_insp, lease_insp, proc_li = _run_json(
            *base_args,
            "task-lease",
            "inspect",
            "--goal-id",
            "vt-del-life",
            "--todo-id",
            todo_id,
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_lease_insp == 0, proc_li.stderr
        assert lease_insp["active"] is False
        assert lease_insp["lease"]["status"] == "released"

        rc_stop2, stopped2 = del_json("stop", "--operation-id", "vt-op-1", "--execute")
        assert rc_stop2 == 0 and stopped2 == stopped

        # Stopped operation is terminal: resume must fail closed.
        rc_resume, resumed = del_json("resume", "--operation-id", "vt-op-1", "--execute")
        assert rc_resume != 0 and resumed.get("ok") is not True

        rc_read, observed = del_json("read", "--operation-id", "vt-op-1")
        assert rc_read == 0
        assert observed["status"] == "stopped"
        assert observed["stop"]["phase"] == "settled"
    finally:
        # Ensure detached host is cleaned up even if an earlier assertion fails.
        if not settled_ok:
            del_json("stop", "--operation-id", "vt-op-1", "--execute")


def test_vt_replan_01_cadence_trigger_fencing_and_settled_review_writeback(tmp_path: Path) -> None:
    """VT-REPLAN-01: Effective-turn cadence -> periodic_review_due -> context/evidence fence -> settle."""
    project_dir, home_dir, _, _, base_args = _bootstrap_goal(
        tmp_path, goal_id="vt-replan", agents=("worker-a",)
    )
    todo_id, _ = _add_and_claim_todo(
        base_args,
        goal_id="vt-replan",
        agent_id="worker-a",
        text="Periodic replan contract item",
        lease_key="replan-lease-1",
        cwd=project_dir,
        home_dir=home_dir,
    )

    rc_cfg, cfg_payload, cfg_proc = _run_json(
        *base_args,
        "configure-goal",
        "--goal-id",
        "vt-replan",
        "--execution-replan-after-turns",
        "1",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_cfg == 0, cfg_proc.stderr
    assert cfg_payload["ok"] is True

    # Turn 1: should-run -> refresh-state -> spend-slot (settles 1 effective turn).
    t1 = "vt-replan-t1"
    rc_g1, g1, proc_g1 = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "off",
        "--goal-id",
        "vt-replan",
        "--agent-id",
        "worker-a",
        "--todo-id",
        todo_id,
        "--turn-instance-id",
        t1,
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_g1 == 0, proc_g1.stderr
    assert g1["should_run"] is True

    lease_flags = (
        "--task-lease-idempotency-key",
        "replan-lease-1",
        "--task-lease-expected-version",
        "1",
    )
    rc_r1, r1, proc_r1 = _run_json(
        *base_args,
        "refresh-state",
        "--goal-id",
        "vt-replan",
        "--agent-id",
        "worker-a",
        "--todo-id",
        todo_id,
        "--turn-instance-id",
        t1,
        *lease_flags,
        "--classification",
        "validated_progress",
        "--delivery-batch-scale",
        "implementation",
        "--delivery-outcome",
        "outcome_progress",
        "--delivery-boundary",
        "in_flight_continuation",
        "--no-global-sync",
        "--suppress-external-sinks",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_r1 == 0, (r1, proc_r1.stderr)
    assert r1["appended"] is True

    # Before quota spend settles Turn 1, cadence must NOT yet be due.
    rc_pre, pre_guard, proc_pre = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "off",
        "--goal-id",
        "vt-replan",
        "--agent-id",
        "worker-a",
        "--todo-id",
        todo_id,
        "--turn-instance-id",
        "vt-replan-pre",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_pre == 0, proc_pre.stderr
    pre_ob = pre_guard.get("autonomous_replan_obligation") or {}
    pre_kinds = {t.get("kind") for t in pre_ob.get("triggers", [])}
    assert "periodic_review_due" not in pre_kinds

    # Settle Turn 1 via quota spend-slot.
    rc_s1, s1, proc_s1 = _run_json(
        *base_args,
        "quota",
        "spend-slot",
        "--goal-id",
        "vt-replan",
        "--agent-id",
        "worker-a",
        "--todo-id",
        todo_id,
        "--turn-instance-id",
        t1,
        "--slots",
        "1",
        "--source",
        "heartbeat",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_s1 == 0, proc_s1.stderr
    assert s1["settlement_progress"]["state"] == "settled"

    # Turn 2: periodic_review_due must now fire with stride_control required.
    t2 = "vt-replan-t2"
    rc_g2, g2, proc_g2 = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "off",
        "--goal-id",
        "vt-replan",
        "--agent-id",
        "worker-a",
        "--todo-id",
        todo_id,
        "--turn-instance-id",
        t2,
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_g2 == 0, proc_g2.stderr
    obligation = g2["autonomous_replan_obligation"]
    assert "periodic_review_due" in {t["kind"] for t in obligation["triggers"]}
    stride_ctrl = g2["replan_action_packet"]["stride_control"]
    assert stride_ctrl["required_on_periodic_review"] is True
    ref_context_id = stride_ctrl["reference_context_id"]
    obligation_id = obligation["obligation_id"]

    # Negative 1: writeback without stride_decision fails closed.
    rc_nostride, nostride, _ = _run_json(
        *base_args,
        "refresh-state",
        "--goal-id",
        "vt-replan",
        "--agent-id",
        "worker-a",
        "--todo-id",
        todo_id,
        "--turn-instance-id",
        t2,
        *lease_flags,
        "--classification",
        "bounded_replan_progress",
        "--delivery-batch-scale",
        "implementation",
        "--delivery-outcome",
        "outcome_progress",
        "--no-global-sync",
        "--suppress-external-sinks",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_nostride != 0 and nostride.get("appended") is not True

    stride_decision = json.loads(json.dumps(stride_ctrl["minimal_example"]))
    stride_decision["reference_context_id"] = "replan-context-" + "b" * 24
    stride_decision["reference_obligation_id"] = obligation_id

    vision_packet: dict[str, Any] = {
        "schema_version": "goal_vision_replan_contract_v0",
        "state": "vision_patch_proposed",
        "vision_patch": {"acceptance_summary": "Continue validated route."},
        "path_delta": {
            "schema_version": "goal_path_delta_v0",
            "outcome": "replan",
            "prior_assumption": "Current method remains viable.",
            "observed_reality": "Observed progress supports continuing.",
            "retained": ["Current route"],
            "evidence_refs": ["evidence:vt-replan-t1"],
        },
        "stride_decision": stride_decision,
    }
    vision_path = tmp_path / "replan-vision.json"
    vision_path.write_text(json.dumps(vision_packet), encoding="utf-8")

    # Negative 2: mismatched reference_context_id fails closed with basis_mismatch.
    rc_foreign, foreign, _ = _run_json(
        *base_args,
        "refresh-state",
        "--goal-id",
        "vt-replan",
        "--agent-id",
        "worker-a",
        "--todo-id",
        todo_id,
        "--turn-instance-id",
        t2,
        *lease_flags,
        "--agent-vision-json",
        str(vision_path),
        "--classification",
        "bounded_replan_progress",
        "--delivery-batch-scale",
        "implementation",
        "--delivery-outcome",
        "outcome_progress",
        "--no-global-sync",
        "--suppress-external-sinks",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_foreign != 0 and foreign.get("appended") is not True
    assert foreign["replan_transition"]["reason_code"] == "stride_review_basis_mismatch"

    # Negative 3: empty evidence_refs fails closed even with exact reference_context_id.
    stride_decision["reference_context_id"] = ref_context_id
    vision_packet["path_delta"]["evidence_refs"] = []
    vision_path.write_text(json.dumps(vision_packet), encoding="utf-8")
    rc_noev, noev, _ = _run_json(
        *base_args,
        "refresh-state",
        "--goal-id",
        "vt-replan",
        "--agent-id",
        "worker-a",
        "--todo-id",
        todo_id,
        "--turn-instance-id",
        t2,
        *lease_flags,
        "--agent-vision-json",
        str(vision_path),
        "--classification",
        "bounded_replan_progress",
        "--delivery-batch-scale",
        "implementation",
        "--delivery-outcome",
        "outcome_progress",
        "--no-global-sync",
        "--suppress-external-sinks",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_noev != 0 and noev.get("appended") is not True

    # Positive: exact context id + non-empty evidence_refs settles cleanly.
    vision_packet["path_delta"]["evidence_refs"] = ["evidence:vt-replan-t1"]
    vision_path.write_text(json.dumps(vision_packet), encoding="utf-8")
    rc_acc, acc, proc_acc = _run_json(
        *base_args,
        "refresh-state",
        "--goal-id",
        "vt-replan",
        "--agent-id",
        "worker-a",
        "--todo-id",
        todo_id,
        "--turn-instance-id",
        t2,
        *lease_flags,
        "--agent-vision-json",
        str(vision_path),
        "--classification",
        "bounded_replan_progress",
        "--delivery-batch-scale",
        "implementation",
        "--delivery-outcome",
        "outcome_progress",
        "--no-global-sync",
        "--suppress-external-sinks",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_acc == 0, (acc, proc_acc.stderr)
    assert acc["autonomous_replan_ack"]["semantic_delta"]["accepted"] is True

    # Idempotent spend-slot settlement (calling twice must succeed cleanly).
    for _ in range(2):
        rc_s2, s2, proc_s2 = _run_json(
            *base_args,
            "quota",
            "spend-slot",
            "--goal-id",
            "vt-replan",
            "--agent-id",
            "worker-a",
            "--todo-id",
            todo_id,
            "--turn-instance-id",
            t2,
            "--slots",
            "1",
            "--source",
            "heartbeat",
            "--execute",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_s2 == 0, (s2, proc_s2.stderr)
        assert s2["ok"] is True
        assert s2["settlement_result"]["ok"] is True

    # Clearing cadence override succeeds and following turn runs normally.
    rc_clr, clr, proc_clr = _run_json(
        *base_args,
        "configure-goal",
        "--goal-id",
        "vt-replan",
        "--clear-execution-replan-after-turns",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_clr == 0, proc_clr.stderr
    assert clr["ok"] is True

    rc_g3, g3, proc_g3 = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "off",
        "--goal-id",
        "vt-replan",
        "--agent-id",
        "worker-a",
        "--todo-id",
        todo_id,
        "--turn-instance-id",
        "vt-replan-t3",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_g3 == 0, proc_g3.stderr
    assert g3["decision"] == "run"
    assert g3["selected_todo"]["status"] == "open"
