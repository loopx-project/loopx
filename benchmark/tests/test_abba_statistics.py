"""Unit tests for paired ABBA causal statistics, 8h active-clock gates, and diversity audits."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
from typing import Any

import pytest

from benchmark.runtime.abba_statistics import (
    FORMAL_SLOT_ACTIVE_SECONDS_MIN,
    SCHEMA_VERSION,
    adapt_ckpt_ablation_summary,
    evaluate_abba_block,
    evaluate_abba_campaign,
    paired_sign_flip_p_value,
    render_abba_report_markdown,
)


def _make_slot(
    pos: str,
    score: float,
    *,
    arm_id: str | None = None,
    active_sec: float = FORMAL_SLOT_ACTIVE_SECONDS_MIN + 120.0,
    wall_sec: float = FORMAL_SLOT_ACTIVE_SECONDS_MIN + 1800.0,
    overhead: dict[str, float | None] | None = None,
    compute_origin: str = "local_fixed_subscription",
    desktop_unchanged: bool = True,
    checkpoint_sha256: str = "a" * 64,
    model: str = "gpt-5.4",
    reasoning_effort: str = "xhigh",
    budget_policy: str = "active_8h_per_slot",
    frozen_judge_digest: str = "b" * 64,
    billing_usd: Any = "unknown",
    remaining_tokens: int | None = None,
    unsplit_retry_backoff: bool = False,
    factor_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    is_treatment = pos in {"B1", "B2"}
    return {
        "abba_position": pos,
        "arm_id": arm_id or ("treatment_auto_fold" if is_treatment else "baseline_raw"),
        "score": score,
        "checkpoint_sha256": checkpoint_sha256,
        "model": model,
        "reasoning_effort": reasoning_effort,
        "budget_policy": budget_policy,
        "frozen_judge_digest": frozen_judge_digest,
        "compute_origin": compute_origin,
        "desktop_unchanged": desktop_unchanged,
        "active_compute_seconds": active_sec,
        "quota_wait_seconds": 900.0,
        "retry_backoff_seconds": 300.0,
        "judge_scoring_seconds": 180.0,
        "total_wall_seconds": wall_sec,
        "control_plane_overhead": overhead
        if overhead is not None
        else {
            "wall_overhead_ratio": 0.012,
            "context_overhead_ratio": 0.018,
            "tool_overhead_ratio": 0.009,
        },
        "billing_usd": billing_usd,
        "remaining_tokens": remaining_tokens,
        "unsplit_retry_backoff": unsplit_retry_backoff,
        "factor_config": factor_config
        if factor_config is not None
        else {"auto_fold": is_treatment, "stride": "default", "session_retrieval": False},
    }


def _make_block(
    block_id: str,
    scores: tuple[float, float, float, float],
    *,
    factor_name: str = "auto_fold",
    benchmark_family: str = "edgebench",
    case_id: str = "vliw_kernel_optimization",
    signal_axis: str = "uplift_discriminator",
    score_polarity: str = "higher_is_better",
    slot_overrides: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    overrides = slot_overrides or {}
    positions = ("A1", "B1", "B2", "A2")
    slots = [
        _make_slot(pos, sc, **overrides.get(pos, {}))
        for pos, sc in zip(positions, scores, strict=True)
    ]
    return {
        "block_id": block_id,
        "factor_name": factor_name,
        "benchmark_family": benchmark_family,
        "case_id": case_id,
        "signal_axis": signal_axis,
        "score_polarity": score_polarity,
        "slots": slots,
    }


def test_abba_cancels_pure_linear_drift_and_respects_lower_is_better_polarity() -> None:
    # True treatment effect = -20 cycles (20 cycles better), plus linear time drift +10/slot:
    # A1=1100, B1=1090 (1100-20+10), B2=1100 (1100-20+20), A2=1130 (1100+30)
    # mean(B)=1095, mean(A)=1115 -> raw delta = -20 -> lower_is_better signed_improvement = +20!
    block = _make_block(
        "vliw-auto-fold-01",
        (1100.0, 1090.0, 1100.0, 1130.0),
        benchmark_family="edgebench",
        case_id="vliw_kernel_optimization",
        score_polarity="lower_is_better",
    )
    ev = evaluate_abba_block(block)
    assert ev["qualification"] == "formal_8h_abba"
    assert ev["formal_eligible"] is True
    st = ev["statistics"]
    assert st["raw_treatment_delta"] == pytest.approx(-20.0)
    assert st["signed_improvement"] == pytest.approx(20.0)
    assert st["linear_drift_a"] == pytest.approx(30.0)
    assert st["linear_drift_b"] == pytest.approx(10.0)
    assert st["carryover_asymmetry"] == pytest.approx(20.0)
    assert st["direction"] == "positive"
    assert ev["billing_and_quota"]["billing_usd"] == "unknown"
    assert ev["billing_and_quota"]["remaining_tokens"] is None


def test_sub_8h_active_compute_is_downgraded_to_diagnostic_only_never_formal() -> None:
    # Even if wall time > 10h, pure active compute of 28,799s fails the 28,800s formal floor.
    block = _make_block(
        "short-diag-01",
        (10.0, 15.0, 16.0, 11.0),
        slot_overrides={"B2": {"active_sec": 28_799.0, "wall_sec": 40_000.0}},
    )
    ev = evaluate_abba_block(block)
    assert ev["qualification"] == "diagnostic_only"
    assert ev["formal_eligible"] is False
    assert any("active_compute_below_8h_floor:B2" in r for r in ev["diagnostic_reasons"])


def test_overhead_missing_dimension_stays_unverified_and_ge_5pct_disqualifies() -> None:
    missing_block = _make_block(
        "missing-overhead-01",
        (10.0, 14.0, 14.0, 10.0),
        slot_overrides={
            "A1": {
                "overhead": {
                    "wall_overhead_ratio": 0.01,
                    "context_overhead_ratio": None,
                    "tool_overhead_ratio": 0.02,
                }
            }
        },
    )
    ev_missing = evaluate_abba_block(missing_block)
    assert ev_missing["overhead_3d"]["all_dimensions_under_5pct"] is None
    assert ev_missing["overhead_3d"]["status"] == "unverified_missing_dimensions"
    assert ev_missing["qualification"] == "diagnostic_only"

    over_block = _make_block(
        "over-overhead-01",
        (10.0, 14.0, 14.0, 10.0),
        slot_overrides={
            "B1": {
                "overhead": {
                    "wall_overhead_ratio": 0.02,
                    "context_overhead_ratio": 0.051,
                    "tool_overhead_ratio": 0.01,
                }
            }
        },
    )
    ev_over = evaluate_abba_block(over_block)
    assert ev_over["overhead_3d"]["all_dimensions_under_5pct"] is False
    assert ev_over["qualification"] == "disqualified"
    assert any("control_plane_overhead_ge_5pct" in r for r in ev_over["disqualification_reasons"])


def test_fail_closed_on_forbidden_compute_multi_factor_and_unsplit_retries() -> None:
    bad_api = _make_block(
        "bad-api-01",
        (1.0, 2.0, 2.0, 1.0),
        slot_overrides={"B1": {"compute_origin": "external_pay_per_token_api"}},
    )
    ev_api = evaluate_abba_block(bad_api)
    assert ev_api["qualification"] == "disqualified"
    assert any("forbidden_compute_origin:B1" in r for r in ev_api["disqualification_reasons"])

    bad_multi = _make_block(
        "bad-multi-factor-01",
        (1.0, 2.0, 2.0, 1.0),
        slot_overrides={
            "B1": {"factor_config": {"auto_fold": True, "stride": "aggressive", "session_retrieval": False}},
            "B2": {"factor_config": {"auto_fold": True, "stride": "aggressive", "session_retrieval": False}},
        },
    )
    ev_multi = evaluate_abba_block(bad_multi)
    assert ev_multi["qualification"] == "disqualified"
    assert any("single_factor_violation" in r for r in ev_multi["disqualification_reasons"])

    bad_retry = _make_block(
        "bad-retry-01",
        (1.0, 2.0, 2.0, 1.0),
        slot_overrides={"A2": {"unsplit_retry_backoff": True, "desktop_unchanged": False}},
    )
    ev_retry = evaluate_abba_block(bad_retry)
    assert ev_retry["qualification"] == "disqualified"
    assert "unsplit_retry_backoff_detected:A2" in ev_retry["disqualification_reasons"]
    assert "desktop_unchanged_not_true:A2" in ev_retry["disqualification_reasons"]


def test_exact_sign_flip_randomization_math_and_honest_small_n_guard() -> None:
    # k=4 positive blocks: exact two-sided p = 2 / 16 = 0.125, cannot reach alpha=0.05!
    res4 = paired_sign_flip_p_value([1.0, 2.0, 3.0, 4.0])
    assert res4["method"] == "exact_sign_flip"
    assert res4["p_value_two_sided"] == pytest.approx(0.125)
    assert res4["can_reach_alpha_005"] is False
    assert res4["status"] == "insufficient_n_for_significance"

    # k=6 strictly positive blocks: exact two-sided p = 2 / 64 = 0.03125 < 0.05!
    res6 = paired_sign_flip_p_value([2.0, 3.0, 4.0, 5.0, 6.0, 7.0])
    assert res6["method"] == "exact_sign_flip"
    assert res6["p_value_two_sided"] == pytest.approx(2.0 / 64.0)
    assert res6["can_reach_alpha_005"] is True
    assert res6["status"] == "statistically_significant_alpha_005"

    # Symmetric cancellation -> p = 1.0
    res_sym = paired_sign_flip_p_value([2.0, -2.0, 1.0, -1.0, 3.0, -3.0])
    assert res_sym["p_value_two_sided"] == pytest.approx(1.0)
    assert res_sym["status"] == "not_significant_alpha_005"

    # k=5 boundary: exact two-sided minimum is 2/32 = 0.0625 > 0.05
    res5 = paired_sign_flip_p_value([1.0, 2.0, 3.0, 4.0, 5.0])
    assert res5["p_value_two_sided"] == pytest.approx(0.0625)
    assert res5["can_reach_alpha_005"] is False
    assert res5["status"] == "insufficient_n_for_significance"

    # k=17 exercises deterministic Monte Carlo sign-flip path
    deltas17 = [float(i + 1) for i in range(17)]
    mc_a = paired_sign_flip_p_value(deltas17, seed=42, monte_carlo_draws=2000)
    mc_b = paired_sign_flip_p_value(deltas17, seed=42, monte_carlo_draws=2000)
    assert mc_a == mc_b
    assert mc_a["method"] == "monte_carlo_sign_flip"
    assert mc_a["status"] == "statistically_significant_alpha_005"


def test_fail_closed_on_invariant_mismatch_active_gt_wall_and_private_path_leak() -> None:
    mismatch = _make_block(
        "mismatch-ckpt",
        (1.0, 2.0, 2.0, 1.0),
        slot_overrides={
            "B2": {"checkpoint_sha256": "f" * 64, "frozen_judge_digest": "e" * 64},
            "A2": {"active_sec": 35_000.0, "wall_sec": 30_000.0},
        },
    )
    ev = evaluate_abba_block(mismatch)
    assert ev["qualification"] == "disqualified"
    assert "mismatched_invariant:checkpoint_sha256" in ev["disqualification_reasons"]
    assert "mismatched_invariant:frozen_judge_digest" in ev["disqualification_reasons"]
    assert "active_exceeds_wall_seconds:A2" in ev["disqualification_reasons"]

    # Public-safety boundary must reject local home paths before returning report.
    leaky = _make_block(
        "leaky-block",
        (1.0, 2.0, 2.0, 1.0),
        case_id="/Users/example/private/run",
    )
    with pytest.raises(ValueError, match="public safety boundary"):
        evaluate_abba_campaign([leaky], campaign_id="leak-check")


def test_campaign_preserves_negative_results_and_flags_monotony_vs_balanced_diversity() -> None:
    # Balanced 3-family campaign with 1 preserved negative block and 1 diagnostic block.
    blocks = [
        _make_block("b1", (100.0, 112.0, 114.0, 102.0), benchmark_family="edgebench", signal_axis="uplift_discriminator"),
        _make_block("b2", (50.0, 58.0, 57.0, 49.0), benchmark_family="frontiercs2", signal_axis="capability_probe"),
        _make_block("b3", (80.0, 74.0, 75.0, 81.0), benchmark_family="lhtb", signal_axis="regression_sentinel"),  # negative!
        _make_block(
            "b4-diag",
            (10.0, 15.0, 15.0, 10.0),
            benchmark_family="edgebench",
            slot_overrides={"A1": {"active_sec": 7200.0}},
        ),
    ]
    report = evaluate_abba_campaign(blocks, campaign_id="multi-bench-pilot")
    assert report["schema_version"] == SCHEMA_VERSION
    assert report["overview"]["formal_8h_blocks"] == 3
    assert report["overview"]["diagnostic_only_blocks"] == 1
    assert report["overview"]["disqualified_blocks"] == 0
    assert report["diversity_audit"]["diversity_balanced"] is True
    assert report["diversity_audit"]["warnings"] == []

    # Negative result must be preserved explicitly!
    neg = report["negative_and_neutral_results"]
    assert len(neg) == 1
    assert neg[0]["block_id"] == "b3"
    assert neg[0]["direction"] == "negative"
    assert neg[0]["signed_improvement"] == pytest.approx(-6.0)

    # Monotonous FFmpeg-only campaign must trigger diversity warnings.
    mono_blocks = [
        _make_block("m1", (1.0, 2.0, 2.0, 1.0), benchmark_family="ffmpeg", signal_axis="uplift_discriminator"),
        _make_block("m2", (1.0, 2.0, 2.0, 1.0), benchmark_family="grid", signal_axis="uplift_discriminator"),
    ]
    mono_report = evaluate_abba_campaign(mono_blocks, campaign_id="mono-check")
    assert mono_report["diversity_audit"]["diversity_balanced"] is False
    assert any("ffmpeg_grid_monotony_share" in w for w in mono_report["diversity_audit"]["warnings"])
    assert any("uncovered_signal_axes" in w for w in mono_report["diversity_audit"]["warnings"])

    md = render_abba_report_markdown(report)
    assert "Preserved Negative & Neutral Blocks" in md
    assert "`b3`" in md


def test_adapt_ckpt_ablation_summary_and_cli_entrypoint(tmp_path: Path) -> None:
    raw_summary = {
        "campaign_id": "cli-roundtrip-check",
        "factor_name": "session_retrieval",
        "benchmark_family": "frontiercs2",
        "case_id": "batch_local_counting",
        "signal_axis": "capability_probe",
        "score_polarity": "higher_is_better",
        "evidence_tier": "formal_local_subscription",
        "driver_kind": "codex_local_subscription",
        "checkpoint_info": {
            "checkpoint_sha256": "c" * 64,
            "frozen_judge_digest": "d" * 64,
        },
        "plan": {
            "model": "gpt-5.4",
            "reasoning_effort": "xhigh",
            "budget_policy": "active_8h_per_slot",
            "compute_origin": "local_fixed_subscription",
            "desktop_unchanged": True,
        },
        "slot_results": [
            {
                "pair_id": "pair-1",
                "abba_position": pos,
                "arm_id": "treatment_sr" if pos in {"B1", "B2"} else "baseline_raw",
                "peak_score": sc,
                "active_compute_seconds": 29_000.0,
                "total_wall_seconds": 30_200.0,
                "control_plane_overhead": {
                    "wall_overhead_ratio": 0.015,
                    "context_overhead_ratio": 0.012,
                    "tool_overhead_ratio": 0.010,
                },
                "billing_usd": "unknown",
                "remaining_tokens": None,
            }
            for pos, sc in (("A1", 70.0), ("B1", 76.0), ("B2", 77.0), ("A2", 71.0))
        ],
    }
    adapted = adapt_ckpt_ablation_summary(
        raw_summary,
        factor_name="session_retrieval",
        benchmark_family="frontiercs2",
        case_id="batch_local_counting",
    )
    assert len(adapted) == 1
    assert adapted[0]["block_id"] == "pair-1"

    inp = tmp_path / "summary.json"
    out = tmp_path / "report.json"
    inp.write_text(json.dumps(raw_summary), encoding="utf-8")

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.abba_statistics",
            "evaluate",
            "--input",
            str(inp),
            "--format",
            "markdown",
            "--output-json",
            str(out),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "ABBA Causal Statistics Report" in proc.stdout
    emitted = json.loads(out.read_text(encoding="utf-8"))
    assert emitted["overview"]["formal_8h_blocks"] == 1
    assert emitted["factor_summaries"]["session_retrieval"]["formal_mean_signed_improvement"] == pytest.approx(6.0)


def test_cross_pr_prefixed_overhead_metric_direction_and_study_manifest_cli(tmp_path: Path) -> None:
    """Verify PR #12184 control_plane_* overhead keys, PR #12102 metric_direction, and PR #12180 study manifests."""
    # 1. PR #12102 summary with metric_direction='lower_is_better' and PR #12184 control_plane_*_overhead_ratio keys.
    vliw_summary = {
        "campaign_id": "vliw-lower-is-better",
        "factor_name": "auto_fold",
        "benchmark_family": "edgebench",
        "case_id": "vliw_kernel_optimization",
        "metric_direction": "lower_is_better",
        "higher_is_better": False,
        "checkpoint_info": {"checkpoint_sha256": "a" * 64, "frozen_judge_digest": "b" * 64},
        "plan": {
            "model": "gpt-5.4",
            "reasoning_effort": "xhigh",
            "budget_policy": "active_8h_per_slot",
            "compute_origin": "local_fixed_subscription",
            "desktop_unchanged": True,
        },
        "slot_results": [
            {
                "pair_id": "vliw-pair-1",
                "abba_position": pos,
                "arm_id": "arm1_auto_fold" if pos in {"B1", "B2"} else "arm0_baseline",
                "peak_score": sc,
                "active_compute_seconds": 41_803.867,
                "control_plane_overhead": {
                    "control_plane_wall_overhead_ratio": 0.000321,
                    "control_plane_context_overhead_ratio": 0.000441,
                    "control_plane_tool_overhead_ratio": 0.001211,
                },
                "billing_usd": "unknown",
            }
            for pos, sc in (("A1", 1098.0), ("B1", 1090.0), ("B2", 1090.0), ("A2", 1098.0))
        ],
    }
    adapted = adapt_ckpt_ablation_summary(
        vliw_summary,
        factor_name="auto_fold",
        benchmark_family="edgebench",
        case_id="vliw_kernel_optimization",
    )
    ev = evaluate_abba_block(adapted[0])
    assert ev["qualification"] == "formal_8h_abba"
    assert ev["disqualification_reasons"] == []
    assert ev["diagnostic_reasons"] == []
    assert ev["statistics"]["score_polarity"] == "lower_is_better"
    assert ev["statistics"]["signed_improvement"] == pytest.approx(8.0)

    # 2. Exceeding 5% on PR #12184 control_plane_context_overhead_ratio (like real Dec-18 Grid 7.67%) must disqualify!
    grid_over = json.loads(json.dumps(adapted[0]))
    grid_over["slots"][1]["control_plane_overhead"]["control_plane_context_overhead_ratio"] = 0.076662
    ev_over = evaluate_abba_block(grid_over)
    assert ev_over["qualification"] == "disqualified"
    assert any("control_plane_overhead_ge_5pct" in r for r in ev_over["disqualification_reasons"])

    # 3. CLI evaluate directly consuming a PR #12180 benchmark_abba_study_manifest_v0 JSON file.
    manifest_json = {
        "schema_version": "benchmark_abba_study_manifest_v0",
        "study_id": "study_vliw_cli",
        "groups": [
            {
                "group_id": "auto_fold__vliw_deep_1098",
                "factor": "auto_fold",
                "task_id": "vliw_kernel_optimization",
                "stage": "deep_high_context",
                "checkpoint_sha256": "a" * 64,
                "frozen_judge_digest": "b" * 64,
                "model_id": "gpt-5.4",
                "reasoning_effort": "xhigh",
                "min_active_compute_seconds": 28800.0,
                "baseline_value": "off",
                "treatment_value": "watermark_75pct",
                "score_polarity": "lower_is_better",
                "slots": [
                    {
                        "position": pos,
                        "arm": "treatment" if pos in {"B1", "B2"} else "baseline",
                        "status": "completed",
                        "factor_settings": {
                            "auto_fold": "watermark_75pct" if pos in {"B1", "B2"} else "off",
                            "stride": "fixed_default",
                            "session_retrieval": "off",
                            "turn_memory": "off",
                        },
                        "active_compute_seconds": 29000.0,
                        "excluded_non_active_seconds": 1200.0,
                        "score": 1090.0 if pos in {"B1", "B2"} else 1098.0,
                        "observed_frozen_judge_digest": "b" * 64,
                        "control_plane_wall_overhead_ratio": 0.01,
                        "control_plane_context_overhead_ratio": 0.015,
                        "control_plane_tool_overhead_ratio": 0.012,
                        "billing_usd": "unknown",
                    }
                    for pos in ("A1", "B1", "B2", "A2")
                ],
            }
        ],
    }
    m_path = tmp_path / "study-manifest.json"
    m_path.write_text(json.dumps(manifest_json), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, "-m", "benchmark.runtime.abba_statistics", "evaluate", "--input", str(m_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    rep = json.loads(proc.stdout)
    assert rep["campaign_id"] == "study_vliw_cli"
    assert rep["overview"]["formal_8h_blocks"] == 1
    assert rep["factor_summaries"]["auto_fold"]["formal_mean_signed_improvement"] == pytest.approx(8.0)


def test_repeated_arm_factor_config_drift_in_b2_or_a2_disqualifies_formal_block() -> None:
    # Positive control: A1==A2 and B1==B2 with sole diff on declared factor `auto_fold`.
    clean_block = _make_block("clean-1", (10.0, 12.0, 12.0, 10.0), factor_name="auto_fold")
    clean_ev = evaluate_abba_block(clean_block)
    assert clean_ev["qualification"] == "formal_8h_abba"
    clean_camp = evaluate_abba_campaign([clean_block], campaign_id="clean-camp")
    assert clean_camp["overview"]["formal_8h_blocks"] == 1
    assert clean_camp["overview"]["formal_claim_eligible"] is True

    # Introducing a second factor (`session_retrieval=True`) in B1, B2, OR A2 MUST disqualify formal eligibility.
    for pos in ("B1", "B2", "A2"):
        is_b = pos in {"B1", "B2"}
        confounded = _make_block(
            f"confounded-{pos}",
            (10.0, 12.0, 12.0, 10.0),
            factor_name="auto_fold",
            slot_overrides={
                pos: {
                    "factor_config": {
                        "auto_fold": is_b,
                        "stride": "default",
                        "session_retrieval": True,
                    }
                }
            },
        )
        ev = evaluate_abba_block(confounded)
        assert ev["qualification"] == "disqualified", (pos, ev["disqualification_reasons"])
        camp = evaluate_abba_campaign([confounded], campaign_id=f"camp-{pos}")
        assert camp["overview"]["formal_8h_blocks"] == 0
        assert camp["overview"]["formal_claim_eligible"] is False

    # Sole changed key mismatching declared factor_name must also fail closed.
    wrong_key = _make_block("wrong-key", (10.0, 12.0, 12.0, 10.0), factor_name="stride")
    wrong_ev = evaluate_abba_block(wrong_key)
    assert wrong_ev["qualification"] == "disqualified"
    assert any("changed_key_mismatch" in r for r in wrong_ev["disqualification_reasons"])


def test_duplicate_block_ids_are_rejected_to_prevent_pseudoreplication(tmp_path: Path) -> None:
    single = _make_block("dup-block-1", (10.0, 12.0, 12.0, 10.0), factor_name="auto_fold")
    single_rep = evaluate_abba_campaign([single], campaign_id="single-control")
    assert single_rep["overview"]["formal_8h_blocks"] == 1
    assert single_rep["factor_summaries"]["auto_fold"]["formal_randomization_test"]["p_value_two_sided"] == pytest.approx(1.0)
    assert single_rep["factor_summaries"]["auto_fold"]["total_formal_active_compute_seconds"] == pytest.approx(115_680.0)

    # Feeding 6 copies of the same block_id must fail closed (never collapse p-value to 0.03125 or 6x active seconds).
    duplicated = [json.loads(json.dumps(single)) for _ in range(6)]
    with pytest.raises(ValueError, match="duplicate_block_id"):
        evaluate_abba_campaign(duplicated, campaign_id="dup-fail")

    dup_path = tmp_path / "dup-campaign.json"
    dup_path.write_text(json.dumps({"campaign_id": "dup-cli", "blocks": duplicated}), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, "-m", "benchmark.runtime.abba_statistics", "evaluate", "--input", str(dup_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    assert "duplicate_block_id" in proc.stderr

    # 6 genuinely distinct block_ids succeed normally with exact sign-flip p-value 2/2^6 = 0.03125.
    distinct = [
        _make_block(f"distinct-{idx}", (10.0, 12.0, 12.0, 10.0), factor_name="auto_fold")
        for idx in range(6)
    ]
    distinct_rep = evaluate_abba_campaign(distinct, campaign_id="distinct-6")
    assert distinct_rep["overview"]["formal_8h_blocks"] == 6
    assert distinct_rep["factor_summaries"]["auto_fold"]["formal_randomization_test"]["p_value_two_sided"] == pytest.approx(0.03125)


def test_formal_slot_min_seconds_cannot_be_lowered_below_28800_floor(tmp_path: Path) -> None:
    # 6 distinct auto_fold blocks with 3600s/slot active compute (scores 10, 12, 12, 10).
    short_blocks = [
        _make_block(
            f"short-block-{idx}",
            (10.0, 12.0, 12.0, 10.0),
            factor_name="auto_fold",
            slot_overrides={
                pos: {"active_sec": 3600.0, "wall_sec": 4200.0}
                for pos in ("A1", "B1", "B2", "A2")
            },
        )
        for idx in range(6)
    ]

    # 1. Under default 28,800s floor, all 6 blocks stay diagnostic_only (0 formal_8h_blocks, no formal claim).
    default_rep = evaluate_abba_campaign(short_blocks, campaign_id="short-default")
    assert default_rep["overview"]["formal_8h_blocks"] == 0
    assert default_rep["overview"]["diagnostic_only_blocks"] == 6
    assert default_rep["overview"]["formal_claim_eligible"] is False
    assert default_rep["factor_summaries"]["auto_fold"]["formal_randomization_test"]["p_value_two_sided"] is None

    # 2. Attempting to lower formal_slot_active_seconds_min below 28,800s MUST fail closed in API & CLI.
    with pytest.raises(ValueError, match="formal_slot_active_seconds_min_below_8h_floor"):
        evaluate_abba_block(short_blocks[0], formal_slot_active_seconds_min=3600.0)
    with pytest.raises(ValueError, match="formal_slot_active_seconds_min_below_8h_floor"):
        evaluate_abba_campaign(short_blocks, campaign_id="short-lowered", formal_slot_active_seconds_min=3600.0)

    short_path = tmp_path / "short.json"
    short_path.write_text(json.dumps({"campaign_id": "short-cli", "blocks": short_blocks}), encoding="utf-8")
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.abba_statistics",
            "evaluate",
            "--input",
            str(short_path),
            "--formal-slot-min-seconds",
            "3600",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    assert "formal_slot_active_seconds_min_below_8h_floor" in proc.stderr

    # 3. Raising the floor above 28,800s (e.g. 36,000s = 10h) remains allowed and demotes 28,920s blocks.
    strict_block = _make_block("strict-10h", (10.0, 12.0, 12.0, 10.0), factor_name="auto_fold")
    strict_ev = evaluate_abba_block(strict_block, formal_slot_active_seconds_min=36_000.0)
    assert strict_ev["qualification"] == "diagnostic_only"


def test_nan_deltas_unrounded_diversity_negative_billing_and_malformed_slot_fields_fail_closed() -> None:
    from benchmark.runtime.abba_statistics import audit_campaign_diversity, deterministic_bootstrap_ci

    # 1. NaN/inf/bool deltas MUST fail closed (never produce p_val=0.0 statistically_significant on NaN!).
    for bad in ([float("nan")] * 6, [1.0, float("inf"), 2.0], [True, False]):
        with pytest.raises(ValueError, match="finite number"):
            paired_sign_flip_p_value(bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="finite number"):
            deterministic_bootstrap_ci(bad)  # type: ignore[arg-type]

    # 2. Unrounded diversity boundary: 60004/100000 rounds to 0.6000 yet exceeds 0.60 -> MUST warn!
    dom_blocks = [
        {"formal_eligible": True, "benchmark_family": "vliw", "signal_axis": "context_strategy"}
    ] * 60004 + [
        {"formal_eligible": True, "benchmark_family": "lhtb", "signal_axis": "context_strategy"}
    ] * 39996
    div_dom = audit_campaign_diversity(dom_blocks)
    assert div_dom["dominant_benchmark_share"] == pytest.approx(0.6)
    assert any(w.startswith("single_benchmark_dominance:vliw:") for w in div_dom["warnings"])

    mono_blocks = [
        {"formal_eligible": True, "benchmark_family": "ffmpeg", "signal_axis": "context_strategy"}
    ] * 37502 + [
        {"formal_eligible": True, "benchmark_family": "grid", "signal_axis": "context_strategy"}
    ] * 37502 + [
        {"formal_eligible": True, "benchmark_family": "vliw", "signal_axis": "context_strategy"}
    ] * 24996
    div_mono = audit_campaign_diversity(mono_blocks)
    assert div_mono["ffmpeg_grid_combined_share"] == pytest.approx(0.75)
    assert any(w.startswith("ffmpeg_grid_monotony_share:") for w in div_mono["warnings"])

    # 3. Negative billing_usd / remaining_tokens MUST stay unknown / None; non-bool unsplit_retry_backoff &
    # non-mapping factor_config MUST disqualify the block.
    bad_slot_block = _make_block(
        "bad-billing-and-types",
        (10.0, 12.0, 12.0, 10.0),
        slot_overrides={
            "A1": {"billing_usd": -5.0, "remaining_tokens": -100, "unsplit_retry_backoff": "true"},
            "B1": {"factor_config": "invalid"},
        },
    )
    ev = evaluate_abba_block(bad_slot_block)
    assert ev["qualification"] == "disqualified"
    assert ev["billing_and_quota"]["billing_usd"] == "unknown"
    assert ev["billing_and_quota"]["remaining_tokens"] is None
    assert "invalid_unsplit_retry_backoff_type:A1" in ev["disqualification_reasons"]
    assert "invalid_factor_config_type:B1" in ev["disqualification_reasons"]
