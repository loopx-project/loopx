"""Next-generation rewrite-portable black-box VerifyTree suite for Turn Replan Successor & Manager Inbox.

Exercises external public CLI contracts ONLY via subprocess invocations of
`LOOPX_VERIFY_BIN` (defaulting to `[sys.executable, "-m", "loopx.cli"]`),
inspecting public JSON stdout, exit codes, and durable workspace artifacts.

Zero internal `loopx.*` imports, zero monkeypatches, and zero internal prose
assertions so the exact suite can run unchanged against a next-gen rewrite
(TypeScript, Rust, or Go):

- VT-TURN-REPLAN-01: Autonomous replan successor binding, continuation
  eligibility, and durable settlement without duplicate debit.
- VT-TURN-REPLAN-02: Fail-closed stale-basis, missing-evidence, and
  lease/obligation mismatch rejection on replan writeback.
- VT-TURN-REPLAN-03: Manager-inbox full lifecycle roundtrip (request,
  read --attention-only, acknowledge adopt/defer/reject, link, report
  --phase decision/conclusion) with idempotency and revision fencing.
- VT-TURN-REPLAN-04: Peer return consumption (read_token), unconsumed-return
  attention tracking, and cross-agent authority/scope isolation.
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


def _isolated_env(home_dir: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env["HOME"] = str(home_dir)
    env.pop("LOOPX_REGISTRY", None)
    env.pop("LOOPX_RUNTIME_ROOT", None)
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
    payload = json.loads(proc.stdout)
    assert isinstance(payload, dict)
    return proc.returncode, payload, proc


def _bootstrap_goal(
    tmp_path: Path,
    *,
    goal_id: str,
    agents: tuple[str, ...],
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
        "VerifyTree turn replan and manager inbox portable contract",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc == 0, proc.stderr
    assert boot["storage_selection"]["ok"] is True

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
    lease_key: str,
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
    todo_id = str(add_payload["todo_id"])

    rc_claim, claim_payload, claim_proc = _run_json(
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
    assert rc_claim == 0, claim_proc.stderr
    assert claim_payload["ok"] is True
    return todo_id, claim_payload


def _write_fake_codex_bin(tmp_path: Path, name: str = "vt-fake-codex") -> Path:
    """Create a minimal black-box Codex app-server CLI stub speaking standard JSON-RPC."""
    script = tmp_path / name
    script.write_text(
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


thread_id = "vt-codex-session-1"
prompt = ""
turn_started = False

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
        cwd_val = params.get("cwd") or os.getcwd()
        thread_id = params.get("threadId") or thread_id
        _send({{
            "id": req_id,
            "result": {{
                "thread": {{"id": thread_id, "cwd": cwd_val, "turns": []}},
                "model": params.get("model") or "vt-fixture-model",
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

capture = os.environ.get("VT_CODEX_PROMPT_LOG")
if capture:
    p = pathlib.Path(capture)
    rows = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else []
    rows.append(prompt)
    p.write_text(json.dumps(rows), encoding="utf-8")

turn_key = re.search(r'"turn_key":"([^"]+)"', prompt).group(1)
result = {{
    "schema_version": "loopx_turn_result_v0",
    "turn_key": turn_key,
    "result_kind": "replan_required",
    "completed_phases": ["host_execute", "typed_result"],
    "classification": "replan_successor",
    "recommended_action": "Execute follow-up item.",
    "next_action": "Execute follow-up item.",
    "delivery_batch_scale": "single_surface",
    "delivery_outcome": "outcome_progress",
    "path_delta_mode": "unchanged",
    "vision_unchanged_reason": "Continuing verified Goal path with concrete successor.",
    "agent_vision_json": "",
    "progress_observation_json": "",
    "replan_successor_json": "",
    "summary": "VerifyTree replan response.",
    "work_evidence": ["artifact:replan-plan"],
    "validation_evidence": ["check:replan-plan"],
}}
result.update(json.loads(os.environ.get("VT_CODEX_RESULT_JSON", "{{}}")))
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
    script.chmod(0o755)
    return script


def _write_brief(path: Path, *, purpose: str, context: str = "Portable VerifyTree brief.") -> Path:
    path.write_text(
        json.dumps(
            {
                "schema_version": "collaboration_brief_v0",
                "purpose": purpose,
                "context": context,
                "constraints": ["No external side effects"],
                "inputs": [],
                "acceptance": ["Return verified findings"],
                "return_requirement": "Report conclusion via manager-inbox report",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return path


def _quota_spent_count(runtime_root: Path, goal_id: str) -> int:
    ledger = runtime_root / "goals" / goal_id / "rollout-event-log.jsonl"
    if not ledger.is_file():
        return 0
    return sum(
        1 for line in ledger.read_text(encoding="utf-8").splitlines() if '"quota_slot_spent"' in line
    )


def test_vt_turn_replan_01_autonomous_successor_binding_and_idempotent_settlement(
    tmp_path: Path,
) -> None:
    """VT-TURN-REPLAN-01: Autonomous replan successor binding, continuation, and single-debit settlement."""
    goal_id = "vt-replan-succ"
    project_dir, home_dir, _registry, runtime_root, base_args = _bootstrap_goal(
        tmp_path, goal_id=goal_id, agents=("worker-a",)
    )
    host_workspace = tmp_path / "host-workspace"
    host_workspace.mkdir(parents=True, exist_ok=True)

    todo_id, _ = _add_and_claim_todo(
        base_args,
        goal_id=goal_id,
        agent_id="worker-a",
        text="Initial advancement item",
        lease_key="vt-r01-lease-1",
        cwd=project_dir,
        home_dir=home_dir,
    )
    # Complete initial Todo (active_goal continuation by default) -> opens Todo-less autonomous_replan_required.
    rc_comp, comp, proc_comp = _run_json(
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
        "vt-r01-lease-1",
        "--task-lease-expected-version",
        "1",
        "--evidence",
        "Initial milestone verified",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_comp == 0, (comp, proc_comp.stderr)
    assert comp["ok"] is True

    rc_plan, plan, proc_plan = _run_json(
        *base_args,
        "turn",
        "plan",
        "--host",
        "codex-cli",
        "--session-scope",
        "agent",
        "--goal-id",
        goal_id,
        "--agent-id",
        "worker-a",
        "--turn-instance-id",
        "vt-r01-plan-1",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_plan == 0, proc_plan.stderr
    assert plan["route"]["effective_action"] == "autonomous_replan_required"
    assert plan["route"]["would_invoke_host"] is True
    assert not plan["route"].get("selected_todo")

    # 1. Autonomous replan creates successor Todo and settles once without duplicate debit.
    codex_bin = _write_fake_codex_bin(tmp_path)
    create_result = {
        "replan_successor_json": json.dumps(
            {
                "schema_version": "turn_replan_successor_v0",
                "mode": "create_successor",
                "text": "Follow-up verification slice",
                "priority": "P1",
                "action_kind": "implement",
                "target_key": "vt-followup-slice",
            }
        ),
        "summary": "Materialized bounded successor.",
    }
    create_env = {"VT_CODEX_RESULT_JSON": json.dumps(create_result)}
    rc_run, run_out, proc_run = _run_json(
        *base_args,
        "turn",
        "run-once",
        "--host",
        "codex-cli",
        "--codex-bin",
        str(codex_bin),
        "--codex-model",
        "vt-fixture-model",
        "--codex-sandbox",
        "read-only",
        "--session-scope",
        "agent",
        "--goal-id",
        goal_id,
        "--agent-id",
        "worker-a",
        "--project",
        str(host_workspace),
        "--turn-instance-id",
        "vt-r01-create-1",
        "--no-global-sync",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
        env_extra=create_env,
    )
    assert rc_run == 0, (run_out, proc_run.stderr)
    assert run_out["status"] == "committed"
    assert run_out["effects"]["state_written"] is True
    assert run_out["effects"]["quota_spent"] is True
    spent_after_create = _quota_spent_count(runtime_root, goal_id)
    assert spent_after_create == 1

    rc_list, listed, proc_list = _run_json(
        *base_args, "todo", "list", "--goal-id", goal_id, cwd=project_dir, home_dir=home_dir
    )
    assert rc_list == 0, proc_list.stderr
    open_succ = [
        t for t in listed["todos"] if t.get("status") == "open" and t.get("target_key") == "vt-followup-slice"
    ]
    assert len(open_succ) == 1
    succ = open_succ[0]
    assert succ["priority"] == "P1"
    assert succ["action_kind"] == "implement"
    assert succ["claimed_by"] == "worker-a"
    assert succ.get("replan_obligation_id")

    # Idempotent replay on --resume-turn-key must not duplicate Todo or quota debit.
    rc_rep, rep_out, proc_rep = _run_json(
        *base_args,
        "turn",
        "run-once",
        "--host",
        "codex-cli",
        "--codex-bin",
        str(codex_bin),
        "--codex-model",
        "vt-fixture-model",
        "--codex-sandbox",
        "read-only",
        "--session-scope",
        "agent",
        "--goal-id",
        goal_id,
        "--agent-id",
        "worker-a",
        "--project",
        str(host_workspace),
        "--resume-turn-key",
        str(run_out["resume_turn_key"]),
        "--no-global-sync",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
        env_extra=create_env,
    )
    assert rc_rep == 0, (rep_out, proc_rep.stderr)
    assert rep_out["status"] == "committed"
    assert rep_out["replayed"] is True
    assert _quota_spent_count(runtime_root, goal_id) == spent_after_create
    rc_list2, listed2, _ = _run_json(
        *base_args, "todo", "list", "--goal-id", goal_id, cwd=project_dir, home_dir=home_dir
    )
    assert rc_list2 == 0
    assert len([t for t in listed2["todos"] if t.get("target_key") == "vt-followup-slice"]) == 1

    # 2. Complete successor -> settle_no_followup closes continuation cleanly and replays idempotently.
    rc_claim2, _, proc_c2 = _run_json(
        *base_args,
        "todo",
        "claim",
        "--goal-id",
        goal_id,
        "--todo-id",
        succ["todo_id"],
        "--agent-id",
        "worker-a",
        "--claimed-by",
        "worker-a",
        "--task-lease-idempotency-key",
        "vt-r01-lease-2",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_claim2 == 0, proc_c2.stderr
    rc_comp2, _, proc_comp2 = _run_json(
        *base_args,
        "todo",
        "complete",
        "--goal-id",
        goal_id,
        "--todo-id",
        succ["todo_id"],
        "--agent-id",
        "worker-a",
        "--task-lease-idempotency-key",
        "vt-r01-lease-2",
        "--task-lease-expected-version",
        "1",
        "--evidence",
        "Successor verified",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_comp2 == 0, proc_comp2.stderr

    settle_vision = {
        "schema_version": "goal_vision_replan_contract_v0",
        "state": "no_followup",
        "vision_patch": {"acceptance_summary": "All work verified; no follow-up needed."},
        "path_delta": {
            "schema_version": "goal_path_delta_v0",
            "outcome": "stop",
            "prior_assumption": "Follow-up might be needed.",
            "observed_reality": "All acceptance checks satisfied.",
            "stopped": ["Closeout verified."],
            "evidence_refs": ["evidence:vt-r01-closeout"],
        },
    }
    settle_env = {
        "VT_CODEX_RESULT_JSON": json.dumps(
            {
                "classification": "replan_no_followup",
                "recommended_action": "Stop cleanly.",
                "next_action": "Stop cleanly.",
                "delivery_outcome": "primary_goal_outcome",
                "path_delta_mode": "material_replan",
                "vision_unchanged_reason": "",
                "agent_vision_json": json.dumps(settle_vision),
                "replan_successor_json": json.dumps(
                    {
                        "schema_version": "turn_replan_successor_v0",
                        "mode": "settle_no_followup",
                    }
                ),
                "summary": "Settled no_followup.",
            }
        )
    }
    rc_settle, settle_out, proc_settle = _run_json(
        *base_args,
        "turn",
        "run-once",
        "--host",
        "codex-cli",
        "--codex-bin",
        str(codex_bin),
        "--codex-model",
        "vt-fixture-model",
        "--codex-sandbox",
        "read-only",
        "--session-scope",
        "agent",
        "--goal-id",
        goal_id,
        "--agent-id",
        "worker-a",
        "--project",
        str(host_workspace),
        "--turn-instance-id",
        "vt-r01-settle-1",
        "--no-global-sync",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
        env_extra=settle_env,
    )
    assert rc_settle == 0, (settle_out, proc_settle.stderr)
    assert settle_out["status"] == "committed"
    spent_after_settle = _quota_spent_count(runtime_root, goal_id)
    assert spent_after_settle == 2

    rc_list3, listed3, _ = _run_json(
        *base_args, "todo", "list", "--goal-id", goal_id, cwd=project_dir, home_dir=home_dir
    )
    assert rc_list3 == 0
    settled_row = next(t for t in listed3["todos"] if t["todo_id"] == succ["todo_id"])
    assert settled_row["no_followup"] is True
    assert settled_row["completion_continuation"] == "no_followup"
    assert [t for t in listed3["todos"] if t["status"] == "open"] == []

    rc_srep, srep, _ = _run_json(
        *base_args,
        "turn",
        "run-once",
        "--host",
        "codex-cli",
        "--codex-bin",
        str(codex_bin),
        "--codex-model",
        "vt-fixture-model",
        "--codex-sandbox",
        "read-only",
        "--session-scope",
        "agent",
        "--goal-id",
        goal_id,
        "--agent-id",
        "worker-a",
        "--project",
        str(host_workspace),
        "--resume-turn-key",
        str(settle_out["resume_turn_key"]),
        "--no-global-sync",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
        env_extra=settle_env,
    )
    assert rc_srep == 0 and srep["replayed"] is True
    assert _quota_spent_count(runtime_root, goal_id) == spent_after_settle


def test_vt_turn_replan_02_fail_closed_stale_basis_missing_evidence_and_lease_mismatch(
    tmp_path: Path,
) -> None:
    """VT-TURN-REPLAN-02: Fail-closed contract, stale-basis, missing-evidence, and lease/obligation mismatch."""
    goal_id = "vt-replan-fence"
    project_dir, home_dir, _registry, runtime_root, base_args = _bootstrap_goal(
        tmp_path, goal_id=goal_id, agents=("worker-a",)
    )
    host_workspace = tmp_path / "host-workspace"
    host_workspace.mkdir(parents=True, exist_ok=True)

    todo_id, _ = _add_and_claim_todo(
        base_args,
        goal_id=goal_id,
        agent_id="worker-a",
        text="Replan rejection boundary item",
        lease_key="vt-r02-lease-1",
        cwd=project_dir,
        home_dir=home_dir,
    )
    rc_comp, _, proc_comp = _run_json(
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
        "vt-r02-lease-1",
        "--task-lease-expected-version",
        "1",
        "--evidence",
        "Initial step done",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_comp == 0, proc_comp.stderr

    # 1. Missing replan_successor_json fails at host_result_contract with 0 Todo created and 0 spend;
    #    retrying with valid create_successor recovers cleanly with remediation passed in prompt.
    codex_bin = _write_fake_codex_bin(tmp_path)
    prompt_log = tmp_path / "vt-r02-prompts.json"
    run_base = (
        *base_args,
        "turn",
        "run-once",
        "--host",
        "codex-cli",
        "--codex-bin",
        str(codex_bin),
        "--codex-model",
        "vt-fixture-model",
        "--codex-sandbox",
        "read-only",
        "--session-scope",
        "agent",
        "--goal-id",
        goal_id,
        "--agent-id",
        "worker-a",
        "--project",
        str(host_workspace),
        "--turn-instance-id",
        "vt-r02-turn-1",
        "--no-global-sync",
        "--execute",
    )
    rc_miss, miss_out, _ = _run_json(
        *run_base,
        cwd=project_dir,
        home_dir=home_dir,
        env_extra={"VT_CODEX_PROMPT_LOG": str(prompt_log), "VT_CODEX_RESULT_JSON": "{}"},
    )
    assert rc_miss != 0, miss_out
    assert miss_out["status"] == "failed"
    assert miss_out["validation_stage"] == "host_result_contract"
    assert _quota_spent_count(runtime_root, goal_id) == 0

    # Non-terminal settle_no_followup also fails closed without mutating Todo or debiting quota.
    nonterm_payload = {
        "path_delta_mode": "material_replan",
        "vision_unchanged_reason": "",
        "agent_vision_json": json.dumps(
            {
                "schema_version": "goal_vision_replan_contract_v0",
                "state": "active",
                "path_delta": {"schema_version": "goal_path_delta_v0", "outcome": "replan"},
            }
        ),
        "replan_successor_json": json.dumps(
            {"schema_version": "turn_replan_successor_v0", "mode": "settle_no_followup"}
        ),
    }
    rc_nonterm, nonterm_out, _ = _run_json(
        *run_base,
        "--retry-failed-turn",
        cwd=project_dir,
        home_dir=home_dir,
        env_extra={
            "VT_CODEX_PROMPT_LOG": str(prompt_log),
            "VT_CODEX_RESULT_JSON": json.dumps(nonterm_payload),
        },
    )
    assert rc_nonterm != 0, nonterm_out
    assert nonterm_out["status"] == "failed"
    assert nonterm_out["validation_stage"] == "host_result_contract"
    assert _quota_spent_count(runtime_root, goal_id) == 0

    # Valid retry commits once and receives remediation context in prompt.
    valid_payload = {
        "replan_successor_json": json.dumps(
            {
                "schema_version": "turn_replan_successor_v0",
                "mode": "create_successor",
                "text": "Recovered successor item",
                "priority": "P1",
                "action_kind": "implement",
                "target_key": "vt-r02-recovered",
            }
        )
    }
    rc_rec, rec_out, proc_rec = _run_json(
        *run_base,
        "--retry-failed-turn",
        cwd=project_dir,
        home_dir=home_dir,
        env_extra={
            "VT_CODEX_PROMPT_LOG": str(prompt_log),
            "VT_CODEX_RESULT_JSON": json.dumps(valid_payload),
        },
    )
    assert rc_rec == 0, (rec_out, proc_rec.stderr)
    assert rec_out["status"] == "committed"
    assert _quota_spent_count(runtime_root, goal_id) == 1
    prompts_seen = json.loads(prompt_log.read_text(encoding="utf-8"))
    assert len(prompts_seen) == 3
    assert "replan_successor" in prompts_seen[1]

    rc_list, listed, _ = _run_json(
        *base_args, "todo", "list", "--goal-id", goal_id, cwd=project_dir, home_dir=home_dir
    )
    assert rc_list == 0
    succ_id = next(t["todo_id"] for t in listed["todos"] if t.get("target_key") == "vt-r02-recovered")

    # 2. Periodic review writeback fencing: lease mismatch, stale obligation/context basis, missing evidence.
    rc_cfg, _, proc_cfg = _run_json(
        *base_args,
        "configure-goal",
        "--goal-id",
        goal_id,
        "--execution-replan-after-turns",
        "1",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_cfg == 0, proc_cfg.stderr
    rc_claim2, _, proc_cl2 = _run_json(
        *base_args,
        "todo",
        "claim",
        "--goal-id",
        goal_id,
        "--todo-id",
        succ_id,
        "--agent-id",
        "worker-a",
        "--claimed-by",
        "worker-a",
        "--task-lease-idempotency-key",
        "vt-r02-lease-2",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_claim2 == 0, proc_cl2.stderr

    # Trigger periodic_review_due on the next turn after settling one effective turn.
    rc_g1, g1, _ = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "off",
        "--goal-id",
        goal_id,
        "--agent-id",
        "worker-a",
        "--todo-id",
        succ_id,
        "--turn-instance-id",
        "vt-r02-p1",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_g1 == 0 and g1["should_run"] is True
    rc_r1, r1, proc_r1 = _run_json(
        *base_args,
        "refresh-state",
        "--goal-id",
        goal_id,
        "--agent-id",
        "worker-a",
        "--todo-id",
        succ_id,
        "--turn-instance-id",
        "vt-r02-p1",
        "--task-lease-idempotency-key",
        "vt-r02-lease-2",
        "--task-lease-expected-version",
        "1",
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
    assert rc_r1 == 0 and r1["appended"] is True, proc_r1.stderr
    rc_s1, s1, proc_s1 = _run_json(
        *base_args,
        "quota",
        "spend-slot",
        "--goal-id",
        goal_id,
        "--agent-id",
        "worker-a",
        "--todo-id",
        succ_id,
        "--turn-instance-id",
        "vt-r02-p1",
        "--slots",
        "1",
        "--source",
        "heartbeat",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_s1 == 0 and s1["ok"] is True, proc_s1.stderr

    rc_g2, g2, _ = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "off",
        "--goal-id",
        goal_id,
        "--agent-id",
        "worker-a",
        "--todo-id",
        succ_id,
        "--turn-instance-id",
        "vt-r02-p2",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_g2 == 0
    obligation = g2["autonomous_replan_obligation"]
    stride_ctrl = g2["replan_action_packet"]["stride_control"]
    ref_context_id = stride_ctrl["reference_context_id"]
    obligation_id = obligation["obligation_id"]

    def _build_vision(*, ctx_id: str, ob_id: str, evidence_refs: list[str]) -> Path:
        sd = json.loads(json.dumps(stride_ctrl["minimal_example"]))
        sd["reference_context_id"] = ctx_id
        sd["reference_obligation_id"] = ob_id
        pkt = {
            "schema_version": "goal_vision_replan_contract_v0",
            "state": "vision_patch_proposed",
            "vision_patch": {"acceptance_summary": "Continue validated path."},
            "path_delta": {
                "schema_version": "goal_path_delta_v0",
                "outcome": "replan",
                "prior_assumption": "Current route holds.",
                "observed_reality": "Observed progress confirms route.",
                "retained": ["Current route"],
                "evidence_refs": evidence_refs,
            },
            "stride_decision": sd,
        }
        vp = tmp_path / "vt-r02-vision.json"
        vp.write_text(json.dumps(pkt), encoding="utf-8")
        return vp

    def _refresh_p2(vision_path: Path, *, lease_key: str = "vt-r02-lease-2", lease_ver: str = "1"):
        return _run_json(
            *base_args,
            "refresh-state",
            "--goal-id",
            goal_id,
            "--agent-id",
            "worker-a",
            "--todo-id",
            succ_id,
            "--turn-instance-id",
            "vt-r02-p2",
            "--task-lease-idempotency-key",
            lease_key,
            "--task-lease-expected-version",
            lease_ver,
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

    # Negative A: Stale task-lease version fails closed.
    vp_valid = _build_vision(ctx_id=ref_context_id, ob_id=obligation_id, evidence_refs=["evidence:vt-r02"])
    rc_bad_lease, bad_lease, _ = _refresh_p2(vp_valid, lease_key="wrong-lease-key", lease_ver="99")
    assert rc_bad_lease != 0 and bad_lease.get("appended") is not True

    # Negative B: Stale reference_context_id fails closed.
    vp_stale_ctx = _build_vision(
        ctx_id="replan-context-" + "c" * 24, ob_id=obligation_id, evidence_refs=["evidence:vt-r02"]
    )
    rc_bad_ctx, bad_ctx, _ = _refresh_p2(vp_stale_ctx)
    assert rc_bad_ctx != 0 and bad_ctx.get("appended") is not True
    assert bad_ctx["replan_transition"]["reason_code"] == "stride_review_basis_mismatch"

    # Negative C: Stale obligation_id fails closed.
    vp_stale_ob = _build_vision(
        ctx_id=ref_context_id, ob_id="replan-" + "0" * 16, evidence_refs=["evidence:vt-r02"]
    )
    rc_bad_ob, bad_ob, _ = _refresh_p2(vp_stale_ob)
    assert rc_bad_ob != 0 and bad_ob.get("appended") is not True

    # Negative D: Missing evidence_refs fails closed.
    vp_no_ev = _build_vision(ctx_id=ref_context_id, ob_id=obligation_id, evidence_refs=[])
    rc_no_ev, no_ev, _ = _refresh_p2(vp_no_ev)
    assert rc_no_ev != 0 and no_ev.get("appended") is not True

    # Positive: exact lease + exact context/obligation + evidence_refs succeeds cleanly.
    vp_ok = _build_vision(ctx_id=ref_context_id, ob_id=obligation_id, evidence_refs=["evidence:vt-r02"])
    rc_ok, ok_out, proc_ok = _refresh_p2(vp_ok)
    assert rc_ok == 0, (ok_out, proc_ok.stderr)
    assert ok_out["appended"] is True
    assert ok_out["autonomous_replan_ack"]["semantic_delta"]["accepted"] is True


def test_vt_turn_replan_03_manager_inbox_lifecycle_idempotency_and_revision_fencing(
    tmp_path: Path,
) -> None:
    """VT-TURN-REPLAN-03: Manager-inbox request/read/acknowledge/link/report + idempotency & revision fencing."""
    goal_id = "vt-inbox-life"
    project_dir, home_dir, _registry_path, _runtime_root, base_args = _bootstrap_goal(
        tmp_path, goal_id=goal_id, agents=("lead", "worker-a", "worker-b")
    )

    rc_todo, todo_payload, proc_todo = _run_json(
        *base_args,
        "todo",
        "add",
        "--goal-id",
        goal_id,
        "--role",
        "agent",
        "--claimed-by",
        "worker-a",
        "--text",
        "Linked inbox execution item",
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_todo == 0, proc_todo.stderr
    todo_id = str(todo_payload["todo_id"])

    def inbox(action: str, agent_id: str, *extra: str) -> tuple[int, dict[str, Any]]:
        rc, payload, _ = _run_json(
            *base_args,
            "manager-inbox",
            action,
            "--goal-id",
            goal_id,
            "--agent-id",
            agent_id,
            *extra,
            cwd=project_dir,
            home_dir=home_dir,
        )
        return rc, payload

    # 1. Request idempotency & conflict fence on --operation-id.
    brief_1 = _write_brief(tmp_path / "brief-1.json", purpose="Verify inbox lifecycle v1")
    rc_req1, req1 = inbox(
        "request",
        "lead",
        "--peer-agent-id",
        "worker-a",
        "--operation-id",
        "op-vt-inbox-1",
        "--brief-file",
        str(brief_1),
    )
    assert rc_req1 == 0, req1
    rid_1 = str(req1["request_id"])

    # Replay with identical operation-id & brief returns exact same request_id.
    rc_req1_rep, req1_rep = inbox(
        "request",
        "lead",
        "--peer-agent-id",
        "worker-a",
        "--operation-id",
        "op-vt-inbox-1",
        "--brief-file",
        str(brief_1),
    )
    assert rc_req1_rep == 0 and req1_rep["request_id"] == rid_1

    # Conflicting brief under identical operation-id fails closed.
    brief_conflict = _write_brief(tmp_path / "brief-conflict.json", purpose="Mutated purpose must fail")
    rc_conflict, conflict = inbox(
        "request",
        "lead",
        "--peer-agent-id",
        "worker-a",
        "--operation-id",
        "op-vt-inbox-1",
        "--brief-file",
        str(brief_conflict),
    )
    assert rc_conflict != 0 and conflict.get("ok") is not True

    # 2. Read --attention-only shows unassessed request; report before acknowledge fails closed.
    rc_read0, read0 = inbox("read", "worker-a", "--attention-only")
    assert rc_read0 == 0
    assert any(item["request_id"] == rid_1 for item in read0["items"])

    rc_early_rep, early_rep = inbox(
        "report",
        "worker-a",
        "--request-id",
        rid_1,
        "--phase",
        "conclusion",
        "--reply-text",
        "Premature conclusion",
    )
    assert rc_early_rep != 0 and early_rep.get("ok") is not True

    # 3. Acknowledge adopt, link work item, interim decision + final conclusion + idempotency/conflict.
    rc_ack, ack = inbox(
        "acknowledge",
        "worker-a",
        "--request-id",
        rid_1,
        "--decision",
        "adopt",
        "--reason",
        "Adopted for linked execution.",
    )
    assert rc_ack == 0 and ack["decision"] == "adopt", ack

    rc_link, linked = inbox(
        "link",
        "worker-a",
        "--request-id",
        rid_1,
        "--related-todo-id",
        todo_id,
    )
    assert rc_link == 0, linked

    # Peer requests reject interim --phase decision and require --phase conclusion.
    rc_dec, dec = inbox(
        "report",
        "worker-a",
        "--request-id",
        rid_1,
        "--phase",
        "decision",
        "--reply-text",
        "Interim progress note.",
    )
    assert rc_dec != 0 and dec.get("ok") is not True, dec

    conclusion_text = "Verified final conclusion for inbox lifecycle."
    rc_conc, conc = inbox(
        "report",
        "worker-a",
        "--request-id",
        rid_1,
        "--phase",
        "conclusion",
        "--reply-text",
        conclusion_text,
    )
    assert rc_conc == 0, conc

    # Idempotent replay of exact conclusion succeeds; conflicting text fails closed.
    rc_conc_rep, conc_rep = inbox(
        "report",
        "worker-a",
        "--request-id",
        rid_1,
        "--phase",
        "conclusion",
        "--reply-text",
        conclusion_text,
    )
    assert rc_conc_rep == 0, conc_rep

    rc_conc_bad, conc_bad = inbox(
        "report",
        "worker-a",
        "--request-id",
        rid_1,
        "--phase",
        "conclusion",
        "--reply-text",
        "Conflicting replacement text",
    )
    assert rc_conc_bad != 0 and conc_bad.get("ok") is not True

    # 4. Defer & reject dispositions + revision fencing on acknowledge & report.
    brief_2 = _write_brief(tmp_path / "brief-2.json", purpose="Verify defer and revision fence")
    rc_req2, req2 = inbox(
        "request",
        "lead",
        "--peer-agent-id",
        "worker-b",
        "--operation-id",
        "op-vt-inbox-2",
        "--brief-file",
        str(brief_2),
    )
    assert rc_req2 == 0
    rid_2 = str(req2["request_id"])

    # Wrong revision fails closed on acknowledge.
    rc_bad_rev_ack, bad_rev_ack = inbox(
        "acknowledge",
        "worker-b",
        "--request-id",
        rid_2,
        "--decision",
        "defer",
        "--reason",
        "Wrong revision attempt",
        "--request-revision",
        "2",
    )
    assert rc_bad_rev_ack != 0 and bad_rev_ack.get("ok") is not True

    rc_defer, defer_ack = inbox(
        "acknowledge",
        "worker-b",
        "--request-id",
        rid_2,
        "--decision",
        "defer",
        "--reason",
        "Waiting for revised scope.",
    )
    assert rc_defer == 0 and defer_ack["decision"] == "defer", defer_ack

    # Reporting with wrong revision 2 fails closed; reporting with revision 1 succeeds.
    rc_stale_rep, stale_rep = inbox(
        "report",
        "worker-b",
        "--request-id",
        rid_2,
        "--phase",
        "conclusion",
        "--reply-text",
        "Wrong revision conclusion",
        "--request-revision",
        "2",
    )
    assert rc_stale_rep != 0 and stale_rep.get("ok") is not True

    rc_rev1_rep, rev1_rep = inbox(
        "report",
        "worker-b",
        "--request-id",
        rid_2,
        "--phase",
        "conclusion",
        "--reply-text",
        "Deferred on revision 1 until prerequisite arrives.",
        "--request-revision",
        "1",
    )
    assert rc_rev1_rep == 0, rev1_rep

    # Third request verifies reject disposition cleanly.
    brief_3 = _write_brief(tmp_path / "brief-3.json", purpose="Verify reject disposition")
    rc_req3, req3 = inbox(
        "request",
        "lead",
        "--peer-agent-id",
        "worker-b",
        "--operation-id",
        "op-vt-inbox-3",
        "--brief-file",
        str(brief_3),
    )
    assert rc_req3 == 0
    rid_3 = str(req3["request_id"])
    rc_rej, rej = inbox(
        "acknowledge",
        "worker-b",
        "--request-id",
        rid_3,
        "--decision",
        "reject",
        "--reason",
        "Out of current scope.",
    )
    assert rc_rej == 0 and rej["decision"] == "reject", rej
    rc_rej_rep, rej_rep = inbox(
        "report",
        "worker-b",
        "--request-id",
        rid_3,
        "--phase",
        "conclusion",
        "--reply-text",
        "Declined with explicit scope boundary.",
    )
    assert rc_rej_rep == 0, rej_rep


def test_vt_turn_replan_04_peer_return_read_token_attention_and_cross_agent_isolation(
    tmp_path: Path,
) -> None:
    """VT-TURN-REPLAN-04: Peer return read_token consumption, attention clearing, and cross-agent isolation."""
    goal_id = "vt-peer-return"
    project_dir, home_dir, _registry, _runtime_root, base_args = _bootstrap_goal(
        tmp_path, goal_id=goal_id, agents=("lead", "reviewer", "observer")
    )

    def inbox(
        action: str,
        agent_id: str,
        *extra: str,
        env_extra: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        rc, payload, _ = _run_json(
            *base_args,
            "manager-inbox",
            action,
            "--goal-id",
            goal_id,
            "--agent-id",
            agent_id,
            *extra,
            cwd=project_dir,
            home_dir=home_dir,
            env_extra=env_extra,
        )
        return rc, payload

    brief = _write_brief(tmp_path / "peer-brief.json", purpose="Independent peer verification")
    rc_req, req = inbox(
        "request",
        "lead",
        "--peer-agent-id",
        "reviewer",
        "--operation-id",
        "op-vt-peer-ret-1",
        "--brief-file",
        str(brief),
    )
    assert rc_req == 0, req
    rid = str(req["request_id"])

    # Cross-agent isolation: observer cannot acknowledge or report on reviewer's request.
    rc_obs_ack, obs_ack = inbox(
        "acknowledge",
        "observer",
        "--request-id",
        rid,
        "--decision",
        "adopt",
        "--reason",
        "Unauthorized observer attempt",
    )
    assert rc_obs_ack != 0 and obs_ack.get("ok") is not True

    # Unregistered agent fails closed on read and request.
    rc_ghost_read, ghost_read = inbox("read", "ghost")
    assert rc_ghost_read != 0 and ghost_read.get("ok") is not True

    rc_ack, _ = inbox(
        "acknowledge",
        "reviewer",
        "--request-id",
        rid,
        "--decision",
        "adopt",
        "--reason",
        "Reviewing independently.",
    )
    assert rc_ack == 0
    rc_rep, _ = inbox(
        "report",
        "reviewer",
        "--request-id",
        rid,
        "--phase",
        "conclusion",
        "--reply-text",
        "Verified independent peer result.",
    )
    assert rc_rep == 0

    # Observer sees zero peer returns; lead sees unconsumed return WITHOUT acknowledge_command before Turn admission.
    rc_obs_read, obs_read = inbox("read", "observer", "--attention-only")
    assert rc_obs_read == 0
    assert (obs_read.get("peer_returns") or {}).get("items", []) == []

    rc_pre_read, pre_read = inbox("read", "lead", "--attention-only")
    assert rc_pre_read == 0
    assert len(pre_read["peer_returns"]["items"]) == 1
    pre_item = pre_read["peer_returns"]["items"][0]
    assert pre_item["request_id"] == rid
    assert pre_item["text"] == "Verified independent peer result."
    assert "acknowledge_command" not in pre_item

    # Attempting acknowledge-return before Turn admission / without read_token fails closed.
    rc_early_cons, early_cons = inbox(
        "acknowledge-return",
        "lead",
        "--request-id",
        rid,
        "--turn-instance-id",
        "vt-ret-turn-1",
        "--disposition",
        "accepted",
    )
    assert rc_early_cons != 0 and early_cons.get("ok") is not True

    # Bind lead's Antigravity thread & admit a live Turn so bound read issues acknowledge_command (read_token).
    conv_id = "vt-lead-agy-conv"
    rc_bind, bind_out, proc_bind = _run_json(
        *base_args,
        "bind-agent-thread",
        "--goal-id",
        goal_id,
        "--agent-id",
        "lead",
        "--host-surface",
        "agy",
        "--thread-id",
        conv_id,
        "--execute",
        cwd=project_dir,
        home_dir=home_dir,
    )
    assert rc_bind == 0 and bind_out["ok"] is True, proc_bind.stderr

    lead_todo_id, _ = _add_and_claim_todo(
        base_args,
        goal_id=goal_id,
        agent_id="lead",
        text="Lead work item consuming peer return",
        lease_key="vt-r04-lease-1",
        cwd=project_dir,
        home_dir=home_dir,
    )
    lead_env = {"ANTIGRAVITY_CONVERSATION_ID": conv_id}
    rc_guard, guard, proc_guard = _run_json(
        *base_args,
        "quota",
        "should-run",
        "--runtime-profile",
        "antigravity_app",
        "--context-delivery",
        "auto",
        "--goal-id",
        goal_id,
        "--agent-id",
        "lead",
        "--todo-id",
        lead_todo_id,
        "--turn-instance-id",
        "vt-ret-turn-1",
        cwd=project_dir,
        home_dir=home_dir,
        env_extra=lead_env,
    )
    assert rc_guard == 0 and guard["ok"] is True, proc_guard.stderr

    # Foreign conversation id or wrong turn-instance-id must NOT receive acknowledge_command.
    rc_wrong_conv, wrong_conv = inbox(
        "read",
        "lead",
        "--attention-only",
        env_extra={"ANTIGRAVITY_CONVERSATION_ID": "foreign-agy-conv"},
    )
    assert rc_wrong_conv == 0
    assert "acknowledge_command" not in wrong_conv["peer_returns"]["items"][0]

    rc_wrong_turn, wrong_turn = inbox(
        "read",
        "lead",
        "--attention-only",
        "--turn-instance-id",
        "wrong-turn-id",
        env_extra=lead_env,
    )
    assert rc_wrong_turn == 0
    assert "acknowledge_command" not in wrong_turn["peer_returns"]["items"][0]

    # Exact bound read issues acknowledge_command bound to the admitted Turn.
    rc_bound, bound = inbox("read", "lead", "--attention-only", env_extra=lead_env)
    assert rc_bound == 0
    bound_item = next(r for r in bound["peer_returns"]["items"] if r["request_id"] == rid)
    ack_cmd = str(bound_item["acknowledge_command"])
    assert "acknowledge-return" in ack_cmd
    assert "vt-ret-turn-1" in ack_cmd

    # Negative: wrong turn-instance-id fails closed; observer cannot consume lead's return.
    rc_bad_turn, bad_turn = inbox(
        "acknowledge-return",
        "lead",
        "--request-id",
        rid,
        "--turn-instance-id",
        "wrong-turn-id",
        "--disposition",
        "accepted",
        env_extra=lead_env,
    )
    assert rc_bad_turn != 0 and bad_turn.get("ok") is not True

    rc_obs_steal, obs_steal = inbox(
        "acknowledge-return",
        "observer",
        "--request-id",
        rid,
        "--turn-instance-id",
        "vt-ret-turn-1",
        "--disposition",
        "accepted",
        env_extra=lead_env,
    )
    assert rc_obs_steal != 0 and obs_steal.get("ok") is not True

    # Positive: valid bound acknowledge-return consumes peer return, clears attention, and replays idempotently.
    token_args = ("--read-token", str(bound_item["read_token"])) if "read_token" in bound_item else ()
    rc_cons, cons = inbox(
        "acknowledge-return",
        "lead",
        "--request-id",
        rid,
        "--turn-instance-id",
        "vt-ret-turn-1",
        "--disposition",
        "accepted",
        *token_args,
        env_extra=lead_env,
    )
    assert rc_cons == 0 and cons["ok"] is True, cons

    rc_post_read, post_read = inbox("read", "lead", "--attention-only", env_extra=lead_env)
    assert rc_post_read == 0
    assert (post_read.get("peer_returns") or {}).get("items", []) == []

    rc_cons_rep, cons_rep = inbox(
        "acknowledge-return",
        "lead",
        "--request-id",
        rid,
        "--turn-instance-id",
        "vt-ret-turn-1",
        "--disposition",
        "accepted",
        *token_args,
        env_extra=lead_env,
    )
    assert rc_cons_rep == 0 and cons_rep["ok"] is True, cons_rep

    # Conflicting disposition on an already-consumed return must fail closed.
    rc_cons_conflict, cons_conflict = inbox(
        "acknowledge-return",
        "lead",
        "--request-id",
        rid,
        "--turn-instance-id",
        "vt-ret-turn-1",
        "--disposition",
        "rejected",
        *token_args,
        env_extra=lead_env,
    )
    assert rc_cons_conflict != 0 and cons_conflict.get("ok") is not True

    # Follow-up conclusion update re-surfaces attention under its own result_key until consumed.
    rc_upd, upd = inbox(
        "report",
        "reviewer",
        "--request-id",
        rid,
        "--phase",
        "conclusion",
        "--update-id",
        "followup-1",
        "--reply-text",
        "Verified follow-up amendment.",
    )
    assert rc_upd == 0, upd
    result_key = str(upd["result_key"])
    assert result_key != "conclusion"

    rc_upd_read, upd_read = inbox("read", "lead", "--attention-only", env_extra=lead_env)
    assert rc_upd_read == 0
    upd_item = next(
        r
        for r in upd_read["peer_returns"]["items"]
        if r["request_id"] == rid and r.get("result_key") == result_key
    )
    assert "acknowledge_command" in upd_item

    # Deferring a peer return keeps it in attention until finalized with accepted or rejected.
    upd_token_args = ("--read-token", str(upd_item["read_token"])) if "read_token" in upd_item else ()
    rc_upd_def, upd_def = inbox(
        "acknowledge-return",
        "lead",
        "--request-id",
        rid,
        "--result-key",
        result_key,
        "--turn-instance-id",
        "vt-ret-turn-1",
        "--disposition",
        "deferred",
        *upd_token_args,
        env_extra=lead_env,
    )
    assert rc_upd_def == 0 and upd_def["ok"] is True, upd_def

    rc_def_read, def_read = inbox("read", "lead", "--attention-only", env_extra=lead_env)
    assert rc_def_read == 0
    assert any(
        r["request_id"] == rid and r.get("result_key") == result_key
        for r in (def_read.get("peer_returns") or {}).get("items", [])
    )

    rc_upd_rej, upd_rej = inbox(
        "acknowledge-return",
        "lead",
        "--request-id",
        rid,
        "--result-key",
        result_key,
        "--turn-instance-id",
        "vt-ret-turn-1",
        "--disposition",
        "rejected",
        *upd_token_args,
        env_extra=lead_env,
    )
    assert rc_upd_rej == 0 and upd_rej["ok"] is True, upd_rej

    rc_final_read, final_read = inbox("read", "lead", "--attention-only", env_extra=lead_env)
    assert rc_final_read == 0
    assert (final_read.get("peer_returns") or {}).get("items", []) == []
