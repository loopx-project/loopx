"""Python transport facade for TypeScript-owned goal-vision read model.

`todo_delta` parsing, newest active agent-vision lookup, vision acceptance and
successor gap synthesis, and CLI vision-audit view live in
``loopx/control_plane/goals/goal_vision_read_model_policy.ts`` under the
``goal.vision_read_model.project`` effect-runtime handler.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import Enum
from typing import Any, cast

from ..effect_runtime import effect_runtime_projection_result

# Shared read contract for both Todo wait projection and frontier decisions.
VISION_FRONTIER_TODO_DELTA_ACTIONS = frozenset(
    {"activate", "create", "reopen", "resume", "retain"}
)
VISION_TODO_DELTA_ID_LIMIT = 120
VISION_ACCEPTANCE_GAP_TRIGGER = "vision_acceptance_gap"
VISION_SUCCESSOR_GAP_TRIGGER = "vision_successor_required"
GOAL_ACCEPTANCE_HOLD_TRIGGERS = frozenset({"goal_acceptance_stale", "goal_acceptance_unbound"})
GOAL_OUTCOME_UNCOVERED_TRIGGER = "goal_outcome_uncovered"
COEXISTING_GOAL_ACCEPTANCE_TRIGGERS = frozenset({
    *GOAL_ACCEPTANCE_HOLD_TRIGGERS,
    GOAL_OUTCOME_UNCOVERED_TRIGGER,
})

_POLICY_METHOD = "goal.vision_read_model.project"
_POLICY_REQUEST_SCHEMA = "goal_vision_read_model_policy_request_v0"
_POLICY_RESULT_SCHEMA = "goal_vision_read_model_policy_result_v0"


def _compact_projection_text(value: Any, *, limit: int = 360) -> str | None:
    text = " ".join(str(value or "").strip().split())
    if not text:
        return None
    return text[:limit]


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
            f"unexpected goal.vision_read_model.project result for {operation}"
        )
    return result


def parse_vision_todo_delta_entries(entries: Any) -> list[tuple[str, str]]:
    """Parse ``action:todo_id`` vision todo_delta entries once for consumers."""

    if not entries:
        return []
    wire_entries = [item for item in entries if isinstance(item, str)]
    if not wire_entries:
        return []
    result = _evaluate(
        "parse_vision_todo_delta_entries",
        {"entries": wire_entries},
    )
    raw = result.get("entries")
    if not isinstance(raw, list):
        return []
    return [
        (str(pair[0]), str(pair[1]))
        for pair in raw
        if isinstance(pair, list) and len(pair) == 2
    ]


def latest_agent_vision_from_runs(
    runs: list[dict[str, Any]],
    *,
    goal_id: str,
    agent_id: str | None,
) -> dict[str, Any] | None:
    """Return the newest active vision from newest-first compact run records."""

    if not runs:
        return None
    result = _evaluate(
        "latest_agent_vision_from_runs",
        {
            "runs": _wire_value(runs),
            "goal_id": str(goal_id),
            "agent_id": None if agent_id is None else str(agent_id),
        },
    )
    vision = result.get("agent_vision")
    return cast(dict[str, Any], vision) if isinstance(vision, dict) else None


def acceptance_gaps_from_agent_vision(
    agent_vision: dict[str, Any] | None,
    *,
    goal_status: str | None = None,
) -> list[dict[str, Any]]:
    """Convert bounded vision replan triggers into goal-frontier gap records."""

    if not isinstance(agent_vision, Mapping):
        return []
    result = _evaluate(
        "acceptance_gaps_from_agent_vision",
        {
            "agent_vision": _wire_value(agent_vision),
            "goal_status": None if goal_status is None else str(goal_status),
        },
    )
    gaps = result.get("gaps")
    return [cast(dict[str, Any], item) for item in gaps if isinstance(item, dict)] if isinstance(gaps, list) else []


def cli_vision_audit_view(vision_continuation_audit: Mapping[str, object]) -> dict[str, object]:
    """Return the CLI-owned view of the complete Vision audit."""

    result = _evaluate(
        "cli_vision_audit_view",
        {"vision_continuation_audit": _wire_value(vision_continuation_audit)},
    )
    cli_audit = result.get("cli_audit")
    return cast(dict[str, object], cli_audit) if isinstance(cli_audit, dict) else {}
