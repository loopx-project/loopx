"""Python facade for TypeScript-owned Goal artifact lifecycle projection."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ...public_safe_text import ARTIFACT_LIFECYCLE_CATEGORIES, classify_private_text
from ..effect_runtime import effect_runtime_result
from ..runtime.public_safety import public_safe_compact_text, validate_public_safe_value
from ..runtime.session_runtime import session_runtime_work_observation
from ..work_items.work_lane import WorkLaneObservation
from .acceptance_observation import build_goal_acceptance_observation

GOAL_ARTIFACT_LIFECYCLE_PROJECTION_SCHEMA_VERSION = "goal_artifact_lifecycle_projection_v0"
PHASE_STARTING = "starting"
PHASE_QUALIFYING = "qualifying"
PHASE_WAITING_OWNER = "waiting_owner"
PHASE_CLOSING = "closing"
PHASE_CLOSED = "closed"
GUARD_KIND_OWNER_DECISION = "owner_decision"
GUARD_KIND_EVIDENCE = "evidence_precondition"


def _compact_text(value: Any, *, limit: int = 240) -> str | None:
    """Validate the complete source before bounding any public label/ref."""
    if not isinstance(value, str):
        return None
    try:
        validate_public_safe_value(value)
    except ValueError:
        return None
    if classify_private_text(value, categories=ARTIFACT_LIFECYCLE_CATEGORIES) is not None:
        return None
    return public_safe_compact_text(value, limit=limit)


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def build_goal_artifact_lifecycle_projection(
    *,
    goal_id: str,
    goal: dict[str, Any] | None,
    user_todo_summary: dict[str, Any] | None = None,
    agent_todo_summary: dict[str, Any] | None = None,
    run_history: dict[str, Any] | None = None,
    work_observation: WorkLaneObservation | None = None,
    acceptance_gaps: list[Any] | None = None,
    agent_id: str | None = None,
    attention_item: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Derive the read-only lifecycle projection for one Goal."""
    goal_record = _mapping(goal)
    user_summary = _mapping(user_todo_summary)
    agent_summary = _mapping(agent_todo_summary)
    raw_history = _mapping(run_history)
    runs = list(_list(raw_history.get("latest_runs")))
    for context in _list(_mapping(raw_history.get("semantic_history")).get("agents")):
        for key in ("latest_material_milestone_run", "latest_agent_vision_run"):
            retained = _mapping(context).get(key)
            if _mapping(retained) and retained not in runs:
                runs.append(retained)
    history = {"latest_runs": [r for r in runs if _mapping(r) and r.get("goal_id") in (None, goal_id)]}
    observation = build_goal_acceptance_observation(
        {**goal_record, "id": goal_id, **history},
        attention_item if attention_item is not None else {"user_todos": user_summary},
    )
    work_payload = (
        {"lane": work_observation.lane, "next_action": work_observation.next_action, "must_attempt": work_observation.must_attempt}
        if work_observation is not None
        else None
    )
    result = effect_runtime_result(
        "goal.artifact_lifecycle.project",
        {
            "goal_id": goal_id,
            "goal": goal_record,
            "agent_todo_summary": agent_summary,
            "history": history,
            "observation": observation,
            "work_observation": work_payload,
            "acceptance_gaps": acceptance_gaps,
            "agent_id": agent_id,
        },
    )
    if not isinstance(result, Mapping):
        raise RuntimeError("TypeScript goal.artifact_lifecycle.project returned invalid payload")
    return dict(result)


def attach_goal_artifact_lifecycle_projections(
    payload: dict[str, Any], *, history: dict[str, Any]
) -> None:
    """Attach one bounded lifecycle projection to every projected Goal."""
    sources = {str(g.get("id")): g for g in _list(history.get("goals")) if _mapping(g)}
    items = _list(_mapping(payload.get("attention_queue")).get("items"))
    for goal in _list(_mapping(payload.get("run_history")).get("goals")):
        record = _mapping(goal)
        goal_id = str(record.get("id") or "").strip()
        if not goal_id:
            continue
        source = {**record, **sources.get(goal_id, {})}
        attention = _mapping(next((row for row in items if _mapping(row).get("goal_id") == goal_id), None))
        asset = _mapping(attention.get("project_asset"))
        frontier = _mapping(attention.get("goal_frontier_projection") or asset.get("goal_frontier_projection"))
        record["artifact_lifecycle"] = build_goal_artifact_lifecycle_projection(
            goal_id=goal_id,
            goal=source,
            user_todo_summary=_mapping(attention.get("user_todos") or asset.get("user_todos")),
            agent_todo_summary=_mapping(attention.get("agent_todos") or asset.get("agent_todos")),
            run_history=source,
            work_observation=session_runtime_work_observation(
                attention.get("session_runtime_projection") or asset.get("session_runtime_projection"),
                goal_id=goal_id,
            ),
            acceptance_gaps=frontier.get("acceptance_gaps") if "acceptance_gaps" in frontier else None,
            attention_item=attention,
        )


__all__ = [
    "GOAL_ARTIFACT_LIFECYCLE_PROJECTION_SCHEMA_VERSION", "GUARD_KIND_EVIDENCE",
    "GUARD_KIND_OWNER_DECISION", "PHASE_CLOSED", "PHASE_CLOSING", "PHASE_QUALIFYING",
    "PHASE_STARTING", "PHASE_WAITING_OWNER",
    "attach_goal_artifact_lifecycle_projections", "build_goal_artifact_lifecycle_projection",
]
