"""CLI subcommands for Stage-1D frontier-model routing qualification,
AcceptanceTree MetricNode step/token/duration efficiency receipts, and
Stage-2 clean-slate cold-start readiness audits.
"""

from __future__ import annotations

import argparse
import json
import math
from collections.abc import Callable, Sequence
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


def _reject_non_finite_json_constant(token: str) -> Any:
    raise ValueError(f"--gate-evaluation-json must not contain non-finite JSON constant: {token}")


def _has_disallowed_control_chars(text: str, *, allow_multiline: bool = False) -> bool:
    allowed = {"\n", "\r", "\t"} if allow_multiline else set()
    return any((ord(ch) < 32 or ord(ch) == 127) and ch not in allowed for ch in text)


def _require_text_arg(
    value: object,
    flag: str,
    *,
    allow_multiline: bool = False,
) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{flag} must be a non-empty string")
    if "\x00" in value or _has_disallowed_control_chars(value, allow_multiline=allow_multiline):
        raise ValueError(f"{flag} must not contain control characters")
    return value.strip()


def _optional_text_arg(
    value: object,
    flag: str,
    *,
    allow_multiline: bool = False,
) -> str | None:
    if value is None:
        return None
    return _require_text_arg(value, flag, allow_multiline=allow_multiline)


def _validate_text_list_arg(values: Sequence[object], flag: str) -> list[str]:
    return [_require_text_arg(item, flag) for item in values]


def _require_path_arg(value: object, flag: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{flag} must be a non-empty path")
    if "\x00" in value or _has_disallowed_control_chars(value):
        raise ValueError(f"{flag} must not contain control characters")
    return value


def _optional_path_arg(value: object, flag: str) -> str | None:
    if value is None:
        return None
    return _require_path_arg(value, flag)


def _require_finite_float_arg(
    value: object,
    flag: str,
    *,
    non_negative: bool = False,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{flag} must be a finite number")
    num = float(value)
    if not math.isfinite(num):
        raise ValueError(f"{flag} must be a finite number")
    if non_negative and num < 0:
        raise ValueError(f"{flag} must be a non-negative finite number")
    return num


def _optional_finite_float_arg(
    value: object,
    flag: str,
    *,
    non_negative: bool = False,
) -> float | None:
    if value is None:
        return None
    return _require_finite_float_arg(value, flag, non_negative=non_negative)


def _require_non_negative_int_arg(value: object, flag: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{flag} must be a non-negative integer")
    return value


def _collect_cli_gate_evaluations(args: argparse.Namespace) -> list[dict[str, Any]]:
    evaluations: list[dict[str, Any]] = []
    for raw_json in args.gate_evaluation_json:
        if not isinstance(raw_json, str) or not raw_json.strip():
            raise ValueError("--gate-evaluation-json must be a non-empty JSON object")
        try:
            parsed = json.loads(
                raw_json,
                parse_constant=_reject_non_finite_json_constant,
            )
        except json.JSONDecodeError as exc:
            raise ValueError(f"--gate-evaluation-json must be valid JSON: {exc}") from exc
        if not isinstance(parsed, dict):
            raise ValueError("--gate-evaluation-json must decode to a JSON object")
        evaluations.append(parsed)
    passed_gate_ids = _validate_text_list_arg(args.passed_gate_id, "--passed-gate-id")
    gate_candidate_ref = _optional_text_arg(args.gate_candidate_ref, "--gate-candidate-ref")
    gate_acceptance_basis_ref = _optional_text_arg(
        args.gate_acceptance_basis_ref, "--gate-acceptance-basis-ref"
    )
    for gate_id in passed_gate_ids:
        evaluations.append(
            {
                "gate_id": gate_id,
                "verdict": "passed",
                "candidate_ref": gate_candidate_ref,
                "acceptance_basis_ref": gate_acceptance_basis_ref,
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
        default=None,
        help="Extract CLI step count, token totals, and duration from a Codex or Pi session rollout JSONL.",
    )
    receipt.add_argument("--cli-steps", type=int, default=None)
    receipt.add_argument("--input-tokens", type=int, default=None)
    receipt.add_argument("--cached-input-tokens", type=int, default=None)
    receipt.add_argument("--cache-write-input-tokens", type=int, default=None)
    receipt.add_argument("--output-tokens", type=int, default=None)
    receipt.add_argument("--reasoning-output-tokens", type=int, default=None)
    receipt.add_argument("--total-tokens", type=int, default=None)
    receipt.add_argument("--duration-ms", type=float, default=None)

    clean = benchmark_sub.add_parser(
        "audit-clean-slate",
        help="Audit a Stage-2 clean-slate cold-start workspace, frontier model route, and live Stage-1 runtime capabilities.",
    )
    add_subcommand_format(clean)
    clean.add_argument("--workspace", required=True)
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
            _require_text_arg(args.model, "--model"),
            workload_class=_require_text_arg(args.workload_class, "--workload-class"),
            model_source=_require_text_arg(args.model_source, "--model-source"),
            effort=_optional_text_arg(args.effort, "--effort"),
            underlying_model=_optional_text_arg(args.underlying_model, "--underlying-model"),
            explicit_frontier_allowlist=_validate_text_list_arg(
                args.allow_frontier_model, "--allow-frontier-model"
            ),
        )
        out = {"ok": True, **payload}
        print_payload(out, output_format(args), render_frontier_model_qualification_markdown)
        return 1 if args.require_qualified and payload.get("qualified") is not True else 0

    if cmd == "metric-efficiency-receipt":
        metric_node_id = _require_text_arg(args.metric_node_id, "--metric-node-id")
        metric = _require_text_arg(args.metric, "--metric")
        unit = _require_text_arg(args.unit, "--unit")
        turn_index = _require_non_negative_int_arg(args.turn_index, "--turn-index")
        candidate_ref = _require_text_arg(args.candidate_ref, "--candidate-ref")
        acceptance_basis_ref = _optional_text_arg(
            args.acceptance_basis_ref, "--acceptance-basis-ref"
        )
        value = _require_finite_float_arg(args.value, "--value")
        runner_strategy = _require_text_arg(args.runner_strategy, "--runner-strategy")
        relative_variance = _optional_finite_float_arg(
            args.relative_variance, "--relative-variance", non_negative=True
        )
        acceptance_tree_json = _optional_path_arg(
            args.acceptance_tree_json, "--acceptance-tree-json"
        )
        prerequisite_gate_ids = _validate_text_list_arg(
            args.prerequisite_gate_id, "--prerequisite-gate-id"
        )
        failing_gate_ids = _validate_text_list_arg(
            args.failing_gate_id, "--failing-gate-id"
        )
        baseline_value = _optional_finite_float_arg(
            args.baseline_value, "--baseline-value"
        )
        previous_best_value = _optional_finite_float_arg(
            args.previous_best_value, "--previous-best-value"
        )
        recorded_at = _optional_text_arg(args.recorded_at, "--recorded-at")
        codex_rollout = _optional_path_arg(args.codex_rollout, "--codex-rollout")
        duration_ms = _optional_finite_float_arg(
            args.duration_ms, "--duration-ms", non_negative=True
        )
        gate_evaluations = _collect_cli_gate_evaluations(args)
        if codex_rollout is not None:
            if any(
                val is not None
                for val in (
                    args.cli_steps,
                    args.input_tokens,
                    args.cached_input_tokens,
                    args.cache_write_input_tokens,
                    args.output_tokens,
                    args.reasoning_output_tokens,
                    args.total_tokens,
                )
            ):
                raise ValueError(
                    "--codex-rollout/--session-rollout cannot be combined with manual "
                    "--cli-steps/--input-tokens/--cached-input-tokens/--cache-write-input-tokens/"
                    "--output-tokens/--reasoning-output-tokens/--total-tokens"
                )
            payload = build_acceptance_metric_efficiency_receipt(
                metric_node_id=metric_node_id,
                metric=metric,
                unit=unit,
                higher_is_better=args.higher_is_better,
                turn_index=turn_index,
                candidate_ref=candidate_ref,
                acceptance_basis_ref=acceptance_basis_ref,
                value=value,
                codex_rollout_path=codex_rollout,
                fallback_duration_ms=duration_ms,
                runner_strategy=runner_strategy,
                relative_variance=relative_variance,
                prerequisite_gate_ids=prerequisite_gate_ids,
                no_prerequisite_gates=args.no_prerequisite_gates,
                acceptance_tree_path=acceptance_tree_json,
                failing_gate_ids=failing_gate_ids,
                gate_evaluations=gate_evaluations,
                baseline_value=baseline_value,
                previous_best_value=previous_best_value,
                recorded_at=recorded_at,
            )
        else:
            if (
                args.cli_steps is None
                or args.input_tokens is None
                or args.output_tokens is None
                or duration_ms is None
            ):
                raise ValueError(
                    "Provide --codex-rollout/--session-rollout or explicit --cli-steps, --input-tokens, --output-tokens, and --duration-ms"
                )
            efficiency: dict[str, Any] = {
                "cli_steps": _require_non_negative_int_arg(args.cli_steps, "--cli-steps"),
                "input_tokens": _require_non_negative_int_arg(args.input_tokens, "--input-tokens"),
                "cached_input_tokens": _require_non_negative_int_arg(
                    0 if args.cached_input_tokens is None else args.cached_input_tokens,
                    "--cached-input-tokens",
                ),
                "cache_write_input_tokens": _require_non_negative_int_arg(
                    0 if args.cache_write_input_tokens is None else args.cache_write_input_tokens,
                    "--cache-write-input-tokens",
                ),
                "output_tokens": _require_non_negative_int_arg(args.output_tokens, "--output-tokens"),
                "reasoning_output_tokens": _require_non_negative_int_arg(
                    0 if args.reasoning_output_tokens is None else args.reasoning_output_tokens,
                    "--reasoning-output-tokens",
                ),
                "duration_ms": duration_ms,
            }
            if args.total_tokens is not None:
                efficiency["total_tokens"] = _require_non_negative_int_arg(
                    args.total_tokens, "--total-tokens"
                )
            payload = build_acceptance_metric_efficiency_receipt(
                metric_node_id=metric_node_id,
                metric=metric,
                unit=unit,
                higher_is_better=args.higher_is_better,
                turn_index=turn_index,
                candidate_ref=candidate_ref,
                acceptance_basis_ref=acceptance_basis_ref,
                value=value,
                efficiency=efficiency,
                runner_strategy=runner_strategy,
                relative_variance=relative_variance,
                prerequisite_gate_ids=prerequisite_gate_ids,
                no_prerequisite_gates=args.no_prerequisite_gates,
                acceptance_tree_path=acceptance_tree_json,
                failing_gate_ids=failing_gate_ids,
                gate_evaluations=gate_evaluations,
                baseline_value=baseline_value,
                previous_best_value=previous_best_value,
                recorded_at=recorded_at,
            )
        out = {"ok": True, **payload}
        print_payload(out, output_format(args), render_acceptance_metric_efficiency_markdown)
        return 0

    payload = audit_stage2_clean_slate_workspace(
        workspace=_require_path_arg(args.workspace, "--workspace"),
        model_id=_require_text_arg(args.model, "--model"),
        workload_class=_require_text_arg(args.workload_class, "--workload-class"),
        goal_prompt=_require_text_arg(
            args.goal_prompt, "--goal-prompt", allow_multiline=True
        ),
        effort=_optional_text_arg(args.effort, "--effort"),
        model_source=_require_text_arg(args.model_source, "--model-source"),
        explicit_frontier_allowlist=_validate_text_list_arg(
            args.allow_frontier_model, "--allow-frontier-model"
        ),
        runtime_control_plane_root=_optional_path_arg(
            args.runtime_control_plane_root, "--runtime-control-plane-root"
        ),
        max_scan_files=args.max_scan_files,
    )
    out = {"ok": True, **payload}
    print_payload(out, output_format(args), render_stage2_clean_slate_markdown)
    return 1 if args.require_ready and payload.get("ready") is not True else 0
