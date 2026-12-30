from __future__ import annotations

import json
from collections.abc import Mapping
from enum import Enum
from pathlib import Path
from typing import Any, Optional, cast
from collections.abc import Callable

from ..effect_runtime import effect_runtime_projection_result
from ..goals.goal_vision import compact_goal_vision_packet

RUNTIME_RUN_COMPACTION_METHOD = "runtime.run_compaction.project"
RUNTIME_RUN_COMPACTION_REQUEST_SCHEMA = "runtime_run_compaction_request_v0"
RUNTIME_RUN_COMPACTION_RESULT_SCHEMA = "runtime_run_compaction_result_v0"

RUN_BASE_COMPACT_FIELDS = (
    "generated_at",
    "run_id",
    "turn_instance_id",
    "replan_obligation_id",
    "goal_id",
    "goal_ref",
    "parent_run_id",
    "spawned_by_goal_id",
    "agent_role",
    "classification",
    "agent_id",
    "agent_lane",
    "progress_scope",
    "todo_id",
    "progress_observation",
    "blocked_retry",
    "delivery_batch_scale",
    "delivery_outcome",
    "lifecycle_phase",
    "lifecycle_flags",
    "recommended_action",
    "health_check",
    "result_status",
    "approval_state",
    "active_task_count",
    "active_priorities",
    "cache_check",
    "project_map",
    "json_exists",
    "markdown_exists",
    "usage",
)

LifecycleFlags = Callable[[Optional[dict[str, Any]]], list[str]]
PrimaryLifecyclePhase = Callable[..., str]
TextCompactor = Callable[..., Any]
RunProjection = Callable[[dict[str, Any]], Optional[dict[str, Any]]]
SubagentRunCompactor = Callable[..., Optional[dict[str, Any]]]


HUMAN_REWARD_LESSON_STRUCTURED_SCOPE_FIELDS = (
    "todo_id",
    "todo_ids",
    "claimed_by",
    "agent_id",
    "task_class",
    "capability_id",
    "capability_ids",
    "required_capabilities",
    "work_lane",
    "action_kind",
    "target_key",
    "scope_key",
    "scope_keys",
    "target_scopes",
    "decision_scope",
)
HUMAN_REWARD_LESSON_SCOPE_FIELDS = (*HUMAN_REWARD_LESSON_STRUCTURED_SCOPE_FIELDS, "target", "scope")


def _wire_value(value: Any) -> Any:
    if isinstance(value, Enum):
        return _wire_value(value.value)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Mapping):
        return {str(key): _wire_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_wire_value(item) for item in value]
    return value


def _call_policy(operation: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    response = effect_runtime_projection_result(
        RUNTIME_RUN_COMPACTION_METHOD,
        {
            "schema_version": RUNTIME_RUN_COMPACTION_REQUEST_SCHEMA,
            "operation": operation,
            **payload,
        },
    )
    if (
        not isinstance(response, Mapping)
        or response.get("schema_version") != RUNTIME_RUN_COMPACTION_RESULT_SCHEMA
    ):
        raise RuntimeError("TypeScript runtime.run_compaction.project returned an invalid response")
    result = response.get("result")
    return cast(dict[str, Any], result) if isinstance(result, dict) else None


def compact_human_reward(reward: Any) -> dict[str, Any] | None:
    if not isinstance(reward, dict):
        return None
    return _call_policy("compact_human_reward", {"value": _wire_value(reward)})


def compact_operator_gate(operator_gate: Any) -> dict[str, Any] | None:
    if not isinstance(operator_gate, dict):
        return None
    return _call_policy("compact_operator_gate", {"value": _wire_value(operator_gate)})


def compact_operator_gate_resume_contract(contract: Any) -> dict[str, Any] | None:
    if not isinstance(contract, dict):
        return None
    return _call_policy("compact_operator_gate_resume_contract", {"value": _wire_value(contract)})


def compact_controller_readiness(readiness: Any) -> dict[str, Any] | None:
    if not isinstance(readiness, dict):
        return None
    return _call_policy("compact_controller_readiness", {"value": _wire_value(readiness)})


def compact_vision_checkpoint(checkpoint: Any) -> dict[str, Any] | None:
    if not isinstance(checkpoint, dict):
        return None
    return _call_policy("compact_vision_checkpoint", {"value": _wire_value(checkpoint)})


def compact_quota_monitor_event(run: dict[str, Any]) -> dict[str, Any] | None:
    """Project both indexRecordFor's flat poll and the full event, never its payload."""
    if not isinstance(run, dict) or run.get("classification") != "quota_monitor_poll":
        return None
    return _call_policy("compact_quota_monitor_event", {"run": _wire_value(run)})


def compact_quota_monitor_target(run: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(run, dict) or str(run.get("classification") or "") != "quota_monitor_poll":
        return None
    return _call_policy("compact_quota_monitor_target", {"run": _wire_value(run)})


def compact_replan_ack_feedback(run: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(run, dict) or not isinstance(run.get("autonomous_replan_noop"), dict):
        return None
    return _call_policy("compact_replan_ack_feedback", {"run": _wire_value(run)})


def _needs_projection(run: dict[str, Any]) -> bool:
    return run.get("classification") == "quota_monitor_poll" or any(
        isinstance(run.get(key), dict)
        for key in (
            "vision_checkpoint", "autonomous_replan_noop", "human_reward", "operator_gate",
            "operator_gate_resume_contract", "controller_readiness",
        )
    )


_MAX_BATCH_ROWS = 8
_MAX_BATCH_BYTES = 64 * 1024


def project_run_fields(
    runs: list[dict[str, Any]], priority: tuple[str, ...],
) -> list[dict[str, Any] | None]:
    """Batch only the runs already crossing the boundary. Preserve sparse positions."""
    projected: list[dict[str, Any] | None] = [None] * len(runs)
    pending: list[tuple[int, dict[str, Any]]] = []

    def flush() -> None:
        if len(pending) == 1:
            index, row = pending[0]
            projected[index] = _call_policy("compact_run_fields", {"run": row, "lifecycle_priority": priority})
        else:
            result = _call_policy("compact_run_batch", {
                "runs": [row for _, row in pending], "lifecycle_priority": priority,
            })
            items = result.get("items") if result else None
            if not isinstance(items, list) or len(items) != len(pending):
                raise RuntimeError("Incomplete compact run batch")
            for (index, _), fields in zip(pending, items, strict=True):
                projected[index] = fields
        for index, _ in pending:
            item = projected[index]
            if not isinstance(item, dict) or not isinstance(item.get("lifecycle_flags"), list) or not isinstance(
                item.get("lifecycle_phase"), str
            ):
                raise RuntimeError("Invalid compact run fields")
        pending.clear()

    size = 0
    for index, run in enumerate(runs):
        if not _needs_projection(run):
            continue
        row = _wire_value(run)
        # Limit work per dispatch. An individually large run still uses the
        # existing single-record snapshot transport, without combining it.
        length = 0
        if len(runs) > 1:
            length = len(json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        if pending and (len(pending) == _MAX_BATCH_ROWS or size + length > _MAX_BATCH_BYTES):
            flush()
            size = 0
        pending.append((index, row))
        size += length
    if pending:
        flush()
    return projected


def compact_run_base(
    run: dict[str, Any],
    *,
    run_compact_fields: tuple[str, ...],
    fields: dict[str, Any] | None,
    run_lifecycle_flags: LifecycleFlags,
    primary_lifecycle_phase: PrimaryLifecyclePhase,
    compact_autonomous_replan_ack: RunProjection,
    public_safe_compact_text: TextCompactor,
    compact_subagent_run: SubagentRunCompactor,
    max_subagent_activity_items: int,
) -> dict[str, Any]:
    compact = {field: run[field] for field in run_compact_fields if field in run}
    if fields is not None:
        # Recorded lifecycle values take precedence independently, including null.
        for key, value in fields.items():
            compact.setdefault(key, value)
    else:
        flags = run_lifecycle_flags(run)
        compact.setdefault("lifecycle_phase", primary_lifecycle_phase(flags, fallback="run_recorded"))
        compact.setdefault("lifecycle_flags", flags)
        if vision := compact_goal_vision_packet(run.get("agent_vision")):
            compact["agent_vision"] = vision

    replan_ack = compact_autonomous_replan_ack(run)
    if replan_ack:
        compact["autonomous_replan_ack"] = replan_ack

    merge_decision = public_safe_compact_text(run.get("merge_decision"), limit=240)
    if merge_decision:
        compact["merge_decision"] = merge_decision

    subagents = [
        child
        for child in (
            compact_subagent_run(
                child_run,
                parent_goal_id=str(run.get("goal_id") or ""),
                parent_run_id=str(run.get("run_id") or run.get("generated_at") or ""),
            )
            for child_run in (run.get("subagents") or [])
            if isinstance(child_run, dict)
        )
        if child
    ]
    if subagents:
        compact["subagents"] = subagents[:max_subagent_activity_items]
        compact["subagent_count"] = len(subagents)

    attach_run_recommendation(compact, run)
    return compact


def attach_run_recommendation(compact: dict[str, Any], run: dict[str, Any]) -> None:
    """Keep a journal path only with its qualified recommendation."""
    if isinstance(run.get("recommended_action_resolution"), dict):
        from ..work_items.recommendation_source_io import recommendation_run_decision

        if recommendation_run_decision(run) is not None:
            compact["recommended_action_resolution"] = dict(run["recommended_action_resolution"])
            if "json_path" in run:
                compact["json_path"] = run["json_path"]


def attach_run_summary_projections(
    compact: dict[str, Any],
    run: dict[str, Any],
    *,
    compact_session_runtime_projection_from_run: RunProjection,
) -> dict[str, Any]:
    """Attach optional read-path summaries to a compact run payload."""
    result = dict(compact)

    session_projection = compact_session_runtime_projection_from_run(run)
    if session_projection:
        result["session_runtime_projection"] = session_projection

    return result
