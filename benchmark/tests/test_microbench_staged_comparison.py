from __future__ import annotations

import copy
import json
from pathlib import Path
import subprocess
import sys
from typing import Any

import pytest

from benchmark.microbench.staged_comparison import (
    STAGED_COMPARISON_SCHEMA_VERSION,
    compare_staged_microbench,
    parse_stage_snapshot,
    render_staged_comparison_markdown,
)
from loopx.public_safe_text import TEXT_OWNER_CATEGORIES, classify_private_text


def _make_tier0_receipt(
    *,
    head_commit: str = "3aa76af29dff583e00e0dca3a4a783ca91e3cf43",
    wall_seconds: float = 4.5,
    passed: bool = True,
    m1_bytes: int = 72_000,
    m1_tokens: int = 18_400,
    m2_bytes: int = 5_800,
    m2_tokens: int = 1_260,
    m4_hit: int = 420,
    m4_search: int = 1_128,
    m4_slice: int = 8_000,
    m4_rejection_rate: float = 1.0,
) -> dict[str, Any]:
    return {
        "schema_version": "loopx_microbench_v0",
        "passed": passed,
        "suite": "all",
        "context_delivery_mode": "auto",
        "tier0": {
            "schema_version": "loopx_microbench_differential_v0",
            "head_commit": head_commit,
            "context_delivery_mode": "auto",
            "passed": passed,
            "wall_seconds": wall_seconds,
            "scenarios": [
                {
                    "scenario_id": "m1_envelope_scoped_recovery",
                    "passed": passed,
                    "comparison": {
                        "behavior_preserved": passed,
                        "deltas": {"wire_bytes": -1000, "prompt_tokens": -250},
                    },
                    "head": {
                        "efficiency": {
                            "wire_bytes": m1_bytes,
                            "prompt_tokens": m1_tokens,
                            "tool_calls": 3,
                            "round_trips": 3,
                        }
                    },
                },
                {
                    "scenario_id": "m2_epoch_prefetch_semantic_fold",
                    "passed": passed,
                    "comparison": {
                        "behavior_preserved": passed,
                        "deltas": {"wire_bytes": -500, "prompt_tokens": -100},
                    },
                    "head": {
                        "efficiency": {
                            "wire_bytes": m2_bytes,
                            "prompt_tokens": m2_tokens,
                            "tool_calls": 1,
                            "round_trips": 1,
                        }
                    },
                },
                {
                    "scenario_id": "M4a_handoff_and_peer_diagnosis",
                    "passed": passed,
                    "checks": {"bounded_output": passed},
                    "violations": [],
                },
            ],
            "m4_tier0_gate": {
                "passed": passed,
                "observed_caps": {
                    "max_hit_chars": m4_hit,
                    "max_search_total_chars": m4_search,
                    "max_slice_chars": m4_slice,
                },
                "boundary": {
                    "disabled_ok": True,
                    "preview_ok": True,
                    "rejection_rate": m4_rejection_rate,
                },
            },
        },
    }


def test_four_stage_abcd_progression_computes_adjacent_and_cumulative_reductions() -> None:
    stage_a = parse_stage_snapshot("stage_a", _make_tier0_receipt(wall_seconds=5.0, m1_bytes=72_000, m1_tokens=18_400, m2_bytes=5_800, m2_tokens=1_260))
    stage_b = parse_stage_snapshot("stage_b", _make_tier0_receipt(wall_seconds=4.8, m1_bytes=36_000, m1_tokens=9_200, m2_bytes=5_800, m2_tokens=1_260))
    stage_c = parse_stage_snapshot("stage_c", _make_tier0_receipt(wall_seconds=4.6, m1_bytes=25_000, m1_tokens=6_300, m2_bytes=3_200, m2_tokens=900))
    stage_d = parse_stage_snapshot("stage_d", _make_tier0_receipt(wall_seconds=4.3, m1_bytes=25_000, m1_tokens=6_300, m2_bytes=2_600, m2_tokens=840))

    report = compare_staged_microbench([stage_a, stage_b, stage_c, stage_d])
    assert report.schema_version == STAGED_COMPARISON_SCHEMA_VERSION
    assert report.stage_ids == ("stage_a", "stage_b", "stage_c", "stage_d")
    assert len(report.transitions) == 3
    assert report.verdict == "improved"
    assert report.regression_flags == ()
    assert set(report.improvement_signals) == {
        "cumulative_wire_bytes_reduced",
        "cumulative_prompt_tokens_reduced",
        "cumulative_wall_seconds_reduced",
    }
    assert report.cumulative.delta_total_wire_bytes == (27_600 - 77_800)
    assert report.cumulative.delta_total_prompt_tokens == (7_140 - 19_660)

    md = render_staged_comparison_markdown(report)
    assert "# RFC #11976 Staged Microbench Comparison" in md
    assert "`stage_a -> stage_b -> stage_c -> stage_d`" in md
    assert classify_private_text(md, categories=TEXT_OWNER_CATEGORIES) is None
    assert classify_private_text(json.dumps(report.to_dict()), categories=TEXT_OWNER_CATEGORIES) is None


def test_m4_cap_violation_wire_regression_and_wall_spike_fail_closed() -> None:
    stage_a = parse_stage_snapshot("stage_a", _make_tier0_receipt(wall_seconds=4.0, m1_bytes=25_000, m1_tokens=6_300))
    stage_b = parse_stage_snapshot(
        "stage_b",
        _make_tier0_receipt(
            wall_seconds=8.2,
            m1_bytes=30_000,
            m1_tokens=7_500,
            m4_hit=500,
            m4_rejection_rate=0.9,
        ),
    )

    report = compare_staged_microbench([stage_a, stage_b])
    assert report.verdict == "regressed"
    assert set(report.regression_flags) == {
        "m4_cap_violated:stage_b",
        "wire_bytes_regressed:stage_a->stage_b",
        "prompt_tokens_regressed:stage_a->stage_b",
        "wall_latency_regressed:stage_a->stage_b",
    }


def test_comparability_guards_reject_duplicate_stage_and_scenario_mismatch() -> None:
    s1 = parse_stage_snapshot("stage_a", _make_tier0_receipt())
    with pytest.raises(ValueError, match="Duplicate stage_id"):
        compare_staged_microbench([s1, s1])

    raw_other = _make_tier0_receipt()
    raw_other["tier0"]["scenarios"].pop()
    s2 = parse_stage_snapshot("stage_b", raw_other)
    with pytest.raises(ValueError, match="Scenario set mismatch"):
        compare_staged_microbench([s1, s2])


def test_real_tier0_microbench_output_and_cli_exit_codes(tmp_path: Path) -> None:
    # Run the real Tier-0 microbench on origin/main and feed its actual receipt through staged_comparison CLI.
    real_proc = subprocess.run(
        [sys.executable, "-m", "benchmark.microbench.run", "--tier", "0", "--suite", "all", "--format", "json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert real_proc.returncode == 0, real_proc.stderr
    real_receipt = json.loads(real_proc.stdout)

    stage_a_path = tmp_path / "stage_a.json"
    stage_b_path = tmp_path / "stage_b.json"
    stage_bad_path = tmp_path / "stage_bad.json"

    stage_a_path.write_text(json.dumps(real_receipt), encoding="utf-8")

    # Stage B reduces M1 wire_bytes & prompt_tokens cleanly while preserving all M4 caps.
    stage_b_receipt = copy.deepcopy(real_receipt)
    for sc in stage_b_receipt["tier0"]["scenarios"]:
        if sc["scenario_id"] == "m1_envelope_scoped_recovery":
            sc["head"]["efficiency"]["wire_bytes"] = max(1, sc["head"]["efficiency"]["wire_bytes"] - 2000)
            sc["head"]["efficiency"]["prompt_tokens"] = max(1, sc["head"]["efficiency"]["prompt_tokens"] - 500)
    stage_b_path.write_text(json.dumps(stage_b_receipt), encoding="utf-8")

    # Stage Bad exceeds M4 hit cap (421 > 420).
    stage_bad_receipt = copy.deepcopy(real_receipt)
    stage_bad_receipt["tier0"]["m4_tier0_gate"]["observed_caps"]["max_hit_chars"] = 421
    stage_bad_path.write_text(json.dumps(stage_bad_receipt), encoding="utf-8")

    ok_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.microbench.staged_comparison",
            "--stage",
            f"stage_a={stage_a_path}",
            "--stage",
            f"stage_b={stage_b_path}",
            "--fail-on-regression",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert ok_proc.returncode == 0, ok_proc.stderr
    parsed = json.loads(ok_proc.stdout)
    assert parsed["verdict"] == "improved"
    assert parsed["cumulative"]["delta_total_wire_bytes"] == -2000
    assert str(tmp_path) not in ok_proc.stdout

    fail_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.microbench.staged_comparison",
            "--stage",
            f"stage_a={stage_a_path}",
            "--stage",
            f"stage_bad={stage_bad_path}",
            "--format",
            "markdown",
            "--fail-on-regression",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert fail_proc.returncode == 2
    assert "m4_cap_violated:stage_bad" in fail_proc.stdout
    assert str(tmp_path) not in fail_proc.stdout
