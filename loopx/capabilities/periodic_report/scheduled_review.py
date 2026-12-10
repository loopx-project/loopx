"""Finish a Goal calendar review through the private native report owner."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ...chat.server_defaults import DEFAULT_CHAT_HOST, DEFAULT_CHAT_PORT
from .incremental import commit_periodic_report_publication_cursor
from .review import request_report_review, request_steward_delivery


def publish_scheduled_review(*, registry_path: Path, runtime_root: Path, goal_id: str, agent_id: str,
                             window: dict[str, Any], bundle: dict[str, Any],
                             publication_candidate: dict[str, Any], chat_url: str | None) -> dict[str, Any]:
    """The caller holds the calendar fence. Advance only from a native delivery receipt."""
    review = request_report_review(registry_path=registry_path, runtime_root=runtime_root,
        goal_id=goal_id, agent_id=agent_id, bundle=bundle, execute=True, cadence_window=window)
    result: dict[str, Any] = {"status": "review_delivery_unavailable", "review_todo_id": review["todo_id"]}
    try:
        delivery = request_steward_delivery(registry_path=registry_path, runtime_root=runtime_root,
            goal_id=goal_id, agent_id=agent_id, todo_id=review["todo_id"], bundle_sha256=review["bundle_sha256"],
            chat_url=chat_url or f"http://{DEFAULT_CHAT_HOST}:{DEFAULT_CHAT_PORT}", cadence_window=window)
    except (OSError, RuntimeError, ValueError):
        return result
    message_id, delivered_at = delivery.get("message_id"), delivery.get("delivered_at")
    if (delivery.get("status") != "delivered_to_steward" or delivery.get("delivered") is not True
            or not isinstance(message_id, str) or not isinstance(delivered_at, str)):
        return result
    cursor = commit_periodic_report_publication_cursor(runtime_root=runtime_root,
        candidate=publication_candidate, publication_id=message_id,
        delivered_at=delivered_at, covered_until=window["due_at"])
    return {**result, "status": "review_delivered", "delivery": delivery, "publication_cursor_id": cursor["cursor_id"]}
