"""Public-safe trajectory summaries derived from compact adapter facts.

This module deliberately does not parse task text, event payloads, tool arguments,
or verifier output.  The first active adapter is the DeepSWE native Codex Goal
runner, whose compact receipt already contains the lifecycle counters needed here.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum

from .experiment_identity import PayloadView, _as_list, _as_map
from .factorial_contrast import benchmark_metric_comparison_value

PUBLIC_TRAJECTORY_SUMMARY_SCHEMA_VERSION = "public_trajectory_summary_v0"
NATIVE_GOAL_LIFECYCLE_SCHEMA_VERSION = "native_codex_goal_turn_receipt_v0"

_PUBLIC_LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}")
_NOTIFICATION_METHOD = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}"
    r"(?:(?:/|:)[A-Za-z0-9][A-Za-z0-9_.-]{0,63}){0,3}"
)
_ADAPTER_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,79}")
_TERMINAL_NOTIFICATION_METHODS = {
    "turn/completed",
    "event_msg:task_complete",
    "event_msg:task_completed",
    "event_msg:turn_completed",
}


class PublicTrajectorySummaryError(ValueError):
    """A compact adapter receipt cannot form a trustworthy public summary."""


class PublicTrajectoryLifecycleState(str, Enum):
    """States expressible by the native Goal lifecycle counters."""

    ATTACHED = "attached"
    IN_PROGRESS = "in_progress"
    TURN_TERMINAL = "turn_terminal"
    GOAL_TERMINAL = "goal_terminal"


def _non_negative_int(value: object, *, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise PublicTrajectorySummaryError(f"{field}_invalid")
    return int(value)


def _public_label(value: object, *, field: str, optional: bool = False) -> str | None:
    if value is None and optional:
        return None
    if not isinstance(value, str) or not _PUBLIC_LABEL.fullmatch(value):
        raise PublicTrajectorySummaryError(f"{field}_invalid")
    return value


@dataclass(frozen=True)
class NativeGoalLifecycleFacts:
    """Allowlisted lifecycle facts from one native Goal compact receipt."""

    goal_status: str
    post_goal_status: str | None
    turn_status: str
    terminal_event_observed: bool
    item_event_count: int
    error_event_count: int
    turn_started_count: int
    turn_completed_count: int
    continuation_turn_completed_count: int
    goal_status_poll_count: int
    notification_counts: tuple[tuple[str, int], ...]

    @classmethod
    def from_receipt(
        cls,
        receipt: Mapping[str, object] | None,
    ) -> NativeGoalLifecycleFacts:
        if not isinstance(receipt, Mapping):
            raise PublicTrajectorySummaryError("native_goal_lifecycle_receipt_missing")
        if receipt.get("schema_version") != NATIVE_GOAL_LIFECYCLE_SCHEMA_VERSION:
            raise PublicTrajectorySummaryError("native_goal_lifecycle_schema_invalid")

        terminal_event_observed = receipt.get("terminal_event_observed")
        if not isinstance(terminal_event_observed, bool):
            raise PublicTrajectorySummaryError("terminal_event_observed_invalid")

        raw_notification_counts = receipt.get("notification_counts")
        if not isinstance(raw_notification_counts, Mapping):
            raise PublicTrajectorySummaryError("notification_counts_missing")
        notification_counts: list[tuple[str, int]] = []
        for raw_method, raw_count in raw_notification_counts.items():
            method = _public_label(raw_method, field="notification_method")
            assert method is not None
            if not _NOTIFICATION_METHOD.fullmatch(method):
                raise PublicTrajectorySummaryError("notification_method_invalid")
            notification_counts.append(
                (
                    method,
                    _non_negative_int(raw_count, field="notification_count"),
                )
            )
        notification_counts.sort()

        facts = cls(
            goal_status=str(
                _public_label(receipt.get("goal_status"), field="goal_status")
            ),
            post_goal_status=_public_label(
                receipt.get("post_goal_status"),
                field="post_goal_status",
                optional=True,
            ),
            turn_status=str(
                _public_label(receipt.get("turn_status"), field="turn_status")
            ),
            terminal_event_observed=terminal_event_observed,
            item_event_count=_non_negative_int(
                receipt.get("item_event_count"), field="item_event_count"
            ),
            error_event_count=_non_negative_int(
                receipt.get("error_event_count"), field="error_event_count"
            ),
            turn_started_count=_non_negative_int(
                receipt.get("turn_started_count"), field="turn_started_count"
            ),
            turn_completed_count=_non_negative_int(
                receipt.get("turn_completed_count"), field="turn_completed_count"
            ),
            continuation_turn_completed_count=_non_negative_int(
                receipt.get("goal_continuation_turn_completed_count"),
                field="goal_continuation_turn_completed_count",
            ),
            goal_status_poll_count=_non_negative_int(
                receipt.get("goal_status_poll_count"),
                field="goal_status_poll_count",
            ),
            notification_counts=tuple(notification_counts),
        )
        facts._validate_consistency()
        return facts

    def _validate_consistency(self) -> None:
        counts = dict(self.notification_counts)
        item_events = sum(
            count
            for method, count in self.notification_counts
            if method.startswith(("item/", "response_item:"))
        )
        terminal_events = sum(
            counts.get(method, 0) for method in _TERMINAL_NOTIFICATION_METHODS
        )
        if item_events != self.item_event_count:
            raise PublicTrajectorySummaryError("item_event_count_inconsistent")
        if counts.get("error", 0) != self.error_event_count:
            raise PublicTrajectorySummaryError("error_event_count_inconsistent")
        if counts.get("turn/started", 0) != self.turn_started_count:
            raise PublicTrajectorySummaryError("turn_started_count_inconsistent")
        if terminal_events != self.turn_completed_count:
            raise PublicTrajectorySummaryError("turn_completed_count_inconsistent")
        if self.turn_completed_count > self.turn_started_count:
            raise PublicTrajectorySummaryError("turn_lifecycle_order_invalid")
        if self.continuation_turn_completed_count != max(
            0, self.turn_completed_count - 1
        ):
            raise PublicTrajectorySummaryError("continuation_count_inconsistent")
        if self.terminal_event_observed != (self.turn_completed_count > 0):
            raise PublicTrajectorySummaryError("terminal_event_state_inconsistent")

    @property
    def lifecycle_state(self) -> PublicTrajectoryLifecycleState:
        if self.turn_started_count == 0:
            return PublicTrajectoryLifecycleState.ATTACHED
        if self.turn_completed_count < self.turn_started_count:
            return PublicTrajectoryLifecycleState.IN_PROGRESS
        if self.post_goal_status and self.post_goal_status != "active":
            return PublicTrajectoryLifecycleState.GOAL_TERMINAL
        return PublicTrajectoryLifecycleState.TURN_TERMINAL


def build_native_goal_public_trajectory_summary(
    receipt: Mapping[str, object] | None,
    *,
    adapter_id: str,
) -> dict[str, object]:
    """Reduce one native Goal receipt to content-free trajectory lifecycle facts."""

    if not isinstance(adapter_id, str) or not _ADAPTER_ID.fullmatch(adapter_id):
        raise PublicTrajectorySummaryError("adapter_id_invalid")
    normalized_adapter_id = adapter_id
    facts = NativeGoalLifecycleFacts.from_receipt(receipt)
    notification_counts = dict(facts.notification_counts)
    item_type_event_counts: dict[str, int] = {}
    for method, count in facts.notification_counts:
        if not method.startswith("item/"):
            continue
        method_parts = method.split("/")
        if len(method_parts) < 3:
            # ``item/started`` and ``item/completed`` carry their item type in
            # the omitted payload, so the compact receipt cannot classify them.
            continue
        _, item_type, *_ = method_parts
        item_type_event_counts[item_type] = (
            item_type_event_counts.get(item_type, 0) + count
        )

    state = facts.lifecycle_state
    return {
        "schema_version": PUBLIC_TRAJECTORY_SUMMARY_SCHEMA_VERSION,
        "summary_kind": "native_goal_lifecycle",
        "adapter_id": normalized_adapter_id,
        "source_schema_version": NATIVE_GOAL_LIFECYCLE_SCHEMA_VERSION,
        "lifecycle_state": state.value,
        "complete": state is PublicTrajectoryLifecycleState.GOAL_TERMINAL,
        "goal_status": facts.goal_status,
        "post_goal_status": facts.post_goal_status,
        "turn_status": facts.turn_status,
        "counts": {
            "notification_event_count": sum(notification_counts.values()),
            "notification_kind_count": len(notification_counts),
            "item_event_count": facts.item_event_count,
            "error_event_count": facts.error_event_count,
            "turn_started_count": facts.turn_started_count,
            "turn_completed_count": facts.turn_completed_count,
            "continuation_turn_completed_count": (
                facts.continuation_turn_completed_count
            ),
            "goal_status_poll_count": facts.goal_status_poll_count,
        },
        "notification_counts": notification_counts,
        "item_type_event_counts": dict(sorted(item_type_event_counts.items())),
        "coverage": {
            "adapter_lifecycle_facts_only": True,
            "raw_event_payloads_inspected": False,
            "message_content_available": False,
            "tool_call_semantics_available": False,
        },
        "public_boundary": {
            "raw_task_text_recorded": False,
            "raw_assistant_message_recorded": False,
            "raw_tool_arguments_recorded": False,
            "raw_tool_output_recorded": False,
            "raw_verifier_output_recorded": False,
            "credentials_recorded": False,
            "local_paths_recorded": False,
        },
    }


def _format_metric(metric: object) -> str:
    if not isinstance(metric, Mapping) or not metric:
        return "n/a"
    value = metric.get("value")
    total = metric.get("total")
    return f"{value}/{total}" if total is not None else str(value)


def _format_orchestrator_runtime(value: object) -> str:
    if not isinstance(value, Mapping):
        return "n/a"
    provider_id = str(value.get("provider_id") or "unknown")
    version = str(value.get("version") or "")
    revision = str(value.get("revision") or "unknown")
    identity = f"{provider_id}@{version}" if version else provider_id
    return f"{identity}:{revision[:12]}"


def _join_codes(value: object) -> str:
    return ", ".join(str(item) for item in _as_list(value)) or "none"


_ACTIVE_CLOCK_OVERHEAD_KEYS = (
    "active_compute_ms",
    "excluded_non_active_ms",
    "control_plane_wall_overhead_ratio",
    "control_plane_context_overhead_ratio",
    "control_plane_tool_overhead_ratio",
)
_EIGHT_HOURS_MS = 28_800_000
_CONTROL_PLANE_OVERHEAD_MAX_RATIO = 0.05


def _as_non_neg_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    parsed = float(value)
    return parsed if math.isfinite(parsed) and parsed >= 0.0 else None


def _active_clock_and_overhead_rows(runs: Sequence[object]) -> list[list[str]]:
    rows: list[list[str]] = []
    for raw_row in runs:
        if not isinstance(raw_row, Mapping):
            continue
        row = _as_map(raw_row)
        effort = _as_map(row.get("effort"))
        if not any(effort.get(key) is not None for key in _ACTIVE_CLOCK_OVERHEAD_KEYS):
            continue
        active_ms = _as_non_neg_number(effort.get("active_compute_ms"))
        excluded_ms = _as_non_neg_number(effort.get("excluded_non_active_ms"))
        wall_r = _as_non_neg_number(effort.get("control_plane_wall_overhead_ratio"))
        ctx_r = _as_non_neg_number(effort.get("control_plane_context_overhead_ratio"))
        tool_r = _as_non_neg_number(effort.get("control_plane_tool_overhead_ratio"))
        ratios = [r for r in (wall_r, ctx_r, tool_r) if r is not None]
        if not ratios:
            cp_gate = "n/a"
        elif max(ratios) >= _CONTROL_PLANE_OVERHEAD_MAX_RATIO:
            cp_gate = "fail"
        elif len(ratios) < 3:
            cp_gate = "incomplete"
        else:
            cp_gate = "pass"
        rows.append(
            [
                str(row.get("case_id")),
                str(row.get("arm_role")),
                str(row.get("arm_id")),
                "n/a" if active_ms is None else f"{active_ms / 3_600_000:.2f}h",
                "n/a" if excluded_ms is None else f"{excluded_ms / 3_600_000:.2f}h",
                "n/a" if active_ms is None else ("pass" if active_ms >= _EIGHT_HOURS_MS else "fail"),
                "n/a" if wall_r is None else f"{wall_r * 100:.2f}%",
                "n/a" if ctx_r is None else f"{ctx_r * 100:.2f}%",
                "n/a" if tool_r is None else f"{tool_r * 100:.2f}%",
                cp_gate,
            ]
        )
    return rows


def _render_table_section(
    title: str,
    headers: Sequence[str],
    dividers: Sequence[str],
    rows: Sequence[Sequence[str]],
) -> list[str]:
    lines = [
        "",
        f"## {title}",
        "",
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join(dividers) + " |",
    ]
    body_rows = rows or [["n/a"] * len(headers)]
    for cells in body_rows:
        lines.append("| " + " | ".join(cells) + " |")
    return lines


def render_benchmark_experiment_board_markdown(payload: PayloadView) -> str:
    summary = _as_map(payload.get("summary"))
    claim_scope_counts = _as_map(summary.get("comparison_claim_scope_counts"))
    matched_study_counts = _as_map(claim_scope_counts.get("matched_study"))
    diagnostic_counts = _as_map(claim_scope_counts.get("diagnostic_only"))
    lines = [
        "# Benchmark Experiment Board",
        "",
        f"- Runs: `{summary.get('run_count', 0)}`",
        f"- Cases: `{summary.get('case_count', 0)}`",
        f"- Score-countable runs: `{summary.get('score_countable_run_count', 0)}`",
        f"- Countable matched comparisons: `{summary.get('matched_pair_countable_count', 0)}`",
        f"- Countable factorial contrasts: `{summary.get('factorial_contrast_countable_count', 0)}`",
        f"- Countable matched-study comparisons: `{matched_study_counts.get('matched_pair_countable', 0)}`",
        f"- Countable diagnostic-only comparisons: `{diagnostic_counts.get('matched_pair_countable', 0)}`",
    ]

    run_rows: list[list[str]] = []
    for raw_row in _as_list(payload.get("runs")):
        if not isinstance(raw_row, Mapping):
            continue
        row = _as_map(raw_row)
        metrics = _as_map(row.get("metrics"))
        primary_key = row.get("primary_metric")
        primary = metrics.get(primary_key) if isinstance(primary_key, str) else None
        countability = _as_map(row.get("countability"))
        effort = _as_map(row.get("effort"))
        insight = _as_map(row.get("insight"))
        run_rows.append(
            [
                str(row.get("benchmark_id")),
                str(row.get("study_id")),
                str(row.get("case_id")),
                str(row.get("arm_role")),
                str(row.get("arm_id")),
                _format_orchestrator_runtime(row.get("orchestrator_runtime")),
                str(row.get("status")),
                _format_metric(primary),
                _format_metric(metrics.get("reward")),
                str(countability.get("integrity_qualified")),
                str(countability.get("score_countable")),
                str(row.get("treatment_fidelity")),
                str(effort.get("agent_steps", "n/a")),
                str(effort.get("estimated_cost_usd", "n/a")),
                str(insight.get("status", "pending")),
            ]
        )
    lines.extend(
        _render_table_section(
            "Runs",
            [
                "Benchmark", "Study", "Case", "Role", "Arm", "Orchestrator", "Status",
                "Primary", "Reward", "Integrity", "Countable", "Fidelity", "Steps",
                "Cost USD", "Insight",
            ],
            [
                "---", "---", "---", "---", "---", "---", "---",
                "---:", "---:", "---", "---", "---", "---:", "---:", "---",
            ],
            run_rows,
        )
    )

    active_clock_rows = _active_clock_and_overhead_rows(_as_list(payload.get("runs")))
    if active_clock_rows:
        lines.extend(
            _render_table_section(
                "Active-Clock & Control-Plane Overhead",
                [
                    "Case", "Role", "Arm", "Active (h)", "Excluded (h)",
                    "8h Gate", "CP Wall", "CP Context", "CP Tool", "CP <5%",
                ],
                ["---", "---", "---", "---:", "---:", "---", "---:", "---:", "---:", "---"],
                active_clock_rows,
            )
        )

    comparison_rows: list[list[str]] = []
    for raw_item in _as_list(payload.get("comparisons")):
        if not isinstance(raw_item, Mapping):
            continue
        item = _as_map(raw_item)
        deltas = _as_map(item.get("metric_deltas"))
        primary_key = item.get("primary_metric")
        primary_delta = deltas.get(primary_key) if isinstance(primary_key, str) else None
        delta_value: str | float = "n/a"
        if isinstance(primary_delta, Mapping):
            value = benchmark_metric_comparison_value(primary_delta)
            if value is not None:
                delta_value = f"{value * 100:g} pp" if "delta_rate" in primary_delta else value
        comparison_rows.append(
            [
                str(item.get("case_id")),
                str(item.get("candidate_arm_role")),
                str(item.get("candidate_arm_id")),
                str(delta_value),
                str(item.get("matched_pair_countable")),
                _join_codes(item.get("reason_codes")),
                _join_codes(item.get("warning_codes")),
            ]
        )
    lines.extend(
        _render_table_section(
            "Comparisons",
            [
                "Case", "Candidate role", "Candidate arm", "Primary delta",
                "Countable", "Reasons", "Warnings",
            ],
            ["---", "---", "---", "---:", "---", "---", "---"],
            comparison_rows,
        )
    )

    contrast_rows: list[list[str]] = []
    for raw_item in _as_list(payload.get("factorial_contrasts")):
        if not isinstance(raw_item, Mapping):
            continue
        item = _as_map(raw_item)
        metrics = _as_map(_as_map(item.get("interaction_contrast")).get("metric_contrasts"))
        primary_key = item.get("primary_metric")
        primary = metrics.get(primary_key) if isinstance(primary_key, str) else None
        interaction_value: object = "n/a"
        if isinstance(primary, Mapping):
            rate = primary.get("difference_in_differences_rate")
            if isinstance(rate, (int, float)) and not isinstance(rate, bool) and math.isfinite(float(rate)):
                interaction_value = f"{float(rate) * 100:g} pp"
            else:
                raw_did = primary.get("difference_in_differences")
                if isinstance(raw_did, (int, float)) and not isinstance(raw_did, bool):
                    interaction_value = raw_did if math.isfinite(float(raw_did)) else "n/a"
                elif raw_did is None:
                    interaction_value = "n/a"
                else:
                    interaction_value = raw_did
        contrast_rows.append(
            [
                str(item.get("case_id")),
                str(interaction_value),
                str(item.get("factorial_contrast_countable")),
                _join_codes(item.get("reason_codes")),
            ]
        )
    lines.extend(
        _render_table_section(
            "Factorial Contrasts",
            ["Case", "Primary interaction", "Countable", "Reasons"],
            ["---", "---:", "---", "---"],
            contrast_rows,
        )
    )

    guidance = _as_map(payload.get("agent_guidance"))
    lines.extend(["", "## Agent Lifecycle", ""])
    for step in _as_list(guidance.get("required_sequence")):
        lines.append(f"- `{step}`")
    lines.extend(
        [
            f"- next: `{guidance.get('next_action')}`",
            f"- selection boundary: {guidance.get('selection_boundary')}",
            f"- claim boundary: {guidance.get('claim_boundary')}",
        ]
    )
    return "\n".join(lines).rstrip() + "\n"


__all__ = [
    "NATIVE_GOAL_LIFECYCLE_SCHEMA_VERSION",
    "PUBLIC_TRAJECTORY_SUMMARY_SCHEMA_VERSION",
    "NativeGoalLifecycleFacts",
    "PublicTrajectoryLifecycleState",
    "PublicTrajectorySummaryError",
    "build_native_goal_public_trajectory_summary",
    "render_benchmark_experiment_board_markdown",
]
