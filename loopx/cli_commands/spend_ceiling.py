"""Owner spend-ceiling policy readback and preview (M0)."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from ..control_plane.effect_runtime import effect_runtime_result
from ..history import load_registry
from ..paths import resolve_runtime_root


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
        if args.preview:
            if configuring or args.execute:
                raise ValueError("--preview does not write; do not combine it with configuration flags")
            if (args.observed_amount is None) != (args.observed_unit is None):
                raise ValueError("--observed-amount and --observed-unit go together")
            bound_flags = (
                args.launch_bound_amount,
                args.launch_bound_source,
                args.launch_bound_readback_id,
            )
            if any(v is not None for v in bound_flags) and not all(
                v is not None for v in bound_flags
            ):
                raise ValueError("a launch bound requires amount, source and readback id")
            operation = "preview"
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
        elif operation == "preview":
            if args.observed_amount is not None:
                payload["observed"] = {
                    "unit": args.observed_unit,
                    "observed": args.observed_amount,
                    "coverage": args.coverage or "complete",
                }
            if args.launch_bound_amount is not None:
                payload["launch_bound"] = {
                    "unit": args.observed_unit,
                    "amount": args.launch_bound_amount,
                    "source": args.launch_bound_source,
                    "readback_id": args.launch_bound_readback_id,
                }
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
