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
    CompleteCostTelemetry,
    PairedStudyRecord,
    ReleaseGuardrailBundle,
    _student_t_critical_95,
    evaluate_release_guardrail,
    render_release_guardrail_markdown,
    summarize_paired_study,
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
    # Offline microbench must never satisfy the v245_vs_candidate target axis.
    assert "v245_vs_candidate" in report.missing_axes_target_version
    assert "missing_target_version_axis:v245_vs_candidate" in report.release_2_5_blockers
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


def test_student_t_ci_zero_variance_axis_coverage_and_same_commit_fail_closed() -> None:
    # 1. Exact Student's t critical values match standard statistical tables.
    assert _student_t_critical_95(1) == pytest.approx(12.7062047364, abs=1e-6)
    assert _student_t_critical_95(2) == pytest.approx(4.3026527299, abs=1e-6)
    assert _student_t_critical_95(5) == pytest.approx(2.5705818356, abs=1e-6)
    assert _student_t_critical_95(14) == pytest.approx(2.1447866879, abs=1e-6)
    assert _student_t_critical_95(29) == pytest.approx(2.0452296421, abs=1e-6)
    assert _student_t_critical_95(45) == pytest.approx(2.0141033889, abs=1e-6)

    # 2. Small-n study [0.01, 0.03] (mean=0.02, se=0.01) falsely passed under z=1.96,
    #    but fails closed under exact t_{0.975, 1} = 12.7062 (CI crosses zero).
    small_n = PairedStudyRecord.from_mapping(
        _passing_study(
            study_id="small_n_t_guard",
            benchmark_name="lhtb",
            cohort_kind="external_public_benchmark",
            comparison_axis="native_vs_loopx",
            deltas=[0.01, 0.03],
        )
    )
    sum_small = summarize_paired_study(small_n)
    assert sum_small.ci95_t_critical == pytest.approx(12.706205, abs=1e-5)
    assert sum_small.ci95_low is not None and sum_small.ci95_low < 0.0
    assert sum_small.statistically_positive_uplift is False
    assert sum_small.qualifies_for_target_version_external_uplift is False

    # 3. Zero-variance small-n study [0.001, 0.001] (sign_p=0.50) must NOT claim uplift or power;
    #    n=6 unanimous [0.05]*6 (sign_p=0.03125 < 0.05) passes.
    zero_var_small = PairedStudyRecord.from_mapping(
        _passing_study(
            study_id="zero_var_n2",
            benchmark_name="lhtb",
            cohort_kind="external_public_benchmark",
            comparison_axis="native_vs_loopx",
            deltas=[0.001, 0.001],
        )
    )
    sum_zv2 = summarize_paired_study(zero_var_small)
    assert sum_zv2.statistically_positive_uplift is False
    assert sum_zv2.underpowered_at_ref_n is True

    zero_var_n6 = PairedStudyRecord.from_mapping(
        _passing_study(
            study_id="zero_var_n6",
            benchmark_name="lhtb",
            cohort_kind="external_public_benchmark",
            comparison_axis="native_vs_loopx",
            deltas=[0.05] * 6,
        )
    )
    sum_zv6 = summarize_paired_study(zero_var_n6)
    assert sum_zv6.statistically_positive_uplift is True
    assert sum_zv6.underpowered_at_ref_n is False

    # 4. Unmeasured cache/tokens or offline_microbench cannot satisfy axis coverage or 7.2 uplift.
    unmeasured_cache = _full_passing_bundle(candidate_status="frozen_rc")
    unmeasured_cache["studies"][0]["cold_warm_cache_measured"] = False  # type: ignore[index]
    rep_uc = evaluate_release_guardrail(ReleaseGuardrailBundle.from_mapping(unmeasured_cache))
    assert rep_uc.allowed_for_7_2_uplift_claim is False
    assert rep_uc.allowed_for_2_5_release_gate is False
    assert "native_vs_loopx" in rep_uc.missing_axes_target_version

    microbench_spoof = _full_passing_bundle(candidate_status="frozen_rc")
    microbench_spoof["studies"][3]["cohort_kind"] = "offline_microbench"  # type: ignore[index]
    rep_mb = evaluate_release_guardrail(ReleaseGuardrailBundle.from_mapping(microbench_spoof))
    assert rep_mb.allowed_for_2_5_release_gate is False
    assert "single_agent_vs_small_team" in rep_mb.missing_axes_target_version
    assert "insufficient_target_version_real_worksets:have_0_need_1" in rep_mb.release_2_5_blockers

    # 5. Offline microbench regression still blocks all three gates fail-closed.
    microbench_reg = _full_passing_bundle(candidate_status="frozen_rc")
    microbench_reg["studies"].append(  # type: ignore[attr-defined]
        {
            **_passing_study(
                study_id="tier0_default_regression",
                benchmark_name="microbench-m1-m6",
                cohort_kind="offline_microbench",
                comparison_axis="v245_vs_candidate",
                deltas=[0.0, 0.0],
                default_path_regression_detected=True,
                overhead_tool=None,
                overhead_context=None,
                overhead_wall=None,
            ),
            "task_native_acceptance_measured": False,
            "cold_warm_cache_measured": False,
            "actual_tokens_measured": False,
            "complete_cost_measured": False,
        }
    )
    rep_mreg = evaluate_release_guardrail(ReleaseGuardrailBundle.from_mapping(microbench_reg))
    assert rep_mreg.allowed_for_2_5_release_gate is False
    assert rep_mreg.allowed_for_7_2_uplift_claim is False
    assert rep_mreg.allowed_for_d2_under_5pct_control_tax_claim is False

    # 6. Same baseline and candidate commit blocks 2.5, 7.2, and D2 even with candidate_status=frozen_rc.
    same_sha = _full_passing_bundle(candidate_status="frozen_rc")
    same_sha["candidate_commit"] = _V245_COMMIT
    rep_same = evaluate_release_guardrail(ReleaseGuardrailBundle.from_mapping(same_sha))
    assert rep_same.allowed_for_2_5_release_gate is False
    assert rep_same.allowed_for_7_2_uplift_claim is False
    assert rep_same.allowed_for_d2_under_5pct_control_tax_claim is False
    assert "candidate_commit_equals_baseline_commit" in rep_same.release_2_5_blockers
    assert "candidate_commit_equals_baseline_commit" in rep_same.battleline_7_2_blockers
    assert "candidate_commit_equals_baseline_commit" in rep_same.domain_d2_blockers


def test_complete_cost_telemetry_derivation_consistency_and_validation() -> None:
    good_telemetry = {
        "input_tokens": 180000,
        "output_tokens": 42000,
        "cache_read_tokens": 120000,
        "cache_write_tokens": 15000,
        "cold_cache_tasks": 2,
        "warm_cache_tasks": 4,
        "model_and_tool_seconds": 3400.0,
        "control_seconds": 60.0,
        "verification_seconds": 120.0,
        "recovery_seconds": 20.0,
        "wall_seconds": 3600.0,
        "human_intervention_count": 0,
    }

    # 1. Omitting control_plane_wall_overhead_ratio derives it from control_seconds/wall_seconds
    #    (60 / 3600 = 1.667% < 5%), passing all gates and rendering the Markdown telemetry table.
    derived_bundle = _full_passing_bundle(candidate_status="frozen_rc")
    derived_bundle["studies"][0]["control_plane_wall_overhead_ratio"] = None  # type: ignore[index]
    derived_bundle["studies"][0]["cost_telemetry"] = dict(good_telemetry)  # type: ignore[index]
    rep_ok = evaluate_release_guardrail(ReleaseGuardrailBundle.from_mapping(derived_bundle))
    assert rep_ok.allowed_for_2_5_release_gate is True
    assert rep_ok.allowed_for_7_2_uplift_claim is True
    assert rep_ok.allowed_for_d2_under_5pct_control_tax_claim is True
    assert rep_ok.studies[0].derived_control_wall_overhead_ratio == pytest.approx(60.0 / 3600.0, abs=1e-6)
    assert rep_ok.studies[0].telemetry_consistent is True
    md = render_release_guardrail_markdown(rep_ok)
    assert "## Complete Cost & Telemetry" in md
    assert "180000/42000" in md
    assert "1.67%" in md
    assert classify_private_text(md, categories=TEXT_OWNER_CATEGORIES) is None

    # 2. Measured control_seconds/wall_seconds >= 5% overrides a lower hand-entered wall ratio
    #    and blocks D2 and 2.5 fail-closed.
    high_ctrl = _full_passing_bundle(candidate_status="frozen_rc")
    high_ctrl["studies"][0]["control_plane_wall_overhead_ratio"] = 0.015  # type: ignore[index]
    high_ctrl["studies"][0]["cost_telemetry"] = dict(good_telemetry, control_seconds=240.0, wall_seconds=3600.0)  # type: ignore[index]
    rep_hi = evaluate_release_guardrail(ReleaseGuardrailBundle.from_mapping(high_ctrl))
    assert rep_hi.studies[0].control_plane_overhead_under_5pct is False
    assert "control_plane_overhead_exceeded_5pct" in rep_hi.studies[0].study_gaps
    assert rep_hi.allowed_for_d2_under_5pct_control_tax_claim is False
    assert rep_hi.allowed_for_2_5_release_gate is False

    # 3. Contradictory boolean flags vs telemetry (zero tokens, missing cache, missing wall/human)
    #    fail-closed on 7.2, D2, and target axis coverage.
    bad_tel_bundle = _full_passing_bundle(candidate_status="frozen_rc")
    bad_tel_bundle["studies"][0]["cost_telemetry"] = {  # type: ignore[index]
        "input_tokens": 0,
        "output_tokens": 0,
        "wall_seconds": 0.0,
    }
    rep_bad = evaluate_release_guardrail(ReleaseGuardrailBundle.from_mapping(bad_tel_bundle))
    assert rep_bad.studies[0].telemetry_consistent is False
    assert "telemetry_missing_actual_tokens" in rep_bad.studies[0].study_gaps
    assert "telemetry_missing_cold_warm_cache" in rep_bad.studies[0].study_gaps
    assert "telemetry_missing_complete_cost_fields" in rep_bad.studies[0].study_gaps
    assert rep_bad.allowed_for_7_2_uplift_claim is False
    assert rep_bad.allowed_for_2_5_release_gate is False
    assert "native_vs_loopx" in rep_bad.missing_axes_target_version

    # 4. Strict validation rejects non-object, bool, negative, and non-finite telemetry fields.
    with pytest.raises(ValueError, match="cost_telemetry must be a JSON object"):
        CompleteCostTelemetry.from_mapping("not-a-dict")
    with pytest.raises(ValueError, match="cost_telemetry.input_tokens"):
        CompleteCostTelemetry.from_mapping({"input_tokens": True})
    with pytest.raises(ValueError, match="cost_telemetry.wall_seconds"):
        CompleteCostTelemetry.from_mapping({"wall_seconds": float("nan")})
    with pytest.raises(ValueError, match="cost_telemetry.human_intervention_count"):
        CompleteCostTelemetry.from_mapping({"human_intervention_count": -1})


def test_d2_requires_min_pairs_and_equal_budget_stage_times_and_unit_wall_ratio() -> None:
    # 1. Empty study (n=0) or unequal_budget MUST NOT qualify for D2 <5% control-tax claim.
    empty_d2 = PairedStudyRecord.from_mapping(
        _passing_study(
            study_id="empty_d2_spoof",
            benchmark_name="lhtb",
            cohort_kind="external_public_benchmark",
            comparison_axis="v245_vs_candidate",
            deltas=[],
        )
    )
    sum_empty = summarize_paired_study(empty_d2)
    assert sum_empty.qualifies_for_target_version_d2_under_5pct is False

    unequal_d2 = PairedStudyRecord.from_mapping(
        {
            **_passing_study(
                study_id="unequal_d2_spoof",
                benchmark_name="lhtb",
                cohort_kind="external_public_benchmark",
                comparison_axis="v245_vs_candidate",
                deltas=[0.05] * 6,
            ),
            "equal_budget": False,
        }
    )
    sum_unequal = summarize_paired_study(unequal_d2)
    assert sum_unequal.qualifies_for_target_version_d2_under_5pct is False

    # 2. Missing stage times (model_and_tool/control/verification/recovery) or all-zero cache telemetry
    #    with n>0 MUST fail telemetry_consistent when complete_cost_measured/cold_warm_cache_measured are True.
    missing_stage = _full_passing_bundle(candidate_status="frozen_rc")
    missing_stage["studies"][0]["cost_telemetry"] = {  # type: ignore[index]
        "input_tokens": 10000,
        "output_tokens": 2000,
        "cold_cache_tasks": 0,
        "warm_cache_tasks": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "wall_seconds": 600.0,
        "human_intervention_count": 0,
    }
    rep_ms = evaluate_release_guardrail(ReleaseGuardrailBundle.from_mapping(missing_stage))
    assert rep_ms.studies[0].telemetry_consistent is False
    assert "telemetry_missing_complete_cost_fields" in rep_ms.studies[0].study_gaps
    assert "telemetry_missing_cold_warm_cache" in rep_ms.studies[0].study_gaps
    assert rep_ms.allowed_for_7_2_uplift_claim is False
    assert rep_ms.allowed_for_2_5_release_gate is False

    # 3. control_plane_wall_overhead_ratio > 1.0 (e.g. percentage 5.0 instead of 0.05) MUST fail closed.
    with pytest.raises(ValueError, match="control_plane_wall_overhead_ratio must be <= 1.0"):
        PairedStudyRecord.from_mapping(
            _passing_study(
                study_id="bad_wall_pct",
                benchmark_name="lhtb",
                cohort_kind="external_public_benchmark",
                comparison_axis="v245_vs_candidate",
                deltas=[0.05] * 6,
                overhead_wall=5.0,
            )
        )
