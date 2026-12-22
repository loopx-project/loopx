from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
import importlib
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..coordination.local_authority import CanonicalTodoSnapshot
    from ..work_items.recommendation_source_io import RecommendationHistory

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "CanonicalTodoSnapshot": ("..coordination.local_authority", "CanonicalTodoSnapshot"),
    "read_canonical_todos_if_promoted": ("..coordination.local_authority", "read_canonical_todos_if_promoted"),
    "parse_state_frontmatter": ("..goals.active_state_metadata", "parse_state_frontmatter"),
    "public_safe_compact_text": ("..runtime.public_safety", "public_safe_compact_text"),
    "public_todo_summary": (".succession_warning", "public_todo_summary"),
    "TodoResumeRolloutEvents": (".resume_condition", "TodoResumeRolloutEvents"),
    "registered_agent_ids_for_goal": ("...agent_registry", "registered_agent_ids_for_goal"),
    "extract_review_materials": ("...materials", "extract_review_materials"),
    "RecommendationHistory": ("..work_items.recommendation_source_io", "RecommendationHistory"),
    "load_recommendation_source_goal": (
        "..work_items.recommendation_source_io",
        "load_recommendation_source_goal",
    ),
    "recommendation_source_context": (
        "..work_items.recommendation_source_io",
        "recommendation_source_context",
    ),
    "project_agent_next_actions": ("..work_items.recommendation_source_io", "project_agent_next_actions"),
    "recommendation_runs": ("..work_items.recommendation_source_io", "recommendation_runs"),
}


def _resolve(name: str) -> Any:
    module_globals = globals()
    if name in module_globals:
        return module_globals[name]
    spec = _LAZY_IMPORTS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = spec
    return getattr(importlib.import_module(module_name, __package__), attr_name)


def __getattr__(name: str) -> Any:
    return _resolve(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_IMPORTS))

def _redacted_status_todo_fields(fields: dict[str, Any]) -> dict[str, Any]:
    redacted = dict(fields)
    public_summary = _resolve("public_todo_summary")
    compact_text = _resolve("public_safe_compact_text")
    for key in ("user_todos", "agent_todos"):
        group = redacted.get(key)
        if not isinstance(group, dict):
            continue
        group_copy = public_summary(group)
        items: list[Any] = []
        for item in group_copy.get("items") or []:
            if not isinstance(item, dict):
                items.append(item)
                continue
            item_copy = dict(item)
            materials = item_copy.get("review_materials")
            if isinstance(materials, list):
                redacted_materials = []
                for material in materials:
                    if not isinstance(material, dict):
                        redacted_materials.append(material)
                        continue
                    material_copy = dict(material)
                    material_copy.pop("resolved_path", None)
                    if any(isinstance(value, str) and value
                           and compact_text(value, limit=len(value)) is None
                           for value in material_copy.values()):
                        continue
                    redacted_materials.append(material_copy)
                item_copy["review_materials"] = redacted_materials
            items.append(item_copy)
        group_copy["items"] = items
        redacted[key] = group_copy
    return redacted


def redacted_status_todo_fields(fields: dict[str, Any]) -> dict[str, Any]:
    return _redacted_status_todo_fields(fields)


def active_state_todo_fields(
    goal: dict[str, Any],
    *,
    runtime_root: Path | None = None,
    registry_path: Path | None = None,
    todo_snapshot: CanonicalTodoSnapshot | None = None,
    recommendation_history: RecommendationHistory | None = None,
    include_agent_next_actions: bool = False,
    rollout_events: Sequence[Mapping[str, Any]] | None = None,
    resolve_goal_local_path: Callable[..., Path | None],
    active_state_next_action_entries: Callable[..., list[str]],
    load_rollout_events: Callable[..., list[dict[str, Any]]],
    rollout_event_log_path: Callable[[Path, str], Path],
    max_todo_index_rollout_events_per_goal: int,
    parse_issue_meta_surface: Callable[[str], dict[str, Any] | None],
    backlog_hygiene_warning: Callable[..., dict[str, Any] | None],
    completed_todo_archive_warning: Callable[[dict[str, Any] | None], dict[str, Any] | None],
    state_projection_gap_warning: Callable[..., dict[str, Any] | None],
    redacted_status_todo_fields: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    todo_field_redactor = redacted_status_todo_fields or _redacted_status_todo_fields
    goal_id = str(goal.get("id") or "").strip()
    source_registry = None
    admission_goal: dict[str, Any] | None = goal
    if registry_path is not None and goal_id:
        try:
            source_registry, source_goal = _resolve("load_recommendation_source_goal")(
                registry_path, goal_id, runtime_root=runtime_root,
            )
        except (OSError, ValueError):
            # Status remains a read model when its source is unavailable. It
            # must not mint a write basis from a stale shared roster.
            admission_goal = None
        else:
            admission_goal = source_goal
            if source_goal is not None:
                goal = {**goal, **source_goal}
    # Inspect authority before the display file. A missing/stale projection is
    # not an empty Todo collection, and an unavailable provider must fail closed.
    if runtime_root is None or not goal_id:
        raise ValueError("canonical Todo status requires a runtime root and Goal identity")
    resume_rollout_events = _resolve("TodoResumeRolloutEvents")(
        rollout_events or [], runtime_root=runtime_root, goal_id=goal_id,
    )
    canonical = (todo_snapshot.read(runtime_root=runtime_root, goal_id=goal_id) if todo_snapshot is not None else
        _resolve("read_canonical_todos_if_promoted")(runtime_root=runtime_root, goal_id=goal_id,
            include_summary=True, rollout_events=resume_rollout_events))
    state_path = resolve_goal_local_path(goal.get("state_file"), goal, fallback_base=Path.cwd())
    try:
        state_text = state_path.read_text(encoding="utf-8") if state_path is not None else ""
    except OSError:
        state_text = ""
    except UnicodeError:
        state_text = ""
    next_action_entries = active_state_next_action_entries(state_text, limit=3)
    from ..turn_driver.replan_successor_publication import (
        project_settled_unpublished_replan_todo_fields,
    )
    from .goal_todo_projection import observe_todo_acceptance
    base_fields = project_settled_unpublished_replan_todo_fields(
        canonical=canonical,
        runtime_root=runtime_root,
        registry_path=source_registry or registry_path,
        goal_id=goal_id,
        rollout_events=resume_rollout_events,
    )
    fields = observe_todo_acceptance(base_fields, canonical,
        registry_path=source_registry, goal_id=goal_id)
    # Execution guidance must use the same canonical policy as the Todo read,
    # never the historical Markdown frontmatter or a registry default.
    fields["handoff_mode"] = canonical.get("handoff_mode")
    # Material existence is a local read projection, not persisted Todo state.
    # Derive it from the canonical text so stale display links cannot take over.
    extract_materials = _resolve("extract_review_materials")
    for key in ("user_todos", "agent_todos"):
        summary = fields.get(key)
        if not isinstance(summary, dict):
            continue
        for todo in summary.get("items") or []:
            if not isinstance(todo, dict):
                continue
            materials = extract_materials(str(todo.get("text") or ""),
                goal=goal, state_path=state_path)
            if materials:
                todo["review_materials"] = materials
    # An explicit canonical objective revision owns current intent. A scoped
    # check objective still cannot substitute for Goal intent. Keep this status
    # field as display content; admission uses the native revision and guard.
    acceptance = (fields.get("agent_todos") or {}).get("goal_acceptance_contract")
    revised_objective = ((acceptance or {}).get("goal_objective") or {}).get("objective")
    fields["goal_objective"] = _resolve("public_safe_compact_text")(
        revised_objective or _resolve("parse_state_frontmatter")(state_text).get("objective"), limit=1000,
    )
    issue_meta_surface = parse_issue_meta_surface(state_text)
    if issue_meta_surface:
        fields["issue_meta_surface"] = issue_meta_surface
    if next_action_entries:
        fields["active_state_next_action"] = next_action_entries[0]
        fields["active_state_next_action_entries"] = next_action_entries
    if goal_id and admission_goal is not None:
        source = _resolve("recommendation_source_context")(admission_goal, state_text,
            source_registry=source_registry, todo_fields=fields)
        fields["recommendation_context"] = source
        sole_agent = len(_resolve("registered_agent_ids_for_goal")(admission_goal)) == 1
        # Default multi-agent status needs source facts, not an RPC and full
        # journal scan per peer. Detail and sole-agent readback request routes.
        if include_agent_next_actions or sole_agent:
            # Binding uses full task facts, never a bounded display page.
            runs = _resolve("recommendation_runs")(runtime_root, goal_id, retained=recommendation_history)
            routes = _resolve("project_agent_next_actions")(goal, fields, source=source, runs=runs)
            if sole_agent and routes:
                fields["next_action_basis"] = routes[0]["next_action_basis"]
            if include_agent_next_actions and routes:
                fields["agent_next_actions"] = routes
    warning = backlog_hygiene_warning(
        state_text,
        agent_todos=fields.get("agent_todos") if isinstance(fields.get("agent_todos"), dict) else None,
    )
    if warning:
        fields["backlog_hygiene_warning"] = warning
    archive_warning = completed_todo_archive_warning(
        fields.get("agent_todos") if isinstance(fields.get("agent_todos"), dict) else None
    )
    if archive_warning:
        fields["completed_todo_archive_warning"] = archive_warning
    projection_gap = state_projection_gap_warning(
        state_text,
        user_todos=fields.get("user_todos") if isinstance(fields.get("user_todos"), dict) else None,
        agent_todos=fields.get("agent_todos") if isinstance(fields.get("agent_todos"), dict) else None,
    )
    if projection_gap:
        fields["state_projection_gap"] = projection_gap
    if fields:
        fields = todo_field_redactor(fields)
    return fields
