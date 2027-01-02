from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager, nullcontext
from functools import lru_cache
from itertools import islice
from pathlib import Path

from ...file_lock import exclusive_cross_runtime_file_lock
from ...rollout_event_log import (
    _append_rollout_event_line,
    build_rollout_event,
    iter_reverse_rollout_events_by_kind,
    iter_rollout_events,
    rollout_event_log_path,
)
from ..content_digest import ENVELOPED_SHA256_PATTERN
from ..todos.contract import normalize_todo_id, normalize_todo_replan_obligation_id
from ..effect_runtime import EffectRuntimeRejected, effect_runtime_result
from .effective_action import EffectiveAction
from .effect_program import SettlementBindingKind, SettlementIdentity
from .error_codes import (
    HeartbeatReceiptIdentityConflictError,
    TURN_RECEIPT_IDENTITY_CONFLICT_MESSAGE,
)
from .live_decision_contracts import mapping_or_empty
from .semantic_replan_guard_merge import (
    _apply_receipt_details_patch,
    _call_receipt_policy,
    _repair_facts,
    append_repaired_identity_upgrade_receipt,
    repair_orphaned_identity_upgrade_heartbeat_receipt as repair_orphaned_identity_upgrade_heartbeat_receipt,  # noqa: F401
    repair_orphaned_identity_upgrade_heartbeat_receipts_for_agent as repair_orphaned_identity_upgrade_heartbeat_receipts_for_agent,  # noqa: F401
    replan_review_receipt_details,
)
from .settlement_workspace_causality import (
    build_delivery_workspace_causality,
    delivery_workspace_causality_event_fields,
    delivery_workspace_causality_from_event_details,
)
from .spend_sources import TURN_SCOPED_SLOT_SPEND_SOURCES

HEARTBEAT_RECEIPT_SCHEMA_VERSION = "heartbeat_quota_receipt_v0"


def turn_context_heartbeat_receipt(
    payload: Mapping[str, object],
) -> Mapping[str, object] | None:
    """Recognize a current heartbeat receipt after required action selection."""
    receipt = payload.get("heartbeat_receipt")
    if (
        payload.get("ok") is not True
        or payload.get("should_run") is not True
        or not isinstance(receipt, Mapping)
        or receipt.get("status") not in ("committed", "replayed", "upgraded")
        or receipt.get("selection_required") is True
        or receipt.get("settlement_binding_owed") is True
    ):
        return None
    return receipt


def _expected_goal_ref(
    goal_id: str,
    goal_ref: Mapping[str, object] | None,
) -> dict[str, str] | None:
    from ..goals.source_session_registry_state import exact_goal_ref

    expected_goal_ref = (
        exact_goal_ref(
            str(goal_ref.get("goal_id") or ""),
            str(goal_ref.get("goal_instance_id") or ""),
        )
        if goal_ref is not None
        else None
    )
    if expected_goal_ref is not None and expected_goal_ref["goal_id"] != goal_id:
        raise ValueError("heartbeat receipt GoalRef does not match goal_id")
    return expected_goal_ref


def _event_matches_goal_ref(
    event: Mapping[str, object],
    expected_goal_ref: Mapping[str, str] | None,
) -> bool:
    return (
        event.get("goal_ref") == expected_goal_ref
        if expected_goal_ref is not None
        else "goal_ref" not in event
    )


def recent_gate_notices(
    runtime_root: Path, *, goal_id: str, agent_id: str,
    goal_ref: Mapping[str, object] | None, turn_instance_id: str | None,
) -> dict[str, str]:
    """Read only committed notification decisions, newest first, never the replaying Turn."""
    expected = _expected_goal_ref(goal_id, goal_ref)
    events = iter_reverse_rollout_events_by_kind(
        rollout_event_log_path(runtime_root, goal_id), event_kind="quota_should_run",
        committed_only=True, chunk_size=64 * 1024,
    )
    notices: dict[str, str] = {}
    for event in islice(events, 128):
        if (event.get("goal_id") != goal_id or event.get("agent_id") != agent_id
                or not _event_matches_goal_ref(event, expected)
                or not event.get("run_id") or event["run_id"] == turn_instance_id):
            continue
        key = mapping_or_empty(event.get("details")).get("gate_notice_key")
        stamp = event.get("recorded_at")
        if isinstance(key, str) and len(key) == 16 and isinstance(stamp, str):
            notices.setdefault(key, stamp)
    return notices


def _committed_agent_events(
    log_path: Path, *, goal_id: str, agent_id: str,
    goal_ref: Mapping[str, object] | None, turn_instance_id: str | None,
) -> list[dict[str, object]]:
    """Read in append order at the caller's fence, including non-guard takeover evidence."""
    expected = _expected_goal_ref(goal_id, goal_ref)
    return [
        event for event in iter_rollout_events(log_path, committed_only=True, run_id=turn_instance_id)
        if str(event.get("goal_id") or "") == goal_id
        and str(event.get("agent_id") or "") == agent_id
        and _event_matches_goal_ref(event, expected)
    ]


def _heartbeat_receipt_events(
    log_path: Path, *, goal_id: str, agent_id: str,
    goal_ref: Mapping[str, object] | None, turn_instance_id: str,
) -> list[dict[str, object]]:
    if not turn_instance_id:
        return []
    return _guard_events(_committed_agent_events(
        log_path, goal_id=goal_id, agent_id=agent_id, goal_ref=goal_ref, turn_instance_id=turn_instance_id,
    ))


def _guard_events(events: list[dict[str, object]]) -> list[dict[str, object]]:
    return [event for event in events if event.get("event_kind") == "quota_should_run"]


def heartbeat_receipt_request_subject(event: Mapping[str, object] | None) -> dict[str, object] | None:
    """Transport the original request's path-free identity from scalar event details."""
    details = (event or {}).get("details")
    if not isinstance(details, Mapping) or "request_id" not in details:
        return None
    return {key: details.get(key) for key in (
        "request_id", "request_revision", "request_digest", "execution_scope_sha256")}


def heartbeat_receipt_work_lane_obligation_id(event: Mapping[str, object] | None) -> str | None:
    """Transport a persisted work-lane obligation id from scalar event details."""
    details = (event or {}).get("details")
    if not isinstance(details, Mapping):
        return None
    raw = str(details.get("work_lane_obligation_id") or "").strip()
    return raw or None


@lru_cache(maxsize=256)
def _receipt_selection(
    facts_json: str,
) -> tuple[int | None, tuple[SettlementBindingKind, str, str] | None]:
    """Cache pure binding facts, never a file read, lease, clock or admission."""
    try:
        result = effect_runtime_result("quota.heartbeat_receipt.select", json.loads(facts_json))
    except EffectRuntimeRejected as exc:
        if exc.diagnostic_code == "heartbeat_receipt_identity_conflict":
            raise HeartbeatReceiptIdentityConflictError(str(exc)) from None
        raise ValueError(str(exc)) from None
    index, binding = result.get("index"), result.get("binding")
    if index is not None and (type(index) is not int or index < 0):
        raise TypeError("TypeScript heartbeat receipt selection index mismatch")
    if binding is None:
        return index, None
    if not isinstance(binding, Mapping):
        raise TypeError("TypeScript heartbeat receipt binding shape mismatch")
    return index, (
        SettlementBindingKind(str(binding["binding_kind"])),
        str(binding["binding_id"]), str(binding["effect_id"]),
    )


def _select_receipt_facts(
    events: Sequence[Mapping[str, object]],
) -> tuple[int | None, tuple[SettlementBindingKind, str, str] | None]:
    # Keep unknown details in the reader. Only the shared identity owner's raw
    # fields enter this pure projection/cache; no receipt or source is cached.
    facts = []
    for event in events:
        details = event.get("details")
        facts.append({"run_id": event.get("run_id"), "details": {
            key: details[key] for key in (
                "todo_id", "replan_obligation_id", "work_lane_obligation_id", "settlement_effect_id",
                "request_id", "request_revision", "request_digest", "execution_scope_sha256",
            ) if isinstance(details, Mapping) and key in details
        }})
    first = events[0]
    return _receipt_selection(json.dumps({
        "goal_id": str(first.get("goal_id") or "").strip(),
        "agent_id": str(first.get("agent_id") or "").strip(),
        "events": facts,
    }, sort_keys=True))


def _receipt_settlement_identity(
    event: Mapping[str, object],
) -> tuple[SettlementBindingKind, str, str] | None:
    return _select_receipt_facts([event])[1]


def heartbeat_receipt_settlement_todo_id(
    event: Mapping[str, object],
) -> str | None:
    """Return the Todo already bound to a committed heartbeat receipt."""

    identity = _receipt_settlement_identity(event)
    if identity is None or identity[0] is not SettlementBindingKind.TODO:
        return None
    return identity[1]


def heartbeat_receipt_settlement_replan_obligation_id(
    event: Mapping[str, object],
) -> str | None:
    """Return the autonomous replan bound to a committed heartbeat receipt."""

    identity = _receipt_settlement_identity(event)
    if identity is None or identity[0] is not SettlementBindingKind.AUTONOMOUS_REPLAN:
        return None
    return identity[1]


def heartbeat_receipt_semantic_replan_obligation_id(
    event: Mapping[str, object] | None,
) -> str | None:
    """Return the semantic replan target selected by the original guard.

    This is deliberately separate from the settlement identity: a replan Turn
    may settle through a concrete Todo while that same guard requires a typed
    semantic delta for an autonomous replan obligation.
    """

    if not isinstance(event, Mapping):
        return None
    details = event.get("details")
    if not isinstance(details, Mapping):
        return None
    return normalize_todo_replan_obligation_id(
        details.get("semantic_replan_obligation_id")
    )


def heartbeat_receipt_pending_action_todo_id(
    event: Mapping[str, object] | None,
) -> str | None:
    """Return an explicit Todo choice retained before settlement binding."""

    if not isinstance(event, Mapping):
        return None
    details = event.get("details")
    if not isinstance(details, Mapping):
        return None
    return normalize_todo_id(details.get("pending_action_selection_todo_id"))


def _effective_heartbeat_receipt(
    events: list[dict[str, object]],
) -> tuple[dict[str, object] | None, tuple[SettlementBindingKind, str, str] | None]:
    if not events:
        return None, None
    index, binding = _select_receipt_facts(events)
    if index is None or index >= len(events):
        raise TypeError("TypeScript heartbeat receipt selection did not address the supplied events")
    return events[index], binding


def find_heartbeat_receipt(
    runtime_root: Path,
    *,
    goal_id: str,
    agent_id: str,
    turn_instance_id: str,
    goal_ref: Mapping[str, object] | None = None,
) -> dict[str, object] | None:
    event, _ = _effective_heartbeat_receipt(
        _heartbeat_receipt_events(
            rollout_event_log_path(runtime_root, goal_id),
            goal_id=goal_id,
            agent_id=agent_id,
            turn_instance_id=turn_instance_id,
            goal_ref=goal_ref,
        )
    )
    return event


def _host_dispatch_receipt_fields(
    identity: SettlementIdentity, previous_details: object, turn_key: str | None,
    *, progress_writeback_only: bool = False,
) -> dict[str, object]:
    """Keep an idempotent journal locator on the original settlement binding."""
    if progress_writeback_only and (not turn_key or identity.binding_kind != SettlementBindingKind.TODO):
        raise ValueError("Validated progress requires a Todo and its original journal key")
    if turn_key is None:
        return {}
    from ..turn_driver.journal_store import TURN_KEY_RE

    if identity.binding_kind not in (
        SettlementBindingKind.TODO,
        SettlementBindingKind.AUTONOMOUS_REPLAN,
        SettlementBindingKind.WORK_LANE,
    ) or not TURN_KEY_RE.fullmatch(turn_key):
        raise ValueError("Host dispatch requires a Todo, autonomous replan or work lane binding and its exact journal key")
    previous_key = (
        previous_details.get("host_dispatch_turn_key")
        if isinstance(previous_details, Mapping) else None
    )
    if previous_key == turn_key:
        # Never narrow an existing full dispatch to a single Todo.
        if (not progress_writeback_only and isinstance(previous_details, Mapping)
                and previous_details.get("progress_writeback_only") is True):
            return {"progress_writeback_only": False}
        return {}
    if previous_key is not None:
        raise HeartbeatReceiptIdentityConflictError(
            "Turn heartbeat receipt belongs to another Host dispatch journal"
        )
    fields: dict[str, object] = {"host_dispatch_turn_key": turn_key}
    if progress_writeback_only:
        fields["progress_writeback_only"] = True
    return fields


def heartbeat_plan_identity(decision: Mapping[str, object]) -> Mapping[str, object]:
    contract = mapping_or_empty(decision.get("interaction_contract"))
    cli = mapping_or_empty(contract.get("cli_channel"))
    return mapping_or_empty(mapping_or_empty(cli.get("settlement_plan")).get("identity"))


def heartbeat_interaction_details(decision: Mapping[str, object]) -> dict[str, object]:
    """Keep unknown channel facts distinct from explicit false and from a legacy guard."""
    contract = mapping_or_empty(decision.get("interaction_contract"))
    channel = mapping_or_empty(contract.get("agent_channel"))
    flags = {
        "ok": decision.get("ok"),
        "should_run": decision.get("should_run"),
        "must_attempt_work": channel.get("must_attempt"),
        "delivery_allowed": channel.get("delivery_allowed"),
        "quiet_noop_allowed": channel.get("quiet_noop_allowed"),
    }
    return {
        "interaction_mode": contract.get("mode") or "",
        **{key: value if isinstance(value, bool) else None for key, value in flags.items()},
    }


def heartbeat_admission_resume_details(
    *, todo_id: str | None, selected_todo: Mapping[str, object] | None,
) -> dict[str, object]:
    """Keep the exact Todo's resume facts from its original admission."""
    if todo_id is None or selected_todo is None or selected_todo.get("todo_id") != todo_id:
        return {}
    return {
        "admission_resume_when": selected_todo.get("resume_when"),
        "admission_resume_ready": selected_todo.get("resume_ready"),
    }


def heartbeat_admission_next_action_details(
    *, todo_id: str | None, agent_id: str | None, lane: object,
) -> dict[str, object]:
    if (todo_id is None or not agent_id or not isinstance(lane, Mapping)
            or lane.get("todo_id") != todo_id or lane.get("agent_id") != agent_id):
        return {}
    basis = lane.get("next_action_basis")
    if not isinstance(basis, str) or ENVELOPED_SHA256_PATTERN.fullmatch(basis) is None:
        return {}
    return {"admission_next_action_basis": basis}


def _turn_admission_workspace_causality_update(
    *,
    todo_id: str | None,
    selected_todo_at_admission: Mapping[str, object] | None,
    observed_bound: bool,
    effective_details: Mapping[str, object],
) -> dict[str, str]:
    """Resolve delivery-workspace causality fields to persist on Turn admission or non-delivery backfill."""
    if (
        todo_id is None
        or not isinstance(selected_todo_at_admission, Mapping)
        or selected_todo_at_admission.get("todo_id") != todo_id
    ):
        return {}
    causality = build_delivery_workspace_causality(
        selected_todo_at_admission,
        source="selected_todo_contract",
    )
    if causality is None:
        return {}
    fields = delivery_workspace_causality_event_fields(causality)
    if not observed_bound:
        return fields
    if (
        fields.get("delivery_workspace_requirement") == "not_required"
        and "delivery_workspace_requirement" not in effective_details
    ):
        return fields
    return {}


def _turn_review_admission(
    identity: SettlementIdentity, obligation_id: str | None, decision: Mapping[str, object],
) -> dict[str, object]:
    """Freeze interaction facts only for the admitted review and its own work."""
    review = replan_review_receipt_details(
        decision.get("autonomous_replan_obligation"), agent_id=identity.agent_id,
        semantic_replan_obligation_id=obligation_id,
    )
    if not review or decision.get("goal_id") != identity.goal_id:
        return review
    plan = heartbeat_plan_identity(decision)
    if identity.todo_id is None:
        if identity.replan_obligation_id == obligation_id and plan == identity.as_dict():
            review.update(heartbeat_interaction_details(decision))
    # Direct Turn admission can omit the CLI settlement plan. Never import a
    # sibling's grant or derive it from a matching lease alone.
    elif (not plan or plan == identity.as_dict()) and (
        mapping_or_empty(decision.get("agent_identity")).get("agent_id") == identity.agent_id
        and mapping_or_empty(decision.get("selected_todo")).get("todo_id") == identity.todo_id
        and decision.get("effective_action") == EffectiveAction.NORMAL_RUN.value
        and decision.get("normal_delivery_allowed") is True
    ):
        review["delivery_allowed"] = heartbeat_interaction_details(decision)["delivery_allowed"]
    return review


def ensure_turn_heartbeat_settlement_receipt(
    runtime_root: Path,
    identity: SettlementIdentity,
    *,
    semantic_replan_guard_scoped: bool,
    semantic_replan_obligation_id: str | None,
    semantic_replan_capability_guard: Mapping[str, object] | None = None,
    quota_spend_source: str | None = None,
    task_lease_proof: Mapping[str, object] | None = None,
    task_lease_epoch: int | None = None,
    prepared_lease_required: bool = False,
    selected_todo_at_admission: Mapping[str, object] | None = None,
    agent_lane_at_admission: object = None,
    decision_at_admission: Mapping[str, object] | None = None,
    host_dispatch_turn_key: str | None = None,
    host_attempt_turn_key: str | None = None,
    progress_writeback_only: bool = False,
    goal_ref: Mapping[str, object] | None = None,
    before_bind: Callable[[], bool] | None = None,
) -> dict[str, object] | None:
    """Idempotently bind a Turn-created quota guard to its settlement identity.

    Current Turn envelopes always carry ``replan_action_packet`` even when no
    obligation was selected.  Persist that explicit empty selection so an
    obligation opened while the host is running cannot retroactively reject
    the admitted Turn.  Old envelopes without the field stay legacy-unscoped.
    A Host bound to a Todo or autonomous replan can bind its exact journal before submitting input.
    """

    normalized_semantic_replan_obligation_id = (
        normalize_todo_replan_obligation_id(semantic_replan_obligation_id)
    )
    if (
        semantic_replan_obligation_id is not None
        and normalized_semantic_replan_obligation_id is None
    ):
        raise ValueError("Turn semantic replan obligation id is malformed")
    if (
        semantic_replan_guard_scoped
        and semantic_replan_capability_guard is not None
        and normalized_semantic_replan_obligation_id is None
    ):
        raise ValueError(
            "Turn semantic replan capability guard requires a selected obligation"
        )

    if quota_spend_source is not None and quota_spend_source not in TURN_SCOPED_SLOT_SPEND_SOURCES:
        raise ValueError("Turn quota spend source must be heartbeat or visible-goal")
    log_path = rollout_event_log_path(runtime_root, identity.goal_id)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_cross_runtime_file_lock(
        log_path, operation="bind_heartbeat_settlement_receipt"
    ):
        matching = _heartbeat_receipt_events(
            log_path,
            goal_id=identity.goal_id,
            agent_id=identity.agent_id,
            turn_instance_id=identity.turn_instance_id,
            goal_ref=goal_ref,
        )
        effective, observed = _effective_heartbeat_receipt(matching)
        expected = (
            identity.binding_kind,
            identity.binding_id,
            identity.effect_id,
        )
        if observed is not None and observed != expected:
            raise HeartbeatReceiptIdentityConflictError(TURN_RECEIPT_IDENTITY_CONFLICT_MESSAGE)
        previous_details = effective.get("details") if effective is not None and observed is not None else None
        effective_details = previous_details if isinstance(previous_details, Mapping) else {}
        dispatch_fields = _host_dispatch_receipt_fields(
            identity, effective_details, host_dispatch_turn_key, progress_writeback_only=progress_writeback_only,
        )
        if host_attempt_turn_key is not None:
            from ..turn_driver.journal_store import TURN_KEY_RE

            if identity.binding_kind != SettlementBindingKind.TODO or not TURN_KEY_RE.fullmatch(host_attempt_turn_key):
                raise ValueError("Host attempt requires a Todo and its exact journal key")
            if effective_details.get("host_attempt_turn_key") not in (None, host_attempt_turn_key):
                raise HeartbeatReceiptIdentityConflictError("Turn heartbeat belongs to another Host attempt")
            if "host_attempt_turn_key" not in effective_details:
                dispatch_fields["host_attempt_turn_key"] = host_attempt_turn_key
        previous_source = effective_details.get("quota_spend_source")
        if previous_source is not None and quota_spend_source not in (None, previous_source):
            raise HeartbeatReceiptIdentityConflictError(
                "Turn heartbeat receipt belongs to another quota spend source"
            )
        # Claim and dispatch reserve the same start only after this lock and
        # the original receipt identity are secured. A refused start writes nothing.
        if before_bind is not None and not before_bind():
            return None
        if task_lease_proof is not None and identity.todo_id is not None:
            from .execution_preparation import prepared_lease_receipt_fields

            rebound_lease_fields = prepared_lease_receipt_fields(
                task_lease_proof, lease_epoch=task_lease_epoch,
            )
        else:
            rebound_lease_fields = None
        causality_fields = _turn_admission_workspace_causality_update(
            todo_id=identity.todo_id,
            selected_todo_at_admission=selected_todo_at_admission,
            observed_bound=observed is not None,
            effective_details=effective_details,
        )
        plan = _call_receipt_policy("bind", {
            "identity": {
                "turn_instance_id": identity.turn_instance_id,
                "todo_id": identity.todo_id,
                "replan_obligation_id": identity.replan_obligation_id,
                "request_subject": dict(identity.request_subject) if identity.request_subject is not None else None,
                "work_lane_obligation_id": identity.work_lane_obligation_id,
                "effect_id": identity.effect_id,
            },
            "effective_present": effective is not None,
            "observed_matches": observed is not None,
            "effective_details": dict(effective_details),
            "dispatch_fields": {**dispatch_fields, **causality_fields},
            "admission_review_details": (
                _turn_review_admission(identity, normalized_semantic_replan_obligation_id, decision_at_admission)
                if observed is None and semantic_replan_guard_scoped and semantic_replan_capability_guard is None and decision_at_admission else None
            ),
            "rebound_lease_fields": dict(rebound_lease_fields) if rebound_lease_fields is not None else None,
            "task_lease_epoch": task_lease_epoch,
            "prepared_lease_required": prepared_lease_required,
            "semantic_replan_guard_scoped": semantic_replan_guard_scoped,
            "semantic_replan_obligation_id": semantic_replan_obligation_id,
            "semantic_replan_capability_guard": (
                dict(semantic_replan_capability_guard) if semantic_replan_capability_guard is not None else None
            ),
            "quota_spend_source": quota_spend_source,
            "admission_resume_details": (
                heartbeat_admission_resume_details(todo_id=identity.todo_id, selected_todo=selected_todo_at_admission)
                if observed is None else None
            ),
            "admission_next_action_details": (
                heartbeat_admission_next_action_details(
                    todo_id=identity.todo_id, agent_id=identity.agent_id, lane=agent_lane_at_admission,
                )
                if observed is None else None
            ),
        })
        if plan.get("unchanged") is True and effective is not None:
            return effective
        details = _apply_receipt_details_patch(effective_details, plan)
        source_event_id = (
            str(effective.get("event_id") or "").strip()
            if effective is not None
            else ""
        )
        receipt = build_rollout_event(
            goal_id=identity.goal_id,
            event_kind="quota_should_run",
            goal_ref=goal_ref,
            agent_id=identity.agent_id,
            todo_id=identity.todo_id,
            run_id=identity.turn_instance_id,
            status="turn_run_once",
            summary=f"Turn settlement guard prepared for turn={identity.turn_instance_id}",
            source_event_id=source_event_id or None,
            caused_by=source_event_id or None,
            details=details,
        )
        _append_rollout_event_line(log_path, receipt)
        return receipt


def retain_pending_heartbeat_action_selection(
    runtime_root: Path,
    *,
    goal_id: str,
    agent_id: str,
    turn_instance_id: str,
    todo_id: str,
    reason: str,
    goal_ref: Mapping[str, object] | None = None,
) -> tuple[dict[str, object], bool]:
    """Append an identity-less revision retaining one explicit Todo choice.

    The choice is not settlement authority.  It only fences a later no-argument
    reentry from silently replacing the agent's explicit selection with a new
    recommendation.  A later explicit selection may replace it until the Turn
    acquires its single settlement identity.
    """

    normalized_todo_id = normalize_todo_id(todo_id)
    if normalized_todo_id is None:
        raise HeartbeatReceiptIdentityConflictError(
            "pending heartbeat action selection requires a legal Todo id"
        )
    log_path = rollout_event_log_path(runtime_root, goal_id)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_cross_runtime_file_lock(
        log_path, operation="retain_heartbeat_action_selection"
    ):
        matching = _heartbeat_receipt_events(
            log_path,
            goal_id=goal_id,
            agent_id=agent_id,
            turn_instance_id=turn_instance_id,
            goal_ref=goal_ref,
        )
        effective, binding = _effective_heartbeat_receipt(matching)
        if effective is None:
            raise ValueError(
                "identity-less heartbeat receipt is missing; rerun the original guard"
            )
        if binding is not None:
            raise HeartbeatReceiptIdentityConflictError(
                "a settled heartbeat Turn cannot retain a different pending selection"
            )
        details_value = effective.get("details")
        effective_details_map = dict(details_value) if isinstance(details_value, Mapping) else {}
        plan = _call_receipt_policy("retain", {
            "todo_id": normalized_todo_id,
            "reason": reason,
            "effective_details": effective_details_map,
        })
        if plan.get("unchanged") is True:
            return effective, False
        details = _apply_receipt_details_patch(effective_details_map, plan)
        source_event_id = str(effective.get("event_id") or "").strip() or None
        retained = build_rollout_event(
            goal_id=goal_id,
            event_kind="quota_should_run",
            goal_ref=goal_ref,
            agent_id=agent_id,
            run_id=turn_instance_id,
            status="action_selection_deferred",
            summary=(
                "heartbeat explicit action selection retained without settlement "
                f"binding for turn={turn_instance_id}"
            ),
            source_event_id=source_event_id,
            caused_by=source_event_id,
            details=details,
        )
        _append_rollout_event_line(log_path, retained)
        return retained, True


def upgrade_identityless_heartbeat_receipt(
    runtime_root: Path,
    *,
    goal_id: str,
    agent_id: str,
    turn_instance_id: str,
    todo_id: str | None = None,
    replan_obligation_id: str | None = None,
    settlement_effect_id: str,
    status: str,
    summary: str,
    details: Mapping[str, object],
    goal_ref: Mapping[str, object] | None = None,
    required_semantic_replan_obligation_id: str | None = None,
) -> tuple[dict[str, object], bool]:
    """Append one settlement-bound receipt after an identity-less same-turn guard.

    The correction is append-only and serialized with the rollout log lock. A
    matching correction replays, a legacy Todo-only receipt gains its derived
    effect id, and effect-only or conflicting identities fail closed.
    """

    normalized_todo_id = str(todo_id or "").strip()
    normalized_replan_obligation_id = normalize_todo_replan_obligation_id(
        replan_obligation_id
    )
    normalized_effect_id = str(settlement_effect_id).strip()
    normalized_required_semantic_replan_obligation_id = (
        normalize_todo_replan_obligation_id(
            required_semantic_replan_obligation_id
        )
    )
    if (
        required_semantic_replan_obligation_id is not None
        and normalized_required_semantic_replan_obligation_id is None
    ):
        raise HeartbeatReceiptIdentityConflictError(
            "heartbeat receipt upgrade requires a valid semantic replan obligation"
        )
    if bool(normalized_todo_id) == bool(normalized_replan_obligation_id):
        raise HeartbeatReceiptIdentityConflictError(
            "heartbeat receipt upgrade requires exactly one deterministic "
            "settlement binding"
        )
    try:
        expected_identity_value = SettlementIdentity(
            goal_id=goal_id,
            agent_id=agent_id,
            todo_id=normalized_todo_id or None,
            turn_instance_id=turn_instance_id,
            replan_obligation_id=normalized_replan_obligation_id,
        )
    except ValueError as exc:
        raise HeartbeatReceiptIdentityConflictError(
            "heartbeat receipt upgrade requires exactly one deterministic "
            "settlement binding"
        ) from exc
    expected_effect_id = expected_identity_value.effect_id
    if normalized_effect_id != expected_effect_id:
        raise HeartbeatReceiptIdentityConflictError(
            "heartbeat receipt upgrade requires the deterministic settlement identity"
        )

    log_path = rollout_event_log_path(runtime_root, goal_id)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_cross_runtime_file_lock(
        log_path, operation="upgrade_heartbeat_receipt_identity"
    ):
        matching = _heartbeat_receipt_events(
            log_path,
            goal_id=goal_id,
            agent_id=agent_id,
            turn_instance_id=turn_instance_id,
            goal_ref=goal_ref,
        )
        effective, existing_identity = _effective_heartbeat_receipt(matching)
        if effective is None:
            raise ValueError(
                "identity-less heartbeat receipt is missing; rerun the original guard"
            )
        raw_eff_details = effective.get("details")
        eff_details_map = dict(raw_eff_details) if isinstance(raw_eff_details, Mapping) else {}
        incoming_details_map = dict(details)
        plan = _call_receipt_policy("upgrade", {
            "effective": dict(effective),
            **(_repair_facts(effective, matching) if existing_identity is not None else {}),
            "incoming_details": incoming_details_map,
            "turn_instance_id": turn_instance_id,
            "todo_id": normalized_todo_id,
            "replan_obligation_id": normalized_replan_obligation_id,
            "settlement_effect_id": normalized_effect_id,
            "required_semantic_replan_obligation_id": required_semantic_replan_obligation_id,
            "existing_binding": (
                {"binding_kind": existing_identity[0].value, "binding_id": existing_identity[1], "effect_id": existing_identity[2]}
                if existing_identity is not None else None
            ),
            "expected_binding": {
                "binding_kind": expected_identity_value.binding_kind.value,
                "binding_id": expected_identity_value.binding_id,
                "effect_id": normalized_effect_id,
            },
        })
        action = plan.get("action")
        if action == "replay":
            return effective, False
        if action == "repair":
            repaired = append_repaired_identity_upgrade_receipt(
                log_path, goal_id=goal_id, agent_id=agent_id, turn_instance_id=turn_instance_id,
                effective=effective,
                repaired_details=_apply_receipt_details_patch(eff_details_map, plan),
                goal_ref=goal_ref,
            )
            return repaired, True
        if action != "upgrade":
            raise TypeError("invalid heartbeat upgrade action")
        source_event_id = str(effective.get("event_id") or "").strip() or None
        corrected_details = _apply_receipt_details_patch(
            eff_details_map, plan, incoming_details=incoming_details_map
        )
        corrected = build_rollout_event(
            goal_id=goal_id,
            event_kind="quota_should_run",
            goal_ref=goal_ref,
            agent_id=agent_id,
            todo_id=normalized_todo_id or None,
            run_id=turn_instance_id,
            status=status,
            summary=summary,
            source_event_id=source_event_id,
            caused_by=source_event_id,
            details=corrected_details,
        )
        _append_rollout_event_line(log_path, corrected)
        return corrected, True


def bind_replan_successor_heartbeat_receipt(
    runtime_root: Path,
    *,
    goal_id: str,
    agent_id: str,
    turn_instance_id: str,
    replan_obligation_id: str,
    goal_ref: Mapping[str, object] | None = None,
) -> tuple[dict[str, object], bool]:
    """Bind an identity-less admitted replan when its successor is selected.

    Multi-candidate planning guards deliberately avoid binding a recommended
    Todo.  Creating a concrete successor is nevertheless an explicit semantic
    replan choice.  Upgrade that exact Turn to the already selected obligation
    before the Todo mutation so later writeback and spend reuse one causal
    identity.  The upgrade rechecks the effective guard while holding the
    rollout lock; stale or non-admitted semantic targets fail closed.
    """

    identity = SettlementIdentity(
        goal_id=goal_id,
        agent_id=agent_id,
        todo_id=None,
        turn_instance_id=turn_instance_id,
        replan_obligation_id=replan_obligation_id,
    )
    return upgrade_identityless_heartbeat_receipt(
        runtime_root,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_instance_id=turn_instance_id,
        replan_obligation_id=replan_obligation_id,
        settlement_effect_id=identity.effect_id,
        status="autonomous_replan_required",
        summary=(
            "heartbeat quota receipt bound by explicit replan successor selection "
            f"for turn={turn_instance_id}"
        ),
        details={},
        goal_ref=goal_ref,
        required_semantic_replan_obligation_id=replan_obligation_id,
    )


def requalify_bound_heartbeat_receipt(
    runtime_root: Path,
    *,
    goal_id: str,
    agent_id: str,
    turn_instance_id: str,
    todo_id: str | None,
    replan_obligation_id: str | None,
    status: str,
    details: dict[str, object],
    registry_path: Path | None,
    goal_ref: Mapping[str, object] | None,
) -> tuple[dict[str, object], bool]:
    """Transport current guard facts; TS owns same-binding work qualification."""
    from .accounting_admission import quota_accounting_admission
    from .settlement import read_heartbeat_settlement

    operation = "requalify_heartbeat_work"
    log_path = rollout_event_log_path(runtime_root, goal_id)

    @contextmanager
    def admit() -> Iterator[Mapping[str, object] | None]:
        admission = quota_accounting_admission(
            runtime_root=runtime_root, registry_path=registry_path, goal_id=goal_id,
            goal_ref=goal_ref, operation=operation, lock_legacy_index=False,
        ) if goal_ref is not None else nullcontext()
        with admission as source, exclusive_cross_runtime_file_lock(log_path, operation=operation):
            yield source

    with ExitStack() as locks:
        source = locks.enter_context(admit())
        events = _committed_agent_events(
            log_path, goal_id=goal_id, agent_id=agent_id, turn_instance_id=turn_instance_id, goal_ref=goal_ref,
        )
        original, observed_binding = _effective_heartbeat_receipt(_guard_events(events))
        original_details_value = original.get("details") if original else None
        original_details = original_details_value if isinstance(original_details_value, Mapping) else {}
        # Pin the original event across any wait. TS rechecks current settlement
        # and lease facts below before we accept its qualification for that event.
        guard_details = dict(details)
        guard_details.pop("lease_takeover_source", None)
        original_key = original_details.get("prepared_lease_key_sha256")
        current_key = details.get("prepared_lease_key_sha256")
        needs_source = bool(todo_id and original_key and (
            details.get("claim_lease_epoch")
            or (current_key and (current_key != original_key
                                 or original_details.get("prepared_lease_epoch") != details.get("prepared_lease_epoch")))
        ))
        if not needs_source and todo_id and observed_binding is not None and original_key and not current_key:
            expected_effect_id = observed_binding[2]
            turn_kinds = {
                event.get("event_kind")
                for event in events
                if isinstance(event.get("details"), Mapping)
                and str(event["details"].get("settlement_effect_id") or "").strip() == expected_effect_id
            }
            if "todo_complete" in turn_kinds and not (turn_kinds & {"refresh_state", "quota_spend", "todo_supersede"}):
                from ..coordination.local_authority import local_authority_is_promoted

                needs_source = local_authority_is_promoted(
                    runtime_root=runtime_root, goal_id=goal_id,
                )
        if needs_source:
            assert todo_id is not None
            from ..coordination.shadow_management import (
                require_shadow_primary_write_allowed, shadow_maintenance_lock_target,
            )
            from time import monotonic
            from ..effect_runtime import CANONICAL_AUTHORITY_WRITE_TIMEOUT_SECONDS
            from ..goals.turn_publication import acquire_admitted_maintenance
            from ..runtime.time import now_local_iso
            from .execution_preparation import _read_execution_snapshot

            source = acquire_admitted_maintenance(
                locks, shadow_maintenance_lock_target(runtime_root, goal_id), operation, source, admit,
                deadline=monotonic() + CANONICAL_AUTHORITY_WRITE_TIMEOUT_SECONDS,
            )
            require_shadow_primary_write_allowed(runtime_root, goal_id)
            snapshot = _read_execution_snapshot(runtime_root, goal_id, todo_id, include_takeover_basis=True)
            if snapshot is not None:
                guard_details["lease_takeover_source"] = {**snapshot, "observed_at": now_local_iso(timespec="microseconds")}
        readback = read_heartbeat_settlement(
            runtime_root, goal_id=goal_id, agent_id=agent_id, todo_id=todo_id,
            turn_instance_id=turn_instance_id, replan_obligation_id=replan_obligation_id,
            registry_path=registry_path, goal_ref=goal_ref, source_admission=source,
            borrow_source_admission=source is not None, heartbeat_reentry_guard=guard_details,
        )
        if original is None or readback is None or readback.identity.value is None:
            raise ValueError("work requalification requires the original admitted settlement identity")
        if readback.heartbeat_receipt is None or readback.heartbeat_receipt.get("event_id") != original.get("event_id"):
            raise HeartbeatReceiptIdentityConflictError("work requalification receipt readback changed")
        qualification = readback.heartbeat_reentry_qualification
        if not isinstance(qualification, Mapping) or not isinstance(qualification.get("append"), bool):
            raise RuntimeError("TypeScript heartbeat work qualification shape mismatch")
        if not qualification["append"]:
            return original, False
        qualified_details = qualification.get("details")
        if not isinstance(qualified_details, Mapping):
            raise RuntimeError("TypeScript heartbeat work qualification details missing")
        event_id = str(original.get("event_id") or "")
        receipt_revision = str(
            qualified_details.get("settlement_receipt_revision") or ""
        )
        summary = {
            "review_guard_upgrade": "same-Turn review guard upgraded without rebinding",
            "lease_readiness": "same-Turn lease readiness recorded without readmission",
            "lease_takeover": "current holder resumed the original Turn; validate saved results against current requirements",
            "completed_lease_takeover": "completing holder bound the retired lease generation for original Turn settlement",
        }.get(receipt_revision, "same-Turn work admission requalified without rebinding")
        corrected = build_rollout_event(
            goal_id=goal_id, goal_ref=goal_ref, event_kind="quota_should_run",
            agent_id=agent_id, todo_id=todo_id, run_id=turn_instance_id,
            status=(
                str(original.get("status") or status)
                if receipt_revision in {"lease_readiness", "lease_takeover", "completed_lease_takeover"}
                else status
            ),
            summary=summary,
            source_event_id=event_id, caused_by=event_id, details=dict(qualified_details),
        )
        _append_rollout_event_line(log_path, corrected)
        return corrected, True


def heartbeat_receipt_view(
    event: Mapping[str, object],
    *,
    turn_instance_id: str,
    status: str,
) -> dict[str, object]:
    """Delegate heartbeat receipt view projection to the single TypeScript owner."""
    details_value = event.get("details")
    details: Mapping[str, object] = details_value if isinstance(details_value, Mapping) else {}
    todo_id = str(details.get("todo_id") or "").strip()
    replan_obligation_id = normalize_todo_replan_obligation_id(details.get("replan_obligation_id"))
    effect_id = str(details.get("settlement_effect_id") or "").strip()
    request_subject = heartbeat_receipt_request_subject(event)
    work_lane_obligation_id = heartbeat_receipt_work_lane_obligation_id(event)
    settlement_identity_dict: dict[str, object] | None = None
    workspace_causality: dict[str, object] | None = None
    if (todo_id or replan_obligation_id or request_subject or work_lane_obligation_id) and effect_id:
        identity = SettlementIdentity(
            goal_id=str(event.get("goal_id") or ""),
            agent_id=str(event.get("agent_id") or ""),
            todo_id=todo_id or None,
            turn_instance_id=turn_instance_id,
            replan_obligation_id=replan_obligation_id,
            request_subject=request_subject,
            work_lane_obligation_id=work_lane_obligation_id,
        )
        settlement_identity_dict = identity.as_dict()
        workspace_causality = delivery_workspace_causality_from_event_details(details, todo_id=todo_id or None)
    result = _call_receipt_policy("view", {
        "event": dict(event),
        "turn_instance_id": turn_instance_id,
        "status": status,
        "settlement_identity": settlement_identity_dict,
        "delivery_workspace_causality": workspace_causality,
    })
    receipt = result.get("receipt")
    if not isinstance(receipt, dict):
        raise TypeError("TypeScript heartbeat receipt view shape mismatch")
    return receipt


def attach_uncommitted_heartbeat_receipt(
    payload: dict[str, object],
    *,
    turn_instance_id: str,
) -> None:
    """Expose an accurate non-durable receipt for an incomplete preflight."""

    payload["heartbeat_receipt"] = {
        "schema_version": HEARTBEAT_RECEIPT_SCHEMA_VERSION,
        "turn_instance_id": turn_instance_id,
        "status": "not_committed",
        "stall_observation": "not_evaluated",
        "reason_code": str(
            payload.get("error_code") or "quota_preflight_incomplete"
        ),
    }


def fail_heartbeat_receipt(
    payload: dict[str, object],
    *,
    turn_instance_id: str,
    stall_observation: str,
    reason: str,
) -> None:
    payload.update(
        {
            "ok": False,
            "decision": "skip",
            "should_run": False,
            "effective_action": EffectiveAction.HEARTBEAT_RECEIPT_WRITE_FAILED.value,
            "state": "blocked_health",
            "waiting_on": "codex",
            "reason": reason,
            "recommended_action": (
                "retry quota should-run with the same --turn-instance-id after "
                "repairing heartbeat receipt writeback"
            ),
            "heartbeat_receipt": {
                "schema_version": HEARTBEAT_RECEIPT_SCHEMA_VERSION,
                "turn_instance_id": turn_instance_id,
                "status": "write_failed",
                "stall_observation": stall_observation,
            },
        }
    )
