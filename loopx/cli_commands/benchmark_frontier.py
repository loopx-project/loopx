"""CLI subcommands for Stage-1D frontier-model routing qualification,
AcceptanceTree MetricNode step/token/duration efficiency receipts, and
Stage-2 clean-slate cold-start readiness audits.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..capabilities.benchmark_toolkit.frontier_qualification import (
    audit_stage2_clean_slate_workspace,
    build_acceptance_metric_efficiency_receipt,
    qualify_frontier_model_route,
    render_acceptance_metric_efficiency_markdown,
    render_frontier_model_qualification_markdown,
    render_stage2_clean_slate_markdown,
)

AddSubcommandFormat = Callable[[argparse.ArgumentParser], None]
OutputFormat = Callable[..., str]
PrintPayload = Callable[..., None]

BENCHMARK_FRONTIER_COMMANDS = frozenset(
    {
        "qualify-model-route",
        "metric-efficiency-receipt",
        "audit-clean-slate",
    }
)


def _collect_cli_gate_evaluations(args: argparse.Namespace) -> list[dict[str, Any]]:
    evaluations: list[dict[str, Any]] = []
    for raw_json in args.gate_evaluation_json:
        try:
            parsed = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            raise ValueError(f"--gate-evaluation-json must be valid JSON: {exc}") from exc
        if not isinstance(parsed, dict):
            raise ValueError("--gate-evaluation-json must decode to a JSON object")
        evaluations.append(parsed)
    for gate_id in args.passed_gate_id:
        evaluations.append(
            {
                "gate_id": gate_id,
                "verdict": "passed",
                "candidate_ref": args.gate_candidate_ref,
                "acceptance_basis_ref": args.gate_acceptance_basis_ref,
            }
        )
    return evaluations


def register_benchmark_frontier_commands(
    benchmark_sub: argparse._SubParsersAction[argparse.ArgumentParser],
    add_subcommand_format: AddSubcommandFormat,
) -> None:
    qualify = benchmark_sub.add_parser(
        "qualify-model-route",
        help="Qualify an evaluation or autonomous AcceptanceTree evolution model route against weak/1017 fallbacks.",
    )
    add_subcommand_format(qualify)
    qualify.add_argument("--model", required=True, help="Candidate model identifier.")
    qualify.add_argument(
        "--workload-class",
        default="systems_reasoning",
        help="Target evaluation workload class validated by TS owner (default: systems_reasoning).",
    )
    qualify.add_argument(
        "--model-source",
        default="explicit",
        help="How the model route was selected (explicit, env_default, implicit_fallback).",
    )
    qualify.add_argument("--effort", default=None, help="Reasoning effort token (frontier workloads require high/xhigh/max).")
    qualify.add_argument("--underlying-model", default=None, help="Optional provider underlying model identifier.")
    qualify.add_argument(
        "--allow-frontier-model",
        action="append",
        default=[],
        help="Explicitly allowlist an additional frontier model slug (cannot bypass 1017/sub-frontier blocks).",
    )
    qualify.add_argument(
        "--require-qualified",
        action="store_true",
        help="Exit non-zero when the model route is rejected.",
    )

    receipt = benchmark_sub.add_parser(
        "metric-efficiency-receipt",
        help="Build an AcceptanceTree MetricNode step/token/duration efficiency receipt honoring Global Meta-Invariant M1.",
    )
    add_subcommand_format(receipt)
    receipt.add_argument("--metric-node-id", required=True)
    receipt.add_argument("--metric", required=True)
    receipt.add_argument("--unit", required=True)
    direction = receipt.add_mutually_exclusive_group(required=True)
    direction.add_argument("--higher-is-better", dest="higher_is_better", action="store_true")
    direction.add_argument("--lower-is-better", dest="higher_is_better", action="store_false")
    receipt.add_argument("--turn-index", type=int, required=True)
    receipt.add_argument("--candidate-ref", required=True)
    receipt.add_argument(
        "--acceptance-basis-ref",
        default=None,
        help="Current acceptance basis revision/digest required before promoting a MetricNode reading.",
    )
    receipt.add_argument("--value", type=float, required=True)
    receipt.add_argument(
        "--runner-strategy",
        default="single_shot",
    )
    receipt.add_argument("--relative-variance", type=float, default=None)
    receipt.add_argument(
        "--acceptance-tree-json",
        type=Path,
        default=None,
        help="Optional AcceptanceTree JSON file providing the authoritative MetricNode prerequisite GateNode inventory and basis digest.",
    )
    receipt.add_argument("--prerequisite-gate-id", action="append", default=[])
    receipt.add_argument(
        "--no-prerequisite-gates",
        action="store_true",
        help="Explicitly attest that the MetricNode has an empty prerequisite GateNode inventory (omitting prerequisite inventory stays diagnostic_only).",
    )
    receipt.add_argument("--failing-gate-id", action="append", default=[])
    receipt.add_argument(
        "--passed-gate-id",
        action="append",
        default=[],
        help="Record a passed prerequisite gate bound to --gate-candidate-ref and --gate-acceptance-basis-ref.",
    )
    receipt.add_argument(
        "--gate-candidate-ref",
        default=None,
        help="Candidate ref attested by --passed-gate-id entries (must match --candidate-ref to promote).",
    )
    receipt.add_argument(
        "--gate-acceptance-basis-ref",
        default=None,
        help="Acceptance basis ref attested by --passed-gate-id entries (must match --acceptance-basis-ref to promote).",
    )
    receipt.add_argument(
        "--gate-evaluation-json",
        action="append",
        default=[],
        help="Repeatable JSON object {\"gate_id\",\"verdict\",\"candidate_ref\",\"acceptance_basis_ref\"}.",
    )
    receipt.add_argument("--baseline-value", type=float, default=None)
    receipt.add_argument("--previous-best-value", type=float, default=None)
    receipt.add_argument("--recorded-at", default=None)
    receipt.add_argument(
        "--codex-rollout",
        "--session-rollout",
        dest="codex_rollout",
        type=Path,
        default=None,
        help="Extract CLI step count, token totals, and duration from a Codex or Pi session rollout JSONL.",
    )
    receipt.add_argument("--cli-steps", type=int, default=None)
    receipt.add_argument("--input-tokens", type=int, default=None)
    receipt.add_argument("--cached-input-tokens", type=int, default=0)
    receipt.add_argument("--cache-write-input-tokens", type=int, default=0)
    receipt.add_argument("--output-tokens", type=int, default=None)
    receipt.add_argument("--reasoning-output-tokens", type=int, default=0)
    receipt.add_argument("--total-tokens", type=int, default=None)
    receipt.add_argument("--duration-ms", type=float, default=None)

    clean = benchmark_sub.add_parser(
        "audit-clean-slate",
        help="Audit a Stage-2 clean-slate cold-start workspace, frontier model route, and live Stage-1 runtime capabilities.",
    )
    add_subcommand_format(clean)
    clean.add_argument("--workspace", type=Path, required=True)
    clean.add_argument("--model", required=True)
    clean.add_argument(
        "--workload-class",
        required=True,
    )
    clean.add_argument("--goal-prompt", required=True)
    clean.add_argument("--effort", default=None)
    clean.add_argument(
        "--model-source",
        default="explicit",
    )
    clean.add_argument("--allow-frontier-model", action="append", default=[])
    clean.add_argument(
        "--runtime-control-plane-root",
        type=Path,
        default=None,
        help="Optional control-plane directory to probe for Stage-1 runtime modules (defaults to active checkout).",
    )
    clean.add_argument(
        "--max-scan-files",
        type=int,
        default=5000,
        help="Maximum workspace files to inspect before failing closed as workspace_scan_incomplete (default: 5000).",
    )
    clean.add_argument(
        "--require-ready",
        action="store_true",
        help="Exit non-zero when Stage-2 clean-slate readiness fails.",
    )


def handle_benchmark_frontier_command(
    args: argparse.Namespace,
    *,
    print_payload: PrintPayload,
    output_format: OutputFormat,
) -> int | None:
    cmd = args.benchmark_command
    if cmd not in BENCHMARK_FRONTIER_COMMANDS:
        return None

    if cmd == "qualify-model-route":
        payload = qualify_frontier_model_route(
            args.model,
            workload_class=args.workload_class,
            model_source=args.model_source,
            effort=args.effort,
            underlying_model=args.underlying_model,
            explicit_frontier_allowlist=args.allow_frontier_model,
        )
        out = {"ok": True, **payload}
        print_payload(out, output_format(args), render_frontier_model_qualification_markdown)
        return 1 if args.require_qualified and payload.get("qualified") is not True else 0

    if cmd == "metric-efficiency-receipt":
        gate_evaluations = _collect_cli_gate_evaluations(args)
        if args.codex_rollout is not None:
            if any(
                val is not None
                for val in (args.cli_steps, args.input_tokens, args.output_tokens)
            ):
                raise ValueError("--codex-rollout/--session-rollout cannot be combined with manual --cli-steps/--input-tokens/--output-tokens")
            payload = build_acceptance_metric_efficiency_receipt(
                metric_node_id=args.metric_node_id,
                metric=args.metric,
                unit=args.unit,
                higher_is_better=args.higher_is_better,
                turn_index=args.turn_index,
                candidate_ref=args.candidate_ref,
                acceptance_basis_ref=args.acceptance_basis_ref,
                value=args.value,
                codex_rollout_path=args.codex_rollout,
                fallback_duration_ms=args.duration_ms,
                runner_strategy=args.runner_strategy,
                relative_variance=args.relative_variance,
                prerequisite_gate_ids=args.prerequisite_gate_id,
                no_prerequisite_gates=args.no_prerequisite_gates,
                acceptance_tree_path=args.acceptance_tree_json,
                failing_gate_ids=args.failing_gate_id,
                gate_evaluations=gate_evaluations,
                baseline_value=args.baseline_value,
                previous_best_value=args.previous_best_value,
                recorded_at=args.recorded_at,
            )
        else:
            if (
                args.cli_steps is None
                or args.input_tokens is None
                or args.output_tokens is None
                or args.duration_ms is None
            ):
                raise ValueError(
                    "Provide --codex-rollout/--session-rollout or explicit --cli-steps, --input-tokens, --output-tokens, and --duration-ms"
                )
            efficiency = {
                "cli_steps": args.cli_steps,
                "input_tokens": args.input_tokens,
                "cached_input_tokens": args.cached_input_tokens,
                "cache_write_input_tokens": args.cache_write_input_tokens,
                "output_tokens": args.output_tokens,
                "reasoning_output_tokens": args.reasoning_output_tokens,
                "duration_ms": args.duration_ms,
                **({"total_tokens": args.total_tokens} if args.total_tokens is not None else {}),
            }
            payload = build_acceptance_metric_efficiency_receipt(
                metric_node_id=args.metric_node_id,
                metric=args.metric,
                unit=args.unit,
                higher_is_better=args.higher_is_better,
                turn_index=args.turn_index,
                candidate_ref=args.candidate_ref,
                acceptance_basis_ref=args.acceptance_basis_ref,
                value=args.value,
                efficiency=efficiency,
                runner_strategy=args.runner_strategy,
                relative_variance=args.relative_variance,
                prerequisite_gate_ids=args.prerequisite_gate_id,
                no_prerequisite_gates=args.no_prerequisite_gates,
                acceptance_tree_path=args.acceptance_tree_json,
                failing_gate_ids=args.failing_gate_id,
                gate_evaluations=gate_evaluations,
                baseline_value=args.baseline_value,
                previous_best_value=args.previous_best_value,
                recorded_at=args.recorded_at,
            )
        out = {"ok": True, **payload}
        print_payload(out, output_format(args), render_acceptance_metric_efficiency_markdown)
        return 0

    payload = audit_stage2_clean_slate_workspace(
        workspace=args.workspace,
        model_id=args.model,
        workload_class=args.workload_class,
        goal_prompt=args.goal_prompt,
        effort=args.effort,
        model_source=args.model_source,
        explicit_frontier_allowlist=args.allow_frontier_model,
        runtime_control_plane_root=args.runtime_control_plane_root,
        max_scan_files=args.max_scan_files,
    )
    out = {"ok": True, **payload}
    print_payload(out, output_format(args), render_stage2_clean_slate_markdown)
    return 1 if args.require_ready and payload.get("ready") is not True else 0
