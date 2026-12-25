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

from ..effect_runtime import EffectRuntimeRejected, effect_runtime_projection_result
from ..work_items.autonomous_replan_ack import AUTONOMOUS_REPLAN_PERIODIC_LOOKBACK, compact_autonomous_replan_ack
from ..work_items.replan_history_codec import REPLAN_HISTORY_NEUTRAL_CLASSIFICATIONS
from .run_compaction import RUN_BASE_COMPACT_FIELDS, attach_run_recommendation, compact_replan_ack_feedback
from .time import now_utc_iso

GOAL_SEMANTIC_HISTORY_SCHEMA_VERSION = "goal_semantic_history_v0"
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
_VISION_FIELDS = ("agent_vision", "vision_checkpoint")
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


_PLAIN_SCALARS = frozenset((str, int, float, bool, type(None)))
_PROGRESS_OUTCOMES = frozenset(("outcome_progress", "primary_goal_outcome"))
_QUOTA_CLASSIFICATION_PREFIXES = ("quota_slot_", "quota_scheduler_")
_SEMANTIC_SLOT_KEYS = (
    "human_reward",
    "recommended_action_resolution",
    "vision_checkpoint",
    "agent_vision",
    "autonomous_replan_ack",
    "replan_ack_feedback",
    "delivery_outcome",
    "progress_observation",
    "blocked_retry",
)
_BASE_VISION_CHECKPOINT_FIELDS = {
    "agent_id": None,
    "decision": None,
    "satisfied": None,
    "triggers": {"kind": None},
}
_BASE_PROGRESS_OBSERVATION_FIELDS = dict.fromkeys((
    "schema_version", "result_class", "work_item_id", "evidence_ids",
))
_SEMANTIC_BASE_FIELDS = {
    **dict.fromkeys(("agent_id", "classification", "todo_id", "delivery_outcome")),
    "human_reward": {},
    "replan_ack_feedback": {},
    "agent_vision": {"agent_id": None},
    "recommended_action_resolution": {"recommended_action_source": None, "step_revision": None},
    "vision_checkpoint": _BASE_VISION_CHECKPOINT_FIELDS,
    "autonomous_replan_ack": _ACK_FIELDS,
}


def _wire_value(value: Any, fields: Mapping[str, Any] | None = None) -> Any:
    value_type = type(value)
    if value_type in _PLAIN_SCALARS:
        return value
    if value_type is dict:
        if fields is not None:
            return {key: _wire_value(value[key], nested) for key, nested in fields.items() if key in value}
        return {str(k): _wire_value(v) for k, v in value.items()}
    if value_type is list:
        return [_wire_value(item, fields) for item in value]
    if isinstance(value, Enum):
        return _wire_value(value.value, fields)
    if isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Mapping):
        if fields is not None:
            return {key: _wire_value(value[key], nested) for key, nested in fields.items() if key in value}
        return {str(k): _wire_value(v) for k, v in value.items()}
    if isinstance(value, (tuple, set, frozenset)):
        return [_wire_value(item, fields) for item in value]
    return str(value)


def _is_truthy_wire_value(value: Any) -> bool:
    if isinstance(value, Enum):
        value = value.value
    if value is None or value is False or value == "":
        return False
    if type(value) in (int, float):
        return value != 0
    if isinstance(value, (list, tuple, set, frozenset, Mapping)):
        return len(value) > 0
    return True


def _wire_semantic_runs(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Project only fields the TS selector can read for each row, keeping indexes aligned."""

    wired: list[dict[str, Any]] = []
    seen_agents: set[str] = set()
    for run in runs:
        if not isinstance(run, Mapping):
            wired.append(cast(dict[str, Any], _wire_value(run, _SEMANTIC_FIELDS)))
            continue

        raw_agent = run.get("agent_id")
        raw_cls = run.get("classification")
        # Quota-bookkeeping rows with no semantic slot keys can only establish an
        # agent's first insertion position in the TS contexts map; subsequent rows
        # for an already-seen exact agent_id string carry no readable state.
        if (
            type(raw_cls) is str
            and raw_cls.startswith(_QUOTA_CLASSIFICATION_PREFIXES)
            and not any(key in run for key in _SEMANTIC_SLOT_KEYS)
        ):
            if raw_agent is None or raw_agent == "":
                wired.append({})
            elif type(raw_agent) is str:
                if raw_agent in seen_agents:
                    wired.append({})
                else:
                    seen_agents.add(raw_agent)
                    wired.append({"agent_id": raw_agent})
            else:
                wired.append({"agent_id": _wire_value(raw_agent)})
            continue

        if type(raw_agent) is str and raw_agent:
            seen_agents.add(raw_agent)

        # qualifySettlementHistory only inspects rows carrying blocked_retry or
        # a truthy replan_obligation_id; omit qualification-only fields elsewhere.
        if "blocked_retry" in run or _is_truthy_wire_value(run.get("replan_obligation_id")):
            wired.append(cast(dict[str, Any], _wire_value(run, _SEMANTIC_FIELDS)))
            continue

        row = cast(dict[str, Any], _wire_value(run, _SEMANTIC_BASE_FIELDS))
        if "progress_observation" in run:
            outcome = run.get("delivery_outcome")
            if isinstance(outcome, Enum):
                outcome = outcome.value
            if type(outcome) is str and outcome in _PROGRESS_OUTCOMES:
                row["progress_observation"] = _wire_value(
                    run["progress_observation"], _BASE_PROGRESS_OBSERVATION_FIELDS
                )
        wired.append(row)
    return wired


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
            "runs": _wire_semantic_runs(runs),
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
                for field in SEMANTIC_CONTEXT_RUN_PAYLOAD_FIELDS:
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
        for field in SEMANTIC_CONTEXT_RUN_PAYLOAD_FIELDS:
            run = context.get(field)
            if isinstance(run, dict):
                yield run
    yield from value.get("active_blocked_retry_runs", [])
    correction = value.get("latest_owner_correction_run")
    if isinstance(correction, dict):
        yield correction


def _project_visions(packets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    try:
        projections = _evaluate("compact_semantic_visions", {"runs": packets}).get("runs")
    except EffectRuntimeRejected as error:
        # Individually valid packets can jointly exceed the snapshot transport.
        if error.diagnostic_code != "request_too_large" or len(packets) < 2:
            raise
        mid = len(packets) // 2
        return _project_visions(packets[:mid]) + _project_visions(packets[mid:])
    if not isinstance(projections, list) or len(projections) != len(packets):
        raise ValueError("Invalid retained vision batch length")
    for packet, result in zip(packets, projections, strict=True):
        if (not isinstance(result, dict) or not result.keys() <= packet.keys()
                or not all(isinstance(item, dict) for item in result.values())):
            raise ValueError("Invalid retained vision projection")
    return projections


def compact_goal_semantic_history(
    value: Any,
    *,
    compact_run: RunCompactor,
) -> dict[str, Any] | None:
    """Project retained fields with their own codecs. Retries retain full run context."""

    if not isinstance(value, dict):
        return None
    packets: list[dict[str, Any]] = []
    targets: list[dict[str, Any]] = []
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
        for field, fields in SEMANTIC_CONTEXT_RUN_PAYLOAD_FIELDS.items():
            run = raw_context.get(field)
            if not isinstance(run, dict):
                continue
            slot = {key: run[key] for key in fields if key in run and key in RUN_BASE_COMPACT_FIELDS}
            context[field] = slot
            if "recommended_action_resolution" in fields:
                attach_run_recommendation(slot, run)
                context[field] = {key: slot[key] for key in fields if key in slot}
            if "autonomous_replan_ack" in fields and (ack := compact_autonomous_replan_ack(run)):
                slot["autonomous_replan_ack"] = ack
            if "replan_ack_feedback" in fields and (feedback := compact_replan_ack_feedback(run)):
                slot["replan_ack_feedback"] = feedback
            packet = {key: run[key] for key in _VISION_FIELDS if key in fields and isinstance(run.get(key), dict)}
            if packet:
                packets.append(_wire_value(packet))
                targets.append(slot)
        if len(context) > 1:
            agents.append(context)

    if packets:
        for target, result in zip(targets, _project_visions(packets), strict=True):
            target.update(result)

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
