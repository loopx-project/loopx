"""Idempotent Lark group delivery mirror for validated ManagedSessionReports."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
import json
from pathlib import Path
from typing import Any

MANAGED_SESSION_REPORT_LARK_DELIVERY_SCHEMA_VERSION = "managed_session_report_lark_delivery_v0"
LARK_DELIVERY_RECEIPT_FILENAME = "lark-delivery.json"
_VERIFIED_STATUSES = frozenset({"sent_verified", "sent_verified_cleanup_pending"})


def resolve_managed_session_report_lark_target(
    *,
    registry_path: Path,
    runtime_root: Path,
    goal_id: str,
    agent_id: str,
    session: Mapping[str, object] | None,
) -> dict[str, object] | None:
    """Resolve the session's explicitly enrolled Lark reply route for report mirroring.

    Returns None (default-off parity) when the session has no enrolled
    ``continuation_reply_route`` or the Goal has no enabled Lark inbox binding.
    """
    if not isinstance(session, Mapping):
        return None
    route_key = str(session.get("continuation_reply_route") or "").strip()
    if not route_key:
        return None
    from ...control_plane.runtime.goal_project_route import resolve_goal_project_route
    from ..runtime import default_extension_state_file, resolve_extension_activation
    from . import LARK_EXTENSION_ID, LARK_INBOX_READ_PERMISSION, LARK_REPLY_PERMISSION, goal_inbox_config

    goal, project, _ = resolve_goal_project_route(registry_path=registry_path, goal_id=goal_id)
    config_path = goal_inbox_config(goal, agent_id=agent_id)
    if not config_path:
        return None
    try:
        activation = resolve_extension_activation(
            LARK_EXTENSION_ID,
            state_file=default_extension_state_file(str(runtime_root)),
            required_permissions=(LARK_INBOX_READ_PERMISSION, LARK_REPLY_PERMISSION),
        )
        if not (
            activation.get("enabled") is True
            and activation.get("doctor_verified") is True
        ):
            return None
        from .event_inbox import load_lark_event_inbox_config
        from .routed_inbox import resolve_routed_lark_inbox_route

        route_config = resolve_routed_lark_inbox_route(
            project=project,
            config_path=config_path,
            route_key=route_key,
        )
        inbox_config = load_lark_event_inbox_config(project=project, config_path=route_config)
        reply_config = inbox_config.get("reply")
        if (
            inbox_config.get("enabled") is not True
            or not isinstance(reply_config, Mapping)
            or reply_config.get("enabled") is not True
        ):
            return None
    except (OSError, ValueError):
        # A retired or unresolvable optional mirror route must never block local
        # ManagedSessionReports publication or cursor commit.
        return None
    return {
        "project": project,
        "config_path": route_config,
        "route_key": route_key,
    }


def read_managed_session_report_lark_receipt(folder: Path) -> dict[str, object] | None:
    path = folder / LARK_DELIVERY_RECEIPT_FILENAME
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return dict(raw) if isinstance(raw, dict) else None


def verified_report_delivery(
    receipt: Mapping[str, object] | None, *, window_id: str, generation_id: str,
) -> bool:
    if receipt is None:
        return False
    route = receipt.get("route_key")
    return (
        receipt.get("schema_version") == MANAGED_SESSION_REPORT_LARK_DELIVERY_SCHEMA_VERSION
        and receipt.get("status") == "sent_verified"
        and isinstance(route, str) and bool(route.strip())
        and receipt.get("window_id") == window_id
        and receipt.get("generation_id") == generation_id
        and receipt.get("delivery_id") == f"periodic-report:{window_id}:{generation_id}"
    )


def deliver_managed_session_report_to_lark(
    *,
    folder: Path,
    target: Mapping[str, object],
    window_id: str,
    generation_id: str,
    body: str,
    sender: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Deliver one validated periodic report to the enrolled Lark route idempotently."""
    route_key = target["route_key"]
    if not isinstance(route_key, str) or not route_key.strip():
        raise ValueError("a managed report requires an enrolled route")
    delivery_id = f"periodic-report:{window_id}:{generation_id}"
    existing = read_managed_session_report_lark_receipt(folder)
    if (
        existing is not None and existing.get("route_key") == route_key
        and verified_report_delivery(existing, window_id=window_id, generation_id=generation_id)
    ):
        return {"ok": True, "reused": True, "receipt": existing}

    project, config_path = target["project"], target["config_path"]
    if not isinstance(project, (str, Path)) or not isinstance(config_path, (str, Path)):
        raise ValueError("invalid managed report delivery paths")
    from .outbound import present_lark_conversation_text
    from .private_json import write_private_json_atomic

    if sender is None:
        from .inbox_reply import send_lark_inbox_message

        sender = send_lark_inbox_message
    result = sender(
        project=project,
        config_path=config_path,
        text=present_lark_conversation_text(body),
        content_format="markdown",
        delivery_id=delivery_id,
        short_message_limit=None,
        execute=True,
    )
    verified = bool(result.get("ok") is True and result.get("status") in _VERIFIED_STATUSES)
    if not verified:
        return {"ok": False, "reused": False, "result": result}

    receipt: dict[str, Any] = {
        "schema_version": MANAGED_SESSION_REPORT_LARK_DELIVERY_SCHEMA_VERSION,
        "status": "sent_verified",
        "route_key": route_key,
        "window_id": window_id,
        "generation_id": generation_id,
        "delivery_id": delivery_id,
        "provider_receipt": result.get("idempotency_key"),
        "content_format": result.get("content_format", "markdown"),
        "delivery_part_count": int(result.get("delivery_part_count") or 1),
        "delivered_at": datetime.now(UTC).isoformat(),
    }
    write_private_json_atomic(folder / LARK_DELIVERY_RECEIPT_FILENAME, receipt)
    return {"ok": True, "reused": False, "receipt": receipt, "result": result}
