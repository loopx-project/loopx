from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Optional, cast

from ..effect_runtime import effect_runtime_result
from .json_clone import clone_json_value

RUNTIME_RUN_COMPACTION_METHOD = "runtime.run_compaction.project"
RUNTIME_RUN_COMPACTION_REQUEST_SCHEMA = "runtime_run_compaction_request_v0"
RUNTIME_RUN_COMPACTION_RESULT_SCHEMA = "runtime_run_compaction_result_v0"
_MAX_BATCH_ITEMS = 512
_SUBOBJECT_ONLY_FIELDS = frozenset({
    "vision_checkpoint",
    "human_reward",
    "operator_gate",
    "operator_gate_resume_contract",
    "controller_readiness",
})
_batch_fields_cache: ContextVar[dict[tuple[int, tuple[str, ...]], dict[str, Any]] | None] = ContextVar(
    "run_compaction_batch_fields_cache", default=None,
)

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

CompactProjection = Callable[[Any], Optional[dict[str, Any]]]
LifecycleFlags = Callable[[Optional[dict[str, Any]]], list[str]]
PrimaryLifecyclePhase = Callable[..., str]
TextCompactor = Callable[..., Any]
RunProjection = Callable[[dict[str, Any]], Optional[dict[str, Any]]]
ValueProjection = Callable[[Any], Optional[dict[str, Any]]]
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
    response = effect_runtime_result(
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


def _batch_fields_for_run(
    run: Mapping[str, Any],
    *,
    use_default_reward: bool = True,
    use_default_gate: bool = True,
    use_default_resume: bool = True,
    use_default_readiness: bool = True,
) -> list[str]:
    fields: list[str] = []
    if isinstance(run.get("vision_checkpoint"), dict):
        fields.append("vision_checkpoint")
    if str(run.get("classification") or "") == "quota_monitor_poll":
        fields.append("monitor_target")
    if run.get("classification") == "quota_monitor_poll":
        fields.append("monitor_event")
    if isinstance(run.get("autonomous_replan_noop"), dict):
        fields.append("replan_ack_feedback")
    if use_default_reward and isinstance(run.get("human_reward"), dict):
        fields.append("human_reward")
    if use_default_gate and isinstance(run.get("operator_gate"), dict):
        fields.append("operator_gate")
    if use_default_resume and isinstance(run.get("operator_gate_resume_contract"), dict):
        fields.append("operator_gate_resume_contract")
    if use_default_readiness and isinstance(run.get("controller_readiness"), dict):
        fields.append("controller_readiness")
    return fields


def _wire_run_for_fields(run: Mapping[str, Any], include_fields: list[str]) -> dict[str, Any]:
    if include_fields and all(field in _SUBOBJECT_ONLY_FIELDS for field in include_fields):
        return {field: _wire_value(run[field]) for field in include_fields if field in run}
    return cast(dict[str, Any], _wire_value(run))


def _call_batch_policy(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    response = effect_runtime_result(
        RUNTIME_RUN_COMPACTION_METHOD,
        {
            "schema_version": RUNTIME_RUN_COMPACTION_REQUEST_SCHEMA,
            "operation": "compact_run_fields_batch",
            "items": items,
        },
    )
    if (
        not isinstance(response, Mapping)
        or response.get("schema_version") != RUNTIME_RUN_COMPACTION_RESULT_SCHEMA
        or not isinstance(response.get("result"), list)
        or len(response["result"]) != len(items)
    ):
        raise RuntimeError("TypeScript runtime.run_compaction.project returned an invalid batch response")
    return [cast(dict[str, Any], item) if isinstance(item, dict) else {} for item in response["result"]]


@contextmanager
def run_compaction_scope(runs: Iterable[Mapping[str, Any]]) -> Iterator[None]:
    """Prefetch compact_run_fields for distinct runs in one TS IPC call per chunk."""
    retained_refs: list[Mapping[str, Any]] = []
    pending: list[tuple[tuple[int, tuple[str, ...]], Mapping[str, Any], list[str]]] = []
    seen: set[tuple[int, tuple[str, ...]]] = set()
    for run in runs:
        if not isinstance(run, Mapping):
            continue
        fields = _batch_fields_for_run(run)
        if not fields:
            continue
        key = (id(run), tuple(fields))
        if key in seen:
            continue
        seen.add(key)
        retained_refs.append(run)
        pending.append((key, run, fields))
    cache: dict[tuple[int, tuple[str, ...]], dict[str, Any]] = {}
    if len(pending) >= 2:
        for start in range(0, len(pending), _MAX_BATCH_ITEMS):
            chunk = pending[start : start + _MAX_BATCH_ITEMS]
            wire_items = [
                {"run": _wire_run_for_fields(run, fields), "include_fields": fields}
                for _, run, fields in chunk
            ]
            results = _call_batch_policy(wire_items)
            for (key, _, _), compacted in zip(chunk, results, strict=True):
                cache[key] = compacted
    token = _batch_fields_cache.set(cache)
    try:
        yield
    finally:
        _batch_fields_cache.reset(token)
        retained_refs.clear()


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


def compact_run_base(
    run: dict[str, Any],
    *,
    run_compact_fields: tuple[str, ...],
    run_lifecycle_flags: LifecycleFlags,
    primary_lifecycle_phase: PrimaryLifecyclePhase,
    compact_human_reward: CompactProjection,
    compact_operator_gate: CompactProjection,
    compact_autonomous_replan_ack: RunProjection,
    compact_operator_gate_resume_contract: CompactProjection,
    compact_controller_readiness: CompactProjection,
    public_safe_compact_text: TextCompactor,
    compact_subagent_run: SubagentRunCompactor,
    max_subagent_activity_items: int,
    compact_agent_vision: ValueProjection | None = None,
) -> dict[str, Any]:
    compact = {field: run[field] for field in run_compact_fields if field in run}
    flags = run_lifecycle_flags(run)
    compact.setdefault("lifecycle_phase", primary_lifecycle_phase(flags, fallback="run_recorded"))
    compact.setdefault("lifecycle_flags", flags)

    agent_vision = compact_agent_vision(run.get("agent_vision")) if compact_agent_vision else None
    if agent_vision:
        compact["agent_vision"] = agent_vision

    use_default_reward = compact_human_reward is globals()["compact_human_reward"]
    use_default_gate = compact_operator_gate is globals()["compact_operator_gate"]
    use_default_resume = (
        compact_operator_gate_resume_contract is globals()["compact_operator_gate_resume_contract"]
    )
    use_default_readiness = compact_controller_readiness is globals()["compact_controller_readiness"]

    batch_fields = _batch_fields_for_run(
        run,
        use_default_reward=use_default_reward,
        use_default_gate=use_default_gate,
        use_default_resume=use_default_resume,
        use_default_readiness=use_default_readiness,
    )
    batched: dict[str, Any] = {}
    if batch_fields:
        scope_cache = _batch_fields_cache.get()
        cache_key = (id(run), tuple(batch_fields))
        if scope_cache is not None and cache_key in scope_cache:
            batched = cast(dict[str, Any], clone_json_value(scope_cache[cache_key]))
        else:
            batched = (
                _call_policy(
                    "compact_run_fields",
                    {"run": _wire_run_for_fields(run, batch_fields), "include_fields": batch_fields},
                )
                or {}
            )
    for field_name in ("vision_checkpoint", "monitor_target", "monitor_event"):
        if field_name in batched:
            compact[field_name] = batched[field_name]

    reward = batched.get("human_reward") if use_default_reward else compact_human_reward(run.get("human_reward"))
    if reward:
        compact["human_reward"] = reward

    operator_gate = (
        batched.get("operator_gate") if use_default_gate else compact_operator_gate(run.get("operator_gate"))
    )
    if operator_gate:
        compact["operator_gate"] = operator_gate

    replan_ack = compact_autonomous_replan_ack(run)
    if replan_ack:
        compact["autonomous_replan_ack"] = replan_ack

    replan_feedback = batched.get("replan_ack_feedback")
    if replan_feedback:
        compact["replan_ack_feedback"] = replan_feedback

    resume_contract = (
        batched.get("operator_gate_resume_contract")
        if use_default_resume
        else compact_operator_gate_resume_contract(run.get("operator_gate_resume_contract"))
    )
    if resume_contract:
        compact["operator_gate_resume_contract"] = resume_contract

    readiness = (
        batched.get("controller_readiness")
        if use_default_readiness
        else compact_controller_readiness(run.get("controller_readiness"))
    )
    if readiness:
        compact["controller_readiness"] = readiness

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
