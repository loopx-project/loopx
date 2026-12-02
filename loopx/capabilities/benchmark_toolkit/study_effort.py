"""Effort aggregation for selected and closed runs in a benchmark study."""

from __future__ import annotations

import math
import statistics
from collections.abc import Mapping, Sequence

from .experiment_board import _as_map
from .token_capacity import aggregate_context_policy_effort

Payload = dict[str, object]
PayloadView = Mapping[str, object]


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
    return output
