"""Unit and CLI integration tests for diversified cross-benchmark ABBA campaign planner."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import pytest

from benchmark.runtime.diversified_campaign_planner import (
    CANONICAL_SINGLE_FACTORS,
    DIVERSIFIED_CAMPAIGN_PLAN_SCHEMA_VERSION,
    FORMAL_ABBA_SLOT_MIN_ACTIVE_SECONDS,
    load_golden_cases_catalog,
    main,
    plan_diversified_campaign,
    render_campaign_plan_markdown,
)


def _board_row(
    *,
    benchmark_id: str,
    case_id: str,
    run_id: str,
    score: float,
) -> dict[str, object]:
    return {
        "schema_version": "benchmark_experiment_board_row_v0",
        "benchmark_id": benchmark_id,
        "study_id": "study-historical-concentration",
        "case_id": case_id,
        "run_id": run_id,
        "arm_id": "baseline",
        "arm_role": "baseline",
        "attempt": 1,
        "status": "completed",
        "observed_at": "2026-12-20T00:00:00Z",
        "model_id": "solver-model-v1",
        "protocol_id": "proto-v1",
        "comparison_protocol_id": "proto-v1",
        "claim_scope": "matched_study",
        "primary_metric": "score",
        "guardrail_metrics": [],
        "metrics": {"score": {"value": score, "unit": "pts", "higher_is_better": True}},
        "countability": {
            "integrity_qualified": True,
            "official_result_present": True,
            "score_countable": True,
        },
        "treatment_fidelity": "not_applicable",
        "effort": {"duration_ms": 1000, "agent_steps": 5},
        "insight": {
            "status": "complete",
            "classification": "mechanism-verified",
            "artifact_ref": f"{run_id}-insight.json",
        },
    }


def test_long_horizon_campaign_spans_four_benchmarks_and_enforces_8h_abba_floor() -> None:
    catalog = load_golden_cases_catalog()
    plan = plan_diversified_campaign(catalog, budget_tier="long_horizon", max_cases=4)

    assert plan["schema_version"] == DIVERSIFIED_CAMPAIGN_PLAN_SCHEMA_VERSION
    assert plan["catalog_version"] == 3
    assert plan["formal_abba"] is True

    div = plan["diversity_audit"]
    assert div["selected_case_count"] == 4
    assert div["distinct_benchmark_count"] == 4
    assert set(div["distinct_benchmarks"]) == {"edgebench", "frontiercs2", "lhtb", "swe-marathon"}
    assert div["regression_sentinel_included"] is True
    assert div["monotony_avoided"] is True
    assert div["diversity_gate_passed"] is True

    cap = plan["capacity_summary"]
    assert cap["case_count"] == 4
    assert cap["factor_count"] == 4
    assert cap["factors"] == list(CANONICAL_SINGLE_FACTORS)
    assert cap["total_abba_blocks"] == 16
    assert cap["total_slots"] == 64
    assert cap["min_active_compute_seconds_per_slot"] == FORMAL_ABBA_SLOT_MIN_ACTIVE_SECONDS
    assert cap["total_min_active_compute_seconds"] == 16 * 4 * FORMAL_ABBA_SLOT_MIN_ACTIVE_SECONDS
    assert cap["total_min_active_compute_hours"] == 512.0

    sub = cap["subscription_policy"]
    assert sub["local_subscription_only"] is True
    assert sub["billing_usd"] == "unknown"
    assert sub["remaining_tokens"] is None
    assert "external_pay_per_token_api" in sub["forbidden_compute"]
    assert "cloud_compute" in sub["forbidden_compute"]

    assert plan["authority_boundary"] == {
        "plan_only": True,
        "launches_runs": False,
        "score_authority": False,
        "proves_long_horizon_gain": False,
    }


def test_heavy_ffmpeg_and_grid_history_diversifies_long_horizon_campaign() -> None:
    catalog = load_golden_cases_catalog()
    heavy_rows = [
        _board_row(
            benchmark_id="edgebench",
            case_id="ffmpeg_swscale_reimplementation",
            run_id=f"ff-{i}",
            score=1.4,
        )
        for i in range(25)
    ] + [
        _board_row(
            benchmark_id="edgebench",
            case_id="grid_turing_robot",
            run_id=f"gr-{i}",
            score=2100.0,
        )
        for i in range(25)
    ]

    plan = plan_diversified_campaign(
        catalog,
        budget_tier="long_horizon",
        max_cases=3,
        rows=heavy_rows,
        prefer_underexplored=True,
    )
    selected_keys = [c["case_key"] for c in plan["selection_receipt"]["selected_cases"]]
    assert plan["diversity_audit"]["distinct_benchmark_count"] == 3
    assert plan["capacity_summary"]["total_abba_blocks"] == 12
    assert plan["capacity_summary"]["total_min_active_compute_hours"] == 384.0
    assert "edgebench:ffmpeg_swscale_reimplementation" not in selected_keys
    assert "edgebench:grid_turing_robot" not in selected_keys


def test_planner_fails_closed_on_short_formal_budget_monotony_and_bad_policy() -> None:
    catalog = load_golden_cases_catalog()

    # Short (<28,800s) formal long_horizon ABBA must fail closed
    with pytest.raises(ValueError, match="formal_long_horizon_active_floor_violation"):
        plan_diversified_campaign(
            catalog,
            budget_tier="long_horizon",
            max_cases=3,
            abba_slot_min_active_seconds=7200,
            formal_abba=True,
        )

    # Single-benchmark slice violates default min 3 distinct benchmarks
    with pytest.raises(ValueError, match="diversity_gate_failed"):
        plan_diversified_campaign(
            catalog,
            budget_tier="long_horizon",
            max_cases=3,
            benchmark_ids=["edgebench"],
        )

    # External pay-per-token / cloud mode must fail closed
    with pytest.raises(ValueError, match="local_subscription_only_required"):
        plan_diversified_campaign(
            catalog,
            budget_tier="long_horizon",
            max_cases=3,
            local_subscription_only=False,
        )

    # Unknown or duplicate factor must fail closed
    with pytest.raises(ValueError, match="Unknown factor_id"):
        plan_diversified_campaign(catalog, factors=("bogus_factor",))
    with pytest.raises(ValueError, match="Duplicate factor_id"):
        plan_diversified_campaign(
            catalog,
            factors=("auto_fold_high_watermark", "auto_fold_high_watermark"),
        )


def test_smoke_tier_and_cli_json_markdown_outputs(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    catalog = load_golden_cases_catalog()
    smoke_plan = plan_diversified_campaign(catalog, budget_tier="smoke", max_cases=4)
    smoke_keys = [c["case_key"] for c in smoke_plan["selection_receipt"]["selected_cases"]]
    assert set(smoke_keys) == {
        "microbench:m1_m2_m3_behavior_efficiency_gate",
        "microbench:m4_session_retrieval_gate",
    }
    assert smoke_plan["abba_schedule"] == []
    assert smoke_plan["formal_abba"] is False

    out_md = tmp_path / "plan.md"
    rc = main(
        [
            "--budget-tier",
            "long_horizon",
            "--max-cases",
            "3",
            "--format",
            "markdown",
            "--output",
            str(out_md),
        ]
    )
    assert rc == 0
    stdout_md = capsys.readouterr().out
    assert "# Diversified Cross-Benchmark Campaign Plan (`long_horizon`)" in stdout_md
    assert "384.0h" in stdout_md
    assert out_md.read_text(encoding="utf-8").strip() == stdout_md.strip()

    rc_json = main(["--budget-tier", "long_horizon", "--max-cases", "3", "--format", "json"])
    assert rc_json == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["capacity_summary"]["total_abba_blocks"] == 12
    assert "## Single-Factor ABBA Blocks" in render_campaign_plan_markdown(parsed)


def test_abba_schedule_propagates_catalog_score_polarity_for_vliw_and_higher_is_better_cases() -> None:
    catalog = load_golden_cases_catalog()
    plan = plan_diversified_campaign(
        catalog,
        budget_tier="long_horizon",
        max_cases=3,
        benchmark_ids=["edgebench"],
        require_min_distinct_benchmarks=1,
        factors=("auto_fold_high_watermark",),
    )
    by_case = {block["case_key"]: block for block in plan["abba_schedule"]}
    assert "edgebench:vliw_kernel_optimization" in by_case
    vliw_block = by_case["edgebench:vliw_kernel_optimization"]
    assert vliw_block["primary_metric_name"] == "best_score"
    assert vliw_block["score_polarity"] == "lower_is_better"
    for key, block in by_case.items():
        if key != "edgebench:vliw_kernel_optimization":
            assert block["score_polarity"] == "higher_is_better"
    md = render_campaign_plan_markdown(plan)
    assert "`lower_is_better`" in md
    assert "`higher_is_better`" in md


def test_monotony_concentration_gate_rejects_formal_plan_and_clears_diagnostic_flags() -> None:
    catalog = load_golden_cases_catalog()
    monotonous_axes = (
        "systems_optimization",
        "discrete_planning",
        "constraint_planning",
        "algorithmic_systems",
    )

    # 4 cases across 3 benchmarks with 2 historical monotony cases (share=0.5) MUST fail formal planning.
    with pytest.raises(ValueError, match="diversity_gate_failed"):
        plan_diversified_campaign(
            catalog,
            budget_tier="long_horizon",
            max_cases=4,
            domain_axes=monotonous_axes,
            formal_abba=True,
        )

    # Diagnostic mode permits inspection while explicitly marking non-formal & diversity_gate_passed=False.
    diag = plan_diversified_campaign(
        catalog,
        budget_tier="long_horizon",
        max_cases=4,
        domain_axes=monotonous_axes,
        formal_abba=False,
    )
    assert diag["diversity_audit"]["distinct_benchmark_count"] >= 3
    assert diag["diversity_audit"]["monotony_avoided"] is False
    assert diag["diversity_audit"]["diversity_gate_passed"] is False
    assert diag["formal_abba"] is False
    assert all(b["formal_eligible_policy"] == "diagnostic_only" for b in diag["abba_schedule"])

    # Replacing the second domain axis with compiler_scheduling passes both benchmark & monotony gates.
    balanced = plan_diversified_campaign(
        catalog,
        budget_tier="long_horizon",
        max_cases=4,
        domain_axes=(
            "systems_optimization",
            "compiler_scheduling",
            "constraint_planning",
            "algorithmic_systems",
        ),
        formal_abba=True,
    )
    assert balanced["diversity_audit"]["diversity_gate_passed"] is True
    assert balanced["diversity_audit"]["monotony_avoided"] is True
    assert balanced["formal_abba"] is True
    assert len(balanced["abba_schedule"]) == 16
    assert all(
        b["formal_eligible_policy"] == "formal_8h_pure_active_per_slot"
        for b in balanced["abba_schedule"]
    )


def test_short_and_medium_tiers_align_top_level_formal_abba_with_diagnostic_blocks() -> None:
    for tier in ("short", "medium"):
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "benchmark.runtime.diversified_campaign_planner",
                "--budget-tier",
                tier,
                "--min-active-seconds",
                "0",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        parsed = json.loads(proc.stdout)
        assert parsed["budget_tier"] == tier
        assert parsed["formal_abba"] is False
        assert parsed["capacity_summary"]["total_min_active_compute_seconds"] == 0
        assert len(parsed["abba_schedule"]) == 16
        assert all(
            block["formal_eligible_policy"] == "diagnostic_only"
            for block in parsed["abba_schedule"]
        )

    # Even with >=28800s min active seconds, non-long_horizon tiers stay diagnostic_only & formal_abba=False.
    catalog = load_golden_cases_catalog()
    med_8h = plan_diversified_campaign(catalog, budget_tier="medium", formal_abba=True)
    assert med_8h["formal_abba"] is False
    assert all(b["formal_eligible_policy"] == "diagnostic_only" for b in med_8h["abba_schedule"])


def test_whitespace_padded_catalog_ids_preserve_primary_metric_and_score_polarity(tmp_path: Path) -> None:
    catalog = json.loads(json.dumps(load_golden_cases_catalog()))
    padded_found = False
    for raw_case in catalog["cases"]:
        if raw_case.get("case_id") == "vliw_kernel_optimization":
            raw_case["benchmark_id"] = " edgebench "
            raw_case["case_id"] = "vliw_kernel_optimization "
            padded_found = True
    assert padded_found is True

    cat_path = tmp_path / "padded-catalog.json"
    cat_path.write_text(json.dumps(catalog), encoding="utf-8")

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.diversified_campaign_planner",
            "--catalog-json",
            str(cat_path),
            "--budget-tier",
            "long_horizon",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    plan = json.loads(proc.stdout)
    assert plan["formal_abba"] is True
    vliw_blocks = [
        b for b in plan["abba_schedule"] if b["case_key"] == "edgebench:vliw_kernel_optimization"
    ]
    assert len(vliw_blocks) == 4
    assert all(b["primary_metric_name"] == "best_score" for b in vliw_blocks)
    assert all(b["score_polarity"] == "lower_is_better" for b in vliw_blocks)
    assert all(b["primary_metric_name"] is not None and b["score_polarity"] is not None for b in plan["abba_schedule"])

    # Formal plan must fail closed if primary_metric direction is missing on a selected case.
    broken_catalog = json.loads(json.dumps(load_golden_cases_catalog()))
    for raw_case in broken_catalog["cases"]:
        if raw_case.get("case_id") == "vliw_kernel_optimization":
            raw_case["primary_metric"] = {"name": "best_score"}
    with pytest.raises(ValueError, match=r"primary_metric requires.*higher_is_better"):
        plan_diversified_campaign(broken_catalog, budget_tier="long_horizon", formal_abba=True)


def test_small_sample_historical_monotony_share_1_0_never_claims_avoided_or_formal() -> None:
    catalog = load_golden_cases_catalog()

    # CLI with --max-cases 1 --domain-axis systems_optimization selects only historical monotony case FFmpeg
    # (historical_monotony_share=1.0) and MUST fail closed on formal planning instead of claiming avoided/formal.
    proc_formal = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.diversified_campaign_planner",
            "--max-cases",
            "1",
            "--domain-axis",
            "systems_optimization",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_formal.returncode != 0
    assert "diversity_gate_failed" in proc_formal.stderr

    # Explicit --diagnostic mode is permitted for inspection, yet MUST reflect actual share=1.0 honestly.
    proc_diag = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.diversified_campaign_planner",
            "--max-cases",
            "1",
            "--domain-axis",
            "systems_optimization",
            "--diagnostic",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_diag.returncode == 0, proc_diag.stderr
    diag_plan = json.loads(proc_diag.stdout)
    assert diag_plan["formal_abba"] is False
    assert diag_plan["diversity_audit"]["historical_monotony_share"] == pytest.approx(1.0)
    assert diag_plan["diversity_audit"]["monotony_avoided"] is False
    assert diag_plan["diversity_audit"]["diversity_gate_passed"] is False
    assert all(
        b["formal_eligible_policy"] == "diagnostic_only" for b in diag_plan["abba_schedule"]
    )

    # A 1-case non-monotony selection (e.g. compiler_scheduling -> VLIW) has share=0.0 and passes cleanly.
    vliw_only = plan_diversified_campaign(
        catalog,
        budget_tier="long_horizon",
        max_cases=1,
        domain_axes=("compiler_scheduling",),
        formal_abba=True,
    )
    assert vliw_only["diversity_audit"]["historical_monotony_share"] == pytest.approx(0.0)
    assert vliw_only["diversity_audit"]["monotony_avoided"] is True
    assert vliw_only["diversity_audit"]["diversity_gate_passed"] is True
    assert vliw_only["formal_abba"] is True


def test_strict_boolean_flags_and_unrounded_monotony_boundary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import benchmark.runtime.diversified_campaign_planner as planner_mod

    catalog = load_golden_cases_catalog()
    for kwargs in (
        {"local_subscription_only": "false"},
        {"formal_abba": "false"},
        {"prefer_underexplored": "true"},
    ):
        with pytest.raises(ValueError, match="must be a boolean"):
            plan_diversified_campaign(catalog, **kwargs)  # type: ignore[arg-type]

    # Exact unrounded check: 10000 / 20001 = 0.499975 rounds to 0.5000 at 4 decimals,
    # yet 10000 * 2 < 20001 is strictly below 0.5 and MUST pass monotony_avoided.
    synth_cases = [
        {
            "case_key": "edgebench:grid_turing_robot",
            "benchmark_id": "edgebench",
            "case_id": "grid_turing_robot",
            "domain_axis": "systems_optimization",
            "selection_role": "regression_sentinel",
            "selection_index": i + 1,
            "primary_metric": {"name": "score", "higher_is_better": True},
        }
        for i in range(10000)
    ] + [
        {
            "case_key": f"suite_{i % 3}:case_{i}",
            "benchmark_id": f"suite_{i % 3}",
            "case_id": f"case_{i}",
            "domain_axis": "compiler_scheduling",
            "selection_role": "frontier",
            "selection_index": 10000 + i + 1,
            "primary_metric": {"name": "score", "higher_is_better": True},
        }
        for i in range(10001)
    ]
    monkeypatch.setattr(
        planner_mod,
        "select_benchmark_golden_cases",
        lambda *_args, **_kwargs: {
            "selected_cases": synth_cases,
            "coverage_summary": {"regression_sentinel_included": True},
        },
    )
    plan = plan_diversified_campaign(
        catalog,
        budget_tier="long_horizon",
        max_cases=20001,
        factors=("auto_fold_high_watermark",),
        formal_abba=True,
    )
    assert plan["diversity_audit"]["historical_monotony_share"] == pytest.approx(0.5)
    assert plan["diversity_audit"]["monotony_avoided"] is True
    assert plan["formal_abba"] is True
