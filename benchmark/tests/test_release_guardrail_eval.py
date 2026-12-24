"""Tests for reproducible paired-benchmark release-guardrail evaluation and claim gates."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from benchmark.runtime.release_guardrail_eval import (
    RELEASE_GUARDRAIL_SCHEMA_VERSION,
    PairedStudyRecord,
    ReleaseGuardrailBundle,
    evaluate_release_guardrail,
    render_release_guardrail_markdown,
)
from loopx.public_safe_text import TEXT_OWNER_CATEGORIES, classify_private_text


_V245_COMMIT = "d5e3479fa6d6c68a538ff6b02253d6659c5184d7"
_CAND_COMMIT = "27220259590bda7877493ac3475eaa4bd8998d58"


def _passing_study(
    *,
    study_id: str,
    benchmark_name: str,
    cohort_kind: str,
    comparison_axis: str,
    deltas: list[float] | None = None,
    evaluated_on_target_versions: bool = True,
    overhead_tool: float | None = 0.012,
    overhead_context: float | None = 0.018,
    overhead_wall: float | None = 0.021,
    default_path_regression_detected: bool = False,
) -> dict[str, object]:
    return {
        "study_id": study_id,
        "benchmark_name": benchmark_name,
        "cohort_kind": cohort_kind,
        "comparison_axis": comparison_axis,
        "baseline_arm_label": "baseline",
        "treatment_arm_label": "treatment",
        "model_id": "gpt-5.4",
        "host_runtime": "codex-app-server",
        "evaluated_on_target_versions": evaluated_on_target_versions,
        "paired_deltas": deltas if deltas is not None else [0.08, 0.10, 0.07, 0.09, 0.11, 0.06],
        "failed_or_cancelled_count": 0,
        "equal_budget": True,
        "task_native_acceptance_measured": True,
        "cold_warm_cache_measured": True,
        "actual_tokens_measured": True,
        "complete_cost_measured": True,
        "billing_usd": "unknown",
        "control_plane_tool_overhead_ratio": overhead_tool,
        "control_plane_context_overhead_ratio": overhead_context,
        "control_plane_wall_overhead_ratio": overhead_wall,
        "default_path_regression_detected": default_path_regression_detected,
        "exploratory_reference_n": 30,
    }


def _full_passing_bundle(*, candidate_status: str = "frozen_rc") -> dict[str, object]:
    return {
        "schema_version": RELEASE_GUARDRAIL_SCHEMA_VERSION,
        "bundle_id": "v250-rc1-guardrail-check",
        "baseline_version": "v2.4.5",
        "baseline_commit": _V245_COMMIT,
        "candidate_version": "v2.5.0-rc1",
        "candidate_commit": _CAND_COMMIT,
        "candidate_status": candidate_status,
        "studies": [
            _passing_study(
                study_id="ext_lhtb_native_vs_loopx",
                benchmark_name="lhtb",
                cohort_kind="external_public_benchmark",
                comparison_axis="native_vs_loopx",
            ),
            _passing_study(
                study_id="ext_swemarathon_v245_vs_cand",
                benchmark_name="swe-marathon",
                cohort_kind="external_public_benchmark",
                comparison_axis="v245_vs_candidate",
            ),
            _passing_study(
                study_id="ext_lhtb_context_on_vs_off",
                benchmark_name="lhtb",
                cohort_kind="external_public_benchmark",
                comparison_axis="context_default_vs_off",
            ),
            _passing_study(
                study_id="real_workset_single_vs_team",
                benchmark_name="public-long-horizon-workset",
                cohort_kind="real_long_horizon_workset",
                comparison_axis="single_agent_vs_small_team",
            ),
        ],
    }


def test_frozen_rc_full_coverage_passes_all_three_claim_gates_and_public_safe() -> None:
    bundle = ReleaseGuardrailBundle.from_mapping(_full_passing_bundle(candidate_status="frozen_rc"))
    report = evaluate_release_guardrail(bundle)
    assert report.allowed_for_2_5_release_gate is True
    assert report.allowed_for_7_2_uplift_claim is True
    assert report.allowed_for_d2_under_5pct_control_tax_claim is True
    assert report.release_2_5_blockers == ()
    assert report.battleline_7_2_blockers == ()
    assert report.domain_d2_blockers == ()
    assert report.missing_axes_target_version == ()
    assert set(report.qualifying_7_2_benchmarks) == {"lhtb", "swe-marathon"}

    raw_json = json.dumps(report.to_dict(), ensure_ascii=False, allow_nan=False)
    md = render_release_guardrail_markdown(report)
    assert classify_private_text(raw_json, categories=TEXT_OWNER_CATEGORIES) is None
    assert classify_private_text(md, categories=TEXT_OWNER_CATEGORIES) is None
    assert "2.5 Release Gate" in md and "PASS" in md


def test_unreleased_dev_main_never_passes_2_5_release_gate() -> None:
    bundle = ReleaseGuardrailBundle.from_mapping(
        _full_passing_bundle(candidate_status="dev_main_unreleased")
    )
    report = evaluate_release_guardrail(bundle)
    assert report.allowed_for_7_2_uplift_claim is True
    assert report.allowed_for_d2_under_5pct_control_tax_claim is True
    assert report.allowed_for_2_5_release_gate is False
    assert "candidate_not_frozen_rc:dev_main_unreleased" in report.release_2_5_blockers


def test_historical_studies_and_microbench_do_not_satisfy_target_version_7_2_or_d2_claims() -> None:
    # Mirrors real v2.4.5 / dev-main reality: historical LoopX 1.0.3 LHTB + SWE-Marathon,
    # offline microbench (synthetic), and a real workset with >=5% context overhead negative case.
    bundle = ReleaseGuardrailBundle.from_mapping(
        {
            "schema_version": RELEASE_GUARDRAIL_SCHEMA_VERSION,
            "bundle_id": "v245-dev-main-honest-snapshot",
            "baseline_version": "v2.4.5",
            "baseline_commit": _V245_COMMIT,
            "candidate_version": "origin/main-unreleased",
            "candidate_commit": _CAND_COMMIT,
            "candidate_status": "dev_main_unreleased",
            "studies": [
                {
                    **_passing_study(
                        study_id="hist_lhtb_103_vs_plain",
                        benchmark_name="lhtb",
                        cohort_kind="external_public_benchmark",
                        comparison_axis="native_vs_loopx",
                        deltas=[0.0, 0.25, -0.05, 0.0, 0.15, -0.02],
                        evaluated_on_target_versions=False,
                        overhead_tool=None,
                        overhead_context=None,
                        overhead_wall=None,
                    ),
                    "equal_budget": False,
                    "complete_cost_measured": False,
                    "failed_or_cancelled_count": 3,
                },
                {
                    **_passing_study(
                        study_id="tier0_v245_vs_main_microbench",
                        benchmark_name="microbench-m1-m3",
                        cohort_kind="offline_microbench",
                        comparison_axis="v245_vs_candidate",
                        deltas=[0.0, 0.0, 0.0],
                        evaluated_on_target_versions=True,
                        overhead_tool=None,
                        overhead_context=None,
                        overhead_wall=None,
                    ),
                    "task_native_acceptance_measured": False,
                    "cold_warm_cache_measured": False,
                    "actual_tokens_measured": False,
                    "complete_cost_measured": False,
                },
                {
                    **_passing_study(
                        study_id="real_grid_negative_overhead",
                        benchmark_name="edgebench-grid-rollout",
                        cohort_kind="real_long_horizon_workset",
                        comparison_axis="context_default_vs_off",
                        deltas=[0.0, -0.02, 0.01],
                        evaluated_on_target_versions=True,
                        overhead_tool=0.01,
                        overhead_context=0.0767,  # >= 5% negative case
                        overhead_wall=0.02,
                    ),
                },
            ],
        }
    )
    report = evaluate_release_guardrail(bundle)
    assert report.allowed_for_2_5_release_gate is False
    assert report.allowed_for_7_2_uplift_claim is False
    assert report.allowed_for_d2_under_5pct_control_tax_claim is False
    assert report.total_failed_or_cancelled == 3
    assert "target_version_study_exceeded_5pct_control_plane_overhead" in report.domain_d2_blockers
    assert "missing_target_version_external_end_to_end_under_5pct_3d_overhead_proof" in report.domain_d2_blockers
    assert "need_at_least_2_qualifying_target_version_external_benchmarks:have_0" in report.battleline_7_2_blockers
    assert "missing_target_version_axis:single_agent_vs_small_team" in report.release_2_5_blockers


def test_ci95_crossing_zero_default_regression_and_strict_validation_fail_closed(tmp_path: Path) -> None:
    # 1. CI crossing zero blocks 7.2 uplift even with positive sample mean.
    ambiguous = _full_passing_bundle(candidate_status="frozen_rc")
    ambiguous["studies"][0]["paired_deltas"] = [0.25, -0.18, 0.12, -0.10, 0.05, -0.02]  # type: ignore[index]
    rep_amb = evaluate_release_guardrail(ReleaseGuardrailBundle.from_mapping(ambiguous))
    assert rep_amb.allowed_for_7_2_uplift_claim is False
    assert rep_amb.allowed_for_2_5_release_gate is False

    # 2. Default-path regression blocks all three gates.
    regressed = _full_passing_bundle(candidate_status="frozen_rc")
    regressed["studies"][2]["default_path_regression_detected"] = True  # type: ignore[index]
    rep_reg = evaluate_release_guardrail(ReleaseGuardrailBundle.from_mapping(regressed))
    assert rep_reg.allowed_for_2_5_release_gate is False
    assert rep_reg.allowed_for_7_2_uplift_claim is False
    assert rep_reg.allowed_for_d2_under_5pct_control_tax_claim is False

    # 3. Strict bool/finite/bounds validation rejects non-bool, NaN, inf, >1.0 ratios, and bad commits.
    base_study = _passing_study(
        study_id="bad_check",
        benchmark_name="lhtb",
        cohort_kind="external_public_benchmark",
        comparison_axis="native_vs_loopx",
    )
    for bad_bool in ("false", "true", 0, 1, None):
        with pytest.raises(ValueError, match="equal_budget must be a boolean"):
            PairedStudyRecord.from_mapping(dict(base_study, equal_budget=bad_bool))
    for bad_delta in (float("nan"), float("inf"), True):
        with pytest.raises(ValueError, match="paired_deltas"):
            PairedStudyRecord.from_mapping(dict(base_study, paired_deltas=[0.1, bad_delta]))
    with pytest.raises(ValueError, match="control_plane_context_overhead_ratio"):
        PairedStudyRecord.from_mapping(dict(base_study, control_plane_context_overhead_ratio=1.05))
    with pytest.raises(ValueError, match="baseline_commit"):
        ReleaseGuardrailBundle.from_mapping(dict(_full_passing_bundle(), baseline_commit="short"))

    # 4. CLI exit codes: 0 when passing, 2 on --fail-on-blocked when blocked.
    repo_root = Path(__file__).resolve().parents[2]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(repo_root)

    pass_file = tmp_path / "pass.json"
    pass_file.write_text(json.dumps(_full_passing_bundle(candidate_status="frozen_rc")), encoding="utf-8")
    p_ok = subprocess.run(
        [sys.executable, "-m", "benchmark.runtime.release_guardrail_eval", "--input", str(pass_file), "--fail-on-blocked"],
        capture_output=True, text=True, check=False, env=env,
    )
    assert p_ok.returncode == 0, p_ok.stderr
    assert json.loads(p_ok.stdout)["claim_authorizations"]["allowed_for_2_5_release_gate"] is True

    block_file = tmp_path / "block.json"
    block_file.write_text(json.dumps(_full_passing_bundle(candidate_status="dev_main_unreleased")), encoding="utf-8")
    p_blk = subprocess.run(
        [sys.executable, "-m", "benchmark.runtime.release_guardrail_eval", "--input", str(block_file), "--format", "markdown", "--fail-on-blocked"],
        capture_output=True, text=True, check=False, env=env,
    )
    assert p_blk.returncode == 2
    assert "candidate_not_frozen_rc:dev_main_unreleased" in p_blk.stdout

    # 5. Statistically significant negative regression (95% CI strictly < 0) auto-blocks all gates
    # even when default_path_regression_detected=False; non-string notes raises ValueError.
    neg_bundle = _full_passing_bundle(candidate_status="frozen_rc")
    neg_bundle["studies"][3]["paired_deltas"] = [-0.12, -0.10, -0.09, -0.11, -0.13, -0.08]  # type: ignore[index]
    rep_neg = evaluate_release_guardrail(ReleaseGuardrailBundle.from_mapping(neg_bundle))
    assert rep_neg.studies[3].statistically_negative_regression is True
    assert "statistically_negative_regression" in rep_neg.studies[3].study_gaps
    assert rep_neg.allowed_for_2_5_release_gate is False
    assert rep_neg.allowed_for_7_2_uplift_claim is False
    assert rep_neg.allowed_for_d2_under_5pct_control_tax_claim is False
    assert "target_version_statistically_negative_regression" in rep_neg.release_2_5_blockers

    with pytest.raises(ValueError, match="notes must be a string"):
        PairedStudyRecord.from_mapping(dict(base_study, notes=123))
