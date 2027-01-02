"""Next-generation rewrite-portable black-box VerifyTree suite for Turn Driver & Executor (Wave 11).

Exercises caller-visible Turn Driver & Executor contracts through the CLI
and the loopback Chat HTTP server started by `LOOPX_VERIFY_BIN` (defaulting to
`[sys.executable, "-m", "loopx.entrypoint"]`), inspecting public JSON stdout
envelopes, exit codes, and durable workspace/runtime effects.

Covers these Turn Driver & Executor invariants:
- VT-TURN-DRIVER-01: Full `loopx turn` lifecycle (read-only `turn plan` ->
  preview -> admission -> host execution -> independent validation -> validated
  result writeback -> single-debit settlement & journal durability -> idempotent
  replay).
- VT-TURN-DRIVER-02: OAR session host credential redaction hygiene
  (`LOOPX_TURN_KEY_ID` preservation vs secret redaction), prefix/context
  delivery, and tool-scope / transport-option enforcement.
- VT-TURN-DRIVER-03: Host failure, malformed result schema, timeout, and
  partial-progress recovery via `--retry-failed-turn` without duplicate
  admission or premature settlement.
- VT-TURN-DRIVER-04: Lease fencing, worktree boundary isolation, concurrent
  turn identity conflict fencing, and stop-signal preemption.
- VT-TURN-DRIVER-05: Multi-step executor continuation, semantic-unit fold
  (`FoldToReceipt`) / `KeepRaw` invariants, and File vs SQLite authority parity.
- VT-TURN-DRIVER-06: Delegated `task-lease` renewal version advancement, stale
  expected-version rejection, release invalidation, foreign claim fencing and
  historical replay after same-owner reacquisition on File and SQLite.
- VT-TURN-DRIVER-07: Loop access independent of coordination scope, isolated checkout delivery,
  command-validated completion, peer returns after settlement and idempotent replay on SQLite and files.
- VT-TURN-DRIVER-08: Selection respects an owner interval and distinguishes
  its reservation from task writeback. Quota keeps waiting Todos open and
  automatic selection admits independent work or a revised Todo without a debit.
  Fresh delegations reach the same member without replaying held work.

- VT-TURN-DRIVER-09: Two six-work-Turn Quota intervals span the old eight-Turn
  boundary. Each writeback and debit matches one committed Turn. The second
  read-only Replan stops without a writeback or debit.

Zero internal `loopx.*` imports, zero monkeypatches, and zero internal helper
assertions so the exact suite can run unchanged against a next-gen rewrite
(TypeScript, Rust, or Go).
"""
from __future__ import annotations

from contextlib import contextmanager
from hashlib import sha256
import http.client
import json
import os
from pathlib import Path
import shlex
import socket
import subprocess
import sys
import time
from typing import Any

import pytest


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
    # A checkout above the fixture must not turn a plain project into a Git workspace.
    env["GIT_CEILING_DIRECTORIES"] = str(home_dir.parent.resolve())
    env["USERPROFILE"] = str(home_dir)
    env["LOOPX_USAGE_PING"] = "0"
    for key in (
        "LOOPX_REGISTRY",
        "LOOPX_RUNTIME_ROOT",
        "CODEX_HOME",
        "LOOPX_CHAT_CODEX_HOME",
        "CODEX_THREAD_ID",
        "CODEX_ROLLOUT_TRACE_ROOT",
        "ANTIGRAVITY_CONVERSATION_ID",
        "TRAECLI_THREAD_ID",
        "LOOPX_TURN_KEY",
        "LOOPX_TURN_KEY_ID",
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
    timeout: int = 60,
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
    timeout: int = 60,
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


def _turn_journal_path(runtime_root: Path, goal_id: str, turn_key: str) -> Path:
    digest = turn_key.removeprefix("sha256:")
    return runtime_root / "goals" / goal_id / "turns" / f"{digest}.json"


def _bootstrap_goal(
    root: Path,
    *,
    goal_id: str,
    agents: tuple[str, ...] = ("vt-worker",),
    provider: str = "sqlite",
    quota_compute: str = "4",
    init_git: bool = False,
    write_scopes: tuple[str, ...] = (),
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
                "https://github.com/example/verifytree-turn-driver-fixture.git",
            ],
            cwd=project_dir,
            check=True,
        )
        (project_dir / ".gitignore").write_text(".loopx/\n.codex/\n.local/\n", encoding="utf-8")
        (project_dir / "README.md").write_text("VerifyTree turn driver fixture.\n", encoding="utf-8")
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
        "VerifyTree turn driver and executor portable contract",
        "--no-global-sync",
    ]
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
    agent_id: str | None,
    text: str,
    lease_key: str | None = None,
    cwd: Path,
    home_dir: Path,
    action_kind: str = "validate",
    priority: str = "P1",
    required_capability: str | None = "filesystem_read",
    required_write_scopes: tuple[str, ...] = (),
) -> tuple[str, dict[str, Any]]:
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
        priority,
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

    if not agent_id:
        return todo_id, {}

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
        *(["--task-lease-idempotency-key", lease_key] if lease_key is not None else []),
        cwd=cwd,
        home_dir=home_dir,
    )
    assert rc_claim == 0 and claimed["ok"] is True, (claimed, p_claim.stderr)
    return todo_id, dict(claimed.get("lease") or {})


def _write_generic_host_script(
    path: Path,
    *,
    log_path: Path,
) -> Path:
    """Create a hermetic generic-cli host reading a Turn request JSON from stdin."""
    path.write_text(
        f"""#!{sys.executable}
import json
import os
import pathlib
import sys
import time

raw = sys.stdin.read()
request = json.loads(raw)
log_file = pathlib.Path({str(log_path)!r})
rows = json.loads(log_file.read_text(encoding="utf-8")) if log_file.is_file() else []
rows.append({{
    "turn_key": request.get("turn_key"),
    "goal_id": request.get("goal_id"),
    "agent_id": request.get("agent_id"),
    "todo_id": (request.get("task_context") or {{}}).get("selected_todo", {{}}).get("todo_id"),
}})
log_file.write_text(json.dumps(rows), encoding="utf-8")

mode = os.environ.get("VT_HOST_MODE", "progress")
if mode == "sleep":
    time.sleep(float(os.environ.get("VT_HOST_SLEEP", "5")))
    raise SystemExit(0)
if mode == "crash":
    sys.stderr.write("simulated host crash\\n")
    raise SystemExit(7)
if mode == "malformed":
    sys.stdout.write(json.dumps({{
        "schema_version": "loopx_turn_result_v0",
        "turn_key": "sha256:" + "0" * 64,
        "result_kind": "validated_progress",
    }}) + "\\n")
    raise SystemExit(0)

result_kind = "validated_completion" if mode == "complete" else "validated_progress"
payload = {{
    "schema_version": "loopx_turn_result_v0",
    "turn_key": request["turn_key"],
    "result_kind": result_kind,
    "completed_phases": ["host_execute", "typed_result"],
    "classification": f"vt_{{result_kind}}",
    "recommended_action": "Continue verified Goal delivery.",
    "next_action": "Proceed to the next bounded step.",
    "delivery_batch_scale": "implementation",
    "delivery_outcome": "outcome_progress",
    "vision_unchanged_reason": "Objective unchanged on VerifyTree fixture.",
    "summary": f"Generic host finished {{result_kind}}.",
    "work_evidence": ["artifact:vt-generic-host"],
    "validation_evidence": ["check:vt-independent-validator"],
}}
if result_kind == "validated_completion":
    payload["delivery_outcome"] = "primary_goal_outcome"
overrides = os.environ.get("VT_HOST_RESULT_OVERRIDES")
if overrides:
    payload.update(json.loads(overrides))
sys.stdout.write(json.dumps(payload) + "\\n")
""",
        encoding="utf-8",
    )
    path.chmod(0o755)
    return path


def _write_validator_script(path: Path, *, log_path: Path) -> Path:
    """Create an independent task-postcondition validator recording every invocation."""
    path.write_text(
        f"""#!{sys.executable}
import json
import os
import pathlib
import sys

payload = json.loads(sys.stdin.read())
log_file = pathlib.Path({str(log_path)!r})
rows = json.loads(log_file.read_text(encoding="utf-8")) if log_file.is_file() else []
rows.append({{
    "turn_key": payload.get("turn_key"),
    "result_kind": payload.get("result_kind"),
}})
log_file.write_text(json.dumps(rows), encoding="utf-8")
if os.environ.get("VT_VALIDATOR_FAIL") == "1":
    sys.stderr.write("validator rejected postcondition\\n")
    raise SystemExit(2)
sys.stdout.write(json.dumps({{"ok": True, "verified": True}}) + "\\n")
""",
        encoding="utf-8",
    )
    path.chmod(0o755)
    return path


def _write_fake_codex_oar_bin(path: Path, *, capture_log: Path) -> Path:
    """Create a hermetic fake `codex` binary speaking OAR's JSON-RPC `app-server` protocol."""
    path.write_text(
        f"""#!{sys.executable}
import json
import os
import pathlib
import re
import sys
import threading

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


thread_id = os.environ.get("VT_CODEX_THREAD_ID", "vt-oar-session-1")
prompt = ""
turn_started = False
thread_start_params = {{}}

for raw_line in sys.stdin:
    line = raw_line.strip()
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
        thread_start_params = params
        cwd_val = params.get("cwd") or os.getcwd()
        thread_id = params.get("threadId") or thread_id
        _send({{
            "id": req_id,
            "result": {{
                "thread": {{"id": thread_id, "cwd": cwd_val, "turns": []}},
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
        turn_started = True
        break
    elif req_id is not None:
        _send({{"id": req_id, "result": {{}}}})

if not turn_started:
    raise SystemExit(0)

interrupted = threading.Event()


def _drain_ctrl():
    try:
        for _ in sys.stdin:
            pass
    finally:
        interrupted.set()


threading.Thread(target=_drain_ctrl, daemon=True).start()

turn_key_match = re.search(r'"turn_key":"([^"]+)"', prompt)
turn_key = turn_key_match.group(1) if turn_key_match else ""

log_file = pathlib.Path({str(capture_log)!r})
rows = json.loads(log_file.read_text(encoding="utf-8")) if log_file.is_file() else []
rows.append({{
    "argv": args,
    "thread_start_params": thread_start_params,
    "prompt": prompt,
    "prompt_bytes": len(prompt.encode("utf-8")),
    "turn_key": turn_key,
}})
log_file.write_text(json.dumps(rows), encoding="utf-8")

result_kind = os.environ.get("VT_CODEX_RESULT_KIND", "validated_progress")
secret_echo = os.environ.get("VT_CODEX_ECHO_SECRET", "")
summary = "OAR session executed cleanly."
if secret_echo:
    summary = f"OAR session checked secret={{secret_echo}} and turn_key={{turn_key}}."

result = {{
    "schema_version": "loopx_turn_result_v0",
    "turn_key": turn_key,
    "result_kind": result_kind,
    "completed_phases": ["host_execute", "typed_result"],
    "classification": f"vt_oar_{{result_kind}}",
    "recommended_action": "Continue Goal work.",
    "next_action": "Verify next step.",
    "delivery_batch_scale": "implementation",
    "delivery_outcome": "outcome_progress",
    "vision_unchanged_reason": "VerifyTree OAR fixture remains aligned.",
    "summary": summary,
    "work_evidence": ["artifact:vt-oar-session"],
    "validation_evidence": ["check:vt-oar-validator"],
}}
if result_kind == "validated_completion":
    result["delivery_outcome"] = "primary_goal_outcome"
overrides = os.environ.get("VT_CODEX_RESULT_OVERRIDES")
if overrides:
    result.update(json.loads(overrides))

_send({{
    "method": "item/completed",
    "params": {{
        "threadId": thread_id,
        "turnId": "turn-1",
        "item": {{"id": "msg-1", "type": "agentMessage", "phase": "final_answer", "text": json.dumps(result)}},
    }},
}})
_send({{
    "method": "turn/completed",
    "params": {{
        "threadId": thread_id,
        "turn": {{"id": "turn-1", "status": "completed", "items": [], "error": None}},
    }},
}})
interrupted.wait(5)
""",
        encoding="utf-8",
    )
    path.chmod(0o755)
    return path


def test_vt_turn_driver_01_full_lifecycle_admission_writeback_settlement_and_replay(
    tmp_path: Path,
) -> None:
    """VT-TURN-DRIVER-01: plan -> preview -> admission -> host -> validation -> writeback -> single-debit & replay."""
    goal_id = "vt-td-01"
    agent_id = "vt-worker"
    project_dir, home_dir, _registry, runtime_root, base_args = _bootstrap_goal(
        tmp_path, goal_id=goal_id, agents=(agent_id,)
    )
    todo_id, _lease = _add_and_claim_todo(
        base_args,
        goal_id=goal_id,
        agent_id=agent_id,
        text="Deliver verified progress through the turn driver lifecycle.",
        cwd=project_dir,
        home_dir=home_dir,
    )

    # 1. Read-only `turn plan` projects executable route with zero writes.
    rc_plan, plan, p_plan = _run_json(
        *base_args,
        "turn",
        "plan",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--todo-id", todo_id,
        "--host",
        "generic-cli",
        "--available-capability",
        "filesystem_read",
        "--turn-instance-id",
        "vt-td-01-turn-1",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_plan == 0, (plan, p_plan.stderr)
    assert plan["route"]["would_invoke_host"] is True
    assert plan["route"]["selected_todo"]["todo_id"] == todo_id
    assert not any(plan["effects"].values()), plan["effects"]
    assert len(_spend_run_rows(runtime_root, goal_id)) == 0

    host_log = tmp_path / "vt-td-01-host-log.json"
    val_log = tmp_path / "vt-td-01-val-log.json"
    host_script = _write_generic_host_script(tmp_path / "vt_host_01.py", log_path=host_log)
    val_script = _write_validator_script(tmp_path / "vt_val_01.py", log_path=val_log)
    common_run = (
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
        json.dumps([sys.executable, str(host_script)]),
        "--validation-command-json",
        json.dumps([sys.executable, str(val_script)]),
        "--no-global-sync",
    )

    # 2. Preview (without --execute) never invokes host, validator, or quota spend.
    rc_prev, preview, p_prev = _run_json(
        *common_run,
        "--todo-id", todo_id,
        "--turn-instance-id",
        "vt-td-01-turn-1",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_prev == 0, (preview, p_prev.stderr)
    assert preview["dry_run"] is True
    assert not any(preview["effects"].values()), preview["effects"]
    assert not host_log.exists()
    assert not val_log.exists()
    assert len(_spend_run_rows(runtime_root, goal_id)) == 0

    # 3. Full `--execute` runs host + independent validator, writes state, commits journal, and debits 1 slot.
    rc_exec, executed, p_exec = _run_json(
        *common_run,
        "--todo-id", todo_id,
        "--turn-instance-id",
        "vt-td-01-turn-1",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_exec == 0, (executed, p_exec.stderr)
    assert executed["status"] == "committed"
    assert executed["replayed"] is False
    assert executed["effects"]["state_written"] is True
    assert executed["effects"]["quota_spent"] is True
    turn_key = str(executed["resume_turn_key"])
    assert turn_key.startswith("sha256:")
    assert len(json.loads(host_log.read_text(encoding="utf-8"))) == 1
    assert len(json.loads(val_log.read_text(encoding="utf-8"))) == 1
    spent = _spend_run_rows(runtime_root, goal_id)
    assert len(spent) == 1
    assert spent[0]["effect_ref"] == executed["receipt"]["settlement_effect_id"] + "#quota_spend"
    assert executed["scheduler"]["completed"] is True

    journal_path = _turn_journal_path(runtime_root, goal_id, turn_key)
    assert journal_path.is_file(), f"missing durable turn journal at {journal_path}"
    journal = json.loads(journal_path.read_text(encoding="utf-8"))
    assert journal["status"] == "committed"
    assert journal["host_result"]["result_kind"] == "validated_progress"

    # 4. Exact replay via `--resume-turn-key` commits zero duplicate host calls, validation calls, or debits.
    rc_rep, replayed, p_rep = _run_json(
        *common_run,
        "--resume-turn-key",
        turn_key,
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_rep == 0, (replayed, p_rep.stderr)
    assert replayed["status"] == "committed"
    assert replayed["replayed"] is True
    assert not any(replayed["effects"].values())
    assert replayed["receipt"]["settlement_effect_id"] == executed["receipt"]["settlement_effect_id"]
    assert replayed["scheduler"] == executed["scheduler"]

    # 5. Return to the same Turn through Quota. The first progress update
    # paid its slot but supplied no initial vision. Only a supplement is due.
    code, guard, process = _run_json(
        *base_args, "quota", "should-run", "--goal-id", goal_id, "--agent-id", agent_id,
        "--turn-instance-id", "vt-td-01-turn-1", "--runtime-profile", "generic_cli",
        "--context-delivery", "off", cwd=project_dir, home_dir=home_dir,
    )
    assert code == 0 and guard["ok"], (guard, process.stderr)
    assert guard["heartbeat_receipt"]["settlement_identity"]["effect_id"] == executed["receipt"]["settlement_effect_id"]
    assert guard["quota"]["spent_slots"] == 1
    assert guard["settlement_progress"]["checkpoint_recovery_required"] is True
    assert guard["unsettled_host_turn_recovery"]["binding_id"] == todo_id
    assert guard["recovery_delivery_allowed"] is False and guard["execution_obligation"]["delivery_allowed"] is False
    assert len(json.loads(host_log.read_text(encoding="utf-8"))) == 1
    assert len(json.loads(val_log.read_text(encoding="utf-8"))) == 1
    assert _spend_run_rows(runtime_root, goal_id) == spent


def test_vt_turn_driver_02_oar_session_credential_redaction_prefix_and_tool_scope(
    tmp_path: Path,
) -> None:
    """VT-TURN-DRIVER-02: OAR session LOOPX_TURN_KEY_ID hygiene, secret redaction, prefix delivery, and tool-scope rejection."""
    goal_id = "vt-td-02"
    agent_id = "vt-worker"
    project_dir, home_dir, _registry, runtime_root, base_args = _bootstrap_goal(
        tmp_path, goal_id=goal_id, agents=(agent_id,)
    )
    todo_id, _lease = _add_and_claim_todo(
        base_args,
        goal_id=goal_id,
        agent_id=agent_id,
        text="Verify OAR session credential redaction hygiene and tool scope.",
        cwd=project_dir,
        home_dir=home_dir,
    )

    capture_log = tmp_path / "vt-td-02-oar-capture.json"
    fake_codex = _write_fake_codex_oar_bin(tmp_path / "vt-fake-codex-oar", capture_log=capture_log)
    val_log = tmp_path / "vt-td-02-val-log.json"
    val_script = _write_validator_script(tmp_path / "vt_val_02.py", log_path=val_log)

    # 1. Invalid MCP server name & conflicting host transport options fail closed before launching OAR/Codex.
    bad_mcp = {
        "schema_version": "codex_stdio_mcp_server_v0",
        "name": "not.a.safe.table",
        "command": [sys.executable, "-m", "loopx.collaboration_mcp", "--agent-id", agent_id],
    }
    rc_bad_mcp, bad_mcp_out, _ = _run_json(
        *base_args,
        "turn",
        "run-once",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--todo-id", todo_id,
        "--host",
        "codex-cli",
        "--codex-bin",
        str(fake_codex),
        "--codex-sandbox",
        "read-only",
        "--codex-mcp-server-json",
        json.dumps(bad_mcp),
        "--project",
        str(project_dir),
        "--available-capability",
        "filesystem_read",
        "--turn-instance-id",
        "vt-td-02-bad-mcp",
        "--validation-command-json",
        json.dumps([sys.executable, str(val_script)]),
        "--no-global-sync",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_bad_mcp != 0, bad_mcp_out
    assert not capture_log.exists()
    assert len(_spend_run_rows(runtime_root, goal_id)) == 0

    rc_bad_opt, bad_opt_out, _ = _run_json(
        *base_args,
        "turn",
        "run-once",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--todo-id", todo_id,
        "--host",
        "codex-cli",
        "--dsh-context-pages",
        "--project",
        str(project_dir),
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_bad_opt != 0, bad_opt_out

    # 2. Secret echoed by host fails closed at host_result_contract with 0 writeback / 0 spend.
    valid_mcp = {
        "schema_version": "codex_stdio_mcp_server_v0",
        "name": "loopx_delegation",
        "command": [sys.executable, "-m", "loopx.collaboration_mcp", "--agent-id", agent_id],
    }
    secret_token = "sk-vt-secret-token-9876543210abcdef"
    rc_leak, leak_out, _ = _run_json(
        *base_args,
        "turn",
        "run-once",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--todo-id", todo_id,
        "--host",
        "codex-cli",
        "--codex-bin",
        str(fake_codex),
        "--codex-model",
        "vt-oar-model",
        "--codex-sandbox",
        "read-only",
        "--codex-mcp-server-json",
        json.dumps(valid_mcp),
        "--project",
        str(project_dir),
        "--available-capability",
        "filesystem_read",
        "--turn-instance-id",
        "vt-td-02-secret-leak",
        "--validation-command-json",
        json.dumps([sys.executable, str(val_script)]),
        "--no-global-sync",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
        extra_env={
            "LOOPX_TURN_KEY": "stale-host-turn-key-must-not-be-forwarded",
            "OPENAI_API_KEY": secret_token,
            "VT_CODEX_ECHO_SECRET": secret_token,
        },
    )
    assert rc_leak != 0, leak_out
    assert leak_out["status"] == "failed"
    assert leak_out["validation_stage"] == "host_result_contract"
    assert leak_out["effects"]["state_written"] is False
    assert leak_out["effects"]["quota_spent"] is False
    assert len(_spend_run_rows(runtime_root, goal_id)) == 0

    # 3. Clean OAR Codex session binds LOOPX_TURN_KEY_ID (never LOOPX_TURN_KEY) for loopx_delegation MCP,
    #    delivers the Goal/Todo prefix context cleanly, and preserves public turn_key unredacted.
    rc_oar, oar_out, p_oar = _run_json(
        *base_args,
        "turn",
        "run-once",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--todo-id", todo_id,
        "--host",
        "codex-cli",
        "--codex-bin",
        str(fake_codex),
        "--codex-model",
        "vt-oar-model",
        "--codex-sandbox",
        "read-only",
        "--codex-mcp-server-json",
        json.dumps(valid_mcp),
        "--project",
        str(project_dir),
        "--available-capability",
        "filesystem_read",
        "--turn-instance-id",
        "vt-td-02-oar-1",
        "--validation-command-json",
        json.dumps([sys.executable, str(val_script)]),
        "--no-global-sync",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
        extra_env={
            "LOOPX_TURN_KEY": "stale-host-turn-key-must-not-be-forwarded",
            "OPENAI_API_KEY": secret_token,
        },
    )
    assert rc_oar == 0, (oar_out, p_oar.stderr)
    assert oar_out["status"] == "committed"
    assert oar_out["effects"]["state_written"] is True
    assert oar_out["effects"]["quota_spent"] is True

    captures = json.loads(capture_log.read_text(encoding="utf-8"))
    assert len(captures) == 2
    cap = captures[-1]
    turn_key = str(oar_out["resume_turn_key"])
    assert cap["turn_key"] == turn_key
    assert goal_id in cap["prompt"]
    assert todo_id in cap["prompt"]

    # Verify MCP env passed through OAR uses LOOPX_TURN_KEY_ID (not LOOPX_TURN_KEY) and exact turn_key.
    serialized_launch = json.dumps(
        {"argv": cap["argv"], "thread_start_params": cap["thread_start_params"]}
    )
    assert "LOOPX_TURN_KEY_ID" in serialized_launch, serialized_launch
    assert turn_key in serialized_launch, serialized_launch
    assert "stale-host-turn-key-must-not-be-forwarded" not in serialized_launch

    # Verify durable journal preserves exact public turn_key (never "[redacted]") and holds zero secret token.
    journal = json.loads(_turn_journal_path(runtime_root, goal_id, turn_key).read_text(encoding="utf-8"))
    assert journal["host_result"]["turn_key"] == turn_key
    assert "[redacted]" not in journal["host_result"]["turn_key"]
    assert secret_token not in json.dumps(journal)


def test_vt_turn_driver_03_host_failure_malformed_schema_timeout_and_recovery(
    tmp_path: Path,
) -> None:
    """VT-TURN-DRIVER-03: Malformed schema, timeout, and host crash recover cleanly via --retry-failed-turn."""
    goal_id = "vt-td-03"
    agent_id = "vt-worker"
    project_dir, home_dir, _registry, runtime_root, base_args = _bootstrap_goal(
        tmp_path, goal_id=goal_id, agents=(agent_id,)
    )
    todo_id, _lease = _add_and_claim_todo(
        base_args,
        goal_id=goal_id,
        agent_id=agent_id,
        text="Verify fail-closed fault handling and clean retry recovery.",
        cwd=project_dir,
        home_dir=home_dir,
    )

    host_log = tmp_path / "vt-td-03-host-log.json"
    val_log = tmp_path / "vt-td-03-val-log.json"
    host_script = _write_generic_host_script(tmp_path / "vt_host_03.py", log_path=host_log)
    val_script = _write_validator_script(tmp_path / "vt_val_03.py", log_path=val_log)
    run_base = (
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
        json.dumps([sys.executable, str(host_script)]),
        "--validation-command-json",
        json.dumps([sys.executable, str(val_script)]),
        "--no-global-sync",
        "--execute",
    )

    # 1. Malformed host result schema fails closed at host_result_contract with 0 writeback / 0 spend.
    rc_bad, bad_out, _ = _run_json(
        *run_base,
        "--todo-id", todo_id,
        "--turn-instance-id",
        "vt-td-03-malformed",
        cwd=project_dir,
        home_dir=home_dir,
        extra_env={"VT_HOST_MODE": "malformed"},
    )
    assert rc_bad != 0, bad_out
    assert bad_out["status"] == "failed"
    assert bad_out["validation_stage"] == "host_result_contract"
    assert bad_out["effects"]["state_written"] is False
    assert bad_out["effects"]["quota_spent"] is False
    assert len(_spend_run_rows(runtime_root, goal_id)) == 0

    # 2. Timeout fails closed with typed host failure and 0 writeback / 0 spend.
    rc_to, to_out, _ = _run_json(
        *run_base,
        "--todo-id", todo_id,
        "--turn-instance-id",
        "vt-td-03-timeout",
        "--timeout-seconds",
        "1",
        cwd=project_dir,
        home_dir=home_dir,
        extra_env={"VT_HOST_MODE": "sleep", "VT_HOST_SLEEP": "10"},
    )
    assert rc_to != 0, to_out
    assert to_out["status"] == "failed"
    assert (
        (to_out.get("host_failure") or {}).get("kind") == "executor_timeout"
        or "timeout" in str(to_out.get("reason", "")).lower()
    ), to_out
    assert to_out["effects"]["state_written"] is False
    assert to_out["effects"]["quota_spent"] is False
    assert len(_spend_run_rows(runtime_root, goal_id)) == 0

    # 3. Host crash fails closed with 0 spend; retrying the SAME turn-instance-id with --retry-failed-turn recovers once.
    rc_crash, crash_out, _ = _run_json(
        *run_base,
        "--todo-id", todo_id,
        "--turn-instance-id",
        "vt-td-03-recover",
        cwd=project_dir,
        home_dir=home_dir,
        extra_env={"VT_HOST_MODE": "crash"},
    )
    assert rc_crash != 0, crash_out
    assert crash_out["status"] == "failed"
    assert crash_out["effects"]["state_written"] is False
    assert crash_out["effects"]["quota_spent"] is False
    assert len(_spend_run_rows(runtime_root, goal_id)) == 0

    rc_rec, rec_out, p_rec = _run_json(
        *run_base,
        "--resume-turn-key",
        str(crash_out["resume_turn_key"]),
        "--retry-failed-turn",
        cwd=project_dir,
        home_dir=home_dir,
        extra_env={"VT_HOST_MODE": "progress"},
    )
    assert rc_rec == 0, (rec_out, p_rec.stderr)
    assert rec_out["status"] == "committed"
    assert rec_out["effects"]["state_written"] is True
    assert rec_out["effects"]["quota_spent"] is True
    assert rec_out["resume_turn_key"] == crash_out["resume_turn_key"]
    assert len(_spend_run_rows(runtime_root, goal_id)) == 1


def test_vt_turn_driver_04_lease_fencing_worktree_isolation_and_stop_preemption(
    tmp_path: Path,
) -> None:
    """VT-TURN-DRIVER-04: Worktree isolation, cross-peer lease fencing, turn-id conflict, and stop preemption."""
    goal_id = "vt-td-04"
    peer_a = "vt-peer-a"
    peer_b = "vt-peer-b"
    project_dir, home_dir, _registry, runtime_root, base_args = _bootstrap_goal(
        tmp_path,
        goal_id=goal_id,
        agents=(peer_a, peer_b),
        init_git=True,
        write_scopes=("docs/**",),
    )

    linked_worktree = tmp_path / "linked-peer-worktree"
    subprocess.run(
        ["git", "worktree", "add", "--quiet", "--detach", str(linked_worktree)],
        cwd=project_dir,
        check=True,
    )

    # Give the linked checkout a different HEAD so a receipt from the primary fails.
    subprocess.run(
        ["git", "-c", "user.name=LoopX VerifyTree", "-c", "user.email=verifytree@example.invalid",
         "commit", "--quiet", "--allow-empty", "-m", "Peer revision"],
        cwd=linked_worktree, check=True,
    )
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=linked_worktree, text=True).strip()

    todo_1, _lease_1 = _add_and_claim_todo(
        base_args,
        goal_id=goal_id,
        agent_id=peer_a,
        text="Implement scoped docs change in isolated worktree.",
        lease_key="vt-td-04-lease-1",
        cwd=linked_worktree,
        home_dir=home_dir,
        action_kind="implement",
        required_write_scopes=("docs/**",),
    )
    todo_2, _ = _add_and_claim_todo(
        base_args,
        goal_id=goal_id,
        agent_id=None,
        text="Secondary unclaimed docs task.",
        cwd=linked_worktree,
        home_dir=home_dir,
        action_kind="implement",
        required_write_scopes=("docs/**",),
    )

    # Both tasks are selectable. Planning without a choice must have no
    # effect. Compare the two checkouts using the same explicit selection.
    rc_choice, choice, _ = _run_json(
        *base_args, "turn", "plan", "--goal-id", goal_id, "--agent-id", peer_a,
        "--host", "generic-cli", "--available-capability", "filesystem_read",
        "--turn-instance-id", "vt-td-04-choice", cwd=linked_worktree, home_dir=home_dir,
    )
    assert rc_choice != 0 and choice["error_code"] == "action_selection_required"
    assert not any(choice["effects"].values()) and "selected_todo" not in choice

    # 1. Worktree boundary isolation: canonical checkout blocks delivery; linked worktree permits execution.
    # A nested working directory must inherit the isolation of its own checkout.
    for checkout in (project_dir, linked_worktree):
        (checkout / "nested").mkdir(exist_ok=True)
    rc_canon, canon_plan, p_canon = _run_json(
        *base_args,
        "turn",
        "plan",
        "--goal-id",
        goal_id,
        "--agent-id",
        peer_a,
        "--todo-id",
        todo_1,
        "--host",
        "generic-cli",
        "--available-capability",
        "filesystem_read",
        "--turn-instance-id",
        "vt-td-04-wt-check",
        cwd=project_dir / "nested",
        home_dir=home_dir,
    )
    assert rc_canon == 0, (canon_plan, p_canon.stderr)
    assert canon_plan["route"]["effective_action"] == "agent_workspace_repair"
    assert canon_plan["route"]["would_invoke_host"] is False

    rc_wt, wt_plan, p_wt = _run_json(
        *base_args,
        "turn",
        "plan",
        "--goal-id",
        goal_id,
        "--agent-id",
        peer_a,
        "--todo-id",
        todo_1,
        "--host",
        "generic-cli",
        "--available-capability",
        "filesystem_read",
        "--turn-instance-id",
        "vt-td-04-wt-check",
        cwd=linked_worktree / "nested",
        home_dir=home_dir,
    )
    assert rc_wt == 0, (wt_plan, p_wt.stderr)
    assert wt_plan["route"]["would_invoke_host"] is True
    assert wt_plan["route"]["selected_todo"]["todo_id"] == todo_1

    # 2. Cross-peer lease fencing: peer_b cannot explicitly target peer_a's leased todo_1.
    rc_peer, peer_out, _ = _run_json(
        *base_args,
        "turn",
        "plan",
        "--goal-id",
        goal_id,
        "--agent-id",
        peer_b,
        "--todo-id",
        todo_1,
        "--host",
        "generic-cli",
        "--available-capability",
        "filesystem_read",
        "--turn-instance-id",
        "vt-td-04-peer-fence",
        cwd=linked_worktree,
        home_dir=home_dir,
    )
    assert rc_peer != 0, peer_out
    assert not any(peer_out["effects"].values()), peer_out

    # 3. Concurrent/conflicting turn-instance-id bound to todo_1 cannot claim or execute todo_2.
    host_log = tmp_path / "vt-td-04-host-log.json"
    val_log = tmp_path / "vt-td-04-val-log.json"
    host_script = _write_generic_host_script(tmp_path / "vt_host_04.py", log_path=host_log)
    val_script = _write_validator_script(tmp_path / "vt_val_04.py", log_path=val_log)
    rc_bind, bind_out, p_bind = _run_json(
        *base_args,
        "turn",
        "run-once",
        "--goal-id",
        goal_id,
        "--agent-id",
        peer_a,
        "--todo-id",
        todo_1,
        "--host",
        "generic-cli",
        "--project",
        str(linked_worktree),
        "--available-capability",
        "filesystem_read",
        "--host-adapter-request-schema",
        "loopx_turn_host_request_v1",
        "--host-adapter-command-json",
        json.dumps([sys.executable, str(host_script)]),
        "--validation-command-json",
        json.dumps([sys.executable, str(val_script)]),
        "--turn-instance-id",
        "vt-td-04-bound-id",
        "--no-global-sync",
        "--execute",
        cwd=linked_worktree,
        home_dir=home_dir,
    )
    assert rc_bind == 0 and bind_out["status"] == "committed", (bind_out, p_bind.stderr)

    rc_conf, conf_out, _ = _run_json(
        *base_args,
        "turn",
        "run-once",
        "--goal-id",
        goal_id,
        "--agent-id",
        peer_a,
        "--todo-id",
        todo_2,
        "--host",
        "generic-cli",
        "--project",
        str(linked_worktree),
        "--available-capability",
        "filesystem_read",
        "--host-adapter-request-schema",
        "loopx_turn_host_request_v1",
        "--host-adapter-command-json",
        json.dumps([sys.executable, str(host_script)]),
        "--validation-command-json",
        json.dumps([sys.executable, str(val_script)]),
        "--turn-instance-id",
        "vt-td-04-bound-id",
        "--no-global-sync",
        "--execute",
        cwd=linked_worktree,
        home_dir=home_dir,
    )
    assert rc_conf != 0, conf_out
    assert len(json.loads(host_log.read_text(encoding="utf-8"))) == 1
    assert len(_spend_run_rows(runtime_root, goal_id)) == 1

    (workspace,) = (
        row["delivery_workspace"]
        for row in _read_run_index(runtime_root, goal_id)
        if row.get("delivery_workspace")
    )
    repository = "git:github.com/example/verifytree-turn-driver-fixture"
    assert workspace["workspace_kind"] == "independent_git_worktree"
    assert workspace["task_repository"] == repository
    assert workspace["workspace_revision_digest"] == sha256(f"{repository}\0{revision}".encode()).hexdigest()
    assert str(linked_worktree) not in json.dumps(workspace)

    # 4. Stop-signal preemption immediately stops subsequent turn plans and executions with 0 host calls.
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
        "VerifyTree stop-signal preemption check.",
        "--execute",
        cwd=linked_worktree,
        home_dir=home_dir,
    )
    assert rc_stop == 0 and stop_out["ok"] is True, (stop_out, p_stop.stderr)

    rc_after, after_plan, p_after = _run_json(
        *base_args,
        "turn",
        "plan",
        "--goal-id",
        goal_id,
        "--agent-id",
        peer_a,
        "--host",
        "generic-cli",
        "--available-capability",
        "filesystem_read",
        "--turn-instance-id",
        "vt-td-04-post-stop",
        cwd=linked_worktree,
        home_dir=home_dir,
    )
    assert rc_after == 0, (after_plan, p_after.stderr)
    assert after_plan["route"]["effective_action"] == "quota_skip"
    assert after_plan["route"]["would_invoke_host"] is False
    assert not any(after_plan["effects"].values()), after_plan["effects"]


def test_vt_turn_driver_05_multi_step_continuation_fold_keepraw_and_storage_parity(
    tmp_path: Path,
) -> None:
    """VT-TURN-DRIVER-05: Multi-step continuation, FoldToReceipt vs KeepRaw invariants, and File vs SQLite parity."""
    observed: dict[str, dict[str, Any]] = {}

    for provider in ("sqlite", "file"):
        root = tmp_path / f"provider-{provider}"
        goal_id = f"vt-td-05-{provider}"
        agent_id = "vt-worker"
        project_dir, home_dir, _registry, runtime_root, base_args = _bootstrap_goal(
            root, goal_id=goal_id, agents=(agent_id,), provider=provider
        )
        step_1_id = f"vt-td-05-{provider}-step-1"
        todo_1, _ = _add_and_claim_todo(
            base_args,
            goal_id=goal_id,
            agent_id=agent_id,
            text="Complete step one and emit a verified semantic-unit fold.",
            lease_key=step_1_id,
            cwd=project_dir,
            home_dir=home_dir,
            priority="P0",
        )
        step_2_id = f"vt-td-05-{provider}-step-2"
        todo_2, _ = _add_and_claim_todo(
            base_args,
            goal_id=goal_id,
            agent_id=agent_id,
            text="Continue step two under KeepRaw when no inline savings apply.",
            lease_key=step_2_id,
            cwd=project_dir,
            home_dir=home_dir,
            priority="P1",
        )

        capture_log = root / "oar-capture.json"
        fake_codex = _write_fake_codex_oar_bin(root / "vt-fake-codex", capture_log=capture_log)
        val_log = root / "val-log.json"
        val_script = _write_validator_script(root / "vt_val.py", log_path=val_log)
        next_obs = root / "next-obs.txt"
        next_obs.write_text("VT_NEXT_OBS_READY=true\n", encoding="utf-8")

        parent_prefix = {"goal_policy": "preserve VerifyTree parent KV prefix", "repo": "loopx"}
        bloat_suffix = "exploratory grep output for step one " * 1100
        step1_exploratory = [
            {"todo_id": todo_1, "step": idx, "output": f"verbose exploratory grep line {idx} " * 40}
            for idx in range(6)
        ]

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
            "--codex-bin",
            str(fake_codex),
            "--codex-model",
            "vt-oar-model",
            "--codex-sandbox",
            "read-only",
            "--session-scope",
            "agent",
            "--iteration-context",
            "resume",
            "--project",
            str(project_dir),
            "--available-capability",
            "filesystem_read",
            "--validation-command-json",
            json.dumps([sys.executable, str(val_script)]),
            "--no-global-sync",
            "--execute",
        )

        # Neither occupied execution is a fresh choice. The two explicit
        # continuations below must still use their original lease proofs.
        scope = ("--goal-id", goal_id, "--agent-id", agent_id, "--available-capability", "filesystem_read")
        for entry in (("turn", "plan", "--host", "codex-cli", "--execution-mode", "isolated-headless"),
                      ("quota", "should-run", "--runtime-profile", "antigravity_app", "--context-delivery", "off", "--dry-run")):
            code, decision, proc = _run_json(*base_args, *entry, *scope, cwd=project_dir, home_dir=home_dir)
            assert code == 0, (decision, proc.stderr)
            if entry[0] == "turn":
                assert not decision["route"]["would_invoke_host"] and not any(decision["effects"].values())
                assert decision["route"]["effective_action"] == "quota_skip"
            else:
                assert not decision["should_run"] and not decision.get("selected_todo")
                assert not decision.get("action_portfolio")

        # Step 1: Complete todo_1 -> commits FoldToReceipt and advances continuation.
        fold_step1 = {
            "enabled": True,
            "todo_id": todo_1,
            "context_epoch": f"epoch-{provider}-1",
            "parent_prefix": parent_prefix,
            "exploratory_context": step1_exploratory,
            "baseline_text": bloat_suffix,
            "obs_next_cmd": {"command": ["cat", str(next_obs)], "max_output_bytes": 4096},
            "workload_class": "long_horizon",
        }
        # Reject uneconomic long runs before starting the host or spending a slot.
        for field, value in (("min_net_savings_tokens", 4095), ("cold_prefill_amortization_tokens", 0)):
            code, result, proc = _run_json(
                *common_codex,
                "--todo-id", todo_1,
                "--turn-instance-id", f"vt-td-05-{provider}-step-1",
                "--semantic-unit-fold-json", json.dumps({**fold_step1, field: value}),
                cwd=project_dir,
                home_dir=home_dir,
            )
            assert code != 0 and field in (json.dumps(result) + proc.stderr), (code, proc.stderr)
            assert not capture_log.exists() and not val_log.exists()
            assert not _spend_run_rows(runtime_root, goal_id)

        rc_s1, s1_out, p_s1 = _run_json(
            *common_codex,
            "--todo-id", todo_1,
            "--turn-instance-id",
            step_1_id,
            "--semantic-unit-fold-json",
            json.dumps(fold_step1),
            cwd=project_dir,
            home_dir=home_dir,
            extra_env={
                "VT_CODEX_THREAD_ID": f"vt-oar-thread-{provider}",
                "VT_CODEX_RESULT_KIND": "validated_completion",
            },
        )
        assert rc_s1 == 0, (s1_out, p_s1.stderr)
        assert s1_out["status"] == "committed"
        fold = s1_out["semantic_unit_fold"]
        assert fold["operator"] == "FoldToReceipt", fold
        assert fold["min_net_savings_tokens"] == 4096
        assert fold["cold_prefill_amortization_tokens"] > 0
        net = fold["baseline_tokens"] - fold["replacement_tokens"]
        assert fold["net_savings_tokens"] == net
        assert fold["amortized_net_savings_tokens"] == net - fold["cold_prefill_amortization_tokens"]
        assert fold["amortized_net_savings_tokens"] >= 4096

        # Step 2: Same agent session continues onto todo_2 without inline covered copy (surface_op=replace)
        #         -> must stay KeepRaw with zero phantom savings.
        fold_step2 = {
            "enabled": True,
            "todo_id": todo_2,
            "context_epoch": f"epoch-{provider}-1",
            "parent_prefix": parent_prefix,
            "surface_op": "replace",
            "min_net_savings_tokens": 64,
        }
        rc_s2, s2_out, p_s2 = _run_json(
            *common_codex,
            "--todo-id", todo_2,
            "--turn-instance-id",
            step_2_id,
            "--semantic-unit-fold-json",
            json.dumps(fold_step2),
            cwd=project_dir,
            home_dir=home_dir,
            extra_env={
                "VT_CODEX_THREAD_ID": f"vt-oar-thread-{provider}",
                "VT_CODEX_RESULT_KIND": "validated_progress",
            },
        )
        assert rc_s2 == 0, (s2_out, p_s2.stderr)
        assert s2_out["status"] == "committed"

        captures = json.loads(capture_log.read_text(encoding="utf-8"))
        assert len(captures) == 2 and all(step["turn_key"] for step in captures)
        assert todo_1 in captures[0]["prompt"]
        assert todo_2 in captures[1]["prompt"]
        assert "KeepRaw: reason=native_resume_retains_history" in captures[1]["prompt"]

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
        by_id = {row["todo_id"]: row["status"] for row in listed["todos"]}
        assert by_id[todo_1] == "done"
        assert by_id[todo_2] == "open"
        assert len(_spend_run_rows(runtime_root, goal_id)) == 2

        observed[provider] = {
            "step1_status": s1_out["status"],
            "step1_fold_operator": s1_out["semantic_unit_fold"]["operator"],
            "step2_status": s2_out["status"],
            "step2_keep_raw_prompt": "KeepRaw: reason=native_resume_retains_history" in captures[1]["prompt"],
            "todo_statuses": (by_id[todo_1], by_id[todo_2]),
            "spent_slots": len(_spend_run_rows(runtime_root, goal_id)),
        }

    assert observed["file"] == observed["sqlite"], observed


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_vt_turn_driver_06_delegated_task_lease_renewal_and_release_fencing(
    tmp_path: Path, provider: str,
) -> None:
    """VT-TURN-DRIVER-06: a replayed lease receipt never restores execution authority."""
    goal_id = "vt-td-06"
    worker_a, worker_b = "vt-worker-a", "vt-worker-b"
    lease_key = "vt-td-06-lease-key"
    project_dir, home_dir, _registry, _runtime_root, base_args = _bootstrap_goal(
        tmp_path, goal_id=goal_id, agents=(worker_a, worker_b), provider=provider,
    )
    todo_id, lease = _add_and_claim_todo(
        base_args,
        goal_id=goal_id,
        agent_id=worker_a,
        text="Verify delegated task-lease renewal and release fencing.",
        lease_key=lease_key,
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert lease["version"] == 1
    assert lease["lease_epoch"] == 1

    target = ("--goal-id", goal_id, "--todo-id", todo_id)
    proof = ("--owner", worker_a, "--idempotency-key", lease_key)
    renew = ("renew", *proof, "--expected-version", "1", "--ttl-seconds", "600")
    release = ("release", *proof, "--expected-version", "2")

    def task_lease(action: str, *args: str, error: str | None = None) -> dict[str, Any]:
        rc, data, proc = _run_json(
            *base_args, "task-lease", action, *target, *args, cwd=project_dir, home_dir=home_dir,
        )
        if error is None:
            assert rc == 0 and data["ok"] is True, (data, proc.stderr)
        else:
            assert rc != 0 and data.get("ok") is False, data
            assert data.get("error_code") == error, data
        return data

    initial = task_lease("inspect")
    assert initial["active"] is True
    assert initial["lease"]["owner"] == worker_a
    assert initial["lease"]["idempotency_key"] == lease_key

    renewed = task_lease(*renew)
    assert renewed["lease"]["version"] == 2
    assert renewed["lease"]["lease_epoch"] == 1
    assert renewed["lease"]["idempotency_key"] == lease_key
    replay = task_lease(*renew)
    assert replay["status"] == "replayed" and replay["lease"] == renewed["lease"]
    task_lease("renew", *proof, "--expected-version", "1", "--ttl-seconds", "900",
               error="coordination_operation_identity_mismatch")
    task_lease("renew", *proof, "--expected-version", "0", "--ttl-seconds", "900",
               error="version_mismatch")

    released = task_lease(*release)
    retired = task_lease("inspect")
    assert retired["active"] is False and retired["lease"]["status"] == "released"
    assert retired["lease"] == released["lease"]
    released_version = str(retired["lease"]["version"])
    task_lease("renew", *proof, "--expected-version", released_version, error="lease_not_active")
    task_lease("renew", *proof, "--expected-version", "999", error="version_mismatch")
    unchanged = task_lease("inspect")
    assert unchanged["active"] is False and unchanged["lease"] == retired["lease"]

    rc_for_claim, for_claim, _ = _run_json(
        *base_args,
        "todo",
        "claim",
        "--goal-id",
        goal_id,
        "--todo-id",
        todo_id,
        "--agent-id",
        worker_b,
        "--claimed-by",
        worker_b,
        "--task-lease-idempotency-key",
        "vt-td-06-foreign-claim",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_for_claim != 0 or for_claim.get("ok") is False, for_claim

    rc_plan, plan, _ = _run_json(
        *base_args,
        "turn",
        "plan",
        "--goal-id",
        goal_id,
        "--agent-id",
        worker_a,
        "--host",
        "generic-cli",
        "--available-capability",
        "filesystem_read",
        "--turn-instance-id",
        "vt-td-06-post-release",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_plan == 0, plan
    assert plan["route"]["would_invoke_host"] is False, plan

    # The old renewal says active and the old release says released. Neither
    # describes the next execution, even though its owner and Todo are identical.
    next_key = "vt-td-06-next"
    successor = task_lease(
        "acquire", "--owner", worker_a, "--idempotency-key", next_key,
        "--expected-version", released_version, "--ttl-seconds", "600",
    )
    assert successor["acquired"] is True
    assert successor["lease"]["owner"] == worker_a
    assert successor["lease"]["idempotency_key"] == next_key
    assert successor["lease"]["lease_epoch"] == 2
    assert successor["lease"]["version"] == int(released_version) + 1
    for operation, receipt in ((renew, renewed), (release, released)):
        historical = task_lease(*operation)
        assert historical["status"] == "replayed" and historical["lease"] == receipt["lease"]
        current = task_lease("inspect")
        assert current["active"] is True and current["lease"] == successor["lease"]


# Model no approval logic here. The peer edits only when the host requests it.
_MANAGED_CHAT_PEER = r'''#!/usr/bin/env python3
import json
from pathlib import Path
import subprocess
import sys

def send(**fields):
    print(json.dumps(fields), flush=True)

thread = "verify-session"
cwd = None
for line in sys.stdin:
    request = json.loads(line)
    method, params = request.get("method"), request.get("params") or {}
    if "id" not in request:
        continue
    result = {}
    if method == "initialize":
        result = {"serverInfo": {"name": "verify-codex"}}
    elif method in {"thread/start", "thread/resume"}:
        cwd = Path(params["cwd"])
        thread = params.get("threadId", thread)
        result = {"thread": {"id": thread}}
    elif method == "turn/start":
        policy = params.get("sandboxPolicy", {})
        prompt = "\n".join(item.get("text", "") for item in params["input"])
        _, _, data = prompt.partition("\nSteward governance replan context (data):\n")
        context = json.JSONDecoder().raw_decode(data)[0] if data else None
        governance = context is not None
        if governance:
            assert context["review"]["obligation_id"]
        choices = Path(__file__).with_suffix(".choices")
        offered = []
        if choices.exists() and policy.get("type") == "readOnly":
            for item in params["input"]:
                if "automatic_todo_ids" in item.get("text", ""):
                    offered = json.loads(item["text"].split("\n", 1)[1])["automatic_todo_ids"]
        with Path(__file__).with_suffix(".jsonl").open("a") as out:
            print(json.dumps(dict(policy=policy, governance=governance, cwd=str(cwd), thread=params["threadId"],
                                  approval=params["approvalPolicy"],
                                  roots=params.get("runtimeWorkspaceRoots"), offered=offered)), file=out)
        key = "turn-" + str(request["id"])
        event = {"threadId": thread, "turn": {"id": key}}
        send(method="turn/started", params=event)
        send(id=request["id"], result={"turn": {"id": key, "status": "running"}})
        if choices.exists():
            if offered:
                queue = json.loads(choices.read_text())
                outcome = {"todo_id": queue.pop(0) if queue else None}
                choices.write_text(json.dumps(queue))
            else:
                outcome = {"result_kind": "wait", "classification": "observation",
                           "summary": "Source material pending.", "next_action": "Check updated material."}
        elif Path(__file__).with_suffix(".progress").exists():
            if governance:
                review = context["review"]
                expected = Path(__file__).with_suffix(".progress").read_text()
                assert any(t["kind"] == "periodic_review_due" and t["run_count"] == 6 for t in review["triggers"])
                if len(Path(__file__).with_suffix(".continuity").read_text().splitlines()) == 13:
                    outcome = {"result_kind": "wait", "classification": "observation",
                               "summary": "Waiting for the final section.", "next_action": "Check the source."}
                else:
                    vision = {"schema_version": "goal_vision_replan_contract_v0", "state": "vision_patch_proposed",
                              "vision_patch": {"acceptance_summary": "Verify the remaining sections."},
                              "path_delta": {"schema_version": "goal_path_delta_v0", "outcome": "replan",
                                  "prior_assumption": "All sections were ready.", "observed_reality": "More checks remain.",
                                  "retained": ["Check the last sections."],
                                  "evidence_refs": [review["recent_evidence"][0]["evidence_ref"]]},
                              "stride_decision": context["writeback"]["stride_control"]["minimal_example"],
                              "todo_delta": ["retain:" + expected]}
                    outcome = {"result_kind": "replan_required", "classification": "periodic_review",
                               "summary": "Keep checking remaining sections.", "next_action": "Inspect the next section.",
                               "delivery_batch_scale": "implementation", "delivery_outcome": "outcome_progress",
                               "work_evidence": ["Six checks."], "validation_evidence": ["Read the checks."],
                               "path_delta_mode": "material_replan", "agent_vision_json": json.dumps(vision)}
            else:
                vision = {"schema_version": "goal_vision_replan_contract_v0", "state": "vision_patch_proposed",
                          "vision_patch": {"acceptance_summary": "Check every handbook section."},
                          "path_delta": {"schema_version": "goal_path_delta_v0", "outcome": "continue",
                              "prior_assumption": "The handbook is ready.", "observed_reality": "Sections remain.",
                              "retained": ["Verify the next section."], "evidence_refs": ["README.md"]}}
                outcome = {"result_kind": "validated_progress", "classification": "implementation",
                           "summary": "Checked another section.", "next_action": "Check remaining sections.",
                           "delivery_batch_scale": "implementation", "delivery_outcome": "outcome_progress",
                           "path_delta_mode": "unchanged", "agent_vision_json": json.dumps(vision),
                           "work_evidence": ["Checked the introduction."], "validation_evidence": ["Read the section."]}
        elif not governance and policy.get("type") == "workspaceWrite":
            (cwd / "README.md").write_text("checked\n")
            if not Path(__file__).with_suffix(".dirty").exists():
                subprocess.run(["git", "add", "--", "README.md"], check=True, cwd=cwd)
                subprocess.run(["git", "-c", "commit.gpgSign=false", "-c", "user.name=VerifyTree",
                                "-c", "user.email=verify@example.invalid", "commit", "-s", "-q", "-m",
                                "Check introduction", "--", "README.md"], cwd=cwd, check=True,
                               stdout=subprocess.DEVNULL)
            outcome = {"result_kind": "validated_completion", "classification": "implementation",
                       "summary": "Revised the project introduction.", "next_action": "Continue other work.",
                       "delivery_batch_scale": "implementation", "delivery_outcome": "outcome_progress",
                       "vision_unchanged_reason": "The project introduction is the original task.",
                       "work_evidence": ["Updated README.md in the working tree."],
                       "validation_evidence": ["The original command checks its contents."]}
        else:
            outcome = {"result_kind": "wait", "classification": "observation",
                       "summary": "Reviewed the workspace.", "next_action": "Await review."}
        incoming = Path(__file__).with_suffix(".request")
        expected = incoming.with_suffix(".return")
        segment = Path(__file__).with_suffix(".progress")
        if incoming.exists() or expected.exists() or segment.exists():
            import hashlib
            import shlex

            def read(command, sha, *, complete=True):
                args = shlex.split(command)
                cli = json.loads(expected.with_suffix(".cli").read_text())
                body = ""
                for _ in range(16):
                    part = json.loads(subprocess.check_output(
                        [*cli, "--format", "json", *args[args.index("quota"):]], timeout=15))
                    assert part["sha256"] == sha and part["offset"] == len(body.encode())
                    body += part["content"]
                    end = len(body.encode())
                    if part["eof"]:
                        assert end == part["total_bytes"]
                        break
                    assert end == part["next_offset"] > part["offset"]
                    args = shlex.split(part["next_command"])
                assert part["eof"]
                if complete:
                    assert hashlib.sha256(body.encode()).hexdigest() == sha
                return json.loads(body)

            def selected(template, pointer, sha):
                selection = read(template.replace("<pointer>", pointer), sha, complete=False)
                entry, = selection["selections"]
                if selection["schema_version"] == "context_capture_selection_v2":
                    prefix, suffix, received, *_ = entry
                    assert selection["pointer_prefixes"][prefix] + suffix == pointer
                else:
                    assert entry["pointer"] == pointer
                    received = entry["value"]
                return received

            message, = [x["text"] for x in params["input"] if "# Manager Inbox" in x.get("text", "")]
            packet = json.loads(message.split("# Manager Inbox", 1)[1].split("\n```json\n")[1].split("\n```")[0])
            if packet.get("read_complete") is False:
                packet = read(packet["command"], packet["sha256"])
            warm = packet.get("continuity_basis") == "captured_file"
            if warm:
                recovery = packet["recovery"]
                packet = read(recovery["command"], recovery["sha256"])
            if segment.exists():
                log = segment.with_suffix(".continuity")
                turn_number = 1 + (len(log.read_text().splitlines()) if log.exists() else 0)
                if turn_number == 14:
                    # A confirmed message stays optional across compaction,
                    # but the pending request and its original must survive.
                    assert not packet["items"] and packet["unfinished_delegations"]["incoming_count"] == 1
                    history = packet["previously_read"]
                    assert history["pending"] == 1 and "read_confirmation" not in packet
                    entry, = selected(history["select_command"], history["index_pointer"], history["sha256"])
                    item = selected(history["select_command"], entry["pointer"], history["sha256"])
                    assert item["request_id"] == entry["request_id"]
                else:
                    item, = packet["items"]
                    if turn_number == 13:
                        outcome["inbox_read"] = packet["read_confirmation"]
                assert item["brief"]["context"].endswith("Check the final appendix.")
                assert item["recorded_decision"] is None
                with log.open("a") as reads:
                    print("warm" if warm else "full", file=reads)
                if turn_number in (2, 13):
                    for change in ("item/started", "item/completed"):
                        send(method=change, params={"threadId": thread, "turnId": key,
                            "item": {"type": "contextCompaction", "id": "compact"}})
            pages = packet.get("pages", [packet])
        if expected.exists():
            received, = [r for page in pages for r in page.get("peer_returns", {}).get("items", [])]
            assert received["request_id"] == expected.read_text()
            assert received["text"] == "The original introduction needs the checked line."
            if not incoming.with_suffix(".dirty").exists():
                # The large peer brief and current authorization must come
                # from the same immutable row, through the public reader.
                pointer = received["supporting_material_pointer"]
                assert "read_token" not in received and "brief" not in received
                details = packet["context_details"]
                received = selected(details["command_template"], pointer, details["sha256"])
                assert received["request_id"] == expected.read_text()
                assert received["brief"]["context"].endswith("Check the closing line.")
        if incoming.exists():
            rid = incoming.read_text()
            # A request may be delivered by reference even without a peer return.
            item, = [row for page in pages for row in page["items"] if row["request_id"] == rid]
            assert item["brief"]["context"] == "Return the introduction check"
            if governance:
                assert item["remaining_work"]["summary"] == "Check the follow-up."
                assert item["latest_result_key"] == "conclusion"
                outcome["inbox_actions"] = [{"request_id": rid, "phase": "conclusion",
                    "reply_text": "Confirmed the follow-up."}]
            else:
                action = {"request_id": rid, "decision": "adopt",
                    "reason": "The current check covers the request.", "link_current_todo": True,
                    "phase": "conclusion", "reply_text": "Verified the introduction."}
                if incoming.with_suffix(".partial").exists():
                    action["remaining_work"] = {"summary": "Check the follow-up.", "resume_when": "At review."}
                outcome["inbox_actions"] = [action]
        if expected.exists():
            outcome["inbox_actions"].append({"request_id": received["request_id"], "result_key": received["result_key"],
                "read_token": received["read_token"], "disposition": "accepted"})
        response = "<loopx-review-json>" + json.dumps({"schema_version": "loopx_chat_agent_response_v0",
            "message": json.dumps(outcome), "proposals": [], "gate": None}) + "</loopx-review-json>"
        send(method="item/agentMessage/delta", params={"threadId": thread, "turnId": key, "delta": response})
        send(method="turn/completed", params=event)
        continue
    elif method in {"thread/turns/list", "thread/items/list", "thread/backgroundTerminals/list"}:
        result = {"data": []}
    send(id=request["id"], result=result)
'''


@contextmanager
def _managed_chat(root, home, base):
    peer = root / "offline-codex"
    peer.write_text(_MANAGED_CHAT_PEER, encoding="utf-8")
    peer.chmod(0o700)
    with socket.socket() as slot:
        slot.bind(("127.0.0.1", 0))
        port = slot.getsockname()[1]
    env = _isolated_env(home, extra={"CODEX_HOME": str(home / ".codex"), "XDG_STATE_HOME": str(home / "state")})
    # Exercise HTTP only. No dashboard build or user assets are required.
    assets = root / "assets"
    assets.mkdir()
    (assets / "index.html").write_text("<title>Offline workspace</title>")
    log = root / "chat.log"
    with log.open("w") as output:
        server = subprocess.Popen(
            [*_cli_executable(), *base, "chat", "--host", "127.0.0.1", "--port", str(port),
             "--no-open", "--codex-bin", str(peer), "--assets-dir", str(assets)],
            env=env, cwd=root, stdout=output, stderr=subprocess.STDOUT,
        )

    def request(route, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=25)
        try:
            conn.request("GET" if body is None else "POST", "/api/chat/sessions" + route,
                         json.dumps(body) if body is not None else None, {"Content-Type": "application/json"})
            response = conn.getresponse()
            data = json.loads(response.read())
            assert 200 <= response.status < 300, (response.status, data)
            return data
        finally:
            conn.close()

    try:
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline and server.poll() is None:
            if "Serving LoopX Chat" in log.read_text():
                break
            time.sleep(0.05)
        else:
            pytest.fail("Chat did not start")
        yield request, peer.with_suffix(".jsonl")
    finally:
        server.terminate()
        server.wait(timeout=12)


@pytest.mark.skipif(os.name == "nt", reason="executable script fixture needs a POSIX shebang")
@pytest.mark.parametrize("provider", ["sqlite", "file"])
@pytest.mark.parametrize("scenario", ["repository", "subtree", "read_only", "dirty", "replan"])
def test_vt_turn_driver_07_managed_workspace_execution(tmp_path: Path, provider: str, scenario: str) -> None:
    """Loop access controls the checkout even when the coordination scope differs."""
    goal_id, owner = "managed-verification", "vt-worker"
    root = tmp_path.resolve()
    project, home, _, runtime, base = _bootstrap_goal(
        root, goal_id=goal_id, agents=(owner, "peer"), init_git=True, provider=provider,
        write_scopes=(str(root / "project" / "**") if scenario != "subtree" else "docs/**",),
    )
    subprocess.run(["git", "update-ref", "refs/remotes/origin/main", "HEAD"], cwd=project, check=True)
    source = project / "README.md"
    source.write_text("local change\n")
    code, todo, _ = _run_json(
        *base, "todo", "add", "--goal-id", goal_id, "--role", "agent", "--claimed-by", owner,
        "--text", "Revise the project introduction.", "--task-class", "advancement_task",
        "--action-kind", "implement", "--task-domain", "code", "--task-repository",
        "git:github.com/example/verifytree-turn-driver-fixture", "--validation-command-json",
        json.dumps([sys.executable, "-c", "from pathlib import Path; assert Path('README.md').read_text() == 'checked\\n'"]),
        "--execute", cwd=project, home_dir=home,
    )
    assert code == 0 and todo["ok"], todo
    if scenario == "replan":
        code, configured, _ = _run_json(
            *base, "configure-goal", "--goal-id", goal_id, "--execution-replan-after-turns", "1",
            "--execute", cwd=project, home_dir=home,
        )
        assert code == 0 and configured["ok"], configured
    with _managed_chat(root, home, base) as (request, trace):
        if scenario == "dirty":
            trace.with_suffix(".dirty").touch()
        opened = request("", {"goal_id": goal_id, "managed_agent_id": owner, "agent_id": "codex", "mode": "new"})
        session = opened["session"]
        sid = session["session_id"]
        assert session["managed_permission"]["required_mode"] == "workspace_write"
        route = f"/{sid}/native-turn"
        checked = request(route, {"agent_id": owner, "prepare_continuation": True})
        assert checked["continuation"]["independent_worktree"] and not trace.exists(), checked
        if scenario == "read_only":
            # Bind the permission change to the member version after checkout registration.
            session = request(f"/{sid}")["session"]
            changed = request(f"/{sid}/managed-handoff", {
                "goal_id": goal_id, "goal_instance_id": session["goal_instance_id"], "managed_agent_id": owner,
                "if_session_updated_at": session["updated_at"], "from_executor": "codex", "executor": "codex",
                "permission_only": True, "if_permission_mode": "read_only", "confirm_unrestricted": False,
            })
            assert changed["session"]["session_id"] == sid
            assert changed["session"]["managed_permission"]["required_mode"] == "read_only"
        if scenario in ("repository", "dirty", "replan"):
            if scenario == "replan":
                trace.with_suffix(".partial").touch()
            brief = root / "brief.json"
            brief.write_text(json.dumps({
                "schema_version": "collaboration_brief_v0", "purpose": "Verify the project introduction",
                "context": "Return the introduction check", "inputs": [], "constraints": [],
                "acceptance": ["Read the revised introduction"], "return_requirement": "Return the result",
            }))
            code, receipt, _ = _run_json(
                *base, "manager-inbox", "request", "--goal-id", goal_id, "--agent-id", "peer",
                "--peer-agent-id", owner, "--operation-id", "intro", "--brief-file", str(brief),
                cwd=project, home_dir=home,
            )
            assert code == 0 and receipt["ok"], receipt
            trace.with_suffix(".request").write_text(receipt["request_id"])
            trace.with_suffix(".cli").write_text(json.dumps(_cli_executable()))
        if scenario in ("repository", "dirty"):
            if scenario == "repository":
                brief.write_text(json.dumps({**json.loads(brief.read_text()),
                    "context": "Read the introduction and review the evidence. " * 114 + "Check the closing line."}))
            code, asked, _ = _run_json(
                *base, "manager-inbox", "request", "--goal-id", goal_id, "--agent-id", owner,
                "--peer-agent-id", "peer", "--operation-id", "independent", "--brief-file", str(brief),
                cwd=project, home_dir=home,
            )
            assert code == 0 and asked["ok"], asked
            trace.with_suffix(".return").write_text(asked["request_id"])
            address = ("--goal-id", goal_id, "--agent-id", "peer", "--request-id", asked["request_id"])
            for action, args in [
                ("acknowledge", ["--decision", "adopt", "--reason", "Check the source."]),
                ("report", ["--reply-text", "The original introduction needs the checked line."]),
            ]:
                code, replied, _ = _run_json(*base, "manager-inbox", action, *address, *args,
                                             cwd=project, home_dir=home)
                assert code == 0 and replied["ok"], replied
        body = {"agent_id": owner, "operation_id": "introduction", "todo_id": todo["todo_id"]}
        launched = request(route, body)
        assert launched["created"]
        turn_id = launched["turn"]["turn_id"]
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            turn = request(route + f"?operation_id=introduction&agent_id={owner}")["turn"]
            assert turn["turn_id"] == turn_id
            if turn["status"] in ("completed", "failed", "cancelled", "interrupted"):
                break
            time.sleep(0.1)
        assert turn["status"] == "completed", (turn["status"], turn.get("error_code"), turn.get("error"))
        replay = request(route, body)
        assert not replay["created"] and replay["turn"]["turn_id"] == turn_id
        record, = [json.loads(line) for line in trace.read_text().splitlines()]
        checkout = Path(record["cwd"])
        assert checkout.is_relative_to(root) and checkout != project
        assert source.read_text() == "local change\n"
        assert record["thread"] == "verify-session" and record["approval"] == "never"
        result = turn["response"]["native_loopx"]
        charges = _spend_run_rows(runtime, goal_id)
        if scenario == "read_only":
            assert record["policy"] == {"type": "readOnly", "networkAccess": False}
            assert record["roots"] is None
            assert result["result_kind"] == "wait" and result["task_read_only"] is True
            assert not result["effects"]["state_written"] and not result["effects"]["quota_spent"]
            assert not charges
            assert (checkout / "README.md").read_text() == "VerifyTree turn driver fixture.\n"
            return

        assert record["roots"] == [str(checkout)]
        assert record["policy"] == {"type": "workspaceWrite", "writableRoots": [str(checkout)],
                                    "networkAccess": False, "excludeTmpdirEnvVar": True, "excludeSlashTmp": True}
        assert (checkout / "README.md").read_text() == "checked\n"
        assert result["validation"]["ok"]
        if scenario == "dirty":
            assert result["status"] == "failed" and result["result_kind"] == "writeback_failed", result
            assert not result["effects"]["state_written"] and not result["effects"]["quota_spent"]
            assert not charges
        else:
            assert result["status"] == "committed" and result["result_kind"] == "validated_completion", result
            assert result["effects"]["state_written"] is True and "task_read_only" not in result
            assert result["effects"]["quota_spent"] is True
            assert [row["todo_id"] for row in charges] == [todo["todo_id"]]

        if scenario in ("repository", "dirty", "replan"):
            # The original peer sees the result exactly once on replay. A failed
            # integration must not publish even a model-reported completion.
            code, inbox, _ = _run_json(
                *base, "manager-inbox", "read", "--goal-id", goal_id, "--agent-id", "peer",
                cwd=project, home_dir=home,
            )
            assert code == 0 and inbox["ok"], inbox
            returned = inbox.get("peer_returns", {"items": []})
            returns = [(item["request_id"], item["text"]) for item in returned["items"]]
            if scenario != "dirty":
                assert returns == [(receipt["request_id"], "Verified the introduction.")]
                if scenario == "replan":
                    assert returned["items"][0]["remaining_work"]["summary"] == "Check the follow-up."
                assert result["receiver_followthrough"] == {
                    "decisions": 1, "linked": 1, "queued": 1, "unconfirmed": 0,
                    **({"consumed": 1} if scenario == "repository" else {}),
                }
            else:
                assert returns == [] and "receiver_followthrough" not in result
                code, original, _ = _run_json(
                    *base, "manager-inbox", "read", "--goal-id", goal_id, "--agent-id", owner,
                    "--request-id", receipt["request_id"], cwd=project, home_dir=home,
                )
                assert code == 0 and original["ok"], original
                item, = original["items"]
                assert item["inbox_state"] == "pending" and not item.get("recorded_decision")
            assert "The current check covers the request." not in json.dumps(turn["response"])
        if scenario in ("repository", "dirty"):
            assert "read_token" not in json.dumps(turn["response"])
            code, check, _ = _run_json(*base, "manager-inbox", "read", "--goal-id", goal_id,
                                        "--agent-id", owner, cwd=project, home_dir=home)
            assert code == 0 and check["ok"], check
            pending = [r["request_id"] for r in check.get("peer_returns", {}).get("items", [])]
            assert pending == ([asked["request_id"]] if scenario == "dirty" else [])

        if scenario == "replan":
            code, successor, _ = _run_json(
                *base, "todo", "add", "--goal-id", goal_id, "--role", "agent", "--claimed-by", owner,
                "--text", "Recheck the introduction.", "--action-kind", "validate",
                "--execute", cwd=project, home_dir=home,
            )
            assert code == 0 and successor["ok"], successor
            _check_managed_replan_wake(request, route, owner, trace)
            # The governance review can return a final result on the same
            # request without replacing the original partial or spending a task.
            code, inbox, _ = _run_json(
                *base, "manager-inbox", "read", "--goal-id", goal_id, "--agent-id", "peer",
                cwd=project, home_dir=home,
            )
            assert code == 0 and inbox["ok"], inbox
            replies = inbox["peer_returns"]["items"]
            assert sorted((r["request_id"], r["text"]) for r in replies) == [
                (receipt["request_id"], "Confirmed the follow-up."),
                (receipt["request_id"], "Verified the introduction."),
            ]
            final, = [r for r in replies if r.get("result_key") == "conclusion-00000001"]
            assert not final.get("remaining_work") and final["text"] == "Confirmed the follow-up."


def _check_managed_replan_wake(request, route, owner, trace):
    """An opted-in session must recheck a quiet replan without repeating work or declaring an empty queue."""
    settings = {"agent_id": owner, "continue_goal": True}
    assert request(route, settings)["continue_goal"]
    status = route + "?agent_id=" + owner
    deadline = time.monotonic() + 35
    while time.monotonic() < deadline:
        if len(trace.read_text().splitlines()) > 1 and request(status)["continuation"]["state"] != "running":
            break
        time.sleep(0.25)
    assert len(trace.read_text().splitlines()) == 2, request(status)
    # Request an immediate scheduler observation without waiting out a poll cycle.
    assert request(route, settings)["continue_goal"]
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        observation = request(status)["continuation"]
        if observation["state"] not in ("checking", "eligible"):
            break
        time.sleep(0.25)
    assert observation["state"] == "scheduled", observation
    assert observation["next_eligible_at_ms"] > time.time() * 1000
    calls = [json.loads(line) for line in trace.read_text().splitlines()]
    assert [call["governance"] for call in calls] == [False, True]
    assert calls[0]["policy"] == calls[1]["policy"]
    assert not request(route, {**settings, "continue_goal": False})["continue_goal"]


def _request_handbook_review(root, base, project, home, goal, worker):
    brief = root / "brief.json"
    brief.write_text(json.dumps({
        "schema_version": "collaboration_brief_v0", "purpose": "Check the handbook",
        "context": "Review the printed section. " * 180 + "Check the final appendix.",
        "inputs": [], "constraints": [], "acceptance": ["Check retained sections"],
        "return_requirement": "Report verified differences",
    }))
    code, sent, _ = _run_json(*base, "manager-inbox", "request", "--goal-id", goal, "--agent-id", "peer",
        "--peer-agent-id", worker, "--operation-id", "verify", "--brief-file", str(brief),
        cwd=project, home_dir=home)
    assert code == 0 and sent["ok"], sent
    return sent["request_id"]


@pytest.mark.skipif(os.name == "nt", reason="executable script fixture needs a POSIX shebang")
@pytest.mark.parametrize("provider", ["sqlite", "file"])
def test_vt_turn_driver_08_waiting_choices_and_quota_reentry(tmp_path: Path, provider: str) -> None:
    """A stopped attempt can shrink a wake's choices without closing the Quota Todo."""
    goal, worker = "selection-reentry", "vt-worker"
    root = tmp_path.resolve()
    project, home, _, runtime, base = _bootstrap_goal(
        root, goal_id=goal, agents=(worker, "peer"), init_git=True, provider=provider, write_scopes=("**",),
    )
    subprocess.run(["git", "update-ref", "refs/remotes/origin/main", "HEAD"], cwd=project, check=True)

    attached = root / "attached"
    subprocess.run(["git", "worktree", "add", "--quiet", "--detach", str(attached)], cwd=project, check=True)

    def add_task(part):
        code, added, _ = _run_json(
            *base, "todo", "add", "--goal-id", goal, "--role", "agent", "--claimed-by", worker,
            "--text", f"Check the {part} of the handbook.", "--task-class", "advancement_task",
            "--action-kind", "validate", "--execute", cwd=project, home_dir=home,
        )
        assert code == 0 and added["ok"], added
        return added["todo_id"]

    def preview():
        code, guard, _ = _run_json(
            *base, "quota", "should-run", "--goal-id", goal, "--agent-id", worker,
            "--dry-run", "--context-delivery", "off", cwd=attached, home_dir=home,
        )
        assert code == 0 and guard["should_run"] and guard["effective_action"] == "normal_run", guard
        return guard["selected_todo"]["todo_id"]

    def cadence(*edits):
        code, result, _ = _run_json(
            *base, "automation-cadence", "--goal-id", goal, "--agent-id", worker,
            *edits, cwd=project, home_dir=home,
        )
        assert code == 0 and result["ok"], result
        return result

    tasks = [add_task(part) for part in ("index", "examples", "appendix")]
    recommended = preview()
    assert recommended in tasks
    # Pick a non-default first, then the recommendation. Each wait leaves its Todo open.
    other = next(t for t in tasks if t != recommended)
    with _managed_chat(root, home, base) as (request, trace):
        trace.with_suffix(".choices").write_text(json.dumps([other, recommended]))
        opened = request("", {"goal_id": goal, "managed_agent_id": worker, "agent_id": "codex", "mode": "new"})
        route = "/" + opened["session"]["session_id"] + "/native-turn"
        settings = {"agent_id": worker, "continue_goal": True}

        def starts():
            return [json.loads(line) for line in trace.read_text().splitlines()] if trace.exists() else []

        def wake(expected, *, retained=False):
            assert request(route, settings)["continue_goal"]
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline:
                observation = request(route + "?agent_id=" + worker)["continuation"]
                calls = starts()
                if len(calls) > expected:
                    break
                if len(calls) == expected and observation["state"] not in ("running", "checking", "eligible"):
                    if not retained or observation["state"] == "retained_wait":
                        return calls
                time.sleep(0.2)
            pytest.fail(f"Managed wake expected {expected} starts, saw {len(calls)} with {observation}")

        def assert_waits(*expected):
            # Check the executed identity even on a warm, delta-encoded Turn.
            receipts = [json.loads(p.read_text()) for p in (runtime / "goals" / goal / "turns").glob("*.json")]
            assert all(row["status"] == "stopped" and row["result_kind"] == "wait" for row in receipts)
            actual = [row["plan"]["route"]["selected_todo"]["todo_id"] for row in receipts]
            assert sorted(actual) == sorted(expected)
            assert not _spend_run_rows(runtime, goal)

        # Reserving a scheduled selection persists local state. It cannot
        # turn a wait into a task writeback or waive the owner's interval.
        cadence("--min-interval-minutes", "720", "--expected-revision", "0",
                "--owner-reference", "test-first-window", "--execute")
        first = wake(2)
        assert set(first[0]["offered"]) == set(tasks)
        assert_waits(other)
        held = cadence()
        assert held["eligibility"]["eligible_now"] is False
        assert wake(2) == first
        assert_waits(other)
        cadence("--min-interval-minutes", "0", "--expected-revision", str(held["configuration_revision"]),
                "--owner-reference", "test-next-window", "--approve-reduction", "--execute")
        second = wake(4)
        assert set(second[2]["offered"]) == set(tasks) - {other}
        assert_waits(other, recommended)
        remaining = wake(5)
        assert [row["policy"]["type"] for row in remaining] == [
            "readOnly", "workspaceWrite", "readOnly", "workspaceWrite", "workspaceWrite",
        ]
        assert wake(5, retained=True) == remaining
        assert preview() in tasks
        assert_waits(*tasks)
        glossary = add_task("glossary")
        fresh = wake(6)
        assert fresh[-1]["policy"]["type"] == "workspaceWrite"
        assert wake(6, retained=True) == fresh
        assert_waits(*tasks, glossary)
        code, updated, _ = _run_json(
            *base, "todo", "update", "--goal-id", goal, "--todo-id", other, "--agent-id", worker,
            "--update-operation-id", "revise-handbook", "--text", "Check the revised handbook sample.",
            cwd=project, home_dir=home,
        )
        assert code == 0 and updated["ok"], updated
        revised = wake(7)
        assert revised[-1]["policy"]["type"] == "workspaceWrite"
        assert wake(7, retained=True) == revised
        assert_waits(*tasks, glossary, other)
        # A new request can open one review while Quota still sees the held tasks.
        sent = _request_handbook_review(root, base, project, home, goal, worker)
        assert preview() in [*tasks, glossary]
        review = wake(8)
        assert review[-1]["governance"] and not review[-1]["offered"]
        assert review[-1]["policy"] == revised[-1]["policy"]
        assert review[-1]["thread"] == revised[-1]["thread"]
        assert wake(8, retained=True) == review
        receipts = [json.loads(p.read_text()) for p in (runtime / "goals" / goal / "turns").glob("*.json")]
        reviewed, = [row for row in receipts if row["plan"]["route"]["kind"] == "replan_required"]
        assert reviewed["result_kind"] == "wait" and sent + ":1" in json.dumps(reviewed)
        assert len(receipts) == 6 and not _spend_run_rows(runtime, goal)
        assert not request(route, {**settings, "continue_goal": False})["continue_goal"]


def _assert_interval_settlements(rows, journals, goal, worker, todo):
    # Join both sides of settlement. Checking only from the charge side
    # misses a stray writeback from the final, unspent review.
    charges = [row for row in rows if row["classification"] == "quota_slot_spent"]
    work = [row for row in rows if row["classification"] != "quota_slot_spent"]
    assert len(work) == len(charges) == len({row["turn_instance_id"] for row in charges}) == 13
    assert [row.get("todo_id") for row in charges] == [todo] * 6 + [None] + [todo] * 6

    assert len(journals) == 14
    committed = {j["plan"]["transaction"]["turn_instance_id"]: j for j in journals if j["status"] == "committed"}
    assert len(committed) == len({row["settlement_identity"]["effect_id"] for row in charges}) == 13
    for write, charge in zip(work, charges, strict=True):
        identity = charge["settlement_identity"]
        assert write["settlement_identity"] == identity
        assert write["turn_instance_id"] == charge["turn_instance_id"] == identity["turn_instance_id"]
        assert write.get("todo_id") == charge.get("todo_id") == identity.get("todo_id")
        for record in (write, charge, identity):
            assert (record["goal_id"], record["agent_id"]) == (goal, worker)
        assert charge["effect_ref"] == identity["effect_id"] + "#quota_spend"
        assert charge["quota_spend_commit"]["effect_id"] == charge["effect_ref"]
        journal = committed[identity["turn_instance_id"]]
        receipt = journal["receipt"]
        assert receipt["settlement_effect_id"] == identity["effect_id"]
        lineage = receipt["lineage"]
        assert (lineage["goal_id"], lineage["agent_id"]) == (goal, worker)
        assert lineage["todo_id"] == (identity.get("todo_id") or "")
        assert journal["result_kind"] == ("validated_progress" if charge.get("todo_id") else "replan_required")
        assert journal["quota_spend"]["slots"] == 1
        if not charge.get("todo_id"):
            assert lineage["replan_obligation_id"] == identity["replan_obligation_id"]

    # A scheduled HTTP view alone cannot prove that the second review stopped.
    waits = [j for j in journals if j["status"] == "stopped"]
    assert len(waits) == 1
    wait = waits[0]
    assert wait["result_kind"] == "wait"
    assert wait["plan"]["transaction"]["turn_instance_id"] not in committed
    assert not {"durable_writeback", "quota_spend"}.intersection(wait["completed_phases"])
    assert not any((wait.get(phase) or {}).get("appended") for phase in ("writeback", "quota_spend"))
    lineage = wait["receipt"]["lineage"]
    assert (lineage["goal_id"], lineage["agent_id"], lineage["todo_id"]) == (goal, worker, "")
    first_review = charges[6]["settlement_identity"]["replan_obligation_id"]
    second_review = lineage["replan_obligation_id"]
    assert first_review and second_review and second_review != first_review


@pytest.mark.skipif(os.name == "nt", reason="executable script fixture needs a POSIX shebang")
@pytest.mark.parametrize("provider", ["sqlite", "file"])
def test_vt_turn_driver_09_managed_work_follows_quota_replan_intervals(tmp_path: Path, provider: str) -> None:
    """One wake follows Quota past eight work Turns, then retains the second Replan wait."""
    goal, worker = "bounded-review", "vt-worker"
    root = tmp_path.resolve()
    project, home, _, runtime, base = _bootstrap_goal(
        root, goal_id=goal, agents=(worker, "peer"), init_git=True, provider=provider, write_scopes=("**",),
    )
    # Multiple registered members use independent checkouts, including the
    # offline project whose synthetic origin has no remote tracking refs.
    subprocess.run(["git", "update-ref", "refs/remotes/origin/main", "HEAD"], cwd=project, check=True)
    _request_handbook_review(root, base, project, home, goal, worker)
    for args in (
        ["configure-goal", "--goal-id", goal, "--execution-replan-after-turns", "6"],
        ["todo", "add", "--goal-id", goal, "--role", "agent", "--claimed-by", worker,
         "--text", "Verify the handbook sections.", "--task-class", "advancement_task", "--action-kind", "validate"],
    ):
        code, result, _ = _run_json(*base, *args, "--execute", cwd=project, home_dir=home)
        assert code == 0 and result["ok"], result
    todo = result["todo_id"]
    with _managed_chat(root, home, base) as (request, trace):
        trace.with_suffix(".progress").write_text(todo)
        trace.with_suffix(".cli").write_text(json.dumps(_cli_executable()))
        opened = request("", {"goal_id": goal, "managed_agent_id": worker, "agent_id": "codex", "mode": "new"})
        route = "/" + opened["session"]["session_id"] + "/native-turn"
        settings = {"agent_id": worker, "continue_goal": True}
        assert request(route, settings)["continue_goal"]
        status = route + "?agent_id=" + worker
        # Two complete intervals. Observe settlement before checking the retained wait.
        deadline = time.monotonic() + 14 * 9 + 25
        count = 0
        while time.monotonic() < deadline:
            count = len(trace.read_text().splitlines()) if trace.exists() else 0
            assert count <= 14, "managed work continued past a Quota wait"
            if count == 14 and request(status)["continuation"]["state"] != "running":
                break
            time.sleep(0.25)
        else:
            continuity = trace.with_suffix(".continuity")
            read_count = len(continuity.read_text().splitlines()) if continuity.exists() else 0
            debits = len(_spend_run_rows(runtime, goal))
            pytest.fail(
                f"second Quota interval timed out ({count}/14 calls, {read_count}/14 inbox reads, {debits}/13 debits)"
            )
        # Observe the wait without sitting through the next polling interval.
        assert request(route, settings)["continue_goal"]
        deadline = min(deadline, time.monotonic() + 25)
        while time.monotonic() < deadline:
            view = request(status)["continuation"]
            if view["state"] not in ("checking", "eligible"):
                break
            time.sleep(0.25)
        else:
            pytest.fail("the follow-up wake did not return to a scheduled wait")
        assert view["state"] == "scheduled" and view["next_eligible_at_ms"] > time.time() * 1000, view
        calls = [json.loads(line) for line in trace.read_text().splitlines()]
        assert [call["governance"] for call in calls] == ([False] * 6 + [True]) * 2
        assert all(call["policy"]["type"] == "workspaceWrite" for call in calls)
        assert len({call["thread"] for call in calls}) == 1
        # The role changes without a policy transition. Reuse the same snapshot
        # until compaction or the confirmed Inbox read changes its basis.
        reads = trace.with_suffix(".continuity").read_text().splitlines()
        # Native compaction after request two retires the old baseline once.
        assert reads == ["full", "warm", "full"] + ["warm"] * 10 + ["full"], reads
        journals = [json.loads(p.read_text()) for p in (runtime / "goals" / goal / "turns").glob("*.json")]
        _assert_interval_settlements(_read_run_index(runtime, goal), journals, goal, worker, todo)
        assert not request(route, {**settings, "continue_goal": False})["continue_goal"]
