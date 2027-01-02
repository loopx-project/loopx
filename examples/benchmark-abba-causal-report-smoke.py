#!/usr/bin/env python3
"""Public offline smoke for paired ABBA causal statistics & 8h active-clock gates.

Verifies independent analytical properties on synthetic multi-benchmark ABBA
fixtures with zero external API calls, zero local private paths, and strict
subprocess CLI readback via ``sys.executable``.
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from benchmark.runtime.abba_statistics import (  # noqa: E402
    FORMAL_SLOT_ACTIVE_SECONDS_MIN,
    SCHEMA_VERSION,
    evaluate_abba_campaign,
)


def _synthetic_slot(
    pos: str,
    score: float,
    *,
    factor_key: str,
    active_seconds: float = FORMAL_SLOT_ACTIVE_SECONDS_MIN + 60.0,
    compute_origin: str = "local_fixed_subscription",
    overhead: dict[str, float | None] | None = None,
) -> dict[str, object]:
    is_treatment = pos in {"B1", "B2"}
    return {
        "abba_position": pos,
        "arm_id": f"treatment_{factor_key}" if is_treatment else "baseline_raw",
        "score": score,
        "checkpoint_sha256": "1" * 64,
        "model": "gpt-5.4",
        "reasoning_effort": "xhigh",
        "budget_policy": "active_8h_per_slot",
        "frozen_judge_digest": "2" * 64,
        "compute_origin": compute_origin,
        "desktop_unchanged": True,
        "active_compute_seconds": active_seconds,
        "quota_wait_seconds": 600.0,
        "total_wall_seconds": active_seconds + 1200.0,
        "control_plane_overhead": overhead
        if overhead is not None
        else {
            "wall_overhead_ratio": 0.014,
            "context_overhead_ratio": 0.019,
            "tool_overhead_ratio": 0.008,
        },
        "billing_usd": "unknown",
        "remaining_tokens": None,
        "factor_config": {factor_key: is_treatment, "control_anchor": "fixed"},
    }


def _synthetic_block(
    block_id: str,
    scores: tuple[float, float, float, float],
    *,
    factor_name: str,
    benchmark_family: str,
    case_id: str,
    signal_axis: str,
    score_polarity: str = "higher_is_better",
    active_seconds: float = FORMAL_SLOT_ACTIVE_SECONDS_MIN + 60.0,
) -> dict[str, object]:
    return {
        "block_id": block_id,
        "factor_name": factor_name,
        "benchmark_family": benchmark_family,
        "case_id": case_id,
        "signal_axis": signal_axis,
        "score_polarity": score_polarity,
        "slots": [
            _synthetic_slot(
                pos,
                sc,
                factor_key=factor_name,
                active_seconds=active_seconds,
            )
            for pos, sc in zip(("A1", "B1", "B2", "A2"), scores, strict=True)
        ],
    }


def main() -> int:
    # 6 formal blocks across 3 benchmark families & 3 signal axes (5 positive, 1 negative)
    # + 1 sub-8h diagnostic block that must NOT contaminate formal inference.
    blocks = [
        _synthetic_block(
            "vliw-af-1",
            (1141.0, 1118.0, 1122.0, 1149.0),  # raw delta = -25 -> lower_is_better => +25.0
            factor_name="auto_fold",
            benchmark_family="edgebench",
            case_id="vliw_kernel_optimization",
            signal_axis="uplift_discriminator",
            score_polarity="lower_is_better",
        ),
        _synthetic_block(
            "vliw-af-2",
            (1108.0, 1094.0, 1096.0, 1110.0),  # raw delta = -14 -> +14.0
            factor_name="auto_fold",
            benchmark_family="edgebench",
            case_id="vliw_kernel_optimization",
            signal_axis="uplift_discriminator",
            score_polarity="lower_is_better",
        ),
        _synthetic_block(
            "blc-af-3",
            (60.0, 72.0, 74.0, 62.0),  # +12.0
            factor_name="auto_fold",
            benchmark_family="frontiercs2",
            case_id="batch_local_counting",
            signal_axis="capability_probe",
        ),
        _synthetic_block(
            "blc-af-4",
            (65.0, 75.0, 77.0, 67.0),  # +10.0
            factor_name="auto_fold",
            benchmark_family="frontiercs2",
            case_id="batch_local_counting",
            signal_axis="capability_probe",
        ),
        _synthetic_block(
            "lhtb-af-5",
            (80.0, 88.0, 90.0, 82.0),  # +8.0
            factor_name="auto_fold",
            benchmark_family="lhtb",
            case_id="duckdb-optimizer-closure",
            signal_axis="regression_sentinel",
        ),
        _synthetic_block(
            "lhtb-af-6-neg",
            (85.0, 82.0, 80.0, 83.0),  # -3.0 negative sentinel (must be preserved!)
            factor_name="auto_fold",
            benchmark_family="lhtb",
            case_id="rush-hour-campaign",
            signal_axis="regression_sentinel",
        ),
        _synthetic_block(
            "short-diag-7",
            (10.0, 90.0, 90.0, 10.0),  # huge synthetic delta but <8h => diagnostic_only!
            factor_name="auto_fold",
            benchmark_family="edgebench",
            case_id="short_diagnostic_only",
            signal_axis="uplift_discriminator",
            active_seconds=7200.0,
        ),
    ]

    report = evaluate_abba_campaign(blocks, campaign_id="smoke-abba-causal-v0")
    assert report["schema_version"] == SCHEMA_VERSION
    assert report["overview"]["formal_8h_blocks"] == 6
    assert report["overview"]["diagnostic_only_blocks"] == 1
    assert report["overview"]["disqualified_blocks"] == 0
    assert report["diversity_audit"]["diversity_balanced"] is True

    # Independent analytical oracle: mean([25, 14, 12, 10, 8, -3]) = 66 / 6 = 11.0
    af = report["factor_summaries"]["auto_fold"]
    assert abs(af["formal_mean_signed_improvement"] - 11.0) < 1e-6
    assert af["formal_direction_counts"] == {"positive": 5, "negative": 1, "neutral": 0}
    assert af["formal_randomization_test"]["can_reach_alpha_005"] is True
    assert len(report["negative_and_neutral_results"]) == 1
    assert report["negative_and_neutral_results"][0]["block_id"] == "lhtb-af-6-neg"

    # CLI subprocess readback via sys.executable (no nested uv run).
    with tempfile.TemporaryDirectory() as tmp:
        inp = Path(tmp) / "campaign.json"
        out = Path(tmp) / "report.json"
        inp.write_text(json.dumps({"campaign_id": "smoke-cli", "blocks": blocks}), encoding="utf-8")
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "benchmark.runtime.abba_statistics",
                "evaluate",
                "--input",
                str(inp),
                "--format",
                "json",
                "--output-json",
                str(out),
            ],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        cli_report = json.loads(proc.stdout)
        assert cli_report["overview"] == report["overview"]
        assert json.loads(out.read_text(encoding="utf-8"))["schema_version"] == SCHEMA_VERSION

    print(
        json.dumps(
            {
                "ok": True,
                "schema_version": SCHEMA_VERSION,
                "formal_8h_blocks": report["overview"]["formal_8h_blocks"],
                "diagnostic_only_blocks": report["overview"]["diagnostic_only_blocks"],
                "formal_mean_signed_improvement": af["formal_mean_signed_improvement"],
                "p_value_two_sided": af["formal_randomization_test"]["p_value_two_sided"],
                "diversity_balanced": report["diversity_audit"]["diversity_balanced"],
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
