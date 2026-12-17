from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from ..effect_runtime import effect_runtime_projection_result
from .should_run_packet import reference_duplicate_fallback_guidance
from .turn_envelope import _apply_context_projection_changes

QUOTA_CLI_TODO_SUMMARY_DETAIL_COMMAND = (
    "quota should-run --include-detail agent-todos"
)
QUOTA_CLI_USER_TODO_SUMMARY_DETAIL_COMMAND = (
    "quota should-run --include-detail user-todos"
)
QUOTA_CLI_GOAL_BOUNDARY_COMPACTION_SCHEMA_VERSION = (
    "quota_cli_goal_boundary_compaction_v0"
)
QUOTA_CLI_GOAL_BOUNDARY_DETAIL_COMMAND = (
    "quota should-run --include-detail goal-boundary"
)
QUOTA_CLI_VISION_COMPACTION_SCHEMA_VERSION = (
    "quota_cli_vision_continuation_compaction_v0"
)
QUOTA_CLI_VISION_DETAIL_COMMAND = "quota should-run --include-detail vision"
QUOTA_CLI_MONITOR_POLL_DECISION_COMPACTION_SCHEMA_VERSION = (
    "quota_cli_monitor_poll_decision_compaction_v0"
)
QUOTA_CLI_MONITOR_POLL_DECISION_DETAIL_COMMAND = (
    "quota monitor-poll --include-detail decisions"
)
_CLI_PROJECTION_EFFECT = "quota.cli_projection.evaluate"
_RUNTIME_CAPABILITY_PREFIX_FIELDS = (
    "ok",
    "status_health_ok",
    "mode",
    "goal_id",
    "decision",
    "should_run",
)


def compact_quota_monitor_poll_cli_payload(
    payload: dict[str, Any],
    *,
    include_decision_detail: bool = False,
) -> dict[str, Any]:
    """Project monitor-poll guards without duplicating full should-run payloads."""

    if include_decision_detail:
        return payload
    if not isinstance(payload.get("before"), dict) and not isinstance(
        payload.get("after"), dict
    ):
        return payload

    request: dict[str, Any] = {
        "action": "compact_monitor_poll",
        "has_monitor_event": isinstance(payload.get("monitor_event"), dict),
    }
    for key in ("before", "after", "decision_summary", "payload_compaction"):
        if isinstance(payload.get(key), dict):
            request[key] = payload[key]

    result = cast(
        dict[str, Any],
        effect_runtime_projection_result(_CLI_PROJECTION_EFFECT, request),
    )
    updates = cast(dict[str, Any], result["updates"])
    projected = {**payload, **updates}
    if result.get("update_monitor_event_before") and isinstance(
        payload.get("monitor_event"), dict
    ):
        monitor_event = dict(payload["monitor_event"])
        monitor_event["before"] = updates["before"]
        projected["monitor_event"] = monitor_event
    return projected


def _promote_cli_top_level_fields(payload: dict[str, Any]) -> dict[str, Any]:
    interaction = payload.get("interaction_contract")
    if not isinstance(interaction, dict):
        return payload
    cli_channel = interaction.get("cli_channel")
    packet = (
        cli_channel.get("runtime_capability_reentry")
        if isinstance(cli_channel, dict)
        else None
    )
    promoted = {
        key: payload[key] for key in _RUNTIME_CAPABILITY_PREFIX_FIELDS if key in payload
    }
    if "heartbeat_receipt" in payload:
        promoted["heartbeat_receipt"] = payload["heartbeat_receipt"]
    if isinstance(packet, dict):
        promoted["runtime_capability_reentry"] = packet
    elif "runtime_capability_reentry" in payload:
        promoted["runtime_capability_reentry"] = payload["runtime_capability_reentry"]
    promoted["interaction_contract"] = interaction
    promoted.update(
        (key, value) for key, value in payload.items() if key not in promoted
    )
    return promoted


def _reference_context(
    payload: dict[str, Any], *, task_title: bool = True, explore_guidance: bool = True,
    goal_acceptance: bool = False, vision_audit: bool = False,
    replan_authoring: bool = False,
    diagnostics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """One coarse transport call for the existing typed context owner."""
    contract = payload.get("interaction_contract")
    agent = contract.get("agent_channel") if isinstance(contract, dict) else None
    context = agent.get("work_context") if isinstance(agent, dict) else None
    sources = context.get("sources") if isinstance(context, dict) else None
    needs_context = bool(sources) and (task_title or explore_guidance)
    if not needs_context and (diagnostics is None or (
        diagnostics.get("agent_detail") is True and diagnostics.get("user_detail") is True
    )):
        if not goal_acceptance and not vision_audit and not replan_authoring:
            return payload
        if goal_acceptance:
            # A reference can only be created or relocated when two literal
            # owners are present. Equality, schema and owner choice stay in TS.
            def contains_contract(value: Any, *path: str) -> bool:
                for key in path:
                    value = value.get(key) if isinstance(value, dict) else None
                return isinstance(value, dict) and bool(value)

            carriers = (
                any(contains_contract(row, "content", "goal_acceptance_contract") for row in sources)
                if isinstance(sources, list) else False,
                contains_contract(payload, "planning_horizon", "core_goal", "acceptance_contract"),
                contains_contract(payload, "autonomous_replan_obligation", "replan_context", "core_goal", "acceptance_contract"),
                contains_contract(payload, "agent_todo_summary", "goal_acceptance_contract"),
            )
            if sum(carriers) < 2 and not vision_audit and not replan_authoring:
                return payload
    from .turn_envelope import _turn_envelope_result

    # The typed projection reads and edits these roots. Untouched capture
    # facts stay local. Apply the returned paths against the original payload.
    source = {key: payload[key] for key in (
        "mode", "groups", "next_automatic_turn", "agent_todo_summary", "user_todo_summary",
        "todo_summary_projection", "planning_horizon", "autonomous_replan_obligation",
        "interaction_contract", "agent_lane_next_action", "selected_todo",
    ) if key in payload}
    if replan_authoring and "replan_action_packet" in payload:
        source["replan_action_packet"] = payload["replan_action_packet"]
    if (
        isinstance(contract, dict)
        and isinstance(agent, dict)
        and isinstance(context, dict)
        and isinstance(context.get("sources"), list)
    ):
        # Edits address rows by their original index. Keep unrelated rows in
        # place without sending their bodies through the display RPC.
        rows = [
            row if isinstance(row, dict) and (
                (task_title and row.get("source") == "selected_todo")
                or (explore_guidance and row.get("kind") == "explore_turn_context")
                or (goal_acceptance and row.get("source") == "goal_acceptance")
            ) else None
            for row in context["sources"]
        ]
        source["interaction_contract"] = {
            **contract,
            "agent_channel": {
                **agent,
                "work_context": {**context, "sources": rows},
            },
        }
    if vision_audit:
        source["vision_continuation_audit"] = payload["vision_continuation_audit"]
        frontier = payload.get("goal_frontier_projection")
        if isinstance(frontier, dict) and "vision_continuation_audit" in frontier:
            source["goal_frontier_projection"] = {"vision_continuation_audit": frontier["vision_continuation_audit"]}
    result = _turn_envelope_result("reference_context", payload=source,
        task_title=task_title, explore_guidance=explore_guidance,
        goal_acceptance=goal_acceptance,
        **({"vision_audit": True} if vision_audit else {}),
        **({"replan_authoring": True} if replan_authoring else {}),
        **({"diagnostics": diagnostics} if diagnostics is not None else {}))
    return _apply_context_projection_changes(payload, result)


def compact_refresh_state_cli_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Share only repeated successful Explore input; full output is the fallback."""
    if (payload.get("ok") is not True or not isinstance(payload.get("explore_result"), dict)
            or not isinstance(payload.get("explore_result_delivery"), dict)):
        return payload
    from ..effect_runtime import source_number_tokens
    from .turn_envelope import _turn_envelope_result

    source = {key: payload[key] for key in ("explore_result", "explore_result_delivery")}
    try:
        result = _turn_envelope_result("reference_context", payload=source,
            refresh_result=True, source_number_tokens=source_number_tokens(source))
        return {**payload, **_apply_context_projection_changes(source, result)}
    except (RuntimeError, ValueError, OSError):
        # A display failure must not obscure a committed result or suggest that
        # the caller should repeat admission, writeback or accounting.
        return payload


def compact_quota_should_run_cli_payload(
    payload: dict[str, Any],
    *,
    include_todo_summary_detail: bool = False,
    include_user_todo_summary_detail: bool = False,
    include_goal_boundary_detail: bool = False,
    include_vision_detail: bool = False,
) -> dict[str, Any]:
    """Bound CLI-only diagnostics after the full decision is computed."""

    compact = payload
    goal_boundary = payload.get("goal_boundary")
    boundary_authority = (
        goal_boundary.get("checkpointed_boundary_authority")
        if isinstance(goal_boundary, dict)
        else None
    )
    compact_boundary = not include_goal_boundary_detail and isinstance(boundary_authority, dict)
    vision_audit = payload.get("vision_continuation_audit")
    share_audit = not include_vision_detail and isinstance(vision_audit, dict)
    replan_action = payload.get("replan_action_packet")
    writeback = replan_action.get("writeback_contract") if isinstance(replan_action, dict) else None
    share_authoring = (not include_vision_detail and isinstance(writeback, dict)
        and bool({"vision_authoring", "vision_authoring_ref"}.intersection(writeback)))
    agent_lane = payload.get("agent_lane_next_action")
    needs_field_policy = (
        compact_boundary
        or share_audit
        or (
            not include_todo_summary_detail
            and any(
                isinstance(payload.get(key), dict)
                for key in (
                    "next_action_projection_warning",
                    "agent_lane_next_action",
                    "goal_route_hint",
                )
            )
        )
        or (isinstance(agent_lane, dict) and "content_revision" in agent_lane)
    )
    vision_audit_compaction: dict[str, Any] | None = None
    if needs_field_policy:
        request: dict[str, Any] = {
            "action": "compact_should_run_fields",
            "include_todo_summary_detail": include_todo_summary_detail,
            "include_boundary_authority_detail": include_goal_boundary_detail,
            "include_vision_detail": include_vision_detail,
            "has_vision_audit": share_audit,
        }
        if compact_boundary:
            request["boundary_authority"] = boundary_authority
            request["boundary_compaction_schema"] = "quota_cli_goal_boundary_compaction_v0"
            request["boundary_detail_command"] = "quota should-run --include-detail goal-boundary"
        if isinstance(agent_lane, dict):
            request["agent_lane_next_action"] = agent_lane
            request["has_agent_lane_next_action"] = True
        if not include_todo_summary_detail:
            for key in ("next_action_projection_warning", "goal_route_hint"):
                if isinstance(payload.get(key), dict):
                    request[key] = payload[key]
            selected_todo = payload.get("selected_todo")
            if isinstance(selected_todo, dict):
                request["has_selected_todo"] = True
                request["selected_todo_id"] = selected_todo.get("todo_id")
            if "active_state_next_action" in payload:
                request["has_active_state_next_action"] = True
                request["active_state_next_action"] = payload["active_state_next_action"]
            if "latest_run_recommended_action" in payload:
                request["has_latest_run_recommended_action"] = True
                request["latest_run_recommended_action"] = payload["latest_run_recommended_action"]
        field_result = cast(
            dict[str, Any],
            effect_runtime_projection_result(_CLI_PROJECTION_EFFECT, request),
        )
        updates = cast(dict[str, Any], field_result["updates"])
        remove_keys = cast(list[str], field_result["remove_keys"])
        compacted_authority = field_result.get("boundary_authority_compacted")
        if updates or remove_keys or isinstance(compacted_authority, dict):
            compact = dict(compact)
            for key in remove_keys:
                compact.pop(key, None)
            compact.update(updates)
            if isinstance(compacted_authority, dict) and isinstance(goal_boundary, dict):
                compact["goal_boundary"] = {
                    **goal_boundary,
                    "checkpointed_boundary_authority": compacted_authority,
                }
        if share_audit and isinstance(field_result.get("vision_audit_compaction"), dict):
            vision_audit_compaction = cast(
                dict[str, Any], field_result["vision_audit_compaction"]
            )
    if not include_todo_summary_detail:
        compact = reference_duplicate_fallback_guidance(compact)
    diagnostics = None
    if ((not include_todo_summary_detail and isinstance(payload.get("agent_todo_summary"), dict))
            or (not include_user_todo_summary_detail and isinstance(payload.get("user_todo_summary"), dict))):
        diagnostics = {"agent_detail": include_todo_summary_detail,
            "user_detail": include_user_todo_summary_detail}
    compact = _reference_context(compact, task_title=not include_todo_summary_detail,
        goal_acceptance=True, vision_audit=share_audit, replan_authoring=share_authoring,
        explore_guidance=not include_vision_detail, diagnostics=diagnostics)
    if vision_audit_compaction is not None and isinstance(vision_audit, dict):
        compact = {
            **compact,
            "vision_continuation_audit": {
                **vision_audit,
                "payload_compaction": vision_audit_compaction,
            },
        }
    return _promote_cli_top_level_fields(compact)


def compact_quota_plan_cli_payload(
    payload: dict[str, Any], *, detail_sections: frozenset[str] = frozenset()
) -> dict[str, Any]:
    """Bound read-only CLI summaries after complete planning; retain full opt-ins."""
    if payload.get("mode") not in {"status", "plan"} or not isinstance(payload.get("groups"), dict):
        return payload
    if {"agent-todos", "user-todos"} <= detail_sections:
        return payload

    return _reference_context(payload, task_title=False, explore_guidance=False, diagnostics={
        "agent_detail": "agent-todos" in detail_sections,
        "user_detail": "user-todos" in detail_sections})


def extract_inbox_binding_drift_facts(quota_guard: Mapping[str, Any]) -> dict[str, Any]:
    """Extract public-safe Lark inbox binding drift/unavailability facts from a Quota decision."""
    boundary = quota_guard.get("goal_boundary")
    caps = boundary.get("capabilities") if isinstance(boundary, Mapping) else None
    inbox = caps.get("lark_event_inbox") if isinstance(caps, Mapping) else None
    if not isinstance(inbox, Mapping):
        return {}
    binding = inbox.get("binding") if isinstance(inbox.get("binding"), Mapping) else {}
    urgency = inbox.get("urgency") if isinstance(inbox.get("urgency"), Mapping) else {}
    blocker = str(urgency.get("blocker") or "").strip()
    if binding.get("attention_required") is True or blocker == "agent_lark_inbox_config_binding_drift":
        return {
            "inbox_binding_drifted": True,
            "inbox_binding_status": str(binding.get("status") or "drifted"),
            "inbox_binding_blocker": blocker or "agent_lark_inbox_config_binding_drift",
        }
    if binding.get("config_available") is False:
        return {
            "inbox_binding_drifted": True,
            "inbox_binding_status": "unavailable",
            "inbox_binding_blocker": blocker or "lark_inbox_config_unavailable",
        }
    return {}
