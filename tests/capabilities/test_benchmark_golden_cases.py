from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, cast

import pytest

from loopx.capabilities.benchmark_toolkit import (
    BENCHMARK_EXPERIMENT_BOARD_ROW_SCHEMA_VERSION,
    BENCHMARK_GOLDEN_CASES_CATALOG_SCHEMA_VERSION,
    BENCHMARK_GOLDEN_CASES_CURATION_SCHEMA_VERSION,
    BENCHMARK_GOLDEN_CASES_SELECTION_SCHEMA_VERSION,
    build_benchmark_golden_cases_curation,
    default_benchmark_experiment_board_path,
    normalize_benchmark_golden_cases_catalog,
    select_benchmark_golden_cases,
    upsert_benchmark_experiment_board_row,
)
from loopx.capabilities.catalog import build_capability_detail_packet
from tests.source_cli import run_source_cli

REPO_ROOT = Path(__file__).resolve().parents[2]
SEED_CATALOG_PATH = REPO_ROOT / "benchmark" / "golden-cases" / "catalog.v0.json"


def _load_seed_catalog() -> dict[str, Any]:
    return cast(dict[str, Any], json.loads(SEED_CATALOG_PATH.read_text(encoding="utf-8")))


def _board_row(
    *,
    benchmark_id: str,
    study_id: str,
    case_id: str,
    run_id: str,
    arm_id: str,
    arm_role: str,
    score: float,
    anchor_run_id: str | None = None,
    claim_scope: str = "matched_study",
    status: str = "completed",
    score_countable: bool = True,
    insight_status: str = "complete",
) -> dict[str, object]:
    row: dict[str, object] = {
        "schema_version": BENCHMARK_EXPERIMENT_BOARD_ROW_SCHEMA_VERSION,
        "benchmark_id": benchmark_id,
        "study_id": study_id,
        "case_id": case_id,
        "run_id": run_id,
        "arm_id": arm_id,
        "arm_role": arm_role,
        "attempt": 1,
        "status": status,
        "observed_at": "2026-12-05T06:00:00Z",
        "model_id": "solver-model-v1",
        "protocol_id": "proto-v1",
        "comparison_protocol_id": "proto-v1",
        "claim_scope": claim_scope,
        "primary_metric": "score",
        "guardrail_metrics": [],
        "metrics": (
            {"score": {"value": score, "unit": "pts", "higher_is_better": True}}
            if status == "completed"
            else {}
        ),
        "countability": {
            "integrity_qualified": score_countable and status == "completed",
            "official_result_present": status == "completed",
            "score_countable": score_countable and status == "completed",
        },
        "treatment_fidelity": "not_applicable" if arm_role == "baseline" else "qualified",
        "effort": {"duration_ms": 1000, "agent_steps": 5},
        "insight": (
            {
                "status": "complete",
                "classification": "mechanism-verified",
                "artifact_ref": f"{run_id}-insight.json",
            }
            if insight_status == "complete"
            else {"status": insight_status}
        ),
    }
    if anchor_run_id is not None:
        row["comparison_anchor_run_id"] = anchor_run_id
    return row


def test_shipped_seed_golden_cases_catalog_is_valid_and_balanced() -> None:
    raw = _load_seed_catalog()
    normalized = normalize_benchmark_golden_cases_catalog(raw, require_balanced=True)

    assert normalized["ok"] is True
    assert normalized["schema_version"] == BENCHMARK_GOLDEN_CASES_CATALOG_SCHEMA_VERSION
    assert normalized["score_authority"] is False
    assert normalized["write_performed"] is False

    summary = normalized["summary"]
    assert isinstance(summary, dict)
    assert summary["anti_cherry_pick_balanced"] is True
    assert summary["case_count"] == 20
    assert summary["benchmark_count"] == 7
    assert set(summary["benchmarks"]) == {
        "deepswe",
        "edgebench",
        "frontiercs2",
        "lhtb",
        "microbench",
        "swe-marathon",
        "widesearch",
    }
    roles = summary["role_counts"]
    assert roles["uplift_discriminator"] >= 4
    assert roles["regression_sentinel"] >= 4
    assert roles["capability_probe"] >= 6
    assert roles["fast_gate"] >= 1


def test_catalog_validation_rejects_duplicates_private_paths_and_unbalanced_cherry_picking() -> None:
    seed = _load_seed_catalog()

    dup = copy.deepcopy(seed)
    assert isinstance(dup["cases"], list)
    dup["cases"].append(copy.deepcopy(dup["cases"][0]))
    with pytest.raises(ValueError, match="duplicate golden case identity"):
        normalize_benchmark_golden_cases_catalog(dup)

    leaked = copy.deepcopy(seed)
    assert isinstance(leaked["cases"], list)
    leaked["cases"][0]["rationale"] = "Loaded from /Users/alice/.codex/private-trace.jsonl"
    with pytest.raises(ValueError, match="private-looking value"):
        normalize_benchmark_golden_cases_catalog(leaked)

    bad_seeded = copy.deepcopy(seed)
    assert isinstance(bad_seeded["cases"], list)
    for item in bad_seeded["cases"]:
        if item["case_id"] == "ws_en_001":
            item["historical_basis"]["run_count"] = 3
    with pytest.raises(ValueError, match="seeded status requires zero runs/pairs"):
        normalize_benchmark_golden_cases_catalog(bad_seeded)

    dishonest_sentinel = copy.deepcopy(seed)
    assert isinstance(dishonest_sentinel["cases"], list)
    for item in dishonest_sentinel["cases"]:
        if item["case_id"] == "batch_local_counting":
            item["historical_basis"]["observed_outcome_pattern"] = "positive_lift"
    with pytest.raises(ValueError, match="empirical regression_sentinel cannot claim positive_lift"):
        normalize_benchmark_golden_cases_catalog(dishonest_sentinel)

    cherry_picked = copy.deepcopy(seed)
    assert isinstance(cherry_picked["cases"], list)
    cherry_picked["cases"] = [
        c for c in cherry_picked["cases"] if c["selection_role"] == "uplift_discriminator"
    ]
    assert normalize_benchmark_golden_cases_catalog(cherry_picked, require_balanced=False)[
        "summary"
    ]["anti_cherry_pick_balanced"] is False
    with pytest.raises(ValueError, match="balanced golden cases catalog requires"):
        normalize_benchmark_golden_cases_catalog(cherry_picked, require_balanced=True)


def test_curation_distills_countable_pairs_concentration_and_role_drift() -> None:
    seed = _load_seed_catalog()
    rows = [
        # Overconcentrated case (5/8 = 62.5% of runs) with countable positive lift:
        _board_row(
            benchmark_id="edgebench",
            study_id="s1",
            case_id="ffmpeg_swscale_reimplementation",
            run_id="ff-base-1",
            arm_id="base",
            arm_role="baseline",
            score=1.12,
        ),
        _board_row(
            benchmark_id="edgebench",
            study_id="s1",
            case_id="ffmpeg_swscale_reimplementation",
            run_id="ff-treat-1",
            arm_id="treat",
            arm_role="treatment",
            score=2.10,
            anchor_run_id="ff-base-1",
        ),
        # Diagnostic-only regression on ffmpeg must NOT count as matched_pair_countable regression:
        _board_row(
            benchmark_id="edgebench",
            study_id="s1",
            case_id="ffmpeg_swscale_reimplementation",
            run_id="ff-diag-1",
            arm_id="exp1",
            arm_role="explore",
            score=0.50,
            anchor_run_id="ff-base-1",
            claim_scope="diagnostic_only",
        ),
        _board_row(
            benchmark_id="edgebench",
            study_id="s1",
            case_id="ffmpeg_swscale_reimplementation",
            run_id="ff-diag-2",
            arm_id="exp2",
            arm_role="explore",
            score=0.60,
            anchor_run_id="ff-base-1",
            claim_scope="diagnostic_only",
        ),
        _board_row(
            benchmark_id="edgebench",
            study_id="s1",
            case_id="ffmpeg_swscale_reimplementation",
            run_id="ff-diag-3",
            arm_id="exp3",
            arm_role="explore",
            score=0.70,
            anchor_run_id="ff-base-1",
            claim_scope="diagnostic_only",
        ),
        # Countable regression on catalog uplift_discriminator rush-hour-campaign -> triggers role_mismatches!
        _board_row(
            benchmark_id="lhtb",
            study_id="s2",
            case_id="rush-hour-campaign",
            run_id="rh-base-1",
            arm_id="base",
            arm_role="baseline",
            score=0.90,
        ),
        _board_row(
            benchmark_id="lhtb",
            study_id="s2",
            case_id="rush-hour-campaign",
            run_id="rh-treat-1",
            arm_id="treat",
            arm_role="treatment",
            score=0.60,
            anchor_run_id="rh-base-1",
        ),
        # Uncovered case not in catalog:
        _board_row(
            benchmark_id="frontiercs2",
            study_id="s3",
            case_id="lwe_structured_recovery",
            run_id="lwe-base-1",
            arm_id="base",
            arm_role="baseline",
            score=42.0,
        ),
    ]

    curated = build_benchmark_golden_cases_curation(rows, catalog=seed)
    assert curated["ok"] is True
    assert curated["schema_version"] == BENCHMARK_GOLDEN_CASES_CURATION_SCHEMA_VERSION
    assert curated["total_board_runs"] == 8
    assert curated["score_authority"] is False

    by_key = {item["case_key"]: item for item in curated["observed_cases"]}
    ff = by_key["edgebench:ffmpeg_swscale_reimplementation"]
    assert ff["matched_pair_countable_count"] == 1
    assert ff["improved_pairs"] == 1
    assert ff["regressed_pairs"] == 0
    assert ff["suggested_role"] == "uplift_discriminator"
    assert ff["overconcentrated"] is True

    rh = by_key["lhtb:rush-hour-campaign"]
    assert rh["regressed_pairs"] == 1
    assert rh["suggested_role"] == "regression_sentinel"

    assert [c["case_key"] for c in curated["overconcentrated_cases"]] == [
        "edgebench:ffmpeg_swscale_reimplementation"
    ]
    assert [c["case_key"] for c in curated["uncovered_board_cases"]] == [
        "frontiercs2:lwe_structured_recovery"
    ]
    assert [m["case_key"] for m in curated["role_mismatches"]] == [
        "lhtb:rush-hour-campaign"
    ]
    untested_keys = {u["case_key"] for u in curated["untested_catalog_cases"]}
    assert "widesearch:ws_en_001" in untested_keys
    assert "swe-marathon:zstd-decoder" in untested_keys


def test_selection_maximizes_cross_benchmark_diversity_and_enforces_sentinel_balance() -> None:
    seed = _load_seed_catalog()

    short_wave = select_benchmark_golden_cases(
        seed, budget_tier="short", max_cases=6
    )
    assert short_wave["ok"] is True
    assert short_wave["schema_version"] == BENCHMARK_GOLDEN_CASES_SELECTION_SCHEMA_VERSION
    assert short_wave["claim_scope_recommendation"] == "matched_study"
    cov = short_wave["coverage_summary"]
    assert cov["selected_count"] == 6
    assert cov["regression_sentinel_included"] is True
    # Must span all 5 benchmarks that have short-tier cases (deepswe, edgebench, frontiercs2, lhtb, widesearch):
    assert cov["distinct_benchmark_count"] == 5

    # Filtering to uplift_discriminator only with max_cases=3 fails closed unless allow_unbalanced_diagnostic=True:
    with pytest.raises(ValueError, match="requires at least one regression_sentinel"):
        select_benchmark_golden_cases(
            seed,
            budget_tier="medium",
            max_cases=3,
            include_roles=["uplift_discriminator"],
        )

    diag = select_benchmark_golden_cases(
        seed,
        budget_tier="medium",
        max_cases=3,
        include_roles=["uplift_discriminator"],
        allow_unbalanced_diagnostic=True,
    )
    assert diag["claim_scope_recommendation"] == "diagnostic_only"
    assert diag["coverage_summary"]["regression_sentinel_included"] is False

    # Smoke tier selects fast_gate without requiring regression_sentinel:
    smoke = select_benchmark_golden_cases(seed, budget_tier="smoke", max_cases=2)
    assert [c["case_key"] for c in smoke["selected_cases"]] == [
        "microbench:m1_m2_m3_behavior_efficiency_gate"
    ]

    # prefer_underexplored shifts single-benchmark EdgeBench selection away from heavily run ffmpeg/grid:
    heavy_rows = [
        _board_row(
            benchmark_id="edgebench",
            study_id="s-heavy",
            case_id="ffmpeg_swscale_reimplementation",
            run_id=f"ff-{idx}",
            arm_id="base",
            arm_role="baseline",
            score=1.5,
        )
        for idx in range(20)
    ] + [
        _board_row(
            benchmark_id="edgebench",
            study_id="s-heavy",
            case_id="grid_turing_robot",
            run_id=f"gr-{idx}",
            arm_id="base",
            arm_role="baseline",
            score=2200.0,
        )
        for idx in range(20)
    ]
    eb_underexplored = select_benchmark_golden_cases(
        seed,
        rows=heavy_rows,
        benchmark_ids=["edgebench"],
        budget_tier="short",
        max_cases=4,
        prefer_underexplored=True,
    )
    picked_keys = [c["case_key"] for c in eb_underexplored["selected_cases"]]
    assert "edgebench:vliw_kernel_optimization" in picked_keys
    # With 6 Zero-run capability_probe cases available in edgebench short tier, neither 20-run case should monopolize all probe slots:
    assert any(
        k not in {"edgebench:ffmpeg_swscale_reimplementation", "edgebench:grid_turing_robot"}
        for k in picked_keys
    )


def test_cli_golden_cases_commands_and_capability_catalog_registration(
    tmp_path: Path,
) -> None:
    detail = build_capability_detail_packet("benchmark-toolkit")
    protocol_versions = {
        p["schema_version"] for p in detail["capability"]["implemented_protocols"]
    }
    assert BENCHMARK_GOLDEN_CASES_CATALOG_SCHEMA_VERSION in protocol_versions
    assert BENCHMARK_GOLDEN_CASES_CURATION_SCHEMA_VERSION in protocol_versions
    assert BENCHMARK_GOLDEN_CASES_SELECTION_SCHEMA_VERSION in protocol_versions

    val_res = run_source_cli(
        [
            "--format",
            "json",
            "benchmark",
            "golden-cases-validate",
            "--catalog-json",
            str(SEED_CATALOG_PATH),
            "--require-balanced",
        ]
    )
    assert val_res.returncode == 0, val_res.stderr
    val_doc = json.loads(val_res.stdout)
    assert val_doc["summary"]["anti_cherry_pick_balanced"] is True

    # Goal-routed curate & select over a temporary project experiment board:
    project = tmp_path / "proj"
    project.mkdir()
    ledger = default_benchmark_experiment_board_path(
        project=project, goal_id="goal-bench"
    )
    upsert_benchmark_experiment_board_row(
        ledger,
        _board_row(
            benchmark_id="frontiercs2",
            study_id="st-1",
            case_id="batch_local_counting",
            run_id="blc-base",
            arm_id="base",
            arm_role="baseline",
            score=68.0,
        ),
    )
    upsert_benchmark_experiment_board_row(
        ledger,
        _board_row(
            benchmark_id="frontiercs2",
            study_id="st-1",
            case_id="batch_local_counting",
            run_id="blc-treat",
            arm_id="treat",
            arm_role="treatment",
            score=53.0,
            anchor_run_id="blc-base",
        ),
    )
    rows_file = tmp_path / "rows.json"
    rows_file.write_text(
        json.dumps(
            [
                _board_row(
                    benchmark_id="frontiercs2",
                    study_id="st-1",
                    case_id="batch_local_counting",
                    run_id="blc-base",
                    arm_id="base",
                    arm_role="baseline",
                    score=68.0,
                ),
                _board_row(
                    benchmark_id="frontiercs2",
                    study_id="st-1",
                    case_id="batch_local_counting",
                    run_id="blc-treat",
                    arm_id="treat",
                    arm_role="treatment",
                    score=53.0,
                    anchor_run_id="blc-base",
                ),
            ]
        ),
        encoding="utf-8",
    )

    cur_res = run_source_cli(
        [
            "--format",
            "json",
            "benchmark",
            "golden-cases-curate",
            "--goal-id",
            "goal-bench",
            "--project",
            str(project),
            "--catalog-json",
            str(SEED_CATALOG_PATH),
        ]
    )
    assert cur_res.returncode == 0, cur_res.stderr
    cur_doc = json.loads(cur_res.stdout)
    assert cur_doc["observed_cases"][0]["suggested_role"] == "regression_sentinel"

    sel_md = run_source_cli(
        [
            "--format",
            "markdown",
            "benchmark",
            "golden-cases-select",
            "--board-rows-json",
            str(rows_file),
            "--catalog-json",
            str(SEED_CATALOG_PATH),
            "--budget-tier",
            "medium",
            "--max-cases",
            "5",
        ]
    )
    assert sel_md.returncode == 0, sel_md.stderr
    assert "# Golden Cases Selection" in sel_md.stdout
    assert "matched_study" in sel_md.stdout
