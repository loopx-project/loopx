"""Python transport facade for TypeScript-owned goal-frontier outcome continuity.

Per-agent material-outcome checkpoint lookup, missing-checkpoint and
outcome-checkpoint acceptance-gap evaluation, and completed-Todo chain cadence
live in ``loopx/control_plane/goals/goal_frontier/outcome_continuity_policy.ts``
under the ``goal.outcome_continuity.evaluate`` effect-runtime handler.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import Enum, StrEnum
from typing import Any, cast

from ...effect_runtime import effect_runtime_projection_result
from ..goal_vision_policy import COMPLETED_TODO_CHAIN_REPLAN_THRESHOLD

VISION_OUTCOME_CHECKPOINT_REQUIRED_TRIGGER = "vision_outcome_checkpoint_required"
VISION_CHECKPOINT_MISSING_TRIGGER = "vision_checkpoint_missing"
VISION_OUTCOME_CHECKPOINT_MATERIAL_OUTCOMES = {
    "outcome_gap",
    "outcome_progress",
    "primary_goal_outcome",
}
VISION_OUTCOME_CHECKPOINT_CONTINUATION_OUTCOMES = {
    "continue",
    "no_change",
    "replan",
}

_POLICY_METHOD = "goal.outcome_continuity.evaluate"
_POLICY_REQUEST_SCHEMA = "goal_outcome_continuity_policy_request_v0"
_POLICY_RESULT_SCHEMA = "goal_outcome_continuity_policy_result_v0"


class OutcomeCheckpointReason(StrEnum):
    CLAIM_MISSING = "final_outcome_claim_missing"
    INCOMPLETE = "final_outcome_checkpoint_incomplete"


def _wire_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, Enum):
        return _wire_value(value.value)
    if isinstance(value, str):
        return value
    if isinstance(value, Mapping):
        return {str(k): _wire_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_wire_value(item) for item in value]
    return str(value)


def _wire_dict(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, Mapping):
        return None
    return cast(dict[str, Any], _wire_value(value))


def _evaluate(operation: str, payload: dict[str, Any]) -> dict[str, Any]:
    result = effect_runtime_projection_result(
        _POLICY_METHOD,
        {
            "schema_version": _POLICY_REQUEST_SCHEMA,
            "operation": operation,
            **payload,
        },
    )
    if (
        not isinstance(result, dict)
        or result.get("schema_version") != _POLICY_RESULT_SCHEMA
        or result.get("operation") != operation
    ):
        raise ValueError(
            f"unexpected goal.outcome_continuity.evaluate result for {operation}"
        )
    return result


def latest_outcome_vision_checkpoint_from_status_payload(
    status_payload: dict[str, Any],
    *,
    goal_id: str,
    agent_id: str | None,
) -> dict[str, Any] | None:
    """Return the newest outcome-relevant per-agent vision checkpoint."""

    result = _evaluate(
        "latest_outcome_vision_checkpoint",
        {
            "status_payload": _wire_dict(status_payload) or {},
            "goal_id": str(goal_id),
            "agent_id": None if agent_id is None else str(agent_id),
        },
    )
    checkpoint = result.get("checkpoint")
    return cast(dict[str, Any], checkpoint) if isinstance(checkpoint, dict) else None


def outcome_vision_checkpoint_from_run(
    run: dict[str, Any],
    *,
    goal_id: str,
    agent_id: str | None,
) -> dict[str, Any] | None:
    """Project the same checkpoint facts for immediate and historical readback."""

    if not isinstance(run, Mapping):
        return None
    result = _evaluate(
        "outcome_vision_checkpoint_from_run",
        {
            "run": _wire_dict(run),
            "goal_id": str(goal_id),
            "agent_id": None if agent_id is None else str(agent_id),
        },
    )
    checkpoint = result.get("checkpoint")
    return cast(dict[str, Any], checkpoint) if isinstance(checkpoint, dict) else None


def acceptance_gaps_from_vision_checkpoint(
    checkpoint: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Convert a missing per-agent vision checkpoint into a frontier gap."""

    if not isinstance(checkpoint, Mapping):
        return []
    result = _evaluate(
        "acceptance_gaps_from_vision_checkpoint",
        {"checkpoint": _wire_dict(checkpoint)},
    )
    gaps = result.get("gaps")
    return [cast(dict[str, Any], item) for item in gaps if isinstance(item, dict)] if isinstance(gaps, list) else []


def acceptance_gaps_from_outcome_checkpoint(
    agent_vision: dict[str, Any] | None,
    checkpoint: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Require a fresh evidence-linked path decision after material closeout."""

    if not isinstance(agent_vision, Mapping) or not isinstance(checkpoint, Mapping):
        return []
    result = _evaluate(
        "acceptance_gaps_from_outcome_checkpoint",
        {
            "agent_vision": _wire_dict(agent_vision),
            "checkpoint": _wire_dict(checkpoint),
        },
    )
    gaps = result.get("gaps")
    return [cast(dict[str, Any], item) for item in gaps if isinstance(item, dict)] if isinstance(gaps, list) else []


def acceptance_gaps_from_todo_completion_checkpoint(
    agent_vision: dict[str, Any] | None,
    checkpoint: dict[str, Any] | None,
    *,
    agent_todo_summary: dict[str, Any] | None,
    agent_id: str | None,
    completed_todo_threshold: int = COMPLETED_TODO_CHAIN_REPLAN_THRESHOLD,
) -> list[dict[str, Any]]:
    """Require a checkpoint after a bounded chain of scoped completions."""

    if not agent_id:
        return []
    result = _evaluate(
        "acceptance_gaps_from_todo_completion_checkpoint",
        {
            "agent_vision": _wire_dict(agent_vision),
            "checkpoint": _wire_dict(checkpoint),
            "agent_todo_summary": _wire_dict(agent_todo_summary),
            "agent_id": str(agent_id),
            "completed_todo_threshold": int(completed_todo_threshold),
        },
    )
    gaps = result.get("gaps")
    return [cast(dict[str, Any], item) for item in gaps if isinstance(item, dict)] if isinstance(gaps, list) else []


def collect_outcome_continuity_gaps(
    *,
    status_payload: Mapping[str, Any],
    goal_id: str,
    agent_id: str | None,
    agent_vision: Mapping[str, Any] | None,
    missing_checkpoint: Mapping[str, Any] | None,
    agent_todo_summary: Mapping[str, Any] | None,
    include_todo_completion: bool,
    completed_todo_threshold: int = COMPLETED_TODO_CHAIN_REPLAN_THRESHOLD,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Compute missing-checkpoint, outcome-checkpoint, and completion-chain gaps in one crossing."""

    result = _evaluate(
        "collect_outcome_continuity_gaps",
        {
            "status_payload": _wire_dict(status_payload) or {},
            "goal_id": str(goal_id),
            "agent_id": None if agent_id is None else str(agent_id),
            "agent_vision": _wire_dict(agent_vision),
            "missing_checkpoint": _wire_dict(missing_checkpoint),
            "agent_todo_summary": _wire_dict(agent_todo_summary),
            "include_todo_completion": bool(include_todo_completion),
            "completed_todo_threshold": int(completed_todo_threshold),
        },
    )

    def _gaps(key: str) -> list[dict[str, Any]]:
        raw = result.get(key)
        return [cast(dict[str, Any], item) for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []

    return (
        _gaps("vision_checkpoint_gaps"),
        _gaps("outcome_checkpoint_gaps"),
        _gaps("todo_completion_gaps"),
    )
