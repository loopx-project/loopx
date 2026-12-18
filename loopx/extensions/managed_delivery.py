"""Bind managed Chat operations to the installed private delivery provider.

Keep imports local to each operation. Opening an ordinary session must not
initialize a channel client or depend on the private ingress import graph.
Authorization, capture matching, and delivery stay with the provider.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

# Shared route syntax only. The provider still authorizes each delivery.
JOINED_CHAT_WILDCARD_ROUTE = "joined:*"

if TYPE_CHECKING:
    from pathlib import Path
    from typing import Protocol

    from .lark.private_ingress import NativeReplyContext as NativeReplyContext

    class _InboxDelivery(Protocol):
        def deliver_idle_mention(
            self, service: object, actor: Mapping[str, object], route: str,
        ) -> dict[str, Any] | None: ...

        def reconcile_pending_managed_inbox_deliveries(
            self, controller: object, *, session: Mapping[str, object],
        ) -> list[dict[str, Any]]: ...

        def steer_running_inbox(
            self, service: object, session: Mapping[str, object], turn: Mapping[str, object],
            observations: dict[str, tuple[str, float, Any]],
            *, queue_only: bool = False,
        ) -> None: ...

    class _ReportDelivery(Protocol):
        """Only the three operations used by managed report publication and health."""

        def resolve_managed_session_report_lark_target(
            self, *, registry_path: Path, runtime_root: Path, goal_id: str, agent_id: str,
            session: Mapping[str, object] | None,
        ) -> Mapping[str, object] | None: ...

        def deliver_managed_session_report_to_lark(
            self, *, folder: Path, target: Mapping[str, object], window_id: str,
            generation_id: str, body: str,
        ) -> Mapping[str, object]: ...

        def verified_report_delivery(
            self, receipt: Mapping[str, object] | None, *, window_id: str, generation_id: str,
        ) -> bool: ...

        def read_managed_session_report_lark_receipt(self, folder: Path) -> Mapping[str, object] | None: ...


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
    store: Any, session: dict[str, Any], turn: dict[str, Any], message: str,
) -> NativeReplyContext | None:
    from .lark import private_ingress

    return private_ingress.native_reply_context(store, session, turn, message)


def managed_inbox_delivery() -> _InboxDelivery:
    from .lark import managed_inbox_steering

    return managed_inbox_steering


def managed_report_delivery() -> _ReportDelivery:
    from .lark import managed_session_reports

    return managed_session_reports
