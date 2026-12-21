"""Owner spend-ceiling policy readback, preview and reservation lifecycle."""

from __future__ import annotations

import argparse
from importlib import import_module
import math
from pathlib import Path
from typing import Any

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "effect_runtime_result": ("..control_plane.effect_runtime", "effect_runtime_result"),
    "QUOTA_SLOT_SPENT_CLASSIFICATION": (
        "..control_plane.quota.ledger_readback",
        "QUOTA_SLOT_SPENT_CLASSIFICATION",
    ),
    "QUOTA_SLOT_VOIDED_CLASSIFICATION": (
        "..control_plane.quota.ledger_readback",
        "QUOTA_SLOT_VOIDED_CLASSIFICATION",
    ),
    "UsageRowError": ("..control_plane.quota.usage_collector", "UsageRowError"),
    "collect_usage_for_run": ("..control_plane.quota.usage_collector", "collect_usage_for_run"),
    "build_usage_summary": ("..control_plane.quota.usage_summary", "build_usage_summary"),
    "now_utc": ("..control_plane.runtime.time", "now_utc"),
    "parse_timestamp": ("..control_plane.runtime.time", "parse_timestamp"),
    "load_index_snapshot": ("..history", "load_index_snapshot"),
    "load_registry": ("..history", "load_registry"),
    "resolve_runtime_root": ("..paths", "resolve_runtime_root"),
    "validate_goal_id_path_segment": ("..paths", "validate_goal_id_path_segment"),
    "validated_registry_goals": ("..registry", "validated_registry_goals"),
}


def __getattr__(name: str) -> Any:
    spec = _LAZY_EXPORTS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = spec
    value = getattr(import_module(module_name, __package__), attr_name)
    globals()[name] = value
    return value


def _lazy(name: str) -> Any:
    return globals()[name] if name in globals() else __getattr__(name)


def _ledger_receipt_classifications() -> frozenset[str]:
    return frozenset(
        {
            _lazy("QUOTA_SLOT_SPENT_CLASSIFICATION"),
            _lazy("QUOTA_SLOT_VOIDED_CLASSIFICATION"),
        }
    )


def _usage_coverage(records: list[dict[str, Any]], window: str, unit: str) -> bool:
    """Require every run in the rule's window to carry the metric being bounded.

    Aggregates can be non-empty while another run in the same scope and window
    has no usage row, and a partial aggregate is not a measured upper bound.
    """
    from datetime import timedelta

    cutoff = _lazy("now_utc")() - (timedelta(hours=24) if window == "24h" else timedelta(days=7))
    receipt_classifications = _ledger_receipt_classifications()
    parse_ts = _lazy("parse_timestamp")
    collect_usage = _lazy("collect_usage_for_run")
    usage_row_error = _lazy("UsageRowError")
    for record in records:
        if str(record.get("classification") or "") in receipt_classifications:
            # Slot spend and void receipts adjust the ledger; they are not
            # measurement subjects and never carry usage. An unclassified run
            # is still a subject: if it carries no usage row the metric is
            # unmeasured and the window is partial.
            continue
        generated_at = parse_ts(record.get("generated_at"))
        if generated_at is None:
            return False
        if generated_at < cutoff:
            continue
        try:
            sample = collect_usage(record)
        except usage_row_error:
            return False
        if sample is None:
            return False
        if unit == "usd" and sample.cost_usd is None:
            return False
    return True


_UNREADABLE_SNAPSHOT = object()


def _spend_snapshot(runtime_root: Path, goal_id: str) -> Any:
    """Load the run index once so every derived measurement agrees.

    The window total and each pending settlement's per-run coverage must come
    from the same index view. Reading it twice lets a usage row land between
    the two reads: the aggregate would still exclude it while the run looks
    visible, and a hard ceiling would grade the next launch against a total
    that omits spend the run already booked.
    """
    index_path = runtime_root / "goals" / goal_id / "runs" / "index.jsonl"
    if not index_path.is_file():
        return None
    try:
        return _lazy("load_index_snapshot")(
            index_path,
            tolerate_undecodable=True,
            runs_dir=index_path.parent,
            goal_id=goal_id,
        )
    except (OSError, ValueError):
        return _UNREADABLE_SNAPSHOT


def _observe_scope(
    snapshot: Any, runtime_root: Path, goal_id: str, unit: str, window: str,
    agent_id: str | None = None, now: Any = None,
) -> dict[str, Any] | None:
    """Read one rule's own measured spend from an already loaded snapshot.

    A rule is compared against the history it actually constrains: the Goal
    rule over the Goal's runs, an agent rule over that agent's runs, and in the
    rule's own 24h or 7d window. ``build_usage_summary`` owns the token and
    cost aggregation, so a ceiling cannot disagree with the status surface.

    Absent history is ``None``. A hole in it is ``partial`` so hard mode fails
    closed instead of reading a fabricated zero: an undecodable or invalid
    index row, an illegal usage row, an unreadable quota event, a window with
    runs but no usage row, or a metric that was never observed.
    """
    if snapshot is _UNREADABLE_SNAPSHOT:
        return {"unit": unit, "observed": 0, "coverage": "unreadable"}
    if snapshot is None:
        return None
    records = [
        # The index is already scoped by its directory; pin the Goal id so a
        # row that omits it cannot fall into the aggregate "unknown-goal" bucket.
        {**record, "goal_id": record.get("goal_id") or goal_id}
        for record in snapshot.records
        if agent_id is None or record.get("agent_id") == agent_id
    ]
    partial = bool(snapshot.invalid_count)
    try:
        summary = _lazy("build_usage_summary")(
            {"runs": records}, parse_timestamp=_lazy("parse_timestamp"),
            runtime_root=runtime_root, now=now,
        )
    except (OSError, ValueError, _lazy("UsageRowError")):
        # A present but illegal usage row is an unmeasured row, never zero.
        return {"unit": unit, "observed": 0, "coverage": "partial"}
    complete_usage = _usage_coverage(records, window, unit)
    bucket = next(
        (row for row in summary.get("goals") or []
         if str(row.get("goal_id")) == goal_id),
        None,
    )
    if bucket is None:
        return {"unit": unit, "observed": 0,
                "coverage": "partial" if partial or not complete_usage else "complete"}
    if partial or not complete_usage or int(bucket.get(f"unreadable_event_count_{window}") or 0):
        coverage = "partial"
    else:
        coverage = "complete"
    if int(bucket.get(f"runs_{window}") or 0) == 0:
        # Nothing ran in this scope and window, so zero spend is measured.
        return {"unit": unit, "observed": 0, "coverage": coverage}
    if unit == "tokens":
        inputs = bucket.get(f"input_tokens_{window}")
        outputs = bucket.get(f"output_tokens_{window}")
        if inputs is None and outputs is None:
            # Runs exist but none carries a usage row: spend is unknown.
            return {"unit": unit, "observed": 0, "coverage": "partial"}
        return {"unit": unit, "observed": int(inputs or 0) + int(outputs or 0),
                "coverage": coverage}
    cost = bucket.get(f"cost_usd_{window}")
    if cost is None:
        # No priced run in the window: there is no upper bound to compare.
        return {"unit": unit, "observed": 0, "coverage": "partial"}
    return {"unit": unit, "observed": float(cost), "coverage": coverage}


def _observed_spend(
    runtime_root: Path, goal_id: str, unit: str, window: str,
    agent_id: str | None = None,
) -> dict[str, Any] | None:
    """Read one rule's spend from a fresh index snapshot."""
    return _observe_scope(
        _spend_snapshot(runtime_root, goal_id), runtime_root, goal_id, unit, window,
        agent_id)


def _observed_for_rules(
    runtime_root: Path, goal_id: str, rules: list[dict[str, Any]],
) -> dict[str, dict[str, Any] | None]:
    """One observation per applicable rule scope, keyed by ``agent_id ?? ""``."""
    return _observe_for_rules(
        _spend_snapshot(runtime_root, goal_id), runtime_root, goal_id, rules)


def _observe_for_rules(
    snapshot: Any, runtime_root: Path, goal_id: str, rules: list[dict[str, Any]],
    now: Any = None,
) -> dict[str, dict[str, Any] | None]:
    """Derive every scope observation from one snapshot."""
    observations: dict[str, dict[str, Any] | None] = {}
    for rule in rules:
        agent_id = rule.get("agent_id")
        key = str(agent_id) if agent_id is not None else ""
        if key in observations:
            continue
        observations[key] = _observe_scope(
            snapshot, runtime_root, goal_id, str(rule.get("unit")), str(rule.get("window")),
            agent_id=str(agent_id) if agent_id is not None else None, now=now,
        )
    return observations


def _visible_run_usage(
    runtime_root: Path, goal_id: str, tracked: dict[str, set[str]],
) -> dict[str, dict[str, Any]]:
    """Usage rows a fresh index snapshot already holds for tracked runs."""
    return _visible_from_snapshot(
        _spend_snapshot(runtime_root, goal_id), tracked, set()
    )


def _observe_admission(
    runtime_root: Path, goal_id: str, rules: list[dict[str, Any]],
    tracked: dict[str, set[str]],
) -> tuple[dict[str, dict[str, Any] | None], dict[str, dict[str, Any]]]:
    """One index view for both the window totals and pending settlements.

    Grade and release from the same snapshot and the same clock; a usage row
    that lands later simply leaves the hold in place until the next
    consistent read. Each window flag below is derived from the instant the
    totals used, so a run cannot be "inside" one view and "outside" another.
    """
    snapshot = _spend_snapshot(runtime_root, goal_id)
    current = _lazy("now_utc")()
    windows = {
        str(rule.get("window")) for rule in rules if rule.get("window")
    }
    return (
        _observe_for_rules(snapshot, runtime_root, goal_id, rules, now=current),
        _visible_from_snapshot(snapshot, tracked, windows, now=current),
    )


def _visible_from_snapshot(
    snapshot: Any, tracked: dict[str, set[str]], windows: set[str],
    now: Any = None,
) -> dict[str, dict[str, Any]]:
    """Usage rows the loaded snapshot holds for tracked runs.

    A settled reservation releases headroom only once the run's own row is
    visible with the settled amount; until then the caller keeps the hold.
    Each row also records whether it is still inside the rule windows the
    totals were measured in: a run older than the window is not part of that
    rule's total, so its hold must not keep occupying headroom forever. Only
    pending settlement run ids are tracked, so the payload stays bounded.
    """
    if not tracked or snapshot is None or snapshot is _UNREADABLE_SNAPSHOT:
        return {}
    from datetime import timedelta

    current = now if now is not None else _lazy("now_utc")()
    cutoffs = {
        window: current - (
            timedelta(hours=24) if window == "24h" else timedelta(days=7)
        )
        for window in windows
    }
    visible: dict[str, dict[str, Any]] = {}
    collect_usage = _lazy("collect_usage_for_run")
    usage_row_error = _lazy("UsageRowError")
    parse_ts = _lazy("parse_timestamp")
    for record in snapshot.records:
        run_id = record.get("run_id")
        if not isinstance(run_id, str) or run_id not in tracked:
            continue
        try:
            sample = collect_usage(record)
        except usage_row_error:
            continue
        if sample is None:
            continue
        amounts: dict[str, Any] = visible.setdefault(run_id, {})
        if "tokens" in tracked[run_id]:
            amounts["tokens"] = float(sample.input_tokens + sample.output_tokens)
        if "usd" in tracked[run_id] and sample.cost_usd is not None:
            amounts["usd"] = float(sample.cost_usd)
        generated_at = parse_ts(record.get("generated_at"))
        if cutoffs and generated_at is not None:
            # An unparseable timestamp leaves the window unmarked; the store
            # then keeps the hold instead of assuming the run is out.
            amounts["windows"] = {
                window: generated_at >= cutoff
                for window, cutoff in cutoffs.items()
            }
    return visible


def _pending_settlement_runs(readback: dict[str, Any]) -> dict[str, set[str]]:
    """Run ids whose settled usage has not yet appeared in the index."""
    tracked: dict[str, set[str]] = {}
    for reservation in readback.get("outstanding_reserved") or []:
        if not isinstance(reservation, dict):
            continue
        run_id = reservation.get("run_id")
        if not run_id or reservation.get("usage_visible") is not False:
            continue
        tracked.setdefault(str(run_id), set()).add(str(reservation.get("unit")))
    return tracked


def _reservation_unit(readback: dict[str, Any], request_id: str | None) -> str | None:
    for reservation in readback.get("outstanding_reserved") or []:
        if isinstance(reservation, dict) and reservation.get("request_id") == request_id:
            unit = reservation.get("unit")
            if isinstance(unit, str):
                return unit
    return None


def _rule_bindings(rules: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Pin each observation to the policy revision it was measured against.

    The reservation write re-reads the current rules under its lock. Passing
    this fingerprint lets that transaction reject an observation read before a
    window change instead of grading the old count against the new window.
    """
    bindings: dict[str, dict[str, Any]] = {}
    for rule in rules:
        agent_id = rule.get("agent_id")
        key = str(agent_id) if agent_id is not None else ""
        bindings.setdefault(key, {
            "revision": rule.get("revision"),
            "window": rule.get("window"),
            "unit": rule.get("unit"),
            "amount": rule.get("amount"),
            "mode": rule.get("mode"),
        })
    return bindings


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
    configuring = (
        args.amount is not None
        or args.remove
        or args.unit is not None
        or args.mode is not None
        or args.window is not None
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
        name for name in ("preview", "admit", "settle", "release") if getattr(args, name)
    ]
    if len(operations) > 1:
        raise ValueError("choose one of --preview, --admit, --settle or --release")
    operation_flag = operations[0] if operations else None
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
                tracked = _pending_settlement_runs(readback)
                visible: dict[str, dict[str, float]]
                if rules:
                    rule_unit = str(rules[0].get("unit"))
                    observations, visible = _observe_admission(
                        root, goal_id, rules, tracked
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
                    visible = _visible_run_usage(root, goal_id, tracked)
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
                readback = _lazy("effect_runtime_result")(
                    "quota.spend_ceiling.manage",
                    {"runtime_root": str(root), "goal_id": goal_id,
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
                        root, goal_id, rules, tracked
                    )
                    payload["observations"] = observations
                else:
                    visible = _visible_run_usage(root, goal_id, tracked)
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
