"""Paired A/B evaluator for long-horizon continuation, proactive closeout, and multi-agent slot fairness.

Implements a deterministic, domain-neutral comparative benchmark evaluator for
#11955 paired studies across three orthogonal axes:
1. Continuation quality (acceptance rate, unnecessary post-acceptance turns,
   and wasted pure-active compute strictly excluding wait/pause/retry backoff).
2. Proactive closeout accuracy (premature closeout rate, precision/recall, and
   closeout latency in turns).
3. Multi-agent slot fairness (Jain's fairness index across runnable peers,
   peer starvation counts, and priority inversions).

Enforces fail-closed comparability across paired arms (identical case IDs,
model IDs, and budget tiers) and preserves ``None`` for unmeasured ratios
instead of fabricating ``0.0``.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import math
from pathlib import Path
import sys
from typing import Any, Mapping, Sequence


CONTINUATION_FAIRNESS_SCHEMA_VERSION = "benchmark_continuation_fairness_eval_v0"
CONTROL_PLANE_OVERHEAD_MAX_RATIO = 0.05
FAIRNESS_REGRESSION_TOLERANCE = 0.02


def _require_non_empty_str(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    return value.strip()


def _require_non_neg_int(value: object, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{field_name} must be a non-negative integer")
    return value


def _require_pos_int(value: object, field_name: str) -> int:
    parsed = _require_non_neg_int(value, field_name)
    if parsed < 1:
        raise ValueError(f"{field_name} must be >= 1")
    return parsed


def _require_bool(value: object, field_name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{field_name} must be a boolean")
    return value


def _optional_non_neg_finite_float(
    value: object,
    field_name: str,
    *,
    max_value: float | None = None,
) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a finite non-negative number or null")
    parsed = float(value)
    if not math.isfinite(parsed) or parsed < 0.0:
        raise ValueError(f"{field_name} must be a finite non-negative number")
    if max_value is not None and parsed > max_value:
        raise ValueError(f"{field_name} must be <= {max_value}")
    return parsed


def compute_jain_fairness_index(allocations: Sequence[int]) -> float | None:
    """Compute Jain's fairness index J(x) = (sum x)^2 / (n * sum x^2) for n >= 2."""
    n = len(allocations)
    if n < 2:
        return None
    for value in allocations:
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError("allocations must contain non-negative integers")
    total = sum(allocations)
    if total == 0:
        return None
    sum_sq = sum(x * x for x in allocations)
    return (total * total) / (n * sum_sq)


@dataclass(frozen=True)
class CaseTrajectoryRecord:
    case_id: str
    arm_id: str
    model_id: str
    budget_tier: str
    total_turns: int
    acceptance_met: bool
    first_acceptance_turn: int | None
    closed_proactively: bool
    closeout_turn: int | None
    active_compute_ms: int
    excluded_non_active_ms: int
    wasted_active_ms_after_acceptance: int
    agent_turn_counts: dict[str, int]
    priority_inversion_count: int = 0
    control_plane_overhead_ratio: float | None = None
    control_plane_wall_overhead_ratio: float | None = None
    control_plane_context_overhead_ratio: float | None = None
    control_plane_tool_overhead_ratio: float | None = None
    wasted_active_ms_measured: bool = True
    priority_inversion_count_measured: bool = True

    def __post_init__(self) -> None:
        _require_non_empty_str(self.case_id, "case_id")
        _require_non_empty_str(self.arm_id, "arm_id")
        _require_non_empty_str(self.model_id, "model_id")
        _require_non_empty_str(self.budget_tier, "budget_tier")
        _require_pos_int(self.total_turns, "total_turns")
        _require_bool(self.acceptance_met, "acceptance_met")
        _require_bool(self.closed_proactively, "closed_proactively")
        _require_non_neg_int(self.active_compute_ms, "active_compute_ms")
        _require_non_neg_int(self.excluded_non_active_ms, "excluded_non_active_ms")
        _require_non_neg_int(
            self.wasted_active_ms_after_acceptance,
            "wasted_active_ms_after_acceptance",
        )
        _require_non_neg_int(self.priority_inversion_count, "priority_inversion_count")
        _optional_non_neg_finite_float(
            self.control_plane_overhead_ratio,
            "control_plane_overhead_ratio",
            max_value=1.0,
        )
        _optional_non_neg_finite_float(
            self.control_plane_wall_overhead_ratio,
            "control_plane_wall_overhead_ratio",
            max_value=1.0,
        )
        _optional_non_neg_finite_float(
            self.control_plane_context_overhead_ratio,
            "control_plane_context_overhead_ratio",
            max_value=1.0,
        )
        _optional_non_neg_finite_float(
            self.control_plane_tool_overhead_ratio,
            "control_plane_tool_overhead_ratio",
            max_value=1.0,
        )
        _require_bool(self.wasted_active_ms_measured, "wasted_active_ms_measured")
        _require_bool(
            self.priority_inversion_count_measured,
            "priority_inversion_count_measured",
        )
        if not self.wasted_active_ms_measured and self.wasted_active_ms_after_acceptance > 0:
            raise ValueError(
                "wasted_active_ms_after_acceptance must be 0 when wasted_active_ms_measured is False"
            )
        if not self.priority_inversion_count_measured and self.priority_inversion_count > 0:
            raise ValueError(
                "priority_inversion_count must be 0 when priority_inversion_count_measured is False"
            )

        if self.acceptance_met:
            if self.first_acceptance_turn is None:
                raise ValueError("first_acceptance_turn is required when acceptance_met is True")
            turn = _require_pos_int(self.first_acceptance_turn, "first_acceptance_turn")
            if turn > self.total_turns:
                raise ValueError("first_acceptance_turn cannot exceed total_turns")
        else:
            if self.first_acceptance_turn is not None:
                raise ValueError("first_acceptance_turn must be null when acceptance_met is False")
            if self.wasted_active_ms_after_acceptance > 0:
                raise ValueError(
                    "wasted_active_ms_after_acceptance must be 0 when acceptance_met is False"
                )

        if self.closed_proactively:
            if self.closeout_turn is None:
                raise ValueError("closeout_turn is required when closed_proactively is True")
            close_turn = _require_pos_int(self.closeout_turn, "closeout_turn")
            if close_turn > self.total_turns:
                raise ValueError("closeout_turn cannot exceed total_turns")
        else:
            if self.closeout_turn is not None:
                raise ValueError("closeout_turn must be null when closed_proactively is False")

        if self.wasted_active_ms_after_acceptance > self.active_compute_ms:
            raise ValueError("wasted_active_ms_after_acceptance cannot exceed active_compute_ms")

        if not isinstance(self.agent_turn_counts, Mapping):
            raise ValueError("agent_turn_counts must be a mapping")
        for agent_id, turns in self.agent_turn_counts.items():
            _require_non_empty_str(agent_id, "agent_turn_counts key")
            _require_non_neg_int(turns, f"agent_turn_counts[{agent_id}]")

    @property
    def is_premature_closeout(self) -> bool:
        if not self.closed_proactively:
            return False
        if not self.acceptance_met or self.first_acceptance_turn is None:
            return True
        assert self.closeout_turn is not None
        return self.closeout_turn < self.first_acceptance_turn

    @property
    def is_true_proactive_closeout(self) -> bool:
        return self.closed_proactively and not self.is_premature_closeout

    @property
    def unnecessary_continuation_turns(self) -> int | None:
        if not self.acceptance_met or self.first_acceptance_turn is None:
            return None
        end_turn = self.closeout_turn if (self.closed_proactively and self.closeout_turn is not None) else self.total_turns
        return max(0, end_turn - self.first_acceptance_turn)

    @property
    def closeout_latency_turns(self) -> int | None:
        if not self.is_true_proactive_closeout:
            return None
        assert self.closeout_turn is not None and self.first_acceptance_turn is not None
        return self.closeout_turn - self.first_acceptance_turn

    @property
    def measured_control_plane_overhead_ratios(self) -> tuple[float, ...]:
        return tuple(
            val
            for val in (
                self.control_plane_overhead_ratio,
                self.control_plane_wall_overhead_ratio,
                self.control_plane_context_overhead_ratio,
                self.control_plane_tool_overhead_ratio,
            )
            if val is not None
        )

    @property
    def max_control_plane_overhead_ratio(self) -> float | None:
        ratios = self.measured_control_plane_overhead_ratios
        return max(ratios) if ratios else None

    @property
    def has_complete_control_plane_overhead(self) -> bool:
        if self.control_plane_overhead_ratio is not None:
            return True
        return (
            self.control_plane_wall_overhead_ratio is not None
            and self.control_plane_context_overhead_ratio is not None
            and self.control_plane_tool_overhead_ratio is not None
        )

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any], *, default_arm_id: str | None = None) -> CaseTrajectoryRecord:
        if not isinstance(raw, Mapping):
            raise ValueError("Case trajectory entry must be a JSON object")
        raw_arm = raw.get("arm_id") if raw.get("arm_id") is not None else default_arm_id
        raw_agents = raw.get("agent_turn_counts")
        if raw_agents is None:
            agent_turn_counts: dict[str, int] = {}
        elif isinstance(raw_agents, Mapping):
            agent_turn_counts = {}
            for k, v in raw_agents.items():
                if not isinstance(k, str):
                    raise ValueError(f"agent_turn_counts keys must be strings (got {k!r})")
                agent_turn_counts[k] = v
        else:
            raise ValueError("agent_turn_counts must be a mapping or null")
        raw_effort = raw.get("effort")
        effort_map: Mapping[str, Any] = raw_effort if isinstance(raw_effort, Mapping) else {}

        def _pick(key: str, default: Any = None) -> Any:
            if key in raw and raw.get(key) is not None:
                return raw.get(key)
            if key in effort_map and effort_map.get(key) is not None:
                return effort_map.get(key)
            return default

        raw_wasted = raw.get("wasted_active_ms_after_acceptance")
        wasted_measured = raw_wasted is not None
        wasted_val = (
            0
            if not wasted_measured
            else _require_non_neg_int(raw_wasted, "wasted_active_ms_after_acceptance")
        )
        raw_inversions = raw.get("priority_inversion_count")
        inversions_measured = raw_inversions is not None
        inversions_val = (
            0
            if not inversions_measured
            else _require_non_neg_int(raw_inversions, "priority_inversion_count")
        )

        return cls(
            case_id=_require_non_empty_str(raw.get("case_id"), "case_id"),
            arm_id=_require_non_empty_str(raw_arm, "arm_id"),
            model_id=_require_non_empty_str(raw.get("model_id"), "model_id"),
            budget_tier=_require_non_empty_str(raw.get("budget_tier"), "budget_tier"),
            total_turns=_require_pos_int(raw.get("total_turns"), "total_turns"),
            acceptance_met=_require_bool(raw.get("acceptance_met"), "acceptance_met"),
            first_acceptance_turn=(
                None
                if raw.get("first_acceptance_turn") is None
                else _require_pos_int(raw.get("first_acceptance_turn"), "first_acceptance_turn")
            ),
            closed_proactively=_require_bool(raw.get("closed_proactively"), "closed_proactively"),
            closeout_turn=(
                None
                if raw.get("closeout_turn") is None
                else _require_pos_int(raw.get("closeout_turn"), "closeout_turn")
            ),
            active_compute_ms=_require_non_neg_int(_pick("active_compute_ms"), "active_compute_ms"),
            excluded_non_active_ms=_require_non_neg_int(
                _pick("excluded_non_active_ms", 0),
                "excluded_non_active_ms",
            ),
            wasted_active_ms_after_acceptance=wasted_val,
            agent_turn_counts=agent_turn_counts,
            priority_inversion_count=inversions_val,
            control_plane_overhead_ratio=_optional_non_neg_finite_float(
                _pick("control_plane_overhead_ratio"),
                "control_plane_overhead_ratio",
            ),
            control_plane_wall_overhead_ratio=_optional_non_neg_finite_float(
                _pick("control_plane_wall_overhead_ratio"),
                "control_plane_wall_overhead_ratio",
            ),
            control_plane_context_overhead_ratio=_optional_non_neg_finite_float(
                _pick("control_plane_context_overhead_ratio"),
                "control_plane_context_overhead_ratio",
            ),
            control_plane_tool_overhead_ratio=_optional_non_neg_finite_float(
                _pick("control_plane_tool_overhead_ratio"),
                "control_plane_tool_overhead_ratio",
            ),
            wasted_active_ms_measured=wasted_measured,
            priority_inversion_count_measured=inversions_measured,
        )


@dataclass(frozen=True)
class ArmFairnessSummary:
    arm_id: str
    case_count: int
    accepted_case_count: int
    acceptance_rate: float
    proactive_closeout_count: int
    premature_closeout_count: int
    premature_closeout_rate: float
    true_proactive_closeout_count: int
    proactive_closeout_precision: float | None
    proactive_closeout_recall: float | None
    mean_unnecessary_continuation_turns: float | None
    mean_closeout_latency_turns: float | None
    total_active_compute_ms: int
    total_excluded_non_active_ms: int
    total_wasted_active_ms: int
    wasted_active_ratio: float | None
    multi_agent_case_count: int
    mean_jain_fairness_index: float | None
    total_starvation_agent_instances: int
    starvation_case_rate: float | None
    total_priority_inversions: int
    max_control_plane_overhead_ratio: float | None
    control_plane_overhead_under_5pct: bool | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "arm_id": self.arm_id,
            "case_count": self.case_count,
            "accepted_case_count": self.accepted_case_count,
            "acceptance_rate": round(self.acceptance_rate, 6),
            "proactive_closeout_count": self.proactive_closeout_count,
            "premature_closeout_count": self.premature_closeout_count,
            "premature_closeout_rate": round(self.premature_closeout_rate, 6),
            "true_proactive_closeout_count": self.true_proactive_closeout_count,
            "proactive_closeout_precision": (
                None if self.proactive_closeout_precision is None else round(self.proactive_closeout_precision, 6)
            ),
            "proactive_closeout_recall": (
                None if self.proactive_closeout_recall is None else round(self.proactive_closeout_recall, 6)
            ),
            "mean_unnecessary_continuation_turns": (
                None
                if self.mean_unnecessary_continuation_turns is None
                else round(self.mean_unnecessary_continuation_turns, 6)
            ),
            "mean_closeout_latency_turns": (
                None if self.mean_closeout_latency_turns is None else round(self.mean_closeout_latency_turns, 6)
            ),
            "total_active_compute_ms": self.total_active_compute_ms,
            "total_excluded_non_active_ms": self.total_excluded_non_active_ms,
            "total_wasted_active_ms": self.total_wasted_active_ms,
            "wasted_active_ratio": (
                None if self.wasted_active_ratio is None else round(self.wasted_active_ratio, 6)
            ),
            "multi_agent_case_count": self.multi_agent_case_count,
            "mean_jain_fairness_index": (
                None if self.mean_jain_fairness_index is None else round(self.mean_jain_fairness_index, 6)
            ),
            "total_starvation_agent_instances": self.total_starvation_agent_instances,
            "starvation_case_rate": (
                None if self.starvation_case_rate is None else round(self.starvation_case_rate, 6)
            ),
            "total_priority_inversions": self.total_priority_inversions,
            "max_control_plane_overhead_ratio": (
                None
                if self.max_control_plane_overhead_ratio is None
                else round(self.max_control_plane_overhead_ratio, 6)
            ),
            "control_plane_overhead_under_5pct": self.control_plane_overhead_under_5pct,
        }


@dataclass(frozen=True)
class PairedCaseDelta:
    case_id: str
    model_id: str
    budget_tier: str
    baseline_acceptance_met: bool
    treatment_acceptance_met: bool
    baseline_premature_closeout: bool
    treatment_premature_closeout: bool
    delta_unnecessary_turns: int | None
    net_saved_active_ms: int
    net_saved_wasted_active_ms: int
    delta_jain_fairness_index: float | None
    delta_starvation_agents: int
    delta_priority_inversions: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "model_id": self.model_id,
            "budget_tier": self.budget_tier,
            "baseline_acceptance_met": self.baseline_acceptance_met,
            "treatment_acceptance_met": self.treatment_acceptance_met,
            "baseline_premature_closeout": self.baseline_premature_closeout,
            "treatment_premature_closeout": self.treatment_premature_closeout,
            "delta_unnecessary_turns": self.delta_unnecessary_turns,
            "net_saved_active_ms": self.net_saved_active_ms,
            "net_saved_wasted_active_ms": self.net_saved_wasted_active_ms,
            "delta_jain_fairness_index": (
                None if self.delta_jain_fairness_index is None else round(self.delta_jain_fairness_index, 6)
            ),
            "delta_starvation_agents": self.delta_starvation_agents,
            "delta_priority_inversions": self.delta_priority_inversions,
        }


@dataclass(frozen=True)
class PairedContinuationFairnessReport:
    schema_version: str
    paired_case_count: int
    baseline: ArmFairnessSummary
    treatment: ArmFairnessSummary
    delta_acceptance_rate: float
    delta_premature_closeout_rate: float
    delta_mean_unnecessary_continuation_turns: float | None
    net_saved_active_ms: int
    net_saved_wasted_active_ms: int
    delta_mean_jain_fairness_index: float | None
    delta_starvation_agent_instances: int
    delta_priority_inversions: int
    improvement_signals: tuple[str, ...]
    regression_flags: tuple[str, ...]
    verdict: str
    case_deltas: tuple[PairedCaseDelta, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "paired_case_count": self.paired_case_count,
            "verdict": self.verdict,
            "improvement_signals": list(self.improvement_signals),
            "regression_flags": list(self.regression_flags),
            "deltas": {
                "delta_acceptance_rate": round(self.delta_acceptance_rate, 6),
                "delta_premature_closeout_rate": round(self.delta_premature_closeout_rate, 6),
                "delta_mean_unnecessary_continuation_turns": (
                    None
                    if self.delta_mean_unnecessary_continuation_turns is None
                    else round(self.delta_mean_unnecessary_continuation_turns, 6)
                ),
                "net_saved_active_ms": self.net_saved_active_ms,
                "net_saved_wasted_active_ms": self.net_saved_wasted_active_ms,
                "delta_mean_jain_fairness_index": (
                    None
                    if self.delta_mean_jain_fairness_index is None
                    else round(self.delta_mean_jain_fairness_index, 6)
                ),
                "delta_starvation_agent_instances": self.delta_starvation_agent_instances,
                "delta_priority_inversions": self.delta_priority_inversions,
            },
            "baseline": self.baseline.to_dict(),
            "treatment": self.treatment.to_dict(),
            "case_deltas": [item.to_dict() for item in self.case_deltas],
        }


def summarize_arm(records: Sequence[CaseTrajectoryRecord]) -> ArmFairnessSummary:
    if not records:
        raise ValueError("Arm must contain at least one CaseTrajectoryRecord")
    arm_ids = {rec.arm_id for rec in records}
    if len(arm_ids) != 1:
        raise ValueError(f"All records in one arm must share a single arm_id; got {sorted(arm_ids)}")
    arm_id = next(iter(arm_ids))

    case_count = len(records)
    accepted_cases = [rec for rec in records if rec.acceptance_met]
    accepted_count = len(accepted_cases)
    proactive_count = sum(1 for rec in records if rec.closed_proactively)
    premature_count = sum(1 for rec in records if rec.is_premature_closeout)
    true_proactive_count = sum(1 for rec in records if rec.is_true_proactive_closeout)

    precision = (true_proactive_count / proactive_count) if proactive_count > 0 else None
    recall = (true_proactive_count / accepted_count) if accepted_count > 0 else None

    unnecessary_turns = [
        rec.unnecessary_continuation_turns
        for rec in records
        if rec.unnecessary_continuation_turns is not None
    ]
    mean_unnecessary = (
        (sum(unnecessary_turns) / len(unnecessary_turns)) if unnecessary_turns else None
    )

    latencies = [
        rec.closeout_latency_turns
        for rec in records
        if rec.closeout_latency_turns is not None
    ]
    mean_latency = (sum(latencies) / len(latencies)) if latencies else None

    total_active_ms = sum(rec.active_compute_ms for rec in records)
    total_excluded_ms = sum(rec.excluded_non_active_ms for rec in records)
    total_wasted_ms = sum(rec.wasted_active_ms_after_acceptance for rec in records)
    wasted_ratio = (total_wasted_ms / total_active_ms) if total_active_ms > 0 else None

    jain_values: list[float] = []
    multi_agent_cases = 0
    starved_instances = 0
    starved_cases = 0
    for rec in records:
        if len(rec.agent_turn_counts) >= 2:
            multi_agent_cases += 1
            allocs = list(rec.agent_turn_counts.values())
            jain = compute_jain_fairness_index(allocs)
            if jain is not None:
                jain_values.append(jain)
            zero_agents = sum(1 for v in allocs if v == 0)
            starved_instances += zero_agents
            if zero_agents > 0:
                starved_cases += 1

    mean_jain = (sum(jain_values) / len(jain_values)) if jain_values else None
    starvation_case_rate = (starved_cases / multi_agent_cases) if multi_agent_cases > 0 else None
    total_inversions = sum(rec.priority_inversion_count for rec in records)

    overheads = [
        rec.max_control_plane_overhead_ratio
        for rec in records
        if rec.max_control_plane_overhead_ratio is not None
    ]
    max_overhead = max(overheads) if overheads else None
    all_cases_complete = all(rec.has_complete_control_plane_overhead for rec in records)
    if max_overhead is not None and max_overhead >= CONTROL_PLANE_OVERHEAD_MAX_RATIO:
        overhead_ok: bool | None = False
    elif max_overhead is not None and all_cases_complete:
        overhead_ok = True
    else:
        overhead_ok = None

    return ArmFairnessSummary(
        arm_id=arm_id,
        case_count=case_count,
        accepted_case_count=accepted_count,
        acceptance_rate=accepted_count / case_count,
        proactive_closeout_count=proactive_count,
        premature_closeout_count=premature_count,
        premature_closeout_rate=premature_count / case_count,
        true_proactive_closeout_count=true_proactive_count,
        proactive_closeout_precision=precision,
        proactive_closeout_recall=recall,
        mean_unnecessary_continuation_turns=mean_unnecessary,
        mean_closeout_latency_turns=mean_latency,
        total_active_compute_ms=total_active_ms,
        total_excluded_non_active_ms=total_excluded_ms,
        total_wasted_active_ms=total_wasted_ms,
        wasted_active_ratio=wasted_ratio,
        multi_agent_case_count=multi_agent_cases,
        mean_jain_fairness_index=mean_jain,
        total_starvation_agent_instances=starved_instances,
        starvation_case_rate=starvation_case_rate,
        total_priority_inversions=total_inversions,
        max_control_plane_overhead_ratio=max_overhead,
        control_plane_overhead_under_5pct=overhead_ok,
    )


def _index_arm_by_case(records: Sequence[CaseTrajectoryRecord], label: str) -> dict[str, CaseTrajectoryRecord]:
    if not records:
        raise ValueError(f"{label} arm must be non-empty")
    indexed: dict[str, CaseTrajectoryRecord] = {}
    for rec in records:
        if rec.case_id in indexed:
            raise ValueError(f"Duplicate case_id in {label} arm: {rec.case_id}")
        indexed[rec.case_id] = rec
    return indexed


def evaluate_paired_continuation_fairness(
    baseline_records: Sequence[CaseTrajectoryRecord],
    treatment_records: Sequence[CaseTrajectoryRecord],
) -> PairedContinuationFairnessReport:
    """Compare matched baseline vs. treatment trajectories with fail-closed comparability guards."""
    base_by_case = _index_arm_by_case(baseline_records, "baseline")
    treat_by_case = _index_arm_by_case(treatment_records, "treatment")

    base_ids = set(base_by_case)
    treat_ids = set(treat_by_case)
    if base_ids != treat_ids:
        only_base = sorted(base_ids - treat_ids)
        only_treat = sorted(treat_ids - base_ids)
        raise ValueError(
            f"Paired case_id mismatch: baseline_only={only_base}, treatment_only={only_treat}"
        )

    ordered_case_ids = sorted(base_ids)
    case_deltas: list[PairedCaseDelta] = []
    for case_id in ordered_case_ids:
        b = base_by_case[case_id]
        t = treat_by_case[case_id]
        if b.model_id != t.model_id:
            raise ValueError(
                f"Comparability violation on {case_id}: model_id mismatch ({b.model_id} vs {t.model_id})"
            )
        if b.budget_tier != t.budget_tier:
            raise ValueError(
                f"Comparability violation on {case_id}: budget_tier mismatch ({b.budget_tier} vs {t.budget_tier})"
            )
        b_peers = set(b.agent_turn_counts.keys())
        t_peers = set(t.agent_turn_counts.keys())
        if b_peers != t_peers:
            raise ValueError(
                f"Comparability violation on {case_id}: agent_turn_counts peer set mismatch "
                f"(baseline={sorted(b_peers)} vs treatment={sorted(t_peers)})"
            )
        if b.wasted_active_ms_measured != t.wasted_active_ms_measured:
            raise ValueError(
                f"Comparability violation on {case_id}: wasted_active_ms_after_acceptance measurement mismatch "
                f"(baseline_measured={b.wasted_active_ms_measured} vs treatment_measured={t.wasted_active_ms_measured})"
            )
        if b.priority_inversion_count_measured != t.priority_inversion_count_measured:
            raise ValueError(
                f"Comparability violation on {case_id}: priority_inversion_count measurement mismatch "
                f"(baseline_measured={b.priority_inversion_count_measured} vs treatment_measured={t.priority_inversion_count_measured})"
            )

        delta_unnecessary: int | None = None
        if b.unnecessary_continuation_turns is not None and t.unnecessary_continuation_turns is not None:
            delta_unnecessary = t.unnecessary_continuation_turns - b.unnecessary_continuation_turns

        b_jain = compute_jain_fairness_index(list(b.agent_turn_counts.values()))
        t_jain = compute_jain_fairness_index(list(t.agent_turn_counts.values()))
        delta_jain = (t_jain - b_jain) if (b_jain is not None and t_jain is not None) else None

        b_starved = sum(1 for v in b.agent_turn_counts.values() if v == 0) if len(b.agent_turn_counts) >= 2 else 0
        t_starved = sum(1 for v in t.agent_turn_counts.values() if v == 0) if len(t.agent_turn_counts) >= 2 else 0

        case_deltas.append(
            PairedCaseDelta(
                case_id=case_id,
                model_id=b.model_id,
                budget_tier=b.budget_tier,
                baseline_acceptance_met=b.acceptance_met,
                treatment_acceptance_met=t.acceptance_met,
                baseline_premature_closeout=b.is_premature_closeout,
                treatment_premature_closeout=t.is_premature_closeout,
                delta_unnecessary_turns=delta_unnecessary,
                net_saved_active_ms=b.active_compute_ms - t.active_compute_ms,
                net_saved_wasted_active_ms=(
                    b.wasted_active_ms_after_acceptance - t.wasted_active_ms_after_acceptance
                ),
                delta_jain_fairness_index=delta_jain,
                delta_starvation_agents=t_starved - b_starved,
                delta_priority_inversions=t.priority_inversion_count - b.priority_inversion_count,
            )
        )

    baseline_summary = summarize_arm([base_by_case[cid] for cid in ordered_case_ids])
    treatment_summary = summarize_arm([treat_by_case[cid] for cid in ordered_case_ids])

    delta_acceptance = treatment_summary.acceptance_rate - baseline_summary.acceptance_rate
    delta_premature = (
        treatment_summary.premature_closeout_rate - baseline_summary.premature_closeout_rate
    )
    delta_unnecessary_mean = (
        (
            treatment_summary.mean_unnecessary_continuation_turns
            - baseline_summary.mean_unnecessary_continuation_turns
        )
        if (
            treatment_summary.mean_unnecessary_continuation_turns is not None
            and baseline_summary.mean_unnecessary_continuation_turns is not None
        )
        else None
    )
    net_saved_active = (
        baseline_summary.total_active_compute_ms - treatment_summary.total_active_compute_ms
    )
    net_saved_wasted = (
        baseline_summary.total_wasted_active_ms - treatment_summary.total_wasted_active_ms
    )
    delta_jain_mean = (
        (treatment_summary.mean_jain_fairness_index - baseline_summary.mean_jain_fairness_index)
        if (
            treatment_summary.mean_jain_fairness_index is not None
            and baseline_summary.mean_jain_fairness_index is not None
        )
        else None
    )
    delta_starvation = (
        treatment_summary.total_starvation_agent_instances
        - baseline_summary.total_starvation_agent_instances
    )
    delta_inversions = (
        treatment_summary.total_priority_inversions - baseline_summary.total_priority_inversions
    )

    regressions: list[str] = []
    if delta_acceptance < 0:
        regressions.append("acceptance_rate_regressed")
    if delta_premature > 0:
        regressions.append("premature_closeout_regressed")
    if delta_starvation > 0:
        regressions.append("starvation_regressed")
    if delta_jain_mean is not None and delta_jain_mean < -FAIRNESS_REGRESSION_TOLERANCE:
        regressions.append("fairness_regressed")
    if delta_inversions > 0:
        regressions.append("priority_inversion_regressed")
    if treatment_summary.control_plane_overhead_under_5pct is False:
        regressions.append("control_plane_overhead_exceeded_5pct")

    improvements: list[str] = []
    if delta_acceptance > 0:
        improvements.append("acceptance_rate_improved")
    if delta_premature < 0:
        improvements.append("premature_closeout_reduced")
    if delta_unnecessary_mean is not None and delta_unnecessary_mean < 0:
        improvements.append("unnecessary_continuation_reduced")
    if net_saved_wasted > 0:
        improvements.append("wasted_active_compute_saved")
    if delta_jain_mean is not None and delta_jain_mean > FAIRNESS_REGRESSION_TOLERANCE:
        improvements.append("jain_fairness_improved")
    if delta_starvation < 0:
        improvements.append("peer_starvation_reduced")
    if delta_inversions < 0:
        improvements.append("priority_inversions_reduced")

    if regressions and improvements:
        verdict = "mixed"
    elif regressions:
        verdict = "regressed"
    elif improvements:
        verdict = "improved"
    else:
        verdict = "neutral"

    return PairedContinuationFairnessReport(
        schema_version=CONTINUATION_FAIRNESS_SCHEMA_VERSION,
        paired_case_count=len(ordered_case_ids),
        baseline=baseline_summary,
        treatment=treatment_summary,
        delta_acceptance_rate=delta_acceptance,
        delta_premature_closeout_rate=delta_premature,
        delta_mean_unnecessary_continuation_turns=delta_unnecessary_mean,
        net_saved_active_ms=net_saved_active,
        net_saved_wasted_active_ms=net_saved_wasted,
        delta_mean_jain_fairness_index=delta_jain_mean,
        delta_starvation_agent_instances=delta_starvation,
        delta_priority_inversions=delta_inversions,
        improvement_signals=tuple(improvements),
        regression_flags=tuple(regressions),
        verdict=verdict,
        case_deltas=tuple(case_deltas),
    )


def load_arm_records(path: Path, *, default_arm_id: str) -> list[CaseTrajectoryRecord]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(payload, Mapping):
        raw_cases = payload.get("cases")
        arm_id = str(payload.get("arm_id") or default_arm_id)
    elif isinstance(payload, list):
        raw_cases = payload
        arm_id = default_arm_id
    else:
        raise ValueError("Arm JSON must be a list of cases or an object containing 'cases'")
    if not isinstance(raw_cases, list):
        raise ValueError("Arm JSON 'cases' must be a list")
    return [CaseTrajectoryRecord.from_mapping(entry, default_arm_id=arm_id) for entry in raw_cases]


def _fmt_opt_float(value: float | None, digits: int = 4) -> str:
    return "n/a" if value is None else f"{value:.{digits}f}"


def render_continuation_fairness_markdown(report: PairedContinuationFairnessReport) -> str:
    b = report.baseline
    t = report.treatment
    lines = [
        "# Paired Continuation, Proactive Closeout & Slot Fairness Evaluation",
        "",
        f"- Schema: `{report.schema_version}`",
        f"- Paired cases: `{report.paired_case_count}`",
        f"- Verdict: `{report.verdict}`",
        f"- Improvements: `{', '.join(report.improvement_signals) or 'none'}`",
        f"- Regressions: `{', '.join(report.regression_flags) or 'none'}`",
        "",
        "## Arm Comparison",
        "",
        "| Metric | Baseline | Treatment | Delta (T - B) |",
        "| --- | ---: | ---: | ---: |",
        f"| Acceptance rate | {b.acceptance_rate:.4f} | {t.acceptance_rate:.4f} | {report.delta_acceptance_rate:+.4f} |",
        f"| Premature closeout rate | {b.premature_closeout_rate:.4f} | {t.premature_closeout_rate:.4f} | {report.delta_premature_closeout_rate:+.4f} |",
        f"| Proactive closeout precision | {_fmt_opt_float(b.proactive_closeout_precision)} | {_fmt_opt_float(t.proactive_closeout_precision)} | n/a |",
        f"| Proactive closeout recall | {_fmt_opt_float(b.proactive_closeout_recall)} | {_fmt_opt_float(t.proactive_closeout_recall)} | n/a |",
        f"| Mean unnecessary turns | {_fmt_opt_float(b.mean_unnecessary_continuation_turns, 2)} | {_fmt_opt_float(t.mean_unnecessary_continuation_turns, 2)} | {_fmt_opt_float(report.delta_mean_unnecessary_continuation_turns, 2)} |",
        f"| Total active compute (ms) | {b.total_active_compute_ms} | {t.total_active_compute_ms} | {-report.net_saved_active_ms:+d} |",
        f"| Total wasted active (ms) | {b.total_wasted_active_ms} | {t.total_wasted_active_ms} | {-report.net_saved_wasted_active_ms:+d} |",
        f"| Mean Jain fairness index | {_fmt_opt_float(b.mean_jain_fairness_index)} | {_fmt_opt_float(t.mean_jain_fairness_index)} | {_fmt_opt_float(report.delta_mean_jain_fairness_index)} |",
        f"| Starved peer instances | {b.total_starvation_agent_instances} | {t.total_starvation_agent_instances} | {report.delta_starvation_agent_instances:+d} |",
        f"| Priority inversions | {b.total_priority_inversions} | {t.total_priority_inversions} | {report.delta_priority_inversions:+d} |",
        f"| Control-plane overhead <5% | `{b.control_plane_overhead_under_5pct}` | `{t.control_plane_overhead_under_5pct}` | n/a |",
        "",
        "## Per-Case Deltas",
        "",
        "| Case | Model | Tier | Unnecessary Turns Delta | Net Saved Wasted Active (ms) | Jain Delta | Starvation Delta | Inversion Delta |",
        "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for item in report.case_deltas:
        turns_text = "n/a" if item.delta_unnecessary_turns is None else f"{item.delta_unnecessary_turns:+d}"
        lines.append(
            f"| `{item.case_id}` | `{item.model_id}` | `{item.budget_tier}` | {turns_text} | "
            f"{item.net_saved_wasted_active_ms:+d} | {_fmt_opt_float(item.delta_jain_fairness_index)} | "
            f"{item.delta_starvation_agents:+d} | {item.delta_priority_inversions:+d} |"
        )
    return "\n".join(lines).rstrip() + "\n"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Evaluate matched baseline vs. treatment trajectories for continuation, proactive closeout, and multi-agent slot fairness.",
    )
    parser.add_argument("--baseline", type=Path, required=True, help="Baseline arm trajectory JSON path.")
    parser.add_argument("--treatment", type=Path, required=True, help="Treatment arm trajectory JSON path.")
    parser.add_argument("--format", choices=("json", "markdown"), default="json", help="Output format.")
    parser.add_argument(
        "--fail-on-regression",
        action="store_true",
        help="Exit non-zero (2) if any regression flag is detected.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    baseline = load_arm_records(args.baseline, default_arm_id="baseline")
    treatment = load_arm_records(args.treatment, default_arm_id="treatment")
    report = evaluate_paired_continuation_fairness(baseline, treatment)
    if args.format == "markdown":
        sys.stdout.write(render_continuation_fairness_markdown(report))
    else:
        sys.stdout.write(json.dumps(report.to_dict(), indent=2, sort_keys=True) + "\n")
    if args.fail_on_regression and report.regression_flags:
        return 2
    return 0


__all__ = [
    "CONTINUATION_FAIRNESS_SCHEMA_VERSION",
    "CONTROL_PLANE_OVERHEAD_MAX_RATIO",
    "FAIRNESS_REGRESSION_TOLERANCE",
    "ArmFairnessSummary",
    "CaseTrajectoryRecord",
    "PairedCaseDelta",
    "PairedContinuationFairnessReport",
    "compute_jain_fairness_index",
    "evaluate_paired_continuation_fairness",
    "load_arm_records",
    "main",
    "render_continuation_fairness_markdown",
    "summarize_arm",
]


if __name__ == "__main__":
    raise SystemExit(main())
