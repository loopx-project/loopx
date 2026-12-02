"""The existing same-Session FIFO, preparation and recovery consumer."""
from collections.abc import Iterator
from contextlib import contextmanager
import os
from pathlib import Path
from typing import Any
import threading

from ...chat_store import CHAT_SESSION_MODE_ATTACHED, TERMINAL_TURN_STATES, scheduled_task_completion_request

STEWARD_MAX_CONCURRENT_LANES_DEFAULT = 4


def _resolve_steward_max_concurrent_lanes(controller: Any) -> int:
    configured = getattr(controller, "max_steward_concurrent_lanes", None)
    if isinstance(configured, int) and not isinstance(configured, bool) and 1 <= configured <= 32:
        return configured
    raw_env = os.environ.get("LOOPX_STEWARD_MAX_CONCURRENT_LANES", "").strip()
    if raw_env.isdigit():
        parsed = int(raw_env)
        if 1 <= parsed <= 32:
            return parsed
    return STEWARD_MAX_CONCURRENT_LANES_DEFAULT


def _steward_lane_semaphore(controller: Any) -> tuple[threading.BoundedSemaphore, int]:
    limit = _resolve_steward_max_concurrent_lanes(controller)
    with controller.lock:
        current = getattr(controller, "_steward_lane_semaphore_state", None)
        if current is None or current[1] != limit:
            current = (threading.BoundedSemaphore(limit), limit)
            controller._steward_lane_semaphore_state = current
        return current


@contextmanager
def _acquire_steward_lane_slot(controller: Any, session: dict[str, Any] | None, turn: dict[str, Any] | None) -> Iterator[None]:
    """Bound concurrent active upstream model Turns across Steward Topic Lanes."""
    channel_id = str((session or {}).get("channel_id") or "")
    if (
        not session
        or not isinstance(session.get("steward_context"), dict)
        or not channel_id.startswith("manager.external.native.")
        or _is_observation_only_monitor_turn(turn)
    ):
        yield
        return
    semaphore, _ = _steward_lane_semaphore(controller)
    acquired = False
    while not controller.closed.is_set():
        if semaphore.acquire(timeout=0.05):
            acquired = True
            break
    if not acquired:
        raise RuntimeError("chat runtime closed before steward lane slot acquisition")
    try:
        yield
    finally:
        semaphore.release()


def _is_observation_only_monitor_turn(turn: dict[str, Any] | None) -> bool:
    """Return True only for native no-model monitor turns."""
    if not isinstance(turn, dict) or turn.get("loopx_execution") is not True:
        return False
    request = turn.get("loopx_request")
    return isinstance(request, dict) and request.get("work_kind") == "monitor"


def drain_session_queue(controller: Any, *, session_id: str, work_dir: Path, objective: str) -> None:
    wakeup = threading.Event()
    with controller.turn_release_wakeup(wakeup):
        _drain_session_queue_events(controller, session_id=session_id, work_dir=work_dir,
            objective=objective, wakeup=wakeup)


def _drain_session_queue_events(controller: Any, *, session_id: str, work_dir: Path,
                                objective: str, wakeup: threading.Event) -> None:
    try:
        while not controller.closed.is_set():
            # Register and clear before reading durable state. A signal
            # during this read remains visible when a pending request waits.
            wakeup.clear()
            session = controller.store.load_session(session_id)
            if (
                controller.closed.is_set()
                or session is None
                or session.get("status") == "closed"
                or session.get("session_mode") == CHAT_SESSION_MODE_ATTACHED
            ):
                return
            turn = None
            active_turn_id = str(session.get("active_turn_id") or "")
            if active_turn_id:
                try:
                    controller.recover_exited_turn(session_id, active_turn_id)
                except OSError:
                    # Storage can still be unavailable. Retry only the
                    # non-executing lifecycle repair, never the old input.
                    controller.closed.wait(0.25)
                    continue
                active = controller.store.load_turn(session_id, active_turn_id)
                if active and scheduled_task_completion_request(active) is not None:
                    # The managed pump can release this reservation without opening a Host.
                    wakeup.wait()
                    continue
                if active and isinstance((active.get("loopx_request") or {}).get("creation_request"), dict):
                    if active.get("status") == "queued":
                        from .creation_queue import consume_creation_request
                        try:
                            pending = consume_creation_request(controller, session_id)
                        except (OSError, ValueError, RuntimeError):
                            pending = True
                        if not pending:
                            # The native worker can terminalize after this
                            # queue cached its queued state. Reconcile the
                            # current FIFO instead of retiring with ordinary
                            # messages stranded behind the released operation.
                            current = controller.store.load_session(session_id)
                            latest = controller.store.load_turn(session_id, active_turn_id)
                            if current is None:
                                return
                            if (current.get("active_turn_id") != active_turn_id
                                    or latest and latest.get("status") in TERMINAL_TURN_STATES):
                                continue
                            # A still-active unknown operation grants no
                            # dispatch. Keep its worker until a state signal.
                            wakeup.wait()
                            continue
                    if active.get("status") not in TERMINAL_TURN_STATES:
                        # An admitted or unknown native operation retains
                        # its original worker/result; never restore it as an
                        # ordinary queued message or start another model.
                        wakeup.wait()
                        continue
                if (active and active.get("status") == "queued" and "_acceptance" not in active
                        and active.get("started_at") is None and active.get("upstream_turn_id") is None
                        and active.get("delta_count") == 0):
                    # A crash can leave the queue claim before native
                    # dispatch. Keep that exact claim and pass through the
                    # normal preparation and execution fences below.
                    turn = active
                else:
                    with controller.lock:
                        attached = controller.adapters.get(session_id)
                        live_worker = controller._has_live_turn_worker(session, active)
                    if not live_worker and not _is_observation_only_monitor_turn(active):
                        if attached is None or not attached.healthcheck():
                            try:
                                controller._ensure_adapter(
                                    session,
                                    work_dir=work_dir,
                                    objective=objective,
                                )
                            except Exception as exc:
                                controller._fail_queue_preparation(session_id, active_turn_id, exc)
                            else:
                                continue
                    active = controller.store.load_turn(session_id, active_turn_id)
                    if active and active.get("status") not in TERMINAL_TURN_STATES:
                        controller.closed.wait(0.05)
                        continue
                    controller.store.release_active_turn(session_id, active_turn_id)
            refreshed = controller.store.load_session(session_id)
            if refreshed is None:
                return
            with controller.lock:
                controller.session_queue_wakeups.discard(session_id)
            if turn is None:
                turn = controller.store.claim_next_queued_turn(session_id)
            if turn is None:
                from .creation_queue import consume_creation_request
                try:
                    pending = consume_creation_request(controller, session_id)
                except (OSError, ValueError, RuntimeError):
                    pending = True
                if pending:
                    # The request lives in its creation receipt. Existing
                    # action/Turn signals and startup discovery re-read it;
                    # pending checks do not create a failed native Turn.
                    wakeup.wait()
                    continue
                with controller.lock:
                    if session_id in controller.session_queue_wakeups:
                        continue
                    worker = controller.session_queue_threads.get(session_id)
                    if worker is threading.current_thread():
                        controller.session_queue_workers.discard(session_id)
                        controller.session_queue_threads.pop(session_id, None)
                return
            turn_id = str(turn["turn_id"])
            try:
                if turn.get("origin") == "peer" or "collaboration_request" in turn:
                    from .conversation_bindings import OriginalConversationRequests
                    OriginalConversationRequests(controller).validate_turn(session_id, turn)
                # An empty queue needs no provider preparation. Claim real
                # work first, keeping the existing enqueue/retirement fence
                # above and the Turn's execution/stop checks below.
                current = controller.store.load_session(session_id)
                if current is None or current.get("active_turn_id") != turn_id:
                    return
                if _is_observation_only_monitor_turn(turn):
                    from .steward_monitor import StewardObservationAdapter

                    adapter: Any = StewardObservationAdapter(current.get("upstream_thread_id"))
                else:
                    adapter = controller._ensure_adapter(
                        current,
                        work_dir=work_dir,
                        objective=objective,
                    )
                if (controller.store.load_session(session_id) or {}).get("active_turn_id") != turn_id:
                    return
            except Exception as exc:
                # The claimed request still owns a terminal outcome when
                # workspace preparation or adapter restoration fails.
                controller._fail_queue_preparation(session_id, turn_id, exc)
                continue
            done_event = threading.Event()
            with controller.lock:
                controller.turn_done_events[(session_id, turn_id)] = done_event
            try:
                with _acquire_steward_lane_slot(controller, current, turn):
                    controller._run_turn(
                        session_id=session_id,
                        turn_id=turn_id,
                        message=str(turn.get("message") or ""),
                        attachments=turn.get("attachments") or [],
                        adapter=adapter,
                        done_event=done_event,
                    )
            except RuntimeError as exc:
                if str(exc) == "chat runtime closed before steward lane slot acquisition":
                    controller._release_done_event((session_id, turn_id), done_event, drop_event=True)
                    return
                raise
            except OSError:
                # _run_turn has released its execution fence/done event.
                # A failed error checkpoint must not kill this queue worker;
                # the next iteration reconciles the original durable state.
                controller.closed.wait(0.25)
    finally:
        with controller.lock:
            worker = controller.session_queue_threads.get(session_id)
            if worker is threading.current_thread():
                controller.session_queue_workers.discard(session_id)
                controller.session_queue_threads.pop(session_id, None)
                controller.session_queue_wakeups.discard(session_id)
