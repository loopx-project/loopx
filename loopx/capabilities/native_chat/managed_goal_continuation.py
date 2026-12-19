"""Wake original opted-in conversations using the existing Core admission and worker."""
from __future__ import annotations

import hashlib
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ...extensions.managed_delivery import authorized_continuation_reply_routes
from ...cli_commands.lark_inbox import build_lark_operator_inbox_urgency_projector
from ...control_plane.quota.effective_action import EffectiveAction
from ...control_plane.runtime.time import timestamp_age_at_least
from ...control_plane.todos.todo_semantics import advancement_snapshot_digest
from ...control_plane.turn_driver.loop_controller import (
    ValidatedTurnReceipt,
    resolve_validated_progress_continuation_step,
)
from ...control_plane.work_items.action_selection_contract import action_portfolio_requires_explicit_selection
from ...control_plane.work_items.planning_inventory import actionable_advancement
from .codex_context import cold_writer_busy
from .managed_retry import (
    ADVANCEMENT_PROGRESS_STEP_PREFIX, QuotaRecover, Recover, automatic_advancement, choice_operation,
    completed_native_execution as _completed_native_execution,
    _progress_after_wait, held_choice_ids, next_replan_attempt, progress_after_failed_start,
    progress_after_failed_choice, quota_cooldown_due_ms, quota_recovery_probe, quota_retry_candidate,
    recent_automatic_turns, recovery_probe, retained_choice_owner, retry_candidate, scheduled_followup,
    stopped_turn_observation, owned_choice_execution,
)
from .steward_commands import native_agent_todos, native_command, native_goal_source
from .steward_monitor_turns import (
    ADVANCEMENT_PRECOMMIT_RETRY_COOLDOWN_SECONDS,
    FOLLOWUP_TARGET_PREFIX,
    _past_precommit_cooldown,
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


_PRIORITY_ORDER = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
_NON_EXECUTABLE_SUMMARY_LANES = (
    "resume_blocked_items",
    "deferred_resume_candidates",
    "executor_excluded_self_deferred_resume_candidates",
    "current_agent_blocker_items",
    "blocker_items",
)
_IDLE_MATERIAL_REVIEW_ACTIONS = frozenset({"terminal_no_followup", "monitor_quiet_skip"})
MAX_MATERIAL_REVIEW_RECOVERY_ATTEMPTS = 3
MATERIAL_REVIEW_RECOVERY_EXHAUSTED_ERROR_CODE = "material_review_recovery_exhausted"


class MaterialReviewRecoveryExhaustedError(RuntimeError):
    """Raised when bounded material-review recovery attempts exhaust without ACK."""

    def __init__(
        self,
        message: str,
        *,
        page_ref: str,
        recovery_message_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code = MATERIAL_REVIEW_RECOVERY_EXHAUSTED_ERROR_CODE
        self.page_ref = page_ref
        self.recovery_message_id = recovery_message_id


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


def _is_zero_write_material_review_failure(turn: Any) -> bool:
    if not isinstance(turn, dict) or turn.get("status") != "completed":
        return False
    response = turn.get("response")
    if not isinstance(response, dict):
        return False
    native = response.get("native_loopx")
    if not isinstance(native, dict) or native.get("status") != "failed":
        return False
    effects = native.get("effects")
    return not (
        isinstance(effects, dict)
        and (effects.get("state_written") is True or effects.get("quota_spent") is True)
    )


def _past_material_review_recovery_cooldown(
    turn: Any,
    *,
    attempt: int,
    now: float | None = None,
) -> bool:
    if attempt <= 1:
        return _past_precommit_cooldown(turn, now)
    cooldown = ADVANCEMENT_PRECOMMIT_RETRY_COOLDOWN_SECONDS * (2 ** (attempt - 1))
    return timestamp_age_at_least(turn.get("completed_at"), cooldown, now=now)


def _resolve_material_review_operation_id(
    store: Any,
    session: str,
    page_ref: str,
    *,
    now: float | None = None,
) -> str | None:
    base_op = "material-review." + hashlib.sha256(page_ref.encode()).hexdigest()[:40]
    first = store.turn_for_client(session, "managed." + base_op)
    if first is None:
        return base_op
    latest = first
    for attempt in range(1, MAX_MATERIAL_REVIEW_RECOVERY_ATTEMPTS + 1):
        if not _is_zero_write_material_review_failure(latest):
            return None
        recovery_op = f"{base_op}.recovery" if attempt == 1 else f"{base_op}.recovery.{attempt}"
        recorded = store.turn_for_client(session, "managed." + recovery_op)
        if recorded is None:
            if not _past_material_review_recovery_cooldown(latest, attempt=attempt, now=now):
                return None
            return recovery_op
        latest = recorded
    if not _is_zero_write_material_review_failure(latest):
        return None
    if not _past_material_review_recovery_cooldown(
        latest, attempt=MAX_MATERIAL_REVIEW_RECOVERY_ATTEMPTS + 1, now=now
    ):
        return None
    raise MaterialReviewRecoveryExhaustedError(
        "operator inbox material review page exhausted bounded recovery attempts without settlement; "
        "inspect existing inbox receipts and complete ACK manually",
        page_ref=page_ref,
    )


def _material_review_recovery_notice_id(page_ref: str) -> str:
    return "material_review_recovery_exhausted." + hashlib.sha256(page_ref.encode()).hexdigest()[:24]


def _record_material_review_recovery_exhausted_notice(
    service: Any,
    actor: dict[str, Any],
    *,
    session: str,
    page_ref: str,
    drain_limit: int = 20,
) -> str | None:
    """Project an idempotent, operator-readable ACK recovery notice into session history."""
    store = getattr(service, "store", None)
    if store is None or not callable(getattr(store, "append_message", None)):
        return None
    notice_id = _material_review_recovery_notice_id(page_ref)
    messages_fn = getattr(store, "messages", None)
    if callable(messages_fn):
        try:
            for existing in messages_fn(session):
                if isinstance(existing, dict) and existing.get("message_id") == notice_id:
                    return notice_id
        except (OSError, ValueError):
            pass
    goal_id = str(actor.get("goal_id") or "").strip()
    agent_id = str(actor.get("agent_id") or "").strip()
    bounded_limit = max(1, min(int(drain_limit), 100))
    receipt_rows: list[str] = []
    verified_unacked_ids: list[str] = []
    pending_ids: list[str] = []
    controller = getattr(service, "controller", None)
    if controller is not None and getattr(controller, "registry_path", None) is not None and goal_id:
        try:
            from ...cli_commands.lark_inbox import (
                material_review_page,
                material_review_page_existing_receipts,
                resolve_goal_lark_inbox_scope,
            )

            registry_path, _ = native_goal_source(controller, goal_id)
            inbox_project, inbox_config = resolve_goal_lark_inbox_scope(
                registry_path=registry_path,
                goal_id=goal_id,
                agent_id=agent_id,
            )
            if inbox_config:
                page = material_review_page(
                    project=inbox_project,
                    config_path=inbox_config,
                    limit=bounded_limit,
                    expected=page_ref,
                )
                for item in page.get("items") or []:
                    if isinstance(item, dict) and item.get("message_id"):
                        pending_ids.append(str(item["message_id"]))
                existing_receipts = material_review_page_existing_receipts(
                    project=inbox_project,
                    config_path=inbox_config,
                    page=page,
                )
                for row in existing_receipts:
                    if isinstance(row, dict) and row.get("message_id") and not row.get("acknowledged"):
                        mid = str(row["message_id"])
                        verified_unacked_ids.append(mid)
                        receipt_rows.append(f"{mid} ({row.get('receipt_kind') or 'verified'})")
        except (OSError, ValueError):
            pass
    verified_set = set(verified_unacked_ids)
    unreviewed_ids = [mid for mid in pending_ids if mid not in verified_set]
    lines = [
        f"Blocked (`{MATERIAL_REVIEW_RECOVERY_EXHAUSTED_ERROR_CODE}`): bounded operator-inbox material review "
        f"recovery exhausted ({MAX_MATERIAL_REVIEW_RECOVERY_ATTEMPTS} retries) without ACK settlement.",
        f"- Original page ref: `{page_ref}`",
    ]
    if receipt_rows:
        lines.append(
            "- Existing verified receipts awaiting ACK only (do NOT re-send duplicate replies): "
            + ", ".join(receipt_rows)
        )
    if unreviewed_ids:
        lines.append(
            "- Remaining unreviewed message IDs on original page (review before ACK): "
            + ", ".join(unreviewed_ids)
        )
    elif not receipt_rows and pending_ids:
        lines.append("- Pending message IDs on original page: " + ", ".join(pending_ids))
    if goal_id and agent_id:
        lines.append(
            f"- Authorized readback: `loopx lark-inbox drain --goal-id {goal_id} --agent-id {agent_id} "
            f"--limit {bounded_limit} --expect-material-page {page_ref}`"
        )
        if verified_unacked_ids:
            ack_flags = " ".join(f"--message-id {mid}" for mid in verified_unacked_ids)
            lines.append(
                f"- Authorized ACK for verified receipts only (no duplicate reply): "
                f"`loopx lark-inbox ack --goal-id {goal_id} --agent-id {agent_id} {ack_flags} --execute`"
            )
    store.append_message(
        session,
        role="agent",
        text="\n".join(lines),
        origin="native_loopx",
        message_id=notice_id,
    )
    return notice_id


def _submit_replan(
    service: ManagedSessionTurn, actor: dict[str, Any], operation: str, observed: object,
    *, evidence: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    turn, created = service.submit(
        actor["session_id"], agent_id=actor["agent_id"], operation_id=operation, _automatic=True,
        _observed_activity_at=observed if isinstance(observed, str) else None,
        **({"_idle_delegation": evidence} if evidence else {}),
    )
    return turn if created else None


def _submit_idle_replan(
    service: ManagedSessionTurn, actor: dict[str, Any], *, evidence: dict[str, str] | None = None,
    observed: str | None = None,
) -> dict[str, Any] | None:
    from ...control_plane.quota.live_decision_turn_reads import idle_delegation_review
    from .steward_managed_mode import managed_session_host_for_session

    path = actor.get("workspace_path")
    goal, agent, session = actor["goal_id"], actor["agent_id"], actor["session_id"]
    with (idle_delegation_review(native_goal_source(service.controller, goal)[1], goal, agent, evidence)
          if evidence else nullcontext()):
        guard = _should_run_guard(
            service.controller, goal_id=goal, agent_id=agent, allowed_reply_routes=(),
            defer_material_review_preemption=False, workspace=Path(path) if path else None,
            turn_host=managed_session_host_for_session(service.store.load_session(session) or {}),
        )
    cadence = guard.get("automation_cadence_readback") or {}
    if (cadence.get("eligibility") or {}).get("eligible_now") is False or guard.get("should_run") is not True:
        return None
    action = guard.get("effective_action")
    if evidence and action == "autonomous_replan_required":
        obligation = _replan_obligation(guard)
        triggers = (guard.get("autonomous_replan_obligation") or {}).get("triggers") or ()
        if obligation and any(t.get("kind") == "unlinked_incoming_delegation"
                              and t.get("frontier_revision") == evidence["frontier_revision"] for t in triggers):
            operation = _pending_replan(service, actor, guard, obligation, evidence=evidence)
            return _submit_replan(service, actor, operation, observed, evidence=evidence) if operation else None
    if action != EffectiveAction.OPERATOR_INBOX_MATERIAL_REVIEW_DUE.value:
        return None
    from ...control_plane.work_items.interaction_contract import operator_inbox_material_review_lane_fields

    page_ref, drain_limit = operator_inbox_material_review_lane_fields(guard)
    if not page_ref:
        return None
    try:
        operation = _resolve_material_review_operation_id(service.store, session, page_ref)
    except MaterialReviewRecoveryExhaustedError as exc:
        notice_id = _record_material_review_recovery_exhausted_notice(
            service,
            actor,
            session=session,
            page_ref=page_ref,
            drain_limit=drain_limit,
        )
        exc.recovery_message_id = notice_id
        raise
    if operation is None:
        return None
    turn, created = service.submit(session, agent_id=agent, operation_id=operation, _automatic=True)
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


def _excluded_summary_todo_ids(guard: dict[str, Any]) -> set[str]:
    summary = guard.get("agent_todo_summary")
    if not isinstance(summary, dict):
        return set()
    excluded: set[str] = set()
    for lane in _NON_EXECUTABLE_SUMMARY_LANES:
        items = summary.get(lane)
        if not isinstance(items, list):
            continue
        for item in items:
            if isinstance(item, dict):
                tid = item.get("todo_id")
                if isinstance(tid, str) and tid:
                    excluded.add(tid)
    return excluded


def _has_unsatisfied_dependency(row: dict[str, Any], todos_by_id: dict[str, dict[str, Any]]) -> bool:
    deps = row.get("depends_on")
    if not isinstance(deps, list) or not deps:
        return False
    for dep in deps:
        dep_id = dep if isinstance(dep, str) else (dep.get("todo_id") if isinstance(dep, dict) else None)
        if not isinstance(dep_id, str) or not dep_id:
            continue
        dep_row = todos_by_id.get(dep_id)
        if dep_row is not None and dep_row.get("status") != "done":
            return True
    return False


def _todo_index(rows: Sequence[dict[str, object]]) -> dict[str, dict[str, Any]]:
    return {
        key: row for row in rows
        if isinstance(row, dict) and isinstance(key := row.get("todo_id"), str) and key
    }


def _is_runnable_advancement_row(
    row: dict[str, Any],
    *,
    agent: str,
    excluded_ids: set[str],
    todos_by_id: dict[str, dict[str, Any]],
) -> bool:
    todo_id = row.get("todo_id")
    return (
        isinstance(todo_id, str)
        and bool(todo_id)
        and todo_id not in excluded_ids
        # Quota's unclaimed suggestions still need an explicit claim. A wake
        # only narrows that set to the current agent's fully typed records.
        and row.get("claimed_by") == agent
        and row.get("status") == "open"
        and row.get("task_class") == "advancement_task"
        and row.get("resume_ready") is not False
        and actionable_advancement(row, agent)
        and row.get("action_kind") != "generate_periodic_report"
        and not str(row.get("target_key") or "").startswith(("cadence_", FOLLOWUP_TARGET_PREFIX))
        and not _has_unsatisfied_dependency(row, todos_by_id)
    )


def should_wake_managed_continuation(turn: Mapping[str, Any]) -> bool:
    """A fresh settlement can request one earlier admission check, never another budget."""
    result = _completed_native_execution(turn)
    if (not result or result.get("status") != "committed" or result.get("replayed")
            or result.get("result_kind") not in ("validated_progress", "replan_required")):
        return False
    # Operation names alone cannot establish automatic submission.
    return turn.get("_automatic_continuation") is True or not automatic_advancement(turn)


def _bound_continuation_decision(
    controller: Any,
    *,
    actor: Mapping[str, Any],
    session: Mapping[str, Any],
    todo_id: str,
    turn_instance_id: str,
    allowed_reply_routes: Sequence[str],
) -> Mapping[str, Any] | None:
    """Build a read-only Turn-scoped native admission decision for the candidate next step."""
    if getattr(controller, "registry_path", None) is None:
        return None
    from ...cli_commands.quota_context import live_admission_inputs
    from ...cli_commands.turn_decision import TURN_DECISION_ROUTE_SOURCE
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
    status = collect_status(
        registry_path=registry_path,
        runtime_root_override=str(runtime_root),
        limit=AUTONOMOUS_REPLAN_PERIODIC_LOOKBACK,
        goal_id=goal_id,
        agent_lane_id=agent_id,
        available_capabilities=None,
        include_presentation_projections=False,
    )
    return build_live_quota_should_run_decision(
        status,
        inline_goal_source=True,
        available_capabilities=None,
        include_scheduler_detail=False,
        codex_app_current_rrule=None,
        route_source=TURN_DECISION_ROUTE_SOURCE,
        operator_inbox_urgency_projector=_scoped_inbox_projector(
            controller, goal_id, allowed_reply_routes=allowed_reply_routes
        ),
        requested_action_todo_id=todo_id,
        turn_instance_id=turn_instance_id,
        workspace_path=workspace_path,
        scheduler_execution_context=scheduler_execution_context_for_turn(
            host=managed_session_host_for_session(session), execution_mode="isolated-headless"
        ),
        **live_admission_inputs(
            registry_path=registry_path, runtime_root=runtime_root, goal_id=goal_id, agent_id=agent_id,
        ),
    )


def _resolve_managed_advancement_operation_id(
    store: Any,
    actor: dict[str, Any],
    todo: dict[str, Any],
    *,
    revision: str | None = None,
    quota_decision: Mapping[str, Any] | None = None,
    decision_builder: Callable[[str], Mapping[str, Any] | None] | None = None,
    on_wait: Callable[[bool], None] | None = None,
    on_limit: Callable[[int], None] | None = None,
    recover: Recover | None = None,
    quota_recover: QuotaRecover | None = None,
    max_turns: int | None = None,
    controller: Any = None, index: ManagedHistory | None = None,
) -> str | None:
    """Delegate bounded validated_progress continuation to control_plane.turn_driver.loop_controller."""
    return _next_advancement(
        store, actor, base=revision or advancement_turn_id(todo), todo_ids={str(todo.get("todo_id") or "")},
        decision_for=lambda _, turn: quota_decision if quota_decision is not None else (
            decision_builder(turn) if decision_builder is not None else None
        ), max_turns=max_turns, on_wait=on_wait, on_limit=on_limit, recover=recover,
        quota_recover=quota_recover, controller=controller, index=index,
    )


def _replan_obligation(guard: Mapping[str, Any]) -> str | None:
    packet = guard.get("replan_action_packet")
    key = packet.get("obligation_id") if isinstance(packet, Mapping) else None
    return key if isinstance(key, str) and key else None


def _pending_replan(
    service: ManagedSessionTurn, actor: dict[str, Any], guard: Mapping[str, Any], obligation: str,
    *, evidence: dict[str, str] | None = None,
) -> str | None:
    """A later wake needs a qualified wait or a rejected replan with a changed basis."""
    candidate, due = next_replan_attempt(
        service, actor, guard, obligation, now_ms=time.time_ns() // 1_000_000, evidence=evidence,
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
    on_wait: Callable[[bool], None] | None = None,
    on_limit: Callable[[int], None] | None = None,
    recover: Recover | None = None,
    quota_recover: QuotaRecover | None = None,
    max_turns: int | None = None,
    drift_facts: Mapping[str, Any] | None = None,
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
        candidate_operation = resolve_advancement_attempt_id(store, actor, operation, cache=cache, controller=controller)
        if candidate_operation is not None:
            if index is not None and index.missing_attempt_is_gap(base, step, candidate_operation):
                return None  # A previously discovered successor disappeared.
            if not attempts:
                return candidate_operation
            break
        # Include the same bounded retries on later steps as on the first.
        latest_entry = latest_advancement_attempt(store, actor, operation, cache)
        latest_op, latest = latest_entry if latest_entry is not None else (operation, None)
        if latest is not None and latest is cache.get(operation):
            if recover is not None:
                # Re-read an existing retry even in the prefix, but never probe
                # already advanced slots for a fresh dispatch or current failure.
                past = index is not None and index.has_later_attempt(base, step)
                retry, latest = retry_candidate(store, actor, operation, latest, None if past else recover)
                if retry is not None:
                    if index is not None and index.missing_attempt_is_gap(base, step, retry):
                        return None
                    candidate_operation = retry
                    if not attempts:
                        return retry
                    break
                client_id = latest.get("client_turn_id")
                if isinstance(client_id, str) and client_id.startswith("managed."):
                    latest_op = client_id.removeprefix("managed.")
            if latest_op == operation:
                due_ms = quota_cooldown_due_ms(latest)
                if controller is not None and due_ms is not None and due_ms > time.time_ns() // 1_000_000:
                    record_check(controller, actor["session_id"], "scheduled", next_eligible_at_ms=due_ms, **(drift_facts or {}))
        if latest is not None and latest_op != operation and quota_recover is not None:
            past = index is not None and index.has_later_attempt(base, step)
            quota_retry = None if past else quota_retry_candidate(
                store, actor, operation, latest_op, latest, quota_recover,
            )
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
    for i, (first, turn) in enumerate(attempts):
        following = attempts[i + 1][0] if i + 1 < len(attempts) else (
            cache.get(operation) if candidate_operation is not None else None
        )
        result = _completed_native_execution(turn)
        if result and result.get("ok") is False:
            from .managed_progress import recovered_progress
            result = recovered_progress(store, turn, controller=controller)
            if i == len(attempts) - 1:
                final_recovery = result
        substituted = result is None
        if substituted:
            key = f"{base}{ADVANCEMENT_PROGRESS_STEP_PREFIX}{slots[i]}" if slots[i] else base
            if choices and controller is not None and first is turn:
                result = progress_after_failed_choice(controller, store, actor, choices, key, turn, following)
            elif len(todo_ids) == 1:
                result = progress_after_failed_start(store, actor, next(iter(todo_ids)), key, first, turn, following)
        if result is None:
            # A missing earlier selection in an already advanced sequence
            # is an admission failure, not the wait of an excluded sibling.
            if choices and controller is not None and following is not None:
                record_check(controller, actor["session_id"], "admission_failed", **(drift_facts or {}))
            return None
        receipt = result.get("receipt")
        lineage = receipt.get("lineage") if isinstance(receipt, Mapping) else None
        tid = lineage.get("todo_id") if isinstance(lineage, Mapping) else None
        if not isinstance(lineage, Mapping) or not isinstance(tid, str) or tid not in todo_ids:
            return None
        if substituted:
            recovered.add(tid)
        if (result.get("result_kind") == "wait" and lineage.get("agent_id") == actor.get("agent_id")
                and lineage.get("goal_id") == actor.get("goal_id")):
            newer = _progress_after_wait(store, actor, tid, turn, following, controller=controller, index=index)
            if newer is not None:
                result = newer
                recovered.add(tid)
        if prefix:
            actual = result.get("receipt")
            if (not isinstance(actual, Mapping) or not isinstance(actual.get("turn_key"), str)
                    or not isinstance(actual.get("settlement_effect_id"), (str, type(None)))
                    or actual.get("turn_key") in keys
                    or actual.get("settlement_effect_id") in effects):
                return None
        executions.append(result)
        selected.add(tid)
        final_todo = tid

    last_slot = slots[-1]
    previous = f"{base}{ADVANCEMENT_PROGRESS_STEP_PREFIX}{last_slot}" if last_slot else base
    final_turn = attempts[-1][1]
    proof = None
    if (controller is not None and executions[-1].get("status") == "stopped"
            and owned_choice_execution(store, actor, final_turn, previous, choices)):
        proof = stopped_turn_observation(controller, actor, final_turn, executions[-1])

    def observe_stop(receipt: ValidatedTurnReceipt) -> None:
        # A manual recovery can replace a stop. Only the actual final stop
        # can describe the current wait or narrow a retained choice.
        if receipt.status == "stopped":
            last = executions[-1]
            if last is not _completed_native_execution(attempts[-1][1]):
                return
            if on_retained:
                on_retained(previous, final_turn, False, proof)
            if on_wait:
                on_wait(last.get("task_read_only") is True)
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
        on_stop=observe_stop, stop_observation=proof, allow_host_execution_preparation=True,
    )
    # Manual progress must be followed by a fresh decision for that Todo.
    return candidate_operation if next_step is not None and recovered <= fresh else None


def current_advancement_choice(
    store: Any, controller: Any, actor: dict[str, Any], revisions: Mapping[str, object],
    todo_id: str, decision: Mapping[str, Any],
) -> bool:
    """A fresh Quota grant cannot revive an attempt retained by this conversation."""
    if todo_id not in revisions:
        return False
    execution_holds: set[str] = set()
    current = _todo_index(native_agent_todos(controller, actor, execution_holds))
    if todo_id in execution_holds:
        return False
    row = current.get(todo_id)
    if not row or not _is_runnable_advancement_row(
        row, agent=actor["agent_id"], excluded_ids=_excluded_summary_todo_ids(dict(decision)), todos_by_id=current,
    ):
        return False
    from .managed_history import managed_history
    from .managed_route import persisted_revisions

    session = store.load_session(actor["session_id"]) or {}
    original = {todo_id: advancement_turn_id(row)}
    active = session.get("active_turn_id")
    index = managed_history(store, actor["session_id"], original, active=active)
    revision = persisted_revisions(store, controller, actor, original, index=index).get(todo_id)
    return revision is not None and revision == revisions[todo_id] and _resolve_managed_advancement_operation_id(
        store, actor, row, revision=revision, quota_decision=decision, controller=controller, index=index,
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


def _alternative_workspace_repair(
    service: Any, actor: Mapping[str, Any], session: Mapping[str, Any], guard: dict[str, Any],
    routes: Sequence[str],
) -> Mapping[str, Any] | None:
    """The recommended read and an eligible repository edit can need different checkouts."""
    from ...control_plane.agents.workspace_guard import peer_candidate_requires_worktree

    peers = (guard.get("agent_identity") or {}).get("registered_agents")
    selected = guard.get("selected_todo") or {}
    if (session.get("managed_worktree") or not isinstance(peers, list) or len(peers) < 2
            or selected.get("task_class") != "advancement_task" or selected.get("claimed_by") != actor["agent_id"]):
        return None
    rows = native_agent_todos(service.controller, actor)
    excluded, index = _excluded_summary_todo_ids(guard), _todo_index(rows)
    for candidate in rows:
        if (candidate.get("todo_id") == selected.get("todo_id")
                or not _is_runnable_advancement_row(candidate, agent=actor["agent_id"], excluded_ids=excluded,
                                                    todos_by_id=index)
                or not peer_candidate_requires_worktree(candidate)):
            continue
        tid = str(candidate["todo_id"])
        preview = _bound_continuation_decision(
            service.controller, actor=actor, session=session, todo_id=tid,
            turn_instance_id="managed-session." + advancement_turn_id(candidate), allowed_reply_routes=routes,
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
    from ...control_plane.quota.live_decision_turn_reads import handoff_replan_review
    from .managed_handoff import handoff_replan_revision
    from .steward_managed_mode import managed_session_host_for_session

    controller, sid = service.controller, actor["session_id"]
    turn_host = managed_session_host_for_session(session or {})
    handoff_revision = handoff_replan_revision(service.store, session or {})
    handoff_root: Path | None = None
    if handoff_revision is not None and getattr(controller, "registry_path", None) is not None:
        try:
            _, handoff_root = native_goal_source(controller, actor["goal_id"])
        except (OSError, ValueError):
            handoff_root = None
    for attempt in range(2):
        path = actor.get("workspace_path")
        with (handoff_replan_review(handoff_root, actor["goal_id"], actor["agent_id"], handoff_revision)
              if handoff_revision is not None and handoff_root is not None else nullcontext()):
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
            from .managed_worktree import prepare_worktree

            record_check(controller, sid, "workspace_required", **drift_facts)
            if attempt or repair.get("workspace_repair_allowed") is not True:
                raise ValueError("the registered project still requires an independent worktree")
            actor = prepare_worktree(service, actor, dict(repair), enrolling=enrolling)
            continue
        known = action if isinstance(action, str) and action in EffectiveAction._value2member_map_ else None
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
        supported = action in (EffectiveAction.NORMAL_RUN.value, EffectiveAction.LARK_INBOX_REPLY_DUE.value)
        record_check(controller, sid, "eligible" if guard.get("should_run") is True and supported
                     else "blocked" if guard.get("should_run") is True else "waiting", action=known,
                     **drift_facts)
        return actor, guard
    raise ValueError("workspace admission did not converge")


def advance_idle_session(service: ManagedSessionTurn, actor: dict[str, Any]) -> dict[str, Any] | None:
    agent = actor["agent_id"]
    session = actor["session_id"]
    session_row = service.store.load_session(session) or {}
    if session_row.get("continue_goal") and session_row.get("last_activity_at"):
        from .managed_progress import settle_idle_progress
        if settle_idle_progress(service, actor):
            record_check(service.controller, session, "checking")
            return None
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
                return _submit_idle_replan(service, actor)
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
    operation: str | None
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
            return _submit_idle_replan(service, actor)
        return _submit_replan(service, actor, operation, session_row.get("last_activity_at"))
    if action not in ("normal_run", "monitor_due"):
        return None
    selected = guard.get("selected_todo") or {}
    selected_todo_id = selected.get("todo_id")
    if (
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
    todos_by_id = _todo_index(all_todos)
    excluded_ids = _excluded_summary_todo_ids(guard)
    if selected.get("task_class") == "continuous_monitor":
        from .managed_watch import observation_window, watch_source

        # Only the ordinary, bound watch may enter the read-only model lane.
        # Dedicated session observations and calendar tasks have separate owners.
        eligibility = cadence.get("eligibility") or {}
        if (eligibility.get("state") not in ("eligible", "unconfigured")
                or action_portfolio_requires_explicit_selection(guard)
                or selected_todo_id in excluded_ids or selected.get("status") != "open"
                or len([r for r in all_todos if r.get("todo_id") == selected_todo_id]) != 1):
            return None
        current = todos_by_id.get(selected_todo_id, {})
        source = watch_source(current, agent)
        if (source is None or _has_unsatisfied_dependency(current, todos_by_id)
                or any(source[k] != selected.get(k) for k in ("target_key", "next_due_at"))):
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
    rows = [
        row
        for row in all_todos
        if _is_runnable_advancement_row(
            row,
            agent=agent,
            excluded_ids=excluded_ids,
            todos_by_id=todos_by_id,
        )
    ]

    # Only observed stops permit an idle intake check. An empty snapshot,
    # failed admission or unavailable lease alone is insufficient.
    has_wait = False

    def retained_wait(read_only: bool) -> None:
        nonlocal has_wait
        has_wait = True
        record_check(
            service.controller,
            session,
            "retained_wait",
            **({"task_read_only": True} if read_only else {}),
            **drift_facts,
        )

    def decision_for(todo_id: str, turn_id: str) -> Mapping[str, Any] | None:
        return _bound_continuation_decision(
            service.controller, actor=actor, session=session_row,
            todo_id=todo_id, turn_instance_id=turn_id, allowed_reply_routes=effective_reply_routes,
        )

    def operation_for(row: dict[str, object], *, allow_retry: bool) -> str | None:
        tid = str(row["todo_id"])
        return _resolve_managed_advancement_operation_id(
            service.store, actor, row, revision=revisions[tid], on_wait=retained_wait,
            recover=recovery_probe(service, actor, todo_id=tid) if allow_retry else None,
            quota_recover=quota_recovery_probe(service, actor, todo_id=tid),
            decision_builder=lambda turn_id: decision_for(tid, turn_id), controller=service.controller, index=index,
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
    # A previous choice stays stopped even when the remaining portfolio
    # no longer requires an explicit selection.
    held = held_choice_ids(
        service.store, session_row, actor, guard, revisions, controller=service.controller, history=history,
        earlier=index.earlier_choices(service.store, session, revisions, history), index=index,
    )
    if held:
        latest_due = quota_cooldown_due_ms(history[0]) if history else None
        if latest_due is not None and latest_due > time.time_ns() // 1_000_000:
            record_check(service.controller, session, "scheduled", next_eligible_at_ms=latest_due, **drift_facts)
            return None
        retained_wait(False)
        rows = [row for row in rows if row["todo_id"] not in held]
    # Recover original settlements first. A lease on any remaining task
    # must not consume a fresh choice, advancement slot or retry.
    if execution_holds:
        rows = [row for row in rows if row["todo_id"] not in execution_holds]
        if not rows:
            record_check(service.controller, session, "waiting", **drift_facts)
            return None
    if len(rows) > 1 and action_portfolio_requires_explicit_selection(guard):
        # Existing retained attempts stay retained. With a single remaining
        # candidate preserve the original bound continuation and retry identity.
        rows = [row for row in rows if operation_for(row, allow_retry=False) is not None]
        while len(rows) > 1:
            revisions = {str(row["todo_id"]): revisions[str(row["todo_id"])] for row in rows}
            base = choice_operation(revisions)
            followup: dict[str, Any] = {}

            def retain(operation_id: str, turn: Mapping[str, Any], exhausted: bool,
                       proof: Mapping[str, Any] | None) -> None:
                owner = retained_choice_owner(service.store, session_row, actor, turn)
                followup.update(scheduled_followup(
                    owner, guard, turn, operation=operation_id, choices=revisions, exhausted=exhausted,
                    stop_observation=None if exhausted else proof, recovery=proof if exhausted else None,
                ))

            operation = _next_advancement(
                service.store, actor, base=base, todo_ids=set(revisions),
                decision_for=decision_for, on_wait=retained_wait,
                recover=recovery_probe(service, actor, choices=revisions),
                quota_recover=quota_recovery_probe(service, actor, choices=revisions),
                on_retained=retain, controller=service.controller, choices=revisions, index=index,
                drift_facts=drift_facts,
            )
            if operation is None:
                retained = followup.get("exclude_todo_id")
                if retained not in revisions:
                    return None
                # Do not reset the exhausted Todo's budget. Only independent
                # siblings enter the next agent-owned selection.
                rows = [row for row in rows if row["todo_id"] != retained]
                continue
            choices = revisions
            break
    if choices is None:
        rows.sort(key=lambda row: (
            row["todo_id"] != selected_todo_id,
            _PRIORITY_ORDER.get(str(row.get("priority") or ""), 99),
            str(row.get("created_at") or ""),
            str(row["todo_id"]),
        ))
        for todo in rows:
            operation = operation_for(todo, allow_retry=True)
            if operation is not None:
                bound = str(todo["todo_id"])
                rows = [todo]
                break
        else:
            from ...control_plane.quota.live_decision_turn_reads import pending_delegation_revision

            revision = pending_delegation_revision(guard, agent) if has_wait else None
            digest = advancement_snapshot_digest(all_todos, agent) if revision else None
            evidence = {"frontier_revision": revision, "held_advancement_digest": digest} if revision and digest else None
            return _submit_idle_replan(service, actor, observed=observed, evidence=evidence)

    if operation is None:
        return None
    binding: dict[str, Any] = {"_advancement_choices": choices} if choices else {"todo_id": bound}
    accepted, created = service.submit(
        session, agent_id=agent, operation_id=operation, _automatic=True,
        _observed_activity_at=observed, **binding,
    )
    return accepted if created else None
