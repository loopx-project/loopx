"""Metric, effort, arm, case-matrix, and contrast aggregation for benchmark studies."""

from __future__ import annotations

import json
import math
import statistics
from collections.abc import Iterable, Mapping, Sequence

from .cost_attribution import (
    COST_ATTRIBUTION_EFFORT_FLOAT_FIELDS,
    aggregate_cost_attribution_effort,
    compute_paired_metric_cost_efficiency,
)
from .experiment_board import (
    ACTIVE_CLOCK_EFFORT_INT_FIELDS,
    CONTROL_PLANE_OVERHEAD_EFFORT_FLOAT_FIELDS,
    CONTROL_PLANE_OVERHEAD_MAX_RATIO,
    _as_map,
    benchmark_run_status_is_terminal,
)
from .experiment_identity import experiment_run_key
from .factorial_contrast import benchmark_metric_comparison_value
from .token_capacity import aggregate_context_policy_effort

Payload = dict[str, object]
PayloadView = Mapping[str, object]


def _sorted_value_counts(values: Iterable[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for value in values:
        counts[value] = counts.get(value, 0) + 1
    return dict(sorted(counts.items()))


def _reported_effort_values(
    rows: Sequence[PayloadView], field: str
) -> list[int | float]:
    return [
        value
        for row in rows
        if isinstance(value := _as_map(row.get("effort")).get(field), (int, float))
        and not isinstance(value, bool)
    ]


def aggregate_selected_effort(rows: Sequence[PayloadView]) -> Payload:
    output: Payload = {}
    for field in (
        "duration_ms",
        "agent_steps",
        "goal_turns",
        "token_count",
        "estimated_cost_usd",
    ):
        values = [float(value) for value in _reported_effort_values(rows, field)]
        output[field] = {
            "denominator": len(values),
            "mean": statistics.fmean(values) if values else None,
            "median": statistics.median(values) if values else None,
        }
    output.update(aggregate_context_policy_effort(rows))
    output.update(aggregate_cost_attribution_effort(rows))
    for field in ACTIVE_CLOCK_EFFORT_INT_FIELDS:
        values = [
            float(value)
            for value in _reported_effort_values(rows, field)
            if math.isfinite(float(value)) and float(value) >= 0.0
        ]
        if values:
            output[field] = {
                "denominator": len(values),
                "mean": statistics.fmean(values),
                "median": statistics.median(values),
            }
    total_rows = len(rows)
    for field in CONTROL_PLANE_OVERHEAD_EFFORT_FLOAT_FIELDS:
        values = [
            float(value)
            for value in _reported_effort_values(rows, field)
            if math.isfinite(float(value)) and float(value) >= 0.0
        ]
        if values:
            max_val = max(values)
            if max_val >= CONTROL_PLANE_OVERHEAD_MAX_RATIO:
                under_5pct: bool | None = False
            elif len(values) < total_rows:
                under_5pct = None
            else:
                under_5pct = True
            output[field] = {
                "denominator": len(values),
                "mean": statistics.fmean(values),
                "median": statistics.median(values),
                "max": max_val,
                "under_5pct": under_5pct,
            }
    return output


def aggregate_terminal_effort(rows: Sequence[PayloadView]) -> Payload:
    output: Payload = {}
    for field in ("duration_ms", "token_count", "estimated_cost_usd"):
        values = _reported_effort_values(rows, field)
        try:
            total = sum(values)
            # JSON numbers must remain finite when the dashboard reads them.
            observed_sum = total if values and math.isfinite(total) else None
        except OverflowError:
            observed_sum = None
        output[field] = {
            "measured_run_count": len(values),
            "observed_sum": observed_sum,
        }
    for field in ACTIVE_CLOCK_EFFORT_INT_FIELDS:
        values = [
            value
            for value in _reported_effort_values(rows, field)
            if math.isfinite(float(value)) and float(value) >= 0.0
        ]
        if not values:
            continue
        try:
            total = sum(values)
            observed_sum = total if math.isfinite(total) else None
        except OverflowError:
            observed_sum = None
        output[field] = {
            "measured_run_count": len(values),
            "observed_sum": observed_sum,
        }
    for field in COST_ATTRIBUTION_EFFORT_FLOAT_FIELDS:
        values = _reported_effort_values(rows, field)
        if not values:
            continue
        try:
            total = sum(values)
            observed_sum = total if math.isfinite(total) else None
        except OverflowError:
            observed_sum = None
        output[field] = {
            "measured_run_count": len(values),
            "observed_sum": observed_sum,
        }
    return output


def build_study_paired_cost_efficiency(
    *,
    baseline_billed_cost: int | float,
    treatment_billed_cost: int | float,
    baseline_metric: int | float,
    treatment_metric: int | float,
    higher_is_better: bool = True,
) -> Payload:
    return compute_paired_metric_cost_efficiency(
        baseline_billed_cost=baseline_billed_cost,
        treatment_billed_cost=treatment_billed_cost,
        baseline_metric=baseline_metric,
        treatment_metric=treatment_metric,
        higher_is_better=higher_is_better,
    )


def _metric_aggregate(
    rows: Sequence[PayloadView], metric_name: str
) -> Payload:
    metrics = [
        _as_map(row_metrics[metric_name])
        for row in rows
        if metric_name in (row_metrics := _as_map(row.get("metrics")))
    ]
    values = [
        float(metric_value)
        for metric in metrics
        if isinstance(metric_value := metric.get("value"), (int, float))
        and not isinstance(metric_value, bool)
    ]
    totals = [metric.get("total") for metric in metrics]
    result: Payload = {
        "case_denominator": len(metrics),
        "value_sum": sum(values),
        "value_mean": statistics.fmean(values) if values else None,
        "value_median": statistics.median(values) if values else None,
        "value_min": min(values) if values else None,
        "value_max": max(values) if values else None,
    }
    typed_totals = [
        float(total)
        for total in totals
        if isinstance(total, (int, float)) and not isinstance(total, bool) and total > 0
    ]
    if metrics and len(typed_totals) == len(totals):
        rates = [value / total for value, total in zip(values, typed_totals)]
        total_sum = sum(typed_totals)
        result.update(
            {
                "case_macro_rate": statistics.fmean(rates),
                "suite_micro_rate": sum(values) / total_sum,
                "suite_micro_numerator": sum(values),
                "suite_micro_denominator": total_sum,
            }
        )
    return result


def select_score_countable_cells(
    board_run_rows: Sequence[PayloadView],
) -> tuple[dict[tuple[str, str], Payload], int]:
    cells: dict[tuple[str, str], list[Payload]] = {}
    for row in board_run_rows:
        cells.setdefault((str(row["case_id"]), str(row["arm_id"])), []).append(
            _as_map(row)
        )
    selected: dict[tuple[str, str], Payload] = {}
    ambiguous_cells = 0
    for key, candidates in cells.items():
        countable = [
            row
            for row in candidates
            if _as_map(row.get("countability")).get("score_countable")
        ]
        if len(countable) == 1:
            selected[key] = countable[0]
        elif len(countable) > 1:
            ambiguous_cells += 1
    return selected, ambiguous_cells


def build_study_arm_details(
    *,
    arms_by_id: Mapping[str, PayloadView],
    metric_by_name: Mapping[str, PayloadView],
    declared_cases: set[str],
    board_run_rows: Sequence[PayloadView],
    selected: Mapping[tuple[str, str], PayloadView],
    insights: Mapping[tuple[str, str, str, str], PayloadView],
) -> list[Payload]:
    arm_details: list[Payload] = []
    for arm_id, arm in arms_by_id.items():
        arm_rows = [
            row
            for (_case_id, candidate_arm), row in selected.items()
            if candidate_arm == arm_id
        ]
        all_arm_rows = [row for row in board_run_rows if row["arm_id"] == arm_id]
        terminal_rows = [
            row
            for row in all_arm_rows
            if benchmark_run_status_is_terminal(row["status"])
        ]
        binary: Payload = {}
        for metric_name, metric in metric_by_name.items():
            if not metric["binary"]:
                continue
            values = [
                float(val)
                for row in arm_rows
                if metric_name in (rm := _as_map(row.get("metrics")))
                and isinstance(
                    val := _as_map(rm[metric_name]).get("value"), (int, float)
                )
                and not isinstance(val, bool)
            ]
            successes = sum(value == 1 for value in values)
            binary[metric_name] = {
                "success_count": successes,
                "case_denominator": len(values),
                "success_rate": successes / len(values) if values else None,
            }
        arm_details.append(
            {
                **arm,
                "protocol_counts": _sorted_value_counts(
                    str(row["protocol_id"]) for row in all_arm_rows
                ),
                "runner_revision_counts": _sorted_value_counts(
                    str(rev)
                    for row in all_arm_rows
                    if (rev := row.get("runner_revision"))
                ),
                "orchestrator_runtime_counts": _sorted_value_counts(
                    json.dumps(rt, sort_keys=True)
                    for row in all_arm_rows
                    if (rt := row.get("orchestrator_runtime"))
                ),
                "intended_case_count": len(declared_cases),
                "run_count": len(all_arm_rows),
                "terminal_run_count": len(terminal_rows),
                "selected_score_countable_case_count": len(arm_rows),
                "coverage_rate": len(arm_rows) / len(declared_cases),
                "metrics": {
                    metric_name: _metric_aggregate(arm_rows, metric_name)
                    for metric_name in metric_by_name
                },
                "binary_outcomes": binary,
                "effort": aggregate_selected_effort(arm_rows),
                "terminal_effort": aggregate_terminal_effort(terminal_rows),
                "failure_class_counts": _sorted_value_counts(
                    str(fc)
                    for row in arm_rows
                    if (
                        fc := _as_map(insights.get(experiment_run_key(row))).get(
                            "failure_class"
                        )
                    )
                ),
            }
        )
    return arm_details


def build_study_case_matrix(
    *,
    declared_case_ids: Sequence[str],
    arms_by_id: Mapping[str, PayloadView],
    selected: Mapping[tuple[str, str], PayloadView],
    insights: Mapping[tuple[str, str, str, str], PayloadView],
    countable_comparisons: Sequence[PayloadView],
    primary_metric: str,
) -> tuple[list[Payload], int]:
    case_matrix: list[Payload] = []
    complete_design_case_count = 0
    for case_id in declared_case_ids:
        arm_cells: list[Payload] = []
        for arm_id in arms_by_id:
            selected_row = selected.get((case_id, arm_id))
            arm_cells.append(
                {
                    "arm_id": arm_id,
                    "selected_run_id": selected_row["run_id"] if selected_row else None,
                    "score_countable": selected_row is not None,
                    "metrics": selected_row["metrics"] if selected_row else {},
                    "effort": selected_row["effort"] if selected_row else {},
                    "insight": (
                        insights.get(experiment_run_key(selected_row))
                        if selected_row
                        else None
                    ),
                }
            )
        complete = all(cell["score_countable"] for cell in arm_cells)
        complete_design_case_count += int(complete)
        case_matrix.append(
            {
                "case_id": case_id,
                "complete_declared_design": complete,
                "arms": arm_cells,
            }
        )

    comparisons_by_case: dict[str, list[PayloadView]] = {}
    for comparison in countable_comparisons:
        comparisons_by_case.setdefault(str(comparison["case_id"]), []).append(
            comparison
        )
    for case in case_matrix:
        eligible = comparisons_by_case.get(str(case["case_id"]), [])
        ranked = [
            comparison
            for comparison in eligible
            if benchmark_metric_comparison_value(
                _as_map(_as_map(comparison.get("metric_deltas")).get(primary_metric))
            )
            is not None
        ]
        # A raw count and a rate have no meaningful shared magnitude ordering.
        scales = {
            "delta_rate"
            in _as_map(_as_map(item.get("metric_deltas")).get(primary_metric))
            for item in ranked
        }
        if len(scales) > 1:
            ranked = []
        largest = max(
            ranked,
            key=lambda item: abs(
                benchmark_metric_comparison_value(
                    _as_map(_as_map(item.get("metric_deltas")).get(primary_metric))
                )
                or 0
            ),
            default=None,
        )
        case["eligible_comparisons"] = eligible
        case["largest_eligible_primary_contrast"] = largest
    return case_matrix, complete_design_case_count


def build_study_contrast_summary(
    *,
    arms_by_id: Mapping[str, PayloadView],
    metric_by_name: Mapping[str, PayloadView],
    countable_comparisons: Sequence[PayloadView],
    primary_metric: str,
) -> Payload:
    contrast_summary: Payload = {}
    for candidate_arm in arms_by_id:
        items = [
            comparison
            for comparison in countable_comparisons
            if comparison["candidate_arm_id"] == candidate_arm
        ]
        if not items:
            continue
        directions = {"improved": 0, "flat": 0, "regressed": 0}
        binary_transitions = {
            metric_name: {"0_to_1": 0, "1_to_0": 0, "same": 0}
            for metric_name, metric in metric_by_name.items()
            if metric["binary"]
        }
        for item in items:
            deltas = _as_map(item.get("metric_deltas"))
            direction = _as_map(deltas.get(primary_metric)).get("direction")
            if isinstance(direction, str) and direction in directions:
                directions[direction] += 1
            for metric_name, transitions in binary_transitions.items():
                binary_delta = deltas.get(metric_name)
                if not isinstance(binary_delta, Mapping) or binary_delta.get(
                    "comparison_unavailable_reason"
                ):
                    continue
                before, after = (
                    binary_delta.get("baseline_value"),
                    binary_delta.get("candidate_value"),
                )
                if before == 0 and after == 1:
                    transitions["0_to_1"] += 1
                elif before == 1 and after == 0:
                    transitions["1_to_0"] += 1
                elif before == after:
                    transitions["same"] += 1
        contrast_summary[candidate_arm] = {
            "matched_pair_denominator": len(items),
            "primary_metric_directions": directions,
            "binary_metric_transitions": binary_transitions,
        }
    return contrast_summary
