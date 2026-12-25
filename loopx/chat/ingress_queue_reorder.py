"""Session-fenced queue reordering for persisted queued Chat turns."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import cast

from .ingress_common import IngressStoreHostProtocol, LockFileFn, as_dict, as_mapping


def queue_order_rank(session: Mapping[str, object]) -> dict[str, int]:
    """Build turn_id -> explicit position map from a Session's persisted queue_order."""
    raw_order = session.get("queue_order")
    if not isinstance(raw_order, list):
        return {}
    return {tid: idx for idx, tid in enumerate(raw_order) if isinstance(tid, str)}


def validate_reorder_request(request: Mapping[str, object]) -> list[str]:
    """Validate HTTP/store reorder payload before invoking the TS planner."""
    if set(request) != {"turn_ids"}:
        raise ValueError("turn_ids is required")
    raw_ids = request.get("turn_ids")
    if not isinstance(raw_ids, list) or not raw_ids:
        raise ValueError("turn_ids must be a non-empty list")
    seen: set[str] = set()
    turn_ids: list[str] = []
    for item in raw_ids:
        if not isinstance(item, str) or not item.strip() or len(item) > 160 or item in seen:
            raise ValueError("turn_ids must contain unique non-empty strings")
        seen.add(item)
        turn_ids.append(item)
    return turn_ids


def reorder_queued_turns(
    host: IngressStoreHostProtocol,
    session_id: str,
    request: Mapping[str, object],
    *,
    lock_fn: LockFileFn,
) -> dict[str, object]:
    """Persist an explicit FIFO order for currently queued Turns under the Session fence."""
    from .ingress_queue import queued_turns
    from .store import _atomic_write_json, utc_now
    from ..control_plane.chat_turn_acceptance import plan_queued_chat_reorder

    request_dict = (
        cast(dict[str, object], request) if isinstance(request, dict) else as_dict(request)
    )
    validated_ids = validate_reorder_request(request_dict)
    with host._session_lock(session_id), lock_fn(
        host._session_path(session_id),
        agent_id="loopx-chat",
        operation="reorder_session_queue",
    ):
        session = host.load_session(session_id)
        if session is None:
            raise KeyError("chat session was not found")
        turns = queued_turns(host, session_id, strict=True, include_reserved=True)
        plan = as_mapping(plan_queued_chat_reorder(session, turns, {"turn_ids": validated_ids}))
        if plan["action"] == "reject":
            raise RuntimeError(str(plan["error_code"]))
        next_order = [str(tid) for tid in cast(Sequence[object], plan["turn_ids"])]
        session["queue_order"] = next_order
        session["updated_at"] = utc_now()
        _atomic_write_json(host._session_path(session_id), session, preserve_mode=True)
        return {"session_id": session_id, "turn_ids": next_order}
