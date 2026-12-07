from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..capabilities.benchmark_toolkit import (
    BENCHMARK_GOLDEN_CASES_CATALOG_SCHEMA_VERSION,
    BENCHMARK_GOLDEN_CASES_CURATION_SCHEMA_VERSION,
    build_benchmark_golden_cases_curation,
    default_benchmark_experiment_board_path,
    normalize_benchmark_golden_cases_catalog,
    read_benchmark_experiment_board_rows,
    select_benchmark_golden_cases,
)

PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]], None
]
OutputFormat = Callable[[argparse.Namespace], str]

BENCHMARK_GOLDEN_CASES_COMMANDS = {
    "golden-cases-validate",
    "golden-cases-curate",
    "golden-cases-select",
}


def _read_json(path_text: str, label: str) -> Any:
    raw = (
        sys.stdin.read()
        if path_text == "-"
        else Path(path_text).expanduser().read_text(encoding="utf-8")
    )
    return json.loads(raw)


def _read_object(path_text: str, label: str) -> dict[str, Any]:
    payload = _read_json(path_text, label)
    if not isinstance(payload, dict):
        raise TypeError(f"{label} must contain a JSON object")
    return payload


def _read_rows_input(
    args: argparse.Namespace,
    *,
    project: Path | None,
    require_source: bool,
) -> list[dict[str, Any]] | None:
    rows_json = getattr(args, "board_rows_json", None)
    goal_id = getattr(args, "goal_id", None)
    if rows_json and goal_id:
        raise ValueError("pass either --goal-id or --board-rows-json, not both")
    if rows_json:
        raw = _read_json(rows_json, "--board-rows-json")
        if isinstance(raw, dict) and isinstance(raw.get("runs"), list):
            items = raw["runs"]
        elif isinstance(raw, list):
            items = raw
        else:
            raise TypeError("--board-rows-json must be a JSON array of rows or a board object")
        if not all(isinstance(item, dict) for item in items):
            raise TypeError("--board-rows-json items must be JSON objects")
        return list(items)
    if goal_id:
        if project is None:
            raise ValueError("--goal-id requires a resolvable project route")
        ledger_path = default_benchmark_experiment_board_path(
            project=project, goal_id=str(goal_id)
        )
        return read_benchmark_experiment_board_rows(ledger_path)
    if require_source:
        raise ValueError("golden-cases-curate requires --goal-id or --board-rows-json")
    return None


def _render_golden_cases_markdown(payload: dict[str, object]) -> str:
    schema = payload.get("schema_version")
    raw_summary = payload.get("summary")
    if schema == BENCHMARK_GOLDEN_CASES_CATALOG_SCHEMA_VERSION:
        summary: dict[str, Any] = raw_summary if isinstance(raw_summary, dict) else {}
        return "\n".join(
            [
                f"# Golden Cases Catalog: `{payload.get('catalog_id')}` (v{payload.get('version')})",
                "",
                f"- Cases: `{summary.get('case_count')}` across `{summary.get('benchmark_count')}` benchmarks",
                f"- Anti-cherry-pick balanced: `{summary.get('anti_cherry_pick_balanced')}`",
                f"- Roles: `{json.dumps(summary.get('role_counts', {}), sort_keys=True)}`",
            ]
        )
    if schema == BENCHMARK_GOLDEN_CASES_CURATION_SCHEMA_VERSION:
        over = payload.get("overconcentrated_cases")
        untested = payload.get("untested_catalog_cases")
        return "\n".join(
            [
                "# Golden Cases Curation Summary",
                "",
                f"- Total board runs: `{payload.get('total_board_runs')}`",
                f"- Observed cases: `{payload.get('observed_case_count')}` across `{payload.get('observed_benchmark_count')}` benchmarks",
                f"- Overconcentrated cases: `{len(over) if isinstance(over, list) else 0}`",
                f"- Untested catalog cases: `{len(untested) if isinstance(untested, list) else 0}`",
            ]
        )
    raw_cov = payload.get("coverage_summary")
    cov: dict[str, Any] = raw_cov if isinstance(raw_cov, dict) else {}
    lines = [
        "# Golden Cases Selection",
        "",
        f"- Selected: `{cov.get('selected_count')}` cases across `{cov.get('distinct_benchmark_count')}` benchmarks",
        f"- Regression sentinel included: `{cov.get('regression_sentinel_included')}`",
        f"- Recommended claim scope: `{payload.get('claim_scope_recommendation')}`",
        "",
        "| # | Case | Domain | Role | Reasons |",
        "| ---: | --- | --- | --- | --- |",
    ]
    raw_selected = payload.get("selected_cases")
    for item in raw_selected if isinstance(raw_selected, list) else []:
        if isinstance(item, dict):
            raw_reasons = item.get("selection_reasons")
            reasons = ", ".join(str(r) for r in (raw_reasons if isinstance(raw_reasons, list) else []))
            lines.append(
                f"| {item.get('selection_index')} | `{item.get('case_key')}` | `{item.get('domain_axis')}` | `{item.get('selection_role')}` | {reasons} |"
            )
    return "\n".join(lines)


def register_benchmark_golden_cases_commands(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    add_format: Callable[[argparse.ArgumentParser], None],
) -> None:
    validate_p = subparsers.add_parser(
        "golden-cases-validate",
        help="Validate a cross-benchmark public-safe Golden Cases catalog.",
    )
    add_format(validate_p)
    validate_p.add_argument("--catalog-json", required=True)
    validate_p.add_argument("--require-balanced", action="store_true")
    validate_p.set_defaults(benchmark_golden_cases_parser=validate_p)

    curate_p = subparsers.add_parser(
        "golden-cases-curate",
        help="Distill case discrimination, concentration, and sentinel roles from board history.",
    )
    add_format(curate_p)
    curate_p.add_argument("--goal-id")
    curate_p.add_argument("--project")
    curate_p.add_argument("--board-rows-json")
    curate_p.add_argument("--catalog-json")
    curate_p.add_argument("--min-runs", type=int, default=1)
    curate_p.set_defaults(benchmark_golden_cases_parser=curate_p)

    select_p = subparsers.add_parser(
        "golden-cases-select",
        help="Select a diversified, anti-cherry-picked cross-benchmark subset of Golden Cases.",
    )
    add_format(select_p)
    select_p.add_argument("--catalog-json", required=True)
    select_p.add_argument("--goal-id")
    select_p.add_argument("--project")
    select_p.add_argument("--board-rows-json")
    select_p.add_argument(
        "--budget-tier", choices=["smoke", "short", "medium", "long_horizon"]
    )
    select_p.add_argument("--max-cases", type=int, default=6)
    select_p.add_argument("--benchmark-id", action="append", dest="benchmark_ids")
    select_p.add_argument("--domain-axis", action="append", dest="domain_axes")
    select_p.add_argument("--signal-axis", action="append", dest="signal_axes")
    select_p.add_argument(
        "--include-role",
        action="append",
        dest="include_roles",
        choices=[
            "uplift_discriminator",
            "regression_sentinel",
            "capability_probe",
            "fast_gate",
        ],
    )
    select_p.add_argument("--exclude-case", action="append", dest="exclude_cases")
    select_p.add_argument(
        "--no-prefer-underexplored",
        action="store_false",
        dest="prefer_underexplored",
        default=True,
    )
    select_p.add_argument("--allow-unbalanced-diagnostic", action="store_true")
    select_p.set_defaults(benchmark_golden_cases_parser=select_p)


def handle_benchmark_golden_cases_command(
    args: argparse.Namespace,
    *,
    project: Path | None,
    print_payload: PrintPayload,
    output_format: OutputFormat,
) -> int | None:
    if args.benchmark_command not in BENCHMARK_GOLDEN_CASES_COMMANDS:
        return None
    try:
        if args.benchmark_command == "golden-cases-validate":
            payload = normalize_benchmark_golden_cases_catalog(
                _read_object(args.catalog_json, "--catalog-json"),
                require_balanced=bool(args.require_balanced),
            )
        elif args.benchmark_command == "golden-cases-curate":
            rows = _read_rows_input(args, project=project, require_source=True)
            assert rows is not None
            catalog = (
                _read_object(args.catalog_json, "--catalog-json")
                if args.catalog_json
                else None
            )
            payload = build_benchmark_golden_cases_curation(
                rows,
                catalog=catalog,
                min_runs=args.min_runs,
            )
        else:
            catalog = _read_object(args.catalog_json, "--catalog-json")
            rows = _read_rows_input(args, project=project, require_source=False)
            payload = select_benchmark_golden_cases(
                catalog,
                rows=rows,
                budget_tier=args.budget_tier,
                max_cases=args.max_cases,
                benchmark_ids=args.benchmark_ids,
                domain_axes=args.domain_axes,
                signal_axes=args.signal_axes,
                include_roles=args.include_roles,
                exclude_cases=args.exclude_cases,
                prefer_underexplored=bool(args.prefer_underexplored),
                allow_unbalanced_diagnostic=bool(args.allow_unbalanced_diagnostic),
            )
    except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError) as exc:
        args.benchmark_golden_cases_parser.error(str(exc))
    print_payload(payload, output_format(args), _render_golden_cases_markdown)
    return 0
