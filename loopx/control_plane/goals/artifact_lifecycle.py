"""Derived, read-only Goal artifact lifecycle projection.

Public-safety redaction stays owned here via ``validate_public_safe_value``,
``classify_private_text(..., categories=ARTIFACT_LIFECYCLE_CATEGORIES)``, and
``public_safe_compact_text``. Milestone reachability, guard projection,
lifecycle phase derivation, next-transition precedence, in-process acceptance
observation composition, and O(1) multi-goal batch projection are owned by
``artifact_lifecycle_policy.ts``.
"""

from __future__ import annotations

from enum import Enum
from typing import Any

from ...public_safe_text import ARTIFACT_LIFECYCLE_CATEGORIES, classify_private_text
from ..effect_runtime import effect_runtime_projection_result
from ..runtime.public_safety import public_safe_compact_text, validate_public_safe_value
from ..runtime.session_runtime import session_runtime_work_observation
from ..work_items.work_lane import WorkLaneObservation
from .acceptance_observation import (
    _prepare_goal_acceptance_facts,
    build_goal_acceptance_observation,
)

GOAL_ARTIFACT_LIFECYCLE_PROJECTION_SCHEMA_VERSION = "goal_artifact_lifecycle_projection_v0"
GOAL_ARTIFACT_LIFECYCLE_POLICY_METHOD = "goal.artifact_lifecycle.project"
GOAL_ARTIFACT_LIFECYCLE_POLICY_REQUEST_SCHEMA = "goal_artifact_lifecycle_policy_request_v0"
GOAL_ARTIFACT_LIFECYCLE_POLICY_RESULT_SCHEMA = "goal_artifact_lifecycle_policy_result_v0"

# Derived labels, not a stored enum. They name the operator's question, and a
# Goal may move between them without any durable transition.
PHASE_STARTING = "starting"
PHASE_QUALIFYING = "qualifying"
PHASE_WAITING_OWNER = "waiting_owner"
PHASE_CLOSING = "closing"
PHASE_CLOSED = "closed"

GUARD_KIND_OWNER_DECISION = "owner_decision"
GUARD_KIND_EVIDENCE = "evidence_precondition"

_DEFAULT_BUILD_ACCEPTANCE_OBSERVATION = build_goal_acceptance_observation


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


def _wire_str(value: Any) -> str | None:
    if isinstance(value, Enum):
        return value.value if isinstance(value.value, str) else None
    return value if isinstance(value, str) else None


def _sanitize_gap_rows(raw_gaps: list[Any]) -> list[dict[str, Any]]:
    return [
        {
            "kind": _compact_text(record.get("kind"), limit=120),
            "resolved_agent_id": _compact_text(record.get("agent_id") or record.get("owner"), limit=120),
        }
        for raw_gap in raw_gaps if (record := _mapping(raw_gap))
    ]


def _sanitize_precomputed_observation(observation: dict[str, Any]) -> dict[str, Any]:
    return {
        "guards": [
            {
                "kind": record.get("kind") if isinstance(record.get("kind"), str) else None,
                "todo_id": _compact_text(record.get("todo_id"), limit=120),
                "owner": _compact_text(record.get("owner"), limit=120),
                "decision_scope": _compact_text(record.get("decision_scope")),
                "evidence_required": bool(record.get("evidence_required")),
                "blocks_agent": _compact_text(record.get("blocks_agent"), limit=120),
            }
            for raw_guard in _list(observation.get("guards")) if (record := _mapping(raw_guard))
        ],
        "acceptance_gaps": _sanitize_gap_rows(_list(observation.get("acceptance_gaps"))),
        "missing_sources": [
            text for source in _list(observation.get("missing_sources"))
            if (text := _compact_text(source, limit=60))
        ],
    }


def _prepare_goal_artifact_lifecycle_facts(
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
    goal_record, user_summary, agent_summary = _mapping(goal), _mapping(user_todo_summary), _mapping(agent_todo_summary)
    raw_history = _mapping(run_history)
    runs = list(_list(raw_history.get("latest_runs")))
    # Reuse semantic evidence retained beyond the recent-run display window.
    for context in _list(_mapping(raw_history.get("semantic_history")).get("agents")):
        for key in ("latest_material_milestone_run", "latest_agent_vision_run"):
            retained = _mapping(context).get(key)
            if _mapping(retained) and retained not in runs:
                runs.append(retained)
    filtered_runs = [
        record for record in runs if _mapping(record) and record.get("goal_id") in (None, goal_id)
    ]
    obs_goal = {**goal_record, "id": goal_id, "latest_runs": filtered_runs}
    obs_item = attention_item if attention_item is not None else {"user_todos": user_summary}
    raw_open = agent_summary.get("open_count")
    raw_status = goal_record.get("status")
    facts: dict[str, Any] = {
        "goal_id": _compact_text(goal_id, limit=120) or "unknown",
        "goal_status": _wire_str(raw_status),
        "agent_open_count": raw_open if isinstance(raw_open, int) and not isinstance(raw_open, bool) else None,
        "agent_id": _compact_text(agent_id, limit=120),
        "milestone_runs": [
            {
                "delivery_outcome": _wire_str(record.get("delivery_outcome")),
                "evidence_ref": _compact_text(record.get("evidence_ref") or record.get("run_id") or record.get("generated_at"), limit=120),
                "recommended_action": _compact_text(record.get("recommended_action"), limit=160),
            }
            for record in filtered_runs
        ],
        "explicit_acceptance_gaps": _sanitize_gap_rows(_list(acceptance_gaps)) if acceptance_gaps is not None else None,
        "work_lane": _compact_text(work_observation.lane, limit=120) if work_observation is not None else None,
        "work_next_action": _compact_text(work_observation.next_action) if work_observation is not None else None,
        "work_must_attempt": bool(work_observation.must_attempt) if work_observation is not None else False,
    }
    if build_goal_acceptance_observation is _DEFAULT_BUILD_ACCEPTANCE_OBSERVATION:
        facts["acceptance_facts"], _ = _prepare_goal_acceptance_facts(obs_goal, obs_item, lifecycle_text=_compact_text)
    else:
        facts["precomputed_observation"] = _sanitize_precomputed_observation(
            _mapping(build_goal_acceptance_observation(obs_goal, obs_item))
        )
    return facts


def _invoke_policy(operation: str, payload: dict[str, Any]) -> dict[str, Any]:
    response = effect_runtime_projection_result(
        GOAL_ARTIFACT_LIFECYCLE_POLICY_METHOD,
        {"schema_version": GOAL_ARTIFACT_LIFECYCLE_POLICY_REQUEST_SCHEMA, "operation": operation, **payload},
    )
    if not isinstance(response, dict) or response.get("schema_version") != GOAL_ARTIFACT_LIFECYCLE_POLICY_RESULT_SCHEMA:
        raise RuntimeError("Invalid TypeScript goal artifact lifecycle policy response")
    return response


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
    facts = _prepare_goal_artifact_lifecycle_facts(
        goal_id=goal_id, goal=goal, user_todo_summary=user_todo_summary,
        agent_todo_summary=agent_todo_summary, run_history=run_history,
        work_observation=work_observation, acceptance_gaps=acceptance_gaps,
        agent_id=agent_id, attention_item=attention_item,
    )
    projection = _invoke_policy("project", {"goal": facts}).get("projection")
    if not isinstance(projection, dict):
        raise RuntimeError("Invalid TypeScript goal artifact lifecycle policy response")
    return projection


def attach_goal_artifact_lifecycle_projections(payload: dict[str, Any], *, history: dict[str, Any]) -> None:
    """Attach one bounded lifecycle projection to every projected Goal."""
    sources = {str(goal.get("id")): goal for goal in _list(history.get("goals")) if _mapping(goal)}
    items = _list(_mapping(payload.get("attention_queue")).get("items"))
    entries: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for goal in _list(_mapping(payload.get("run_history")).get("goals")):
        record = _mapping(goal)
        goal_id = str(record.get("id") or "").strip()
        if not goal_id:
            continue
        source = {**record, **sources.get(goal_id, {})}
        attention = _mapping(next((row for row in items if _mapping(row).get("goal_id") == goal_id), None))
        asset = _mapping(attention.get("project_asset"))
        frontier = _mapping(attention.get("goal_frontier_projection") or asset.get("goal_frontier_projection"))
        entries.append((record, _prepare_goal_artifact_lifecycle_facts(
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
        )))
    if not entries:
        return
    projections = _invoke_policy("project_batch", {"goals": [facts for _, facts in entries]}).get("projections")
    if not isinstance(projections, list) or len(projections) != len(entries) or any(not isinstance(p, dict) for p in projections):
        raise RuntimeError("Invalid TypeScript goal artifact lifecycle batch policy response")
    for (record, _facts), projection in zip(entries, projections, strict=True):
        record["artifact_lifecycle"] = projection


__all__ = [
    "GOAL_ARTIFACT_LIFECYCLE_PROJECTION_SCHEMA_VERSION",
    "GUARD_KIND_EVIDENCE",
    "GUARD_KIND_OWNER_DECISION",
    "PHASE_CLOSED",
    "PHASE_CLOSING",
    "PHASE_QUALIFYING",
    "PHASE_STARTING",
    "PHASE_WAITING_OWNER",
    "attach_goal_artifact_lifecycle_projections",
    "build_goal_artifact_lifecycle_projection",
]
