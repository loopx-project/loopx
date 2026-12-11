"""Managed-Turn spend-ceiling admission and settlement (RFC #10175, milestone 1).

Inactive unless ``turn run-once --spend-ceiling-guard`` opts this Turn in, so a
Goal without the flag behaves exactly as before. The admission takes a
reservation before the Host launches; settlement books the run's measured
usage so the hold releases only once that spend is visible in the run index.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from ..control_plane.effect_runtime import effect_runtime_result
from ..control_plane.quota.spend_observation import (
    _observe_admission,
    _pending_settlement_runs,
    _rule_bindings,
    _visible_run_usage,
)

TURN_SPEND_REQUEST_PREFIX = "turn-spend:"
TURN_COMPLETED_EVIDENCE = "turn_run_once_complete"
TURN_NOT_STARTED_EVIDENCE = "turn_host_not_started"


def turn_spend_request_id(turn_instance_id: str) -> str:
    """One idempotency key per Turn instance, so a retry replays its decision."""
    if not turn_instance_id.strip():
        raise ValueError("spend-ceiling admission requires a Turn instance id")
    return f"{TURN_SPEND_REQUEST_PREFIX}{turn_instance_id}"


def host_started_from_payload(payload: Mapping[str, Any]) -> bool:
    """Return whether the Host definitely started.

    A missing or non-boolean launch effect is treated as started so an
    uncertain execution keeps its reservation for a later measured settlement
    rather than releasing headroom that may already have been spent.
    """
    effects = payload.get("effects")
    if not isinstance(effects, Mapping):
        return True
    return effects.get("host_invoked") is not False


def launch_bound_from_args(args: Any) -> dict[str, Any] | None:
    """Decode an operator-declared, provider-enforced launch bound, if any."""
    amount = getattr(args, "spend_launch_bound_amount", None)
    if amount is None:
        return None
    unit = getattr(args, "spend_launch_bound_unit", None)
    source = getattr(args, "spend_launch_bound_source", None)
    readback_id = getattr(args, "spend_launch_bound_readback_id", None)
    if not unit or not source or not readback_id:
        raise ValueError(
            "--spend-launch-bound-amount requires -unit, -source and -readback-id"
        )
    if amount <= 0:
        raise ValueError("--spend-launch-bound-amount must be positive")
    if unit == "tokens" and float(amount) != int(amount):
        raise ValueError("a token launch bound must be a whole number of tokens")
    return {
        "unit": unit,
        "amount": int(amount) if unit == "tokens" else float(amount),
        "source": source,
        "readback_id": readback_id,
    }


def admit_turn_spend(
    *,
    runtime_root: Path,
    goal_id: str,
    agent_id: str | None,
    turn_instance_id: str,
    launch_bound: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Hold one managed Turn against every applicable ceiling rule.

    Observations and the settlement revision come from one index view, so a
    release by another request between this read and the locked write forces a
    re-read instead of grading stale usage against newer holds.
    """
    request_id = turn_spend_request_id(turn_instance_id)
    readback = effect_runtime_result(
        "quota.spend_ceiling.manage",
        {"runtime_root": str(runtime_root), "goal_id": goal_id,
         "agent_id": agent_id, "operation": "read"},
        retry_safe=True,
    )
    rules = [
        rule for rule in readback.get("contributing_rules") or []
        if isinstance(rule, Mapping)
    ]
    tracked = _pending_settlement_runs(readback)
    if rules:
        observations, visible = _observe_admission(
            runtime_root, goal_id, rules, tracked
        )
    else:
        observations, visible = {}, _visible_run_usage(
            runtime_root, goal_id, tracked
        )
    payload: dict[str, Any] = {
        "runtime_root": str(runtime_root),
        "goal_id": goal_id,
        "agent_id": agent_id,
        "operation": "admit",
        "request_id": request_id,
        "observations": observations,
    }
    if rules:
        payload["rule_bindings"] = _rule_bindings(rules)
        payload["expected_settlement_revision"] = int(
            readback.get("settlement_revision") or 0
        )
    if visible:
        payload["visible_run_usage"] = visible
    if launch_bound is not None:
        payload["launch_bound"] = dict(launch_bound)
    result = effect_runtime_result(
        "quota.spend_ceiling.manage", payload, retry_safe=True
    )
    decision = result.get("decision")
    decision = dict(decision) if isinstance(decision, Mapping) else {}
    return {
        "admitted": decision.get("decision") == "admit",
        "request_id": request_id,
        "decision": decision,
        "replay": result.get("replay") is True,
        "reservation": result.get("reservation"),
    }


def settle_or_release_turn_spend(
    *,
    runtime_root: Path,
    goal_id: str,
    agent_id: str | None,
    turn_instance_id: str,
    host_started: bool,
) -> dict[str, Any] | None:
    """Close this Turn's hold, or release it when the Host never launched.

    Usage the run index does not yet carry keeps the reservation in flight: the
    hold stays at its bound rather than being settled against an unmeasured
    zero. A operator can settle it later with the run's authoritative usage.
    """
    request_id = turn_spend_request_id(turn_instance_id)
    readback = effect_runtime_result(
        "quota.spend_ceiling.manage",
        {"runtime_root": str(runtime_root), "goal_id": goal_id,
         "agent_id": agent_id, "operation": "read"},
        retry_safe=True,
    )
    reservation = next(
        (r for r in readback.get("outstanding_reserved") or []
         if isinstance(r, Mapping) and r.get("request_id") == request_id),
        None,
    )
    if reservation is None:
        return None
    if not host_started:
        result = effect_runtime_result(
            "quota.spend_ceiling.manage",
            {"runtime_root": str(runtime_root), "goal_id": goal_id,
             "agent_id": agent_id, "operation": "release",
             "request_id": request_id,
             "terminal_evidence": TURN_NOT_STARTED_EVIDENCE},
            retry_safe=False,
        )
        return {
            "settled": False,
            "released": True,
            "reservation": result.get("reservation"),
        }
    unit = str(reservation.get("unit") or "tokens")
    run_id = turn_instance_id
    tracked = _pending_settlement_runs(readback)
    tracked.setdefault(run_id, set()).add(unit)
    rules = [
        rule for rule in readback.get("contributing_rules") or []
        if isinstance(rule, Mapping)
    ]
    if rules:
        observations, visible = _observe_admission(
            runtime_root, goal_id, rules, tracked
        )
    else:
        observations, visible = {}, _visible_run_usage(
            runtime_root, goal_id, tracked
        )
    actual = visible.get(run_id, {}).get(unit)
    if actual is None:
        # The run's usage row has not landed. Settlement needs a measured
        # amount; grading an unmeasured zero would release headroom it never
        # proved the run did not spend.
        return {
            "settled": False,
            "released": False,
            "reason": "run_usage_not_visible",
            "reservation": dict(reservation),
        }
    payload: dict[str, Any] = {
        "runtime_root": str(runtime_root),
        "goal_id": goal_id,
        "agent_id": agent_id,
        "operation": "settle",
        "request_id": request_id,
        "terminal_evidence": TURN_COMPLETED_EVIDENCE,
        "run_id": run_id,
        "actual_amount": actual,
        "observations": observations,
        "visible_run_usage": visible,
    }
    result = effect_runtime_result(
        "quota.spend_ceiling.manage", payload, retry_safe=False
    )
    return {
        "settled": True,
        "released": False,
        "usage_visible": True,
        "reservation": result.get("reservation"),
        "reason_code": result.get("reason_code"),
    }
