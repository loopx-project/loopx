"""Owner spend-ceiling policy readback, preview and reservation lifecycle."""

from __future__ import annotations

import argparse
from importlib import import_module
import math
from pathlib import Path
from typing import Any

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "effect_runtime_result": ("..control_plane.effect_runtime", "effect_runtime_result"),
    "_observe_admission": ("..control_plane.quota.spend_observation", "_observe_admission"),
    "_pending_settlement_runs": (
        "..control_plane.quota.spend_observation",
        "_pending_settlement_runs",
    ),
    "_reservation_unit": ("..control_plane.quota.spend_observation", "_reservation_unit"),
    "_rule_bindings": ("..control_plane.quota.spend_observation", "_rule_bindings"),
    "_visible_run_usage": ("..control_plane.quota.spend_observation", "_visible_run_usage"),
    "load_registry": ("..history", "load_registry"),
    "resolve_runtime_root": ("..paths", "resolve_runtime_root"),
    "validate_goal_id_path_segment": ("..paths", "validate_goal_id_path_segment"),
    "validated_registry_goals": ("..registry", "validated_registry_goals"),
}


def _lazy(name: str) -> Any:
    if name in globals():
        return globals()[name]
    spec = _LAZY_EXPORTS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = spec
    return getattr(import_module(module_name, __package__), attr_name)


def __getattr__(name: str) -> Any:
    return _lazy(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_EXPORTS))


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
    unqualified = result.get("unqualified_launchers") or []
    if unqualified:
        lines.append("Unqualified launchers:")
        for record in unqualified:
            breach = record.get("breach") or {}
            lines.append(
                f"  {record['profile_id']} ({record['unit']}): "
                f"{breach.get('actual')} > {breach.get('bound')}"
            )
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
    p.add_argument(
        "--requalify-launcher",
        action="store_true",
        help="Record owner evidence that a disqualified launcher applies its bound again.",
    )
    p.add_argument(
        "--launcher-profile",
        help="Opaque launcher profile id from unqualified_launchers.",
    )
    p.add_argument(
        "--requalification-evidence",
        help="Owner-provided evidence that the launcher now enforces its bound.",
    )


def _validate_finite_float(flag: str, value: float | None) -> None:
    if value is not None and not math.isfinite(value):
        raise ValueError(f"{flag} must be a finite number")


def _resolve_spend_ceiling_target(
    registry_path: Path,
    goal_id_arg: str,
    runtime_root_arg: str | None,
) -> tuple[str, Path]:
    if not isinstance(goal_id_arg, str) or not goal_id_arg.strip():
        raise ValueError("goal id is required")
    if goal_id_arg != goal_id_arg.strip():
        raise ValueError("goal id must not include leading or trailing whitespace")
    goal_id = _lazy("validate_goal_id_path_segment")(goal_id_arg)
    if runtime_root_arg is not None and (
        not isinstance(runtime_root_arg, str) or not runtime_root_arg.strip()
    ):
        raise ValueError("--runtime-root must not be blank")
    registry = _lazy("load_registry")(registry_path)
    goals = _lazy("validated_registry_goals")(registry)
    registered_ids: set[str] = set()
    for goal in goals:
        if not isinstance(goal, dict):
            raise ValueError("registry goals entries must be objects")
        gid = goal.get("id")
        if isinstance(gid, str):
            registered_ids.add(gid)
    if goal_id not in registered_ids:
        raise ValueError("spend ceiling requires a registered Goal")
    if runtime_root_arg is None and "common_runtime_root" in registry:
        configured_root = registry["common_runtime_root"]
        if configured_root is not None and (
            not isinstance(configured_root, str) or not configured_root.strip()
        ):
            raise ValueError("registry common_runtime_root must be a non-empty string")
    root = _lazy("resolve_runtime_root")(
        registry, runtime_root_arg, registry_path=registry_path
    )
    return goal_id, root


def _select_spend_ceiling_operation(args: argparse.Namespace) -> str:
    requalifying = args.requalify_launcher
    configuring = (
        not requalifying
        and (
            args.amount is not None
            or args.remove
            or args.unit is not None
            or args.mode is not None
            or args.window is not None
        )
    )
    has_config_only_flags = (
        args.execute
        or args.approve_reduction
        or args.owner_reference is not None
        or args.expected_revision is not None
        or args.unknown_spend is not None
    )
    has_admission_or_settlement_flags = any(
        value is not None
        for value in (
            args.request_id,
            args.run_id,
            args.actual_amount,
            args.terminal_evidence,
            args.observed_amount,
            args.observed_unit,
            args.coverage,
            args.launch_bound_amount,
            args.launch_bound_unit,
            args.launch_bound_source,
            args.launch_bound_readback_id,
        )
    )
    operations = [
        name
        for name in ("preview", "admit", "settle", "release", "requalify_launcher")
        if getattr(args, name)
    ]
    if len(operations) > 1:
        raise ValueError(
            "choose one of --preview, --admit, --settle, --release "
            "or --requalify-launcher"
        )
    operation_flag = operations[0] if operations else None
    if operation_flag == "requalify_launcher":
        if args.agent_id is not None:
            raise ValueError("--requalify-launcher is a Goal-scoped owner operation")
        if args.launcher_profile is None:
            raise ValueError("--requalify-launcher requires --launcher-profile")
        if args.unit is None:
            raise ValueError("--requalify-launcher requires --unit")
        if args.owner_reference is None:
            raise ValueError("--requalify-launcher requires --owner-reference")
        if args.requalification_evidence is None:
            raise ValueError("--requalify-launcher requires --requalification-evidence")
        return "requalify_launcher"
    if operation_flag in {"settle", "release"}:
        if configuring or has_config_only_flags:
            raise ValueError("--settle and --release do not configure policy")
        if args.request_id is None:
            raise ValueError(f"--{operation_flag} requires --request-id")
        if operation_flag == "settle" and args.actual_amount is None:
            raise ValueError("--settle requires --actual-amount")
        if operation_flag == "settle" and args.run_id is None:
            raise ValueError("--settle requires --run-id")
        if args.terminal_evidence is None:
            raise ValueError(f"--{operation_flag} requires --terminal-evidence")
        return operation_flag
    if operation_flag in {"preview", "admit"}:
        if configuring or has_config_only_flags:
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
        return operation_flag
    if configuring:
        if has_admission_or_settlement_flags:
            raise ValueError(
                "configuration cannot be combined with admission or settlement flags"
            )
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
        return "configure"
    if has_config_only_flags:
        raise ValueError("configuration flags require a ceiling change")
    if has_admission_or_settlement_flags:
        raise ValueError(
            "admission and settlement flags require --preview, --admit, --settle or --release"
        )
    return "read"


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
        for flag, value in (
            ("--amount", args.amount),
            ("--actual-amount", args.actual_amount),
            ("--observed-amount", args.observed_amount),
            ("--launch-bound-amount", args.launch_bound_amount),
        ):
            _validate_finite_float(flag, value)
        goal_id, root = _resolve_spend_ceiling_target(
            registry_path,
            args.goal_id,
            runtime_root_arg,
        )
        operation = _select_spend_ceiling_operation(args)
        payload: dict[str, Any] = {
            "runtime_root": str(root),
            "goal_id": goal_id,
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
                readback = _lazy("effect_runtime_result")(
                    "quota.spend_ceiling.manage",
                    {"runtime_root": str(root), "goal_id": goal_id,
                     "agent_id": args.agent_id, "operation": "read"},
                    retry_safe=True,
                )
                rules = readback.get("contributing_rules") or []
                tracked = _lazy("_pending_settlement_runs")(readback)
                visible: dict[str, dict[str, float]]
                if rules:
                    rule_unit = str(rules[0].get("unit"))
                    observations, visible = _lazy("_observe_admission")(
                        root, goal_id, rules, tracked
                    )
                    payload["observations"] = observations
                    payload["rule_bindings"] = _lazy("_rule_bindings")(rules)
                    # Pin the settlement state the readback reported. Another
                    # request releasing a hold between this observation and the
                    # locked write must force a re-read, never a stale grade.
                    payload["expected_settlement_revision"] = int(
                        readback.get("settlement_revision") or 0
                    )
                else:
                    visible = _lazy("_visible_run_usage")(root, goal_id, tracked)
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
        elif operation == "requalify_launcher":
            payload.update(
                {
                    "launcher_profile": {
                        "id": args.launcher_profile,
                        "unit": args.unit,
                    },
                    "owner_reference": args.owner_reference,
                    "requalification_evidence": args.requalification_evidence,
                }
            )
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
                readback = _lazy("effect_runtime_result")(
                    "quota.spend_ceiling.manage",
                    {"runtime_root": str(root), "goal_id": goal_id,
                     "agent_id": args.agent_id, "operation": "read"},
                    retry_safe=True,
                )
                tracked = _lazy("_pending_settlement_runs")(readback)
                unit = _lazy("_reservation_unit")(readback, args.request_id)
                if unit is not None:
                    tracked.setdefault(str(args.run_id), set()).add(unit)
                rules = readback.get("contributing_rules") or []
                if rules:
                    # Settle releases a hold only from the same view that
                    # grades the aggregate; otherwise it stays held.
                    observations, visible = _lazy("_observe_admission")(
                        root, goal_id, rules, tracked
                    )
                    payload["observations"] = observations
                else:
                    visible = _lazy("_visible_run_usage")(root, goal_id, tracked)
                if visible:
                    payload["visible_run_usage"] = visible
        result = _lazy("effect_runtime_result")(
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
