"""Reproducible paired-benchmark evaluation and release-guardrail claim gate (v2.5 / 7.2 / D2).

Evaluates a structured bundle of paired benchmark comparisons against LoopX's
measurement and release-guardrail contract without directly mutating Roadmap
evaluation ledgers:

1. Enforces explicit version provenance (baseline release commit vs. candidate
   commit and ``frozen_rc`` vs. ``dev_main_unreleased`` status) so unreleased
   development ``main`` is never treated as a release candidate.
2. Audits coverage across the four required comparison axes
   (``native_vs_loopx``, ``v245_vs_candidate``, ``context_default_vs_off``,
   ``single_agent_vs_small_team``) and benchmark cohorts (``>= 2`` external
   public benchmarks + ``>= 1`` public-safe real long-horizon workset).
3. Computes exact paired uncertainty and statistical-power metrics (mean,
   median, SD, SE, 95% CI, W/T/L, two-sided exact sign-test p-value, MDE at
   exploratory reference ``n = 30``, and 80%-power sample size) while
   preserving failures, cancellations, zero-uplift results, and unknown costs.
4. Enforces complete-cost accounting, 3D ``< 5%`` control-plane overhead
   (tool, context, wall), and no default-path regression, outputting separate
   fail-closed claim authorizations for the 2.5 release gate, battleline 7.2
   external uplift, and D2 ``< 5%`` control-tax evidence.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import math
from pathlib import Path
import re
import statistics
import sys
from typing import Any, Mapping, Sequence


RELEASE_GUARDRAIL_SCHEMA_VERSION = "benchmark_release_guardrail_eval_v0"
CONTROL_PLANE_OVERHEAD_MAX_RATIO = 0.05
DEFAULT_EXPLORATORY_REFERENCE_N = 30
MIN_EXTERNAL_PUBLIC_BENCHMARKS = 2
MIN_REAL_LONG_HORIZON_WORKSETS = 1
_Z_POWER_80_TWO_SIDED_05 = 2.80  # z_{0.975} (1.96) + z_{0.80} (0.84)

REQUIRED_COMPARISON_AXES = (
    "native_vs_loopx",
    "v245_vs_candidate",
    "context_default_vs_off",
    "single_agent_vs_small_team",
)
ALLOWED_COHORT_KINDS = (
    "external_public_benchmark",
    "real_long_horizon_workset",
    "offline_microbench",
)
ALLOWED_CANDIDATE_STATUSES = (
    "frozen_rc",
    "dev_main_unreleased",
)

_HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")


def _require_non_empty_str(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    return value.strip()


def _require_safe_id(value: object, field_name: str) -> str:
    text = _require_non_empty_str(value, field_name)
    if not _SAFE_ID_RE.fullmatch(text):
        raise ValueError(f"{field_name} must be a valid safe identifier")
    return text


def _require_hex40(value: object, field_name: str) -> str:
    text = _require_non_empty_str(value, field_name).lower()
    if not _HEX40_RE.fullmatch(text):
        raise ValueError(f"{field_name} must be a 40-character lowercase hex commit SHA")
    return text


def _require_bool(value: object, field_name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{field_name} must be a boolean")
    return value


def _require_non_neg_int(value: object, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{field_name} must be a non-negative integer")
    return value


def _require_int_ge(value: object, minimum: int, field_name: str) -> int:
    parsed = _require_non_neg_int(value, field_name)
    if parsed < minimum:
        raise ValueError(f"{field_name} must be >= {minimum}")
    return parsed


def _require_finite_float(value: object, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a finite number")
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError(f"{field_name} must be finite")
    return parsed


def _optional_non_neg_int(value: object, field_name: str) -> int | None:
    if value is None:
        return None
    return _require_non_neg_int(value, field_name)


def _optional_non_neg_finite_float(value: object, field_name: str) -> float | None:
    if value is None:
        return None
    parsed = _require_finite_float(value, field_name)
    if parsed < 0.0:
        raise ValueError(f"{field_name} must be >= 0.0")
    return parsed


def _optional_unit_ratio(value: object, field_name: str) -> float | None:
    parsed = _optional_non_neg_finite_float(value, field_name)
    if parsed is not None and parsed > 1.0:
        raise ValueError(f"{field_name} must be <= 1.0")
    return parsed


def _validate_billing_usd(value: object, field_name: str = "billing_usd") -> str | float:
    if value == "unknown":
        return "unknown"
    parsed = _optional_non_neg_finite_float(value, field_name)
    if parsed is None:
        raise ValueError(f"{field_name} must be 'unknown' or a finite non-negative number")
    return parsed


def _betacf(a: float, b: float, x: float) -> float:
    """Evaluates continued fraction for regularized incomplete beta via modified Lentz's method."""
    max_iter = 200
    eps = 3.0e-13
    fpmin = 1.0e-30
    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < fpmin:
        d = fpmin
    d = 1.0 / d
    h = d
    for m in range(1, max_iter + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break
    return h


def _regularized_incomplete_beta(a: float, b: float, x: float) -> float:
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    bt = math.exp(
        math.lgamma(a + b)
        - math.lgamma(a)
        - math.lgamma(b)
        + a * math.log(x)
        + b * math.log(1.0 - x)
    )
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def _student_t_critical_95(df: int) -> float:
    """Exact two-sided 95% Student's t critical value t_{0.975, df} using stdlib math only."""
    if df < 1:
        raise ValueError("df must be >= 1")
    if df == 1:
        return 1.0 / math.tan(0.025 * math.pi)
    if df == 2:
        return 0.95 * math.sqrt(2.0 / (1.0 - 0.95 * 0.95))
    lo = 1.959963984540054
    hi = 4.302652729911276  # df=2 upper bound; strictly decreasing in df
    half_df = 0.5 * df
    for _ in range(64):
        mid = 0.5 * (lo + hi)
        x = df / (df + mid * mid)
        two_sided_tail = _regularized_incomplete_beta(half_df, 0.5, x)
        if two_sided_tail > 0.05:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def _two_sided_sign_test_p_value(wins: int, losses: int) -> float | None:
    n_non_tie = wins + losses
    if n_non_tie <= 0:
        return None
    k = min(wins, losses)
    tail = sum(math.comb(n_non_tie, i) for i in range(0, k + 1)) / (2 ** n_non_tie)
    return min(1.0, 2.0 * tail)


@dataclass(frozen=True)
class CompleteCostTelemetry:
    """Optional structured complete-cost & stage-time telemetry for a paired study."""

    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    cold_cache_tasks: int | None = None
    warm_cache_tasks: int | None = None
    model_and_tool_seconds: float | None = None
    control_seconds: float | None = None
    verification_seconds: float | None = None
    recovery_seconds: float | None = None
    wall_seconds: float | None = None
    human_intervention_count: int | None = None

    def __post_init__(self) -> None:
        _optional_non_neg_int(self.input_tokens, "cost_telemetry.input_tokens")
        _optional_non_neg_int(self.output_tokens, "cost_telemetry.output_tokens")
        _optional_non_neg_int(self.cache_read_tokens, "cost_telemetry.cache_read_tokens")
        _optional_non_neg_int(self.cache_write_tokens, "cost_telemetry.cache_write_tokens")
        _optional_non_neg_int(self.cold_cache_tasks, "cost_telemetry.cold_cache_tasks")
        _optional_non_neg_int(self.warm_cache_tasks, "cost_telemetry.warm_cache_tasks")
        _optional_non_neg_finite_float(
            self.model_and_tool_seconds, "cost_telemetry.model_and_tool_seconds"
        )
        _optional_non_neg_finite_float(self.control_seconds, "cost_telemetry.control_seconds")
        _optional_non_neg_finite_float(
            self.verification_seconds, "cost_telemetry.verification_seconds"
        )
        _optional_non_neg_finite_float(self.recovery_seconds, "cost_telemetry.recovery_seconds")
        _optional_non_neg_finite_float(self.wall_seconds, "cost_telemetry.wall_seconds")
        _optional_non_neg_int(
            self.human_intervention_count, "cost_telemetry.human_intervention_count"
        )

    @classmethod
    def from_mapping(cls, raw: object) -> CompleteCostTelemetry:
        if not isinstance(raw, Mapping):
            raise ValueError("cost_telemetry must be a JSON object")
        return cls(
            input_tokens=_optional_non_neg_int(
                raw.get("input_tokens"), "cost_telemetry.input_tokens"
            ),
            output_tokens=_optional_non_neg_int(
                raw.get("output_tokens"), "cost_telemetry.output_tokens"
            ),
            cache_read_tokens=_optional_non_neg_int(
                raw.get("cache_read_tokens"), "cost_telemetry.cache_read_tokens"
            ),
            cache_write_tokens=_optional_non_neg_int(
                raw.get("cache_write_tokens"), "cost_telemetry.cache_write_tokens"
            ),
            cold_cache_tasks=_optional_non_neg_int(
                raw.get("cold_cache_tasks"), "cost_telemetry.cold_cache_tasks"
            ),
            warm_cache_tasks=_optional_non_neg_int(
                raw.get("warm_cache_tasks"), "cost_telemetry.warm_cache_tasks"
            ),
            model_and_tool_seconds=_optional_non_neg_finite_float(
                raw.get("model_and_tool_seconds"), "cost_telemetry.model_and_tool_seconds"
            ),
            control_seconds=_optional_non_neg_finite_float(
                raw.get("control_seconds"), "cost_telemetry.control_seconds"
            ),
            verification_seconds=_optional_non_neg_finite_float(
                raw.get("verification_seconds"), "cost_telemetry.verification_seconds"
            ),
            recovery_seconds=_optional_non_neg_finite_float(
                raw.get("recovery_seconds"), "cost_telemetry.recovery_seconds"
            ),
            wall_seconds=_optional_non_neg_finite_float(
                raw.get("wall_seconds"), "cost_telemetry.wall_seconds"
            ),
            human_intervention_count=_optional_non_neg_int(
                raw.get("human_intervention_count"), "cost_telemetry.human_intervention_count"
            ),
        )

    def derived_control_wall_overhead_ratio(self) -> float | None:
        if (
            self.control_seconds is not None
            and self.wall_seconds is not None
            and self.wall_seconds > 0.0
        ):
            return self.control_seconds / self.wall_seconds
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_read_tokens": self.cache_read_tokens,
            "cache_write_tokens": self.cache_write_tokens,
            "cold_cache_tasks": self.cold_cache_tasks,
            "warm_cache_tasks": self.warm_cache_tasks,
            "model_and_tool_seconds": (
                None if self.model_and_tool_seconds is None else round(self.model_and_tool_seconds, 3)
            ),
            "control_seconds": (
                None if self.control_seconds is None else round(self.control_seconds, 3)
            ),
            "verification_seconds": (
                None if self.verification_seconds is None else round(self.verification_seconds, 3)
            ),
            "recovery_seconds": (
                None if self.recovery_seconds is None else round(self.recovery_seconds, 3)
            ),
            "wall_seconds": None if self.wall_seconds is None else round(self.wall_seconds, 3),
            "human_intervention_count": self.human_intervention_count,
        }


@dataclass(frozen=True)
class PairedStudyRecord:
    study_id: str
    benchmark_name: str
    cohort_kind: str
    comparison_axis: str
    baseline_arm_label: str
    treatment_arm_label: str
    model_id: str
    host_runtime: str
    evaluated_on_target_versions: bool
    paired_deltas: tuple[float, ...]
    failed_or_cancelled_count: int = 0
    equal_budget: bool = False
    task_native_acceptance_measured: bool = False
    cold_warm_cache_measured: bool = False
    actual_tokens_measured: bool = False
    complete_cost_measured: bool = False
    billing_usd: str | float = "unknown"
    control_plane_tool_overhead_ratio: float | None = None
    control_plane_context_overhead_ratio: float | None = None
    control_plane_wall_overhead_ratio: float | None = None
    default_path_regression_detected: bool = False
    exploratory_reference_n: int = DEFAULT_EXPLORATORY_REFERENCE_N
    notes: str = ""
    cost_telemetry: CompleteCostTelemetry | None = None

    def __post_init__(self) -> None:
        _require_safe_id(self.study_id, "study_id")
        _require_safe_id(self.benchmark_name, "benchmark_name")
        if self.cohort_kind not in ALLOWED_COHORT_KINDS:
            raise ValueError(
                f"cohort_kind must be one of {ALLOWED_COHORT_KINDS}; got {self.cohort_kind!r}"
            )
        if self.comparison_axis not in REQUIRED_COMPARISON_AXES:
            raise ValueError(
                f"comparison_axis must be one of {REQUIRED_COMPARISON_AXES}; got {self.comparison_axis!r}"
            )
        _require_non_empty_str(self.baseline_arm_label, "baseline_arm_label")
        _require_non_empty_str(self.treatment_arm_label, "treatment_arm_label")
        _require_non_empty_str(self.model_id, "model_id")
        _require_non_empty_str(self.host_runtime, "host_runtime")
        _require_bool(self.evaluated_on_target_versions, "evaluated_on_target_versions")
        for idx, delta in enumerate(self.paired_deltas):
            _require_finite_float(delta, f"paired_deltas[{idx}]")
        _require_non_neg_int(self.failed_or_cancelled_count, "failed_or_cancelled_count")
        _require_bool(self.equal_budget, "equal_budget")
        _require_bool(self.task_native_acceptance_measured, "task_native_acceptance_measured")
        _require_bool(self.cold_warm_cache_measured, "cold_warm_cache_measured")
        _require_bool(self.actual_tokens_measured, "actual_tokens_measured")
        _require_bool(self.complete_cost_measured, "complete_cost_measured")
        _validate_billing_usd(self.billing_usd, "billing_usd")
        _optional_unit_ratio(
            self.control_plane_tool_overhead_ratio, "control_plane_tool_overhead_ratio"
        )
        _optional_unit_ratio(
            self.control_plane_context_overhead_ratio, "control_plane_context_overhead_ratio"
        )
        _optional_unit_ratio(
            self.control_plane_wall_overhead_ratio, "control_plane_wall_overhead_ratio"
        )
        _require_bool(self.default_path_regression_detected, "default_path_regression_detected")
        _require_int_ge(self.exploratory_reference_n, 2, "exploratory_reference_n")
        if not isinstance(self.notes, str):
            raise ValueError("notes must be a string")
        if self.cost_telemetry is not None and not isinstance(
            self.cost_telemetry, CompleteCostTelemetry
        ):
            raise ValueError("cost_telemetry must be a CompleteCostTelemetry or None")

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> PairedStudyRecord:
        if not isinstance(raw, Mapping):
            raise ValueError("Study record must be a JSON object")
        raw_deltas = raw.get("paired_deltas")
        if not isinstance(raw_deltas, list):
            raise ValueError("paired_deltas must be a list of finite numbers")
        deltas = tuple(
            _require_finite_float(item, f"paired_deltas[{idx}]")
            for idx, item in enumerate(raw_deltas)
        )
        raw_notes = raw.get("notes", "")
        if not isinstance(raw_notes, str):
            raise ValueError("notes must be a string")
        raw_telemetry = raw.get("cost_telemetry")
        telemetry = (
            None if raw_telemetry is None else CompleteCostTelemetry.from_mapping(raw_telemetry)
        )
        return cls(
            study_id=_require_safe_id(raw.get("study_id"), "study_id"),
            benchmark_name=_require_safe_id(raw.get("benchmark_name"), "benchmark_name"),
            cohort_kind=_require_non_empty_str(raw.get("cohort_kind"), "cohort_kind"),
            comparison_axis=_require_non_empty_str(raw.get("comparison_axis"), "comparison_axis"),
            baseline_arm_label=_require_non_empty_str(
                raw.get("baseline_arm_label"), "baseline_arm_label"
            ),
            treatment_arm_label=_require_non_empty_str(
                raw.get("treatment_arm_label"), "treatment_arm_label"
            ),
            model_id=_require_non_empty_str(raw.get("model_id"), "model_id"),
            host_runtime=_require_non_empty_str(raw.get("host_runtime"), "host_runtime"),
            evaluated_on_target_versions=_require_bool(
                raw.get("evaluated_on_target_versions"), "evaluated_on_target_versions"
            ),
            paired_deltas=deltas,
            failed_or_cancelled_count=_require_non_neg_int(
                raw.get("failed_or_cancelled_count", 0), "failed_or_cancelled_count"
            ),
            equal_budget=_require_bool(raw.get("equal_budget", False), "equal_budget"),
            task_native_acceptance_measured=_require_bool(
                raw.get("task_native_acceptance_measured", False),
                "task_native_acceptance_measured",
            ),
            cold_warm_cache_measured=_require_bool(
                raw.get("cold_warm_cache_measured", False), "cold_warm_cache_measured"
            ),
            actual_tokens_measured=_require_bool(
                raw.get("actual_tokens_measured", False), "actual_tokens_measured"
            ),
            complete_cost_measured=_require_bool(
                raw.get("complete_cost_measured", False), "complete_cost_measured"
            ),
            billing_usd=_validate_billing_usd(raw.get("billing_usd", "unknown"), "billing_usd"),
            control_plane_tool_overhead_ratio=_optional_unit_ratio(
                raw.get("control_plane_tool_overhead_ratio"),
                "control_plane_tool_overhead_ratio",
            ),
            control_plane_context_overhead_ratio=_optional_unit_ratio(
                raw.get("control_plane_context_overhead_ratio"),
                "control_plane_context_overhead_ratio",
            ),
            control_plane_wall_overhead_ratio=_optional_unit_ratio(
                raw.get("control_plane_wall_overhead_ratio"),
                "control_plane_wall_overhead_ratio",
            ),
            default_path_regression_detected=_require_bool(
                raw.get("default_path_regression_detected", False),
                "default_path_regression_detected",
            ),
            exploratory_reference_n=_require_int_ge(
                raw.get("exploratory_reference_n", DEFAULT_EXPLORATORY_REFERENCE_N),
                2,
                "exploratory_reference_n",
            ),
            notes=raw_notes,
            cost_telemetry=telemetry,
        )


@dataclass(frozen=True)
class ReleaseGuardrailBundle:
    schema_version: str
    bundle_id: str
    baseline_version: str
    baseline_commit: str
    candidate_version: str
    candidate_commit: str
    candidate_status: str
    studies: tuple[PairedStudyRecord, ...]

    def __post_init__(self) -> None:
        if self.schema_version != RELEASE_GUARDRAIL_SCHEMA_VERSION:
            raise ValueError(
                f"Unsupported schema_version: {self.schema_version!r}; "
                f"expected {RELEASE_GUARDRAIL_SCHEMA_VERSION!r}"
            )
        _require_safe_id(self.bundle_id, "bundle_id")
        _require_non_empty_str(self.baseline_version, "baseline_version")
        _require_hex40(self.baseline_commit, "baseline_commit")
        _require_non_empty_str(self.candidate_version, "candidate_version")
        _require_hex40(self.candidate_commit, "candidate_commit")
        if self.candidate_status not in ALLOWED_CANDIDATE_STATUSES:
            raise ValueError(
                f"candidate_status must be one of {ALLOWED_CANDIDATE_STATUSES}; "
                f"got {self.candidate_status!r}"
            )
        if not self.studies:
            raise ValueError("Bundle must contain at least one PairedStudyRecord")
        seen: set[str] = set()
        for study in self.studies:
            if study.study_id in seen:
                raise ValueError(f"Duplicate study_id: {study.study_id}")
            seen.add(study.study_id)

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> ReleaseGuardrailBundle:
        if not isinstance(raw, Mapping):
            raise ValueError("Release guardrail bundle must be a JSON object")
        raw_studies = raw.get("studies")
        if not isinstance(raw_studies, list):
            raise ValueError("Bundle 'studies' must be a list")
        return cls(
            schema_version=_require_non_empty_str(raw.get("schema_version"), "schema_version"),
            bundle_id=_require_safe_id(raw.get("bundle_id"), "bundle_id"),
            baseline_version=_require_non_empty_str(raw.get("baseline_version"), "baseline_version"),
            baseline_commit=_require_hex40(raw.get("baseline_commit"), "baseline_commit"),
            candidate_version=_require_non_empty_str(
                raw.get("candidate_version"), "candidate_version"
            ),
            candidate_commit=_require_hex40(raw.get("candidate_commit"), "candidate_commit"),
            candidate_status=_require_non_empty_str(raw.get("candidate_status"), "candidate_status"),
            studies=tuple(PairedStudyRecord.from_mapping(item) for item in raw_studies),
        )


@dataclass(frozen=True)
class StudyStatisticalSummary:
    study_id: str
    benchmark_name: str
    cohort_kind: str
    comparison_axis: str
    evaluated_on_target_versions: bool
    n_paired: int
    failed_or_cancelled_count: int
    mean_delta: float | None
    median_delta: float | None
    sd_delta: float | None
    se_delta: float | None
    ci95_t_critical: float | None
    ci95_low: float | None
    ci95_high: float | None
    wins: int
    ties: int
    losses: int
    sign_test_p_value: float | None
    exploratory_reference_n: int
    mde_at_ref_n_80pct_power: float | None
    required_n_80pct_power: int | None
    underpowered_at_ref_n: bool | None
    control_plane_overhead_all_3d_measured: bool
    control_plane_overhead_under_5pct: bool | None
    max_control_plane_overhead_ratio: float | None
    statistically_positive_uplift: bool
    statistically_negative_regression: bool
    qualifies_for_target_version_external_uplift: bool
    qualifies_for_target_version_d2_under_5pct: bool
    default_path_regression_detected: bool
    billing_usd: str | float
    study_gaps: tuple[str, ...]
    derived_control_wall_overhead_ratio: float | None = None
    telemetry_consistent: bool = True
    cost_telemetry: CompleteCostTelemetry | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "study_id": self.study_id,
            "benchmark_name": self.benchmark_name,
            "cohort_kind": self.cohort_kind,
            "comparison_axis": self.comparison_axis,
            "evaluated_on_target_versions": self.evaluated_on_target_versions,
            "n_paired": self.n_paired,
            "failed_or_cancelled_count": self.failed_or_cancelled_count,
            "mean_delta": None if self.mean_delta is None else round(self.mean_delta, 6),
            "median_delta": None if self.median_delta is None else round(self.median_delta, 6),
            "sd_delta": None if self.sd_delta is None else round(self.sd_delta, 6),
            "se_delta": None if self.se_delta is None else round(self.se_delta, 6),
            "ci95_t_critical": (
                None if self.ci95_t_critical is None else round(self.ci95_t_critical, 6)
            ),
            "ci95_low": None if self.ci95_low is None else round(self.ci95_low, 6),
            "ci95_high": None if self.ci95_high is None else round(self.ci95_high, 6),
            "wins": self.wins,
            "ties": self.ties,
            "losses": self.losses,
            "sign_test_p_value": (
                None if self.sign_test_p_value is None else round(self.sign_test_p_value, 6)
            ),
            "exploratory_reference_n": self.exploratory_reference_n,
            "mde_at_ref_n_80pct_power": (
                None
                if self.mde_at_ref_n_80pct_power is None
                else round(self.mde_at_ref_n_80pct_power, 6)
            ),
            "required_n_80pct_power": self.required_n_80pct_power,
            "underpowered_at_ref_n": self.underpowered_at_ref_n,
            "control_plane_overhead_all_3d_measured": self.control_plane_overhead_all_3d_measured,
            "control_plane_overhead_under_5pct": self.control_plane_overhead_under_5pct,
            "max_control_plane_overhead_ratio": (
                None
                if self.max_control_plane_overhead_ratio is None
                else round(self.max_control_plane_overhead_ratio, 6)
            ),
            "statistically_positive_uplift": self.statistically_positive_uplift,
            "statistically_negative_regression": self.statistically_negative_regression,
            "qualifies_for_target_version_external_uplift": self.qualifies_for_target_version_external_uplift,
            "qualifies_for_target_version_d2_under_5pct": self.qualifies_for_target_version_d2_under_5pct,
            "default_path_regression_detected": self.default_path_regression_detected,
            "billing_usd": self.billing_usd,
            "derived_control_wall_overhead_ratio": (
                None
                if self.derived_control_wall_overhead_ratio is None
                else round(self.derived_control_wall_overhead_ratio, 6)
            ),
            "telemetry_consistent": self.telemetry_consistent,
            "cost_telemetry": (
                None if self.cost_telemetry is None else self.cost_telemetry.to_dict()
            ),
            "study_gaps": list(self.study_gaps),
        }


def summarize_paired_study(study: PairedStudyRecord) -> StudyStatisticalSummary:
    deltas = study.paired_deltas
    n = len(deltas)
    wins = sum(1 for d in deltas if d > 0.0)
    ties = sum(1 for d in deltas if d == 0.0)
    losses = sum(1 for d in deltas if d < 0.0)
    sign_p = _two_sided_sign_test_p_value(wins, losses)

    if n >= 1:
        mean_d: float | None = statistics.mean(deltas)
        median_d: float | None = statistics.median(deltas)
    else:
        mean_d = None
        median_d = None

    if n >= 2:
        sd_d: float | None = statistics.stdev(deltas)
        se_d: float | None = sd_d / math.sqrt(n)
        t_crit: float | None = _student_t_critical_95(n - 1)
        assert mean_d is not None
        ci95_low: float | None = mean_d - t_crit * se_d
        ci95_high: float | None = mean_d + t_crit * se_d
        mde_ref: float | None = _Z_POWER_80_TWO_SIDED_05 * sd_d / math.sqrt(
            study.exploratory_reference_n
        )
        if abs(mean_d) > 1e-12 and sd_d > 0.0:
            req_n: int | None = math.ceil((_Z_POWER_80_TWO_SIDED_05 * sd_d / abs(mean_d)) ** 2)
        else:
            req_n = None
        if sd_d == 0.0:
            underpowered: bool | None = sign_p is None or sign_p >= 0.05
        else:
            underpowered = abs(mean_d) < mde_ref
    else:
        sd_d = None
        se_d = None
        t_crit = None
        ci95_low = None
        ci95_high = None
        mde_ref = None
        req_n = None
        underpowered = True if n > 0 else None

    derived_wall_overhead = (
        study.cost_telemetry.derived_control_wall_overhead_ratio()
        if study.cost_telemetry is not None
        else None
    )
    wall_candidates = [
        r
        for r in (study.control_plane_wall_overhead_ratio, derived_wall_overhead)
        if r is not None
    ]
    effective_wall_overhead = max(wall_candidates) if wall_candidates else None

    overhead_dims = (
        study.control_plane_tool_overhead_ratio,
        study.control_plane_context_overhead_ratio,
        effective_wall_overhead,
    )
    measured_overheads = [r for r in overhead_dims if r is not None]
    all_3d_measured = len(measured_overheads) == 3
    max_overhead = max(measured_overheads) if measured_overheads else None
    if max_overhead is not None and max_overhead >= CONTROL_PLANE_OVERHEAD_MAX_RATIO:
        overhead_under_5pct: bool | None = False
    elif all_3d_measured and max_overhead is not None:
        overhead_under_5pct = True
    else:
        overhead_under_5pct = None

    telemetry_gaps: list[str] = []
    if study.cost_telemetry is not None:
        tel = study.cost_telemetry
        if study.actual_tokens_measured and (
            tel.input_tokens is None
            or tel.output_tokens is None
            or (n > 0 and tel.input_tokens == 0 and tel.output_tokens == 0)
        ):
            telemetry_gaps.append("telemetry_missing_actual_tokens")
        if study.cold_warm_cache_measured and (
            (
                tel.cold_cache_tasks is None
                and tel.warm_cache_tasks is None
                and tel.cache_read_tokens is None
                and tel.cache_write_tokens is None
            )
            or (
                n > 0
                and (tel.cold_cache_tasks or 0) == 0
                and (tel.warm_cache_tasks or 0) == 0
                and (tel.cache_read_tokens or 0) == 0
                and (tel.cache_write_tokens or 0) == 0
            )
        ):
            telemetry_gaps.append("telemetry_missing_cold_warm_cache")
        if study.complete_cost_measured and (
            tel.wall_seconds is None
            or tel.wall_seconds <= 0.0
            or tel.model_and_tool_seconds is None
            or tel.control_seconds is None
            or tel.verification_seconds is None
            or tel.recovery_seconds is None
            or tel.human_intervention_count is None
        ):
            telemetry_gaps.append("telemetry_missing_complete_cost_fields")
    telemetry_consistent = len(telemetry_gaps) == 0

    zero_var_sign_ok = sd_d is not None and (
        sd_d > 0.0 or (sign_p is not None and sign_p < 0.05)
    )
    stat_pos = bool(
        n >= 2
        and mean_d is not None
        and ci95_low is not None
        and mean_d > 0.0
        and ci95_low > 0.0
        and zero_var_sign_ok
    )
    stat_neg = bool(
        n >= 2
        and mean_d is not None
        and ci95_high is not None
        and mean_d < 0.0
        and ci95_high < 0.0
        and zero_var_sign_ok
    )

    gaps: list[str] = []
    if not study.evaluated_on_target_versions:
        gaps.append("historical_version_not_target_pair")
    if n < 2:
        gaps.append("insufficient_paired_samples")
    if not study.task_native_acceptance_measured:
        gaps.append("missing_task_native_acceptance")
    if not study.equal_budget:
        gaps.append("unequal_arm_budgets")
    if not study.cold_warm_cache_measured:
        gaps.append("missing_cold_warm_cache_accounting")
    if not study.actual_tokens_measured:
        gaps.append("missing_actual_token_accounting")
    if not study.complete_cost_measured:
        gaps.append("missing_complete_cost_accounting")
    gaps.extend(telemetry_gaps)
    if overhead_under_5pct is False:
        gaps.append("control_plane_overhead_exceeded_5pct")
    elif overhead_under_5pct is None:
        gaps.append("incomplete_3d_control_plane_overhead")
    if study.default_path_regression_detected:
        gaps.append("default_path_regression_detected")
    if stat_neg:
        gaps.append("statistically_negative_regression")
    if n >= 2 and not stat_pos:
        gaps.append("ci95_not_strictly_positive")

    qualifies_7_2 = bool(
        study.cohort_kind == "external_public_benchmark"
        and study.comparison_axis in ("native_vs_loopx", "v245_vs_candidate")
        and study.evaluated_on_target_versions
        and study.task_native_acceptance_measured
        and study.equal_budget
        and study.cold_warm_cache_measured
        and study.actual_tokens_measured
        and study.complete_cost_measured
        and telemetry_consistent
        and stat_pos
        and not study.default_path_regression_detected
        and not stat_neg
    )
    qualifies_d2 = bool(
        study.cohort_kind == "external_public_benchmark"
        and study.evaluated_on_target_versions
        and n >= 2
        and study.equal_budget
        and study.task_native_acceptance_measured
        and study.cold_warm_cache_measured
        and study.actual_tokens_measured
        and study.complete_cost_measured
        and telemetry_consistent
        and overhead_under_5pct is True
        and not study.default_path_regression_detected
        and not stat_neg
    )

    return StudyStatisticalSummary(
        study_id=study.study_id,
        benchmark_name=study.benchmark_name,
        cohort_kind=study.cohort_kind,
        comparison_axis=study.comparison_axis,
        evaluated_on_target_versions=study.evaluated_on_target_versions,
        n_paired=n,
        failed_or_cancelled_count=study.failed_or_cancelled_count,
        mean_delta=mean_d,
        median_delta=median_d,
        sd_delta=sd_d,
        se_delta=se_d,
        ci95_t_critical=t_crit,
        ci95_low=ci95_low,
        ci95_high=ci95_high,
        wins=wins,
        ties=ties,
        losses=losses,
        sign_test_p_value=sign_p,
        exploratory_reference_n=study.exploratory_reference_n,
        mde_at_ref_n_80pct_power=mde_ref,
        required_n_80pct_power=req_n,
        underpowered_at_ref_n=underpowered,
        control_plane_overhead_all_3d_measured=all_3d_measured,
        control_plane_overhead_under_5pct=overhead_under_5pct,
        max_control_plane_overhead_ratio=max_overhead,
        statistically_positive_uplift=stat_pos,
        statistically_negative_regression=stat_neg,
        qualifies_for_target_version_external_uplift=qualifies_7_2,
        qualifies_for_target_version_d2_under_5pct=qualifies_d2,
        default_path_regression_detected=study.default_path_regression_detected,
        billing_usd=study.billing_usd,
        study_gaps=tuple(gaps),
        derived_control_wall_overhead_ratio=derived_wall_overhead,
        telemetry_consistent=telemetry_consistent,
        cost_telemetry=study.cost_telemetry,
    )


@dataclass(frozen=True)
class ReleaseGuardrailReport:
    schema_version: str
    bundle_id: str
    baseline_version: str
    baseline_commit: str
    candidate_version: str
    candidate_commit: str
    candidate_status: str
    covered_axes_target_version: tuple[str, ...]
    missing_axes_target_version: tuple[str, ...]
    covered_external_benchmarks_target_version: tuple[str, ...]
    covered_real_worksets_target_version: tuple[str, ...]
    qualifying_7_2_benchmarks: tuple[str, ...]
    qualifying_d2_benchmarks: tuple[str, ...]
    total_paired_observations: int
    total_failed_or_cancelled: int
    allowed_for_2_5_release_gate: bool
    allowed_for_7_2_uplift_claim: bool
    allowed_for_d2_under_5pct_control_tax_claim: bool
    release_2_5_blockers: tuple[str, ...]
    battleline_7_2_blockers: tuple[str, ...]
    domain_d2_blockers: tuple[str, ...]
    studies: tuple[StudyStatisticalSummary, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "bundle_id": self.bundle_id,
            "provenance": {
                "baseline_version": self.baseline_version,
                "baseline_commit": self.baseline_commit,
                "candidate_version": self.candidate_version,
                "candidate_commit": self.candidate_commit,
                "candidate_status": self.candidate_status,
            },
            "coverage": {
                "covered_axes_target_version": list(self.covered_axes_target_version),
                "missing_axes_target_version": list(self.missing_axes_target_version),
                "covered_external_benchmarks_target_version": list(
                    self.covered_external_benchmarks_target_version
                ),
                "covered_real_worksets_target_version": list(
                    self.covered_real_worksets_target_version
                ),
                "qualifying_7_2_benchmarks": list(self.qualifying_7_2_benchmarks),
                "qualifying_d2_benchmarks": list(self.qualifying_d2_benchmarks),
                "total_paired_observations": self.total_paired_observations,
                "total_failed_or_cancelled": self.total_failed_or_cancelled,
            },
            "claim_authorizations": {
                "allowed_for_2_5_release_gate": self.allowed_for_2_5_release_gate,
                "allowed_for_7_2_uplift_claim": self.allowed_for_7_2_uplift_claim,
                "allowed_for_d2_under_5pct_control_tax_claim": (
                    self.allowed_for_d2_under_5pct_control_tax_claim
                ),
            },
            "claim_blockers": {
                "release_2_5_blockers": list(self.release_2_5_blockers),
                "battleline_7_2_blockers": list(self.battleline_7_2_blockers),
                "domain_d2_blockers": list(self.domain_d2_blockers),
            },
            "studies": [s.to_dict() for s in self.studies],
        }


def _qualifies_for_target_coverage(
    study: PairedStudyRecord, summary: StudyStatisticalSummary
) -> bool:
    return bool(
        study.evaluated_on_target_versions
        and study.cohort_kind in ("external_public_benchmark", "real_long_horizon_workset")
        and summary.n_paired >= 2
        and study.task_native_acceptance_measured
        and study.equal_budget
        and study.cold_warm_cache_measured
        and study.actual_tokens_measured
        and study.complete_cost_measured
        and summary.telemetry_consistent
    )


def evaluate_release_guardrail(bundle: ReleaseGuardrailBundle) -> ReleaseGuardrailReport:
    summaries = tuple(summarize_paired_study(study) for study in bundle.studies)
    paired_records = tuple(zip(bundle.studies, summaries))
    target_studies = [s for s in summaries if s.evaluated_on_target_versions]
    coverage_qualified = [
        summary for study, summary in paired_records if _qualifies_for_target_coverage(study, summary)
    ]

    covered_axes = tuple(sorted({s.comparison_axis for s in coverage_qualified}))
    missing_axes = tuple(ax for ax in REQUIRED_COMPARISON_AXES if ax not in covered_axes)

    covered_ext = tuple(
        sorted(
            {
                s.benchmark_name
                for s in coverage_qualified
                if s.cohort_kind == "external_public_benchmark"
            }
        )
    )
    covered_real = tuple(
        sorted(
            {
                s.benchmark_name
                for s in coverage_qualified
                if s.cohort_kind == "real_long_horizon_workset"
            }
        )
    )
    qual_7_2 = tuple(
        sorted({s.benchmark_name for s in target_studies if s.qualifies_for_target_version_external_uplift})
    )
    qual_d2 = tuple(
        sorted({s.benchmark_name for s in target_studies if s.qualifies_for_target_version_d2_under_5pct})
    )

    same_commit = bundle.candidate_commit == bundle.baseline_commit
    any_target_regression = any(s.default_path_regression_detected for s in target_studies)
    any_target_stat_neg = any(s.statistically_negative_regression for s in target_studies)
    any_target_overhead_fail = any(
        s.control_plane_overhead_under_5pct is False for s in target_studies
    )

    blockers_7_2: list[str] = []
    if same_commit:
        blockers_7_2.append("candidate_commit_equals_baseline_commit")
    if len(qual_7_2) < MIN_EXTERNAL_PUBLIC_BENCHMARKS:
        blockers_7_2.append(
            f"need_at_least_{MIN_EXTERNAL_PUBLIC_BENCHMARKS}_qualifying_target_version_external_benchmarks:"
            f"have_{len(qual_7_2)}"
        )
    if any_target_regression:
        blockers_7_2.append("target_version_default_path_regression_detected")
    if any_target_stat_neg:
        blockers_7_2.append("target_version_statistically_negative_regression")

    blockers_d2: list[str] = []
    if same_commit:
        blockers_d2.append("candidate_commit_equals_baseline_commit")
    if len(qual_d2) < 1:
        blockers_d2.append("missing_target_version_external_end_to_end_under_5pct_3d_overhead_proof")
    if any_target_overhead_fail:
        blockers_d2.append("target_version_study_exceeded_5pct_control_plane_overhead")
    if any_target_regression:
        blockers_d2.append("target_version_default_path_regression_detected")
    if any_target_stat_neg:
        blockers_d2.append("target_version_statistically_negative_regression")

    allowed_7_2 = len(blockers_7_2) == 0
    allowed_d2 = len(blockers_d2) == 0

    blockers_2_5: list[str] = []
    if bundle.candidate_status != "frozen_rc":
        blockers_2_5.append(f"candidate_not_frozen_rc:{bundle.candidate_status}")
    if same_commit:
        blockers_2_5.append("candidate_commit_equals_baseline_commit")
    for ax in missing_axes:
        blockers_2_5.append(f"missing_target_version_axis:{ax}")
    if len(covered_ext) < MIN_EXTERNAL_PUBLIC_BENCHMARKS:
        blockers_2_5.append(
            f"insufficient_target_version_external_benchmarks:have_{len(covered_ext)}_need_{MIN_EXTERNAL_PUBLIC_BENCHMARKS}"
        )
    if len(covered_real) < MIN_REAL_LONG_HORIZON_WORKSETS:
        blockers_2_5.append(
            f"insufficient_target_version_real_worksets:have_{len(covered_real)}_need_{MIN_REAL_LONG_HORIZON_WORKSETS}"
        )
    if not allowed_7_2:
        blockers_2_5.append("battleline_7_2_uplift_not_established")
    if not allowed_d2:
        blockers_2_5.append("domain_d2_under_5pct_control_tax_not_established")
    if any_target_regression:
        blockers_2_5.append("target_version_default_path_regression_detected")
    if any_target_stat_neg:
        blockers_2_5.append("target_version_statistically_negative_regression")

    allowed_2_5 = len(blockers_2_5) == 0

    return ReleaseGuardrailReport(
        schema_version=RELEASE_GUARDRAIL_SCHEMA_VERSION,
        bundle_id=bundle.bundle_id,
        baseline_version=bundle.baseline_version,
        baseline_commit=bundle.baseline_commit,
        candidate_version=bundle.candidate_version,
        candidate_commit=bundle.candidate_commit,
        candidate_status=bundle.candidate_status,
        covered_axes_target_version=covered_axes,
        missing_axes_target_version=missing_axes,
        covered_external_benchmarks_target_version=covered_ext,
        covered_real_worksets_target_version=covered_real,
        qualifying_7_2_benchmarks=qual_7_2,
        qualifying_d2_benchmarks=qual_d2,
        total_paired_observations=sum(s.n_paired for s in summaries),
        total_failed_or_cancelled=sum(s.failed_or_cancelled_count for s in summaries),
        allowed_for_2_5_release_gate=allowed_2_5,
        allowed_for_7_2_uplift_claim=allowed_7_2,
        allowed_for_d2_under_5pct_control_tax_claim=allowed_d2,
        release_2_5_blockers=tuple(blockers_2_5),
        battleline_7_2_blockers=tuple(blockers_7_2),
        domain_d2_blockers=tuple(blockers_d2),
        studies=summaries,
    )


def _fmt_opt(value: float | None, digits: int = 4) -> str:
    return "n/a" if value is None else f"{value:.{digits}f}"


def render_release_guardrail_markdown(report: ReleaseGuardrailReport) -> str:
    lines = [
        f"# Release Guardrail Paired-Benchmark Evaluation: `{report.bundle_id}`",
        "",
        f"- **Baseline**: `{report.baseline_version}` (`{report.baseline_commit[:12]}`)",
        f"- **Candidate**: `{report.candidate_version}` (`{report.candidate_commit[:12]}`, status=`{report.candidate_status}`)",
        f"- **2.5 Release Gate**: `{'PASS' if report.allowed_for_2_5_release_gate else 'BLOCKED'}`",
        f"- **7.2 External Uplift Claim**: `{'ALLOWED' if report.allowed_for_7_2_uplift_claim else 'BLOCKED'}`",
        f"- **D2 (<5% Control-Tax) Claim**: `{'ALLOWED' if report.allowed_for_d2_under_5pct_control_tax_claim else 'BLOCKED'}`",
        f"- **Observations**: `{report.total_paired_observations}` paired, `{report.total_failed_or_cancelled}` failed/cancelled preserved",
        "",
        "## Studies",
        "",
        "| Study | Benchmark | Cohort | Axis | Target Ver | n | Mean Δ | 95% CI | W/T/L | MDE(ref) | 3D <5% | Gaps |",
        "|---|---|---|---|---|---:|---:|---|---|---:|---|---|",
    ]
    for s in report.studies:
        ci_str = (
            "n/a"
            if s.ci95_low is None or s.ci95_high is None
            else f"[{s.ci95_low:+.4f}, {s.ci95_high:+.4f}]"
        )
        gaps_str = ", ".join(s.study_gaps) if s.study_gaps else "none"
        lines.append(
            f"| `{s.study_id}` | `{s.benchmark_name}` | `{s.cohort_kind}` | `{s.comparison_axis}` | "
            f"`{s.evaluated_on_target_versions}` | {s.n_paired} | {_fmt_opt(s.mean_delta)} | "
            f"{ci_str} | {s.wins}/{s.ties}/{s.losses} | {_fmt_opt(s.mde_at_ref_n_80pct_power)} | "
            f"`{s.control_plane_overhead_under_5pct}` | `{gaps_str}` |"
        )
    telemetry_rows = [s for s in report.studies if s.cost_telemetry is not None]
    if telemetry_rows:
        lines.extend(
            [
                "",
                "## Complete Cost & Telemetry",
                "",
                "| Study | In/Out Tokens | Cache R/W Tokens | Cold/Warm Tasks | Model+Tool / Ctrl / Verify / Rec / Wall (s) | Human | Derived Ctrl/Wall |",
                "|---|---|---|---|---|---:|---:|",
            ]
        )
        for s in telemetry_rows:
            tel = s.cost_telemetry
            assert tel is not None
            io_str = f"{tel.input_tokens if tel.input_tokens is not None else 'n/a'}/{tel.output_tokens if tel.output_tokens is not None else 'n/a'}"
            cache_str = f"{tel.cache_read_tokens if tel.cache_read_tokens is not None else 'n/a'}/{tel.cache_write_tokens if tel.cache_write_tokens is not None else 'n/a'}"
            cw_str = f"{tel.cold_cache_tasks if tel.cold_cache_tasks is not None else 'n/a'}/{tel.warm_cache_tasks if tel.warm_cache_tasks is not None else 'n/a'}"
            sec_str = " / ".join(
                _fmt_opt(v, 1)
                for v in (
                    tel.model_and_tool_seconds,
                    tel.control_seconds,
                    tel.verification_seconds,
                    tel.recovery_seconds,
                    tel.wall_seconds,
                )
            )
            human_str = "n/a" if tel.human_intervention_count is None else str(tel.human_intervention_count)
            derived_str = (
                "n/a"
                if s.derived_control_wall_overhead_ratio is None
                else f"{s.derived_control_wall_overhead_ratio * 100.0:.2f}%"
            )
            lines.append(
                f"| `{s.study_id}` | `{io_str}` | `{cache_str}` | `{cw_str}` | `{sec_str}` | {human_str} | `{derived_str}` |"
            )
    if report.release_2_5_blockers or report.battleline_7_2_blockers or report.domain_d2_blockers:
        lines.extend(["", "## Claim Blockers", ""])
        for label, items in (
            ("2.5 release gate", report.release_2_5_blockers),
            ("7.2 external uplift", report.battleline_7_2_blockers),
            ("D2 <5% control-tax", report.domain_d2_blockers),
        ):
            lines.append(f"- **{label}**: `{', '.join(items) if items else 'none'}`")
    return "\n".join(lines).rstrip() + "\n"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Evaluate a paired-benchmark study bundle against LoopX 2.5 release guardrails, "
            "7.2 external uplift, and D2 <5% control-tax claim gates."
        )
    )
    parser.add_argument("--input", type=Path, required=True, help="Input bundle JSON path.")
    parser.add_argument("--format", choices=("json", "markdown"), default="json")
    parser.add_argument(
        "--fail-on-blocked",
        action="store_true",
        help="Exit with code 2 when allowed_for_2_5_release_gate is False.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    raw = json.loads(args.input.read_text(encoding="utf-8"))
    bundle = ReleaseGuardrailBundle.from_mapping(raw)
    report = evaluate_release_guardrail(bundle)
    if args.format == "markdown":
        sys.stdout.write(render_release_guardrail_markdown(report))
    else:
        sys.stdout.write(
            json.dumps(report.to_dict(), indent=2, sort_keys=True, allow_nan=False) + "\n"
        )
    if args.fail_on_blocked and not report.allowed_for_2_5_release_gate:
        return 2
    return 0


__all__ = [
    "ALLOWED_CANDIDATE_STATUSES",
    "ALLOWED_COHORT_KINDS",
    "CONTROL_PLANE_OVERHEAD_MAX_RATIO",
    "DEFAULT_EXPLORATORY_REFERENCE_N",
    "MIN_EXTERNAL_PUBLIC_BENCHMARKS",
    "MIN_REAL_LONG_HORIZON_WORKSETS",
    "RELEASE_GUARDRAIL_SCHEMA_VERSION",
    "REQUIRED_COMPARISON_AXES",
    "CompleteCostTelemetry",
    "PairedStudyRecord",
    "ReleaseGuardrailBundle",
    "ReleaseGuardrailReport",
    "StudyStatisticalSummary",
    "evaluate_release_guardrail",
    "main",
    "render_release_guardrail_markdown",
    "summarize_paired_study",
]


if __name__ == "__main__":
    raise SystemExit(main())
