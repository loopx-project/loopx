"""Next-generation rewrite-portable black-box VerifyTree suite for Turn Host Decision Capture & Heartbeat Receipts (Wave 12).

Exercises external caller-visible CLI contracts ONLY via subprocess invocations of
`LOOPX_VERIFY_BIN` (defaulting to `[sys.executable, "-m", "loopx.entrypoint"]`),
inspecting public JSON stdout envelopes, exit codes, and durable filesystem effects.

Covers the four core decision-capture & heartbeat-receipt invariants:
- VT-DECISION-HB-01: Turn host decision capture lifecycle (`turn plan` read-only
  preview -> `turn run-once` immutable capture & byte-digest verification ->
  post-mutation capture immutability -> idempotent `--resume-turn-key` replay ->
  wire/stdio adapter schema gate vs custom `--decision-output-root` file routing).
- VT-DECISION-HB-02: Heartbeat quota receipt commitment, identityless-to-bound
  upgrade & replay idempotency, atomic `task-lease transfer --transfer-claim`
  epoch/version fencing, and exact `settlement_identity` preservation.
- VT-DECISION-HB-03: Fail-closed tampered/mismatched/missing decision capture
  and corrupted heartbeat receipt rejection, symlink/path-traversal/FIFO
  boundaries, and missing-binding / unsettled prior-turn recovery.
- VT-DECISION-HB-04: Heartbeat pre-quota observation (`heartbeat-prequota`),
  non-spend JSON & Markdown diagnostics, and File vs SQLite authority parity.

Zero internal `loopx.*` imports, zero monkeypatches, and zero internal helper
assertions so the exact suite can run unchanged against a next-gen rewrite
(TypeScript, Rust, or Go).
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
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


def _read_rollout_events(runtime_root: Path, goal_id: str) -> list[dict[str, Any]]:
    log_path = runtime_root / "goals" / goal_id / "rollout-event-log.jsonl"
    if not log_path.is_file():
        return []
    return [
        json.loads(line)
        for line in log_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _decode_selected_values(content: str) -> dict[str, Any]:
    doc = json.loads(content)
    if doc.get("schema_version") == "context_capture_selection_v2":
        prefixes = doc["pointer_prefixes"]
        rows = [
            {"pointer": prefixes[prefix] + suffix, "value": value}
            for prefix, suffix, value, *_rest in doc["selections"]
        ]
    else:
        rows = doc["selections"]
    values: dict[str, Any] = {}
    for row in rows:
        values[row["pointer"]] = row["value"]
    return values


def _bootstrap_goal(
    root: Path,
    *,
    goal_id: str,
    agents: tuple[str, ...] = ("vt-agent",),
    provider: str = "sqlite",
    quota_compute: str = "2",
) -> tuple[Path, Path, Path, Path, tuple[str, ...]]:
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

    rc_boot, boot, proc_boot = _run_json(
        "--runtime-root",
        str(runtime_root),
        "bootstrap",
        "--project",
        str(project_dir),
        "--goal-id",
        goal_id,
        "--objective",
        "VerifyTree decision capture and heartbeat receipt portable contract",
        "--no-global-sync",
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


def _add_todo(
    base_args: tuple[str, ...],
    *,
    goal_id: str,
    text: str,
    cwd: Path,
    home_dir: Path,
) -> str:
    rc_add, added, p_add = _run_json(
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
        "validate",
        "--required-capability",
        "filesystem_read",
        "--execute",
        cwd=cwd,
        home_dir=home_dir,
    )
    assert rc_add == 0 and added["ok"] is True, (added, p_add.stderr)
    return str(added["todo_id"])


def _claim_todo(
    base_args: tuple[str, ...],
    *,
    goal_id: str,
    todo_id: str,
    agent_id: str,
    lease_key: str,
    cwd: Path,
    home_dir: Path,
) -> dict[str, Any]:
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
        "--task-lease-idempotency-key",
        lease_key,
        cwd=cwd,
        home_dir=home_dir,
    )
    assert rc_claim == 0 and claimed["ok"] is True, (claimed, p_claim.stderr)
    lease = claimed.get("lease")
    assert isinstance(lease, dict) and lease.get("idempotency_key") == lease_key, claimed
    return lease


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


def _write_generic_host_adapter(
    script_path: Path,
    *,
    marker_name: str,
    marker_value: str,
    observed_path: Path,
    calls_path: Path,
    fail_first_attempt: bool = False,
) -> list[str]:
    script_path.write_text(
        "\n".join(
            [
                "import hashlib, json, os, shlex, subprocess, sys",
                "from pathlib import Path",
                f"calls_path = Path({str(calls_path)!r})",
                "with calls_path.open('a', encoding='utf-8') as fh:",
                "    fh.write('invoked\\n')",
                "req = json.loads(sys.stdin.read())",
                "assert req['schema_version'] == 'loopx_turn_host_request_v1'",
                "assert 'turn_envelope' not in req",
                "assert isinstance(req['work_contract'], dict)",
                "assert str(req['source_decision_hash']).startswith('sha256:')",
                "capture_ref = req['detail_ref']['captured_decision']",
                "assert capture_ref['turn_key'] == req['turn_key']",
                "capture_path = Path(capture_ref['path'])",
                "raw = capture_path.read_bytes()",
                "if 'sha256' in capture_ref:",
                "    assert hashlib.sha256(raw).hexdigest() == capture_ref['sha256']",
                "if os.name == 'posix':",
                "    assert (capture_path.stat().st_mode & 0o077) == 0",
                "captured_doc = json.loads(raw.decode('utf-8'))",
                "assert captured_doc['contract_binding']['content_hash'] == req['source_decision_hash']",
                "context_read_selected = None",
                "if 'context_read' in req['detail_ref']:",
                "    page = subprocess.run(",
                "        [*shlex.split(req['detail_ref']['context_read']), '--select', '/selected_todo/todo_id'],",
                "        check=True, capture_output=True, text=True, timeout=15,",
                "    )",
                "    context_read_selected = json.loads(page.stdout)",
                "    assert context_read_selected['eof'] is True",
                "    assert context_read_selected['sha256'] == capture_ref['sha256']",
                f"Path({str(observed_path)!r}).write_text(",
                "    json.dumps({'turn_key': req['turn_key'], 'detail_ref': req['detail_ref'],",
                "                'source_decision_hash': req['source_decision_hash'],",
                "                'context_read_selected': context_read_selected}),",
                "    encoding='utf-8',",
                ")",
                f"fail_first = {fail_first_attempt!r}",
                "fail_flag = calls_path.with_suffix('.failed-once')",
                "if fail_first and not fail_flag.exists():",
                "    fail_flag.write_text('failed\\n', encoding='utf-8')",
                "    raise SystemExit(7)",
                f"Path({marker_name!r}).write_text({marker_value!r}, encoding='utf-8')",
                "result = {",
                "    'schema_version': 'loopx_turn_result_v0',",
                "    'turn_key': req['turn_key'],",
                "    'result_kind': 'validated_progress',",
                "    'completed_phases': ['host_execute', 'typed_result'],",
                "    'classification': 'vt_decision_capture_verified',",
                "    'delivery_batch_scale': 'single_surface',",
                "    'delivery_outcome': 'outcome_progress',",
                "    'path_delta_mode': 'unchanged',",
                "    'vision_unchanged_reason': 'VerifyTree fixture objective unchanged.',",
                "    'summary': 'Verified immutable decision capture and host handoff.',",
                "    'recommended_action': 'Continue remaining fixture verification.',",
                "    'next_action': 'Continue remaining fixture verification.',",
                "    'work_evidence': ['artifact:vt-capture-marker'],",
                "    'validation_evidence': ['check:vt-capture-marker'],",
                "}",
                "print(json.dumps(result))",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    return [sys.executable, str(script_path)]


def test_vt_decision_hb_01_turn_host_decision_capture_lifecycle_digest_and_routing(
    tmp_path: Path,
) -> None:
    """VT-DECISION-HB-01: Turn host decision capture lifecycle, digest verification, and wire vs file routing."""
    goal_id = "vt-dh-01"
    agent_id = "vt-agent"
    original_text = "Verify immutable decision capture bytes and wire handoff routing."
    project_dir, home_dir, registry_path, runtime_root, base_args = _bootstrap_goal(
        tmp_path, goal_id=goal_id, agents=(agent_id,)
    )
    todo_id = _add_todo(
        base_args, goal_id=goal_id, text=original_text, cwd=project_dir, home_dir=home_dir
    )
    lease = _claim_todo(
        base_args,
        goal_id=goal_id,
        todo_id=todo_id,
        agent_id=agent_id,
        lease_key="vt-dh-01-lease",
        cwd=project_dir,
        home_dir=home_dir,
    )

    # 1. Read-only `turn plan` preview emits work_contract without writing captures or spending quota.
    rc_plan, planned, p_plan = _run_json(
        *base_args,
        "turn",
        "plan",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--turn-instance-id",
        "vt-dh-01-turn-1",
        "--host",
        "generic-cli",
        "--iteration-context",
        "fresh",
        "--execution-mode",
        "isolated-headless",
        "--include-transaction-detail",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_plan == 0 and planned["schema_version"] == "loopx_turn_plan_v1", (planned, p_plan.stderr)
    assert planned["route"]["would_invoke_host"] is True
    assert planned["work_contract"]["selected_todo"]["todo_id"] == todo_id
    assert not list(runtime_root.rglob("decisions/*.json"))
    assert len(_spend_run_rows(runtime_root, goal_id)) == 0

    # 2. Generic-CLI adapter schema gate refuses incompatible v0 handoff before starting host or journaling.
    marker_name = "vt-dh-01-marker.txt"
    marker_value = "vt-dh-01-step-1"
    observed_path = tmp_path / "observed-host-request.json"
    calls_path = tmp_path / "host-calls.txt"
    adapter_cmd = _write_generic_host_adapter(
        tmp_path / "vt_host_adapter.py",
        marker_name=marker_name,
        marker_value=marker_value,
        observed_path=observed_path,
        calls_path=calls_path,
    )
    validator_cmd = [
        sys.executable,
        "-c",
        "import json, pathlib, sys; json.load(sys.stdin); "
        f"assert pathlib.Path({marker_name!r}).read_text(encoding='utf-8') == {marker_value!r}",
    ]
    run_once_base = (
        *base_args,
        "turn",
        "run-once",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--host",
        "generic-cli",
        "--execution-mode",
        "isolated-headless",
        "--project",
        str(project_dir),
        "--host-adapter-command-json",
        json.dumps(adapter_cmd),
        "--validation-command-json",
        json.dumps(validator_cmd),
        "--no-global-sync",
        "--timeout-seconds",
        "30",
    )
    rc_v0, refused_v0, _ = _run_json(
        *run_once_base,
        "--turn-instance-id",
        "vt-dh-01-turn-1",
        "--host-adapter-request-schema",
        "loopx_turn_host_request_v0",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_v0 != 0 and refused_v0["status"] == "unavailable", refused_v0
    assert not calls_path.exists()
    assert len(_spend_run_rows(runtime_root, goal_id)) == 0

    # 3. Compatible v1 wire handoff commits Turn, writes immutable capture, and spends exactly once.
    rc_run, committed, p_run = _run_json(
        *run_once_base,
        "--turn-instance-id",
        "vt-dh-01-turn-1",
        "--host-adapter-request-schema",
        "loopx_turn_host_request_v1",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_run == 0 and committed["status"] == "committed", (committed, p_run.stderr)
    assert committed["effects"]["host_invoked"] is True
    assert committed["effects"]["state_written"] is True
    assert committed["effects"]["quota_spent"] is True
    assert len(_spend_run_rows(runtime_root, goal_id)) == 1
    assert calls_path.read_text(encoding="utf-8").splitlines() == ["invoked"]

    observed = json.loads(observed_path.read_text(encoding="utf-8"))
    capture_ref = observed["detail_ref"]["captured_decision"]
    capture_path = Path(capture_ref["path"])
    original_capture_bytes = capture_path.read_bytes()
    capture_sha = str(capture_ref["sha256"])
    assert hashlib.sha256(original_capture_bytes).hexdigest() == capture_sha

    # 4. Mutating live Todo text does not alter the immutable decision capture; resume replays with zero effects.
    rc_upd, updated, p_upd = _run_json(
        *base_args,
        "todo",
        "update",
        "--goal-id",
        goal_id,
        "--todo-id",
        todo_id,
        "--agent-id",
        agent_id,
        "--text",
        original_text + " LIVE_DRIFT_AFTER_CAPTURE",
        "--task-lease-idempotency-key",
        str(lease["idempotency_key"]),
        "--task-lease-expected-version",
        str(lease["version"]),
        "--update-operation-id",
        "vt-dh-01-live-drift",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_upd == 0 and updated["ok"] is True, (updated, p_upd.stderr)

    rc_read, read_out, p_read = _run_json(
        *base_args,
        "quota",
        "context-read",
        "--capture-file",
        str(capture_path),
        "--capture-sha256",
        capture_sha,
        "--select",
        "/selected_todo/text",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_read == 0 and read_out["ok"] is True and read_out["eof"] is True, (read_out, p_read.stderr)
    selected = _decode_selected_values(read_out["content"])
    assert original_text in selected["/selected_todo/text"]
    assert "LIVE_DRIFT_AFTER_CAPTURE" not in selected["/selected_todo/text"]
    assert capture_path.read_bytes() == original_capture_bytes

    rc_rep, replayed, p_rep = _run_json(
        *run_once_base,
        "--resume-turn-key",
        str(committed["resume_turn_key"]),
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_rep == 0 and replayed["status"] == "committed", (replayed, p_rep.stderr)
    assert replayed["replayed"] is True
    assert not any(replayed["effects"].values())
    assert calls_path.read_text(encoding="utf-8").splitlines() == ["invoked"]
    assert len(_spend_run_rows(runtime_root, goal_id)) == 1

    # 5. File-capture routing via `--decision-output-root` writes a verified capture under the chosen root.
    custom_capture_root = tmp_path / "custom-decision-root"
    custom_capture_root.mkdir(mode=0o700)
    rc_file, file_view, p_file = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "auto",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--todo-id",
        todo_id,
        "--turn-instance-id",
        "vt-dh-01-file-route",
        "--decision-output-root",
        str(custom_capture_root),
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_file == 0 and file_view["ok"] is True, (file_view, p_file.stderr)
    ref_file = Path(str(file_view["reference_file"]))
    assert custom_capture_root.resolve() in ref_file.resolve().parents
    assert len(_spend_run_rows(runtime_root, goal_id)) == 1


def test_vt_decision_hb_02_heartbeat_receipt_commitment_upgrade_lease_epoch_and_identity(
    tmp_path: Path,
) -> None:
    """VT-DECISION-HB-02: Heartbeat receipt commitment, replay/upgrade idempotency, lease transfer epoch, and identity."""
    goal_id = "vt-dh-02"
    agent_a = "vt-agent-a"
    agent_b = "vt-agent-b"
    project_dir, home_dir, _registry, runtime_root, base_args = _bootstrap_goal(
        tmp_path, goal_id=goal_id, agents=(agent_a, agent_b)
    )
    log_path = runtime_root / "goals" / goal_id / "rollout-event-log.jsonl"

    todo_id = _add_todo(
        base_args,
        goal_id=goal_id,
        text="Validate heartbeat receipt commitment, upgrade idempotency, and lease takeover epoch.",
        cwd=project_dir,
        home_dir=home_dir,
    )
    lease_a = _claim_todo(
        base_args,
        goal_id=goal_id,
        todo_id=todo_id,
        agent_id=agent_a,
        lease_key="vt-dh-02-lease-a",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert int(lease_a["version"]) == 1

    # Bound admission on Turn 1 commits receipt; replay is byte-identical and preserves exact settlement_identity.
    turn_1 = "vt-dh-02-bound-turn"
    binding_a = (
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_a,
        "--todo-id",
        todo_id,
        "--turn-instance-id",
        turn_1,
    )
    rc_g1, guard1, p_g1 = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "off",
        *binding_a,
        "--available-capability",
        "filesystem_read",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_g1 == 0 and guard1["normal_delivery_allowed"] is True, (guard1, p_g1.stderr)
    assert guard1["heartbeat_receipt"]["status"] == "committed"
    identity_a = guard1["heartbeat_receipt"]["settlement_identity"]
    assert identity_a["goal_id"] == goal_id
    assert identity_a["agent_id"] == agent_a
    assert identity_a["todo_id"] == todo_id
    assert identity_a["turn_instance_id"] == turn_1
    log_after_g1 = log_path.read_bytes()

    rc_g2, guard2, p_g2 = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "off",
        *binding_a,
        "--available-capability",
        "filesystem_read",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_g2 == 0 and guard2["ok"] is True, (guard2, p_g2.stderr)
    assert guard2["heartbeat_receipt"]["status"] == "replayed"
    assert guard2["heartbeat_receipt"]["settlement_identity"] == identity_a
    assert log_path.read_bytes() == log_after_g1

    # 2. Atomic lease takeover/transfer bumps lease epoch (version 1 -> 2) and fences stale holder agent_a.
    rc_xfer, transferred, p_xfer = _run_json(
        *base_args,
        "task-lease",
        "transfer",
        "--goal-id",
        goal_id,
        "--todo-id",
        todo_id,
        "--owner",
        agent_a,
        "--idempotency-key",
        str(lease_a["idempotency_key"]),
        "--expected-version",
        str(lease_a["version"]),
        "--new-owner",
        agent_b,
        "--new-idempotency-key",
        "vt-dh-02-lease-b",
        "--ttl-seconds",
        "2700",
        "--transfer-claim",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_xfer == 0 and transferred["ok"] is True, (transferred, p_xfer.stderr)
    lease_b = transferred["lease"]
    assert lease_b["owner"] == agent_b
    assert int(lease_b["version"]) == int(lease_a["version"]) + 1

    # Stale holder agent_a attempting refresh-state with epoch 1 fails closed with zero spend.
    rc_stale, stale_out, _ = _run_json(
        *base_args,
        "refresh-state",
        *binding_a,
        "--classification",
        "validated_progress",
        "--delivery-batch-scale",
        "single_surface",
        "--delivery-outcome",
        "outcome_progress",
        "--delivery-boundary",
        "in_flight_continuation",
        "--task-lease-idempotency-key",
        str(lease_a["idempotency_key"]),
        "--task-lease-expected-version",
        str(lease_a["version"]),
        "--no-global-sync",
        "--suppress-external-sinks",
        "--settle-turn",
        "--settlement-receipt",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_stale != 0 and stale_out["ok"] is False, stale_out
    assert len(_spend_run_rows(runtime_root, goal_id)) == 0

    # 3. New lease holder agent_b admits and settles under epoch 2; exact replay preserves settlement_identity.
    turn_b = "vt-dh-02-takeover-turn"
    binding_b = (
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_b,
        "--todo-id",
        todo_id,
        "--turn-instance-id",
        turn_b,
    )
    rc_gb, guard_b, p_gb = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "off",
        *binding_b,
        "--available-capability",
        "filesystem_read",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_gb == 0 and guard_b["normal_delivery_allowed"] is True, (guard_b, p_gb.stderr)
    identity_b = guard_b["heartbeat_receipt"]["settlement_identity"]
    assert identity_b["agent_id"] == agent_b
    assert identity_b["effect_id"] != identity_a["effect_id"]

    settle_b_args = (
        *base_args,
        "refresh-state",
        *binding_b,
        "--classification",
        "validated_progress",
        "--delivery-batch-scale",
        "single_surface",
        "--delivery-outcome",
        "outcome_progress",
        "--delivery-boundary",
        "in_flight_continuation",
        "--task-lease-idempotency-key",
        str(lease_b["idempotency_key"]),
        "--task-lease-expected-version",
        str(lease_b["version"]),
        "--no-global-sync",
        "--suppress-external-sinks",
        "--settle-turn",
        "--settlement-receipt",
    )
    rc_s1, settled_b, p_s1 = _run_json(*settle_b_args, cwd=project_dir, home_dir=home_dir)
    assert rc_s1 == 0 and settled_b["settlement_progress"]["state"] == "settled", (settled_b, p_s1.stderr)
    assert settled_b["settlement_identity"] == identity_b
    assert len(_spend_run_rows(runtime_root, goal_id)) == 1

    rc_s2, replayed_b, p_s2 = _run_json(*settle_b_args, cwd=project_dir, home_dir=home_dir)
    assert rc_s2 == 0 and replayed_b["idempotent_replay"] is True, (replayed_b, p_s2.stderr)
    assert replayed_b["settlement_identity"] == identity_b
    assert len(_spend_run_rows(runtime_root, goal_id)) == 1

    # Upgrade path: injecting an identityless quota_should_run event for agent_b and re-entering with --todo-id upgrades once.
    upgrade_b_turn = "vt-dh-02-upgrade-b"
    identityless_event = {
        "schema_version": "loopx_rollout_event_v0",
        "event_id": "evt_vt_dh_02_identityless",
        "timestamp": "2026-01-01T00:00:00Z",
        "goal_id": goal_id,
        "event_kind": "quota_should_run",
        "agent_id": agent_b,
        "run_id": upgrade_b_turn,
        "status": "normal_run",
        "summary": "identityless pre-selection heartbeat receipt",
        "details": {"stall_observation": "not_applicable"},
    }
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(identityless_event) + "\n")

    rc_up1, up1, p_up1 = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "off",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_b,
        "--todo-id",
        todo_id,
        "--turn-instance-id",
        upgrade_b_turn,
        "--available-capability",
        "filesystem_read",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_up1 == 0 and up1["ok"] is True, (up1, p_up1.stderr)
    assert up1["heartbeat_receipt"]["status"] == "upgraded"
    up_identity = up1["heartbeat_receipt"]["settlement_identity"]
    assert up_identity["todo_id"] == todo_id and up_identity["turn_instance_id"] == upgrade_b_turn
    log_after_upgrade = log_path.read_bytes()

    rc_up2, up2, p_up2 = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "off",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_b,
        "--todo-id",
        todo_id,
        "--turn-instance-id",
        upgrade_b_turn,
        "--available-capability",
        "filesystem_read",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_up2 == 0 and up2["heartbeat_receipt"]["status"] == "replayed", (up2, p_up2.stderr)
    assert up2["heartbeat_receipt"]["settlement_identity"] == up_identity
    assert log_path.read_bytes() == log_after_upgrade


def test_vt_decision_hb_03_fail_closed_tampered_capture_corrupt_receipt_symlink_and_recovery(
    tmp_path: Path,
) -> None:
    """VT-DECISION-HB-03: Fail-closed tampered capture, symlink/traversal/FIFO, corrupt receipt, and recovery."""
    goal_id = "vt-dh-03"
    agent_id = "vt-agent"
    project_dir, home_dir, registry_path, runtime_root, base_args = _bootstrap_goal(
        tmp_path, goal_id=goal_id, agents=(agent_id,)
    )
    todo_id = _add_todo(
        base_args,
        goal_id=goal_id,
        text="Verify fail-closed capture tampering, symlink boundaries, and unsettled recovery.",
        cwd=project_dir,
        home_dir=home_dir,
    )
    lease = _claim_todo(
        base_args,
        goal_id=goal_id,
        todo_id=todo_id,
        agent_id=agent_id,
        lease_key="vt-dh-03-lease",
        cwd=project_dir,
        home_dir=home_dir,
    )

    # 1. Fail-closed tampered capture, digest mismatch, symlink, and traversal rejection on context-read.
    capture_root = tmp_path / "captures"
    capture_root.mkdir(mode=0o700)
    turn_1 = "vt-dh-03-turn-1"
    binding_1 = (
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--todo-id",
        todo_id,
        "--turn-instance-id",
        turn_1,
    )
    rc_g1, guard1, p_g1 = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "auto",
        *binding_1,
        "--decision-output-root",
        str(capture_root),
        "--available-capability",
        "filesystem_read",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_g1 == 0 and guard1["ok"] is True, (guard1, p_g1.stderr)
    ref_meta = json.loads(Path(str(guard1["recovery"]["reference_file"])).read_text(encoding="utf-8"))
    capture_path = Path(str(ref_meta["path"]))
    capture_sha = str(ref_meta["sha256"])
    original_bytes = capture_path.read_bytes()

    # 1a. Mismatched sha256 fails closed.
    rc_bad_sha, bad_sha_out, _ = _run_json(
        *base_args,
        "quota",
        "context-read",
        "--capture-file",
        str(capture_path),
        "--capture-sha256",
        "0" * 64,
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_bad_sha != 0 and bad_sha_out["ok"] is False and "content" not in bad_sha_out

    # 1b. Tampered capture bytes fail closed against original digest.
    capture_path.write_bytes(original_bytes + b" ")
    try:
        rc_tamper, tamper_out, _ = _run_json(
            *base_args,
            "quota",
            "context-read",
            "--capture-file",
            str(capture_path),
            "--capture-sha256",
            capture_sha,
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_tamper != 0 and tamper_out["ok"] is False and "content" not in tamper_out
    finally:
        capture_path.write_bytes(original_bytes)

    # 1c. Symlinked capture, symlinked reference-file, and reference pointing to a symlink all fail closed.
    symlink_path = capture_root / "capture-symlink.json"
    symlink_path.symlink_to(capture_path)
    rc_sym, sym_out, _ = _run_json(
        *base_args,
        "quota",
        "context-read",
        "--capture-file",
        str(symlink_path),
        "--capture-sha256",
        capture_sha,
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_sym != 0 and sym_out["ok"] is False and "content" not in sym_out

    ref_symlink = capture_root / "ref-symlink.json"
    ref_symlink.symlink_to(Path(str(guard1["recovery"]["reference_file"])))
    rc_ref_sym, ref_sym_out, _ = _run_json(
        *base_args,
        "quota",
        "context-read",
        "--reference-file",
        str(ref_symlink),
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_ref_sym != 0 and ref_sym_out["ok"] is False and "content" not in ref_sym_out

    ref_to_symlink = capture_root / "ref-to-symlink.reader.json"
    ref_to_symlink.write_text(
        json.dumps(
            {
                "schema_version": "context_capture_read_reference_v1",
                "path": str(symlink_path),
                "sha256": capture_sha,
            }
        ),
        encoding="utf-8",
    )
    ref_to_symlink.chmod(0o600)
    rc_rts, rts_out, _ = _run_json(
        *base_args,
        "quota",
        "context-read",
        "--reference-file",
        str(ref_to_symlink),
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_rts != 0 and rts_out["ok"] is False and "content" not in rts_out

    # 2. Missing-binding / unsettled prior-turn recovery blocks fresh Turn until Turn 1 spend is settled.
    rc_ref, refreshed, p_ref = _run_json(
        *base_args,
        "refresh-state",
        *binding_1,
        "--classification",
        "validated_progress",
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
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_ref == 0 and refreshed["settlement_progress"]["state"] == "spend_required", (refreshed, p_ref.stderr)
    owed_command = str(refreshed["settlement_owed"]["command"])

    rc_block, blocked, p_block = _run_json(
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
        "vt-dh-03-fresh-turn-2",
        "--available-capability",
        "filesystem_read",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_block == 0 and blocked["normal_delivery_allowed"] is False, (blocked, p_block.stderr)
    assert blocked["effective_action"] == "unsettled_host_turn_recovery"

    # Settle owed spend so Turn 1 clears cleanly.
    spend_args = _extract_cli_args(owed_command, registry_path=registry_path, runtime_root=runtime_root)
    rc_sp, spent, p_sp = _run_json(*spend_args, cwd=project_dir, home_dir=home_dir)
    assert rc_sp == 0 and spent["settlement_progress"]["state"] == "settled", (spent, p_sp.stderr)
    assert len(_spend_run_rows(runtime_root, goal_id)) == 1

    # 3. Corrupted heartbeat receipt (effect_id without todo_id) fails closed with blocked_health & no mutation.
    log_path = runtime_root / "goals" / goal_id / "rollout-event-log.jsonl"
    corrupt_turn = "vt-dh-03-corrupt-receipt"
    corrupt_event = {
        "schema_version": "loopx_rollout_event_v0",
        "event_id": "evt_vt_dh_03_corrupt",
        "timestamp": "2026-01-01T00:00:01Z",
        "goal_id": goal_id,
        "event_kind": "quota_should_run",
        "agent_id": agent_id,
        "run_id": corrupt_turn,
        "status": "normal_run",
        "summary": "corrupt receipt carrying effect_id without todo_id",
        "details": {
            "stall_observation": "not_applicable",
            "settlement_effect_id": f"{goal_id}:{agent_id}:{todo_id}:{corrupt_turn}",
        },
    }
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(corrupt_event) + "\n")
    before_corrupt = log_path.read_bytes()

    rc_corrupt, corrupt_out, _ = _run_json(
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
        "--todo-id",
        todo_id,
        "--turn-instance-id",
        corrupt_turn,
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_corrupt != 0 and corrupt_out.get("state") == "blocked_health", corrupt_out
    assert log_path.read_bytes() == before_corrupt
    assert len(_spend_run_rows(runtime_root, goal_id)) == 1

    # 4. Failed Turn retry rejects tampered, missing, and FIFO decision captures before host dispatch.
    retry_goal = "vt-dh-03-retry"
    r_proj, r_home, _r_reg, r_rt, r_base = _bootstrap_goal(
        tmp_path / "retry-lane", goal_id=retry_goal, agents=(agent_id,)
    )
    r_todo = _add_todo(
        r_base, goal_id=retry_goal, text="Verify failed-turn capture tampering fence.", cwd=r_proj, home_dir=r_home
    )
    _claim_todo(
        r_base,
        goal_id=retry_goal,
        todo_id=r_todo,
        agent_id=agent_id,
        lease_key="vt-dh-03-retry-lease",
        cwd=r_proj,
        home_dir=r_home,
    )
    r_obs = tmp_path / "retry-lane" / "observed.json"
    r_calls = tmp_path / "retry-lane" / "calls.txt"
    r_adapter = _write_generic_host_adapter(
        tmp_path / "retry-lane" / "adapter.py",
        marker_name="retry-marker.txt",
        marker_value="retry-ok",
        observed_path=r_obs,
        calls_path=r_calls,
        fail_first_attempt=True,
    )
    r_validator = [
        sys.executable,
        "-c",
        "import json, pathlib, sys; json.load(sys.stdin); "
        "assert pathlib.Path('retry-marker.txt').read_text(encoding='utf-8') == 'retry-ok'",
    ]
    r_run_base = (
        *r_base,
        "turn",
        "run-once",
        "--goal-id",
        retry_goal,
        "--agent-id",
        agent_id,
        "--host",
        "generic-cli",
        "--host-adapter-request-schema",
        "loopx_turn_host_request_v1",
        "--execution-mode",
        "isolated-headless",
        "--project",
        str(r_proj),
        "--host-adapter-command-json",
        json.dumps(r_adapter),
        "--validation-command-json",
        json.dumps(r_validator),
        "--no-global-sync",
        "--timeout-seconds",
        "20",
    )
    rc_fail1, failed1, _ = _run_json(
        *r_run_base,
        "--turn-instance-id",
        "vt-dh-03-fail-1",
        "--execute",
        cwd=r_proj,
        home_dir=r_home,
    )
    assert rc_fail1 != 0 and failed1["status"] == "failed", failed1
    assert r_calls.read_text(encoding="utf-8").splitlines() == ["invoked"]
    r_turn_key = str(failed1["resume_turn_key"])
    r_cap_path = Path(json.loads(r_obs.read_text(encoding="utf-8"))["detail_ref"]["captured_decision"]["path"])
    r_cap_bytes = r_cap_path.read_bytes()
    retry_cmd = (*r_run_base, "--resume-turn-key", r_turn_key, "--retry-failed-turn", "--execute")

    # Tampered capture, missing capture, and FIFO capture all fail closed without re-invoking host.
    r_cap_path.write_bytes(r_cap_bytes + b" ")
    rc_t, _, _ = _run_json(*retry_cmd, cwd=r_proj, home_dir=r_home)
    assert rc_t != 0
    assert r_calls.read_text(encoding="utf-8").splitlines() == ["invoked"]

    r_cap_path.unlink()
    rc_m, _, _ = _run_json(*retry_cmd, cwd=r_proj, home_dir=r_home)
    assert rc_m != 0
    assert r_calls.read_text(encoding="utf-8").splitlines() == ["invoked"]

    if hasattr(os, "mkfifo"):
        os.mkfifo(r_cap_path, 0o600)
        try:
            rc_fifo, fifo_out, _ = _run_json(*retry_cmd, cwd=r_proj, home_dir=r_home, timeout=15)
            assert rc_fifo != 0 and "regular file" in str(fifo_out.get("error", "")), fifo_out
            assert r_calls.read_text(encoding="utf-8").splitlines() == ["invoked"]
        finally:
            r_cap_path.unlink()

    # Restoring exact original capture bytes with owner-only permissions allows retry to commit cleanly.
    r_cap_path.write_bytes(r_cap_bytes)
    if os.name == "posix":
        r_cap_path.chmod(0o600)
    rc_ok, recovered, p_ok = _run_json(*retry_cmd, cwd=r_proj, home_dir=r_home)
    assert rc_ok == 0 and recovered["status"] == "committed", (recovered, p_ok.stderr)
    assert len(r_calls.read_text(encoding="utf-8").splitlines()) == 2
    assert len(_spend_run_rows(r_rt, retry_goal)) == 1


def test_vt_decision_hb_04_heartbeat_prequota_non_spend_diagnostics_and_file_sqlite_parity(
    tmp_path: Path,
) -> None:
    """VT-DECISION-HB-04: heartbeat-prequota non-spend diagnostics and File vs SQLite parity."""
    agent_id = "vt-agent"
    summaries: dict[str, dict[str, Any]] = {}

    for provider in ("file", "sqlite"):
        goal_id = f"vt-dh-04-{provider}"
        lane_root = tmp_path / f"lane-{provider}"
        project_dir, home_dir, _registry, runtime_root, base_args = _bootstrap_goal(
            lane_root, goal_id=goal_id, agents=(agent_id,), provider=provider
        )
        todo_id = _add_todo(
            base_args,
            goal_id=goal_id,
            text="Verify heartbeat-prequota diagnostics and File vs SQLite parity.",
            cwd=project_dir,
            home_dir=home_dir,
        )
        lease = _claim_todo(
            base_args,
            goal_id=goal_id,
            todo_id=todo_id,
            agent_id=agent_id,
            lease_key=f"vt-dh-04-lease-{provider}",
            cwd=project_dir,
            home_dir=home_dir,
        )

        # 1. `heartbeat-prequota` JSON diagnostics stay strictly non-spend and leave rollout log clean.
        rc_pre, pre_json, p_pre = _run_json(
            *base_args,
            "heartbeat-prequota",
            "--goal-id",
            goal_id,
            "--agent-id",
            agent_id,
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_pre == 0 and pre_json["ok"] is True, (pre_json, p_pre.stderr)
        assert pre_json["schema_version"] == "heartbeat_pre_quota_v0"
        assert pre_json["goal_id"] == goal_id
        assert pre_json["agent_id"] == agent_id
        assert pre_json["quota_spend_required"] is False
        assert pre_json["continue_to_quota"] is True
        assert "acknowledged_pr_reviews" in pre_json["checks"]
        assert "pr_dependencies" in pre_json["checks"]
        assert isinstance(pre_json["turn_start_capability_hook_dispatch"], dict)
        assert len(_spend_run_rows(runtime_root, goal_id)) == 0
        assert not any(
            ev.get("event_kind") == "quota_should_run"
            for ev in _read_rollout_events(runtime_root, goal_id)
        )

        # 2. Markdown rendering exposes non-spend diagnostics without side effects.
        proc_md = _run_cli(
            *base_args,
            "--format",
            "markdown",
            "heartbeat-prequota",
            "--goal-id",
            goal_id,
            "--agent-id",
            agent_id,
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert proc_md.returncode == 0, proc_md.stderr
        assert "quota_spend_required: `False`" in proc_md.stdout
        assert "continue_to_quota: `True`" in proc_md.stdout
        assert len(_spend_run_rows(runtime_root, goal_id)) == 0

        # 3. Full guard capture -> context-read -> settlement -> settled replay matches across File and SQLite.
        turn_id = "vt-dh-04-turn-1"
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
            "auto",
            *binding,
            "--available-capability",
            "filesystem_read",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_g == 0 and guard["ok"] is True, (guard, p_g.stderr)
        ref_meta = json.loads(Path(str(guard["recovery"]["reference_file"])).read_text(encoding="utf-8"))
        rc_cr, cr_out, p_cr = _run_json(
            *base_args,
            "quota",
            "context-read",
            "--capture-file",
            str(ref_meta["path"]),
            "--capture-sha256",
            str(ref_meta["sha256"]),
            "--select",
            "/selected_todo/todo_id",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_cr == 0 and cr_out["ok"] is True, (cr_out, p_cr.stderr)
        assert _decode_selected_values(cr_out["content"])["/selected_todo/todo_id"] == todo_id

        rc_st, settled, p_st = _run_json(
            *base_args,
            "refresh-state",
            *binding,
            "--classification",
            "validated_progress",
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
            "--settle-turn",
            "--settlement-receipt",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_st == 0 and settled["settlement_progress"]["state"] == "settled", (settled, p_st.stderr)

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

        summaries[provider] = {
            "prequota_schema": pre_json["schema_version"],
            "prequota_degraded": pre_json["degraded"],
            "prequota_spend_required": pre_json["quota_spend_required"],
            "prequota_continue": pre_json["continue_to_quota"],
            "prequota_check_keys": sorted(pre_json["checks"].keys()),
            "guard_mode": guard.get("mode"),
            "settled_state": settled["settlement_progress"]["state"],
            "after_action": after.get("effective_action"),
            "after_receipt_status": after["heartbeat_receipt"]["status"],
            "spend_count": len(_spend_run_rows(runtime_root, goal_id)),
        }

    assert summaries["file"] == summaries["sqlite"], summaries
    assert summaries["sqlite"]["spend_count"] == 1
