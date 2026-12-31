"""Next-generation rewrite-portable black-box VerifyTree suite for Quota Settlement CLI (Wave 10).

Exercises external caller-visible Quota Admission & Settlement CLI contracts ONLY
via subprocess invocations of `LOOPX_VERIFY_BIN` (defaulting to
`[sys.executable, "-m", "loopx.entrypoint"]`), inspecting public JSON stdout
envelopes, exit codes, and durable filesystem effects.

Covers the eight core quota-settlement invariants:
- VT-QUOTA-SETTLE-01: Full Turn admission (`quota should-run`) ->
  `refresh-state --settle-turn --settlement-receipt` -> single-debit settlement
  and idempotent replay (zero duplicate debit on retry).
- VT-QUOTA-SETTLE-02: Separate `refresh-state` + `quota spend-slot` recovery
  (`settlement_owed`), dry-run index-digest preview, and lost-response replay
  preserving exact `turn_instance_id` & `settlement_identity`.
- VT-QUOTA-SETTLE-03: Hard task-lease fencing (`--task-lease-idempotency-key` +
  `--task-lease-expected-version`), stale-lease / cross-peer rejection, and
  workspace-guard causality enforcement in independent git worktrees.
- VT-QUOTA-SETTLE-04: Replan obligation settlement (`--replan-obligation-id`,
  `--autonomous-replan-recorded`, `stride_decision_v2`), `vision_budget`
  fail-closed rejection, and `next_action_basis` conflict fail-closed checks.
- VT-QUOTA-SETTLE-05: Exact cadence / accounting transitions
  (`scheduler-ack-current`, `void-slot`), blocked/deferred no-spend pause
  settlement, and File vs SQLite authority parity.
- VT-QUOTA-SETTLE-06: Execution-loss closeout (`refresh-state --execution-loss-closeout`)
  after peer lease takeover commits no-spend settlement (`settled`, `no_spend=True`)
  and unblocks clean next-Turn admission without duplicate debit.
- VT-QUOTA-SETTLE-07: Root admission ignores retired approvals. Wrong-workspace closeout
  preserves recovery and settles once under hostile `PATH` shadowing on File & SQLite.
- VT-QUOTA-SETTLE-08: Child admission and replay preserve delegated scope without
  applying or rewriting custom legacy approvals.
- VT-QUOTA-SETTLE-09: Concurrent writeback settlement and Goal mutation preserve
  single-debit settlement and clean replay without corruption, while a stopped
  Goal rejects pending settlement fail-closed across File and SQLite.

Zero internal `loopx.*` imports, zero monkeypatches, and zero internal helper
assertions so the exact suite can run unchanged against a next-gen rewrite
(TypeScript, Rust, or Go).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time
from typing import Any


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
    # A checkout above the fixture must not turn a plain project into a Git workspace.
    env["GIT_CEILING_DIRECTORIES"] = str(home_dir.parent.resolve())
    env["LOOPX_USAGE_PING"] = "0"
    for key in (
        "LOOPX_REGISTRY",
        "LOOPX_RUNTIME_ROOT",
        "CODEX_HOME",
        "CODEX_THREAD_ID",
        "CODEX_ROLLOUT_TRACE_ROOT",
        "ANTIGRAVITY_CONVERSATION_ID",
        "TRAECLI_THREAD_ID",
    ):
        env.pop(key, None)
    if extra:
        env.update(extra)
    return env


def _run_cli(
    *args: str,
    cwd: Path,
    home_dir: Path,
    extra_env: dict[str, str] | None = None,
    timeout: int = 45,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*_cli_executable(), *args],
        cwd=cwd,
        env=_isolated_env(home_dir, extra=extra_env),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
    )


def _run_json(
    *args: str,
    cwd: Path,
    home_dir: Path,
    extra_env: dict[str, str] | None = None,
    timeout: int = 45,
) -> tuple[int, dict[str, Any], subprocess.CompletedProcess[str]]:
    proc = _run_cli(
        "--format",
        "json",
        *args,
        cwd=cwd,
        home_dir=home_dir,
        extra_env=extra_env,
        timeout=timeout,
    )
    raw = proc.stdout.strip()
    assert raw, f"expected JSON stdout (rc={proc.returncode}), stderr={proc.stderr!r}"
    payload = json.loads(raw)
    assert isinstance(payload, dict)
    return proc.returncode, payload, proc


def _read_run_index(runtime_root: Path, goal_id: str) -> list[dict[str, Any]]:
    index_path = runtime_root / "goals" / goal_id / "runs" / "index.jsonl"
    if not index_path.is_file():
        return []
    return [
        json.loads(line)
        for line in index_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _spend_run_rows(runtime_root: Path, goal_id: str) -> list[dict[str, Any]]:
    return [
        row
        for row in _read_run_index(runtime_root, goal_id)
        if row.get("classification") == "quota_slot_spent"
    ]


def _bootstrap_goal(
    root: Path,
    *,
    goal_id: str,
    agents: tuple[str, ...] = ("vt-agent",),
    provider: str = "sqlite",
    quota_compute: str = "1",
    init_git: bool = False,
    write_scopes: tuple[str, ...] = (),
    parent: str | None = None,
) -> tuple[Path, Path, Path, Path, tuple[str, ...]]:
    home_dir = root / "home"
    home_dir.mkdir(parents=True, exist_ok=True)
    project_dir = root / "project"
    project_dir.mkdir(parents=True, exist_ok=True)
    runtime_root = home_dir / ".loopx"
    registry_path = project_dir / ".loopx" / "registry.json"

    if init_git:
        subprocess.run(["git", "init", "--quiet"], cwd=project_dir, check=True)
        subprocess.run(
            [
                "git",
                "remote",
                "add",
                "origin",
                "https://github.com/example/verifytree-workspace-fixture.git",
            ],
            cwd=project_dir,
            check=True,
        )
        (project_dir / ".gitignore").write_text(".loopx/\n.codex/\n.local/\n", encoding="utf-8")
        (project_dir / "README.md").write_text("VerifyTree workspace fixture.\n", encoding="utf-8")
        subprocess.run(["git", "add", ".gitignore", "README.md"], cwd=project_dir, check=True)
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=LoopX VerifyTree",
                "-c",
                "user.email=verifytree@example.invalid",
                "commit",
                "--quiet",
                "-m",
                "Initial fixture commit",
            ],
            cwd=project_dir,
            check=True,
        )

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

    boot_args: list[str] = [
        "--runtime-root",
        str(runtime_root),
        "bootstrap",
        "--project",
        str(project_dir),
        "--goal-id",
        goal_id,
        "--objective",
        "VerifyTree quota settlement portable contract",
        "--no-global-sync",
    ]
    if parent is not None:
        boot_args.extend(["--role", "subagent", "--parent-goal-id", parent])
    for scope in write_scopes:
        boot_args.extend(["--write-scope", scope])
    rc_boot, boot, proc_boot = _run_json(
        *boot_args,
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_boot == 0, (boot, proc_boot.stderr)
    assert boot["storage_selection"]["provider"] == provider, boot

    base_args = ("--registry", str(registry_path), "--runtime-root", str(runtime_root))
    cfg_args: list[str] = [
        *base_args,
        "configure-goal",
        "--goal-id",
        goal_id,
        "--quota-compute",
        quota_compute,
        "--agent-model",
        "peer_v1",
    ]
    for agent_id in agents:
        cfg_args.extend(["--registered-agent", agent_id])
    cfg_args.append("--execute")
    rc_cfg, cfg, proc_cfg = _run_json(*cfg_args, cwd=project_dir, home_dir=home_dir)
    assert rc_cfg == 0 and cfg["ok"] is True, (cfg, proc_cfg.stderr)
    return project_dir, home_dir, registry_path, runtime_root, base_args


def _add_and_claim_todo(
    base_args: tuple[str, ...],
    *,
    goal_id: str,
    agent_id: str,
    text: str,
    lease_key: str,
    cwd: Path,
    home_dir: Path,
    action_kind: str = "validate",
    required_capability: str | None = "filesystem_read",
    required_write_scopes: tuple[str, ...] = (),
    use_claim_operation_id: bool = False,
) -> tuple[str, dict[str, Any], str]:
    add_args = [
        *base_args,
        "todo",
        "add",
        "--goal-id",
        goal_id,
        "--role",
        "agent",
        "--text",
        text,
        "--priority",
        "P1",
        "--action-kind",
        action_kind,
        "--execute",
    ]
    if required_capability:
        add_args.extend(["--required-capability", required_capability])
    for scope in required_write_scopes:
        add_args.extend(["--required-write-scope", scope])
    rc_add, added, p_add = _run_json(*add_args, cwd=cwd, home_dir=home_dir)
    assert rc_add == 0 and added["ok"] is True, (added, p_add.stderr)
    todo_id = str(added["todo_id"])

    claim_flag = "--claim-operation-id" if use_claim_operation_id else "--task-lease-idempotency-key"
    rc_claim, claimed, p_claim = _run_json(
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
        claim_flag,
        lease_key,
        cwd=cwd,
        home_dir=home_dir,
    )
    assert rc_claim == 0 and claimed["ok"] is True, (claimed, p_claim.stderr)
    lease = claimed.get("lease") or {}
    return todo_id, lease, str(claimed.get("claim_operation_id") or lease_key)


def _extract_cli_args(
    command: str,
    *,
    registry_path: Path,
    runtime_root: Path,
) -> list[str]:
    words = shlex.split(command)
    args = words[1:]
    if "--registry" not in args:
        args = ["--registry", str(registry_path), *args]
    if "--runtime-root" not in args:
        args = ["--runtime-root", str(runtime_root), *args]
    if "--format" not in args:
        args = ["--format", "json", *args]
    return args


def _write_codex_automation_manifest(
    codex_home: Path,
    *,
    goal_id: str,
    agent_id: str,
    rrule: str,
    thread_id: str = "vt-scheduler-fixture",
) -> None:
    auto_dir = codex_home / "automations" / "vt-scheduler-fixture"
    auto_dir.mkdir(parents=True, exist_ok=True)
    fields = {
        "id": "vt-scheduler-fixture",
        "kind": "heartbeat",
        "status": "ACTIVE",
        "prompt": f"Advance `{goal_id}` from active state. Agent: `{agent_id}`.",
        "rrule": rrule,
        "target_thread_id": thread_id,
    }
    (auto_dir / "automation.toml").write_text(
        "\n".join(f"{key} = {json.dumps(value)}" for key, value in fields.items()) + "\n",
        encoding="utf-8",
    )


def test_vt_quota_settle_01_full_turn_admission_single_debit_and_idempotent_replay(
    tmp_path: Path,
) -> None:
    """VT-QUOTA-SETTLE-01: Admission -> refresh-state --settle-turn --settlement-receipt -> idempotent replay."""
    goal_id = "vt-qs-01"
    agent_id = "vt-agent"
    turn_id = "vt-qs-01-turn-1"
    project_dir, home_dir, _registry, runtime_root, base_args = _bootstrap_goal(
        tmp_path, goal_id=goal_id, agents=(agent_id,)
    )
    todo_id, lease, _claim_op = _add_and_claim_todo(
        base_args,
        goal_id=goal_id,
        agent_id=agent_id,
        text="Validate full turn admission and single-debit settlement.",
        lease_key="vt-qs-01-lease",
        cwd=project_dir,
        home_dir=home_dir,
    )
    binding = (
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--todo-id",
        todo_id,
        "--turn-instance-id",
        turn_id,
    )

    # 1. Admit Turn 1 and verify idempotent guard replay without debiting quota.
    rc_g1, guard1, p_g1 = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "off",
        *binding,
        "--available-capability",
        "filesystem_read",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_g1 == 0 and guard1["ok"] is True, (guard1, p_g1.stderr)
    assert guard1["normal_delivery_allowed"] is True, guard1
    identity = guard1["heartbeat_receipt"]["settlement_identity"]
    assert identity["turn_instance_id"] == turn_id
    assert identity["todo_id"] == todo_id
    assert len(_spend_run_rows(runtime_root, goal_id)) == 0

    rc_g2, guard2, p_g2 = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "off",
        *binding,
        "--available-capability",
        "filesystem_read",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_g2 == 0 and guard2["ok"] is True, (guard2, p_g2.stderr)
    assert guard2["heartbeat_receipt"]["status"] == "replayed"
    assert guard2["heartbeat_receipt"]["settlement_identity"] == identity
    assert len(_spend_run_rows(runtime_root, goal_id)) == 0

    # 2. Single-command Turn settlement via --settle-turn --settlement-receipt commits one debit.
    settle_args = (
        *base_args,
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
        str(lease["idempotency_key"]),
        "--task-lease-expected-version",
        str(lease["version"]),
        "--no-global-sync",
        "--suppress-external-sinks",
        "--settle-turn",
        "--settlement-receipt",
    )
    rc_s1, settled, p_s1 = _run_json(*settle_args, cwd=project_dir, home_dir=home_dir)
    assert rc_s1 == 0 and settled["ok"] is True, (settled, p_s1.stderr)
    assert settled["settlement_progress"]["state"] == "settled", settled
    assert settled["settlement_result"]["ok"] is True
    assert settled["settlement_identity"] == identity
    assert len(_spend_run_rows(runtime_root, goal_id)) == 1

    # 3. Exact retry replays idempotently with zero duplicate debit.
    rc_s2, replayed, p_s2 = _run_json(*settle_args, cwd=project_dir, home_dir=home_dir)
    assert rc_s2 == 0 and replayed["ok"] is True, (replayed, p_s2.stderr)
    assert replayed["idempotent_replay"] is True
    assert replayed["settlement_progress"]["state"] == "settled"
    assert replayed["settlement_identity"] == identity
    assert len(_spend_run_rows(runtime_root, goal_id)) == 1

    # 4. Re-reading the settled Turn reports replayed receipt with no owed spend.
    rc_after, after, p_after = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "off",
        *binding,
        "--available-capability",
        "filesystem_read",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_after == 0 and after["ok"] is True, (after, p_after.stderr)
    assert after["heartbeat_receipt"]["status"] == "replayed"
    assert "settlement_owed" not in after
    assert len(_spend_run_rows(runtime_root, goal_id)) == 1


def test_vt_quota_settle_02_separate_refresh_spend_recovery_and_lost_response_replay(
    tmp_path: Path,
) -> None:
    """VT-QUOTA-SETTLE-02: Separate refresh-state + quota spend-slot recovery and lost-response replay."""
    goal_id = "vt-qs-02"
    agent_id = "vt-agent"
    turn_id = "vt-qs-02-turn-1"
    project_dir, home_dir, registry_path, runtime_root, base_args = _bootstrap_goal(
        tmp_path, goal_id=goal_id, agents=(agent_id,), quota_compute="2"
    )
    todo_id, lease, _claim_op = _add_and_claim_todo(
        base_args,
        goal_id=goal_id,
        agent_id=agent_id,
        text="Validate separate refresh-state and quota spend-slot settlement recovery.",
        lease_key="vt-qs-02-lease",
        cwd=project_dir,
        home_dir=home_dir,
    )
    binding = (
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--todo-id",
        todo_id,
        "--turn-instance-id",
        turn_id,
    )

    rc_g, guard, p_g = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "off",
        *binding,
        "--available-capability",
        "filesystem_read",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_g == 0 and guard["normal_delivery_allowed"] is True, (guard, p_g.stderr)
    identity = guard["heartbeat_receipt"]["settlement_identity"]

    # 1. Refresh without --settle-turn records durable writeback and leaves settlement_owed.
    rc_ref, refreshed, p_ref = _run_json(
        *base_args,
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
        str(lease["idempotency_key"]),
        "--task-lease-expected-version",
        str(lease["version"]),
        "--no-global-sync",
        "--suppress-external-sinks",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_ref == 0 and refreshed["ok"] is True, (refreshed, p_ref.stderr)
    assert refreshed["settlement_progress"]["state"] == "spend_required", refreshed
    assert refreshed["settlement_identity"] == identity
    assert refreshed["settlement_identity"]["turn_instance_id"] == turn_id
    assert refreshed["settlement_identity"]["effect_id"] == identity["effect_id"]
    owed_command = refreshed["settlement_owed"]["command"]
    assert f"--turn-instance-id {turn_id}" in owed_command
    assert len(_spend_run_rows(runtime_root, goal_id)) == 0

    # 2. Re-entering quota should-run surfaces exact settlement_owed recovery without new admission.
    rc_rec_same, same_recovery, p_rec_same = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "off",
        *binding,
        "--available-capability",
        "filesystem_read",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_rec_same == 0 and same_recovery["ok"] is True, (same_recovery, p_rec_same.stderr)
    assert same_recovery["settlement_owed"]["command"] == owed_command
    assert same_recovery["heartbeat_receipt"]["settlement_identity"] == identity

    rc_rec_new, new_recovery, p_rec_new = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "off",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--turn-instance-id",
        "vt-qs-02-fresh-attempt",
        "--available-capability",
        "filesystem_read",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_rec_new == 0 and new_recovery["ok"] is True, (new_recovery, p_rec_new.stderr)
    assert new_recovery["normal_delivery_allowed"] is False
    assert new_recovery["effective_action"] == "unsettled_host_turn_recovery"
    assert len(_spend_run_rows(runtime_root, goal_id)) == 0

    # 3. Dry-run preview validates spend eligibility without mutating run history.
    spend_args = _extract_cli_args(
        owed_command, registry_path=registry_path, runtime_root=runtime_root
    )
    preview_args = [arg for arg in spend_args if arg != "--execute"]
    rc_prev, preview, p_prev = _run_json(*preview_args, cwd=project_dir, home_dir=home_dir)
    assert rc_prev == 0 and preview["ok"] is True, (preview, p_prev.stderr)
    assert preview["dry_run"] is True and preview["appended"] is False
    assert preview["mode"] == "spend-slot"
    assert len(_spend_run_rows(runtime_root, goal_id)) == 0

    # 4. Execute owed spend-slot -> commits exactly once with matching turn_instance_id & effect_id.
    rc_sp1, spent1, p_sp1 = _run_json(*spend_args, cwd=project_dir, home_dir=home_dir)
    assert rc_sp1 == 0 and spent1["ok"] is True, (spent1, p_sp1.stderr)
    assert spent1["appended"] is True
    assert spent1["settlement_progress"]["state"] == "settled"
    assert spent1["settlement_identity"] == identity
    assert spent1["settlement_identity"]["turn_instance_id"] == turn_id
    assert spent1["settlement_identity"]["effect_id"] == identity["effect_id"]
    if "effect_id" in spent1:
        assert str(spent1["effect_id"]).startswith(str(identity["effect_id"]))
    assert len(_spend_run_rows(runtime_root, goal_id)) == 1

    # 5. Lost-response replay of exact spend-slot preserves identity/effect_id with zero duplicate debit.
    rc_sp2, spent2, p_sp2 = _run_json(*spend_args, cwd=project_dir, home_dir=home_dir)
    assert rc_sp2 == 0 and spent2["ok"] is True, (spent2, p_sp2.stderr)
    assert spent2["appended"] is False
    assert spent2["idempotent_replay"] is True
    assert spent2["settlement_progress"] == spent1["settlement_progress"]
    assert spent2["settlement_identity"] == identity
    assert spent2["settlement_identity"]["turn_instance_id"] == turn_id
    assert spent2["settlement_identity"]["effect_id"] == identity["effect_id"]
    assert len(_spend_run_rows(runtime_root, goal_id)) == 1


def test_vt_quota_settle_03_hard_task_lease_fencing_and_workspace_guard_causality(
    tmp_path: Path,
) -> None:
    """VT-QUOTA-SETTLE-03: Hard task-lease fencing, stale-generation rejection, and workspace-guard causality."""
    goal_id = "vt-qs-03"
    agent_a = "vt-peer-a"
    agent_b = "vt-peer-b"
    turn_id = "vt-qs-03-turn-1"
    project_dir, home_dir, _registry, runtime_root, base_args = _bootstrap_goal(
        tmp_path,
        goal_id=goal_id,
        agents=(agent_a, agent_b),
        init_git=True,
        write_scopes=("docs/**",),
    )

    linked_worktree = tmp_path / "linked-peer-worktree"
    subprocess.run(
        ["git", "worktree", "add", "--quiet", "--detach", str(linked_worktree)],
        cwd=project_dir,
        check=True,
    )

    todo_id, lease, _claim_op = _add_and_claim_todo(
        base_args,
        goal_id=goal_id,
        agent_id=agent_a,
        text="Validate hard task-lease fencing and independent worktree causality.",
        lease_key="vt-qs-03-lease-a",
        cwd=linked_worktree,
        home_dir=home_dir,
        action_kind="implement",
        required_write_scopes=("docs/**",),
    )
    binding = (
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_a,
        "--todo-id",
        todo_id,
        "--turn-instance-id",
        turn_id,
    )

    # 1. Canonical checkout triggers workspace_guard (blocks delivery until independent worktree).
    rc_canon, canon_guard, p_canon = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "off",
        *binding,
        "--available-capability",
        "filesystem_read",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_canon == 0, (canon_guard, p_canon.stderr)
    assert canon_guard["effective_action"] == "agent_workspace_repair", canon_guard
    assert canon_guard["normal_delivery_allowed"] is False
    assert canon_guard["workspace_guard"]["blocks_delivery"] is True

    # 2. Independent linked worktree passes workspace guard and keeps the exact settlement identity.
    rc_wt, wt_guard, p_wt = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "off",
        *binding,
        "--available-capability",
        "filesystem_read",
        cwd=linked_worktree,
        home_dir=home_dir,
    )
    assert rc_wt == 0 and wt_guard["normal_delivery_allowed"] is True, (wt_guard, p_wt.stderr)
    identity = wt_guard["heartbeat_receipt"]["settlement_identity"]
    assert identity == canon_guard["heartbeat_receipt"]["settlement_identity"]

    base_refresh = (
        *base_args,
        "refresh-state",
        *binding,
        "--classification",
        "peer_delivery_validated",
        "--delivery-batch-scale",
        "single_surface",
        "--delivery-outcome",
        "outcome_progress",
        "--delivery-boundary",
        "in_flight_continuation",
        "--no-global-sync",
        "--suppress-external-sinks",
        "--settle-turn",
        "--settlement-receipt",
    )

    # 3. Stale lease version & wrong lease idempotency key both fail closed before durable writeback.
    rc_stale, stale_out, _ = _run_json(
        *base_refresh,
        "--task-lease-idempotency-key",
        str(lease["idempotency_key"]),
        "--task-lease-expected-version",
        str(int(lease["version"]) + 99),
        cwd=linked_worktree,
        home_dir=home_dir,
    )
    assert rc_stale != 0 and stale_out["ok"] is False, stale_out

    rc_wrong_key, wrong_key_out, _ = _run_json(
        *base_refresh,
        "--task-lease-idempotency-key",
        "vt-qs-03-wrong-lease-key",
        "--task-lease-expected-version",
        str(lease["version"]),
        cwd=linked_worktree,
        home_dir=home_dir,
    )
    assert rc_wrong_key != 0 and wrong_key_out["ok"] is False, wrong_key_out

    # 4. Cross-peer refresh attempt on agent-a's hard-leased Todo fails closed.
    rc_peer, peer_out, _ = _run_json(
        *base_args,
        "refresh-state",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_b,
        "--todo-id",
        todo_id,
        "--turn-instance-id",
        turn_id,
        "--classification",
        "peer_delivery_validated",
        "--delivery-batch-scale",
        "single_surface",
        "--delivery-outcome",
        "outcome_progress",
        "--delivery-boundary",
        "in_flight_continuation",
        "--task-lease-idempotency-key",
        str(lease["idempotency_key"]),
        "--task-lease-expected-version",
        str(lease["version"]),
        "--no-global-sync",
        "--suppress-external-sinks",
        cwd=linked_worktree,
        home_dir=home_dir,
    )
    assert rc_peer != 0 and peer_out["ok"] is False, peer_out

    # 5. Valid lease from canonical workspace still fails workspace-guard causality before writeback.
    rc_canon_ref, canon_ref, _ = _run_json(
        *base_refresh,
        "--task-lease-idempotency-key",
        str(lease["idempotency_key"]),
        "--task-lease-expected-version",
        str(lease["version"]),
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_canon_ref != 0 and canon_ref["ok"] is False, canon_ref
    assert len(_spend_run_rows(runtime_root, goal_id)) == 0

    # 6. Valid lease from independent linked worktree settles once cleanly.
    rc_ok, settled, p_ok = _run_json(
        *base_refresh,
        "--task-lease-idempotency-key",
        str(lease["idempotency_key"]),
        "--task-lease-expected-version",
        str(lease["version"]),
        cwd=linked_worktree,
        home_dir=home_dir,
    )
    assert rc_ok == 0 and settled["ok"] is True, (settled, p_ok.stderr)
    assert settled["settlement_progress"]["state"] == "settled"
    assert settled["delivery_workspace"]["workspace_kind"] == "independent_git_worktree"
    assert settled["settlement_identity"] == identity
    assert len(_spend_run_rows(runtime_root, goal_id)) == 1


def test_vt_quota_settle_04_replan_obligation_stride_v2_vision_budget_and_next_action_basis(
    tmp_path: Path,
) -> None:
    """VT-QUOTA-SETTLE-04: Replan obligation settlement, stride_decision_v2, vision_budget & next_action_basis."""
    goal_id = "vt-qs-04"
    agent_id = "vt-agent"
    project_dir, home_dir, _registry, runtime_root, base_args = _bootstrap_goal(
        tmp_path, goal_id=goal_id, agents=(agent_id,)
    )
    todo_id, lease, _claim_op = _add_and_claim_todo(
        base_args,
        goal_id=goal_id,
        agent_id=agent_id,
        text="Initial milestone before autonomous replan.",
        lease_key="vt-qs-04-lease",
        cwd=project_dir,
        home_dir=home_dir,
    )

    # 1. next_action_basis conflict fail-closed check: establish basis, rotate it, reject stale write.
    rc_st, st, p_st = _run_json(
        *base_args, "status", "--include-task-graph", "--limit", "1", cwd=project_dir, home_dir=home_dir
    )
    assert rc_st == 0 and st["ok"] is True, (st, p_st.stderr)
    goal_item = next(row for row in st["attention_queue"]["items"] if row["goal_id"] == goal_id)
    agent_action = next(row for row in goal_item["agent_next_actions"] if row["agent_id"] == agent_id)
    old_basis = str(agent_action["next_action_basis"])

    plain_refresh = (
        *base_args,
        "refresh-state",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--no-global-sync",
        "--suppress-external-sinks",
    )
    rc_w1, _, p_w1 = _run_json(
        *plain_refresh,
        "--next-action",
        "Run initial milestone validation.",
        "--next-action-basis",
        old_basis,
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_w1 == 0, p_w1.stderr
    for _ in range(3):
        rc_adv, _, p_adv = _run_json(
            *plain_refresh,
            "--recommended-action",
            "Advance evidence window past previous next-action basis.",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_adv == 0, p_adv.stderr

    runs_before_conflict = len(_read_run_index(runtime_root, goal_id))
    rc_conflict, conflict, _ = _run_json(
        *plain_refresh,
        "--next-action",
        "Attempt stale next-action write.",
        "--next-action-basis",
        old_basis,
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_conflict != 0 and conflict["ok"] is False, conflict
    assert conflict["error_code"] == "next_action_basis_conflict", conflict
    assert len(_read_run_index(runtime_root, goal_id)) == runs_before_conflict

    # 2. Complete the only Todo -> opens Todo-less autonomous_replan_required with stride_decision_v2.
    rc_comp, comp, p_comp = _run_json(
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
        str(lease["idempotency_key"]),
        "--task-lease-expected-version",
        str(lease["version"]),
        "--evidence",
        "Initial milestone verified",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_comp == 0 and comp["ok"] is True, (comp, p_comp.stderr)

    replan_turn = "vt-qs-04-replan-turn"
    rc_rep_g, rep_guard, p_rep_g = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "off",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--turn-instance-id",
        replan_turn,
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_rep_g == 0 and rep_guard["ok"] is True, (rep_guard, p_rep_g.stderr)
    assert rep_guard["decision"] == "autonomous_replan_required", rep_guard
    packet = rep_guard["replan_action_packet"]
    obligation_id = str(packet["obligation_id"])
    stride_example = packet["stride_control"]["minimal_example"]
    assert stride_example.get("schema_version") == "stride_decision_v2", stride_example

    # 3. vision_budget fail-closed check: oversized vision_summary rejects before durable writeback.
    oversized_vision = tmp_path / "oversized-vision.json"
    oversized_vision.write_text(
        json.dumps(
            {
                "schema_version": "goal_vision_replan_contract_v0",
                "agent_id": agent_id,
                "state": "active",
                "vision_patch": {
                    "vision_summary": "x" * 500,
                    "acceptance_summary": "Verify bounded vision budget enforcement.",
                    "advancement_policy": "as_needed",
                },
                "path_delta": {
                    "schema_version": "goal_path_delta_v0",
                    "outcome": "no_change",
                    "prior_assumption": "Initial milestone completed.",
                    "observed_reality": "Budget check must fail closed before writeback.",
                    "retained": ["Goal acceptance boundary."],
                    "evidence_refs": ["evidence:vt-budget"],
                },
                "stride_decision": stride_example,
            }
        ),
        encoding="utf-8",
    )
    rc_vb, vb_out, _ = _run_json(
        *base_args,
        "refresh-state",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--replan-obligation-id",
        obligation_id,
        "--turn-instance-id",
        replan_turn,
        "--classification",
        "autonomous_replan_recorded",
        "--delivery-batch-scale",
        "single_surface",
        "--delivery-outcome",
        "outcome_progress",
        "--autonomous-replan-recorded",
        "--progress-result-class",
        "advanced",
        "--progress-surface-id",
        "surface-vt-04",
        "--progress-hypothesis-id",
        "hypothesis-vt-04",
        "--progress-probe-kind",
        "probe-vt-04",
        "--progress-evidence-id",
        "evidence-vt-04",
        "--agent-vision-json",
        str(oversized_vision),
        "--no-global-sync",
        "--suppress-external-sinks",
        "--settle-turn",
        "--settlement-receipt",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_vb != 0 and vb_out["ok"] is False, vb_out
    assert "vision_budget_exceeded" in json.dumps(vb_out), vb_out
    assert len(_spend_run_rows(runtime_root, goal_id)) == 0

    # 4. Close the completed Todo's follow-up lifecycle using its exact completion key,
    #    then settle the replan obligation once with stride_decision_v2.
    triggers = (
        rep_guard.get("autonomous_replan_obligation", {}).get("triggers")
        or packet.get("triggers")
        or []
    )
    completion_trigger = next(
        row
        for row in triggers
        if row.get("kind") == "completed_advancement_without_successor"
    )
    rc_nf, nf_out, p_nf = _run_json(
        *base_args,
        "todo",
        "complete",
        "--goal-id",
        goal_id,
        "--todo-id",
        todo_id,
        "--completion-identity-key",
        str(completion_trigger["completion_turn_key"]),
        "--agent-id",
        agent_id,
        "--no-follow-up",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_nf == 0 and nf_out["ok"] is True, (nf_out, p_nf.stderr)

    valid_vision = tmp_path / "valid-vision.json"
    valid_vision.write_text(
        json.dumps(
            {
                "schema_version": "goal_vision_replan_contract_v0",
                "agent_id": agent_id,
                "state": "active",
                "vision_patch": {
                    "vision_summary": "Continue evidence-led Goal delivery.",
                    "acceptance_summary": "Settle replan obligation with stride_decision_v2.",
                    "advancement_policy": "as_needed",
                },
                "path_delta": {
                    "schema_version": "goal_path_delta_v0",
                    "outcome": "no_change",
                    "prior_assumption": "Initial milestone completed.",
                    "observed_reality": "Next follow-through requires bounded replan record.",
                    "retained": ["Goal acceptance boundary."],
                    "evidence_refs": ["evidence-vt-04"],
                },
                "stride_decision": stride_example,
            }
        ),
        encoding="utf-8",
    )
    replan_settle_args = (
        *base_args,
        "refresh-state",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--replan-obligation-id",
        obligation_id,
        "--turn-instance-id",
        replan_turn,
        "--classification",
        "autonomous_replan_recorded",
        "--delivery-batch-scale",
        "single_surface",
        "--delivery-outcome",
        "outcome_progress",
        "--autonomous-replan-recorded",
        "--progress-result-class",
        "advanced",
        "--progress-surface-id",
        "surface-vt-04",
        "--progress-hypothesis-id",
        "hypothesis-vt-04",
        "--progress-probe-kind",
        "probe-vt-04",
        "--progress-evidence-id",
        "evidence-vt-04",
        "--agent-vision-json",
        str(valid_vision),
        "--no-global-sync",
        "--suppress-external-sinks",
        "--settle-turn",
        "--settlement-receipt",
    )
    rc_rs1, rs1, p_rs1 = _run_json(*replan_settle_args, cwd=project_dir, home_dir=home_dir)
    assert rc_rs1 == 0 and rs1["ok"] is True, (rs1, p_rs1.stderr)
    assert rs1["settlement_progress"]["state"] == "settled", rs1
    assert rs1["settlement_identity"]["replan_obligation_id"] == obligation_id
    assert len(_spend_run_rows(runtime_root, goal_id)) == 1

    rc_rs2, rs2, p_rs2 = _run_json(*replan_settle_args, cwd=project_dir, home_dir=home_dir)
    assert rc_rs2 == 0 and rs2["idempotent_replay"] is True, (rs2, p_rs2.stderr)
    assert len(_spend_run_rows(runtime_root, goal_id)) == 1


def test_vt_quota_settle_05_cadence_void_slot_blocked_pause_and_file_sqlite_parity(
    tmp_path: Path,
) -> None:
    """VT-QUOTA-SETTLE-05: scheduler-ack-current, void-slot, blocked pause settlement, and File/SQLite parity."""
    # 1. File vs SQLite authority parity on full admission -> single-debit settlement -> replay.
    parity_states: dict[str, dict[str, Any]] = {}
    sqlite_ctx: tuple[Path, Path, Path, tuple[str, ...]] | None = None
    for provider in ("file", "sqlite"):
        goal_id = f"vt-qs-05-{provider}"
        agent_id = "vt-agent"
        turn_id = f"vt-qs-05-turn-{provider}"
        project_dir, home_dir, _registry, runtime_root, base_args = _bootstrap_goal(
            tmp_path / f"lane-{provider}",
            goal_id=goal_id,
            agents=(agent_id,),
            provider=provider,
            quota_compute="1",
        )
        todo_id, lease, _claim_op = _add_and_claim_todo(
            base_args,
            goal_id=goal_id,
            agent_id=agent_id,
            text=f"Parity delivery on {provider} authority.",
            lease_key=f"vt-qs-05-lease-{provider}",
            cwd=project_dir,
            home_dir=home_dir,
        )
        binding = (
            "--goal-id",
            goal_id,
            "--agent-id",
            agent_id,
            "--todo-id",
            todo_id,
            "--turn-instance-id",
            turn_id,
        )
        rc_g, guard, p_g = _run_json(
            *base_args,
            "quota",
            "should-run",
            "--codex-app",
            "--context-delivery",
            "off",
            *binding,
            "--available-capability",
            "filesystem_read",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_g == 0 and guard["normal_delivery_allowed"] is True, (guard, p_g.stderr)
        boundary = guard["goal_boundary"]
        assert "requires_parent_approval" not in boundary
        assert boundary["write_scope"] == []
        assert "read-only by default" in boundary["guards"]

        settle_args = (
            *base_args,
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
            str(lease["idempotency_key"]),
            "--task-lease-expected-version",
            str(lease["version"]),
            "--no-global-sync",
            "--suppress-external-sinks",
            "--settle-turn",
            "--settlement-receipt",
        )
        rc_s1, s1, p_s1 = _run_json(*settle_args, cwd=project_dir, home_dir=home_dir)
        assert rc_s1 == 0 and s1["settlement_progress"]["state"] == "settled", (s1, p_s1.stderr)
        rc_s2, s2, p_s2 = _run_json(*settle_args, cwd=project_dir, home_dir=home_dir)
        assert rc_s2 == 0 and s2["idempotent_replay"] is True, (s2, p_s2.stderr)

        spend_rows = _spend_run_rows(runtime_root, goal_id)
        assert len(spend_rows) == 1
        parity_states[provider] = {
            "state": s1["settlement_progress"]["state"],
            "replay": s2["idempotent_replay"],
            "spend_count": len(spend_rows),
        }
        if provider == "sqlite":
            sqlite_ctx = (project_dir, home_dir, runtime_root, base_args)

    assert parity_states["file"] == parity_states["sqlite"] == {
        "state": "settled",
        "replay": True,
        "spend_count": 1,
    }

    # 2. Non-destructive quota void-slot restores rolling-window slot count while preserving audit history.
    assert sqlite_ctx is not None
    project_dir, home_dir, runtime_root, base_args = sqlite_ctx
    goal_id = "vt-qs-05-sqlite"
    agent_id = "vt-agent"
    spent_row = _spend_run_rows(runtime_root, goal_id)[0]
    spent_at = str(spent_row["generated_at"])

    rc_vp, void_preview, p_vp = _run_json(
        *base_args,
        "quota",
        "void-slot",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--void-generated-at",
        spent_at,
        "--reason-summary",
        "VerifyTree dry-run accounting correction",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_vp == 0 and void_preview["ok"] is True, (void_preview, p_vp.stderr)
    assert void_preview["dry_run"] is True and void_preview["appended"] is False

    rc_ve, voided, p_ve = _run_json(
        *base_args,
        "quota",
        "void-slot",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--void-generated-at",
        spent_at,
        "--reason-summary",
        "VerifyTree accounting correction",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_ve == 0 and voided["ok"] is True, (voided, p_ve.stderr)
    assert voided["appended"] is True
    assert voided["classification"] == "quota_slot_voided"
    assert voided["after"]["quota"]["spent_slots"] == 0 if "quota" in voided["after"] else voided["after"]["spent_slots"] == 0
    # Original spend event remains intact in append-only run history.
    assert len(_spend_run_rows(runtime_root, goal_id)) == 1

    # 3. Blocked/deferred pause settlement closes the Turn with zero quota spend.
    pause_goal = "vt-qs-05-pause"
    p_dir, p_home, _p_reg, p_rt, p_base = _bootstrap_goal(
        tmp_path / "lane-pause", goal_id=pause_goal, agents=(agent_id,)
    )
    pause_todo, _pause_lease, pause_claim_op = _add_and_claim_todo(
        p_base,
        goal_id=pause_goal,
        agent_id=agent_id,
        text="Defer blocked item and verify no-spend pause settlement.",
        lease_key="vt-qs-05-pause-lease",
        cwd=p_dir,
        home_dir=p_home,
        use_claim_operation_id=True,
    )
    pause_turn = "vt-qs-05-pause-turn"
    pause_binding = (
        "--goal-id",
        pause_goal,
        "--agent-id",
        agent_id,
        "--todo-id",
        pause_todo,
        "--turn-instance-id",
        pause_turn,
    )
    rc_pg, p_guard, p_pg = _run_json(
        *p_base,
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "off",
        *pause_binding,
        "--available-capability",
        "filesystem_read",
        cwd=p_dir,
        home_dir=p_home,
    )
    assert rc_pg == 0 and p_guard["normal_delivery_allowed"] is True, (p_guard, p_pg.stderr)

    due_at = (
        (datetime.now(timezone.utc) + timedelta(minutes=10))
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )
    rc_def, deferred, p_def = _run_json(
        *p_base,
        "todo",
        "update",
        "--goal-id",
        pause_goal,
        "--todo-id",
        pause_todo,
        "--agent-id",
        agent_id,
        "--status",
        "deferred",
        "--resume-when",
        f"resume_at:{due_at}",
        "--reason",
        "Wait for scheduled resume window.",
        "--claim-operation-id",
        pause_claim_op,
        cwd=p_dir,
        home_dir=p_home,
    )
    assert rc_def == 0 and deferred["ok"] is True, (deferred, p_def.stderr)

    rc_blk, blk_settled, p_blk = _run_json(
        *p_base,
        "refresh-state",
        *pause_binding,
        "--classification",
        "typed_blocker_writeback",
        "--delivery-batch-scale",
        "single_surface",
        "--delivery-outcome",
        "outcome_gap",
        "--progress-result-class",
        "blocked",
        "--progress-blocker-id",
        "blocker:vt-pause",
        "--progress-evidence-id",
        "evidence:vt-pause",
        "--no-global-sync",
        "--suppress-external-sinks",
        cwd=p_dir,
        home_dir=p_home,
    )
    assert rc_blk == 0 and blk_settled["settlement_progress"]["state"] == "settled", (
        blk_settled,
        p_blk.stderr,
    )
    assert len(_spend_run_rows(p_rt, pause_goal)) == 0

    # 4. Subsequent quiet Turn emits scheduler-ack-current cadence transition; host readback enforces RRULE match.
    codex_home = tmp_path / "codex-host-home"
    codex_home.mkdir(mode=0o700)
    codex_env = {"CODEX_HOME": str(codex_home), "CODEX_THREAD_ID": "vt-scheduler-fixture"}
    rc_q, quiet_guard, p_q = _run_json(
        *p_base,
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "off",
        "--goal-id",
        pause_goal,
        "--agent-id",
        agent_id,
        "--turn-instance-id",
        "vt-qs-05-quiet-turn",
        cwd=p_dir,
        home_dir=p_home,
        extra_env=codex_env,
    )
    assert rc_q == 0 and quiet_guard["should_run"] is False, (quiet_guard, p_q.stderr)
    ack_cli_args = list(quiet_guard["scheduler_hint"]["app_automation"]["ack_hint"]["cli_args"])
    ack_subargs = ack_cli_args[ack_cli_args.index("quota") :]
    assert ack_subargs[:2] == ["quota", "scheduler-ack-current"], ack_subargs
    requested_rrule = ack_subargs[ack_subargs.index("--applied-rrule") + 1]
    wrong_rrule = "FREQ=MINUTELY;INTERVAL=60"
    assert requested_rrule != wrong_rrule

    # Mismatched host RRULE fails closed without committing scheduler state or spending quota.
    _write_codex_automation_manifest(
        codex_home, goal_id=pause_goal, agent_id=agent_id, rrule=wrong_rrule
    )
    rc_bad_ack, bad_ack, _ = _run_json(
        *p_base,
        *ack_subargs,
        cwd=p_dir,
        home_dir=p_home,
        extra_env=codex_env,
    )
    assert rc_bad_ack != 0 and bad_ack["scheduler_commit"]["reason_code"] == "rrule_mismatch", bad_ack
    assert bad_ack["scheduler_commit"]["written"] is False

    # Matching host RRULE commits scheduler cadence cleanly with zero quota spend.
    _write_codex_automation_manifest(
        codex_home, goal_id=pause_goal, agent_id=agent_id, rrule=requested_rrule
    )
    rc_good_ack, good_ack, p_good_ack = _run_json(
        *p_base,
        *ack_subargs,
        cwd=p_dir,
        home_dir=p_home,
        extra_env=codex_env,
    )
    assert rc_good_ack == 0 and good_ack["scheduler_commit"]["written"] is True, (
        good_ack,
        p_good_ack.stderr,
    )
    assert len(_spend_run_rows(p_rt, pause_goal)) == 0


def test_vt_quota_settle_06_execution_loss_closeout_and_clean_next_admission(
    tmp_path: Path,
) -> None:
    """VT-QUOTA-SETTLE-06: peer lease replacement triggers zero-spend execution-loss closeout and clears next admission."""
    # Git discovery stops at the fixture ceiling, but the workspace guard also
    # checks ancestor markers. Exercise both sides with independent registries.
    nested = tmp_path / "checkout"
    nested.mkdir()
    subprocess.run(["git", "init", "--quiet"], cwd=nested, check=True)
    _exercise_execution_loss(nested, ancestor_checkout=True)
    _exercise_execution_loss(tmp_path, ancestor_checkout=False)


def _exercise_execution_loss(tmp_path: Path, *, ancestor_checkout: bool) -> None:
    goal_id = "vt-quota-loss-06"
    owner_a = "vt-owner-a"
    peer_b = "vt-peer-b"
    project_dir, home_dir, _, runtime_root, base_args = _bootstrap_goal(
        tmp_path,
        goal_id=goal_id,
        agents=(owner_a, peer_b),
        provider="sqlite",
    )
    todo_id, lease_a, _ = _add_and_claim_todo(
        base_args,
        goal_id=goal_id,
        agent_id=owner_a,
        text="Validate portable execution-loss closeout contract",
        lease_key="vt-loss-lease-a",
        cwd=project_dir,
        home_dir=home_dir,
    )
    turn_id = "vt-qs-06-turn-1"
    rc_adm, admitted, p_adm = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "off",
        "--goal-id",
        goal_id,
        "--agent-id",
        owner_a,
        "--todo-id",
        todo_id,
        "--turn-instance-id",
        turn_id,
        "--available-capability",
        "filesystem_read",
        cwd=project_dir,
        home_dir=home_dir,
    )
    if ancestor_checkout:
        assert rc_adm == 0 and admitted["normal_delivery_allowed"] is False, (admitted, p_adm.stderr)
        assert admitted["effective_action"] == "agent_workspace_repair", admitted
        assert not _spend_run_rows(runtime_root, goal_id)
        return
    assert rc_adm == 0 and admitted["normal_delivery_allowed"] is True, (admitted, p_adm.stderr)
    time.sleep(1.1)

    # Transfer owner_a's lease + claim to peer_b atomically, forcing an epoch change.
    rc_xfer, xfer, p_xfer = _run_json(
        *base_args,
        "task-lease",
        "transfer",
        "--goal-id",
        goal_id,
        "--todo-id",
        todo_id,
        "--owner",
        owner_a,
        "--idempotency-key",
        str(lease_a["idempotency_key"]),
        "--expected-version",
        str(lease_a["version"]),
        "--new-owner",
        peer_b,
        "--new-idempotency-key",
        "vt-loss-lease-b",
        "--ttl-seconds",
        "2700",
        "--transfer-claim",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_xfer == 0 and xfer["ok"] is True, (xfer, p_xfer.stderr)
    lease_b = xfer["lease"]

    # Next Turn for owner_a sees execution_loss_closeout without silent lease self-claim.
    rc_rec, rec, p_rec = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "off",
        "--goal-id",
        goal_id,
        "--agent-id",
        owner_a,
        "--turn-instance-id",
        "vt-qs-06-turn-2",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_rec == 0 and rec["decision"] == "blocked_wait", (rec, p_rec.stderr)
    assert rec["unsettled_host_turn_recovery"]["repair"] == "execution_loss_closeout", rec
    assert rec["unsettled_host_turn_recovery"]["reason_code"] == "execution_loss_control_writer_required", rec
    assert rec["interaction_contract"]["agent_channel"]["must_attempt"] is False
    assert len(_spend_run_rows(runtime_root, goal_id)) == 0

    # While peer_b holds the lease, owner_a cannot close out Turn 1.
    def _closeout_cmd(lease: dict[str, Any]) -> tuple[str, ...]:
        return (
            *base_args,
            "refresh-state",
            "--execution-loss-closeout",
            "--goal-id",
            goal_id,
            "--agent-id",
            owner_a,
            "--todo-id",
            todo_id,
            "--turn-instance-id",
            turn_id,
            "--task-lease-idempotency-key",
            str(lease["idempotency_key"]),
            "--task-lease-expected-version",
            str(lease["version"]),
            "--classification",
            "execution_loss_closeout",
            "--delivery-batch-scale",
            "single_surface",
            "--delivery-outcome",
            "outcome_gap",
            "--delivery-boundary",
            "semantic_closeout",
            "--progress-result-class",
            "blocked",
            "--progress-work-item-id",
            todo_id,
            "--progress-blocker-id",
            "blocker:vt-loss",
            "--progress-evidence-id",
            "evidence:vt-loss",
            "--no-global-sync",
            "--suppress-external-sinks",
        )

    rc_foreign, foreign_closed, _ = _run_json(*_closeout_cmd(lease_b), cwd=project_dir, home_dir=home_dir)
    assert rc_foreign != 0 and foreign_closed["ok"] is False
    assert len(_spend_run_rows(runtime_root, goal_id)) == 0

    # Transfer control back to owner_a, release, and re-claim so acquired_at > admitted_at.
    rc_back, back, p_back = _run_json(
        *base_args,
        "task-lease",
        "transfer",
        "--goal-id",
        goal_id,
        "--todo-id",
        todo_id,
        "--owner",
        peer_b,
        "--idempotency-key",
        str(lease_b["idempotency_key"]),
        "--expected-version",
        str(lease_b["version"]),
        "--new-owner",
        owner_a,
        "--new-idempotency-key",
        "vt-loss-lease-a2",
        "--ttl-seconds",
        "2700",
        "--transfer-claim",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_back == 0 and back["ok"] is True, (back, p_back.stderr)
    lease_a2 = back["lease"]
    rc_rel2, rel2, p_rel2 = _run_json(
        *base_args,
        "task-lease",
        "release",
        "--goal-id",
        goal_id,
        "--todo-id",
        todo_id,
        "--owner",
        owner_a,
        "--idempotency-key",
        str(lease_a2["idempotency_key"]),
        "--expected-version",
        str(lease_a2["version"]),
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_rel2 == 0 and rel2["ok"] is True, (rel2, p_rel2.stderr)
    rc_claim_a3, claim_a3, p_ca3 = _run_json(
        *base_args,
        "todo",
        "claim",
        "--goal-id",
        goal_id,
        "--todo-id",
        todo_id,
        "--agent-id",
        owner_a,
        "--claimed-by",
        owner_a,
        "--task-lease-idempotency-key",
        "vt-loss-lease-a3",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_claim_a3 == 0 and claim_a3["ok"] is True, (claim_a3, p_ca3.stderr)
    lease_a3 = claim_a3["lease"]
    assert int(lease_a3["lease_epoch"]) > int(lease_a["lease_epoch"])

    closeout_args = _closeout_cmd(lease_a3)
    rc_pre, pre, p_pre = _run_json(*closeout_args, "--dry-run", cwd=project_dir, home_dir=home_dir)
    assert rc_pre == 0 and pre["would_close_without_spend"] is True and pre["appended"] is False, (pre, p_pre.stderr)
    rc_cl, closed, p_cl = _run_json(*closeout_args, cwd=project_dir, home_dir=home_dir)
    assert rc_cl == 0 and closed["ok"] is True and closed["appended"] is True, (closed, p_cl.stderr)
    assert closed["settlement_progress"]["state"] == "settled", closed
    assert closed["settlement_progress"]["no_spend"] is True, closed

    rc_rep, replay, p_rep = _run_json(*closeout_args, cwd=project_dir, home_dir=home_dir)
    assert rc_rep == 0 and replay["idempotent_replay"] is True and replay["appended"] is False, (
        replay,
        p_rep.stderr,
    )

    rc_next, next_guard, p_next = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "off",
        "--goal-id",
        goal_id,
        "--agent-id",
        owner_a,
        "--todo-id",
        todo_id,
        "--turn-instance-id",
        "vt-qs-06-turn-3",
        "--available-capability",
        "filesystem_read",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_next == 0 and next_guard["normal_delivery_allowed"] is True, (next_guard, p_next.stderr)
    assert next_guard.get("unsettled_host_turn_recovery") is None
    assert len(_spend_run_rows(runtime_root, goal_id)) == 0


def test_vt_quota_settle_07_worktree_recovery_hostile_path_and_storage_parity(
    tmp_path: Path,
) -> None:
    """VT-QUOTA-SETTLE-07: Worktree delivery recovery, hostile-PATH launcher isolation, and storage parity."""
    observed: dict[str, dict[str, Any]] = {}
    for provider in ("file", "sqlite"):
        sub = tmp_path / f"vt-qs-07-{provider}"
        goal_id = f"vt-qs-07-{provider}"
        agent_a = "vt-peer-a"
        agent_b = "vt-peer-b"
        turn_id = f"vt-qs-07-turn-{provider}"
        project_dir, home_dir, registry, runtime_root, base_args = _bootstrap_goal(
            sub,
            goal_id=goal_id,
            agents=(agent_a, agent_b),
            provider=provider,
            init_git=True,
            write_scopes=("docs/**",),
        )
        # Replay a pre-upgrade root without inheriting obsolete approval prompts.
        data = json.loads(registry.read_text(encoding="utf-8"))
        data["goals"][0]["coordination"]["requires_parent_approval"] = ["write", "publish", "production-action"]
        registry.write_text(json.dumps(data), encoding="utf-8")
        linked_wt = sub / f"delivery-wt-{provider}"
        subprocess.run(
            ["git", "worktree", "add", "--quiet", "--detach", str(linked_wt)],
            cwd=project_dir,
            check=True,
        )
        todo_id, lease, _claim_op = _add_and_claim_todo(
            base_args,
            goal_id=goal_id,
            agent_id=agent_a,
            text="Verify delivery worktree recovery and hostile PATH isolation.",
            lease_key=f"vt-qs-07-lease-{provider}",
            cwd=linked_wt,
            home_dir=home_dir,
            action_kind="implement",
            required_write_scopes=("docs/**",),
        )
        binding = (
            "--goal-id",
            goal_id,
            "--agent-id",
            agent_a,
            "--todo-id",
            todo_id,
            "--turn-instance-id",
            turn_id,
        )
        rc_g, guard, p_g = _run_json(
            *base_args,
            "quota",
            "should-run",
            "--codex-app",
            "--context-delivery",
            "off",
            *binding,
            "--available-capability",
            "filesystem_read",
            cwd=linked_wt,
            home_dir=home_dir,
        )
        assert rc_g == 0 and guard["normal_delivery_allowed"] is True, (guard, p_g.stderr)
        boundary = guard["goal_boundary"]
        assert "requires_parent_approval" not in boundary
        assert boundary["write_scope"] == ["docs/**"]
        assert "checkpointed_boundary_authority" not in boundary
        identity = guard["heartbeat_receipt"]["settlement_identity"]

        refresh_head = (
            *base_args,
            "refresh-state",
            *binding,
            "--classification",
            "verified_worktree_recovery",
            "--delivery-batch-scale",
            "single_surface",
            "--delivery-outcome",
            "outcome_progress",
            "--delivery-boundary",
            "in_flight_continuation",
            "--task-lease-idempotency-key",
            str(lease["idempotency_key"]),
            "--task-lease-expected-version",
            str(lease["version"]),
            "--no-global-sync",
            "--suppress-external-sinks",
        )
        # Wrong workspace (canonical checkout) fails before settlement; valid writeback then enters spend_required.
        rc_pre, pre_wrong, _ = _run_json(
            *refresh_head,
            "--delivery-workspace-path",
            str(project_dir),
            "--settle-turn",
            "--settlement-receipt",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_pre != 0 and pre_wrong["ok"] is False, pre_wrong
        assert len(_spend_run_rows(runtime_root, goal_id)) == 0

        recovery_head = (*refresh_head, "--delivery-workspace-path", str(linked_wt))
        rc_owed, owed_out, p_owed = _run_json(
            *recovery_head,
            cwd=linked_wt,
            home_dir=home_dir,
        )
        assert rc_owed == 0 and owed_out["settlement_progress"]["state"] == "spend_required", (
            owed_out,
            p_owed.stderr,
        )
        assert owed_out["settlement_owed"]["kind"] == "quota_spend"
        assert len(_spend_run_rows(runtime_root, goal_id)) == 0

        # Settling from canonical checkout preserves spend_required, workspace_guard, and settlement_owed.
        rc_wrong, wrong_out, _ = _run_json(
            *refresh_head,
            "--delivery-workspace-path",
            str(project_dir),
            "--settle-turn",
            "--settlement-receipt",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_wrong != 0 and wrong_out["ok"] is False, wrong_out
        assert wrong_out["settlement_progress"]["state"] == "spend_required", wrong_out
        assert wrong_out["settlement_identity"] == identity
        assert wrong_out["settlement_owed"]["command"] == owed_out["settlement_owed"]["command"]
        ws_guard = wrong_out["quota_spend"]["workspace_guard"]
        assert ws_guard["blocks_delivery"] is True
        assert ws_guard["action"] == "return_to_delivery_worktree"
        assert len(_spend_run_rows(runtime_root, goal_id)) == 0

        # Hostile ambient `loopx` binary earlier in PATH must not hijack recovery settlement.
        trap_bin = sub / "hostile-bin"
        trap_bin.mkdir()
        trap_exe = trap_bin / "loopx"
        trap_exe.write_text("#!/bin/sh\nexit 73\n", encoding="utf-8")
        trap_exe.chmod(0o700)
        hostile_env = {"PATH": f"{trap_bin}{os.pathsep}{os.environ.get('PATH', '')}"}

        recovery_cmd = (
            *recovery_head,
            "--settle-turn",
            "--settlement-receipt",
        )
        rc_ok, settled, p_ok = _run_json(
            *recovery_cmd,
            cwd=linked_wt,
            home_dir=home_dir,
            extra_env=hostile_env,
        )
        assert rc_ok == 0 and settled["settlement_progress"]["state"] == "settled", (
            settled,
            p_ok.stderr,
        )
        assert settled["settlement_identity"] == identity
        assert len(_spend_run_rows(runtime_root, goal_id)) == 1

        rc_rep, replay, p_rep = _run_json(
            *recovery_cmd,
            cwd=linked_wt,
            home_dir=home_dir,
            extra_env=hostile_env,
        )
        assert rc_rep == 0 and replay["idempotent_replay"] is True, (replay, p_rep.stderr)
        assert len(_spend_run_rows(runtime_root, goal_id)) == 1

        observed[provider] = {
            "wrong_state": wrong_out["settlement_progress"]["state"],
            "ws_action": ws_guard["action"],
            "settled_state": settled["settlement_progress"]["state"],
            "replay_idempotent": replay["idempotent_replay"],
            "spend_count": len(_spend_run_rows(runtime_root, goal_id)),
        }

    assert observed["file"] == observed["sqlite"], observed


def test_vt_quota_settle_08_child_scope_survives_retired_approval(tmp_path: Path) -> None:
    for provider in ("file", "sqlite"):
        goal = f"approval-{provider}"
        project, home, registry, runtime, args = _bootstrap_goal(
            tmp_path / goal, goal_id=goal, provider=provider, parent="controller",
            write_scopes=("docs/**",),
        )
        data = json.loads(registry.read_text(encoding="utf-8"))
        child = data["goals"][0]
        assert child["parent_goal_id"] == "controller"
        assert "requires_parent_approval" not in child["coordination"]
        child["coordination"]["requires_parent_approval"] = ["publish", "custom"]
        registry.write_text(json.dumps(data), encoding="utf-8")
        todo, _, _ = _add_and_claim_todo(
            args, goal_id=goal, agent_id="vt-agent", text="Check release documentation.",
            lease_key=f"claim-{goal}", cwd=project, home_dir=home,
        )
        stored = registry.read_bytes()
        admission = (
            *args, "quota", "should-run", "--codex-app", "--context-delivery", "off",
            "--goal-id", goal, "--agent-id", "vt-agent", "--todo-id", todo,
            "--turn-instance-id", f"turn-{goal}", "--available-capability", "filesystem_read",
        )
        rc, guard, proc = _run_json(*admission, cwd=project, home_dir=home)
        assert rc == 0 and guard["normal_delivery_allowed"] is True, (guard, proc.stderr)
        boundary = guard["goal_boundary"]
        assert "requires_parent_approval" not in boundary
        assert boundary["write_scope"] == ["docs/**"]
        assert "checkpointed_boundary_authority" not in boundary
        identity = guard["heartbeat_receipt"]["settlement_identity"]
        rc, replay, proc = _run_json(*admission, cwd=project, home_dir=home)
        assert rc == 0 and replay["heartbeat_receipt"]["status"] == "replayed", (replay, proc.stderr)
        assert replay["heartbeat_receipt"]["settlement_identity"] == identity
        assert replay["goal_boundary"] == boundary
        assert registry.read_bytes() == stored
        assert not _spend_run_rows(runtime, goal)


def test_vt_quota_settle_09_concurrent_writeback_contention_and_stopped_goal_parity(
    tmp_path: Path,
) -> None:
    """VT-QUOTA-SETTLE-09: Concurrent writeback contention settles once and stopped Goal fails closed."""
    observed: dict[str, dict[str, Any]] = {}

    for provider in ("file", "sqlite"):
        sub = tmp_path / f"contention-{provider}"
        goal_id = f"vt-contention-{provider}"
        project_dir, home_dir, registry_path, runtime_root, base_args = _bootstrap_goal(
            sub,
            goal_id=goal_id,
            provider=provider,
            quota_compute="3",
        )
        todo_1, lease_1, _ = _add_and_claim_todo(
            base_args,
            goal_id=goal_id,
            agent_id="vt-agent",
            text="Verify concurrent writeback settlement safety.",
            lease_key=f"vt-09-lease-1-{provider}",
            cwd=project_dir,
            home_dir=home_dir,
        )
        turn_1 = f"vt-09-turn-1-{provider}"
        rc_admit, admit, p_admit = _run_json(
            *base_args,
            "quota",
            "should-run",
            "--codex-app",
            "--context-delivery",
            "off",
            "--goal-id",
            goal_id,
            "--agent-id",
            "vt-agent",
            "--todo-id",
            todo_1,
            "--turn-instance-id",
            turn_1,
            "--available-capability",
            "filesystem_read",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_admit == 0 and admit["normal_delivery_allowed"] is True, (admit, p_admit.stderr)
        identity_1 = admit["heartbeat_receipt"]["settlement_identity"]

        settle_cli_args = (
            *base_args,
            "refresh-state",
            "--goal-id",
            goal_id,
            "--agent-id",
            "vt-agent",
            "--todo-id",
            todo_1,
            "--turn-instance-id",
            turn_1,
            "--classification",
            "validated_progress",
            "--delivery-batch-scale",
            "implementation",
            "--delivery-outcome",
            "outcome_progress",
            "--delivery-boundary",
            "in_flight_continuation",
            "--task-lease-idempotency-key",
            str(lease_1["idempotency_key"]),
            "--task-lease-expected-version",
            str(lease_1["version"]),
            "--no-global-sync",
            "--suppress-external-sinks",
            "--settle-turn",
            "--settlement-receipt",
        )
        settle_args = [*_cli_executable(), "--format", "json", *settle_cli_args]
        add_args = [
            *_cli_executable(),
            "--format",
            "json",
            *base_args,
            "todo",
            "add",
            "--goal-id",
            goal_id,
            "--role",
            "agent",
            "--text",
            "Concurrent backlog item during settlement.",
            "--priority",
            "P2",
            "--action-kind",
            "validate",
            "--required-capability",
            "filesystem_read",
            "--execute",
        ]

        env = _isolated_env(home_dir)
        proc_a = subprocess.Popen(
            settle_args,
            cwd=project_dir,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        proc_b = subprocess.Popen(
            settle_args,
            cwd=project_dir,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        proc_c = subprocess.Popen(
            add_args,
            cwd=project_dir,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )

        out_a, err_a = proc_a.communicate(timeout=60)
        out_b, err_b = proc_b.communicate(timeout=60)
        out_c, err_c = proc_c.communicate(timeout=60)

        payload_a = json.loads(out_a.strip()) if out_a.strip() else {}
        payload_b = json.loads(out_b.strip()) if out_b.strip() else {}
        payload_c = json.loads(out_c.strip()) if out_c.strip() else {}

        # At least one concurrent settlement must succeed cleanly, and zero double-debit may occur.
        settled_results = [
            payload
            for rc, payload in ((proc_a.returncode, payload_a), (proc_b.returncode, payload_b))
            if rc == 0
        ]
        assert settled_results, (
            (proc_a.returncode, payload_a, err_a),
            (proc_b.returncode, payload_b, err_b),
        )
        for payload in settled_results:
            assert payload["settlement_progress"]["state"] == "settled", payload
            assert payload["settlement_identity"] == identity_1, payload
        assert len(_spend_run_rows(runtime_root, goal_id)) == 1

        # Idempotent replay after contention must always return rc=0 with the exact same identity.
        rc_replay, replay, p_replay = _run_json(
            *settle_cli_args,
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_replay == 0 and replay["idempotent_replay"] is True, (replay, p_replay.stderr)
        assert replay["settlement_identity"] == identity_1
        assert len(_spend_run_rows(runtime_root, goal_id)) == 1

        # Concurrent todo add either succeeded immediately or can be retried cleanly without corruption.
        if proc_c.returncode != 0:
            rc_retry_add, payload_c, p_retry_add = _run_json(
                *base_args,
                "todo",
                "add",
                "--goal-id",
                goal_id,
                "--role",
                "agent",
                "--text",
                "Concurrent backlog item during settlement.",
                "--priority",
                "P2",
                "--action-kind",
                "validate",
                "--required-capability",
                "filesystem_read",
                "--execute",
                cwd=project_dir,
                home_dir=home_dir,
            )
            assert rc_retry_add == 0 and payload_c["ok"] is True, (payload_c, p_retry_add.stderr)
        else:
            assert payload_c.get("ok") is True, (payload_c, err_c)

        rc_list, listed, p_list = _run_json(
            *base_args,
            "todo",
            "list",
            "--goal-id",
            goal_id,
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_list == 0, (listed, p_list.stderr)
        listed_ids = {item["todo_id"] for item in listed.get("todos", [])}
        assert {todo_1, str(payload_c["todo_id"])}.issubset(listed_ids), listed

        # Stopping the Goal before Turn 2 settles must fail closed with zero additional spend debit.
        todo_2, lease_2, _ = _add_and_claim_todo(
            base_args,
            goal_id=goal_id,
            agent_id="vt-agent",
            text="Pending turn halted by owner stop.",
            lease_key=f"vt-09-lease-2-{provider}",
            cwd=project_dir,
            home_dir=home_dir,
        )
        turn_2 = f"vt-09-turn-2-{provider}"
        rc_admit2, admit2, p_admit2 = _run_json(
            *base_args,
            "quota",
            "should-run",
            "--codex-app",
            "--context-delivery",
            "off",
            "--goal-id",
            goal_id,
            "--agent-id",
            "vt-agent",
            "--todo-id",
            todo_2,
            "--turn-instance-id",
            turn_2,
            "--available-capability",
            "filesystem_read",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_admit2 == 0 and admit2["normal_delivery_allowed"] is True, (
            admit2,
            p_admit2.stderr,
        )

        rc_stop, stop_out, p_stop = _run_json(
            *base_args,
            "goal-lifecycle",
            "--goal-id",
            goal_id,
            "--operation",
            "stop",
            "--actor-kind",
            "owner",
            "--reason",
            "VerifyTree stopped-goal writeback fail-closed check.",
            "--execute",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_stop == 0 and stop_out["ok"] is True, (stop_out, p_stop.stderr)

        rc_stopped, stopped_out, _ = _run_json(
            *base_args,
            "refresh-state",
            "--goal-id",
            goal_id,
            "--agent-id",
            "vt-agent",
            "--todo-id",
            todo_2,
            "--turn-instance-id",
            turn_2,
            "--classification",
            "validated_progress",
            "--delivery-batch-scale",
            "implementation",
            "--delivery-outcome",
            "outcome_progress",
            "--delivery-boundary",
            "in_flight_continuation",
            "--task-lease-idempotency-key",
            str(lease_2["idempotency_key"]),
            "--task-lease-expected-version",
            str(lease_2["version"]),
            "--no-global-sync",
            "--suppress-external-sinks",
            "--settle-turn",
            "--settlement-receipt",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_stopped != 0, stopped_out
        assert stopped_out.get("appended") is not True, stopped_out
        assert len(_spend_run_rows(runtime_root, goal_id)) == 1

        observed[provider] = {
            "replay_idempotent": replay["idempotent_replay"],
            "spend_after_contention": len(_spend_run_rows(runtime_root, goal_id)),
            "stopped_rejected": rc_stopped != 0,
            "stopped_not_appended": stopped_out.get("appended") is not True,
        }

    assert observed["file"] == observed["sqlite"], observed
