from __future__ import annotations

from collections.abc import Callable, Set as AbstractSet
from typing import Any, Optional

from ..effect_runtime import effect_runtime_projection_result
from ..runtime.session_runtime import session_runtime_projection_attention

_ATTENTION_ROUTING_METHOD = "work_item.attention_routing.evaluate"
_ATTENTION_ROUTING_REQUEST_SCHEMA = "work_item_attention_routing_request_v0"


AttentionItemBuilder = Callable[..., dict[str, Any]]
AttentionFieldsBuilder = Callable[[Optional[dict[str, Any]]], dict[str, Any]]
GoalLifecycleFields = Callable[[dict[str, Any], Optional[dict[str, Any]]], dict[str, Any]]
LatestRun = Callable[[dict[str, Any]], Optional[dict[str, Any]]]
LegacyRuntimeGoalAttention = Callable[
    [dict[str, Any], Optional[dict[str, Any]], dict[str, Any]],
    Optional[dict[str, Any]],
]
OperatorQuestionBuilder = Callable[[str, str], str]
OperatorQuestionNormalizer = Callable[..., str | None]
RunHasExternalEvidenceWatchSignal = Callable[[dict[str, Any]], bool]
SessionRuntimeProjectionFromRun = Callable[[Optional[dict[str, Any]]], Optional[dict[str, Any]]]
PublicSafeText = Callable[..., Optional[str]]


def goal_attention(
    goal: dict[str, Any],
    *,
    latest_run: LatestRun,
    readiness_attention_fields: AttentionFieldsBuilder,
    operator_gate_attention_fields: AttentionFieldsBuilder,
    dreaming_attention_fields: AttentionFieldsBuilder,
    goal_lifecycle_fields: GoalLifecycleFields,
    legacy_runtime_goal_attention: LegacyRuntimeGoalAttention,
    compact_session_runtime_projection_from_run: SessionRuntimeProjectionFromRun,
    public_safe_compact_text: PublicSafeText,
    attention_item: AttentionItemBuilder,
    run_has_external_evidence_watch_signal: RunHasExternalEvidenceWatchSignal,
    default_operator_question: OperatorQuestionBuilder,
    normalize_operator_question: OperatorQuestionNormalizer,
    monitor_signal_waiting_on: str,
    default_operator_gate: str,
    planned_controller_opt_in_recommended_action: str,
    connected_adapter_statuses: AbstractSet[str],
    connected_delivery_adapter_statuses: AbstractSet[str],
    registry_waiting_on_overrides: AbstractSet[str],
    blocking_classifications: AbstractSet[str],
    user_or_controller_classifications: AbstractSet[str],
    codex_ready_classifications: AbstractSet[str],
) -> dict[str, Any] | None:
    goal_id = str(goal.get("id") or "unknown-goal")
    adapter_status = str(goal.get("adapter_status") or "")
    adapter_kind = str(goal.get("adapter_kind") or "")
    current_run = latest_run(goal)
    readiness_fields = readiness_attention_fields(current_run)
    operator_gate_fields = operator_gate_attention_fields(current_run)
    dreaming_fields = dreaming_attention_fields(current_run)
    attention_fields = {**readiness_fields, **operator_gate_fields, **dreaming_fields}
    lifecycle_fields = goal_lifecycle_fields(goal, current_run)

    if goal.get("legacy_runtime_goal"):
        return legacy_runtime_goal_attention(goal, current_run, readiness_fields)

    has_current_run = bool(current_run)
    json_exists = bool(current_run.get("json_exists")) if current_run else False
    markdown_exists = bool(current_run.get("markdown_exists")) if current_run else False

    if current_run and json_exists and markdown_exists:
        session_projection = compact_session_runtime_projection_from_run(current_run)
        if session_projection:
            return session_runtime_projection_attention(
                goal,
                current_run,
                session_projection,
                public_safe_compact_text=public_safe_compact_text,
                attention_item=attention_item,
                goal_lifecycle_fields=goal_lifecycle_fields,
                monitor_signal_waiting_on=monitor_signal_waiting_on,
            )

    registry_waiting_on = str(goal.get("waiting_on") or "")
    has_registry_operator_question = bool(goal.get("operator_question"))
    normalized_operator_question: str | None = None
    if (
        has_current_run
        and json_exists
        and markdown_exists
        and registry_waiting_on in registry_waiting_on_overrides
        and has_registry_operator_question
    ):
        normalized_operator_question = normalize_operator_question(
            str(goal.get("operator_question") or ""),
            goal_id=goal_id,
            gate=str(goal.get("operator_gate") or default_operator_gate),
        )

    planned_operator_question: str | None = None
    if (
        not has_current_run
        and adapter_status == "planned"
        and adapter_kind.endswith("_read_only_map_v0")
        and adapter_status not in connected_adapter_statuses
        and adapter_status not in connected_delivery_adapter_statuses
    ):
        planned_operator_question = default_operator_question(
            goal_id, default_operator_gate
        )

    has_watch_signal = (
        bool(run_has_external_evidence_watch_signal(current_run))
        if (current_run and json_exists and markdown_exists)
        else False
    )

    response = effect_runtime_projection_result(
        _ATTENTION_ROUTING_METHOD,
        {
            "schema_version": _ATTENTION_ROUTING_REQUEST_SCHEMA,
            "goal_id": goal_id,
            "goal_status": str(goal.get("status") or ""),
            "adapter_status": adapter_status,
            "adapter_kind": adapter_kind,
            "has_current_run": has_current_run,
            "has_history": bool(goal.get("unique_runs") or goal.get("latest_runs")),
            "json_exists": json_exists,
            "markdown_exists": markdown_exists,
            "classification": str(current_run.get("classification") or "") if current_run else "",
            "recommended_action": str(current_run.get("recommended_action") or "") if current_run else "",
            "registry_waiting_on": registry_waiting_on,
            "registry_attention_status": str(goal.get("attention_status") or ""),
            "registry_recommended_action": str(goal.get("recommended_action") or ""),
            "has_registry_operator_question": has_registry_operator_question,
            "normalized_operator_question": normalized_operator_question,
            "has_registry_next_handoff_condition": bool(goal.get("next_handoff_condition")),
            "registry_next_handoff_condition": str(goal.get("next_handoff_condition") or ""),
            "planned_operator_question": planned_operator_question,
            "planned_controller_opt_in_recommended_action": planned_controller_opt_in_recommended_action,
            "has_external_evidence_watch_signal": has_watch_signal,
            "connected_adapter_statuses": sorted(connected_adapter_statuses),
            "connected_delivery_adapter_statuses": sorted(connected_delivery_adapter_statuses),
            "registry_waiting_on_overrides": sorted(registry_waiting_on_overrides),
            "blocking_classifications": sorted(blocking_classifications),
            "user_or_controller_classifications": sorted(user_or_controller_classifications),
            "codex_ready_classifications": sorted(codex_ready_classifications),
        },
    )
    route = response.get("route")
    if route is None:
        return None
    if not isinstance(route, dict):
        raise RuntimeError(
            "work_item.attention_routing.evaluate returned invalid route"
        )
    extra_fields = route.get("extra_fields")
    merged_fields: dict[str, Any] = {}
    if route.get("include_attention_fields") is True:
        merged_fields.update(attention_fields)
    if isinstance(extra_fields, dict):
        merged_fields.update(extra_fields)
    return attention_item(
        goal_id=goal_id,
        status=str(route["status"]),
        waiting_on=str(route["waiting_on"]),
        severity=str(route["severity"]),
        recommended_action=str(route["recommended_action"]),
        source=str(route["source"]),
        **merged_fields,
        **lifecycle_fields,
    )
