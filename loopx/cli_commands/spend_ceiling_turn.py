"""Managed-Turn spend-ceiling admission and settlement (RFC #10175, milestone 1).

Inactive unless ``turn run-once --spend-ceiling-guard`` opts this Turn in, so a
Goal without the flag behaves exactly as before. The admission takes a
reservation before the Host launches; settlement books the run's measured
usage so the hold releases only once that spend is visible in the run index.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from collections.abc import Mapping

from ..control_plane.effect_runtime import effect_runtime_result
from .host_bound_capability import (
    HostBoundCapabilityUnavailable,
    host_bound_capability,
)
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


HOST_LAUNCH_BOUND_SOURCE = "host-adapter:generic-cli"


def estimate_from_args(args: Any) -> dict[str, Any] | None:
    """Decode an operator spend estimate, which is advisory only.

    A configured number is not an executable bound (RFC section 1, decision 2).
    It therefore never satisfies a hard rule; soft mode may keep using it as
    the advisory figure it always was.
    """
    amount = getattr(args, "spend_estimate_amount", None)
    if amount is None:
        return None
    unit = getattr(args, "spend_estimate_unit", None)
    if not unit:
        raise ValueError("--spend-estimate-amount requires --spend-estimate-unit")
    if amount <= 0:
        raise ValueError("--spend-estimate-amount must be positive")
    if unit == "tokens" and float(amount) != int(amount):
        raise ValueError("a token spend estimate must be a whole number of tokens")
    return {
        "unit": unit,
        "amount": int(amount) if unit == "tokens" else float(amount),
        "source": "operator_estimate",
        # Typed fact the quota owner uses to keep an estimate out of hard
        # admission and out of the bounded hold on soft admission.
        "advisory": True,
    }


def host_launch_bound_from_args(
    args: Any,
    turn_instance_id: str,
    *,
    host_argv: list[str] | None = None,
    project_root: Path | None = None,
) -> dict[str, Any] | None:
    """Derive the executable bound the selected host launcher will apply.

    The bound belongs to the launch, not to the quota gate: the adapter must
    ship a capability declaration beside its launcher that names this exact
    command and the unit ceiling it enforces. The operator's ``--host-hard-``
    request stays a request; a host without the declaration is refused before
    any reservation or launch. The readback id is derived from the Turn
    instance id here, never supplied by the operator, and the adapter must
    echo it back or the result is rejected after the launch.
    """
    amount = getattr(args, "host_hard_token_budget", None)
    if amount is None:
        return None
    host = str(getattr(args, "host", "") or "")
    if host != "generic-cli":
        raise ValueError(
            "--host-hard-token-budget is only executable through --host generic-cli"
        )
    if amount <= 0 or float(amount) != int(amount):
        raise ValueError("--host-hard-token-budget must be a positive whole number of tokens")
    if not str(turn_instance_id or "").strip():
        raise ValueError("a host launch bound requires a Turn instance id")
    if host_argv is None:
        raise HostBoundCapabilityUnavailable(
            "a hard spend bound requires the exact Host launch command"
        )
    capability = host_bound_capability(
        host_argv, project_root=project_root or Path.cwd(),
    )
    maximum = capability["hard_bound"].get("tokens")
    if maximum is None:
        raise HostBoundCapabilityUnavailable(
            "selected Host launcher declares no token hard-bound capability"
        )
    if int(amount) > maximum:
        raise HostBoundCapabilityUnavailable(
            "--host-hard-token-budget exceeds the declared Host hard-bound ceiling"
        )
    return {
        "unit": "tokens",
        "amount": int(amount),
        "source": HOST_LAUNCH_BOUND_SOURCE,
        "readback_id": f"host-spend-bound:{turn_instance_id}",
        # The quota owner disqualifies this launcher after a measured breach
        # until an owner records requalification evidence. Profile identity is
        # opaque: the resolved launcher is hashed, never stored as a path.
        "launcher_profile": {
            "id": capability["launcher_profile"],
            "unit": "tokens",
        },
    }


def admit_turn_spend(
    *,
    runtime_root: Path,
    goal_id: str,
    agent_id: str | None,
    turn_instance_id: str,
    launch_bound: Mapping[str, Any] | None = None,
    advisory_estimate: Mapping[str, Any] | None = None,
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
    # The launcher's executable bound wins. With none, the request still
    # carries the operator estimate as a typed advisory fact so the quota
    # owner, not this caller, decides that hard admission needs a real bound.
    if launch_bound is not None:
        effective_bound = dict(launch_bound)
    elif advisory_estimate is not None:
        # This path only accepts an advisory estimate, so mark it as one even
        # when the caller passed the figure without the typed fact.
        effective_bound = dict(advisory_estimate)
        effective_bound["advisory"] = True
    else:
        effective_bound = None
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
    if effective_bound is not None:
        payload["launch_bound"] = effective_bound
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


def begin_turn_spend_launch(
    *,
    runtime_root: Path,
    goal_id: str,
    agent_id: str | None,
    turn_instance_id: str,
) -> dict[str, Any]:
    """Hand out this Turn's one launch permit inside the quota transaction.

    The quota owner flips ``launch_dispatch`` from ``pending`` to ``issued``
    under the store lock. A replay of a hold that already issued a launch is
    refused, so a retry after a lost Host readback cannot start a second
    process against the same reservation.
    """
    request_id = turn_spend_request_id(turn_instance_id)
    result = effect_runtime_result(
        "quota.spend_ceiling.manage",
        {"runtime_root": str(runtime_root), "goal_id": goal_id,
         "agent_id": agent_id, "operation": "begin_launch",
         "request_id": request_id},
        retry_safe=False,
    )
    return {
        "allowed": result.get("launch_allowed") is True,
        "reason_code": result.get("reason_code"),
        "reservation": result.get("reservation"),
    }


def settle_or_release_turn_spend(
    *,
    runtime_root: Path,
    goal_id: str,
    agent_id: str | None,
    turn_instance_id: str,
    host_started: bool,
    bound_readback_confirmed: bool = True,
) -> dict[str, Any] | None:
    """Close this Turn's hold, or release it when the Host never launched.

    Three facts decide this: the Host started, it reported measured usage, and
    its result read back the bound this launch carried. Usage the run index
    does not yet carry keeps the reservation in flight: the hold stays at its
    bound rather than being settled against an unmeasured zero. A visible
    usage row alone is not enough when the bound readback was rejected,
    missing or never produced (a crashed or truncated Host result), because
    settling then frees headroom for a launch whose ceiling is still unproven.
    The caller passes ``bound_readback_confirmed``, which only an explicit
    accepted echo satisfies; every other shape keeps the hold.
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
    if not bound_readback_confirmed:
        # The executor refused the Host result because it did not prove the
        # launched command applied this bound. Keep the issued hold at its
        # bound and report what usage is already recorded, so the operator can
        # settle it once reconciliation establishes the ceiling.
        return {
            "settled": False,
            "released": False,
            "reason": "spend_launch_bound_readback_unconfirmed",
            "actual": actual,
            "usage_visible": actual is not None,
            "reservation": dict(reservation),
        }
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


def prepare_turn_spend_ceiling_admission(
    args: Any,
    *,
    payload: dict[str, Any],
    runtime_root: Path,
) -> tuple[dict[str, Any] | None, str, dict[str, Any] | None, dict[str, Any] | None]:
    """Validate and admit a guarded Turn spend hold before Host execution.

    Returns ``(spend_admission, turn_instance_id, launch_bound, refusal_update)``.
    When ``refusal_update`` is non-None, the caller must update ``payload`` and
    refuse execution before launching any Host process.
    """
    if (
        getattr(args, "host_hard_token_budget", None) is not None
        and not getattr(args, "spend_ceiling_guard", False)
    ):
        return (
            None,
            "",
            None,
            {
                "mode": "run_once",
                "status": "spend_ceiling_unavailable",
                "execute": bool(args.execute),
                "executed": False,
                "spend_ceiling": {
                    "error": "--host-hard-token-budget requires --spend-ceiling-guard",
                    "reason_code": "spend_ceiling_guard_required",
                },
            },
        )

    if not (
        getattr(args, "spend_ceiling_guard", False)
        and args.execute
        and (payload.get("route") or {}).get("would_invoke_host") is True
    ):
        return None, "", None, None

    transaction = payload.get("transaction")
    transaction = transaction if isinstance(transaction, Mapping) else {}
    spend_turn_instance_id = str(
        transaction.get("turn_instance_id")
        or transaction.get("turn_key")
        or ""
    )
    try:
        spend_host_argv: list[str] | None = None
        spend_project = Path(args.project).expanduser().resolve()
        if args.host == "generic-cli":
            from .turn_host_request import prepare_turn_host_arguments
            from ..control_plane.turn_driver.command_validation import (
                build_loopx_turn_command_validator,
                normalize_host_argv,
            )

            _, spend_raw_argv, _ = prepare_turn_host_arguments(
                args,
                native_host_runner=None,
                native_session_binding_resolver=None,
                native_task_validator=None,
                validator_builder=build_loopx_turn_command_validator,
            )
            spend_host_argv = (
                normalize_host_argv(spend_raw_argv)
                if spend_raw_argv is not None else None
            )
        launch_bound = host_launch_bound_from_args(
            args,
            spend_turn_instance_id,
            host_argv=spend_host_argv,
            project_root=spend_project,
        )
        spend_admission = admit_turn_spend(
            runtime_root=runtime_root,
            goal_id=args.goal_id,
            agent_id=args.agent_id,
            turn_instance_id=spend_turn_instance_id,
            launch_bound=launch_bound,
            advisory_estimate=estimate_from_args(args),
        )
    except (OSError, ValueError, RuntimeError) as exc:
        from .host_bound_capability import HostBoundCapabilityUnavailable

        spend_error: dict[str, Any] = {"error": str(exc)}
        if isinstance(exc, HostBoundCapabilityUnavailable):
            spend_error["reason_code"] = "spend_launch_bound_unavailable"
        return (
            None,
            spend_turn_instance_id,
            None,
            {
                "mode": "run_once",
                "status": "spend_ceiling_unavailable",
                "execute": bool(args.execute),
                "executed": False,
                "spend_ceiling": spend_error,
            },
        )
    if spend_admission.get("admitted") is not True:
        return (
            spend_admission,
            spend_turn_instance_id,
            launch_bound,
            {
                "mode": "run_once",
                "status": "spend_ceiling_denied",
                "execute": bool(args.execute),
                "executed": False,
                "spend_ceiling": spend_admission.get("decision") or {},
            },
        )
    if launch_bound is not None:
        payload["spend_launch_bound"] = dict(launch_bound)
    if spend_admission.get("reservation") is not None:
        try:
            launch_permit = begin_turn_spend_launch(
                runtime_root=runtime_root,
                goal_id=args.goal_id,
                agent_id=args.agent_id,
                turn_instance_id=spend_turn_instance_id,
            )
        except (OSError, ValueError, RuntimeError) as exc:
            launch_permit = {
                "allowed": False,
                "reason_code": "spend_launch_already_issued",
                "error": str(exc),
            }
        if launch_permit.get("allowed") is not True:
            spend_error = {
                "decision": "deny",
                "reason_code": launch_permit.get("reason_code")
                or "spend_launch_already_issued",
                "reservation": launch_permit.get("reservation"),
            }
            if launch_permit.get("error"):
                spend_error["error"] = launch_permit["error"]
            return (
                spend_admission,
                spend_turn_instance_id,
                launch_bound,
                {
                    "mode": "run_once",
                    "status": "spend_ceiling_denied",
                    "execute": bool(args.execute),
                    "executed": False,
                    "spend_ceiling": spend_error,
                },
            )
    return spend_admission, spend_turn_instance_id, launch_bound, None


def finish_turn_spend_ceiling_settlement(
    args: Any,
    *,
    payload: dict[str, Any],
    runtime_root: Path,
    spend_admission: dict[str, Any] | None,
    spend_turn_instance_id: str,
    launch_bound: dict[str, Any] | None,
) -> None:
    """Settle or release an admitted spend hold after Turn execution."""
    if spend_admission is None or spend_admission.get("admitted") is not True:
        return
    try:
        settlement = settle_or_release_turn_spend(
            runtime_root=runtime_root,
            goal_id=args.goal_id,
            agent_id=args.agent_id,
            turn_instance_id=spend_turn_instance_id,
            host_started=host_started_from_payload(payload),
            bound_readback_confirmed=(
                launch_bound is None
                or payload.get("spend_launch_bound_readback") == "accepted"
            ),
        )
    except (OSError, ValueError, RuntimeError) as exc:
        settlement = {"settled": False, "error": str(exc)}
    if settlement is not None:
        payload["spend_ceiling_settlement"] = settlement
