from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

from benchmark.runtime.continuation_fairness_eval import (
    CONTINUATION_FAIRNESS_SCHEMA_VERSION,
    CaseTrajectoryRecord,
    compute_jain_fairness_index,
    evaluate_paired_continuation_fairness,
    render_continuation_fairness_markdown,
    summarize_arm,
)
from loopx.public_safe_text import TEXT_OWNER_CATEGORIES, classify_private_text


def _make_record(
    *,
    case_id: str,
    arm_id: str,
    model_id: str = "gpt-5.4",
    budget_tier: str = "8h_active",
    total_turns: int = 20,
    acceptance_met: bool = True,
    first_acceptance_turn: int | None = 12,
    closed_proactively: bool = False,
    closeout_turn: int | None = None,
    active_compute_ms: int = 28_800_000,
    excluded_non_active_ms: int = 1_200_000,
    wasted_active_ms_after_acceptance: int = 0,
    agent_turn_counts: dict[str, int] | None = None,
    priority_inversion_count: int = 0,
    control_plane_overhead_ratio: float | None = 0.018,
) -> CaseTrajectoryRecord:
    return CaseTrajectoryRecord(
        case_id=case_id,
        arm_id=arm_id,
        model_id=model_id,
        budget_tier=budget_tier,
        total_turns=total_turns,
        acceptance_met=acceptance_met,
        first_acceptance_turn=first_acceptance_turn,
        closed_proactively=closed_proactively,
        closeout_turn=closeout_turn,
        active_compute_ms=active_compute_ms,
        excluded_non_active_ms=excluded_non_active_ms,
        wasted_active_ms_after_acceptance=wasted_active_ms_after_acceptance,
        agent_turn_counts=agent_turn_counts if agent_turn_counts is not None else {"a": 10, "b": 10},
        priority_inversion_count=priority_inversion_count,
        control_plane_overhead_ratio=control_plane_overhead_ratio,
    )


def test_paired_improvement_across_closeout_waste_and_fairness() -> None:
    baseline = [
        _make_record(
            case_id="case_vliw_deep",
            arm_id="baseline",
            total_turns=24,
            acceptance_met=True,
            first_acceptance_turn=14,
            closed_proactively=False,
            closeout_turn=None,
            active_compute_ms=30_000_000,
            wasted_active_ms_after_acceptance=9_000_000,
            agent_turn_counts={"agent_a": 24, "agent_b": 0},
            priority_inversion_count=2,
            control_plane_overhead_ratio=0.022,
        ),
        _make_record(
            case_id="case_frontier_mid",
            arm_id="baseline",
            total_turns=18,
            acceptance_met=True,
            first_acceptance_turn=12,
            closed_proactively=True,
            closeout_turn=16,
            active_compute_ms=28_800_000,
            wasted_active_ms_after_acceptance=4_000_000,
            agent_turn_counts={"agent_a": 15, "agent_b": 3},
            priority_inversion_count=1,
            control_plane_overhead_ratio=0.019,
        ),
    ]
    treatment = [
        _make_record(
            case_id="case_vliw_deep",
            arm_id="treatment",
            total_turns=15,
            acceptance_met=True,
            first_acceptance_turn=14,
            closed_proactively=True,
            closeout_turn=15,
            active_compute_ms=22_000_000,
            wasted_active_ms_after_acceptance=1_000_000,
            agent_turn_counts={"agent_a": 8, "agent_b": 7},
            priority_inversion_count=0,
            control_plane_overhead_ratio=0.024,
        ),
        _make_record(
            case_id="case_frontier_mid",
            arm_id="treatment",
            total_turns=13,
            acceptance_met=True,
            first_acceptance_turn=12,
            closed_proactively=True,
            closeout_turn=13,
            active_compute_ms=25_000_000,
            wasted_active_ms_after_acceptance=800_000,
            agent_turn_counts={"agent_a": 7, "agent_b": 6},
            priority_inversion_count=0,
            control_plane_overhead_ratio=0.021,
        ),
    ]

    report = evaluate_paired_continuation_fairness(baseline, treatment)
    assert report.schema_version == CONTINUATION_FAIRNESS_SCHEMA_VERSION
    assert report.verdict == "improved"
    assert report.regression_flags == ()
    assert set(report.improvement_signals) == {
        "unnecessary_continuation_reduced",
        "wasted_active_compute_saved",
        "jain_fairness_improved",
        "peer_starvation_reduced",
        "priority_inversions_reduced",
    }
    assert report.net_saved_active_ms == 11_800_000
    assert report.net_saved_wasted_active_ms == 11_200_000
    assert report.baseline.mean_unnecessary_continuation_turns == pytest.approx(7.0)
    assert report.treatment.mean_unnecessary_continuation_turns == pytest.approx(1.0)
    assert report.treatment.proactive_closeout_precision == pytest.approx(1.0)
    assert report.treatment.proactive_closeout_recall == pytest.approx(1.0)
    assert report.delta_starvation_agent_instances == -1
    assert report.delta_priority_inversions == -3
    assert report.treatment.control_plane_overhead_under_5pct is True

    md = render_continuation_fairness_markdown(report)
    assert "# Paired Continuation, Proactive Closeout & Slot Fairness Evaluation" in md
    assert classify_private_text(md, categories=TEXT_OWNER_CATEGORIES) is None
    assert classify_private_text(json.dumps(report.to_dict()), categories=TEXT_OWNER_CATEGORIES) is None


def test_premature_closeout_and_overhead_regression_prevent_improved_verdict() -> None:
    baseline = [
        _make_record(
            case_id="case_a",
            arm_id="baseline",
            total_turns=20,
            acceptance_met=True,
            first_acceptance_turn=14,
            closed_proactively=False,
            closeout_turn=None,
            active_compute_ms=20_000_000,
            wasted_active_ms_after_acceptance=5_000_000,
            agent_turn_counts={"a": 10, "b": 10},
            control_plane_overhead_ratio=0.02,
        )
    ]
    treatment = [
        _make_record(
            case_id="case_a",
            arm_id="treatment",
            total_turns=10,
            acceptance_met=False,
            first_acceptance_turn=None,
            closed_proactively=True,
            closeout_turn=10,
            active_compute_ms=10_000_000,
            wasted_active_ms_after_acceptance=0,
            agent_turn_counts={"a": 10, "b": 0},
            priority_inversion_count=1,
            control_plane_overhead_ratio=0.062,
        )
    ]

    report = evaluate_paired_continuation_fairness(baseline, treatment)
    assert report.verdict == "mixed"
    assert set(report.regression_flags) == {
        "acceptance_rate_regressed",
        "premature_closeout_regressed",
        "starvation_regressed",
        "fairness_regressed",
        "priority_inversion_regressed",
        "control_plane_overhead_exceeded_5pct",
    }
    assert report.treatment.proactive_closeout_precision == pytest.approx(0.0)
    assert report.treatment.proactive_closeout_recall is None
    assert report.treatment.control_plane_overhead_under_5pct is False


def test_comparability_and_record_invariant_guards_fail_closed() -> None:
    b = [_make_record(case_id="c1", arm_id="baseline", model_id="gpt-5.4")]
    t_wrong_model = [_make_record(case_id="c1", arm_id="treatment", model_id="gemini-3")]
    with pytest.raises(ValueError, match="model_id mismatch"):
        evaluate_paired_continuation_fairness(b, t_wrong_model)

    t_wrong_tier = [_make_record(case_id="c1", arm_id="treatment", budget_tier="12h_active")]
    with pytest.raises(ValueError, match="budget_tier mismatch"):
        evaluate_paired_continuation_fairness(b, t_wrong_tier)

    t_wrong_case = [_make_record(case_id="c2", arm_id="treatment")]
    with pytest.raises(ValueError, match="Paired case_id mismatch"):
        evaluate_paired_continuation_fairness(b, t_wrong_case)

    with pytest.raises(ValueError, match="wasted_active_ms_after_acceptance cannot exceed"):
        _make_record(
            case_id="c_bad",
            arm_id="baseline",
            active_compute_ms=1000,
            wasted_active_ms_after_acceptance=2000,
        )

    with pytest.raises(ValueError, match="first_acceptance_turn must be null"):
        _make_record(
            case_id="c_bad2",
            arm_id="baseline",
            acceptance_met=False,
            first_acceptance_turn=3,
        )


def test_jain_fairness_index_and_single_agent_unmeasured_preservation() -> None:
    assert compute_jain_fairness_index([5, 5, 5]) == pytest.approx(1.0)
    assert compute_jain_fairness_index([10, 0]) == pytest.approx(0.5)
    assert compute_jain_fairness_index([10]) is None
    assert compute_jain_fairness_index([0, 0]) is None

    b = [
        _make_record(
            case_id="single",
            arm_id="baseline",
            agent_turn_counts={"solo": 12},
            control_plane_overhead_ratio=None,
        )
    ]
    t = [
        _make_record(
            case_id="single",
            arm_id="treatment",
            agent_turn_counts={"solo": 12},
            control_plane_overhead_ratio=None,
        )
    ]
    report = evaluate_paired_continuation_fairness(b, t)
    assert report.verdict == "neutral"
    assert report.baseline.mean_jain_fairness_index is None
    assert report.baseline.starvation_case_rate is None
    assert report.baseline.control_plane_overhead_under_5pct is None


def test_cli_json_markdown_and_fail_on_regression_exit_code(tmp_path: Path) -> None:
    base_json = tmp_path / "baseline.json"
    treat_json = tmp_path / "treatment.json"
    reg_json = tmp_path / "regressed.json"

    base_case = {
        "case_id": "cli_case_1",
        "model_id": "gpt-5.4",
        "budget_tier": "8h_active",
        "total_turns": 20,
        "acceptance_met": True,
        "first_acceptance_turn": 12,
        "closed_proactively": False,
        "closeout_turn": None,
        "active_compute_ms": 20_000_000,
        "excluded_non_active_ms": 500_000,
        "wasted_active_ms_after_acceptance": 6_000_000,
        "agent_turn_counts": {"a": 16, "b": 4},
        "priority_inversion_count": 1,
        "control_plane_overhead_ratio": 0.02,
    }
    good_treat = {
        **base_case,
        "total_turns": 13,
        "closed_proactively": True,
        "closeout_turn": 13,
        "active_compute_ms": 14_500_000,
        "wasted_active_ms_after_acceptance": 500_000,
        "agent_turn_counts": {"a": 7, "b": 6},
        "priority_inversion_count": 0,
    }
    bad_treat = {
        **base_case,
        "total_turns": 8,
        "acceptance_met": False,
        "first_acceptance_turn": None,
        "closed_proactively": True,
        "closeout_turn": 8,
        "active_compute_ms": 8_000_000,
        "wasted_active_ms_after_acceptance": 0,
        "agent_turn_counts": {"a": 8, "b": 0},
    }

    base_json.write_text(json.dumps({"arm_id": "baseline", "cases": [base_case]}), encoding="utf-8")
    treat_json.write_text(json.dumps({"arm_id": "treatment", "cases": [good_treat]}), encoding="utf-8")
    reg_json.write_text(json.dumps({"arm_id": "treatment", "cases": [bad_treat]}), encoding="utf-8")

    ok_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.continuation_fairness_eval",
            "--baseline",
            str(base_json),
            "--treatment",
            str(treat_json),
            "--fail-on-regression",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert ok_proc.returncode == 0, ok_proc.stderr
    parsed = json.loads(ok_proc.stdout)
    assert parsed["verdict"] == "improved"
    assert str(tmp_path) not in ok_proc.stdout

    reg_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.continuation_fairness_eval",
            "--baseline",
            str(base_json),
            "--treatment",
            str(reg_json),
            "--format",
            "markdown",
            "--fail-on-regression",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert reg_proc.returncode == 2
    assert "premature_closeout_regressed" in reg_proc.stdout
    assert str(tmp_path) not in reg_proc.stdout


def test_partial_arm_and_3d_effort_overhead_fail_closed() -> None:
    # 1. Partial arm coverage (1 of 2 cases measured <5%) must stay None (never True).
    c1 = CaseTrajectoryRecord.from_mapping(
        {
            "case_id": "vliw_1",
            "arm_id": "treat",
            "model_id": "gpt-pro",
            "budget_tier": "8h_active",
            "total_turns": 10,
            "acceptance_met": True,
            "first_acceptance_turn": 8,
            "closed_proactively": True,
            "closeout_turn": 8,
            "effort": {
                "active_compute_ms": 41_803_867,
                "excluded_non_active_ms": 66_876_285,
                "control_plane_wall_overhead_ratio": 0.000321,
                "control_plane_context_overhead_ratio": 0.000441,
                "control_plane_tool_overhead_ratio": 0.001211,
            },
        }
    )
    c2_unmeasured = CaseTrajectoryRecord.from_mapping(
        {
            "case_id": "grid_1",
            "arm_id": "treat",
            "model_id": "gpt-pro",
            "budget_tier": "8h_active",
            "total_turns": 10,
            "acceptance_met": True,
            "first_acceptance_turn": 9,
            "closed_proactively": True,
            "closeout_turn": 9,
            "active_compute_ms": 16_389_511,
            "excluded_non_active_ms": 411_190,
        }
    )
    partial_summary = summarize_arm([c1, c2_unmeasured])
    assert partial_summary.max_control_plane_overhead_ratio == pytest.approx(0.001211)
    assert partial_summary.control_plane_overhead_under_5pct is None

    # 2. Complete 3D effort <5% certifies True.
    full_3d_summary = summarize_arm([c1])
    assert full_3d_summary.control_plane_overhead_under_5pct is True

    # 3. Partial 3D effort (<5% on 2 dims, 1 dim missing) must stay None.
    c_partial_3d = CaseTrajectoryRecord.from_mapping(
        {
            "case_id": "partial_3d",
            "arm_id": "treat",
            "model_id": "gpt-pro",
            "budget_tier": "8h_active",
            "total_turns": 5,
            "acceptance_met": True,
            "first_acceptance_turn": 4,
            "closed_proactively": True,
            "closeout_turn": 4,
            "effort": {
                "active_compute_ms": 10_000,
                "control_plane_wall_overhead_ratio": 0.01,
                "control_plane_tool_overhead_ratio": 0.02,
            },
        }
    )
    assert summarize_arm([c_partial_3d]).control_plane_overhead_under_5pct is None

    # 4. Partial 3D effort with a >=5% context violation (real Grid 7.67%) must fail closed as False
    #    and trigger control_plane_overhead_exceeded_5pct regression flag.
    c_base = CaseTrajectoryRecord.from_mapping(
        {
            "case_id": "grid_1",
            "arm_id": "base",
            "model_id": "gpt-pro",
            "budget_tier": "8h_active",
            "total_turns": 10,
            "acceptance_met": True,
            "first_acceptance_turn": 9,
            "closed_proactively": False,
            "closeout_turn": None,
            "active_compute_ms": 16_389_511,
            "control_plane_overhead_ratio": 0.01,
        }
    )
    c_grid_over = CaseTrajectoryRecord.from_mapping(
        {
            "case_id": "grid_1",
            "arm_id": "treat",
            "model_id": "gpt-pro",
            "budget_tier": "8h_active",
            "total_turns": 10,
            "acceptance_met": True,
            "first_acceptance_turn": 9,
            "closed_proactively": True,
            "closeout_turn": 9,
            "effort": {
                "active_compute_ms": 16_389_511,
                "excluded_non_active_ms": 411_190,
                "control_plane_context_overhead_ratio": 0.076662,
            },
        }
    )
    rep = evaluate_paired_continuation_fairness([c_base], [c_grid_over])
    assert rep.treatment.control_plane_overhead_under_5pct is False
    assert "control_plane_overhead_exceeded_5pct" in rep.regression_flags


def test_dropping_zero_turn_peer_cannot_claim_starvation_reduction() -> None:
    base_starved = [
        _make_record(
            case_id="starve_case",
            arm_id="baseline",
            total_turns=20,
            first_acceptance_turn=12,
            agent_turn_counts={"a": 20, "b": 0},
        )
    ]
    # 1. Identical 20/0 control -> neutral.
    treat_same = [
        _make_record(
            case_id="starve_case",
            arm_id="treatment",
            total_turns=20,
            first_acceptance_turn=12,
            agent_turn_counts={"a": 20, "b": 0},
        )
    ]
    same_report = evaluate_paired_continuation_fairness(base_starved, treat_same)
    assert same_report.verdict == "neutral"
    assert same_report.improvement_signals == ()

    # 2. Omitting the zero-turn peer key in treatment MUST fail closed (never credit peer_starvation_reduced).
    treat_dropped_peer = [
        _make_record(
            case_id="starve_case",
            arm_id="treatment",
            total_turns=20,
            first_acceptance_turn=12,
            agent_turn_counts={"a": 20},
        )
    ]
    with pytest.raises(ValueError, match="agent_turn_counts peer set mismatch"):
        evaluate_paired_continuation_fairness(base_starved, treat_dropped_peer)

    # 3. Real rebalance 20/0 -> 10/10 over identical peers -> improved (both Jain & starvation).
    treat_balanced = [
        _make_record(
            case_id="starve_case",
            arm_id="treatment",
            total_turns=20,
            first_acceptance_turn=12,
            agent_turn_counts={"a": 10, "b": 10},
        )
    ]
    improved_report = evaluate_paired_continuation_fairness(base_starved, treat_balanced)
    assert improved_report.verdict == "improved"
    assert set(improved_report.improvement_signals) == {
        "jain_fairness_improved",
        "peer_starvation_reduced",
    }


def test_omitted_treatment_wasted_active_ms_cannot_claim_savings(tmp_path: Path) -> None:
    common = {
        "case_id": "waste_case",
        "model_id": "gpt-5.4",
        "budget_tier": "8h_active",
        "total_turns": 10,
        "acceptance_met": True,
        "first_acceptance_turn": 5,
        "closed_proactively": False,
        "closeout_turn": None,
        "active_compute_ms": 1000,
        "excluded_non_active_ms": 0,
        "agent_turn_counts": {"a": 5, "b": 5},
        "priority_inversion_count": 0,
        "control_plane_overhead_ratio": 0.01,
    }
    base_path = tmp_path / "base.json"
    same_path = tmp_path / "treat_400.json"
    missing_path = tmp_path / "treat_missing.json"
    zero_path = tmp_path / "treat_0.json"

    base_path.write_text(
        json.dumps({"arm_id": "baseline", "cases": [{**common, "wasted_active_ms_after_acceptance": 400}]}),
        encoding="utf-8",
    )
    same_path.write_text(
        json.dumps({"arm_id": "treatment", "cases": [{**common, "wasted_active_ms_after_acceptance": 400}]}),
        encoding="utf-8",
    )
    missing_path.write_text(
        json.dumps({"arm_id": "treatment", "cases": [dict(common)]}),
        encoding="utf-8",
    )
    zero_path.write_text(
        json.dumps({"arm_id": "treatment", "cases": [{**common, "wasted_active_ms_after_acceptance": 0}]}),
        encoding="utf-8",
    )

    def _run(treat_p: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "benchmark.runtime.continuation_fairness_eval",
                "--baseline",
                str(base_path),
                "--treatment",
                str(treat_p),
                "--fail-on-regression",
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    # 1. 400 vs 400 -> neutral (exit 0).
    p_same = _run(same_path)
    assert p_same.returncode == 0, p_same.stderr
    assert json.loads(p_same.stdout)["verdict"] == "neutral"

    # 2. 400 vs omitted -> fail closed (non-zero exit, never credits wasted_active_compute_saved).
    p_miss = _run(missing_path)
    assert p_miss.returncode != 0
    assert "wasted_active_ms_after_acceptance measurement mismatch" in p_miss.stderr

    # 3. 400 vs explicit 0 -> improved with wasted_active_compute_saved (exit 0).
    p_zero = _run(zero_path)
    assert p_zero.returncode == 0, p_zero.stderr
    parsed_zero = json.loads(p_zero.stdout)
    assert parsed_zero["verdict"] == "improved"
    assert "wasted_active_compute_saved" in parsed_zero["improvement_signals"]


def test_omitted_priority_inversion_count_cannot_claim_improvement_or_regression(tmp_path: Path) -> None:
    common = {
        "case_id": "inversion_case",
        "model_id": "gpt-5.4",
        "budget_tier": "8h_active",
        "total_turns": 10,
        "acceptance_met": True,
        "first_acceptance_turn": 5,
        "closed_proactively": False,
        "closeout_turn": None,
        "active_compute_ms": 1000,
        "excluded_non_active_ms": 0,
        "wasted_active_ms_after_acceptance": 200,
        "agent_turn_counts": {"a": 5, "b": 5},
        "control_plane_overhead_ratio": 0.01,
    }
    base_2 = tmp_path / "base_2.json"
    base_omit = tmp_path / "base_omit.json"
    treat_2 = tmp_path / "treat_2.json"
    treat_omit = tmp_path / "treat_omit.json"
    treat_0 = tmp_path / "treat_0.json"

    base_2.write_text(json.dumps({"arm_id": "baseline", "cases": [{**common, "priority_inversion_count": 2}]}), encoding="utf-8")
    base_omit.write_text(json.dumps({"arm_id": "baseline", "cases": [dict(common)]}), encoding="utf-8")
    treat_2.write_text(json.dumps({"arm_id": "treatment", "cases": [{**common, "priority_inversion_count": 2}]}), encoding="utf-8")
    treat_omit.write_text(json.dumps({"arm_id": "treatment", "cases": [dict(common)]}), encoding="utf-8")
    treat_0.write_text(json.dumps({"arm_id": "treatment", "cases": [{**common, "priority_inversion_count": 0}]}), encoding="utf-8")

    def _run(bp: Path, tp: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "benchmark.runtime.continuation_fairness_eval",
                "--baseline",
                str(bp),
                "--treatment",
                str(tp),
                "--fail-on-regression",
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    # 1. 2 vs 2 -> neutral (exit 0).
    p_same = _run(base_2, treat_2)
    assert p_same.returncode == 0, p_same.stderr
    assert json.loads(p_same.stdout)["verdict"] == "neutral"

    # 2. 2 vs omitted treatment -> fail closed (never claims priority_inversions_reduced).
    p_omit_treat = _run(base_2, treat_omit)
    assert p_omit_treat.returncode != 0
    assert "priority_inversion_count measurement mismatch" in p_omit_treat.stderr

    # 3. omitted baseline vs 2 -> fail closed (never falsely reports regression / exit 2 from regression).
    p_omit_base = _run(base_omit, treat_2)
    assert p_omit_base.returncode != 0
    assert "priority_inversion_count measurement mismatch" in p_omit_base.stderr

    # 4. 2 vs explicit 0 -> improved with priority_inversions_reduced (exit 0).
    p_zero = _run(base_2, treat_0)
    assert p_zero.returncode == 0, p_zero.stderr
    parsed_zero = json.loads(p_zero.stdout)
    assert parsed_zero["verdict"] == "improved"
    assert "priority_inversions_reduced" in parsed_zero["improvement_signals"]


def test_overhead_ratio_over_1_non_bool_measured_flags_and_non_str_agent_keys_fail_closed() -> None:
    from typing import Any

    def _build(**overrides: Any) -> CaseTrajectoryRecord:
        base: dict[str, Any] = {
            "case_id": "bad-case",
            "arm_id": "baseline",
            "model_id": "gpt-5.4",
            "budget_tier": "8h_active",
            "total_turns": 10,
            "acceptance_met": True,
            "first_acceptance_turn": 5,
            "closed_proactively": False,
            "closeout_turn": None,
            "active_compute_ms": 1000,
            "excluded_non_active_ms": 0,
            "wasted_active_ms_after_acceptance": 0,
            "agent_turn_counts": {"a": 5, "b": 5},
        }
        base.update(overrides)
        return CaseTrajectoryRecord(**base)

    # 1. Overhead ratios > 1.0 (e.g. percentage 5.0 instead of 0.05) MUST fail closed.
    for field in (
        "control_plane_overhead_ratio",
        "control_plane_wall_overhead_ratio",
        "control_plane_context_overhead_ratio",
        "control_plane_tool_overhead_ratio",
    ):
        with pytest.raises(ValueError, match="must be <= 1.0"):
            _build(**{field: 1.05})

    # 2. Non-bool measured flags or unmeasured flag paired with non-zero count MUST fail closed.
    with pytest.raises(ValueError, match="wasted_active_ms_measured must be a boolean"):
        _build(wasted_active_ms_measured="false")
    with pytest.raises(ValueError, match="priority_inversion_count_measured must be a boolean"):
        _build(priority_inversion_count_measured="false")
    with pytest.raises(ValueError, match="wasted_active_ms_after_acceptance must be 0"):
        _build(wasted_active_ms_measured=False, wasted_active_ms_after_acceptance=10)
    with pytest.raises(ValueError, match="priority_inversion_count must be 0"):
        _build(priority_inversion_count_measured=False, priority_inversion_count=1)

    # 3. Non-string agent_turn_counts keys MUST NOT silently coerce via str(k) and collide.
    with pytest.raises(ValueError, match="agent_turn_counts keys must be strings"):
        CaseTrajectoryRecord.from_mapping(
            {
                "case_id": "non-str-key",
                "arm_id": "baseline",
                "model_id": "gpt-5.4",
                "budget_tier": "8h_active",
                "total_turns": 4,
                "acceptance_met": True,
                "first_acceptance_turn": 2,
                "closed_proactively": False,
                "closeout_turn": None,
                "active_compute_ms": 1000,
                "excluded_non_active_ms": 0,
                "agent_turn_counts": {1: 2, "1": 3},
            }
        )
