"""Dedicated idle-continuation scheduler for Managed LoopX agent sessions.

Decoupled from Steward binding polling (`steward_monitor_pump.py`) so enrolled
Managed LoopX sessions advance on their own continuation, backoff, and wake
schedule while sharing neutral failure-witness infrastructure.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime, timezone
import time

from ..capabilities.native_chat.pump_witness import (
    DEFAULT_POLL_INTERVAL_SECONDS,
    _WitnessCtx,
    _WitnessRecord,
    _any_session_failure_active,
    _ensure_dict_cache,
    _failure_key,
    _monitor_deadline,
    clear_steward_monitor_check_hints as clear_steward_monitor_check_hints,
)
from ..capabilities.native_chat.steward_commands import (
    native_agent_todos,
    native_goal_periodic_report_config,
)
from ..capabilities.native_chat.steward_monitor_turns import (
    StewardControllerProtocol,
    StewardTodoRecord,
    _coerce_dict,
    monitor_turn_id,
)
from ..control_plane.effect_runtime import effect_runtime_request_scope
from ..control_plane.scheduler.monitor_todo import monitor_todo_is_due
from .session_poll import (
    idle_for_poll,
    launch_resource,
    launching_resources,
    poll_continuation_only,
    prioritize_deferred,
    reconcile_draining_peer_inbox,
)

DEFAULT_MANAGED_POLL_INTERVAL_SECONDS = DEFAULT_POLL_INTERVAL_SECONDS


def wake_managed_continuation(
    controller: StewardControllerProtocol, session_id: str, turn: Mapping[str, object], *,
    recovered: Mapping[str, object] | None = None,
) -> None:
    """Let the next idle tick recheck admission once. Keep every failure deadline."""
    from ..capabilities.native_chat.managed_goal_continuation import should_wake_managed_continuation

    if should_wake_managed_continuation(turn, store=controller.store, recovered=recovered):
        cache: dict[str, float] = _ensure_dict_cache(controller, "_steward_monitor_next_check")
        cache.pop("session." + session_id, None)
        cache.pop("stagger." + session_id, None)
        _ensure_dict_cache(controller, "_steward_monitor_idle_streak").pop(session_id, None)
        if callable(notify := getattr(controller, "_steward_monitor_pump_notify", None)):
            notify()


# Pin the runtime for one session only. Other agents and later ticks resolve independently.
@effect_runtime_request_scope()
def _process_managed_session(
    controller: StewardControllerProtocol,
    session: Mapping[str, object],
    *,
    launching: set[str],
    cache: dict[str, float],
    failures: dict[str, tuple[int, str]],
    witnesses: dict[str, _WitnessRecord],
    changed: list[dict[str, object]],
    cancelled: Callable[[], bool] = lambda: False,
    now_utc: Callable[[], datetime] | None = None,
) -> None:
    from ..capabilities.native_chat.steward_managed_mode import ManagedContinuationPaused, ManagedSessionTurn
    from ..chat.ingress_common import ChatTurnPreconditionFailed

    clock_utc = now_utc or (lambda: datetime.now(timezone.utc))
    session_id, managed_agent_id = str(session["session_id"]), session.get("managed_agent_id")
    key, deferred = "session." + session_id, "stagger." + session_id
    if not idle_for_poll(
        controller, session, _ensure_dict_cache(controller, "_managed_inbox_live_observations"),
        check_queue=False,
    ):
        cache.pop(deferred, None)
        return
    now_mono = time.monotonic()
    session_goal_id = str(session["goal_id"])
    goal_fail_key = _failure_key("continuation.session", session_id)
    enrolled = session.get("continue_goal") is True
    resource = launch_resource(controller.store, session) if enrolled and launching else None
    deadline = cache.get(key, 0)
    if deadline > now_mono and (
        not enrolled or resource in launching
        or cache.get(goal_fail_key, 0) > now_mono or cache.get(deferred) != deadline
    ):
        return
    if controller.store.queued_turns(session_id):
        cache.pop(deferred, None)
        return
    continuation_only = poll_continuation_only(
        cache, key, deferred, now_mono, DEFAULT_MANAGED_POLL_INTERVAL_SECONDS, enrolled=enrolled,
        held=resource in launching, retry_at=cache.get(goal_fail_key, 0))
    if continuation_only is None:
        return
    service = ManagedSessionTurn(controller)
    from ..capabilities.native_chat.managed_worktree import admit_idle_request
    request = admit_idle_request(service, session_id, str(managed_agent_id))
    wctx = _WitnessCtx(controller, cache, failures, witnesses, now_mono, [session_id], session_goal_id)
    report_config = {} if continuation_only else native_goal_periodic_report_config(controller, session_goal_id)
    route_ref = "managed-session:" + session_id
    preset = report_config.get("profile_preset") if report_config.get("enabled") is True and report_config.get("route_ref") == route_ref else None
    if preset in {"session-task", "weekly-progress"}:
        is_task = preset == "session-task"
        slot_key = _failure_key("calendar.session" if is_task else "report.session", session_id)
        if not wctx.active(slot_key):
            from ..capabilities.native_chat.session_calendar_tasks import SessionCalendarTasks
            from ..capabilities.native_chat.steward_reports import ManagedSessionReports
            try:
                runner = SessionCalendarTasks(controller) if is_task else ManagedSessionReports(controller)
                accepted, created = runner.frontier(session_id)
                wctx.clear(slot_key)
                if created:
                    cache.pop(deferred, None)
                    changed.append(_coerce_dict(accepted))
                    return
            except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
                wctx.fail(slot_key, "A managed calendar task is unavailable; its original window and work are retained" if is_task else "A managed Session report is unavailable; its original window and other work are retained", exc, stage="managed_calendar" if is_task else "managed_report")
    elif preset == "blocker-digest" and not wctx.active(_failure_key("blocker_digest.session", session_id)):
        digest_key = _failure_key("blocker_digest.session", session_id)
        from ..capabilities.native_chat.managed_blocker_digest import ManagedSessionBlockerDigest
        try:
            delivered, mutated = ManagedSessionBlockerDigest(controller).deliver_due(session_id)
            wctx.clear(digest_key)
            if mutated:
                changed.append(_coerce_dict(delivered))
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
            wctx.fail(digest_key, "A managed blocker digest is unavailable; its original window and other work are retained", exc, stage="managed_blocker_digest")
    backed_off = enrolled and wctx.active(goal_fail_key)
    if enrolled and (backed_off or resource in launching):
        from ..capabilities.native_chat.managed_goal_continuation import record_deferred_check
        cache[deferred] = now_mono + DEFAULT_MANAGED_POLL_INTERVAL_SECONDS
        if not backed_off:
            record_deferred_check(controller, session_id)
    elif enrolled:
        from ..capabilities.native_chat.managed_goal_continuation import (
            advance_idle_session,
            continuation_status,
            record_check,
        )

        idle_streaks: dict[str, int] = _ensure_dict_cache(controller, "_steward_monitor_idle_streak")
        cache.pop(deferred, None)
        try:
            accepted = advance_idle_session(service, request["actor"], cancelled=cancelled)
            wctx.clear(goal_fail_key)
            if accepted is not None:
                idle_streaks.pop(session_id, None)
                launching.add(launch_resource(controller.store, session))
                record_check(controller, session_id, "submitted")
                changed.append(_coerce_dict(accepted))
                return
            status = continuation_status(controller, session)
            state = status.get("state")
            if state == "eligible":
                record_check(controller, session_id, "no_new_work")
                state = "no_new_work"
            if state == "scheduled" and isinstance(status.get("next_eligible_at_ms"), int):
                idle_streaks.pop(session_id, None)
                remaining_s = (status["next_eligible_at_ms"] / 1000.0) - clock_utc().timestamp()
                if remaining_s > DEFAULT_MANAGED_POLL_INTERVAL_SECONDS:
                    cache[key] = max(cache.get(key, 0.0), time.monotonic() + min(600.0, remaining_s))
            elif state in {"retained_wait", "no_new_work", "blocked", "waiting"}:
                streak = idle_streaks.get(session_id, 0) + 1
                idle_streaks[session_id] = streak
                backoff_s = min(300.0, DEFAULT_MANAGED_POLL_INTERVAL_SECONDS * (1 << min(3, streak - 1)))
                cache[key] = max(cache.get(key, 0.0), time.monotonic() + backoff_s)
        except ManagedContinuationPaused:
            # Preserve the owner's pause or subsequent resume without adding a failure backoff.
            pass
        except ChatTurnPreconditionFailed:
            # New owner activity won the Session lock. Discard this stale poll,
            # without recording an admission failure or delaying the next wake.
            return
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
            from ..hosts.errors import CodexChatAgentError

            if isinstance(exc, CodexChatAgentError) and exc.error_code == "model_auth_unavailable":
                # A restored account observer is rechecked on the normal idle interval.
                record_check(controller, session_id, "waiting", reason=exc.error_code)
                return
            if continuation_status(controller, session)["state"] != "workspace_required":
                record_check(controller, session_id, "admission_failed")
            wctx.fail(goal_fail_key, "The original employee could not continue its Goal", exc, stage="managed_continuation")
    if continuation_only:
        return
    watch_fail_key, watch_target_key = _failure_key("watch.session", session_id), "managed-session-watch." + session_id
    if wctx.active(watch_fail_key, target_key=watch_target_key):
        return
    try:
        rows = [StewardTodoRecord(row) for row in native_agent_todos(controller, request["actor"]) if row.get("target_key") == watch_target_key]
        if len(rows) != 1:
            if rows:
                raise ValueError("the original managed Session watch is ambiguous")
            wctx.clear(watch_fail_key)
            return
        todo = rows[0]
        if not monitor_todo_is_due(todo):
            wctx.clear(watch_fail_key)
            if session.get("continue_goal") is not True and todo.get("status") == "open" and todo.get("next_due_at") and not _any_session_failure_active(cache, session_id, now_mono):
                remaining = (_monitor_deadline(todo) - clock_utc()).total_seconds()
                cache[key] = time.monotonic() + min(60, max(0, remaining))
            return
        accepted, created = service.submit(
            session_id, agent_id=str(managed_agent_id), operation_id=monitor_turn_id(todo),
            todo_id=todo["todo_id"], monitor_deadline=todo["next_due_at"],
        )
        wctx.clear(watch_fail_key)
        if created:
            cache.pop(deferred, None)
            changed.append(_coerce_dict(accepted))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        wctx.fail(watch_fail_key, "A managed Session watch is unavailable; its original task and deadline are retained", exc, stage="managed_session_watch", target_key=watch_target_key)


def pump_managed_session_monitors(
    controller: StewardControllerProtocol, *, cancelled: Callable[[], bool] = lambda: False,
    now_utc: Callable[[], datetime] | None = None,
) -> list[dict[str, object]]:
    """Advance enrolled Goals and explicit session watches on the existing host."""
    from ..capabilities.native_chat.turn_release import session_owner
    from ..chat.runtime import ChatTurnAcceptanceUnavailableError

    changed: list[dict[str, object]] = []
    cache: dict[str, float] = _ensure_dict_cache(controller, "_steward_monitor_next_check")
    failures: dict[str, tuple[int, str]] = _ensure_dict_cache(controller, "_steward_monitor_failure_state")
    witnesses: dict[str, _WitnessRecord] = _ensure_dict_cache(controller, "_steward_monitor_failure_witnesses")
    sessions = list(controller.store.list_sessions())
    prioritize_deferred(sessions, cache)
    launching = launching_resources(controller.store, sessions, hold_seconds=2 * DEFAULT_MANAGED_POLL_INTERVAL_SECONDS)
    for session in sessions:
        if cancelled():
            break
        raw_session_id = session.get("session_id") if isinstance(session, Mapping) else None
        raw_goal_id = session.get("goal_id") if isinstance(session, Mapping) else None
        session_id = raw_session_id if isinstance(raw_session_id, str) else ""
        goal_id = raw_goal_id if isinstance(raw_goal_id, str) else ""
        admit_fail_key = _failure_key("session.admit", session_id) if session_id else ""
        session_throttle_key = f"session.{session_id}" if session_id else ""
        wctx = _WitnessCtx(controller, cache, failures, witnesses, time.monotonic(), [session_id] if session_id else [], goal_id)
        if wctx.active(admit_fail_key, throttle_key=session_throttle_key):
            continue
        try:
            if not session.get("managed_agent_id"):
                continue
            # A draining peer still owns live Inbox delivery and recovery.
            # Defer only its Session, before recording any admission evidence.
            with session_owner(controller, session_id):
                _process_managed_session(
                    controller, session, launching=launching,
                    cache=cache, failures=failures, witnesses=witnesses,
                    changed=changed, cancelled=cancelled, now_utc=now_utc,
                )
            wctx.clear(admit_fail_key)
        except ChatTurnAcceptanceUnavailableError:
            reconcile_draining_peer_inbox(
                controller,
                session,
                _ensure_dict_cache(controller, "_managed_inbox_live_observations"),
            )
            continue
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
            if session_id and session.get("continue_goal") is True:
                from ..capabilities.native_chat.managed_goal_continuation import record_check
                record_check(controller, session_id, "admission_failed")
            wctx.fail(admit_fail_key, "A managed Session watch is unavailable; its original task and deadline are retained", exc, stage="managed_session_admit", throttle_key=session_throttle_key)
    return changed
