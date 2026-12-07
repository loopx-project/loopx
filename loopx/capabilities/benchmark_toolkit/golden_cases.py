"""Provider-neutral cross-benchmark Golden Cases curation and selection contracts.

Golden Cases maintain a public-safe, multi-benchmark portfolio of discriminating
tasks, regression sentinels, capability probes, and fast gates. Selection and
curation projections have no runner, launch, or score authority: they distill
observed experiment-board signal and enforce anti-cherry-picking balance when
planning diversified waves.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from ...authority import validate_public_safe_text
from .experiment_board import (
    _reject_unknown_fields,
    _timestamp,
    benchmark_run_status_is_terminal,
    build_benchmark_experiment_board,
)
from .experiment_identity import experiment_token_text as _token
from .study_projection import _bounded_text, _sorted_value_counts

Payload = dict[str, Any]
PayloadView = Mapping[str, Any]

BENCHMARK_GOLDEN_CASES_CATALOG_SCHEMA_VERSION = "benchmark_golden_cases_catalog_v0"
BENCHMARK_GOLDEN_CASES_CURATION_SCHEMA_VERSION = "benchmark_golden_cases_curation_v0"
BENCHMARK_GOLDEN_CASES_SELECTION_SCHEMA_VERSION = "benchmark_golden_cases_selection_v0"

_BUDGET_TIERS_ORDERED = ("smoke", "short", "medium", "long_horizon")
_BUDGET_TIERS = set(_BUDGET_TIERS_ORDERED)
_SELECTION_ROLES = {
    "uplift_discriminator",
    "regression_sentinel",
    "capability_probe",
    "fast_gate",
}
_HISTORICAL_BASIS_STATUSES = {"empirical", "exploratory", "seeded"}
_OUTCOME_PATTERNS = {
    "positive_lift",
    "mixed_or_neutral",
    "regression_or_churn",
    "untested_probe",
}


def _require_mapping(value: object, *, allowed: set[str], field: str) -> PayloadView:
    if not isinstance(value, Mapping):
        raise TypeError(f"{field} must be an object")
    _reject_unknown_fields(value, allowed=allowed, field=field)
    if set(value) != allowed:
        raise ValueError(f"{field} requires: {', '.join(sorted(allowed))}")
    return value


def _safe_text(value: object, *, field: str, limit: int = 600) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{field} must be a string")
    text = _bounded_text(value, field=field, limit=limit)
    validate_public_safe_text(field, text)
    return text


def _string_token(value: object, *, field: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{field} must be a string")
    return _token(value, field=field)


def _choice(value: object, choices: set[str], *, field: str) -> str:
    if not isinstance(value, str) or value not in choices:
        raise ValueError(f"{field} must be one of {', '.join(sorted(choices))}")
    return value


def _non_negative_int(value: object, *, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{field} must be a non-negative integer")
    return value


def _positive_int(value: object, *, field: str, maximum: int = 128) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
        raise ValueError(f"{field} must be an integer between 1 and {maximum}")
    return value


def _normalize_case_entry(raw: object, *, index: int) -> Payload:
    prefix = f"cases[{index}]"
    entry = _require_mapping(
        raw,
        allowed={
            "benchmark_id",
            "case_id",
            "domain_axis",
            "selection_role",
            "budget_tiers",
            "harness_signal_axes",
            "primary_metric",
            "rationale",
            "historical_basis",
        },
        field=prefix,
    )
    benchmark_id = _string_token(entry["benchmark_id"], field=f"{prefix}.benchmark_id")
    case_id = _string_token(entry["case_id"], field=f"{prefix}.case_id")
    domain_axis = _string_token(entry["domain_axis"], field=f"{prefix}.domain_axis")
    role = _choice(
        entry["selection_role"], _SELECTION_ROLES, field=f"{prefix}.selection_role"
    )

    raw_tiers = entry["budget_tiers"]
    if not isinstance(raw_tiers, list) or not 1 <= len(raw_tiers) <= len(_BUDGET_TIERS_ORDERED):
        raise ValueError(f"{prefix}.budget_tiers requires 1 to 4 tiers")
    tier_set = {
        _choice(item, _BUDGET_TIERS, field=f"{prefix}.budget_tiers")
        for item in raw_tiers
    }
    if len(tier_set) != len(raw_tiers):
        raise ValueError(f"{prefix}.budget_tiers must not contain duplicates")
    budget_tiers = [tier for tier in _BUDGET_TIERS_ORDERED if tier in tier_set]

    raw_signals = entry["harness_signal_axes"]
    if not isinstance(raw_signals, list) or not 1 <= len(raw_signals) <= 8:
        raise ValueError(f"{prefix}.harness_signal_axes requires 1 to 8 tokens")
    signals = [
        _string_token(item, field=f"{prefix}.harness_signal_axes")
        for item in raw_signals
    ]
    if len(set(signals)) != len(signals):
        raise ValueError(f"{prefix}.harness_signal_axes must not contain duplicates")

    metric_raw = _require_mapping(
        entry["primary_metric"],
        allowed={"name", "unit", "higher_is_better"},
        field=f"{prefix}.primary_metric",
    )
    higher_is_better = metric_raw["higher_is_better"]
    if not isinstance(higher_is_better, bool):
        raise TypeError(f"{prefix}.primary_metric.higher_is_better must be a boolean")
    primary_metric: Payload = {
        "name": _string_token(metric_raw["name"], field=f"{prefix}.primary_metric.name"),
        "unit": _safe_text(
            metric_raw["unit"], field=f"{prefix}.primary_metric.unit", limit=64
        ),
        "higher_is_better": higher_is_better,
    }

    basis_raw = _require_mapping(
        entry["historical_basis"],
        allowed={
            "status",
            "run_count",
            "matched_pair_count",
            "observed_outcome_pattern",
            "summary",
            "limitations",
            "evidence_refs",
        },
        field=f"{prefix}.historical_basis",
    )
    basis_status = _choice(
        basis_raw["status"],
        _HISTORICAL_BASIS_STATUSES,
        field=f"{prefix}.historical_basis.status",
    )
    run_count = _non_negative_int(
        basis_raw["run_count"], field=f"{prefix}.historical_basis.run_count"
    )
    matched_pair_count = _non_negative_int(
        basis_raw["matched_pair_count"],
        field=f"{prefix}.historical_basis.matched_pair_count",
    )
    pattern = _choice(
        basis_raw["observed_outcome_pattern"],
        _OUTCOME_PATTERNS,
        field=f"{prefix}.historical_basis.observed_outcome_pattern",
    )
    if matched_pair_count > run_count:
        raise ValueError(f"{prefix}.historical_basis.matched_pair_count cannot exceed run_count")
    if basis_status == "seeded":
        if run_count != 0 or matched_pair_count != 0 or pattern != "untested_probe":
            raise ValueError(
                f"{prefix}.historical_basis seeded status requires zero runs/pairs and untested_probe"
            )
    elif run_count == 0:
        raise ValueError(
            f"{prefix}.historical_basis {basis_status} status requires run_count >= 1"
        )
    if role == "regression_sentinel" and basis_status == "empirical" and pattern == "positive_lift":
        raise ValueError(
            f"{prefix} empirical regression_sentinel cannot claim positive_lift without regression/mixed disclosure"
        )

    raw_refs = basis_raw["evidence_refs"]
    if not isinstance(raw_refs, list) or not 1 <= len(raw_refs) <= 8:
        raise ValueError(f"{prefix}.historical_basis.evidence_refs requires 1 to 8 items")
    evidence_refs = [
        _safe_text(ref, field=f"{prefix}.historical_basis.evidence_refs", limit=160)
        for ref in raw_refs
    ]

    return {
        "benchmark_id": benchmark_id,
        "case_id": case_id,
        "case_key": f"{benchmark_id}:{case_id}",
        "domain_axis": domain_axis,
        "selection_role": role,
        "budget_tiers": budget_tiers,
        "harness_signal_axes": sorted(signals),
        "primary_metric": primary_metric,
        "rationale": _safe_text(entry["rationale"], field=f"{prefix}.rationale"),
        "historical_basis": {
            "status": basis_status,
            "run_count": run_count,
            "matched_pair_count": matched_pair_count,
            "observed_outcome_pattern": pattern,
            "summary": _safe_text(
                basis_raw["summary"], field=f"{prefix}.historical_basis.summary"
            ),
            "limitations": _safe_text(
                basis_raw["limitations"], field=f"{prefix}.historical_basis.limitations"
            ),
            "evidence_refs": evidence_refs,
        },
    }


def normalize_benchmark_golden_cases_catalog(
    payload: PayloadView,
    *,
    require_balanced: bool = False,
) -> Payload:
    """Validate and normalize a cross-benchmark Golden Cases catalog."""
    doc = _require_mapping(
        payload,
        allowed={
            "schema_version",
            "catalog_id",
            "version",
            "updated_at",
            "title",
            "selection_policy",
            "privacy_classification",
            "producer_redaction_attested",
            "cases",
        },
        field="golden cases catalog",
    )
    if doc["schema_version"] != BENCHMARK_GOLDEN_CASES_CATALOG_SCHEMA_VERSION:
        raise ValueError("golden cases catalog schema mismatch")
    if (
        doc["privacy_classification"] != "public_safe"
        or doc["producer_redaction_attested"] is not True
    ):
        raise ValueError("golden cases catalog requires public_safe redaction attestation")
    raw_cases = doc["cases"]
    if not isinstance(raw_cases, list) or not 1 <= len(raw_cases) <= 128:
        raise ValueError("golden cases catalog requires 1 to 128 cases")

    cases = [_normalize_case_entry(item, index=idx) for idx, item in enumerate(raw_cases)]
    seen_keys: set[tuple[str, str]] = set()
    for item in cases:
        key = (str(item["benchmark_id"]), str(item["case_id"]))
        if key in seen_keys:
            raise ValueError(f"duplicate golden case identity: {key[0]}:{key[1]}")
        seen_keys.add(key)
    cases.sort(key=lambda item: (str(item["benchmark_id"]), str(item["case_id"])))

    benchmarks = sorted({str(item["benchmark_id"]) for item in cases})
    domains = sorted({str(item["domain_axis"]) for item in cases})
    role_counts = {
        role: sum(1 for item in cases if item["selection_role"] == role)
        for role in sorted(_SELECTION_ROLES)
    }
    tier_counts = {
        tier: sum(
            1
            for item in cases
            if isinstance(item["budget_tiers"], list) and tier in item["budget_tiers"]
        )
        for tier in _BUDGET_TIERS_ORDERED
    }
    signal_counts = _sorted_value_counts(
        axis
        for item in cases
        if isinstance(item["harness_signal_axes"], list)
        for axis in item["harness_signal_axes"]
        if isinstance(axis, str)
    )
    balanced = (
        len(benchmarks) >= 2
        and role_counts["uplift_discriminator"] >= 1
        and role_counts["regression_sentinel"] >= 1
    )
    if require_balanced and not balanced:
        raise ValueError(
            "balanced golden cases catalog requires >=2 benchmarks, "
            ">=1 uplift_discriminator, and >=1 regression_sentinel"
        )

    return {
        "ok": True,
        "schema_version": BENCHMARK_GOLDEN_CASES_CATALOG_SCHEMA_VERSION,
        "catalog_id": _string_token(doc["catalog_id"], field="catalog_id"),
        "version": _positive_int(doc["version"], field="version", maximum=10000),
        "updated_at": _timestamp(doc["updated_at"], field="updated_at"),
        "title": _safe_text(doc["title"], field="title", limit=200),
        "selection_policy": _safe_text(
            doc["selection_policy"], field="selection_policy", limit=600
        ),
        "privacy_classification": "public_safe",
        "producer_redaction_attested": True,
        "cases": cases,
        "summary": {
            "case_count": len(cases),
            "benchmark_count": len(benchmarks),
            "benchmarks": benchmarks,
            "domain_count": len(domains),
            "domains": domains,
            "role_counts": role_counts,
            "budget_tier_counts": tier_counts,
            "signal_axis_counts": signal_counts,
            "anti_cherry_pick_balanced": balanced,
        },
        "score_authority": False,
        "write_performed": False,
        "external_write_performed": False,
        "network_access_performed": False,
    }


def _primary_score_from_row(row: PayloadView) -> float | None:
    if row.get("status") != "completed":
        return None
    primary_name = row.get("primary_metric")
    metrics = row.get("metrics")
    if not isinstance(primary_name, str) or not isinstance(metrics, Mapping):
        return None
    entry = metrics.get(primary_name)
    if not isinstance(entry, Mapping):
        return None
    val = entry.get("value")
    if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val)):
        return float(val)
    return None


@dataclass
class _CaseStats:
    total_runs: int = 0
    planned_runs: int = 0
    running_runs: int = 0
    terminal_runs: int = 0
    completed_runs: int = 0
    runner_invalid_runs: int = 0
    cancelled_runs: int = 0
    score_countable_runs: int = 0
    insight_count: int = 0
    scores: list[float] = field(default_factory=list)
    matched_pair_countable_count: int = 0
    improved_pairs: int = 0
    flat_pairs: int = 0
    regressed_pairs: int = 0


def build_benchmark_golden_cases_curation(
    rows: Iterable[PayloadView],
    *,
    catalog: PayloadView | None = None,
    min_runs: int = 1,
    concentration_share_warn: float = 0.30,
) -> Payload:
    """Distill cross-benchmark case signal, concentration, and role drift from board rows."""
    min_runs_norm = _positive_int(min_runs, field="min_runs", maximum=10000)
    if not 0.05 <= concentration_share_warn <= 1.0:
        raise ValueError("concentration_share_warn must be between 0.05 and 1.0")
    normalized_catalog = (
        normalize_benchmark_golden_cases_catalog(catalog)
        if catalog is not None
        else None
    )
    catalog_by_key: dict[tuple[str, str], PayloadView] = {}
    if normalized_catalog is not None and isinstance(normalized_catalog["cases"], list):
        for item in normalized_catalog["cases"]:
            if isinstance(item, Mapping):
                catalog_by_key[(str(item["benchmark_id"]), str(item["case_id"]))] = item

    board = build_benchmark_experiment_board(rows)
    board_runs = board["runs"] if isinstance(board["runs"], list) else []
    comparisons = board["comparisons"] if isinstance(board["comparisons"], list) else []
    total_board_runs = len(board_runs)

    stats_by_key: dict[tuple[str, str], _CaseStats] = {}
    for raw_row in board_runs:
        if not isinstance(raw_row, Mapping):
            continue
        key = (str(raw_row["benchmark_id"]), str(raw_row["case_id"]))
        bucket = stats_by_key.setdefault(key, _CaseStats())
        bucket.total_runs += 1
        row_status = raw_row.get("status")
        if row_status == "planned":
            bucket.planned_runs += 1
        elif row_status == "running":
            bucket.running_runs += 1
        if benchmark_run_status_is_terminal(row_status):
            bucket.terminal_runs += 1
        if row_status == "completed":
            bucket.completed_runs += 1
        elif row_status == "runner_invalid":
            bucket.runner_invalid_runs += 1
        elif row_status == "cancelled":
            bucket.cancelled_runs += 1
        countability = raw_row.get("countability")
        if isinstance(countability, Mapping) and countability.get("score_countable") is True:
            bucket.score_countable_runs += 1
        insight = raw_row.get("insight")
        if isinstance(insight, Mapping) and insight.get("status") == "complete":
            bucket.insight_count += 1
        score = _primary_score_from_row(raw_row)
        if score is not None:
            bucket.scores.append(score)

    for comp in comparisons:
        if (
            not isinstance(comp, Mapping)
            or comp.get("matched_pair_countable") is not True
            or comp.get("claim_scope") != "matched_study"
            or comp.get("candidate_arm_role") not in {"control", "treatment"}
        ):
            continue
        key = (str(comp["benchmark_id"]), str(comp["case_id"]))
        bucket_opt = stats_by_key.get(key)
        if bucket_opt is None:
            continue
        bucket_opt.matched_pair_countable_count += 1
        primary_name = str(comp.get("primary_metric") or "")
        deltas = comp.get("metric_deltas")
        primary_delta = deltas.get(primary_name) if isinstance(deltas, Mapping) else None
        direction = primary_delta.get("direction") if isinstance(primary_delta, Mapping) else None
        if direction == "improved":
            bucket_opt.improved_pairs += 1
        elif direction == "regressed":
            bucket_opt.regressed_pairs += 1
        elif direction == "flat":
            bucket_opt.flat_pairs += 1

    observed_cases: list[Payload] = []
    overconcentrated_cases: list[Payload] = []
    uncovered_board_cases: list[Payload] = []
    role_mismatches: list[Payload] = []

    for key in sorted(stats_by_key):
        bucket = stats_by_key[key]
        total_runs = bucket.total_runs
        if total_runs < min_runs_norm:
            continue
        terminal_runs = bucket.terminal_runs
        completed_runs = bucket.completed_runs
        scores = bucket.scores
        improved = bucket.improved_pairs
        regressed = bucket.regressed_pairs
        flat = bucket.flat_pairs
        matched_pairs = bucket.matched_pair_countable_count
        insight_count = bucket.insight_count

        suggested_role = (
            "regression_sentinel"
            if regressed > 0
            else "uplift_discriminator"
            if improved > 0
            else "capability_probe"
        )
        run_share = round(total_runs / total_board_runs, 4) if total_board_runs > 0 else 0.0
        overconcentrated = total_board_runs >= 6 and run_share >= concentration_share_warn
        cat_entry = catalog_by_key.get(key)
        catalog_role = str(cat_entry["selection_role"]) if cat_entry is not None else None

        record: Payload = {
            "benchmark_id": key[0],
            "case_id": key[1],
            "case_key": f"{key[0]}:{key[1]}",
            "total_runs": total_runs,
            "planned_runs": bucket.planned_runs,
            "running_runs": bucket.running_runs,
            "run_share": run_share,
            "overconcentrated": overconcentrated,
            "terminal_runs": terminal_runs,
            "completed_runs": completed_runs,
            "runner_invalid_runs": bucket.runner_invalid_runs,
            "cancelled_runs": bucket.cancelled_runs,
            "runner_completion_rate": (
                round(completed_runs / terminal_runs, 4) if terminal_runs > 0 else None
            ),
            "score_countable_runs": bucket.score_countable_runs,
            "insight_count": insight_count,
            "observed_min_score": min(scores) if scores else None,
            "observed_max_score": max(scores) if scores else None,
            "score_span": (max(scores) - min(scores)) if len(scores) >= 2 else None,
            "matched_pair_countable_count": matched_pairs,
            "improved_pairs": improved,
            "flat_pairs": flat,
            "regressed_pairs": regressed,
            "suggested_role": suggested_role,
            "in_catalog": cat_entry is not None,
            "catalog_role": catalog_role,
        }
        observed_cases.append(record)
        if overconcentrated:
            overconcentrated_cases.append(
                {
                    "case_key": record["case_key"],
                    "total_runs": total_runs,
                    "run_share": run_share,
                }
            )
        if normalized_catalog is not None and cat_entry is None:
            uncovered_board_cases.append(record)
        if catalog_role == "uplift_discriminator" and regressed > improved:
            role_mismatches.append(
                {
                    "case_key": record["case_key"],
                    "catalog_role": catalog_role,
                    "suggested_role": "regression_sentinel",
                    "improved_pairs": improved,
                    "regressed_pairs": regressed,
                }
            )

    uncovered_board_cases.sort(
        key=lambda item: (
            -int(item["matched_pair_countable_count"]),
            -int(item["insight_count"]),
            -int(item["completed_runs"]),
            str(item["case_key"]),
        )
    )
    untested_catalog_cases: list[Payload] = []
    for key, item in sorted(catalog_by_key.items()):
        cat_stats = stats_by_key.get(key)
        if cat_stats is not None and (
            cat_stats.completed_runs > 0 or cat_stats.score_countable_runs > 0
        ):
            continue
        untested_catalog_cases.append(
            {
                "benchmark_id": str(item["benchmark_id"]),
                "case_id": str(item["case_id"]),
                "case_key": str(item["case_key"]),
                "domain_axis": str(item["domain_axis"]),
                "selection_role": str(item["selection_role"]),
                "budget_tiers": item["budget_tiers"],
                "total_runs": cat_stats.total_runs if cat_stats is not None else 0,
                "planned_runs": cat_stats.planned_runs if cat_stats is not None else 0,
                "running_runs": cat_stats.running_runs if cat_stats is not None else 0,
                "terminal_runs": cat_stats.terminal_runs if cat_stats is not None else 0,
                "completed_runs": cat_stats.completed_runs if cat_stats is not None else 0,
                "runner_invalid_runs": (
                    cat_stats.runner_invalid_runs if cat_stats is not None else 0
                ),
                "cancelled_runs": cat_stats.cancelled_runs if cat_stats is not None else 0,
                "score_countable_runs": (
                    cat_stats.score_countable_runs if cat_stats is not None else 0
                ),
            }
        )

    return {
        "ok": True,
        "schema_version": BENCHMARK_GOLDEN_CASES_CURATION_SCHEMA_VERSION,
        "total_board_runs": total_board_runs,
        "observed_case_count": len(observed_cases),
        "observed_benchmark_count": len({str(c["benchmark_id"]) for c in observed_cases}),
        "observed_cases": observed_cases,
        "overconcentrated_cases": overconcentrated_cases,
        "uncovered_board_cases": uncovered_board_cases,
        "untested_catalog_cases": untested_catalog_cases,
        "role_mismatches": role_mismatches,
        "curation_guidance": {
            "anti_cherry_picking_rule": (
                "Retain regression_sentinel cases where treatment arms regressed or churned; "
                "never curate Golden Cases by positive lift alone."
            ),
            "diversification_warning": (
                "Rebalance upcoming admissions toward untested or lower-share benchmarks."
                if overconcentrated_cases
                else "Observed run share is within the concentration threshold."
            ),
        },
        "score_authority": False,
        "write_performed": False,
        "external_write_performed": False,
        "network_access_performed": False,
    }


def _parse_case_key_filter(values: Sequence[str] | None) -> set[str]:
    if not values:
        return set()
    parsed: set[str] = set()
    for raw in values:
        if not isinstance(raw, str) or ":" not in raw:
            raise ValueError("exclude_cases entries must use '<benchmark_id>:<case_id>'")
        bench, case = raw.split(":", 1)
        parsed.add(f"{_string_token(bench, field='benchmark_id')}:{_string_token(case, field='case_id')}")
    return parsed


def select_benchmark_golden_cases(
    catalog: PayloadView,
    *,
    rows: Iterable[PayloadView] | None = None,
    budget_tier: str | None = None,
    max_cases: int = 6,
    benchmark_ids: Sequence[str] | None = None,
    domain_axes: Sequence[str] | None = None,
    signal_axes: Sequence[str] | None = None,
    include_roles: Sequence[str] | None = None,
    exclude_cases: Sequence[str] | None = None,
    prefer_underexplored: bool = True,
    allow_unbalanced_diagnostic: bool = False,
) -> Payload:
    """Select a diversified, anti-cherry-picked cross-benchmark subset of Golden Cases."""
    normalized = normalize_benchmark_golden_cases_catalog(catalog)
    limit = _positive_int(max_cases, field="max_cases", maximum=64)
    tier_filter = (
        _choice(budget_tier, _BUDGET_TIERS, field="budget_tier")
        if budget_tier is not None
        else None
    )
    bench_filter = (
        {_string_token(b, field="benchmark_id") for b in benchmark_ids}
        if benchmark_ids
        else None
    )
    domain_filter = (
        {_string_token(d, field="domain_axis") for d in domain_axes}
        if domain_axes
        else None
    )
    signal_filter = (
        {_string_token(s, field="signal_axis") for s in signal_axes}
        if signal_axes
        else None
    )
    role_filter = (
        {_choice(r, _SELECTION_ROLES, field="include_role") for r in include_roles}
        if include_roles
        else None
    )
    excluded = _parse_case_key_filter(exclude_cases)

    board_counts: dict[str, int] = {}
    board_completed_counts: dict[str, int] = {}
    board_planned_counts: dict[str, int] = {}
    board_running_counts: dict[str, int] = {}
    if rows is not None:
        board = build_benchmark_experiment_board(rows)
        for raw_row in board["runs"] if isinstance(board["runs"], list) else []:
            if isinstance(raw_row, Mapping):
                ck = f"{raw_row['benchmark_id']}:{raw_row['case_id']}"
                board_counts[ck] = board_counts.get(ck, 0) + 1
                row_status = raw_row.get("status")
                countability = raw_row.get("countability")
                is_evaluated = row_status == "completed" or (
                    isinstance(countability, Mapping)
                    and countability.get("score_countable") is True
                )
                if is_evaluated:
                    board_completed_counts[ck] = board_completed_counts.get(ck, 0) + 1
                elif row_status == "planned":
                    board_planned_counts[ck] = board_planned_counts.get(ck, 0) + 1
                elif row_status == "running":
                    board_running_counts[ck] = board_running_counts.get(ck, 0) + 1

    all_cases = [
        item
        for item in (normalized["cases"] if isinstance(normalized["cases"], list) else [])
        if isinstance(item, Mapping)
    ]
    pool: list[PayloadView] = []
    for item in all_cases:
        if str(item["case_key"]) in excluded:
            continue
        if tier_filter is not None and tier_filter not in (
            item["budget_tiers"] if isinstance(item["budget_tiers"], list) else []
        ):
            continue
        if bench_filter is not None and str(item["benchmark_id"]) not in bench_filter:
            continue
        if domain_filter is not None and str(item["domain_axis"]) not in domain_filter:
            continue
        if role_filter is not None and str(item["selection_role"]) not in role_filter:
            continue
        signals = set(
            str(s)
            for s in (
                item["harness_signal_axes"]
                if isinstance(item["harness_signal_axes"], list)
                else []
            )
        )
        if signal_filter is not None and not (signals & signal_filter):
            continue
        pool.append(item)

    if not pool:
        raise ValueError("no golden cases matched the requested selection filters")

    require_sentinel = not allow_unbalanced_diagnostic and limit >= 2 and tier_filter != "smoke"
    if require_sentinel:
        has_sentinel = any(item["selection_role"] == "regression_sentinel" for item in pool)
        has_probe_or_lift = any(
            item["selection_role"] in {"uplift_discriminator", "capability_probe"}
            for item in pool
        )
        if not (has_sentinel and has_probe_or_lift):
            raise ValueError(
                "balanced selection with max_cases >= 2 requires at least one regression_sentinel "
                "and one uplift_discriminator/capability_probe in the candidate pool; widen filters "
                "or pass allow_unbalanced_diagnostic=True for a diagnostic-only slice"
            )

    seen_benchmarks: set[str] = set()
    seen_domains: set[str] = set()
    seen_roles: set[str] = set()
    seen_signals: set[str] = set()
    remaining = list(pool)
    selected: list[Payload] = []

    def _score_candidate(
        candidate: PayloadView, *, mandatory_roles: frozenset[str] | None = None
    ) -> tuple[float, str, str]:
        if (
            mandatory_roles is not None
            and str(candidate["selection_role"]) not in mandatory_roles
        ):
            return (1e9, str(candidate["benchmark_id"]), str(candidate["case_id"]))
        bench = str(candidate["benchmark_id"])
        dom = str(candidate["domain_axis"])
        role = str(candidate["selection_role"])
        sigs = [
            str(s)
            for s in (
                candidate["harness_signal_axes"]
                if isinstance(candidate["harness_signal_axes"], list)
                else []
            )
        ]
        gain = 0.0
        if bench not in seen_benchmarks:
            gain += 100.0
        if dom not in seen_domains:
            gain += 40.0
        if role not in seen_roles:
            gain += 25.0
        gain += 15.0 * sum(1 for s in sigs if s not in seen_signals)
        if prefer_underexplored and rows is not None:
            gain += 20.0 / (
                1.0 + float(board_completed_counts.get(str(candidate["case_key"]), 0))
            )
        return (-gain, bench, str(candidate["case_id"]))

    target_count = min(limit, len(remaining))
    for step_idx in range(target_count):
        mandatory_roles: frozenset[str] | None = None
        if require_sentinel and step_idx == 0:
            mandatory_roles = frozenset({"regression_sentinel"})
        elif require_sentinel and step_idx == 1:
            if any(c["selection_role"] == "uplift_discriminator" for c in remaining):
                mandatory_roles = frozenset({"uplift_discriminator"})
            else:
                mandatory_roles = frozenset({"capability_probe"})

        best = min(
            remaining,
            key=lambda c: _score_candidate(c, mandatory_roles=mandatory_roles),
        )
        remaining.remove(best)
        bench = str(best["benchmark_id"])
        dom = str(best["domain_axis"])
        role = str(best["selection_role"])
        sigs = [
            str(s)
            for s in (
                best["harness_signal_axes"]
                if isinstance(best["harness_signal_axes"], list)
                else []
            )
        ]
        reasons: list[str] = []
        if mandatory_roles is not None:
            reasons.append(f"role_anchor:{role}")
        if bench not in seen_benchmarks:
            reasons.append(f"new_benchmark:{bench}")
        if dom not in seen_domains:
            reasons.append(f"new_domain:{dom}")
        new_sigs = [s for s in sigs if s not in seen_signals]
        if new_sigs:
            reasons.append("new_signals:" + ",".join(new_sigs[:3]))
        ck = str(best["case_key"])
        if prefer_underexplored and rows is not None:
            reasons.append(f"board_runs:{board_completed_counts.get(ck, 0)}")

        seen_benchmarks.add(bench)
        seen_domains.add(dom)
        seen_roles.add(role)
        seen_signals.update(sigs)
        selected.append(
            {
                "selection_index": step_idx + 1,
                "benchmark_id": bench,
                "case_id": str(best["case_id"]),
                "case_key": ck,
                "domain_axis": dom,
                "selection_role": role,
                "budget_tiers": best["budget_tiers"],
                "harness_signal_axes": sigs,
                "primary_metric": best["primary_metric"],
                "board_run_count": board_counts.get(ck, 0) if rows is not None else None,
                "board_completed_run_count": (
                    board_completed_counts.get(ck, 0) if rows is not None else None
                ),
                "board_planned_run_count": (
                    board_planned_counts.get(ck, 0) if rows is not None else None
                ),
                "board_running_run_count": (
                    board_running_counts.get(ck, 0) if rows is not None else None
                ),
                "selection_reasons": reasons or ["deterministic_tie_break"],
            }
        )

    sentinel_included = any(c["selection_role"] == "regression_sentinel" for c in selected)
    uplift_or_probe_included = any(
        c["selection_role"] in {"uplift_discriminator", "capability_probe"}
        for c in selected
    )
    smoke_only_wave = tier_filter == "smoke" or all(
        isinstance(c["budget_tiers"], list) and set(c["budget_tiers"]) == {"smoke"}
        for c in selected
    )
    multi_bench = len(seen_benchmarks) >= 2
    claim_scope = (
        "matched_study"
        if len(selected) >= 2
        and sentinel_included
        and uplift_or_probe_included
        and not smoke_only_wave
        and not allow_unbalanced_diagnostic
        else "diagnostic_only"
    )
    limitations: list[str] = []
    if not multi_bench:
        limitations.append(
            "Single-benchmark slice: cross-benchmark generalization remains unverified."
        )
    if smoke_only_wave:
        limitations.append(
            "Smoke budget tier selected: treat results as diagnostic_only fast-gate checks, not matched_study."
        )
    if not sentinel_included:
        limitations.append(
            "No regression_sentinel selected: treat results as diagnostic_only, not net uplift."
        )
    if not uplift_or_probe_included:
        limitations.append(
            "No uplift_discriminator or capability_probe selected: treat results as diagnostic_only."
        )
    if allow_unbalanced_diagnostic:
        limitations.append("Explicit allow_unbalanced_diagnostic override active.")

    return {
        "ok": True,
        "schema_version": BENCHMARK_GOLDEN_CASES_SELECTION_SCHEMA_VERSION,
        "catalog_id": normalized["catalog_id"],
        "catalog_version": normalized["version"],
        "filters": {
            "budget_tier": tier_filter,
            "max_cases": limit,
            "benchmark_ids": sorted(bench_filter) if bench_filter else None,
            "domain_axes": sorted(domain_filter) if domain_filter else None,
            "signal_axes": sorted(signal_filter) if signal_filter else None,
            "include_roles": sorted(role_filter) if role_filter else None,
            "exclude_cases": sorted(excluded),
            "prefer_underexplored": prefer_underexplored,
            "allow_unbalanced_diagnostic": allow_unbalanced_diagnostic,
        },
        "candidate_pool_count": len(pool),
        "selected_cases": selected,
        "coverage_summary": {
            "selected_count": len(selected),
            "distinct_benchmark_count": len(seen_benchmarks),
            "distinct_benchmarks": sorted(seen_benchmarks),
            "distinct_domain_count": len(seen_domains),
            "distinct_domains": sorted(seen_domains),
            "covered_signal_axes": sorted(seen_signals),
            "role_counts": {
                role: sum(1 for item in selected if item["selection_role"] == role)
                for role in sorted(_SELECTION_ROLES)
            },
            "regression_sentinel_included": sentinel_included,
            "uplift_or_probe_included": uplift_or_probe_included,
        },
        "claim_scope_recommendation": claim_scope,
        "limitations": limitations,
        "score_authority": False,
        "write_performed": False,
        "external_write_performed": False,
        "network_access_performed": False,
    }
