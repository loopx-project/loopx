"""Wake original opted-in conversations using the existing Core admission and worker."""
from __future__ import annotations

import copy
import time
from collections.abc import Callable, Mapping, Sequence
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

from ...extensions.managed_delivery import authorized_continuation_reply_routes
from ...cli_commands.lark_inbox import build_lark_operator_inbox_urgency_projector
from ...control_plane.agents.agent_scope_frontier import (
    AgentScopeFrontierAction,
    ready_deferred_successor_reopen_candidate,
)
from ...control_plane.quota.effective_action import EffectiveAction
from ...control_plane.todos.quota_selection import StaleCanonicalQuotaSourceError
from ...control_plane.todos.todo_semantics import advancement_snapshot_digest
from ...control_plane.turn_driver.loop_controller import (
    ScheduledTurnCheck, ValidatedTurnReceipt, continuation_decision, scheduled_turn_followups,
    progress_identity, resolve_validated_progress_continuation_step,
)
from ...control_plane.work_items.action_selection_contract import action_portfolio_requires_explicit_selection
from ...control_plane.work_items.work_lane import operator_inbox_capability
from .codex_context import cold_writer_busy
from .managed_material_review_recovery import (
    MATERIAL_REVIEW_RECOVERY_EXHAUSTED_ERROR_CODE,
    MATERIAL_REVIEW_UNKNOWN_EFFECTS_ERROR_CODE as MATERIAL_REVIEW_UNKNOWN_EFFECTS_ERROR_CODE,
    MAX_MATERIAL_REVIEW_RECOVERY_ATTEMPTS as MAX_MATERIAL_REVIEW_RECOVERY_ATTEMPTS,
    MaterialReviewRecoveryExhaustedError,
    _is_journal_verified_zero_write_host_failure as _is_journal_verified_zero_write_host_failure,
    _is_non_retryable_material_review_failure as _is_non_retryable_material_review_failure,
    _is_zero_write_material_review_failure as _is_zero_write_material_review_failure,
    _material_review_page_has_zero_side_effects,
    _material_review_recovery_notice_id as _material_review_recovery_notice_id,
    _past_material_review_recovery_cooldown,
    _record_material_review_recovery_exhausted_notice as _record_material_review_recovery_notice_impl,
    _resolve_material_review_operation_id as _resolve_material_review_operation_id_impl,
)
from .managed_retry import (
    ADVANCEMENT_PROGRESS_STEP_PREFIX, QuotaRecover, Recover, automatic_advancement, choice_operation,
    completed_native_execution as _completed_native_execution, stale_selection,
    _progress_after_wait, _retry_across_executors, held_choice_ids, next_replan_attempt, progress_after_failed_start,
    progress_after_failed_choice, quota_cooldown_due_ms, quota_recovery_probe, reviewed_worker,
    owns_attempt, recent_automatic_turns, recovery_probe, retained_choice_owner, retry_candidate, scheduled_followup,
    needs_settlement_journal, steered_wait, superseded_stop, task_stop_observation, _owned_execution,
)
from ...control_plane.runtime.startup_timing import slow_startup
from .steward_commands import (
    NativeStewardCommandError,
    native_agent_inventory,
    native_agent_todos,
    native_command,
    native_goal_source,
)
from .steward_monitor_turns import (
    ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX,
    ADVANCEMENT_QUOTA_RETRY_PREFIX,
    FOLLOWUP_TARGET_PREFIX,
    advancement_turn_id,
    confirmed_advancement_attempt,
    latest_advancement_attempt,
    resolve_advancement_attempt_id,
)

if TYPE_CHECKING:
    from .managed_history import ManagedHistory
    from .steward_managed_mode import ManagedSessionTurn


def _scoped_inbox_projector(
    controller: Any,
    goal_id: str,
    *,
    allowed_reply_routes: Sequence[str],
    defer_material_review_preemption: bool = True,
) -> Callable[..., dict[str, Any]]:
    runtime_root_arg: Any = None
    if getattr(controller, "registry_path", None) is not None:
        try:
            _, runtime_root_arg = native_goal_source(controller, goal_id)
        except (OSError, ValueError):
            runtime_root_arg = getattr(controller, "coordination_runtime_root", None)
    return build_lark_operator_inbox_urgency_projector(
        runtime_root_arg=runtime_root_arg,
        allowed_reply_routes=allowed_reply_routes,
        defer_material_review_preemption=defer_material_review_preemption,
    )


def _inventory(controller: Any, actor: Mapping[str, Any], guard: Mapping[str, Any],
               holds: set[str] | None = None) -> dict[str, Any]:
    summary, selected = guard.get("agent_todo_summary"), guard.get("selected_todo")
    return native_agent_inventory(controller, actor, holds, {
        "reserved_prefixes": ["cadence_", FOLLOWUP_TARGET_PREFIX],
        "selected": selected.get("todo_id") if isinstance(selected, Mapping) else None,
        "summary": {lane: [r.get("todo_id") for r in items if isinstance(r, Mapping)]
                    for lane, items in summary.items() if isinstance(items, list)} if isinstance(summary, Mapping) else {},
    })


def _candidates(inventory: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    by_id = {row["todo_id"]: row for row in inventory["todos"] if row.get("todo_id")}
    return {key: by_id[key] for key in inventory["candidate_ids"]}


_IDLE_MATERIAL_REVIEW_ACTIONS = frozenset({"terminal_no_followup", "monitor_quiet_skip"})


def _resolve_material_review_operation_id(
    store: Any, session: str, page_ref: str, *, now: float | None = None,
    zero_inbox_effects_fn: Callable[[], bool] | None = None,
) -> str | None:
    return _resolve_material_review_operation_id_impl(
        store, session, page_ref, now=now, cooldown_fn=_past_material_review_recovery_cooldown,
        zero_inbox_effects_fn=zero_inbox_effects_fn,
    )


def _record_material_review_recovery_exhausted_notice(
    service: Any, actor: dict[str, Any], *, session: str, page_ref: str,
    drain_limit: int = 20, error_code: str = MATERIAL_REVIEW_RECOVERY_EXHAUSTED_ERROR_CODE,
) -> str | None:
    return _record_material_review_recovery_notice_impl(
        service, actor, session=session, page_ref=page_ref, drain_limit=drain_limit,
        error_code=error_code, goal_source_fn=native_goal_source,
    )


@slow_startup("quota_guard")
def _should_run_guard(
    controller: Any,
    *,
    goal_id: str,
    agent_id: str,
    allowed_reply_routes: Sequence[str],
    defer_material_review_preemption: bool = True,
    workspace: Path | None = None,
    turn_host: str | None = None,
) -> dict[str, Any]:
    return native_command(
        controller,
        [
            "quota", "should-run", "--goal-id", goal_id, "--agent-id", agent_id,
            "--dry-run", "--context-delivery", "off",
        ],
        guard_workspace=workspace, guard_turn_host=turn_host,
        operator_inbox_urgency_projector=_scoped_inbox_projector(
            controller,
            goal_id,
            allowed_reply_routes=allowed_reply_routes,
            defer_material_review_preemption=defer_material_review_preemption,
        ),
    )


def _submit_replan(
    service: ManagedSessionTurn, actor: dict[str, Any], operation: str, observed: object,
    *, review: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    turn, created = service.submit(
        actor["session_id"], agent_id=actor["agent_id"], operation_id=operation, _automatic=True,
        _observed_activity_at=observed if isinstance(observed, str) else None,
        **({"_held_review": review} if review else {}),
    )
    return turn if created else None


def _submit_idle_replan(
    service: ManagedSessionTurn, actor: dict[str, Any], *, review: dict[str, str] | None = None,
    observed: str | None = None, intake: dict[str, str] | None = None,
    cancelled: Callable[[], bool] = lambda: False,
) -> dict[str, Any] | None:
    from ...control_plane.quota.live_decision_turn_reads import held_review_scope
    from .steward_managed_mode import managed_session_host_for_session

    path = actor.get("workspace_path")
    goal, agent, session = actor["goal_id"], actor["agent_id"], actor["session_id"]
    root = native_goal_source(service.controller, goal)[1] if review else None
    with held_review_scope(root, actor, review, intake):
        guard = _should_run_guard(
            service.controller, goal_id=goal, agent_id=agent, allowed_reply_routes=(),
            defer_material_review_preemption=False, workspace=Path(path) if path else None,
            turn_host=managed_session_host_for_session(service.store.load_session(session) or {}),
        )
    cadence = guard.get("automation_cadence_readback") or {}
    if (cadence.get("eligibility") or {}).get("eligible_now") is False or guard.get("should_run") is not True:
        return None
    action = guard.get("effective_action")
    bypass = review and "frontier_revision" not in review
    if review and action == EffectiveAction.AUTONOMOUS_REPLAN_REQUIRED.value:
        obligation = _replan_obligation(guard)
        triggers = (guard.get("autonomous_replan_obligation") or {}).get("triggers") or ()
        kind = "held_frontier_bypass" if bypass else "unlinked_incoming_delegation"
        revision = review.get("frontier_revision", review["held_advancement_digest"])
        if obligation and any(t.get("kind") == kind and t.get("frontier_revision") == revision for t in triggers):
            operation = _pending_replan(service, actor, guard, obligation, review=review)
            return _submit_replan(service, actor, operation, observed, review=review) if operation else None
    if bypass and action == AgentScopeFrontierAction.SUCCESSOR_REPLAN_REQUIRED.value:
        return _resume_ready_successor(service, actor, guard, cancelled)
    if bypass or action != EffectiveAction.OPERATOR_INBOX_MATERIAL_REVIEW_DUE.value:
        return None
    from ...control_plane.work_items.interaction_contract import operator_inbox_material_review_lane_fields

    page_ref, drain_limit = operator_inbox_material_review_lane_fields(guard)
    if not page_ref:
        return None
    try:
        operation = _resolve_material_review_operation_id(
            service.store,
            session,
            page_ref,
            zero_inbox_effects_fn=lambda: _material_review_page_has_zero_side_effects(
                service,
                actor,
                page_ref=page_ref,
                drain_limit=drain_limit,
                goal_source_fn=native_goal_source,
            ),
        )
    except MaterialReviewRecoveryExhaustedError as exc:
        notice_id = _record_material_review_recovery_exhausted_notice(
            service,
            actor,
            session=session,
            page_ref=page_ref,
            drain_limit=drain_limit,
            error_code=exc.error_code,
        )
        exc.recovery_message_id = notice_id
        raise
    if operation is None:
        return None
    turn, created = service.submit(
        session, agent_id=agent, operation_id=operation, _automatic=True, _material_review_page_ref=page_ref,
    )
    return turn if created else None


def verify_idle_review(
    controller: Any, actor: Mapping[str, Any], evidence: Mapping[str, str], registry: Path, root: Path,
) -> None:
    """Reobserve the same manager source and full Todo set immediately before dispatch."""
    from ...control_plane.collaboration.turn_context_observation import read_delegation_turn_context
    from ...control_plane.quota.live_decision_turn_reads import unsupplied_delegation_revision

    agent = actor["agent_id"]
    if "frontier_revision" in evidence:
        fresh = read_delegation_turn_context(root, registry, actor["goal_id"], agent)
        if unsupplied_delegation_revision(fresh, agent) != evidence["frontier_revision"]:
            raise ValueError("the incoming delegation or ordinary task set changed before launch")
    if advancement_snapshot_digest(native_agent_todos(controller, actor), agent) != evidence["held_advancement_digest"]:
        raise ValueError("the held frontier changed before bypass replan launch")


def should_wake_managed_continuation(
    turn: Mapping[str, Any], *, store: object = None, recovered: Mapping[str, object] | None = None,
) -> bool:
    """A fresh result can request one earlier admission check, never another budget."""
    request = turn.get("loopx_request")
    if isinstance(request, Mapping):
        kind = request.get("work_kind")
        if kind == "owner_instruction":
            return recovered is None and turn.get("status") == "completed"
        if kind != "native_turn":
            return False
    result = recovered if recovered is not None else _completed_native_execution(turn)
    if (result and recovered is None and turn.get("_automatic_continuation") is True
            and stale_selection(result)):
        return True
    if (not result or result.get("status") != "committed" or result.get("replayed")
            or result.get("result_kind") not in ("validated_progress", "replan_required")):
        return steered_wait(store, turn)
    # Operation names alone cannot establish automatic submission.
    return turn.get("_automatic_continuation") is True or not automatic_advancement(turn)


_BoundDecisionSnapshotCache = dict[tuple[Path, Path, str, str], tuple[dict[str, Any], Mapping[str, Any]]]


_Resolution = TypeVar("_Resolution")


def _read_bound_decisions(
    resolve: Callable[[_BoundDecisionSnapshotCache], _Resolution],
    reload: Callable[[], _BoundDecisionSnapshotCache],
) -> _Resolution:
    """Keep provider provenance alive across all candidates, never across dispatch."""
    from ...control_plane.effect_runtime import effect_runtime_request_scope
    from ...control_plane.quota.live_decision_turn_reads import read_live_quota_snapshot

    with effect_runtime_request_scope():
        return read_live_quota_snapshot({}, resolve, reload)[1]


def _bound_continuation_decision(
    controller: Any,
    *,
    actor: Mapping[str, Any],
    session: Mapping[str, Any],
    todo_id: str,
    turn_instance_id: str,
    allowed_reply_routes: Sequence[str],
    include_goal_ref: bool = False,
    host_override: str | None = None,
    snapshot_cache: _BoundDecisionSnapshotCache | None = None,
) -> Mapping[str, Any] | None:
    """Build a read-only Turn-scoped native admission decision for the candidate next step."""
    if getattr(controller, "registry_path", None) is None:
        return None
    from ...cli_commands.quota_context import live_admission_inputs
    from ...cli_commands.turn_decision import TURN_DECISION_ROUTE_SOURCE
    from ...control_plane.goals.first_party_host_admission import capture_first_party_host_goal_ref
    from ...control_plane.quota.live_decision import build_live_quota_should_run_decision
    from ...control_plane.scheduler.execution_context import scheduler_execution_context_for_turn
    from ...status import AUTONOMOUS_REPLAN_PERIODIC_LOOKBACK, collect_status
    from .steward_managed_mode import managed_session_host_for_session

    goal_id = str(actor.get("goal_id") or "")
    agent_id = str(actor.get("agent_id") or "")
    if not (goal_id and agent_id and todo_id and turn_instance_id):
        return None
    registry_path, runtime_root = native_goal_source(controller, goal_id)
    raw_workspace = actor.get("workspace_path")
    workspace_path = (
        Path(str(raw_workspace)).expanduser().resolve()
        if isinstance(raw_workspace, (str, Path)) and str(raw_workspace).strip()
        else None
    )
    cache_key = (registry_path, runtime_root, goal_id, agent_id)
    cached = snapshot_cache.get(cache_key) if snapshot_cache is not None else None
    if cached is not None:
        status = copy.deepcopy(cached[0])
        admission_inputs = dict(cached[1])
    else:
        status = collect_status(
            registry_path=registry_path,
            runtime_root_override=str(runtime_root),
            limit=AUTONOMOUS_REPLAN_PERIODIC_LOOKBACK,
            goal_id=goal_id,
            agent_lane_id=agent_id,
            available_capabilities=None,
            include_presentation_projections=False,
        )
        admission_inputs = live_admission_inputs(
            registry_path=registry_path, runtime_root=runtime_root, goal_id=goal_id, agent_id=agent_id,
        )
        if snapshot_cache is not None:
            snapshot_cache[cache_key] = (copy.deepcopy(status), dict(admission_inputs))
    return build_live_quota_should_run_decision(
        status,
        inline_goal_source=not include_goal_ref,
        available_capabilities=None,
        include_scheduler_detail=False,
        codex_app_current_rrule=None,
        **({} if include_goal_ref else {
            "route_source": TURN_DECISION_ROUTE_SOURCE,
            "operator_inbox_urgency_projector": _scoped_inbox_projector(
                controller, goal_id, allowed_reply_routes=allowed_reply_routes,
            ),
        }),
        **({"goal_ref": capture_first_party_host_goal_ref(registry_path=registry_path, goal_id=goal_id)}
           if include_goal_ref else {}),
        requested_action_todo_id=todo_id,
        native_validation_scope="selected_todo",
        turn_instance_id=turn_instance_id,
        workspace_path=workspace_path,
        scheduler_execution_context=scheduler_execution_context_for_turn(
            host=host_override or managed_session_host_for_session(session), execution_mode="isolated-headless"
        ),
        **admission_inputs,
        reuse_fresh_canonical_snapshot=True,
    )


def _replan_obligation(guard: Mapping[str, Any]) -> str | None:
    packet = guard.get("replan_action_packet")
    key = packet.get("obligation_id") if isinstance(packet, Mapping) else None
    return key if isinstance(key, str) and key else None


def _known_continuation_action(action: object) -> str | None:
    if isinstance(action, str) and (
        action in EffectiveAction._value2member_map_
        or action in AgentScopeFrontierAction._value2member_map_
    ):
        return action
    return None


def _resume_ready_successor(
    service: ManagedSessionTurn, actor: dict[str, Any], guard: Mapping[str, Any],
    cancelled: Callable[[], bool], *, already_reopened: bool = False,
) -> dict[str, Any] | None:
    if cancelled():
        return None
    candidate = None if already_reopened else ready_deferred_successor_reopen_candidate(guard, agent_id=actor["agent_id"])
    if candidate:
        try:
            reopened = native_command(
                service.controller,
                [
                    "todo", "update",
                    "--goal-id", actor["goal_id"],
                    "--todo-id", candidate["todo_id"],
                    "--agent-id", actor["agent_id"],
                    "--status", "open",
                    "--clear-resume-when",
                    "--reason", candidate["reason"],
                    "--update-expected-provider-revision", candidate["expected_provider_revision"],
                ],
            )
            recheck = isinstance(reopened, Mapping) and reopened.get("ok") is True
        except NativeStewardCommandError as exc:
            payload = exc.payload if isinstance(exc.payload, Mapping) else {}
            code = str(payload.get("code") or payload.get("error_code") or "").strip()
            recheck = code in {"provider_revision_mismatch", "authority_source_changed"}
        except (OSError, ValueError, RuntimeError):
            recheck = False
        # Neither a write nor a conflict grants a Turn. Re-enter normal admission once.
        if recheck:
            return None if cancelled() else advance_idle_session(service, actor, cancelled=cancelled, _after_reopen=True)
    record_check(service.controller, actor["session_id"], "blocked",
                 action=AgentScopeFrontierAction.SUCCESSOR_REPLAN_REQUIRED.value, **_inbox_binding_drift_facts(guard))
    return None


@slow_startup("replan_history")
def _pending_replan(
    service: ManagedSessionTurn, actor: dict[str, Any], guard: Mapping[str, Any], obligation: str,
    *, review: dict[str, str] | None = None,
) -> str | None:
    """A later wake needs a qualified wait or a rejected replan with a changed basis."""
    candidate, due = next_replan_attempt(
        service, actor, guard, obligation, now_ms=time.time_ns() // 1_000_000, review=review,
    )
    if candidate:
        return candidate
    record_check(service.controller, actor["session_id"], "scheduled" if due else "blocked",
                 action=EffectiveAction.AUTONOMOUS_REPLAN_REQUIRED.value, next_eligible_at_ms=due,
                 **_inbox_binding_drift_facts(guard))
    return None


def _next_advancement(
    store: Any, actor: dict[str, Any], *, base: str, todo_ids: set[str],
    on_retained: Callable[[str, Mapping[str, Any], bool, Mapping[str, Any] | None], None] | None = None,
    controller: Any = None, choices: Mapping[str, str] | None = None, index: ManagedHistory | None = None,
    decision_for: Callable[[str, str], Mapping[str, Any] | None],
    on_wait: Callable[[bool, Mapping[str, Any] | None], None] | None = None,
    on_limit: Callable[[int], None] | None = None,
    recover: Recover | None = None,
    quota_recover: QuotaRecover | None = None,
    max_turns: int | None = None, wake_decision: Mapping[str, Any] | None = None,
    drift_facts: Mapping[str, Any] | None = None, owner_wake: bool = False,
) -> str | None:
    """One bounded attempt chain per revision. A suggestion is never an execution receipt."""
    # Keep the first admission and the final attempt paired, even on a retry.
    attempts: list[tuple[Mapping[str, Any], Mapping[str, Any]]] = []
    # Discover only persisted attempts plus one candidate. A malformed
    # suffix never sets the walk length. Explicit limits are used only
    # when checking an existing bounded contract (including old sessions).
    if index is None and max_turns is None:
        from .managed_history import managed_history
        index = managed_history(store, actor["session_id"], dict.fromkeys(todo_ids, base))
    prefix = {}
    if max_turns is None:
        assert index is not None
        steps = index.attempt_count + 1
        prefix = index.prior_progress(actor, base, todo_ids)
    else:
        steps = max_turns
    keys = {key for key, _ in prefix.values()}
    effects = {effect for _, effect in prefix.values()}
    if len(keys) != len(prefix) or len(effects) != len(prefix):
        return None
    session = None
    slots = []
    for step in range(steps):
        if step in prefix:
            continue
        operation = f"{base}{ADVANCEMENT_PROGRESS_STEP_PREFIX}{step}" if step else base
        cache: dict[str, Mapping[str, object] | None] = {}
        past = index is not None and index.has_later_attempt(base, step)
        probe = None if past else recover
        precommit = operation + ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX
        # Read back existing progress before considering a new dispatch. A
        # successful retry does not need permission to retry its parent again.
        recorded, parents = index.retry_progress(operation, precommit) if index is not None else (None, ())
        if recorded:
            for token in parents:
                if confirmed_advancement_attempt(store, actor, token, cache) is None:
                    return None
            candidate_operation = None
        else:
            candidate_operation = resolve_advancement_attempt_id(
                store, actor, operation, cache=cache, controller=controller, recheck=probe if choices else None,
            )
        if candidate_operation is not None:
            if index is not None and index.missing_attempt_is_gap(base, step, candidate_operation):
                return None  # A previously discovered successor disappeared.
            if not attempts:
                return candidate_operation
            break
        # Include the same bounded retries on later steps as on the first.
        primary = cache.get(operation)
        occupied = not recorded and cache.get(precommit) is not None
        if (index is not None and index.unretried_progress(operation)
                and (_completed_native_execution(primary) or {}).get("result_kind") == "validated_progress"):
            latest_op, latest = operation, primary
        else:
            latest_entry = latest_advancement_attempt(store, actor, operation, cache, index=index)
            latest_op, latest = latest_entry if latest_entry is not None else (operation, None)
            if index is not None and index.has_later_quota_retry(operation, latest_op):
                return None  # The contiguous read stopped before a recorded retry.
        if recorded:
            if latest is None or progress_identity(_completed_native_execution(latest) or {}) != recorded:
                return None  # Discovery changed. Recheck on a fresh wake.
            probe = None
        if recorded or (occupied and index is not None):
            # Occupancy avoids reissuing a retry. It never proves ownership.
            bound = None if choices else (recorded[2] if recorded else next(iter(todo_ids)))
            # A failure before dispatch may have no native result of its own.
            if session is None:
                session = store.load_session(actor["session_id"]) or {}
            for token, turn in cache.items():
                if turn is None:  # First unoccupied quota slot.
                    continue
                owner = retained_choice_owner(store, session, actor, turn)
                if not owns_attempt(owner, turn, token, choices, todo_id=bound):
                    return None
        if (latest is not None and primary is not None
                and (latest is primary or (latest_op == precommit and not occupied))):
            # Read persisted retries even when binding a choice. Only the idle
            # pump can offer a missing attempt, never a read-only recheck.
            retry, resolved = retry_candidate(store, actor, operation, primary, probe)
            if retry is not None:
                if index is not None and index.missing_attempt_is_gap(base, step, retry):
                    return None
                candidate_operation = retry
                if not attempts:
                    return retry
                break
            if latest is primary:
                latest = resolved
            client_id = latest.get("client_turn_id")
            if isinstance(client_id, str) and client_id.startswith("managed."):
                latest_op = client_id.removeprefix("managed.")
            if latest_op == operation:
                due_ms = quota_cooldown_due_ms(latest)
                if controller is not None and due_ms is not None and due_ms > time.time_ns() // 1_000_000:
                    record_check(controller, actor["session_id"], "scheduled", next_eligible_at_ms=due_ms, **(drift_facts or {}))
        # Core checks the original attempt, including a choice that failed before selection.
        if latest is not None and quota_recover is not None and not past:
            quota_retry = quota_recover(operation, latest_op, latest)
            if quota_retry is not None:
                if index is not None and index.missing_attempt_is_gap(base, step, quota_retry):
                    return None
                candidate_operation = quota_retry
                if not attempts:
                    return quota_retry
                break
        if latest is None:
            return None
        slots.append(step)
        attempts.append((cache.get(operation) or latest, latest))
    else:
        if max_turns is None:
            return None  # The discovery snapshot changed. Recheck on a fresh wake.
        # No slot is free. Qualify the same histories before reporting a
        # limit, even when the newest receipt alone appears valid.
        candidate_operation = None
    # Keep alternating choices in slot order for one controller validation.
    executions: list[Mapping[str, Any]] = []
    selected: set[str] = set()
    recovered: set[str] = set()
    final_todo = ""
    final_recovery = None
    windows = {}
    proof = None
    for i, (first, turn) in enumerate(attempts):
        following = attempts[i + 1][0] if i + 1 < len(attempts) else (
            cache.get(operation) if candidate_operation is not None else None
        )
        original = result = _completed_native_execution(turn)
        if (result and result.get("ok") is False) or (result is None and turn.get("status") == "failed"):
            from .managed_progress import recovered_progress
            result = recovered_progress(store, turn, controller=controller)
            if i == len(attempts) - 1:
                final_recovery = result
        if result is None and controller is not None and not choices and max_turns is None:
            from .managed_progress import recovered_bound_repair
            result = recovered_bound_repair(controller, turn)
        slot = f"{base}{ADVANCEMENT_PROGRESS_STEP_PREFIX}{slots[i]}" if slots[i] else base
        substituted = reviewed = False
        if choices and controller is not None and (
            result is None or (max_turns is None and result.get("result_kind") == "repair_required")
        ):
            later = progress_after_failed_choice(controller, store, actor, choices, slot, turn, following, index=index)
            if later:
                result, substituted = later, True
        elif result is None and len(todo_ids) == 1:
            tid = next(iter(todo_ids))
            result = progress_after_failed_start(store, actor, tid, slot, first, turn, following)
            substituted = True
            if result is None and original is None and controller is not None and max_turns is None and not choices:
                original = reviewed_worker(store, controller, actor, tid, slot, first, turn, following, index)
                if original:
                    turn, reviewed = first, True
        # Carry an unsettled bound attempt in its own slot. Its journal
        # and a fresh wake must both qualify before we can offer more work.
        unsettled = (result is None and original is not None
                     and (reviewed or "status" not in original or original.get("result_kind") == "validation_failed")
                     and not choices and max_turns is None and controller is not None and len(todo_ids) == 1)
        if unsettled:
            result, substituted = original, False
        if result is None:
            # A missing earlier selection in an already advanced sequence
            # is an admission failure, not the wait of an excluded sibling.
            if choices and controller is not None and following is not None:
                record_check(controller, actor["session_id"], "admission_failed", **(drift_facts or {}))
            return None
        receipt = result.get("receipt")
        lineage = receipt.get("lineage") if isinstance(receipt, Mapping) else {}
        if not isinstance(lineage, Mapping):
            return None
        tid = next(iter(todo_ids)) if unsettled else lineage.get("todo_id")
        if not isinstance(tid, str) or tid not in todo_ids:
            return None
        if substituted:
            recovered.add(tid)
        if (result.get("result_kind") == "wait" and lineage.get("agent_id") == actor.get("agent_id")
                and lineage.get("goal_id") == actor.get("goal_id")):
            newer = _progress_after_wait(store, actor, tid, turn, following, controller=controller, index=index)
            if newer is not None:
                result = newer
                recovered.add(tid)
        if prefix and not unsettled:
            actual = result.get("receipt")
            if (not isinstance(actual, Mapping) or not isinstance(actual.get("turn_key"), str)
                    or not isinstance(actual.get("settlement_effect_id"), (str, type(None)))
                    or actual.get("turn_key") in keys
                    or actual.get("settlement_effect_id") in effects):
                return None
        writeback = not choices and max_turns is None and needs_settlement_journal(result)
        if controller is not None and (result.get("status") == "stopped" or writeback or unsettled) and not substituted:
            if session is None:
                session = store.load_session(actor["session_id"]) or {}
            owner = retained_choice_owner(store, session, actor, turn)
            if _owned_execution(owner, turn, slot, choices, todo_id=None if choices else tid):
                latest = i == len(attempts) - 1
                observation = task_stop_observation(
                    controller, session, owner, turn, result, latest=latest, following=None if latest else following,
                )
                if reviewed and observation:
                    observation["reviewed_todo"] = tid
                if unsettled and observation and (observation["turn_key"] in keys
                        or observation["identity"].get("effect_id") in effects):
                    return None
                if latest:
                    proof = observation
                elif observation:
                    windows[observation["turn_key"]] = observation
        executions.append(result)
        selected.add(tid)
        final_todo = tid

    last_slot = slots[-1]
    previous = f"{base}{ADVANCEMENT_PROGRESS_STEP_PREFIX}{last_slot}" if last_slot else base
    final_turn = attempts[-1][1]
    due = False

    def observe_stop(
        receipt: ValidatedTurnReceipt | None, retry: Mapping[str, Any] | None = None,
    ) -> None:
        # A journal can close an attempt without providing a progress receipt.
        nonlocal due
        if receipt is None or receipt.status == "stopped":
            last = executions[-1]
            if receipt and receipt.status == "stopped" and last is not _completed_native_execution(attempts[-1][1]):
                return
            window = retry
            if wake_decision and not choices and candidate_operation and max_turns is None:
                from .managed_route import reviewed_after_wait

                decision = wake_decision
                reopened = receipt is not None and superseded_stop(
                    last, owner_wake, index, (proof or {}).get("stop") or final_turn.get("completed_at"),
                )
                nominated = (decision.get("selected_todo") or {}).get("todo_id") == final_todo
                if reopened or retry is None or retry.get("recheck"):
                    if not nominated and (reopened or (proof and (
                        receipt is None or retry is not None or (
                            receipt.result_kind == "wait"
                            and reviewed_after_wait(store, controller, actor, index, final_turn, final_todo)
                        )
                    ))):
                        decision = recheck(final_todo)
                        if not decision:
                            return
                    if (reopened and decision.get("should_run") is True
                            and (decision.get("selected_todo") or {}).get("todo_id") == final_todo):
                        due = True
                        return
                    if proof:
                        followup = scheduled_turn_followups(
                            continuation_decision(decision), [ScheduledTurnCheck(last, stop_observation=proof)], actor=actor,
                        )
                        if followup and followup[0].get("resume_todo_id") == final_todo:
                            # A reopened bound task is eligible again. Only an
                            # earlier explicit choice can restore a selection.
                            due = True
                            return
                        if followup:
                            window = followup[0]
            if on_retained:
                on_retained(previous, final_turn, False, proof)
            if on_wait:
                on_wait(last.get("task_read_only") is True, window)
        elif candidate_operation is None and receipt.result_kind == "validated_progress":
            if on_retained:
                on_retained(operation, final_turn, True, final_recovery)
            if on_limit and max_turns is not None:
                on_limit(max_turns)

    fresh: set[str] = set()

    def recheck(tid: str) -> Mapping[str, Any] | None:
        decision = decision_for(tid, f"managed-session.{candidate_operation}")
        if decision:
            fresh.add(tid)
        return decision

    builders = {tid: partial(recheck, tid) for tid in selected}
    next_step = resolve_validated_progress_continuation_step(
        prior_executions=executions,
        lineage={
            "goal_id": str(actor.get("goal_id") or ""),
            "agent_id": str(actor.get("agent_id") or ""),
            "todo_id": final_todo,
        },
        max_turns=max_turns, decision_builder=builders if len(builders) > 1 else builders[final_todo],
        on_stop=observe_stop, stop_observation=proof, closed_windows=windows,
        allow_host_execution_preparation=True,
    )
    # Manual progress must be followed by a fresh decision for that Todo.
    return candidate_operation if (due and not recovered) or (next_step is not None and recovered <= fresh) else None


def current_advancement_choice(
    store: Any, controller: Any, actor: dict[str, Any], revisions: Mapping[str, object],
    todo_id: str, decision: Mapping[str, Any],
) -> bool:
    """A fresh Quota grant cannot revive an attempt retained by this conversation."""
    if todo_id not in revisions:
        return False
    execution_holds: set[str] = set()
    current = _candidates(_inventory(controller, actor, decision, execution_holds))
    row = current.get(todo_id)
    if todo_id in execution_holds or not row or row["task_class"] != "advancement_task":
        return False
    from .managed_history import managed_history
    from .managed_route import persisted_revisions

    session = store.load_session(actor["session_id"]) or {}
    original = {todo_id: advancement_turn_id(row)}
    active = session.get("active_turn_id")
    index = managed_history(store, actor["session_id"], original, active=active)
    revision = persisted_revisions(store, controller, actor, original, index=index).get(todo_id)
    return revision is not None and revision == revisions[todo_id] and _next_advancement(
        store, actor, base=revision, todo_ids={todo_id}, decision_for=lambda *_: decision, wake_decision=decision,
        controller=controller, index=index,
    ) is not None


def _observations(controller: Any) -> dict[str, dict[str, Any]]:
    cache = getattr(controller, "_managed_continuation_checks", None)
    return cache if isinstance(cache, dict) else {}


def record_check(controller: Any, session_id: str, state: str, **facts: Any) -> None:
    # Disposable readback only. Neither quota nor the worker consumes this cache.
    cache = _observations(controller)
    if len(cache) >= 512 and session_id not in cache:
        cache.pop(next(iter(cache)), None)
    cache[session_id] = {"state": state, "checked_at_ms": time.time_ns() // 1_000_000, **facts}


def _inbox_binding_drift_facts(guard: Mapping[str, Any]) -> dict[str, Any]:
    from ...control_plane.quota.cli_projection import extract_inbox_binding_drift_facts

    return extract_inbox_binding_drift_facts(guard)


def record_deferred_check(controller: Any, session_id: str) -> None:
    """A staggered check doesn't supersede a known future schedule."""
    previous = _observations(controller).get(session_id, {})
    due = previous.get("next_eligible_at_ms")
    if previous.get("state") == "scheduled" and isinstance(due, int) and due > time.time_ns() // 1_000_000:
        return
    record_check(controller, session_id, "checking")


def continuation_status(controller: Any, row: Mapping[str, Any]) -> dict[str, Any]:
    result = _observations(controller).get(row["session_id"], {"state": "checking"})
    if row.get("active_turn_id"):
        result = {"state": "running"}
    return {**result, "independent_worktree": bool(row.get("managed_worktree"))}


def _unbound_advancement_choice(guard: Mapping[str, Any]) -> bool:
    portfolio = guard.get("action_portfolio")
    policy = portfolio.get("selection_policy") if isinstance(portfolio, Mapping) else None
    return (
        not guard.get("selected_todo")
        and action_portfolio_requires_explicit_selection(guard)
        and isinstance(policy, Mapping)
        and policy.get("recommendation_role") == "none"
    )


def workspace_repair_decision(
    service: Any, actor: Mapping[str, Any], session: Mapping[str, Any], guard: dict[str, Any],
    routes: Sequence[str], *, first: bool,
) -> Mapping[str, Any] | None:
    """Use the same repair selection before opening a thread and on continuation."""
    eligibility = (guard.get("automation_cadence_readback") or {}).get("eligibility") or {}
    if guard.get("should_run") is not True or eligibility.get("eligible_now") is False:
        return None
    if guard.get("effective_action") == EffectiveAction.AGENT_WORKSPACE_REPAIR.value:
        return guard
    # Only a real selection between peer tasks can replace the recommendation.
    peers = (guard.get("agent_identity") or {}).get("registered_agents")
    selected = guard.get("selected_todo") or {}
    if (not first or session.get("managed_worktree") or not isinstance(peers, list) or len(peers) < 2
            or guard.get("effective_action") != EffectiveAction.NORMAL_RUN.value
            or not action_portfolio_requires_explicit_selection(guard)
            or not (_unbound_advancement_choice(guard) or (
                selected.get("task_class") == "advancement_task" and selected.get("claimed_by") == actor["agent_id"]
            ))):
        return None
    from ...control_plane.agents.workspace_guard import peer_candidate_requires_worktree
    from ...repository_identity import has_git_marker

    if not has_git_marker(Path(actor["workspace_path"])):
        return None

    def resolve(snapshots: _BoundDecisionSnapshotCache) -> Mapping[str, Any] | None:
        for candidate in _candidates(_inventory(service.controller, actor, guard)).values():
            if candidate["todo_id"] == selected.get("todo_id") or not peer_candidate_requires_worktree(candidate):
                continue
            tid = str(candidate["todo_id"])
            preview = _bound_continuation_decision(
                service.controller, actor=actor, session=session, todo_id=tid,
                turn_instance_id="managed-session." + advancement_turn_id(candidate), allowed_reply_routes=routes,
                snapshot_cache=snapshots,
            ) or {}
            eligibility = (preview.get("automation_cadence_readback") or {}).get("eligibility") or {}
            if (preview.get("effective_action") == EffectiveAction.AGENT_WORKSPACE_REPAIR.value
                    and preview.get("should_run") is True and preview.get("workspace_repair_allowed") is True
                    and (preview.get("selected_todo") or {}).get("todo_id") == tid
                    and (preview.get("workspace_guard") or {}).get("current_workspace") == "canonical_checkout"
                    and eligibility.get("eligible_now") is not False):
                return preview
        return None

    return _read_bound_decisions(resolve, dict)


def check_continuation(service: Any, actor: dict[str, Any], routes: Sequence[str], *,
                       session: Mapping[str, Any] | None = None, enrolling: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
    """Use the same admitted directory in the idle preview, binding and execution."""
    from .steward_managed_mode import managed_session_host_for_session

    controller, sid = service.controller, actor["session_id"]
    turn_host = managed_session_host_for_session(session or {})
    for attempt in range(2):
        path = actor.get("workspace_path")
        guard = _should_run_guard(
            controller, goal_id=actor["goal_id"], agent_id=actor["agent_id"], allowed_reply_routes=routes,
            workspace=Path(path) if path else None, turn_host=turn_host,
        )
        action = guard.get("effective_action")
        drift_facts = _inbox_binding_drift_facts(guard)
        eligibility = (guard.get("automation_cadence_readback") or {}).get("eligibility") or {}
        if eligibility.get("eligible_now") is False:
            record_check(
                controller,
                sid,
                "scheduled",
                next_eligible_at_ms=eligibility.get("next_eligible_at_ms"),
                **drift_facts,
            )
            return actor, guard
        repair = workspace_repair_decision(service, actor, session or {}, guard, routes, first=not attempt)
        if repair:
            from .managed_worktree import missing_checkout, prepare_worktree, restore_missing_worktree

            record_check(controller, sid, "workspace_required", **drift_facts)
            if attempt or repair.get("workspace_repair_allowed") is not True:
                raise ValueError("the registered project still requires an independent worktree")
            if missing_checkout(service.store, session or {}):
                restore_missing_worktree(service, session or {})
                actor = service._request(sid, actor["agent_id"], "preview")["actor"]
            else:
                actor = prepare_worktree(service, actor, dict(repair), enrolling=enrolling)
            continue
        known = _known_continuation_action(action)
        if guard.get("should_run") is True and action == EffectiveAction.AUTONOMOUS_REPLAN_REQUIRED.value:
            # Quota requests a replan, but an earlier attempt can still own it.
            # The worker checks after the busy fence. Preview must check too,
            # without submitting the replan or the idle fallback.
            if enrolling:
                obligation = _replan_obligation(guard)
                if not obligation:
                    record_check(controller, sid, "blocked", action=known, **drift_facts)
                elif _pending_replan(service, actor, guard, obligation):
                    record_check(controller, sid, "eligible", action=known, **drift_facts)
            return actor, guard
        supported = (
            action in (EffectiveAction.NORMAL_RUN.value, EffectiveAction.LARK_INBOX_REPLY_DUE.value)
            or ready_deferred_successor_reopen_candidate(guard, agent_id=actor["agent_id"]) is not None
        )
        record_check(controller, sid, "eligible" if guard.get("should_run") is True and supported
                     else "blocked" if guard.get("should_run") is True else "waiting", action=known,
                     **drift_facts)
        return actor, guard
    raise ValueError("workspace admission did not converge")


def advance_idle_session(
    service: ManagedSessionTurn,
    actor: dict[str, Any],
    *,
    cancelled: Callable[[], bool] = lambda: False,
    _after_reopen: bool = False,
) -> dict[str, Any] | None:
    owner_wake = bool(getattr(service, "_wake_id", None))
    agent = actor["agent_id"]
    session = actor["session_id"]
    session_row = service.store.load_session(session) or {}
    if session_row.get("continue_goal") and session_row.get("last_activity_at"):
        from .managed_progress import settle_idle_progress
        if settle_idle_progress(service, actor):
            record_check(service.controller, session, "checking")
            return None

    def material_review(decision: Mapping[str, Any]) -> dict[str, Any] | None:
        # Only a configured inbox can supply a deferred material page.
        # A missing boundary is inconclusive. Never infer eligibility here.
        boundary = decision.get("goal_boundary")
        if isinstance(boundary, dict) and operator_inbox_capability(boundary) is None:
            return None
        return _submit_idle_replan(service, actor)

    enrolled = authorized_continuation_reply_routes(session_row if isinstance(session_row, dict) else None)
    for effective_reply_routes in (enrolled, ()):
        previous_actor = actor
        actor, guard = check_continuation(service, actor, effective_reply_routes, session=session_row)
        if actor != previous_actor:
            session_row = service.store.load_session(session) or {}
        cadence = guard.get("automation_cadence_readback") or {}
        if (cadence.get("eligibility") or {}).get("eligible_now") is False:
            return None
        action = guard.get("effective_action")
        if (guard.get("should_run") is True or action in _IDLE_MATERIAL_REVIEW_ACTIONS) and cold_writer_busy(
            service.controller, session_row,
        ):
            record_check(
                service.controller,
                session,
                "waiting",
                reason="session_busy",
                **_inbox_binding_drift_facts(guard),
            )
            return None
        # Quota may have removed a settled task before ranking the remaining
        # offers. Rebuild the offer once after retirement, never bypass admission.
        execution_holds: set[str] = set()
        inventory = None
        if action in ("normal_run", "monitor_due") or (guard.get("agent_todo_summary") or {}).get("all_advancement_held"):
            from .managed_progress import release_settled_holds

            inventory = _inventory(service.controller, actor, guard, execution_holds)
            if execution_holds and release_settled_holds(service, actor, execution_holds):
                actor, guard = check_continuation(service, actor, effective_reply_routes, session=session_row)
                action = guard.get("effective_action")
                cadence = guard.get("automation_cadence_readback") or {}
                if (cadence.get("eligibility") or {}).get("eligible_now") is False:
                    return None
                inventory = None
        if guard.get("should_run") is not True:
            if action in _IDLE_MATERIAL_REVIEW_ACTIONS:
                return material_review(guard)
            return None
        if action != "lark_inbox_reply_due" or not effective_reply_routes:
            break
        from ...extensions.managed_delivery import managed_inbox_delivery

        for reply_route in effective_reply_routes:
            delivered = managed_inbox_delivery().deliver_idle_mention(service, actor, reply_route)
            if delivered is not None:
                return delivered
        # Already delivered via steering or enqueue. Recheck once with reply
        # preemption cleared, keeping the same execution context for binding.
    if action == AgentScopeFrontierAction.SUCCESSOR_REPLAN_REQUIRED.value:
        return _resume_ready_successor(service, actor, guard, cancelled, already_reopened=_after_reopen)
    drift_facts = _inbox_binding_drift_facts(guard)
    if action == "autonomous_replan_required":
        obligation = _replan_obligation(guard)
        if not obligation:
            record_check(
                service.controller,
                session,
                "blocked",
                action=action,
                **drift_facts,
            )
            return None
        operation = _pending_replan(service, actor, guard, obligation)
        if not operation:
            from .managed_progress import settle_interrupted_review

            packet = guard.get("replan_action_packet")
            if (isinstance(packet, dict) and not cancelled() and settle_interrupted_review(
                    service, actor, packet, restarted=session_row.get("last_error_code") == "server_restarted")):
                record_check(service.controller, session, "checking")
                return None
            return material_review(guard)
        return _submit_replan(service, actor, operation, session_row.get("last_activity_at"))
    if action not in ("normal_run", "monitor_due"):
        return None
    selected = guard.get("selected_todo") or {}
    selected_todo_id = selected.get("todo_id")
    unbound_choice = action == "normal_run" and _unbound_advancement_choice(guard)
    if not unbound_choice and (
        not isinstance(selected_todo_id, str)
        or not selected_todo_id
        or selected.get("task_class") not in ("advancement_task", "continuous_monitor")
        or selected.get("claimed_by") != agent
        or (action == "monitor_due" and selected.get("task_class") != "continuous_monitor")
    ):
        return None
    # Try the quota-selected task first. A retained attempt on an unchanged
    # revision must not pin the employee or block independent runnable Todos.
    # Filter out non-executable/blocked rows surfaced by quota's summary or
    # unsatisfied dependencies; explicit submission then verifies full quota
    # admission with turn identity before any model runs.
    if inventory is None:
        execution_holds.clear()
        inventory = _inventory(service.controller, actor, guard, execution_holds)
    candidates = _candidates(inventory)
    if selected.get("task_class") == "continuous_monitor":
        from .managed_watch import observation_window, watch_source

        # Only the ordinary, bound watch may enter the read-only model lane.
        # Dedicated session observations and calendar tasks have separate owners.
        eligibility = cadence.get("eligibility") or {}
        if (eligibility.get("state") not in ("eligible", "unconfigured")
                or action_portfolio_requires_explicit_selection(guard)
                or selected.get("status") != "open" or selected_todo_id not in candidates):
            return None
        source = watch_source(candidates[selected_todo_id], agent)
        if source is None or any(source[k] != selected.get(k) for k in ("target_key", "next_due_at")):
            return None
        operation, due = observation_window(service, actor, source, guard)
        if not operation:
            if due:
                record_check(
                    service.controller,
                    session,
                    "scheduled",
                    next_eligible_at_ms=int(due.timestamp() * 1000),
                    **drift_facts,
                )
            else:
                record_check(
                    service.controller,
                    session,
                    "admission_failed",
                    **drift_facts,
                )
            return None
        accepted, created = service.submit(
            session, agent_id=agent, operation_id=operation, todo_id=selected_todo_id,
            _automatic=True, _registered_watch=source,
        )
        return accepted if created else None
    rows = [row for row in candidates.values() if row["task_class"] == "advancement_task"]
    displaced = session_row.get("managed_worktree") and actor.get("workspace_path") == session_row.get("managed_workspace_path")
    if displaced:
        from ...control_plane.quota.settlement_workspace_causality import build_delivery_workspace_causality

        # No selector can accidentally pick a displaced edit in the project directory.
        rows = [row for row in rows if (build_delivery_workspace_causality(row) or {}).get("requirement") == "not_required"]

    # Only observed stops permit an idle intake check. An empty snapshot,
    # failed admission or unavailable lease alone is insufficient.
    has_wait = False
    has_frontier_hold = False

    def retained_wait(read_only: bool, window: Mapping[str, Any] | None = None) -> None:
        nonlocal has_wait, has_frontier_hold
        has_wait = True
        has_frontier_hold |= (window or {}).get("review_if_idle") is True
        deadline = (window or {}).get("next_eligible_at_ms")
        record_check(
            service.controller,
            session,
            "scheduled" if deadline is not None else "retained_wait",
            **({"next_eligible_at_ms": deadline} if deadline is not None else {}),
            **({"task_read_only": True} if read_only else {}),
            **drift_facts,
        )

    activity = session_row.get("last_activity_at")
    observed = activity if isinstance(activity, str) else None
    from .managed_history import latest_intake, managed_history
    from .managed_progress import settle_displaced_progress
    from .managed_route import persisted_revisions
    revisions = {str(row["todo_id"]): advancement_turn_id(row) for row in rows}
    history = recent_automatic_turns(service.store, session_row, actor, revisions)
    index = managed_history(service.store, session, revisions)
    revisions = persisted_revisions(service.store, service.controller, actor, revisions, index=index)
    if len(rows) != len(revisions):
        record_check(service.controller, session, "admission_failed", **drift_facts)
        rows = [row for row in rows if row["todo_id"] in revisions]
    if settle_displaced_progress(service, actor, revisions, history):
        record_check(service.controller, session, "checking", **drift_facts)
        return None
    # Respect active subscription quota cooldowns for the current executor host
    # unconditionally (not only when held_choice_ids is non-empty), while allowing
    # immediate recovery after a recorded executor handoff to a different host.
    if history:
        latest_turn = history[0]
        latest_req = latest_turn.get("loopx_request")
        same_host_quota = not (
            isinstance(latest_req, Mapping)
            and _retry_across_executors(service.store, actor, latest_req, None)
        )
        latest_due = quota_cooldown_due_ms(latest_turn) if same_host_quota else None
        if latest_due is not None and latest_due > time.time_ns() // 1_000_000:
            record_check(
                service.controller, session, "scheduled",
                next_eligible_at_ms=latest_due, reason="quota_exhausted", **drift_facts,
            )
            return None
    # A previous choice stays stopped even when the remaining portfolio
    # no longer requires an explicit selection, unless superseded by an
    # explicit owner wake or newer owner input.
    had_open_rows = bool(rows)
    resumed_choices: set[str] = set()
    user_action_held: set[str] = set()
    held = held_choice_ids(
        service.store, session_row, actor, guard, revisions, controller=service.controller, index=index,
        renewed=resumed_choices, owner_wake=owner_wake, user_action_held=user_action_held,
    )
    if user_action_held:
        has_frontier_hold = True
    if held:
        retained_wait(False)
        rows = [row for row in rows if row["todo_id"] not in held]
    # Recover original settlements first. A lease on any remaining task
    # must not consume a fresh choice, advancement slot or retry.
    if execution_holds:
        rows = [row for row in rows if row["todo_id"] not in execution_holds]
        if not rows:
            record_check(service.controller, session, "waiting", **drift_facts)
            return None
    def idle_delegation_replan(*, require_pending: bool = False) -> dict[str, Any] | None:
        from ...control_plane.goals.goal_frontier.projection import held_review_alternative
        from ...control_plane.quota.live_decision_turn_reads import pending_delegation_revision

        revision = pending_delegation_revision(guard, agent) if has_wait else None
        held = (not _after_reopen and has_frontier_hold and had_open_rows
                and getattr(service.controller, "registry_path", None) is not None
                and guard.get("should_run") is True
                and guard.get("effective_action") == EffectiveAction.NORMAL_RUN.value)
        if not revision:
            if require_pending:
                return None
            review = material_review(guard)
            if review is not None or not held:
                return review
            if held_review_alternative(
                guard.get("user_todo_summary"), guard.get("agent_todo_summary"), agent_id=agent,
            ) is False:
                return None
        digest = advancement_snapshot_digest(inventory["todos"], agent)
        if not digest:
            return None
        intake = latest_intake(history, digest, revision) if held else None
        proof = {"held_advancement_digest": digest}
        if revision and not intake:
            proof["frontier_revision"] = revision
        return _submit_idle_replan(service, actor, review=proof, intake=intake, observed=observed, cancelled=cancelled)

    select = not displaced and len(rows) > 1 and action_portfolio_requires_explicit_selection(guard)

    def submit(operation: str, **binding: Any) -> dict[str, Any] | None:
        accepted, created = service.submit(
            session, agent_id=agent, operation_id=operation, _automatic=True,
            _observed_activity_at=observed, **binding,
        )
        return accepted if created else None

    def reload() -> _BoundDecisionSnapshotCache:
        # Don't mix newly assigned work or leases with this wake's history.
        nonlocal has_wait, has_frontier_hold
        holds: set[str] = set()
        if cancelled() or _inventory(service.controller, actor, guard, holds) != inventory or holds != execution_holds:
            raise StaleCanonicalQuotaSourceError("managed candidate set changed")
        has_wait, has_frontier_hold = bool(held), bool(user_action_held)
        return {}

    def resolve(decision_snapshots: _BoundDecisionSnapshotCache) -> Callable[[], dict[str, Any] | None] | None:
        def decision_for(todo_id: str, turn_id: str) -> Mapping[str, Any] | None:
            return _bound_continuation_decision(
                service.controller, actor=actor, session=session_row,
                todo_id=todo_id, turn_instance_id=turn_id, allowed_reply_routes=effective_reply_routes,
                snapshot_cache=decision_snapshots,
            )

        # Admission probes only. Settlement, inbox delivery and dispatch stay outside the replay.
        advance = partial(
            _next_advancement, service.store, actor, decision_for=decision_for, on_wait=retained_wait,
            controller=service.controller, index=index, owner_wake=owner_wake,
        )
        offers: dict[str, str] = {}
        for row in rows:
            if cancelled():
                return None
            tid = str(row["todo_id"])
            try:
                candidate = advance(
                    base=revisions[tid], todo_ids={tid}, wake_decision=guard,
                    recover=recovery_probe(service, actor, todo_id=tid),
                    quota_recover=quota_recovery_probe(service, actor, todo_id=tid),
                )
            except StaleCanonicalQuotaSourceError:
                raise
            except ValueError:
                record_check(service.controller, session, "admission_failed", **drift_facts)
                continue
            if not candidate:
                continue
            if (not select or tid in resumed_choices
                    or ADVANCEMENT_QUOTA_RETRY_PREFIX in candidate
                    or ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX in candidate):
                return partial(submit, candidate, todo_id=tid)
            offers[tid] = candidate

        while len(offers) > 1:
            if cancelled():
                return None
            choices = {tid: revisions[tid] for tid in offers}
            followup: dict[str, Any] = {}

            def retain(operation_id: str, turn: Mapping[str, Any], exhausted: bool,
                       proof: Mapping[str, Any] | None) -> None:
                owner = retained_choice_owner(service.store, session_row, actor, turn)
                followup.update(scheduled_followup(
                    owner, guard, turn, operation=operation_id, choices=choices, exhausted=exhausted,
                    stop_observation=None if exhausted else proof, recovery=proof if exhausted else None,
                ))

            operation = advance(
                base=choice_operation(choices), todo_ids=set(choices), choices=choices, on_retained=retain,
                recover=recovery_probe(service, actor, choices=choices),
                quota_recover=quota_recovery_probe(service, actor, choices=choices), drift_facts=drift_facts,
            )
            if operation:
                return partial(submit, operation, _advancement_choices=choices)
            retained = followup.get("exclude_todo_id")
            if retained not in offers:
                return partial(idle_delegation_replan, require_pending=True)
            del offers[retained]
        if not offers:
            return idle_delegation_replan
        tid, operation = next(iter(offers.items()))
        return partial(submit, operation, todo_id=tid)

    try:
        dispatch = _read_bound_decisions(resolve, reload)
    except StaleCanonicalQuotaSourceError:
        record_check(service.controller, session, "checking", **drift_facts)
        return None
    return dispatch() if dispatch and not cancelled() else None
