"""Ephemeral Chat polling only. A due check still needs current Turn and Quota admission."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
import logging
from typing import Any

from ...chat.store import scheduled_task_completion_request
from ...control_plane.runtime.time import parse_timestamp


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


def launching_goals(
    store: Any, sessions: Sequence[Mapping[str, object]], *, hold_seconds: float,
) -> set[str]:
    """Stagger automatic starts during admission, without serializing actual model work."""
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
                launching.add(goal)
        except (OSError, KeyError, ValueError, RuntimeError, TypeError):
            # The individual session retains its own failure handling in the pump.
            continue
    return launching


def reconcile_inbox(
    controller: Any, session_id: str, *, running: tuple[Mapping[str, Any], dict[str, Any]] | None = None,
) -> None:
    """Reconcile the original private reply routes for both idle and live Turns."""
    from ...extensions.lark.managed_inbox_steering import reconcile_pending_managed_inbox_deliveries, steer_running_inbox

    try:
        # list_sessions deliberately omits the private reply route.
        enrolled = controller.store.load_session(session_id) or {}
        reconcile_pending_managed_inbox_deliveries(controller, session=enrolled)
        if running is not None:
            from .steward_managed_mode import ManagedSessionTurn

            turn, observations = running
            steer_running_inbox(ManagedSessionTurn(controller), enrolled, turn, observations)
    except (OSError, RuntimeError, ValueError) as exc:
        logging.getLogger(__name__).debug("Managed Inbox delivery deferred (%s)", type(exc).__name__)


def idle_for_poll(
    controller: Any, session: Mapping[str, object], observations: dict[str, Any],
) -> bool:
    """Reconcile active work first. Queued or running input owns the next turn."""
    if not session.get("managed_agent_id") or session.get("status") == "closed":
        return False
    session_id, active = str(session["session_id"]), session.get("active_turn_id")
    if isinstance(active, str) and active:
        turn = controller.store.load_turn(session_id, active)
        if turn is not None and scheduled_task_completion_request(turn) is not None:
            controller.recover_exited_turn(session_id, active)
        elif turn and session.get("continue_goal") is True:
            reconcile_inbox(controller, session_id, running=(turn, observations))
        return False
    if session.get("continue_goal") is True:
        reconcile_inbox(controller, session_id)
    return not controller.store.queued_turns(session_id)
