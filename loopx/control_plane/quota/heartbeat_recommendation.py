from __future__ import annotations

from collections.abc import Mapping

from .. import compact_control_plane_policy
from ..effect_runtime import effect_runtime_result
from ..goals.goal_frontier import (
    build_autonomous_replan_recommendation,
    select_autonomous_replan_obligation,
)
from ..todos.user_gate import (
    open_todo_count as _open_todo_count,
    open_todo_notify_reason,
)
from ..work_items.delivery_outcome import DeliveryOutcome, normalize_delivery_outcome
from ..work_items.work_lane_context import (
    build_work_lane_context_contract,
    latest_run_progress_scope,
)

Payload = dict[str, object]
PayloadView = Mapping[str, object]

HEARTBEAT_READ_ONLY_MAP_ADAPTER_SUFFIX = "_read_only_map_v0"
HEARTBEAT_HANDOFF_READINESS_COMPACT_FIELDS = (
    "ready",
    "codex_ready",
    "source",
    "quota_state",
    "handoff_status",
    "post_handoff_run_seen",
    "post_handoff_small_scale_streak",
    "post_handoff_outcome_gap_streak",
    "handoff_interface_budget",
)
HEARTBEAT_POST_HANDOFF_RUN_COMPACT_FIELDS = (
    "generated_at",
    "classification",
    "progress_scope",
    "delivery_batch_scale",
    "delivery_outcome",
    "delivery_turn_kind",
    "health_check",
    "json_exists",
    "markdown_exists",
)


def _as_payload(value: object) -> Payload:
    return {str(key): entry for key, entry in value.items()} if isinstance(value, Mapping) else {}


def _compact_latest_run(run: PayloadView) -> Payload:
    return {
        key: run.get(key)
        for key in HEARTBEAT_POST_HANDOFF_RUN_COMPACT_FIELDS
        if run.get(key) is not None
    }


def _call_policy(method: str, params: Payload) -> Payload:
    result = effect_runtime_result(method, params)
    if not isinstance(result, dict):
        raise TypeError(f"{method} returned non-object payload")
    return result


def refine_heartbeat_recommendation(
    recommendation: PayloadView,
    *,
    should_run: bool,
    capability_gate: PayloadView | None,
    capability_monitor_fallback: PayloadView | None,
    workspace_guard: PayloadView | None,
    automation_prompt_upgrade: PayloadView | None,
    automation_prompt_upgrade_required: bool,
    blocked_priority_fallback: PayloadView | None,
) -> Payload:
    """Apply the ordered execution-guard refinements to heartbeat guidance."""

    return _call_policy(
        "quota.heartbeat_guidance.refine",
        {
            "recommendation": _as_payload(recommendation),
            "should_run": bool(should_run),
            "capability_gate": _as_payload(capability_gate) if capability_gate is not None else None,
            "capability_monitor_fallback": (
                _as_payload(capability_monitor_fallback)
                if capability_monitor_fallback is not None
                else None
            ),
            "workspace_guard": _as_payload(workspace_guard) if workspace_guard is not None else None,
            "automation_prompt_upgrade": (
                _as_payload(automation_prompt_upgrade)
                if automation_prompt_upgrade is not None
                else None
            ),
            "automation_prompt_upgrade_required": bool(automation_prompt_upgrade_required),
            "blocked_priority_fallback": (
                _as_payload(blocked_priority_fallback)
                if blocked_priority_fallback is not None
                else None
            ),
        },
    )


def build_action_selection_recovery_recommendation(*, reason: str) -> Payload:
    """Project closed heartbeat guidance after a typed selection refusal."""

    return _call_policy(
        "quota.heartbeat_guidance.action_selection_recovery",
        {"reason": reason},
    )


def build_heartbeat_recommendation(
    item: PayloadView,
    *,
    goal_id: str,
    state: str,
    should_run: bool,
    user_todo_summary: PayloadView | None,
    agent_todo_summary: PayloadView | None,
    work_lane_contract: PayloadView | None = None,
    stall_self_repair: PayloadView | None = None,
    replan_obligation: PayloadView | None = None,
    select_replan_obligation: bool = True,
    monitor_due_item_limit: int = 1,
) -> Payload:
    item_payload = _as_payload(item)
    project_asset = _as_payload(item_payload.get("project_asset"))
    agent_summary = _as_payload(agent_todo_summary) if agent_todo_summary is not None else None
    user_summary = _as_payload(user_todo_summary) if user_todo_summary is not None else None
    resolved_replan = (
        _as_payload(replan_obligation)
        if isinstance(replan_obligation, Mapping)
        else select_autonomous_replan_obligation(item_payload, project_asset)
        if select_replan_obligation
        else None
    )
    replan_recommendation = (
        build_autonomous_replan_recommendation(resolved_replan)
        if should_run and resolved_replan and resolved_replan.get("required")
        else None
    )
    resolved_work_lane = (
        _as_payload(work_lane_contract)
        if work_lane_contract
        else (
            build_work_lane_context_contract(
                item_payload,
                agent_todo_summary=agent_summary,
                monitor_due_item_limit=monitor_due_item_limit,
            )
            or {}
        )
    )
    has_user_todos = _open_todo_count(user_summary) > 0
    has_agent_todos = _open_todo_count(agent_summary) > 0
    waiting_on = str(item_payload.get("waiting_on") or "")
    waiting_notify_reason = (
        open_todo_notify_reason(state=state, waiting_on=waiting_on)
        if state in {"focus_wait", "waiting"} and has_user_todos
        else ""
    )
    control_plane = compact_control_plane_policy(item_payload.get("control_plane"))
    self_repair_enabled = _as_payload(control_plane.get("self_repair")).get("enabled") is True
    handoff_readiness = _as_payload(item_payload.get("handoff_readiness"))
    latest_run = _as_payload(handoff_readiness.get("post_handoff_latest_run"))
    compacted_latest = _compact_latest_run(latest_run)
    post_handoff_primary = (
        normalize_delivery_outcome(latest_run.get("delivery_outcome"))
        == DeliveryOutcome.PRIMARY_GOAL_OUTCOME
    )
    return _call_policy(
        "quota.heartbeat_guidance.build",
        {
            "goal_id": goal_id,
            "state": state,
            "should_run": bool(should_run),
            "status": str(item_payload.get("status") or ""),
            "adapter_kind": str(item_payload.get("adapter_kind") or ""),
            "agent_command": item_payload.get("agent_command"),
            "lifecycle_phase": item_payload.get("lifecycle_phase"),
            "lifecycle_flags": item_payload.get("lifecycle_flags"),
            "quota": _as_payload(item_payload.get("quota")),
            "replan_recommendation": replan_recommendation,
            "waiting_notify_reason": waiting_notify_reason,
            "has_user_todos": has_user_todos,
            "has_agent_todos": has_agent_todos,
            "lane_state": {
                "lane": resolved_work_lane.get("lane"),
                "must_attempt_work": resolved_work_lane.get("must_attempt_work"),
                "non_runnable_non_monitor_count": resolved_work_lane.get("non_runnable_non_monitor_count"),
            },
            "lane_guidance_labels": {
                "recommended_mode": "follow_work_lane_contract",
                "spend_policy": (
                    "follow work_lane_contract.obligation; spend only after validated "
                    "advancement, concrete blocker writeback, or a material monitor transition"
                ),
                "monitor_reason": (
                    "work_lane_contract is the machine contract for monitor-vs-advancement routing"
                ),
            },
            "stall_self_repair": _as_payload(stall_self_repair) if stall_self_repair is not None else None,
            "self_repair_enabled": self_repair_enabled,
            "handoff_readiness": handoff_readiness,
            "post_handoff_latest_run": latest_run,
            "post_handoff_primary_outcome": post_handoff_primary,
            "latest_run_progress_scope_raw": latest_run_progress_scope(latest_run) if latest_run else "",
            "latest_run_progress_scope_compact": (
                latest_run_progress_scope(compacted_latest) if compacted_latest else ""
            ),
        },
    )
