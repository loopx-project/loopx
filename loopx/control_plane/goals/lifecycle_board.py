"""Read-only cross-Goal view over the derived artifact lifecycle projection.

Public-safety text/identity validation and registry roster lookup remain owned
here in Python; membership filtering, schema-gap accounting, per-Goal row
normalization, phase ranking, cross-Goal rollups, filtering, and pagination
are owned by ``lifecycle_board_policy.ts`` under ``goal.lifecycle_board.project``.
"""

from __future__ import annotations

from collections.abc import Iterable
from enum import Enum
from typing import Any

from ...agent_registry import normalize_registered_agents, registered_agent_ids_for_goal
from ...public_safe_text import ARTIFACT_LIFECYCLE_CATEGORIES, classify_private_text
from ..effect_runtime import effect_runtime_projection_result
from ..runtime.public_safety import public_safe_compact_text, validate_public_safe_value
from .artifact_lifecycle import (
    GOAL_ARTIFACT_LIFECYCLE_PROJECTION_SCHEMA_VERSION,
    PHASE_CLOSED,
    PHASE_CLOSING,
    PHASE_QUALIFYING,
    PHASE_STARTING,
    PHASE_WAITING_OWNER,
)

GLOBAL_GOAL_LIFECYCLE_BOARD_SCHEMA_VERSION = "global_goal_lifecycle_board_v0"
GLOBAL_GOAL_LIFECYCLE_GAP_SCHEMA_VERSION = "global_goal_lifecycle_gap_v0"
GOAL_LIFECYCLE_BOARD_POLICY_METHOD = "goal.lifecycle_board.project"
GOAL_LIFECYCLE_BOARD_POLICY_REQUEST_SCHEMA = "goal_lifecycle_board_policy_request_v0"
GOAL_LIFECYCLE_BOARD_POLICY_RESULT_SCHEMA = "goal_lifecycle_board_policy_result_v0"

# Display order only; a Goal moves between phases without a durable transition.
PHASE_ORDER = (
    PHASE_WAITING_OWNER,
    PHASE_QUALIFYING,
    PHASE_STARTING,
    PHASE_CLOSING,
    PHASE_CLOSED,
)
UNKNOWN_PHASE = "unknown"
GAP_PROJECTION_NOT_DERIVED = "projection_not_derived"


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _wire_str(value: Any) -> str | None:
    if isinstance(value, Enum):
        return value.value if isinstance(value.value, str) else None
    return value if isinstance(value, str) else None


def _label(value: Any, *, limit: int = 120) -> str | None:
    """Bound one already-derived label without widening the public boundary."""
    raw = _wire_str(value)
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        validate_public_safe_value(text)
    except ValueError:
        return None
    if classify_private_text(text, categories=ARTIFACT_LIFECYCLE_CATEGORIES) is not None:
        return None
    compact: str | None = public_safe_compact_text(text, limit=limit)
    return compact


def _identity(value: Any) -> str | None:
    """Validate one machine identity without truncating it."""
    raw = _wire_str(value)
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        validate_public_safe_value(text)
    except ValueError:
        return None
    if classify_private_text(text, categories=ARTIFACT_LIFECYCLE_CATEGORIES) is not None:
        return None
    return text


def _sanitize_projection(value: Any) -> dict[str, Any] | None:
    proj = _mapping(value)
    if not proj:
        return None
    raw_milestones = proj.get("milestones")
    milestones = (
        [
            {"id": _label(m.get("id"), limit=60), "reached": m.get("reached") is True}
            for m in raw_milestones
            if _mapping(m)
        ]
        if isinstance(raw_milestones, list)
        else None
    )
    guards = [
        {
            "id": _label(g.get("id"), limit=120),
            "kind": _label(g.get("kind"), limit=60),
            "owner": _label(g.get("owner"), limit=120),
            "blocked": g.get("blocked") is True,
        }
        for g in _list(proj.get("guards"))
        if _mapping(g)
    ]
    transitions = [
        {
            "target_phase": _label(t.get("target_phase"), limit=40),
            "precondition": _label(t.get("precondition")),
            "reason_codes": [
                code
                for item in _list(t.get("reason_codes"))
                if (code := _label(item, limit=60))
            ],
        }
        for t in _list(proj.get("next_transitions"))
        if _mapping(t)
    ]
    return {
        "schema_version": _wire_str(proj.get("schema_version")),
        "lifecycle_phase": _label(proj.get("lifecycle_phase"), limit=40),
        "milestones": milestones,
        "guards": guards,
        "next_transitions": transitions,
    }


def _goal_wire_entry(goal: dict[str, Any], *, include_roster: bool) -> dict[str, Any]:
    raw_id = goal.get("id")
    goal_id = _identity(raw_id)
    raw_id_text = _wire_str(raw_id)
    if raw_id_text is None and raw_id is not None:
        raw_id_text = str(raw_id)
    return {
        "goal_id": goal_id,
        "raw_goal_id": raw_id_text,
        "goal_status": _label(goal.get("status"), limit=40),
        "activation_state": _label(goal.get("activation_state"), limit=40),
        "registered_agents": (
            sorted(registered_agent_ids_for_goal(goal)) if include_roster else []
        ),
        "projection": (
            _sanitize_projection(goal.get("artifact_lifecycle"))
            if goal_id is not None
            else None
        ),
    }


def build_global_goal_lifecycle_board(
    status_payload: dict[str, Any] | None,
    *,
    limit: int = 50,
    phases: Iterable[str] | None = None,
    agent_id: str | None = None,
    member_goal_ids: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Aggregate every derived projection the status payload already carries."""
    bounded_limit = max(1, int(limit))
    status = _mapping(status_payload)
    goals = [
        goal
        for goal in _list(_mapping(status.get("run_history")).get("goals"))
        if _mapping(goal)
    ]
    agent_scope_requested = agent_id is not None
    requested_agents = (
        normalize_registered_agents(agent_id) if agent_scope_requested else []
    )
    wire_phases = [
        text
        for phase in (phases or ())
        if phase and (text := _wire_str(phase) or str(phase))
    ]
    wire_members = (
        sorted(
            {
                member_text
                for member in member_goal_ids
                if (
                    member_text := (
                        _wire_str(member)
                        if isinstance(member, Enum)
                        else (member if isinstance(member, str) else None)
                    )
                )
                is not None
            }
        )
        if member_goal_ids is not None
        else None
    )
    response = effect_runtime_projection_result(
        GOAL_LIFECYCLE_BOARD_POLICY_METHOD,
        {
            "schema_version": GOAL_LIFECYCLE_BOARD_POLICY_REQUEST_SCHEMA,
            "limit": bounded_limit,
            "phases": wire_phases,
            "agent_scope_requested": agent_scope_requested,
            "requested_agents": list(requested_agents),
            "member_goal_ids": wire_members,
            "goals": [
                _goal_wire_entry(goal, include_roster=agent_scope_requested)
                for goal in goals
            ],
        },
    )
    board = (
        response.get("board")
        if isinstance(response, dict)
        and response.get("schema_version") == GOAL_LIFECYCLE_BOARD_POLICY_RESULT_SCHEMA
        else None
    )
    if not isinstance(board, dict):
        raise RuntimeError("Invalid TypeScript goal lifecycle board policy response")
    try:
        validate_public_safe_value(board)
    except ValueError:
        # Fail closed: a board that cannot prove its own boundary is never
        # published as a partial board.
        raise ValueError("lifecycle board violates the public-safe boundary") from None
    return board


__all__ = [
    "GAP_PROJECTION_NOT_DERIVED",
    "GLOBAL_GOAL_LIFECYCLE_BOARD_SCHEMA_VERSION",
    "GLOBAL_GOAL_LIFECYCLE_GAP_SCHEMA_VERSION",
    "GOAL_ARTIFACT_LIFECYCLE_PROJECTION_SCHEMA_VERSION",
    "PHASE_ORDER",
    "build_global_goal_lifecycle_board",
]
