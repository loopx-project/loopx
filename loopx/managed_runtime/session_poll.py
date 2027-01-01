"""Ephemeral Chat polling only. A due check still needs current Turn and Quota admission."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
import logging
import os
from typing import Any

from ..chat.store import scheduled_task_completion_request
from ..control_plane.runtime.time import parse_timestamp


def prioritize_deferred(sessions: list[Mapping[str, object]], cache: Mapping[str, float]) -> None:
    """A fast completion may re-wake before the next tick. Give skipped peers first look."""
    # Preserve insertion order even if several siblings saw the same clock tick.
    waiting = {key.removeprefix("stagger."): i for i, key in enumerate(tuple(cache)) if key.startswith("stagger.")}
    if waiting:
        end = len(cache)
        sessions.sort(key=lambda s: waiting.get(str(s.get("session_id")), end) if isinstance(s, Mapping) else end)


def poll_continuation_only(
    cache: dict[str, float], key: str, deferred: str, now: float, interval: float, *,
    enrolled: bool, held: bool, retry_at: float,
) -> bool | None:
    """Skip (None), run a regular poll (False), or just recheck a skipped continuation (True)."""
    if not enrolled:
        cache.pop(deferred, None)
    deadline = cache.get(key, 0)
    if deadline <= now:
        # A calendar tick must not send an already waiting sibling to the back.
        cache[key] = now + interval
        return False
    if held or retry_at > now or cache.get(deferred) != deadline:
        return None
    return True


def launch_resource(store: Any, session: Mapping[str, Any]) -> str:
    """Local startup contention only. Task claims and execution rights remain with Core."""
    # Public Session projections deliberately omit paths. Resolve filesystem
    # aliases by directory identity, without publishing paths or reading Git.
    try:
        row = store.load_session(session["session_id"]) or {}
        for directory in (row.get("managed_worktree"), row.get("managed_workspace_path")):
            if directory:
                try:
                    stat = os.stat(directory)
                    return f"dir:{stat.st_dev}:{stat.st_ino}"
                except FileNotFoundError:
                    continue
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return "goal:" + str(session.get("goal_id"))


def launching_resources(
    store: Any, sessions: Sequence[Mapping[str, object]], *, hold_seconds: float,
) -> set[str]:
    """Only stagger starts on a shared directory during admission."""
    launching = set()
    now = datetime.now(timezone.utc)
    for session in sessions:
        if not isinstance(session, Mapping):
            continue
        active, goal = session.get("active_turn_id"), session.get("goal_id")
        if (session.get("continue_goal") is not True or not isinstance(goal, str)
                or not isinstance(active, str) or not active):
            continue
        try:
            turn = store.load_turn(str(session["session_id"]), active)
            if (not turn or turn.get("origin") != "native_loopx" or turn.get("upstream_turn_id")
                    or turn.get("status") not in {"starting", "running"}):
                continue
            created = parse_timestamp(turn.get("created_at"))
            if created and 0 <= (now - created).total_seconds() < hold_seconds:
                launching.add(launch_resource(store, session))
        except (OSError, KeyError, ValueError, RuntimeError, TypeError):
            # The individual session retains its own failure handling in the pump.
            continue
    return launching


def reconcile_inbox(
    controller: Any, session_id: str, *, running: tuple[Mapping[str, Any], dict[str, Any]] | None = None,
) -> None:
    """Reconcile the original private reply routes for both idle and live Turns."""
    from ..extensions.managed_delivery import managed_inbox_delivery

    try:
        # list_sessions deliberately omits the private reply route.
        enrolled = controller.store.load_session(session_id) or {}
        managed_inbox_delivery().reconcile_pending_managed_inbox_deliveries(controller, session=enrolled)
        if running is not None:
            from ..capabilities.native_chat.steward_managed_mode import ManagedSessionTurn

            turn, observations = running
            managed_inbox_delivery().steer_running_inbox(ManagedSessionTurn(controller), enrolled, turn, observations)
    except (OSError, RuntimeError, ValueError) as exc:
        logging.getLogger(__name__).debug("Managed Inbox delivery deferred (%s)", type(exc).__name__)


def reconcile_draining_peer_inbox(
    controller: Any,
    session: Mapping[str, object],
    observations: dict[str, Any],
) -> None:
    """A successor can only enqueue. Never forward a mention as Web input."""
    if session.get("continue_goal") is not True or session.get("status") == "closed":
        return
    sid, active = session.get("session_id"), session.get("active_turn_id")
    if isinstance(sid, str) and sid and isinstance(active, str) and active:
        _draining_inbox(controller, sid, active, observations, queue_only=True)


def poll_retiring_inbox(
    controller: Any, turns: tuple[tuple[str, str], ...], observations: dict[str, Any],
) -> None:
    """Keep the adapter and its authorized Inbox on the same side of the handoff."""
    from ..capabilities.native_chat.turn_release import session_owner
    from ..chat.runtime import ChatTurnAcceptanceUnavailableError

    for sid, tid in turns:
        try:
            with session_owner(controller, sid):
                with controller.lock:
                    done = controller.turn_done_events.get((sid, tid))
                    if done is None or done.is_set():
                        continue
                _draining_inbox(controller, sid, tid, observations, queue_only=False)
        except ChatTurnAcceptanceUnavailableError:
            # Another generation owns this session now.
            continue


def _draining_inbox(
    controller: Any, session_id: str, active: str, observations: dict[str, Any], *, queue_only: bool,
) -> None:
    from ..capabilities.native_chat.steward_managed_mode import ManagedSessionTurn
    from ..chat.ingress_common import session_live_steering_supported
    from ..extensions.managed_delivery import managed_inbox_delivery

    try:
        enrolled = controller.store.load_session(session_id) or {}
        if (not enrolled.get("managed_agent_id") or enrolled.get("status") == "closed"
                or enrolled.get("continue_goal") is not True or enrolled.get("active_turn_id") != active):
            return
        # The peer already queues for session types without live steering.
        if not queue_only:
            thread = enrolled.get("upstream_thread_id")
            adapter = controller.adapters.get(session_id)
            if (not thread or getattr(adapter, "upstream_thread_id", None) != thread
                    or not session_live_steering_supported(enrolled)):
                return
        turn = controller.store.load_turn(session_id, active)
        if (
            turn is None
            or turn.get("status") != "running"
            or scheduled_task_completion_request(turn) is not None
        ):
            return
        managed_inbox_delivery().steer_running_inbox(
            ManagedSessionTurn(controller),
            enrolled,
            turn,
            observations,
            queue_only=queue_only,
        )
    except (KeyError, OSError, RuntimeError, ValueError) as exc:
        logging.getLogger(__name__).debug("Draining Inbox deferred (%s)", type(exc).__name__)


def idle_for_poll(
    controller: Any, session: Mapping[str, object], observations: dict[str, Any],
    *, check_queue: bool = True,
) -> bool:
    """Reconcile active work first. Queued or running input owns the next turn."""
    if not session.get("managed_agent_id") or session.get("status") == "closed":
        return False
    session_id, active = str(session["session_id"]), session.get("active_turn_id")
    if isinstance(active, str) and active:
        turn = controller.store.load_turn(session_id, active)
        # A service can outlive its worker. Only the controller may decide
        # loss under the execution fence. Skip the hot path for local work.
        check_native = turn is not None and turn.get("origin") == "native_loopx"
        if check_native and callable(getattr(controller, "_has_live_turn_worker", None)):
            with controller.lock:
                check_native = not controller._has_live_turn_worker(session, turn)
        if (check_native and turn and turn.get("status") == "queued"
                and turn.get("_automatic_continuation") is True and session.get("continue_goal") is True):
            from ..capabilities.native_chat.steward_managed_mode import ManagedSessionTurn

            if not controller.owns_turn_worker(session_id, active):
                client = str(turn["client_turn_id"])
                ManagedSessionTurn(controller).submit(
                    session_id, agent_id=str(session["managed_agent_id"]), operation_id=client.removeprefix("managed."),
                    todo_id=turn["loopx_request"]["todo_id"], _automatic=True, _resume_queued_turn_id=active,
                )
            return False
        if turn is not None and (check_native or scheduled_task_completion_request(turn) is not None):
            recover_fn = getattr(controller, "recover_exited_turn", None)
            if callable(recover_fn):
                recover_fn(session_id, active)
                refreshed = controller.store.load_session(session_id)
                if isinstance(refreshed, Mapping) and not refreshed.get("active_turn_id"):
                    session = refreshed
                    active = None
        if isinstance(active, str) and active:
            if turn and session.get("continue_goal") is True:
                reconcile_inbox(controller, session_id, running=(turn, observations))
            return False
    if session.get("continue_goal") is True:
        reconcile_inbox(controller, session_id)
    return True if not check_queue else not controller.store.queued_turns(session_id)
