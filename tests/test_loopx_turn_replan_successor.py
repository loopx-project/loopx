"""Tests for Todo-less autonomous_replan successor contract, recovery, and writeback."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest

from loopx.cli import main as cli_main
from loopx.cli_commands import turn_run_once as turn_run_once_command
from loopx.control_plane.goals.acceptance import (
    inspect_goal_acceptance,
    public_goal_acceptance,
    refine_goal_outcome,
)
from loopx.control_plane.quota.settlement import build_turn_scoped_cli_settlement_plan
from loopx.control_plane.quota.turn_envelope import build_turn_envelope
from loopx.control_plane.turn_driver import (
    LOOPX_TURN_RESULT_SCHEMA_VERSION,
    inspect_loopx_turn_journal,
    run_loopx_turn_once,
    validate_loopx_turn_host_result,
)
from loopx.control_plane.turn_driver.codex_cli import (
    _render_prompt,
    codex_cli_result_schema,
    normalize_codex_result,
    prepare_codex_cli_input,
)
from loopx.control_plane.turn_driver.driver import build_loopx_turn_plan
from loopx.control_plane.turn_driver.executor import turn_journal_path
from loopx.control_plane.turn_driver.host_candidate import build_result, render_prompt
from loopx.control_plane.turn_driver.transaction import TRANSACTION_PHASES
from loopx.control_plane.work_items.semantic_replan_writeback import ReplanWritebackRejected
from test_loopx_turn_driver import _write_live_fixture


def _replan_plan(
    *,
    resolution_mode: str = "todo_lifecycle_settlement",
    satisfying: list[str] | None = None,
    required_any_of: list[str] | None = None,
) -> dict[str, Any]:
    obligation_id = "replan-abcdef0123456789"
    turn_instance_id = "turn-replan-fixture-1"
    settlement = build_turn_scoped_cli_settlement_plan(
        goal_id="fixture-goal",
        agent_id="codex-fixture",
        replan_obligation_id=obligation_id,
        turn_instance_id=turn_instance_id,
        command_prefix="loopx",
        scoped_cli_args="",
        lifecycle_actor_args="",
    ).as_dict()
    obligation = {
        "schema_version": "autonomous_replan_obligation_v0",
        "required": True,
        "obligation_id": obligation_id,
        "agent_id": "codex-fixture",
        "resolution_mode": resolution_mode,
        "satisfying_semantic_outcomes": satisfying if satisfying is not None else ["new_runnable_successor"],
        "triggers": [
            {
                "kind": "completed_advancement_without_successor",
                "todo_id": "todo_fixture0001",
                "agent_id": "codex-fixture",
            }
        ],
    }
    packet = {
        "schema_version": "replan_action_packet_v0",
        "decision": "replan_required",
        "obligation_id": obligation_id,
        "uncovered_frontier": {
            "required_any_of": required_any_of if required_any_of is not None else ["new_runnable_successor"],
        },
    }
    envelope = build_turn_envelope({
        "ok": True,
        "goal_id": "fixture-goal",
        "agent_id": "codex-fixture",
        "decision": "run",
        "should_run": True,
        "effective_action": "autonomous_replan_required",
        "autonomous_replan_obligation": obligation,
        "replan_action_packet": packet,
        "boundary": {
            "write_scope": ["docs/**"],
            "workspace_guard": {"schema_version": "loopx_workspace_guard_v0", "allowed": True},
        },
        "interaction_contract": {
            "schema_version": "loopx_interaction_contract_v0",
            "mode": "autonomous_replan",
            "user_channel": {"action_required": False, "notify": "DONT_NOTIFY"},
            "agent_channel": {"must_attempt": True, "delivery_allowed": False, "quiet_noop_allowed": False},
            "cli_channel": {"spend_after_validation": True, "settlement_plan": settlement},
        },
    })
    return build_loopx_turn_plan(
        envelope,
        host="codex-cli",
        execution_mode="isolated-headless",
        session_scope="agent",
        turn_instance_id=turn_instance_id,
    )


def _base_material_result(plan: Mapping[str, Any], *, kind: str = "replan_required") -> dict[str, Any]:
    return {
        "schema_version": LOOPX_TURN_RESULT_SCHEMA_VERSION,
        "turn_key": plan["transaction"]["turn_key"],
        "result_kind": kind,
        "completed_phases": list(TRANSACTION_PHASES[:2]),
        "classification": "autonomous_replan_successor",
        "recommended_action": "Materialize replan successor.",
        "next_action": "Execute successor step.",
        "delivery_batch_scale": "single_surface",
        "delivery_outcome": "outcome_progress",
        "path_delta_mode": "unchanged",
        "vision_unchanged_reason": "Continuing same Goal path with a concrete successor.",
        "summary": "Planned concrete follow-up work.",
    }


def test_codex_schema_and_prompts_include_replan_successor_contract() -> None:
    schema = codex_cli_result_schema({"turn_envelope": _replan_plan()["turn_envelope"]})
    assert schema["properties"]["replan_successor_json"] == {"type": "string", "maxLength": 2400}
    assert "replan_successor_json" in schema["required"]

    plan = _replan_plan()
    request = {
        "schema_version": "loopx_turn_host_request_v0",
        "turn_key": plan["transaction"]["turn_key"],
        "turn_envelope": plan["turn_envelope"],
    }
    codex_prompt = _render_prompt(request, checked=None)
    assert "replan_successor_json" in codex_prompt
    assert "settle_no_followup" in codex_prompt
    assert "path_delta_mode=unchanged" in codex_prompt

    dsh_prompt = render_prompt({
        "primary_action": "Replan",
        "write_scope": ["docs/**"],
        "workspace_guard": {"allowed": True},
        "replan_action_packet": plan["turn_envelope"]["replan_action_packet"],
    })
    assert "replan_successor_json" in dsh_prompt
    assert "create_successor" in dsh_prompt
    assert "settle_no_followup" in dsh_prompt

    built = build_result(
        request,
        {
            **_base_material_result(plan),
            "replan_successor_json": json.dumps({
                "schema_version": "turn_replan_successor_v0",
                "mode": "create_successor",
                "text": "Verify behavior",
                "priority": "P1",
                "action_kind": "validate",
                "target_key": "verify-behavior",
            }),
        },
    )
    assert "replan_successor_json" in built


def test_host_result_contract_enforces_replan_successor_and_allows_retry() -> None:
    plan = _replan_plan()
    missing = _base_material_result(plan)
    v_missing = validate_loopx_turn_host_result(plan, missing)
    assert not v_missing["ok"]
    assert "replan_successor_json" in " ".join(v_missing["errors"])

    wrong_kind = _base_material_result(plan, kind="validated_progress")
    v_wrong = validate_loopx_turn_host_result(plan, wrong_kind)
    assert not v_wrong["ok"]
    assert "result_kind replan_required" in " ".join(v_wrong["errors"])

    valid_create = {
        **_base_material_result(plan),
        "replan_successor_json": json.dumps({
            "schema_version": "turn_replan_successor_v0",
            "mode": "create_successor",
            "text": "Implement bounded follow-up",
            "priority": "P0",
            "action_kind": "implement",
            "target_key": "bounded-followup",
            "outcome_id": "outcome_main",
        }),
    }
    v_create = validate_loopx_turn_host_result(plan, valid_create)
    assert v_create["ok"], v_create["errors"]
    assert v_create["result"]["replan_successor"] == {
        "schema_version": "turn_replan_successor_v0",
        "mode": "create_successor",
        "text": "Implement bounded follow-up",
        "priority": "P0",
        "action_kind": "implement",
        "target_key": "bounded-followup",
        "outcome_id": "outcome_main",
    }

    stop_payload = {
        "schema_version": LOOPX_TURN_RESULT_SCHEMA_VERSION,
        "turn_key": plan["transaction"]["turn_key"],
        "result_kind": "wait",
        "completed_phases": list(TRANSACTION_PHASES[:2]),
        "classification": "wait_on_input",
        "next_action": "Wait cleanly.",
        "replan_successor_json": "",
        "summary": "Waiting.",
    }
    assert validate_loopx_turn_host_result(plan, stop_payload)["ok"]


def test_settle_no_followup_requires_terminal_vision_and_stop_outcome(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.control_plane.turn_driver import executor as executor_mod

    monkeypatch.setattr(
        executor_mod,
        "normalize_goal_vision_packet",
        lambda pkt, **_kw: {**pkt, "goal_id": "fixture-goal", "agent_id": "codex-fixture"},
    )
    plan = _replan_plan()
    bad = {
        **_base_material_result(plan),
        "path_delta_mode": "material_replan",
        "agent_vision_json": json.dumps({
            "schema_version": "goal_vision_replan_contract_v0",
            "state": "active",
            "path_delta": {"schema_version": "goal_path_delta_v0", "outcome": "replan"},
        }),
        "replan_successor_json": json.dumps({
            "schema_version": "turn_replan_successor_v0",
            "mode": "settle_no_followup",
        }),
    }
    bad.pop("vision_unchanged_reason")
    v_bad = validate_loopx_turn_host_result(plan, bad)
    assert not v_bad["ok"]

    good = {
        **_base_material_result(plan),
        "path_delta_mode": "material_replan",
        "agent_vision_json": json.dumps({
            "schema_version": "goal_vision_replan_contract_v0",
            "state": "no_followup",
            "path_delta": {"schema_version": "goal_path_delta_v0", "outcome": "stop"},
        }),
        "replan_successor_json": json.dumps({
            "schema_version": "turn_replan_successor_v0",
            "mode": "settle_no_followup",
        }),
    }
    good.pop("vision_unchanged_reason")
    v_good = validate_loopx_turn_host_result(plan, good)
    assert v_good["ok"], v_good["errors"]


def test_host_result_contract_failure_retries_with_remediation_prompt(tmp_path: Path) -> None:
    plan = _replan_plan()
    seen_prompts: list[str] = []
    calls = {"host": 0, "writeback": 0, "spend": 0, "scheduler": 0}

    def host_runner(request: Mapping[str, Any]) -> dict[str, Any]:
        calls["host"] += 1
        seen_prompts.append(str(request.get("retry_remediation") or ""))
        if calls["host"] == 1:
            return _base_material_result(plan)
        return {
            **_base_material_result(plan),
            "replan_successor_json": json.dumps({
                "schema_version": "turn_replan_successor_v0",
                "mode": "create_successor",
                "text": "Retry successor",
                "priority": "P1",
                "action_kind": "implement",
                "target_key": "retry-successor",
            }),
        }

    def writeback(_result: Mapping[str, Any], *, effect_ref: str) -> dict[str, Any]:
        calls["writeback"] += 1
        return {"ok": True, "appended": True, "effect_ref": effect_ref, "classification": "ok"}

    def spend(*, effect_ref: str) -> dict[str, Any]:
        calls["spend"] += 1
        return {"ok": True, "appended": True, "effect_ref": effect_ref}

    def scheduler(_payload: Mapping[str, Any]) -> dict[str, Any]:
        calls["scheduler"] += 1
        return {"disposition": "ok", "completed": True, "acknowledged": True}

    common = dict(
        host_runner=host_runner,
        project=tmp_path,
        runtime_root=tmp_path / "runtime",
        goal_id="fixture-goal",
        timeout_seconds=5,
        execute=True,
        task_validator=lambda _p, _r: {"status": "passed", "validator_kind": "callback", "summary": "ok"},
        writeback=writeback,
        spend=spend,
        scheduler=scheduler,
    )
    failed = run_loopx_turn_once(plan, **common)
    assert failed["status"] == "failed", failed
    assert failed["validation_stage"] == "host_result_contract"
    assert calls["writeback"] == 0

    inspected = inspect_loopx_turn_journal(
        tmp_path / "runtime",
        goal_id="fixture-goal",
        agent_id="codex-fixture",
        turn_key=plan["transaction"]["turn_key"],
        retry_failed=True,
    )
    assert inspected["recovery_decision"]["reinvoke_host"] is True
    assert inspected["recovery_decision"]["resume_from"] == "host_execute"

    recovered = run_loopx_turn_once(plan, retry_failed=True, **common)
    assert recovered["status"] == "committed", recovered
    assert calls == {"host": 2, "writeback": 1, "spend": 1, "scheduler": 1}
    assert "replan_successor_json" in seen_prompts[1]


def test_retry_remediation_surfaces_host_result_contract_for_todo_bound_turn() -> None:
    from loopx.control_plane.turn_driver.recovery import host_result_contract_retry_remediation

    journal = {
        "schema_version": "loopx_turn_journal_v0",
        "plan": {
            "action": "execute_selected_todo",
            "turn_envelope": {
                "effective_action": "execute_selected_todo",
                "selected_todo_id": "todo_fixture0001",
            },
        },
        "outcome": {
            "status": "failed",
            "validation_stage": "host_result_contract",
        },
        "status": "failed",
        "validation_stage": "host_result_contract",
        "result_kind": "validation_failed",
        "reason": (
            "host_result_contract failed: "
            "host_result.work_evidence[0] contains disallowed path "
            "/tmp/loopx-benchmark-research/out.txt"
        ),
        "steps": {
            "host_execute": {"status": "completed"},
            "host_result_contract": {
                "status": "failed",
                "errors": [
                    "host_result.work_evidence[0] contains disallowed path "
                    "/tmp/loopx-benchmark-research/out.txt"
                ],
            },
        },
    }
    remediation = host_result_contract_retry_remediation(journal)
    assert remediation is not None
    assert "work_evidence[0]" in remediation
    assert "/tmp/loopx-benchmark-research/out.txt" not in remediation

    legacy_prompt = render_prompt({
        "primary_action": "Execute todo_fixture0001",
        "write_scope": ["docs/**"],
        "workspace_guard": {"allowed": True},
        "retry_remediation": remediation,
    })
    assert "work_evidence[0]" in legacy_prompt
    assert "/tmp/loopx-benchmark-research/out.txt" not in legacy_prompt


def test_todo_bound_turn_failed_host_result_contract_reinvokes_host_with_remediation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, runtime, registry = _write_live_fixture(tmp_path, provider="file")
    host_project = project / "isolated-host-workspace"
    host_project.mkdir()

    seen_prompts: list[str] = []
    seen_remediation: list[str] = []
    calls = {"host": 0}

    def responder(request: Mapping[str, Any], prompt: str, _schema: dict[str, Any]) -> dict[str, Any]:
        calls["host"] += 1
        seen_prompts.append(prompt)
        seen_remediation.append(str(request.get("retry_remediation") or ""))
        (host_project / "done.txt").write_text("ok", encoding="utf-8")
        if calls["host"] == 1:
            work_evidence = ["/tmp/loopx-benchmark-research/private.log"]
        else:
            work_evidence = ["artifact:done.txt"]
        return {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": request["turn_key"],
            "result_kind": "validated_completion",
            "completed_phases": ["host_execute", "typed_result"],
            "classification": "fixture_done",
            "recommended_action": "Next",
            "next_action": "Next",
            "delivery_batch_scale": "implementation",
            "delivery_outcome": "outcome_progress",
            "vision_unchanged_reason": "Done.",
            "path_delta_mode": "unchanged",
            "agent_vision_json": "",
            "progress_observation_json": "",
            "replan_successor_json": "",
            "summary": "Completed fixture todo.",
            "work_evidence": work_evidence,
            "validation_evidence": ["check:done.txt"],
        }

    _patch_codex_cli_host(monkeypatch, responder)
    val_script = (
        "import json, pathlib, sys; json.load(sys.stdin); "
        "raise SystemExit(0 if pathlib.Path('done.txt').exists() else 1)"
    )
    base_args = [
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--validation-command-json", json.dumps([sys.executable, "-c", val_script]),
        "--no-global-sync", "--execute",
    ]
    rc1, out1 = _cli_json(base_args)
    assert rc1 != 0, out1
    assert out1["validation_stage"] == "host_result_contract", out1

    rc2, out2 = _cli_json([*base_args, "--retry-failed-turn"])
    assert rc2 == 0, out2
    assert out2["status"] == "committed", out2
    assert calls["host"] == 2
    assert seen_remediation[0] == ""
    assert "work_evidence[0]" in seen_remediation[1]
    assert "work_evidence[0]" in seen_prompts[1]
    assert "/tmp/loopx-benchmark-research/private.log" not in seen_remediation[1]
    assert "/tmp/loopx-benchmark-research/private.log" not in seen_prompts[1]


def _cli_json(argv: list[str]) -> tuple[int, dict[str, Any]]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = cli_main(argv)
    return rc, json.loads(buf.getvalue())


def _patch_codex_cli_host(
    monkeypatch: pytest.MonkeyPatch,
    responder: Callable[[Mapping[str, Any], str, dict[str, Any]], dict[str, Any]],
) -> None:
    def fake_codex(request: Mapping[str, Any], **_kwargs: Any) -> dict[str, Any]:
        prompt, schema = prepare_codex_cli_input(request)
        raw = responder(request, prompt, schema)
        return normalize_codex_result(request, raw)

    monkeypatch.setattr(turn_run_once_command, "run_codex_cli_host", fake_codex)


def _complete_initial_todo(
    monkeypatch: pytest.MonkeyPatch,
    runtime: Path,
    registry: Path,
    host_project: Path,
) -> dict[str, Any]:
    def complete_responder(request: Mapping[str, Any], _prompt: str, _schema: dict[str, Any]) -> dict[str, Any]:
        (host_project / "done.txt").write_text("ok", encoding="utf-8")
        return {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": request["turn_key"],
            "result_kind": "validated_completion",
            "completed_phases": ["host_execute", "typed_result"],
            "classification": "fixture_done",
            "recommended_action": "Next",
            "next_action": "Next",
            "delivery_batch_scale": "implementation",
            "delivery_outcome": "outcome_progress",
            "vision_unchanged_reason": "Done.",
            "path_delta_mode": "unchanged",
            "agent_vision_json": "",
            "progress_observation_json": "",
            "replan_successor_json": "",
            "summary": "Completed.",
            "work_evidence": ["artifact:done.txt"],
            "validation_evidence": ["check:done.txt"],
        }

    _patch_codex_cli_host(monkeypatch, complete_responder)
    val_script = "import json, pathlib, sys; json.load(sys.stdin); raise SystemExit(0 if pathlib.Path('done.txt').exists() else 1)"
    rc, out = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--validation-command-json", json.dumps([sys.executable, "-c", val_script]),
        "--no-global-sync", "--execute",
    ])
    assert rc == 0, out
    return out


def test_e2e_turn_run_once_create_successor_links_outcome_and_replays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, runtime, registry = _write_live_fixture(tmp_path, provider="file")
    host_project = project / "isolated-host-workspace"
    host_project.mkdir()
    acceptance = public_goal_acceptance(inspect_goal_acceptance(
        registry_path=registry, goal_id="loopx-turn-fixture", runtime_root=str(runtime),
    ))
    refine_goal_outcome(
        registry_path=registry,
        goal_id="loopx-turn-fixture",
        refinement={
            "outcome_id": "outcome_primary",
            "owner_agent_id": "codex-fixture",
            "objective": "Deliver fixture end-to-end.",
            "requirements": [{"id": "req_1", "description": "Complete primary deliverable"}],
            "todo_ids": ["todo_fixture0001"],
            "source": {"ref": "fixture:plan", "summary": "Fixture plan"},
        },
        expected_provider_revision=str(acceptance["provider_revision"]),
        operation_id="fixture-outcome-init",
        runtime_root=str(runtime),
        execute=True,
    )
    _complete_initial_todo(monkeypatch, runtime, registry, host_project)

    ok_val = "import json, sys; json.load(sys.stdin); raise SystemExit(0)"

    # Passing --validation-command-json with missing replan_successor_json fails at host_result_contract.
    _patch_codex_cli_host(
        monkeypatch,
        lambda req, _p, _s: {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": req["turn_key"],
            "result_kind": "replan_required",
            "completed_phases": ["host_execute", "typed_result"],
            "classification": "replan",
            "recommended_action": "Next",
            "next_action": "Next",
            "delivery_batch_scale": "single_surface",
            "delivery_outcome": "outcome_progress",
            "path_delta_mode": "unchanged",
            "vision_unchanged_reason": "Same path.",
            "agent_vision_json": "",
            "progress_observation_json": "",
            "replan_successor_json": "",
            "summary": "Missing successor.",
            "work_evidence": ["artifact:plan"],
            "validation_evidence": ["check:plan"],
        },
    )
    rc_bad, bad_out = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli",
        "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--project", str(host_project),
        "--turn-instance-id", "replan-turn-missing-1",
        "--validation-command-json", json.dumps([sys.executable, "-c", ok_val]),
        "--no-global-sync", "--execute",
    ])
    assert rc_bad == 1
    assert bad_out["validation_stage"] == "host_result_contract", bad_out

    # Now supply replan_successor_json mode=create_successor with --validation-command-json.
    _patch_codex_cli_host(
        monkeypatch,
        lambda req, _p, _s: {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": req["turn_key"],
            "result_kind": "replan_required",
            "completed_phases": ["host_execute", "typed_result"],
            "classification": "replan_successor",
            "recommended_action": "Execute next step.",
            "next_action": "Execute next step.",
            "delivery_batch_scale": "single_surface",
            "delivery_outcome": "outcome_progress",
            "path_delta_mode": "unchanged",
            "vision_unchanged_reason": "Continuing same path.",
            "agent_vision_json": "",
            "progress_observation_json": "",
            "replan_successor_json": json.dumps({
                "schema_version": "turn_replan_successor_v0",
                "mode": "create_successor",
                "text": "Implement follow-up verification",
                "priority": "P1",
                "action_kind": "implement",
                "target_key": "followup-verify",
            }),
            "summary": "Materialized successor.",
            "work_evidence": ["artifact:successor-plan"],
            "validation_evidence": ["check:successor-plan"],
        },
    )
    rc_ok, out = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--turn-instance-id", "replan-turn-create-1",
        "--validation-command-json", json.dumps([sys.executable, "-c", ok_val]),
        "--no-global-sync", "--execute",
    ])
    assert rc_ok == 0, out
    assert out["status"] == "committed"
    assert out["effects"]["state_written"] is True
    assert out["effects"]["quota_spent"] is True

    _, listed = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "list", "--goal-id", "loopx-turn-fixture",
    ])
    todos = listed["todos"]
    open_successors = [t for t in todos if t.get("status") == "open" and t.get("target_key") == "followup-verify"]
    assert len(open_successors) == 1
    succ = open_successors[0]
    assert succ["action_kind"] == "implement"
    assert succ["claimed_by"] == "codex-fixture"
    assert succ.get("replan_obligation_id")

    after_acc = public_goal_acceptance(inspect_goal_acceptance(
        registry_path=registry, goal_id="loopx-turn-fixture", runtime_root=str(runtime),
    ))
    reqs = after_acc["goal_acceptance_contract"]["outcome_requirements"]
    assert succ["todo_id"] in reqs["outcomes"][0]["todo_ids"]
    assert not reqs["acceptance_gaps"]

    # Replay is idempotent and does not duplicate the successor Todo.
    rc_rep, rep = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--resume-turn-key", out["resume_turn_key"], "--no-global-sync", "--execute",
    ])
    assert rc_rep == 0 and rep["replayed"] is True


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_e2e_turn_run_once_settle_no_followup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    host_project = project / "isolated-host-workspace"
    host_project.mkdir()
    _complete_initial_todo(monkeypatch, runtime, registry, host_project)

    vision = {
        "schema_version": "goal_vision_replan_contract_v0",
        "state": "no_followup",
        "vision_patch": {"acceptance_summary": "All work complete; no follow-up needed."},
        "path_delta": {
            "schema_version": "goal_path_delta_v0",
            "outcome": "stop",
            "prior_assumption": "More steps might be needed.",
            "observed_reality": "All checks satisfied.",
            "stopped": ["Closeout complete."],
            "evidence_refs": ["fixture:done-1"],
        },
    }
    _patch_codex_cli_host(
        monkeypatch,
        lambda req, _p, _s: {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": req["turn_key"],
            "result_kind": "replan_required",
            "completed_phases": ["host_execute", "typed_result"],
            "classification": "replan_no_followup",
            "recommended_action": "Stop cleanly.",
            "next_action": "Stop cleanly.",
            "delivery_batch_scale": "single_surface",
            "delivery_outcome": "primary_goal_outcome",
            "path_delta_mode": "material_replan",
            "vision_unchanged_reason": "",
            "agent_vision_json": json.dumps(vision),
            "progress_observation_json": "",
            "replan_successor_json": json.dumps({
                "schema_version": "turn_replan_successor_v0",
                "mode": "settle_no_followup",
            }),
            "summary": "Settled no_followup.",
            "work_evidence": ["artifact:closeout"],
            "validation_evidence": ["check:closeout"],
        },
    )
    ok_val = "import json, sys; json.load(sys.stdin); raise SystemExit(0)"
    argv = [
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--turn-instance-id", "replan-turn-settle-1",
        "--validation-command-json", json.dumps([sys.executable, "-c", ok_val]),
        "--no-global-sync", "--execute",
    ]
    rc, out = _cli_json(argv)
    assert rc == 0, out
    assert out["status"] == "committed"
    _, listed = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "list", "--goal-id", "loopx-turn-fixture",
    ])
    done_todo = next(t for t in listed["todos"] if t["todo_id"] == "todo_fixture0001")
    assert done_todo["no_followup"] is True
    assert done_todo["completion_continuation"] == "no_followup"

    # Idempotent replay on same turn_key preserves committed status and state.
    rc_replay, replay_out = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--resume-turn-key", out["resume_turn_key"], "--no-global-sync", "--execute",
    ])
    assert rc_replay == 0, replay_out
    assert replay_out["status"] == "committed"
    assert replay_out["replayed"] is True


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_settle_no_followup_invalid_explore_rejects_before_todo_mutation_and_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    host_project = project / "isolated-host-workspace"
    host_project.mkdir()
    _complete_initial_todo(monkeypatch, runtime, registry, host_project)

    bad_vision = {
        "schema_version": "goal_vision_replan_contract_v0",
        "state": "no_followup",
        "vision_patch": {"acceptance_summary": "All work complete; no follow-up needed."},
        "path_delta": {
            "schema_version": "goal_path_delta_v0",
            "outcome": "stop",
            "prior_assumption": "More steps might be needed.",
            "observed_reality": "All checks satisfied.",
            "stopped": ["Closeout complete."],
            "evidence_refs": ["fixture:done-1"],
        },
        "explore_result": {
            "schema_version": "explore_result_attachment_v0",
            "input_revision": "",
            "summary": "Missing input revision should reject before settling trigger todo.",
        },
    }
    good_vision = {k: v for k, v in bad_vision.items() if k != "explore_result"}
    calls = {"host": 0}

    def responder(req: Mapping[str, Any], _p: str, _s: dict[str, Any]) -> dict[str, Any]:
        calls["host"] += 1
        return {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": req["turn_key"],
            "result_kind": "replan_required",
            "completed_phases": ["host_execute", "typed_result"],
            "classification": "replan_no_followup",
            "recommended_action": "Stop cleanly.",
            "next_action": "Stop cleanly.",
            "delivery_batch_scale": "single_surface",
            "delivery_outcome": "primary_goal_outcome",
            "path_delta_mode": "material_replan",
            "vision_unchanged_reason": "",
            "agent_vision_json": json.dumps(bad_vision if calls["host"] == 1 else good_vision),
            "progress_observation_json": "",
            "replan_successor_json": json.dumps({
                "schema_version": "turn_replan_successor_v0",
                "mode": "settle_no_followup",
            }),
            "summary": "Settled no_followup.",
            "work_evidence": ["artifact:closeout"],
            "validation_evidence": ["check:closeout"],
        }

    _patch_codex_cli_host(monkeypatch, responder)
    rc_fail, out_fail = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--turn-instance-id", "replan-turn-bad-explore-1",
        "--no-global-sync", "--execute",
    ])
    assert rc_fail == 1
    assert out_fail["status"] == "failed", out_fail
    assert out_fail["validation_stage"] == "task_postcondition", out_fail
    assert out_fail["receipt"]["failed_phase"] == "validation", out_fail

    _, listed = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "list", "--goal-id", "loopx-turn-fixture",
    ])
    trigger_todo = next(t for t in listed["todos"] if t["todo_id"] == "todo_fixture0001")
    assert trigger_todo["completion_continuation"] == "active_goal"
    assert not trigger_todo.get("no_followup")

    rc_ok, out_ok = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--resume-turn-key", out_fail["resume_turn_key"], "--retry-failed-turn",
        "--no-global-sync", "--execute",
    ])
    assert rc_ok == 0, out_ok
    assert out_ok["status"] == "committed"
    assert calls["host"] == 2
    _, listed_after = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "list", "--goal-id", "loopx-turn-fixture",
    ])
    settled_todo = next(t for t in listed_after["todos"] if t["todo_id"] == "todo_fixture0001")
    assert settled_todo["completion_continuation"] == "no_followup"
    assert settled_todo["no_followup"] is True


def _assert_writeback_abort_defers_and_same_turn_resume_publishes_once(
    *,
    monkeypatch: pytest.MonkeyPatch,
    runtime: Path,
    registry: Path,
    host_project: Path,
    turn_instance_id: str,
    reject_fn: Any,
    real_refresh: Any,
) -> None:
    monkeypatch.setattr(turn_run_once_command, "refresh_state_run", reject_fn)
    calls = {"host": 0}

    def responder(req: Mapping[str, Any], _p: str, _s: dict[str, Any]) -> dict[str, Any]:
        calls["host"] += 1
        return {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": req["turn_key"],
            "result_kind": "replan_required",
            "completed_phases": ["host_execute", "typed_result"],
            "classification": "replan_successor",
            "recommended_action": "Next.",
            "next_action": "Next.",
            "delivery_batch_scale": "single_surface",
            "delivery_outcome": "outcome_progress",
            "path_delta_mode": "unchanged",
            "vision_unchanged_reason": "Same path.",
            "agent_vision_json": "",
            "progress_observation_json": "",
            "replan_successor_json": json.dumps({
                "schema_version": "turn_replan_successor_v0",
                "mode": "create_successor",
                "text": "Follow-up step",
                "priority": "P1",
                "action_kind": "implement",
                "target_key": "followup-step",
            }),
            "summary": "Attempt writeback.",
            "work_evidence": ["artifact:plan"],
            "validation_evidence": ["check:plan"],
        }

    _patch_codex_cli_host(monkeypatch, responder)
    ok_val = "import json, sys; json.load(sys.stdin); raise SystemExit(0)"
    rc, out = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--turn-instance-id", turn_instance_id,
        "--validation-command-json", json.dumps([sys.executable, "-c", ok_val]),
        "--no-global-sync", "--execute",
    ])
    assert rc == 1
    assert out["status"] == "failed", out
    assert out["result_kind"] == "writeback_failed"
    journal_path = turn_journal_path(runtime, goal_id="loopx-turn-fixture", turn_key=out["resume_turn_key"])
    journal = json.loads(journal_path.read_text(encoding="utf-8"))
    assert journal["status"] == "failed"
    assert "effect_attempts" not in journal
    assert journal["settlement_result"]["failure"]["kind"] == "writeback_rejected"

    _, listed_fail = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "list", "--goal-id", "loopx-turn-fixture",
    ])
    open_fail = [t for t in listed_fail["todos"] if t.get("status") == "open"]
    assert open_fail == [], open_fail
    deferred_fail = [
        t for t in listed_fail["todos"]
        if t.get("status") == "deferred" and t.get("title") == "Follow-up step"
    ]
    assert len(deferred_fail) == 1, listed_fail
    staged_id = deferred_fail[0]["todo_id"]
    assert deferred_fail[0].get("resume_when") == "resume_at:9999-12-31T23:59:59Z"

    rc_plan_fail, plan_fail = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "plan", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--include-transaction-detail",
    ])
    assert rc_plan_fail == 0, plan_fail
    assert not plan_fail["route"].get("selected_todo"), plan_fail
    assert plan_fail["route"].get("effective_action") == "autonomous_replan_required", plan_fail
    assert not plan_fail["work_contract"].get("selected_todo"), plan_fail

    monkeypatch.setattr(turn_run_once_command, "refresh_state_run", real_refresh)
    rc_ok, out_ok = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--resume-turn-key", out["resume_turn_key"], "--retry-failed-turn",
        "--no-global-sync", "--execute",
    ])
    assert rc_ok == 0, out_ok
    assert out_ok["status"] == "committed"
    assert calls["host"] == 1

    _, listed_ok = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "list", "--goal-id", "loopx-turn-fixture",
    ])
    successors = [t for t in listed_ok["todos"] if t.get("title") == "Follow-up step"]
    assert len(successors) == 1, listed_ok
    assert successors[0]["todo_id"] == staged_id
    assert successors[0]["status"] == "open"
    assert not successors[0].get("resume_when")

    rc_plan_ok, plan_ok = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "plan", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--include-transaction-detail",
    ])
    assert rc_plan_ok == 0, plan_ok
    assert (plan_ok["route"].get("selected_todo") or {}).get("todo_id") == staged_id, plan_ok
    assert plan_ok["work_contract"]["selected_todo"]["todo_id"] == staged_id, plan_ok


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_writeback_aborts_prepared_cleanly_on_replan_writeback_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    host_project = project / "isolated-host-workspace"
    host_project.mkdir()
    _complete_initial_todo(monkeypatch, runtime, registry, host_project)

    real_refresh = turn_run_once_command.refresh_state_run

    def reject_on_commit(**kwargs: Any) -> dict[str, Any]:
        if not kwargs.get("dry_run"):
            raise ReplanWritebackRejected(
                "concurrent obligation rejection",
                obligation={"obligation_id": "replan-abcdef0123456789"},
                semantic_delta={"reason_code": "concurrent_replan_rejected"},
            )
        return real_refresh(**kwargs)

    _assert_writeback_abort_defers_and_same_turn_resume_publishes_once(
        monkeypatch=monkeypatch, runtime=runtime, registry=registry, host_project=host_project,
        turn_instance_id=f"replan-turn-abort-{provider}", reject_fn=reject_on_commit,
        real_refresh=real_refresh,
    )


def test_create_successor_with_unmarked_durable_vision_change_fails_in_validation_without_creating_todo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, runtime, registry = _write_live_fixture(tmp_path, provider="file")
    host_project = project / "isolated-host-workspace"
    host_project.mkdir()

    initial_vision = {
        "schema_version": "goal_vision_replan_contract_v0",
        "state": "active",
        "vision_patch": {
            "vision_summary": "Initial fixture summary.",
            "role_scope": "Initial role scope.",
            "acceptance_summary": "Initial acceptance.",
        },
        "path_delta": {
            "schema_version": "goal_path_delta_v0",
            "outcome": "continue",
            "prior_assumption": "Baseline path.",
            "observed_reality": "Baseline reality.",
            "retained": ["Baseline step retained."],
            "evidence_refs": ["fixture:init-1"],
        },
    }

    def seed_complete_responder(request: Mapping[str, Any], _prompt: str, _schema: dict[str, Any]) -> dict[str, Any]:
        (host_project / "done.txt").write_text("ok", encoding="utf-8")
        return {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": request["turn_key"],
            "result_kind": "validated_completion",
            "completed_phases": ["host_execute", "typed_result"],
            "classification": "fixture_done",
            "recommended_action": "Next",
            "next_action": "Next",
            "delivery_batch_scale": "implementation",
            "delivery_outcome": "outcome_progress",
            "path_delta_mode": "unchanged",
            "vision_unchanged_reason": "",
            "agent_vision_json": json.dumps(initial_vision),
            "progress_observation_json": "",
            "replan_successor_json": "",
            "summary": "Completed.",
            "work_evidence": ["artifact:done.txt"],
            "validation_evidence": ["check:done.txt"],
        }

    _patch_codex_cli_host(monkeypatch, seed_complete_responder)
    val_script = "import json, pathlib, sys; json.load(sys.stdin); raise SystemExit(0 if pathlib.Path('done.txt').exists() else 1)"
    rc_seed, out_seed = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--validation-command-json", json.dumps([sys.executable, "-c", val_script]),
        "--no-global-sync", "--execute",
    ])
    assert rc_seed == 0, out_seed

    bad_vision = {
        "schema_version": "goal_vision_replan_contract_v0",
        "state": "active",
        "vision_patch": {
            "vision_summary": "Modified summary without replan outcome.",
            "role_scope": "Modified role scope without replan outcome.",
            "acceptance_summary": "Updated acceptance.",
        },
        "path_delta": {
            "schema_version": "goal_path_delta_v0",
            "outcome": "continue",
            "prior_assumption": "Continuing.",
            "observed_reality": "Modified durable fields silently.",
            "retained": ["Retaining prior path."],
            "evidence_refs": ["fixture:replan-bad-1"],
        },
    }
    _patch_codex_cli_host(
        monkeypatch,
        lambda req, _p, _s: {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": req["turn_key"],
            "result_kind": "replan_required",
            "completed_phases": ["host_execute", "typed_result"],
            "classification": "replan_successor",
            "recommended_action": "Execute next step.",
            "next_action": "Execute next step.",
            "delivery_batch_scale": "single_surface",
            "delivery_outcome": "outcome_progress",
            "path_delta_mode": "unchanged",
            "vision_unchanged_reason": "",
            "agent_vision_json": json.dumps(bad_vision),
            "progress_observation_json": "",
            "replan_successor_json": json.dumps({
                "schema_version": "turn_replan_successor_v0",
                "mode": "create_successor",
                "text": "Follow-up step",
                "priority": "P1",
                "action_kind": "implement",
                "target_key": "followup-step",
            }),
            "summary": "Attempt create_successor with unmarked durable vision edit.",
            "work_evidence": ["artifact:plan"],
            "validation_evidence": ["check:plan"],
        },
    )
    ok_val = "import json, sys; json.load(sys.stdin); raise SystemExit(0)"
    rc_fail, out_fail = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--turn-instance-id", "replan-turn-bad-vision-1",
        "--validation-command-json", json.dumps([sys.executable, "-c", ok_val]),
        "--no-global-sync", "--execute",
    ])
    assert rc_fail == 1
    assert out_fail["status"] == "failed", out_fail
    assert out_fail["result_kind"] == "validation_failed", out_fail
    assert out_fail["validation"]["status"] == "failed"
    assert "durable fields" in out_fail["validation"]["summary"]
    assert "effect_attempts" not in json.loads(
        turn_journal_path(runtime, goal_id="loopx-turn-fixture", turn_key=out_fail["resume_turn_key"]).read_text(encoding="utf-8")
    )

    _, listed = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "list", "--goal-id", "loopx-turn-fixture",
    ])
    open_todos = [t for t in listed["todos"] if t.get("status") == "open"]
    assert open_todos == [], open_todos


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_writeback_aborts_prepared_cleanly_on_request_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    from loopx.control_plane.effect_runtime import EffectRuntimeRejected

    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    host_project = project / "isolated-host-workspace"
    host_project.mkdir()
    _complete_initial_todo(monkeypatch, runtime, registry, host_project)

    real_refresh = turn_run_once_command.refresh_state_run

    def reject_request_on_commit(**kwargs: Any) -> dict[str, Any]:
        if not kwargs.get("dry_run"):
            raise EffectRuntimeRejected(
                "autonomous agent vision replan changes durable fields vision_summary, role_scope; "
                "provide path_delta with schema_version=goal_path_delta_v0 and outcome=replan",
                diagnostic_code="request_error",
            )
        return real_refresh(**kwargs)

    _assert_writeback_abort_defers_and_same_turn_resume_publishes_once(
        monkeypatch=monkeypatch, runtime=runtime, registry=registry, host_project=host_project,
        turn_instance_id=f"replan-turn-request-abort-{provider}", reject_fn=reject_request_on_commit,
        real_refresh=real_refresh,
    )


def test_staged_deferred_successor_superseded_when_retry_switches_to_settle_no_followup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, runtime, registry = _write_live_fixture(tmp_path, provider="file")
    host_project = project / "isolated-host-workspace"
    host_project.mkdir()
    _complete_initial_todo(monkeypatch, runtime, registry, host_project)

    real_refresh = turn_run_once_command.refresh_state_run

    def fail_commit_once(**kwargs: Any) -> dict[str, Any]:
        if not kwargs.get("dry_run"):
            raise ReplanWritebackRejected(
                "concurrent obligation rejection",
                obligation={"obligation_id": "replan-abcdef0123456789"},
                semantic_delta={"reason_code": "concurrent_replan_rejected"},
            )
        return real_refresh(**kwargs)

    monkeypatch.setattr(turn_run_once_command, "refresh_state_run", fail_commit_once)
    _patch_codex_cli_host(
        monkeypatch,
        lambda req, _p, _s: {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": req["turn_key"],
            "result_kind": "replan_required",
            "completed_phases": ["host_execute", "typed_result"],
            "classification": "replan_successor",
            "recommended_action": "Next.",
            "next_action": "Next.",
            "delivery_batch_scale": "single_surface",
            "delivery_outcome": "outcome_progress",
            "path_delta_mode": "unchanged",
            "vision_unchanged_reason": "Same path.",
            "agent_vision_json": "",
            "progress_observation_json": "",
            "replan_successor_json": json.dumps({
                "schema_version": "turn_replan_successor_v0",
                "mode": "create_successor",
                "text": "Temporary follow-up",
                "priority": "P1",
                "action_kind": "implement",
                "target_key": "tmp-followup",
            }),
            "summary": "Stage successor.",
            "work_evidence": ["artifact:plan"],
            "validation_evidence": ["check:plan"],
        },
    )
    rc1, out1 = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--turn-instance-id", "replan-switch-supersede-1",
        "--no-global-sync", "--execute",
    ])
    assert rc1 == 1 and out1["status"] == "failed", out1

    monkeypatch.setattr(turn_run_once_command, "refresh_state_run", real_refresh)
    _, listed1 = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "list", "--goal-id", "loopx-turn-fixture",
    ])
    staged = next(t for t in listed1["todos"] if t.get("title") == "Temporary follow-up")
    assert staged["status"] == "deferred"

    from loopx.cli_commands.turn_todo_writeback import materialize_replan_successor_before_refresh
    from loopx.control_plane.quota.settlement import SettlementIdentity
    from loopx.control_plane.turn_driver.journal_store import load_turn_journal

    journal1 = load_turn_journal(
        turn_journal_path(runtime, goal_id="loopx-turn-fixture", turn_key=out1["resume_turn_key"])
    )
    sp_id = journal1["plan"]["transaction"]["settlement_plan"]["identity"]
    sid = SettlementIdentity(
        goal_id=sp_id["goal_id"], agent_id=sp_id["agent_id"], todo_id=sp_id.get("todo_id") or "",
        turn_instance_id=sp_id["turn_instance_id"], replan_obligation_id=sp_id["replan_obligation_id"],
    )
    _, failure = materialize_replan_successor_before_refresh(
        journal1["plan"],
        {"replan_successor": {"schema_version": "turn_replan_successor_v0", "mode": "settle_no_followup"}},
        registry_path=registry, runtime_root=runtime, runtime_root_arg=str(runtime),
        settlement_identity=sid, selected_todo={},
    )
    assert failure is None
    _, listed2 = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "list", "--goal-id", "loopx-turn-fixture", "--include-archived",
    ])
    superseded = next(t for t in listed2["todos"] if t["todo_id"] == staged["todo_id"])
    assert superseded["status"] == "done" and superseded.get("note") == "superseded", superseded


def test_retry_remediation_surfaces_validation_and_writeback_reasons_redacted() -> None:
    from loopx.control_plane.turn_driver.recovery import host_result_contract_retry_remediation

    plan = _replan_plan()
    validation_journal = {
        "plan": plan,
        "status": "failed",
        "validation_stage": "task_postcondition",
        "receipt": {"failed_phase": "validation"},
        "task_validation": {
            "ok": False,
            "summary": "preview rejected for /Users/tester/private/file.txt: missing path_delta outcome=replan",
        },
    }
    val_msg = host_result_contract_retry_remediation(validation_journal)
    assert val_msg is not None
    assert "missing path_delta outcome=replan" in val_msg
    assert "/Users/tester/private/file.txt" not in val_msg

    writeback_journal = {
        "plan": plan,
        "status": "failed",
        "result_kind": "writeback_failed",
        "receipt": {"failed_phase": "durable_writeback"},
        "settlement_result": {
            "failure": {
                "step_kind": "durable_writeback",
                "reason": "rejected /tmp/secret.json: durable fields vision_summary changed",
            },
        },
    }
    wb_msg = host_result_contract_retry_remediation(writeback_journal)
    assert wb_msg is not None
    assert "durable fields vision_summary changed" in wb_msg
    assert "/tmp/secret.json" not in wb_msg


def test_todoless_autonomous_replan_skips_workspace_validator_unless_reflection_present(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, runtime, registry = _write_live_fixture(tmp_path, provider="file")
    host_project = project / "isolated-host-workspace"
    host_project.mkdir()
    _complete_initial_todo(monkeypatch, runtime, registry, host_project)

    _patch_codex_cli_host(
        monkeypatch,
        lambda req, _p, _s: {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": req["turn_key"],
            "result_kind": "replan_required",
            "completed_phases": ["host_execute", "typed_result"],
            "classification": "replan_successor",
            "recommended_action": "Execute next step.",
            "next_action": "Execute next step.",
            "delivery_batch_scale": "single_surface",
            "delivery_outcome": "outcome_progress",
            "path_delta_mode": "unchanged",
            "vision_unchanged_reason": "Continuing same Goal path.",
            "agent_vision_json": "",
            "progress_observation_json": "",
            "replan_successor_json": json.dumps({
                "schema_version": "turn_replan_successor_v0",
                "mode": "create_successor",
                "text": "Governance successor step",
                "priority": "P1",
                "action_kind": "implement",
                "target_key": "governance-successor",
            }),
            "summary": "Materialized successor without workspace edits.",
            "work_evidence": ["artifact:successor-plan"],
            "validation_evidence": ["check:successor-plan"],
        },
    )
    failing_workspace_validator = "raise SystemExit(9)"
    # Default --validation-command-scope all must run explicit validator and reject with zero created Todos.
    rc_default, out_default = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--turn-instance-id", "replan-turn-scope-all-1",
        "--validation-command-json", json.dumps([sys.executable, "-c", failing_workspace_validator]),
        "--no-global-sync", "--execute",
    ])
    assert rc_default == 1, out_default
    assert out_default["validation_stage"] == "task_postcondition", out_default
    _, listed_before = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "list", "--goal-id", "loopx-turn-fixture",
    ])
    assert [t for t in listed_before["todos"] if t["status"] == "open"] == []

    # Opting into --validation-command-scope selected_todo skips workspace validator on Todo-less governance replan.
    rc, out = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--turn-instance-id", "replan-turn-skip-workspace-val-1",
        "--validation-command-json", json.dumps([sys.executable, "-c", failing_workspace_validator]),
        "--validation-command-scope", "selected_todo",
        "--no-global-sync", "--execute",
    ])
    assert rc == 0, out
    assert out["status"] == "committed"


def test_todoless_autonomous_replan_failed_task_postcondition_reinvokes_host_with_remediation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, runtime, registry = _write_live_fixture(tmp_path, provider="file")
    host_project = project / "isolated-host-workspace"
    host_project.mkdir()
    _complete_initial_todo(monkeypatch, runtime, registry, host_project)

    seen_remediation: list[str] = []
    calls = {"host": 0}

    def responder(request: Mapping[str, Any], prompt: str, _schema: dict[str, Any]) -> dict[str, Any]:
        calls["host"] += 1
        seen_remediation.append(str(request.get("retry_remediation") or ""))
        assert (request.get("retry_remediation") or "") in prompt
        return {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": request["turn_key"],
            "result_kind": "replan_required",
            "completed_phases": ["host_execute", "typed_result"],
            "classification": "replan_successor",
            "recommended_action": "Execute next step.",
            "next_action": "Execute next step.",
            "delivery_batch_scale": "single_surface",
            "delivery_outcome": "outcome_progress",
            "path_delta_mode": "unchanged",
            "vision_unchanged_reason": "Continuing same Goal path.",
            "agent_vision_json": "",
            "progress_observation_json": "",
            "replan_successor_json": json.dumps({
                "schema_version": "turn_replan_successor_v0",
                "mode": "create_successor",
                "text": "Retryable governance successor",
                "priority": "P1",
                "action_kind": "implement",
                "target_key": "retryable-successor",
                **({"outcome_id": "nonexistent_outcome"} if calls["host"] == 1 else {}),
            }),
            "summary": "Attempt successor creation.",
            "work_evidence": ["artifact:successor-plan"],
            "validation_evidence": ["check:successor-plan"],
        }

    _patch_codex_cli_host(monkeypatch, responder)
    rc_fail, out_fail = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--turn-instance-id", "replan-turn-postcond-retry-1",
        "--no-global-sync", "--execute",
    ])
    assert rc_fail == 1
    assert out_fail["status"] == "failed", out_fail
    assert out_fail["validation_stage"] == "task_postcondition", out_fail
    assert out_fail["validation"]["status"] == "failed", out_fail

    inspected = inspect_loopx_turn_journal(
        runtime,
        goal_id="loopx-turn-fixture",
        agent_id="codex-fixture",
        turn_key=out_fail["resume_turn_key"],
        retry_failed=True,
    )
    assert inspected["recovery_decision"]["action"] == "continue"
    assert inspected["recovery_decision"]["resume_from"] == "host_execute"
    assert inspected["recovery_decision"]["reinvoke_host"] is True

    rc_ok, out_ok = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--resume-turn-key", out_fail["resume_turn_key"], "--retry-failed-turn",
        "--no-global-sync", "--execute",
    ])
    assert rc_ok == 0, out_ok
    assert out_ok["status"] == "committed", out_ok
    assert calls["host"] == 2
    assert "nonexistent_outcome" in seen_remediation[1]


def test_refresh_turn_candidate_reraises_refresh_task_lease_unavailable(tmp_path: Path) -> None:
    from loopx.cli_commands.turn_todo_writeback import refresh_turn_candidate
    from loopx.control_plane.quota.execution_preparation import RefreshTaskLeaseUnavailable
    from loopx.control_plane.quota.settlement import SettlementIdentity

    def failing_refresh(**_kwargs: Any) -> dict[str, object]:
        raise RefreshTaskLeaseUnavailable("lease unavailable for Turn")

    identity = SettlementIdentity(
        goal_id="fixture-goal",
        agent_id="codex-fixture",
        todo_id="todo_fixture0001",
        turn_instance_id="turn-1",
    )
    with pytest.raises(RefreshTaskLeaseUnavailable, match="lease unavailable"):
        refresh_turn_candidate(
            {
                "result_kind": "validated_progress",
                "classification": "fixture_progress",
                "recommended_action": "Continue",
                "delivery_batch_scale": "single_surface",
                "delivery_outcome": "outcome_progress",
            },
            refresh_state_fn=failing_refresh,
            split_vision_fn=lambda _r: (None, None),
            registry_path=tmp_path / "registry.json",
            runtime_root_arg=str(tmp_path / "runtime"),
            goal_id="fixture-goal",
            agent_id="codex-fixture",
            selected_todo={"todo_id": "todo_fixture0001"},
            settlement_identity=identity,
            delivery_workspace_path=tmp_path,
            task_lease_proof={"idempotency_key": "k1", "expected_version": 1},
            rebound_lease_active=False,
            retry_failed_turn=False,
            no_global_sync=True,
            goal_ref=None,
        )


def _probe_cli_subprocess(registry: Path, runtime: Path, *args: str) -> dict[str, Any]:
    repo_root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": str(repo_root)}
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime),
            "--format",
            "json",
            *args,
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    return json.loads(proc.stdout)


def _find_turn_journal_by_instance(runtime: Path, turn_instance_id: str) -> dict[str, Any]:
    for path in runtime.rglob("*.json"):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(payload, dict) or not isinstance(payload.get("plan"), dict) or "turn_key" not in payload:
            continue
        plan = payload["plan"]
        sp_id = plan.get("transaction", {}).get("settlement_plan", {}).get("identity", {})
        if (
            payload.get("turn_instance_id") == turn_instance_id
            or plan.get("turn_instance_id") == turn_instance_id
            or sp_id.get("turn_instance_id") == turn_instance_id
        ):
            return payload
    raise AssertionError(f"missing turn journal for turn_instance_id={turn_instance_id}")


def _staged_successor_responder(req: Mapping[str, Any], _p: str, _s: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": "loopx_turn_result_v0",
        "turn_key": req["turn_key"],
        "result_kind": "replan_required",
        "completed_phases": ["host_execute", "typed_result"],
        "classification": "replan_successor",
        "recommended_action": "Next.",
        "next_action": "Next.",
        "delivery_batch_scale": "single_surface",
        "delivery_outcome": "outcome_progress",
        "path_delta_mode": "unchanged",
        "vision_unchanged_reason": "Same path.",
        "agent_vision_json": "",
        "progress_observation_json": "",
        "replan_successor_json": json.dumps({
            "schema_version": "turn_replan_successor_v0",
            "mode": "create_successor",
            "text": "Follow-up step",
            "priority": "P1",
            "action_kind": "implement",
            "target_key": "followup-step",
        }),
        "summary": "Stage successor.",
        "work_evidence": ["artifact:plan"],
        "validation_evidence": ["check:plan"],
    }


def _assert_successor_hidden_concurrent(
    registry: Path, runtime: Path, *, expected_effective_action: str = "autonomous_replan_required",
) -> str:
    listed = _probe_cli_subprocess(registry, runtime, "todo", "list", "--goal-id", "loopx-turn-fixture")
    assert [t for t in listed["todos"] if t.get("status") == "open"] == [], listed
    deferred = [
        t for t in listed["todos"]
        if t.get("status") == "deferred" and t.get("title") == "Follow-up step"
    ]
    assert len(deferred) == 1, listed
    assert deferred[0].get("resume_when") == "resume_at:9999-12-31T23:59:59Z"

    plan = _probe_cli_subprocess(
        registry,
        runtime,
        "turn",
        "plan",
        "--goal-id",
        "loopx-turn-fixture",
        "--agent-id",
        "codex-fixture",
        "--include-transaction-detail",
    )
    assert not plan["route"].get("selected_todo"), plan
    assert plan["route"].get("effective_action") == expected_effective_action, plan
    assert not plan["work_contract"].get("selected_todo"), plan
    return str(deferred[0]["todo_id"])


def _assert_successor_published(registry: Path, runtime: Path, staged_id: str) -> None:
    listed = _probe_cli_subprocess(registry, runtime, "todo", "list", "--goal-id", "loopx-turn-fixture")
    successors = [t for t in listed["todos"] if t.get("title") == "Follow-up step"]
    assert len(successors) == 1, listed
    assert successors[0]["todo_id"] == staged_id
    assert successors[0]["status"] == "open"
    assert not successors[0].get("resume_when")

    plan = _probe_cli_subprocess(
        registry,
        runtime,
        "turn",
        "plan",
        "--goal-id",
        "loopx-turn-fixture",
        "--agent-id",
        "codex-fixture",
        "--include-transaction-detail",
    )
    assert (plan["route"].get("selected_todo") or {}).get("todo_id") == staged_id, plan
    assert plan["route"].get("effective_action") == "normal_run", plan
    assert plan["work_contract"]["selected_todo"]["todo_id"] == staged_id, plan


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("fail_first", [True, False])
def test_staged_successor_hidden_from_concurrent_cli_during_refresh_and_published_only_after_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, fail_first: bool,
) -> None:
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    host_project = project / "isolated-host-workspace"
    host_project.mkdir()
    _complete_initial_todo(monkeypatch, runtime, registry, host_project)

    real_refresh = turn_run_once_command.refresh_state_run
    mid_probes: list[str] = []
    calls = {"host": 0, "commit_refresh": 0}

    def responder(req: Mapping[str, Any], p: str, s: dict[str, Any]) -> dict[str, Any]:
        calls["host"] += 1
        return _staged_successor_responder(req, p, s)

    def probing_refresh(**kwargs: Any) -> dict[str, Any]:
        if not kwargs.get("dry_run"):
            calls["commit_refresh"] += 1
            staged_id = _assert_successor_hidden_concurrent(registry, runtime)
            mid_probes.append(staged_id)
            if fail_first and calls["commit_refresh"] == 1:
                raise ReplanWritebackRejected(
                    "concurrent obligation rejection",
                    obligation={"obligation_id": "replan-abcdef0123456789"},
                    semantic_delta={"reason_code": "concurrent_replan_rejected"},
                )
            res = real_refresh(**kwargs)
            assert (
                _assert_successor_hidden_concurrent(
                    registry, runtime, expected_effective_action="agent_scope_wait",
                )
                == staged_id
            )
            return res
        return real_refresh(**kwargs)

    monkeypatch.setattr(turn_run_once_command, "refresh_state_run", probing_refresh)
    _patch_codex_cli_host(monkeypatch, responder)
    rc1, out1 = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--turn-instance-id", f"replan-concurrent-{provider}-{int(fail_first)}",
        "--no-global-sync", "--execute",
    ])
    assert len(mid_probes) == 1
    staged_id = mid_probes[0]

    if fail_first:
        assert rc1 == 1 and out1["status"] == "failed", out1
        assert _assert_successor_hidden_concurrent(registry, runtime) == staged_id
        monkeypatch.setattr(turn_run_once_command, "refresh_state_run", real_refresh)
        rc2, out2 = _cli_json([
            "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
            "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
            "--agent-id", "codex-fixture", "--project", str(host_project),
            "--resume-turn-key", out1["resume_turn_key"], "--retry-failed-turn",
            "--no-global-sync", "--execute",
        ])
        assert rc2 == 0 and out2["status"] == "committed", out2
    else:
        assert rc1 == 0 and out1["status"] == "committed", out1

    assert calls["host"] == 1
    _assert_successor_published(registry, runtime, staged_id)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize(
    "crash_point",
    ["before_refresh", "after_writeback_before_spend", "before_publish", "after_publish"],
)
def test_staged_successor_crash_recovery_across_settlement_and_publication_boundaries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, crash_point: str,
) -> None:
    from loopx.control_plane.quota.settlement import SettlementIdentity, read_heartbeat_settlement
    from loopx.control_plane.turn_driver.journal_store import load_turn_journal

    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    host_project = project / "isolated-host-workspace"
    host_project.mkdir()
    _complete_initial_todo(monkeypatch, runtime, registry, host_project)

    real_refresh = turn_run_once_command.refresh_state_run
    real_spend = turn_run_once_command.spend_quota_slot
    real_publish = turn_run_once_command.publish_settled_replan_successor
    calls = {"host": 0}

    def responder(req: Mapping[str, Any], p: str, s: dict[str, Any]) -> dict[str, Any]:
        calls["host"] += 1
        return _staged_successor_responder(req, p, s)

    def _proofs_present(journal_payload: Mapping[str, Any]) -> tuple[dict[str, Any] | None, Any]:
        sp_id = journal_payload["plan"]["transaction"]["settlement_plan"]["identity"]
        sid = SettlementIdentity(
            goal_id=sp_id["goal_id"], agent_id=sp_id["agent_id"], todo_id=sp_id.get("todo_id") or "",
            turn_instance_id=sp_id["turn_instance_id"], replan_obligation_id=sp_id["replan_obligation_id"],
        )
        j = load_turn_journal(turn_journal_path(runtime, goal_id="loopx-turn-fixture", turn_key=str(journal_payload["turn_key"])))
        rb = read_heartbeat_settlement(
            runtime, goal_id=sid.goal_id, agent_id=sid.agent_id, todo_id=sid.todo_id,
            turn_instance_id=sid.turn_instance_id, replan_obligation_id=sid.replan_obligation_id,
            registry_path=registry, goal_ref=None,
        )
        return j, rb

    if crash_point == "before_refresh":
        def crash_before_refresh(**kwargs: Any) -> dict[str, Any]:
            if not kwargs.get("dry_run"):
                raise SystemExit(73)
            return real_refresh(**kwargs)

        monkeypatch.setattr(turn_run_once_command, "refresh_state_run", crash_before_refresh)
    elif crash_point == "after_writeback_before_spend":
        def crash_before_spend(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
            raise SystemExit(73)

        monkeypatch.setattr(turn_run_once_command, "spend_quota_slot", crash_before_spend)
    elif crash_point == "before_publish":
        def crash_before_publish(**_kwargs: Any) -> dict[str, Any] | None:
            raise SystemExit(73)

        monkeypatch.setattr(turn_run_once_command, "publish_settled_replan_successor", crash_before_publish)
    else:
        def crash_after_publish(**kwargs: Any) -> dict[str, Any] | None:
            j = load_turn_journal(
                turn_journal_path(runtime, goal_id="loopx-turn-fixture", turn_key=str(kwargs["turn_key"]))
            )
            assert j is not None and j.get("status") == "committed", j
            sid = kwargs["settlement_identity"]
            rb = read_heartbeat_settlement(
                runtime, goal_id=sid.goal_id, agent_id=sid.agent_id, todo_id=sid.todo_id,
                turn_instance_id=sid.turn_instance_id, replan_obligation_id=sid.replan_obligation_id,
                registry_path=registry, goal_ref=kwargs["goal_ref"],
            )
            assert rb is not None and rb.writeback_event is not None and rb.spend_event is not None
            real_publish(**kwargs)
            raise SystemExit(73)

        monkeypatch.setattr(turn_run_once_command, "publish_settled_replan_successor", crash_after_publish)

    _patch_codex_cli_host(monkeypatch, responder)
    turn_instance_id = f"replan-crash-{crash_point}-{provider}"
    if crash_point == "after_writeback_before_spend":
        rc_guard, guard = _cli_json([
            "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
            "quota", "should-run", "--codex-app", "--context-delivery", "off",
            "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
            "--turn-instance-id", turn_instance_id,
        ])
        assert rc_guard == 0 and guard.get("should_run") is True, guard
    with pytest.raises(SystemExit) as exc_info:
        _cli_json([
            "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
            "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
            "--agent-id", "codex-fixture", "--project", str(host_project),
            "--turn-instance-id", turn_instance_id,
            "--no-global-sync", "--execute",
        ])
    assert exc_info.value.code == 73

    crashed_journal = _find_turn_journal_by_instance(runtime, turn_instance_id)
    journal_on_disk, rb = _proofs_present(crashed_journal)
    assert journal_on_disk is not None

    if crash_point == "after_publish":
        listed = _probe_cli_subprocess(registry, runtime, "todo", "list", "--goal-id", "loopx-turn-fixture")
        open_succ = [t for t in listed["todos"] if t.get("status") == "open" and t.get("title") == "Follow-up step"]
        assert len(open_succ) == 1, listed
        staged_id = str(open_succ[0]["todo_id"])
        assert journal_on_disk["status"] == "committed"
        assert rb is not None and rb.writeback_event is not None and rb.spend_event is not None
        _assert_successor_published(registry, runtime, staged_id)
    elif crash_point == "before_publish":
        assert journal_on_disk["status"] == "committed"
        assert rb is not None and rb.writeback_run is not None and rb.writeback_event is not None and rb.spend_event is not None
        listed = _probe_cli_subprocess(registry, runtime, "todo", "list", "--goal-id", "loopx-turn-fixture")
        assert [t for t in listed["todos"] if t.get("status") == "open"] == [], listed
        deferred = [t for t in listed["todos"] if t.get("status") == "deferred" and t.get("title") == "Follow-up step"]
        assert len(deferred) == 1, listed
        staged_id = str(deferred[0]["todo_id"])
        plan = _probe_cli_subprocess(
            registry, runtime, "turn", "plan", "--goal-id", "loopx-turn-fixture",
            "--agent-id", "codex-fixture", "--include-transaction-detail",
        )
        assert plan["route"].get("effective_action") == "normal_run", plan
        assert (plan["route"].get("selected_todo") or {}).get("todo_id") == staged_id, plan
        assert plan["route"].get("would_invoke_host") is True, plan
    else:
        expected_action = {
            "before_refresh": "autonomous_replan_required",
            "after_writeback_before_spend": "unsettled_host_turn_recovery",
        }[crash_point]
        staged_id = _assert_successor_hidden_concurrent(
            registry, runtime, expected_effective_action=expected_action,
        )
        assert journal_on_disk["status"] == "in_progress"
        if crash_point == "after_writeback_before_spend":
            assert rb is not None and rb.writeback_run is not None and rb.spend_event is None

    monkeypatch.setattr(turn_run_once_command, "refresh_state_run", real_refresh)
    monkeypatch.setattr(turn_run_once_command, "spend_quota_slot", real_spend)
    monkeypatch.setattr(turn_run_once_command, "publish_settled_replan_successor", real_publish)
    rc_resume, out_resume = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--resume-turn-key", crashed_journal["turn_key"],
        "--no-global-sync", "--execute",
    ])
    assert rc_resume == 0 and out_resume["status"] == "committed", out_resume
    if crash_point in {"before_publish", "after_publish"}:
        assert out_resume.get("replayed") is True, out_resume
    assert calls["host"] == 1
    _assert_successor_published(registry, runtime, staged_id)


def test_publish_settled_replan_successor_refuses_in_progress_or_missing_spend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from loopx.cli_commands.turn_todo_writeback import publish_settled_replan_successor
    from loopx.control_plane.quota.settlement import SettlementIdentity
    from loopx.control_plane.turn_driver import replan_successor_publication

    project, runtime, registry = _write_live_fixture(tmp_path, provider="file")
    host_project = project / "isolated-host-workspace"
    host_project.mkdir()
    _complete_initial_todo(monkeypatch, runtime, registry, host_project)

    real_spend = turn_run_once_command.spend_quota_slot
    monkeypatch.setattr(turn_run_once_command, "spend_quota_slot", lambda *_a, **_kw: (_ for _ in ()).throw(SystemExit(73)))
    _patch_codex_cli_host(monkeypatch, _staged_successor_responder)
    rc_guard, guard = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "quota", "should-run", "--codex-app", "--context-delivery", "off",
        "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--turn-instance-id", "replan-guard-unit-1",
    ])
    assert rc_guard == 0 and guard.get("should_run") is True, guard
    with pytest.raises(SystemExit):
        _cli_json([
            "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
            "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
            "--agent-id", "codex-fixture", "--project", str(host_project),
            "--turn-instance-id", "replan-guard-unit-1",
            "--no-global-sync", "--execute",
        ])
    monkeypatch.setattr(turn_run_once_command, "spend_quota_slot", real_spend)

    crashed_journal = _find_turn_journal_by_instance(runtime, "replan-guard-unit-1")
    sp_id = crashed_journal["plan"]["transaction"]["settlement_plan"]["identity"]
    sid = SettlementIdentity(
        goal_id=sp_id["goal_id"], agent_id=sp_id["agent_id"], todo_id=sp_id.get("todo_id") or "",
        turn_instance_id=sp_id["turn_instance_id"], replan_obligation_id=sp_id["replan_obligation_id"],
    )
    turn_key = str(crashed_journal["turn_key"])
    staged_id = _assert_successor_hidden_concurrent(
        registry, runtime, expected_effective_action="unsettled_host_turn_recovery",
    )

    # Case 1: journal still in_progress -> returns None, Todo stays deferred.
    assert publish_settled_replan_successor(
        registry_path=registry, runtime_root=runtime, runtime_root_arg=str(runtime),
        settlement_identity=sid, selected_todo={}, turn_key=turn_key, goal_ref=None, todo_id=staged_id,
    ) is None
    assert _assert_successor_hidden_concurrent(
        registry, runtime, expected_effective_action="unsettled_host_turn_recovery",
    ) == staged_id

    # Case 2: journal forced committed in probe, but spend_event still missing -> returns None, Todo stays deferred.
    monkeypatch.setattr(replan_successor_publication, "load_turn_journal", lambda _p: {"status": "committed"})
    monkeypatch.setattr(
        replan_successor_publication,
        "read_heartbeat_settlement",
        lambda *_a, **_kw: SimpleNamespace(
            settlement=SimpleNamespace(failure=None, value={"ok": True}),
            writeback_run={"ok": True},
            writeback_event={"ok": True},
            spend_event=None,
        ),
    )
    assert publish_settled_replan_successor(
        registry_path=registry, runtime_root=runtime, runtime_root_arg=str(runtime),
        settlement_identity=sid, selected_todo={}, turn_key=turn_key, goal_ref=None, todo_id=staged_id,
    ) is None
    assert _assert_successor_hidden_concurrent(
        registry, runtime, expected_effective_action="unsettled_host_turn_recovery",
    ) == staged_id


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize(("requested_priority", "expected_priority"), [("p4", "P4"), (None, "P1")])
def test_replan_successor_priority_p4_parity_and_default_p1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
    requested_priority: str | None, expected_priority: str,
) -> None:
    from loopx.control_plane.turn_driver.replan_successor import normalize_turn_replan_successor

    with pytest.raises(ValueError, match="P0, P1, P2, P3, P4"):
        normalize_turn_replan_successor({
            "schema_version": "turn_replan_successor_v0",
            "mode": "create_successor",
            "text": "Invalid priority",
            "priority": "P5",
            "action_kind": "implement",
            "target_key": "bad-prio",
        })

    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    host_project = project / "isolated-host-workspace"
    host_project.mkdir()
    _complete_initial_todo(monkeypatch, runtime, registry, host_project)

    calls = {"host": 0}

    def responder(req: Mapping[str, Any], _p: str, _s: dict[str, Any]) -> dict[str, Any]:
        calls["host"] += 1
        spec: dict[str, Any] = {
            "schema_version": "turn_replan_successor_v0",
            "mode": "create_successor",
            "text": "Successor priority check",
            "action_kind": "implement",
            "target_key": "prio-successor",
        }
        if requested_priority is not None:
            spec["priority"] = requested_priority
        return {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": req["turn_key"],
            "result_kind": "replan_required",
            "completed_phases": ["host_execute", "typed_result"],
            "classification": "replan_successor",
            "recommended_action": "Execute.",
            "next_action": "Execute.",
            "delivery_batch_scale": "single_surface",
            "delivery_outcome": "outcome_progress",
            "path_delta_mode": "unchanged",
            "vision_unchanged_reason": "Same path.",
            "agent_vision_json": "",
            "progress_observation_json": "",
            "replan_successor_json": json.dumps(spec),
            "summary": "Priority parity check.",
            "work_evidence": ["artifact:plan"],
            "validation_evidence": ["check:plan"],
        }

    _patch_codex_cli_host(monkeypatch, responder)
    rc_turn, out_turn = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--turn-instance-id", f"replan-prio-{provider}-{expected_priority}",
        "--no-global-sync", "--execute",
    ])
    assert rc_turn == 0 and out_turn["status"] == "committed", out_turn
    assert calls["host"] == 1

    rc_add, out_add = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "add", "--goal-id", "loopx-turn-fixture", "--role", "agent",
        "--text", "Manual P4 backlog item", "--priority", "P4",
    ])
    assert rc_add == 0 and out_add["ok"] is True, out_add

    _, listed = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "list", "--goal-id", "loopx-turn-fixture",
    ])
    manual = next(t for t in listed["todos"] if t.get("title") == "Manual P4 backlog item")
    assert manual["priority"] == "P4"
    successor = next(t for t in listed["todos"] if t.get("title") == "Successor priority check")
    assert successor["priority"] == expected_priority
    assert successor["status"] == "open"


def _trigger_before_publish_exit(
    *,
    monkeypatch: pytest.MonkeyPatch,
    registry: Path,
    runtime: Path,
    host_project: Path,
    turn_instance_id: str,
    calls: dict[str, int],
) -> tuple[str, str]:
    real_publish = turn_run_once_command.publish_settled_replan_successor
    monkeypatch.setattr(
        turn_run_once_command,
        "publish_settled_replan_successor",
        lambda **_kw: (_ for _ in ()).throw(SystemExit(73)),
    )

    def responder(req: Mapping[str, Any], p: str, s: dict[str, Any]) -> dict[str, Any]:
        calls["host"] += 1
        return _staged_successor_responder(req, p, s)

    _patch_codex_cli_host(monkeypatch, responder)
    with pytest.raises(SystemExit) as exc_info:
        _cli_json([
            "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
            "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
            "--agent-id", "codex-fixture", "--project", str(host_project),
            "--turn-instance-id", turn_instance_id,
            "--no-global-sync", "--execute",
        ])
    assert exc_info.value.code == 73
    monkeypatch.setattr(turn_run_once_command, "publish_settled_replan_successor", real_publish)
    listed = _probe_cli_subprocess(registry, runtime, "todo", "list", "--goal-id", "loopx-turn-fixture")
    deferred = [
        t for t in listed["todos"]
        if t.get("status") == "deferred" and t.get("title") == "Follow-up step"
    ]
    assert len(deferred) == 1, listed
    assert [t for t in listed["todos"] if t.get("status") == "open"] == [], listed
    journal = _find_turn_journal_by_instance(runtime, turn_instance_id)
    assert journal["status"] == "committed", journal
    return str(deferred[0]["todo_id"]), str(journal["turn_key"])


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_before_publish_exit_projects_read_only_plan_and_reconciles_via_quota_should_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    host_project = project / "isolated-host-workspace"
    host_project.mkdir()
    _complete_initial_todo(monkeypatch, runtime, registry, host_project)

    calls = {"host": 0}
    staged_id, _ = _trigger_before_publish_exit(
        monkeypatch=monkeypatch, registry=registry, runtime=runtime, host_project=host_project,
        turn_instance_id=f"replan-plan-guard-{provider}", calls=calls,
    )

    # 1. Read-only `turn plan` with a fresh --turn-instance-id sees normal_run + staged_id
    # while disk `todo list` remains deferred.
    rc_plan, plan = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "plan", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--turn-instance-id", f"fresh-plan-{provider}", "--include-transaction-detail",
    ])
    assert rc_plan == 0, plan
    assert plan["route"].get("effective_action") == "normal_run", plan
    assert (plan["route"].get("selected_todo") or {}).get("todo_id") == staged_id, plan
    assert plan["route"].get("would_invoke_host") is True, plan
    listed_ro = _probe_cli_subprocess(registry, runtime, "todo", "list", "--goal-id", "loopx-turn-fixture")
    assert [t for t in listed_ro["todos"] if t.get("status") == "open"] == [], listed_ro
    assert len([t for t in listed_ro["todos"] if t.get("todo_id") == staged_id and t.get("status") == "deferred"]) == 1

    # 2. Executing `quota should-run` (no --resume-turn-key) reconciles deferred->open
    # and selects staged_id.
    rc_guard, guard = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "quota", "should-run", "--codex-app", "--context-delivery", "off",
        "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--turn-instance-id", f"fresh-guard-{provider}",
    ])
    assert rc_guard == 0, guard
    assert guard.get("should_run") is True, guard
    assert guard.get("effective_action") == "normal_run", guard
    assert (guard.get("selected_todo") or {}).get("todo_id") == staged_id, guard
    listed_after = _probe_cli_subprocess(registry, runtime, "todo", "list", "--goal-id", "loopx-turn-fixture")
    successors = [t for t in listed_after["todos"] if t.get("title") == "Follow-up step"]
    assert len(successors) == 1, listed_after
    assert successors[0]["todo_id"] == staged_id
    assert successors[0]["status"] == "open"
    assert not successors[0].get("resume_when")


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_before_publish_exit_reconciles_directly_on_fresh_turn_run_once_and_replays_idempotently(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    host_project = project / "isolated-host-workspace"
    host_project.mkdir()
    _complete_initial_todo(monkeypatch, runtime, registry, host_project)

    calls = {"host": 0}
    staged_id, replan_turn_key = _trigger_before_publish_exit(
        monkeypatch=monkeypatch, registry=registry, runtime=runtime, host_project=host_project,
        turn_instance_id=f"replan-exec-drain-{provider}", calls=calls,
    )

    seen_selected: list[str] = []

    def followup_responder(req: Mapping[str, Any], prompt: str, _s: dict[str, Any]) -> dict[str, Any]:
        calls["host"] += 1
        seen_selected.append(staged_id if staged_id in prompt else "")
        return {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": req["turn_key"],
            "result_kind": "validated_progress",
            "completed_phases": ["host_execute", "typed_result"],
            "classification": "fixture_progress",
            "recommended_action": "Continue.",
            "next_action": "Continue.",
            "delivery_batch_scale": "implementation",
            "delivery_outcome": "outcome_progress",
            "path_delta_mode": "unchanged",
            "vision_unchanged_reason": "Continuing staged successor.",
            "agent_vision_json": "",
            "progress_observation_json": "",
            "replan_successor_json": "",
            "summary": "Executed reconciled successor.",
            "work_evidence": ["artifact:plan"],
            "validation_evidence": ["check:plan"],
        }

    _patch_codex_cli_host(monkeypatch, followup_responder)
    ok_val = "import json, sys; json.load(sys.stdin); raise SystemExit(0)"
    rc_exec, out_exec = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--turn-instance-id", f"fresh-exec-{provider}",
        "--validation-command-json", json.dumps([sys.executable, "-c", ok_val]),
        "--no-global-sync", "--execute",
    ])
    assert rc_exec == 0 and out_exec["status"] == "committed", out_exec
    assert seen_selected == [staged_id], seen_selected
    assert calls["host"] == 2
    _assert_successor_published(registry, runtime, staged_id)

    # Explicit --resume-turn-key on the original replan turn still replays idempotently.
    rc_replay, out_replay = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--resume-turn-key", replan_turn_key,
        "--no-global-sync", "--execute",
    ])
    assert rc_replay == 0 and out_replay["status"] == "committed", out_replay
    assert out_replay.get("replayed") is True, out_replay
    assert calls["host"] == 2
    listed_final = _probe_cli_subprocess(registry, runtime, "todo", "list", "--goal-id", "loopx-turn-fixture")
    assert len([t for t in listed_final["todos"] if t.get("title") == "Follow-up step"]) == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_manual_redefer_preserved_across_plan_should_run_and_reconcile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    from loopx.control_plane.turn_driver.replan_successor_publication import (
        STAGED_REPLAN_SUCCESSOR_RESUME_WHEN,
        reconcile_settled_replan_successors,
    )

    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    host_project = project / "isolated-host-workspace"
    host_project.mkdir()
    _complete_initial_todo(monkeypatch, runtime, registry, host_project)

    _patch_codex_cli_host(monkeypatch, _staged_successor_responder)
    rc_pub, out_pub = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--turn-instance-id", f"replan-redefer-src-{provider}",
        "--no-global-sync", "--execute",
    ])
    assert rc_pub == 0 and out_pub["status"] == "committed", out_pub
    listed_pub = _probe_cli_subprocess(registry, runtime, "todo", "list", "--goal-id", "loopx-turn-fixture")
    staged_id = next(
        str(t["todo_id"]) for t in listed_pub["todos"]
        if t.get("status") == "open" and t.get("title") == "Follow-up step"
    )

    rc_defer, out_defer = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "update", "--goal-id", "loopx-turn-fixture", "--todo-id", staged_id,
        "--role", "agent", "--agent-id", "codex-fixture", "--status", "deferred",
        "--resume-when", STAGED_REPLAN_SUCCESSOR_RESUME_WHEN,
    ])
    assert rc_defer == 0 and out_defer["ok"] is True, out_defer

    assert reconcile_settled_replan_successors(
        registry_path=registry, runtime_root=runtime, runtime_root_arg=str(runtime),
        goal_id="loopx-turn-fixture", agent_id="codex-fixture",
    ) == []

    rc_plan, plan = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "plan", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--turn-instance-id", f"plan-redefer-{provider}", "--include-transaction-detail",
    ])
    assert rc_plan == 0, plan
    assert not plan["route"].get("selected_todo"), plan

    rc_guard, guard = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "quota", "should-run", "--codex-app", "--context-delivery", "off",
        "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--turn-instance-id", f"guard-redefer-{provider}",
    ])
    assert rc_guard == 0, guard
    assert not guard.get("selected_todo"), guard

    listed_after = _probe_cli_subprocess(registry, runtime, "todo", "list", "--goal-id", "loopx-turn-fixture")
    row = next(t for t in listed_after["todos"] if t["todo_id"] == staged_id)
    assert row["status"] == "deferred"
    assert row.get("resume_when") == STAGED_REPLAN_SUCCESSOR_RESUME_WHEN


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_ordinary_wake_without_staged_successor_transfers_zero_archived_todos(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    from loopx.control_plane.turn_driver import replan_successor_publication

    extra_done = tuple(
        f"- [x] Historical step {i}\n"
        f"  <!-- loopx:todo todo_id=todo_hist_{i:04d} status=done task_class=advancement_task claimed_by=codex-fixture -->"
        for i in range(4096)
    )
    project, runtime, registry = _write_live_fixture(
        tmp_path, provider=provider, extra_agent_todo_lines=extra_done,
    )
    rc_arch, out_arch = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "archive-completed", "--goal-id", "loopx-turn-fixture",
        "--role", "agent", "--max-active-done", "0", "--execute",
    ])
    assert rc_arch == 0 and out_arch["moved_count"] == 4096, out_arch

    canonical_calls: list[dict[str, Any]] = []
    real_read_canonical = replan_successor_publication.read_canonical_todos_if_promoted

    def _spy_read_canonical(**kwargs: Any) -> dict[str, Any]:
        canonical_calls.append(kwargs)
        return real_read_canonical(**kwargs)

    bounded_calls: list[tuple[dict[str, Any], int, list[Any]]] = []
    real_list_todos = replan_successor_publication.list_goal_todos

    def _spy_list_todos(**kwargs: Any) -> dict[str, Any]:
        res = real_list_todos(**kwargs)
        payload_bytes = len(json.dumps(res, ensure_ascii=False).encode("utf-8"))
        bounded_calls.append((kwargs, payload_bytes, list(res.get("todos") or [])))
        return res

    monkeypatch.setattr(replan_successor_publication, "read_canonical_todos_if_promoted", _spy_read_canonical)
    monkeypatch.setattr(replan_successor_publication, "list_goal_todos", _spy_list_todos)

    rc_guard, guard = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "quota", "should-run", "--codex-app", "--context-delivery", "off",
        "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--turn-instance-id", f"ordinary-wake-{provider}",
    ])
    assert rc_guard == 0, guard
    assert guard.get("should_run") is True, guard
    assert guard.get("effective_action") == "normal_run", guard
    assert (guard.get("selected_todo") or {}).get("todo_id") == "todo_fixture0001", guard
    assert canonical_calls == []
    assert len(bounded_calls) == 1
    call_kwargs, payload_bytes, returned_todos = bounded_calls[0]
    assert call_kwargs["status"] == "deferred"
    assert call_kwargs["role"] == "agent"
    assert call_kwargs["read_scope"] == "active"
    assert call_kwargs["include_acceptance"] is False
    assert returned_todos == []
    assert payload_bytes < 4096


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_before_publish_exit_owner_stop_preserves_deferred_until_owner_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    from loopx.control_plane.turn_driver.replan_successor_publication import (
        STAGED_REPLAN_SUCCESSOR_RESUME_WHEN,
        is_settled_unpublished_replan_successor_todo,
        projected_settled_unpublished_selected_todo_context_result,
    )

    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    host_project = project / "isolated-host-workspace"
    host_project.mkdir()
    _complete_initial_todo(monkeypatch, runtime, registry, host_project)

    calls = {"host": 0}
    staged_id, _ = _trigger_before_publish_exit(
        monkeypatch=monkeypatch, registry=registry, runtime=runtime, host_project=host_project,
        turn_instance_id=f"replan-stop-{provider}", calls=calls,
    )
    assert calls["host"] == 1

    rc_stop, out_stop = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "goal-lifecycle", "--goal-id", "loopx-turn-fixture",
        "--operation", "stop", "--actor-kind", "owner",
        "--reason", "Owner paused Goal before publication.", "--execute",
    ])
    assert rc_stop == 0 and out_stop["ok"] is True, out_stop

    assert is_settled_unpublished_replan_successor_todo(
        registry_path=registry, runtime_root=runtime, goal_id="loopx-turn-fixture", todo_id=staged_id,
    ) is False
    assert projected_settled_unpublished_selected_todo_context_result(
        registry_path=registry, runtime_root=runtime, goal_id="loopx-turn-fixture", todo_id=staged_id,
    ) is None

    rc_plan, plan = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "plan", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--turn-instance-id", f"stopped-plan-{provider}", "--include-transaction-detail",
    ])
    assert rc_plan == 0, plan
    assert not plan["route"].get("selected_todo"), plan
    assert plan["route"].get("would_invoke_host") is False, plan

    rc_guard_stopped, guard_stopped = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "quota", "should-run", "--codex-app", "--context-delivery", "off",
        "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--turn-instance-id", f"stopped-guard-{provider}",
    ])
    assert rc_guard_stopped == 0, guard_stopped
    assert guard_stopped.get("should_run") is False, guard_stopped
    assert guard_stopped.get("effective_action") == "quota_skip", guard_stopped
    assert guard_stopped.get("pause_cause") == "goal_stopped", guard_stopped
    assert not guard_stopped.get("selected_todo"), guard_stopped

    listed_stopped = _probe_cli_subprocess(registry, runtime, "todo", "list", "--goal-id", "loopx-turn-fixture")
    row_stopped = next(t for t in listed_stopped["todos"] if t["todo_id"] == staged_id)
    assert row_stopped["status"] == "deferred"
    assert row_stopped.get("resume_when") == STAGED_REPLAN_SUCCESSOR_RESUME_WHEN

    rc_resume, out_resume = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "goal-lifecycle", "--goal-id", "loopx-turn-fixture",
        "--operation", "resume", "--actor-kind", "owner",
        "--reason", "Owner resumed Goal.", "--execute",
    ])
    assert rc_resume == 0 and out_resume["ok"] is True, out_resume

    rc_guard_resumed, guard_resumed = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "quota", "should-run", "--codex-app", "--context-delivery", "off",
        "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--turn-instance-id", f"resumed-guard-{provider}",
    ])
    assert rc_guard_resumed == 0, guard_resumed
    assert guard_resumed.get("should_run") is True, guard_resumed
    assert guard_resumed.get("effective_action") == "normal_run", guard_resumed
    assert (guard_resumed.get("selected_todo") or {}).get("todo_id") == staged_id, guard_resumed
    assert calls["host"] == 1

    listed_resumed = _probe_cli_subprocess(registry, runtime, "todo", "list", "--goal-id", "loopx-turn-fixture")
    row_resumed = next(t for t in listed_resumed["todos"] if t["todo_id"] == staged_id)
    assert row_resumed["status"] == "open"
    assert not row_resumed.get("resume_when")


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_reconcile_concurrent_owner_stop_at_update_entry_preserves_deferred_until_owner_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    from loopx.control_plane.todos import provider_update
    from loopx.control_plane.turn_driver import replan_successor_publication
    from loopx.control_plane.turn_driver.replan_successor_publication import (
        STAGED_REPLAN_SUCCESSOR_RESUME_WHEN,
    )

    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    host_project = project / "isolated-host-workspace"
    host_project.mkdir()
    _complete_initial_todo(monkeypatch, runtime, registry, host_project)

    calls = {"host": 0}
    staged_id, _ = _trigger_before_publish_exit(
        monkeypatch=monkeypatch, registry=registry, runtime=runtime, host_project=host_project,
        turn_instance_id=f"replan-race-{provider}", calls=calls,
    )
    assert calls["host"] == 1

    # 1. Pause at update_goal_todo entry -> concurrent owner stop -> resume update_goal_todo.
    real_update = replan_successor_publication.update_goal_todo
    stop_injected = {"entry": False}

    def _racing_update_entry(**kwargs: Any) -> dict[str, Any]:
        if not stop_injected["entry"]:
            stop_injected["entry"] = True
            rc_stop, out_stop = _cli_json([
                "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
                "goal-lifecycle", "--goal-id", "loopx-turn-fixture",
                "--operation", "stop", "--actor-kind", "owner",
                "--reason", "Concurrent owner stop at update_goal_todo entry.", "--execute",
            ])
            assert rc_stop == 0 and out_stop["ok"] is True, out_stop
        return real_update(**kwargs)

    monkeypatch.setattr(replan_successor_publication, "update_goal_todo", _racing_update_entry)
    rc_guard_1, guard_1 = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "quota", "should-run", "--codex-app", "--context-delivery", "off",
        "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--turn-instance-id", f"race-guard-1-{provider}",
    ])
    assert stop_injected["entry"] is True
    assert rc_guard_1 == 0, guard_1
    assert guard_1.get("should_run") is False, guard_1
    assert guard_1.get("effective_action") == "quota_skip", guard_1
    assert guard_1.get("pause_cause") == "goal_stopped", guard_1
    assert not guard_1.get("selected_todo"), guard_1

    listed_stopped = _probe_cli_subprocess(registry, runtime, "todo", "list", "--goal-id", "loopx-turn-fixture")
    row_stopped = next(t for t in listed_stopped["todos"] if t["todo_id"] == staged_id)
    assert row_stopped["status"] == "deferred"
    assert row_stopped.get("resume_when") == STAGED_REPLAN_SUCCESSOR_RESUME_WHEN
    monkeypatch.setattr(replan_successor_publication, "update_goal_todo", real_update)

    # 2. Resume Goal, then verify TS commit-boundary lock also blocks a concurrent owner stop
    #    happening right before _dispatch_canonical_todo_update (after Python registry hash).
    rc_resume_1, out_resume_1 = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "goal-lifecycle", "--goal-id", "loopx-turn-fixture",
        "--operation", "resume", "--actor-kind", "owner",
        "--reason", "Owner resumed Goal after entry race.", "--execute",
    ])
    assert rc_resume_1 == 0 and out_resume_1["ok"] is True, out_resume_1

    real_dispatch = provider_update._dispatch_canonical_todo_update
    stop_injected_ts = {"dispatch": False}

    def _racing_ts_dispatch(req: dict[str, Any], *, registry_path: Path) -> Any:
        if not stop_injected_ts["dispatch"]:
            stop_injected_ts["dispatch"] = True
            rc_stop2, out_stop2 = _cli_json([
                "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
                "goal-lifecycle", "--goal-id", "loopx-turn-fixture",
                "--operation", "stop", "--actor-kind", "owner",
                "--reason", "Concurrent owner stop before TS commit.", "--execute",
            ])
            assert rc_stop2 == 0 and out_stop2["ok"] is True, out_stop2
        return real_dispatch(req, registry_path=registry_path)

    monkeypatch.setattr(provider_update, "_dispatch_canonical_todo_update", _racing_ts_dispatch)
    rc_guard_2, guard_2 = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "quota", "should-run", "--codex-app", "--context-delivery", "off",
        "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--turn-instance-id", f"race-guard-2-{provider}",
    ])
    assert stop_injected_ts["dispatch"] is True
    assert rc_guard_2 == 0, guard_2
    assert guard_2.get("should_run") is False, guard_2
    assert guard_2.get("effective_action") == "quota_skip", guard_2
    assert guard_2.get("pause_cause") == "goal_stopped", guard_2
    assert not guard_2.get("selected_todo"), guard_2

    listed_stopped_2 = _probe_cli_subprocess(registry, runtime, "todo", "list", "--goal-id", "loopx-turn-fixture")
    row_stopped_2 = next(t for t in listed_stopped_2["todos"] if t["todo_id"] == staged_id)
    assert row_stopped_2["status"] == "deferred"
    assert row_stopped_2.get("resume_when") == STAGED_REPLAN_SUCCESSOR_RESUME_WHEN
    monkeypatch.setattr(provider_update, "_dispatch_canonical_todo_update", real_dispatch)

    # 3. Final owner resume opens that exact staged successor on the next guard.
    rc_resume_2, out_resume_2 = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "goal-lifecycle", "--goal-id", "loopx-turn-fixture",
        "--operation", "resume", "--actor-kind", "owner",
        "--reason", "Final owner resume.", "--execute",
    ])
    assert rc_resume_2 == 0 and out_resume_2["ok"] is True, out_resume_2

    rc_guard_3, guard_3 = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "quota", "should-run", "--codex-app", "--context-delivery", "off",
        "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--turn-instance-id", f"race-guard-3-{provider}",
    ])
    assert rc_guard_3 == 0, guard_3
    assert guard_3.get("should_run") is True, guard_3
    assert guard_3.get("effective_action") == "normal_run", guard_3
    assert (guard_3.get("selected_todo") or {}).get("todo_id") == staged_id, guard_3
    assert calls["host"] == 1

    listed_resumed = _probe_cli_subprocess(registry, runtime, "todo", "list", "--goal-id", "loopx-turn-fixture")
    row_resumed = next(t for t in listed_resumed["todos"] if t["todo_id"] == staged_id)
    assert row_resumed["status"] == "open"
    assert not row_resumed.get("resume_when")


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("race_seam", ["update_entry", "ts_dispatch"])
def test_concurrent_resume_when_pause_preserved_at_successor_publication_and_replay_idempotent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, race_seam: str,
) -> None:
    from loopx.control_plane.todos import provider_update
    from loopx.control_plane.turn_driver import replan_successor_publication

    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    host_project = project / "isolated-host-workspace"
    host_project.mkdir()
    _complete_initial_todo(monkeypatch, runtime, registry, host_project)

    calls = {"host": 0}
    staged_id, replan_turn_key = _trigger_before_publish_exit(
        monkeypatch=monkeypatch, registry=registry, runtime=runtime, host_project=host_project,
        turn_instance_id=f"replan-pause-race-{race_seam}-{provider}", calls=calls,
    )
    assert calls["host"] == 1

    new_pause = "resume_at:2026-12-31T00:00:00Z"
    injected = {"done": False}

    def _inject_concurrent_pause() -> None:
        if injected["done"]:
            return
        injected["done"] = True
        rc_pause, out_pause = _cli_json([
            "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
            "todo", "update", "--goal-id", "loopx-turn-fixture", "--todo-id", staged_id,
            "--role", "agent", "--agent-id", "codex-fixture", "--status", "deferred",
            "--resume-when", new_pause, "--reason", "Concurrent pause before publish.",
        ])
        assert rc_pause == 0 and out_pause["ok"] is True, out_pause

    if race_seam == "update_entry":
        real_update = replan_successor_publication.update_goal_todo

        def _racing_update(**kwargs: Any) -> dict[str, Any]:
            _inject_concurrent_pause()
            return real_update(**kwargs)

        monkeypatch.setattr(replan_successor_publication, "update_goal_todo", _racing_update)
    else:
        real_dispatch = provider_update._dispatch_canonical_todo_update

        def _racing_dispatch(req: dict[str, Any], *, registry_path: Path) -> Any:
            _inject_concurrent_pause()
            return real_dispatch(req, registry_path=registry_path)

        monkeypatch.setattr(provider_update, "_dispatch_canonical_todo_update", _racing_dispatch)

    rc_guard, guard = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "quota", "should-run", "--codex-app", "--context-delivery", "off",
        "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--turn-instance-id", f"pause-guard-{race_seam}-{provider}",
    ])
    assert injected["done"] is True
    assert rc_guard == 0, guard
    assert not guard.get("selected_todo"), guard

    listed_paused = _probe_cli_subprocess(registry, runtime, "todo", "list", "--goal-id", "loopx-turn-fixture")
    paused_row = next(t for t in listed_paused["todos"] if t["todo_id"] == staged_id)
    assert paused_row["status"] == "deferred"
    assert paused_row.get("resume_when") == new_pause

    # Original Turn replay still succeeds idempotently without clearing the concurrent pause.
    rc_replay, out_replay = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--resume-turn-key", replan_turn_key, "--no-global-sync", "--execute",
    ])
    assert rc_replay == 0 and out_replay["status"] == "committed", out_replay
    assert out_replay.get("replayed") is True, out_replay
    assert calls["host"] == 1

    listed_after_replay = _probe_cli_subprocess(registry, runtime, "todo", "list", "--goal-id", "loopx-turn-fixture")
    row_after_replay = next(t for t in listed_after_replay["todos"] if t["todo_id"] == staged_id)
    assert row_after_replay["status"] == "deferred"
    assert row_after_replay.get("resume_when") == new_pause


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_unrelated_revision_conflict_retains_operation_id_and_publishes_on_next_reconcile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    from loopx.control_plane.turn_driver import replan_successor_publication

    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    host_project = project / "isolated-host-workspace"
    host_project.mkdir()
    _complete_initial_todo(monkeypatch, runtime, registry, host_project)

    calls = {"host": 0}
    staged_id, replan_turn_key = _trigger_before_publish_exit(
        monkeypatch=monkeypatch, registry=registry, runtime=runtime, host_project=host_project,
        turn_instance_id=f"replan-unrelated-rev-{provider}", calls=calls,
    )

    real_update = replan_successor_publication.update_goal_todo
    bumped = {"done": False}

    def _bump_unrelated_revision(**kwargs: Any) -> dict[str, Any]:
        if not bumped["done"]:
            bumped["done"] = True
            rc_add, out_add = _cli_json([
                "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
                "todo", "add", "--goal-id", "loopx-turn-fixture", "--role", "agent",
                "--text", "Unrelated note bumping provider revision", "--status", "deferred",
                "--resume-when", "resume_at:2026-12-31T00:00:00Z",
            ])
            assert rc_add == 0 and out_add["ok"] is True, out_add
        return real_update(**kwargs)

    monkeypatch.setattr(replan_successor_publication, "update_goal_todo", _bump_unrelated_revision)
    assert replan_successor_publication.reconcile_settled_replan_successors(
        registry_path=registry, runtime_root=runtime, runtime_root_arg=str(runtime),
        goal_id="loopx-turn-fixture", agent_id="codex-fixture",
    ) == []
    assert bumped["done"] is True
    monkeypatch.setattr(replan_successor_publication, "update_goal_todo", real_update)

    # Next reconcile publishes with the retained original publication operation ID.
    assert replan_successor_publication.reconcile_settled_replan_successors(
        registry_path=registry, runtime_root=runtime, runtime_root_arg=str(runtime),
        goal_id="loopx-turn-fixture", agent_id="codex-fixture",
    ) == [staged_id]

    rc_replay, out_replay = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--resume-turn-key", replan_turn_key, "--no-global-sync", "--execute",
    ])
    assert rc_replay == 0 and out_replay["status"] == "committed", out_replay
    assert out_replay.get("replayed") is True, out_replay
    assert calls["host"] == 1
    _assert_successor_published(registry, runtime, staged_id)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_exact_origin_turn_locator_bounds_journal_reads_and_recovers_missing_or_corrupt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    from loopx.control_plane.turn_driver import replan_successor_publication
    from test_loopx_turn_driver import _link_fixture_goal_source

    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    shared_runtime, shared_registry = _link_fixture_goal_source(tmp_path, registry)
    host_project = project / "isolated-host-workspace"
    host_project.mkdir()
    _complete_initial_todo(monkeypatch, runtime, registry, host_project)

    calls = {"host": 0}
    staged_id, replan_turn_key = _trigger_before_publish_exit(
        monkeypatch=monkeypatch, registry=registry, runtime=runtime, host_project=host_project,
        turn_instance_id=f"replan-locator-{provider}", calls=calls,
    )
    locator_path = runtime / "goals" / "loopx-turn-fixture" / "replan-successors" / f"{staged_id}.json"
    assert locator_path.is_file()
    origin_journal_path = turn_journal_path(runtime, goal_id="loopx-turn-fixture", turn_key=replan_turn_key)
    origin_journal_bytes = origin_journal_path.read_bytes()

    # Add 512 unrelated synthetic history snapshots into turns/.
    turns_dir = runtime / "goals" / "loopx-turn-fixture" / "turns"
    for i in range(512):
        digest = f"{i:064x}"
        (turns_dir / f"{digest}.json").write_text(
            json.dumps({
                "schema_version": "loopx_turn_journal_v0",
                "status": "committed",
                "turn_key": f"sha256:{digest}",
                "plan": {"transaction": {"settlement_plan": {"identity": {"goal_id": "loopx-turn-fixture"}}}},
            }),
            encoding="utf-8",
        )

    journal_reads: list[Path] = []
    real_load_journal = replan_successor_publication.load_turn_journal

    def _spy_load_journal(path: Path) -> dict[str, Any] | None:
        journal_reads.append(Path(path).resolve())
        return real_load_journal(path)

    monkeypatch.setattr(replan_successor_publication, "load_turn_journal", _spy_load_journal)

    # Read-only `turn plan` from linked global registry reads ONLY the exact origin journal (bounded <= 6).
    rc_plan, plan = _cli_json([
        "--registry", str(shared_registry), "--format", "json",
        "turn", "plan", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--turn-instance-id", f"linked-plan-{provider}", "--include-transaction-detail",
    ])
    assert rc_plan == 0, plan
    assert plan["route"].get("effective_action") == "normal_run", plan
    assert (plan["route"].get("selected_todo") or {}).get("todo_id") == staged_id, plan
    assert 1 <= len(journal_reads) <= 6, len(journal_reads)
    assert set(journal_reads) == {origin_journal_path.resolve()}, set(journal_reads)
    assert not (shared_runtime / "goals" / "loopx-turn-fixture").exists()
    assert origin_journal_path.read_bytes() == origin_journal_bytes

    # Invalid UTF-8 locator -> normal plan and wake return 0, leave Todo deferred,
    # scan 0 history snapshots, and spend 0 quota.
    saved_locator_bytes = locator_path.read_bytes()
    ledger_path = runtime / "goals" / "loopx-turn-fixture" / "rollout-event-log.jsonl"
    spent_before_bad = sum(
        1 for line in ledger_path.read_text(encoding="utf-8").splitlines() if '"quota_slot_spent"' in line
    )
    locator_path.write_bytes(b"\xff\xfe\x80invalid")
    journal_reads.clear()
    for plan_args in (
        ["--registry", str(registry), "--runtime-root", str(runtime)],
        ["--registry", str(shared_registry)],
    ):
        rc_utf8_plan, utf8_plan = _cli_json([
            *plan_args, "--format", "json",
            "turn", "plan", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
            "--turn-instance-id", f"utf8-plan-{provider}", "--include-transaction-detail",
        ])
        assert rc_utf8_plan == 0, utf8_plan
        assert not (utf8_plan["route"].get("selected_todo") or {}).get("todo_id"), utf8_plan
    assert journal_reads == []
    for wake_args in (
        ["--registry", str(registry), "--runtime-root", str(runtime)],
        ["--registry", str(shared_registry)],
    ):
        rc_utf8_guard, utf8_guard = _cli_json([
            *wake_args, "--format", "json",
            "quota", "should-run", "--codex-app", "--context-delivery", "off",
            "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
            "--turn-instance-id", f"utf8-locator-guard-{provider}",
        ])
        assert rc_utf8_guard == 0, utf8_guard
        assert not utf8_guard.get("selected_todo"), utf8_guard
    assert journal_reads == []
    listed_utf8 = _probe_cli_subprocess(registry, runtime, "todo", "list", "--goal-id", "loopx-turn-fixture")
    row_utf8 = next(t for t in listed_utf8["todos"] if t["todo_id"] == staged_id)
    assert row_utf8["status"] == "deferred"
    spent_after_bad = sum(
        1 for line in ledger_path.read_text(encoding="utf-8").splitlines() if '"quota_slot_spent"' in line
    )
    assert spent_after_bad == spent_before_bad

    # Corrupt locator -> automatic recovery leaves Todo deferred without scanning 512 snapshots.
    locator_path.write_text("{corrupt-json", encoding="utf-8")
    journal_reads.clear()
    rc_bad_guard, bad_guard = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "quota", "should-run", "--codex-app", "--context-delivery", "off",
        "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--turn-instance-id", f"bad-locator-guard-{provider}",
    ])
    assert rc_bad_guard == 0, bad_guard
    assert not bad_guard.get("selected_todo"), bad_guard
    assert journal_reads == []

    # Missing locator -> also leaves Todo deferred without scanning 512 snapshots.
    locator_path.unlink()
    rc_missing_guard, missing_guard = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "quota", "should-run", "--codex-app", "--context-delivery", "off",
        "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--turn-instance-id", f"missing-locator-guard-{provider}",
    ])
    assert rc_missing_guard == 0, missing_guard
    assert not missing_guard.get("selected_todo"), missing_guard
    assert journal_reads == []

    # Restore valid locator -> `quota should-run` via linked global registry reads <= 2 exact origin reads,
    # publishes staged_id, and removes locator_path.
    locator_path.write_bytes(saved_locator_bytes)
    journal_reads.clear()
    rc_good_guard, good_guard = _cli_json([
        "--registry", str(shared_registry), "--format", "json",
        "quota", "should-run", "--codex-app", "--context-delivery", "off",
        "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--turn-instance-id", f"good-locator-guard-{provider}",
    ])
    assert rc_good_guard == 0, good_guard
    assert (good_guard.get("selected_todo") or {}).get("todo_id") == staged_id, good_guard
    assert 1 <= len(journal_reads) <= 2, len(journal_reads)
    assert set(journal_reads) == {origin_journal_path.resolve()}, set(journal_reads)
    assert not locator_path.exists()
    assert not (shared_runtime / "goals" / "loopx-turn-fixture").exists()
    listed_after = _probe_cli_subprocess(registry, runtime, "todo", "list", "--goal-id", "loopx-turn-fixture")
    row_after = next(t for t in listed_after["todos"] if t["todo_id"] == staged_id)
    assert row_after["status"] == "open"
    assert not row_after.get("resume_when")

    # Also verify explicit `--resume-turn-key` recovery when locator contains invalid UTF-8 bytes.
    project2, runtime2, registry2 = _write_live_fixture(tmp_path / "explicit", provider=provider)
    host_project2 = project2 / "isolated-host-workspace"
    host_project2.mkdir()
    _complete_initial_todo(monkeypatch, runtime2, registry2, host_project2)
    calls2 = {"host": 0}
    staged_id2, replan_turn_key2 = _trigger_before_publish_exit(
        monkeypatch=monkeypatch, registry=registry2, runtime=runtime2, host_project=host_project2,
        turn_instance_id=f"replan-explicit-recover-{provider}", calls=calls2,
    )
    ledger2 = runtime2 / "goals" / "loopx-turn-fixture" / "rollout-event-log.jsonl"
    spent_before_explicit = sum(
        1 for line in ledger2.read_text(encoding="utf-8").splitlines() if '"quota_slot_spent"' in line
    )
    locator_path2 = runtime2 / "goals" / "loopx-turn-fixture" / "replan-successors" / f"{staged_id2}.json"
    locator_path2.write_bytes(b"\xff\xfe\x80invalid")
    rc_explicit, out_explicit = _cli_json([
        "--registry", str(registry2), "--runtime-root", str(runtime2), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project2),
        "--resume-turn-key", replan_turn_key2, "--no-global-sync", "--execute",
    ])
    assert rc_explicit == 0 and out_explicit["status"] == "committed", out_explicit
    assert out_explicit.get("replayed") is True, out_explicit
    assert calls2["host"] == 1
    assert not locator_path2.exists()
    spent_after_explicit = sum(
        1 for line in ledger2.read_text(encoding="utf-8").splitlines() if '"quota_slot_spent"' in line
    )
    assert spent_after_explicit == spent_before_explicit
    _assert_successor_published(registry2, runtime2, staged_id2)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_builtin_dsh_todoless_autonomous_replan_session_selection_and_restrictions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    from types import SimpleNamespace
    from loopx.cli_commands import turn_dsh_host
    from loopx.cli_commands.turn_decision import current_turn_host_launch_decision
    from loopx.control_plane.goals.first_party_host_admission import FirstPartyHostRuntimeRejected
    from loopx.control_plane.quota.settlement import SettlementIdentity
    from loopx.hosts.dsh import turn_host_adapter

    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    host_project = project / "isolated-host-workspace"
    host_project.mkdir()

    # 1. Ordinary DSH work (with an open Todo) retains Todo session scope.
    rc_ordinary, plan_ordinary = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "plan", "--host", "dsh", "--execution-mode", "isolated-headless",
        "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--turn-instance-id", f"dsh-ord-{provider}", "--include-transaction-detail",
    ])
    assert rc_ordinary == 0, plan_ordinary
    assert plan_ordinary["route"]["kind"] == "ready_for_host"
    assert plan_ordinary["session"]["context_policy"].get("binding_scope", "todo") == "todo"

    # Complete initial Todo -> enter Todo-less autonomous_replan_required.
    _complete_initial_todo(monkeypatch, runtime, registry, host_project)

    # 2. Built-in DSH admits Goal/Agent session ONLY for Todo-less autonomous_replan_required.
    rc_replan, plan_replan = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "plan", "--host", "dsh", "--execution-mode", "isolated-headless",
        "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--turn-instance-id", f"dsh-replan-{provider}", "--include-transaction-detail",
    ])
    assert rc_replan == 0, plan_replan
    assert plan_replan["route"]["kind"] == "replan_required", plan_replan
    assert plan_replan["route"]["would_invoke_host"] is True, plan_replan
    assert plan_replan["session"]["context_policy"].get("binding_scope") == "agent", plan_replan

    # 3. Explicit --session-scope todo keeps Todo-less replan blocked.
    rc_todo_scope, plan_todo_scope = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "plan", "--host", "dsh", "--execution-mode", "isolated-headless",
        "--session-scope", "todo",
        "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--turn-instance-id", f"dsh-todo-scope-{provider}", "--include-transaction-detail",
    ])
    assert rc_todo_scope == 0, plan_todo_scope
    assert plan_todo_scope["route"]["kind"] == "blocked", plan_todo_scope
    assert plan_todo_scope["route"]["would_invoke_host"] is False, plan_todo_scope

    # 4. Custom runner and operational module keep Todo session restrictions (blocked).
    dummy_runner = tmp_path / "custom_dsh_runner.py"
    dummy_runner.write_text("def run_dsh_turn(**_kw): return {}\n", encoding="utf-8")
    rc_runner, plan_runner = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "dsh", "--execution-mode", "isolated-headless",
        "--dsh-runner", str(dummy_runner),
        "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--project", str(host_project),
        "--turn-instance-id", f"dsh-runner-{provider}",
    ])
    assert rc_runner == 1 and plan_runner["ok"] is False, plan_runner
    assert "not host executable" in plan_runner["error"], plan_runner
    assert plan_runner["effects"]["host_invoked"] is False

    dummy_op = tmp_path / "dsh_op.mjs"
    dummy_op.write_text("export {};\n", encoding="utf-8")
    rc_op, plan_op = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "dsh", "--execution-mode", "isolated-headless",
        "--dsh-operation-module", str(dummy_op),
        "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--project", str(host_project),
        "--turn-instance-id", f"dsh-op-{provider}",
    ])
    assert rc_op == 1 and plan_op["ok"] is False, plan_op
    assert "incomplete turn lineage" in plan_op["error"], plan_op
    assert plan_op["effects"]["host_invoked"] is False

    # 5. Launch recheck shares the exact same session scope selection.
    from loopx.cli_commands.lark_inbox import build_lark_operator_inbox_urgency_projector

    sid = SettlementIdentity(
        goal_id="loopx-turn-fixture",
        agent_id="codex-fixture",
        todo_id="",
        turn_instance_id=f"dsh-replan-{provider}",
        replan_obligation_id=str(plan_replan["work_contract"]["replan_action_packet"]["obligation_id"]),
    )
    launch_args = SimpleNamespace(
        host="dsh", execution_mode="isolated-headless", scheduler_owner=None,
        session_scope="agent", iteration_context="resume", codex_operation_tools=False,
        dsh_operation_module=None, dsh_runner=None, available_capabilities=[],
        project=str(host_project), goal_id="loopx-turn-fixture",
        agent_id="codex-fixture", limit=20,
    )
    inbox_projector = build_lark_operator_inbox_urgency_projector(runtime_root_arg=str(runtime))
    launch = current_turn_host_launch_decision(
        launch_args, registry_path=registry, runtime_root=runtime, identity=sid,
        planned_effective_action="autonomous_replan_required",
        planned_selected_work_basis=None,
        scheduler_execution_context=plan_replan["scheduler_execution_context"],
        operator_inbox_urgency_projector=inbox_projector,
    )
    assert launch["current"].get("should_run") is True

    launch_args_todo = SimpleNamespace(**{**vars(launch_args), "session_scope": "todo"})
    with pytest.raises(FirstPartyHostRuntimeRejected, match="goal_launch_not_allowed"):
        current_turn_host_launch_decision(
            launch_args_todo, registry_path=registry, runtime_root=runtime, identity=sid,
            planned_effective_action="autonomous_replan_required",
            planned_selected_work_basis=None,
            scheduler_execution_context=plan_replan["scheduler_execution_context"],
            operator_inbox_urgency_projector=inbox_projector,
        )

    # 6. Built-in DSH end-to-end execution: missing successor rejected (0 spend), then valid successor
    #    with before-publish exit -> explicit `--resume-turn-key` recovery publishes with 0 extra host calls.
    calls = {"dsh": 0}
    mode = {"missing": True}

    def fake_dsh_turn(**kwargs: Any) -> dict[str, Any]:
        calls["dsh"] += 1
        payload: dict[str, Any] = {
            "result_kind": "replan_required",
            "classification": "dsh_replan",
            "recommended_action": "Execute successor.",
            "next_action": "Execute successor.",
            "delivery_batch_scale": "single_surface",
            "delivery_outcome": "outcome_progress",
            "path_delta_mode": "unchanged",
            "vision_unchanged_reason": "Same path.",
            "summary": "DSH replan.",
            "work_evidence": ["artifact:dsh-plan"],
            "validation_evidence": ["check:dsh-plan"],
        }
        if not mode["missing"]:
            payload["replan_successor_json"] = json.dumps({
                "schema_version": "turn_replan_successor_v0",
                "mode": "create_successor",
                "text": "Follow-up step",
                "priority": "P1",
                "action_kind": "implement",
                "target_key": "followup-step",
            })
        return {
            "session_id": kwargs["session_id"],
            "finish_reason": "stop",
            "final_response": json.dumps(payload),
            "events": [],
        }

    from loopx.cli_commands import turn as turn_command
    from loopx.control_plane.turn_driver import host_binding

    monkeypatch.setattr(host_binding, "dsh_runtime_importable", lambda _probe=None: True)
    monkeypatch.setattr(turn_command, "operator_provider_environ", lambda **_kw: {"DEEPSEEK_API_KEY": "sk-fixture"})
    monkeypatch.setattr(turn_host_adapter, "run_dsh_turn", fake_dsh_turn)
    rc_reject, out_reject = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "dsh", "--execution-mode", "isolated-headless",
        "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--turn-instance-id", f"dsh-exec-reject-{provider}",
        "--no-global-sync", "--execute",
    ])
    assert rc_reject == 1 and out_reject["status"] == "failed", out_reject
    assert out_reject.get("validation_stage") == "host_result_contract", out_reject
    assert calls["dsh"] == 1

    mode["missing"] = False
    real_publish = turn_run_once_command.publish_settled_replan_successor
    monkeypatch.setattr(
        turn_run_once_command,
        "publish_settled_replan_successor",
        lambda **_kw: (_ for _ in ()).throw(SystemExit(73)),
    )
    with pytest.raises(SystemExit) as exc_info:
        _cli_json([
            "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
            "turn", "run-once", "--host", "dsh", "--execution-mode", "isolated-headless",
            "--goal-id", "loopx-turn-fixture",
            "--agent-id", "codex-fixture", "--project", str(host_project),
            "--turn-instance-id", f"dsh-exec-ok-{provider}",
            "--no-global-sync", "--execute",
        ])
    assert exc_info.value.code == 73
    assert calls["dsh"] == 2
    monkeypatch.setattr(turn_run_once_command, "publish_settled_replan_successor", real_publish)

    journal = _find_turn_journal_by_instance(runtime, f"dsh-exec-ok-{provider}")
    assert journal["status"] == "committed"
    listed_pre = _probe_cli_subprocess(registry, runtime, "todo", "list", "--goal-id", "loopx-turn-fixture")
    assert [t for t in listed_pre["todos"] if t.get("status") == "open"] == [], listed_pre
    deferred_pre = [
        t for t in listed_pre["todos"]
        if t.get("status") == "deferred" and t.get("title") == "Follow-up step"
    ]
    assert len(deferred_pre) == 1, listed_pre
    staged_id = str(deferred_pre[0]["todo_id"])
    locator_path = runtime / "goals" / "loopx-turn-fixture" / "replan-successors" / f"{staged_id}.json"
    assert locator_path.is_file()

    rc_recover, out_recover = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "dsh", "--execution-mode", "isolated-headless",
        "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--resume-turn-key", journal["turn_key"], "--no-global-sync", "--execute",
    ])
    assert rc_recover == 0 and out_recover["status"] == "committed", out_recover
    assert out_recover.get("replayed") is True, out_recover
    assert calls["dsh"] == 2
    assert not locator_path.exists()
    _assert_successor_published(registry, runtime, staged_id)

    # 7. _prepare_dsh_session handles agent-scoped Todo-less session persistence & resume.
    monkeypatch.setattr(turn_dsh_host, "dsh_session_profile_digest", lambda _settings: "a" * 64)
    dsh_identity = {"goal_id": "loopx-turn-fixture", "agent_id": "codex-fixture", "todo_id": ""}
    dsh_profile = {
        "provider": "deepseek-official", "model": "fixture-model", "reasoning_effort": "high",
        "max_tokens": 16384, "workspace": project, "session_root": tmp_path / "dsh-home", "env": {},
        "session_id": "dsh-agent-session",
    }
    assert turn_dsh_host._prepare_dsh_session(
        runtime, None, {"work_contract": {}, "session": {"action": "start_new", "context_policy": {"mode": "resume", "binding_scope": "todo"}}},
        dsh_identity, dsh_profile,
    ) is None
    agent_req = {"work_contract": {}, "session": {"action": "start_new", "context_policy": {"mode": "resume", "binding_scope": "agent"}}}
    created = turn_dsh_host._prepare_dsh_session(runtime, None, agent_req, dsh_identity, dsh_profile)
    assert created is not None and created.store_created is not None
    created.store_created()
    agent_req["session"]["action"] = "resume"
    restored = turn_dsh_host._prepare_dsh_session(runtime, None, agent_req, dsh_identity, dsh_profile)
    assert restored is not None and restored.resume_existing is True
