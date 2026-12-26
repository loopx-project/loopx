from __future__ import annotations

from typing import Any, cast

from ..effect_runtime import effect_runtime_projection_result


AUTOMATION_LIVENESS_SCHEMA_VERSION = "automation_liveness_v0"
_AUTOMATION_LIVENESS_METHOD = "scheduler.automation_liveness.evaluate"
_AUTOMATION_LIVENESS_REQUEST_SCHEMA = "scheduler_automation_liveness_request_v0"


def build_automation_liveness(payload: dict[str, Any]) -> dict[str, Any]:
    heartbeat_recommendation = (
        cast(dict[str, Any], payload.get("heartbeat_recommendation"))
        if isinstance(payload.get("heartbeat_recommendation"), dict)
        else {}
    )
    execution_obligation = (
        cast(dict[str, Any], payload.get("execution_obligation"))
        if isinstance(payload.get("execution_obligation"), dict)
        else {}
    )
    agent_scope_frontier = (
        cast(dict[str, Any], payload.get("agent_scope_frontier"))
        if isinstance(payload.get("agent_scope_frontier"), dict)
        else {}
    )
    compact_payload: dict[str, Any] = {
        "effective_action": str(payload.get("effective_action") or ""),
        "heartbeat_recommendation": {
            "recommended_mode": str(
                heartbeat_recommendation.get("recommended_mode") or ""
            ),
        },
        "execution_obligation": {
            "must_attempt_work": bool(execution_obligation.get("must_attempt_work")),
        },
        "agent_scope_frontier": {
            "monitor_blocked_resume_candidates": bool(
                agent_scope_frontier.get("monitor_blocked_resume_candidates")
            ),
        },
    }
    response = effect_runtime_projection_result(
        _AUTOMATION_LIVENESS_METHOD,
        {
            "schema_version": _AUTOMATION_LIVENESS_REQUEST_SCHEMA,
            "payload": compact_payload,
        },
    )
    liveness = response.get("liveness")
    if not isinstance(liveness, dict):
        raise RuntimeError(
            "scheduler.automation_liveness.evaluate returned non-object liveness"
        )
    return liveness
