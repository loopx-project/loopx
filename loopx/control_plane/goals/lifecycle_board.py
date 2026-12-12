"""Python facade for TypeScript-owned cross-Goal lifecycle board projection."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..effect_runtime import effect_runtime_result
from ..runtime.public_safety import validate_public_safe_value
from .artifact_lifecycle import (
    PHASE_CLOSED,
    PHASE_CLOSING,
    PHASE_QUALIFYING,
    PHASE_STARTING,
    PHASE_WAITING_OWNER,
)

GLOBAL_GOAL_LIFECYCLE_BOARD_SCHEMA_VERSION = "global_goal_lifecycle_board_v0"
GLOBAL_GOAL_LIFECYCLE_GAP_SCHEMA_VERSION = "global_goal_lifecycle_gap_v0"
PHASE_ORDER = (PHASE_WAITING_OWNER, PHASE_QUALIFYING, PHASE_STARTING, PHASE_CLOSING, PHASE_CLOSED)
UNKNOWN_PHASE = "unknown"
GAP_PROJECTION_NOT_DERIVED = "projection_not_derived"


def build_global_goal_lifecycle_board(
    status_payload: dict[str, Any] | None,
    *,
    limit: int = 50,
    phases: list[str] | None = None,
    agent_id: str | None = None,
    member_goal_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Aggregate every derived projection the status payload already carries."""
    run_history = status_payload.get("run_history") if isinstance(status_payload, Mapping) else None
    raw_goals = run_history.get("goals") if isinstance(run_history, Mapping) else None
    sliced_status = {"run_history": {"goals": raw_goals if isinstance(raw_goals, list) else []}}
    result = effect_runtime_result(
        "goal.lifecycle_board.project",
        {
            "status_payload": sliced_status,
            "limit": int(limit),
            "phases": list(phases) if phases is not None else None,
            "agent_id": agent_id,
            "member_goal_ids": sorted(member_goal_ids) if member_goal_ids is not None else None,
        },
    )
    if not isinstance(result, Mapping):
        raise RuntimeError("TypeScript goal.lifecycle_board.project returned invalid payload")
    board = dict(result)
    try:
        validate_public_safe_value(board)
    except ValueError:
        raise ValueError("lifecycle board violates the public-safe boundary") from None
    return board


__all__ = [
    "GAP_PROJECTION_NOT_DERIVED",
    "GLOBAL_GOAL_LIFECYCLE_BOARD_SCHEMA_VERSION",
    "GLOBAL_GOAL_LIFECYCLE_GAP_SCHEMA_VERSION",
    "PHASE_ORDER",
    "build_global_goal_lifecycle_board",
]
