"""Diversified cross-benchmark ABBA campaign planner consuming Golden Cases selection.

Delegates catalog validation and anti-cherry-picking selection directly to
``loopx.capabilities.benchmark_toolkit.golden_cases`` (zero duplicate selection
authority), then composes a public-safe, multi-benchmark single-factor ABBA
schedule enforcing:
- multi-benchmark / multi-domain diversity (preventing FFmpeg/Grid monotony),
- >=28,800s (8h) pure active compute per slot (>=32h per ABBA block) for formal
  long-horizon studies, strictly excluding quota wait, pause, retry backoff, and
  judge scoring,
- local fixed-subscription policy (``billing_usd="unknown"``,
  ``remaining_tokens=None``; no external pay-per-token APIs or cloud compute).

This planner emits structured plans only; it has no runner, launch, or score
authority.
"""
from __future__ import annotations

import argparse
from collections.abc import Iterable, Mapping, Sequence
import json
from pathlib import Path
from typing import Any

from loopx.capabilities.benchmark_toolkit.golden_cases import (
    normalize_benchmark_golden_cases_catalog,
    select_benchmark_golden_cases,
)

DIVERSIFIED_CAMPAIGN_PLAN_SCHEMA_VERSION = "benchmark_diversified_campaign_plan_v0"
DEFAULT_SEED_CATALOG_PATH = Path(__file__).resolve().parents[1] / "golden-cases" / "catalog.v0.json"

FORMAL_ABBA_SLOT_MIN_ACTIVE_SECONDS = 28800
ABBA_SLOT_SEQUENCE: tuple[str, ...] = ("A_base_1", "B_treat_1", "B_treat_2", "A_base_2")
EXCLUDED_CLOCK_KINDS: tuple[str, ...] = ("quota_wait", "pause", "retry_backoff", "judge_scoring")
CONTROL_PLANE_OVERHEAD_CEILING = 0.05

CANONICAL_SINGLE_FACTORS: tuple[str, ...] = (
    "auto_fold_high_watermark",
    "stride_evidence_conditioned",
    "session_retrieval_t_gated",
    "turn_memory",
)
_HISTORICAL_MONOTONY_KEYS = frozenset(
    {
        "edgebench:ffmpeg_swscale_reimplementation",
        "edgebench:grid_turing_robot",
    }
)


def _require_non_negative_int(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{label} must be a non-negative integer")
    return value


def _require_positive_int(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{label} must be a positive integer")
    return value


def _require_bool(value: object, label: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{label} must be a boolean")
    return value


def load_golden_cases_catalog(catalog_path: Path | None = None) -> dict[str, Any]:
    """Load and validate a Golden Cases catalog JSON file."""
    path = DEFAULT_SEED_CATALOG_PATH if catalog_path is None else Path(catalog_path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise TypeError("catalog JSON must contain a top-level object")
    normalize_benchmark_golden_cases_catalog(raw, require_balanced=False)
    return raw


def _validate_factors(factors: Sequence[str] | None) -> tuple[str, ...]:
    selected = CANONICAL_SINGLE_FACTORS if factors is None else tuple(factors)
    if not selected:
        raise ValueError("factors must contain at least one single-factor treatment ID")
    seen: set[str] = set()
    cleaned: list[str] = []
    for raw in selected:
        if not isinstance(raw, str) or raw not in CANONICAL_SINGLE_FACTORS:
            raise ValueError(
                f"Unknown factor_id {raw!r}; expected one of {', '.join(CANONICAL_SINGLE_FACTORS)}"
            )
        if raw in seen:
            raise ValueError(f"Duplicate factor_id in campaign plan: {raw!r}")
        seen.add(raw)
        cleaned.append(raw)
    return tuple(cleaned)


def plan_diversified_campaign(
    catalog: Mapping[str, Any],
    *,
    budget_tier: str = "long_horizon",
    max_cases: int = 4,
    factors: Sequence[str] | None = None,
    rows: Iterable[Mapping[str, Any]] | None = None,
    benchmark_ids: Sequence[str] | None = None,
    domain_axes: Sequence[str] | None = None,
    signal_axes: Sequence[str] | None = None,
    include_roles: Sequence[str] | None = None,
    exclude_cases: Sequence[str] | None = None,
    prefer_underexplored: bool = True,
    require_min_distinct_benchmarks: int | None = None,
    abba_slot_min_active_seconds: int = FORMAL_ABBA_SLOT_MIN_ACTIVE_SECONDS,
    formal_abba: bool = True,
    local_subscription_only: bool = True,
) -> dict[str, Any]:
    """Build a diversified multi-benchmark campaign & single-factor ABBA schedule."""
    local_only = _require_bool(local_subscription_only, "local_subscription_only")
    formal_flag = _require_bool(formal_abba, "formal_abba")
    prefer_underexplored_flag = _require_bool(prefer_underexplored, "prefer_underexplored")
    if not local_only:
        raise ValueError(
            "local_subscription_only_required: external pay-per-token APIs and cloud compute are forbidden"
        )
    limit = _require_positive_int(max_cases, "max_cases")
    min_active = _require_non_negative_int(abba_slot_min_active_seconds, "abba_slot_min_active_seconds")

    if formal_flag and budget_tier == "long_horizon" and min_active < FORMAL_ABBA_SLOT_MIN_ACTIVE_SECONDS:
        raise ValueError(
            f"formal_long_horizon_active_floor_violation: formal long_horizon ABBA requires "
            f">={FORMAL_ABBA_SLOT_MIN_ACTIVE_SECONDS}s pure active compute per slot, got {min_active}s"
        )

    factor_tuple = () if budget_tier == "smoke" else _validate_factors(factors)
    selection = select_benchmark_golden_cases(
        catalog,
        rows=rows,
        budget_tier=budget_tier,
        max_cases=limit,
        benchmark_ids=benchmark_ids,
        domain_axes=domain_axes,
        signal_axes=signal_axes,
        include_roles=include_roles,
        exclude_cases=exclude_cases,
        prefer_underexplored=prefer_underexplored_flag,
        allow_unbalanced_diagnostic=False,
    )

    selected_cases = list(selection.get("selected_cases") or [])
    distinct_benchmarks = sorted({str(item["benchmark_id"]) for item in selected_cases})
    distinct_domains = sorted({str(item["domain_axis"]) for item in selected_cases})
    distinct_benchmark_count = len(distinct_benchmarks)
    distinct_domain_count = len(distinct_domains)

    min_benchmarks = (
        1
        if budget_tier == "smoke"
        else (min(3, limit) if require_min_distinct_benchmarks is None else _require_positive_int(require_min_distinct_benchmarks, "require_min_distinct_benchmarks"))
    )
    if distinct_benchmark_count < min_benchmarks:
        raise ValueError(
            f"diversity_gate_failed: selected {distinct_benchmark_count} distinct benchmark(s) "
            f"({', '.join(distinct_benchmarks)}), below required minimum {min_benchmarks}"
        )

    monotony_hits = [
        str(item["case_key"])
        for item in selected_cases
        if str(item["case_key"]) in _HISTORICAL_MONOTONY_KEYS
    ]
    monotony_share = round(len(monotony_hits) / float(len(selected_cases)), 4) if selected_cases else 0.0
    monotony_avoided = bool(selected_cases) and (len(monotony_hits) * 2 < len(selected_cases))
    diversity_gate_passed = (distinct_benchmark_count >= min_benchmarks) and monotony_avoided

    if formal_flag and budget_tier != "smoke" and not monotony_avoided:
        raise ValueError(
            f"diversity_gate_failed: historical monotony share {monotony_share:.2f} "
            f"({', '.join(sorted(monotony_hits))}) is >= 0.50; formal ABBA requires monotony_avoided=true "
            f"(pass formal_abba=False / --diagnostic for a non-formal diagnostic plan)"
        )

    effective_formal_abba = bool(
        formal_flag
        and budget_tier == "long_horizon"
        and diversity_gate_passed
        and min_active >= FORMAL_ABBA_SLOT_MIN_ACTIVE_SECONDS
    )

    regression_sentinel_included = bool(
        (selection.get("coverage_summary") or {}).get("regression_sentinel_included", False)
    )

    abba_schedule: list[dict[str, Any]] = []
    if budget_tier != "smoke":
        block_active_seconds = min_active * len(ABBA_SLOT_SEQUENCE)
        block_index = 0
        for case in selected_cases:
            case_key = str(case["case_key"])
            raw_pm = case.get("primary_metric")
            pm = raw_pm if isinstance(raw_pm, Mapping) else {}
            raw_pm_name = pm.get("name")
            pm_name = raw_pm_name.strip() if isinstance(raw_pm_name, str) and raw_pm_name.strip() else None
            hib = pm.get("higher_is_better")
            score_polarity = (
                "higher_is_better"
                if hib is True
                else ("lower_is_better" if hib is False else None)
            )
            if effective_formal_abba and (pm_name is None or score_polarity is None):
                raise ValueError(
                    f"missing_primary_metric_or_score_polarity: selected formal case {case_key} "
                    "must declare primary_metric.name and boolean primary_metric.higher_is_better"
                )
            for factor_id in factor_tuple:
                block_index += 1
                abba_schedule.append(
                    {
                        "block_index": block_index,
                        "case_key": case_key,
                        "benchmark_id": str(case["benchmark_id"]),
                        "case_id": str(case["case_id"]),
                        "domain_axis": str(case["domain_axis"]),
                        "selection_role": str(case["selection_role"]),
                        "primary_metric_name": pm_name,
                        "score_polarity": score_polarity,
                        "factor_id": factor_id,
                        "slot_sequence": list(ABBA_SLOT_SEQUENCE),
                        "slots_per_block": len(ABBA_SLOT_SEQUENCE),
                        "min_active_compute_seconds_per_slot": min_active,
                        "min_active_compute_seconds_per_block": block_active_seconds,
                        "min_active_compute_hours_per_block": round(block_active_seconds / 3600.0, 2),
                        "excluded_clock_kinds": list(EXCLUDED_CLOCK_KINDS),
                        "control_plane_overhead_ceiling": CONTROL_PLANE_OVERHEAD_CEILING,
                        "formal_eligible_policy": (
                            "formal_8h_pure_active_per_slot"
                            if effective_formal_abba
                            else "diagnostic_only"
                        ),
                    }
                )

    total_blocks = len(abba_schedule)
    total_slots = total_blocks * len(ABBA_SLOT_SEQUENCE)
    total_active_seconds = sum(int(item["min_active_compute_seconds_per_block"]) for item in abba_schedule)

    return {
        "schema_version": DIVERSIFIED_CAMPAIGN_PLAN_SCHEMA_VERSION,
        "catalog_id": str(catalog.get("catalog_id") or "unknown"),
        "catalog_version": int(catalog.get("version") or 0),
        "budget_tier": budget_tier,
        "formal_abba": effective_formal_abba,
        "selection_receipt": selection,
        "diversity_audit": {
            "selected_case_count": len(selected_cases),
            "distinct_benchmark_count": distinct_benchmark_count,
            "distinct_benchmarks": distinct_benchmarks,
            "required_min_distinct_benchmarks": min_benchmarks,
            "distinct_domain_count": distinct_domain_count,
            "distinct_domains": distinct_domains,
            "historical_monotony_cases": sorted(monotony_hits),
            "historical_monotony_share": monotony_share,
            "monotony_avoided": monotony_avoided,
            "regression_sentinel_included": regression_sentinel_included,
            "diversity_gate_passed": diversity_gate_passed,
        },
        "abba_schedule": abba_schedule,
        "capacity_summary": {
            "case_count": len(selected_cases),
            "factor_count": len(factor_tuple),
            "factors": list(factor_tuple),
            "total_abba_blocks": total_blocks,
            "total_slots": total_slots,
            "min_active_compute_seconds_per_slot": min_active if total_blocks > 0 else 0,
            "total_min_active_compute_seconds": total_active_seconds,
            "total_min_active_compute_hours": round(total_active_seconds / 3600.0, 2),
            "subscription_policy": {
                "local_subscription_only": True,
                "allowed_providers": ["local_agy", "local_gpt_subscription_pool"],
                "forbidden_compute": ["external_pay_per_token_api", "cloud_compute"],
                "slot_selection_basis": "highest_verified_min_remaining_percent",
                "desktop_unchanged_required": True,
                "remaining_tokens": None,
                "billing_usd": "unknown",
            },
        },
        "authority_boundary": {
            "plan_only": True,
            "launches_runs": False,
            "score_authority": False,
            "proves_long_horizon_gain": False,
        },
    }


def render_campaign_plan_markdown(plan: Mapping[str, Any]) -> str:
    """Render a compact public-safe Markdown summary of a diversified campaign plan."""
    div = plan["diversity_audit"]
    cap = plan["capacity_summary"]
    sel = plan["selection_receipt"]
    lines = [
        f"# Diversified Cross-Benchmark Campaign Plan (`{plan['budget_tier']}`)",
        "",
        f"- Catalog: `{plan['catalog_id']}` (v{plan['catalog_version']})",
        f"- Diversity: `{div['selected_case_count']}` cases across `{div['distinct_benchmark_count']}` benchmarks (`{', '.join(div['distinct_benchmarks'])}`) and `{div['distinct_domain_count']}` domains",
        f"- Anti-cherry-pick sentinel included: `{div['regression_sentinel_included']}` · Monotony avoided: `{div['monotony_avoided']}`",
        f"- ABBA capacity: `{cap['total_abba_blocks']}` blocks (`{cap['total_slots']}` slots, `{cap['total_min_active_compute_hours']}h` pure active compute; wait/pause/retry/judge excluded)",
        "- Subscription policy: local fixed subscriptions only (`billing_usd=unknown`, `remaining_tokens=null`)",
        "",
        "## Selected Cases",
        "",
        "| # | Case | Benchmark | Domain | Role |",
        "| ---: | --- | --- | --- | --- |",
    ]
    for item in sel.get("selected_cases") or []:
        lines.append(
            f"| {item['selection_index']} | `{item['case_key']}` | `{item['benchmark_id']}` | `{item['domain_axis']}` | `{item['selection_role']}` |"
        )
    if plan.get("abba_schedule"):
        lines.extend(
            [
                "",
                "## Single-Factor ABBA Blocks",
                "",
                "| Block | Case | Polarity | Factor | Min Active / Block | Policy |",
                "| ---: | --- | --- | --- | ---: | --- |",
            ]
        )
        for block in plan["abba_schedule"]:
            lines.append(
                f"| {block['block_index']} | `{block['case_key']}` | `{block.get('score_polarity') or 'unknown'}` | `{block['factor_id']}` | `{block['min_active_compute_hours_per_block']}h` | `{block['formal_eligible_policy']}` |"
            )
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Plan a diversified, anti-cherry-picked cross-benchmark ABBA campaign from Golden Cases."
    )
    parser.add_argument("--catalog-json", type=Path, default=DEFAULT_SEED_CATALOG_PATH)
    parser.add_argument("--budget-tier", choices=("smoke", "short", "medium", "long_horizon"), default="long_horizon")
    parser.add_argument("--max-cases", type=int, default=4)
    parser.add_argument("--factor", action="append", dest="factors", default=None)
    parser.add_argument("--board-rows-json", type=Path, default=None)
    parser.add_argument("--benchmark-id", action="append", dest="benchmark_ids", default=None)
    parser.add_argument("--domain-axis", action="append", dest="domain_axes", default=None)
    parser.add_argument("--signal-axis", action="append", dest="signal_axes", default=None)
    parser.add_argument("--exclude-case", action="append", dest="exclude_cases", default=None)
    parser.add_argument("--min-distinct-benchmarks", type=int, default=None)
    parser.add_argument("--min-active-seconds", type=int, default=FORMAL_ABBA_SLOT_MIN_ACTIVE_SECONDS)
    parser.add_argument("--diagnostic", action="store_true", help="Mark plan diagnostic_only (non-formal).")
    parser.add_argument("--format", choices=("json", "markdown"), default="json")
    parser.add_argument("--output", type=Path, default=None)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    catalog = load_golden_cases_catalog(args.catalog_json)
    rows: list[dict[str, Any]] | None = None
    if args.board_rows_json is not None:
        raw_rows = json.loads(args.board_rows_json.read_text(encoding="utf-8"))
        if isinstance(raw_rows, dict) and isinstance(raw_rows.get("runs"), list):
            rows = list(raw_rows["runs"])
        elif isinstance(raw_rows, list):
            rows = list(raw_rows)
        else:
            raise TypeError("--board-rows-json must be a JSON array or a board object with runs[]")

    plan = plan_diversified_campaign(
        catalog,
        budget_tier=args.budget_tier,
        max_cases=args.max_cases,
        factors=args.factors,
        rows=rows,
        benchmark_ids=args.benchmark_ids,
        domain_axes=args.domain_axes,
        signal_axes=args.signal_axes,
        exclude_cases=args.exclude_cases,
        require_min_distinct_benchmarks=args.min_distinct_benchmarks,
        abba_slot_min_active_seconds=args.min_active_seconds,
        formal_abba=not args.diagnostic,
    )
    rendered = (
        render_campaign_plan_markdown(plan)
        if args.format == "markdown"
        else json.dumps(plan, indent=2, sort_keys=True, ensure_ascii=True, allow_nan=False)
    )
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
