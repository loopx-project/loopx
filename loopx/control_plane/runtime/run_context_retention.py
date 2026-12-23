"""Python transport facade for TypeScript-owned run-context retention policy.

Per-agent semantic-slot selection, minimal settlement qualification, and
lane-scoped recent-run window selection live in
``loopx/control_plane/runtime/run_context_retention_policy.ts`` under the
``runtime.run_context_retention.project`` effect-runtime handler.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from enum import Enum
from typing import Any, cast

from ..effect_runtime import effect_runtime_projection_result
from ..work_items.autonomous_replan_ack import AUTONOMOUS_REPLAN_PERIODIC_LOOKBACK
from ..work_items.replan_history_codec import REPLAN_HISTORY_NEUTRAL_CLASSIFICATIONS
from .time import now_utc_iso

GOAL_SEMANTIC_HISTORY_SCHEMA_VERSION = "goal_semantic_history_v0"
SEMANTIC_CONTEXT_RUN_FIELDS = (
    "latest_lane_step_run",
    "latest_agent_vision_run",
    "latest_vision_checkpoint_run",
    "latest_outcome_vision_checkpoint_run",
    "latest_autonomous_replan_ack_run",
    "latest_replan_ack_feedback_run",
    "latest_material_milestone_run",
    "latest_evidence_delivery_run",
)
SEMANTIC_CONTEXT_RUN_PAYLOAD_FIELDS = {
    "latest_lane_step_run": ("generated_at", "json_path", "goal_id", "agent_id", "recommended_action_resolution"),
    "latest_agent_vision_run": (
        "generated_at",
        "agent_id",
        "agent_vision",
    ),
    "latest_vision_checkpoint_run": (
        "generated_at",
        "agent_id",
        "vision_checkpoint",
    ),
    "latest_outcome_vision_checkpoint_run": (
        "generated_at",
        "agent_id",
        "agent_vision",
        "vision_checkpoint",
    ),
    "latest_autonomous_replan_ack_run": (
        "generated_at",
        "agent_id",
        "autonomous_replan_ack",
    ),
    "latest_replan_ack_feedback_run": (
        "generated_at",
        "agent_id",
        "replan_ack_feedback",
    ),
    "latest_material_milestone_run": (
        "generated_at",
        "agent_id",
        "classification",
        "delivery_outcome",
    ),
    "latest_evidence_delivery_run": (
        "generated_at",
        "run_id",
        "goal_id",
        "agent_id",
        "todo_id",
        "delivery_outcome",
        "progress_observation",
    ),
}
OWNER_CORRECTION_RUN_PAYLOAD_FIELDS = (
    "generated_at",
    "agent_id",
    "classification",
    "human_reward",
)

_POLICY_METHOD = "runtime.run_context_retention.project"
_POLICY_REQUEST_SCHEMA = "run_context_retention_policy_request_v0"
_POLICY_RESULT_SCHEMA = "run_context_retention_policy_result_v0"

RunCompactor = Callable[[dict[str, Any]], dict[str, Any]]


# Both TS selectors return indexes into the original list. Project the fields
# they read (including qualifySettlementHistory), never the retained payload.
# An empty projection preserves record presence even for an empty mapping.
_ACK_FIELDS = {"recorded": None, "semantic_delta": {"accepted": None}}
_TARGET_FIELDS = {"agent_id": None}
_LANE_FIELDS = {
    "agent_id": None,
    "classification": None,
    "monitor_target": _TARGET_FIELDS,
    "monitor_event": {"monitor_target": _TARGET_FIELDS},
    "autonomous_replan_ack": _ACK_FIELDS,
}
_SEMANTIC_FIELDS = {
    **dict.fromkeys((
        "agent_id", "classification", "todo_id", "goal_id", "turn_instance_id",
        "delivery_outcome", "replan_obligation_id", "settlement_identity",
    )),
    "human_reward": {},
    "replan_ack_feedback": {},
    "agent_vision": {"agent_id": None},
    "recommended_action_resolution": {"recommended_action_source": None, "step_revision": None},
    "vision_checkpoint": {
        **dict.fromkeys(("agent_id", "decision", "satisfied", "schema_version", "delivery_boundary")),
        "triggers": {"kind": None, "delivery_outcome": None},
    },
    "autonomous_replan_ack": {
        "schema_version": None,
        "recorded": None,
        "semantic_delta": dict.fromkeys((
            "accepted", "schema_version", "obligation_id", "observation_fingerprint",
            "outcomes", "satisfying_outcomes",
        )),
    },
    "progress_observation": dict.fromkeys((
        "schema_version", "result_class", "work_item_id", "blocker_id", "evidence_ids", "fingerprint",
    )),
    "blocked_retry": dict.fromkeys((
        "schema_version", "source", "todo_id", "observed_at", "due_at", "resume_when",
    )),
}


def _wire_value(value: Any, fields: Mapping[str, Any] | None = None) -> Any:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, Enum):
        return _wire_value(value.value, fields)
    if isinstance(value, str):
        return value
    if isinstance(value, Mapping):
        if fields is not None:
            return {key: _wire_value(value[key], nested) for key, nested in fields.items() if key in value}
        return {str(k): _wire_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_wire_value(item, fields) for item in value]
    return str(value)


def _wire_runs(runs: list[dict[str, Any]], fields: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [cast(dict[str, Any], _wire_value(run, fields)) for run in runs]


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
            f"unexpected runtime.run_context_retention.project result for {operation}"
        )
    return result


def goal_semantic_history_from_runs(
    runs: list[dict[str, Any]],
) -> dict[str, Any]:
    """Select time-bounded control semantics from newest-first run history.

    The result grows with participating agents and currently waiting Todos,
    not heartbeat count. Recent drill-down rows remain a separate strictly
    bounded list.
    """

    observed_at = now_utc_iso()
    if not runs:
        return {
            "schema_version": GOAL_SEMANTIC_HISTORY_SCHEMA_VERSION,
            "active_blocked_retry_runs": [],
            "agents": [],
        }

    result = _evaluate(
        "select_semantic_history",
        {
            "runs": _wire_runs(runs, _SEMANTIC_FIELDS),
            "observed_at": observed_at,
        },
    )

    agents: list[dict[str, Any]] = []
    raw_agents = result.get("agents")
    if isinstance(raw_agents, list):
        for entry in raw_agents:
            if not isinstance(entry, dict):
                continue
            agent_id = entry.get("agent_id")
            if not isinstance(agent_id, str) or not agent_id:
                continue
            context: dict[str, Any] = {"agent_id": agent_id}
            retired_idx = entry.get("vision_retired_run_index")
            if isinstance(retired_idx, int) and 0 <= retired_idx < len(runs):
                context["vision_retired_at"] = runs[retired_idx].get("generated_at")
            slot_indexes = entry.get("slot_indexes")
            if isinstance(slot_indexes, dict):
                for field in SEMANTIC_CONTEXT_RUN_FIELDS:
                    idx = slot_indexes.get(field)
                    if isinstance(idx, int) and 0 <= idx < len(runs):
                        context[field] = runs[idx]
            agents.append(context)

    raw_retry = result.get("active_blocked_retry_indexes")
    active_blocked_retry_runs = [
        runs[idx]
        for idx in (raw_retry if isinstance(raw_retry, list) else [])
        if isinstance(idx, int) and 0 <= idx < len(runs)
    ]

    semantic_history: dict[str, Any] = {
        "schema_version": GOAL_SEMANTIC_HISTORY_SCHEMA_VERSION,
        "active_blocked_retry_runs": active_blocked_retry_runs,
        "agents": agents,
    }
    correction_idx = result.get("latest_owner_correction_index")
    if isinstance(correction_idx, int) and 0 <= correction_idx < len(runs):
        semantic_history["latest_owner_correction_run"] = runs[correction_idx]
    return semantic_history


def iter_goal_semantic_history_runs(value: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Enumerate retained Run references without reselecting or limiting history.

    The filesystem adapter uses this shape-owned traversal to observe artifacts
    after semantic reduction, including evidence outside the recent-run window.
    """
    for context in value.get("agents", []):
        for field in SEMANTIC_CONTEXT_RUN_FIELDS:
            run = context.get(field)
            if isinstance(run, dict):
                yield run
    yield from value.get("active_blocked_retry_runs", [])
    correction = value.get("latest_owner_correction_run")
    if isinstance(correction, dict):
        yield correction


def compact_goal_semantic_history(
    value: Any,
    *,
    compact_run: RunCompactor,
) -> dict[str, Any] | None:
    """Compact selected semantic runs through the canonical run compactor."""

    if not isinstance(value, dict):
        return None
    agents: list[dict[str, Any]] = []
    for raw_context in value.get("agents") or []:
        if not isinstance(raw_context, dict):
            continue
        agent_id = str(raw_context.get("agent_id") or "").strip()
        if not agent_id:
            continue
        context: dict[str, Any] = {"agent_id": agent_id}
        retired_at = str(raw_context.get("vision_retired_at") or "").strip()
        if retired_at:
            context["vision_retired_at"] = retired_at
        for field in SEMANTIC_CONTEXT_RUN_FIELDS:
            run = raw_context.get(field)
            if isinstance(run, dict):
                compacted_run = compact_run(run)
                context[field] = {
                    key: compacted_run[key]
                    for key in SEMANTIC_CONTEXT_RUN_PAYLOAD_FIELDS[field]
                    if key in compacted_run
                }
        if len(context) > 1:
            agents.append(context)

    compact: dict[str, Any] = {
        "schema_version": GOAL_SEMANTIC_HISTORY_SCHEMA_VERSION,
        "agents": agents,
    }
    compact["active_blocked_retry_runs"] = [
        compact_run(run)
        for run in value.get("active_blocked_retry_runs") or []
        if isinstance(run, dict)
    ]
    owner_correction_run = value.get("latest_owner_correction_run")
    if isinstance(owner_correction_run, dict):
        compacted_run = compact_run(owner_correction_run)
        compact["latest_owner_correction_run"] = {
            key: compacted_run[key]
            for key in OWNER_CORRECTION_RUN_PAYLOAD_FIELDS
            if key in compacted_run
        }
    return compact if agents or "latest_owner_correction_run" in compact else None


def latest_runs_with_agent_context(
    runs: list[dict[str, Any]],
    *,
    limit: int,
    agent_lane_id: str | None = None,
) -> list[dict[str, Any]]:
    """Return a strict recent-run drill-down window plus optional agent-lane context."""

    bounded = max(0, limit)
    if not runs or not agent_lane_id:
        return list(runs[:bounded])

    result = _evaluate(
        "select_latest_runs_window",
        {
            "runs": _wire_runs(runs, _LANE_FIELDS),
            "limit": bounded,
            "agent_lane_id": str(agent_lane_id),
            "periodic_lookback": AUTONOMOUS_REPLAN_PERIODIC_LOOKBACK,
            "neutral_classifications": sorted(REPLAN_HISTORY_NEUTRAL_CLASSIFICATIONS),
        },
    )
    raw_indexes = result.get("selected_indexes")
    return [
        runs[idx]
        for idx in (raw_indexes if isinstance(raw_indexes, list) else [])
        if isinstance(idx, int) and 0 <= idx < len(runs)
    ]
