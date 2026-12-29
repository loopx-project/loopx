"""The existing same-Session FIFO, preparation and recovery consumer."""
from collections import deque
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass
import logging
import math
import os
from pathlib import Path
from typing import Any, Literal
import threading

from ...chat.store import CHAT_SESSION_MODE_ATTACHED, TERMINAL_TURN_STATES, scheduled_task_completion_request
from ...control_plane.runtime.effect_client_errors import EffectRuntimeResponseAmbiguous

STEWARD_MAX_CONCURRENT_LANES_DEFAULT = 12
STEWARD_FAST_LANE_RESERVED_DEFAULT = 4

LaneClass = Literal["fast", "slow"]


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


def _resolve_steward_fast_lane_reserved_slots(controller: Any, limit: int) -> int:
    if limit <= 1:
        return 0
    max_reservable = limit - 1
    configured = getattr(controller, "steward_fast_lane_reserved_slots", None)
    if isinstance(configured, int) and not isinstance(configured, bool) and configured >= 0:
        return min(configured, max_reservable)
    raw_env = os.environ.get("LOOPX_STEWARD_FAST_LANE_RESERVED_SLOTS", "").strip()
    if raw_env.isdigit():
        return min(int(raw_env), max_reservable)
    return min(STEWARD_FAST_LANE_RESERVED_DEFAULT, max_reservable, max(1, limit // 3))


def _resolve_steward_foreground_soft_timeout_sec(controller: Any) -> float | None:
    configured = getattr(controller, "steward_foreground_soft_timeout_sec", None)
    if configured is not None:
        if isinstance(configured, bool) or not isinstance(configured, (int, float)):
            return None
        val = float(configured)
        return val if math.isfinite(val) and val > 0 else None
    raw_env = os.environ.get("LOOPX_STEWARD_FOREGROUND_SOFT_TIMEOUT_SECONDS", "").strip()
    if raw_env:
        try:
            val = float(raw_env)
        except ValueError:
            return None
        return val if math.isfinite(val) and val > 0 else None
    return None


@dataclass(slots=True)
class _StewardSlotLease:
    """Single-use ownership handle for an acquired Steward lane concurrency slot."""

    ticket: int
    lane: LaneClass
    released: bool = False
    handed_off: bool = False


class _StewardLaneWaitAborted(Exception):
    """Signal that a waiting Steward Topic Lane was closed or cancelled."""

    def __init__(self, reason: Literal["closed", "cancelled"]) -> None:
        super().__init__(reason)
        self.reason: Literal["closed", "cancelled"] = reason


class _StewardLaneLimiter:
    """FIFO fast/slow-isolated concurrency gate for active upstream Steward lanes."""

    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._waiters: deque[int] = deque()
        self._waiter_lanes: dict[int, LaneClass] = {}
        self._next_ticket = 0
        self._active_count = 0
        self._fast_active = 0
        self._slow_active = 0

    def notify_all(self) -> None:
        """Wake queued Steward Topic Lanes after limit or cancellation changes."""
        with self._condition:
            self._condition.notify_all()

    def _slot_available_locked(self, lane: LaneClass, limit: int, reserved_fast: int) -> bool:
        if self._active_count >= limit:
            return False
        if lane == "fast":
            return True
        slow_limit = max(0, limit - reserved_fast)
        return self._slow_active < slow_limit

    def _can_acquire_locked(self, ticket: int, lane: LaneClass, limit: int, reserved_fast: int) -> bool:
        if not self._slot_available_locked(lane, limit, reserved_fast):
            return False
        # Strict FIFO across all waiters whose lane currently has runnable capacity.
        # Blocked slow waiters cannot starve an eligible fast interactive waiter behind them.
        for queued_ticket in self._waiters:
            if queued_ticket == ticket:
                return True
            queued_lane = self._waiter_lanes.get(queued_ticket, "fast")
            if self._slot_available_locked(queued_lane, limit, reserved_fast):
                return False
        return False

    def _decrement_active_locked(self, lane: LaneClass) -> None:
        if self._active_count > 0:
            self._active_count -= 1
        if lane == "fast":
            if self._fast_active > 0:
                self._fast_active -= 1
        elif self._slow_active > 0:
            self._slow_active -= 1

    def acquire(
        self,
        controller: Any,
        *,
        lane: LaneClass = "fast",
        is_cancelled: Callable[[], bool],
    ) -> _StewardSlotLease:
        """Wait in FIFO order for a lane slot unless closed or cancelled."""
        with self._condition:
            ticket = self._next_ticket
            self._next_ticket += 1
            self._waiters.append(ticket)
            self._waiter_lanes[ticket] = lane
            acquired = False
            try:
                while True:
                    if controller.closed.is_set():
                        raise _StewardLaneWaitAborted("closed")
                    if is_cancelled():
                        raise _StewardLaneWaitAborted("cancelled")
                    limit = _resolve_steward_max_concurrent_lanes(controller)
                    reserved_fast = _resolve_steward_fast_lane_reserved_slots(controller, limit)
                    if self._can_acquire_locked(ticket, lane, limit, reserved_fast):
                        self._waiters.remove(ticket)
                        self._waiter_lanes.pop(ticket, None)
                        self._active_count += 1
                        if lane == "fast":
                            self._fast_active += 1
                        else:
                            self._slow_active += 1
                        acquired = True
                        if self._waiters and self._active_count < limit:
                            self._condition.notify_all()
                        return _StewardSlotLease(ticket=ticket, lane=lane)
                    self._condition.wait(timeout=0.5)
            finally:
                if not acquired:
                    try:
                        self._waiters.remove(ticket)
                    except ValueError:
                        pass
                    self._waiter_lanes.pop(ticket, None)
                    self._condition.notify_all()

    def release(self, lease: _StewardSlotLease | None = None) -> None:
        """Release one active lane slot idempotently and wake waiting lanes."""
        with self._condition:
            if lease is None:
                if self._active_count > 0:
                    self._active_count -= 1
                self._condition.notify_all()
                return
            if lease.released:
                return
            lease.released = True
            self._decrement_active_locked(lease.lane)
            self._condition.notify_all()

    def handoff(self, lease: _StewardSlotLease) -> bool:
        """Release a soft-timed-out foreground slot once so waiting lanes proceed."""
        with self._condition:
            if lease.released:
                return False
            lease.released = True
            lease.handed_off = True
            self._decrement_active_locked(lease.lane)
            self._condition.notify_all()
            return True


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


def _classify_steward_turn_lane(
    session: Mapping[str, Any] | None,
    turn: Mapping[str, Any] | None,
) -> LaneClass:
    """Classify a Steward turn into 'fast' (interactive foreground) or 'slow' (heavy/background)."""
    if isinstance(session, Mapping) and isinstance(session.get("steward_background_context"), Mapping):
        return "slow"
    if not isinstance(turn, Mapping):
        return "fast"
    explicit = turn.get("lane_class")
    if explicit in ("fast", "slow"):
        return explicit
    request = turn.get("loopx_request")
    if isinstance(request, Mapping):
        req_lane = request.get("lane_class")
        if req_lane in ("fast", "slow"):
            return req_lane
        if request.get("work_kind") in {"report", "native_turn", "scheduled_task"}:
            return "slow"
    if turn.get("loopx_execution") is True:
        return "slow"
    if turn.get("origin") in {"native_loopx", "peer", "scheduler", "background"}:
        return "slow"
    return "fast"


def _emit_foreground_soft_timeout_handoff(
    controller: Any,
    *,
    session_id: str,
    turn_id: str,
    lane: LaneClass,
    soft_timeout_sec: float,
) -> None:
    payload = {
        "lane": lane,
        "soft_timeout_sec": soft_timeout_sec,
        "slot_released": True,
    }
    with controller.lock:
        event_buffer = getattr(controller, "turn_event_buffers", {}).get((session_id, turn_id))
    store = getattr(controller, "store", None)
    if event_buffer is not None:
        try:
            event_buffer.emit("turn.soft_timeout_handoff", payload)
            if store is not None:
                store.flush_events(session_id, turn_id)
        except Exception:
            logging.getLogger(__name__).debug(
                "Failed emitting turn.soft_timeout_handoff event", exc_info=True
            )
    elif store is not None:
        try:
            store.append_event(
                session_id,
                turn_id,
                kind="turn.soft_timeout_handoff",
                payload=payload,
            )
        except Exception:
            logging.getLogger(__name__).debug(
                "Failed appending turn.soft_timeout_handoff event", exc_info=True
            )
    hook = getattr(controller, "steward_foreground_soft_timeout_hook", None)
    if callable(hook):
        try:
            hook(
                session_id=session_id,
                turn_id=turn_id,
                lane=lane,
                soft_timeout_sec=soft_timeout_sec,
            )
        except Exception:
            logging.getLogger(__name__).warning(
                "Steward foreground soft-timeout hook failed: session=%s turn=%s",
                session_id,
                turn_id,
                exc_info=True,
            )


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
    has_steward_ctx = isinstance(
        (session or {}).get("steward_context") or (session or {}).get("steward_background_context"),
        Mapping,
    )
    if (
        not session
        or not has_steward_ctx
        or not channel_id.startswith("manager.external.native.")
        or _is_observation_only_monitor_turn(turn)
    ):
        yield
        return
    limiter = _steward_lane_limiter(controller)
    lane = _classify_steward_turn_lane(session, turn)
    lease = limiter.acquire(
        controller,
        lane=lane,
        is_cancelled=lambda: _turn_cancelled(controller, session_id, turn_id),
    )
    timer: threading.Timer | None = None
    try:
        soft_timeout_sec = _resolve_steward_foreground_soft_timeout_sec(controller) if lane == "fast" else None
        if soft_timeout_sec is not None:
            def _on_soft_timeout() -> None:
                if controller.closed.is_set() or _turn_cancelled(controller, session_id, turn_id):
                    return
                if not limiter.handoff(lease):
                    return
                _emit_foreground_soft_timeout_handoff(
                    controller,
                    session_id=session_id,
                    turn_id=turn_id,
                    lane=lane,
                    soft_timeout_sec=soft_timeout_sec,
                )

            candidate_timer = threading.Timer(soft_timeout_sec, _on_soft_timeout)
            candidate_timer.daemon = True
            try:
                candidate_timer.start()
            except RuntimeError:
                logging.getLogger(__name__).warning(
                    "Steward foreground soft-timeout timer start failed; proceeding without soft timeout: session=%s turn=%s",
                    session_id,
                    turn_id,
                    exc_info=True,
                )
            else:
                timer = candidate_timer
        yield
    finally:
        if timer is not None:
            timer.cancel()
        limiter.release(lease)


def _is_observation_only_monitor_turn(turn: dict[str, Any] | None) -> bool:
    """Return True only for native no-model monitor turns."""
    if not isinstance(turn, dict) or turn.get("loopx_execution") is not True:
        return False
    request = turn.get("loopx_request")
    return isinstance(request, dict) and request.get("work_kind") == "monitor"


def drain_session_queue(controller: Any, *, session_id: str, work_dir: Path, objective: str) -> None:
    wakeup = threading.Event()
    claims = controller.queue_claims
    try:
        if claims is None:
            _drain_session_queue_events(controller, session_id=session_id, work_dir=work_dir,
                                        objective=objective, wakeup=wakeup)
            return
        # The execution lock begins *after* adapter preparation. An early
        # replacement wake must not recover a live claim during that gap.
        while not controller.closed.is_set() and claims.successor is None:
            with claims.session(controller.store.root, session_id) as owned:
                if owned:
                    _drain_session_queue_events(controller, session_id=session_id, work_dir=work_dir,
                                                objective=objective, wakeup=wakeup)
                    return
            controller.closed.wait(0.25)
    finally:
        with controller.lock:
            if controller.session_queue_threads.get(session_id) is threading.current_thread():
                controller.session_queue_workers.discard(session_id)
                controller.session_queue_threads.pop(session_id, None)
                controller.session_queue_wakeups.discard(session_id)
                successor = claims.successor if claims else None
                # A direct submission can outlive its FIFO reader. Its own
                # completion signal, not the reader's exit, ends the Turn.
                outstanding = [event for (sid, _), event in controller.turn_done_events.items()
                               if sid == session_id] if successor else []
            else:
                successor = None
        if successor is not None:
            for done in outstanding:
                done.wait()
            successor.put(session_id)


def _consume_creation(controller: Any, session_id: str) -> bool:
    from .creation_queue import consume_creation_request
    try:
        return consume_creation_request(controller, session_id)
    except (OSError, ValueError, RuntimeError):
        return True


def _drain_session_queue_events(controller: Any, *, session_id: str, work_dir: Path,
                                objective: str, wakeup: threading.Event) -> None:
    from .codex_context import cold_writer_busy

    claims = controller.queue_claims
    read_backoff = 0.0
    with controller.turn_release_wakeup(wakeup):
        while not controller.closed.is_set():
            # Register and clear before reading durable state. A signal
            # during this read remains visible when a pending request waits.
            wakeup.clear()
            if claims and claims.successor is not None:
                return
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
                if claims:
                    with controller.lock:
                        local = controller.turn_done_events.get((session_id, active_turn_id))
                    if local is not None and not local.is_set():
                        wakeup.wait(timeout=0.25)
                        continue
                if active and scheduled_task_completion_request(active) is not None:
                    # The managed pump can release this reservation without opening a Host.
                    wakeup.wait()
                    continue
                if active and isinstance((active.get("loopx_request") or {}).get("creation_request"), dict):
                    if active.get("status") == "queued":
                        with (claims.claim() if claims else nullcontext(True)) as allowed:
                            if not allowed:
                                return
                            pending = _consume_creation(controller, session_id)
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
                    with (claims.claim() if claims else nullcontext(True)) as allowed:
                        if not allowed:
                            return
                        turn = active
                else:
                    with controller.lock:
                        attached = controller.adapters.get(session_id)
                        live_worker = controller._has_live_turn_worker(session, active)
                        stop_in_flight = (session_id, active_turn_id) in controller.pending_interrupts
                    # A terminal claim or a stop before dispatch has no native
                    # work to recover. Never open another executor to release it.
                    stopping = active and active.get("status") == "interrupting"
                    pre_dispatch_stop = bool(
                        stopping and not stop_in_flight and attached is None and not live_worker
                        and active.get("started_at") is None and active.get("upstream_turn_id") is None
                        and not _turn_cancelled(controller, session_id, active_turn_id)
                    )
                    if pre_dispatch_stop:
                        controller._fail_turn(
                            session_id, active_turn_id,
                            "server_restarted", "The LoopX server restarted while this Turn was running.",
                            status="failed", expected_statuses={"interrupting"},
                        )
                    if (
                        active and active.get("status") not in TERMINAL_TURN_STATES
                        and not pre_dispatch_stop and not live_worker and not _is_observation_only_monitor_turn(active)
                        and not (stopping and (attached is not None or (
                            active.get("started_at") is None and active.get("upstream_turn_id") is None)))
                        and (attached is None or not attached.healthcheck())
                    ):
                        try:
                            controller._ensure_adapter(session, work_dir=work_dir, objective=objective)
                        except Exception as exc:
                            controller._fail_queue_preparation(session_id, active_turn_id, exc)
                        else:
                            continue
                    active = controller.store.load_turn(session_id, active_turn_id)
                    if active and active.get("status") not in TERMINAL_TURN_STATES:
                        wakeup.wait(timeout=0.05)
                        continue
                    controller.store.release_active_turn(session_id, active_turn_id)
            refreshed = controller.store.load_session(session_id)
            if refreshed is None:
                return
            with controller.lock:
                controller.session_queue_wakeups.discard(session_id)
            # An empty observation must not take the Session writer lock:
            # opening the original steward needs its nonblocking read fence.
            # A concurrent enqueue is covered by the wakeup check below.
            claim_work = getattr(controller.store, "has_queued_claim_work", None)
            try:
                has_work = turn is not None or (
                    claim_work(session_id) if callable(claim_work) else controller.store.queued_turns(session_id)
                )
            except EffectRuntimeResponseAmbiguous:
                # Only queue.list is observational. Keep the wake and recheck
                # ownership from the top, never replay a claim or dispatch.
                if not read_backoff:
                    logging.getLogger(__name__).warning("Queue read unconfirmed, rechecking the original Session")
                read_backoff = min(4.0, read_backoff * 2) if read_backoff else 0.25
                wakeup.wait(timeout=read_backoff)
                continue
            read_backoff = 0.0
            if has_work:
                # Even a recovered reservation must wait for the old writer.
                if claims and cold_writer_busy(controller, refreshed):
                    wakeup.wait(timeout=0.25)
                    continue
                if turn is None:
                    with (claims.claim() if claims else nullcontext(True)) as allowed:
                        if not allowed:
                            return
                        turn = controller.store.claim_next_queued_turn(session_id)
            if turn is None:
                with (claims.claim() if claims else nullcontext(True)) as allowed:
                    if not allowed:
                        return
                    pending = _consume_creation(controller, session_id)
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
                existing = controller.turn_done_events.setdefault((session_id, turn_id), done_event)
            if existing is not done_event:
                # A direct submit can register after the queue read. Its live
                # completion event must survive the racing worker's cleanup.
                existing.wait(timeout=0.25)
                continue
            try:
                local_turn: AbstractContextManager[None] = nullcontext()
                if turn.get("origin") == "web" and current.get("steward_context"):
                    from .conversation_binding_delivery import web_steward_turn
                    local_turn = web_steward_turn(controller.store, session_id, turn_id)
                with local_turn, _acquire_steward_lane_slot(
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
                        loopx_execution=turn.get("loopx_execution") is True,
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
            except Exception as exc:
                logging.getLogger(__name__).warning(
                    "Steward lane setup failed before turn execution: session=%s turn=%s",
                    session_id,
                    turn_id,
                    exc_info=True,
                )
                try:
                    controller._fail_queue_preparation(session_id, turn_id, exc)
                finally:
                    controller._release_done_event((session_id, turn_id), done_event, drop_event=True)
                continue
