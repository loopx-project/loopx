"""Public execution readback shared by preview, settlement and recovery paths."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from . import subagent_execution_topology as subagent
from .epoch_prefetch import project_epoch_prefetch_receipt
from .host_binding import managed_executor_payload_entry, managed_executor_remediation_projection
from .host_failure import project_host_failure
from .journal_store import LOOPX_TURN_JOURNAL_SCHEMA_VERSION
from .lane_fence import turn_lane_in_flight_projection
from .transaction import LOOPX_TURN_EXECUTION_SCHEMA_VERSION, TRANSACTION_PHASES
from .turn_contract_generated import LoopXTurnResultKind


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def project_codex_role_observation(journal: Mapping[str, Any], plan: Mapping[str, Any]) -> dict[str, Any]:
    if not _mapping(plan.get("host")).get("codex_role_preview"):
        return {}
    observation = _mapping(journal.get("codex_role_observation"))
    roles = list(_mapping(observation.get("sessions")))
    tokens = observation.get("token_usage")
    calls = _mapping(observation.get("native_calls"))
    native_calls = {}
    for role in ("controller", "worker"):
        call = _mapping(calls.get(role))
        if type(call.get("sequence")) is int and type(call.get("returned")) is bool:
            native_calls[role] = {
                "sequence": call["sequence"],
                "returned": call["returned"] or (role == "controller" and "typed_result" in (journal.get("completed_phases") or [])),
                **({"receipt_correction": True} if role == "controller" and call.get("receipt_correction") is True else {}),
            }
    return {"codex_role_preview": {
        "attempt": observation.get("attempt"),
        "observed_roles": roles,
        **({"native_calls": native_calls} if native_calls else {}),
        **({"token_usage": tokens, "unobserved_usage_roles": [role for role in roles if role not in tokens]}
           if isinstance(tokens, Mapping) else {}),
    }}


def deferred_progress_payload(
    plan: Mapping[str, Any],
    journal: Mapping[str, Any],
    effects: Mapping[str, bool],
    defer_progress_settlement: Callable[[], bool] | None,
) -> dict[str, Any] | None:
    if (
        defer_progress_settlement is None
        or journal.get("status") != "in_progress"
        or journal.get("result_kind") != LoopXTurnResultKind.VALIDATED_PROGRESS.value
        or journal.get("completed_phases") != list(TRANSACTION_PHASES[:3])
        or _mapping(journal.get("task_validation")).get("status") != "passed"
        or not defer_progress_settlement()
    ):
        return None
    # The delegation owner completes the bound Todo under the original
    # Stop and source fences before resuming this validated journal.
    return execution_payload(plan, journal, execute=True, replayed=False, effects=effects)


def preview_execution_payload(
    plan: Mapping[str, Any], host_projection: Mapping[str, Any], effects: Mapping[str, bool],
) -> dict[str, Any]:
    preview = {
        "schema_version": LOOPX_TURN_JOURNAL_SCHEMA_VERSION,
        "status": "preview",
        "host": host_projection,
        "result_kind": None,
        "receipt": None,
        "scheduler": {"disposition": "not_evaluated"},
    }
    return execution_payload(plan, preview, execute=False, replayed=False, effects=effects)


def empty_turn_effects() -> dict[str, bool]:
    return {
        "host_invoked": False,
        "state_written": False,
        "quota_spent": False,
        "scheduler_acknowledged": False,
    }


def execution_payload(
    plan: Mapping[str, Any],
    journal: Mapping[str, Any],
    *,
    execute: bool,
    replayed: bool,
    effects: Mapping[str, bool],
) -> dict[str, Any]:
    transaction = (
        plan.get("transaction") if isinstance(plan.get("transaction"), dict) else {}
    )
    turn_key = str(transaction.get("turn_key") or "")
    planned_host = plan.get("host") if isinstance(plan.get("host"), dict) else {}
    role_configuration = {}
    if not execute and journal.get("status") == "preview" and planned_host.get("codex_role_preview"):
        from .turn_journal_runtime import resolve_codex_role_configuration

        role_configuration["codex_role_configuration"] = resolve_codex_role_configuration(
            predecessor=planned_host.get("codex_role_predecessor"),
            requested=None,
            operator_input=planned_host.get("codex_role_operator_input") is True,
        )
    writeback = _mapping(journal.get("writeback"))
    todo_completion = _mapping(writeback.get("completion"))
    quota_spent = effects.get("quota_spent") is True or "quota_spend" in list(
        journal.get("completed_phases") or []
    )
    recovery = journal.get("recovery_audit")
    host_result = _mapping(journal.get("host_result"))
    receipt = _mapping(journal.get("receipt"))
    lineage = _mapping(receipt.get("lineage"))
    planned_route = _mapping(plan.get("route"))
    planned_selected_todo = _mapping(planned_route.get("selected_todo"))
    raw_delivery_outcome = writeback.get("delivery_outcome") or host_result.get("delivery_outcome")
    verified_delivery_outcome = (
        raw_delivery_outcome.strip()
        if isinstance(raw_delivery_outcome, str) and raw_delivery_outcome.strip()
        else None
    )
    raw_todo_id = (
        lineage.get("todo_id")
        or writeback.get("todo_id")
        or planned_selected_todo.get("todo_id")
    )
    verified_todo_id = (
        raw_todo_id.strip()
        if isinstance(raw_todo_id, str) and raw_todo_id.strip()
        else None
    )
    host_evidence = {
        field: list(host_result[field])
        for field in ("work_evidence", "validation_evidence")
        if isinstance(host_result.get(field), list)
        and host_result[field]
    }
    return {
        "ok": journal.get("status")
        in {
            "preview",
            "committed",
            "stopped",
            "scheduler_action_required",
        },
        "schema_version": LOOPX_TURN_EXECUTION_SCHEMA_VERSION,
        "mode": "run_once",
        "dry_run": not execute,
        "replayed": replayed,
        "resume_turn_key": turn_key,
        "journal_ref": f"turn:{turn_key.removeprefix('sha256:')[:16]}",
        "status": journal.get("status"),
        "execution_mode": planned_host.get("execution_mode"),
        "host": journal.get("host"),
        **managed_executor_payload_entry(plan),
        **project_codex_role_observation(journal, plan),
        **role_configuration,
        # Preview admission is an observation; execution receipts stay unchanged.
        **({"route": {
            "kind": plan["route"]["kind"],
            "selected_todo_id": (plan["route"].get("selected_todo") or {}).get("todo_id"),
            "would_invoke_host": plan["route"]["would_invoke_host"],
        }} if not execute else {}),
        "result_kind": journal.get("result_kind"),
        **({"delivery_outcome": verified_delivery_outcome} if verified_delivery_outcome else {}),
        **({"todo_id": verified_todo_id} if verified_todo_id else {}),
        **({"host_evidence": host_evidence} if host_evidence else {}),
        "validation": journal.get("task_validation"),
        **({"validation_stage": journal["validation_stage"]} if journal.get("validation_stage") else {}),
        **({"spend_launch_bound_readback": journal["spend_launch_bound_readback"]}
           if journal.get("spend_launch_bound_readback") in {"accepted", "rejected"} else {}),
        **({"session_binding_updated": journal["session_binding_updated"]}
           if "session_binding_updated" in journal else {}),
        "receipt": journal.get("receipt"),
        "scheduler": journal.get("scheduler"),
        **subagent.subagent_execution_payload_projection(journal),
        "effects": dict(effects),
        **({"admission": dict(journal["admission"])}
           if isinstance(journal.get("admission"), Mapping) else {}),
        **({"epoch_prefetch": project_epoch_prefetch_receipt(journal["epoch_prefetch"])}
           if isinstance(journal.get("epoch_prefetch"), Mapping) else {}),
        **({"quiet_turn": dict(journal["quiet_turn"])}
           if isinstance(journal.get("quiet_turn"), Mapping) else {}),
        "quota_slot_spend_count": 1 if quota_spent else 0,
        **(
            {"settlement_result": journal["settlement_result"]}
            if isinstance(journal.get("settlement_result"), Mapping)
            else {}
        ),
        **(
            {"post_settlement": journal["post_settlement"]}
            if isinstance(journal.get("post_settlement"), Mapping)
            else {}
        ),
        **({"todo_completion": todo_completion} if todo_completion else {}),
        **({"reason": journal.get("reason")} if journal.get("reason") else {}),
        **turn_lane_in_flight_projection(journal),
        **managed_executor_remediation_projection(journal),
        **project_host_failure(journal),
        **({"recovery": dict(recovery)} if isinstance(recovery, Mapping) else {}),
    }
