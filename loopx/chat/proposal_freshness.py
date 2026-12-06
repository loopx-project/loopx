"""Freshness projection for expired and superseded Core Chat action proposals."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from ..control_plane.runtime.time import now_utc, parse_timestamp
from ..control_plane.todos.list_readback import list_goal_todos
from .todo_source import resolve_chat_todo_source


def _as_dict(value: object) -> dict[str, object]:
    return dict(value) if isinstance(value, Mapping) else {}


def lookup_monitor_todo_updated_at(
    host: Any,
    goal_id: str,
    todo_id: str,
    *,
    cache: dict[tuple[str, str], str | None] | None = None,
) -> str | None:
    """Read the canonical target Todo's ``updated_at`` timestamp (fail-open)."""
    key = (goal_id, todo_id)
    if cache is not None and key in cache:
        return cache[key]
    updated_raw: str | None = None
    try:
        source = resolve_chat_todo_source(host, goal_id)
        listed = list_goal_todos(
            **source.writer_scope(),
            goal_id=goal_id,
            role="agent",
            todo_id=todo_id,
        )
        todo = listed.get("todo")
        if isinstance(todo, Mapping):
            raw = todo.get("updated_at")
            if isinstance(raw, str) and raw.strip():
                updated_raw = raw.strip()
    except Exception:
        updated_raw = None
    if cache is not None:
        cache[key] = updated_raw
    return updated_raw


def project_proposal_freshness(
    host: Any,
    proposal: dict[str, object],
    *,
    now_dt: object | None = None,
    todo_updated_cache: dict[tuple[str, str], str | None] | None = None,
) -> dict[str, object]:
    """Project a ``preview_ready`` proposal to ``stale`` when expired or superseded.

    - Respects ``context.expires_at``: marks ``stale`` with ``reason="proposal_expired"``
      once ``expires_at <= now``.
    - For ``monitor.update`` proposals targeting a specific ``todo_id``, marks ``stale``
      with ``reason="target_todo_updated"`` once the target Todo's ``updated_at`` is
      strictly newer than ``proposal.created_at``.
    """
    if proposal.get("status") != "preview_ready":
        return proposal
    current_now = now_dt if now_dt is not None else now_utc()
    now_iso = current_now.isoformat().replace("+00:00", "Z")  # type: ignore[union-attr]
    context = _as_dict(proposal.get("context"))
    raw_expires = context.get("expires_at")
    if isinstance(raw_expires, str) and raw_expires.strip():
        expires_dt = parse_timestamp(raw_expires)
        if expires_dt is not None and expires_dt <= current_now:
            return {
                **proposal,
                "status": "stale",
                "stale": {
                    "reason": "proposal_expired",
                    "expires_at": raw_expires.strip(),
                    "detected_at": now_iso,
                },
                "available_transitions": ["regenerate", "cancel"],
            }

    if proposal.get("action_kind") == "monitor.update":
        params = _as_dict(proposal.get("normalized_parameters"))
        raw_goal = params.get("goal_id") or context.get("goal_id")
        raw_todo = params.get("todo_id")
        raw_created = proposal.get("created_at")
        created_dt = parse_timestamp(raw_created) if isinstance(raw_created, str) else None
        if (
            isinstance(raw_goal, str)
            and raw_goal.strip()
            and isinstance(raw_todo, str)
            and raw_todo.strip()
            and created_dt is not None
        ):
            target_updated_raw = lookup_monitor_todo_updated_at(
                host,
                raw_goal.strip(),
                raw_todo.strip(),
                cache=todo_updated_cache,
            )
            target_updated_dt = (
                parse_timestamp(target_updated_raw)
                if isinstance(target_updated_raw, str)
                else None
            )
            if target_updated_dt is not None and target_updated_dt > created_dt:
                return {
                    **proposal,
                    "status": "stale",
                    "stale": {
                        "reason": "target_todo_updated",
                        "todo_id": raw_todo.strip(),
                        "target_updated_at": target_updated_raw,
                        "proposal_created_at": raw_created,
                        "detected_at": now_iso,
                    },
                    "available_transitions": ["regenerate", "cancel"],
                }
    return proposal


def list_proposals_with_freshness(
    host: Any,
    *,
    goal_id: str | None,
    context_kind: str | None,
    status: str | None,
    project_recovery: Callable[[dict[str, object]], dict[str, object]],
) -> list[dict[str, object]]:
    """List proposals with creation-recovery and freshness projection applied before status filtering."""
    query_status = None if status in {"preview_ready", "stale"} else status
    proposals = host.store.list(
        goal_id=goal_id, context_kind=context_kind, status=query_status
    )
    current_now = now_utc()
    todo_updated_cache: dict[tuple[str, str], str | None] = {}
    projected = [
        project_proposal_freshness(
            host,
            project_recovery(proposal),
            now_dt=current_now,
            todo_updated_cache=todo_updated_cache,
        )
        for proposal in proposals
    ]
    if status is not None:
        return [item for item in projected if item.get("status") == status]
    return projected
