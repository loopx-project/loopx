"""Bind managed Chat operations to the installed private delivery provider.

Keep imports local to each operation. Opening an ordinary session must not
initialize a channel client or depend on the private ingress import graph.
Authorization, capture matching, and delivery stay with the provider.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .lark.private_ingress import NativeReplyContext as NativeReplyContext


def authorized_continuation_reply_routes(session: Mapping[str, Any] | None) -> tuple[str, ...]:
    from .lark import conversation_interaction

    return conversation_interaction.authorized_continuation_reply_routes(session)


def native_reply_context(
    store: Any, session: dict[str, Any], turn: dict[str, Any], message: str,
) -> NativeReplyContext | None:
    from .lark import private_ingress

    return private_ingress.native_reply_context(store, session, turn, message)


def managed_inbox_delivery():
    from .lark import managed_inbox_steering

    return managed_inbox_steering


def managed_report_delivery():
    from .lark import managed_session_reports

    return managed_session_reports
