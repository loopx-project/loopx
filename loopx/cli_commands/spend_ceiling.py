"""Owner spend-ceiling policy readback, preview and reservation lifecycle."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from ..control_plane.effect_runtime import effect_runtime_result
from ..control_plane.quota.ledger_readback import (
    QUOTA_SLOT_SPENT_CLASSIFICATION,
    QUOTA_SLOT_VOIDED_CLASSIFICATION,
)
from ..control_plane.quota.usage_collector import UsageRowError, collect_usage_for_run
from ..control_plane.quota.usage_summary import build_usage_summary
from ..control_plane.runtime.time import now_utc, parse_timestamp
from ..history import load_index_snapshot, load_registry
from ..paths import resolve_runtime_root

from ..control_plane.quota.spend_observation import (
    _observe_admission,
    _pending_settlement_runs,
    _reservation_unit,
    _rule_bindings,
    _visible_run_usage,
)
def _render_spend_ceiling(result: dict[str, Any]) -> str:
    lines = [
        f"Goal: {result['goal_id']}",
        f"Scope: {result['agent_id'] or 'goal'}",
        f"Configuration revision: {result['configuration_revision']}",
    ]
    rule = result.get("rule")
    if not rule:
        lines.append("Spend ceiling: not configured")
    else:
        lines.append(
            f"Spend ceiling: {rule['amount']} {rule['unit']} per {rule['window']} "
            f"({rule['mode']} mode, unknown spend: {rule['unknown_spend']})"
        )
    decision = result.get("decision")
    if decision is not None:
        lines.append(
            f"Preview decision: {decision['decision']} ({decision['reason_code']})"
        )
        if decision.get("headroom_before") is not None:
            lines.append(f"Headroom before: {decision['headroom_before']}")
    lines.append(f"Enforcement: {result['enforcement']}")
    return "\n".join(lines)


def register_spend_ceiling_command(subparsers: Any, add_format: Any) -> None:
    p = subparsers.add_parser(
        "spend-ceiling",
        help="Inspect, configure or preview an opt-in measured spend ceiling.",
    )
    add_format(p)
    p.add_argument("--goal-id", required=True)
    p.add_argument("--agent-id", help="Omit for the Goal policy; falls back to it.")
    p.add_argument("--unit", choices=["tokens", "usd"])
    p.add_argument("--mode", choices=["hard", "soft"])
    p.add_argument("--window", choices=["24h", "7d"])
    p.add_argument("--amount", type=float)
    p.add_argument(
        "--unknown-spend",
        choices=["deny", "admit_with_warning"],
        help="Policy for unreadable measurement; defaults to deny.",
    )
    p.add_argument("--owner-reference", help="Reference to the explicit owner instruction.")
    p.add_argument(
        "--expected-revision",
        type=int,
        help="Exact configuration revision from readback; required for a change.",
    )
    p.add_argument(
        "--remove",
        action="store_true",
        help="Remove this scope's ceiling instead of configuring one.",
    )
    p.add_argument(
        "--approve-reduction",
        action="store_true",
        help="Record the owner's explicit authorization to lower this exact ceiling.",
    )
    p.add_argument(
        "--execute",
        action="store_true",
        help="Apply; otherwise preview the configuration change.",
    )
    p.add_argument(
        "--preview",
        action="store_true",
        help="Evaluate observed spend and an optional launch bound without writing.",
    )
    p.add_argument(
        "--admit",
        action="store_true",
        help="Write a reservation when the ceiling admits this launch.",
    )
    p.add_argument(
        "--settle",
        action="store_true",
        help="Settle a reservation with the actual spend.",
    )
    p.add_argument(
        "--release",
        action="store_true",
        help="Release a reservation with recorded terminal evidence.",
    )
    p.add_argument("--request-id", help="Reservation identity for admit, settle and release.")
    p.add_argument(
        "--run-id",
        help="Run whose usage row books the --settle amount; required for --settle.",
    )
    p.add_argument("--actual-amount", type=float, help="Actual spend for --settle.")
    p.add_argument(
        "--terminal-evidence",
        help="Host proof for --settle or --release (never a bare timestamp).",
    )
    p.add_argument(
        "--observed-amount",
        type=float,
        help="Caller-supplied observed spend for --preview (use with --observed-unit).",
    )
    p.add_argument(
        "--observed-unit",
        choices=["tokens", "usd"],
        help="Unit of --observed-amount.",
    )
    p.add_argument(
        "--coverage",
        choices=["complete", "partial", "unreadable"],
        help="Measurement coverage for --preview.",
    )
    p.add_argument(
        "--launch-bound-amount",
        type=float,
        help="Executable same-unit bound for this launch; hard mode requires it.",
    )
    p.add_argument(
        "--launch-bound-unit",
        choices=["tokens", "usd"],
        help="Unit of --launch-bound-amount; defaults to the observed unit.",
    )
    p.add_argument("--launch-bound-source", help="Who enforces the bound.")
    p.add_argument("--launch-bound-readback-id", help="Readback proving the bound was applied.")


def handle_spend_ceiling_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
    print_payload: Any,
    output_format: Any,
) -> int | None:
    if args.command != "spend-ceiling":
        return None
    try:
        registry = load_registry(registry_path)
        if args.goal_id not in {g.get("id") for g in registry.get("goals", [])}:
            raise ValueError("spend ceiling requires a registered Goal")
        root = resolve_runtime_root(
            registry, runtime_root_arg, registry_path=registry_path
        )
        configuring = (
            args.amount is not None
            or args.remove
            or args.unit is not None
            or args.mode is not None
            or args.window is not None
        )
        operations = [name for name in ("preview", "admit", "settle", "release") if getattr(args, name)]
        if len(operations) > 1:
            raise ValueError("choose one of --preview, --admit, --settle or --release")
        operation_flag = operations[0] if operations else None
        if operation_flag in {"settle", "release"}:
            if configuring:
                raise ValueError("--settle and --release do not configure policy")
            if args.request_id is None:
                raise ValueError(f"--{operation_flag} requires --request-id")
            if operation_flag == "settle" and args.actual_amount is None:
                raise ValueError("--settle requires --actual-amount")
            if operation_flag == "settle" and args.run_id is None:
                raise ValueError("--settle requires --run-id")
            if args.terminal_evidence is None:
                raise ValueError(f"--{operation_flag} requires --terminal-evidence")
            operation = operation_flag
        elif operation_flag in {"preview", "admit"}:
            if configuring or args.execute:
                raise ValueError(
                    f"--{args.admit and 'admit' or 'preview'} does not configure policy; "
                    "drop the configuration flags"
                )
            if (args.observed_amount is None) != (args.observed_unit is None):
                raise ValueError("--observed-amount and --observed-unit go together")
            if args.admit and args.request_id is None:
                raise ValueError("--admit requires --request-id")
            bound_flags = (
                args.launch_bound_amount,
                args.launch_bound_source,
                args.launch_bound_readback_id,
            )
            if any(v is not None for v in bound_flags) and not all(
                v is not None for v in bound_flags
            ):
                raise ValueError("a launch bound requires amount, source and readback id")
            operation = operation_flag or "preview"
        elif configuring:
            if args.amount is None and not args.remove:
                raise ValueError("configuration requires --amount or --remove")
            for name, value in (
                ("--unit", args.unit),
                ("--mode", args.mode),
                ("--window", args.window),
            ):
                if args.amount is not None and value is None:
                    raise ValueError(f"configuration requires {name}")
            if args.owner_reference is None:
                raise ValueError("configuration requires --owner-reference")
            if args.expected_revision is None:
                raise ValueError("configuration requires --expected-revision from readback")
            operation = "configure"
        else:
            if args.execute or args.approve_reduction:
                raise ValueError("configuration flags require a ceiling change")
            operation = "read"
        payload: dict[str, Any] = {
            "runtime_root": str(root),
            "goal_id": args.goal_id,
            "agent_id": args.agent_id,
            "operation": operation,
            "execute": args.execute,
        }
        if operation == "configure":
            payload.update(
                {
                    "remove": args.remove,
                    "unit": args.unit,
                    "mode": args.mode,
                    "window": args.window,
                    "amount": args.amount,
                    "unknown_spend": args.unknown_spend,
                    "owner_reference": args.owner_reference,
                    "expected_revision": args.expected_revision,
                    "approve_reduction": args.approve_reduction,
                }
            )
        elif operation in {"preview", "admit"}:
            rule_unit: str | None = None
            if args.observed_amount is not None:
                # An explicit amount describes the caller's own scope only.
                payload["observations"] = {
                    args.agent_id or "": {
                        "unit": args.observed_unit,
                        "observed": args.observed_amount,
                        "coverage": args.coverage or "complete",
                    }
                }
            else:
                readback = effect_runtime_result(
                    "quota.spend_ceiling.manage",
                    {"runtime_root": str(root), "goal_id": args.goal_id,
                     "agent_id": args.agent_id, "operation": "read"},
                    retry_safe=True,
                )
                rules = readback.get("contributing_rules") or []
                tracked = _pending_settlement_runs(readback)
                visible: dict[str, dict[str, float]]
                if rules:
                    rule_unit = str(rules[0].get("unit"))
                    observations, visible = _observe_admission(
                        root, args.goal_id, rules, tracked
                    )
                    payload["observations"] = observations
                    payload["rule_bindings"] = _rule_bindings(rules)
                    # Pin the settlement state the readback reported. Another
                    # request releasing a hold between this observation and the
                    # locked write must force a re-read, never a stale grade.
                    payload["expected_settlement_revision"] = int(
                        readback.get("settlement_revision") or 0
                    )
                else:
                    visible = _visible_run_usage(root, args.goal_id, tracked)
                if visible:
                    payload["visible_run_usage"] = visible
            if args.launch_bound_amount is not None:
                payload["launch_bound"] = {
                    "unit": args.launch_bound_unit or args.observed_unit or rule_unit,
                    "amount": args.launch_bound_amount,
                    "source": args.launch_bound_source,
                    "readback_id": args.launch_bound_readback_id,
                }
            if operation == "admit":
                payload["request_id"] = args.request_id
        elif operation in {"settle", "release"}:
            payload.update(
                {
                    "request_id": args.request_id,
                    "terminal_evidence": args.terminal_evidence,
                }
            )
            if operation == "settle":
                payload["actual_amount"] = args.actual_amount
                payload["run_id"] = args.run_id
                readback = effect_runtime_result(
                    "quota.spend_ceiling.manage",
                    {"runtime_root": str(root), "goal_id": args.goal_id,
                     "agent_id": args.agent_id, "operation": "read"},
                    retry_safe=True,
                )
                tracked = _pending_settlement_runs(readback)
                unit = _reservation_unit(readback, args.request_id)
                if unit is not None:
                    tracked.setdefault(str(args.run_id), set()).add(unit)
                rules = readback.get("contributing_rules") or []
                if rules:
                    # Settle releases a hold only from the same view that
                    # grades the aggregate; otherwise it stays held.
                    observations, visible = _observe_admission(
                        root, args.goal_id, rules, tracked
                    )
                    payload["observations"] = observations
                else:
                    visible = _visible_run_usage(root, args.goal_id, tracked)
                if visible:
                    payload["visible_run_usage"] = visible
        result = effect_runtime_result(
            "quota.spend_ceiling.manage",
            payload,
            retry_safe=operation != "configure",
        )
    except (OSError, ValueError, RuntimeError) as exc:
        print_payload(
            {"ok": False, "error": str(exc)}, output_format(args), lambda v: v["error"]
        )
        return 1
    print_payload(result, output_format(args), _render_spend_ceiling)
    return 0
