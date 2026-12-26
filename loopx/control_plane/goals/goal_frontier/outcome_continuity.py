"""Python facade for TypeScript-owned goal frontier outcome continuity policy."""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Any

from ...effect_runtime import effect_runtime_result
from ...work_items.autonomous_replan_ack import accepted_blocked_replan_history_indexes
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


class OutcomeCheckpointReason(StrEnum):
    CLAIM_MISSING = "final_outcome_claim_missing"
    INCOMPLETE = "final_outcome_checkpoint_incomplete"


def _call(operation: str, **params: object) -> dict[str, Any]:
    result = effect_runtime_result("goal.outcome_continuity.evaluate", {"operation": operation, **params})
    if not isinstance(result, Mapping):
        raise RuntimeError("TypeScript goal.outcome_continuity.evaluate returned invalid payload")
    return dict(result)


def _outcome_checkpoint_runs_for_goal(
    status_payload: dict[str, Any],
    *,
    goal_id: str,
    agent_id: str | None,
) -> list[dict[str, Any]]:
    run_history = status_payload.get("run_history")
    goals = run_history.get("goals") if isinstance(run_history, dict) else None
    goal = next(
        (item for item in (goals if isinstance(goals, list) else []) if isinstance(item, dict) and str(item.get("id") or "") == goal_id),
        None,
    )
    semantic_history = goal.get("semantic_history") if isinstance(goal, dict) else None
    if agent_id and isinstance(semantic_history, dict):
        contexts = semantic_history.get("agents")
        context = next(
            (item for item in (contexts if isinstance(contexts, list) else []) if isinstance(item, dict) and str(item.get("agent_id") or "").strip() == agent_id),
            None,
        )
        checkpoint_run = context.get("latest_outcome_vision_checkpoint_run") if isinstance(context, dict) else None
        return [checkpoint_run] if isinstance(checkpoint_run, dict) else []
    latest_runs = goal.get("latest_runs") if isinstance(goal, dict) else None
    runs = [item for item in latest_runs if isinstance(item, dict)] if isinstance(latest_runs, list) else []
    administrative = accepted_blocked_replan_history_indexes(runs)
    return [run for index, run in enumerate(runs) if index not in administrative]


def latest_outcome_vision_checkpoint_from_status_payload(
    status_payload: dict[str, Any],
    *,
    goal_id: str,
    agent_id: str | None,
) -> dict[str, Any] | None:
    """Return the newest outcome-relevant per-agent vision checkpoint."""

    runs = _outcome_checkpoint_runs_for_goal(status_payload, goal_id=goal_id, agent_id=agent_id)
    if not runs:
        return None
    checkpoint = _call("latest_outcome_vision_checkpoint", runs=runs, goal_id=goal_id, agent_id=agent_id).get("checkpoint")
    return dict(checkpoint) if isinstance(checkpoint, Mapping) else None


def outcome_vision_checkpoint_from_run(
    run: dict[str, Any], *, goal_id: str, agent_id: str | None,
) -> dict[str, Any] | None:
    """Project the same checkpoint facts for immediate and historical readback."""

    checkpoint = _call("outcome_vision_checkpoint_from_run", run=run, goal_id=goal_id, agent_id=agent_id).get("checkpoint")
    return dict(checkpoint) if isinstance(checkpoint, Mapping) else None


def acceptance_gaps_from_vision_checkpoint(checkpoint: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Convert a missing per-agent vision checkpoint into a frontier gap."""

    if not isinstance(checkpoint, dict):
        return []
    return list(_call("acceptance_gaps_from_vision_checkpoint", checkpoint=checkpoint)["gaps"])


def acceptance_gaps_from_outcome_checkpoint(
    agent_vision: dict[str, Any] | None,
    checkpoint: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Require a fresh evidence-linked path decision after material closeout."""

    if not isinstance(agent_vision, dict) or not isinstance(checkpoint, dict):
        return []
    return list(_call("acceptance_gaps_from_outcome_checkpoint", agent_vision=agent_vision, checkpoint=checkpoint)["gaps"])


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
    return list(
        _call(
            "acceptance_gaps_from_todo_completion_checkpoint",
            agent_vision=agent_vision,
            checkpoint=checkpoint,
            agent_todo_summary=agent_todo_summary,
            agent_id=agent_id,
            completed_todo_threshold=int(completed_todo_threshold),
        )["gaps"]
    )
