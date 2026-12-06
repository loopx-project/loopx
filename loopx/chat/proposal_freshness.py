"""Freshness projection for expired and superseded Core Chat action proposals."""
from __future__ import annotations

from collections.abc import Callable, Mapping
import hashlib
import json
from typing import Any

from ..control_plane.runtime.time import now_utc, parse_timestamp
from ..control_plane.todos.list_readback import list_goal_todos
from .todo_source import resolve_chat_todo_source

# Semantic monitor configuration fields whose change genuinely supersedes a
# pending `monitor.update` edit proposal. Routine observation/poll clocks
# (`updated_at`, `last_checked_at`, `next_due_at`, `last_actor_agent_id`,
# `last_result_hash`, `reason`) are intentionally excluded so a no-change
# `quota monitor-poll` never hides a pending edit or its recovery path.
MONITOR_SEMANTIC_CONFIG_FIELDS: tuple[str, ...] = (
    "text",
    "status",
    "done",
    "archive_state",
    "target_key",
    "cadence",
    "watch_only",
    "expires_at",
    "resume_when",
    "task_repository",
    "claimed_by",
    "priority",
    "material_change_generation",
)
_CLOSED_TODO_STATUSES = frozenset({"done", "cancelled", "closed"})


def _as_dict(value: object) -> dict[str, object]:
    return dict(value) if isinstance(value, Mapping) else {}


def _normalize_optional_bool(value: object) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered == "true":
            return True
        if lowered == "false":
            return False
    return None


def _normalize_generation(value: object) -> int | str:
    if value is None or value == "":
        return 0
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return 0
        try:
            return int(stripped)
        except ValueError:
            return stripped
    return str(value)


def monitor_semantic_config_digest(todo: Mapping[str, object]) -> str:
    """Digest only semantic monitor configuration fields (excluding poll clocks)."""
    payload: dict[str, object] = {}
    for field in MONITOR_SEMANTIC_CONFIG_FIELDS:
        value = todo.get(field)
        if field == "material_change_generation":
            payload[field] = _normalize_generation(value)
        elif field == "done":
            payload[field] = bool(value)
        elif field == "archive_state":
            payload[field] = str(value or "active").strip().lower()
        elif field == "watch_only":
            payload[field] = _normalize_optional_bool(value)
        elif field == "target_key":
            payload[field] = value.strip() or None if isinstance(value, str) else value
        else:
            payload[field] = value
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def lookup_monitor_todo(
    host: Any,
    goal_id: str,
    todo_id: str,
    *,
    cache: dict[tuple[str, str], dict[str, object] | None] | None = None,
) -> dict[str, object] | None:
    """Read the canonical target Todo dict (fail-open returning ``None`` on error)."""
    key = (goal_id, todo_id)
    if cache is not None and key in cache:
        return cache[key]
    todo_dict: dict[str, object] | None = None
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
            todo_dict = dict(todo)
    except Exception:
        todo_dict = None
    if cache is not None:
        cache[key] = todo_dict
    return todo_dict


def capture_monitor_config_digest(
    host: Any,
    action_kind: str,
    normalized_parameters: Mapping[str, object],
) -> str | None:
    """Capture the target monitor's semantic config digest at preview time."""
    if action_kind != "monitor.update":
        return None
    raw_goal = normalized_parameters.get("goal_id")
    raw_todo = normalized_parameters.get("todo_id")
    if not (isinstance(raw_goal, str) and raw_goal.strip() and isinstance(raw_todo, str) and raw_todo.strip()):
        return None
    todo = lookup_monitor_todo(host, raw_goal.strip(), raw_todo.strip())
    return monitor_semantic_config_digest(todo) if todo is not None else None


def _monitor_superseded_reason(
    todo: Mapping[str, object],
    *,
    expected_config_digest: str | None,
    created_dt: object,
) -> str | None:
    """Return supersession detail if the target monitor actually changed beyond a poll."""
    status = str(todo.get("status") or "").strip().lower()
    archive_state = str(todo.get("archive_state") or "active").strip().lower()
    if todo.get("done") is True or status in _CLOSED_TODO_STATUSES or archive_state not in {"", "active"}:
        return "target_todo_closed"
    if expected_config_digest:
        if monitor_semantic_config_digest(todo) != expected_config_digest:
            return "monitor_config_changed"
        return None
    # Legacy proposals without a preview-time semantic config digest: distinguish
    # a non-poll Todo edit from a routine `quota monitor-poll` (which sets
    # `updated_at == last_checked_at`).
    raw_updated = todo.get("updated_at")
    updated_dt = parse_timestamp(raw_updated) if isinstance(raw_updated, str) else None
    if updated_dt is None or updated_dt <= created_dt:
        return None
    raw_checked = todo.get("last_checked_at")
    checked_dt = parse_timestamp(raw_checked) if isinstance(raw_checked, str) else None
    if checked_dt is not None and updated_dt <= checked_dt:
        return None
    return "non_poll_todo_update"


def project_proposal_freshness(
    host: Any,
    proposal: dict[str, object],
    *,
    now_dt: object | None = None,
    todo_cache: dict[tuple[str, str], dict[str, object] | None] | None = None,
) -> dict[str, object]:
    """Project a ``preview_ready`` proposal to ``stale`` when expired or superseded.

    - Respects ``context.expires_at``: marks ``stale`` with ``reason="proposal_expired"``
      once ``expires_at <= now``.
    - For ``monitor.update`` proposals targeting a specific ``todo_id``, marks ``stale``
      with ``reason="target_todo_updated"`` only when the target monitor was closed or
      its semantic configuration / ``material_change_generation`` actually changed
      (never for a routine no-change ``quota monitor-poll``).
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
            todo = lookup_monitor_todo(
                host,
                raw_goal.strip(),
                raw_todo.strip(),
                cache=todo_cache,
            )
            if todo is not None:
                raw_expected = context.get("target_monitor_config_digest")
                expected_digest = raw_expected.strip() if isinstance(raw_expected, str) and raw_expected.strip() else None
                superseded_by = _monitor_superseded_reason(
                    todo,
                    expected_config_digest=expected_digest,
                    created_dt=created_dt,
                )
                if superseded_by is not None:
                    return {
                        **proposal,
                        "status": "stale",
                        "stale": {
                            "reason": "target_todo_updated",
                            "superseded_by": superseded_by,
                            "todo_id": raw_todo.strip(),
                            "target_updated_at": todo.get("updated_at"),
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
    todo_cache: dict[tuple[str, str], dict[str, object] | None] = {}
    projected = [
        project_proposal_freshness(
            host,
            project_recovery(proposal),
            now_dt=current_now,
            todo_cache=todo_cache,
        )
        for proposal in proposals
    ]
    if status is None:
        return projected
    return [proposal for proposal in projected if proposal.get("status") == status]
