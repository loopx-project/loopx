"""Tests for active-compute clock & 3D control-plane overhead telemetry on experiment_board."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from loopx.capabilities.benchmark_toolkit import experiment_board as eb
from loopx.capabilities.benchmark_toolkit.study_effort import (
    aggregate_selected_effort,
    aggregate_terminal_effort,
)
from tests.source_cli import run_source_cli


def _make_row(
    run_id: str,
    *,
    arm_id: str = "baseline_raw",
    arm_role: str = "baseline",
    comparison_anchor_run_id: str | None = None,
    effort: dict[str, object] | None = None,
) -> dict[str, object]:
    row: dict[str, object] = {
        "schema_version": "benchmark_experiment_board_row_v0",
        "benchmark_id": "edgebench",
        "study_id": "abba-8h-pilot",
        "case_id": "vliw_kernel_optimization",
        "run_id": run_id,
        "arm_id": arm_id,
        "arm_role": arm_role,
        "attempt": 1,
        "status": "completed",
        "observed_at": "2026-12-22T10:00:00Z",
        "model_id": "gpt-5.4",
        "protocol_id": "ckpt-abba-8h-v1",
        "comparison_protocol_id": "abba-v1",
        "claim_scope": "matched_study",
        "primary_metric": "cycles",
        "metrics": {
            "cycles": {"value": 1090.0, "unit": "cycles", "higher_is_better": False}
        },
        "countability": {
            "integrity_qualified": True,
            "official_result_present": True,
            "score_countable": True,
        },
        "treatment_fidelity": "not_applicable" if arm_role == "baseline" else "qualified",
        "effort": effort if effort is not None else {},
        "insight": {"status": "pending"},
    }
    if comparison_anchor_run_id is not None:
        row["comparison_anchor_run_id"] = comparison_anchor_run_id
    return row


def test_experiment_board_accepts_active_clock_and_3d_overhead_and_aggregates_cleanly(
    tmp_path: Path,
) -> None:
    board_path = tmp_path / "experiment-board.jsonl"
    row_a = _make_row(
        "slot-a1",
        arm_id="baseline_raw",
        arm_role="baseline",
        effort={
            "duration_ms": 32_400_000,
            "active_compute_ms": 28_800_000,
            "excluded_non_active_ms": 3_600_000,
            "control_plane_wall_overhead_ratio": 0.012,
            "control_plane_context_overhead_ratio": 0.019,
            "control_plane_tool_overhead_ratio": 0.008,
        },
    )
    row_b = _make_row(
        "slot-b1",
        arm_id="treatment_auto_fold",
        arm_role="treatment",
        comparison_anchor_run_id="slot-a1",
        effort={
            "duration_ms": 34_000_000,
            "active_compute_ms": 29_100_000,
            "excluded_non_active_ms": 4_900_000,
            "control_plane_wall_overhead_ratio": 0.018,
            "control_plane_context_overhead_ratio": 0.024,
            # Omit tool overhead on row_b to verify partial denominator preservation!
        },
    )
    eb.upsert_benchmark_experiment_board_row(board_path, row_a)
    eb.upsert_benchmark_experiment_board_row(board_path, row_b)

    loaded = eb.read_benchmark_experiment_board_rows(board_path)
    assert len(loaded) == 2

    sel: Any = aggregate_selected_effort(loaded)
    assert sel["active_compute_ms"]["denominator"] == 2
    assert sel["active_compute_ms"]["mean"] == pytest.approx(28_950_000.0)
    assert sel["excluded_non_active_ms"]["denominator"] == 2
    assert sel["control_plane_wall_overhead_ratio"]["under_5pct"] is True
    assert sel["control_plane_context_overhead_ratio"]["max"] == pytest.approx(0.024)
    # Tool overhead reported only on 1 of 2 rows -> denominator stays 1 and under_5pct stays None (fail-closed).
    assert sel["control_plane_tool_overhead_ratio"]["denominator"] == 1
    assert sel["control_plane_tool_overhead_ratio"]["mean"] == pytest.approx(0.008)
    assert sel["control_plane_tool_overhead_ratio"]["under_5pct"] is None

    term = aggregate_terminal_effort(loaded)
    assert term["active_compute_ms"] == {
        "measured_run_count": 2,
        "observed_sum": 57_900_000,
    }
    assert term["excluded_non_active_ms"] == {
        "measured_run_count": 2,
        "observed_sum": 8_500_000,
    }


def test_overhead_ge_5pct_sets_under_5pct_false_and_omitted_rows_stay_backward_compatible() -> None:
    legacy_row = eb.normalize_benchmark_experiment_board_row(
        _make_row("legacy-1", effort={"duration_ms": 5000, "token_count": 1200})
    )
    sel_legacy = aggregate_selected_effort([legacy_row])
    term_legacy = aggregate_terminal_effort([legacy_row])
    assert "active_compute_ms" not in sel_legacy
    assert "control_plane_wall_overhead_ratio" not in sel_legacy
    assert "active_compute_ms" not in term_legacy

    over_row = eb.normalize_benchmark_experiment_board_row(
        _make_row(
            "over-5pct",
            effort={
                "duration_ms": 30_000_000,
                "active_compute_ms": 28_800_000,
                "control_plane_context_overhead_ratio": 0.051,
            },
        )
    )
    sel_over: Any = aggregate_selected_effort([over_row])
    assert sel_over["control_plane_context_overhead_ratio"]["under_5pct"] is False
    assert sel_over["control_plane_context_overhead_ratio"]["max"] == pytest.approx(0.051)
    assert "control_plane_tool_overhead_ratio" not in sel_over

    # Partial coverage with a >=5% violation must still fail closed (under_5pct is False).
    sel_partial_over: Any = aggregate_selected_effort([legacy_row, over_row])
    assert sel_partial_over["control_plane_context_overhead_ratio"]["denominator"] == 1
    assert sel_partial_over["control_plane_context_overhead_ratio"]["under_5pct"] is False


def test_fail_closed_when_active_or_sum_exceeds_wall_or_overhead_invalid() -> None:
    with pytest.raises(ValueError, match="effort.active_compute_ms cannot exceed effort.duration_ms"):
        eb.normalize_benchmark_experiment_board_row(
            _make_row(
                "bad-active-gt-wall",
                effort={"duration_ms": 10_000, "active_compute_ms": 12_000},
            )
        )

    with pytest.raises(
        ValueError,
        match="effort.active_compute_ms \\+ effort.excluded_non_active_ms cannot exceed effort.duration_ms",
    ):
        eb.normalize_benchmark_experiment_board_row(
            _make_row(
                "bad-sum-gt-wall",
                effort={
                    "duration_ms": 10_000,
                    "active_compute_ms": 7_000,
                    "excluded_non_active_ms": 4_000,
                },
            )
        )

    with pytest.raises(ValueError):
        eb.normalize_benchmark_experiment_board_row(
            _make_row(
                "bad-neg-overhead",
                effort={"control_plane_wall_overhead_ratio": -0.01},
            )
        )


def test_real_cli_experiment_board_upsert_and_read_preserves_active_clock_fields(
    tmp_path: Path,
) -> None:
    project = tmp_path / "proj"
    registry = project / ".loopx" / "registry.json"
    registry.parent.mkdir(parents=True)
    registry.write_text(
        json.dumps({"goals": [{"id": "g1", "objective": "Benchmark active clock.", "repo": str(project)}]}),
        encoding="utf-8",
    )
    row_file = tmp_path / "row.json"
    row_file.write_text(
        json.dumps(
            _make_row(
                "cli-slot-1",
                effort={
                    "duration_ms": 31_000_000,
                    "active_compute_ms": 28_900_000,
                    "excluded_non_active_ms": 2_100_000,
                    "control_plane_wall_overhead_ratio": 0.015,
                    "control_plane_context_overhead_ratio": 0.020,
                    "control_plane_tool_overhead_ratio": 0.011,
                },
            )
        ),
        encoding="utf-8",
    )
    up = run_source_cli(
        [
            "--registry",
            str(registry),
            "--format",
            "json",
            "benchmark",
            "experiment-board-upsert",
            "--goal-id",
            "g1",
            "--row-json",
            str(row_file),
            "--execute",
        ]
    )
    assert up.returncode == 0
    up_payload = json.loads(up.stdout)
    assert up_payload["row"]["effort"]["active_compute_ms"] == 28_900_000
    assert up_payload["row"]["effort"]["control_plane_wall_overhead_ratio"] == pytest.approx(0.015)

    rd = run_source_cli(
        [
            "--registry",
            str(registry),
            "--format",
            "json",
            "benchmark",
            "experiment-board-show",
            "--goal-id",
            "g1",
        ]
    )
    assert rd.returncode == 0
    board_payload = json.loads(rd.stdout)
    assert len(board_payload["runs"]) == 1
    assert board_payload["runs"][0]["effort"]["active_compute_ms"] == 28_900_000
    assert board_payload["runs"][0]["effort"]["excluded_non_active_ms"] == 2_100_000


def test_excluded_exceeds_wall_without_active_ratio_over_1_and_nan_overhead_fail_closed() -> None:
    # 1. excluded_non_active_ms > duration_ms MUST fail closed even when active_compute_ms is omitted.
    with pytest.raises(ValueError, match="excluded_non_active_ms cannot exceed"):
        eb.normalize_benchmark_experiment_board_row(
            _make_row(
                "bad-excluded-only",
                effort={
                    "duration_ms": 1_000,
                    "excluded_non_active_ms": 2_000,
                },
            )
        )

    # 2. Control-plane overhead ratios > 1.0 (e.g. percentage 5.0 instead of 0.05) MUST fail closed.
    for field in eb.CONTROL_PLANE_OVERHEAD_EFFORT_FLOAT_FIELDS:
        with pytest.raises(ValueError, match="must be <= 1.0"):
            eb.normalize_benchmark_experiment_board_row(
                _make_row(
                    f"bad-over-1-{field}",
                    effort={field: 1.01},
                )
            )
        # Boundary 1.0 itself is valid (100% overhead) and fails the <5% gate.
        row_at_1 = eb.normalize_benchmark_experiment_board_row(
            _make_row(f"ok-at-1-{field}", effort={field: 1.0})
        )
        assert row_at_1["effort"][field] == pytest.approx(1.0)

    # 3. Raw NaN overhead in aggregate_selected_effort MUST NOT flip under_5pct to True (Python max([0.01, nan])==0.01).
    rows_with_nan = [
        _make_row("valid-row", effort={"control_plane_wall_overhead_ratio": 0.01}),
        _make_row("nan-row", effort={"control_plane_wall_overhead_ratio": float("nan")}),
    ]
    agg = aggregate_selected_effort(rows_with_nan)
    assert agg["control_plane_wall_overhead_ratio"]["denominator"] == 1
    assert agg["control_plane_wall_overhead_ratio"]["under_5pct"] is None


def test_aggregate_terminal_effort_filters_negative_non_finite_and_bool_active_clock() -> None:
    rows = [
        _make_row("good-1", effort={"active_compute_ms": 28_800_000, "excluded_non_active_ms": 1_200_000}),
        _make_row("neg-row", effort={"active_compute_ms": -500, "excluded_non_active_ms": -10}),
        _make_row("nan-row", effort={"active_compute_ms": float("nan"), "excluded_non_active_ms": float("inf")}),
        _make_row("bool-row", effort={"active_compute_ms": True, "excluded_non_active_ms": False}),
    ]
    sel: Any = aggregate_selected_effort(rows)
    term: Any = aggregate_terminal_effort(rows)
    assert sel["active_compute_ms"]["denominator"] == 1
    assert term["active_compute_ms"]["measured_run_count"] == 1
    assert term["active_compute_ms"]["observed_sum"] == 28_800_000
    assert sel["excluded_non_active_ms"]["denominator"] == 1
    assert term["excluded_non_active_ms"]["measured_run_count"] == 1
    assert term["excluded_non_active_ms"]["observed_sum"] == 1_200_000
