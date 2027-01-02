from __future__ import annotations

from typing import Any

from loopx.capabilities.benchmark_toolkit.public_trajectory import (
    render_benchmark_experiment_board_markdown,
)
from loopx.public_safe_text import TEXT_OWNER_CATEGORIES, classify_private_text


def _base_board(runs: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "summary": {
            "run_count": len(runs),
            "case_count": len({r["case_id"] for r in runs}),
            "score_countable_run_count": len(runs),
            "matched_pair_countable_count": 0,
            "factorial_contrast_countable_count": 0,
            "comparison_claim_scope_counts": {
                "matched_study": {"matched_pair_countable": 0},
                "diagnostic_only": {"matched_pair_countable": 0},
            },
        },
        "runs": runs,
        "comparisons": [],
        "factorial_contrasts": [],
        "agent_guidance": {
            "required_sequence": ["inspect", "validate"],
            "next_action": "record next matched pair",
            "selection_boundary": "public_safe",
            "claim_boundary": "matched_study_only",
        },
    }


def _make_run(
    *,
    case_id: str = "vliw_deep_1098",
    arm_role: str = "treatment",
    arm_id: str = "autofold_on",
    effort: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "benchmark_id": "edgebench",
        "study_id": "abba_autofold_8h",
        "case_id": case_id,
        "arm_role": arm_role,
        "arm_id": arm_id,
        "orchestrator_runtime": {"provider_id": "loopx", "version": "0.1", "revision": "abcdef1234567890"},
        "status": "completed",
        "primary_metric": "score",
        "metrics": {"score": {"value": 1085.0}, "reward": {"value": 1.0}},
        "countability": {"integrity_qualified": True, "score_countable": True},
        "treatment_fidelity": "qualified",
        "effort": effort if effort is not None else {"agent_steps": 42, "estimated_cost_usd": "unknown"},
        "insight": {"status": "recorded"},
    }


def test_legacy_board_omits_active_clock_section_entirely() -> None:
    board = _base_board([_make_run(arm_role="baseline", arm_id="autofold_off")])
    rendered = render_benchmark_experiment_board_markdown(board)
    assert "## Runs" in rendered
    assert "## Active-Clock & Control-Plane Overhead" not in rendered
    assert "## Comparisons" in rendered
    assert classify_private_text(rendered, categories=TEXT_OWNER_CATEGORIES) is None


def test_active_clock_and_3d_overhead_section_renders_pass_and_fail_gates() -> None:
    board = _base_board(
        [
            _make_run(
                case_id="vliw_deep_1098",
                arm_role="baseline",
                arm_id="autofold_off",
                effort={
                    "agent_steps": 40,
                    "estimated_cost_usd": "unknown",
                    "active_compute_ms": 28_800_000,
                    "excluded_non_active_ms": 3_600_000,
                    "control_plane_wall_overhead_ratio": 0.018,
                    "control_plane_context_overhead_ratio": 0.021,
                    "control_plane_tool_overhead_ratio": 0.012,
                },
            ),
            _make_run(
                case_id="vliw_deep_1098",
                arm_role="treatment",
                arm_id="autofold_on",
                effort={
                    "agent_steps": 38,
                    "estimated_cost_usd": "unknown",
                    "active_compute_ms": 27_000_000,
                    "excluded_non_active_ms": 1_800_000,
                    "control_plane_wall_overhead_ratio": 0.05,
                    "control_plane_context_overhead_ratio": 0.02,
                    "control_plane_tool_overhead_ratio": 0.01,
                },
            ),
        ]
    )
    rendered = render_benchmark_experiment_board_markdown(board)
    assert "## Active-Clock & Control-Plane Overhead" in rendered
    assert "| vliw_deep_1098 | baseline | autofold_off | 8.00h | 1.00h | pass | 1.80% | 2.10% | 1.20% | pass |" in rendered
    assert "| vliw_deep_1098 | treatment | autofold_on | 7.50h | 0.50h | fail | 5.00% | 2.00% | 1.00% | fail |" in rendered
    assert rendered.index("## Runs") < rendered.index("## Active-Clock & Control-Plane Overhead") < rendered.index("## Comparisons")
    assert classify_private_text(rendered, categories=TEXT_OWNER_CATEGORIES) is None


def test_partial_dimensions_and_invalid_values_preserve_na_and_filter_legacy_rows() -> None:
    board = _base_board(
        [
            _make_run(case_id="legacy_case", arm_role="baseline", arm_id="legacy"),
            _make_run(
                case_id="partial_case",
                arm_role="treatment",
                arm_id="partial",
                effort={
                    "active_compute_ms": 30_600_000,
                    "control_plane_wall_overhead_ratio": 0.025,
                },
            ),
            _make_run(
                case_id="partial_fail_case",
                arm_role="treatment",
                arm_id="partial_fail",
                effort={
                    "active_compute_ms": 30_600_000,
                    "control_plane_context_overhead_ratio": 0.0767,
                },
            ),
            _make_run(
                case_id="invalid_case",
                arm_role="treatment",
                arm_id="invalid",
                effort={
                    "active_compute_ms": True,
                    "excluded_non_active_ms": -5,
                    "control_plane_tool_overhead_ratio": float("nan"),
                },
            ),
        ]
    )
    rendered = render_benchmark_experiment_board_markdown(board)
    section = rendered.split("## Active-Clock & Control-Plane Overhead", 1)[1].split("## Comparisons", 1)[0]
    assert "legacy_case" not in section
    # Partial <5% dimensions must never fail open as pass; partial >=5% must still fail closed.
    assert "| partial_case | treatment | partial | 8.50h | n/a | pass | 2.50% | n/a | n/a | incomplete |" in section
    assert "| partial_fail_case | treatment | partial_fail | 8.50h | n/a | pass | n/a | 7.67% | n/a | fail |" in section
    assert "| invalid_case | treatment | invalid | n/a | n/a | n/a | n/a | n/a | n/a | n/a |" in section


def test_factorial_contrast_non_finite_rate_and_diff_render_na() -> None:
    board = _base_board([_make_run(case_id="contrast_case")])
    board["factorial_contrasts"] = [
        {
            "case_id": "nan_rate_case",
            "primary_metric": "score",
            "factorial_contrast_countable": False,
            "reason_codes": ["non_finite_rate"],
            "interaction_contrast": {
                "metric_contrasts": {
                    "score": {
                        "difference_in_differences_rate": float("nan"),
                        "difference_in_differences": float("inf"),
                    }
                }
            },
        },
        {
            "case_id": "finite_rate_case",
            "primary_metric": "score",
            "factorial_contrast_countable": True,
            "reason_codes": [],
            "interaction_contrast": {
                "metric_contrasts": {
                    "score": {
                        "difference_in_differences_rate": 0.045,
                    }
                }
            },
        },
    ]
    rendered = render_benchmark_experiment_board_markdown(board)
    assert "| nan_rate_case | n/a | False | non_finite_rate |" in rendered
    assert "nan pp" not in rendered and "inf pp" not in rendered
    assert "| finite_rate_case | 4.5 pp | True | none |" in rendered
