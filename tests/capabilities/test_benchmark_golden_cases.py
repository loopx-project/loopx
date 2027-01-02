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
    assert summary["case_count"] == 25
    assert summary["benchmark_count"] == 8
    assert set(summary["benchmarks"]) == {
        "deepswe",
        "dsh-loopx-plugin",
        "edgebench",
        "frontiercs2",
        "lhtb",
        "microbench",
        "swe-marathon",
        "widesearch",
    }
    roles = summary["role_counts"]
    assert roles["uplift_discriminator"] >= 5
    assert roles["regression_sentinel"] >= 7
    assert roles["capability_probe"] >= 6
    assert roles["fast_gate"] >= 1

    dsh_cases = {
        item["case_id"]: item
        for item in normalized["cases"]
        if item["benchmark_id"] == "dsh-loopx-plugin"
    }
    assert set(dsh_cases) == {
        "dispatch_routing_plateau_and_yardstick_5todo",
        "graph_motif_and_cut_search_5todo",
        "image_resampler_kernel_speedup_5todo",
        "tier3a_4todo_python_fix_and_e2e",
    }
    assert dsh_cases["dispatch_routing_plateau_and_yardstick_5todo"]["selection_role"] == "uplift_discriminator"
    assert dsh_cases["image_resampler_kernel_speedup_5todo"]["selection_role"] == "regression_sentinel"

    edgebench_cases = {
        item["case_id"]: item
        for item in normalized["cases"]
        if item["benchmark_id"] == "edgebench"
    }
    assert "ad_placement_optimization" in edgebench_cases
    assert edgebench_cases["ad_placement_optimization"]["domain_axis"] == "combinatorial_optimization"
    assert edgebench_cases["ad_placement_optimization"]["selection_role"] == "uplift_discriminator"
    assert edgebench_cases["ad_placement_optimization"]["historical_basis"]["status"] == "seeded"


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
    # Must span all 6 benchmarks that have short-tier cases (deepswe, dsh-loopx-plugin, edgebench, frontiercs2, lhtb, widesearch):
    assert cov["distinct_benchmark_count"] == 6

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

    # Smoke tier selects fast_gate entries without requiring regression_sentinel:
    smoke = select_benchmark_golden_cases(seed, budget_tier="smoke", max_cases=4)
    assert set(c["case_key"] for c in smoke["selected_cases"]) == {
        "microbench:m1_m2_m3_behavior_efficiency_gate",
        "microbench:m4_session_retrieval_gate",
    }

    # Long-horizon tier spans at least 4 distinct benchmark families (anti-FFmpeg/Grid monotony):
    long_wave = select_benchmark_golden_cases(seed, budget_tier="long_horizon", max_cases=4)
    assert long_wave["coverage_summary"]["distinct_benchmark_count"] == 4
    assert {c["benchmark_id"] for c in long_wave["selected_cases"]} == {
        "edgebench",
        "frontiercs2",
        "lhtb",
        "swe-marathon",
    }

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


def test_selection_anchors_capability_probe_over_fast_gate_and_scopes_smoke_waves(
    tmp_path: Path,
) -> None:
    isolated_catalog: dict[str, Any] = {
        "schema_version": BENCHMARK_GOLDEN_CASES_CATALOG_SCHEMA_VERSION,
        "catalog_id": "probe-vs-fast-gate",
        "version": 1,
        "updated_at": "2026-12-05T08:00:00Z",
        "title": "Isolated Role-Balance Verification Catalog",
        "selection_policy": "Verify second balanced anchor prefers uplift/probe over fast_gate and scopes smoke waves.",
        "privacy_classification": "public_safe",
        "producer_redaction_attested": True,
        "cases": [
            {
                "benchmark_id": "bench_a",
                "case_id": "sentinel_case",
                "domain_axis": "planning",
                "selection_role": "regression_sentinel",
                "budget_tiers": ["smoke", "short"],
                "harness_signal_axes": ["context_compaction"],
                "primary_metric": {"name": "score", "unit": "pts", "higher_is_better": True},
                "rationale": "Sentinel anchor.",
                "historical_basis": {
                    "status": "seeded",
                    "run_count": 0,
                    "matched_pair_count": 0,
                    "observed_outcome_pattern": "untested_probe",
                    "summary": "Seeded sentinel.",
                    "limitations": "Needs matched pairs.",
                    "evidence_refs": ["doc:benchmark/README.md"],
                },
            },
            {
                "benchmark_id": "bench_b",
                "case_id": "probe_case",
                "domain_axis": "systems",
                "selection_role": "capability_probe",
                "budget_tiers": ["smoke", "short"],
                "harness_signal_axes": ["requirement_retention"],
                "primary_metric": {"name": "score", "unit": "pts", "higher_is_better": True},
                "rationale": "Capability probe with single signal axis.",
                "historical_basis": {
                    "status": "seeded",
                    "run_count": 0,
                    "matched_pair_count": 0,
                    "observed_outcome_pattern": "untested_probe",
                    "summary": "Seeded probe.",
                    "limitations": "Needs matched pairs.",
                    "evidence_refs": ["doc:benchmark/README.md"],
                },
            },
            {
                "benchmark_id": "bench_c",
                "case_id": "heavy_signal_fast_gate",
                "domain_axis": "invariants",
                "selection_role": "fast_gate",
                "budget_tiers": ["smoke", "short"],
                "harness_signal_axes": [
                    "axis_1",
                    "axis_2",
                    "axis_3",
                    "axis_4",
                    "axis_5",
                    "axis_6",
                ],
                "primary_metric": {"name": "score", "unit": "pts", "higher_is_better": True},
                "rationale": "Fast gate carrying many new signal axes that must not displace capability_probe.",
                "historical_basis": {
                    "status": "seeded",
                    "run_count": 0,
                    "matched_pair_count": 0,
                    "observed_outcome_pattern": "untested_probe",
                    "summary": "Seeded fast gate.",
                    "limitations": "Diagnostic gate only.",
                    "evidence_refs": ["doc:benchmark/README.md"],
                },
            },
        ],
    }
    cat_file = tmp_path / "isolated_catalog.json"
    cat_file.write_text(json.dumps(isolated_catalog), encoding="utf-8")

    short_res = run_source_cli(
        [
            "--format",
            "json",
            "benchmark",
            "golden-cases-select",
            "--catalog-json",
            str(cat_file),
            "--budget-tier",
            "short",
            "--max-cases",
            "2",
        ]
    )
    assert short_res.returncode == 0, short_res.stderr
    short_doc = json.loads(short_res.stdout)
    assert [c["selection_role"] for c in short_doc["selected_cases"]] == [
        "regression_sentinel",
        "capability_probe",
    ]
    assert short_doc["coverage_summary"]["regression_sentinel_included"] is True
    assert short_doc["coverage_summary"]["uplift_or_probe_included"] is True
    assert short_doc["claim_scope_recommendation"] == "matched_study"

    # Under smoke tier, even selecting 2 cases (sentinel + fast_gate) must recommend diagnostic_only:
    smoke_res = run_source_cli(
        [
            "--format",
            "json",
            "benchmark",
            "golden-cases-select",
            "--catalog-json",
            str(cat_file),
            "--budget-tier",
            "smoke",
            "--max-cases",
            "2",
        ]
    )
    assert smoke_res.returncode == 0, smoke_res.stderr
    smoke_doc = json.loads(smoke_res.stdout)
    assert smoke_doc["claim_scope_recommendation"] == "diagnostic_only"
    assert any("Smoke budget tier" in item for item in smoke_doc["limitations"])


def test_curation_and_selection_preserve_untested_cases_across_planned_running_and_completed(
    tmp_path: Path,
) -> None:
    seed = _load_seed_catalog()
    target_key = "widesearch:ws_en_001"

    # 1) Empty board -> target is untested with zero counts:
    empty_cur = build_benchmark_golden_cases_curation([], catalog=seed)
    empty_map = {u["case_key"]: u for u in empty_cur["untested_catalog_cases"]}
    assert target_key in empty_map
    assert empty_map[target_key]["total_runs"] == 0
    assert empty_map[target_key]["planned_runs"] == 0
    assert empty_map[target_key]["completed_runs"] == 0

    # 2) Planned-only row -> still zero completed/terminal/score_countable runs, MUST stay in untested_catalog_cases:
    planned_rows = [
        _board_row(
            benchmark_id="widesearch",
            study_id="st-plan",
            case_id="ws_en_001",
            run_id="ws-plan-1",
            arm_id="base",
            arm_role="baseline",
            score=0.0,
            status="planned",
            score_countable=False,
            insight_status="pending",
        )
    ]
    rows_path = tmp_path / "planned_rows.json"
    rows_path.write_text(json.dumps(planned_rows), encoding="utf-8")

    cur_planned_cli = run_source_cli(
        [
            "--format",
            "json",
            "benchmark",
            "golden-cases-curate",
            "--board-rows-json",
            str(rows_path),
            "--catalog-json",
            str(SEED_CATALOG_PATH),
        ]
    )
    assert cur_planned_cli.returncode == 0, cur_planned_cli.stderr
    planned_doc = json.loads(cur_planned_cli.stdout)
    planned_untested = {u["case_key"]: u for u in planned_doc["untested_catalog_cases"]}
    assert target_key in planned_untested
    assert planned_untested[target_key]["planned_runs"] == 1
    assert planned_untested[target_key]["completed_runs"] == 0
    assert planned_untested[target_key]["terminal_runs"] == 0
    assert planned_untested[target_key]["score_countable_runs"] == 0

    sel_planned_cli = run_source_cli(
        [
            "--format",
            "json",
            "benchmark",
            "golden-cases-select",
            "--board-rows-json",
            str(rows_path),
            "--catalog-json",
            str(SEED_CATALOG_PATH),
            "--budget-tier",
            "short",
            "--max-cases",
            "6",
        ]
    )
    assert sel_planned_cli.returncode == 0, sel_planned_cli.stderr
    sel_planned_doc = json.loads(sel_planned_cli.stdout)
    ws_sel = next(
        c for c in sel_planned_doc["selected_cases"] if c["case_key"] == target_key
    )
    assert ws_sel["board_run_count"] == 1
    assert ws_sel["board_planned_run_count"] == 1
    assert ws_sel["board_completed_run_count"] == 0

    # 3) Running + runner_invalid rows without completed result -> still in untested_catalog_cases:
    in_flight_rows = [
        _board_row(
            benchmark_id="widesearch",
            study_id="st-plan",
            case_id="ws_en_001",
            run_id="ws-run-1",
            arm_id="base",
            arm_role="baseline",
            score=0.0,
            status="running",
            score_countable=False,
            insight_status="pending",
        ),
        _board_row(
            benchmark_id="widesearch",
            study_id="st-plan",
            case_id="ws_en_001",
            run_id="ws-inv-1",
            arm_id="treat",
            arm_role="treatment",
            anchor_run_id="ws-run-1",
            score=0.0,
            status="runner_invalid",
            score_countable=False,
            insight_status="not_required",
        ),
    ]
    running_cur = build_benchmark_golden_cases_curation(in_flight_rows, catalog=seed)
    running_untested = {u["case_key"]: u for u in running_cur["untested_catalog_cases"]}
    assert target_key in running_untested
    assert running_untested[target_key]["running_runs"] == 1
    assert running_untested[target_key]["runner_invalid_runs"] == 1
    assert running_untested[target_key]["completed_runs"] == 0

    # 4) Once a completed run lands, target exits untested_catalog_cases:
    completed_rows = in_flight_rows + [
        _board_row(
            benchmark_id="widesearch",
            study_id="st-plan",
            case_id="ws_en_001",
            run_id="ws-done-1",
            arm_id="base2",
            arm_role="baseline",
            score=0.82,
            status="completed",
            score_countable=True,
        )
    ]
    done_cur = build_benchmark_golden_cases_curation(completed_rows, catalog=seed)
    done_untested = {u["case_key"] for u in done_cur["untested_catalog_cases"]}
    assert target_key not in done_untested
    ws_obs = next(c for c in done_cur["observed_cases"] if c["case_key"] == target_key)
    assert ws_obs["completed_runs"] == 1
    assert ws_obs["running_runs"] == 1
    assert ws_obs["runner_invalid_runs"] == 1


def test_dsh_redacted_observation_board_reproduces_catalog_pair_counts_and_roles() -> None:
    seed = _load_seed_catalog()
    normalized = normalize_benchmark_golden_cases_catalog(seed, require_balanced=True)
    dsh_board_path = (
        REPO_ROOT
        / "benchmark"
        / "golden-cases"
        / "dsh-multi-todo-observations-202612.board.json"
    )
    dsh_doc_path = (
        REPO_ROOT
        / "benchmark"
        / "golden-cases"
        / "dsh-multi-todo-observations-202612.md"
    )
    assert dsh_board_path.is_file()
    assert dsh_doc_path.is_file()

    dsh_rows = cast(
        list[dict[str, object]], json.loads(dsh_board_path.read_text(encoding="utf-8"))
    )
    curated = build_benchmark_golden_cases_curation(dsh_rows, catalog=seed)
    assert curated["ok"] is True
    assert curated["total_board_runs"] == 54
    assert curated["role_mismatches"] == []

    untested_keys = {u["case_key"] for u in curated["untested_catalog_cases"]}
    observed_by_key = {item["case_key"]: item for item in curated["observed_cases"]}

    expected_pairs = {
        "dsh-loopx-plugin:dispatch_routing_plateau_and_yardstick_5todo": (15, 10, 10, 0, 0),
        "dsh-loopx-plugin:graph_motif_and_cut_search_5todo": (13, 9, 4, 0, 5),
        "dsh-loopx-plugin:image_resampler_kernel_speedup_5todo": (17, 12, 9, 0, 3),
        "dsh-loopx-plugin:tier3a_4todo_python_fix_and_e2e": (9, 6, 0, 6, 0),
    }

    for item in normalized["cases"]:
        if item["benchmark_id"] != "dsh-loopx-plugin":
            continue
        key = item["case_key"]
        basis = item["historical_basis"]
        assert basis["status"] == "exploratory"
        assert "doc:benchmark/golden-cases/dsh-multi-todo-observations-202612.md" in basis["evidence_refs"]
        assert "board:benchmark/golden-cases/dsh-multi-todo-observations-202612.board.json" in basis["evidence_refs"]
        assert key not in untested_keys
        obs = observed_by_key[key]
        runs, pairs, imp, flat, reg = expected_pairs[key]
        assert basis["run_count"] == runs
        assert basis["matched_pair_count"] == pairs
        assert obs["total_runs"] == runs
        assert obs["completed_runs"] == runs
        assert obs["score_countable_runs"] == runs
        assert obs["matched_pair_countable_count"] == pairs
        assert obs["improved_pairs"] == imp
        assert obs["flat_pairs"] == flat
        assert obs["regressed_pairs"] == reg

    assert (
        observed_by_key["dsh-loopx-plugin:dispatch_routing_plateau_and_yardstick_5todo"]["suggested_role"]
        == "uplift_discriminator"
    )
    assert (
        observed_by_key["dsh-loopx-plugin:graph_motif_and_cut_search_5todo"]["suggested_role"]
        == "regression_sentinel"
    )
    assert (
        observed_by_key["dsh-loopx-plugin:image_resampler_kernel_speedup_5todo"]["suggested_role"]
        == "regression_sentinel"
    )

    cli_res = run_source_cli(
        [
            "--format",
            "json",
            "benchmark",
            "golden-cases-curate",
            "--board-rows-json",
            str(dsh_board_path),
            "--catalog-json",
            str(SEED_CATALOG_PATH),
        ]
    )
    assert cli_res.returncode == 0, cli_res.stderr
    cli_doc = json.loads(cli_res.stdout)
    assert cli_doc["total_board_runs"] == 54
    assert cli_doc["role_mismatches"] == []

    # Recompute secondary metric deltas directly from comparison_anchor_run_id per treatment arm:
    rows_by_id = {str(r["run_id"]): r for r in dsh_rows}
    dispatch_ctx_savings: dict[str, list[float]] = {}
    resamp_ctx_savings: dict[str, list[float]] = {}
    tier3a_wall_deltas: dict[str, list[float]] = {}
    for row in dsh_rows:
        if row["arm_role"] != "treatment":
            continue
        anchor = rows_by_id[str(row["comparison_anchor_run_id"])]
        arm = str(row["arm_id"])
        cid = str(row["case_id"])
        row_metrics = cast(dict[str, dict[str, Any]], row["metrics"])
        anc_metrics = cast(dict[str, dict[str, Any]], anchor["metrics"])
        if cid == "dispatch_routing_plateau_and_yardstick_5todo":
            assert arm in {"hwm_fold", "keep_raw_h2", "hwm_fold_h2"}
            base_ctx = float(anc_metrics["peak_context_tokens"]["value"])
            treat_ctx = float(row_metrics["peak_context_tokens"]["value"])
            dispatch_ctx_savings.setdefault(arm, []).append(
                round((base_ctx - treat_ctx) / base_ctx * 100.0, 2)
            )
        elif cid == "image_resampler_kernel_speedup_5todo":
            base_ctx = float(anc_metrics["peak_context_tokens"]["value"])
            treat_ctx = float(row_metrics["peak_context_tokens"]["value"])
            resamp_ctx_savings.setdefault(arm, []).append(
                round((base_ctx - treat_ctx) / base_ctx * 100.0, 2)
            )
        elif cid == "tier3a_4todo_python_fix_and_e2e":
            base_sec = float(anc_metrics["wall_clock_sec"]["value"])
            treat_sec = float(row_metrics["wall_clock_sec"]["value"])
            tier3a_wall_deltas.setdefault(arm, []).append(
                round((treat_sec - base_sec) / base_sec * 100.0, 2)
            )

    assert min(dispatch_ctx_savings["hwm_fold"]) == -0.89
    assert max(dispatch_ctx_savings["hwm_fold"]) == 25.35
    assert dispatch_ctx_savings["keep_raw_h2"] == [2.53]
    assert min(dispatch_ctx_savings["hwm_fold_h2"]) == 39.31
    assert max(dispatch_ctx_savings["hwm_fold_h2"]) == 50.97
    assert min(resamp_ctx_savings["hwm_fold"]) == 38.37
    assert max(resamp_ctx_savings["hwm_fold"]) == 48.55
    assert resamp_ctx_savings["keep_raw_h2"] == [14.83]
    assert min(resamp_ctx_savings["hwm_fold_h2"]) == 25.41
    assert max(resamp_ctx_savings["hwm_fold_h2"]) == 45.45
    assert tier3a_wall_deltas == {
        "hwm_fold": [1.07, 107.25],
        "hwm_fold_h2": [1.55, 101.96],
        "hwm_fold_late_maint": [24.00],
        "keep_raw_h2": [41.70],
    }
