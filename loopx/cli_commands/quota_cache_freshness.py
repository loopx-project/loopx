from __future__ import annotations

from collections.abc import Mapping
from importlib import import_module
from pathlib import Path
from typing import Any

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "load_registry": ("..control_plane.projects.registry_codec", "load_registry"),
    "canonical_todo_read_record": (
        "..control_plane.todos.todo_summary",
        "canonical_todo_read_record",
    ),
    "goal_registry_digest": ("..history", "goal_registry_digest"),
    "find_registry_goal": ("..registry", "find_registry_goal"),
    "active_state_todo_fields": ("..status", "active_state_todo_fields"),
}


def _resolve(name: str) -> Any:
    if name in globals():
        return globals()[name]
    module_name, attr_name = _LAZY_IMPORTS[name]
    return getattr(import_module(module_name, __package__), attr_name)


def __getattr__(name: str) -> Any:
    if name in _LAZY_IMPORTS:
        return _resolve(name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _goal_attention_item(
    payload: Mapping[str, object], goal_id: str
) -> dict[str, object]:
    queue = payload.get("attention_queue")
    items = queue.get("items") if isinstance(queue, Mapping) else None
    matches = [
        item
        for item in items or ()
        if isinstance(item, dict) and item.get("goal_id") == goal_id
    ]
    return matches[0] if len(matches) == 1 else {}


def _todo_source_projection(fields: Mapping[str, object]) -> dict[str, object]:
    projection: dict[str, object] = {}
    for role in ("agent", "user"):
        summary = fields.get(f"{role}_todos")
        items = summary.get("items") if isinstance(summary, Mapping) else None
        source_summary = {
            key: value
            for key, value in summary.items()
            if not isinstance(value, list)
            and key
            not in {
                "advancement_frontier_revision_index",
                "payload_compaction",
            }
        } if isinstance(summary, Mapping) else {}
        canonical_todo_read_record = _resolve("canonical_todo_read_record")
        source_summary["items"] = [
            canonical_todo_read_record(item)
            for item in items or ()
            if isinstance(item, dict)
        ]
        projection[f"{role}_todos"] = source_summary
    for key in (
        "active_state_next_action_entries",
        "next_action_basis",
        "recommendation_context",
        "standing_decision_authority",
    ):
        if key in fields:
            projection[key] = fields[key]
    return projection


def cached_goal_projection_miss_reason(
    payload: Mapping[str, object],
    *,
    registry_path: Path,
    runtime_root: Path,
    goal_id: str,
    agent_id: str | None = None,
) -> str | None:
    """Return why a scheduler must reject this cached Goal projection."""

    from ..control_plane.projects.registry_codec import observed_agent_generations
    from ..control_plane.runtime.run_history import goal_status_row, status_agent_generations

    cached_goal = goal_status_row(payload, goal_id)
    if cached_goal is None:
        return "goal_registry_changed"
    registry = _resolve("load_registry")(registry_path)
    current_goal = _resolve("find_registry_goal")(registry, goal_id)
    if current_goal is None or cached_goal.get(
        "registry_goal_digest"
    ) != _resolve("goal_registry_digest")(current_goal):
        return "goal_registry_changed"
    observed = status_agent_generations(cached_goal)
    if observed is None:
        return "goal_registry_changed"
    current = observed_agent_generations(registry, current_goal)
    if agent_id:
        if observed.get(agent_id, 0) != current.get(agent_id, 0):
            return "goal_registry_changed"
    elif observed != current:
        return "goal_registry_changed"
    try:
        cached_projection = _todo_source_projection(
            _goal_attention_item(payload, goal_id)
        )
    except ValueError:
        return "invalid_goal_todo_projection"
    current_fields = _resolve("active_state_todo_fields")(
        current_goal,
        runtime_root=runtime_root,
        registry_path=registry_path,
    )
    if cached_projection != _todo_source_projection(current_fields):
        return "goal_todo_projection_changed"
    return None
