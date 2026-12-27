"""Bounded, read-only Goal acceptance observations; never completion authority.

Public-safety redaction stays owned here via ``validate_public_safe_value`` and
``public_safe_compact_text``; observation assembly, AcceptanceTree turn-guidance
selection, guard precedence, truncation, and O(1) multi-goal batch projection
are owned by ``acceptance_observation_policy.ts``.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

from ..effect_runtime import effect_runtime_projection_result
from ..runtime.public_safety import public_safe_compact_text, validate_public_safe_value
from ..todos.contract import normalize_todo_decision_scope
from ..todos.user_gate import open_user_gate_todo_items
from .acceptance_readback import attached_acceptance_contract
from .goal_frontier.replan_rules import project_goal_outcomes
from .goal_frontier.semantic_history import latest_agent_vision_from_status_payload
from .goal_vision_read_model import acceptance_gaps_from_agent_vision

GOAL_ACCEPTANCE_OBSERVATION_SCHEMA_VERSION = "goal_acceptance_observation_projection_v0"
GOAL_ACCEPTANCE_OBSERVATION_POLICY_METHOD = "goal.acceptance_observation.project"
GOAL_ACCEPTANCE_OBSERVATION_POLICY_REQUEST_SCHEMA = (
    "goal_acceptance_observation_policy_request_v0"
)
GOAL_ACCEPTANCE_OBSERVATION_POLICY_RESULT_SCHEMA = (
    "goal_acceptance_observation_policy_result_v0"
)
OBSERVATION_LIMIT = 12
# These are historical observations, not acceptance milestones or permissions.
OBSERVED_LIFECYCLE_FLAGS = frozenset(
    {
        "connected",
        "mapped",
        "refreshed",
        "adapter_inspected",
        "run_recorded",
        "reward_judged",
        "operator_approved",
        "controller_ready",
    }
)


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _rows(value: Any) -> list[dict[str, Any]]:
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _strings(value: Any) -> list[str]:
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def _text(value: Any) -> str | None:
    # Validate before truncation so a long safe prefix cannot conceal a secret.
    if not isinstance(value, str):
        return None
    try:
        validate_public_safe_value(value)
    except ValueError:
        return None
    return public_safe_compact_text(value, limit=420)


def _safe_template_fragment(value: str | None) -> tuple[str | None, bool]:
    if not value:
        return None, False
    try:
        validate_public_safe_value(value)
    except ValueError:
        return None, True
    if public_safe_compact_text(value, limit=max(len(value), 420)) is None:
        return None, True
    compact = " ".join(value.strip().split())
    return (compact[:512], False) if compact else (None, False)


def _sanitize_public(value: Any) -> Any:
    if isinstance(value, str):
        return _text(value)
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return value if math.isfinite(value) else None
    if isinstance(value, list):
        return [_sanitize_public(item) for item in value]
    if isinstance(value, dict):
        return {str(k): _sanitize_public(v) for k, v in value.items()}
    return None


def _prepare_turn_guidance_facts(
    acceptance_contract: dict[str, Any] | None,
    *,
    id_text: Callable[[Any], str | None],
) -> dict[str, Any] | None:
    guidance = _dict(
        _dict(_dict(acceptance_contract).get("acceptance_tree")).get("turn_guidance")
    )
    if not guidance:
        return None
    g_kind = guidance.get("kind")
    facts: dict[str, Any] = {
        "kind": g_kind if isinstance(g_kind, str) else None,
        "recommended_action": _text(guidance.get("recommended_action")),
        "has_selected_metric_id": "selected_metric_id" in guidance,
        "selected_metric_id": _text(guidance.get("selected_metric_id")),
    }
    if g_kind == "blocked_m1_prerequisite":
        fg_ids = ", ".join(
            str(g.get("id")) for g in _rows(guidance.get("failing_gates")) if g.get("id")
        )
        facts["failing_gate_ids_text"], facts["failing_gate_ids_unsafe"] = (
            _safe_template_fragment(fg_ids or None)
        )
    elif g_kind == "noise_limited_micro_gains":
        nm = _rows(guidance.get("noise_limited_metrics"))
        facts["first_noise_probe_candidate_ref"] = _text(
            (nm[0] if nm else {}).get("probe_candidate_ref")
        )
    elif g_kind == "stalled_l4_branching":
        facts["stalled_metrics"] = [
            _sanitize_public(row) for row in _rows(guidance.get("stalled_metrics"))
        ]
    elif g_kind == "awaiting_owner_gate":
        pog = _dict(guidance.get("pending_owner_gate"))
        raw_gate_id = pog.get("gate_id")
        gate_text, gate_unsafe = _safe_template_fragment(
            str(raw_gate_id) if raw_gate_id else None
        )
        facts["pending_owner_gate"] = {
            "requested_by_agent_id": id_text(pog.get("requested_by_agent_id")),
            "gate_id_text": gate_text,
            "gate_id_unsafe": gate_unsafe,
        }
    return facts


def _prepare_goal_acceptance_facts(
    goal: dict[str, Any],
    item: dict[str, Any] | None,
    *,
    lifecycle_text: Callable[..., str | None] | None = None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Collect bounded, public-safe facts for TS acceptance-observation policy."""
    id_text: Callable[[Any], str | None] = (
        (lambda v: lifecycle_text(v, limit=120)) if lifecycle_text is not None else _text
    )
    scope_text: Callable[[Any], str | None] = (
        (lambda v: lifecycle_text(v, limit=240)) if lifecycle_text is not None else _text
    )
    item_map = _dict(item)
    asset = _dict(item_map.get("project_asset"))
    raw_goal_id = goal.get("id")
    goal_id = _text(raw_goal_id) or "unknown"
    runs = [
        run
        for run in _rows(goal.get("latest_runs"))
        if run.get("goal_id") in (None, raw_goal_id)
    ]
    semantic_contexts = _rows(_dict(goal.get("semantic_history")).get("agents"))
    run_lifecycle_entries = [
        {
            "lifecycle_flags": flags,
            "observed_at": _text(source.get("generated_at")),
            "run_id": _text(source.get("run_id")),
        }
        for source in runs
        if (flags := _strings(source.get("lifecycle_flags")))
    ]
    agents = list(
        dict.fromkeys(
            [
                str(_dict(run.get("agent_vision")).get("agent_id") or run.get("agent_id") or "")
                for run in runs
                if isinstance(run.get("agent_vision"), dict)
            ]
            + [
                str(ctx.get("agent_id") or "").strip()
                for ctx in semantic_contexts
                if str(ctx.get("agent_id") or "").strip()
            ]
        )
    )
    lanes: list[dict[str, Any]] = []
    for agent in agents:
        # Unknown agent identity is kept unknown, never assigned to another lane.
        agent_runs = [
            run
            for run in runs
            if str(
                _dict(run.get("agent_vision")).get("agent_id") or run.get("agent_id") or ""
            )
            == agent
        ]
        vision = latest_agent_vision_from_status_payload(
            {"run_history": {"goals": [{**goal, "latest_runs": agent_runs}]}},
            goal_id=goal_id,
            agent_id=agent or None,
        )
        lanes.append({"agent_id": agent or None, "agent_vision": vision})

    projections = project_goal_outcomes(
        goal_id=goal_id,
        lanes=lanes,
        status_payload={"run_history": {"goals": [goal]}},
    )
    agent_gap_facts: list[dict[str, Any]] = []
    for lane, continuity in zip(lanes, projections, strict=True):
        vision = lane["agent_vision"]
        patch = _dict(_dict(vision).get("vision_patch"))
        agent_gaps = (
            acceptance_gaps_from_agent_vision(vision, goal_status=goal.get("status"))
            + continuity["outcome_gaps"]
        )
        for gap in agent_gaps:
            raw_kind = gap.get("kind")
            agent_gap_facts.append(
                {
                    "raw_kind": raw_kind if isinstance(raw_kind, str) else None,
                    "kind": id_text(raw_kind),
                    "owner": id_text(gap.get("agent_id")),
                    "patch_has_replan_trigger_summary": bool(
                        patch.get("replan_trigger_summary")
                    ),
                    "patch_replan_trigger_summary": _text(
                        patch.get("replan_trigger_summary")
                    ),
                    "gap_replan_trigger_summary": _text(
                        gap.get("replan_trigger_summary")
                    ),
                    "patch_acceptance_summary": _text(patch.get("acceptance_summary")),
                    "gap_acceptance_summary": _text(gap.get("acceptance_summary")),
                    "observed_at": _text(gap.get("generated_at")),
                    "source": gap.get("source")
                    if isinstance(gap.get("source"), str)
                    else None,
                    **{
                        k: gap[k]
                        for k in ("reason_code", "component_checks", "resolution_hint")
                        if k in gap
                    },
                }
            )

    user_group = _dict(item_map.get("user_todos") or asset.get("user_todos"))
    user_gate_todos: list[dict[str, Any]] = []
    for todo in open_user_gate_todo_items(user_group):
        scope = normalize_todo_decision_scope(todo.get("decision_scope"))
        scope_label = (
            ":".join(str(scope[k]) for k in ("kind", "granularity", "scope_key"))
            if scope
            else None
        )
        status_value = todo.get("status", "open")
        user_gate_todos.append(
            {
                "status": status_value if isinstance(status_value, str) else None,
                "todo_id": id_text(todo.get("todo_id")),
                "blocks_agent": id_text(todo.get("blocks_agent")),
                "reason": _text(todo.get("title") or todo.get("text")),
                "evidence_required": _text(todo.get("resume_when")),
                "decision_scope": scope_text(scope_label),
            }
        )
    waiting_on = item_map.get("waiting_on")
    acceptance_contract = attached_acceptance_contract(item_map, asset)
    facts: dict[str, Any] = {
        "goal_id": goal_id,
        "has_item": bool(item_map),
        "has_runs": bool(runs),
        "has_semantic_contexts": bool(semantic_contexts),
        "has_agents": bool(agents),
        "todo_projection_gap": bool(
            item_map.get("todo_projection_gap") or asset.get("todo_projection_gap")
        ),
        "stale_latest_run_warning": bool(item_map.get("stale_latest_run_warning")),
        "run_lifecycle_entries": run_lifecycle_entries,
        "legacy_lifecycle_flags": _strings(goal.get("lifecycle_flags")),
        "agent_gaps": agent_gap_facts,
        "user_gate_todos": user_gate_todos,
        "operator_gate_candidate": {
            "waiting_on": waiting_on if isinstance(waiting_on, str) else None,
            "owner": id_text(asset.get("owner")),
            "reason": _text(item_map.get("operator_question") or asset.get("gate")),
            "evidence_required": _text(item_map.get("next_handoff_condition")),
        },
        "next_action": _text(
            asset.get("next_action") or item_map.get("recommended_action")
        ),
        "turn_guidance": _prepare_turn_guidance_facts(
            acceptance_contract, id_text=id_text
        ),
    }
    return facts, acceptance_contract


def _finalize_observation(
    observation: dict[str, Any], contract: dict[str, Any] | None
) -> dict[str, Any]:
    return (
        {**observation, "goal_acceptance_contract": contract}
        if contract is not None
        else observation
    )


def _invoke_policy(operation: str, payload: dict[str, Any]) -> dict[str, Any]:
    response = effect_runtime_projection_result(
        GOAL_ACCEPTANCE_OBSERVATION_POLICY_METHOD,
        {
            "schema_version": GOAL_ACCEPTANCE_OBSERVATION_POLICY_REQUEST_SCHEMA,
            "operation": operation,
            **payload,
        },
    )
    if (
        not isinstance(response, dict)
        or response.get("schema_version")
        != GOAL_ACCEPTANCE_OBSERVATION_POLICY_RESULT_SCHEMA
    ):
        raise RuntimeError(
            "Invalid TypeScript goal acceptance observation policy response"
        )
    return response


def build_goal_acceptance_observation(
    goal: dict[str, Any], item: dict[str, Any] | None
) -> dict[str, Any]:
    """Reuse acceptance rules over already-read runs, keeping per-agent lineage.

    The collected history and Todo projections are bounded; empty observations
    cannot establish complete Goal acceptance. Retained lane history, when
    present, owns current vision identity. No file, quota, or mutation IO.
    """
    facts, contract = _prepare_goal_acceptance_facts(goal, item)
    observation = _invoke_policy("project", {"goal": facts}).get("observation")
    if not isinstance(observation, dict):
        raise RuntimeError(
            "Invalid TypeScript goal acceptance observation policy response"
        )
    return _finalize_observation(observation, contract)


def attach_goal_acceptance_observations(
    payload: dict[str, Any], *, history: dict[str, Any]
) -> None:
    items = _rows(_dict(payload.get("attention_queue")).get("items"))
    sources = {goal.get("id"): goal for goal in _rows(history.get("goals"))}
    goals = _rows(_dict(payload.get("run_history")).get("goals"))
    if not goals:
        return
    entries = [
        (
            goal,
            *_prepare_goal_acceptance_facts(
                {
                    **sources.get(goal.get("id"), goal),
                    "lifecycle_flags": goal.get("lifecycle_flags"),
                },
                next((row for row in items if row.get("goal_id") == goal.get("id")), None),
            ),
        )
        for goal in goals
    ]
    observations = _invoke_policy(
        "project_batch", {"goals": [facts for _, facts, _ in entries]}
    ).get("observations")
    if (
        not isinstance(observations, list)
        or len(observations) != len(entries)
        or any(not isinstance(o, dict) for o in observations)
    ):
        raise RuntimeError(
            "Invalid TypeScript goal acceptance observation batch policy response"
        )
    for (goal, _facts, contract), observation in zip(entries, observations, strict=True):
        goal["acceptance_observation"] = _finalize_observation(observation, contract)
