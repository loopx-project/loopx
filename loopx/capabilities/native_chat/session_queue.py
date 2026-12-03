"""The existing same-Session FIFO, preparation and recovery consumer."""
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
import os
from pathlib import Path
from typing import Any, Literal
import threading

from ...chat_store import CHAT_SESSION_MODE_ATTACHED, TERMINAL_TURN_STATES, scheduled_task_completion_request

STEWARD_MAX_CONCURRENT_LANES_DEFAULT = 12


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


class _StewardLaneWaitAborted(Exception):
    """Signal that a waiting Steward Topic Lane was closed or cancelled."""

    def __init__(self, reason: Literal["closed", "cancelled"]) -> None:
        super().__init__(reason)
        self.reason: Literal["closed", "cancelled"] = reason


class _StewardLaneLimiter:
    """FIFO concurrency gate for active upstream Steward Topic Lanes."""

    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._waiters: deque[int] = deque()
        self._next_ticket = 0
        self._active_count = 0

    def notify_all(self) -> None:
        """Wake queued Steward Topic Lanes after limit or cancellation changes."""
        with self._condition:
            self._condition.notify_all()

    def acquire(
        self,
        controller: Any,
        *,
        is_cancelled: Callable[[], bool],
    ) -> Literal["acquired", "closed", "cancelled"]:
        """Wait in FIFO order for an active lane slot unless closed or cancelled."""
        with self._condition:
            ticket = self._next_ticket
            self._next_ticket += 1
            self._waiters.append(ticket)
            acquired = False
            try:
                while True:
                    if controller.closed.is_set():
                        return "closed"
                    if is_cancelled():
                        return "cancelled"
                    limit = _resolve_steward_max_concurrent_lanes(controller)
                    if self._waiters and self._waiters[0] == ticket and self._active_count < limit:
                        self._waiters.popleft()
                        self._active_count += 1
                        acquired = True
                        if self._waiters and self._active_count < limit:
                            self._condition.notify_all()
                        return "acquired"
                    self._condition.wait(timeout=0.5)
            finally:
                if not acquired:
                    try:
                        self._waiters.remove(ticket)
                    except ValueError:
                        pass
                    self._condition.notify_all()

    def release(self) -> None:
        """Release one active lane slot and wake waiting lanes."""
        with self._condition:
            if self._active_count > 0:
                self._active_count -= 1
            self._condition.notify_all()


def _steward_lane_limiter(controller: Any) -> _StewardLaneLimiter:
    with controller.lock:
        limiter = getattr(controller, "_steward_lane_limiter", None)
        if not isinstance(limiter, _StewardLaneLimiter):
            limiter = _StewardLaneLimiter()
            controller._steward_lane_limiter = limiter
        return limiter


def notify_steward_lane_waiters(controller: Any) -> None:
    """Wake any Steward Topic Lanes blocked waiting for an execution slot."""
    limiter = getattr(controller, "_steward_lane_limiter", None)
    if isinstance(limiter, _StewardLaneLimiter):
        limiter.notify_all()


def _turn_cancelled(controller: Any, session_id: str, turn_id: str) -> bool:
    with controller.lock:
        return (session_id, turn_id) in getattr(controller, "cancelled_turns", ())


@contextmanager
def _acquire_steward_lane_slot(
    controller: Any,
    session: dict[str, Any] | None,
    turn: dict[str, Any] | None,
    *,
    session_id: str = "",
    turn_id: str = "",
) -> Iterator[None]:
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
    limiter = _steward_lane_limiter(controller)
    outcome = limiter.acquire(
        controller,
        is_cancelled=lambda: _turn_cancelled(controller, session_id, turn_id),
    )
    if outcome != "acquired":
        raise _StewardLaneWaitAborted(outcome)
    try:
        yield
    finally:
        limiter.release()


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
                    if (
                        active
                        and active.get("status") == "interrupting"
                        and active.get("started_at") is None
                        and active.get("upstream_turn_id") is None
                        and _turn_cancelled(controller, session_id, active_turn_id)
                    ):
                        controller.closed.wait(0.02)
                        continue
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
            except Exception as exc:
                # The claimed request still owns a terminal outcome when
                # workspace/collaboration validation fails.
                controller._fail_queue_preparation(session_id, turn_id, exc)
                continue
            done_event = threading.Event()
            with controller.lock:
                controller.turn_done_events[(session_id, turn_id)] = done_event
            try:
                with _acquire_steward_lane_slot(
                    controller,
                    current,
                    turn,
                    session_id=session_id,
                    turn_id=turn_id,
                ):
                    current = controller.store.load_session(session_id)
                    if current is None or current.get("active_turn_id") != turn_id:
                        controller._release_done_event((session_id, turn_id), done_event, drop_event=True)
                        return
                    latest_turn = controller.store.load_turn(session_id, turn_id)
                    if (
                        _turn_cancelled(controller, session_id, turn_id)
                        or latest_turn is None
                        or latest_turn.get("status") != "queued"
                    ):
                        controller._release_done_event((session_id, turn_id), done_event, drop_event=True)
                        continue
                    try:
                        if _is_observation_only_monitor_turn(turn):
                            from .steward_monitor import StewardObservationAdapter

                            adapter: Any = StewardObservationAdapter(current.get("upstream_thread_id"))
                        else:
                            adapter = controller._ensure_adapter(
                                current,
                                work_dir=work_dir,
                                objective=objective,
                            )
                    except Exception as exc:
                        try:
                            controller._fail_queue_preparation(session_id, turn_id, exc)
                        finally:
                            controller._release_done_event((session_id, turn_id), done_event, drop_event=True)
                        continue
                    if (controller.store.load_session(session_id) or {}).get("active_turn_id") != turn_id:
                        controller._release_done_event((session_id, turn_id), done_event, drop_event=True)
                        return
                    controller._run_turn(
                        session_id=session_id,
                        turn_id=turn_id,
                        message=str(turn.get("message") or ""),
                        attachments=turn.get("attachments") or [],
                        adapter=adapter,
                        done_event=done_event,
                    )
            except _StewardLaneWaitAborted as aborted:
                controller._release_done_event((session_id, turn_id), done_event, drop_event=True)
                if aborted.reason == "closed":
                    return
                continue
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
