"""Wake original opted-in conversations using the existing Core admission and worker."""
from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from ...cli_commands.lark_inbox import build_lark_operator_inbox_urgency_projector
from ...control_plane.quota.effective_action import EffectiveAction
from ...control_plane.runtime.time import timestamp_age_at_least
from ...control_plane.turn_driver.loop_controller import (
    DEFAULT_BOUNDED_PROGRESS_MAX_TURNS,
    resolve_validated_progress_continuation_step,
)
from .steward_commands import native_command, native_goal_source
from .steward_monitor_turns import (
    ADVANCEMENT_ADMISSION_RETRY_SUFFIX,
    ADVANCEMENT_PRECOMMIT_RETRY_COOLDOWN_SECONDS,
    ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX,
    _past_precommit_cooldown,
    advancement_turn_id,
    resolve_advancement_turn_id,
)
from .steward_turn_common import native_steward_client_id

ADVANCEMENT_PROGRESS_STEP_PREFIX = ".progress."
_INITIAL_ADVANCEMENT_SUFFIXES = (
    "",
    ADVANCEMENT_ADMISSION_RETRY_SUFFIX,
    ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX,
    ADVANCEMENT_ADMISSION_RETRY_SUFFIX + ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX,
    ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX + ADVANCEMENT_ADMISSION_RETRY_SUFFIX,
)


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
) -> dict[str, Any]:
    return native_command(
        controller,
        [
            "quota", "should-run", "--goal-id", goal_id, "--agent-id", agent_id,
            "--dry-run", "--context-delivery", "off",
        ],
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


def _submit_idle_material_review(
    service: Any,
    actor: dict[str, Any],
    *,
    agent: str,
    session: str,
) -> dict[str, Any] | None:
    guard = _should_run_guard(
        service.controller,
        goal_id=actor["goal_id"],
        agent_id=agent,
        allowed_reply_routes=(),
        defer_material_review_preemption=False,
    )
    cadence = guard.get("automation_cadence_readback") or {}
    if (cadence.get("eligibility") or {}).get("eligible_now") is False:
        return None
    if (
        guard.get("should_run") is not True
        or guard.get("effective_action") != EffectiveAction.OPERATOR_INBOX_MATERIAL_REVIEW_DUE.value
    ):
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
        and row.get("status") == "open"
        and row.get("task_class") == "advancement_task"
        and row.get("claimed_by") == agent
        and row.get("resume_ready") is not False
        and row.get("action_kind") != "generate_periodic_report"
        and not str(row.get("target_key") or "").startswith("cadence_")
        and not _has_unsatisfied_dependency(row, todos_by_id)
    )


def _completed_native_execution(turn: Any) -> Mapping[str, Any] | None:
    if not isinstance(turn, Mapping) or turn.get("status") != "completed":
        return None
    response = turn.get("response")
    if not isinstance(response, Mapping):
        return None
    native = response.get("native_loopx")
    return native if isinstance(native, Mapping) else None


def should_wake_managed_continuation(turn: Mapping[str, Any]) -> bool:
    """A fresh settlement can request one earlier admission check, never another budget."""
    result = _completed_native_execution(turn)
    if (not result or result.get("status") != "committed" or result.get("replayed")
            or result.get("result_kind") not in ("validated_progress", "replan_required")):
        return False
    client_id = str(turn.get("client_turn_id") or "")
    last_step = f"{ADVANCEMENT_PROGRESS_STEP_PREFIX}{DEFAULT_BOUNDED_PROGRESS_MAX_TURNS - 1}"
    return not (client_id.startswith("managed.advancement.") and client_id.endswith(last_step))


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
        goal_id=goal_id,
        agent_id=agent_id,
        available_capabilities=None,
        include_scheduler_detail=False,
        codex_app_current_rrule=None,
        registry_path=registry_path,
        runtime_root=runtime_root,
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
    )


def _resolve_managed_advancement_operation_id(
    store: Any,
    actor: dict[str, Any],
    todo: dict[str, Any],
    *,
    quota_decision: Mapping[str, Any] | None = None,
    decision_builder: Callable[[str], Mapping[str, Any] | None] | None = None,
    max_turns: int = DEFAULT_BOUNDED_PROGRESS_MAX_TURNS,
) -> str | None:
    """Delegate bounded validated_progress continuation to control_plane.turn_driver.loop_controller."""
    initial = resolve_advancement_turn_id(store, actor, todo)
    if initial is not None:
        return initial
    session_id = str(actor["session_id"])
    base = advancement_turn_id(todo)
    latest_initial: Any = None
    for suffix in _INITIAL_ADVANCEMENT_SUFFIXES:
        found = store.turn_for_client(session_id, native_steward_client_id(actor, base + suffix))
        if found is not None:
            latest_initial = found
    first_execution = _completed_native_execution(latest_initial)
    if first_execution is None:
        return None
    prior_executions: list[Mapping[str, Any]] = [first_execution]
    for step in range(1, max_turns):
        candidate = f"{base}{ADVANCEMENT_PROGRESS_STEP_PREFIX}{step}"
        existing = store.turn_for_client(session_id, native_steward_client_id(actor, candidate))
        if existing is None:
            break
        execution = _completed_native_execution(existing)
        if execution is None:
            return None
        prior_executions.append(execution)
    candidate_step = len(prior_executions)
    candidate_operation = f"{base}{ADVANCEMENT_PROGRESS_STEP_PREFIX}{candidate_step}"
    resolved_decision = (
        quota_decision
        if quota_decision is not None
        else (
            decision_builder(f"managed-session.{candidate_operation}")
            if decision_builder is not None and candidate_step < max_turns
            else None
        )
    )
    next_step = resolve_validated_progress_continuation_step(
        prior_executions=prior_executions,
        lineage={
            "goal_id": str(actor.get("goal_id") or ""),
            "agent_id": str(actor.get("agent_id") or ""),
            "todo_id": str(todo.get("todo_id") or ""),
        },
        max_turns=max_turns,
        quota_decision=resolved_decision,
        allow_host_execution_preparation=True,
    )
    if next_step is None:
        return None
    return f"{base}{ADVANCEMENT_PROGRESS_STEP_PREFIX}{next_step}"


def advance_idle_session(service: Any, monitor: Any, actor: dict[str, Any]) -> dict[str, Any] | None:
    from ...extensions.lark.conversation_interaction import (
        authorized_continuation_reply_routes,
    )

    agent = actor["agent_id"]
    session = actor["session_id"]
    session_row = service.store.load_session(session) or {}
    reply_routes = authorized_continuation_reply_routes(session_row if isinstance(session_row, dict) else None)
    guard = _should_run_guard(
        service.controller,
        goal_id=actor["goal_id"],
        agent_id=agent,
        allowed_reply_routes=reply_routes,
    )
    cadence = guard.get("automation_cadence_readback") or {}
    if (cadence.get("eligibility") or {}).get("eligible_now") is False:
        return None
    action = guard.get("effective_action")
    if guard.get("should_run") is not True:
        if action in _IDLE_MATERIAL_REVIEW_ACTIONS:
            return _submit_idle_material_review(service, actor, agent=agent, session=session)
        return None
    if action == "lark_inbox_reply_due":
        if reply_routes:
            from ...extensions.lark.managed_inbox_steering import deliver_idle_mention

            for reply_route in reply_routes:
                delivered = deliver_idle_mention(service, actor, reply_route)
                if delivered is not None:
                    return delivered
        # All pending enrolled-route mentions were already delivered once (via live
        # steering or idle enqueue). Re-evaluate without reply preemption so Goal
        # advancement is never deadlocked while the native Turn inbox hook still
        # surfaces any remaining unacknowledged inbox items.
        guard = _should_run_guard(
            service.controller,
            goal_id=actor["goal_id"],
            agent_id=agent,
            allowed_reply_routes=(),
        )
        cadence = guard.get("automation_cadence_readback") or {}
        if (cadence.get("eligibility") or {}).get("eligible_now") is False:
            return None
        action = guard.get("effective_action")
        if guard.get("should_run") is not True:
            if action in _IDLE_MATERIAL_REVIEW_ACTIONS:
                return _submit_idle_material_review(service, actor, agent=agent, session=session)
            return None
    if action == "autonomous_replan_required":
        obligation = (guard.get("replan_action_packet") or {}).get("obligation_id")
        if not isinstance(obligation, str) or not obligation:
            return None
        operation = "replan." + hashlib.sha256(obligation.encode()).hexdigest()[:40]
        if service.store.turn_for_client(session, "managed." + operation) is not None:
            return _submit_idle_material_review(service, actor, agent=agent, session=session)
        turn, created = service.submit(session, agent_id=agent, operation_id=operation, _automatic=True)
        return turn if created else None
    if action != "normal_run":
        return None
    selected = guard.get("selected_todo") or {}
    selected_todo_id = selected.get("todo_id")
    if (
        not isinstance(selected_todo_id, str)
        or not selected_todo_id
        or selected.get("task_class") != "advancement_task"
        or selected.get("claimed_by") != agent
    ):
        return None
    # Try the quota-selected task first. A retained attempt on an unchanged
    # revision must not pin the employee or block independent runnable Todos.
    # Filter out non-executable/blocked rows surfaced by quota's summary or
    # unsatisfied dependencies; explicit submission then verifies full quota
    # admission with turn identity before any model runs.
    all_todos = list(monitor.todos(actor))
    todos_by_id = {
        str(row["todo_id"]): row
        for row in all_todos
        if isinstance(row, dict) and isinstance(row.get("todo_id"), str) and row.get("todo_id")
    }
    excluded_ids = _excluded_summary_todo_ids(guard)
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
    rows.sort(
        key=lambda row: (
            row["todo_id"] != selected_todo_id,
            _PRIORITY_ORDER.get(str(row.get("priority") or ""), 99),
            str(row.get("created_at") or ""),
            str(row["todo_id"]),
        )
    )
    for todo in rows:
        operation = _resolve_managed_advancement_operation_id(
            service.store,
            actor,
            todo,
            decision_builder=(
                lambda next_turn_id, todo_id=str(todo["todo_id"]): _bound_continuation_decision(
                    service.controller,
                    actor=actor,
                    session=session_row,
                    todo_id=todo_id,
                    turn_instance_id=next_turn_id,
                    allowed_reply_routes=reply_routes,
                )
            ),
        )
        if operation is None:
            continue
        accepted, created = service.submit(
            session,
            agent_id=agent,
            operation_id=operation,
            todo_id=todo["todo_id"],
            _automatic=True,
        )
        if created:
            return accepted
    return _submit_idle_material_review(service, actor, agent=agent, session=session)
