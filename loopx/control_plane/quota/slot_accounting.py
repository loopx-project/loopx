"""Quota slot preview accounting facade and settlement preview orchestration."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import cast
from uuid import uuid4

from ...file_lock import exclusive_file_lock
from ...paths import validate_goal_id_path_segment as _validate_goal_id_path_segment
from ..effect_program import (
    SettlementFailure,
    settlement_result_payload,
)
from ..effect_runtime import (
    EffectRuntimeConflict,
    EffectRuntimeRejected,
    effect_runtime_result,
)
from ..runtime.time import now_local_iso
from ..todos.contract import (
    normalize_todo_claimed_by,
    normalize_todo_id,
    normalize_todo_replan_obligation_id,
)
from .accounting_admission import quota_accounting_admission
from .effective_action import EffectiveAction
from .ledger_readback import (
    QUOTA_SLOT_SPENT_CLASSIFICATION as QUOTA_SLOT_SPENT_CLASSIFICATION,
    QUOTA_SLOT_VOIDED_CLASSIFICATION as QUOTA_SLOT_VOIDED_CLASSIFICATION,
    _int_number,
    load_quota_event_from_run as load_quota_event_from_run,
    net_quota_slot_spend as net_quota_slot_spend,
    quota_slot_contribution as quota_slot_contribution,
)
from .slot_preview_settlement import (
    DELIVERY_COMPLETION_SPEND_STATES,
    TERMINAL_NO_FOLLOWUP_DECISION_STATE,
    admits_delivery_completion_spend_state,
    resolve_preview_settlement,
    select_latest_unspent_turn_settlement_run,
    todo_binding_error,
    unbound_visible_goal_settlement_failure,
)
from .slot_preview_workspace import (
    build_preview_success_payload,
    evaluate_delivery_workspace_preview,
    preview_failure_payload,
)
from .spend_commit import (
    build_quota_slot_spend_event as build_quota_slot_spend_event,
    quota_spend_index_digest,
    record_quota_slot_spend_from_preview as record_quota_slot_spend_from_preview,
)
from .spend_sources import DEFAULT_SLOT_SPEND_SOURCE

QuotaDecisionBuilder = Callable[[dict[str, object]], dict[str, object]]
QuotaStatusBuilder = Callable[..., dict[str, object]]


def _latest_unspent_turn_settlement_run(
    runtime_root: Path,
    goal_id: str,
    *,
    agent_id: str | None = None,
    goal_ref: Mapping[str, object] | None = None,
) -> dict[str, object] | None:
    """Return the latest same-agent Turn settlement that still needs accounting.

    Unchanged monitor polls, scheduler acknowledgements, and plain state
    refreshes are quota-neutral. They may occur after validation and before
    accounting, so they must not hide the accountable run. A state refresh
    with a non-settling delivery outcome and other non-delivery events remain
    fail closed. A typed blocked ``outcome_gap`` settles the Turn without being
    reclassified as delivery progress.
    """
    return select_latest_unspent_turn_settlement_run(
        runtime_root,
        goal_id,
        agent_id=agent_id,
        goal_ref=goal_ref,
    )


def build_quota_slot_preview_for_decision(
    status_payload: Mapping[str, object],
    *,
    goal_id: str,
    before: Mapping[str, object],
    after_decision: QuotaDecisionBuilder,
    quota_status_builder: QuotaStatusBuilder,
    self_repair_spend_actions: set[str] | frozenset[str],
    slots: int = 1,
    agent_id: str | None = None,
    workspace_path: Path | None = None,
    todo_id: str | None = None,
    replan_obligation_id: str | None = None,
    turn_instance_id: str | None = None,
    source: str = DEFAULT_SLOT_SPEND_SOURCE,
    registry_path: Path | None = None,
    goal_ref: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Validate settlement admission and preview a quota spend state transition."""
    safe_goal_id = _validate_goal_id_path_segment(str(goal_id or ""))
    safe_slots = max(1, _int_number(slots, default=1))
    safe_requested_agent_id = normalize_todo_claimed_by(agent_id)
    normalized_todo_id = normalize_todo_id(todo_id) if todo_id else None
    normalized_replan_obligation_id = normalize_todo_replan_obligation_id(
        replan_obligation_id
    )
    unbound_visible_goal_failure = unbound_visible_goal_settlement_failure(
        source=source,
        before=before,
        requested_todo_id=normalized_todo_id,
        requested_replan_obligation_id=normalized_replan_obligation_id,
        turn_instance_id=turn_instance_id,
    )
    if unbound_visible_goal_failure is not None:
        return preview_failure_payload(
            goal_id=safe_goal_id,
            slots=safe_slots,
            agent_id=safe_requested_agent_id,
            reason=cast(SettlementFailure, unbound_visible_goal_failure.failure).reason,
            before=before,
            extra={
                "settlement_result": settlement_result_payload(
                    unbound_visible_goal_failure
                ),
                "delivery_workspace": None,
                "delivery_workspace_causality": None,
                "delivery_workspace_validated": False,
            },
        )
    raw_runtime_root = status_payload.get("runtime_root")
    settlement = resolve_preview_settlement(
        raw_runtime_root=raw_runtime_root,
        source=source,
        goal_id=safe_goal_id,
        agent_id=safe_requested_agent_id,
        todo_id=normalized_todo_id,
        replan_obligation_id=normalized_replan_obligation_id,
        turn_instance_id=turn_instance_id,
        registry_path=registry_path,
        goal_ref=goal_ref,
    )
    settlement_identity = settlement.identity
    settlement_result = settlement.result
    if settlement.reason:
        return preview_failure_payload(
            goal_id=safe_goal_id,
            slots=safe_slots,
            agent_id=safe_requested_agent_id,
            reason=settlement.reason,
            before=before,
            extra={
                "settlement_result": (
                    settlement_result_payload(settlement_result)
                    if settlement_result is not None
                    else None
                )
            },
        )
    binding_error = todo_binding_error(
        source=source,
        status_payload=status_payload,
        goal_id=safe_goal_id,
        before=before,
        requested_todo_id=normalized_todo_id,
        requested_replan_obligation_id=normalized_replan_obligation_id,
        agent_id=safe_requested_agent_id,
        settlement_identity=settlement_identity,
        delivery_run=(
            settlement.delivery_run if settlement_identity is not None else None
        ),
    )
    if binding_error:
        return preview_failure_payload(
            goal_id=safe_goal_id,
            slots=safe_slots,
            agent_id=safe_requested_agent_id,
            reason=binding_error,
            before=before,
        )
    safe_bypass_requested = (
        before.get("state") == "operator_gate"
        or before.get("recovery_delivery_allowed") is True
        or before.get("effective_action") == EffectiveAction.OUTCOME_FLOOR_RECOVERY.value
    ) and before.get("safe_bypass_allowed") is True
    self_repair_spend = before.get("effective_action") in self_repair_spend_actions
    capability_repair_spend = (
        before.get("effective_action") == EffectiveAction.CAPABILITY_BRIDGE_REPAIR.value
        and before.get("capability_repair_allowed") is True
    )
    delivery_completion_run = settlement.delivery_run or (
        _latest_unspent_turn_settlement_run(
            Path(str(raw_runtime_root)).expanduser(),
            safe_goal_id,
            agent_id=safe_requested_agent_id,
            goal_ref=goal_ref,
        )
        if raw_runtime_root
        else None
    )
    workspace_state = evaluate_delivery_workspace_preview(
        status_payload,
        goal_id=safe_goal_id,
        slots=safe_slots,
        agent_id=safe_requested_agent_id,
        workspace_path=workspace_path,
        before=before,
        settlement_identity=settlement_identity,
        settlement_result=settlement_result,
        causality=settlement.delivery_workspace_causality,
        delivery_completion_run=delivery_completion_run,
        safe_bypass_requested=safe_bypass_requested,
    )
    if workspace_state.failure_preview is not None:
        return workspace_state.failure_preview

    safe_bypass_spend = safe_bypass_requested
    delivery_completion_spend = (
        delivery_completion_run is not None
        and bool(before.get("ok"))
        and (
            settlement_identity is not None
            or not before.get("should_run")
            or before.get("effective_action")
            == EffectiveAction.EXTERNAL_EVIDENCE_OBSERVE.value
            or (
                before.get("effective_action")
                == EffectiveAction.AGENT_WORKSPACE_REPAIR.value
                and workspace_state.delivery_workspace_validated
            )
        )
        and before.get("effective_action")
        != EffectiveAction.AUTOMATION_PROMPT_UPGRADE_REQUIRED.value
        and not safe_bypass_spend
        and admits_delivery_completion_spend_state(
            before=before,
            identity=settlement_identity,
            settlement=settlement,
        )
    )
    if delivery_completion_spend:
        capability_repair_spend = False
    if not before.get("ok") or (
        not before.get("should_run")
        and not safe_bypass_spend
        and not capability_repair_spend
        and not delivery_completion_spend
    ):
        return preview_failure_payload(
            goal_id=safe_goal_id,
            slots=safe_slots,
            agent_id=safe_requested_agent_id,
            reason=(
                before.get("reason")
                or "goal is not eligible for quota accounting preview"
            ),
            before=before,
            extra={
                # Transport the actual rejecting action, not an incidental quota
                # snapshot on an earlier validation/workspace refusal. TS owns the
                # mapping to settlement failure kinds; prose carries no such rule.
                "quota_rejection_action": (
                    before.get("effective_action")
                    if before.get("ok") is True
                    else None
                ),
            },
        )
    raw_before_quota = before.get("quota")
    before_quota = (
        cast(dict[str, object], raw_before_quota)
        if isinstance(raw_before_quota, dict)
        else {}
    )
    if not before_quota:
        return preview_failure_payload(
            goal_id=safe_goal_id,
            slots=safe_slots,
            agent_id=safe_requested_agent_id,
            reason="goal has no quota payload to preview",
            before=before,
        )
    return build_preview_success_payload(
        status_payload,
        goal_id=safe_goal_id,
        slots=safe_slots,
        agent_id=safe_requested_agent_id,
        before=before,
        before_quota=before_quota,
        after_decision=after_decision,
        quota_status_builder=quota_status_builder,
        todo_id=normalized_todo_id,
        replan_obligation_id=normalized_replan_obligation_id,
        settlement_identity=settlement_identity,
        settlement_result=settlement_result,
        delivery_completion_run=delivery_completion_run,
        workspace_state=workspace_state,
        safe_bypass_spend=safe_bypass_spend,
        self_repair_spend=self_repair_spend,
        capability_repair_spend=capability_repair_spend,
        delivery_completion_spend=delivery_completion_spend,
    )


# ---------------------------------------------------------------------------
# Quota void commit transaction adapter (TypeScript-owned quota.void.commit)
# ---------------------------------------------------------------------------

QUOTA_VOID_COMMIT_REQUEST_SCHEMA = "loopx_quota_void_commit_request_v0"
QUOTA_VOID_COMMIT_RESULT_SCHEMA = "loopx_quota_void_commit_result_v0"
QUOTA_VOID_COMMIT_STATUSES = frozenset(
    {"preview", "not_found", "written", "replayed", "repaired", "conflict"}
)
_USE_CURRENT_INDEX_DIGEST = object()
_ECMASCRIPT_TRIM_CHARS = (
    "\u0009\u000a\u000b\u000c\u000d\u0020\u00a0\u1680"
    "\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000\ufeff"
)


def _ecmascript_trim(value: str) -> str:
    return value.strip(_ECMASCRIPT_TRIM_CHARS)


def normalize_quota_void_goal_id(value: object) -> str:
    # Import lazily because runtime imports the quota compatibility surface
    # while the package is initializing.
    from ...runtime import validate_goal_id_path_segment

    return str(validate_goal_id_path_segment(_ecmascript_trim(str(value or ""))))


def _normalized_effect_id(value: str | None) -> str:
    if value is None:
        return f"quota-void:{uuid4().hex}"
    if not isinstance(value, str) or not _ecmascript_trim(value):
        raise ValueError("effect_id must be a non-empty string")
    normalized = _ecmascript_trim(value)
    if len(normalized.encode("utf-16-le", errors="surrogatepass")) // 2 > 256:
        raise ValueError("effect_id exceeds 256 characters")
    return normalized


def _void_result(
    params: Mapping[str, object],
    *,
    expected_goal_id: str | None = None,
) -> Mapping[str, object]:
    try:
        result = effect_runtime_result("quota.void.commit", dict(params))
    except (EffectRuntimeConflict, EffectRuntimeRejected) as exc:
        raise ValueError(str(exc)) from None
    if not isinstance(result, Mapping) or result.get("schema_version") != QUOTA_VOID_COMMIT_RESULT_SCHEMA:
        raise RuntimeError("TypeScript quota void commit result shape mismatch")
    if result.get("status") not in QUOTA_VOID_COMMIT_STATUSES:
        raise RuntimeError("TypeScript quota void commit result has an invalid status")
    payload = result.get("payload")
    if not isinstance(payload, Mapping):
        raise RuntimeError("TypeScript quota void commit omitted its payload")
    if params.get("operation") == "project_record":
        if result.get("effect_id") is not None:
            raise RuntimeError("TypeScript quota void projection returned an effect identity")
    else:
        expected_effect_id = params.get("effect_id")
        if result.get("effect_id") != expected_effect_id:
            raise RuntimeError("TypeScript quota void commit result effect_id mismatch")
        payload_effect_id = payload.get("effect_id")
        if payload_effect_id is not None and payload_effect_id != expected_effect_id:
            raise RuntimeError("TypeScript quota void commit payload effect_id mismatch")
        if result.get("status") in {"written", "replayed", "repaired"} and payload_effect_id != expected_effect_id:
            raise RuntimeError("TypeScript quota void commit payload omitted its effect identity")
    if expected_goal_id is not None and payload.get("goal_id") != expected_goal_id:
        raise RuntimeError("TypeScript quota void commit payload goal_id mismatch")
    if result.get("status") == "conflict":
        raise ValueError(str(result.get("reason") or "quota void commit conflict"))
    return cast(Mapping[str, object], result)


def _void_result_payload(
    result: Mapping[str, object],
    *,
    include_index_digest: bool,
) -> dict[str, object]:
    payload = result.get("payload")
    if not isinstance(payload, Mapping):
        raise RuntimeError("TypeScript quota void commit omitted its payload")
    projected: dict[str, object] = dict(payload)
    if include_index_digest:
        if "index_digest" not in result:
            raise RuntimeError("TypeScript quota void commit omitted its index digest")
        index_digest = result["index_digest"]
        if index_digest is not None and not isinstance(index_digest, str):
            raise RuntimeError("TypeScript quota void commit index digest must be a string or null")
        projected["expected_index_digest"] = index_digest
    return projected


def _void_runtime_root(status_payload: Mapping[str, object]) -> Path:
    raw_runtime_root = status_payload.get("runtime_root")
    normalized = _ecmascript_trim(str(raw_runtime_root)) if raw_runtime_root else ""
    if not normalized:
        raise ValueError("status payload does not include runtime_root")
    return Path(normalized).expanduser().resolve()


def commit_quota_slot_void(
    status_payload: Mapping[str, object],
    *,
    goal_id: str,
    voided_run_generated_at: str,
    before: Mapping[str, object],
    execute: bool = False,
    source: str = DEFAULT_SLOT_SPEND_SOURCE,
    reason_summary: str | None = None,
    effect_id: str | None = None,
    generated_at: str | None = None,
    _operation: str = "commit",
    registry_path: Path | None = None,
    goal_ref: Mapping[str, object] | None = None,
    _expected_index_digest: str | None | object = _USE_CURRENT_INDEX_DIGEST,
) -> dict[str, object]:
    """Execute one TypeScript-owned quota void transaction."""
    safe_goal_id = normalize_quota_void_goal_id(goal_id)
    runtime_root = _void_runtime_root(status_payload)
    index_path = runtime_root / "goals" / safe_goal_id / "runs" / "index.jsonl"
    params: dict[str, object] = {
        "schema_version": QUOTA_VOID_COMMIT_REQUEST_SCHEMA,
        "operation": _operation,
        "effect_id": _normalized_effect_id(effect_id),
        "runtime_root": str(runtime_root),
        "goal_id": safe_goal_id,
        "voided_run_generated_at": str(voided_run_generated_at or "").strip(),
        "source": str(source or DEFAULT_SLOT_SPEND_SOURCE).strip(),
        "reason_summary": reason_summary,
        "generated_at": generated_at or now_local_iso(),
        "execute": execute,
        "expected_index_digest": None,
        "before": dict(before),
    }

    def _resolve_digest() -> str | None | object:
        return (
            quota_spend_index_digest(index_path)
            if _expected_index_digest is _USE_CURRENT_INDEX_DIGEST
            else _expected_index_digest
        )

    if registry_path is None and goal_ref is None:
        if execute:
            with exclusive_file_lock(index_path, operation="quota_void_commit"):
                params["expected_index_digest"] = _resolve_digest()
                result = _void_result(params, expected_goal_id=safe_goal_id)
        else:
            params["expected_index_digest"] = quota_spend_index_digest(index_path)
            result = _void_result(params, expected_goal_id=safe_goal_id)
    else:
        with quota_accounting_admission(
            runtime_root=runtime_root, registry_path=registry_path, goal_id=safe_goal_id,
            goal_ref=goal_ref, operation="quota_void_commit", lock_legacy_index=execute,
        ) as source_admission:
            params["expected_index_digest"] = _resolve_digest()
            if goal_ref is not None:
                params["goal_ref"] = dict(goal_ref)
            else:
                from ..goals.first_party_host_admission import legacy_lifetime_fields

                params.update(legacy_lifetime_fields(registry_path, safe_goal_id))
            if source_admission is not None:
                params["source_admission"] = dict(source_admission)
            result = _void_result(params, expected_goal_id=safe_goal_id)
    return _void_result_payload(result, include_index_digest=not execute)


def build_quota_slot_void_preview_for_decision(
    status_payload: Mapping[str, object], *, goal_id: str,
    voided_run_generated_at: str, before: Mapping[str, object],
) -> dict[str, object]:
    return commit_quota_slot_void(
        status_payload, goal_id=goal_id, voided_run_generated_at=voided_run_generated_at,
        before=before, execute=False, _operation="preview",
    )


def build_quota_slot_void_event(
    preview: Mapping[str, object], *, source: str = DEFAULT_SLOT_SPEND_SOURCE,
    reason_summary: str | None = None, generated_at: str | None = None,
) -> dict[str, object]:
    if not preview.get("ok"):
        raise ValueError(str(preview.get("reason") or "quota slot void requires a valid preview"))
    result = _void_result({
        "schema_version": QUOTA_VOID_COMMIT_REQUEST_SCHEMA,
        "operation": "project_record",
        "preview": dict(preview),
        "source": source,
        "reason_summary": reason_summary,
        "generated_at": generated_at or now_local_iso(),
    })
    record = result.get("record")
    if not isinstance(record, Mapping):
        raise RuntimeError("TypeScript quota void projection omitted its record")
    return dict(record)


def record_quota_slot_void_from_preview(
    preview: Mapping[str, object], status_payload: Mapping[str, object], *,
    goal_id: str, render_markdown: Callable[[dict[str, object]], str],
    execute: bool = False, source: str = DEFAULT_SLOT_SPEND_SOURCE,
    reason_summary: str | None = None, registry_path: Path | None = None,
    goal_ref: Mapping[str, object] | None = None,
) -> dict[str, object]:
    del render_markdown
    if not preview.get("ok"):
        return dict(preview)
    safe_goal_id = normalize_quota_void_goal_id(goal_id)
    if normalize_quota_void_goal_id(preview.get("goal_id") or safe_goal_id) != safe_goal_id:
        raise ValueError("quota void preview goal_id does not match commit goal_id")
    before = preview.get("before")
    if not isinstance(before, Mapping):
        raise ValueError("quota void preview has no before decision")
    expected_index_digest: str | None | object = _USE_CURRENT_INDEX_DIGEST
    if execute:
        if "expected_index_digest" not in preview:
            raise ValueError("quota void preview does not include its index basis")
        expected_index_digest = preview["expected_index_digest"]
        if expected_index_digest is not None and not isinstance(expected_index_digest, str):
            raise ValueError("quota void preview index basis must be a string or null")
    return commit_quota_slot_void(
        status_payload, goal_id=safe_goal_id,
        voided_run_generated_at=str(preview.get("voided_run_generated_at") or ""),
        before=before, execute=execute, source=source, reason_summary=reason_summary,
        registry_path=registry_path, goal_ref=goal_ref, _expected_index_digest=expected_index_digest,
    )


__all__ = [
    "DELIVERY_COMPLETION_SPEND_STATES",
    "QUOTA_SLOT_SPENT_CLASSIFICATION",
    "QUOTA_SLOT_VOIDED_CLASSIFICATION",
    "QUOTA_VOID_COMMIT_REQUEST_SCHEMA",
    "QUOTA_VOID_COMMIT_RESULT_SCHEMA",
    "QUOTA_VOID_COMMIT_STATUSES",
    "QuotaDecisionBuilder",
    "QuotaStatusBuilder",
    "TERMINAL_NO_FOLLOWUP_DECISION_STATE",
    "_int_number",
    "_latest_unspent_turn_settlement_run",
    "_validate_goal_id_path_segment",
    "build_quota_slot_preview_for_decision",
    "build_quota_slot_spend_event",
    "build_quota_slot_void_event",
    "build_quota_slot_void_preview_for_decision",
    "commit_quota_slot_void",
    "load_quota_event_from_run",
    "net_quota_slot_spend",
    "normalize_quota_void_goal_id",
    "quota_slot_contribution",
    "record_quota_slot_spend_from_preview",
    "record_quota_slot_void_from_preview",
]
