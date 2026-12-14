"""Managed Chat's bundled delivery adapters. Resolve transports only at the operation boundary."""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .lark.private_ingress import NativeReplyContext as NativeReplyContext


def authorized_continuation_reply_routes(
    session: Mapping[str, Any] | None,
) -> tuple[str, ...]:
    """Return deduplicated authorized continuation reply routes for a managed session.

    Accepts both the multi-route ``continuation_reply_routes`` list/tuple and the
    backward-compatible singular ``continuation_reply_route`` string.
    """
    if not isinstance(session, Mapping):
        return ()
    routes: list[str] = []
    seen: set[str] = set()
    raw_routes = session.get("continuation_reply_routes")
    if isinstance(raw_routes, (list, tuple)):
        for item in raw_routes:
            if isinstance(item, str) and item.strip() and item.strip() not in seen:
                normalized = item.strip()
                seen.add(normalized)
                routes.append(normalized)
    raw_single = session.get("continuation_reply_route")
    if isinstance(raw_single, str) and raw_single.strip():
        normalized = raw_single.strip()
        if normalized not in seen:
            routes.insert(0, normalized)
    return tuple(routes)


def native_reply_context(
    store: object, session: dict[str, object], turn: dict[str, object], message: str,
) -> NativeReplyContext | None:
    from .lark.private_ingress import native_reply_context as read_context

    return read_context(store, session, turn, message)


def deliver_pending_mention(
    service: Any, actor: Mapping[str, Any], routes: Sequence[str],
) -> dict[str, Any] | None:
    from .lark.managed_inbox_steering import deliver_idle_mention

    for route in routes:
        delivered = deliver_idle_mention(service, actor, route)
        if delivered is not None:
            return delivered
    return None


def reconcile_inbox_delivery(
    controller: Any, session: Mapping[str, Any],
    running: tuple[Mapping[str, Any], dict[str, Any]] | None,
) -> None:
    from .lark.managed_inbox_steering import reconcile_pending_managed_inbox_deliveries, steer_running_inbox

    reconcile_pending_managed_inbox_deliveries(controller, session=session)
    if running is not None:
        from ..capabilities.native_chat.steward_managed_mode import ManagedSessionTurn

        turn, observations = running
        steer_running_inbox(ManagedSessionTurn(controller), session, turn, observations)


def prepare_report_mirror(
    *, registry_path: Path, runtime_root: Path, goal_id: str, agent_id: str,
    session: Mapping[str, object] | None, folder: Path, window_id: str, generation_id: str, body: str,
) -> Callable[[], dict[str, Any]] | None:
    """Resolve the enrolled destination under the caller's lock and defer transport until release."""
    from .lark.managed_session_reports import (
        deliver_managed_session_report_to_lark,
        resolve_managed_session_report_lark_target,
    )

    target = resolve_managed_session_report_lark_target(
        registry_path=registry_path, runtime_root=runtime_root, goal_id=goal_id, agent_id=agent_id, session=session,
    )
    if target is None:
        return None
    return partial(
        deliver_managed_session_report_to_lark, folder=folder, target=target,
        window_id=window_id, generation_id=generation_id, body=body,
    )


def report_mirror_verified(folder: Path, *, window_id: str) -> bool:
    """Match the historical delivery to the frozen generation without resolving a live route."""
    import json

    from .lark.managed_session_reports import read_managed_session_report_lark_receipt, verified_report_delivery

    receipt = read_managed_session_report_lark_receipt(folder)
    if not receipt:
        return False
    try:
        generation = json.loads((folder / "private-generation.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if (not isinstance(generation, dict) or generation.get("generation_complete") is not True
            or generation.get("window_id") != window_id):
        return False
    generation_id = generation.get("generation_id")
    return isinstance(generation_id, str) and bool(generation_id.strip()) and verified_report_delivery(
        receipt, window_id=window_id, generation_id=generation_id,
    )
