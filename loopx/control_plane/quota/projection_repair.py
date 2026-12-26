from __future__ import annotations

from typing import Any

from ...state_projection import actions_are_projection_aligned, is_user_wait_text
from ..todos.contract import TODO_TASK_CLASS_ADVANCEMENT
from .effective_action import EffectiveAction


def open_todo_count(summary: dict[str, Any] | None) -> int:
    if not isinstance(summary, dict):
        return 0
    try:
        return max(0, int(summary.get("open_count") or 0))
    except (TypeError, ValueError):
        return 0


def build_state_projection_gap(
    item: dict[str, Any],
    project_asset: dict[str, Any],
) -> dict[str, Any] | None:
    gap = (
        item.get("state_projection_gap")
        if isinstance(item.get("state_projection_gap"), dict)
        else project_asset.get("state_projection_gap")
        if isinstance(project_asset.get("state_projection_gap"), dict)
        else None
    )
    if not isinstance(gap, dict):
        return None
    if gap.get("requires_todo_expansion") is not True:
        return None
    return revalidate_state_projection_gap(gap)


def revalidate_state_projection_gap(gap: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(gap, dict):
        return None
    evidence_items = gap.get("first_evidence")
    if not isinstance(evidence_items, list) or not evidence_items:
        return gap

    retained: list[dict[str, Any]] = []
    removed_user_wait = False
    for item in evidence_items:
        if not isinstance(item, dict):
            continue
        is_user_wait_evidence = (
            item.get("target_role") == "user"
            and item.get("kind") == "next_action_waits_without_user_todo"
        )
        if is_user_wait_evidence and not is_user_wait_text(item.get("text")):
            removed_user_wait = True
            continue
        retained.append(item)

    if not removed_user_wait:
        return gap
    if not retained:
        target_roles = {
            str(role).strip()
            for role in gap.get("target_roles", [])
            if str(role or "").strip()
        }
        return None if target_roles <= {"user"} else gap

    revised = dict(gap)
    revised["first_evidence"] = retained
    revised["evidence_count"] = len(retained)
    revised["target_roles"] = sorted(
        {
            str(item.get("target_role") or "").strip()
            for item in retained
            if str(item.get("target_role") or "").strip()
        }
    )
    return revised


def build_state_projection_gap_repair_hint(
    gap: dict[str, Any] | None,
    *,
    candidate_should_run: bool,
    user_todo_summary: dict[str, Any] | None,
    agent_todo_summary: dict[str, Any] | None,
    work_lane_contract: dict[str, Any] | None,
) -> dict[str, Any] | None:
    if not gap:
        return None
    if open_todo_count(user_todo_summary) > 0 or open_todo_count(agent_todo_summary) > 0:
        return None
    # A deferred advancement Todo with a pending dated resume is already the
    # concrete projection of Next Action.  It is temporarily unrunnable, not
    # missing, so asking for Todo expansion would defeat its bounded wait.
    evidence = gap.get("first_evidence")
    deferred = (
        agent_todo_summary.get("deferred_items")
        if isinstance(agent_todo_summary, dict)
        else None
    )
    if (
        isinstance(evidence, list)
        and evidence
        and gap.get("evidence_count") == len(evidence)
        and isinstance(deferred, list)
        and all(
            isinstance(entry, dict)
            and entry.get("kind") == "next_action_executable_without_agent_todo"
            and entry.get("target_role") == "agent"
            and any(
                isinstance(item, dict)
                and item.get("task_class") == TODO_TASK_CLASS_ADVANCEMENT
                and item.get("status") == "deferred"
                and item.get("resume_ready") is False
                and str(item.get("resume_when") or "").startswith("resume_at:")
                and actions_are_projection_aligned(entry.get("text"), item.get("text"))
                for item in deferred
            )
            for entry in evidence
        )
    ):
        return None
    must_attempt = bool(
        work_lane_contract
        and work_lane_contract.get("must_attempt_work") is True
    )
    if not candidate_should_run and not must_attempt:
        return None
    return {
        "source": "quota.should-run",
        "trigger": "state_projection_gap",
        "recommended_mode": "repair_state_projection_gap",
        "effective_action": EffectiveAction.STATE_PROJECTION_GAP_REPAIR.value,
        "allowed": True,
        "notify": "DONT_NOTIFY",
        "reason": (
            "active state has actionable Next Action / gate prose but no open "
            "User Todo or Agent Todo projection"
        ),
        "repair_focus": (
            "run one replan/todo-expansion/blocker-writeback slice: convert executable "
            "Next Action into concrete Agent Todo, or convert owner/user gates into "
            "User Todo, then refresh state before normal delivery"
        ),
        "spend_policy": (
            "append exactly one heartbeat spend only after the projection repair is "
            "validated and written back; do not spend for merely reporting the gap"
        ),
        "state_projection_gap": gap,
    }
