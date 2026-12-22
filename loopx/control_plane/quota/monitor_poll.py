from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping, Sequence
from ..runtime.json_clone import clone_json_mapping
from pathlib import Path

from ...agent_registry import registered_agent_ids_from_registry
from ..agents.capability_gate import runtime_capabilities_for_cli_projection
from ..effect_runtime import EffectRuntimeRejected, effect_runtime_result
from ..runtime.time import now_local_iso
from ..todos.contract import plan_todo_authoring_scope
from ..todos.contract import (
    TODO_TASK_CLASS_MONITOR,
    normalize_todo_claimed_by,
    normalize_todo_id,
    normalize_todo_resume_when,
)
from ..todos.external_wait_contract import (
    build_monitor_advancement_authoring_contract,
)
from ..todos.todo_semantics import todo_item_task_class
from .accounting_admission import quota_accounting_admission
from .decision_summary import compact_quota_decision, quota_decision_agent_id
from .effective_action import EffectiveAction
from .monitor_poll_lease_transport import (
    Payload as Payload,
    PayloadView as PayloadView,
    QUOTA_MONITOR_POLL_CLASSIFICATION as QUOTA_MONITOR_POLL_CLASSIFICATION,
    QUOTA_MONITOR_POLL_COMMIT_REQUEST_SCHEMA as QUOTA_MONITOR_POLL_COMMIT_REQUEST_SCHEMA,
    _clean_text as _clean_text,
    _find_monitor_poll_turn as _find_monitor_poll_turn,
    _index_digest as _index_digest,
    _list_items as _list_items,
    _mapping as _mapping,
    _monitor_poll_effect_id as _monitor_poll_effect_id,
    _monitor_poll_receipt_path as _monitor_poll_receipt_path,
    _normalized_poll_targets as _normalized_poll_targets,
    _observation_packet as _observation_packet,
    _opt_int as _opt_int,
    _opt_str as _opt_str,
    _persisted_monitor_effect_id as _persisted_monitor_effect_id,
    _prepend_unique_run as _prepend_unique_run,
    _provider_writeback as _provider_writeback,
    _reload_status_after_monitor_writeback as _reload_status_after_monitor_writeback,
    _request as _request,
    _status_with_monitor_poll as _status_with_monitor_poll,
    _str_list as _str_list,
    current_monitor_lease_proof,
    find_quota_monitor_poll_turn as find_quota_monitor_poll_turn,
    resolve_due_monitor_candidate as resolve_due_monitor_candidate,
    resolve_monitor_poll_target as resolve_monitor_poll_target,
)
from .spend_sources import DEFAULT_SLOT_SPEND_SOURCE

QUOTA_MONITOR_POLL_COMMIT_RESULT_SCHEMA = (
    "loopx_quota_monitor_poll_commit_result_v0"
)


class _NativeMonitorPollRejected(ValueError):
    def __init__(self, message: str, *, diagnostic_code: str) -> None:
        super().__init__(message)
        self.diagnostic_code = diagnostic_code


def _monitor_candidate(value: object) -> Payload | None:
    if not isinstance(value, dict) or todo_item_task_class(value) != TODO_TASK_CLASS_MONITOR:
        return None
    todo_id = normalize_todo_id(value.get("todo_id"))
    target_key = _clean_text(value.get("target_key"))
    if not todo_id and not target_key:
        return None
    resume_when = normalize_todo_resume_when(value.get("resume_when"))
    return {
        "todo_id": todo_id,
        "target_key": target_key,
        "task_class": TODO_TASK_CLASS_MONITOR,
        **({"resume_when": resume_when} if resume_when else {}),
    }


def _due_monitor_candidates(before: PayloadView) -> list[Payload]:
    contract = _mapping(before.get("work_lane_contract"))
    if not contract and before.get("effective_action") == EffectiveAction.AUTONOMOUS_REPLAN_REQUIRED.value:
        # Project due facts for independent observations only. The heartbeat
        # still carries the replan obligation and no monitor instruction.
        return _summary_due_monitors(before)
    if contract.get("must_attempt_work") is not True:
        return []
    if contract.get("obligation") == "attempt_due_monitor":
        selected = _monitor_candidate(before.get("agent_lane_next_action"))
        if selected:
            return [selected]
        selected_todo_id = normalize_todo_id(contract.get("selected_todo_id"))
        for value in _list_items(contract.get("monitor_due_items")):
            candidate = _monitor_candidate(value)
            if candidate and (
                not selected_todo_id or candidate["todo_id"] == selected_todo_id
            ):
                return [candidate]
        return []
    reason_codes = contract.get("reason_codes")
    if not isinstance(reason_codes, list) or "due_monitor_context" not in reason_codes:
        return []
    return _summary_due_monitors(before)


def _summary_due_monitors(before: PayloadView) -> list[Payload]:
    summary = _mapping(before.get("agent_todo_summary"))
    candidates: list[Payload] = []
    for value in _list_items(summary.get("monitor_due_items")):
        candidate = _monitor_candidate(value)
        if candidate and candidate not in candidates:
            candidates.append(candidate)
    return candidates


def _vision_wait_state(before: PayloadView) -> Payload:
    if before.get("schema_version") == "goal_vision_wait_state_v0":
        return _mapping(before)
    return _mapping(before.get("vision_wait_state")) or _mapping(
        _mapping(before.get("goal_frontier_projection")).get("vision_wait_state")
    )


def _runtime_capabilities(before: PayloadView) -> list[str] | None:
    values = _mapping(before.get("agent_identity")).get("runtime_available_capabilities")
    return runtime_capabilities_for_cli_projection(values) if isinstance(values, list) else None


def _decision_packet(
    before: PayloadView,
    *,
    goal_id: str,
    todo_id: str | None,
    target_key: str | None,
    registry_path: Path | None = None,
    runtime_root: Path | None = None,
    authorized_due_monitor_poll: bool | None = None,
    todo_id_explicit: bool = False,
) -> Payload:
    before_dict = _mapping(before)
    agent_id = quota_decision_agent_id(before_dict)
    lane = _mapping(before.get("work_lane_contract"))
    due_candidates = _due_monitor_candidates(before)
    # The compact summary displays one due watch. If it is cooling down,
    # the pump can legitimately schedule a different explicit target.
    summary = _mapping(before.get("agent_todo_summary"))
    check_omitted = (
        not lane and before.get("effective_action") == EffectiveAction.AUTONOMOUS_REPLAN_REQUIRED.value
        and bool(agent_id and todo_id and target_key and todo_id_explicit and due_candidates)
        and (_opt_int(summary.get("monitor_due_count")) or 0) > len(due_candidates)
        and all(row.get("todo_id") != todo_id for row in due_candidates)
    )
    registry_due = resolve_due_monitor_candidate(
        registry_path=registry_path,
        runtime_root=runtime_root,
        goal_id=goal_id,
        todo_id=todo_id,
        target_key=target_key,
        selection_identity=_mapping(before.get("agent_identity")) if check_omitted else None,
    )
    if check_omitted and (candidate := _monitor_candidate(registry_due)):
        due_candidates.append(candidate)
    if registry_due:
        registry_due["todo_id_explicit"] = todo_id_explicit and todo_id is not None
    if authorized_due_monitor_poll is False:
        due_candidates = []
        registry_due = {}
    elif authorized_due_monitor_poll is True:
        lane.update(must_attempt_work=True, obligation="attempt_due_monitor")
        requested: Payload = {
            "todo_id": todo_id,
            "target_key": target_key,
            "task_class": TODO_TASK_CLASS_MONITOR,
        }
        if requested not in due_candidates:
            due_candidates.append(requested)
    gate_scope: Payload | None = None
    if (before.get("requires_user_action") is True and registry_path is not None
        and registry_due.get("todo_id")):
        from ...control_plane.todos.list_readback import list_goal_todos
        from ..todos.decision_scope import todo_gate_scope_projections
        snapshot = list_goal_todos(registry_path=registry_path, goal_id=goal_id,
            runtime_root_arg=str(runtime_root) if runtime_root else None, limit=None)
        records = [item for item in _list_items(snapshot.get("todos")) if isinstance(item, dict)]
        targets = [item for item in records if item.get("todo_id") == registry_due["todo_id"]]
        if len(targets) == 1:
            gate_scope = todo_gate_scope_projections(
                [item for item in records if item.get("role") == "user"], targets,
                agent_id=agent_id)[0]
    return {
        **compact_quota_decision(before_dict),
        "goal_id": goal_id,
        "agent_id": agent_id,
        "recommended_action": before.get("recommended_action"),
        "reason": before.get("reason"),
        "requires_user_action": before.get("requires_user_action") is True,
        "heartbeat_recommendation": _mapping(
            before.get("heartbeat_recommendation")
        ),
        "work_lane_contract": lane,
        "external_evidence_observation": _mapping(
            before.get("external_evidence_observation")
        ),
        "vision_wait_state": _vision_wait_state(before),
        "due_monitor_candidates": due_candidates,
        "registry_due_monitor": registry_due,
        **({"auxiliary_gate_scope": gate_scope} if gate_scope is not None else {}),
    }


def _native_result(request: PayloadView) -> Payload:
    try:
        result = effect_runtime_result("quota.monitor_poll.commit", request)
    except EffectRuntimeRejected as exc:
        raise _NativeMonitorPollRejected(
            str(exc),
            diagnostic_code=exc.diagnostic_code,
        ) from None
    if (
        not isinstance(result, Mapping)
        or result.get("schema_version")
        != QUOTA_MONITOR_POLL_COMMIT_RESULT_SCHEMA
    ):
        raise RuntimeError("TypeScript quota monitor-poll result shape mismatch")
    return _mapping(result)


def build_quota_monitor_poll_event(
    before: PayloadView,
    *,
    source: str = DEFAULT_SLOT_SPEND_SOURCE,
    generated_at: str | None = None,
    reason_summary: str | None = None,
    todo_id: str | None = None,
    target_key: str | None = None,
    result_hash: str | None = None,
    material_change: bool = False,
    material_change_scope: str | None = None,
    authorized_due_monitor_poll: bool | None = None,
    turn_instance_id: str | None = None,
) -> Payload:
    goal_id = str(before.get("goal_id") or "").strip()
    safe_todo_id, safe_target_key, safe_result_hash, normalized_turn_id = _normalized_poll_targets(
        todo_id=todo_id, target_key=target_key, result_hash=result_hash,
        turn_instance_id=turn_instance_id,
    )
    decision = _decision_packet(
        before,
        goal_id=goal_id,
        todo_id=safe_todo_id,
        target_key=safe_target_key,
        authorized_due_monitor_poll=authorized_due_monitor_poll,
    )
    observation = _observation_packet(
        before=before,
        reason_summary=reason_summary,
        todo_id=safe_todo_id,
        target_key=safe_target_key,
        result_hash=safe_result_hash,
        material_change=material_change,
        material_change_scope=material_change_scope,
    )
    native = _native_result(
        _request(
            phase="event",
            effect_id=f"quota-monitor-poll:event:{uuid.uuid4().hex}",
            runtime_root=None,
            goal_id=goal_id,
            source=source,
            generated_at=generated_at or now_local_iso(),
            execute=False,
            expected_index_digest=None,
            turn_instance_id=normalized_turn_id,
            decision=decision,
            observation=observation,
        )
    )
    record = native.get("record")
    if not isinstance(record, Mapping):
        raise TypeError("TypeScript quota monitor-poll preview omitted its record")
    return _mapping(record)


def _monitor_poll_failure(
    *,
    goal_id: str,
    execute: bool,
    source: str,
    agent_id: str | None,
    todo_id: str | None,
    target_key: str | None,
    result_hash: str | None,
    material_change: bool,
    material_change_scope: str | None,
    reason: str,
    before: PayloadView,
    turn_instance_id: str | None = None,
) -> Payload:
    payload: Payload = {
        "ok": False,
        "mode": "monitor-poll",
        "dry_run": not execute,
        "goal_id": goal_id,
        "appended": False,
        "registry_mutated": False,
        "source": _clean_text(source) or DEFAULT_SLOT_SPEND_SOURCE,
        "agent_id": normalize_todo_claimed_by(agent_id),
        "todo_id": todo_id,
        "target_key": target_key,
        "result_hash": result_hash,
        "material_change": material_change,
        "material_change_scope": material_change_scope,
        "reason": reason,
        "decision_summary": {
            "before": compact_quota_decision(_mapping(before)),
            "after": None,
        },
        "before": before,
        "after": None,
    }
    if turn_instance_id:
        payload["turn_instance_id"] = turn_instance_id
        payload["replayed"] = False
    return payload


def _capability_declaration_retry(before: PayloadView) -> Payload | None:
    gate = _mapping(before.get("capability_gate"))
    missing = [
        str(item).strip()
        for item in _list_items(gate.get("missing")) if str(item).strip()
    ]
    if not missing:
        return None
    return {
        "schema_version": "monitor_poll_capability_retry_v0",
        "command": "quota monitor-poll",
        "missing": missing,
        "cli_args": [
            arg
            for capability in missing
            for arg in ("--available-capability", capability)
        ],
        "reason": (
            "monitor-poll recomputes should-run; if these capabilities are "
            "present in the current agent environment, repeat the runtime "
            "capability declarations"
        ),
    }


def _monitor_advancement_authoring_fields(
    *,
    material_change: bool,
    monitor_todo_id: object,
    material_change_scope: object = None,
    successor_todo_ids: list[str],
) -> Payload:
    """Attach the optional cross-command recipe outside the hot-path reducer."""

    if not material_change:
        return {}
    return {
        "authoring_contract": build_monitor_advancement_authoring_contract(
            monitor_todo_id=str(monitor_todo_id or "") or None,
            material_change_scope=str(material_change_scope or "") or None,
            successor_todo_ids=successor_todo_ids,
        )
    }


def record_quota_monitor_poll_for_decision(
    before: PayloadView,
    status_payload: PayloadView,
    *,
    goal_id: str,
    after_decision: Callable[[Payload], PayloadView],
    render_markdown: Callable[[Payload], str] | None = None,  # Retained for existing callers.
    registry_path: Path | None = None,
    execute: bool = False,
    source: str = DEFAULT_SLOT_SPEND_SOURCE,
    reason_summary: str | None = None,
    agent_id: str | None = None,
    settlement_todo_id: str | None = None,
    todo_id: str | None = None,
    target_key: str | None = None,
    result_hash: str | None = None,
    material_change: bool = False,
    material_change_scope: str | None = None,
    cadence: str | None = None,
    next_due_at: str | None = None,
    next_agent_todo: str | None = None,
    next_action_kind: str | None = None,
    next_task_repository: str | None = None,
    next_required_capabilities: Sequence[str] | None = None,
    next_continuation_policy: str | None = None,
    next_target_key: str | None = None,
    next_user_todo: str | None = None,
    next_user_task_class: str | None = None,
    next_claimed_by: str | None = None,
    next_agent_priority: str | None = None,
    next_user_priority: str | None = None,
    task_lease_idempotency_key: str | None = None,
    task_lease_expected_version: int | None = None,
    use_current_task_lease: bool = False,
    auxiliary_settlement_todo: PayloadView | None = None,
    turn_instance_id: str | None = None,
    _index_lock_held: bool = False,
    status_reloader: Callable[[], PayloadView] | None = None,
    goal_ref: PayloadView | None = None,
    recovery_effect_id: str | None = None,
    todo_id_explicit: bool = True,
) -> Payload:
    safe_todo_id, safe_target_key, safe_result_hash, normalized_turn_id = _normalized_poll_targets(
        todo_id=todo_id, target_key=target_key, result_hash=result_hash,
        turn_instance_id=turn_instance_id,
    )
    raw_runtime_root = status_payload.get("runtime_root")
    if not raw_runtime_root:
        raise ValueError("status payload does not include runtime_root")
    runtime_root = Path(str(raw_runtime_root)).expanduser()
    index_path = runtime_root / "goals" / goal_id / "runs" / "index.jsonl"
    decision_agent_id = quota_decision_agent_id(_mapping(before))
    effect_id = _monitor_poll_effect_id(
        runtime_root=runtime_root,
        goal_id=goal_id,
        agent_id=decision_agent_id,
        turn_instance_id=normalized_turn_id,
        todo_id=safe_todo_id,
        target_key=safe_target_key,
        goal_ref=goal_ref,
    )
    if use_current_task_lease:
        if not safe_todo_id or not normalized_turn_id or not decision_agent_id:
            raise ValueError("current task lease transport requires exact Turn, Todo, and agent identity")
        task_lease_idempotency_key, task_lease_expected_version = current_monitor_lease_proof(
            runtime_root=runtime_root,
            goal_id=goal_id,
            todo_id=safe_todo_id,
            agent_id=decision_agent_id,
            effect_id=effect_id,
        )
    if execute and (safe_todo_id or safe_target_key) and not use_current_task_lease:
        from ..coordination.local_authority import (
            CanonicalAuthorityRequired,
            read_canonical_todos_if_promoted,
        )

        # Selected-provider failure always refuses. Only an existing transaction
        # may reach the typed recovery owner before fresh canonical admission;
        # file existence routes the request, never validates its receipt.
        try:
            read_canonical_todos_if_promoted(
                runtime_root=runtime_root,
                goal_id=goal_id,
            )
        except CanonicalAuthorityRequired:
            if not _monitor_poll_receipt_path(runtime_root, goal_id, effect_id).exists():
                raise
            recovery_effect_id = effect_id
    decision = _decision_packet(
        before,
        goal_id=goal_id,
        todo_id=safe_todo_id,
        target_key=safe_target_key,
        registry_path=registry_path,
        runtime_root=runtime_root,
        todo_id_explicit=todo_id_explicit,
    )
    if auxiliary_settlement_todo is not None:
        decision["auxiliary_settlement_todo"] = {
            key: auxiliary_settlement_todo.get(key)
            for key in ("todo_id", "task_class", "status", "claimed_by", "excluded_agents")
        }
    observation = _observation_packet(
        before=before,
        agent_id=agent_id,
        settlement_todo_id=settlement_todo_id,
        reason_summary=reason_summary,
        todo_id=safe_todo_id,
        target_key=safe_target_key,
        result_hash=safe_result_hash,
        material_change=material_change,
        material_change_scope=material_change_scope,
        cadence=cadence,
        next_due_at=next_due_at,
        next_agent_todo=next_agent_todo,
        next_action_kind=next_action_kind,
        next_task_repository=next_task_repository,
        next_required_capabilities=next_required_capabilities,
        next_continuation_policy=next_continuation_policy,
        next_target_key=next_target_key,
        next_user_todo=next_user_todo,
        next_user_task_class=next_user_task_class,
        next_claimed_by=next_claimed_by,
        next_agent_priority=next_agent_priority,
        next_user_priority=next_user_priority,
        task_lease_idempotency_key=task_lease_idempotency_key,
        task_lease_expected_version=task_lease_expected_version,
    )
    generated_at = now_local_iso()

    def failure(reason: str, *, include_capability_retry: bool = False) -> Payload:
        payload = _monitor_poll_failure(
            goal_id=goal_id, execute=execute, source=source, agent_id=agent_id,
            todo_id=safe_todo_id, target_key=safe_target_key,
            result_hash=safe_result_hash, material_change=material_change,
            material_change_scope=material_change_scope, reason=reason,
            before=before, turn_instance_id=normalized_turn_id,
        )
        if include_capability_retry:
            retry = _capability_declaration_retry(before)
            if retry:
                payload["capability_retry"] = retry
                missing = _str_list(retry.get("missing"))
                payload["reason"] = f"{reason}; {retry['reason']}: {', '.join(missing)}"
        return payload

    def transact(source_admission: PayloadView | None) -> tuple[Payload, Payload]:
        # Recheck the transport precondition inside the same quota admission as
        # the native receipt read. A legal no-effect abort may have removed it
        # since target selection; that must never turn recovery into a new poll.
        if recovery_effect_id is not None and (
            effect_id != recovery_effect_id or
            not _monitor_poll_receipt_path(runtime_root, goal_id, effect_id).exists()
        ):
            raise ValueError("original Monitor poll transaction is unavailable; reconcile its original operation before retrying")
        expected_digest = _index_digest(index_path)

        def request_for(
            phase: str,
            *,
            provider_receipt: PayloadView | None = None,
            status_reload_warning: PayloadView | None = None,
        ) -> Payload:
            return _request(
                phase=phase, effect_id=effect_id, runtime_root=runtime_root,
                goal_id=goal_id, source=source, generated_at=generated_at,
                execute=execute, expected_index_digest=expected_digest,
                turn_instance_id=normalized_turn_id, decision=decision,
                observation=observation, provider_receipt=provider_receipt,
                status_reload_warning=status_reload_warning,
                goal_ref=goal_ref, source_admission=source_admission,
            )

        after_status = clone_json_mapping(_mapping(status_payload))
        if not (safe_todo_id or safe_target_key):
            return _native_result(request_for("commit")), after_status

        # Validate explicit claim routing before quota reserves a pending effect.
        # Exact retries keep their frozen admission if registry membership changed.
        receipt_path = _monitor_poll_receipt_path(runtime_root, goal_id, effect_id)
        if next_claimed_by and registry_path is not None and not receipt_path.exists():
            plan_todo_authoring_scope(
                command="create", role="agent", goal_id=goal_id,
                registered_agents=registered_agent_ids_from_registry(registry_path, goal_id),
                intent={"task_class": "advancement_task", "status": "open",
                        "actor_agent_id": decision_agent_id, "claimed_by": next_claimed_by},
            )

        native = _native_result(request_for("preflight"))
        if native.get("status") != "provider_required":
            return native, after_status
        plan = native.get("provider_plan")
        if not isinstance(plan, Mapping):
            raise TypeError("TypeScript monitor-poll preflight omitted provider plan")
        if registry_path is None:
            raise ValueError("monitor todo writeback requires registry_path")
        from ..coordination.local_authority import LocalCoordinationAuthorityUnavailable

        try:
            provider_receipt = _provider_writeback(
                plan,
                registry_path=registry_path,
                runtime_root=runtime_root,
                available_capabilities=_runtime_capabilities(before),
            )
        except LocalCoordinationAuthorityUnavailable as exc:
            # Transport the owner's typed negative evidence. TypeScript alone
            # decides whether it releases the exact pending reservation. An
            # outage/ambiguous commit carries no no-effect proof and is retained.
            if execute and exc.payload.get("no_effect") is not None:
                _native_result(request_for("provider_rejected", provider_receipt=exc.payload))
            raise
        status_warning: Payload | None = None
        if execute:
            after_status, status_warning = _reload_status_after_monitor_writeback(
                status_payload,
                status_reloader=status_reloader,
            )
        native = _native_result(
            request_for("commit", provider_receipt=provider_receipt, status_reload_warning=status_warning)
        )
        return native, after_status

    try:
        if _index_lock_held:
            if goal_ref is not None:
                raise ValueError(
                    "exact GoalRef monitor poll requires quota source admission"
                )
            native, after_status = transact(None)
        else:
            with quota_accounting_admission(
                runtime_root=runtime_root,
                registry_path=registry_path,
                goal_id=goal_id,
                goal_ref=goal_ref,
                operation="quota_monitor_poll_index",
                lock_legacy_index=execute,
            ) as source_admission:
                native, after_status = transact(source_admission)
    except ValueError as exc:
        from ..coordination.local_authority import (
            CanonicalAuthorityRequired,
            LocalCoordinationAuthorityRejection,
        )

        if isinstance(exc, CanonicalAuthorityRequired):
            # Moving fresh admission under the quota lock must preserve the
            # public refusal type and its structured migration/no-write facts.
            raise
        payload = failure(
            str(exc),
            include_capability_retry=(
                isinstance(exc, _NativeMonitorPollRejected)
                and exc.diagnostic_code == "monitor_poll_admission_rejected"
            ),
        )
        if isinstance(exc, _NativeMonitorPollRejected):
            payload["error_code"] = exc.diagnostic_code
        elif isinstance(exc, LocalCoordinationAuthorityRejection):
            payload["error_code"] = exc.code
        return payload

    if native.get("status") == "conflict":
        payload = failure(
            str(native.get("reason") or "quota monitor-poll transaction conflict")
        )
        if normalized_turn_id and native.get("reason_code") == "effect_id_conflict":
            payload["error_code"] = "heartbeat_receipt_identity_conflict"
            conflicts = native.get("conflict_fields")
            payload["conflict_fields"] = (
                list(conflicts) if isinstance(conflicts, list) else []
            )
        return payload

    committed_payload = native.get("payload")
    if not isinstance(committed_payload, Mapping) or committed_payload.get("ok") is not True:
        raise RuntimeError("TypeScript quota monitor-poll commit omitted its payload")
    result = _mapping(committed_payload)
    index_record = native.get("index_record")
    if execute and isinstance(index_record, dict):
        after_status = _status_with_monitor_poll(
            after_status,
            goal_id=goal_id,
            index_record=_mapping(index_record),
        )
    after = after_decision(after_status)
    result["decision_summary"] = {
        "before": compact_quota_decision(_mapping(before)),
        "after": compact_quota_decision(_mapping(after)),
    }
    successor_todo_ids = result.get("successor_todo_ids")
    result.update(
        _monitor_advancement_authoring_fields(
            material_change=result.get("material_change") is True,
            monitor_todo_id=result.get("todo_id"),
            material_change_scope=result.get("material_change_scope"),
            successor_todo_ids=(
                [str(item) for item in successor_todo_ids]
                if isinstance(successor_todo_ids, list)
                else []
            ),
        )
    )
    result["before"] = before
    result["after"] = after
    return result
