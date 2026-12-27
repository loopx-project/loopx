from __future__ import annotations

from dataclasses import replace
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


@pytest.mark.parametrize(("total", "verdict"), [(800, "improved"), (1000, "improved"), (2000, "mixed")])
def test_waste_savings_cannot_hide_higher_total_active_cost(total: int, verdict: str) -> None:
    baseline = _make_record(case_id="same", arm_id="a", active_compute_ms=1000, wasted_active_ms_after_acceptance=400)
    treatment = _make_record(case_id="same", arm_id="b", active_compute_ms=total)
    report = evaluate_paired_continuation_fairness([baseline], [treatment])
    assert report.net_saved_wasted_active_ms == 400
    assert report.net_saved_active_ms == 1000 - total
    assert report.verdict == verdict
    assert ("active_compute_increased" in report.regression_flags) == (total > 1000)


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
    assert report.verdict == "regressed"
    assert report.improvement_signals == ()  # Missing acceptance is not a saving.
    assert report.net_saved_wasted_active_ms is None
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


def _run_cli(baseline: Path, treatment: Path, *options: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable, "-m", "benchmark.runtime.continuation_fairness_eval",
            "--baseline", str(baseline), "--treatment", str(treatment),
            *options, "--fail-on-regression",
        ],
        capture_output=True, text=True, check=False,
    )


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

    ok_proc = _run_cli(base_json, treat_json)
    assert ok_proc.returncode == 0, ok_proc.stderr
    parsed = json.loads(ok_proc.stdout)
    assert parsed["verdict"] == "improved"
    assert str(tmp_path) not in ok_proc.stdout

    reg_proc = _run_cli(base_json, reg_json, "--format", "markdown")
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
    base = _make_record(case_id="starve_case", arm_id="baseline", agent_turn_counts={"a": 20, "b": 0})
    same = replace(base, arm_id="treatment")
    report = evaluate_paired_continuation_fairness([base], [same])
    assert report.verdict == "neutral"
    assert report.improvement_signals == ()
    with pytest.raises(ValueError, match="agent_turn_counts peer set mismatch"):
        evaluate_paired_continuation_fairness([base], [replace(same, agent_turn_counts={"a": 20})])

    balanced = replace(same, agent_turn_counts={"a": 10, "b": 10})
    improved = evaluate_paired_continuation_fairness([base], [balanced])
    assert improved.verdict == "improved"
    assert set(improved.improvement_signals) == {"jain_fairness_improved", "peer_starvation_reduced"}


@pytest.mark.parametrize(("metric", "value", "gain", "loss"), [
    ("wasted_active_ms_after_acceptance", 400, "wasted_active_compute_saved", "wasted_active_compute_increased"),
    ("priority_inversion_count", 2, "priority_inversions_reduced", "priority_inversion_regressed"),
])
def test_cli_paired_measurements(tmp_path: Path, metric: str, value: int, gain: str, loss: str) -> None:
    common = dict(case_id="paired", model_id="fixed", budget_tier="8h_active", total_turns=10,
                  acceptance_met=True, first_acceptance_turn=5, closed_proactively=False,
                  active_compute_ms=1000, agent_turn_counts={"a": 5, "b": 5},
                  control_plane_overhead_ratio=0.01, priority_inversion_count=0,
                  wasted_active_ms_after_acceptance=200)
    del common[metric]

    def run(before: int | None, after: int | None) -> subprocess.CompletedProcess[str]:
        paths = [tmp_path / "baseline.json", tmp_path / "treatment.json"]
        for path, count in zip(paths, (before, after), strict=True):
            case = common if count is None else {**common, metric: count}
            path.write_text(json.dumps({"arm_id": path.stem, "cases": [case]}), encoding="utf-8")
        return _run_cli(*paths)

    for before, after in [(value, None), (None, value)]:
        missing = run(before, after)
        assert missing.returncode != 0
        assert f"{metric} measurement mismatch" in missing.stderr
    for before, after, verdict, code in [
        (value, value, "neutral", 0), (value, 0, "improved", 0), (0, value, "regressed", 2),
    ]:
        result = run(before, after)
        assert result.returncode == code, result.stderr
        report = json.loads(result.stdout)
        assert report["verdict"] == verdict
        assert report["improvement_signals"] == ([gain] if before > after else [])
        assert report["regression_flags"] == ([loss] if before < after else [])


def test_fairer_allocation_with_more_waste_is_a_tradeoff() -> None:
    base = _make_record(case_id="same", arm_id="a", agent_turn_counts={"a": 16, "b": 4})
    fair = replace(base, arm_id="b", agent_turn_counts={"a": 10, "b": 10},
                   wasted_active_ms_after_acceptance=10_000)
    report = evaluate_paired_continuation_fairness([base], [fair])
    assert report.verdict == "mixed"
    assert report.regression_flags == ("wasted_active_compute_increased",)
    assert report.improvement_signals == ("jain_fairness_improved",)


def test_post_acceptance_metrics_require_the_same_successful_cases() -> None:
    passed = _make_record(case_id="one", arm_id="a", wasted_active_ms_after_acceptance=400)
    failed = replace(passed, acceptance_met=False, first_acceptance_turn=None, wasted_active_ms_after_acceptance=0)
    other = replace(failed, case_id="two")
    base = [passed, other]
    treatment = [replace(other, arm_id="b", acceptance_met=True, first_acceptance_turn=20),
                 replace(failed, arm_id="b")]
    report = evaluate_paired_continuation_fairness(base, treatment)
    assert report.verdict == "neutral"
    assert report.delta_mean_unnecessary_continuation_turns is None
    assert report.net_saved_wasted_active_ms is None
    assert all(d.net_saved_wasted_active_ms is None for d in report.case_deltas)

    # Partial coverage must not turn a known saving on one case into a total saving.
    unknown = replace(passed, case_id="three", wasted_active_ms_measured=False, wasted_active_ms_after_acceptance=0)
    report = evaluate_paired_continuation_fairness(
        [passed, unknown], [replace(passed, arm_id="b", wasted_active_ms_after_acceptance=0), replace(unknown, arm_id="b")]
    )
    assert report.verdict == "neutral"
    assert report.baseline.wasted_active_ratio is None
    assert report.net_saved_wasted_active_ms is None
    assert report.case_deltas[0].net_saved_wasted_active_ms == 400
    assert "n/a" in render_continuation_fairness_markdown(report)


def test_extra_turns_and_jain_compare_only_defined_pairs() -> None:
    base = _make_record(case_id="one", arm_id="a")
    later = replace(base, arm_id="b", first_acceptance_turn=11)
    report = evaluate_paired_continuation_fairness([base], [later])
    assert report.delta_mean_unnecessary_continuation_turns == 1
    assert report.regression_flags == ("unnecessary_continuation_increased",)

    idle = replace(base, case_id="two", agent_turn_counts={"a": 0, "b": 0})
    busy = replace(idle, arm_id="b", agent_turn_counts={"a": 20, "b": 0})
    report = evaluate_paired_continuation_fairness([base, idle], [busy, replace(base, arm_id="b")])
    assert report.delta_mean_jain_fairness_index == 0
    assert report.improvement_signals == ("peer_starvation_reduced",)
    assert report.regression_flags == ()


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
