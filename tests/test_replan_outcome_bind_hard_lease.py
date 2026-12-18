"""Regression tests for Todo-less replan outcome binding and hard-lease staging."""

from __future__ import annotations

import contextlib
import io
import json
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, cast

import pytest

from loopx.cli import main as cli_main
from loopx.cli_commands import turn_run_once as turn_run_once_command
from loopx.control_plane.goals.acceptance import (
    inspect_goal_acceptance,
    public_goal_acceptance,
    refine_goal_outcome,
)
from loopx.control_plane.turn_driver.codex_cli import (
    normalize_codex_result,
    prepare_codex_cli_input,
)
from loopx.control_plane.turn_driver.journal_store import turn_journal_path
from loopx.control_plane.turn_driver.recovery import host_result_contract_retry_remediation
from loopx.control_plane.turn_driver.replan_successor_publication import (
    reconcile_settled_replan_successors,
)
from loopx.control_plane.work_items.semantic_replan_writeback import ReplanWritebackRejected
from test_loopx_turn_driver import _write_live_fixture


_INITIAL_TURN_ID = "seed-outcome-fixture"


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


def _setup_hard_lease_outcome_fixture(
    tmp_path: Path,
    *,
    provider: str,
    periodic_after_turns: int | None = None,
    handoff_mode: str = "hard_lease",
) -> tuple[Path, Path, Path, Path]:
    project, runtime, registry = _write_live_fixture(
        tmp_path, provider=provider, handoff_mode=handoff_mode
    )
    if periodic_after_turns is not None:
        reg_doc = json.loads(registry.read_text(encoding="utf-8"))
        reg_doc["goals"][0]["domain"] = "project-goal-control-plane"
        registry.write_text(json.dumps(reg_doc, indent=2) + "\n", encoding="utf-8")
        rc_cfg, cfg_out = _cli_json([
            "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
            "configure-goal", "--goal-id", "loopx-turn-fixture",
            "--execution-replan-after-turns", str(periodic_after_turns),
            "--execute",
        ])
        assert rc_cfg == 0 and cfg_out.get("ok") is True, cfg_out
    host_project = project / "isolated-host-workspace"
    host_project.mkdir()

    acceptance = public_goal_acceptance(
        inspect_goal_acceptance(
            registry_path=registry,
            goal_id="loopx-turn-fixture",
            runtime_root=str(runtime),
        )
    )
    refine_goal_outcome(
        registry_path=registry,
        goal_id="loopx-turn-fixture",
        refinement={
            "outcome_id": "outcome_primary",
            "owner_agent_id": "codex-fixture",
            "objective": "Deliver validated fixture improvements.",
            "requirements": [{"id": "req_1", "description": "Complete primary deliverable"}],
            "todo_ids": ["todo_fixture0001"],
            "source": {"ref": "fixture:plan", "summary": "Fixture plan"},
        },
        expected_provider_revision=str(acceptance["provider_revision"]),
        operation_id="fixture-outcome-init",
        runtime_root=str(runtime),
        execute=True,
    )
    rc_claim, claim_out = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "claim", "--goal-id", "loopx-turn-fixture", "--todo-id", "todo_fixture0001",
        "--agent-id", "codex-fixture", "--claimed-by", "codex-fixture",
        *(["--task-lease-idempotency-key", _INITIAL_TURN_ID] if handoff_mode == "hard_lease" else []),
    ])
    assert rc_claim == 0 and claim_out.get("ok") is True, claim_out
    return project, runtime, registry, host_project


def _run_initial_turn(
    monkeypatch: pytest.MonkeyPatch,
    *,
    runtime: Path,
    registry: Path,
    host_project: Path,
    result_kind: str,
) -> dict[str, Any]:
    def responder(request: Mapping[str, Any], _prompt: str, _schema: dict[str, Any]) -> dict[str, Any]:
        (host_project / "step1.txt").write_text("ok", encoding="utf-8")
        initial_vision = {
            "schema_version": "goal_vision_replan_contract_v0",
            "state": "active",
            "vision_patch": {
                "vision_summary": "Initial fixture summary.",
                "role_scope": "Initial role scope.",
                "acceptance_summary": "Initial acceptance.",
                "advancement_policy": "repeat_until_closed",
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
        return {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": request["turn_key"],
            "result_kind": result_kind,
            "completed_phases": ["host_execute", "typed_result"],
            "classification": "fixture_step1",
            "recommended_action": "Continue work.",
            "next_action": "Continue work.",
            "delivery_batch_scale": "implementation",
            "delivery_outcome": "outcome_progress",
            "path_delta_mode": "unchanged",
            "vision_unchanged_reason": "",
            "agent_vision_json": json.dumps(initial_vision),
            "progress_observation_json": "",
            "replan_successor_json": "",
            "summary": "Recorded step 1.",
            "work_evidence": ["artifact:step1.txt"],
            "validation_evidence": ["check:step1.txt"],
        }

    _patch_codex_cli_host(monkeypatch, responder)
    val_script = "import json, pathlib, sys; json.load(sys.stdin); raise SystemExit(0 if pathlib.Path('step1.txt').exists() else 1)"
    rc, out = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--execution-mode", "isolated-headless",
        "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--turn-instance-id", _INITIAL_TURN_ID,
        "--validation-command-json", json.dumps([sys.executable, "-c", val_script]),
        "--execute",
    ])
    assert rc == 0 and out["status"] == "committed", out
    return out


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_periodic_review_stride_decision_with_outcome_id_commits_under_hard_lease(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    """Staging a successor with outcome_id must not mutate replan_context before refresh_state_run."""
    _project, runtime, registry, host_project = _setup_hard_lease_outcome_fixture(
        tmp_path, provider=provider, periodic_after_turns=1,
    )
    _run_initial_turn(
        monkeypatch, runtime=runtime, registry=registry,
        host_project=host_project, result_kind="validated_progress",
    )

    rc_plan, plan_preview = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "plan", "--host", "codex-cli", "--execution-mode", "isolated-headless",
        "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--include-transaction-detail",
    ])
    assert rc_plan == 0, plan_preview
    assert plan_preview["route"]["effective_action"] == "autonomous_replan_required"
    obligation = plan_preview["work_contract"]["autonomous_replan_obligation"]
    obligation_id = str(obligation["obligation_id"])
    context_id = str(obligation["replan_context"]["context_id"])

    def replan_responder(req: Mapping[str, Any], _p: str, _s: dict[str, Any]) -> dict[str, Any]:
        vision = {
            "schema_version": "goal_vision_replan_contract_v0",
            "goal_id": "loopx-turn-fixture",
            "agent_id": "codex-fixture",
            "state": "active",
            "vision_patch": {
                "vision_summary": "Initial fixture summary.",
                "role_scope": "Initial role scope.",
                "acceptance_summary": "Initial acceptance.",
                "advancement_policy": "repeat_until_closed",
                "replan_trigger_summary": "Advance next slice.",
                "last_patch_summary": "Step 1 verified.",
            },
            "path_delta": {
                "schema_version": "goal_path_delta_v0",
                "outcome": "continue",
                "prior_assumption": "Baseline path transfers.",
                "observed_reality": "Step 1 confirmed expected cost profile.",
                "retained": ["Existing evaluation Todo."],
                "evidence_refs": ["evidence:probe-1"],
            },
            "stride_decision": {
                "schema_version": "stride_decision_v2",
                "strategy_version": "evidence_conditioned_v1",
                "reference_context_id": context_id,
                "reference_obligation_id": obligation_id,
                "basis": "supported_progress",
                "action": "grow",
                "axes": {
                    "work_slice": {"plan": "Implement specialized path.", "reason": "Direct hotspot."},
                    "route_distance": {"plan": "Retain current architecture.", "reason": "Verified baseline."},
                    "validation_scope": {"plan": "Run full exactness checks.", "reason": "Guard regressions."},
                },
                "next_probe": {
                    "scope": "Specialized loop path.",
                    "prediction": "Reduces runtime.",
                    "adoption_criterion": "Exact output and faster timing.",
                    "cost_bound": "Bounded single turn.",
                    "minimum_evidence": "Exact diff and paired timing.",
                },
            },
        }
        obs = {
            "schema_version": "typed_progress_observation_v0",
            "result_class": "advanced",
            "surface_id": "hot-loop",
            "hypothesis_id": "loop-specialization",
            "probe_kind": "cost-probe",
            "evidence_ids": ["evidence:probe-1"],
        }
        succ = {
            "schema_version": "turn_replan_successor_v0",
            "mode": "create_successor",
            "text": "Implement specialized hot-loop optimization with exact output checks.",
            "priority": "P1",
            "action_kind": "implement",
            "target_key": "hot-loop-opt",
            "outcome_id": "outcome_primary",
        }
        return {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": req["turn_key"],
            "result_kind": "replan_required",
            "completed_phases": ["host_execute", "typed_result"],
            "classification": "periodic_review_with_successor",
            "recommended_action": "Execute specialized hot-loop optimization.",
            "next_action": "Execute specialized hot-loop optimization.",
            "delivery_batch_scale": "implementation",
            "delivery_outcome": "outcome_progress",
            "path_delta_mode": "unchanged",
            "vision_unchanged_reason": "",
            "agent_vision_json": json.dumps(vision),
            "progress_observation_json": json.dumps(obs),
            "replan_successor_json": json.dumps(succ),
            "summary": "Periodic review selected hot-loop successor.",
            "work_evidence": ["artifact:probe-1"],
            "validation_evidence": ["check:probe-1"],
        }

    _patch_codex_cli_host(monkeypatch, replan_responder)
    ok_val = "import json, sys; json.load(sys.stdin); raise SystemExit(0)"
    rc_replan, out_replan = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--execution-mode", "isolated-headless",
        "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--turn-instance-id", f"periodic-replan-{provider}",
        "--validation-command-json", json.dumps([sys.executable, "-c", ok_val]),
        "--validation-command-scope", "selected_todo",
        "--execute",
    ])
    assert rc_replan == 0 and out_replan["status"] == "committed", out_replan

    _, listed = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "list", "--goal-id", "loopx-turn-fixture",
    ])
    created = [t for t in listed["todos"] if t.get("target_key") == "hot-loop-opt"]
    assert len(created) == 1 and created[0]["status"] == "open", listed
    succ_id = str(created[0]["todo_id"])
    assert not (runtime / "goals" / "loopx-turn-fixture" / "replan-successors" / f"{succ_id}.json").exists()

    after_acc = cast(
        dict[str, Any],
        public_goal_acceptance(
            inspect_goal_acceptance(
                registry_path=registry, goal_id="loopx-turn-fixture", runtime_root=str(runtime),
            )
        ),
    )
    todo_ids = after_acc["goal_acceptance_contract"]["outcome_requirements"]["outcomes"][0]["todo_ids"]
    assert "todo_fixture0001" in todo_ids and succ_id in todo_ids


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_writeback_abort_and_before_publish_crash_under_hard_lease(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    """hard_lease writeback abort must not raise handoff_mode_requires_lease or dirty outcomes."""
    _project, runtime, registry, host_project = _setup_hard_lease_outcome_fixture(
        tmp_path, provider=provider,
    )
    _run_initial_turn(
        monkeypatch, runtime=runtime, registry=registry,
        host_project=host_project, result_kind="validated_completion",
    )

    real_refresh = getattr(turn_run_once_command, "refresh_state_run")

    def reject_on_commit(**kwargs: Any) -> dict[str, Any]:
        if not kwargs.get("dry_run"):
            raise ReplanWritebackRejected(
                "concurrent obligation rejection",
                obligation={"obligation_id": "replan-abcdef0123456789"},
                semantic_delta={"reason_code": "concurrent_replan_rejected"},
            )
        return cast(dict[str, Any], real_refresh(**kwargs))

    monkeypatch.setattr(turn_run_once_command, "refresh_state_run", reject_on_commit)
    _patch_codex_cli_host(
        monkeypatch,
        lambda req, _p, _s: {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": req["turn_key"],
            "result_kind": "replan_required",
            "completed_phases": ["host_execute", "typed_result"],
            "classification": "replan_successor",
            "recommended_action": "Execute follow-up.",
            "next_action": "Execute follow-up.",
            "delivery_batch_scale": "implementation",
            "delivery_outcome": "outcome_progress",
            "path_delta_mode": "unchanged",
            "vision_unchanged_reason": "Same path.",
            "agent_vision_json": "",
            "progress_observation_json": "",
            "replan_successor_json": json.dumps({
                "schema_version": "turn_replan_successor_v0",
                "mode": "create_successor",
                "text": "Follow-up under hard lease",
                "priority": "P1",
                "action_kind": "implement",
                "target_key": "hard-lease-followup",
            }),
            "summary": "Stage successor.",
            "work_evidence": ["artifact:plan"],
            "validation_evidence": ["check:plan"],
        },
    )
    rc_fail, out_fail = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--turn-instance-id", f"hard-lease-abort-{provider}",
        "--no-global-sync", "--execute",
    ])
    assert rc_fail == 1, out_fail
    assert out_fail.get("status") == "failed", out_fail
    assert out_fail.get("result_kind") == "writeback_failed", out_fail
    assert out_fail.get("error_code") != "handoff_mode_requires_lease", out_fail

    mid_acc = cast(
        dict[str, Any],
        public_goal_acceptance(
            inspect_goal_acceptance(
                registry_path=registry, goal_id="loopx-turn-fixture", runtime_root=str(runtime),
            )
        ),
    )
    assert mid_acc["goal_acceptance_contract"]["outcome_requirements"]["outcomes"][0]["todo_ids"] == [
        "todo_fixture0001"
    ]

    # Resume commits, crash before publish still projects normal_run in read-only plan, then reconciles.
    monkeypatch.setattr(turn_run_once_command, "refresh_state_run", real_refresh)
    real_publish = getattr(turn_run_once_command, "publish_settled_replan_successor")
    monkeypatch.setattr(
        turn_run_once_command,
        "publish_settled_replan_successor",
        lambda **_kw: (_ for _ in ()).throw(SystemExit(73)),
    )
    with pytest.raises(SystemExit) as exc_info:
        _cli_json([
            "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
            "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
            "--agent-id", "codex-fixture", "--project", str(host_project),
            "--resume-turn-key", out_fail["resume_turn_key"], "--retry-failed-turn",
            "--no-global-sync", "--execute",
        ])
    assert exc_info.value.code == 73
    monkeypatch.setattr(turn_run_once_command, "publish_settled_replan_successor", real_publish)

    journal = json.loads(
        turn_journal_path(runtime, goal_id="loopx-turn-fixture", turn_key=out_fail["resume_turn_key"]).read_text(encoding="utf-8")
    )
    assert journal["status"] == "committed"

    rc_plan, plan_ro = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "plan", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--turn-instance-id", f"ro-plan-{provider}", "--include-transaction-detail",
    ])
    assert rc_plan == 0, plan_ro
    assert plan_ro["route"]["effective_action"] == "normal_run", plan_ro
    staged_id = str(plan_ro["route"]["selected_todo"]["todo_id"])

    reconciled = reconcile_settled_replan_successors(
        registry_path=registry, runtime_root=runtime, runtime_root_arg=str(runtime),
        goal_id="loopx-turn-fixture", agent_id="codex-fixture",
    )
    assert reconciled == [staged_id]

    final_acc = cast(
        dict[str, Any],
        public_goal_acceptance(
            inspect_goal_acceptance(
                registry_path=registry, goal_id="loopx-turn-fixture", runtime_root=str(runtime),
            )
        ),
    )
    reqs = final_acc["goal_acceptance_contract"]["outcome_requirements"]
    assert staged_id in reqs["outcomes"][0]["todo_ids"]
    assert reqs["acceptance_gaps"] == []


def test_remediation_clarifies_vision_unchanged_reason_exclusivity() -> None:
    from test_loopx_turn_replan_successor import _replan_plan

    msg = host_result_contract_retry_remediation({
        "plan": _replan_plan(),
        "status": "failed",
        "validation_stage": "host_result_contract",
        "reason": "unchanged path_delta_mode requires vision_unchanged_reason",
    })
    assert msg is not None
    assert "leave vision_unchanged_reason=''" in msg
    assert "previous_review" in msg


def _fill_legacy_outcome_declaration_near_capacity(
    *, registry: Path, runtime: Path, goal_id: str,
) -> str:
    """Populate legacy outcome_requirements up to <=131072 bytes so adding 1 todo_id overflows."""
    from loopx.control_plane.goals.acceptance import GoalAcceptanceRejected

    acc = cast(
        dict[str, Any],
        public_goal_acceptance(
            inspect_goal_acceptance(registry_path=registry, goal_id=goal_id, runtime_root=str(runtime))
        ),
    )
    rev = str(acc["provider_revision"])
    # Add 6 filler outcomes (~19.5 KiB each -> ~118 KiB), then binary-search final outcome size
    # so the retained legacy declaration sits within [131050, 131072] UTF-8 bytes.
    for idx in range(6):
        res = refine_goal_outcome(
            registry_path=registry,
            goal_id=goal_id,
            refinement={
                "outcome_id": f"outcome_filler_{idx}",
                "owner_agent_id": "codex-fixture",
                "objective": "Filler objective " + ("x" * 980),
                "requirements": [
                    {"id": f"r_{idx}_{j}", "description": "d" * 500}
                    for j in range(32)
                ],
                "source": {"ref": f"fixture:filler:{idx}", "summary": "s" * 480},
            },
            expected_provider_revision=rev,
            operation_id=f"fill-outcome-{idx}",
            runtime_root=str(runtime),
            execute=True,
        )
        rev = str(res["provider_revision"])

    # Probe exact byte gap using dry-run overflow diagnostic, then fill to 131065 bytes.
    probe_reqs = [{"id": f"rp_{j}", "description": "p" * 500} for j in range(32)]
    try:
        refine_goal_outcome(
            registry_path=registry,
            goal_id=goal_id,
            refinement={
                "outcome_id": "outcome_cap_tail",
                "owner_agent_id": "codex-fixture",
                "objective": "Tail " + ("t" * 990),
                "requirements": probe_reqs,
                "source": {"ref": "fixture:tail", "summary": "y" * 480},
            },
            expected_provider_revision=rev,
            operation_id="probe-overflow",
            runtime_root=str(runtime),
            execute=False,
        )
        raise AssertionError("Expected probe refinement to exceed 131072 legacy declaration limit")
    except GoalAcceptanceRejected as exc:
        detail = str(exc.payload.get("error_detail") or "")
        # "outcome declaration capacity exceeded: candidate N UTF-8 bytes, retained M, limit 131072..."
        cand_bytes = int(detail.split("candidate ")[1].split(" UTF-8 bytes")[0])
    excess = cand_bytes - 131065
    assert excess > 0, cand_bytes
    trimmed_reqs: list[dict[str, str]] = []
    rem = excess
    for j in range(32):
        desc_len = 500
        if rem > 0:
            cut = min(rem, 490)
            desc_len -= cut
            rem -= cut
        trimmed_reqs.append({"id": f"rp_{j}", "description": "p" * desc_len})
    res_tail = refine_goal_outcome(
        registry_path=registry,
        goal_id=goal_id,
        refinement={
            "outcome_id": "outcome_cap_tail",
            "owner_agent_id": "codex-fixture",
            "objective": "Tail " + ("t" * 990),
            "requirements": trimmed_reqs,
            "source": {"ref": "fixture:tail", "summary": "y" * 480},
        },
        expected_provider_revision=rev,
        operation_id="commit-near-cap-tail",
        runtime_root=str(runtime),
        execute=True,
    )
    return str(res_tail["provider_revision"])


def _run_capacity_rejected_periodic_replan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, provider: str, turn_prefix: str,
) -> tuple[Path, Path, str, Path]:
    _project, runtime, registry, host_project = _setup_hard_lease_outcome_fixture(
        tmp_path, provider=provider, periodic_after_turns=1,
    )
    _run_initial_turn(
        monkeypatch, runtime=runtime, registry=registry,
        host_project=host_project, result_kind="validated_progress",
    )
    _fill_legacy_outcome_declaration_near_capacity(
        registry=registry, runtime=runtime, goal_id="loopx-turn-fixture",
    )

    rc_plan, plan_preview = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "plan", "--host", "codex-cli", "--execution-mode", "isolated-headless",
        "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--include-transaction-detail",
    ])
    assert rc_plan == 0, plan_preview
    obligation = plan_preview["work_contract"]["autonomous_replan_obligation"]
    obligation_id = str(obligation["obligation_id"])
    context_id = str(obligation["replan_context"]["context_id"])

    def replan_responder(req: Mapping[str, Any], _p: str, _s: dict[str, Any]) -> dict[str, Any]:
        vision = {
            "schema_version": "goal_vision_replan_contract_v0",
            "goal_id": "loopx-turn-fixture",
            "agent_id": "codex-fixture",
            "state": "active",
            "vision_patch": {
                "vision_summary": "Initial fixture summary.",
                "role_scope": "Initial role scope.",
                "acceptance_summary": "Initial acceptance.",
                "advancement_policy": "repeat_until_closed",
                "replan_trigger_summary": "Advance next slice.",
                "last_patch_summary": "Step 1 verified.",
            },
            "path_delta": {
                "schema_version": "goal_path_delta_v0",
                "outcome": "continue",
                "prior_assumption": "Baseline path transfers.",
                "observed_reality": "Step 1 confirmed expected cost profile.",
                "retained": ["Existing evaluation Todo."],
                "evidence_refs": ["evidence:cap-1"],
            },
            "stride_decision": {
                "schema_version": "stride_decision_v2",
                "strategy_version": "evidence_conditioned_v1",
                "reference_context_id": context_id,
                "reference_obligation_id": obligation_id,
                "basis": "supported_progress",
                "action": "grow",
                "axes": {
                    "work_slice": {"plan": "Implement specialized path.", "reason": "Direct hotspot."},
                    "route_distance": {"plan": "Retain current architecture.", "reason": "Verified baseline."},
                    "validation_scope": {"plan": "Run full exactness checks.", "reason": "Guard regressions."},
                },
                "next_probe": {
                    "scope": "Specialized loop path.",
                    "prediction": "Reduces runtime.",
                    "adoption_criterion": "Exact output and faster timing.",
                    "cost_bound": "Bounded single turn.",
                    "minimum_evidence": "Exact diff and paired timing.",
                },
            },
        }
        obs = {
            "schema_version": "typed_progress_observation_v0",
            "result_class": "advanced",
            "surface_id": "hot-loop",
            "hypothesis_id": "loop-specialization",
            "probe_kind": "cost-probe",
            "evidence_ids": ["evidence:cap-1"],
        }
        succ = {
            "schema_version": "turn_replan_successor_v0",
            "mode": "create_successor",
            "text": "Follow-up optimization after legacy declaration fills to 131065 bytes.",
            "priority": "P1",
            "action_kind": "implement",
            "target_key": "cap-successor-opt",
            "outcome_id": "outcome_primary",
        }
        return {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": req["turn_key"],
            "result_kind": "replan_required",
            "completed_phases": ["host_execute", "typed_result"],
            "classification": "periodic_review_capacity_bound",
            "recommended_action": "Execute follow-up optimization.",
            "next_action": "Execute follow-up optimization.",
            "delivery_batch_scale": "implementation",
            "delivery_outcome": "outcome_progress",
            "path_delta_mode": "unchanged",
            "vision_unchanged_reason": "",
            "agent_vision_json": json.dumps(vision),
            "progress_observation_json": json.dumps(obs),
            "replan_successor_json": json.dumps(succ),
            "summary": "Periodic review selected capacity-bound successor.",
            "work_evidence": ["artifact:cap-1"],
            "validation_evidence": ["check:cap-1"],
        }

    _patch_codex_cli_host(monkeypatch, replan_responder)
    ok_val = "import json, sys; json.load(sys.stdin); raise SystemExit(0)"
    rc_replan, out_replan = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--execution-mode", "isolated-headless",
        "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--turn-instance-id", f"{turn_prefix}-{provider}",
        "--validation-command-json", json.dumps([sys.executable, "-c", ok_val]),
        "--validation-command-scope", "selected_todo",
        "--execute",
    ])
    assert rc_replan == 0 and out_replan["status"] == "committed", out_replan

    pub_rec = out_replan.get("replan_successor_publication")
    assert isinstance(pub_rec, dict), out_replan
    assert pub_rec["ok"] is False
    assert pub_rec["status"] == "outcome_binding_pending"
    assert pub_rec["todo_opened"] is True
    assert pub_rec["outcomes_linked"] is False
    assert pub_rec["locator_retained"] is True
    assert "131072" in str(pub_rec.get("error") or "")

    succ_id = str(pub_rec["todo_id"])
    locator_path = runtime / "goals" / "loopx-turn-fixture" / "replan-successors" / f"{succ_id}.json"
    assert locator_path.is_file()
    return runtime, registry, succ_id, locator_path


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_outcome_declaration_capacity_rejection_retains_locator_and_reconciles_after_records_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    """Capacity rejection during post-settlement outcome binding must surface pending status and retain locator."""
    runtime, registry, succ_id, locator_path = _run_capacity_rejected_periodic_replan(
        tmp_path, monkeypatch, provider=provider, turn_prefix="cap-replan",
    )

    # Before migrating storage_format, ordinary reconciliation retries, sees capacity still full, and keeps locator.
    still_pending = reconcile_settled_replan_successors(
        registry_path=registry, runtime_root=runtime, runtime_root_arg=str(runtime),
        goal_id="loopx-turn-fixture", agent_id="codex-fixture",
    )
    assert still_pending == []
    assert locator_path.is_file()

    # Maintainer migrates outcome storage to lossless paged records without manually listing todo_ids.
    mid_acc = cast(
        dict[str, Any],
        public_goal_acceptance(
            inspect_goal_acceptance(registry_path=registry, goal_id="loopx-turn-fixture", runtime_root=str(runtime))
        ),
    )
    primary_before = next(
        o for o in mid_acc["goal_acceptance_contract"]["outcome_requirements"]["outcomes"]
        if o["id"] == "outcome_primary"
    )
    assert succ_id not in primary_before["todo_ids"]
    refine_goal_outcome(
        registry_path=registry,
        goal_id="loopx-turn-fixture",
        refinement={"outcome_id": "outcome_primary", "storage_format": "records"},
        expected_provider_revision=str(mid_acc["provider_revision"]),
        operation_id="migrate-to-records",
        runtime_root=str(runtime),
        execute=True,
    )

    # Ordinary reconciliation now binds the open successor to outcome_primary and removes the locator.
    reconciled = reconcile_settled_replan_successors(
        registry_path=registry, runtime_root=runtime, runtime_root_arg=str(runtime),
        goal_id="loopx-turn-fixture", agent_id="codex-fixture",
    )
    assert reconciled == [succ_id]
    assert not locator_path.exists()

    after_acc = cast(
        dict[str, Any],
        public_goal_acceptance(
            inspect_goal_acceptance(registry_path=registry, goal_id="loopx-turn-fixture", runtime_root=str(runtime))
        ),
    )
    primary_after = next(
        o for o in after_acc["goal_acceptance_contract"]["outcome_requirements"]["outcomes"]
        if o["id"] == "outcome_primary"
    )
    assert succ_id in primary_after["todo_ids"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_deferred_published_successor_repairs_outcome_binding_preserving_wait_without_duplicate_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    """Deferring a published successor via public CLI before migration must preserve wait and repair binding."""
    runtime, registry, succ_id, locator_path = _run_capacity_rejected_periodic_replan(
        tmp_path, monkeypatch, provider=provider, turn_prefix="cap-deferred-replan",
    )

    # Claim and legitimately defer the open successor via public CLI to a future timestamp.
    rc_claim, claim_out = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "claim", "--goal-id", "loopx-turn-fixture", "--todo-id", succ_id,
        "--agent-id", "codex-fixture", "--claimed-by", "codex-fixture",
        "--task-lease-idempotency-key", f"claim-succ-{provider}",
    ])
    assert rc_claim == 0 and claim_out.get("ok") is True, claim_out
    lease_ver = str(claim_out["lease"]["version"])

    wait_cond = "resume_at:2099-01-01T00:00:00Z"
    rc_def, def_out = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "update", "--goal-id", "loopx-turn-fixture", "--todo-id", succ_id,
        "--role", "agent", "--agent-id", "codex-fixture",
        "--status", "deferred", "--resume-when", wait_cond,
        "--reason", "Waiting on external dependency window.",
        "--task-lease-idempotency-key", f"claim-succ-{provider}",
        "--task-lease-expected-version", lease_ver,
    ])
    assert rc_def == 0 and def_out.get("ok") is True, def_out

    # Migrate outcome storage to records.
    mid_acc = cast(
        dict[str, Any],
        public_goal_acceptance(
            inspect_goal_acceptance(registry_path=registry, goal_id="loopx-turn-fixture", runtime_root=str(runtime))
        ),
    )
    refine_goal_outcome(
        registry_path=registry,
        goal_id="loopx-turn-fixture",
        refinement={"outcome_id": "outcome_primary", "storage_format": "records"},
        expected_provider_revision=str(mid_acc["provider_revision"]),
        operation_id="migrate-to-records-deferred",
        runtime_root=str(runtime),
        execute=True,
    )

    # First ordinary reconciliation repairs outcome binding, deletes locator, and preserves deferred wait state.
    reconciled_first = reconcile_settled_replan_successors(
        registry_path=registry, runtime_root=runtime, runtime_root_arg=str(runtime),
        goal_id="loopx-turn-fixture", agent_id="codex-fixture",
    )
    assert reconciled_first == [succ_id]
    assert not locator_path.exists()

    _, listed_1 = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "list", "--goal-id", "loopx-turn-fixture", "--status", "deferred",
    ])
    todo_1 = next(t for t in listed_1["todos"] if t["todo_id"] == succ_id)
    assert todo_1["status"] == "deferred"
    assert todo_1["resume_when"] == wait_cond
    todo_rev_1 = listed_1["authority_read"]["provider_revision"]

    acc_1 = cast(
        dict[str, Any],
        public_goal_acceptance(
            inspect_goal_acceptance(registry_path=registry, goal_id="loopx-turn-fixture", runtime_root=str(runtime))
        ),
    )
    primary_1 = next(
        o for o in acc_1["goal_acceptance_contract"]["outcome_requirements"]["outcomes"]
        if o["id"] == "outcome_primary"
    )
    assert succ_id in primary_1["todo_ids"]
    acc_rev_1 = str(acc_1["provider_revision"])

    # Repeated reconciliation performs zero extra writes on either Todos or Outcomes.
    reconciled_second = reconcile_settled_replan_successors(
        registry_path=registry, runtime_root=runtime, runtime_root_arg=str(runtime),
        goal_id="loopx-turn-fixture", agent_id="codex-fixture",
    )
    assert reconciled_second == []

    _, listed_2 = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "list", "--goal-id", "loopx-turn-fixture", "--status", "deferred",
    ])
    assert listed_2["authority_read"]["provider_revision"] == todo_rev_1
    acc_2 = cast(
        dict[str, Any],
        public_goal_acceptance(
            inspect_goal_acceptance(registry_path=registry, goal_id="loopx-turn-fixture", runtime_root=str(runtime))
        ),
    )
    assert str(acc_2["provider_revision"]) == acc_rev_1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_blocked_published_successor_repairs_outcome_binding_preserving_blocked_state_without_duplicate_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    """Marking a published successor blocked via public CLI before migration must preserve blocked state and repair binding."""
    runtime, registry, succ_id, locator_path = _run_capacity_rejected_periodic_replan(
        tmp_path, monkeypatch, provider=provider, turn_prefix="cap-blocked-replan",
    )

    rc_claim, claim_out = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "claim", "--goal-id", "loopx-turn-fixture", "--todo-id", succ_id,
        "--agent-id", "codex-fixture", "--claimed-by", "codex-fixture",
        "--task-lease-idempotency-key", f"claim-blocked-succ-{provider}",
    ])
    assert rc_claim == 0 and claim_out.get("ok") is True, claim_out
    lease_ver = str(claim_out["lease"]["version"])

    block_cond = "resume_at:2099-01-01T00:00:00Z"
    rc_blk, blk_out = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "update", "--goal-id", "loopx-turn-fixture", "--todo-id", succ_id,
        "--role", "agent", "--agent-id", "codex-fixture",
        "--status", "blocked", "--resume-when", block_cond,
        "--reason", "Blocked on upstream dependency artifact.",
        "--task-lease-idempotency-key", f"claim-blocked-succ-{provider}",
        "--task-lease-expected-version", lease_ver,
    ])
    assert rc_blk == 0 and blk_out.get("ok") is True, blk_out

    mid_acc = cast(
        dict[str, Any],
        public_goal_acceptance(
            inspect_goal_acceptance(registry_path=registry, goal_id="loopx-turn-fixture", runtime_root=str(runtime))
        ),
    )
    refine_goal_outcome(
        registry_path=registry,
        goal_id="loopx-turn-fixture",
        refinement={"outcome_id": "outcome_primary", "storage_format": "records"},
        expected_provider_revision=str(mid_acc["provider_revision"]),
        operation_id="migrate-to-records-blocked",
        runtime_root=str(runtime),
        execute=True,
    )

    reconciled_first = reconcile_settled_replan_successors(
        registry_path=registry, runtime_root=runtime, runtime_root_arg=str(runtime),
        goal_id="loopx-turn-fixture", agent_id="codex-fixture",
    )
    assert reconciled_first == [succ_id]
    assert not locator_path.exists()

    _, listed_1 = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "list", "--goal-id", "loopx-turn-fixture", "--status", "blocked",
    ])
    todo_1 = next(t for t in listed_1["todos"] if t["todo_id"] == succ_id)
    assert todo_1["status"] == "blocked"
    assert todo_1["resume_when"] == block_cond
    todo_rev_1 = listed_1["authority_read"]["provider_revision"]

    acc_1 = cast(
        dict[str, Any],
        public_goal_acceptance(
            inspect_goal_acceptance(registry_path=registry, goal_id="loopx-turn-fixture", runtime_root=str(runtime))
        ),
    )
    primary_1 = next(
        o for o in acc_1["goal_acceptance_contract"]["outcome_requirements"]["outcomes"]
        if o["id"] == "outcome_primary"
    )
    assert succ_id in primary_1["todo_ids"]
    acc_rev_1 = str(acc_1["provider_revision"])

    reconciled_second = reconcile_settled_replan_successors(
        registry_path=registry, runtime_root=runtime, runtime_root_arg=str(runtime),
        goal_id="loopx-turn-fixture", agent_id="codex-fixture",
    )
    assert reconciled_second == []

    _, listed_2 = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "list", "--goal-id", "loopx-turn-fixture", "--status", "blocked",
    ])
    assert listed_2["authority_read"]["provider_revision"] == todo_rev_1
    acc_2 = cast(
        dict[str, Any],
        public_goal_acceptance(
            inspect_goal_acceptance(registry_path=registry, goal_id="loopx-turn-fixture", runtime_root=str(runtime))
        ),
    )
    assert str(acc_2["provider_revision"]) == acc_rev_1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_archived_published_successor_repairs_outcome_binding_preserving_archive_without_duplicate_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    """Completing and archiving a published successor before records migration must repair outcome binding without reopening or mutating the archived Todo."""
    runtime, registry, succ_id, locator_path = _run_capacity_rejected_periodic_replan(
        tmp_path, monkeypatch, provider=provider, turn_prefix="cap-archived-replan",
    )

    rc_claim, claim_out = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "claim", "--goal-id", "loopx-turn-fixture", "--todo-id", succ_id,
        "--agent-id", "codex-fixture", "--claimed-by", "codex-fixture",
        "--task-lease-idempotency-key", f"claim-archived-succ-{provider}",
    ])
    assert rc_claim == 0 and claim_out.get("ok") is True, claim_out
    lease_ver = str(claim_out["lease"]["version"])

    rc_done, done_out = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "complete", "--goal-id", "loopx-turn-fixture", "--todo-id", succ_id,
        "--role", "agent", "--agent-id", "codex-fixture", "--claimed-by", "codex-fixture",
        "--evidence", "Completed optimization slice before outcome storage migration.",
        "--note", "Verified exact output.",
        "--no-follow-up",
        "--task-lease-idempotency-key", f"claim-archived-succ-{provider}",
        "--task-lease-expected-version", lease_ver,
    ])
    assert rc_done == 0 and done_out.get("ok") is True, done_out

    rc_arch, arch_out = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "archive-completed", "--goal-id", "loopx-turn-fixture",
        "--max-active-done", "0", "--execute",
    ])
    assert rc_arch == 0 and arch_out.get("ok") is True, arch_out

    _, active_pre = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "list", "--goal-id", "loopx-turn-fixture",
    ])
    assert all(t["todo_id"] != succ_id for t in active_pre["todos"])

    _, exact_pre = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "list", "--goal-id", "loopx-turn-fixture", "--todo-id", succ_id, "--include-archived",
    ])
    assert exact_pre["todo"]["archive_state"] == "archive"
    assert exact_pre["todo"]["status"] == "done"
    todo_snapshot_pre = exact_pre["todo"]
    todo_read_model_pre = exact_pre["authority_read"]["todo_read_model"]
    rev_pre = exact_pre["authority_read"]["provider_revision"]

    # Before storage_format migration: reconciliation keeps locator, leaves outcome unbound, and preserves archived Todo.
    reconciled_pre = reconcile_settled_replan_successors(
        registry_path=registry, runtime_root=runtime, runtime_root_arg=str(runtime),
        goal_id="loopx-turn-fixture", agent_id="codex-fixture",
    )
    assert reconciled_pre == []
    assert locator_path.is_file()

    _, exact_pre_after_reconcile = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "list", "--goal-id", "loopx-turn-fixture", "--todo-id", succ_id, "--include-archived",
    ])
    assert exact_pre_after_reconcile["authority_read"]["provider_revision"] == rev_pre

    pre_acc = cast(
        dict[str, Any],
        public_goal_acceptance(
            inspect_goal_acceptance(registry_path=registry, goal_id="loopx-turn-fixture", runtime_root=str(runtime))
        ),
    )
    primary_pre = next(
        o for o in pre_acc["goal_acceptance_contract"]["outcome_requirements"]["outcomes"]
        if o["id"] == "outcome_primary"
    )
    assert succ_id not in primary_pre["todo_ids"]

    refine_goal_outcome(
        registry_path=registry,
        goal_id="loopx-turn-fixture",
        refinement={"outcome_id": "outcome_primary", "storage_format": "records"},
        expected_provider_revision=str(pre_acc["provider_revision"]),
        operation_id="migrate-to-records-archived",
        runtime_root=str(runtime),
        execute=True,
    )

    # First post-migration reconciliation binds the archived successor, removes locator, and leaves Todo untouched.
    reconciled_first = reconcile_settled_replan_successors(
        registry_path=registry, runtime_root=runtime, runtime_root_arg=str(runtime),
        goal_id="loopx-turn-fixture", agent_id="codex-fixture",
    )
    assert reconciled_first == [succ_id]
    assert not locator_path.exists()

    _, active_after = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "list", "--goal-id", "loopx-turn-fixture",
    ])
    assert all(t["todo_id"] != succ_id for t in active_after["todos"])

    _, exact_1 = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "list", "--goal-id", "loopx-turn-fixture", "--todo-id", succ_id, "--include-archived",
    ])
    assert exact_1["todo"]["archive_state"] == "archive"
    assert exact_1["todo"]["status"] == "done"
    assert exact_1["todo"] == todo_snapshot_pre
    assert exact_1["authority_read"]["todo_read_model"] == todo_read_model_pre
    todo_rev_1 = exact_1["authority_read"]["provider_revision"]

    acc_1 = cast(
        dict[str, Any],
        public_goal_acceptance(
            inspect_goal_acceptance(registry_path=registry, goal_id="loopx-turn-fixture", runtime_root=str(runtime))
        ),
    )
    primary_1 = next(
        o for o in acc_1["goal_acceptance_contract"]["outcome_requirements"]["outcomes"]
        if o["id"] == "outcome_primary"
    )
    assert succ_id in primary_1["todo_ids"]
    acc_rev_1 = str(acc_1["provider_revision"])

    # Repeated reconciliation performs zero additional writes on Todos or Outcomes.
    reconciled_second = reconcile_settled_replan_successors(
        registry_path=registry, runtime_root=runtime, runtime_root_arg=str(runtime),
        goal_id="loopx-turn-fixture", agent_id="codex-fixture",
    )
    assert reconciled_second == []

    _, exact_2 = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "list", "--goal-id", "loopx-turn-fixture", "--todo-id", succ_id, "--include-archived",
    ])
    assert exact_2["authority_read"]["provider_revision"] == todo_rev_1
    acc_2 = cast(
        dict[str, Any],
        public_goal_acceptance(
            inspect_goal_acceptance(registry_path=registry, goal_id="loopx-turn-fixture", runtime_root=str(runtime))
        ),
    )
    assert str(acc_2["provider_revision"]) == acc_rev_1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_archived_successor_outcome_repair_enforces_goal_agent_obligation_and_committed_turn_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    """Archived successor outcome repair must enforce Goal, Agent, obligation, and committed Turn verification."""
    runtime, registry, succ_id, locator_path = _run_capacity_rejected_periodic_replan(
        tmp_path, monkeypatch, provider=provider, turn_prefix="cap-arch-guard",
    )

    rc_claim, claim_out = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "claim", "--goal-id", "loopx-turn-fixture", "--todo-id", succ_id,
        "--agent-id", "codex-fixture", "--claimed-by", "codex-fixture",
        "--task-lease-idempotency-key", f"claim-arch-guard-{provider}",
    ])
    assert rc_claim == 0 and claim_out.get("ok") is True, claim_out
    rc_done, done_out = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "complete", "--goal-id", "loopx-turn-fixture", "--todo-id", succ_id,
        "--role", "agent", "--agent-id", "codex-fixture", "--claimed-by", "codex-fixture",
        "--evidence", "Completed slice.", "--note", "Done.", "--no-follow-up",
        "--task-lease-idempotency-key", f"claim-arch-guard-{provider}",
        "--task-lease-expected-version", str(claim_out["lease"]["version"]),
    ])
    assert rc_done == 0 and done_out.get("ok") is True, done_out
    rc_arch, arch_out = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "archive-completed", "--goal-id", "loopx-turn-fixture",
        "--max-active-done", "0", "--execute",
    ])
    assert rc_arch == 0 and arch_out.get("ok") is True, arch_out

    pre_acc = cast(
        dict[str, Any],
        public_goal_acceptance(
            inspect_goal_acceptance(registry_path=registry, goal_id="loopx-turn-fixture", runtime_root=str(runtime))
        ),
    )
    refine_goal_outcome(
        registry_path=registry,
        goal_id="loopx-turn-fixture",
        refinement={"outcome_id": "outcome_primary", "storage_format": "records"},
        expected_provider_revision=str(pre_acc["provider_revision"]),
        operation_id="migrate-to-records-arch-guard",
        runtime_root=str(runtime),
        execute=True,
    )

    orig_locator_bytes = locator_path.read_bytes()
    orig_locator = json.loads(orig_locator_bytes.decode("utf-8"))
    j_path = turn_journal_path(runtime, goal_id="loopx-turn-fixture", turn_key=str(orig_locator["turn_key"]))
    orig_journal_bytes = j_path.read_bytes()
    orig_journal = json.loads(orig_journal_bytes.decode("utf-8"))

    for bad_locator in (
        {**orig_locator, "goal_id": "other-goal"},
        {**orig_locator, "agent_id": "other-agent"},
        {**orig_locator, "replan_obligation_id": "replan-ffffffffffffffff"},
    ):
        locator_path.write_text(json.dumps(bad_locator, indent=2) + "\n", encoding="utf-8")
        assert reconcile_settled_replan_successors(
            registry_path=registry, runtime_root=runtime, runtime_root_arg=str(runtime),
            goal_id="loopx-turn-fixture",
        ) == []

    locator_path.write_bytes(orig_locator_bytes)
    j_path.write_text(json.dumps({**orig_journal, "status": "failed"}, indent=2) + "\n", encoding="utf-8")
    assert reconcile_settled_replan_successors(
        registry_path=registry, runtime_root=runtime, runtime_root_arg=str(runtime),
        goal_id="loopx-turn-fixture", agent_id="codex-fixture",
    ) == []
    assert locator_path.is_file()

    j_path.write_bytes(orig_journal_bytes)
    assert reconcile_settled_replan_successors(
        registry_path=registry, runtime_root=runtime, runtime_root_arg=str(runtime),
        goal_id="loopx-turn-fixture", agent_id="codex-fixture",
    ) == [succ_id]
    assert not locator_path.exists()


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("handoff_mode", ["hard_lease", "soft_claim"])
def test_writeback_abort_preserves_concurrently_blocked_successor_across_claim_modes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, handoff_mode: str,
) -> None:
    """If a staged successor is marked blocked before refresh rejects, abort cleanup must preserve blocked state and original error."""
    _project, runtime, registry, host_project = _setup_hard_lease_outcome_fixture(
        tmp_path, provider=provider, handoff_mode=handoff_mode,
    )
    _run_initial_turn(
        monkeypatch, runtime=runtime, registry=registry,
        host_project=host_project, result_kind="validated_completion",
    )

    real_refresh = getattr(turn_run_once_command, "refresh_state_run")
    block_cond = "resume_at:2099-01-01T00:00:00Z"
    recorded: dict[str, str] = {}

    def block_then_reject_on_commit(**kwargs: Any) -> dict[str, Any]:
        if not kwargs.get("dry_run"):
            _, deferred_list = _cli_json([
                "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
                "todo", "list", "--goal-id", "loopx-turn-fixture", "--status", "deferred",
            ])
            staged = next(t for t in deferred_list["todos"] if t["todo_id"] != "todo_fixture0001")
            succ_id = str(staged["todo_id"])
            recorded["succ_id"] = succ_id
            prev_rev = str(deferred_list["authority_read"]["provider_revision"])

            rc_open, open_out = _cli_json([
                "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
                "todo", "update", "--goal-id", "loopx-turn-fixture", "--todo-id", succ_id,
                "--role", "agent", "--agent-id", "codex-fixture",
                "--status", "open", "--clear-resume-when",
                "--reason", "Concurrent resume before blocker discovery.",
                "--update-operation-id", f"resume-{handoff_mode}-{provider}",
                "--update-expected-provider-revision", prev_rev,
            ])
            assert rc_open == 0 and open_out.get("ok") is True, open_out

            lease_args: list[str] = []
            if handoff_mode == "hard_lease":
                rc_c, c_out = _cli_json([
                    "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
                    "todo", "claim", "--goal-id", "loopx-turn-fixture", "--todo-id", succ_id,
                    "--agent-id", "codex-fixture", "--claimed-by", "codex-fixture",
                    "--task-lease-idempotency-key", f"claim-abort-blk-{provider}",
                ])
                assert rc_c == 0 and c_out.get("ok") is True, c_out
                lease_args = [
                    "--task-lease-idempotency-key", f"claim-abort-blk-{provider}",
                    "--task-lease-expected-version", str(c_out["lease"]["version"]),
                ]

            rc_u, u_out = _cli_json([
                "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
                "todo", "update", "--goal-id", "loopx-turn-fixture", "--todo-id", succ_id,
                "--role", "agent", "--agent-id", "codex-fixture",
                "--status", "blocked", "--resume-when", block_cond,
                "--reason", "Concurrent upstream dependency block.",
                *lease_args,
            ])
            assert rc_u == 0 and u_out.get("ok") is True, u_out

            _, blk_list = _cli_json([
                "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
                "todo", "list", "--goal-id", "loopx-turn-fixture", "--status", "blocked",
            ])
            recorded["rev_before_cleanup"] = str(blk_list["authority_read"]["provider_revision"])

            raise ReplanWritebackRejected(
                "concurrent obligation rejection",
                obligation={"obligation_id": "replan-abcdef0123456789"},
                semantic_delta={"reason_code": "concurrent_replan_rejected"},
            )
        return cast(dict[str, Any], real_refresh(**kwargs))

    monkeypatch.setattr(turn_run_once_command, "refresh_state_run", block_then_reject_on_commit)
    _patch_codex_cli_host(
        monkeypatch,
        lambda req, _p, _s: {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": req["turn_key"],
            "result_kind": "replan_required",
            "completed_phases": ["host_execute", "typed_result"],
            "classification": "replan_successor",
            "recommended_action": "Execute follow-up.",
            "next_action": "Execute follow-up.",
            "delivery_batch_scale": "implementation",
            "delivery_outcome": "outcome_progress",
            "path_delta_mode": "unchanged",
            "vision_unchanged_reason": "Same path.",
            "agent_vision_json": "",
            "progress_observation_json": "",
            "replan_successor_json": json.dumps({
                "schema_version": "turn_replan_successor_v0",
                "mode": "create_successor",
                "text": "Follow-up across claim modes",
                "priority": "P1",
                "action_kind": "implement",
                "target_key": f"abort-blocked-{handoff_mode}",
            }),
            "summary": "Stage successor.",
            "work_evidence": ["artifact:plan"],
            "validation_evidence": ["check:plan"],
        },
    )

    rc_fail, out_fail = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--turn-instance-id", f"abort-blocked-{handoff_mode}-{provider}",
        "--no-global-sync", "--execute",
    ])
    assert rc_fail == 1, out_fail
    assert out_fail.get("status") == "failed", out_fail
    assert out_fail.get("result_kind") == "writeback_failed", out_fail
    assert out_fail.get("error_code") != "handoff_mode_requires_lease", out_fail

    _, blk_after = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "list", "--goal-id", "loopx-turn-fixture", "--status", "blocked",
    ])
    succ_after = next(t for t in blk_after["todos"] if t["todo_id"] == recorded["succ_id"])
    assert succ_after["status"] == "blocked"
    assert succ_after["resume_when"] == block_cond
    assert str(blk_after["authority_read"]["provider_revision"]) == recorded["rev_before_cleanup"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("handoff_mode", ["hard_lease", "soft_claim"])
def test_writeback_abort_cleanup_read_write_race_preserves_blocked_and_primary_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, handoff_mode: str,
) -> None:
    """Concurrent block between cleanup's open read and its CAS update must preserve blocked and writeback_failed."""
    from loopx.cli_commands import turn_todo_writeback as writeback_mod

    _project, runtime, registry, host_project = _setup_hard_lease_outcome_fixture(
        tmp_path, provider=provider, handoff_mode=handoff_mode,
    )
    _run_initial_turn(
        monkeypatch, runtime=runtime, registry=registry,
        host_project=host_project, result_kind="validated_completion",
    )

    real_refresh = getattr(turn_run_once_command, "refresh_state_run")
    real_update_todo = getattr(writeback_mod, "update_goal_todo")
    block_cond = "resume_at:2099-01-01T00:00:00Z"
    recorded: dict[str, Any] = {"interleaved": False}

    def open_then_reject_on_commit(**kwargs: Any) -> dict[str, Any]:
        if not kwargs.get("dry_run"):
            _, deferred_list = _cli_json([
                "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
                "todo", "list", "--goal-id", "loopx-turn-fixture", "--status", "deferred",
            ])
            staged = next(t for t in deferred_list["todos"] if t["todo_id"] != "todo_fixture0001")
            succ_id = str(staged["todo_id"])
            recorded["succ_id"] = succ_id
            prev_rev = str(deferred_list["authority_read"]["provider_revision"])

            rc_open, open_out = _cli_json([
                "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
                "todo", "update", "--goal-id", "loopx-turn-fixture", "--todo-id", succ_id,
                "--role", "agent", "--agent-id", "codex-fixture",
                "--status", "open", "--clear-resume-when",
                "--reason", "Opened before abort cleanup read.",
                "--update-operation-id", f"race-open-{handoff_mode}-{provider}",
                "--update-expected-provider-revision", prev_rev,
            ])
            assert rc_open == 0 and open_out.get("ok") is True, open_out
            raise ReplanWritebackRejected(
                "concurrent obligation rejection",
                obligation={"obligation_id": "replan-abcdef0123456789"},
                semantic_delta={"reason_code": "concurrent_replan_rejected"},
            )
        return cast(dict[str, Any], real_refresh(**kwargs))

    def interleave_block_before_cleanup_write(**kwargs: Any) -> dict[str, Any]:
        if (
            not recorded["interleaved"]
            and kwargs.get("todo_id") == recorded.get("succ_id")
            and kwargs.get("status") == "deferred"
        ):
            recorded["interleaved"] = True
            succ_id = str(recorded["succ_id"])
            lease_args: list[str] = []
            if handoff_mode == "hard_lease":
                rc_c, c_out = _cli_json([
                    "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
                    "todo", "claim", "--goal-id", "loopx-turn-fixture", "--todo-id", succ_id,
                    "--agent-id", "codex-fixture", "--claimed-by", "codex-fixture",
                    "--task-lease-idempotency-key", f"claim-race-blk-{provider}",
                ])
                assert rc_c == 0 and c_out.get("ok") is True, c_out
                lease_args = [
                    "--task-lease-idempotency-key", f"claim-race-blk-{provider}",
                    "--task-lease-expected-version", str(c_out["lease"]["version"]),
                ]
            rc_u, u_out = _cli_json([
                "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
                "todo", "update", "--goal-id", "loopx-turn-fixture", "--todo-id", succ_id,
                "--role", "agent", "--agent-id", "codex-fixture",
                "--status", "blocked", "--resume-when", block_cond,
                "--reason", "Interleaved block between cleanup read and conditional write.",
                *lease_args,
            ])
            assert rc_u == 0 and u_out.get("ok") is True, u_out
            _, blk_list = _cli_json([
                "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
                "todo", "list", "--goal-id", "loopx-turn-fixture", "--status", "blocked",
            ])
            recorded["rev_after_block"] = str(blk_list["authority_read"]["provider_revision"])
        return cast(dict[str, Any], real_update_todo(**kwargs))

    monkeypatch.setattr(turn_run_once_command, "refresh_state_run", open_then_reject_on_commit)
    monkeypatch.setattr(writeback_mod, "update_goal_todo", interleave_block_before_cleanup_write)
    _patch_codex_cli_host(
        monkeypatch,
        lambda req, _p, _s: {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": req["turn_key"],
            "result_kind": "replan_required",
            "completed_phases": ["host_execute", "typed_result"],
            "classification": "replan_successor",
            "recommended_action": "Execute follow-up.",
            "next_action": "Execute follow-up.",
            "delivery_batch_scale": "implementation",
            "delivery_outcome": "outcome_progress",
            "path_delta_mode": "unchanged",
            "vision_unchanged_reason": "Same path.",
            "agent_vision_json": "",
            "progress_observation_json": "",
            "replan_successor_json": json.dumps({
                "schema_version": "turn_replan_successor_v0",
                "mode": "create_successor",
                "text": "Follow-up across read-write race",
                "priority": "P1",
                "action_kind": "implement",
                "target_key": f"abort-rw-race-{handoff_mode}",
            }),
            "summary": "Stage successor.",
            "work_evidence": ["artifact:plan"],
            "validation_evidence": ["check:plan"],
        },
    )

    rc_fail, out_fail = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--turn-instance-id", f"abort-rw-race-{handoff_mode}-{provider}",
        "--no-global-sync", "--execute",
    ])
    assert recorded["interleaved"] is True
    assert rc_fail == 1, out_fail
    assert out_fail.get("status") == "failed", out_fail
    assert out_fail.get("result_kind") == "writeback_failed", out_fail
    assert out_fail.get("receipt", {}).get("failed_phase") == "durable_writeback", out_fail
    assert "concurrent obligation rejection" in str(out_fail.get("error") or ""), out_fail
    assert out_fail.get("error_code") == "concurrent_replan_rejected", out_fail
    assert out_fail.get("staged_replan_successor", {}).get("status") == "blocked", out_fail
    assert "cleanup_diagnostics" not in out_fail, out_fail

    _, blk_after = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "list", "--goal-id", "loopx-turn-fixture", "--status", "blocked",
    ])
    succ_after = next(t for t in blk_after["todos"] if t["todo_id"] == recorded["succ_id"])
    assert succ_after["status"] == "blocked"
    assert succ_after["resume_when"] == block_cond
    assert str(blk_after["authority_read"]["provider_revision"]) == recorded["rev_after_block"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("handoff_mode", ["hard_lease", "soft_claim"])
def test_writeback_abort_cleanup_still_open_conflict_preserves_primary_failure_and_cleanup_diagnostics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, handoff_mode: str,
) -> None:
    """When abort cleanup cannot defer a still-open successor, keep primary writeback_failed and separate cleanup diagnostics."""
    from loopx.cli_commands import turn_todo_writeback as writeback_mod

    _project, runtime, registry, host_project = _setup_hard_lease_outcome_fixture(
        tmp_path, provider=provider, handoff_mode=handoff_mode,
    )
    _run_initial_turn(
        monkeypatch, runtime=runtime, registry=registry,
        host_project=host_project, result_kind="validated_completion",
    )

    real_refresh = getattr(turn_run_once_command, "refresh_state_run")
    real_update_todo = getattr(writeback_mod, "update_goal_todo")
    recorded: dict[str, Any] = {"attempts": 0}

    def open_then_reject_on_commit(**kwargs: Any) -> dict[str, Any]:
        if not kwargs.get("dry_run"):
            _, deferred_list = _cli_json([
                "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
                "todo", "list", "--goal-id", "loopx-turn-fixture", "--status", "deferred",
            ])
            staged = next(t for t in deferred_list["todos"] if t["todo_id"] != "todo_fixture0001")
            succ_id = str(staged["todo_id"])
            recorded["succ_id"] = succ_id
            prev_rev = str(deferred_list["authority_read"]["provider_revision"])

            rc_open, open_out = _cli_json([
                "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
                "todo", "update", "--goal-id", "loopx-turn-fixture", "--todo-id", succ_id,
                "--role", "agent", "--agent-id", "codex-fixture",
                "--status", "open", "--clear-resume-when",
                "--reason", "Opened before abort cleanup conflict.",
                "--update-operation-id", f"conflict-open-{handoff_mode}-{provider}",
                "--update-expected-provider-revision", prev_rev,
            ])
            assert rc_open == 0 and open_out.get("ok") is True, open_out
            raise ReplanWritebackRejected(
                "concurrent obligation rejection",
                obligation={"obligation_id": "replan-abcdef0123456789"},
                semantic_delta={"reason_code": "concurrent_replan_rejected"},
            )
        return cast(dict[str, Any], real_refresh(**kwargs))

    def interleave_open_conflict_before_cleanup_write(**kwargs: Any) -> dict[str, Any]:
        if (
            kwargs.get("todo_id") == recorded.get("succ_id")
            and kwargs.get("status") == "deferred"
        ):
            recorded["attempts"] += 1
            succ_id = str(recorded["succ_id"])
            attempt = int(recorded["attempts"])
            lease_args: list[str] = []
            if handoff_mode == "hard_lease":
                if "lease_ver" not in recorded:
                    rc_c, c_out = _cli_json([
                        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
                        "todo", "claim", "--goal-id", "loopx-turn-fixture", "--todo-id", succ_id,
                        "--agent-id", "codex-fixture", "--claimed-by", "codex-fixture",
                        "--task-lease-idempotency-key", f"claim-still-open-{provider}",
                    ])
                    assert rc_c == 0 and c_out.get("ok") is True, c_out
                    recorded["lease_ver"] = str(c_out["lease"]["version"])
                lease_args = [
                    "--task-lease-idempotency-key", f"claim-still-open-{provider}",
                    "--task-lease-expected-version", str(recorded["lease_ver"]),
                ]
            rc_n, n_out = _cli_json([
                "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
                "todo", "update", "--goal-id", "loopx-turn-fixture", "--todo-id", succ_id,
                "--role", "agent", "--agent-id", "codex-fixture",
                "--note", f"Concurrent open note bump {attempt}",
                *lease_args,
            ])
            assert rc_n == 0 and n_out.get("ok") is True, n_out
            if handoff_mode == "hard_lease" and isinstance(n_out.get("lease"), dict):
                recorded["lease_ver"] = str(n_out["lease"]["version"])
        return cast(dict[str, Any], real_update_todo(**kwargs))

    monkeypatch.setattr(turn_run_once_command, "refresh_state_run", open_then_reject_on_commit)
    monkeypatch.setattr(writeback_mod, "update_goal_todo", interleave_open_conflict_before_cleanup_write)
    _patch_codex_cli_host(
        monkeypatch,
        lambda req, _p, _s: {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": req["turn_key"],
            "result_kind": "replan_required",
            "completed_phases": ["host_execute", "typed_result"],
            "classification": "replan_successor",
            "recommended_action": "Execute follow-up.",
            "next_action": "Execute follow-up.",
            "delivery_batch_scale": "implementation",
            "delivery_outcome": "outcome_progress",
            "path_delta_mode": "unchanged",
            "vision_unchanged_reason": "Same path.",
            "agent_vision_json": "",
            "progress_observation_json": "",
            "replan_successor_json": json.dumps({
                "schema_version": "turn_replan_successor_v0",
                "mode": "create_successor",
                "text": "Follow-up across still-open cleanup conflict",
                "priority": "P1",
                "action_kind": "implement",
                "target_key": f"abort-open-conflict-{handoff_mode}",
            }),
            "summary": "Stage successor.",
            "work_evidence": ["artifact:plan"],
            "validation_evidence": ["check:plan"],
        },
    )

    rc_fail, out_fail = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--turn-instance-id", f"abort-open-conflict-{handoff_mode}-{provider}",
        "--no-global-sync", "--execute",
    ])
    assert recorded["attempts"] == 3
    assert rc_fail == 1, out_fail
    assert out_fail.get("status") == "failed", out_fail
    assert out_fail.get("result_kind") == "writeback_failed", out_fail
    assert out_fail.get("receipt", {}).get("failed_phase") == "durable_writeback", out_fail
    assert "concurrent obligation rejection" in str(out_fail.get("error") or ""), out_fail
    assert out_fail.get("error_code") == "concurrent_replan_rejected", out_fail

    cleanup_diag = out_fail.get("cleanup_diagnostics")
    assert isinstance(cleanup_diag, dict) and cleanup_diag.get("ok") is False, out_fail
    assert cleanup_diag.get("reason_code") == "provider_revision_mismatch", cleanup_diag
    staged_meta = out_fail.get("staged_replan_successor")
    assert isinstance(staged_meta, dict), out_fail
    assert staged_meta.get("status") == "open", staged_meta
    assert staged_meta.get("cleanup_pending") is True, staged_meta


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("handoff_mode", ["hard_lease", "soft_claim"])
def test_writeback_io_exception_preserves_open_successor_and_cleanup_diagnostics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, handoff_mode: str,
) -> None:
    """When durable writeback raises OSError and cleanup CAS exhausts, surface successor id, open status, and cleanup_diagnostics."""
    from loopx.cli_commands import turn_todo_writeback as writeback_mod

    _project, runtime, registry, host_project = _setup_hard_lease_outcome_fixture(
        tmp_path, provider=provider, handoff_mode=handoff_mode,
    )
    _run_initial_turn(
        monkeypatch, runtime=runtime, registry=registry,
        host_project=host_project, result_kind="validated_completion",
    )

    real_refresh = getattr(turn_run_once_command, "refresh_state_run")
    real_update_todo = getattr(writeback_mod, "update_goal_todo")
    recorded: dict[str, Any] = {"attempts": 0}

    def open_then_raise_oserror_on_commit(**kwargs: Any) -> dict[str, Any]:
        if not kwargs.get("dry_run"):
            _, deferred_list = _cli_json([
                "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
                "todo", "list", "--goal-id", "loopx-turn-fixture", "--status", "deferred",
            ])
            staged = next(t for t in deferred_list["todos"] if t["todo_id"] != "todo_fixture0001")
            succ_id = str(staged["todo_id"])
            recorded["succ_id"] = succ_id
            prev_rev = str(deferred_list["authority_read"]["provider_revision"])

            rc_open, open_out = _cli_json([
                "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
                "todo", "update", "--goal-id", "loopx-turn-fixture", "--todo-id", succ_id,
                "--role", "agent", "--agent-id", "codex-fixture",
                "--status", "open", "--clear-resume-when",
                "--reason", "Opened before I/O failure on writeback.",
                "--update-operation-id", f"io-open-{handoff_mode}-{provider}",
                "--update-expected-provider-revision", prev_rev,
            ])
            assert rc_open == 0 and open_out.get("ok") is True, open_out
            raise OSError("disk full during durable writeback")
        return cast(dict[str, Any], real_refresh(**kwargs))

    def interleave_open_conflict_before_cleanup_write(**kwargs: Any) -> dict[str, Any]:
        if (
            kwargs.get("todo_id") == recorded.get("succ_id")
            and kwargs.get("status") == "deferred"
        ):
            recorded["attempts"] += 1
            succ_id = str(recorded["succ_id"])
            attempt = int(recorded["attempts"])
            lease_args: list[str] = []
            if handoff_mode == "hard_lease":
                if "lease_ver" not in recorded:
                    rc_c, c_out = _cli_json([
                        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
                        "todo", "claim", "--goal-id", "loopx-turn-fixture", "--todo-id", succ_id,
                        "--agent-id", "codex-fixture", "--claimed-by", "codex-fixture",
                        "--task-lease-idempotency-key", f"claim-io-open-{provider}",
                    ])
                    assert rc_c == 0 and c_out.get("ok") is True, c_out
                    recorded["lease_ver"] = str(c_out["lease"]["version"])
                lease_args = [
                    "--task-lease-idempotency-key", f"claim-io-open-{provider}",
                    "--task-lease-expected-version", str(recorded["lease_ver"]),
                ]
            rc_n, n_out = _cli_json([
                "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
                "todo", "update", "--goal-id", "loopx-turn-fixture", "--todo-id", succ_id,
                "--role", "agent", "--agent-id", "codex-fixture",
                "--note", f"Concurrent I/O open note bump {attempt}",
                *lease_args,
            ])
            assert rc_n == 0 and n_out.get("ok") is True, n_out
            if handoff_mode == "hard_lease" and isinstance(n_out.get("lease"), dict):
                recorded["lease_ver"] = str(n_out["lease"]["version"])
        return cast(dict[str, Any], real_update_todo(**kwargs))

    monkeypatch.setattr(turn_run_once_command, "refresh_state_run", open_then_raise_oserror_on_commit)
    monkeypatch.setattr(writeback_mod, "update_goal_todo", interleave_open_conflict_before_cleanup_write)
    _patch_codex_cli_host(
        monkeypatch,
        lambda req, _p, _s: {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": req["turn_key"],
            "result_kind": "replan_required",
            "completed_phases": ["host_execute", "typed_result"],
            "classification": "replan_successor",
            "recommended_action": "Execute follow-up.",
            "next_action": "Execute follow-up.",
            "delivery_batch_scale": "implementation",
            "delivery_outcome": "outcome_progress",
            "path_delta_mode": "unchanged",
            "vision_unchanged_reason": "Same path.",
            "agent_vision_json": "",
            "progress_observation_json": "",
            "replan_successor_json": json.dumps({
                "schema_version": "turn_replan_successor_v0",
                "mode": "create_successor",
                "text": "Follow-up across raised OSError writeback",
                "priority": "P1",
                "action_kind": "implement",
                "target_key": f"abort-io-open-{handoff_mode}",
            }),
            "summary": "Stage successor.",
            "work_evidence": ["artifact:plan"],
            "validation_evidence": ["check:plan"],
        },
    )

    rc_fail, out_fail = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--turn-instance-id", f"abort-io-open-{handoff_mode}-{provider}",
        "--no-global-sync", "--execute",
    ])
    assert recorded["attempts"] == 3
    assert rc_fail == 1, out_fail
    assert out_fail.get("ok") is False, out_fail
    assert "disk full during durable writeback" in str(out_fail.get("error") or ""), out_fail

    cleanup_diag = out_fail.get("cleanup_diagnostics")
    assert isinstance(cleanup_diag, dict) and cleanup_diag.get("ok") is False, out_fail
    assert cleanup_diag.get("reason_code") == "provider_revision_mismatch", cleanup_diag
    assert cleanup_diag.get("todo_id") == recorded["succ_id"], cleanup_diag
    assert cleanup_diag.get("current_status") == "open", cleanup_diag

    staged_meta = out_fail.get("staged_replan_successor")
    assert isinstance(staged_meta, dict), out_fail
    assert staged_meta.get("todo_id") == recorded["succ_id"], staged_meta
    assert staged_meta.get("status") == "open", staged_meta
    assert staged_meta.get("cleanup_pending") is True, staged_meta

    _, open_after = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "list", "--goal-id", "loopx-turn-fixture", "--status", "open",
    ])
    succ_after = next(t for t in open_after["todos"] if t["todo_id"] == recorded["succ_id"])
    assert succ_after["status"] == "open"


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_writeback_abort_read_failure_omits_unknown_status_instead_of_reporting_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    """When cleanup read and fallback status lookup both fail, do not misreport a deferred Todo as open."""
    from loopx.cli_commands import turn_todo_writeback as writeback_mod

    _project, runtime, registry, host_project = _setup_hard_lease_outcome_fixture(
        tmp_path, provider=provider, handoff_mode="hard_lease",
    )
    _run_initial_turn(
        monkeypatch, runtime=runtime, registry=registry,
        host_project=host_project, result_kind="validated_completion",
    )

    real_refresh = getattr(turn_run_once_command, "refresh_state_run")
    real_list_todos = getattr(writeback_mod, "list_goal_todos")
    recorded: dict[str, Any] = {"fail_reads": False, "read_failures": 0}

    def reject_then_fail_reads(**kwargs: Any) -> dict[str, Any]:
        if not kwargs.get("dry_run"):
            _, deferred_list = _cli_json([
                "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
                "todo", "list", "--goal-id", "loopx-turn-fixture", "--status", "deferred",
            ])
            staged = next(t for t in deferred_list["todos"] if t["todo_id"] != "todo_fixture0001")
            recorded["succ_id"] = str(staged["todo_id"])
            recorded["fail_reads"] = True
            raise OSError("writeback store write failed")
        return cast(dict[str, Any], real_refresh(**kwargs))

    def flaky_list_todos(**kwargs: Any) -> dict[str, Any]:
        if recorded["fail_reads"]:
            recorded["read_failures"] += 1
            raise OSError("temporary todo store read outage")
        return cast(dict[str, Any], real_list_todos(**kwargs))

    monkeypatch.setattr(turn_run_once_command, "refresh_state_run", reject_then_fail_reads)
    monkeypatch.setattr(writeback_mod, "list_goal_todos", flaky_list_todos)
    _patch_codex_cli_host(
        monkeypatch,
        lambda req, _p, _s: {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": req["turn_key"],
            "result_kind": "replan_required",
            "completed_phases": ["host_execute", "typed_result"],
            "classification": "replan_successor",
            "recommended_action": "Execute follow-up.",
            "next_action": "Execute follow-up.",
            "delivery_batch_scale": "implementation",
            "delivery_outcome": "outcome_progress",
            "path_delta_mode": "unchanged",
            "vision_unchanged_reason": "Same path.",
            "agent_vision_json": "",
            "progress_observation_json": "",
            "replan_successor_json": json.dumps({
                "schema_version": "turn_replan_successor_v0",
                "mode": "create_successor",
                "text": "Follow-up across cleanup read outage",
                "priority": "P1",
                "action_kind": "implement",
                "target_key": "abort-read-outage",
            }),
            "summary": "Stage successor.",
            "work_evidence": ["artifact:plan"],
            "validation_evidence": ["check:plan"],
        },
    )

    rc_fail, out_fail = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--turn-instance-id", f"abort-read-outage-{provider}",
        "--no-global-sync", "--execute",
    ])
    recorded["fail_reads"] = False
    assert recorded["read_failures"] == 2
    assert rc_fail == 1, out_fail
    assert "writeback store write failed" in str(out_fail.get("error") or ""), out_fail

    cleanup_diag = out_fail.get("cleanup_diagnostics")
    assert isinstance(cleanup_diag, dict) and cleanup_diag.get("ok") is False, out_fail
    assert "temporary todo store read outage" in str(cleanup_diag.get("reason") or ""), cleanup_diag
    assert "current_status" not in cleanup_diag, cleanup_diag

    staged_meta = out_fail.get("staged_replan_successor")
    assert isinstance(staged_meta, dict), out_fail
    assert staged_meta.get("todo_id") == recorded["succ_id"], staged_meta
    assert staged_meta.get("cleanup_pending") is True, staged_meta
    assert "status" not in staged_meta, staged_meta

    _, def_after = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "list", "--goal-id", "loopx-turn-fixture", "--status", "deferred",
    ])
    succ_after = next(t for t in def_after["todos"] if t["todo_id"] == recorded["succ_id"])
    assert succ_after["status"] == "deferred"


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize(
    "failure_mode",
    [
        "one_shot_lookup",
        "lookup_and_defer_fail_then_read_open",
        "persistent_outage",
        "lost_add_reply_and_reads_unavailable",
        "lost_add_reply_then_cleanup_defers",
    ],
)
def test_retry_existing_reopened_successor_status_read_failure_preserves_identity_and_cleanup_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, failure_mode: str,
) -> None:
    """Retrying the original Turn after reopening its staged successor must retain todo_id and cleanup state if add reply or status lookup raises OSError."""
    from loopx.cli_commands import turn_todo_writeback as writeback_mod

    _project, runtime, registry, host_project = _setup_hard_lease_outcome_fixture(
        tmp_path, provider=provider, handoff_mode="hard_lease",
    )
    _run_initial_turn(
        monkeypatch, runtime=runtime, registry=registry,
        host_project=host_project, result_kind="validated_completion",
    )

    real_refresh = getattr(turn_run_once_command, "refresh_state_run")
    real_list_todos = getattr(writeback_mod, "list_goal_todos")
    state: dict[str, Any] = {"fail_first_commit": True, "remaining_read_failures": 0}

    def fail_first_commit(**kwargs: Any) -> dict[str, Any]:
        if not kwargs.get("dry_run") and state["fail_first_commit"]:
            state["fail_first_commit"] = False
            raise OSError("first attempt durable writeback failed")
        return cast(dict[str, Any], real_refresh(**kwargs))

    monkeypatch.setattr(turn_run_once_command, "refresh_state_run", fail_first_commit)
    _patch_codex_cli_host(
        monkeypatch,
        lambda req, _p, _s: {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": req["turn_key"],
            "result_kind": "replan_required",
            "completed_phases": ["host_execute", "typed_result"],
            "classification": "replan_successor",
            "recommended_action": "Execute follow-up.",
            "next_action": "Execute follow-up.",
            "delivery_batch_scale": "implementation",
            "delivery_outcome": "outcome_progress",
            "path_delta_mode": "unchanged",
            "vision_unchanged_reason": "Same path.",
            "agent_vision_json": "",
            "progress_observation_json": "",
            "replan_successor_json": json.dumps({
                "schema_version": "turn_replan_successor_v0",
                "mode": "create_successor",
                "text": "Follow-up across retry status read failure",
                "priority": "P1",
                "action_kind": "implement",
                "target_key": f"retry-status-read-{failure_mode}",
            }),
            "summary": "Stage successor.",
            "work_evidence": ["artifact:plan"],
            "validation_evidence": ["check:plan"],
        },
    )

    turn_id = f"retry-status-read-{failure_mode}-{provider}"
    rc_first, out_first = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--turn-instance-id", turn_id, "--no-global-sync", "--execute",
    ])
    assert rc_first == 1 and out_first.get("ok") is False, out_first
    succ_id = str(out_first["staged_replan_successor"]["todo_id"])

    # Reopen the existing successor before retrying the original Turn.
    _, deferred_before = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "list", "--goal-id", "loopx-turn-fixture", "--status", "deferred",
    ])
    prev_rev = str(deferred_before["authority_read"]["provider_revision"])
    rc_open, open_out = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "update", "--goal-id", "loopx-turn-fixture", "--todo-id", succ_id,
        "--role", "agent", "--agent-id", "codex-fixture",
        "--status", "open", "--clear-resume-when",
        "--reason", "Reopened before retrying original Turn.",
        "--update-operation-id", f"reopen-retry-{failure_mode}-{provider}",
        "--update-expected-provider-revision", prev_rev,
    ])
    assert rc_open == 0 and open_out.get("ok") is True, open_out

    real_add = getattr(writeback_mod, "_run_successor_add")

    def arm_read_failure_after_reacquiring_existing_id(*args: Any, **kwargs: Any) -> dict[str, Any]:
        created = cast(dict[str, Any], real_add(*args, **kwargs))
        if not kwargs.get("dry_run") and (created.get("already_exists") or created.get("status") in {"recovered", "replayed"}):
            if failure_mode == "lost_add_reply_and_reads_unavailable":
                state["remaining_read_failures"] = 10
                raise OSError("simulated retry status read I/O error")
            if failure_mode == "lost_add_reply_then_cleanup_defers":
                raise OSError("simulated retry status read I/O error")
            state["remaining_read_failures"] = (
                1 if failure_mode == "one_shot_lookup"
                else 2 if failure_mode == "lookup_and_defer_fail_then_read_open"
                else 10
            )
        return created

    def flaky_retry_reads(**kwargs: Any) -> dict[str, Any]:
        if state["remaining_read_failures"] > 0:
            state["remaining_read_failures"] -= 1
            raise OSError("simulated retry status read I/O error")
        return cast(dict[str, Any], real_list_todos(**kwargs))

    monkeypatch.setattr(writeback_mod, "_run_successor_add", arm_read_failure_after_reacquiring_existing_id)
    monkeypatch.setattr(writeback_mod, "list_goal_todos", flaky_retry_reads)

    rc_retry, out_retry = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--resume-turn-instance-id", turn_id, "--no-global-sync", "--execute",
    ])
    state["remaining_read_failures"] = 0
    assert rc_retry == 1 and out_retry.get("ok") is False, out_retry
    assert "simulated retry status read I/O error" in str(out_retry.get("error") or ""), out_retry

    staged_meta = out_retry.get("staged_replan_successor")
    assert isinstance(staged_meta, dict), out_retry
    assert staged_meta.get("todo_id") == succ_id, staged_meta

    if failure_mode in ("one_shot_lookup", "lost_add_reply_then_cleanup_defers"):
        assert staged_meta.get("status") == "deferred", staged_meta
        assert "cleanup_pending" not in staged_meta, staged_meta
        assert "cleanup_diagnostics" not in out_retry, out_retry
        _, def_list = _cli_json([
            "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
            "todo", "list", "--goal-id", "loopx-turn-fixture", "--status", "deferred",
        ])
        assert any(t["todo_id"] == succ_id and t["status"] == "deferred" for t in def_list["todos"])
    elif failure_mode == "lookup_and_defer_fail_then_read_open":
        assert staged_meta.get("status") == "open", staged_meta
        assert staged_meta.get("cleanup_pending") is True, staged_meta
        diag = out_retry.get("cleanup_diagnostics")
        assert isinstance(diag, dict) and diag.get("todo_id") == succ_id and diag.get("current_status") == "open", diag
        _, open_list = _cli_json([
            "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
            "todo", "list", "--goal-id", "loopx-turn-fixture", "--status", "open",
        ])
        assert any(t["todo_id"] == succ_id and t["status"] == "open" for t in open_list["todos"])
    else:
        assert staged_meta.get("cleanup_pending") is True, staged_meta
        assert "status" not in staged_meta, staged_meta
        diag = out_retry.get("cleanup_diagnostics")
        assert isinstance(diag, dict) and diag.get("todo_id") == succ_id and "current_status" not in diag, diag
        _, open_list = _cli_json([
            "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
            "todo", "list", "--goal-id", "loopx-turn-fixture", "--status", "open",
        ])
        assert any(t["todo_id"] == succ_id and t["status"] == "open" for t in open_list["todos"])


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_first_attempt_add_failure_before_creation_does_not_claim_created_or_deferred_when_reads_confirm_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    """If _run_successor_add fails before creating the Todo and store reads work, do not claim staged_replan_successor was created."""
    from loopx.cli_commands import turn_todo_writeback as writeback_mod

    _project, runtime, registry, host_project = _setup_hard_lease_outcome_fixture(
        tmp_path, provider=provider, handoff_mode="hard_lease",
    )
    _run_initial_turn(
        monkeypatch, runtime=runtime, registry=registry,
        host_project=host_project, result_kind="validated_completion",
    )

    real_add = getattr(writeback_mod, "_run_successor_add")

    def fail_before_creating(*args: Any, **kwargs: Any) -> dict[str, Any]:
        if not kwargs.get("dry_run"):
            raise OSError("add failed before writing successor")
        return cast(dict[str, Any], real_add(*args, **kwargs))

    monkeypatch.setattr(writeback_mod, "_run_successor_add", fail_before_creating)
    _patch_codex_cli_host(
        monkeypatch,
        lambda req, _p, _s: {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": req["turn_key"],
            "result_kind": "replan_required",
            "completed_phases": ["host_execute", "typed_result"],
            "classification": "replan_successor",
            "recommended_action": "Execute follow-up.",
            "next_action": "Execute follow-up.",
            "delivery_batch_scale": "implementation",
            "delivery_outcome": "outcome_progress",
            "path_delta_mode": "unchanged",
            "vision_unchanged_reason": "Same path.",
            "agent_vision_json": "",
            "progress_observation_json": "",
            "replan_successor_json": json.dumps({
                "schema_version": "turn_replan_successor_v0",
                "mode": "create_successor",
                "text": "Follow-up aborted before add writes",
                "priority": "P1",
                "action_kind": "implement",
                "target_key": "abort-before-add",
            }),
            "summary": "Stage successor.",
            "work_evidence": ["artifact:plan"],
            "validation_evidence": ["check:plan"],
        },
    )

    rc_fail, out_fail = _cli_json([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--project", str(host_project),
        "--turn-instance-id", f"abort-before-add-{provider}", "--no-global-sync", "--execute",
    ])
    assert rc_fail == 1 and out_fail.get("ok") is False, out_fail
    assert "add failed before writing successor" in str(out_fail.get("error") or ""), out_fail
    assert "staged_replan_successor" not in out_fail, out_fail
    assert "cleanup_diagnostics" not in out_fail, out_fail
