"""Tests for unified Agent-proposed context strategy (KeepRaw / FoldToReceipt / EpochReset)."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

from loopx.capabilities.context_strategy import (
    prepare_planned_iteration_context_for_strategy,
    read_context_strategy_state,
    record_candidate_session_binding_for_epoch_reset,
    resolve_context_strategy_config,
    restore_session_binding_on_unsettled_epoch_reset,
)
from loopx.capabilities.context_strategy.turn_hooks import (
    context_strategy_settlement_registration,
    context_strategy_turn_registration,
    evaluate_and_commit_turn_context_strategy,
)
from loopx.control_plane.projects.registry_codec import (
    SOURCE_SESSION_PROFILE_ID,
    source_session_registry_transaction,
)
from loopx.control_plane.quota.turn_envelope import (
    adjudicate_context_strategy_adoption,
    parse_context_strategy_proposal,
    resolve_host_context_strategy_execution,
)
from loopx.control_plane.turn_driver.codex_sessions import (
    _read_codex_cli_session_document,
    _store_codex_cli_session,
)


def _proposal_json(
    *,
    operator: str = "EpochReset",
    boundary: str = "todo_settled",
    rationale: str = "Todo exploration settled; carry verified receipt forward.",
    retain_raw_dependency: str = "",
    failure_facts: list[str] | None = None,
    open_obligations: list[str] | None = None,
    next_command: list[str] | str | None = None,
) -> str:
    payload: dict[str, object] = {
        "schema_version": "turn_context_strategy_proposal_v0",
        "proposed_operator": operator,
        "boundary_kind": boundary,
        "rationale": rationale,
        "retain_raw_dependency": retain_raw_dependency,
        "failure_facts": failure_facts or ["probe_a: regex failed on nested brackets"],
        "open_obligations": open_obligations or ["verify_todo_2_parser"],
    }
    if next_command is not None:
        payload["next_command"] = next_command
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def test_configuration_discovery_defers_execution_and_preserves_exports() -> None:
    probe = '''import sys
from loopx.capabilities import context_strategy as strategy
assert strategy.resolve_context_strategy_config() == {"mode": "off", "enabled": False}
assert strategy.resolve_context_strategy_config(cli_mode="auto") == {"mode": "auto", "enabled": True}
assert "loopx.capabilities.context_strategy.turn_hooks" not in sys.modules
assert set(strategy.__all__) <= set(dir(strategy))
from loopx.capabilities.context_strategy import turn_hooks
for name in strategy.__all__:
    assert getattr(strategy, name) is getattr(turn_hooks, name), name
try:
    strategy.missing_context_strategy_export
except AttributeError:
    pass
else:
    raise AssertionError("unknown capability export was accepted")
'''
    observed = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, timeout=30)
    assert observed.returncode == 0, observed.stderr


def test_default_off_and_explicit_off_override_goal_policy(tmp_path: Path) -> None:
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "goals": [
                    {
                        "id": "g1",
                        "policy": {"context_strategy": {"mode": "auto"}},
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    # Unconfigured goal defaults to off.
    assert resolve_context_strategy_config(registry_path=registry, goal_id="other") == {
        "mode": "off",
        "enabled": False,
    }
    # Goal policy auto enables when CLI flag is omitted.
    auto_cfg = resolve_context_strategy_config(registry_path=registry, goal_id="g1")
    assert auto_cfg["mode"] == "auto" and auto_cfg["enabled"] is True

    # Explicit CLI --context-strategy-mode off strictly overrides Goal policy auto.
    off_cfg = resolve_context_strategy_config(
        cli_mode="off", registry_path=registry, goal_id="g1",
    )
    assert off_cfg == {"mode": "off", "enabled": False}

    # Disabled registration declares zero readback slots and zero prompt/schema mutations.
    reg = context_strategy_turn_registration(
        {},
        runtime_root=tmp_path / "rt",
        goal_id="g1",
        agent_id="a1",
        strategy_config=off_cfg,
    )
    assert reg.readback_slots == ()
    assert reg.producer() == {
        "readback": {},
        "context_fields": {},
        "instructions": [],
        "result_fields": {},
    }


def test_lifecycle_only_registry_cannot_supply_runtime_context_strategy(tmp_path: Path) -> None:
    from argparse import Namespace
    from loopx.cli_commands.turn_host_request import resolve_turn_plan_configs

    registry = tmp_path / "registry.json"
    auto = {"mode": "auto"}
    source = {
        "profile_id": SOURCE_SESSION_PROFILE_ID,
        "goals": [{"id": "g1", "policy": {"context_strategy": auto}}],
    }
    with source_session_registry_transaction(registry, operation="test", create=lambda: source) as transaction:
        transaction.commit(source)
    assert resolve_context_strategy_config(
        registry_path=registry, goal_id="g1", decision={"context_strategy": auto}
    ) == {"mode": "off", "enabled": False}
    args = Namespace(goal_id="g1")
    strategy, config = resolve_turn_plan_configs(args, registry, {"context_strategy": auto})
    assert strategy["mode"] == "off" and not config["active"]
    # Missing optional policy still permits the ordinary decision fallback.
    fallback, _ = resolve_turn_plan_configs(args, tmp_path / "absent.json", {"context_strategy": auto})
    assert fallback["mode"] == "auto"


def test_parse_proposal_zero_extra_call_variants() -> None:
    implicit = parse_context_strategy_proposal(proposal_json="")
    assert implicit["status"] == "implicit_keep_raw"
    assert implicit["proposed_operator"] == "KeepRaw"

    malformed = parse_context_strategy_proposal(proposal_json="{bad-json")
    assert malformed["status"] == "malformed_proposal"
    assert malformed["proposed_operator"] == "KeepRaw"
    assert malformed["rejection_reason"] == "proposal_json_invalid_syntax"

    valid = parse_context_strategy_proposal(
        proposal_json=_proposal_json(
            operator="EpochReset",
            next_command=["git", "status", "--short"],
        )
    )
    assert valid["status"] == "explicit_proposal"
    assert valid["proposed_operator"] == "EpochReset"
    assert valid["prefetch_safety"]["allowed"] is True


def test_host_capabilities_routing_separates_proposal_from_host_carrier() -> None:
    # 1. codex-cli (boundary CLI without fold_and_prefetch) promotes settled FoldToReceipt
    #    to fresh-session EpochReset, but rejects active_hypothesis FoldToReceipt to KeepRaw.
    settled_codex = resolve_host_context_strategy_execution(
        proposed_operator="FoldToReceipt",
        boundary_kind="todo_settled",
        host_id="codex-cli",
        supported_capabilities=("epoch_reset", "quiet_turn", "managed_thread_resume"),
    )
    assert settled_codex["effective_operator_candidate"] == "EpochReset"
    assert settled_codex["planned_execution"] == "promote_settled_fold_to_epoch_reset"
    assert settled_codex["replaces_prior_history"] is True
    assert settled_codex["cold_prefix_rebuilt"] is True

    intra_codex = resolve_host_context_strategy_execution(
        proposed_operator="FoldToReceipt",
        boundary_kind="active_hypothesis",
        host_id="codex-cli",
        supported_capabilities=("epoch_reset", "quiet_turn", "managed_thread_resume"),
    )
    assert intra_codex["effective_operator_candidate"] == "KeepRaw"
    assert intra_codex["replaces_prior_history"] is False
    assert (
        intra_codex["host_downgrade_reason"]
        == "host_lacks_span_fold_and_native_resume_retains_history"
    )

    # 2. codex-cli-hooks and dsh execute FoldToReceipt in-span without cold-prefix rebuild.
    hooks_fold = resolve_host_context_strategy_execution(
        proposed_operator="FoldToReceipt",
        boundary_kind="todo_settled",
        host_id="codex-cli-hooks",
        supported_capabilities=("epoch_reset", "fold_and_prefetch", "quiet_turn", "compact_hook"),
    )
    assert hooks_fold["effective_operator_candidate"] == "FoldToReceipt"
    assert hooks_fold["planned_execution"] == "span_fold_to_receipt"
    assert hooks_fold["cold_prefix_rebuilt"] is False

    # 3. Counterexample (#9711): when native resume is locked and retains rollout history,
    #    appending a receipt cannot replace old input -> downgraded to KeepRaw.
    locked_resume = resolve_host_context_strategy_execution(
        proposed_operator="EpochReset",
        boundary_kind="todo_settled",
        host_id="codex-cli",
        supported_capabilities=("epoch_reset", "managed_thread_resume"),
        forced_session_mode="resume_locked",
    )
    assert locked_resume["effective_operator_candidate"] == "KeepRaw"
    assert locked_resume["replaces_prior_history"] is False
    assert locked_resume["host_downgrade_reason"] == "native_resume_retains_history"

    # 4. Host lacking epoch_reset (e.g. codex-app-server fork-only descriptor) downgrades to KeepRaw.
    no_reset_host = resolve_host_context_strategy_execution(
        proposed_operator="EpochReset",
        boundary_kind="todo_settled",
        host_id="codex-app-server",
        supported_capabilities=("session_fork", "managed_thread_resume"),
    )
    assert no_reset_host["effective_operator_candidate"] == "KeepRaw"
    assert no_reset_host["host_downgrade_reason"] == "host_lacks_epoch_reset"


def test_keep_raw_counterexamples_active_dependency_and_shallow_span(tmp_path: Path) -> None:
    src = tmp_path / "ledger.jsonl"
    src.write_text('{"turn":1}\n', encoding="utf-8")
    source_ref = {"path": str(src), "sha256": "a" * 64}

    # Counterexample A: Agent is mid-hypothesis / cites raw failure dependency -> KeepRaw.
    raw_dep = adjudicate_context_strategy_adoption(
        proposal_json=_proposal_json(
            operator="EpochReset",
            boundary="active_hypothesis",
            retain_raw_dependency="Next fix requires exact line numbers from failing stack trace in live context",
        ),
        host_id="codex-cli",
        supported_capabilities=("epoch_reset", "managed_thread_resume"),
        context_epoch="epoch:g1:0",
        result_kind="validated_progress",
        turn_settled=True,
        source_ref=source_ref,
        baseline_history_tokens=6000,
        replacement_tokens=180,
        parent_prefix_tokens=1000,
    )
    assert raw_dep["agent_proposal"]["proposed_operator"] == "EpochReset"
    assert raw_dep["core_adoption"]["adopted_operator"] == "KeepRaw"
    assert raw_dep["core_adoption"]["fallback_reason"] == "agent_declared_raw_dependency"
    assert raw_dep["core_adoption"]["next_turn_session_action"] == "resume"

    # Counterexample B: Repair-required unverified failure -> Core forces KeepRaw even without retain_raw_dependency.
    repair_turn = adjudicate_context_strategy_adoption(
        proposal_json=_proposal_json(operator="EpochReset", boundary="todo_settled"),
        host_id="codex-cli",
        supported_capabilities=("epoch_reset", "managed_thread_resume"),
        context_epoch="epoch:g1:0",
        result_kind="repair_required",
        turn_settled=True,
        source_ref=source_ref,
        baseline_history_tokens=6000,
        replacement_tokens=180,
        parent_prefix_tokens=1000,
    )
    assert repair_turn["core_adoption"]["adopted_operator"] == "KeepRaw"
    assert repair_turn["core_adoption"]["fallback_reason"] == "unverified_or_repair_turn_retains_raw"

    # Counterexample C: Shallow span where savings do not beat receipt + cold-prefix amortization -> KeepRaw.
    shallow = adjudicate_context_strategy_adoption(
        proposal_json=_proposal_json(operator="EpochReset", boundary="todo_settled"),
        host_id="codex-cli",
        supported_capabilities=("epoch_reset", "managed_thread_resume"),
        context_epoch="epoch:g1:0",
        result_kind="validated_completion",
        turn_settled=True,
        source_ref=source_ref,
        baseline_history_tokens=260,
        replacement_tokens=190,
        parent_prefix_tokens=1200,  # cold amortization = 1200 / 20 = 60 -> net = 260 - 190 - 60 = 10 < 64
    )
    assert shallow["agent_proposal"]["proposed_operator"] == "EpochReset"
    assert shallow["host_execution"]["effective_operator_candidate"] == "EpochReset"
    assert shallow["core_adoption"]["adopted_operator"] == "KeepRaw"
    assert shallow["core_adoption"]["fallback_reason"] == "insufficient_amortized_net_savings"

    # Unsafe shell injection in next_command is deterministically rejected to KeepRaw.
    unsafe_cmd = adjudicate_context_strategy_adoption(
        proposal_json=_proposal_json(
            operator="EpochReset",
            boundary="todo_settled",
            next_command="git status; rm -rf .",
        ),
        host_id="codex-cli",
        supported_capabilities=("epoch_reset", "managed_thread_resume"),
        context_epoch="epoch:g1:0",
        result_kind="validated_completion",
        turn_settled=True,
        source_ref=source_ref,
        baseline_history_tokens=6000,
        replacement_tokens=180,
        parent_prefix_tokens=1000,
    )
    assert unsafe_cmd["core_adoption"]["adopted_operator"] == "KeepRaw"
    assert str(unsafe_cmd["core_adoption"]["fallback_reason"]).startswith("prefetch_command_disallowed:")


def test_end_to_end_settlement_stages_fresh_turn_and_rollback_preserves_prior_session(
    tmp_path: Path,
) -> None:
    runtime_root = tmp_path / "runtime"
    workspace = tmp_path / "repo"
    workspace.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=workspace, check=True)
    (workspace / "hello.txt").write_text("v1\n", encoding="utf-8")

    goal_id = "goal-auto-cs"
    agent_id = "agent-bench"
    lineage = {"goal_id": goal_id, "agent_id": agent_id, "todo_id": "todo_1"}
    _store_codex_cli_session(
        runtime_root,
        lineage=lineage,
        session_id="sess-turn-1-original",
        session_scope="agent",
        session_profile_digest="prof-1",
        goal_ref={"goal_id": goal_id},
    )

    strategy_cfg = {
        "mode": "auto",
        "enabled": True,
        # Simulate substantial settled Todo 1 exploration span (~1,800 tokens).
        "exploratory_history_text": ("trace_step: verified bounds and ruled out quadratic scan. " * 160),
    }
    plan_t1 = {
        "host": {"kind": "codex-cli"},
        "session": {"action": "resume", "context_policy": {"mode": "resume", "binding_scope": "agent"}},
        "transaction": {"turn_key": "sha256:" + "1" * 64},
        "route": {"selected_todo": {"todo_id": "todo_1"}},
    }
    result_t1 = {
        "turn_key": "sha256:" + "1" * 64,
        "result_kind": "validated_completion",
        "summary": "Completed Todo 1 indexing kernel and verified unit tests.",
        "work_evidence": ["updated hello.txt"],
        "validation_evidence": ["pytest -q passed"],
        "context_strategy_proposal_json": _proposal_json(
            operator="EpochReset",
            boundary="todo_settled",
            failure_facts=["quadratic scan exceeded 200ms budget"],
            open_obligations=["implement Todo 2 SIMD fastpath"],
            next_command=["git", "status", "--short"],
        ),
    }
    receipt_t1 = evaluate_and_commit_turn_context_strategy(
        plan=plan_t1,
        result=result_t1,
        evidence={"task_validation": {"ok": True}, "writeback": {"ok": True}},
        runtime_root=runtime_root,
        goal_id=goal_id,
        agent_id=agent_id,
        project=workspace,
        strategy_config=strategy_cfg,
    )
    assert receipt_t1["agent_proposal"]["proposed_operator"] == "EpochReset"
    assert receipt_t1["host_execution"]["planned_execution"] == "fresh_session_epoch_reset"
    assert receipt_t1["core_adoption"]["adopted_operator"] == "EpochReset"
    assert receipt_t1["core_adoption"]["status"] == "staged_for_next_turn"
    assert receipt_t1["core_adoption"]["next_turn_session_action"] == "start_new"
    assert receipt_t1["core_adoption"]["metrics"]["amortized_net_savings_tokens"] >= 64

    # Preview-only planning (`persist_backup=False`) sees `fresh` without creating a backup mutation.
    preview_ctx, preview_handoff = prepare_planned_iteration_context_for_strategy(
        runtime_root=runtime_root,
        goal_id=goal_id,
        agent_id=agent_id,
        todo_id="todo_2",
        host="codex-cli",
        requested_iteration_context="resume",
        session_scope="agent",
        strategy_config=strategy_cfg,
        persist_backup=False,
    )
    assert preview_ctx == "fresh"
    assert preview_handoff is not None
    state_after_preview = read_context_strategy_state(
        runtime_root, goal_id=goal_id, agent_id=agent_id, session_scope="agent",
    )
    assert "prior_session_binding_backup" not in state_after_preview

    # Executing Turn 2 preparation snapshots the original session and switches to `fresh`.
    exec_ctx, exec_handoff = prepare_planned_iteration_context_for_strategy(
        runtime_root=runtime_root,
        goal_id=goal_id,
        agent_id=agent_id,
        todo_id="todo_2",
        host="codex-cli",
        requested_iteration_context="resume",
        session_scope="agent",
        strategy_config=strategy_cfg,
        persist_backup=True,
        candidate_turn_key="epoch-candidate-turn-2",
    )
    assert exec_ctx == "fresh"
    assert "hello.txt" in str(exec_handoff.get("prefetched_output") or "")

    # Turn 2 context hook delivers public-safe handoff receipt + result schema field.
    reg_t2 = context_strategy_turn_registration(
        {"host": {"kind": "codex-cli"}, "session": {"context_policy": {"binding_scope": "agent"}}},
        runtime_root=runtime_root,
        goal_id=goal_id,
        agent_id=agent_id,
        strategy_config=strategy_cfg,
    )
    produced_t2 = reg_t2.producer()
    delivered_handoff = produced_t2["context_fields"]["context_strategy_contract"]["handoff_receipt"]
    assert delivered_handoff["adopted_operator"] == "EpochReset"
    assert "quadratic scan exceeded 200ms budget" in delivered_handoff["preserved_failure_facts"]
    assert "implement Todo 2 SIMD fastpath" in delivered_handoff["preserved_open_obligations"]
    assert "path" not in delivered_handoff  # public-safe: no raw host filesystem path leaked
    assert "context_strategy_proposal_json" in produced_t2["result_fields"]

    # Simulate candidate Turn 2 writing a new session ID and then FAILING task validation:
    # `restore_session_binding_on_unsettled_epoch_reset` restores `sess-turn-1-original`.
    candidate_doc = _store_codex_cli_session(
        runtime_root,
        lineage={"goal_id": goal_id, "agent_id": agent_id, "todo_id": "todo_2"},
        session_id="sess-turn-2-unverified",
        session_scope="agent",
        session_profile_digest="prof-1",
        goal_ref={"goal_id": goal_id},
    )
    assert record_candidate_session_binding_for_epoch_reset(
        runtime_root=runtime_root,
        goal_id=goal_id,
        agent_id=agent_id,
        session_scope="agent",
        candidate_document=candidate_doc,
        candidate_turn_key="epoch-candidate-turn-2",
    ) is True
    restored = restore_session_binding_on_unsettled_epoch_reset(
        runtime_root=runtime_root,
        goal_id=goal_id,
        agent_id=agent_id,
        session_scope="agent",
        strategy_config=strategy_cfg,
        turn_result={"ok": False, "status": "failed", "failed_phase": "validation"},
        candidate_turn_key="epoch-candidate-turn-2",
    )
    assert restored is True
    doc_after_rollback = _read_codex_cli_session_document(
        runtime_root,
        lineage={"goal_id": goal_id, "agent_id": agent_id, "todo_id": "todo_2"},
        session_scope="agent",
    )
    assert doc_after_rollback is not None
    assert doc_after_rollback["session_id"] == "sess-turn-1-original"

    # When Turn 2 subsequently succeeds with implicit KeepRaw, settlement finalizes
    # the EpochReset adoption and clears pending_handoff.
    settle_reg = context_strategy_settlement_registration(
        {},
        runtime_root=runtime_root,
        goal_id=goal_id,
        agent_id=agent_id,
        project=workspace,
        strategy_config={"mode": "auto", "enabled": True},
    )
    assert settle_reg is not None
    receipt_t2 = settle_reg.callback(
        {
            "host": {"kind": "codex-cli"},
            "session": {"action": "start_new", "context_policy": {"mode": "fresh", "binding_scope": "agent"}},
            "transaction": {"turn_key": "sha256:" + "2" * 64},
        },
        {
            "turn_key": "sha256:" + "2" * 64,
            "result_kind": "validated_progress",
            "summary": "Started Todo 2 SIMD prototype; keeping live context for active benchmark.",
            "context_strategy_proposal_json": "",
        },
        {"task_validation": {"ok": True}, "writeback": {"ok": True}},
    )
    assert receipt_t2["agent_proposal"]["status"] == "implicit_keep_raw"
    assert receipt_t2["core_adoption"]["adopted_operator"] == "KeepRaw"
    final_state = read_context_strategy_state(
        runtime_root, goal_id=goal_id, agent_id=agent_id, session_scope="agent",
    )
    assert final_state["pending_handoff"] is None
    assert final_state["last_settled_epoch_reset"]["status"] == "adopted_and_settled"


def _codex_context_server(invocations_log: Path, *, session_prefix: str = "sess-native") -> str:
    """Serve selection separately so only work calls advance the scripted rollout."""
    return f"""#!{sys.executable}
import json, os, sys
from pathlib import Path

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

codex_home = Path(os.environ["CODEX_HOME"])
log_path = Path({str(invocations_log)!r})
existing_lines = log_path.read_text(encoding="utf-8").splitlines() if log_path.exists() else []
turn_idx = len(existing_lines) + 1
is_resume = False
session_id = f"{session_prefix}-{{turn_idx}}"

for raw in sys.stdin:
    line = raw.strip()
    if not line:
        continue
    req = json.loads(line)
    method, req_id, params = req.get("method"), req.get("id"), req.get("params") or {{}}
    if method == "initialize":
        _send({{"id": req_id, "result": {{"userAgent": "codex-cli/0.169.1"}}}})
    elif method in ("thread/start", "thread/resume"):
        is_resume = method == "thread/resume"
        session_id = params.get("threadId") or f"{session_prefix}-{{turn_idx}}"
        cwd = params.get("cwd") or os.getcwd()
        sandbox = {{"type": "readOnly"}}
        if 'sandbox_mode="workspace-write"' in args:
            sandbox = {{"type": "workspaceWrite", "writableRoots": [cwd]}}
        thread = {{"id": session_id, "cwd": cwd, "turns": []}}
        _send({{"id": req_id, "result": {{"thread": thread, "model": params.get("model") or "fixture-model",
                                        "approvalPolicy": "never", "sandbox": sandbox}}}})
    elif method == "turn/start":
        prompt = "".join(p.get("text", "") for p in (params.get("input") or []) if isinstance(p, dict))
        schema = params.get("outputSchema") or {{}}
        _send({{"id": req_id, "result": {{"turn": {{"id": "turn-1", "status": "inProgress", "items": [], "error": None}}}}}})
        _send({{"method": "turn/started", "params": {{"threadId": session_id, "turn": {{"id": "turn-1", "status": "inProgress", "items": [], "error": None}}}}}})
        if schema.get("required") == ["todo_id"]:
            choice = {{"todo_id": f"todo_fixture{{turn_idx:04d}}"}}
            with log_path.with_suffix(".choices.jsonl").open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(dict(choice, session_id=session_id, is_resume=is_resume)) + "\\n")
            item = {{"id": "choice", "type": "agentMessage", "phase": "final_answer", "text": json.dumps(choice)}}
            _send({{"method": "item/completed", "params": {{"threadId": session_id, "turnId": "turn-1", "item": item}}}})
            _send({{"method": "turn/completed", "params": {{"threadId": session_id, "turn": {{"id": "turn-1", "status": "completed", "items": [], "error": None}}}}}})
            continue
"""


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_real_cli_codex_host_auto_vs_keepraw_multi_turn_tokens_and_counterexample(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
) -> None:
    """Exercise real `loopx turn run-once --host codex-cli` across 3 Turns for off vs auto."""
    import contextlib
    import io
    from loopx.cli import main as cli_main
    from loopx.control_plane.turn_driver.epoch_prefetch import count_verifiable_tokens
    from tests.test_loopx_turn_driver import _write_live_fixture

    def run_three_turn_arm(arm_root: Path, mode: str) -> list[dict[str, object]]:
        project, runtime, registry = _write_live_fixture(
            arm_root,
            provider=provider,
            extra_agent_todo_lines=(
                "- [ ] [P1] Implement Todo 2 after Todo 1 settles.",
                "  <!-- loopx:todo todo_id=todo_fixture0002 status=open "
                "task_class=advancement_task action_kind=fixture claimed_by=codex-fixture priority=P1 -->",
            ),
        )
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        (project / "docs").mkdir(exist_ok=True)
        (project / "docs" / "stage.md").write_text("initial\n", encoding="utf-8")

        codex_home = arm_root / "codex-home"
        (codex_home / "sessions").mkdir(parents=True)
        invocations_log = arm_root / "codex_invocations.jsonl"
        fake_codex = arm_root / "fake-codex"
        fake_codex.write_text(
            _codex_context_server(invocations_log)
            + """        rollout_path = codex_home / "sessions" / f"rollout-{session_id}.jsonl"
        prior_rollout = rollout_path.read_text(encoding="utf-8") if (is_resume and rollout_path.exists()) else ""
        if not prior_rollout:
            prior_rollout = json.dumps({"type": "session_meta", "payload": {"id": session_id}}) + "\\n"
        turn_key = ""
        for pline in prompt.splitlines():
            if pline.startswith('{"'):
                obj = json.loads(pline)
                turn_key = obj.get("turn_key") or ""
                break
        if turn_idx == 1:
            exploration_blob = ("probe_trace: checked candidate kernel bounds and rejected naive quadratic branch. " * 260)
            rollout_entry = json.dumps({"type": "event_msg", "payload": {"type": "agent_trace", "text": exploration_blob}}) + "\\n"
            rollout_path.write_text(prior_rollout + rollout_entry, encoding="utf-8")
            result_kind = "validated_completion"
            proposal = json.dumps({
                "schema_version": "turn_context_strategy_proposal_v0",
                "proposed_operator": "EpochReset",
                "boundary_kind": "todo_settled",
                "rationale": "Todo 1 settled after large exploration; start Todo 2 clean with git status",
                "retain_raw_dependency": "",
                "failure_facts": ["quadratic branch exceeded latency target"],
                "open_obligations": ["implement Todo 2 with linear scan"],
                "next_command": ["git", "status", "--short"],
            }, separators=(",", ":"))
        elif turn_idx == 2:
            active_trace = ("active_debug: edge case counterexample at index 17 needs exact raw assertion output. " * 60)
            rollout_entry = json.dumps({"type": "event_msg", "payload": {"type": "agent_trace", "text": active_trace}}) + "\\n"
            rollout_path.write_text(prior_rollout + rollout_entry, encoding="utf-8")
            result_kind = "validated_progress"
            proposal = json.dumps({
                "schema_version": "turn_context_strategy_proposal_v0",
                "proposed_operator": "EpochReset",
                "boundary_kind": "active_hypothesis",
                "rationale": "Checking whether reset is allowed mid-debug",
                "retain_raw_dependency": "Next step requires exact counterexample assertion line from live Turn 2 trace",
            }, separators=(",", ":"))
        else:
            rollout_path.write_text(prior_rollout + '{"type":"event_msg","payload":{"type":"done"}}\\n', encoding="utf-8")
            result_kind = "validated_completion"
            proposal = ""
        msg = {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": turn_key,
            "result_kind": result_kind,
            "completed_phases": ["host_execute", "typed_result"],
            "classification": f"turn_{turn_idx}_done",
            "recommended_action": "continue",
            "next_action": "advance",
            "delivery_batch_scale": "single_surface",
            "delivery_outcome": "outcome_progress",
            "vision_unchanged_reason": "aligned with active goal",
            "path_delta_mode": "unchanged",
            "agent_vision_json": "",
            "progress_observation_json": "",
            "replan_successor_json": "",
            "summary": f"Turn {turn_idx} finished ({result_kind})",
            "work_evidence": [f"docs/stage.md#turn{turn_idx}"],
            "validation_evidence": ["validator exited 0"],
        }
        if "context_strategy_proposal_json" in schema.get("properties", {}):
            msg["context_strategy_proposal_json"] = proposal
        log_record = {
            "turn_idx": turn_idx,
            "is_resume": is_resume,
            "session_id": session_id,
            "prompt_chars": len(prompt),
            "retained_rollout_chars": len(prior_rollout),
            "effective_model_input_text": prior_rollout + prompt,
            "has_handoff_receipt": "handoff_receipt" in prompt and "quadratic branch exceeded latency target" in prompt,
        }
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(log_record) + "\\n")
        _send({"method": "item/completed", "params": {"threadId": session_id, "turnId": "turn-1", "item": {"id": "msg-1", "type": "agentMessage", "phase": "final_answer", "text": json.dumps(msg)}}})
        _send({"method": "turn/completed", "params": {"threadId": session_id, "turn": {"id": "turn-1", "status": "completed", "items": [], "error": None}}})
    elif req_id is not None:
        _send({"id": req_id, "result": {}})
""",
            encoding="utf-8",
        )
        fake_codex.chmod(0o700)
        monkeypatch.setenv("CODEX_HOME", str(codex_home))

        records: list[dict[str, object]] = []
        for idx in (1, 2, 3):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = cli_main(
                    [
                        "--registry",
                        str(registry),
                        "--runtime-root",
                        str(runtime),
                        "--format",
                        "json",
                        "turn",
                        "run-once",
                        "--host",
                        "codex-cli",
                        "--goal-id",
                        "loopx-turn-fixture",
                        "--agent-id",
                        "codex-fixture",
                        "--scheduler-owner",
                        "outer_controller",
                        "--session-scope",
                        "agent",
                        "--iteration-context",
                        "resume",
                        "--turn-instance-id",
                        f"cli-{mode}-turn-{idx}",
                        "--project",
                        str(project),
                        "--codex-bin",
                        str(fake_codex),
                        "--validation-command-json",
                        json.dumps([sys.executable, "-c", "raise SystemExit(0)"]),
                        "--validation-command-scope",
                        "selected_todo",
                        "--context-strategy-mode",
                        mode,
                        "--no-global-sync",
                        "--execute",
                    ]
                )
            payload = json.loads(buf.getvalue())
            assert code == 0 and payload["ok"] is True, payload
            records.append(payload)

        choices = invocations_log.with_suffix(".choices.jsonl").read_text(encoding="utf-8").splitlines()
        assert [json.loads(line) for line in choices] == [
            {"todo_id": "todo_fixture0001", "session_id": "sess-native-1", "is_resume": False},
        ]
        logged = [
            json.loads(line)
            for line in invocations_log.read_text(encoding="utf-8").splitlines()
        ]
        for row in logged:
            counted = count_verifiable_tokens(str(row.pop("effective_model_input_text")))
            assert counted is not None
            row["effective_input_tokens"] = counted[0]
        return logged

    keepraw_runs = run_three_turn_arm(tmp_path / f"off-{provider}", "off")
    auto_runs = run_three_turn_arm(tmp_path / f"auto-{provider}", "auto")

    # Selection opens the session. All three work requests reuse it with folding off.
    assert [r["is_resume"] for r in keepraw_runs] == [True, True, True]
    assert [r["session_id"] for r in keepraw_runs] == [
        "sess-native-1",
        "sess-native-1",
        "sess-native-1",
    ]

    # Turn 1 resumes the selection session and stages a reset on settlement.
    # Turn 2 consumes the handoff. Its active hypothesis keeps Turn 3 in the same session.
    assert [r["is_resume"] for r in auto_runs] == [True, False, True]
    assert [r["session_id"] for r in auto_runs] == [
        "sess-native-1",
        "sess-native-2",
        "sess-native-2",
    ]
    assert not any(row["has_handoff_receipt"] for row in keepraw_runs)
    assert [r["has_handoff_receipt"] for r in auto_runs] == [False, True, False]
    assert auto_runs[1]["effective_input_tokens"] < keepraw_runs[1]["effective_input_tokens"] - 2500


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_turn_plan_detail_does_not_initialize_legacy_prefetch_sqlite_table(
    tmp_path: Path,
    provider: str,
) -> None:
    """Detailed `turn plan --context-strategy-mode auto` must keep legacy SQLite DBs byte-identical."""
    import contextlib
    import hashlib
    import io
    import sqlite3
    from loopx.cli import main as cli_main
    from loopx.control_plane.turn_driver.quiet_turn_store import init_turn_prefetch_sqlite_db
    from tests.test_loopx_turn_driver import _write_live_fixture

    project, runtime, registry = _write_live_fixture(tmp_path / provider, provider=provider)
    legacy_db = runtime / "goals" / "loopx-turn-fixture" / "turn_prefetch_state.sqlite"
    legacy_db.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.closing(sqlite3.connect(str(legacy_db))) as conn:
        init_turn_prefetch_sqlite_db(conn)
        conn.commit()
        tables_before = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
            ).fetchall()
        ]
    assert "context_strategy_state" not in tables_before
    digest_before = hashlib.sha256(legacy_db.read_bytes()).hexdigest()

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = cli_main(
            [
                "--registry",
                str(registry),
                "--runtime-root",
                str(runtime),
                "--format",
                "json",
                "turn",
                "plan",
                "--host",
                "codex-cli",
                "--goal-id",
                "loopx-turn-fixture",
                "--agent-id",
                "codex-fixture",
                "--context-strategy-mode",
                "auto",
                "--include-transaction-detail",
            ]
        )
    planned = json.loads(buf.getvalue())
    assert code == 0 and planned["ok"] is True, planned
    assert planned["effects"]["state_written"] is False
    assert hashlib.sha256(legacy_db.read_bytes()).hexdigest() == digest_before
    with contextlib.closing(sqlite3.connect(f"{legacy_db.resolve().as_uri()}?mode=ro", uri=True)) as conn:
        tables_after = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
            ).fetchall()
        ]
    assert tables_after == tables_before


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("source_change", ["append", "ambiguous"])
def test_stale_rollout_rejects_staged_epoch_reset_and_omits_handoff(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    source_change: str,
) -> None:
    """Out-of-band native rollout changes must retain `resume` and omit rejected handoffs."""
    import contextlib
    import io
    from loopx.cli import main as cli_main
    from tests.test_loopx_turn_driver import _write_live_fixture

    project, runtime, registry = _write_live_fixture(
        tmp_path / provider,
        provider=provider,
        extra_agent_todo_lines=(
            "- [ ] [P1] Implement Todo 2 after Todo 1 settles.",
            "  <!-- loopx:todo todo_id=todo_fixture0002 status=open "
            "task_class=advancement_task action_kind=fixture claimed_by=codex-fixture priority=P1 -->",
        ),
    )
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    codex_home = tmp_path / provider / "codex-home"
    (codex_home / "sessions").mkdir(parents=True)
    invocations_log = tmp_path / provider / "invocations.jsonl"
    fake_codex = tmp_path / provider / "fake-codex"
    fake_codex.write_text(
        _codex_context_server(invocations_log)
        + """        rollout_path = codex_home / "sessions" / f"rollout-{session_id}.jsonl"
        prior = rollout_path.read_text(encoding="utf-8") if rollout_path.exists() else ""
        if not prior:
            prior = json.dumps({"type": "session_meta", "payload": {"id": session_id}}) + "\\n"
        blob = ("probe_trace: dense exploration line for epoch reset gate. " * 260) if turn_idx == 1 else "done"
        rollout_path.write_text(prior + json.dumps({"type": "event_msg", "payload": {"text": blob}}) + "\\n", encoding="utf-8")
        turn_key = ""
        for pline in prompt.splitlines():
            if pline.startswith('{"'):
                turn_key = json.loads(pline).get("turn_key") or ""
                break
        proposal = ""
        if turn_idx == 1:
            proposal = json.dumps({
                "schema_version": "turn_context_strategy_proposal_v0",
                "proposed_operator": "EpochReset",
                "boundary_kind": "todo_settled",
                "rationale": "Todo 1 complete",
                "failure_facts": ["stale-handoff-marker-fact"],
                "open_obligations": ["todo-2-obligation"],
                "next_command": ["git", "status", "--short"],
            }, separators=(",", ":"))
        result = {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": turn_key,
            "result_kind": "validated_completion",
            "completed_phases": ["host_execute", "typed_result"],
            "classification": f"turn_{turn_idx}_done",
            "recommended_action": "continue",
            "next_action": "advance",
            "delivery_batch_scale": "single_surface",
            "delivery_outcome": "outcome_progress",
            "vision_unchanged_reason": "aligned",
            "path_delta_mode": "unchanged",
            "agent_vision_json": "",
            "progress_observation_json": "",
            "replan_successor_json": "",
            "summary": f"Turn {turn_idx} finished",
            "work_evidence": ["ok"],
            "validation_evidence": ["ok"],
            "context_strategy_proposal_json": proposal,
        }
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "turn_idx": turn_idx,
                "is_resume": is_resume,
                "session_id": session_id,
                "injected_stale_handoff": "stale-handoff-marker-fact" in prompt,
            }) + "\\n")
        _send({"method": "item/completed", "params": {"threadId": session_id, "turnId": "turn-1", "item": {"id": "msg-1", "type": "agentMessage", "phase": "final_answer", "text": json.dumps(result)}}})
        _send({"method": "turn/completed", "params": {"threadId": session_id, "turn": {"id": "turn-1", "status": "completed", "items": [], "error": None}}})
    elif req_id is not None:
        _send({"id": req_id, "result": {}})
""",
        encoding="utf-8",
    )
    fake_codex.chmod(0o700)
    monkeypatch.setenv("CODEX_HOME", str(codex_home))

    def _run_turn(instance_id: str) -> dict[str, object]:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli_main(
                [
                    "--registry",
                    str(registry),
                    "--runtime-root",
                    str(runtime),
                    "--format",
                    "json",
                    "turn",
                    "run-once",
                    "--host",
                    "codex-cli",
                    "--goal-id",
                    "loopx-turn-fixture",
                    "--agent-id",
                    "codex-fixture",
                    "--scheduler-owner",
                    "outer_controller",
                    "--session-scope",
                    "agent",
                    "--iteration-context",
                    "resume",
                    "--turn-instance-id",
                    instance_id,
                    "--project",
                    str(project),
                    "--codex-bin",
                    str(fake_codex),
                    "--validation-command-json",
                    json.dumps([sys.executable, "-c", "raise SystemExit(0)"]),
                    "--validation-command-scope",
                    "selected_todo",
                    "--context-strategy-mode",
                    "auto",
                    "--no-global-sync",
                    "--execute",
                ]
            )
        out = json.loads(buf.getvalue())
        assert rc == 0 and out["ok"] is True, out
        return out

    _run_turn("stale-t1")
    staged_state = read_context_strategy_state(
        runtime, goal_id="loopx-turn-fixture", agent_id="codex-fixture", session_scope="agent",
    )
    assert staged_state["pending_handoff"]["status"] == "staged_for_next_turn"

    rollout_1 = codex_home / "sessions" / "rollout-sess-native-1.jsonl"
    if source_change == "append":
        with rollout_1.open("a", encoding="utf-8") as fh:
            fh.write('{"type":"event_msg","payload":{"text":"out-of-band manual turn"}}\n')
    else:
        rollout_1.with_name("rollout-copy-sess-native-1.jsonl").write_bytes(rollout_1.read_bytes())

    # Both `turn plan` and `turn run-once` must reject the invalidated EpochReset, keep `resume`, and omit handoff.
    plan_buf = io.StringIO()
    with contextlib.redirect_stdout(plan_buf):
        rc_plan = cli_main(
            [
                "--registry",
                str(registry),
                "--runtime-root",
                str(runtime),
                "--format",
                "json",
                "turn",
                "plan",
                "--host",
                "codex-cli",
                "--goal-id",
                "loopx-turn-fixture",
                "--agent-id",
                "codex-fixture",
                "--session-scope",
                "agent",
                "--iteration-context",
                "resume",
                "--context-strategy-mode",
                "auto",
                "--include-transaction-detail",
            ]
        )
    plan_t2 = json.loads(plan_buf.getvalue())
    assert rc_plan == 0
    assert plan_t2["session"]["context_policy"]["mode"] == "resume"

    _run_turn("stale-t2")
    rows = [json.loads(line) for line in invocations_log.read_text(encoding="utf-8").splitlines()]
    assert rows[1]["is_resume"] is True
    assert rows[1]["session_id"] == "sess-native-1"
    assert rows[1]["injected_stale_handoff"] is False


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("successor", ["concurrent-binding", "explicit-fresh"])
def test_failed_epoch_reset_rollback_does_not_adopt_another_session(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    successor: str,
) -> None:
    """Only the staged candidate can return the session binding to the previous epoch."""
    import contextlib
    import io
    from loopx.cli import main as cli_main
    from tests.test_loopx_turn_driver import _write_live_fixture

    project, runtime, registry = _write_live_fixture(
        tmp_path / provider,
        provider=provider,
        extra_agent_todo_lines=(
            "- [ ] [P1] Implement Todo 2 after Todo 1 settles.",
            "  <!-- loopx:todo todo_id=todo_fixture0002 status=open "
            "task_class=advancement_task action_kind=fixture claimed_by=codex-fixture priority=P1 -->",
        ),
    )
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    codex_home = tmp_path / provider / "codex-home"
    (codex_home / "sessions").mkdir(parents=True)
    fake_codex = tmp_path / provider / "fake-codex"
    invocations_log = tmp_path / provider / "candidate_invocations.jsonl"
    fake_codex.write_text(
        _codex_context_server(invocations_log, session_prefix="sess-candidate")
        + """        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"session_id": session_id}) + "\\n")
        rollout_path = codex_home / "sessions" / f"rollout-{session_id}.jsonl"
        blob = ("probe_trace: dense exploration line for epoch reset gate. " * 260) if turn_idx == 1 else "candidate"
        header = {"type": "session_meta", "payload": {"id": session_id}}
        entry = {"type": "event_msg", "payload": {"text": blob}}
        rollout_path.write_text(json.dumps(header) + "\\n" + json.dumps(entry) + "\\n", encoding="utf-8")
        turn_key = ""
        for pline in prompt.splitlines():
            if pline.startswith('{"'):
                turn_key = json.loads(pline).get("turn_key") or ""
                break
        proposal = ""
        if turn_idx == 1:
            proposal = json.dumps({
                "schema_version": "turn_context_strategy_proposal_v0",
                "proposed_operator": "EpochReset",
                "boundary_kind": "todo_settled",
                "rationale": "Todo 1 complete",
                "next_command": ["git", "status", "--short"],
            }, separators=(",", ":"))
        result = {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": turn_key,
            "result_kind": "validated_completion",
            "completed_phases": ["host_execute", "typed_result"],
            "classification": f"turn_{turn_idx}_done",
            "recommended_action": "continue",
            "next_action": "advance",
            "delivery_batch_scale": "single_surface",
            "delivery_outcome": "outcome_progress",
            "vision_unchanged_reason": "aligned",
            "path_delta_mode": "unchanged",
            "agent_vision_json": "",
            "progress_observation_json": "",
            "replan_successor_json": "",
            "summary": f"Turn {turn_idx} finished",
            "work_evidence": ["ok"],
            "validation_evidence": ["ok"],
            "context_strategy_proposal_json": proposal,
        }
        _send({"method": "item/completed", "params": {"threadId": session_id, "turnId": "turn-1", "item": {"id": "msg-1", "type": "agentMessage", "phase": "final_answer", "text": json.dumps(result)}}})
        _send({"method": "turn/completed", "params": {"threadId": session_id, "turn": {"id": "turn-1", "status": "completed", "items": [], "error": None}}})
    elif req_id is not None:
        _send({"id": req_id, "result": {}})
""",
        encoding="utf-8",
    )
    fake_codex.chmod(0o700)
    monkeypatch.setenv("CODEX_HOME", str(codex_home))

    def run_turn(instance_id: str, *, iteration: str = "resume", validator: list[str]) -> tuple[int, dict]:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            rc = cli_main([
                "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
                "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
                "--agent-id", "codex-fixture", "--scheduler-owner", "outer_controller",
                "--session-scope", "agent", "--iteration-context", iteration,
                "--turn-instance-id", instance_id, "--project", str(project), "--codex-bin", str(fake_codex),
                "--validation-command-json", json.dumps(validator), "--validation-command-scope", "selected_todo",
                "--context-strategy-mode", "auto", "--no-global-sync", "--execute",
            ])
        return rc, json.loads(output.getvalue())

    def binding_id() -> str:
        document = _read_codex_cli_session_document(
            runtime,
            lineage={"goal_id": "loopx-turn-fixture", "agent_id": "codex-fixture", "todo_id": "todo_fixture0002"},
            session_scope="agent",
        )
        assert document is not None
        return document["session_id"]

    # Turn 1 succeeds on `sess-candidate-1` and stages EpochReset.
    rc, result = run_turn("cas-t1", validator=[sys.executable, "-c", "raise SystemExit(0)"])
    assert rc == 0 and result["status"] == "committed", result

    if successor == "explicit-fresh":
        reject = [sys.executable, "-c", "raise SystemExit(1)"]
        rc, result = run_turn("cas-t2", validator=reject)
        assert rc == 1 and result["ok"] is False, result
        assert len(invocations_log.read_text(encoding="utf-8").splitlines()) == 2
        assert binding_id() == "sess-candidate-1"

        # The failed automatic replacement's backup belongs to Turn 2. Turn 3
        # is a separate, explicitly fresh attempt, even if it also fails validation.
        rc, result = run_turn("cas-t3", iteration="fresh", validator=reject)
        assert rc == 1 and result["ok"] is False, result
        assert len(invocations_log.read_text(encoding="utf-8").splitlines()) == 3, result
        assert binding_id() == "sess-candidate-3"
        return

    # Turn 2 validator commits a valid newer session binding under the native session lock
    # BEFORE exiting non-zero!
    repo_root = Path(__file__).resolve().parents[2]
    validator_script = tmp_path / provider / "concurrent_validator.py"
    validator_script.write_text(
        f"""import sys
from pathlib import Path
sys.path.insert(0, {str(repo_root)!r})
from loopx.control_plane.turn_driver.codex_sessions import (
    _read_codex_cli_session_document,
    _store_codex_cli_session,
)

runtime = Path({str(runtime)!r})
lineage = {{"goal_id": "loopx-turn-fixture", "agent_id": "codex-fixture", "todo_id": "todo_fixture0002"}}
current = _read_codex_cli_session_document(runtime, lineage=lineage, session_scope="agent")
assert current is not None and current["session_id"] == "sess-candidate-2"
_store_codex_cli_session(
    runtime,
    lineage=lineage,
    session_scope="agent",
    session_id="sess-newer-concurrent",
    session_profile_digest=current.get("session_profile_digest"),
    goal_ref=current.get("goal_ref"),
    expected_document=current,
)
raise SystemExit(1)
""",
        encoding="utf-8",
    )

    rc, result = run_turn("cas-t2", validator=[sys.executable, str(validator_script)])
    assert rc == 1 and result["ok"] is False, result
    assert binding_id() == "sess-newer-concurrent"


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("changed_source", ["rollout_before_freeze", "binding_after_freeze"])
def test_late_source_change_prevents_stale_codex_epoch_reset(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    changed_source: str,
) -> None:
    """Revalidate native history at freeze and the binding again before dispatch."""
    import contextlib
    import io
    from loopx.cli import main as cli_main
    import loopx.capabilities.turn_context as turn_context_mod
    from tests.test_loopx_turn_driver import _write_live_fixture

    project, runtime, registry = _write_live_fixture(
        tmp_path / provider,
        provider=provider,
        extra_agent_todo_lines=(
            "- [ ] [P1] Implement Todo 2 after Todo 1 settles.",
            "  <!-- loopx:todo todo_id=todo_fixture0002 status=open "
            "task_class=advancement_task action_kind=fixture claimed_by=codex-fixture priority=P1 -->",
            "- [ ] [P1] Implement Todo 3 after Todo 2 settles.",
            "  <!-- loopx:todo todo_id=todo_fixture0003 status=open "
            "task_class=advancement_task action_kind=fixture claimed_by=codex-fixture priority=P1 -->",
        ),
    )
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    codex_home = tmp_path / provider / "codex-home"
    (codex_home / "sessions").mkdir(parents=True)
    invocations_log = tmp_path / provider / "late_invocations.jsonl"
    fake_codex = tmp_path / provider / "fake-codex"
    fake_codex.write_text(
        _codex_context_server(invocations_log)
        + """        rollout_path = codex_home / "sessions" / f"rollout-{session_id}.jsonl"
        prior = rollout_path.read_text(encoding="utf-8") if rollout_path.exists() else ""
        if not prior:
            prior = json.dumps({"type": "session_meta", "payload": {"id": session_id}}) + "\\n"
        blob = ("probe_trace: dense exploration line for epoch reset gate. " * 260) if turn_idx in (1, 2) else "done"
        rollout_path.write_text(prior + json.dumps({"type": "event_msg", "payload": {"text": blob}}) + "\\n", encoding="utf-8")
        turn_key = ""
        for pline in prompt.splitlines():
            if pline.startswith('{"'):
                turn_key = json.loads(pline).get("turn_key") or ""
                break
        proposal = ""
        if turn_idx in (1, 2):
            proposal = json.dumps({
                "schema_version": "turn_context_strategy_proposal_v0",
                "proposed_operator": "EpochReset",
                "boundary_kind": "todo_settled",
                "rationale": f"Todo {turn_idx} complete",
                "failure_facts": [f"marker-fact-turn-{turn_idx}"],
                "open_obligations": [f"todo-{turn_idx + 1}-obligation"],
                "next_command": ["git", "status", "--short"],
            }, separators=(",", ":"))
        result = {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": turn_key,
            "result_kind": "validated_completion",
            "completed_phases": ["host_execute", "typed_result"],
            "classification": f"turn_{turn_idx}_done",
            "recommended_action": "continue",
            "next_action": "advance",
            "delivery_batch_scale": "single_surface",
            "delivery_outcome": "outcome_progress",
            "vision_unchanged_reason": "aligned",
            "path_delta_mode": "unchanged",
            "agent_vision_json": "",
            "progress_observation_json": "",
            "replan_successor_json": "",
            "summary": f"Turn {turn_idx} finished",
            "work_evidence": ["ok"],
            "validation_evidence": ["ok"],
            "context_strategy_proposal_json": proposal,
        }
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "turn_idx": turn_idx,
                "argv": ["exec", "resume", session_id] if is_resume else ["exec"],
                "is_resume": is_resume,
                "session_id": session_id,
                "has_t1_handoff": "marker-fact-turn-1" in prompt,
                "has_t2_handoff": "marker-fact-turn-2" in prompt,
            }) + "\\n")
        _send({"method": "item/completed", "params": {"threadId": session_id, "turnId": "turn-1", "item": {"id": "msg-1", "type": "agentMessage", "phase": "final_answer", "text": json.dumps(result)}}})
        _send({"method": "turn/completed", "params": {"threadId": session_id, "turn": {"id": "turn-1", "status": "completed", "items": [], "error": None}}})
    elif req_id is not None:
        _send({"id": req_id, "result": {}})
""",
        encoding="utf-8",
    )
    fake_codex.chmod(0o700)
    monkeypatch.setenv("CODEX_HOME", str(codex_home))

    def _run_cli_turn(
        instance_id: str, *, iter_ctx: str = "resume", expect_success: bool = True,
    ) -> dict[str, object]:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli_main(
                [
                    "--registry",
                    str(registry),
                    "--runtime-root",
                    str(runtime),
                    "--format",
                    "json",
                    "turn",
                    "run-once",
                    "--host",
                    "codex-cli",
                    "--goal-id",
                    "loopx-turn-fixture",
                    "--agent-id",
                    "codex-fixture",
                    "--scheduler-owner",
                    "outer_controller",
                    "--session-scope",
                    "agent",
                    "--iteration-context",
                    iter_ctx,
                    "--turn-instance-id",
                    instance_id,
                    "--project",
                    str(project),
                    "--codex-bin",
                    str(fake_codex),
                    "--validation-command-json",
                    json.dumps([sys.executable, "-c", "raise SystemExit(0)"]),
                    "--validation-command-scope",
                    "selected_todo",
                    "--context-strategy-mode",
                    "auto",
                    "--no-global-sync",
                    "--execute",
                ]
            )
        out = json.loads(buf.getvalue())
        assert ((rc == 0 and out["ok"] is True) == expect_success), out
        return out

    # Work resumes the selected session and stages EpochReset for Turn 2.
    _run_cli_turn("late-t1")

    orig_attach = turn_context_mod.attach_turn_context
    if changed_source == "binding_after_freeze":
        lineage = {"goal_id": "loopx-turn-fixture", "agent_id": "codex-fixture", "todo_id": ""}
        original = _read_codex_cli_session_document(runtime, lineage=lineage, session_scope="agent")
        assert original is not None
        replacement = {}

        def _replace_after_context_freeze(payload, **kwargs):
            result = orig_attach(payload, **kwargs)
            assert payload["context_strategy_state"]["handoff_delivered"] is True
            replacement.update(_store_codex_cli_session(
                runtime, lineage=lineage, session_scope="agent", session_id=original["session_id"],
                goal_ref=original.get("goal_ref"), session_profile_digest="e" * 64,
                expected_document=original,
            ))
            return result

        monkeypatch.setattr(turn_context_mod, "attach_turn_context", _replace_after_context_freeze)
        _run_cli_turn("late-t2", expect_success=False)
        assert len(invocations_log.read_text(encoding="utf-8").splitlines()) == 1
        assert replacement
        assert _read_codex_cli_session_document(runtime, lineage=lineage, session_scope="agent") == replacement
        return

    # Inject a benign append to `rollout-sess-native-1.jsonl` AFTER initial planning
    # already chose `fresh`, right when `attach_turn_context` begins assembling host input!
    injected_once = {"done": False}

    def _late_append_before_context_freeze(payload, **kwargs):
        if not injected_once["done"]:
            injected_once["done"] = True
            assert payload["session"]["context_policy"]["mode"] == "fresh"
            rollout_1 = codex_home / "sessions" / "rollout-sess-native-1.jsonl"
            with rollout_1.open("a", encoding="utf-8") as fh:
                fh.write('{"type":"event_msg","payload":{"text":"late benign append after planning"}}\n')
        return orig_attach(payload, **kwargs)

    monkeypatch.setattr(turn_context_mod, "attach_turn_context", _late_append_before_context_freeze)
    t2_out = _run_cli_turn("late-t2")
    monkeypatch.setattr(turn_context_mod, "attach_turn_context", orig_attach)

    assert t2_out["status"] == "committed"
    rows = [json.loads(line) for line in invocations_log.read_text(encoding="utf-8").splitlines()]
    assert rows[1]["is_resume"] is True
    assert "resume" in rows[1]["argv"] and "sess-native-1" in rows[1]["argv"]
    assert rows[1]["session_id"] == "sess-native-1"
    assert rows[1]["has_t1_handoff"] is False

    state_after_t2 = read_context_strategy_state(
        runtime, goal_id="loopx-turn-fixture", agent_id="codex-fixture", session_scope="agent",
    )
    assert "last_settled_epoch_reset" not in state_after_t2
    assert state_after_t2["last_invalidated_epoch_reset"]["status"] == "discarded_stale_source"
    # Turn 2 itself proposed and staged a new EpochReset for Turn 3; now test explicit
    # `--iteration-context fresh` when that Turn 2 rollout also changes before Turn 3:
    # explicit `fresh` keeps `fresh` (`start_new`), omits stale handoff, and records discarded!
    assert state_after_t2["pending_handoff"]["status"] == "staged_for_next_turn"
    rollout_1 = codex_home / "sessions" / "rollout-sess-native-1.jsonl"
    with rollout_1.open("a", encoding="utf-8") as fh:
        fh.write('{"type":"event_msg","payload":{"text":"before explicit fresh turn 3"}}\n')

    t3_out = _run_cli_turn("late-t3-explicit-fresh", iter_ctx="fresh")
    assert t3_out["status"] == "committed"
    rows = [json.loads(line) for line in invocations_log.read_text(encoding="utf-8").splitlines()]
    assert rows[2]["is_resume"] is False
    assert rows[2]["has_t2_handoff"] is False
    state_after_t3 = read_context_strategy_state(
        runtime, goal_id="loopx-turn-fixture", agent_id="codex-fixture", session_scope="agent",
    )
    assert "last_settled_epoch_reset" not in state_after_t3
    assert state_after_t3["last_invalidated_epoch_reset"]["status"] == "discarded_stale_source"


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("decision", [
    "accept", "reject", "concurrent", "profile_changed_before_backup",
    "legacy_ledger_only", "legacy_codex_usage",
])
def test_real_dsh_epoch_reset_adopts_only_the_independently_validated_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, decision: str,
) -> None:
    import contextlib
    import hashlib
    import io

    from loopx.capabilities.context_strategy import turn_hooks
    from loopx.cli import main as cli_main
    from loopx.control_plane.turn_driver import host_binding
    from loopx.control_plane.turn_driver.codex_sessions import _session_path, select_codex_cli_session
    from loopx.hosts.dsh import turn_host_adapter
    from loopx.hosts.dsh_capabilities import DSH_SDK_SESSION_FILE
    from tests.test_loopx_turn_driver import _turn_journal, _write_live_fixture

    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    monkeypatch.chdir(project)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "synthetic-dsh-session-condition")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "http://127.0.0.1:1")
    monkeypatch.setattr(host_binding, "dsh_runtime_importable", lambda _probe=None: True)
    goal, agent, todo = "loopx-turn-fixture", "codex-fixture", "todo_fixture0001"
    lineage = {"goal_id": goal, "agent_id": agent, "todo_id": todo}
    binding_file = _session_path(runtime, lineage, session_file=DSH_SDK_SESSION_FILE)
    opens: list[dict[str, object]] = []
    prompts: list[str] = []

    class FixtureOarClient:
        def open_session(self, params):
            opens.append(dict(params))
            return {
                "session_key": "test-handle",
                "native_session_id": params.get("resume") or f"native-session-{len(opens)}",
            }

        def prompt_stream(self, payload, *, timeout):
            prompts.append(payload["input"])
            if decision == "concurrent" and len(prompts) == 2:
                prior = read_binding()
                _store_codex_cli_session(
                    runtime, lineage=lineage, host="dsh", session_id="concurrent-session",
                    session_profile_digest=prior["session_profile_digest"], goal_ref=prior.get("goal_ref"),
                    session_file=DSH_SDK_SESSION_FILE,
                )
            return {"outcome": {"kind": "completed"}, "text": json.dumps({
                "result_kind": "validated_progress",
                "classification": "fixture_progress",
                "summary": "Made verified progress on the current Todo.",
                "next_action": "Continue the current Todo.",
                "work_evidence": ["fixture result"],
                "validation_evidence": ["fixture validation command"],
                "delivery_outcome": "outcome_progress",
                "delivery_batch_scale": "single_surface",
                "vision_unchanged_reason": "Current Todo still matches the Goal.",
                "path_delta_mode": "unchanged",
            })}

        def close_session(self, _session_key):
            pass

    monkeypatch.setattr(turn_host_adapter, "default_oar_client", FixtureOarClient)

    def read_binding():
        return select_codex_cli_session(
            runtime, lineage=lineage, host="dsh", session_file=DSH_SDK_SESSION_FILE,
        )

    def run(turn_id, mode, validation, expected_during_validation=None):
        validator = f"raise SystemExit({validation})"
        if expected_during_validation is not None:
            validator = (
                "import json; from pathlib import Path; "
                f"assert json.loads(Path({str(binding_file)!r}).read_bytes())['session_id'] "
                f"== {expected_during_validation!r}; {validator}"
            )
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            rc = cli_main([
                "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
                "turn", "run-once", "--host", "dsh", "--goal-id", goal, "--agent-id", agent,
                "--project", str(project), "--session-scope", "todo", "--iteration-context", "resume",
                "--turn-instance-id", turn_id, "--context-strategy-mode", mode,
                "--validation-command-json", json.dumps([sys.executable, "-c", validator]),
                "--validation-command-scope", "selected_todo", "--no-global-sync", "--execute",
            ])
        return rc, json.loads(output.getvalue())

    rc, original = run("dsh-epoch-original", "off", 0)
    assert rc == 0 and original["status"] == "committed", original
    assert read_binding()["session_id"] == "native-session-1"
    staged = evaluate_and_commit_turn_context_strategy(
        plan={
            "host": {"kind": "dsh"}, "route": {"selected_todo": {"todo_id": todo}},
            "session": {"action": "resume", "context_policy": {"mode": "resume", "binding_scope": "todo"}},
            "transaction": {"turn_key": _turn_journal(runtime)["turn_key"]},
        },
        result={
            "result_kind": "validated_progress", "summary": "The original segment settled.",
            "context_strategy_proposal_json": _proposal_json(
                operator="EpochReset", boundary="replan_checkpoint",
                failure_facts=["retain the original epoch finding"],
                open_obligations=["continue the selected Todo"],
            ),
        },
        evidence={"task_validation": {"ok": True}, "writeback": {"ok": True}},
        runtime_root=runtime, goal_id=goal, agent_id=agent, project=project,
        strategy_config={
            "mode": "auto", "supported_capabilities_override": ["epoch_reset"],
            "exploratory_history_text": "prior failed approach and measured outcome. " * 250,
        },
    )
    assert staged["core_adoption"]["status"] == "staged_for_next_turn", staged

    if decision in {"legacy_ledger_only", "legacy_codex_usage"}:
        state = read_context_strategy_state(
            runtime, goal_id=goal, agent_id=agent, todo_id=todo, session_scope="todo",
        )
        pending = state["pending_handoff"]
        provenance = pending["staged_provenance"]
        provenance.pop("native_binding_sha256")
        if decision == "legacy_codex_usage":
            # Older builds could stage this valid Codex rollout for a DSH binding
            # with the same session ID even when both hosts used their own files.
            rollout = tmp_path / "rollout-native-session-1.jsonl"
            data = b'{"type":"session_meta","payload":{"id":"native-session-1"}}\n'
            rollout.write_bytes(data)
            source = {"path": str(rollout), "sha256": hashlib.sha256(data).hexdigest()}
            pending["source_ref"] = source
            provenance.update(source_ref=source, native_rollout_ref=source, native_rollout_present=True)
        turn_hooks._save_context_strategy_state(
            runtime, goal_id=goal, scope_key=state["scope_key"], state=state,
        )
        if decision == "legacy_codex_usage":
            rc, resumed = run("dsh-epoch-legacy-codex-usage", "auto", 0, "native-session-1")
            assert rc == 0 and resumed["status"] == "committed", resumed
            assert len(opens) == 2 and opens[1].get("resume") == "native-session-1", resumed
            assert "retain the original epoch finding" not in prompts[1]
            assert read_binding()["session_id"] == "native-session-1"
            return

    if decision == "profile_changed_before_backup":
        original_binding = read_binding()
        original_lock = turn_hooks.exclusive_file_lock
        replacement_profile = "c" * 64

        @contextlib.contextmanager
        def replace_binding_before_backup(path, *args, **kwargs):
            if path == binding_file:
                _store_codex_cli_session(
                    runtime, lineage=lineage, host="dsh",
                    session_id=original_binding["session_id"], session_file=DSH_SDK_SESSION_FILE,
                    session_profile_digest=replacement_profile, goal_ref=original_binding.get("goal_ref"),
                    expected_document=original_binding,
                )
            with original_lock(path, *args, **kwargs):
                yield

        monkeypatch.setattr(turn_hooks, "exclusive_file_lock", replace_binding_before_backup)
        rc, rejected = run("dsh-epoch-changed-profile", "auto", 0)
        assert rc != 0 and len(opens) == 1, rejected
        assert read_binding()["session_id"] == original_binding["session_id"]
        assert read_binding()["session_profile_digest"] == replacement_profile
        state = read_context_strategy_state(
            runtime, goal_id=goal, agent_id=agent, todo_id=todo, session_scope="todo",
        )
        assert state["last_invalidated_epoch_reset"]["discard_reason"] == "native_session_binding_changed"
        assert "prior_session_binding_backup" not in state
        return

    previous = "concurrent-session" if decision == "concurrent" else "native-session-1"
    rc, candidate = run("dsh-epoch-candidate", "auto", int(decision == "reject"), previous)
    assert len(opens) == 2 and "resume" not in opens[1], candidate
    assert "retain the original epoch finding" in prompts[1]
    expected = "native-session-2" if decision in {"accept", "legacy_ledger_only"} else previous
    assert read_binding()["session_id"] == expected, candidate
    if decision == "reject":
        assert candidate["effects"]["state_written"] is False, candidate
        assert candidate["effects"]["quota_spent"] is False, candidate
    else:
        assert rc == 0 and candidate["status"] == "committed", candidate
        rc, next_turn = run("dsh-epoch-next", "off", 0)
        assert rc == 0 and next_turn["status"] == "committed", next_turn
        assert opens[-1]["resume"] == expected


def test_oversized_rollout_streams_context_telemetry_and_surfaces_in_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Long-horizon rollouts > _MAX_ROLLOUT_INSPECT_BYTES must still expose live context tokens."""
    from loopx.capabilities.context_strategy import turn_hooks
    from loopx.control_plane.quota.codex_session_usage import (
        CodexSessionUsageError,
        read_codex_rollout_context_telemetry,
    )

    codex_home = tmp_path / "codex_home"
    sessions_dir = codex_home / "sessions"
    sessions_dir.mkdir(parents=True)
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    # Lower the bounded digest cap above the ~5 KiB epoch ledger but below the ~20 KiB rollout.
    monkeypatch.setattr(turn_hooks, "_MAX_ROLLOUT_INSPECT_BYTES", 12 * 1024)

    runtime_root = tmp_path / "runtime"
    workspace = tmp_path / "repo"
    workspace.mkdir()
    goal_id = "goal-oversized-rollout"
    agent_id = "agent-longrun"
    session_id = "sess-long-31mb"
    _store_codex_cli_session(
        runtime_root,
        lineage={"goal_id": goal_id, "agent_id": agent_id, "todo_id": "todo_1"},
        session_id=session_id,
        session_scope="agent",
        session_profile_digest="prof-1",
        goal_ref={"goal_id": goal_id},
    )

    rollout_path = sessions_dir / f"rollout-2026-12-24-{session_id}.jsonl"
    padding_line = json.dumps({"type": "event_msg", "payload": {"type": "agent_trace", "text": "x" * 16_000}})
    lines = [
        json.dumps({"type": "session_meta", "payload": {"id": session_id}}),
        json.dumps({"type": "turn_context", "payload": {"model": "deepseek-flash"}}),
        padding_line,
        json.dumps({"type": "compacted", "payload": {"summary": "native compact 1"}}),
        json.dumps({
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {
                    "total_token_usage": {"input_tokens": 46_445_940, "cached_input_tokens": 45_600_000},
                    "last_token_usage": {"input_tokens": 244_476, "cached_input_tokens": 240_128},
                },
            },
        }),
        # Transient 0-token marker right after compaction must not clobber the real 244,476 reading.
        json.dumps({
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {
                    "total_token_usage": {"input_tokens": 46_445_940, "cached_input_tokens": 45_600_000},
                    "last_token_usage": {"input_tokens": 0, "cached_input_tokens": 0},
                },
            },
        }),
    ]
    rollout_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert rollout_path.stat().st_size > 12 * 1024

    # Negative provenance check: mismatched session_id must fail closed.
    with pytest.raises(CodexSessionUsageError, match="different session"):
        read_codex_rollout_context_telemetry(rollout_path, expected_session_id="other-session")
    empty_rollout = sessions_dir / "rollout-empty.jsonl"
    empty_rollout.write_text(json.dumps({"type": "session_meta", "payload": {"id": "sess-empty"}}) + "\n", encoding="utf-8")
    assert read_codex_rollout_context_telemetry(empty_rollout, expected_session_id="sess-empty") is None

    plan = {
        "host": {"kind": "codex-cli"},
        "session": {"action": "resume", "context_policy": {"mode": "resume", "binding_scope": "agent"}},
        "transaction": {"turn_key": "sha256:" + "9" * 64},
        "route": {"selected_todo": {"todo_id": "todo_1"}},
    }
    # Step 1: On a resumed KeepRaw turn with an oversized, compacted rollout, Core records
    # latest_context_telemetry and exposes it to the next resumed turn's contract.
    keep_receipt = evaluate_and_commit_turn_context_strategy(
        plan=plan,
        result={
            "turn_key": "sha256:" + "9" * 64,
            "result_kind": "validated_progress",
            "summary": "Continued long-horizon run past 8 MiB rollout without resetting yet.",
            "work_evidence": ["measured kernel"],
            "validation_evidence": ["runner passed"],
        },
        evidence={"task_validation": {"ok": True}, "writeback": {"ok": True}},
        runtime_root=runtime_root,
        goal_id=goal_id,
        agent_id=agent_id,
        project=workspace,
        strategy_config={"mode": "auto", "enabled": True, "cold_prefill_amortization_tokens": 1024},
    )
    assert keep_receipt["core_adoption"]["adopted_operator"] == "KeepRaw", keep_receipt
    resume_reg = context_strategy_turn_registration(
        {
            "host": {"kind": "codex-cli"},
            "session": {"action": "resume", "context_policy": {"mode": "resume", "binding_scope": "agent"}},
            "transaction": {"turn_key": "sha256:" + "a" * 64},
            "route": {"selected_todo": {"todo_id": "todo_1"}},
        },
        runtime_root=runtime_root,
        goal_id=goal_id,
        agent_id=agent_id,
        strategy_config={"mode": "auto", "enabled": True},
    )
    resume_produced = resume_reg.producer()
    resume_contract = resume_produced["context_fields"]["context_strategy_contract"]
    assert resume_contract["observed_context_telemetry"]["last_context_input_tokens"] == 244_476
    assert resume_contract["observed_context_telemetry"]["native_compaction_count"] == 1
    assert resume_contract["observed_context_telemetry"]["rollout_oversized"] is True
    assert resume_contract["handoff_receipt"] is None
    instruction = resume_produced["instructions"][0]
    assert "observed_context_telemetry" in instruction
    assert "native_compaction_count >= 2" in instruction
    assert "KeepRaw" in instruction

    # Step 2: Once the agent proposes EpochReset, Core uses streamed last_context_input_tokens
    # (244,476) as the conservative baseline lower bound, preserves source_telemetry in the
    # receipt, and clears stale latest_context_telemetry so the upcoming fresh session never
    # receives the retired session's compaction/oversized cue (preventing double EpochReset).
    plan = {
        "host": {"kind": "codex-cli"},
        "session": {"action": "resume", "context_policy": {"mode": "resume", "binding_scope": "agent"}},
        "transaction": {"turn_key": "sha256:" + "a" * 64},
        "route": {"selected_todo": {"todo_id": "todo_1"}},
    }
    result = {
        "turn_key": "sha256:" + "a" * 64,
        "result_kind": "validated_progress",
        "summary": "Continued long-horizon run past 8 MiB rollout.",
        "work_evidence": ["measured kernel"],
        "validation_evidence": ["runner passed"],
        "context_strategy_proposal_json": _proposal_json(
            operator="EpochReset",
            boundary="replan_checkpoint",
            failure_facts=["branch A plateaued at 1092"],
            open_obligations=["try vector packing"],
        ),
    }
    receipt = evaluate_and_commit_turn_context_strategy(
        plan=plan,
        result=result,
        evidence={"task_validation": {"ok": True}, "writeback": {"ok": True}},
        runtime_root=runtime_root,
        goal_id=goal_id,
        agent_id=agent_id,
        project=workspace,
        strategy_config={
            "mode": "auto",
            "enabled": True,
            # No synthetic exploratory_history_text: Core must use streamed last_context_input_tokens
            # (244,476) as the conservative baseline lower bound to clear cold_prefill_amortization_tokens.
            "cold_prefill_amortization_tokens": 1024,
        },
    )
    st = receipt["source_telemetry"]
    assert st["rollout_oversized"] is True, receipt
    assert st["provider_input_tokens"] == 46_445_940
    assert st["provider_cached_input_tokens"] == 45_600_000
    assert st["last_context_input_tokens"] == 244_476
    assert st["last_context_cached_input_tokens"] == 240_128
    assert st["native_compaction_count"] == 1
    assert receipt["core_adoption"]["metrics"]["baseline_history_tokens"] == 244_476, receipt
    assert receipt["core_adoption"]["adopted_operator"] == "EpochReset", receipt

    state_after_reset = read_context_strategy_state(
        runtime_root, goal_id=goal_id, agent_id=agent_id, session_scope="agent",
    )
    assert "latest_context_telemetry" not in state_after_reset

    # Next turn's context_strategy_contract delivers the ledger-backed EpochReset handoff
    # and omits retired-session observed_context_telemetry so the fresh session starts clean.
    turn_reg = context_strategy_turn_registration(
        {
            "host": {"kind": "codex-cli"},
            "session": {"action": "resume", "context_policy": {"mode": "fresh", "binding_scope": "agent"}},
            "transaction": {"turn_key": "sha256:" + "b" * 64},
            "route": {"selected_todo": {"todo_id": "todo_1"}},
        },
        runtime_root=runtime_root,
        goal_id=goal_id,
        agent_id=agent_id,
        strategy_config={"mode": "auto", "enabled": True},
    )
    produced = turn_reg.producer()
    contract = produced["context_fields"]["context_strategy_contract"]
    assert "observed_context_telemetry" not in contract
    assert contract["handoff_receipt"] is not None
    assert contract["handoff_receipt"]["adopted_operator"] == "EpochReset"

    # Defense-in-depth: even if a legacy persisted state file still has stale latest_context_telemetry
    # alongside a staged EpochReset pending_handoff, the fresh turn omits observed_context_telemetry.
    scope_key = turn_hooks._scope_key(goal_id, agent_id, "agent", "")
    persisted = dict(state_after_reset)
    persisted["latest_context_telemetry"] = {
        "last_context_input_tokens": 244_476,
        "native_compaction_count": 2,
        "rollout_oversized": True,
    }
    turn_hooks._save_context_strategy_state(
        runtime_root, goal_id=goal_id, scope_key=scope_key, state=persisted,
    )
    legacy_produced = turn_reg.producer()
    legacy_contract = legacy_produced["context_fields"]["context_strategy_contract"]
    assert "observed_context_telemetry" not in legacy_contract
    assert legacy_contract["handoff_receipt"]["adopted_operator"] == "EpochReset"

    # Negative bound: oversized rollout with only cumulative provider_input_tokens (no positive
    # last_context_input_tokens) must NOT inflate baseline_history_tokens from cumulative totals.
    zero_live_sid = "sess-long-zero-live"
    _store_codex_cli_session(
        runtime_root,
        lineage={"goal_id": goal_id, "agent_id": "agent-zero-live", "todo_id": "todo_1"},
        session_id=zero_live_sid,
        session_scope="agent",
        session_profile_digest="prof-1",
        goal_ref={"goal_id": goal_id},
    )
    zero_live_path = sessions_dir / f"rollout-2026-12-26-{zero_live_sid}.jsonl"
    zero_live_path.write_text(
        "\n".join([
            json.dumps({"type": "session_meta", "payload": {"id": zero_live_sid}}),
            padding_line,
            json.dumps({
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "total_token_usage": {"input_tokens": 99_000_000, "cached_input_tokens": 90_000_000},
                        "last_token_usage": {"input_tokens": 0, "cached_input_tokens": 0},
                    },
                },
            }),
        ]) + "\n",
        encoding="utf-8",
    )
    zero_receipt = evaluate_and_commit_turn_context_strategy(
        plan={**plan, "transaction": {"turn_key": "sha256:" + "c" * 64}},
        result={**result, "turn_key": "sha256:" + "c" * 64},
        evidence={"task_validation": {"ok": True}, "writeback": {"ok": True}},
        runtime_root=runtime_root,
        goal_id=goal_id,
        agent_id="agent-zero-live",
        project=workspace,
        strategy_config={"mode": "auto", "enabled": True, "cold_prefill_amortization_tokens": 1024},
    )
    assert zero_receipt["source_telemetry"]["rollout_oversized"] is True
    assert zero_receipt["source_telemetry"]["last_context_input_tokens"] is None
    assert zero_receipt["core_adoption"]["metrics"]["baseline_history_tokens"] == zero_receipt["source_telemetry"]["ledger_tokens"]
    assert zero_receipt["core_adoption"]["adopted_operator"] == "KeepRaw"


def test_streaming_rollout_telemetry_replaces_cached_count_on_partial_or_out_of_range_sample(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Accepting a new positive last_token_usage sample must synchronously replace cached_input_tokens."""
    from loopx.capabilities.context_strategy import turn_hooks
    from loopx.control_plane.quota.codex_session_usage import read_codex_rollout_context_telemetry

    codex_home = tmp_path / "codex_home"
    sessions_dir = codex_home / "sessions"
    sessions_dir.mkdir(parents=True)
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setattr(turn_hooks, "_MAX_ROLLOUT_INSPECT_BYTES", 12 * 1024)

    runtime_root = tmp_path / "runtime"
    workspace = tmp_path / "repo"
    workspace.mkdir()
    goal_id = "goal-partial-usage"
    agent_id = "agent-partial"
    session_id = "sess-partial-cache"
    _store_codex_cli_session(
        runtime_root,
        lineage={"goal_id": goal_id, "agent_id": agent_id, "todo_id": "todo_1"},
        session_id=session_id,
        session_scope="agent",
        session_profile_digest="prof-1",
        goal_ref={"goal_id": goal_id},
    )
    rollout_path = sessions_dir / f"rollout-2026-12-26-{session_id}.jsonl"
    padding = json.dumps({"type": "event_msg", "payload": {"type": "agent_trace", "text": "x" * 16_000}})
    base_lines = [
        json.dumps({"type": "session_meta", "payload": {"id": session_id}}),
        padding,
        json.dumps({
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {
                    "last_token_usage": {"input_tokens": 244_476, "cached_input_tokens": 240_128},
                },
            },
        }),
    ]

    def _run_consumer(extra_lines: list[str], turn_hex: str) -> dict[str, object]:
        rollout_path.write_text("\n".join([*base_lines, *extra_lines]) + "\n", encoding="utf-8")
        evaluate_and_commit_turn_context_strategy(
            plan={
                "host": {"kind": "codex-cli"},
                "session": {"action": "resume", "context_policy": {"mode": "resume", "binding_scope": "agent"}},
                "transaction": {"turn_key": "sha256:" + turn_hex * 64},
                "route": {"selected_todo": {"todo_id": "todo_1"}},
            },
            result={
                "turn_key": "sha256:" + turn_hex * 64,
                "result_kind": "validated_progress",
                "summary": "Partial telemetry check.",
                "work_evidence": ["checked rollout"],
                "validation_evidence": ["verified"],
            },
            evidence={"task_validation": {"ok": True}, "writeback": {"ok": True}},
            runtime_root=runtime_root,
            goal_id=goal_id,
            agent_id=agent_id,
            project=workspace,
            strategy_config={"mode": "auto", "enabled": True},
        )
        reg = context_strategy_turn_registration(
            {
                "host": {"kind": "codex-cli"},
                "session": {"action": "resume", "context_policy": {"mode": "resume", "binding_scope": "agent"}},
                "transaction": {"turn_key": "sha256:" + "f" * 64},
                "route": {"selected_todo": {"todo_id": "todo_1"}},
            },
            runtime_root=runtime_root,
            goal_id=goal_id,
            agent_id=agent_id,
            strategy_config={"mode": "auto", "enabled": True},
        )
        return reg.producer()["context_fields"]["context_strategy_contract"]["observed_context_telemetry"]

    # 1. Missing cached_input_tokens on a newer positive input sample -> cached becomes None (not 240128).
    missing_line = json.dumps({
        "type": "event_msg",
        "payload": {"type": "token_count", "info": {"last_token_usage": {"input_tokens": 1024}}},
    })
    obs_missing = _run_consumer([missing_line], "1")
    assert obs_missing["last_context_input_tokens"] == 1024
    assert obs_missing["last_context_cached_input_tokens"] is None

    # 2. Out-of-range cached_input_tokens (> input_tokens) -> cached becomes None.
    oob_line = json.dumps({
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "info": {"last_token_usage": {"input_tokens": 1024, "cached_input_tokens": 2048}},
        },
    })
    obs_oob = _run_consumer([oob_line], "2")
    assert obs_oob["last_context_input_tokens"] == 1024
    assert obs_oob["last_context_cached_input_tokens"] is None

    # 3. Valid cached_input_tokens -> replaced with the sample's own cached value; trailing 0-input marker skips pair.
    valid_line = json.dumps({
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "info": {"last_token_usage": {"input_tokens": 1024, "cached_input_tokens": 512}},
        },
    })
    zero_reset_line = json.dumps({
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "info": {"last_token_usage": {"input_tokens": 0, "cached_input_tokens": 0}},
        },
    })
    obs_valid = _run_consumer([valid_line, zero_reset_line], "3")
    assert obs_valid["last_context_input_tokens"] == 1024
    assert obs_valid["last_context_cached_input_tokens"] == 512
    raw = read_codex_rollout_context_telemetry(rollout_path, expected_session_id=session_id)
    assert raw is not None
    assert raw["last_context_input_tokens"] == 1024
    assert raw["last_context_cached_input_tokens"] == 512


def test_streaming_rollout_telemetry_omitted_after_codex_session_rebind_without_epoch_reset(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rebinding to a new Codex session after KeepRaw must not project the prior session's telemetry."""
    from loopx.capabilities.context_strategy import turn_hooks

    codex_home = tmp_path / "codex_home"
    sessions_dir = codex_home / "sessions"
    sessions_dir.mkdir(parents=True)
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setattr(turn_hooks, "_MAX_ROLLOUT_INSPECT_BYTES", 12 * 1024)

    runtime_root = tmp_path / "runtime"
    workspace = tmp_path / "repo"
    workspace.mkdir()
    goal_id = "goal-rebind-telemetry"
    agent_id = "agent-rebind"
    old_session_id = "sess-rebind-old"
    new_session_id = "sess-rebind-new"
    _store_codex_cli_session(
        runtime_root,
        lineage={"goal_id": goal_id, "agent_id": agent_id, "todo_id": "todo_1"},
        session_id=old_session_id,
        session_scope="agent",
        session_profile_digest="prof-1",
        goal_ref={"goal_id": goal_id},
    )
    rollout_path = sessions_dir / f"rollout-2026-12-26-{old_session_id}.jsonl"
    rollout_path.write_text(
        "\n".join([
            json.dumps({"type": "session_meta", "payload": {"id": old_session_id}}),
            json.dumps({"type": "event_msg", "payload": {"type": "agent_trace", "text": "x" * 16_000}}),
            json.dumps({"type": "event_msg", "payload": {"type": "compacted"}}),
            json.dumps({
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "last_token_usage": {"input_tokens": 244_476, "cached_input_tokens": 240_128},
                    },
                },
            }),
        ]) + "\n",
        encoding="utf-8",
    )

    plan = {
        "host": {"kind": "codex-cli"},
        "session": {"action": "resume", "context_policy": {"mode": "resume", "binding_scope": "agent"}},
        "transaction": {"turn_key": "sha256:" + "a" * 64},
        "route": {"selected_todo": {"todo_id": "todo_1"}},
    }
    evaluate_and_commit_turn_context_strategy(
        plan=plan,
        result={
            "turn_key": "sha256:" + "a" * 64,
            "result_kind": "validated_progress",
            "summary": "KeepRaw turn on old session.",
            "work_evidence": ["measured old session"],
            "validation_evidence": ["ok"],
        },
        evidence={"task_validation": {"ok": True}, "writeback": {"ok": True}},
        runtime_root=runtime_root,
        goal_id=goal_id,
        agent_id=agent_id,
        project=workspace,
        strategy_config={"mode": "auto", "enabled": True},
    )

    # 1. Positive control: resuming the same bound session projects public telemetry without leaking session_id.
    same_reg = context_strategy_turn_registration(
        plan,
        runtime_root=runtime_root,
        goal_id=goal_id,
        agent_id=agent_id,
        strategy_config={"mode": "auto", "enabled": True},
    )
    same_contract = same_reg.producer()["context_fields"]["context_strategy_contract"]
    obs = same_contract["observed_context_telemetry"]
    assert obs["last_context_input_tokens"] == 244_476
    assert obs["last_context_cached_input_tokens"] == 240_128
    assert obs["native_compaction_count"] == 1
    assert obs["rollout_oversized"] is True
    assert "session_id" not in obs

    # 2. Rebind active Codex session without EpochReset -> prior session's telemetry must be omitted.
    _store_codex_cli_session(
        runtime_root,
        lineage={"goal_id": goal_id, "agent_id": agent_id, "todo_id": "todo_1"},
        session_id=new_session_id,
        session_scope="agent",
        session_profile_digest="prof-1",
        goal_ref={"goal_id": goal_id},
    )
    rebound_reg = context_strategy_turn_registration(
        plan,
        runtime_root=runtime_root,
        goal_id=goal_id,
        agent_id=agent_id,
        strategy_config={"mode": "auto", "enabled": True},
    )
    rebound_contract = rebound_reg.producer()["context_fields"]["context_strategy_contract"]
    assert "observed_context_telemetry" not in rebound_contract

    # 3. Unbound/legacy saved telemetry without session_id is also omitted fail-closed on native Codex hosts.
    state_files = list((runtime_root / "goals" / goal_id / "context-strategy").glob("*.json"))
    assert len(state_files) == 1
    persisted = json.loads(state_files[0].read_text(encoding="utf-8"))
    persisted["latest_context_telemetry"].pop("session_id", None)
    state_files[0].write_text(json.dumps(persisted), encoding="utf-8")
    _store_codex_cli_session(
        runtime_root,
        lineage={"goal_id": goal_id, "agent_id": agent_id, "todo_id": "todo_1"},
        session_id=old_session_id,
        session_scope="agent",
        session_profile_digest="prof-1",
        goal_ref={"goal_id": goal_id},
    )
    legacy_reg = context_strategy_turn_registration(
        plan,
        runtime_root=runtime_root,
        goal_id=goal_id,
        agent_id=agent_id,
        strategy_config={"mode": "auto", "enabled": True},
    )
    assert "observed_context_telemetry" not in legacy_reg.producer()["context_fields"]["context_strategy_contract"]
