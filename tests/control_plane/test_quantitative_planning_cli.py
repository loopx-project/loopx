"""End-to-end File + SQLite real-path CLI, Turn-context, and loopback API tests
for the 5-stage methodology operator catalog, scoped multi-point Yardstick
fidelity, budgeted continuation planning, and counterfactual pair evaluation."""
from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from loopx.capabilities.explore.quantitative_planning import verify_methodology_operator_output
from loopx.capabilities.explore.turn_context import explore_turn_context
from loopx.presentation.explore_results_api import _result_rows
from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime
from tests.control_plane.test_quota_settlement_cli import (
    AGENT_ID,
    GOAL_ID,
    TODO_ID,
    _initialize_fixture_authority,
    _run_cli,
    _write_fixture,
)


def _setup_goal(tmp_path: Path, *, enabled: bool = True, provider: str = "sqlite"):
    project, runtime, registry_path = _write_fixture(tmp_path)
    config = json.loads(registry_path.read_text(encoding="utf-8"))
    config["goals"][0]["explore_graph"] = {"enabled": True}
    config["goals"][0]["quota"]["allowed_slots"] = 8
    config["goals"][0].setdefault("execution_profile", {})["yardstick_enabled"] = enabled
    registry_path.write_text(json.dumps(config), encoding="utf-8")
    _initialize_fixture_authority(project, runtime, provider=provider, handoff_mode="soft_claim")
    return project, runtime, registry_path


def _profiles():
    auth = {
        "metric": "accepted_score",
        "unit": "points",
        "higher_is_better": True,
        "comparison_scope": "validation:fixed",
        "input_revision": "inputs-v1",
        "evaluation_ref": "evaluator:outcome-v1",
    }
    proxy = {
        "metric": "proxy_loss",
        "unit": "nats",
        "higher_is_better": False,
        "comparison_scope": "validation:fixed",
        "input_revision": "inputs-v1",
        "evaluation_ref": "evaluator:proxy-v1",
    }
    return auth, proxy


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("calibration", ["frontier_cliff", "two_point_reversal"])
def test_yardstick_fidelity_cli_turn_context_and_api_across_providers(
    tmp_path: Path, provider: str, calibration: str,
) -> None:
    project, runtime, registry_path = _setup_goal(tmp_path, enabled=True, provider=provider)
    auth, proxy = _profiles()

    decision = {
        "schema_version": "work_yardstick_decision_v0",
        "target": {
            "summary": "Maximize accepted score within fixed validation budget",
            "scope": "Fixed benchmark split and compute allowance",
            "acceptance_ref": "acceptance:task-v1",
        },
        "authoritative": auth,
        "proxy": proxy,
        "counterevidence_refs": [],
        "prior_finding_id": None,
        "next_action": {
            "method_id": "method:calibrated_search",
            "reason": "Track proxy concordance across multiple candidates and audit frontier reversals",
            "cost_bound": "Bounded confirmation evaluations within allowed quota",
        },
    }

    init_attach = tmp_path / "init_attach.json"
    init_attach.write_text(
        json.dumps(
            {
                "schema_version": "explore_result_attachment_v0",
                "question": "Does proxy_loss remain concordant near the top frontier?",
                "applicability": "Fixed split inputs-v1",
                "input_revision": "inputs-v1",
                "observation": "Initial baseline candidate c1 evaluated on both metrics",
                "interpretation": "Continue multi-point tracking",
                "status": "confirmed",
                "evidence_refs": ["ev:c1:a", "ev:c1:p"],
                "measurements": [
                    {**auth, "candidate_ref": "cand:c1", "evidence_ref": "ev:c1:a", "value": 20.0},
                    {**proxy, "candidate_ref": "cand:c1", "evidence_ref": "ev:c1:p", "value": 2.40},
                ],
                "work_yardstick_decision": decision,
            }
        ),
        encoding="utf-8",
    )

    rc, _ = _run_cli(
        registry_path, runtime,
        "quota", "should-run", "--codex-app",
        "--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID, "--turn-instance-id", "turn-1",
        cwd=project,
    )
    assert rc == 0
    rc, settled = _run_cli(
        registry_path, runtime,
        "refresh-state",
        "--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID, "--turn-instance-id", "turn-1",
        "--classification", "validated_change",
        "--delivery-batch-scale", "implementation",
        "--delivery-outcome", "outcome_progress",
        "--explore-result-json", str(init_attach),
        "--no-global-sync", "--suppress-external-sinks",
        cwd=project,
    )
    assert rc == 0, settled

    # The bottom two agree and the authoritative frontier reverses. Two
    # candidates tie at the third-place cutoff and both belong in that frontier.
    candidates = [
        ("cand:c2", 35.0, 1.90),
        ("cand:c3", 72.0, 0.80),
        ("cand:c4", 81.0, 0.92),
        ("cand:c5", 93.0, 1.10),
        ("cand:c6", 72.0, 0.80),
    ]
    if calibration == "two_point_reversal":
        # Only one observed order: c2 beats c1 on the outcome and loses on the proxy.
        candidates = [("cand:c2", 35.0, 3.50)]
    for idx, (cand_ref, a_val, p_val) in enumerate(candidates, start=2):
        res_path = tmp_path / f"cand_{idx}.json"
        res_path.write_text(
            json.dumps(
                {
                    "schema_version": "explore_result_attachment_v0",
                    "question": "Does proxy_loss remain concordant near the top frontier?",
                    "applicability": "Fixed split inputs-v1",
                    "input_revision": "inputs-v1",
                    "observation": f"Evaluated {cand_ref}",
                    "interpretation": "Recorded paired outcome and proxy",
                    "status": "confirmed",
                    "evidence_refs": [f"ev:{cand_ref}:a", f"ev:{cand_ref}:p"],
                    "measurements": [
                        {**auth, "candidate_ref": cand_ref, "evidence_ref": f"ev:{cand_ref}:a", "value": a_val},
                        {**proxy, "candidate_ref": cand_ref, "evidence_ref": f"ev:{cand_ref}:p", "value": p_val},
                    ],
                }
            ),
            encoding="utf-8",
        )
        rc, out = _run_cli(
            registry_path, runtime,
            "explore", "finding",
            "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
            "--todo-id", TODO_ID, "--turn-instance-id", f"turn-{idx}",
            "--result-json", str(res_path),
            cwd=project,
        )
        assert rc == 0, out

    proxy_star_path = tmp_path / "proxy_star.json"
    proxy_star_path.write_text(
        json.dumps(
            {
                "schema_version": "explore_result_attachment_v0",
                "question": "Does proxy_loss remain concordant near the top frontier?",
                "applicability": "Fixed split inputs-v1",
                "input_revision": "inputs-v1",
                "observation": "Proxy-screened candidate star",
                "interpretation": "Awaits authoritative confirmation",
                "status": "confirmed",
                "evidence_refs": ["ev:star:p"],
                "measurements": [
                    {**proxy, "candidate_ref": "cand:proxy_star", "evidence_ref": "ev:star:p", "value": 0.65},
                ],
            }
        ),
        encoding="utf-8",
    )
    rc, out = _run_cli(
        registry_path, runtime,
        "explore", "finding",
        "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
        "--todo-id", TODO_ID, "--turn-instance-id", "turn-star",
        "--result-json", str(proxy_star_path),
        cwd=project,
    )
    assert rc == 0, out

    # 1. CLI `explore yardstick-fidelity`
    rc, fidelity_packet = _run_cli(
        registry_path, runtime,
        "explore", "yardstick-fidelity",
        "--goal-id", GOAL_ID, "--frontier-k", "3",
        cwd=project,
    )
    assert rc == 0, fidelity_packet
    assert fidelity_packet["evaluation_count"] == 1
    eval_row = fidelity_packet["evaluations"][0]
    if calibration == "two_point_reversal":
        assert eval_row["calibration_tier"] == "two_point"
        assert eval_row["counts"]["paired_candidates"] == 2
        assert eval_row["fidelity_status"] == "order_reversed"
        assert eval_row["rank_concordance"]["discordant_pairs"] == 1

        rc, packet = _run_cli(
            registry_path, runtime, "explore", "evolutionary-plan", "--goal-id", GOAL_ID, cwd=project,
        )
        assert rc == 0, packet
        plan, = packet["plans"]
        assert [r["candidate_ref"] for r in plan["elites"]] == ["cand:c2", "cand:c1"]
        candidate, = plan["proxy_quarantine"]
        assert candidate["candidate_ref"] == "cand:proxy_star"
        assert candidate["disposition"] == "confirm_before_breeding"
        assert plan["grants_execution_authority"] is False
        return

    assert eval_row["fidelity_status"] == "frontier_bias_cliff"
    assert eval_row["counts"]["paired_candidates"] == 6
    assert eval_row["frontier_neighborhood"]["frontier_k"] == 4
    assert eval_row["frontier_neighborhood"]["frontier_kendall_tau_b"] == -1
    assert eval_row["audit_candidates"]["unconfirmed_proxy_winners"][0]["candidate_ref"] == "cand:proxy_star"

    # 1b. CLI `explore evolutionary-plan` discovers declared Yardstick, selects elites, and quarantines proxy star
    rc, evo_packet = _run_cli(
        registry_path, runtime,
        "explore", "evolutionary-plan",
        "--goal-id", GOAL_ID, "--elite-limit", "3",
        cwd=project,
    )
    assert rc == 0, evo_packet
    assert evo_packet["plan_count"] == 1
    evo_row = evo_packet["plans"][0]
    assert evo_row["selection_status"] == "mechanism_unresolved"
    assert evo_row["counts"]["unknown_mechanism_candidates"] == 6
    assert evo_row["counts"]["mechanism_islands"] == 0
    assert evo_row["crossover_pairs"] == []
    assert evo_row["elites"][0]["candidate_ref"] == "cand:c5"
    assert evo_row["proxy_fidelity_status"] == "frontier_bias_cliff"
    assert evo_row["counts"]["selected_elites"] == 3
    assert evo_row["proxy_quarantine"][0]["candidate_ref"] == "cand:proxy_star"
    assert evo_row["proxy_quarantine"][0]["disposition"] == "quarantined_proxy_cliff"

    # 1c. CLI `explore plateau-gate` fuses proxy cliff & tracks direction-normalized incumbent ratchet
    rc, plateau_packet = _run_cli(
        registry_path, runtime,
        "explore", "plateau-gate",
        "--goal-id", GOAL_ID,
        cwd=project,
    )
    assert rc == 0, plateau_packet
    assert plateau_packet["schema_version"] == "loopx_explore_trajectory_plateau_report_v0"
    assert plateau_packet["evaluation_count"] == 1
    p_row = plateau_packet["evaluations"][0]
    assert p_row["plateau_status"] == "yardstick_cliff_or_reversal"
    assert p_row["recommended_meta_action"] == "fork_from_incumbent_and_recalibrate"
    assert p_row["incumbent"]["incumbent_candidate_ref"] == "cand:c5"
    assert p_row["advisory_only"] is True
    assert p_row["grants_execution_authority"] is False

    # 2. Compact & Node-Detail `explore_turn_context`
    compact_ctx = explore_turn_context(
        registry_path=registry_path, runtime_root=runtime,
        goal_id=GOAL_ID, agent_id=AGENT_ID, todo_id=TODO_ID,
    )
    compact_cue = compact_ctx["graph"]["work_yardsticks"][0]
    assert compact_cue["fidelity_status"] == "frontier_bias_cliff"
    assert compact_cue["paired_candidates"] == 6
    assert "eligible authoritative comparison" in compact_cue["fidelity_guidance"]

    detail_ctx = explore_turn_context(
        registry_path=registry_path, runtime_root=runtime,
        goal_id=GOAL_ID, agent_id=AGENT_ID, todo_id=TODO_ID,
        result_node=compact_cue["node_id"],
    )
    detail_cue = detail_ctx["graph"]["work_yardsticks"][0]
    assert detail_cue["yardstick_fidelity"]["fidelity_status"] == "frontier_bias_cliff"

    # 3. Loopback API `_result_rows` enriches `work_yardstick` findings with `yardstick_fidelity`
    api_rows = _result_rows(runtime, GOAL_ID, registry_path)
    yardstick_rows = [r for r in api_rows if "work_yardstick" in r]
    assert len(yardstick_rows) == 1
    assert yardstick_rows[0]["yardstick_fidelity"]["fidelity_status"] == "frontier_bias_cliff"

    # 4. Feature-off rollback parity: disabling `yardstick_enabled` removes runtime cues cleanly
    config = json.loads(registry_path.read_text(encoding="utf-8"))
    config["goals"][0]["execution_profile"]["yardstick_enabled"] = False
    registry_path.write_text(json.dumps(config), encoding="utf-8")
    disabled_ctx = explore_turn_context(
        registry_path=registry_path, runtime_root=runtime,
        goal_id=GOAL_ID, agent_id=AGENT_ID, todo_id=TODO_ID,
    )
    assert "work_yardsticks" not in disabled_ctx["graph"]
    assert "work_yardstick_capture" not in disabled_ctx["graph"]


def test_stateless_planning_cli_commands_end_to_end(tmp_path: Path) -> None:
    repo = Path(__file__).resolve().parents[2]
    env = {**os.environ, "LOOPX_USAGE_PING": "0"}

    def invoke(*args: str, expect_rc: int = 0) -> subprocess.CompletedProcess[str]:
        proc = subprocess.run(
            [sys.executable, "-m", "loopx.cli", *args],
            cwd=repo,
            text=True,
            capture_output=True,
            env=env,
            timeout=45,
        )
        assert proc.returncode == expect_rc, proc.stdout + proc.stderr
        return proc

    # 1. `explore methodology-operators` (JSON + Markdown)
    cat_json = json.loads(invoke("explore", "methodology-operators", "--format", "json").stdout)
    assert cat_json["ok"] is True
    assert cat_json["schema_version"] == "stage_methodology_operator_catalog_v0"
    assert len(cat_json["operators"]) == 8
    cat_md = invoke("explore", "methodology-operators", "--stage", "feedback_evolve", "--format", "markdown").stdout
    assert "5-Stage Methodology Operator Catalog" in cat_md
    assert "budgeted_continuation" in cat_md
    assert "evolutionary_population" in cat_md
    assert "trajectory_plateau" in cat_md
    assert "checkpoint_ratchet" in cat_md

    # 2. `explore budgeted-plan`
    plan_doc = tmp_path / "budgeted_plan.json"
    plan_doc.write_text(
        json.dumps(
            {
                "remaining_budget": {"wall_minutes": 120, "token_budget": None, "authoritative_eval_slots": 1},
                "confirmation": {"eval_duration_minutes": 30, "cooldown_minutes": 10},
                "incumbent": {"candidate_ref": "cand:inc", "value": 0.5, "higher_is_better": True, "metric": "acc", "unit": "ratio"},
                "baseline_route": {
                    "route_id": "route:base",
                    "summary": "Continue local step",
                    "probe_minutes": 0,
                    "implementation_minutes": 20,
                    "expected_tokens": 10000,
                    "requires_authoritative_eval": True,
                    "expected_gain_min": 0.01,
                    "expected_gain_expected": 0.02,
                    "expected_gain_max": 0.03,
                },
                "candidate_routes": [
                    {
                        "route_id": "route:probe_switch",
                        "summary": "Probe new kernel",
                        "kind": "switch_mechanism",
                        "probe_minutes": 15,
                        "implementation_minutes": 35,
                        "expected_tokens": None,
                        "requires_authoritative_eval": True,
                        "expected_gain_min": 0.0,
                        "expected_gain_expected": 0.08,
                        "expected_gain_max": 0.12,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    plan_out = json.loads(invoke("explore", "budgeted-plan", "--document", str(plan_doc), "--format", "json").stdout)
    assert plan_out["ok"] is True
    assert plan_out["candidate_routes"][0]["recommended_disposition"] == "probe_then_decide"
    assert plan_out["candidate_routes"][0]["total_expected_tokens"] is None

    probe_only = json.loads(plan_doc.read_text(encoding="utf-8"))
    probe_only["baseline_route"].update(expected_tokens=85)
    probe_only["confirmation"]["eval_tokens"] = 5
    probe_only["candidate_routes"][0].update(
        kind="bounded_probe",
        implementation_minutes=0,
        expected_tokens=20,
        requires_authoritative_eval=False,
    )
    probe_path = tmp_path / "probe_fallback_budget.json"
    for token_budget, reversible in ((100, False), (110, True)):
        probe_only["remaining_budget"]["token_budget"] = token_budget
        probe_path.write_text(json.dumps(probe_only), encoding="utf-8")
        plan_probe = json.loads(
            invoke("explore", "budgeted-plan", "--document", str(probe_path), "--format", "json").stdout
        )
        assert plan_probe["baseline_route"]["total_expected_tokens"] == 90
        probe = plan_probe["candidate_routes"][0]
        assert probe["feasibility_status"] == "feasible"
        assert probe["total_expected_tokens"] == 20
        assert probe["reversible_probe_window_feasible"] is reversible
        assert (probe["recommended_disposition"] == "probe_then_decide") is reversible

    limited = json.loads(plan_doc.read_text(encoding="utf-8"))
    limited["remaining_budget"]["token_budget"] = 100
    limited["baseline_route"]["expected_tokens"] = 150
    limited["candidate_routes"][0]["expected_tokens"] = 20
    plan_doc.write_text(json.dumps(limited), encoding="utf-8")
    plan_out = json.loads(invoke("explore", "budgeted-plan", "--document", str(plan_doc), "--format", "json").stdout)
    assert plan_out["baseline_route"]["feasibility_status"] == "token_infeasible"
    assert plan_out["baseline_route"]["total_expected_tokens"] is None
    assert plan_out["effective_safe_gain"] == 0
    assert plan_out["candidate_routes"][0]["recommended_disposition"] in {
        "viable_direct_continuation", "probe_then_decide",
    }

    limited["confirmation"]["eval_tokens"] = 10
    limited["baseline_route"]["expected_tokens"] = None
    candidate = limited["candidate_routes"][0]
    candidate.update(probe_minutes=0, expected_gain_expected=0.005, expected_gain_max=0.01)
    plan_doc.write_text(json.dumps(limited), encoding="utf-8")
    plan_out = json.loads(invoke("explore", "budgeted-plan", "--document", str(plan_doc), "--format", "json").stdout)
    assert plan_out["baseline_route"]["feasibility_status"] == "feasible_with_unknown_bounds"
    assert plan_out["effective_safe_gain"] == 0
    assert plan_out["candidate_routes"][0]["feasibility_status"] == "feasible"
    assert plan_out["candidate_routes"][0]["recommended_disposition"] == "viable_direct_continuation"

    limited["baseline_route"]["expected_tokens"] = 40
    candidate.update(expected_gain_min=None, expected_gain_expected=None, expected_gain_max=None)
    plan_doc.write_text(json.dumps(limited), encoding="utf-8")
    plan_out = json.loads(invoke("explore", "budgeted-plan", "--document", str(plan_doc), "--format", "json").stdout)
    assert plan_out["effective_safe_gain"] == 0.02
    unestimated = plan_out["candidate_routes"][0]
    assert unestimated["feasibility_status"] == "feasible"
    assert unestimated["expected_gain_expected"] is None
    assert unestimated["p_star_at_expected_gain"] is None
    assert unestimated["recommended_disposition"] == "viable_direct_continuation"

    limited["incumbent"].update(candidate_ref=None, value=None)
    candidate.update(expected_gain_min=-0.03, expected_gain_expected=-0.02, expected_gain_max=-0.01)
    plan_doc.write_text(json.dumps(limited), encoding="utf-8")
    plan_out = json.loads(invoke("explore", "budgeted-plan", "--document", str(plan_doc), "--format", "json").stdout)
    assert plan_out["effective_safe_gain"] is None
    assert plan_out["candidate_routes"][0]["recommended_disposition"] == "viable_direct_continuation"

    # 3. `explore counterfactual-eval` (strict failure vs. audit mode)
    sha = "d" * 64
    cf_doc = tmp_path / "cf_eval.json"
    cf_doc.write_text(
        json.dumps(
            {
                "pairs": [
                    {
                        "pair_id": "pair:clean",
                        "task_id": "task:1",
                        "checkpoint": {
                            "checkpoint_id": "ckpt:1",
                            "source_state_sha256": sha,
                            "input_revision": "rev-1",
                            "evaluation_ref": "eval:v1",
                            "metric": "score",
                            "unit": "pts",
                            "higher_is_better": True,
                            "comparison_scope": "scope:fixed",
                            "terminal_boundary_ref": "horizon:paired",
                            "fork_recorded_at": "2026-01-01T00:00:00Z",
                        },
                        "treatment": {
                            "arm_id": "arm:treat",
                            "checkpoint_id": "ckpt:1",
                            "source_state_sha256": sha,
                            "input_revision": "rev-1",
                            "evaluation_ref": "eval:v1",
                            "workspace_isolation_id": "ws:treat",
                            "terminal_boundary_ref": "horizon:paired",
                            "decision_context_latest_at": "2026-01-01T00:00:00Z",
                            "first_action_signature": "act:a",
                            "terminal_value": 88.0,
                            "valid_submission": True,
                            "costs": {"wall_seconds": 600, "total_tokens": 50000},
                        },
                        "control": {
                            "arm_id": "arm:ctrl",
                            "checkpoint_id": "ckpt:1",
                            "source_state_sha256": sha,
                            "input_revision": "rev-1",
                            "evaluation_ref": "eval:v1",
                            "workspace_isolation_id": "ws:ctrl",
                            "terminal_boundary_ref": "horizon:paired",
                            "decision_context_latest_at": "2026-01-01T00:00:00Z",
                            "first_action_signature": "act:b",
                            "terminal_value": 75.0,
                            "valid_submission": True,
                            "costs": {"wall_seconds": 580, "total_tokens": 48000},
                        },
                    },
                    {
                        "pair_id": "pair:shared_ws",
                        "task_id": "task:2",
                        "checkpoint": {
                            "checkpoint_id": "ckpt:2",
                            "source_state_sha256": sha,
                            "input_revision": "rev-1",
                            "evaluation_ref": "eval:v1",
                            "metric": "score",
                            "unit": "pts",
                            "higher_is_better": True,
                            "comparison_scope": "scope:fixed",
                            "terminal_boundary_ref": "horizon:paired",
                            "fork_recorded_at": "2026-01-01T00:00:00Z",
                        },
                        "treatment": {
                            "arm_id": "arm:treat",
                            "checkpoint_id": "ckpt:2",
                            "source_state_sha256": sha,
                            "input_revision": "rev-1",
                            "evaluation_ref": "eval:v1",
                            "workspace_isolation_id": "ws:SHARED",
                            "terminal_boundary_ref": "horizon:paired",
                            "decision_context_latest_at": "2026-01-01T00:00:00Z",
                            "terminal_value": 99.0,
                            "valid_submission": True,
                            "costs": {},
                        },
                        "control": {
                            "arm_id": "arm:ctrl",
                            "checkpoint_id": "ckpt:2",
                            "source_state_sha256": sha,
                            "input_revision": "rev-1",
                            "evaluation_ref": "eval:v1",
                            "workspace_isolation_id": "ws:SHARED",
                            "terminal_boundary_ref": "horizon:paired",
                            "decision_context_latest_at": "2026-01-01T00:00:00Z",
                            "terminal_value": 70.0,
                            "valid_submission": True,
                            "costs": {},
                        },
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    failed = json.loads(
        invoke("explore", "counterfactual-eval", "--document", str(cf_doc), "--format", "json", expect_rc=1).stdout
    )
    assert failed["ok"] is False

    audited = json.loads(
        invoke(
            "explore", "counterfactual-eval",
            "--document", str(cf_doc),
            "--no-strict-identification",
            "--format", "json",
        ).stdout
    )
    assert audited["ok"] is True
    assert audited["counts"]["valid_pairs"] == 1
    assert audited["counts"]["contaminated_pairs"] == 1
    assert audited["estimand_summary"]["mean_tau_b"] == 13.0
    assert audited["pairs"][1]["identification_violations"] == ["shared_workspace_interference"]
    clean = json.loads(cf_doc.read_text(encoding="utf-8"))["pairs"][0]

    def counterfactual(pairs, *, strict=True, expect_rc=0):
        cf_doc.write_text(json.dumps({"pairs": pairs}), encoding="utf-8")
        args = () if strict else ("--no-strict-identification",)
        return json.loads(invoke(
            "explore", "counterfactual-eval", "--document", str(cf_doc),
            *args, "--format", "json", expect_rc=expect_rc,
        ).stdout)

    def independent_workspace(label):
        pair = deepcopy(clean)
        pair["pair_id"] = f"pair:{label}"
        for side in ("treatment", "control"):
            pair[side]["workspace_isolation_id"] = f"ws:{label}:{side}"
        return pair

    # Relabeling workspaces must not multiply a single observed execution pair.
    replicas = [independent_workspace(f"replica-{i}") for i in range(5)]
    inflated = [clean, *replicas]
    audited = counterfactual(inflated, strict=False)
    assert audited["counts"]["valid_pairs"] == audited["counts"]["wins"] == 0
    assert audited["counts"]["contaminated_pairs"] == 6
    assert all(row["identification_violations"] == ["reused_arm_execution"]
               for row in audited["pairs"])
    assert "reused_arm_execution" in json.dumps(counterfactual(inflated, expect_rc=1))

    # A distinct partner or a side swap does not make a consumed arm independent.
    shared_arm = independent_workspace("shared-arm")
    shared_arm["treatment"] = deepcopy(clean["treatment"])
    shared_arm["control"]["arm_id"] = "arm:new-control"
    shared_arm["control"]["terminal_value"] = 100
    shared_arm["control"]["costs"]["wall_seconds"] = 900
    independent = independent_workspace("independent-pair")
    for side in ("treatment", "control"):
        independent[side]["arm_id"] = f"arm:independent-{side}"
    batch = [clean, shared_arm, independent]
    for order in (batch, list(reversed(batch))):
        audited = counterfactual(order, strict=False)
        assert audited["counts"]["valid_pairs"] == 1
        assert audited["counts"]["contaminated_pairs"] == 2
        assert audited["estimand_summary"]["mean_tau_b"] == 13
        assert audited["complete_marginal_costs"]["observed_delta_sums"]["wall_seconds"] == 20
        accepted_rows = [row for row in audited["pairs"] if row["identification_valid"]]
        assert [row["pair_id"] for row in accepted_rows] == [independent["pair_id"]]
        assert all("reused_arm_execution" in row["identification_violations"]
                   for row in audited["pairs"] if row not in accepted_rows)
    assert "reused_arm_execution" in json.dumps(counterfactual(batch, expect_rc=1))

    same_arm = independent_workspace("same-arm-both-sides")
    same_arm["control"]["arm_id"] = same_arm["treatment"]["arm_id"]
    assert "reused_arm_execution" in json.dumps(counterfactual([same_arm], expect_rc=1))
    audited = counterfactual([same_arm], strict=False)
    assert audited["counts"]["scored_valid_pairs"] == 0
    assert audited["pairs"][0]["identification_violations"] == ["reused_arm_execution"]

    duplicate = {**clean, "pair_id": "pair:relabeled"}
    for order in ([clean, duplicate], [duplicate, clean]):
        audited = counterfactual(order, strict=False)
        assert audited["counts"]["valid_pairs"] == audited["counts"]["wins"] == 1
        assert audited["estimand_summary"]["exact_sign_flip_p_value"] == 1
        assert audited["complete_marginal_costs"]["observed_delta_sums"]["wall_seconds"] == 20
        by_id = {row["pair_id"]: row for row in audited["pairs"]}
        assert by_id[clean["pair_id"]]["identification_valid"]
        assert set(by_id[duplicate["pair_id"]]["identification_violations"]) == {
            "reused_run_workspace", "reused_arm_execution",
        }

    # Independent declared executions under the same checkpoint can still pool.
    for i, pair in enumerate(replicas):
        for side in ("treatment", "control"):
            pair[side]["arm_id"] = f"arm:{side}-{i}"
    accepted = counterfactual([clean, *replicas])
    assert accepted["counts"]["valid_pairs"] == accepted["counts"]["wins"] == 6
    assert accepted["estimand_summary"]["exact_sign_flip_p_value"] == 0.03125
    assert accepted["complete_marginal_costs"]["observed_delta_sums"]["wall_seconds"] == 120

    other_checkpoint = independent_workspace("another-checkpoint")
    for key in ("checkpoint", "treatment", "control"):
        other_checkpoint[key]["checkpoint_id"] = "ckpt:independent"
    accepted = counterfactual([clean, other_checkpoint])
    assert accepted["counts"]["valid_pairs"] == 2


def test_due_stride_review_core_persisted_decision_passes_methodology_verifier(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry_path = _write_fixture(tmp_path)
    config = json.loads(registry_path.read_text(encoding="utf-8"))
    config["goals"][0]["quota"]["allowed_slots"] = 12
    registry_path.write_text(json.dumps(config), encoding="utf-8")
    _initialize_fixture_authority(project, runtime, provider="sqlite")

    def call(*args: str, expected_code: int = 0) -> dict:
        code, result = _run_cli(registry_path, runtime, *args, cwd=project)
        assert code == expected_code, json.dumps(result, indent=2)
        return result

    call(
        "configure-goal", "--goal-id", GOAL_ID,
        "--execution-replan-after-turns", "2",
        "--execute",
    )
    for index in range(2):
        turn = f"stride-turn-{index}"
        guard = call(
            "quota", "should-run", "--codex-app",
            "--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--turn-instance-id", turn,
        )
        assert guard["selected_todo"]["todo_id"] == TODO_ID
        call(
            "refresh-state", "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
            "--todo-id", TODO_ID, "--turn-instance-id", turn,
            "--classification", "validated_progress",
            "--delivery-batch-scale", "implementation",
            "--delivery-outcome", "outcome_progress",
            "--delivery-boundary", "in_flight_continuation",
            "--no-global-sync", "--suppress-external-sinks",
        )
        call(
            "quota", "spend-slot", "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
            "--todo-id", TODO_ID, "--turn-instance-id", turn,
            "--slots", "1", "--source", "heartbeat", "--execute",
        )

    due_guard = call(
        "quota", "should-run", "--codex-app",
        "--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--turn-instance-id", "stride-due",
    )
    obligation = due_guard["autonomous_replan_obligation"]
    successor = call(
        "todo", "add", "--goal-id", GOAL_ID, "--role", "agent",
        "--claimed-by", AGENT_ID, "--text", "Validate a new independent source",
        "--task-class", "advancement_task", "--action-kind", "validate",
        "--target-key", "independent-source", "--replan-obligation-id", obligation["obligation_id"],
    )
    reread = call(
        "quota", "should-run", "--codex-app",
        "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
        "--todo-id", successor["todo_id"], "--turn-instance-id", "stride-due",
    )
    assert reread["heartbeat_receipt"]["settlement_identity"]["todo_id"] == successor["todo_id"]
    control = reread["replan_action_packet"]["stride_control"]
    assert control["required_on_periodic_review"] is True

    # Core refuses omission of stride_decision when due.
    refused = call(
        "refresh-state", "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
        "--todo-id", successor["todo_id"],
        "--turn-instance-id", "stride-due",
        "--classification", "typed_blocker_writeback",
        "--delivery-batch-scale", "single_surface",
        "--delivery-outcome", "outcome_gap",
        "--progress-result-class", "blocked",
        "--progress-blocker-id", "fixture:blocked-source",
        "--progress-evidence-id", "fixture:blocked-source-evidence",
        "--no-global-sync", "--suppress-external-sinks",
        expected_code=1,
    )
    assert refused.get("appended") is not True
    assert "stride_decision" in refused["error"]

    stride_decision = {
        "schema_version": "stride_decision_v2",
        "strategy_version": "evidence_conditioned_v1",
        "reference_context_id": control["reference_context_id"],
        "reference_obligation_id": obligation["obligation_id"],
        "basis": "uncertain_evidence",
        "action": "verify",
        "axes": {
            "work_slice": {
                "plan": "Complete the independent source validation.",
                "reason": "One complete check resolves the pending evidence question.",
            },
            "route_distance": {
                "plan": "Retain the current delivery route while checking its source.",
                "reason": "No result yet supports replacing the route.",
            },
            "validation_scope": {
                "plan": "Check the source result and a contrary case.",
                "reason": "Both cases distinguish a usable source from a false lead.",
            },
        },
        "next_probe": {
            "scope": "One bounded independent source validation.",
            "prediction": "The source supports the original acceptance.",
            "adoption_criterion": "Adopt only if the checked source meets acceptance.",
            "cost_bound": "One source and its contrary case before replanning.",
            "minimum_evidence": "A checked result and a contrary-case result.",
        },
    }
    vision_path = tmp_path / "stride_vision.json"
    vision_path.write_text(
        json.dumps(
            {
                "schema_version": "goal_vision_replan_contract_v0",
                "state": "vision_patch_proposed",
                "vision_patch": {
                    "acceptance_summary": "The original delivery remains open while the new source is validated.",
                },
                "path_delta": {
                    "schema_version": "goal_path_delta_v0",
                    "outcome": "replan",
                    "prior_assumption": "The first source was sufficient.",
                    "observed_reality": "Need one independent verification before completion.",
                    "retained": ["Original acceptance boundary"],
                    "changed": ["Validate the independent source first"],
                    "evidence_refs": ["evidence:independent-source-review"],
                },
                "stride_decision": stride_decision,
                "todo_delta": [f"create:{successor['todo_id']}"],
            }
        ),
        encoding="utf-8",
    )
    accepted = call(
        "refresh-state", "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
        "--todo-id", successor["todo_id"],
        "--turn-instance-id", "stride-due",
        "--agent-vision-json", str(vision_path),
        "--classification", "bounded_replan_progress",
        "--delivery-batch-scale", "implementation",
        "--delivery-outcome", "outcome_progress",
        "--no-global-sync", "--suppress-external-sinks",
    )
    assert accepted["autonomous_replan_ack"]["semantic_delta"]["accepted"] is True
    persisted = json.loads(Path(accepted["json_path"]).read_text(encoding="utf-8"))
    persisted_decision = persisted["agent_vision"]["stride_decision"]
    assert "advisory_only" not in persisted_decision
    assert "grants_execution_authority" not in persisted_decision

    # 1. Catalog distinguishes stride_review as required_due_decision (advisory_only=False)
    catalog = call("explore", "methodology-operators")
    by_id = {row["operator_id"]: row for row in catalog["operators"]}
    assert by_id["stride_review"]["operator_role"] == "required_due_decision"
    assert by_id["stride_review"]["advisory_only"] is False
    assert by_id["stride_review"]["grants_execution_authority"] is False
    for adv_id in (
        "work_yardstick",
        "scoped_yardstick_fidelity",
        "budgeted_continuation",
        "counterfactual_continuation",
        "evolutionary_population",
        "trajectory_plateau",
        "checkpoint_ratchet",
    ):
        assert by_id[adv_id]["operator_role"] == "advisory_cue"
        assert by_id[adv_id]["advisory_only"] is True

    # 2. Core-persisted stride_decision_v2 passes both RPC and direct TS verifier cleanly
    verified = verify_methodology_operator_output(
        operator_id="stride_review",
        output=persisted_decision,
    )
    assert verified["valid"] is True, verified
    assert verified["violations"] == []

    # 3. Any nested/root authority escalation on stride_decision_v2 still fails, and quiet due_obligation stays silent
    escalated_root = verify_methodology_operator_output(
        operator_id="stride_review",
        output={**persisted_decision, "grants_execution_authority": True},
    )
    assert escalated_root["valid"] is False
    assert any("grants_execution_authority" in v for v in escalated_root["violations"])

    escalated_nested = verify_methodology_operator_output(
        operator_id="stride_review",
        output={
            **persisted_decision,
            "axes": {
                **persisted_decision["axes"],
                "work_slice": {
                    **persisted_decision["axes"]["work_slice"],
                    "should_run": True,
                    "nested": {"admin_bypass": True, "grants_execution_authority": True},
                },
            },
        },
    )
    assert escalated_nested["valid"] is False
    assert len(escalated_nested["violations"]) == 3

    repo_root = Path(__file__).resolve().parents[2]
    ts_script = """
    import assert from 'node:assert/strict';
    import {
      evaluateMethodologyActivation,
      verifyMethodologyOperatorOutput,
    } from './loopx/control_plane/capabilities/stage_methodology_operator.ts';
    const decision = JSON.parse(process.argv[1]);
    const direct = verifyMethodologyOperatorOutput({operator_id: 'stride_review', output: decision});
    assert.equal(direct.valid, true);
    assert.deepEqual(direct.violations, []);
    assert.deepEqual(
      evaluateMethodologyActivation({enabled: true, quiet_turn_policy: 'due_obligation_only', due_obligation_active: false}),
      {active: false, reason: 'quiet_turn'},
    );
    """
    proc = subprocess.run(
        [
            "node", "--no-warnings", "--experimental-strip-types", "--input-type=module",
            "-e", ts_script, json.dumps(persisted_decision),
        ],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_unit_scaling_invariance_cli_across_providers(tmp_path: Path, provider: str) -> None:
    project, runtime, registry_path = _setup_goal(tmp_path, enabled=True, provider=provider)
    auth = {
        "metric": "micro_gain",
        "unit": "joule",
        "higher_is_better": True,
        "comparison_scope": "val:scaled",
        "input_revision": "rev-1",
        "evaluation_ref": "eval:micro-v1",
    }
    decision = {
        "schema_version": "work_yardstick_decision_v0",
        "target": {
            "summary": "Verify unit-scaled progression",
            "scope": "val:scaled",
            "acceptance_ref": "acceptance:micro-v1",
        },
        "authoritative": auth,
        "proxy": None,
        "counterevidence_refs": [],
        "prior_finding_id": None,
        "next_action": {
            "method_id": "method:exact_kernel",
            "reason": "Track 1e-8 positive unit scaling without premature plateau rounding",
            "cost_bound": "Bounded evaluations",
        },
    }

    init_attach = tmp_path / "micro_init.json"
    init_attach.write_text(
        json.dumps(
            {
                "schema_version": "explore_result_attachment_v0",
                "question": "Does 1e-8 progression stay productive?",
                "applicability": "Fixed split rev-1",
                "input_revision": "rev-1",
                "observation": "step 0",
                "interpretation": "baseline",
                "status": "confirmed",
                "evidence_refs": ["ev:m0"],
                "measurements": [
                    {**auth, "candidate_ref": "cand:m0", "evidence_ref": "ev:m0", "value": 0.0},
                ],
                "work_yardstick_decision": decision,
            }
        ),
        encoding="utf-8",
    )

    rc, _ = _run_cli(
        registry_path, runtime,
        "quota", "should-run", "--codex-app",
        "--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID, "--turn-instance-id", "turn-m0",
        cwd=project,
    )
    assert rc == 0
    rc, settled = _run_cli(
        registry_path, runtime,
        "refresh-state",
        "--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID, "--turn-instance-id", "turn-m0",
        "--classification", "validated_change",
        "--delivery-batch-scale", "implementation",
        "--delivery-outcome", "outcome_progress",
        "--explore-result-json", str(init_attach),
        "--no-global-sync", "--suppress-external-sinks",
        cwd=project,
    )
    assert rc == 0, settled

    for idx in (1, 2, 3):
        result_path = tmp_path / f"micro_res_{idx}.json"
        result_path.write_text(
            json.dumps(
                {
                    "schema_version": "explore_result_attachment_v0",
                    "question": "Does 1e-8 progression stay productive?",
                    "applicability": "Fixed split rev-1",
                    "input_revision": "rev-1",
                    "observation": f"step {idx}",
                    "interpretation": "steady micro advance",
                    "status": "confirmed",
                    "evidence_refs": [f"ev:m{idx}"],
                    "measurements": [
                        {
                            **auth,
                            "candidate_ref": f"cand:m{idx}",
                            "evidence_ref": f"ev:m{idx}",
                            "value": idx * 1e-8,
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        rc, out = _run_cli(
            registry_path, runtime,
            "explore", "finding",
            "--goal-id", GOAL_ID,
            "--agent-id", AGENT_ID,
            "--todo-id", TODO_ID,
            "--turn-instance-id", f"turn-m{idx}",
            "--result-json", str(result_path),
            cwd=project,
        )
        assert rc == 0, out

    rc, plateau = _run_cli(
        registry_path, runtime,
        "explore", "plateau-gate",
        "--goal-id", GOAL_ID,
        cwd=project,
    )
    assert rc == 0, plateau
    ev = plateau["evaluations"][0]
    assert ev["counts"]["productive_steps"] == 3
    assert ev["plateau_status"] == "productive_progression"
    assert ev["recommended_meta_action"] == "continue_current_mechanism"
    assert ev["recent_steps"][-1]["utility_delta_vs_incumbent"] > 0

    sha = "d" * 64
    cf_doc = {
        "schema_version": "counterfactual_continuation_eval_v0",
        "pairs": [
            {
                "pair_id": "pair:scaled-1",
                "task_id": "task:scaled",
                "checkpoint": {
                    "checkpoint_id": "cp:1",
                    "source_state_sha256": sha,
                    "input_revision": "rev-1",
                    "evaluation_ref": "eval:v1",
                    "metric": "micro_gain",
                    "unit": "joule",
                    "higher_is_better": True,
                    "comparison_scope": "val:scaled",
                    "terminal_boundary_ref": "todo:4",
                    "incumbent_at_fork": 1e-8,
                    "fork_recorded_at": "2026-12-07T00:00:00Z",
                },
                "treatment": {
                    "arm_id": "arm:treat",
                    "checkpoint_id": "cp:1",
                    "source_state_sha256": sha,
                    "input_revision": "rev-1",
                    "evaluation_ref": "eval:v1",
                    "workspace_isolation_id": "ws:treat",
                    "terminal_boundary_ref": "todo:4",
                    "decision_context_latest_at": "2026-12-07T00:00:00Z",
                    "first_action_signature": "act:dp",
                    "terminal_value": 2e-8,
                    "valid_submission": True,
                    "costs": {
                        "wall_seconds": 12.0,
                        "total_tokens": 5000,
                        "evaluator_runs": 1,
                        "control_plane_requests": 2,
                        "recovery_events": 0,
                    },
                },
                "control": {
                    "arm_id": "arm:ctrl",
                    "checkpoint_id": "cp:1",
                    "source_state_sha256": sha,
                    "input_revision": "rev-1",
                    "evaluation_ref": "eval:v1",
                    "workspace_isolation_id": "ws:ctrl",
                    "terminal_boundary_ref": "todo:4",
                    "decision_context_latest_at": "2026-12-07T00:00:00Z",
                    "first_action_signature": "act:greedy",
                    "terminal_value": 1e-8,
                    "valid_submission": True,
                    "costs": {
                        "wall_seconds": 10.0,
                        "total_tokens": 4500,
                        "evaluator_runs": 1,
                        "control_plane_requests": 2,
                        "recovery_events": 0,
                    },
                },
            }
        ],
    }
    cf_path = tmp_path / "cf_scaled.json"
    cf_path.write_text(json.dumps(cf_doc), encoding="utf-8")
    rc, cf_out = _run_cli(
        registry_path, runtime,
        "explore", "counterfactual-eval",
        "--document", str(cf_path),
        cwd=project,
    )
    assert rc == 0, cf_out
    assert cf_out["pairs"][0]["outcome_classification"] == "diverged_with_gain"
    assert cf_out["pairs"][0]["tau_b_direction_normalized"] > 0
    assert cf_out["counts"]["wins"] == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_checkpoint_ratchet_git_tree_multi_file_rollback_and_dead_end_ledger_cli(
    tmp_path: Path, provider: str,
) -> None:
    project, runtime, registry_path = _setup_goal(tmp_path, enabled=True, provider=provider)
    subprocess.run(["git", "init"], cwd=project, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test Solver"], cwd=project, check=True)
    subprocess.run(["git", "config", "user.email", "solver@example.com"], cwd=project, check=True)

    (project / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")
    src_dir = project / "src"
    src_dir.mkdir(parents=True, exist_ok=True)
    (src_dir / "kernel.py").write_text("VALUE = 10\n", encoding="utf-8")
    (src_dir / "helper.py").write_text("FACTOR = 2\n", encoding="utf-8")
    (project / ".loopx").mkdir(parents=True, exist_ok=True)
    (project / ".loopx" / "sentinel.txt").write_text("keep-runtime-state\n", encoding="utf-8")
    (project / ".local").mkdir(parents=True, exist_ok=True)
    (project / ".local" / "private_note.txt").write_text("keep-private-state\n", encoding="utf-8")

    probe_script = project / "probe.py"
    probe_script.write_text(
        "import json, pathlib\n"
        "ns = {}\n"
        "exec(pathlib.Path('src/kernel.py').read_text(), ns)\n"
        "hp = pathlib.Path('src/helper.py')\n"
        "if not hp.exists() or pathlib.Path('src/dead_end_extra.py').exists():\n"
        "    print(json.dumps({'pytest_ok': False, 'val_score': None, 'dev_score': None}))\n"
        "else:\n"
        "    exec(hp.read_text(), ns)\n"
        "    val = float(ns['VALUE'] * ns['FACTOR'])\n"
        "    dev = float(ns.get('DEV_BOOST', val))\n"
        "    print(json.dumps({'pytest_ok': True, 'val_score': val, 'dev_score': dev}))\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", ".gitignore", "src/kernel.py", "src/helper.py", "probe.py"], cwd=project, check=True)
    subprocess.run(["git", "commit", "-m", "seed"], cwd=project, check=True, capture_output=True)

    profiles_file = tmp_path / "ratchet_profiles.json"
    profiles_file.write_text(
        json.dumps(
            {
                "node_id": "node:h2-kernel",
                "authoritative": {
                    "metric": "val_score",
                    "unit": "pts",
                    "higher_is_better": True,
                    "comparison_scope": "val:v1",
                    "input_revision": "rev-1",
                    "evaluation_ref": "eval:val",
                },
                "proxy": {
                    "metric": "dev_score",
                    "unit": "pts",
                    "higher_is_better": True,
                    "comparison_scope": "dev:v1",
                    "input_revision": "rev-1",
                    "evaluation_ref": "eval:dev",
                },
            }
        ),
        encoding="utf-8",
    )
    probe_argv_json = json.dumps([sys.executable, "probe.py"])

    # Step 1: Advance incumbent across multiple files (VALUE=25, FACTOR=3 -> val=75, dev=75)
    (src_dir / "kernel.py").write_text("VALUE = 25\n", encoding="utf-8")
    (src_dir / "helper.py").write_text("FACTOR = 3\n", encoding="utf-8")
    rc, cp1 = _run_cli(
        registry_path, runtime,
        "explore", "checkpoint-ratchet",
        "--goal-id", GOAL_ID,
        "--profiles-json", str(profiles_file),
        "--checkpoint-id", "cp:todo_1",
        "--todo-id", TODO_ID,
        "--workspace-dir", str(project),
        "--eval-cmd-json", probe_argv_json,
        "--open-todos-remaining", "2",
        "--execute",
        cwd=project,
    )
    assert rc == 0, cp1
    assert cp1["executed"] is True
    assert cp1["incumbent_ref_pinned"] is True
    assert cp1["workspace_restored"] is False
    assert cp1["decision"]["should_capture_incumbent"] is True
    incumbent_tree = cp1["captured_tree_oid"]

    # Step 2: Goodhart overfitting attempt (dev jumps to 120, val drops to 45) + extra file created
    (src_dir / "kernel.py").write_text("VALUE = 15\nDEV_BOOST = 120\n", encoding="utf-8")
    (src_dir / "untracked_scratch.py").write_text("BAD = True\n", encoding="utf-8")

    # Preview mode without --execute must NOT restore or mutate files!
    rc, preview = _run_cli(
        registry_path, runtime,
        "explore", "checkpoint-ratchet",
        "--goal-id", GOAL_ID,
        "--profiles-json", str(profiles_file),
        "--checkpoint-id", "cp:todo_2",
        "--workspace-dir", str(project),
        "--eval-cmd-json", probe_argv_json,
        "--open-todos-remaining", "2",
        cwd=project,
    )
    assert rc == 0, preview
    assert preview["executed"] is False
    assert preview["workspace_restored"] is False
    assert preview["decision"]["ratchet_trigger"] == "yardstick_cliff_or_reversal"
    assert (src_dir / "untracked_scratch.py").exists()
    from loopx.capabilities.explore.checkpoint_ratchet import read_checkpoint_ratchet_overview

    solo = read_checkpoint_ratchet_overview(runtime, GOAL_ID)["series"][0]
    assert [point["value"] for point in solo["points"]] == [75]
    assert solo["points"][0]["retained"]["tree_oid"] == incumbent_tree

    # Execute mode atomically restores incumbent tree, removes untracked_scratch.py, and keeps .loopx/.local intact!
    rc, cp2 = _run_cli(
        registry_path, runtime,
        "explore", "checkpoint-ratchet",
        "--goal-id", GOAL_ID,
        "--profiles-json", str(profiles_file),
        "--checkpoint-id", "cp:todo_2",
        "--workspace-dir", str(project),
        "--eval-cmd-json", probe_argv_json,
        "--open-todos-remaining", "2",
        "--execute",
        cwd=project,
    )
    assert rc == 0, cp2
    assert cp2["workspace_restored"] is True
    assert cp2["restored_tree_oid"] == incumbent_tree
    assert cp2["restored_tree_verified"] is True
    assert cp2["decision"]["should_fork_session"] is True
    overview = read_checkpoint_ratchet_overview(runtime, GOAL_ID)
    attempted, retained = overview["series"][0]["points"][-1], overview["series"][0]["points"][0]
    assert attempted["value"] == 45 and attempted["restored"]
    assert attempted["fork_proposed"] and attempted["retained"] == retained["retained"]
    assert attempted["retained"]["value"] == 75
    assert not overview["partial"]
    assert not (src_dir / "untracked_scratch.py").exists()
    assert (src_dir / "kernel.py").read_text(encoding="utf-8") == "VALUE = 25\n"
    assert (src_dir / "helper.py").read_text(encoding="utf-8") == "FACTOR = 3\n"
    assert (project / ".loopx" / "sentinel.txt").read_text(encoding="utf-8") == "keep-runtime-state\n"
    assert (project / ".local" / "private_note.txt").read_text(encoding="utf-8") == "keep-private-state\n"
    assert (project / ".loopx" / "h2_dead_end_ledger.json").is_file()

    # Step 3: Broken verification (deleted helper.py + added dead_end_extra.py) at terminal boundary
    (src_dir / "helper.py").unlink()
    (src_dir / "dead_end_extra.py").write_text("CRASH = 1\n", encoding="utf-8")
    rc, cp3 = _run_cli(
        registry_path, runtime,
        "explore", "checkpoint-ratchet",
        "--goal-id", GOAL_ID,
        "--profiles-json", str(profiles_file),
        "--checkpoint-id", "cp:todo_3",
        "--workspace-dir", str(project),
        "--eval-cmd-json", probe_argv_json,
        "--open-todos-remaining", "0",
        "--terminal-boundary",
        "--execute",
        cwd=project,
    )
    assert rc == 0, cp3
    assert cp3["workspace_restored"] is True
    assert cp3["decision"]["ratchet_trigger"] == "verification_gate_failed"
    assert cp3["decision"]["should_fork_session"] is False
    assert (src_dir / "helper.py").read_text(encoding="utf-8") == "FACTOR = 3\n"
    assert not (src_dir / "dead_end_extra.py").exists()

    # Step 4: File-to-directory transition with Git-ignored content inside the replacement directory
    (project / ".gitignore").write_text("__pycache__/\n*.log\n", encoding="utf-8")
    (project / "config").write_text("mode=incumbent_fast\n", encoding="utf-8")
    (src_dir / "kernel.py").write_text("VALUE = 30\n", encoding="utf-8")
    rc, cp4 = _run_cli(
        registry_path, runtime,
        "explore", "checkpoint-ratchet",
        "--goal-id", GOAL_ID,
        "--profiles-json", str(profiles_file),
        "--checkpoint-id", "cp:todo_4_incumbent_file",
        "--workspace-dir", str(project),
        "--eval-cmd-json", probe_argv_json,
        "--open-todos-remaining", "2",
        "--execute",
        cwd=project,
    )
    assert rc == 0, cp4
    assert cp4["decision"]["should_capture_incumbent"] is True
    file_incumbent_tree = cp4["captured_tree_oid"]

    # Candidate replaces regular file `config` with directory `config/` containing untracked + ignored `.log`
    (project / "config").unlink()
    (project / "config").mkdir()
    (project / "config" / "settings.json").write_text('{"mode": "candidate_dir"}\n', encoding="utf-8")
    (project / "config" / "generated.log").write_text("keep-ignored-diagnostic-log\n", encoding="utf-8")
    (src_dir / "kernel.py").write_text("VALUE = 5\n", encoding="utf-8")
    (src_dir / "dead_end_extra.py").write_text("FAIL_PROBE = True\n", encoding="utf-8")

    # Preview mode preserves all edits and ignored files
    rc_prev, cp5_prev = _run_cli(
        registry_path, runtime,
        "explore", "checkpoint-ratchet",
        "--goal-id", GOAL_ID,
        "--profiles-json", str(profiles_file),
        "--checkpoint-id", "cp:todo_5_dir_conflict",
        "--workspace-dir", str(project),
        "--eval-cmd-json", probe_argv_json,
        "--open-todos-remaining", "2",
        cwd=project,
    )
    assert rc_prev == 0, cp5_prev
    assert cp5_prev["executed"] is False
    assert cp5_prev["workspace_restored"] is False
    assert (project / "config" / "generated.log").read_text(encoding="utf-8") == "keep-ignored-diagnostic-log\n"
    assert (project / "config" / "settings.json").read_text(encoding="utf-8") == '{"mode": "candidate_dir"}\n'

    # Execute mode MUST fail closed before deleting ANY untracked/edited/ignored content!
    rc_conf, cp5_conf = _run_cli(
        registry_path, runtime,
        "explore", "checkpoint-ratchet",
        "--goal-id", GOAL_ID,
        "--profiles-json", str(profiles_file),
        "--checkpoint-id", "cp:todo_5_dir_conflict",
        "--workspace-dir", str(project),
        "--eval-cmd-json", probe_argv_json,
        "--open-todos-remaining", "2",
        "--execute",
        cwd=project,
    )
    assert rc_conf == 1, cp5_conf
    assert cp5_conf["ok"] is False
    assert cp5_conf["error"] == "workspace_restore_conflict"
    assert cp5_conf["workspace_restored"] is False
    assert cp5_conf["restored_tree_verified"] is False
    assert "config/generated.log" in cp5_conf["restore_conflict"]["conflicting_paths"]
    assert (project / "config" / "generated.log").read_text(encoding="utf-8") == "keep-ignored-diagnostic-log\n"
    assert (project / "config" / "settings.json").read_text(encoding="utf-8") == '{"mode": "candidate_dir"}\n'
    assert (src_dir / "kernel.py").read_text(encoding="utf-8") == "VALUE = 5\n"
    assert (src_dir / "dead_end_extra.py").is_file()

    # Contrast: once ignored `config/generated.log` is relocated outside `config/`, file-to-dir transition restores cleanly!
    (project / "config" / "empty_sub").mkdir()
    (project / "config" / "generated.log").rename(project / "preserved_root.log")
    rc_ok, cp5_ok = _run_cli(
        registry_path, runtime,
        "explore", "checkpoint-ratchet",
        "--goal-id", GOAL_ID,
        "--profiles-json", str(profiles_file),
        "--checkpoint-id", "cp:todo_5_dir_clean",
        "--workspace-dir", str(project),
        "--eval-cmd-json", probe_argv_json,
        "--open-todos-remaining", "2",
        "--execute",
        cwd=project,
    )
    assert rc_ok == 0, cp5_ok
    assert cp5_ok["ok"] is True
    assert cp5_ok["workspace_restored"] is True
    assert cp5_ok["restored_tree_oid"] == file_incumbent_tree
    assert cp5_ok["restored_tree_verified"] is True
    assert (project / "config").is_file()
    assert (project / "config").read_text(encoding="utf-8") == "mode=incumbent_fast\n"
    assert (project / "preserved_root.log").read_text(encoding="utf-8") == "keep-ignored-diagnostic-log\n"
    assert (src_dir / "kernel.py").read_text(encoding="utf-8") == "VALUE = 30\n"
    assert not (src_dir / "dead_end_extra.py").exists()
