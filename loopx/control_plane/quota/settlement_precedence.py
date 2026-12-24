from __future__ import annotations

from collections.abc import Mapping
import importlib
import json
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from .should_run_packet import _QuotaDecisionRoute
    from .should_run_prepare import _QuotaDecisionPreparation

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "compact_control_plane_policy": ("..", "compact_control_plane_policy"),
    "AgentScopeFrontierAction": ("..agents.agent_scope", "AgentScopeFrontierAction"),
    "_attach_agent_identity_contracts": ("..agents.agent_scope", "_attach_agent_identity_contracts"),
    "build_external_evidence_observation_obligation": (
        "..scheduler.external_evidence_observation",
        "build_external_evidence_observation_obligation",
    ),
    "normalize_todo_claimed_by": ("..todos.contract", "normalize_todo_claimed_by"),
    "compact_quota_todo_summary_for_payload": (
        "..todos.quota_summary",
        "compact_quota_todo_summary_for_payload",
    ),
    "build_execution_obligation": ("..work_items.execution_obligation", "build_execution_obligation"),
    "work_lane_contract_is_receipt_bound_monitor_settled": (
        "..work_items.work_lane",
        "work_lane_contract_is_receipt_bound_monitor_settled",
    ),
    "_attach_quota_supporting_projections": ("._supporting_projections", "_attach_quota_supporting_projections"),
    "_attach_truthy_fields": ("._supporting_projections", "_attach_truthy_fields"),
    "_compact_autonomous_candidate_context": ("._supporting_projections", "_compact_autonomous_candidate_context"),
    "_dict_field": ("._supporting_projections", "_dict_field"),
    "_quota_payload_context": ("._supporting_projections", "_quota_payload_context"),
    "EffectiveAction": (".effective_action", "EffectiveAction"),
    "_recent_external_monitor_observation_unchanged": (
        ".recent_runs",
        "recent_external_monitor_observation_unchanged",
    ),
    "selected_todo_projection": (".selected_todo_projection", "selected_todo_projection"),
    "stall_repair_payload": (".stall_repair", "stall_repair_payload"),
}


def _resolve(name: str) -> Any:
    module_globals = globals()
    if name in module_globals:
        return module_globals[name]
    spec = _LAZY_IMPORTS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = spec
    return getattr(importlib.import_module(module_name, __package__), attr_name)


def __getattr__(name: str) -> Any:
    return _resolve(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_IMPORTS))



HEARTBEAT_SETTLED_REPLAY_REASON = (
    "the receipt-bound work binding and required settlement receipts "
    "are complete for this heartbeat turn; defer successor selection to a new turn"
)
RECEIPT_BOUND_DEFERRED_REASON = (
    "the Todo bound to this heartbeat receipt is deferred; do not "
    "select or spend an independent successor in the same Turn"
)

_ACTION_PROJECTION_KEYS = (
    "agent_command",
    "action_portfolio",
    "agent_lane_frontier_hint",
    "agent_lane_next_action",
    "agent_scope_frontier",
    "autonomous_replan_decision",
    "autonomous_replan_obligation",
    "autonomous_replan_scope",
    "blocked_priority_fallback",
    "capability_gate",
    "capability_monitor_fallback",
    "external_evidence_observation",
    "goal_route_hint",
    "notify_user_on_capability_gate",
    "notify_user_on_gate",
    "notify_user_on_open_todo",
    "open_todo_notification_policy",
    "open_todo_notify_reason",
    "required_reads",
    "replan_action_packet",
    "scoped_user_gate_fallback",
    "stall_self_repair",
    "vision_continuation_audit",
    "vision_wait_state",
    "workspace_guard",
)


def clear_quota_action_projections(
    payload: dict[str, Any],
    *,
    additional_keys: tuple[str, ...] = (),
) -> None:
    for key in (*_ACTION_PROJECTION_KEYS, *additional_keys):
        payload.pop(key, None)


def settled_replay_fields() -> dict[str, Any]:
    """Construct the authority fields of a verified, already-settled Turn."""
    reason = HEARTBEAT_SETTLED_REPLAY_REASON
    return {
        "decision": "skip",
        "should_run": False,
        "normal_delivery_allowed": False,
        "recovery_delivery_allowed": False,
        "self_repair_allowed": False,
        "capability_repair_allowed": False,
        "workspace_repair_allowed": False,
        # A settled Turn grants no safe bypass: the heartbeat task body reads
        # safe_bypass_allowed as permission to run a bounded step and spend, so
        # a fresh Turn must recompute any fallback instead of inheriting one.
        "safe_bypass_allowed": False,
        "safe_bypass_kind": None,
        "safe_bypass_policy": None,
        "effective_action": _resolve("EffectiveAction").HEARTBEAT_SETTLED_SKIP.value,
        "actionable_by_codex": False,
        "reason": reason,
        "requires_user_action": False,
        "recommended_action": (
            "Finish this heartbeat without another action; use a fresh turn "
            "identity for successor selection."
        ),
        "heartbeat_recommendation": {
            "recommended_mode": "heartbeat_settled_skip",
            "notify": "DONT_NOTIFY",
            "reason": reason,
            "spend_policy": "no quota spend for an already-settled heartbeat turn",
            "agent_must_attempt": False,
        },
        "execution_obligation": {
            "must_attempt_work": False,
            "kind": "heartbeat_settled_skip",
            "delivery_allowed": False,
            "notify_is_execution_gate": False,
            "reason": reason,
            "spend_policy": "no quota spend for an already-settled heartbeat turn",
        },
    }


def deferred_receipt_bound_skip_fields(
    quota: dict[str, Any],
    heartbeat_recommendation: dict[str, Any],
) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """Project a deferred receipt without borrowing a successor's authority."""

    reason = RECEIPT_BOUND_DEFERRED_REASON
    return (
        reason,
        {**quota, "safe_bypass_allowed": False},
        {
            **heartbeat_recommendation,
            "recommended_mode": _resolve("EffectiveAction").QUOTA_SKIP.value,
            "notify": "DONT_NOTIFY",
            "reason": reason,
            "spend_policy": "no quota spend for a deferred receipt-bound Todo",
            "stop_if_unchanged": True,
        },
    )


def apply_settled_monitor_precedence(payload: dict[str, Any]) -> None:
    """Adapt the typed settled phase after every notification/fallback overlay.

    Receipt-bound monitor identity remains observable; it cannot supply current
    execution or a second settlement. The next Turn recomputes pending work.
    """
    lane = payload.get("work_lane_contract")
    if not _resolve("work_lane_contract_is_receipt_bound_monitor_settled")(lane):
        return
    lane = cast(dict[str, Any], lane)
    recorded_action = payload.get("agent_lane_next_action")
    clear_quota_action_projections(payload)
    payload.update(settled_replay_fields())
    bound_action = next(
        (
            candidate
            for candidate in (
                recorded_action,
                lane.get("receipt_bound_monitor_item"),
            )
            if isinstance(candidate, dict)
            and candidate.get("selection_binding") == "heartbeat_receipt"
            and candidate.get("todo_id") == lane.get("selected_todo_id")
        ),
        None,
    )
    if bound_action is not None:
        payload["agent_lane_next_action"] = bound_action
    selected_todo = _resolve("selected_todo_projection")(
        agent_lane_next_action=bound_action,
        work_lane_contract=lane,
    )
    if selected_todo is not None:
        payload["selected_todo"] = selected_todo


def reference_duplicate_fallback_guidance(payload: dict[str, Any]) -> dict[str, Any]:
    """Reference a CLI-only mirror through the existing legacy packet owner."""
    fallback = payload.get("blocked_priority_fallback")
    recommendation = payload.get("heartbeat_recommendation")
    if not isinstance(fallback, dict) or not isinstance(recommendation, dict):
        return payload
    mirror = recommendation.get("blocked_priority_fallback")
    if not isinstance(mirror, dict):
        return payload
    # Compare JSON types too: Python equality conflates False with 0.
    if mirror is not fallback and (
        json.dumps(mirror, sort_keys=True, ensure_ascii=False)
        != json.dumps(fallback, sort_keys=True, ensure_ascii=False)
    ):
        return payload
    recommendation = dict(recommendation)
    recommendation.pop("blocked_priority_fallback")
    recommendation["blocked_priority_fallback_ref"] = "$.blocked_priority_fallback"
    return {**payload, "heartbeat_recommendation": recommendation}


def _execution_obligation(
    *,
    should_run: bool,
    effective_action: str,
    heartbeat_recommendation: dict[str, Any],
    work_lane_contract: dict[str, Any] | None = None,
    external_evidence_observation: dict[str, Any] | None = None,
    user_gate_owns_frontier: bool = False,
    blocked_retry_wait: dict[str, Any] | None = None,
    workspace_guard: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return cast(dict[str, Any], _resolve("build_execution_obligation")(
        should_run=should_run,
        effective_action=effective_action,
        heartbeat_recommendation=heartbeat_recommendation,
        work_lane_contract=work_lane_contract,
        external_evidence_observation=external_evidence_observation,
        user_gate_owns_frontier=user_gate_owns_frontier,
        blocked_retry_wait=blocked_retry_wait,
        workspace_guard=workspace_guard,
        successor_replan_mode=_resolve("AgentScopeFrontierAction").SUCCESSOR_REPLAN_REQUIRED.value,
    ))


def _resolve_external_evidence_observation(
    prepared: _QuotaDecisionPreparation,
    *,
    state: str,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Suppress unchanged or premature polls before choosing a delivery route."""

    external_evidence_observation = _resolve("build_external_evidence_observation_obligation")(
        prepared.item,
        state=state,
        agent_todo_summary=prepared.agent_todo_summary,
        work_lane_contract=prepared.work_lane_contract,
    )
    external_evidence_observation_recent = None
    if external_evidence_observation:
        external_evidence_observation_recent = _resolve("_recent_external_monitor_observation_unchanged")(
            prepared.status_payload,
            goal_id=prepared.safe_goal_id,
            agent_id=(
                _resolve("normalize_todo_claimed_by")(prepared.agent_identity.get("agent_id"))
                if isinstance(prepared.agent_identity, dict)
                else None
            ),
        )
        if external_evidence_observation_recent or (
            external_evidence_observation.get("poll_window_status") == "before_next_due"
        ):
            external_evidence_observation = None
    return external_evidence_observation, external_evidence_observation_recent


def _build_settled_quota_payload(
    prepared: _QuotaDecisionPreparation, route: _QuotaDecisionRoute,
) -> dict[str, Any]:
    dict_field = _resolve("_dict_field")
    compact_summary = _resolve("compact_quota_todo_summary_for_payload")
    payload = {
        **_resolve("_quota_payload_context")(prepared, route),
        **settled_replay_fields(),
        "goal_frontier_projection": {
            key: value for key, value in prepared.goal_frontier_projection.items()
            if key not in {"autonomous_replan_decision", "replan_ack_feedback",
                           "replan_obligation", "vision_continuation_audit", "vision_wait_state"}
        },
    }
    if payload["safe_bypass_policy"] is None:
        payload.pop("safe_bypass_policy")
    _resolve("_attach_agent_identity_contracts")(payload=payload, agent_identity=prepared.agent_identity)
    _resolve("_attach_truthy_fields")(
        payload,
        action_selection_qualification=prepared.action_selection_qualification,
        automation_prompt_upgrade=prepared.automation_prompt_upgrade,
        work_lane_contract=route.payload_work_lane_contract,
        monitor_debt_arbitration=prepared.monitor_debt_arbitration if prepared.monitor_debt_arbitration.get("active") else None,
        external_evidence_observation_recent=route.external_evidence_observation_recent,
        control_plane=_resolve("compact_control_plane_policy")(prepared.item.get("control_plane")),
        missing_gates=prepared.item.get("missing_gates"),
        agent_todo_summary=compact_summary(prepared.agent_todo_summary) if prepared.agent_todo_summary else None,
        user_todo_summary=compact_summary(prepared.user_todo_summary) if prepared.user_todo_summary else None,
        bounded_research_frontier=(dict_field(dict_field(prepared.status_payload, "bounded_research_frontier") or {}, "public_projection")
                                  or dict_field(prepared.status_payload, "bounded_research_frontier")),
    )
    if prepared.agent_scoped_user_todo_override:
        payload[str(prepared.agent_scoped_user_todo_override["kind"])] = prepared.agent_scoped_user_todo_override
    payload.update(_resolve("stall_repair_payload")(prepared.stall_self_repair))
    attention_queue = dict_field(prepared.status_payload, "attention_queue") or {}
    compact_candidate = _resolve("_compact_autonomous_candidate_context")
    for field in ("autonomous_backlog_candidates", "autonomous_monitor_candidates"):
        value = compact_candidate(attention_queue.get(field), goal_id=prepared.safe_goal_id)
        if value:
            payload[field] = value
    _resolve("_attach_quota_supporting_projections")(
        payload, status_payload=prepared.status_payload, item=prepared.item,
        project_asset=prepared.project_asset, goal_id=prepared.safe_goal_id,
        selected_recommended_action=route.selected_recommended_action, state=route.state,
        user_todo_summary=prepared.user_todo_summary, should_run=False,
        state_action_projection_warning=None, next_action_warning=None,
        replan_obligation=None, work_lane=dict_field(payload, "work_lane_contract"),
        notify_gate=False,
    )
    # Work-mode diagnostics survive settlement, while execution authority comes
    # only from the settled result, never a fallback readback or the monitor
    # precedence mutator.
    if prepared.agent_monitor_only and not prepared.inbox_priority_due:
        payload.update(agent_work_mode="monitor_only", blocked_action_scope="advancement_work")
    return payload
