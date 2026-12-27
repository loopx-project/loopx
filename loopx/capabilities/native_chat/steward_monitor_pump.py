"""Idle-pump dispatch loop for Steward portfolio watches (delegating Managed LoopX scheduling)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
import logging
import time
from typing import Protocol

from ...managed_runtime.scheduler import (
    DEFAULT_MANAGED_POLL_INTERVAL_SECONDS,
    _process_managed_session as _process_managed_session,
    pump_managed_session_monitors as pump_managed_session_monitors,
    wake_managed_continuation as wake_managed_continuation,
)
from .pump_witness import (
    _MAX_FAILURE_BACKOFF_SECONDS as _MAX_FAILURE_BACKOFF_SECONDS,
    _WitnessCtx,
    _WitnessRecord,
    _any_session_failure_active as _any_session_failure_active,
    _collect_session_turn_targets as _collect_session_turn_targets,
    _ensure_dict_cache,
    _exception_diagnostics as _exception_diagnostics,
    _failure_active as _failure_active,
    _failure_key,
    _monitor_deadline,
    _record_failure as _record_failure,
    _record_session_failure as _record_session_failure,
    _registry_goal_witness_token as _registry_goal_witness_token,
    _session_storage_witness as _session_storage_witness,
    _witness_backoff_active as _witness_backoff_active,
    clear_steward_monitor_check_hints as clear_steward_monitor_check_hints,
)
from .steward_commands import native_goal_periodic_report_config
from .steward_managed_mode import StewardManagedMode
from .steward_monitor_turns import (
    FOLLOWUP_TARGET_PREFIX,
    StewardControllerProtocol,
    StewardMonitorProtocol,
    StewardTodoRecord,
    _coerce_dict,
    monitor_turn_id,
    resolve_advancement_turn_id,
    steward_background_session_id,
)

_LOG = logging.getLogger(__name__)
_DEFAULT_POLL_INTERVAL_SECONDS = DEFAULT_MANAGED_POLL_INTERVAL_SECONDS


class _BindingsReaderProtocol(Protocol):
    def read(self) -> Mapping[str, object]: ...


def _schedule_soonest_monitor_backoff(
    cache: dict[str, float], binding_id: str, todos: Sequence[StewardTodoRecord]
) -> None:
    all_monitors = [
        row for row in todos
        if row.get("task_class") == "continuous_monitor" and row.get("status") == "open"
        and isinstance(row.get("target_key"), str)
        and not row["target_key"].startswith("managed-session-watch.")
        and not row["target_key"].startswith(FOLLOWUP_TARGET_PREFIX) and row.get("next_due_at")
    ]
    if not all_monitors:
        return
    soonest = min(_monitor_deadline(row) for row in all_monitors)
    remaining = (soonest - datetime.now(timezone.utc)).total_seconds()
    if remaining > 0:
        cache[binding_id] = time.monotonic() + min(60, remaining)


def _process_steward_binding(
    controller: StewardControllerProtocol,
    service: StewardMonitorProtocol,
    binding: Mapping[str, object],
    *,
    cache: dict[str, float],
    failures: dict[str, tuple[int, str]],
    witnesses: dict[str, _WitnessRecord],
    fg_checked: dict[str, bool],
    changed: list[dict[str, object]],
) -> None:
    from .steward_turn import StewardTurnHost

    actor_raw = binding.get("managed_actor")
    if binding.get("enabled") is not True or not isinstance(actor_raw, Mapping):
        return
    actor = _coerce_dict(actor_raw)
    session_id = str(actor["session_id"])
    parent_session = controller.store.load_session(session_id)
    if parent_session is None:
        raise ValueError("bound steward session unavailable")
    if parent_session.get("status") == "closed":
        return
    active_fg_id = parent_session.get("active_turn_id")
    queued_fg = controller.store.queued_turns(session_id, strict=True)
    human_idle = not active_fg_id and not queued_fg
    active_fg_turn = (
        controller.store.load_turn(session_id, str(active_fg_id))
        if active_fg_id
        else None
    )
    fg_native_active = bool(
        (isinstance(active_fg_turn, Mapping) and active_fg_turn.get("origin") == "native_loopx")
        or any(isinstance(row, Mapping) and row.get("origin") == "native_loopx" for row in queued_fg)
    )
    binding_id = str(binding["binding_id"])
    bg_session_id = StewardTurnHost.background_session_id(binding_id)
    bg_session = controller.store.load_session(bg_session_id)
    recover_fn = getattr(controller, "recover_exited_turn", None)
    if bg_session is not None and bg_session.get("active_turn_id") and callable(recover_fn):
        recover_fn(bg_session_id)
        bg_session = controller.store.load_session(bg_session_id)
    if (not fg_native_active and bg_session is not None and bg_session.get("status") == "busy"
            and bg_session.get("active_turn_id") and bg_session.get("steward_background_context")):
        resumed = StewardTurnHost(controller).resume_queued_watch(binding, bg_session)
        if resumed is not None:
            changed.append(resumed)
    if bg_session is not None and bg_session.get("status") == "closed":
        bg_idle = False
        bg_active = False
    else:
        bg_active = bool(bg_session is not None and (bg_session.get("active_turn_id") or controller.store.queued_turns(bg_session_id, strict=True)))
        bg_idle = not bg_active
    # Background monitor polls and foreground native turns share the same
    # steward Goal's runs/ ledger; serialize them against each other while
    # keeping human conversations parallel with steward.background.
    fg_can_dispatch = human_idle and not bg_active
    bg_can_dispatch = bg_idle and not fg_native_active
    if not fg_can_dispatch and not bg_can_dispatch:
        if human_idle and binding_id in cache:
            fg_checked[binding_id] = False
        return
    now_mono = time.monotonic()
    bypass_fg_throttle = (
        fg_can_dispatch and binding_id in cache and fg_checked.get(binding_id) is False
    )
    if not bypass_fg_throttle and cache.get(binding_id, 0) > now_mono:
        return
    # An ephemeral wake hint only, never authority. Configuration clears it immediately;
    # external edits are observed within a minute. Every dispatch rechecks native state.
    cache[binding_id] = now_mono + _DEFAULT_POLL_INTERVAL_SECONDS
    fg_checked[binding_id] = fg_can_dispatch
    goal_id = str(actor["goal_id"])
    bindings_reader = getattr(getattr(controller, "project_contexts", None), "conversation_bindings", None)
    if StewardManagedMode(controller, bindings_reader).heal_disconnected_goal(binding_id, binding=binding):
        clear_steward_monitor_check_hints(controller, binding_id)
        cache[binding_id] = now_mono + _DEFAULT_POLL_INTERVAL_SECONDS
    wctx = _WitnessCtx(controller, cache, failures, witnesses, now_mono, [session_id, bg_session_id], goal_id, binding)
    # The existing pump also observes the optional report frontier without adding timers.
    if fg_can_dispatch:
        report_config = native_goal_periodic_report_config(controller, goal_id)
        report_fail_key = _failure_key("report", binding_id)
        if report_config.get("enabled") is True and report_config.get("profile_preset") == "portfolio-progress" and not wctx.active(report_fail_key):
            from .steward_reports import StewardReports

            try:
                accepted, created = StewardReports(controller).frontier(_coerce_dict(binding))
                wctx.clear(report_fail_key)
                if created:
                    changed.append(_coerce_dict(accepted))
                    if bg_idle:
                        cache.pop(binding_id, None)
                    return
            except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
                wctx.fail(report_fail_key, "An original steward report is unavailable; its window and other work are retained", exc, stage="steward_report")
    todos = service.todos(actor)
    if bg_can_dispatch:
        for todo in service.due_monitors(actor, todos=todos):
            todo_id_str, target_key_str = str(todo["todo_id"]), str(todo.get("target_key") or "")
            monitor_fail_key = _failure_key("monitor", binding_id, todo_id_str)
            if wctx.active(monitor_fail_key, todo_id=todo_id_str, target_key=target_key_str):
                continue
            try:
                accepted, created = StewardTurnHost(controller).submit(
                    binding_id, turn_instance_id=monitor_turn_id(todo), todo_id=todo["todo_id"],
                    work_kind="monitor", monitor_deadline=todo["next_due_at"],
                )
            except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
                wctx.fail(monitor_fail_key, "A native steward monitor is unavailable; original work retained", exc, stage="steward_monitor", todo_id=todo_id_str, target_key=target_key_str)
                continue
            wctx.clear(monitor_fail_key)
            if created:
                changed.append(_coerce_dict(accepted))
            if created or (isinstance(accepted, dict) and accepted.get("status") in {"queued", "running"}):
                if fg_can_dispatch:
                    fg_checked[binding_id] = False
                return
    if fg_can_dispatch:
        for adv in service.runnable_advancement_todos(actor, todos=todos):
            turn_id_token = resolve_advancement_turn_id(controller.store, actor, adv, controller=controller)
            if turn_id_token is None:
                continue
            adv_todo_id = str(adv["todo_id"])
            adv_fail_key = _failure_key("advancement", binding_id, adv_todo_id)
            if wctx.active(adv_fail_key, todo_id=adv_todo_id):
                continue
            try:
                accepted, created = StewardTurnHost(controller).submit(
                    binding_id, turn_instance_id=turn_id_token, todo_id=adv["todo_id"], work_kind="native_turn",
                )
            except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
                wctx.fail(adv_fail_key, "A native steward monitor is unavailable; original work retained", exc, stage="steward_advancement", todo_id=adv_todo_id)
                continue
            wctx.clear(adv_fail_key)
            if created:
                changed.append(_coerce_dict(accepted))
            return
    _schedule_soonest_monitor_backoff(cache, binding_id, todos)


def pump_steward_monitors(
    controller: StewardControllerProtocol, *, cancelled: Callable[[], bool] = lambda: False,
) -> list[dict[str, object]]:
    """One cheap frontier check in the existing host; never consume messages."""
    from ...chat.runtime import ChatTurnAcceptanceUnavailableError
    if controller.closed.is_set() or cancelled():
        return []
    changed = pump_managed_session_monitors(
        controller, cancelled=cancelled, now_utc=lambda: datetime.now(timezone.utc),
    )
    try:
        bindings: _BindingsReaderProtocol | None = getattr(
            getattr(controller, "project_contexts", None), "conversation_bindings", None
        )
        binding_rows = bindings.read().get("bindings") if bindings is not None else []
        if not binding_rows or not isinstance(binding_rows, Sequence) or isinstance(binding_rows, (str, bytes)):
            return changed
        from .steward_monitor import StewardMonitor
        service = StewardMonitor(controller)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        _LOG.warning("Steward bindings unavailable (%s); retaining watches", type(exc).__name__)
        return changed
    cache: dict[str, float] = _ensure_dict_cache(controller, "_steward_monitor_next_check")
    failures: dict[str, tuple[int, str]] = _ensure_dict_cache(controller, "_steward_monitor_failure_state")
    witnesses: dict[str, _WitnessRecord] = _ensure_dict_cache(controller, "_steward_monitor_failure_witnesses")
    fg_checked: dict[str, bool] = _ensure_dict_cache(controller, "_steward_monitor_fg_idle_checked")
    for binding in binding_rows:
        if cancelled():
            break
        if not isinstance(binding, Mapping):
            continue
        raw_binding_id = binding.get("binding_id")
        throttle_key = raw_binding_id if isinstance(raw_binding_id, str) else ""
        binding_fail_key = _failure_key("binding", throttle_key) if throttle_key else ""
        actor = binding.get("managed_actor")
        session_ids = [str(actor.get("session_id") or ""), steward_background_session_id(throttle_key)] if isinstance(actor, Mapping) and throttle_key else []
        goal_id = str(actor.get("goal_id") or "") if isinstance(actor, Mapping) else ""
        wctx = _WitnessCtx(controller, cache, failures, witnesses, time.monotonic(), session_ids, goal_id, binding)
        if wctx.active(binding_fail_key, throttle_key=throttle_key):
            continue
        try:
            _process_steward_binding(controller, service, binding, cache=cache, failures=failures, witnesses=witnesses, fg_checked=fg_checked, changed=changed)
            wctx.clear(binding_fail_key)
        except ChatTurnAcceptanceUnavailableError:
            continue
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
            # One unreadable conversation or unavailable provider must not starve other monitors.
            wctx.fail(binding_fail_key, "A native steward monitor is unavailable; original work retained", exc, stage="steward_binding", throttle_key=throttle_key)
    return changed
