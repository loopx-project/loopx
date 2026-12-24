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
_COMBINED_FIELDS = {
    **_SEMANTIC_FIELDS,
    "monitor_target": _TARGET_FIELDS,
    "monitor_event": {"monitor_target": _TARGET_FIELDS},
}
_OUTCOME_GAP = "outcome_gap"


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


def _wire_scalar(value: Any) -> Any:
    if value is None or type(value) in (str, bool, int, float):
        return value
    return _wire_value(value)


def _project_lane_monitor_fields(
    run: Mapping[str, Any],
    projected: dict[str, Any],
) -> None:
    raw_target = run.get("monitor_target")
    if isinstance(raw_target, Mapping):
        if "agent_id" in raw_target and raw_target["agent_id"] is not None:
            projected["monitor_target"] = {"agent_id": _wire_scalar(raw_target["agent_id"])}
        return
    if raw_target is not None:
        projected["monitor_target"] = _wire_scalar(raw_target)
    raw_event = run.get("monitor_event")
    if isinstance(raw_event, Mapping):
        nested_target = raw_event.get("monitor_target")
        if isinstance(nested_target, Mapping):
            if "agent_id" in nested_target and nested_target["agent_id"] is not None:
                projected["monitor_event"] = {
                    "monitor_target": {"agent_id": _wire_scalar(nested_target["agent_id"])}
                }
        elif nested_target is not None:
            projected["monitor_event"] = {"monitor_target": _wire_scalar(nested_target)}
    elif raw_event is not None:
        projected["monitor_event"] = _wire_scalar(raw_event)


def _project_lane_run(run: Any) -> dict[str, Any]:
    if not isinstance(run, Mapping):
        return cast(dict[str, Any], _wire_value(run, _LANE_FIELDS))
    projected: dict[str, Any] = {}
    has_top_agent = False
    raw_agent = run.get("agent_id")
    if raw_agent is not None:
        agent_val = _wire_scalar(raw_agent)
        projected["agent_id"] = agent_val
        has_top_agent = isinstance(agent_val, str) and bool(agent_val.strip())
    raw_classification = run.get("classification")
    if raw_classification is not None:
        projected["classification"] = _wire_scalar(raw_classification)
    if not has_top_agent:
        _project_lane_monitor_fields(run, projected)
    raw_ack = run.get("autonomous_replan_ack")
    if isinstance(raw_ack, Mapping):
        ack_out: dict[str, Any] = {}
        if "recorded" in raw_ack and raw_ack["recorded"] is not None:
            ack_out["recorded"] = _wire_scalar(raw_ack["recorded"])
        raw_delta = raw_ack.get("semantic_delta")
        if isinstance(raw_delta, Mapping):
            if "accepted" in raw_delta and raw_delta["accepted"] is not None:
                ack_out["semantic_delta"] = {"accepted": _wire_scalar(raw_delta["accepted"])}
        elif raw_delta is not None:
            ack_out["semantic_delta"] = _wire_scalar(raw_delta)
        if ack_out:
            projected["autonomous_replan_ack"] = ack_out
    elif raw_ack is not None:
        projected["autonomous_replan_ack"] = _wire_scalar(raw_ack)
    return projected


def _project_semantic_run(
    run: Any,
    *,
    include_lane_fields: bool = False,
) -> dict[str, Any]:
    if not isinstance(run, Mapping):
        fallback_fields = _COMBINED_FIELDS if include_lane_fields else _SEMANTIC_FIELDS
        return cast(dict[str, Any], _wire_value(run, fallback_fields))
    projected: dict[str, Any] = {}
    has_top_agent = False
    raw_agent = run.get("agent_id")
    if raw_agent is not None:
        agent_val = _wire_scalar(raw_agent)
        projected["agent_id"] = agent_val
        has_top_agent = isinstance(agent_val, str) and bool(agent_val.strip())
    raw_todo = run.get("todo_id")
    todo_val = _wire_scalar(raw_todo) if raw_todo is not None else None
    if todo_val is not None:
        projected["todo_id"] = todo_val
    if include_lane_fields or todo_val:
        raw_classification = run.get("classification")
        if raw_classification is not None:
            projected["classification"] = _wire_scalar(raw_classification)
    if include_lane_fields and not has_top_agent:
        _project_lane_monitor_fields(run, projected)
    raw_outcome = run.get("delivery_outcome")
    outcome_val = _wire_scalar(raw_outcome) if raw_outcome is not None else None
    if outcome_val is not None:
        projected["delivery_outcome"] = outcome_val
    raw_replan = run.get("replan_obligation_id")
    replan_val = _wire_scalar(raw_replan) if raw_replan is not None else None
    if replan_val is not None:
        projected["replan_obligation_id"] = replan_val
    is_replan_qualification = (
        todo_val is None and bool(replan_val) and outcome_val == _OUTCOME_GAP
    )
    has_blocked_retry = "blocked_retry" in run
    if is_replan_qualification:
        raw_goal = run.get("goal_id")
        if raw_goal is not None:
            projected["goal_id"] = _wire_scalar(raw_goal)
        if "settlement_identity" in run and run["settlement_identity"] is not None:
            projected["settlement_identity"] = _wire_value(run["settlement_identity"])
    if is_replan_qualification or has_blocked_retry:
        raw_turn = run.get("turn_instance_id")
        if raw_turn is not None:
            projected["turn_instance_id"] = _wire_scalar(raw_turn)
    if has_blocked_retry:
        projected["blocked_retry"] = _wire_value(
            run["blocked_retry"], _SEMANTIC_FIELDS["blocked_retry"]
        )
    raw_reward = run.get("human_reward")
    if isinstance(raw_reward, Mapping):
        projected["human_reward"] = {}
    elif raw_reward is not None:
        projected["human_reward"] = _wire_scalar(raw_reward)
    raw_feedback = run.get("replan_ack_feedback")
    if isinstance(raw_feedback, Mapping):
        projected["replan_ack_feedback"] = {}
    elif raw_feedback is not None:
        projected["replan_ack_feedback"] = _wire_scalar(raw_feedback)
    raw_vision = run.get("agent_vision")
    if isinstance(raw_vision, Mapping):
        if has_top_agent or raw_vision.get("agent_id") is None:
            projected["agent_vision"] = {}
        else:
            projected["agent_vision"] = {"agent_id": _wire_scalar(raw_vision["agent_id"])}
    elif raw_vision is not None:
        projected["agent_vision"] = _wire_scalar(raw_vision)
    raw_resolution = run.get("recommended_action_resolution")
    if isinstance(raw_resolution, Mapping):
        resolution_out: dict[str, Any] = {}
        if raw_resolution.get("recommended_action_source") is not None:
            resolution_out["recommended_action_source"] = _wire_scalar(
                raw_resolution["recommended_action_source"]
            )
        if raw_resolution.get("step_revision") is not None:
            resolution_out["step_revision"] = _wire_scalar(raw_resolution["step_revision"])
        projected["recommended_action_resolution"] = resolution_out
    elif raw_resolution is not None:
        projected["recommended_action_resolution"] = _wire_scalar(raw_resolution)
    raw_checkpoint = run.get("vision_checkpoint")
    if isinstance(raw_checkpoint, Mapping):
        if is_replan_qualification:
            projected["vision_checkpoint"] = _wire_value(
                raw_checkpoint, _SEMANTIC_FIELDS["vision_checkpoint"]
            )
        else:
            checkpoint_out: dict[str, Any] = {}
            if not has_top_agent and raw_checkpoint.get("agent_id") is not None:
                checkpoint_out["agent_id"] = _wire_scalar(raw_checkpoint["agent_id"])
            if raw_checkpoint.get("decision") is not None:
                checkpoint_out["decision"] = _wire_scalar(raw_checkpoint["decision"])
            if raw_checkpoint.get("satisfied") is not None:
                checkpoint_out["satisfied"] = _wire_scalar(raw_checkpoint["satisfied"])
            raw_triggers = raw_checkpoint.get("triggers")
            if isinstance(raw_triggers, (list, tuple)):
                checkpoint_out["triggers"] = [
                    (
                        {"kind": _wire_scalar(trigger["kind"])}
                        if isinstance(trigger, Mapping) and trigger.get("kind") is not None
                        else ({} if isinstance(trigger, Mapping) else _wire_scalar(trigger))
                    )
                    for trigger in raw_triggers
                ]
            elif raw_triggers is not None:
                checkpoint_out["triggers"] = _wire_value(raw_triggers, {"kind": None})
            projected["vision_checkpoint"] = checkpoint_out
    elif raw_checkpoint is not None:
        projected["vision_checkpoint"] = _wire_scalar(raw_checkpoint)
    raw_ack = run.get("autonomous_replan_ack")
    if isinstance(raw_ack, Mapping):
        if is_replan_qualification:
            projected["autonomous_replan_ack"] = _wire_value(
                raw_ack, _SEMANTIC_FIELDS["autonomous_replan_ack"]
            )
        else:
            ack_out: dict[str, Any] = {}
            if raw_ack.get("recorded") is not None:
                ack_out["recorded"] = _wire_scalar(raw_ack["recorded"])
            raw_delta = raw_ack.get("semantic_delta")
            if isinstance(raw_delta, Mapping):
                if raw_delta.get("accepted") is not None:
                    ack_out["semantic_delta"] = {"accepted": _wire_scalar(raw_delta["accepted"])}
            elif raw_delta is not None:
                ack_out["semantic_delta"] = _wire_scalar(raw_delta)
            if ack_out:
                projected["autonomous_replan_ack"] = ack_out
    elif raw_ack is not None:
        projected["autonomous_replan_ack"] = _wire_scalar(raw_ack)
    raw_progress = run.get("progress_observation")
    if isinstance(raw_progress, Mapping):
        if is_replan_qualification or has_blocked_retry:
            projected["progress_observation"] = _wire_value(
                raw_progress, _SEMANTIC_FIELDS["progress_observation"]
            )
        else:
            progress_out: dict[str, Any] = {}
            for field_name in ("schema_version", "result_class", "work_item_id"):
                if raw_progress.get(field_name) is not None:
                    progress_out[field_name] = _wire_scalar(raw_progress[field_name])
            if raw_progress.get("evidence_ids") is not None:
                progress_out["evidence_ids"] = _wire_value(raw_progress["evidence_ids"])
            projected["progress_observation"] = progress_out
    elif raw_progress is not None:
        projected["progress_observation"] = _wire_scalar(raw_progress)
    return projected


def _wire_runs(runs: list[dict[str, Any]], fields: Mapping[str, Any]) -> list[dict[str, Any]]:
    if fields is _SEMANTIC_FIELDS:
        return [_project_semantic_run(run, include_lane_fields=False) for run in runs]
    if fields is _COMBINED_FIELDS:
        return [_project_semantic_run(run, include_lane_fields=True) for run in runs]
    if fields is _LANE_FIELDS:
        return [_project_lane_run(run) for run in runs]
    return [cast(dict[str, Any], _wire_value(run, fields)) for run in runs]


def _decode_semantic_history_result(
    runs: list[dict[str, Any]],
    result: Mapping[str, Any],
) -> dict[str, Any]:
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
    return _decode_semantic_history_result(runs, result)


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


def latest_runs_and_semantic_history(
    runs: list[dict[str, Any]],
    *,
    limit: int,
    agent_lane_id: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Select the recent-run window and semantic history in one runtime crossing."""

    bounded = max(0, limit)
    if not runs:
        return (
            [],
            {
                "schema_version": GOAL_SEMANTIC_HISTORY_SCHEMA_VERSION,
                "active_blocked_retry_runs": [],
                "agents": [],
            },
        )
    if not agent_lane_id:
        return list(runs[:bounded]), goal_semantic_history_from_runs(runs)
    result = _evaluate(
        "select_window_and_semantic_history",
        {
            "runs": _wire_runs(runs, _COMBINED_FIELDS),
            "observed_at": now_utc_iso(),
            "limit": bounded,
            "agent_lane_id": str(agent_lane_id),
            "periodic_lookback": AUTONOMOUS_REPLAN_PERIODIC_LOOKBACK,
            "neutral_classifications": sorted(REPLAN_HISTORY_NEUTRAL_CLASSIFICATIONS),
        },
    )
    raw_indexes = result.get("selected_indexes")
    latest_runs = [
        runs[idx]
        for idx in (raw_indexes if isinstance(raw_indexes, list) else [])
        if isinstance(idx, int) and 0 <= idx < len(runs)
    ]
    return latest_runs, _decode_semantic_history_result(runs, result)
