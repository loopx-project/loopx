"""Next-generation rewrite-portable black-box VerifyTree suite for Stage-then-Swap & Semantic Fold Hooks (Wave 13).

Exercises external caller-visible CLI contracts ONLY via subprocess invocations of
`LOOPX_VERIFY_BIN` (defaulting to `[sys.executable, "-m", "loopx.entrypoint"]`),
inspecting public JSON stdout envelopes, exit codes, and durable filesystem state.

Covers the four core Stage-then-Swap, Quiet-Turn, and Semantic Fold invariants:
- VT-STAGE-FOLD-01: Stage-then-Swap EpochReset & Quiet-Turn end-to-end lifecycle
  (default-off baseline, zero-mutation preview/plan, atomic swap on validated
  completion, deterministic replay even with altered prefetch config, Quiet-Turn
  baseline -> zero-tax skip -> replay -> state-change unblock).
- VT-STAGE-FOLD-02: Semantic task-unit fold & hook contracts
  (`quota receipt --include-settlement` default-off & verified readback,
  `FoldToReceipt` vs same-session `KeepRaw` preservation, compact verified receipt
  replacement on Todo completion with parent-prefix immutability, and public
  `quota context-hook` anchor/fold/replay boundaries).
- VT-STAGE-FOLD-03: Fail-closed negative & recovery cases (tampered/mismatched
  stage source digest, failing/disallowed prefetch commands, partial nonzero-offset
  tail page, failed host turn not committing quiet state, malformed/non-quiescent
  hook inputs, and single-store File-sidecar crash recovery from SQLite).
- VT-STAGE-FOLD-04: File vs SQLite storage-authority parity across Stage-then-Swap
  EpochReset, Quiet-Turn skip/replay, and Semantic-Unit fold/KeepRaw lifecycles.

Zero internal `loopx.*` imports, zero monkeypatches, and zero internal helper
assertions so the exact suite can run unchanged against a next-gen rewrite
(TypeScript, Rust, or Go).
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shlex
import sqlite3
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
        "LOOPX_TURN_KEY",
        "LOOPX_TURN_KEY_ID",
        "LOOPX_CONTEXT_DELIVERY",
        "LOOPX_EXECUTION_MODE",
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
    stdin_text: str | None = None,
    timeout: int = 60,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*_cli_executable(), *args],
        cwd=cwd,
        env=_isolated_env(home_dir, extra=extra_env),
        input=stdin_text,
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
    stdin_text: str | None = None,
    timeout: int = 60,
) -> tuple[int, dict[str, Any], subprocess.CompletedProcess[str]]:
    proc = _run_cli(
        "--format",
        "json",
        *args,
        cwd=cwd,
        home_dir=home_dir,
        extra_env=extra_env,
        stdin_text=stdin_text,
        timeout=timeout,
    )
    raw = proc.stdout.strip()
    assert raw, f"expected JSON stdout (rc={proc.returncode}), stderr={proc.stderr!r}"
    payload = json.loads(raw)
    assert isinstance(payload, dict)
    return proc.returncode, payload, proc


def _turn_journal_path(runtime_root: Path, goal_id: str, turn_key: str) -> Path:
    digest = turn_key.removeprefix("sha256:")
    return runtime_root / "goals" / goal_id / "turns" / f"{digest}.json"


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


def _write_json_capture(path: Path, payload: dict[str, Any]) -> tuple[str, int]:
    raw = json.dumps(payload, separators=(",", ":"))
    path.write_text(raw, encoding="utf-8")
    raw_bytes = raw.encode("utf-8")
    return hashlib.sha256(raw_bytes).hexdigest(), len(raw_bytes)


def _bootstrap_goal(
    root: Path,
    *,
    goal_id: str,
    agent_id: str = "vt-worker",
    provider: str = "sqlite",
    quota_compute: str = "6",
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

    rc_boot, boot, p_boot = _run_json(
        "--runtime-root",
        str(runtime_root),
        "bootstrap",
        "--project",
        str(project_dir),
        "--goal-id",
        goal_id,
        "--objective",
        "VerifyTree Stage-then-Swap, Quiet-Turn, and Semantic Fold contract",
        "--no-global-sync",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_boot == 0, (boot, p_boot.stderr)
    assert boot["storage_selection"]["provider"] == provider, boot

    base_args = ("--registry", str(registry_path), "--runtime-root", str(runtime_root))
    rc_cfg, cfg, p_cfg = _run_json(
        *base_args,
        "configure-goal",
        "--goal-id",
        goal_id,
        "--quota-compute",
        quota_compute,
        "--agent-model",
        "peer_v1",
        "--registered-agent",
        agent_id,
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_cfg == 0 and cfg["ok"] is True, (cfg, p_cfg.stderr)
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
    priority: str = "P1",
) -> tuple[str, dict[str, Any]]:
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
        priority,
        "--action-kind",
        "validate",
        "--required-capability",
        "filesystem_read",
        "--execute",
        cwd=cwd,
        home_dir=home_dir,
    )
    assert rc_add == 0 and added["ok"] is True, (added, p_add.stderr)
    todo_id = str(added["todo_id"])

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
    return todo_id, dict(claimed.get("lease") or {})


def _add_idle_monitor(
    base_args: tuple[str, ...],
    *,
    goal_id: str,
    agent_id: str,
    cwd: Path,
    home_dir: Path,
) -> str:
    rc_mon, mon, p_mon = _run_json(
        *base_args,
        "todo",
        "add",
        "--goal-id",
        goal_id,
        "--role",
        "agent",
        "--task-class",
        "continuous_monitor",
        "--text",
        "Observe public fixture quietly until next due window.",
        "--target-key",
        "quiet-public-target",
        "--cadence",
        "1h",
        "--next-due-at",
        "2099-01-01T00:00:00+00:00",
        "--watch-only",
        "--execute",
        cwd=cwd,
        home_dir=home_dir,
    )
    assert rc_mon == 0 and mon["ok"] is True, (mon, p_mon.stderr)
    mon_id = str(mon["todo_id"])
    rc_mclaim, mclaim, p_mclaim = _run_json(
        *base_args,
        "todo",
        "claim",
        "--goal-id",
        goal_id,
        "--todo-id",
        mon_id,
        "--agent-id",
        agent_id,
        "--claimed-by",
        agent_id,
        "--task-lease-idempotency-key",
        f"lease-{mon_id}",
        cwd=cwd,
        home_dir=home_dir,
    )
    assert rc_mclaim == 0 and mclaim["ok"] is True, (mclaim, p_mclaim.stderr)
    return mon_id


def _write_generic_host_and_validator(root: Path, seen_log: Path) -> tuple[Path, Path]:
    runner = root / "vt_generic_host.py"
    runner.write_text(
        f"""#!{sys.executable}
import json
import os
import pathlib
import sys

raw = sys.stdin.read()
request = json.loads(raw)
log_path = pathlib.Path({str(seen_log)!r})
rows = json.loads(log_path.read_text(encoding="utf-8")) if log_path.is_file() else []
rows.append({{
    "turn_key": request.get("turn_key"),
    "stdin_bytes": len(raw.encode("utf-8")),
    "epoch_prefetch": request.get("epoch_prefetch"),
    "exploratory_context": request.get("exploratory_context"),
}})
log_path.write_text(json.dumps(rows), encoding="utf-8")

if os.environ.get("VT_HOST_FAIL") == "1":
    sys.stderr.write("injected host execution failure\\n")
    raise SystemExit(2)

result_kind = os.environ.get("VT_HOST_RESULT_KIND", "validated_progress")
is_complete = result_kind == "validated_completion"
result = {{
    "schema_version": "loopx_turn_result_v0",
    "turn_key": request["turn_key"],
    "result_kind": result_kind,
    "completed_phases": ["host_execute", "typed_result"],
    "classification": "vt_stage_swap",
    "recommended_action": "continue next verified step",
    "next_action": "continue next verified step",
    "delivery_batch_scale": "single_surface",
    "delivery_outcome": "primary_goal_outcome" if is_complete else "outcome_progress",
    "vision_unchanged_reason": "VerifyTree fixture objective unchanged.",
    "summary": "VerifyTree generic host completed bounded work.",
    "work_evidence": ["artifact:vt-stage-swap"],
    "validation_evidence": ["check:vt-validator"],
}}
sys.stdout.write(json.dumps(result) + "\\n")
""",
        encoding="utf-8",
    )
    runner.chmod(0o755)

    validator = root / "vt_validator.sh"
    validator.write_text("#!/bin/sh\ncat >/dev/null\n", encoding="utf-8")
    validator.chmod(0o755)
    return runner, validator


def _write_fake_codex_oar_bin(path: Path, *, capture_log: Path) -> Path:
    """Create a hermetic fake `codex` binary speaking OAR's JSON-RPC `app-server` protocol."""
    path.write_text(
        f"""#!{sys.executable}
import json
import os
import pathlib
import re
import sys

args = sys.argv[1:]
if "--version" in args:
    print("codex-cli 0.169.1", flush=True)
    raise SystemExit(0)
if "app-server" in args and "--help" in args:
    print("Usage: codex app-server [OPTIONS]", flush=True)
    raise SystemExit(0)


def _send(payload):
    sys.stdout.write(json.dumps(payload) + "\\n")
    sys.stdout.flush()


thread_id = os.environ.get("VT_CODEX_THREAD_ID", "vt-oar-fold-session-1")
open_method = ""
for raw in sys.stdin:
    line = raw.strip()
    if not line:
        continue
    msg = json.loads(line)
    method = msg.get("method")
    req_id = msg.get("id")
    params = msg.get("params") or {{}}
    if method == "initialize":
        _send({{"id": req_id, "result": {{"userAgent": "codex-cli/0.169.1"}}}})
    elif method == "initialized":
        continue
    elif method in ("thread/start", "thread/resume"):
        open_method = method
        thread_id = params.get("threadId") or thread_id
        _send({{
            "id": req_id,
            "result": {{
                "thread": {{"id": thread_id, "cwd": params.get("cwd") or os.getcwd(), "turns": []}},
                "model": params.get("model") or "vt-oar-model",
                "approvalPolicy": "never",
                "sandbox": {{"type": "readOnly"}},
            }},
        }})
    elif method in ("thread/settings/update", "thread/name/set"):
        _send({{"id": req_id, "result": {{}}}})
    elif method == "turn/start":
        prompt = "".join(
            part.get("text", "")
            for part in (params.get("input") or [])
            if isinstance(part, dict)
        )
        _send({{"id": req_id, "result": {{"turn": {{"id": "turn-1", "status": "inProgress", "items": [], "error": None}}}}}})
        _send({{"method": "turn/started", "params": {{"threadId": thread_id, "turn": {{"id": "turn-1", "status": "inProgress", "items": [], "error": None}}}}}})
        match = re.search(r'"turn_key":"([^"]+)"', prompt)
        assert match is not None
        turn_key = match.group(1)
        capture = pathlib.Path({str(capture_log)!r})
        rows = json.loads(capture.read_text(encoding="utf-8")) if capture.is_file() else []
        rows.append({{
            "turn_key": turn_key,
            "open_method": open_method,
            "thread_id": thread_id,
            "stdin_bytes": len(prompt.encode("utf-8")),
            "prompt": prompt,
        }})
        capture.write_text(json.dumps(rows), encoding="utf-8")
        result_kind = os.environ.get("VT_CODEX_RESULT_KIND", "validated_progress")
        is_complete = result_kind == "validated_completion"
        result = {{
            "schema_version": "loopx_turn_result_v0",
            "turn_key": turn_key,
            "result_kind": result_kind,
            "completed_phases": ["host_execute", "typed_result"],
            "classification": "vt_semantic_fold",
            "recommended_action": "continue next todo" if is_complete else "keep working",
            "next_action": "continue next todo" if is_complete else "keep working",
            "delivery_batch_scale": "implementation",
            "delivery_outcome": "primary_goal_outcome" if is_complete else "outcome_progress",
            "vision_unchanged_reason": "VerifyTree objective remains unchanged.",
            "summary": f"Codex fixture finished with {{result_kind}}.",
            "work_evidence": ["artifact:vt-semantic-fold"],
            "validation_evidence": ["check:vt-semantic-fold"],
        }}
        _send({{"method": "item/completed", "params": {{"threadId": thread_id, "turnId": "turn-1", "item": {{"id": "msg-1", "type": "agentMessage", "phase": "final_answer", "text": json.dumps(result)}}}}}})
        _send({{"method": "turn/completed", "params": {{"threadId": thread_id, "turn": {{"id": "turn-1", "status": "completed", "items": [], "error": None}}}}}})
    elif req_id is not None:
        _send({{"id": req_id, "result": {{}}}})
""",
        encoding="utf-8",
    )
    path.chmod(0o755)
    return path


def _context_read_argv(capture_file: Path, capture_sha: str, *extra: str) -> list[str]:
    return [
        *_cli_executable(),
        "--format",
        "json",
        "quota",
        "context-read",
        "--capture-file",
        str(capture_file),
        "--capture-sha256",
        capture_sha,
        *extra,
    ]


def test_vt_stage_fold_01_stage_then_swap_quiet_turn_lifecycle(tmp_path: Path) -> None:
    """VT-STAGE-FOLD-01: Default-off, preview safety, Quiet-Turn lifecycle, Stage-then-Swap EpochReset, and replay."""
    goal_id = "vt-stage-fold-01"
    agent_id = "vt-worker"
    project_dir, home_dir, _registry, runtime_root, base_args = _bootstrap_goal(
        tmp_path, goal_id=goal_id, agent_id=agent_id, provider="sqlite"
    )
    _add_idle_monitor(base_args, goal_id=goal_id, agent_id=agent_id, cwd=project_dir, home_dir=home_dir)
    seen_log = tmp_path / "host_seen.json"
    runner, validator = _write_generic_host_and_validator(tmp_path, seen_log)
    goal_root = runtime_root / "goals" / goal_id

    common_turn = (
        *base_args,
        "turn",
        "run-once",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--host",
        "generic-cli",
        "--project",
        str(project_dir),
        "--available-capability",
        "filesystem_read",
        "--host-adapter-request-schema",
        "loopx_turn_host_request_v1",
        "--host-adapter-command-json",
        json.dumps([sys.executable, str(runner)]),
        "--validation-command-json",
        json.dumps([str(validator)]),
        "--no-global-sync",
    )

    # 1. Quiet-Turn lifecycle on idle non-due monitor: default-off refuses -> baseline -> zero-tax skip -> replay.
    rc_wait_off, wait_off, _ = _run_json(
        *common_turn,
        "--turn-instance-id",
        "vt-sf-01-wait-off",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_wait_off == 1 and wait_off.get("ok") is False
    assert "LoopX Turn route is not host executable" in str(wait_off.get("error") or wait_off.get("reason"))
    assert not seen_log.exists()

    rc_base, base_out, p_base = _run_json(
        *common_turn,
        "--turn-instance-id",
        "vt-sf-01-wait-base",
        "--quiet-turn",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_base == 0 and base_out["status"] == "stopped", (base_out, p_base.stderr)
    assert base_out["quota_slot_spend_count"] == 0
    assert base_out["effects"]["host_invoked"] is False
    assert base_out["quiet_turn"]["skipped"] is False

    rc_skip, skip_out, p_skip = _run_json(
        *common_turn,
        "--turn-instance-id",
        "vt-sf-01-wait-skip",
        "--quiet-turn",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_skip == 0 and skip_out["status"] == "skipped", (skip_out, p_skip.stderr)
    assert skip_out["replayed"] is False
    assert skip_out["quota_slot_spend_count"] == 0
    assert skip_out["effects"]["host_invoked"] is False
    assert skip_out["quiet_turn"]["skipped"] is True
    assert skip_out["quiet_turn"]["zero_tax"] is True
    assert not seen_log.exists()

    skip_turn_key = str(skip_out["resume_turn_key"])
    skip_file = goal_root / "quiet_turn" / "skips" / f"{hashlib.sha256(skip_turn_key.encode('utf-8')).hexdigest()}.json"
    assert skip_file.is_file()
    skip_bytes = skip_file.read_bytes()

    rc_skip_rep, skip_rep, p_skip_rep = _run_json(
        *common_turn,
        "--turn-instance-id",
        "vt-sf-01-wait-skip",
        "--quiet-turn",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_skip_rep == 0 and skip_rep["status"] == "skipped" and skip_rep["replayed"] is True, (skip_rep, p_skip_rep.stderr)
    assert skip_rep["quiet_turn"]["replayed"] is True
    assert skip_file.read_bytes() == skip_bytes
    assert len(_spend_run_rows(runtime_root, goal_id)) == 0

    # 2. Adding a real actionable Todo breaks the quiet window; dry-run preview performs zero mutation.
    _add_and_claim_todo(
        base_args,
        goal_id=goal_id,
        agent_id=agent_id,
        text="Execute Stage-then-Swap EpochReset after unblocking quiet turn.",
        lease_key="vt-sf-01-lease-1",
        cwd=project_dir,
        home_dir=home_dir,
    )
    capture_file = tmp_path / "stage_capture.json"
    capture_payload = {
        "ok": True,
        "summary": {"next_probe": "verify solver parity", "blocker_count": 0},
        "exploratory_history": [
            {"turn": idx, "log": f"verbose exploratory tool output row {idx} " * 5}
            for idx in range(70)
        ],
    }
    capture_sha, baseline_bytes = _write_json_capture(capture_file, capture_payload)
    assert baseline_bytes > 10_000

    epoch_cfg = {
        "enabled": True,
        "initiator": "turn_driver",
        "context_epoch": "epoch-vt-01",
        "prefetch_command": _context_read_argv(capture_file, capture_sha, "--select", "/summary"),
        "timeout_ms": 15000,
        "max_output_bytes": 4096,
        "reclaimed_turns": 24,
        "dropped_failures": 1,
        "failure_facts": ["prior solver run failed exit=1 before fix"],
        "open_obligations": ["preserve regression parity"],
        "source_ref": {"path": str(capture_file), "sha256": capture_sha},
        "baseline_bytes": baseline_bytes,
    }

    rc_prev, preview, p_prev = _run_json(
        *common_turn,
        "--turn-instance-id",
        "vt-sf-01-preview",
        "--epoch-prefetch-json",
        json.dumps(epoch_cfg),
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_prev == 0 and preview["dry_run"] is True, (preview, p_prev.stderr)
    assert not seen_log.exists()
    assert not (goal_root / "turn_prefetch").exists()
    assert len(_spend_run_rows(runtime_root, goal_id)) == 0

    # 3. Default-off execution (with --quiet-turn unblocked) commits cleanly without epoch_prefetch drift.
    rc_off, off_out, p_off = _run_json(
        *common_turn,
        "--turn-instance-id",
        "vt-sf-01-default-off",
        "--quiet-turn",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_off == 0 and off_out["status"] == "committed", (off_out, p_off.stderr)
    assert "epoch_prefetch" not in off_out
    assert off_out["quiet_turn"]["skipped"] is False
    assert off_out["quiet_turn"]["quiet_noop_allowed"] is False
    seen_after_off = json.loads(seen_log.read_text(encoding="utf-8"))
    assert len(seen_after_off) == 1 and seen_after_off[0]["epoch_prefetch"] is None

    # 4. Stage-then-Swap EpochReset commits atomically, persists File + SQLite, and shrinks context.
    rc_swap, swap_out, p_swap = _run_json(
        *common_turn,
        "--turn-instance-id",
        "vt-sf-01-epoch-reset",
        "--epoch-prefetch-json",
        json.dumps(epoch_cfg),
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_swap == 0 and swap_out["status"] == "committed", (swap_out, p_swap.stderr)
    assert swap_out["replayed"] is False
    ep = swap_out["epoch_prefetch"]
    assert ep["operator"] == "EpochReset"
    assert ep["trust_level"] == "tool"
    assert ep["exit_code"] == 0
    assert ep["round_trips_saved"] == 1
    assert ep["bytes_saved"] > 0
    assert ep["amortized_net_savings_tokens"] > 0
    assert "[Stage-then-Swap EpochReset Receipt | trust=tool]" in ep["hydrated_text"]
    assert "verify solver parity" in ep["hydrated_text"]
    assert "preserve regression parity" in ep["hydrated_text"]
    assert ep["replayed"] is False

    turn_key = str(swap_out["resume_turn_key"])
    journal = json.loads(_turn_journal_path(runtime_root, goal_id, turn_key).read_text(encoding="utf-8"))
    assert journal["epoch_prefetch"]["receipt_sha256"] == ep["receipt_sha256"]
    assert len(list((goal_root / "turn_prefetch").glob("*.json"))) == 1
    with closing(sqlite3.connect(goal_root / "turn_prefetch_state.sqlite")) as conn:
        rows = conn.execute("SELECT operator, receipt_sha256 FROM epoch_prefetch_records").fetchall()
    assert rows == [("EpochReset", ep["receipt_sha256"])]
    assert len(json.loads(seen_log.read_text(encoding="utf-8"))) == 2

    # 5. Deterministic replay via --resume-turn-key (even with altered prefetch command) never re-executes host/prefetch.
    altered_cfg = {**epoch_cfg, "prefetch_command": ["cat", str(tmp_path / "never-executed.txt")]}
    rc_rep, rep_out, p_rep = _run_json(
        *common_turn,
        "--resume-turn-key",
        turn_key,
        "--epoch-prefetch-json",
        json.dumps(altered_cfg),
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_rep == 0 and rep_out["replayed"] is True, (rep_out, p_rep.stderr)
    assert rep_out["epoch_prefetch"]["replayed"] is True
    assert rep_out["epoch_prefetch"]["executed"] is False
    assert rep_out["epoch_prefetch"]["receipt_sha256"] == ep["receipt_sha256"]
    assert len(json.loads(seen_log.read_text(encoding="utf-8"))) == 2
    assert len(_spend_run_rows(runtime_root, goal_id)) == 2


def test_vt_stage_fold_02_semantic_unit_fold_and_hook_contracts(tmp_path: Path) -> None:
    """VT-STAGE-FOLD-02: Verified settlement readback, FoldToReceipt vs same-session KeepRaw, and public hook CLI."""
    def _run_hook_lifecycle() -> None:
        hook_home = tmp_path / "hook_home"
        hook_home.mkdir(parents=True, exist_ok=True)
        hook_proj = tmp_path / "hook_proj"
        hook_proj.mkdir(parents=True, exist_ok=True)
        next_obs = hook_proj / "hook-next-obs.txt"
        next_obs.write_text("VT_FOLD_OBS_READY=true\n", encoding="utf-8")
        # 3. Public `quota context-hook` CLI lifecycle: SessionStart -> no-op PostToolUse -> anchor -> fold -> idempotent replay.
        ctx_dir = tmp_path / "codex_hook_ctx"
        ctx_dir.mkdir(mode=0o700)
        hook_cmd = (
            "quota",
            "context-hook",
            "--codex-app",
            "--context-delivery",
            "auto",
            "--codex-context-dir",
            str(ctx_dir),
        )

        rc_start, start_out, p_start = _run_json(
            *hook_cmd,
            cwd=hook_proj,
            home_dir=hook_home,
            stdin_text=json.dumps({"session_id": "vt-hook-s1", "cwd": str(hook_proj), "hook_event_name": "SessionStart"}),
        )
        assert rc_start == 0 and start_out == {}, (start_out, p_start.stderr)

        rc_noop, noop_out, p_noop = _run_json(
            *hook_cmd,
            cwd=hook_proj,
            home_dir=hook_home,
            stdin_text=json.dumps({"session_id": "vt-hook-s1", "cwd": str(hook_proj), "hook_event_name": "PostToolUse", "tool_name": "bash"}),
        )
        assert rc_noop == 0 and noop_out == {}, (noop_out, p_noop.stderr)

        prefix_digest = "e" * 64
        rc_anc, anc_out, p_anc = _run_json(
            *hook_cmd,
            cwd=hook_proj,
            home_dir=hook_home,
            stdin_text=json.dumps(
                {
                    "session_id": "vt-hook-s1",
                    "cwd": str(hook_proj),
                    "hook_event_name": "PostToolUse",
                    "semantic_unit_anchor": {
                        "todo_id": "todo_hook_vt",
                        "turn_instance_id": "turn_hook_vt",
                        "anchor_step_index": 2,
                        "anchor_surface_seq": 5,
                        "prefix_digest": prefix_digest,
                    },
                }
            ),
        )
        assert rc_anc == 0, (anc_out, p_anc.stderr)
        assert anc_out["hookSpecificOutput"]["semanticUnitAnchor"]["todo_id"] == "todo_hook_vt"

        src_file = tmp_path / "hook_source.json"
        src_sha, _ = _write_json_capture(src_file, {"status": "done"})
        fold_event = {
            "session_id": "vt-hook-s1",
            "cwd": str(hook_proj),
            "hook_event_name": "PreCompact",
            "semantic_unit_fold": {
                "enabled": True,
                "todo_id": "todo_hook_vt",
                "turn_instance_id": "turn_hook_vt",
                "prefix_digest": prefix_digest,
                "now_step_index": 9,
                "now_surface_seq": 19,
                "baseline_text": "exploratory hook step output " * 600,
                "completion_receipt": {
                    "todo_id": "todo_hook_vt",
                    "completion_receipt_id": "cqr_hook_vt",
                    "exit_code": 0,
                    "sha256": "f" * 64,
                    "failure_facts": ["no silent fallback"],
                    "open_obligations": ["run final canary"],
                    "source_ref": {"path": str(src_file), "sha256": src_sha},
                },
                "obs_next_cmd": {"command": ["cat", str(next_obs)], "max_output_bytes": 4096},
            },
        }
        rc_f1, f1_out, p_f1 = _run_json(
            *hook_cmd, cwd=hook_proj, home_dir=hook_home, stdin_text=json.dumps(fold_event)
        )
        assert rc_f1 == 0, (f1_out, p_f1.stderr)
        fold1 = f1_out["hookSpecificOutput"]["semanticUnitFold"]
        assert fold1["operator"] == "FoldToReceipt" and fold1["status"] == "committed"
        assert fold1["executed"] is True and fold1["replayed"] is False
        assert fold1["reclaim_range"] == [2, 9]
        assert "VT_FOLD_OBS_READY=true" in f1_out["hookSpecificOutput"]["additionalContext"]

        # Remove obs target before replay to prove replay never re-runs obs_next_cmd.
        next_obs.unlink()
        rc_f2, f2_out, p_f2 = _run_json(
            *hook_cmd, cwd=hook_proj, home_dir=hook_home, stdin_text=json.dumps(fold_event)
        )
        assert rc_f2 == 0, (f2_out, p_f2.stderr)
        fold2 = f2_out["hookSpecificOutput"]["semanticUnitFold"]
        assert fold2["operator"] == "FoldToReceipt" and fold2["replayed"] is True and fold2["executed"] is False

    def _run_receipt_readback() -> None:
        goal_id = "vt-stage-fold-02-qr"
        agent_id = "vt-worker"
        project_dir, home_dir, _registry, runtime_root, base_args = _bootstrap_goal(
            tmp_path / "sec1", goal_id="vt-stage-fold-02-qr", agent_id=agent_id, provider="sqlite"
        )
        todo_qr, lease_qr = _add_and_claim_todo(
            base_args,
            goal_id=goal_id,
            agent_id=agent_id,
            text="Verify quota receipt --include-settlement default-off and verified readback.",
            lease_key="vt-sf-02-lease-qr",
            cwd=project_dir,
            home_dir=home_dir,
            priority="P0",
        )

        # 1. `quota receipt --include-settlement`: default-off untouched, unsettled fails closed, settled verifies.
        rc_sr, sr_out, p_sr = _run_json(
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
            "vt-qr-1",
            "--todo-id",
            todo_qr,
            "--available-capability",
            "filesystem_read",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_sr == 0 and sr_out["ok"] is True, (sr_out, p_sr.stderr)

        rc_def, r_def, p_def = _run_json(
            *base_args,
            "quota",
            "receipt",
            "--goal-id",
            goal_id,
            "--agent-id",
            agent_id,
            "--turn-instance-id",
            "vt-qr-1",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_def == 0, (r_def, p_def.stderr)
        assert "settlement_verified" not in r_def and "completion_receipt" not in r_def

        rc_un, r_un, p_un = _run_json(
            *base_args,
            "quota",
            "receipt",
            "--include-settlement",
            "--goal-id",
            goal_id,
            "--agent-id",
            agent_id,
            "--turn-instance-id",
            "vt-qr-1",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_un == 0, (r_un, p_un.stderr)
        assert r_un["settlement_verified"] is False and r_un["completion_receipt"] is None

        rc_rs, rs_out, p_rs = _run_json(
            *base_args,
            "refresh-state",
            "--goal-id",
            goal_id,
            "--agent-id",
            agent_id,
            "--delivery-workspace-path",
            str(project_dir),
            "--todo-id",
            todo_qr,
            "--turn-instance-id",
            "vt-qr-1",
            "--task-lease-idempotency-key",
            str(lease_qr["idempotency_key"]),
            "--task-lease-expected-version",
            str(lease_qr["version"]),
            "--settle-turn",
            "--classification",
            "validated_progress",
            "--recommended-action",
            "continue_goal",
            "--delivery-batch-scale",
            "single_surface",
            "--delivery-outcome",
            "outcome_progress",
            "--vision-unchanged-reason",
            "unchanged",
            "--no-global-sync",
            "--suppress-external-sinks",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_rs == 0 and rs_out["ok"] is True, (rs_out, p_rs.stderr)

        rc_done, done_out, p_done = _run_json(
            *base_args,
            "todo",
            "complete",
            "--goal-id",
            goal_id,
            "--agent-id",
            agent_id,
            "--todo-id",
            todo_qr,
            "--turn-instance-id",
            "vt-qr-1",
            "--claimed-by",
            agent_id,
            "--task-lease-idempotency-key",
            str(lease_qr["idempotency_key"]),
            "--task-lease-expected-version",
            str(lease_qr["version"]),
            "--evidence",
            "Completed verified receipt fixture todo.",
            "--no-follow-up",
            "--execute",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_done == 0 and done_out["ok"] is True, (done_out, p_done.stderr)

        rc_ok, r_ok, p_ok = _run_json(
            *base_args,
            "quota",
            "receipt",
            "--include-settlement",
            "--goal-id",
            goal_id,
            "--agent-id",
            agent_id,
            "--turn-instance-id",
            "vt-qr-1",
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_ok == 0 and r_ok["settlement_verified"] is True, (r_ok, p_ok.stderr)
        assert r_ok["completion_receipt"]["todo_id"] == todo_qr
        assert r_ok["completion_receipt"]["exit_code"] == 0
        assert r_ok["completion_receipt"]["completion_receipt_id"]


    def _run_multi_todo_fold() -> None:
        goal_id = "vt-stage-fold-02-fold"
        agent_id = "vt-worker"
        sec2_root = tmp_path / "sec2"
        sec2_root.mkdir(parents=True, exist_ok=True)
        project_dir, home_dir, _registry, runtime_root, base_args = _bootstrap_goal(
            sec2_root, goal_id=goal_id, agent_id=agent_id, provider="sqlite"
        )
        # 2. Multi-Todo FoldToReceipt vs same-session KeepRaw over real `codex-cli` OAR subprocesses.
        todo_1, _ = _add_and_claim_todo(
            base_args,
            goal_id=goal_id,
            agent_id=agent_id,
            text="Complete semantic unit one and commit compact receipt.",
            lease_key="vt-sf-02-lease-1",
            cwd=project_dir,
            home_dir=home_dir,
            priority="P0",
        )
        todo_2, _ = _add_and_claim_todo(
            base_args,
            goal_id=goal_id,
            agent_id=agent_id,
            text="Consume folded unit one inline and verify external-only KeepRaw.",
            lease_key="vt-sf-02-lease-2",
            cwd=project_dir,
            home_dir=home_dir,
            priority="P1",
        )

        capture_log = sec2_root / "codex_oar_capture.json"
        fake_codex = _write_fake_codex_oar_bin(sec2_root / "vt-fake-codex", capture_log=capture_log)
        next_obs = sec2_root / "next_obs.txt"
        next_obs.write_text("VT_FOLD_OBS_READY=true\n", encoding="utf-8")

        parent_prefix = {"goal_policy": "preserve parent KV prefix Q verbatim", "repo": "loopx"}
        bloat_suffix = "verbose exploratory grep output for semantic unit one " * 260
        turn1_exp = [{"todo_id": todo_1, "step": 1, "output": bloat_suffix}]

        common_codex = (
            *base_args,
            "turn",
            "run-once",
            "--goal-id",
            goal_id,
            "--agent-id",
            agent_id,
            "--host",
            "codex-cli",
            "--project",
            str(project_dir),
            "--codex-bin",
            str(fake_codex),
            "--codex-sandbox",
            "read-only",
            "--available-capability",
            "filesystem_read",
            "--session-scope",
            "agent",
            "--iteration-context",
            "resume",
            "--validation-command-json",
            json.dumps(["/bin/sh", "-c", "cat >/dev/null"]),
            "--no-global-sync",
            "--execute",
        )

        rc_t1, t1_out, p_t1 = _run_json(
            *common_codex,
            "--turn-instance-id",
            "vt-sf-02-t1",
            "--semantic-unit-fold-json",
            json.dumps(
                {
                    "enabled": True,
                    "todo_id": todo_1,
                    "context_epoch": "epoch-vt-fold-1",
                    "parent_prefix": parent_prefix,
                    "exploratory_context": turn1_exp,
                    "baseline_text": bloat_suffix,
                    "obs_next_cmd": {"command": ["cat", str(next_obs)], "max_output_bytes": 4096},
                    "min_net_savings_tokens": 64,
                }
            ),
            cwd=project_dir,
            home_dir=home_dir,
            extra_env={"VT_CODEX_THREAD_ID": "vt-fold-thread-02", "VT_CODEX_RESULT_KIND": "validated_completion"},
        )
        assert rc_t1 == 0 and t1_out["status"] == "committed", (t1_out, p_t1.stderr)
        assert t1_out["semantic_unit_fold"]["operator"] == "FoldToReceipt"
        assert t1_out["semantic_unit_fold"]["history_erasure_mode"] == "fresh_session_boundary"

        # Turn 2A: Same resumed session WITH inline covered copy -> folds cleanly, shrinks prompt bytes, preserves Q & todo_2.
        inline_exp = [*turn1_exp, {"todo_id": todo_2, "step": 0, "output": "fresh todo2 kickoff note"}]
        rc_t2a, t2a_out, p_t2a = _run_json(
            *common_codex,
            "--turn-instance-id",
            "vt-sf-02-t2a-inline",
            "--semantic-unit-fold-json",
            json.dumps(
                {
                    "enabled": True,
                    "todo_id": todo_2,
                    "context_epoch": "epoch-vt-fold-1",
                    "parent_prefix": parent_prefix,
                    "exploratory_context": inline_exp,
                    "min_net_savings_tokens": 64,
                }
            ),
            cwd=project_dir,
            home_dir=home_dir,
            extra_env={"VT_CODEX_THREAD_ID": "vt-fold-thread-02", "VT_CODEX_RESULT_KIND": "validated_progress"},
        )
        assert rc_t2a == 0 and t2a_out["status"] == "committed", (t2a_out, p_t2a.stderr)

        # Turn 2B: Same resumed session WITHOUT inline covered copy (even with surface_op=replace) -> KeepRaw (0 phantom savings).
        rc_t2b, t2b_out, p_t2b = _run_json(
            *common_codex,
            "--turn-instance-id",
            "vt-sf-02-t2b-external",
            "--semantic-unit-fold-json",
            json.dumps(
                {
                    "enabled": True,
                    "todo_id": todo_2,
                    "context_epoch": "epoch-vt-fold-1",
                    "parent_prefix": parent_prefix,
                    "surface_op": "replace",
                    "min_net_savings_tokens": 64,
                }
            ),
            cwd=project_dir,
            home_dir=home_dir,
            extra_env={"VT_CODEX_THREAD_ID": "vt-fold-thread-02", "VT_CODEX_RESULT_KIND": "validated_progress"},
        )
        assert rc_t2b == 0 and t2b_out["status"] == "committed", (t2b_out, p_t2b.stderr)

        captures = json.loads(capture_log.read_text(encoding="utf-8"))
        assert len(captures) == 3
        cap_t1, cap_t2a, cap_t2b = captures
        assert cap_t1["open_method"] == "thread/start"
        assert cap_t2a["open_method"] == "thread/resume" and cap_t2a["thread_id"] == "vt-fold-thread-02"
        assert cap_t2b["open_method"] == "thread/resume" and cap_t2b["thread_id"] == "vt-fold-thread-02"

        assert "verbose exploratory grep output for semantic unit one" in cap_t1["prompt"]
        assert "verbose exploratory grep output for semantic unit one" not in cap_t2a["prompt"]
        assert "[Semantic-Unit Fold Receipt mu | trust=tool]" in cap_t2a["prompt"]
        assert "VT_FOLD_OBS_READY=true" in cap_t2a["prompt"]
        assert "preserve parent KV prefix Q verbatim" in cap_t2a["prompt"]
        assert "fresh todo2 kickoff note" in cap_t2a["prompt"]
        assert cap_t2a["stdin_bytes"] < cap_t1["stdin_bytes"]

        journal_t2a = json.loads(_turn_journal_path(runtime_root, goal_id, cap_t2a["turn_key"]).read_text(encoding="utf-8"))
        assert journal_t2a["semantic_unit_fold"]["operator"] == "FoldToReceipt"
        assert journal_t2a["semantic_unit_fold"]["history_erasure_mode"] == "retain_native_keep_raw"
        assert journal_t2a["semantic_unit_fold"]["rendered_prompt_delivered_bytes"] == cap_t2a["stdin_bytes"]
        assert journal_t2a["semantic_unit_fold"]["rendered_prompt_delta_bytes"] < -10_000

        assert "KeepRaw: reason=native_resume_retains_history" in cap_t2b["prompt"]
        assert "[Semantic-Unit Fold Receipt mu | trust=tool]" not in cap_t2b["prompt"]
        journal_t2b = json.loads(_turn_journal_path(runtime_root, goal_id, cap_t2b["turn_key"]).read_text(encoding="utf-8"))
        assert journal_t2b["semantic_unit_fold"]["operator"] == "KeepRaw"
        assert journal_t2b["semantic_unit_fold"]["fallback_reason"] == "native_resume_retains_history"
        assert journal_t2b["semantic_unit_fold"]["bytes_saved"] == 0
        assert journal_t2b["semantic_unit_fold"]["net_savings_tokens"] is None



    with ThreadPoolExecutor(max_workers=3) as pool:
        f_qr = pool.submit(_run_receipt_readback)
        f_fold = pool.submit(_run_multi_todo_fold)
        f_hook = pool.submit(_run_hook_lifecycle)
        f_qr.result()
        f_fold.result()
        f_hook.result()


def test_vt_stage_fold_03_fail_closed_negative_and_recovery(tmp_path: Path) -> None:
    """VT-STAGE-FOLD-03: Tampered source, bad/disallowed/partial prefetch, failed host, hook negatives, crash healing."""
    def _run_hook_negatives() -> None:
        hook_home = tmp_path / "hook_neg_home"
        hook_home.mkdir(parents=True, exist_ok=True)
        hook_proj = tmp_path / "hook_neg_proj"
        hook_proj.mkdir(parents=True, exist_ok=True)
        cap_file = hook_proj / "hook-neg-capture.json"
        cap_sha, _ = _write_json_capture(cap_file, {"summary": "hook-neg", "noise": "x" * 2000})
        # 4. Context-hook fail-closed negatives via public CLI (missing receipt, non-quiescent, prefix mismatch).
        ctx_dir = tmp_path / "hook_neg_shared"
        ctx_dir.mkdir(mode=0o700)
        hook_cmd = ("quota", "context-hook", "--codex-app", "--context-delivery", "auto", "--codex-context-dir", str(ctx_dir))
        prefix_digest = "1" * 64
        rc_s, _, p_s = _run_json(
            *hook_cmd,
            cwd=hook_proj,
            home_dir=hook_home,
            stdin_text=json.dumps({"session_id": "s-neg", "cwd": str(hook_proj), "hook_event_name": "SessionStart"}),
        )
        assert rc_s == 0, p_s.stderr
        rc_a, _, p_a = _run_json(
            *hook_cmd,
            cwd=hook_proj,
            home_dir=hook_home,
            stdin_text=json.dumps(
                {
                    "session_id": "s-neg",
                    "cwd": str(hook_proj),
                    "hook_event_name": "PostToolUse",
                    "semantic_unit_anchor": {
                        "todo_id": "todo_neg",
                        "turn_instance_id": "turn_neg",
                        "anchor_step_index": 1,
                        "anchor_surface_seq": 3,
                        "prefix_digest": prefix_digest,
                    },
                }
            ),
        )
        assert rc_a == 0, p_a.stderr

        for case_name in ("missing_receipt", "non_quiescent", "prefix_mismatch"):
            fold_spec: dict[str, Any] = {
                "enabled": True,
                "todo_id": "todo_neg",
                "turn_instance_id": "turn_neg",
                "prefix_digest": "9" * 64 if case_name == "prefix_mismatch" else prefix_digest,
                "now_step_index": 5,
                "now_surface_seq": 9,
                "baseline_text": "exploratory token bloat " * 600,
                "completion_receipt": None
                if case_name == "missing_receipt"
                else {
                    "todo_id": "todo_neg",
                    "completion_receipt_id": "cqr_neg",
                    "exit_code": 0,
                    "sha256": "2" * 64,
                    "failure_facts": ["hook kept failure fact"],
                    "open_obligations": ["hook kept obligation"],
                    "source_ref": {"path": str(cap_file), "sha256": cap_sha},
                },
                "obs_next_cmd": {"command": ["cat", str(tmp_path / "must-not-run.txt")]},
                "failure_facts": ["hook kept failure fact"],
                "open_obligations": ["hook kept obligation"],
            }
            event: dict[str, Any] = {
                "session_id": "s-neg",
                "cwd": str(hook_proj),
                "hook_event_name": "PreCompact",
                "semantic_unit_fold": fold_spec,
            }
            if case_name == "non_quiescent":
                event["unpaired_tool_calls"] = True

            rc_h, h_out, p_h = _run_json(*hook_cmd, cwd=hook_proj, home_dir=hook_home, stdin_text=json.dumps(event))
            assert rc_h == 0, (case_name, h_out, p_h.stderr)
            fold_out = h_out["hookSpecificOutput"]["semanticUnitFold"]
            assert fold_out["operator"] == "KeepRaw", (case_name, fold_out)
            assert fold_out["status"] == "fallback_keep_raw"
            assert fold_out["preserves_raw_state"] is True
            assert fold_out["executed"] is False
            assert "hook kept failure fact" in h_out["hookSpecificOutput"]["additionalContext"]
            assert "hook kept obligation" in h_out["hookSpecificOutput"]["additionalContext"]

    def _run_crash_and_failed_host() -> None:
        goal_id = "vt-stage-fold-03"
        agent_id = "vt-worker"
        project_dir, home_dir, _registry, runtime_root, base_args = _bootstrap_goal(
            tmp_path / "sec12", goal_id=goal_id, agent_id=agent_id, provider="sqlite"
        )
        _add_idle_monitor(base_args, goal_id=goal_id, agent_id=agent_id, cwd=project_dir, home_dir=home_dir)
        seen_log = tmp_path / "sec12" / "host_seen.json"
        runner, validator = _write_generic_host_and_validator(tmp_path / "sec12", seen_log)
        goal_root = runtime_root / "goals" / goal_id

        common_turn = (
            *base_args,
            "turn",
            "run-once",
            "--goal-id",
            goal_id,
            "--agent-id",
            agent_id,
            "--host",
            "generic-cli",
            "--project",
            str(project_dir),
            "--available-capability",
            "filesystem_read",
            "--host-adapter-request-schema",
            "loopx_turn_host_request_v1",
            "--host-adapter-command-json",
            json.dumps([sys.executable, str(runner)]),
            "--validation-command-json",
            json.dumps([str(validator)]),
            "--no-global-sync",
            "--execute",
        )

        # 1. Single-store File-sidecar crash recovery: delete quiet skip File sidecar -> replay heals from SQLite without Host call.
        rc_qbase, qbase, p_qbase = _run_json(
            *common_turn, "--turn-instance-id", "vt-sf-03-qbase", "--quiet-turn", cwd=project_dir, home_dir=home_dir
        )
        assert rc_qbase == 0 and qbase["status"] == "stopped", (qbase, p_qbase.stderr)
        rc_qskip, qskip, p_qskip = _run_json(
            *common_turn, "--turn-instance-id", "vt-sf-03-qskip", "--quiet-turn", cwd=project_dir, home_dir=home_dir
        )
        assert rc_qskip == 0 and qskip["status"] == "skipped", (qskip, p_qskip.stderr)
        skip_turn_key = str(qskip["resume_turn_key"])
        skip_file = goal_root / "quiet_turn" / "skips" / f"{hashlib.sha256(skip_turn_key.encode('utf-8')).hexdigest()}.json"
        orig_skip_payload = json.loads(skip_file.read_text(encoding="utf-8"))

        skip_file.unlink()
        assert not skip_file.exists()
        rc_heal, heal_out, p_heal = _run_json(
            *common_turn, "--turn-instance-id", "vt-sf-03-qskip", "--quiet-turn", cwd=project_dir, home_dir=home_dir
        )
        assert rc_heal == 0 and heal_out["status"] == "skipped" and heal_out["replayed"] is True, (heal_out, p_heal.stderr)
        assert skip_file.is_file()
        assert json.loads(skip_file.read_text(encoding="utf-8")) == orig_skip_payload
        assert not seen_log.exists()

        # 2. Failed host turn with --quiet-turn MUST NOT spend quota or overwrite quiet state prematurely.
        todo_1, _ = _add_and_claim_todo(
            base_args,
            goal_id=goal_id,
            agent_id=agent_id,
            text="Exercise fail-closed stage/fold negative paths.",
            lease_key="vt-sf-03-lease-1",
            cwd=project_dir,
            home_dir=home_dir,
        )
        quiet_state_file = next((goal_root / "quiet_turn").glob("*.json"))
        quiet_state_before_fail = quiet_state_file.read_bytes()
        spends_before_fail = len(_spend_run_rows(runtime_root, goal_id))
        rc_fail, fail_out, _ = _run_json(
            *common_turn,
            "--turn-instance-id",
            "vt-sf-03-host-fail",
            "--quiet-turn",
            cwd=project_dir,
            home_dir=home_dir,
            extra_env={"VT_HOST_FAIL": "1"},
        )
        assert rc_fail != 0 or fail_out.get("ok") is False
        assert len(_spend_run_rows(runtime_root, goal_id)) == spends_before_fail
        assert quiet_state_file.read_bytes() == quiet_state_before_fail


    def _run_prefetch_negatives() -> None:
        goal_id = "vt-stage-fold-03-neg"
        agent_id = "vt-worker"
        sec3_root = tmp_path / "sec3"
        sec3_root.mkdir(parents=True, exist_ok=True)
        project_dir, home_dir, _registry, runtime_root, base_args = _bootstrap_goal(
            sec3_root, goal_id=goal_id, agent_id=agent_id, provider="sqlite"
        )
        todo_1, _ = _add_and_claim_todo(
            base_args,
            goal_id=goal_id,
            agent_id=agent_id,
            text="Preserve obligations when prefetch fails closed.",
            lease_key="vt-sf-03-neg-lease-1",
            cwd=project_dir,
            home_dir=home_dir,
            priority="P0",
        )
        seen_log = sec3_root / "neg_host_seen.json"
        runner, validator = _write_generic_host_and_validator(sec3_root, seen_log)
        common_turn = (
            *base_args,
            "turn",
            "run-once",
            "--goal-id",
            goal_id,
            "--agent-id",
            agent_id,
            "--host",
            "generic-cli",
            "--project",
            str(project_dir),
            "--available-capability",
            "filesystem_read",
            "--host-adapter-request-schema",
            "loopx_turn_host_request_v1",
            "--host-adapter-command-json",
            json.dumps([sys.executable, str(runner)]),
            "--validation-command-json",
            json.dumps([str(validator)]),
            "--no-global-sync",
            "--execute",
        )
        # 3. Stage-then-Swap fail-closed negative cases: tampered digest, command error, policy violation, nonzero-offset tail.
        cap_file = sec3_root / "neg_capture.json"
        cap_sha, cap_bytes = _write_json_capture(
            cap_file,
            {"summary": "concise executive summary", "noise": "n" * 14100},
        )
        wrong_sha = ("0" if cap_sha[0] != "0" else "1") + cap_sha[1:]
        neg_page = sec3_root / "neg_page.json"
        neg_page.write_text(
            json.dumps(
                {
                    "ok": True,
                    "schema_version": "context_capture_selection_page_v1",
                    "sha256": cap_sha,
                    "offset": 0,
                    "next_offset": None,
                    "total_bytes": len('{"summary":"concise executive summary"}'),
                    "eof": True,
                    "content": '{"summary":"concise executive summary"}',
                }
            ),
            encoding="utf-8",
        )

        negative_cases = [
            (
                "tampered-digest",
                {
                    "enabled": True,
                    "context_epoch": "ep-neg-digest",
                    "prefetch_command": ["cat", str(neg_page)],
                    "source_ref": {"path": str(cap_file), "sha256": wrong_sha},
                    "baseline_bytes": cap_bytes,
                    "failure_facts": ["retained failure fact"],
                    "open_obligations": ["retained open obligation"],
                },
                "source_digest_mismatch",
            ),
            (
                "policy-disallowed",
                {
                    "enabled": True,
                    "context_epoch": "ep-neg-policy",
                    "prefetch_command": ["git", "push", "origin", "main"],
                    "baseline_bytes": 4096,
                    "failure_facts": ["retained failure fact"],
                    "open_obligations": ["retained open obligation"],
                },
                "policy_violation:git_subcommand_not_read_only",
            ),
            (
                "nonzero-offset-tail",
                {
                    "enabled": True,
                    "context_epoch": "ep-neg-tail",
                    "prefetch_command": _context_read_argv(
                        cap_file, cap_sha, "--offset", "14095", "--page-bytes", "512"
                    ),
                    "source_ref": {"path": str(cap_file), "sha256": cap_sha},
                    "baseline_bytes": cap_bytes,
                    "failure_facts": ["retained failure fact"],
                    "open_obligations": ["retained open obligation"],
                },
                "incomplete_output",
            ),
        ]

        for label, cfg, expected_reason in negative_cases:
            rc, out, proc = _run_json(
                *common_turn,
                "--turn-instance-id",
                f"vt-sf-03-{label}",
                "--epoch-prefetch-json",
                json.dumps(cfg),
                cwd=project_dir,
                home_dir=home_dir,
            )
            assert rc == 0 and out["status"] == "committed", (label, out, proc.stderr)
            ep = out["epoch_prefetch"]
            assert ep["operator"] == "KeepRaw", (label, ep)
            assert ep["fallback_reason"] == expected_reason, (label, ep)
            assert ep["preserves_raw_state"] is True
            assert ep["bytes_saved"] == 0 and ep["round_trips_saved"] == 0
            assert "retained failure fact" in ep["preserved_failure_facts"]
            assert "retained open obligation" in ep["preserved_open_obligations"]
            assert any(todo_1 in item for item in ep["preserved_open_obligations"])



    with ThreadPoolExecutor(max_workers=3) as pool:
        f_crash = pool.submit(_run_crash_and_failed_host)
        f_neg = pool.submit(_run_prefetch_negatives)
        f_hook = pool.submit(_run_hook_negatives)
        f_crash.result()
        f_neg.result()
        f_hook.result()


def test_vt_stage_fold_04_file_vs_sqlite_authority_parity(tmp_path: Path) -> None:
    """VT-STAGE-FOLD-04: Exact File vs SQLite parity across Stage-then-Swap, Quiet-Turn, and Semantic-Unit Fold."""

    def _generic_turn_args(
        base_args: tuple[str, ...],
        *,
        goal_id: str,
        agent_id: str,
        project_dir: Path,
        runner: Path,
        validator: Path,
    ) -> tuple[str, ...]:
        return (
            *base_args,
            "turn",
            "run-once",
            "--goal-id",
            goal_id,
            "--agent-id",
            agent_id,
            "--host",
            "generic-cli",
            "--project",
            str(project_dir),
            "--available-capability",
            "filesystem_read",
            "--host-adapter-request-schema",
            "loopx_turn_host_request_v1",
            "--host-adapter-command-json",
            json.dumps([sys.executable, str(runner)]),
            "--validation-command-json",
            json.dumps([str(validator)]),
            "--no-global-sync",
            "--execute",
        )

    def _run_quiet_and_ep(provider: str) -> dict[str, Any]:
        root = tmp_path / f"provider-{provider}-qe"
        root.mkdir(parents=True)
        goal_id = f"vt-sf-04-qe-{provider}"
        agent_id = "vt-worker"
        project_dir, home_dir, _registry, runtime_root, base_args = _bootstrap_goal(
            root, goal_id=goal_id, agent_id=agent_id, provider=provider
        )
        # Quiet-Turn baseline -> skip -> replay on idle monitor first.
        _add_idle_monitor(base_args, goal_id=goal_id, agent_id=agent_id, cwd=project_dir, home_dir=home_dir)
        seen_log = root / "generic_seen.json"
        runner, validator = _write_generic_host_and_validator(root, seen_log)
        common_generic = _generic_turn_args(
            base_args,
            goal_id=goal_id,
            agent_id=agent_id,
            project_dir=project_dir,
            runner=runner,
            validator=validator,
        )
        rc_qb, qb_out, p_qb = _run_json(
            *common_generic, "--turn-instance-id", "parity-qbase", "--quiet-turn", cwd=project_dir, home_dir=home_dir
        )
        assert rc_qb == 0, (qb_out, p_qb.stderr)
        rc_qs, qs_out, p_qs = _run_json(
            *common_generic, "--turn-instance-id", "parity-qskip", "--quiet-turn", cwd=project_dir, home_dir=home_dir
        )
        assert rc_qs == 0, (qs_out, p_qs.stderr)

        _add_and_claim_todo(
            base_args,
            goal_id=goal_id,
            agent_id=agent_id,
            text="Parity task one for Stage-then-Swap EpochReset.",
            lease_key=f"vt-sf-04-qe-{provider}-lease-1",
            cwd=project_dir,
            home_dir=home_dir,
            priority="P0",
        )
        # Stage-then-Swap EpochReset on generic-cli (bounded static selection page).
        cap_file = root / "parity_capture.json"
        cap_sha, cap_bytes = _write_json_capture(
            cap_file,
            {
                "ok": True,
                "summary": {"next_probe": "parity probe ok"},
                "exploratory_history": [{"turn": i, "log": f"parity verbose log row {i} " * 5} for i in range(65)],
            },
        )
        page_file = root / "parity_page.json"
        page_file.write_text(
            json.dumps(
                {
                    "ok": True,
                    "schema_version": "context_capture_selection_page_v1",
                    "sha256": cap_sha,
                    "offset": 0,
                    "next_offset": None,
                    "total_bytes": len('{"summary":"parity probe ok"}'),
                    "eof": True,
                    "content": '{"summary":"parity probe ok"}',
                }
            ),
            encoding="utf-8",
        )
        ep_cfg = {
            "enabled": True,
            "context_epoch": f"ep-parity-{provider}",
            "prefetch_command": ["cat", str(page_file)],
            "timeout_ms": 15000,
            "max_output_bytes": 4096,
            "source_ref": {"path": str(cap_file), "sha256": cap_sha},
            "baseline_bytes": cap_bytes,
            "failure_facts": ["parity failure fact"],
            "open_obligations": ["parity obligation"],
        }
        rc_ep, ep_out, p_ep = _run_json(
            *common_generic,
            "--turn-instance-id",
            "parity-ep-1",
            "--epoch-prefetch-json",
            json.dumps(ep_cfg),
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_ep == 0 and ep_out["status"] == "committed", (ep_out, p_ep.stderr)
        long_failure = "f" * 512 + " full failure detail"
        last_obligation = "the sixty-fifth obligation stays visible to the host"
        overflow_obligations = [*(f"active obligation {index}" for index in range(1, 65)), last_obligation]
        overflow_cfg = {
            **ep_cfg,
            "context_epoch": f"ep-parity-overflow-{provider}",
            "failure_facts": [long_failure],
            "open_obligations": overflow_obligations,
        }
        rc_keep, keep_out, p_keep = _run_json(
            *common_generic,
            "--turn-instance-id",
            "parity-ep-overflow",
            "--epoch-prefetch-json",
            json.dumps(overflow_cfg),
            cwd=project_dir,
            home_dir=home_dir,
        )
        assert rc_keep == 0 and keep_out["status"] == "committed", (keep_out, p_keep.stderr)
        receipt = keep_out["epoch_prefetch"]
        assert receipt["operator"] == "KeepRaw"
        assert receipt["fallback_reason"] == "incomplete_receipt_facts"
        assert receipt["preserves_raw_state"] is True
        assert receipt["bytes_saved"] == receipt["round_trips_saved"] == 0
        host_row = json.loads(seen_log.read_text(encoding="utf-8"))[-1]
        assert host_row["turn_key"] == keep_out["resume_turn_key"]
        for observed in (receipt, host_row["epoch_prefetch"]):
            assert observed["operator"] == "KeepRaw"
            assert observed["preserved_failure_facts"] == [long_failure]
            assert observed["preserved_open_obligations"][:len(overflow_obligations)] == overflow_obligations

        return {
            "ep_operator": ep_out["epoch_prefetch"]["operator"],
            "ep_round_trips_saved": ep_out["epoch_prefetch"]["round_trips_saved"],
            "quiet_base_status": qb_out["status"],
            "quiet_skip_status": qs_out["status"],
            "quiet_skip_zero_tax": qs_out["quiet_turn"]["zero_tax"],
            "qe_spent_slots": len(_spend_run_rows(runtime_root, goal_id)),
        }

    def _run_fold(provider: str) -> dict[str, Any]:
        root = tmp_path / f"provider-{provider}-fold"
        root.mkdir(parents=True)
        goal_id = f"vt-sf-04-fold-{provider}"
        agent_id = "vt-worker"
        project_dir, home_dir, _registry, runtime_root, base_args = _bootstrap_goal(
            root, goal_id=goal_id, agent_id=agent_id, provider=provider
        )
        seen_log = root / "generic_seen.json"
        runner, validator = _write_generic_host_and_validator(root, seen_log)
        common_generic = _generic_turn_args(
            base_args,
            goal_id=goal_id,
            agent_id=agent_id,
            project_dir=project_dir,
            runner=runner,
            validator=validator,
        )
        todo_1, _ = _add_and_claim_todo(
            base_args,
            goal_id=goal_id,
            agent_id=agent_id,
            text="Parity task one for FoldToReceipt.",
            lease_key=f"vt-sf-04-fold-{provider}-lease-1",
            cwd=project_dir,
            home_dir=home_dir,
            priority="P0",
        )
        todo_2, _ = _add_and_claim_todo(
            base_args,
            goal_id=goal_id,
            agent_id=agent_id,
            text="Parity task two for inline FoldToReceipt.",
            lease_key=f"vt-sf-04-fold-{provider}-lease-2",
            cwd=project_dir,
            home_dir=home_dir,
            priority="P1",
        )

        # Semantic-unit FoldToReceipt (Turn 1 completion -> Turn 2 inline fold) over generic-cli.
        next_obs = root / "parity_obs.txt"
        next_obs.write_text("PARITY_OBS=ok\n", encoding="utf-8")
        parent_prefix = {"goal_policy": "preserve parity Q verbatim", "repo": "loopx"}
        bloat = "verbose exploratory grep output for parity unit one " * 450
        turn1_exp = [{"todo_id": todo_1, "step": 1, "output": bloat}]

        rc_f1, f1_out, p_f1 = _run_json(
            *common_generic,
            "--turn-instance-id",
            "parity-fold-1",
            "--semantic-unit-fold-json",
            json.dumps(
                {
                    "enabled": True,
                    "todo_id": todo_1,
                    "context_epoch": f"ep-fold-{provider}",
                    "parent_prefix": parent_prefix,
                    "exploratory_context": turn1_exp,
                    "baseline_text": bloat,
                    "obs_next_cmd": {"command": ["cat", str(next_obs)], "max_output_bytes": 4096},
                    "min_net_savings_tokens": 64,
                    "cold_prefill_amortization_tokens": 64,
                }
            ),
            cwd=project_dir,
            home_dir=home_dir,
            extra_env={"VT_HOST_RESULT_KIND": "validated_completion"},
        )
        assert rc_f1 == 0 and f1_out["status"] == "committed", (f1_out, p_f1.stderr)

        rc_f2, f2_out, p_f2 = _run_json(
            *common_generic,
            "--turn-instance-id",
            "parity-fold-2-inline",
            "--semantic-unit-fold-json",
            json.dumps(
                {
                    "enabled": True,
                    "todo_id": todo_2,
                    "context_epoch": f"ep-fold-{provider}",
                    "parent_prefix": parent_prefix,
                    "exploratory_context": [*turn1_exp, {"todo_id": todo_2, "step": 0, "output": "fresh todo2 note"}],
                    "min_net_savings_tokens": 64,
                    "cold_prefill_amortization_tokens": 64,
                }
            ),
            cwd=project_dir,
            home_dir=home_dir,
            extra_env={"VT_HOST_RESULT_KIND": "validated_progress"},
        )
        assert rc_f2 == 0 and f2_out["status"] == "committed", (f2_out, p_f2.stderr)

        journal_f2 = json.loads(_turn_journal_path(runtime_root, goal_id, str(f2_out["resume_turn_key"])).read_text(encoding="utf-8"))
        seen_rows = json.loads(seen_log.read_text(encoding="utf-8"))
        return {
            "fold1_operator": f1_out["semantic_unit_fold"]["operator"],
            "fold2_inline_operator": journal_f2["semantic_unit_fold"]["operator"],
            "fold2_inline_shrank": seen_rows[-1]["stdin_bytes"] < seen_rows[-2]["stdin_bytes"] - 10_000,
            "fold_spent_slots": len(_spend_run_rows(runtime_root, goal_id)),
        }

    with ThreadPoolExecutor(max_workers=4) as pool:
        f_file_qe = pool.submit(_run_quiet_and_ep, "file")
        f_file_fold = pool.submit(_run_fold, "file")
        f_sqlite_qe = pool.submit(_run_quiet_and_ep, "sqlite")
        f_sqlite_fold = pool.submit(_run_fold, "sqlite")
        observed = {
            "file": {**f_file_qe.result(), **f_file_fold.result()},
            "sqlite": {**f_sqlite_qe.result(), **f_sqlite_fold.result()},
        }

    assert observed["file"] == observed["sqlite"], observed
