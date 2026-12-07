from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from loopx.capabilities.benchmark_toolkit import (
    BENCHMARK_COST_ATTRIBUTION_SCHEMA_VERSION,
    BENCHMARK_EXPERIMENT_BOARD_ROW_SCHEMA_VERSION,
    BENCHMARK_PRICING_CATALOG_SCHEMA_VERSION,
    BENCHMARK_SOURCE_REVISION_FENCE_SCHEMA_VERSION,
    BENCHMARK_STUDY_MANIFEST_SCHEMA_VERSION,
    BenchmarkCostAttributionError,
    BenchmarkSourceRevisionFenceError,
    build_benchmark_cost_attribution,
    build_benchmark_study_dashboard,
    build_benchmark_upload_envelope,
    build_cost_attribution_effort_fields,
    compact_benchmark_source_revision_fence_receipt,
    inspect_benchmark_source_revision_fence,
    normalize_benchmark_experiment_board_row,
    read_benchmark_local_upload_records,
    resolve_beijing_billing_window,
    simulate_benchmark_upload,
)
from loopx.capabilities.benchmark_toolkit import study_effort


def _git(repository: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repository), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _init_repo(
    root: Path,
    *,
    files: dict[str, str] | None = None,
) -> tuple[Path, str]:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init")
    _git(root, "config", "user.email", "benchmark@example.invalid")
    _git(root, "config", "user.name", "Benchmark Fixture")
    payload_files = files or {"README.md": "fixture\n"}
    for relpath, content in payload_files.items():
        target = root / relpath
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        _git(root, "add", relpath)
    _git(root, "commit", "-m", "initial")
    return root, _git(root, "rev-parse", "HEAD")


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "loopx.cli", *args],
        check=False,
        capture_output=True,
        text=True,
    )


def test_single_repo_fence_preserves_exact_backward_compatible_receipt(
    tmp_path: Path,
) -> None:
    primary, primary_sha = _init_repo(tmp_path / "public-loopx")

    fence = inspect_benchmark_source_revision_fence(
        primary,
        expected_revision=primary_sha,
        observed_reference_revision=primary_sha,
    )
    receipt = compact_benchmark_source_revision_fence_receipt(fence)

    assert fence.companion_fence_configured is False
    assert receipt == {
        "schema_version": BENCHMARK_SOURCE_REVISION_FENCE_SCHEMA_VERSION,
        "admitted": True,
        "reason_code": "revision_fence_satisfied",
        "source_clean": True,
        "local_matches_expected": True,
        "observed_reference_matches_expected": True,
        "source_path_recorded": False,
        "revision_values_recorded": False,
        "network_access_performed": False,
        "write_performed": False,
    }


def test_dual_repo_fence_and_manifest_sha256_admit_and_redact_private_inputs(
    tmp_path: Path,
) -> None:
    manifest_rel = "packs/loopx-held-out-bench/manifest.json"
    manifest_body = '{"pack_id":"held-out-v1","case_count":8}\n'
    manifest_sha256 = hashlib.sha256(manifest_body.encode("utf-8")).hexdigest()

    primary, primary_sha = _init_repo(tmp_path / "public-loopx")
    companion, companion_sha = _init_repo(
        tmp_path / "private-verify-tree-pack",
        files={manifest_rel: manifest_body},
    )

    completed = _run_cli(
        "--format",
        "json",
        "benchmark",
        "source-revision-fence",
        "--source-checkout",
        str(primary),
        "--expected-revision",
        primary_sha,
        "--observed-reference-revision",
        primary_sha,
        "--verify-tree-checkout",
        str(companion),
        "--expected-companion-revision",
        companion_sha,
        "--observed-companion-reference-revision",
        companion_sha,
        "--companion-manifest-relpath",
        manifest_rel,
        "--expected-companion-manifest-sha256",
        manifest_sha256.upper(),
        "--require-admitted",
    )

    assert completed.returncode == 0
    receipt = json.loads(completed.stdout)
    assert receipt == {
        "schema_version": BENCHMARK_SOURCE_REVISION_FENCE_SCHEMA_VERSION,
        "admitted": True,
        "reason_code": "revision_fence_satisfied",
        "source_clean": True,
        "local_matches_expected": True,
        "observed_reference_matches_expected": True,
        "source_path_recorded": False,
        "revision_values_recorded": False,
        "network_access_performed": False,
        "write_performed": False,
        "companion_fence_configured": True,
        "companion_clean": True,
        "companion_local_matches_expected": True,
        "companion_observed_reference_matches_expected": True,
        "companion_manifest_verified": True,
    }
    for secret in (
        str(primary),
        str(companion),
        primary_sha,
        companion_sha,
        manifest_rel,
        manifest_sha256,
    ):
        assert secret not in completed.stdout.lower()

    no_manifest = inspect_benchmark_source_revision_fence(
        primary,
        expected_revision=primary_sha,
        observed_reference_revision=primary_sha,
        companion_checkout=companion,
        expected_companion_revision=companion_sha,
        observed_companion_reference_revision=companion_sha,
    )
    assert (
        compact_benchmark_source_revision_fence_receipt(no_manifest)[
            "companion_manifest_verified"
        ]
        is None
    )


def test_dual_repo_fence_rejects_dirty_drift_manifest_mismatch_and_escapes(
    tmp_path: Path,
) -> None:
    manifest_rel = "packs/held-out/manifest.json"
    manifest_body = '{"pack_id":"v1"}\n'
    manifest_sha = hashlib.sha256(manifest_body.encode("utf-8")).hexdigest()

    primary, primary_sha = _init_repo(tmp_path / "public")
    companion, companion_sha = _init_repo(
        tmp_path / "companion",
        files={manifest_rel: manifest_body},
    )

    # 1. Dirty companion checkout
    untracked = companion / "scratch.txt"
    untracked.write_text("dirty\n", encoding="utf-8")
    dirty_fence = inspect_benchmark_source_revision_fence(
        primary,
        expected_revision=primary_sha,
        observed_reference_revision=primary_sha,
        companion_checkout=companion,
        expected_companion_revision=companion_sha,
        observed_companion_reference_revision=companion_sha,
    )
    assert dirty_fence.admitted is False
    assert dirty_fence.reason_code == "companion_checkout_dirty"
    untracked.unlink()

    # 2. Companion local & observed reference revision mismatches
    other_sha = "a" * 40 if companion_sha != "a" * 40 else "b" * 40
    local_mismatch = inspect_benchmark_source_revision_fence(
        primary,
        expected_revision=primary_sha,
        observed_reference_revision=primary_sha,
        companion_checkout=companion,
        expected_companion_revision=other_sha,
        observed_companion_reference_revision=other_sha,
    )
    assert local_mismatch.admitted is False
    assert local_mismatch.reason_code == "companion_local_revision_mismatch"

    ref_mismatch = inspect_benchmark_source_revision_fence(
        primary,
        expected_revision=primary_sha,
        observed_reference_revision=primary_sha,
        companion_checkout=companion,
        expected_companion_revision=companion_sha,
        observed_companion_reference_revision=other_sha,
    )
    assert ref_mismatch.admitted is False
    assert (
        ref_mismatch.reason_code
        == "companion_observed_reference_revision_mismatch"
    )

    # 3. Manifest SHA-256 mismatch
    wrong_manifest_sha = "f" * 64 if manifest_sha != "f" * 64 else "e" * 64
    manifest_mismatch = inspect_benchmark_source_revision_fence(
        primary,
        expected_revision=primary_sha,
        observed_reference_revision=primary_sha,
        companion_checkout=companion,
        expected_companion_revision=companion_sha,
        observed_companion_reference_revision=companion_sha,
        companion_manifest_relpath=manifest_rel,
        expected_companion_manifest_sha256=wrong_manifest_sha,
    )
    assert manifest_mismatch.admitted is False
    assert manifest_mismatch.reason_code == "companion_manifest_sha256_mismatch"
    assert (
        compact_benchmark_source_revision_fence_receipt(manifest_mismatch)[
            "companion_manifest_verified"
        ]
        is False
    )

    # 4. Partial args, traversal, absolute path, same-repo, and symlink escape
    with pytest.raises(
        BenchmarkSourceRevisionFenceError, match="companion_fence_incomplete"
    ):
        inspect_benchmark_source_revision_fence(
            primary,
            expected_revision=primary_sha,
            observed_reference_revision=primary_sha,
            companion_checkout=companion,
        )

    with pytest.raises(
        BenchmarkSourceRevisionFenceError,
        match="companion_manifest_fence_incomplete",
    ):
        inspect_benchmark_source_revision_fence(
            primary,
            expected_revision=primary_sha,
            observed_reference_revision=primary_sha,
            companion_checkout=companion,
            expected_companion_revision=companion_sha,
            observed_companion_reference_revision=companion_sha,
            companion_manifest_relpath=manifest_rel,
        )

    with pytest.raises(
        BenchmarkSourceRevisionFenceError,
        match="companion_checkout_must_be_distinct",
    ):
        inspect_benchmark_source_revision_fence(
            primary,
            expected_revision=primary_sha,
            observed_reference_revision=primary_sha,
            companion_checkout=primary,
            expected_companion_revision=primary_sha,
            observed_companion_reference_revision=primary_sha,
        )

    for bad_relpath in (
        "../outside.json",
        "packs/../../outside.json",
        "/abs/manifest.json",
        "packs\\manifest.json",
    ):
        with pytest.raises(
            BenchmarkSourceRevisionFenceError,
            match="companion_manifest_relpath_invalid",
        ):
            inspect_benchmark_source_revision_fence(
                primary,
                expected_revision=primary_sha,
                observed_reference_revision=primary_sha,
                companion_checkout=companion,
                expected_companion_revision=companion_sha,
                observed_companion_reference_revision=companion_sha,
                companion_manifest_relpath=bad_relpath,
                expected_companion_manifest_sha256=manifest_sha,
            )

    outside_file = tmp_path / "outside-secret.json"
    outside_file.write_text(manifest_body, encoding="utf-8")
    symlink_manifest = companion / "packs" / "link-manifest.json"
    symlink_manifest.symlink_to(outside_file)
    try:
        with pytest.raises(
            BenchmarkSourceRevisionFenceError,
            match="companion_manifest_symlink_denied",
        ):
            inspect_benchmark_source_revision_fence(
                primary,
                expected_revision=primary_sha,
                observed_reference_revision=primary_sha,
                companion_checkout=companion,
                expected_companion_revision=companion_sha,
                observed_companion_reference_revision=companion_sha,
                companion_manifest_relpath="packs/link-manifest.json",
                expected_companion_manifest_sha256=manifest_sha,
            )
    finally:
        symlink_manifest.unlink()


def test_cost_attribution_wave9_peak_offpeak_and_beijing_schedule() -> None:
    # Wave-9 Batch 3 exact aggregate usage (Monday 16:35-17:51 BJT peak window)
    peak_receipt = build_benchmark_cost_attribution(
        model="deepseek-official/deepseek-flash",
        input_tokens=1_782_106,
        cache_read_tokens=276_734_464,
        cache_write_tokens=0,
        output_tokens=1_665_489,
        input_accounting="cache_miss_only",
        billing_window="peak",
    )
    assert peak_receipt["ok"] is True
    assert peak_receipt["schema_version"] == BENCHMARK_COST_ATTRIBUTION_SCHEMA_VERSION
    assert peak_receipt["currency"] == "CNY"
    assert peak_receipt["total_prompt_tokens"] == 278_516_570
    assert peak_receipt["total_tokens"] == 280_182_059
    assert peak_receipt["billed_cost"] == pytest.approx(27.95750256, abs=1e-9)
    assert peak_receipt["uncached_counterfactual_cost"] == pytest.approx(
        570.357052, abs=1e-9
    )
    assert peak_receipt["cache_discount_savings"] == pytest.approx(
        542.39954944, abs=1e-9
    )
    assert peak_receipt["cache_savings_ratio"] == pytest.approx(
        542.39954944 / 570.357052, abs=1e-12
    )

    # Off-peak (50% off: 0.02 / 1.00 / 1.00 / 4.00 CNY)
    offpeak_receipt = build_benchmark_cost_attribution(
        model="deepseek/deepseek-flash",
        input_tokens=1_782_106,
        cache_read_tokens=276_734_464,
        cache_write_tokens=0,
        output_tokens=1_665_489,
        billing_window="off_peak",
    )
    assert offpeak_receipt["resolved_model_id"] == "deepseek-official/deepseek-flash"
    assert offpeak_receipt["billed_cost"] == pytest.approx(13.97875128, abs=1e-9)
    assert offpeak_receipt["uncached_counterfactual_cost"] == pytest.approx(
        285.178526, abs=1e-9
    )

    # Auto Beijing UTC+8 billing-window classification
    assert resolve_beijing_billing_window("2026-12-07T16:45:00+08:00") == "peak"
    assert resolve_beijing_billing_window("2026-12-07T01:30:00Z") == "peak"  # 09:30 BJT Mon
    assert resolve_beijing_billing_window("2026-12-07T12:30:00+08:00") == "off_peak"
    assert resolve_beijing_billing_window("2026-12-07T18:00:00+08:00") == "off_peak"
    assert resolve_beijing_billing_window("2026-12-06T10:30:00+08:00") == "off_peak"  # Sun

    # Built-in DeepSeek-V4-Pro aliases and Volcengine Ark DeepSeek-V4.1-Flash rates
    v4_pro = build_benchmark_cost_attribution(
        model="deepseek-official/deepseek-reasoner",
        input_tokens=1_000_000,
        cache_read_tokens=2_000_000,
        output_tokens=1_000_000,
        billing_window="peak",
    )
    assert v4_pro["resolved_model_id"] == "deepseek-official/deepseek-v4-pro"
    assert v4_pro["billed_cost"] == pytest.approx(2.0 * 0.30 + 1.0 * 9.0 + 1.0 * 27.0)

    ark_std = build_benchmark_cost_attribution(
        model="ark/deepseek-v4-1-flash-260910",
        input_tokens=1_000_000,
        cache_read_tokens=5_000_000,
        output_tokens=500_000,
    )
    assert (
        ark_std["resolved_model_id"]
        == "volcengine-ark/deepseek-v4-1-flash-260910"
    )
    assert ark_std["billing_window"] == "standard"
    assert ark_std["billed_cost"] == pytest.approx(5.0 * 0.20 + 1.0 * 2.0 + 0.5 * 8.0)


def test_cost_attribution_total_prompt_mode_and_negative_guards(
    tmp_path: Path,
) -> None:
    # OpenAI total_prompt mode matches cache_miss_only when total_prompt = miss + hit
    total_mode = build_benchmark_cost_attribution(
        model="deepseek-official/deepseek-flash",
        input_tokens=278_516_570,
        cache_read_tokens=276_734_464,
        cache_write_tokens=0,
        output_tokens=1_665_489,
        input_accounting="total_prompt",
        billing_window="peak",
    )
    assert total_mode["cache_miss_tokens"] == 1_782_106
    assert total_mode["billed_cost"] == pytest.approx(27.95750256, abs=1e-9)

    # Zero-token edge case returns None ratios cleanly without ZeroDivisionError
    zero_run = build_benchmark_cost_attribution(
        model="deepseek-official/deepseek-flash",
        input_tokens=0,
        cache_read_tokens=0,
        output_tokens=0,
    )
    assert zero_run["cache_hit_ratio"] is None
    assert zero_run["cache_savings_ratio"] is None
    assert zero_run["billed_cost"] == 0.0

    # Fail closed when total_prompt < cache_read + cache_write
    with pytest.raises(
        BenchmarkCostAttributionError,
        match="total_prompt_tokens_less_than_cached_tokens",
    ):
        build_benchmark_cost_attribution(
            model="deepseek-official/deepseek-flash",
            input_tokens=500,
            cache_read_tokens=600,
            output_tokens=10,
            input_accounting="total_prompt",
        )

    # Fail closed on boolean token count
    with pytest.raises(BenchmarkCostAttributionError, match="input_tokens_invalid"):
        build_benchmark_cost_attribution(
            model="deepseek-official/deepseek-flash",
            input_tokens=True,
            output_tokens=10,
        )

    # CLI fail-closed check leaks no paths
    bad_usage = tmp_path / "private-usage.json"
    bad_usage.write_text(
        json.dumps(
            {
                "input_tokens": 100,
                "cache_read_tokens": 250,
                "output_tokens": 10,
                "input_accounting": "total_prompt",
            }
        ),
        encoding="utf-8",
    )
    failed_cli = _run_cli(
        "--format",
        "json",
        "benchmark",
        "cost-attribution",
        "--model",
        "deepseek-official/deepseek-flash",
        "--usage-json",
        str(bad_usage),
    )
    assert failed_cli.returncode == 1
    failed_payload = json.loads(failed_cli.stdout)
    assert failed_payload["ok"] is False
    assert (
        failed_payload["reason_code"]
        == "total_prompt_tokens_less_than_cached_tokens"
    )
    assert str(bad_usage) not in failed_cli.stdout


def test_cost_attribution_cli_custom_catalog_paired_efficiency_and_study_effort(
    tmp_path: Path,
) -> None:
    custom_catalog_path = tmp_path / "custom-pricing.json"
    custom_catalog_path.write_text(
        json.dumps(
            {
                "schema_version": BENCHMARK_PRICING_CATALOG_SCHEMA_VERSION,
                "catalog_version": "2026-12-07-override",
                "models": [
                    {
                        "model_id": "custom/test-model",
                        "aliases": ["test-model"],
                        "currency": "CNY",
                        "default_input_accounting": "cache_miss_only",
                        "cache_hit_per_1m": 0.10,
                        "cache_miss_per_1m": 1.00,
                        "cache_write_per_1m": 1.00,
                        "output_per_1m": 2.00,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    baseline_path = tmp_path / "baseline-usage.json"
    baseline_path.write_text(
        json.dumps(
            {
                "input_tokens": 1_000_000,
                "cache_read_tokens": 0,
                "output_tokens": 500_000,
            }
        ),
        encoding="utf-8",
    )

    # 1. Higher-is-better improvement via CLI: baseline cost = 2.00, treatment cost = 3.00,
    # metric 0.50 -> 0.75 (+0.25) => marginal_cost_per_metric_gain = 1.00 / 0.25 = 4.00
    higher_cli = _run_cli(
        "--format",
        "json",
        "benchmark",
        "cost-attribution",
        "--model",
        "test-model",
        "--input-tokens",
        "1000000",
        "--cache-read-tokens",
        "10000000",
        "--output-tokens",
        "500000",
        "--pricing-catalog-json",
        str(custom_catalog_path),
        "--baseline-usage-json",
        str(baseline_path),
        "--baseline-metric",
        "0.50",
        "--treatment-metric",
        "0.75",
        "--higher-is-better",
    )
    assert higher_cli.returncode == 0
    higher_payload = json.loads(higher_cli.stdout)
    assert higher_payload["pricing_catalog_source"] == "custom_override"
    assert higher_payload["billed_cost"] == pytest.approx(3.0)
    paired_hi = higher_payload["paired_comparison"]
    assert paired_hi["cost_delta"] == pytest.approx(1.0)
    assert paired_hi["direction_adjusted_metric_gain"] == pytest.approx(0.25)
    assert paired_hi["marginal_cost_per_metric_gain"] == pytest.approx(4.0)
    assert str(custom_catalog_path) not in higher_cli.stdout
    assert str(baseline_path) not in higher_cli.stdout

    # 2. Lower-is-better improvement: metric 10.0 -> 6.0 (gain = +4.0), cost_delta = +1.0 => 0.25
    lower_cli = _run_cli(
        "--format",
        "json",
        "benchmark",
        "cost-attribution",
        "--model",
        "test-model",
        "--input-tokens",
        "1000000",
        "--cache-read-tokens",
        "10000000",
        "--output-tokens",
        "500000",
        "--pricing-catalog-json",
        str(custom_catalog_path),
        "--baseline-usage-json",
        str(baseline_path),
        "--baseline-metric",
        "10.0",
        "--treatment-metric",
        "6.0",
        "--lower-is-better",
    )
    assert lower_cli.returncode == 0
    paired_lo = json.loads(lower_cli.stdout)["paired_comparison"]
    assert paired_lo["direction_adjusted_metric_gain"] == pytest.approx(4.0)
    assert paired_lo["marginal_cost_per_metric_gain"] == pytest.approx(0.25)

    # 3. Non-improving (flat & regressed) guard returns marginal_cost_per_metric_gain = None
    regressed = build_benchmark_cost_attribution(
        model="deepseek-official/deepseek-flash",
        input_tokens=2_000_000,
        output_tokens=500_000,
        baseline_usage={"input_tokens": 1_000_000, "output_tokens": 500_000},
        baseline_metric=0.80,
        treatment_metric=0.70,
        higher_is_better=True,
    )
    assert regressed["paired_comparison"]["direction_adjusted_metric_gain"] == pytest.approx(
        -0.10
    )
    assert regressed["paired_comparison"]["marginal_cost_per_metric_gain"] is None

    flat = build_benchmark_cost_attribution(
        model="deepseek-official/deepseek-flash",
        input_tokens=2_000_000,
        output_tokens=500_000,
        baseline_usage={"input_tokens": 1_000_000, "output_tokens": 500_000},
        baseline_metric=0.80,
        treatment_metric=0.80,
        higher_is_better=True,
    )
    assert flat["paired_comparison"]["marginal_cost_per_metric_gain"] is None

    # 4. Experiment-board effort projection & study_effort aggregation
    effort_fields = build_cost_attribution_effort_fields(higher_payload)
    board_row = normalize_benchmark_experiment_board_row(
        {
            "schema_version": BENCHMARK_EXPERIMENT_BOARD_ROW_SCHEMA_VERSION,
            "benchmark_id": "heldout-bench",
            "study_id": "wave9",
            "case_id": "case-1",
            "run_id": "run-1",
            "arm_id": "baseline",
            "arm_role": "baseline",
            "attempt": 1,
            "status": "completed",
            "observed_at": "2026-12-07T17:00:00+08:00",
            "model_id": "deepseek-flash",
            "protocol_id": "proto-v1",
            "comparison_protocol_id": "proto-v1",
            "claim_scope": "matched_study",
            "primary_metric": "pass_rate",
            "metrics": {"pass_rate": {"value": 1}},
            "countability": {
                "integrity_qualified": True,
                "official_result_present": True,
                "score_countable": True,
            },
            "treatment_fidelity": "not_applicable",
            "effort": {"duration_ms": 12000, **effort_fields},
            "insight": {"status": "pending"},
        }
    )
    selected_agg = study_effort.aggregate_selected_effort([board_row])
    terminal_agg = study_effort.aggregate_terminal_effort([board_row])
    assert selected_agg["billed_cost_cny"] == {
        "denominator": 1,
        "sum": 3.0,
        "mean": 3.0,
        "median": 3.0,
    }
    assert terminal_agg["billed_cost_cny"] == {
        "measured_run_count": 1,
        "observed_sum": 3.0,
    }


def test_negative_cache_discount_savings_preserved_through_board_and_study_summary(
    tmp_path: Path,
) -> None:
    surcharge_catalog = tmp_path / "surcharge-catalog.json"
    surcharge_catalog.write_text(
        json.dumps(
            {
                "schema_version": BENCHMARK_PRICING_CATALOG_SCHEMA_VERSION,
                "catalog_version": "2026-12-07-write-surcharge",
                "models": [
                    {
                        "model_id": "custom/write-surcharge",
                        "currency": "CNY",
                        "default_input_accounting": "cache_miss_only",
                        "cache_hit_per_1m": 0.20,
                        "cache_miss_per_1m": 2.00,
                        "cache_write_per_1m": 4.00,
                        "output_per_1m": 4.00,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    cli_completed = _run_cli(
        "--format",
        "json",
        "benchmark",
        "cost-attribution",
        "--model",
        "custom/write-surcharge",
        "--input-tokens",
        "0",
        "--cache-write-tokens",
        "1000000",
        "--output-tokens",
        "0",
        "--pricing-catalog-json",
        str(surcharge_catalog),
    )
    assert cli_completed.returncode == 0
    receipt = json.loads(cli_completed.stdout)
    assert receipt["billed_cost"] == pytest.approx(4.0)
    assert receipt["uncached_counterfactual_cost"] == pytest.approx(2.0)
    assert receipt["cache_discount_savings"] == pytest.approx(-2.0)
    assert receipt["cache_savings_ratio"] == pytest.approx(-1.0)

    effort_fields = build_cost_attribution_effort_fields(receipt)
    assert effort_fields["billed_cost_cny"] == pytest.approx(4.0)
    assert effort_fields["uncached_counterfactual_cost_cny"] == pytest.approx(2.0)
    assert effort_fields["cache_discount_savings_cny"] == pytest.approx(-2.0)

    baseline_row = normalize_benchmark_experiment_board_row(
        {
            "schema_version": BENCHMARK_EXPERIMENT_BOARD_ROW_SCHEMA_VERSION,
            "benchmark_id": "heldout-bench",
            "study_id": "cache-write-study",
            "case_id": "case-1",
            "run_id": "base-run-1",
            "arm_id": "goal_plain",
            "arm_role": "baseline",
            "attempt": 1,
            "status": "completed",
            "observed_at": "2026-12-07T17:00:00+08:00",
            "model_id": "write-surcharge",
            "protocol_id": "proto-v1",
            "comparison_protocol_id": "proto-v1",
            "claim_scope": "matched_study",
            "primary_metric": "score",
            "metrics": {"score": {"value": 10, "higher_is_better": True}},
            "countability": {
                "integrity_qualified": True,
                "official_result_present": True,
                "score_countable": True,
            },
            "treatment_fidelity": "not_applicable",
            "effort": {"duration_ms": 5000, **effort_fields},
            "insight": {"status": "pending"},
        }
    )
    row_effort = baseline_row["effort"]
    assert isinstance(row_effort, dict)
    assert row_effort["cache_discount_savings_cny"] == pytest.approx(-2.0)

    # Unsigned billed and uncached counterfactual costs remain strictly non-negative.
    with pytest.raises(ValueError, match="non-negative"):
        normalize_benchmark_experiment_board_row(
            {
                **baseline_row,
                "effort": {**row_effort, "billed_cost_cny": -0.01},
            }
        )

    manifest: dict[str, object] = {
        "schema_version": BENCHMARK_STUDY_MANIFEST_SCHEMA_VERSION,
        "benchmark_id": "heldout-bench",
        "study_id": "cache-write-study",
        "protocol_id": "proto-v1",
        "comparison_protocol_id": "proto-v1",
        "case_set": {"case_set_id": "set-1", "case_ids": ["case-1"]},
        "factors": [{"factor_id": "loopx", "levels": ["off", "on"]}],
        "arms": [
            {
                "arm_id": "goal_plain",
                "arm_role": "baseline",
                "factor_assignments": {"loopx": "off"},
            },
            {
                "arm_id": "loopx_plain",
                "arm_role": "treatment",
                "factor_assignments": {"loopx": "on"},
            },
        ],
        "baseline_arm_id": "goal_plain",
        "metrics": [
            {
                "metric_name": "score",
                "role": "primary",
                "binary": False,
                "higher_is_better": True,
            }
        ],
        "source_revisions": [{"component": "runner", "revision": "a" * 40}],
        "privacy_classification": "public_safe",
    }
    store_path = tmp_path / "study-uploads.jsonl"
    row_envelope = build_benchmark_upload_envelope(
        record_kind="experiment_board_row",
        payload=baseline_row,
        producer_id="adapter-test",
        producer_version="1.0.0",
        benchmark_id="heldout-bench",
        study_id="cache-write-study",
        idempotency_key="base-run-1-v1",
        observed_at="2026-12-07T17:01:00+08:00",
        source_revision="a" * 40,
    )
    simulate_benchmark_upload(store_path, row_envelope, execute=True)
    dashboard = build_benchmark_study_dashboard(
        manifest,
        read_benchmark_local_upload_records(store_path),
    )
    arms = dashboard["arms"]
    assert isinstance(arms, list)
    base_arm = arms[0]
    assert isinstance(base_arm, dict)
    base_effort = base_arm["effort"]
    base_terminal_effort = base_arm["terminal_effort"]
    assert isinstance(base_effort, dict)
    assert isinstance(base_terminal_effort, dict)
    assert base_effort["cache_discount_savings_cny"] == {
        "denominator": 1,
        "sum": -2.0,
        "mean": -2.0,
        "median": -2.0,
    }
    assert base_terminal_effort["cache_discount_savings_cny"] == {
        "measured_run_count": 1,
        "observed_sum": -2.0,
    }


def test_paired_auto_billing_window_requires_per_arm_timestamps_or_explicit_shared_window(
    tmp_path: Path,
) -> None:
    catalog_path = tmp_path / "peak-offpeak-catalog.json"
    catalog_path.write_text(
        json.dumps(
            {
                "schema_version": BENCHMARK_PRICING_CATALOG_SCHEMA_VERSION,
                "catalog_version": "2026-12-07-window-test",
                "models": [
                    {
                        "model_id": "custom/windowed-model",
                        "currency": "CNY",
                        "default_input_accounting": "cache_miss_only",
                        "default_billing_window": "peak",
                        "billing_windows": {
                            "peak": {
                                "cache_hit_per_1m": 0.20,
                                "cache_miss_per_1m": 2.00,
                                "cache_write_per_1m": 2.00,
                                "output_per_1m": 2.00,
                            },
                            "off_peak": {
                                "cache_hit_per_1m": 0.10,
                                "cache_miss_per_1m": 1.00,
                                "cache_write_per_1m": 1.00,
                                "output_per_1m": 1.00,
                            },
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    baseline_no_ts = tmp_path / "baseline-no-ts.json"
    baseline_no_ts.write_text(
        json.dumps({"input_tokens": 1_000_000, "output_tokens": 0}),
        encoding="utf-8",
    )

    # (a) --billing-window auto with missing baseline observed_at must fail closed
    missing_ts_cli = _run_cli(
        "--format",
        "json",
        "benchmark",
        "cost-attribution",
        "--model",
        "custom/windowed-model",
        "--input-tokens",
        "1000000",
        "--output-tokens",
        "0",
        "--billing-window",
        "auto",
        "--observed-at",
        "2026-12-07T10:00:00+08:00",
        "--pricing-catalog-json",
        str(catalog_path),
        "--baseline-usage-json",
        str(baseline_no_ts),
        "--baseline-metric",
        "10",
        "--treatment-metric",
        "11",
    )
    assert missing_ts_cli.returncode == 1
    missing_ts_payload = json.loads(missing_ts_cli.stdout)
    assert missing_ts_payload["ok"] is False
    assert (
        missing_ts_payload["reason_code"]
        == "paired_baseline_auto_billing_window_requires_observed_at"
    )

    # (b) --billing-window auto with independent per-arm timestamps (21:00 off_peak vs 10:00 peak)
    baseline_offpeak = tmp_path / "baseline-2100.json"
    baseline_offpeak.write_text(
        json.dumps(
            {
                "input_tokens": 1_000_000,
                "output_tokens": 0,
                "observed_at": "2026-12-07T21:00:00+08:00",
            }
        ),
        encoding="utf-8",
    )
    independent_ts_cli = _run_cli(
        "--format",
        "json",
        "benchmark",
        "cost-attribution",
        "--model",
        "custom/windowed-model",
        "--input-tokens",
        "1000000",
        "--output-tokens",
        "0",
        "--billing-window",
        "auto",
        "--observed-at",
        "2026-12-07T10:00:00+08:00",
        "--pricing-catalog-json",
        str(catalog_path),
        "--baseline-usage-json",
        str(baseline_offpeak),
        "--baseline-metric",
        "10",
        "--treatment-metric",
        "11",
    )
    assert independent_ts_cli.returncode == 0
    indep_payload = json.loads(independent_ts_cli.stdout)
    assert indep_payload["billing_window"] == "peak"
    assert indep_payload["billing_window_source"] == "per_arm_observed_at"
    indep_paired = indep_payload["paired_comparison"]
    assert indep_paired["billing_window_resolution"] == "per_arm_observed_at"
    assert indep_paired["baseline"]["billing_window"] == "off_peak"
    assert indep_paired["cost_delta"] == pytest.approx(1.0)
    assert indep_paired["dominates_baseline"] is False

    # (c) Explicit shared billing window succeeds without observed_at and discloses shared source
    shared_window_cli = _run_cli(
        "--format",
        "json",
        "benchmark",
        "cost-attribution",
        "--model",
        "custom/windowed-model",
        "--input-tokens",
        "1000000",
        "--output-tokens",
        "0",
        "--billing-window",
        "peak",
        "--pricing-catalog-json",
        str(catalog_path),
        "--baseline-usage-json",
        str(baseline_no_ts),
        "--baseline-metric",
        "10",
        "--treatment-metric",
        "11",
    )
    assert shared_window_cli.returncode == 0
    shared_payload = json.loads(shared_window_cli.stdout)
    assert shared_payload["billing_window"] == "peak"
    assert shared_payload["billing_window_source"] == "explicit_shared_window"
    shared_paired = shared_payload["paired_comparison"]
    assert shared_paired["billing_window_resolution"] == "explicit_shared_window"
    assert (
        shared_paired["baseline"]["billing_window_source"]
        == "explicit_shared_window"
    )
    assert shared_paired["cost_delta"] == pytest.approx(0.0)
    assert shared_paired["dominates_baseline"] is True


def test_extreme_finite_rate_overflow_emits_strict_rfc8259_json_error(
    tmp_path: Path,
) -> None:
    extreme_catalog = tmp_path / "extreme-rate.json"
    extreme_catalog.write_text(
        json.dumps(
            {
                "schema_version": BENCHMARK_PRICING_CATALOG_SCHEMA_VERSION,
                "catalog_version": "2026-12-07-extreme",
                "models": [
                    {
                        "model_id": "custom/extreme-model",
                        "currency": "CNY",
                        "default_input_accounting": "cache_miss_only",
                        "cache_hit_per_1m": 0.0,
                        "cache_miss_per_1m": 1e308,
                        "cache_write_per_1m": 0.0,
                        "output_per_1m": 0.0,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    overflow_cli = _run_cli(
        "--format",
        "json",
        "benchmark",
        "cost-attribution",
        "--model",
        "custom/extreme-model",
        "--input-tokens",
        "2000000",
        "--output-tokens",
        "0",
        "--pricing-catalog-json",
        str(extreme_catalog),
    )

    def _reject_non_finite_constant(token: str) -> object:
        raise AssertionError(f"Non-RFC8259 JSON token emitted: {token}")

    strict_payload = json.loads(
        overflow_cli.stdout,
        parse_constant=_reject_non_finite_constant,
    )
    assert overflow_cli.returncode == 1
    assert strict_payload["ok"] is False
    assert strict_payload["reason_code"] == "cost_value_overflow"
    assert str(extreme_catalog) not in overflow_cli.stdout
