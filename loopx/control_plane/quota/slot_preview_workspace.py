"""Thin adapter delegating slot preview workspace gating and payload projection to TypeScript."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast

from .. import effect_runtime as _ts_slot_preview_runtime
from ..effect_program import (
    SettlementFailure,
    SettlementIdentity,
    SettlementReceipt,
    settlement_result_payload,
)

if TYPE_CHECKING:
    from .slot_preview_settlement import PreviewSettlementResult

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "build_delivery_workspace_guard": ("loopx.control_plane.agents.workspace_guard", "build_delivery_workspace_guard"),
    "delivery_workspace_identity": ("loopx.control_plane.agents.workspace_guard", "delivery_workspace_identity"),
    "normalize_todo_claimed_by": ("loopx.control_plane.todos.contract", "normalize_todo_claimed_by"),
    "_int_number": ("loopx.control_plane.quota.ledger_readback", "_int_number"),
    "LEGACY_SETTLEMENT_RECEIPT_EVIDENCE_SCHEMA_VERSION": ("loopx.control_plane.quota.settlement_workspace_causality", "LEGACY_SETTLEMENT_RECEIPT_EVIDENCE_SCHEMA_VERSION"),
    "completed_todo_workspace_causality": ("loopx.control_plane.quota.settlement_workspace_causality", "completed_todo_workspace_causality"),
    "resolve_settlement_workspace_requirement": ("loopx.control_plane.quota.settlement_workspace_causality", "resolve_settlement_workspace_requirement"),
    "PreviewSettlementResult": ("loopx.control_plane.quota.slot_preview_settlement", "PreviewSettlementResult"),
}


def _resolve(name: str) -> object:
    if name in globals():
        return globals()[name]
    target = _LAZY_IMPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    module = import_module(module_name)
    return getattr(module, attr_name)


def __getattr__(name: str) -> object:
    return _resolve(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_IMPORTS))


class _SettlementReceiptCarrier(Protocol):
    @property
    def failure(self) -> SettlementFailure | None: ...

    @property
    def receipts(self) -> tuple[SettlementReceipt, ...]: ...


@dataclass(frozen=True, slots=True)
class DeliveryWorkspacePreviewState:
    """Evaluated workspace gating and causality metadata for one preview."""

    delivery_workspace: dict[str, object] | None = None
    delivery_workspace_causality: dict[str, str] | None = None
    settlement_workspace_requirement: dict[str, str] | None = None
    delivery_workspace_validated: bool = False
    failure_preview: dict[str, object] | None = None


def _legacy_settlement_evidence(
    settlement_identity: SettlementIdentity,
    settlement_result: _SettlementReceiptCarrier | None,
    delivery_completion_run: Mapping[str, object] | None,
) -> dict[str, object] | None:
    if settlement_result is None or settlement_result.failure is not None:
        return None
    return {
        "schema_version": cast(str, _resolve("LEGACY_SETTLEMENT_RECEIPT_EVIDENCE_SCHEMA_VERSION")),
        "settlement_effect_id": settlement_identity.effect_id,
        "delivery_workspace_present": bool(
            isinstance(delivery_completion_run, Mapping)
            and delivery_completion_run.get("delivery_workspace") is not None
        ),
        "receipts": [
            {
                "step_kind": receipt.step_kind.value,
                "status": receipt.status,
                "effect_id": receipt.effect_id,
            }
            for receipt in settlement_result.receipts
        ],
    }


def _attach_before(
    preview: object,
    before: Mapping[str, object],
) -> dict[str, object] | None:
    if not isinstance(preview, dict):
        return None
    merged: dict[str, object] = dict(preview)
    merged["before"] = before
    return merged


def preview_failure_payload(
    *,
    goal_id: str,
    slots: int,
    agent_id: str | None,
    reason: object,
    before: Mapping[str, object],
    extra: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Construct one normalized dry-run spend failure preview payload."""
    payload: dict[str, object] = {
        "ok": False,
        "mode": "spend-slot",
        "dry_run": True,
        "goal_id": goal_id,
        "slots": slots,
        "agent_id": agent_id,
        "appended": False,
        "registry_mutated": False,
        "reason": reason,
        "before": before,
        "after": None,
    }
    if extra:
        payload.update(extra)
    return payload


def repair_settlement_workspace_causality(
    status_payload: Mapping[str, object],
    *,
    goal_id: str,
    settlement_identity: SettlementIdentity | None,
    causality: dict[str, str] | None,
) -> dict[str, str] | None:
    """Recover workspace causality from a completed Todo contract when unknown."""
    requirement = str((causality or {}).get("requirement") or "")
    if settlement_identity is None or requirement not in {"", "unknown"}:
        return causality
    completed_fn = cast(
        Callable[..., dict[str, object] | None],
        _resolve("completed_todo_workspace_causality"),
    )
    repaired = completed_fn(
        status_payload,
        goal_id=goal_id,
        todo_id=settlement_identity.todo_id,
        source=(
            "current_todo_contract_repair"
            if requirement == "unknown"
            else "completed_todo_contract_fallback"
        ),
    )
    if str((repaired or {}).get("requirement") or "") == "unknown":
        return causality
    return repaired or causality


def settlement_workspace_requirement(
    delivery_workspace_causality: dict[str, str] | None,
    settlement_identity: SettlementIdentity | None,
    settlement_result: _SettlementReceiptCarrier | None,
    delivery_completion_run: Mapping[str, object] | None,
) -> dict[str, str] | None:
    """Resolve the TypeScript-owned workspace requirement for a settled turn."""
    if settlement_identity is None:
        return None
    resolve_req_fn = cast(
        Callable[..., str | None],
        _resolve("resolve_settlement_workspace_requirement"),
    )
    return resolve_req_fn(
        delivery_workspace_causality,
        settlement_binding_kind=settlement_identity.binding_kind.value,
        legacy_settlement_evidence=_legacy_settlement_evidence(
            settlement_identity, settlement_result, delivery_completion_run
        ),
    )


def workspace_requirement_value(
    requirement_payload: Mapping[str, object] | None,
    delivery_workspace_causality: Mapping[str, object] | None,
) -> str:
    """Extract the effective requirement string from workspace causality payloads."""
    return str(
        (requirement_payload or {}).get("requirement")
        or (delivery_workspace_causality or {}).get("requirement")
        or ""
    )


def missing_delivery_workspace_preview(
    *,
    delivery_workspace_causality: dict[str, str] | None,
    requirement_payload: dict[str, str] | None,
    delivery_workspace: dict[str, object] | None,
    goal_id: str,
    slots: int,
    agent_id: str | None,
    before: Mapping[str, object],
) -> dict[str, object] | None:
    """Return a failure preview when a required delivery workspace snapshot is missing."""
    identity_fn = cast(
        Callable[[Mapping[str, object] | None], str | None],
        _resolve("delivery_workspace_identity"),
    )
    result = _ts_slot_preview_runtime.effect_runtime_result(
        "quota.slot_preview.evaluate",
        {
            "action": "missing_delivery_workspace_preview",
            "causality": delivery_workspace_causality,
            "requirement_payload": requirement_payload,
            "delivery_workspace": delivery_workspace,
            "has_delivery_workspace_identity": bool(
                identity_fn(delivery_workspace)
            ),
            "goal_id": goal_id,
            "slots": slots,
            "agent_id": agent_id,
        },
    )
    return _attach_before(result.get("preview"), before)


def workspace_repair_blocks_spend(
    before: Mapping[str, object],
    *,
    delivery_workspace_validated: bool,
    delivery_run: Mapping[str, object] | None,
    settlement_identity: SettlementIdentity | None,
    workspace_requirement: str,
) -> bool:
    """Keep the current workspace guard separate from an original settlement."""
    result = _ts_slot_preview_runtime.effect_runtime_result(
        "quota.slot_preview.evaluate",
        {
            "action": "workspace_repair_blocks_spend",
            "effective_action": str(before.get("effective_action") or ""),
            "workspace_repair_allowed": before.get("workspace_repair_allowed") is True,
            "delivery_workspace_validated": delivery_workspace_validated,
            "has_delivery_run": delivery_run is not None,
            "has_settlement_identity": settlement_identity is not None,
            "workspace_requirement": workspace_requirement,
        },
    )
    return result.get("blocks") is True


def evaluate_delivery_workspace_preview(
    status_payload: Mapping[str, object],
    *,
    goal_id: str,
    slots: int,
    agent_id: str | None,
    workspace_path: Path | None,
    before: Mapping[str, object],
    settlement_identity: SettlementIdentity | None,
    settlement_result: _SettlementReceiptCarrier | None,
    causality: dict[str, str] | None,
    delivery_completion_run: dict[str, object] | None,
    safe_bypass_requested: bool,
) -> DeliveryWorkspacePreviewState:
    """Evaluate workspace causality, snapshot sufficiency, and workspace guards."""
    repaired_causality = repair_settlement_workspace_causality(
        status_payload,
        goal_id=goal_id,
        settlement_identity=settlement_identity,
        causality=causality,
    )
    raw_workspace_obj = (
        delivery_completion_run.get("delivery_workspace")
        if isinstance(delivery_completion_run, dict)
        else None
    )
    raw_delivery_workspace = (
        cast(dict[str, object], raw_workspace_obj)
        if isinstance(raw_workspace_obj, dict)
        else None
    )
    identity_fn = cast(
        Callable[[Mapping[str, object] | None], str | None],
        _resolve("delivery_workspace_identity"),
    )
    has_identity = bool(identity_fn(raw_delivery_workspace))
    skip_guard = str((repaired_causality or {}).get("requirement") or "") == "not_required"
    build_guard_fn = cast(
        Callable[..., dict[str, object]],
        _resolve("build_delivery_workspace_guard"),
    )
    delivery_workspace_guard = (
        build_guard_fn(
            delivery_completion_run,
            agent_id=agent_id,
            current_path=workspace_path,
        )
        if delivery_completion_run and has_identity and not skip_guard
        else None
    )
    result = _ts_slot_preview_runtime.effect_runtime_result(
        "quota.slot_preview.evaluate",
        {
            "action": "evaluate_workspace_preview",
            "goal_id": goal_id,
            "slots": slots,
            "agent_id": agent_id,
            "causality": repaired_causality,
            "settlement_binding_kind": (
                settlement_identity.binding_kind.value
                if settlement_identity is not None
                else None
            ),
            "legacy_settlement_evidence": (
                _legacy_settlement_evidence(
                    settlement_identity, settlement_result, delivery_completion_run
                )
                if settlement_identity is not None
                else None
            ),
            "has_delivery_run": delivery_completion_run is not None,
            "delivery_workspace": raw_delivery_workspace,
            "has_delivery_workspace_identity": has_identity,
            "delivery_workspace_guard": delivery_workspace_guard,
            "safe_bypass_requested": safe_bypass_requested,
            "before_effective_action": str(before.get("effective_action") or ""),
            "before_workspace_repair_allowed": (
                before.get("workspace_repair_allowed") is True
            ),
        },
    )
    failure_preview = _attach_before(result.get("failure_preview"), before)
    if failure_preview is not None:
        return DeliveryWorkspacePreviewState(failure_preview=failure_preview)
    raw_ws = result.get("delivery_workspace")
    raw_causality = result.get("delivery_workspace_causality")
    raw_req = result.get("settlement_workspace_requirement")
    return DeliveryWorkspacePreviewState(
        delivery_workspace=cast(dict[str, object], raw_ws) if isinstance(raw_ws, dict) else None,
        delivery_workspace_causality=(
            cast(dict[str, str], raw_causality) if isinstance(raw_causality, dict) else None
        ),
        settlement_workspace_requirement=(
            cast(dict[str, str], raw_req) if isinstance(raw_req, dict) else None
        ),
        delivery_workspace_validated=result.get("delivery_workspace_validated") is True,
    )


def queue_item_for_goal(
    status_payload: Mapping[str, object],
    *,
    goal_id: str,
) -> dict[str, object]:
    """Return the attention-queue item matching ``goal_id``, or an empty dict."""
    queue = status_payload.get("attention_queue")
    queue_items = queue.get("items") if isinstance(queue, dict) else None
    if not isinstance(queue_items, list):
        return {}
    for item in queue_items:
        if isinstance(item, dict) and str(item.get("goal_id") or "") == goal_id:
            return cast(dict[str, object], item)
    return {}


def set_quota_for_goal(
    status_payload: dict[str, object],
    *,
    goal_id: str,
    quota: Mapping[str, object],
) -> None:
    """Overwrite a Goal's projected quota snapshot in both history and queue entries."""
    run_history = status_payload.get("run_history")
    run_goals = run_history.get("goals") if isinstance(run_history, dict) else None
    if isinstance(run_goals, list):
        for goal in run_goals:
            if isinstance(goal, dict) and str(goal.get("id") or "") == goal_id:
                goal["quota"] = dict(quota)
    queue = status_payload.get("attention_queue")
    queue_items = queue.get("items") if isinstance(queue, dict) else None
    if isinstance(queue_items, list):
        for item in queue_items:
            if isinstance(item, dict) and str(item.get("goal_id") or "") == goal_id:
                item["quota"] = dict(quota)
                project_asset = item.get("project_asset")
                if isinstance(project_asset, dict) and project_asset:
                    project_asset["quota"] = dict(quota)


def build_preview_success_payload(
    status_payload: Mapping[str, object],
    *,
    goal_id: str,
    slots: int,
    agent_id: str | None,
    before: Mapping[str, object],
    before_quota: Mapping[str, object],
    after_decision: Callable[[dict[str, object]], dict[str, object]],
    quota_status_builder: Callable[..., dict[str, object]],
    todo_id: str | None,
    replan_obligation_id: str | None,
    settlement_identity: SettlementIdentity | None,
    settlement_result: PreviewSettlementResult | None,
    delivery_completion_run: Mapping[str, object] | None,
    workspace_state: DeliveryWorkspacePreviewState,
    safe_bypass_spend: bool,
    self_repair_spend: bool,
    capability_repair_spend: bool,
    delivery_completion_spend: bool,
) -> dict[str, object]:
    """Project before -> after quota status and build the admitted spend preview."""
    queue_item = queue_item_for_goal(status_payload, goal_id=goal_id)
    after_status = deepcopy(dict(status_payload))
    int_number = cast(Callable[..., int], _resolve("_int_number"))
    after_goal: dict[str, object] = {
        "quota": {
            **before_quota,
            "spent_slots": int_number(before_quota.get("spent_slots"), default=0) + slots,
        }
    }
    after_quota = quota_status_builder(
        after_goal,
        waiting_on=str(before.get("waiting_on") or ""),
        severity=str(queue_item.get("severity") or ""),
        lifecycle_phase=before.get("lifecycle_phase") or queue_item.get("lifecycle_phase"),
        lifecycle_flags=before.get("lifecycle_flags") or queue_item.get("lifecycle_flags"),
        status=before.get("status") or queue_item.get("status"),
    )
    set_quota_for_goal(after_status, goal_id=goal_id, quota=after_quota)
    after = after_decision(after_status)

    delivery_summary = (
        {
            "generated_at": delivery_completion_run.get("generated_at"),
            "classification": delivery_completion_run.get("classification"),
            "recommended_action": delivery_completion_run.get("recommended_action"),
        }
        if delivery_completion_run
        else None
    )
    result = _ts_slot_preview_runtime.effect_runtime_result(
        "quota.slot_preview.evaluate",
        {
            "action": "build_success_payload",
            "goal_id": goal_id,
            "slots": slots,
            "agent_id": agent_id,
            "before_state": before.get("state"),
            "after_state": after.get("state"),
            "window_hours": int_number(before_quota.get("window_hours"), default=0),
            "todo_id": todo_id,
            "replan_obligation_id": replan_obligation_id,
            "turn_instance_id": (
                settlement_identity.turn_instance_id if settlement_identity is not None else None
            ),
            "settlement_identity": (
                settlement_identity.as_dict() if settlement_identity is not None else None
            ),
            "settlement_result": (
                settlement_result_payload(settlement_result)
                if settlement_result is not None
                else None
            ),
            "safe_bypass_spend": safe_bypass_spend,
            "self_repair_spend": self_repair_spend,
            "capability_repair_spend": capability_repair_spend,
            "delivery_completion_spend": delivery_completion_spend,
            "delivery_completion_run": delivery_summary,
            "delivery_run_agent_id": (
                cast(Callable[[object], str | None], _resolve("normalize_todo_claimed_by"))(
                    delivery_completion_run.get("agent_id")
                )
                if delivery_completion_run
                else None
            ),
            "delivery_workspace": workspace_state.delivery_workspace,
            "delivery_workspace_causality": workspace_state.delivery_workspace_causality,
            "settlement_workspace_requirement": (
                workspace_state.settlement_workspace_requirement
            ),
            "delivery_workspace_validated": workspace_state.delivery_workspace_validated,
        },
    )
    payload = cast(dict[str, object], dict(cast(Mapping[str, object], result["payload"])))
    payload["before"] = before
    payload["after"] = after
    return payload
