"""Wake original opted-in conversations using the existing Core admission and worker."""
from __future__ import annotations

import copy
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ...extensions.managed_delivery import authorized_continuation_reply_routes
from ...cli_commands.lark_inbox import build_lark_operator_inbox_urgency_projector
from ...control_plane.agents.agent_scope_frontier import (
    AgentScopeFrontierAction,
    ready_deferred_successor_reopen_candidate,
)
from ...control_plane.quota.effective_action import EffectiveAction
from ...control_plane.todos.todo_semantics import advancement_snapshot_digest
from ...control_plane.turn_driver.loop_controller import (
    ScheduledTurnCheck, ValidatedTurnReceipt, continuation_candidates, continuation_decision, scheduled_turn_followups,
    resolve_validated_progress_continuation_step,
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
    completed_native_execution as _completed_native_execution,
    _is_quota_exhausted_native, _progress_after_wait, _retry_across_executors, held_choice_ids,
    next_replan_attempt, progress_after_failed_start,
    progress_after_failed_choice, quota_cooldown_due_ms, quota_recovery_probe,
    recent_automatic_turns, recovery_probe, retained_choice_owner, retry_candidate, scheduled_followup,
    needs_settlement_journal, steered_wait, task_stop_observation, _owned_execution,
)
from .startup_timing import slow_startup
from .steward_commands import (
    NativeStewardCommandError,
    native_agent_todos,
    native_command,
    native_goal_source,
)
from .steward_monitor_turns import (
    ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX,
    ADVANCEMENT_QUOTA_RETRY_PREFIX,
    FOLLOWUP_TARGET_PREFIX,
    advancement_turn_id,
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


_candidates = partial(continuation_candidates, reserved_prefixes=("cadence_", FOLLOWUP_TARGET_PREFIX))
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
    *, evidence: dict[str, str] | None = None, bypass: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    turn, created = service.submit(
        actor["session_id"], agent_id=actor["agent_id"], operation_id=operation, _automatic=True,
        _observed_activity_at=observed if isinstance(observed, str) else None,
        **({"_idle_delegation": evidence} if evidence else {}),
        **({"_held_frontier_bypass": bypass} if bypass else {}),
    )
    return turn if created else None


def _submit_idle_replan(
    service: ManagedSessionTurn, actor: dict[str, Any], *, evidence: dict[str, str] | None = None,
    bypass_digest: str | None = None, observed: str | None = None,
) -> dict[str, Any] | None:
    from ...control_plane.quota.live_decision_turn_reads import (
        held_frontier_bypass_review,
        idle_delegation_review,
    )
    from .steward_managed_mode import managed_session_host_for_session

    path = actor.get("workspace_path")
    goal, agent, session = actor["goal_id"], actor["agent_id"], actor["session_id"]
    if evidence or bypass_digest:
        root = native_goal_source(service.controller, goal)[1]
        review_scope = (
            idle_delegation_review(root, goal, agent, evidence) if evidence
            else held_frontier_bypass_review(root, goal, agent, bypass_digest or "")
        )
    else:
        review_scope = nullcontext()
    with review_scope:
        guard = _should_run_guard(
            service.controller, goal_id=goal, agent_id=agent, allowed_reply_routes=(),
            defer_material_review_preemption=False, workspace=Path(path) if path else None,
            turn_host=managed_session_host_for_session(service.store.load_session(session) or {}),
        )
    cadence = guard.get("automation_cadence_readback") or {}
    if (cadence.get("eligibility") or {}).get("eligible_now") is False or guard.get("should_run") is not True:
        return None
    action = guard.get("effective_action")
    if (evidence or bypass_digest) and action == "autonomous_replan_required":
        obligation = _replan_obligation(guard)
        triggers = (guard.get("autonomous_replan_obligation") or {}).get("triggers") or ()
        expected_kind = "unlinked_incoming_delegation" if evidence else "held_frontier_bypass"
        expected_rev = evidence["frontier_revision"] if evidence else bypass_digest
        if obligation and any(t.get("kind") == expected_kind and t.get("frontier_revision") == expected_rev for t in triggers):
            bypass = {"held_advancement_digest": bypass_digest} if bypass_digest else None
            operation = _pending_replan(service, actor, guard, obligation, evidence=evidence, bypass=bypass)
            return _submit_replan(service, actor, operation, observed, evidence=evidence, bypass=bypass) if operation else None
    if bypass_digest or action != EffectiveAction.OPERATOR_INBOX_MATERIAL_REVIEW_DUE.value:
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
    fresh = read_delegation_turn_context(root, registry, actor["goal_id"], agent)
    if (unsupplied_delegation_revision(fresh, agent) != evidence["frontier_revision"]
            or advancement_snapshot_digest(native_agent_todos(controller, actor), agent)
            != evidence["held_advancement_digest"]):
        raise ValueError("the incoming delegation or ordinary task set changed before launch")


def verify_held_frontier_bypass(
    controller: Any, actor: Mapping[str, Any], bypass: Mapping[str, str],
) -> None:
    """Reobserve the held Todo frontier immediately before dispatching a Bypass Replan."""
    if advancement_snapshot_digest(native_agent_todos(controller, actor), actor["agent_id"]) != bypass["held_advancement_digest"]:
        raise ValueError("the held frontier changed before bypass replan launch")


def should_wake_managed_continuation(
    turn: Mapping[str, Any], *, store: object = None, recovered: Mapping[str, object] | None = None,
) -> bool:
    """A fresh settlement can request one earlier admission check, never another budget."""
    result = recovered if recovered is not None else _completed_native_execution(turn)
    if (not result or result.get("status") != "committed" or result.get("replayed")
            or result.get("result_kind") not in ("validated_progress", "replan_required")):
        return steered_wait(store, turn)
    # Operation names alone cannot establish automatic submission.
    return turn.get("_automatic_continuation") is True or not automatic_advancement(turn)


_BoundDecisionSnapshotCache = dict[tuple[Path, Path, str, str], tuple[dict[str, Any], Mapping[str, Any]]]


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
        turn_instance_id=turn_instance_id,
        workspace_path=workspace_path,
        scheduler_execution_context=scheduler_execution_context_for_turn(
            host=host_override or managed_session_host_for_session(session), execution_mode="isolated-headless"
        ),
        **admission_inputs,
    )


def _resolve_managed_advancement_operation_id(
    store: Any,
    actor: dict[str, Any],
    todo: dict[str, Any],
    *,
    revision: str | None = None,
    quota_decision: Mapping[str, Any] | None = None,
    decision_builder: Callable[[str], Mapping[str, Any] | None] | None = None,
    on_wait: Callable[[bool, int | None], None] | None = None,
    on_user_action_stop: Callable[[], None] | None = None,
    on_limit: Callable[[int], None] | None = None,
    recover: Recover | None = None,
    quota_recover: QuotaRecover | None = None,
    max_turns: int | None = None, wake_decision: Mapping[str, Any] | None = None,
    controller: Any = None, index: ManagedHistory | None = None,
    owner_wake: bool = False,
) -> str | None:
    """Delegate bounded validated_progress continuation to control_plane.turn_driver.loop_controller."""
    return _next_advancement(
        store, actor, base=revision or advancement_turn_id(todo), todo_ids={str(todo.get("todo_id") or "")},
        decision_for=lambda _, turn: quota_decision if quota_decision is not None else (
            decision_builder(turn) if decision_builder is not None else None
        ), max_turns=max_turns, on_wait=on_wait, on_user_action_stop=on_user_action_stop, on_limit=on_limit,
        recover=recover, quota_recover=quota_recover, controller=controller, index=index,
        wake_decision=wake_decision, owner_wake=owner_wake,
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


def _reopen_ready_deferred_successor(
    service: ManagedSessionTurn,
    actor: dict[str, Any],
    guard: Mapping[str, Any],
    drift_facts: Mapping[str, Any],
) -> str:
    candidate = ready_deferred_successor_reopen_candidate(guard, agent_id=actor["agent_id"])
    if candidate is None:
        record_check(
            service.controller,
            actor["session_id"],
            "blocked",
            action=AgentScopeFrontierAction.SUCCESSOR_REPLAN_REQUIRED.value,
            **drift_facts,
        )
        return "blocked"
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
    except NativeStewardCommandError as exc:
        payload = exc.payload if isinstance(exc.payload, Mapping) else {}
        code = str(payload.get("code") or payload.get("error_code") or "").strip()
        if code in {"provider_revision_mismatch", "authority_source_changed"}:
            return "stale"
        reopened = None
    except (OSError, ValueError, RuntimeError):
        reopened = None
    if not isinstance(reopened, Mapping) or reopened.get("ok") is not True:
        record_check(
            service.controller,
            actor["session_id"],
            "blocked",
            action=AgentScopeFrontierAction.SUCCESSOR_REPLAN_REQUIRED.value,
            **drift_facts,
        )
        return "blocked"
    return "reopened"


@slow_startup("replan_history")
def _pending_replan(
    service: ManagedSessionTurn, actor: dict[str, Any], guard: Mapping[str, Any], obligation: str,
    *, evidence: dict[str, str] | None = None, bypass: dict[str, str] | None = None,
) -> str | None:
    """A later wake needs a qualified wait or a rejected replan with a changed basis."""
    candidate, due = next_replan_attempt(
        service, actor, guard, obligation, now_ms=time.time_ns() // 1_000_000, evidence=evidence, bypass=bypass,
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
    on_wait: Callable[[bool, int | None], None] | None = None,
    on_user_action_stop: Callable[[], None] | None = None,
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
    slots = []
    for step in range(steps):
        if step in prefix:
            continue
        operation = f"{base}{ADVANCEMENT_PROGRESS_STEP_PREFIX}{step}" if step else base
        cache: dict[str, Mapping[str, object] | None] = {}
        past = index is not None and index.has_later_attempt(base, step)
        probe = None if past else recover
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
        if (index is not None and index.unretried_progress(operation)
                and (_completed_native_execution(primary) or {}).get("result_kind") == "validated_progress"):
            # The primary was just re-read. A speculative retry miss scans the entire session.
            latest_op, latest = operation, primary
        else:
            latest_entry = latest_advancement_attempt(store, actor, operation, cache, index=index)
            latest_op, latest = latest_entry if latest_entry is not None else (operation, None)
            if index is not None and index.has_later_quota_retry(operation, latest_op):
                return None  # The contiguous read stopped before a recorded retry.
        if (latest is not None and primary is not None
                and (latest is primary or latest_op == operation + ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX)):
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
        if (latest is not None and quota_recover is not None
                and (latest_op != operation or not choices
                     or latest.get("error_code") == "server_restarted"
                     or latest.get("status") == "interrupted"
                     or (_completed_native_execution(latest) or {}).get("error_code") == "lock_acquire_timeout")):
            quota_retry = None if past else quota_recover(operation, latest_op, latest)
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
    session = None
    for i, (first, turn) in enumerate(attempts):
        following = attempts[i + 1][0] if i + 1 < len(attempts) else (
            cache.get(operation) if candidate_operation is not None else None
        )
        original = result = _completed_native_execution(turn)
        if result and result.get("ok") is False:
            from .managed_progress import recovered_progress
            result = recovered_progress(store, turn, controller=controller)
            if i == len(attempts) - 1:
                final_recovery = result
        if result is None and controller is not None and not choices and max_turns is None:
            from .managed_progress import recovered_bound_repair
            result = recovered_bound_repair(controller, turn)
        slot = f"{base}{ADVANCEMENT_PROGRESS_STEP_PREFIX}{slots[i]}" if slots[i] else base
        substituted = False
        if choices and controller is not None and (
            result is None or (max_turns is None and result.get("result_kind") == "repair_required")
        ):
            later = progress_after_failed_choice(controller, store, actor, choices, slot, turn, following, index=index)
            if later:
                result, substituted = later, True
        elif result is None and len(todo_ids) == 1:
            result = progress_after_failed_start(store, actor, next(iter(todo_ids)), slot, first, turn, following)
            substituted = True
        # Carry an interrupted bound attempt in its own slot. Its journal
        # and a fresh wake must both qualify before we can offer more work.
        interrupted = (result is None and original is not None and "status" not in original
                       and not choices and max_turns is None and controller is not None and len(todo_ids) == 1)
        if interrupted:
            result, substituted = original, False
        if result is None:
            # A missing earlier selection in an already advanced sequence
            # is an admission failure, not the wait of an excluded sibling.
            if choices and controller is not None and following is not None:
                record_check(controller, actor["session_id"], "admission_failed", **(drift_facts or {}))
            elif (
                not choices
                and isinstance(original, Mapping)
                and original.get("ok") is False
                and original.get("status") == "failed"
                and original.get("result_kind") == "host_failure"
                and not _is_quota_exhausted_native(original)
            ):
                orig_receipt = original.get("receipt")
                orig_lineage = orig_receipt.get("lineage") if isinstance(orig_receipt, Mapping) else None
                orig_tid = orig_lineage.get("todo_id") if isinstance(orig_lineage, Mapping) else None
                if (
                    isinstance(orig_lineage, Mapping)
                    and orig_lineage.get("goal_id") == actor.get("goal_id")
                    and orig_lineage.get("agent_id") == actor.get("agent_id")
                    and isinstance(orig_tid, str)
                    and orig_tid in todo_ids
                ):
                    if i < len(attempts) - 1 and following is not None and max_turns is None and controller is not None:
                        from .managed_route import reviewed_after_wait
                        if reviewed_after_wait(store, controller, actor, index, turn, orig_tid, before_turn=following):
                            continue
                    if i == len(attempts) - 1 and following is None:
                        if (
                            max_turns is None
                            and candidate_operation is not None
                            and wake_decision is not None
                            and controller is not None
                        ):
                            from .managed_route import reviewed_after_wait
                            if reviewed_after_wait(store, controller, actor, index, turn, orig_tid):
                                decision = wake_decision
                                if (decision.get("selected_todo") or {}).get("todo_id") != orig_tid:
                                    decision = decision_for(orig_tid, f"managed-session.{candidate_operation}")
                                if (
                                    decision
                                    and decision.get("should_run") is True
                                    and (decision.get("selected_todo") or {}).get("todo_id") == orig_tid
                                ):
                                    return candidate_operation
                        if on_wait is not None:
                            on_wait(original.get("task_read_only") is True, None)
            return None
        receipt = result.get("receipt")
        lineage = receipt.get("lineage") if isinstance(receipt, Mapping) else {}
        if not isinstance(lineage, Mapping):
            return None
        tid = next(iter(todo_ids)) if interrupted else lineage.get("todo_id")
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
        if prefix and not interrupted:
            actual = result.get("receipt")
            if (not isinstance(actual, Mapping) or not isinstance(actual.get("turn_key"), str)
                    or not isinstance(actual.get("settlement_effect_id"), (str, type(None)))
                    or actual.get("turn_key") in keys
                    or actual.get("settlement_effect_id") in effects):
                return None
        writeback = not choices and max_turns is None and needs_settlement_journal(result)
        if controller is not None and (result.get("status") == "stopped" or writeback or interrupted) and not substituted:
            if session is None:
                session = store.load_session(actor["session_id"]) or {}
            owner = retained_choice_owner(store, session, actor, turn)
            if _owned_execution(owner, turn, slot, choices, todo_id=None if choices else tid):
                latest = i == len(attempts) - 1
                observation = task_stop_observation(controller, session, owner, turn, result, latest=latest)
                if interrupted and observation and (observation["turn_key"] in keys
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

    def observe_stop(receipt: ValidatedTurnReceipt | None) -> None:
        # A journal can close an attempt without providing a progress receipt.
        nonlocal due
        if receipt is None or receipt.status == "stopped":
            last = executions[-1]
            if receipt and receipt.status == "stopped" and last is not _completed_native_execution(attempts[-1][1]):
                return
            deadline = None
            if wake_decision and not choices and candidate_operation and max_turns is None:
                from ...control_plane.runtime.time import parse_timestamp
                from .managed_route import reviewed_after_wait

                decision = wake_decision
                stop_dt = parse_timestamp((proof or {}).get("stop")) or parse_timestamp(final_turn.get("completed_at"))
                superseded_stop = (
                    receipt is not None
                    and receipt.result_kind in ("wait", "user_action_required")
                    and (
                        owner_wake
                        or (
                            getattr(index, "latest_stop_superseder", None) is not None
                            and stop_dt is not None
                            and index.latest_stop_superseder > stop_dt
                        )
                    )
                )
                if (decision.get("selected_todo") or {}).get("todo_id") != final_todo:
                    # A malformed host reply is not an external dependency. Allow bounded
                    # rechecks with exponential cooldown on consecutive empty replies so
                    # transient CLI glitches recover without tight spin loops.
                    consecutive_waits = 0
                    for prior_exec in reversed(executions):
                        if prior_exec.get("result_kind") == "wait":
                            consecutive_waits += 1
                        else:
                            break
                    incomplete = False
                    if proof and proof.get("incomplete_result") is True and not proof.get("delivered_live_steer"):
                        if consecutive_waits <= 1:
                            incomplete = True
                        elif consecutive_waits <= 4:
                            if stop_dt is not None:
                                cooldown_s = min(1800, 300 * (2 ** (consecutive_waits - 2)))
                                retry_due_ms = int((stop_dt.timestamp() + cooldown_s) * 1000)
                                if time.time_ns() // 1_000_000 >= retry_due_ms:
                                    incomplete = True
                                else:
                                    deadline = retry_due_ms
                    if (proof and receipt is None) or (receipt is not None and receipt.result_kind in ("wait", "user_action_required") and (
                        (proof and incomplete) or superseded_stop or (
                            proof and receipt.result_kind == "wait"
                            and reviewed_after_wait(store, controller, actor, index, final_turn, final_todo)
                        )
                    )):
                        candidate = recheck(final_todo)
                        if not candidate:
                            return
                        decision = candidate
                if (superseded_stop and decision.get("should_run") is True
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
                        deadline = followup[0].get("next_eligible_at_ms")
            if on_retained:
                on_retained(previous, final_turn, False, proof)
            if on_user_action_stop and receipt is not None and receipt.result_kind == "user_action_required":
                on_user_action_stop()
            if on_wait:
                on_wait(last.get("task_read_only") is True, deadline)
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
    current = _candidates(native_agent_todos(controller, actor, execution_holds), actor["agent_id"], decision)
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
    return revision is not None and revision == revisions[todo_id] and _resolve_managed_advancement_operation_id(
        store, actor, row, revision=revision, quota_decision=decision, wake_decision=decision,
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


def _alternative_workspace_repair(
    service: Any, actor: Mapping[str, Any], session: Mapping[str, Any], guard: dict[str, Any],
    routes: Sequence[str],
) -> Mapping[str, Any] | None:
    """The recommended read and an eligible repository edit can need different checkouts."""
    from ...control_plane.agents.workspace_guard import peer_candidate_requires_worktree

    peers = (guard.get("agent_identity") or {}).get("registered_agents")
    selected = guard.get("selected_todo") or {}
    unbound_choice = _unbound_advancement_choice(guard)
    if (session.get("managed_worktree") or not isinstance(peers, list) or len(peers) < 2
            or (not unbound_choice and (
                selected.get("task_class") != "advancement_task"
                or selected.get("claimed_by") != actor["agent_id"]
            ))):
        return None
    rows = native_agent_todos(service.controller, actor)
    snapshots: _BoundDecisionSnapshotCache = {}
    for candidate in _candidates(rows, actor["agent_id"], guard).values():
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
    if first and guard.get("effective_action") == EffectiveAction.NORMAL_RUN.value:
        return _alternative_workspace_repair(service, actor, session, guard, routes)
    return None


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
    owner_wake: bool = False,
) -> dict[str, Any] | None:
    owner_wake = owner_wake or bool(getattr(service, "_wake_id", None))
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
    drift_facts = _inbox_binding_drift_facts(guard)
    operation: str | None = None
    if action == AgentScopeFrontierAction.SUCCESSOR_REPLAN_REQUIRED.value:
        if _reopen_ready_deferred_successor(service, actor, guard, drift_facts) == "blocked":
            return None
        previous_actor = actor
        actor, guard = check_continuation(service, actor, effective_reply_routes, session=session_row)
        if actor != previous_actor:
            session_row = service.store.load_session(session) or {}
        cadence = guard.get("automation_cadence_readback") or {}
        if (cadence.get("eligibility") or {}).get("eligible_now") is False or guard.get("should_run") is not True:
            return None
        action = guard.get("effective_action")
        drift_facts = _inbox_binding_drift_facts(guard)
        if action == AgentScopeFrontierAction.SUCCESSOR_REPLAN_REQUIRED.value:
            record_check(service.controller, session, "blocked", action=action, **drift_facts)
            return None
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
    execution_holds: set[str] = set()
    all_todos = native_agent_todos(service.controller, actor, execution_holds)
    candidates = _candidates(all_todos, agent, guard)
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
    has_user_action_stop = False

    def mark_user_action_stop() -> None:
        nonlocal has_user_action_stop
        has_user_action_stop = True

    def retained_wait(read_only: bool, deadline: int | None = None) -> None:
        nonlocal has_wait
        # A deadline defers this task, not intake for a new delegation.
        has_wait = True
        record_check(
            service.controller,
            session,
            "scheduled" if deadline is not None else "retained_wait",
            **({"next_eligible_at_ms": deadline} if deadline is not None else {}),
            **({"task_read_only": True} if read_only else {}),
            **drift_facts,
        )

    decision_snapshots: _BoundDecisionSnapshotCache = {}

    def decision_for(todo_id: str, turn_id: str) -> Mapping[str, Any] | None:
        return _bound_continuation_decision(
            service.controller, actor=actor, session=session_row,
            todo_id=todo_id, turn_instance_id=turn_id, allowed_reply_routes=effective_reply_routes,
            snapshot_cache=decision_snapshots,
        )

    activity = session_row.get("last_activity_at")
    observed = activity if isinstance(activity, str) else None
    choices: dict[str, str] | None = None
    bound: str | None = None
    from .managed_history import managed_history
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
    # explicit owner wake or newer owner/replan turn.
    had_open_rows = bool(rows)
    resumed_choices: set[str] = set()
    user_action_held: set[str] = set()
    held = held_choice_ids(
        service.store, session_row, actor, guard, revisions, controller=service.controller, index=index,
        renewed=resumed_choices, owner_wake=owner_wake, user_action_held=user_action_held,
    )
    if user_action_held:
        has_user_action_stop = True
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
        from ...control_plane.quota.live_decision_turn_reads import pending_delegation_revision

        revision = pending_delegation_revision(guard, agent) if has_wait else None
        if require_pending and not revision:
            return None
        digest = advancement_snapshot_digest(all_todos, agent) if revision else None
        evidence = {"frontier_revision": revision, "held_advancement_digest": digest} if revision and digest else None
        if not evidence:
            review = material_review(guard)
            if review is not None:
                return review
            if (
                has_user_action_stop and had_open_rows
                and getattr(service.controller, "registry_path", None) is not None
                and guard.get("should_run") is True
                and guard.get("effective_action") == EffectiveAction.NORMAL_RUN.value
            ):
                bypass_digest = advancement_snapshot_digest(all_todos, agent)
                if bypass_digest:
                    return _submit_idle_replan(service, actor, bypass_digest=bypass_digest, observed=observed)
            return None
        return _submit_idle_replan(service, actor, observed=observed, evidence=evidence)

    # Resolve each slot once. A narrower choice reuses these exact offers.
    offers: dict[str, str] = {}
    select = not displaced and len(rows) > 1 and action_portfolio_requires_explicit_selection(guard)
    for row in rows:
        if cancelled():
            return None
        tid = str(row["todo_id"])
        try:
            candidate = _resolve_managed_advancement_operation_id(
                service.store, actor, row, revision=revisions[tid], on_wait=retained_wait,
                on_user_action_stop=mark_user_action_stop,
                recover=recovery_probe(service, actor, todo_id=tid),
                quota_recover=quota_recovery_probe(service, actor, todo_id=tid),
                decision_builder=partial(decision_for, tid), controller=service.controller, index=index,
                wake_decision=guard, owner_wake=owner_wake,
            )
        except ValueError:
            record_check(service.controller, session, "admission_failed", **drift_facts)
            continue
        if not candidate:
            continue
        if (not select or tid in resumed_choices
                or ADVANCEMENT_QUOTA_RETRY_PREFIX in candidate
                or ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX in candidate):
            offers = {tid: candidate}
            break
        offers[tid] = candidate
    if not offers:
        return idle_delegation_replan()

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

        operation = _next_advancement(
            service.store, actor, base=choice_operation(choices), todo_ids=set(choices),
            decision_for=decision_for, on_wait=retained_wait, on_user_action_stop=mark_user_action_stop,
            recover=recovery_probe(service, actor, choices=choices),
            quota_recover=quota_recovery_probe(service, actor, choices=choices),
            on_retained=retain, controller=service.controller, choices=choices, index=index,
            drift_facts=drift_facts, owner_wake=owner_wake,
        )
        if operation:
            break
        retained = followup.get("exclude_todo_id")
        if retained not in offers:
            return idle_delegation_replan(require_pending=True)
        del offers[retained]
    else:
        choices = None
        bound, operation = next(iter(offers.items()))

    binding: dict[str, Any] = {"_advancement_choices": choices} if choices else {"todo_id": bound}
    accepted, created = service.submit(
        session, agent_id=agent, operation_id=operation, _automatic=True,
        _observed_activity_at=observed, **binding,
    )
    return accepted if created else None
