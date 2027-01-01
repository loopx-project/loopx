"""Assemble the existing project-agent context independently of human review.

Read-only projection over status facts; no request identity or ownership writer.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ...handoff_budget import build_handoff_interface_budget, handoff_budget_contract
from ..goals.acceptance_readback import attached_acceptance_contract
from .delivery_contract import (
    handoff_delivery_contract,
    handoff_delivery_contract_summary,
)
from .handoff_fragments import _EXPANDING_SNAPSHOT_CHAR_THRESHOLD, _call_policy


def find_goal(status_payload: dict[str, Any], goal_id: str) -> dict[str, Any] | None:
    run_history = status_payload.get("run_history")
    if not isinstance(run_history, dict):
        return None
    for goal in run_history.get("goals") or []:
        if isinstance(goal, dict) and goal.get("id") == goal_id:
            return goal
    return None


def find_queue_item(
    status_payload: dict[str, Any], goal_id: str
) -> dict[str, Any] | None:
    attention_queue = status_payload.get("attention_queue")
    if not isinstance(attention_queue, dict):
        return None
    for item in attention_queue.get("items") or []:
        if isinstance(item, dict) and item.get("goal_id") == goal_id:
            return item
    return None


def agent_member_from_item(item: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    project_asset = (
        item.get("project_asset") if isinstance(item.get("project_asset"), dict) else {}
    )
    member = (
        project_asset.get("agent_member")
        if isinstance(project_asset.get("agent_member"), dict)
        else None
    )
    if member is None and isinstance(item.get("agent_member"), dict):
        member = item["agent_member"]
    return member if isinstance(member, dict) else None


def project_agent_replan_context(
    goal_id: str,
    item: dict[str, Any] | None,
    status_payload: dict[str, Any],
    member: dict[str, Any] | None,
) -> dict[str, Any] | None:
    from ..work_items.replan_context_codec import project_replan_context

    if not member:
        return None
    agent_id = str(member.get("agent_id") or "").strip()
    if not agent_id:
        return None
    asset = (item or {}).get("project_asset") or {}
    acceptance = attached_acceptance_contract(item or {}, asset)
    return project_replan_context(
        goal_id=goal_id,
        agent_id=agent_id,
        runs=(),
        source_status=status_payload,
        goal_acceptance_contract=acceptance,
    )


@dataclass(frozen=True)
class ProjectAgentContext:
    item: dict[str, Any] | None
    kind: str
    handoff: dict[str, Any]
    user_todo_text: str | None
    asset_source_line: str


def assemble_project_agent_context(
    status_payload: dict[str, Any],
    *,
    goal_id: str,
    action_kind: str | None = None,
) -> ProjectAgentContext:
    item = find_queue_item(status_payload, goal_id)
    goal = find_goal(status_payload, goal_id)
    if item is None and goal is None:
        raise ValueError(f"goal not found in status payload: {goal_id}")
    member = agent_member_from_item(item)
    contract = handoff_delivery_contract(item)
    replan = project_agent_replan_context(goal_id, item, status_payload, member)
    # Never ship the entire status, sibling goals, or the complete run history.
    queue_keys = (
        "goal_id",
        "waiting_on",
        "status",
        "adapter_status",
        "agent_command",
        "quota",
        "missing_gates",
        "severity",
        "agent_lane_next_action",
        "agent_todos",
        "user_todos",
        "handoff_readiness",
    )
    queue = {k: item[k] for k in queue_keys if k in item} if item else None
    if item and queue and isinstance(asset := item.get("project_asset"), dict):
        queue["project_asset"] = {
            k: asset[k]
            for k in ("agent_todos", "user_todos", "agent_lane_next_action", "quota")
            if k in asset
        }
    history = None
    if goal:
        history = {
            k: goal.get(k)
            for k in ("id", "status", "adapter_status", "authority_registry")
        }
        runs = goal.get("latest_runs")
        if isinstance(runs, list) and runs and isinstance(runs[0], dict):
            history["latest_runs"] = [
                {k: runs[0].get(k) for k in ("operator_gate", "controller_readiness")}
            ]
    result = _call_policy(
        "project_agent_packet",
        {
            "goal_id": goal_id,
            "action_kind": action_kind,
            "registry": status_payload.get("registry"),
            "runtime_root": status_payload.get("runtime_root"),
            "item": queue,
            "goal": history,
            "member": member,
            "delivery_summary": handoff_delivery_contract_summary(contract),
            "replan_context": replan,
            "budget": handoff_budget_contract(),
        },
        force_local_snapshot=len(str((item or {}).get("agent_command") or ""))
        > _EXPANDING_SNAPSHOT_CHAR_THRESHOLD,
    )
    handoff = result["handoff"]
    if handoff["goal_id"] != goal_id or handoff["ok"] is not True:
        raise RuntimeError("invalid project agent packet identity")
    handoff.update(
        agent_member=member,
        handoff_delivery_contract=contract,
        replan_context=replan,
        handoff_interface_budget=build_handoff_interface_budget(
            handoff["project_agent_handoff"]
        ),
    )
    return ProjectAgentContext(
        item,
        result["kind"],
        handoff,
        result["user_todo_text"],
        result["asset_source_line"],
    )


def build_project_agent_handoff(
    status_payload: dict[str, Any], *, goal_id: str, action_kind: str | None = None
) -> dict[str, Any]:
    try:
        return assemble_project_agent_context(
            status_payload, goal_id=goal_id, action_kind=action_kind
        ).handoff
    except ValueError as exc:
        return {"ok": False, "goal_id": goal_id, "error": str(exc)}
