"""Adapt canonical lifecycle facts to the existing typed replan owner."""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any

from ..effect_runtime import effect_runtime_request_scope
from .replan_semantics_codec import project_replan_semantics


@effect_runtime_request_scope()
def receipt_bound_lifecycle_candidate(
    *,
    selected_obligation_id: str,
    guard_recorded_at: str,
    agent_id: str | None,
    items: list[dict[str, Any]],
    derive: Callable[[dict[str, Any]], dict[str, Any] | None],
) -> dict[str, Any] | None:
    facts = project_replan_semantics({
        "operation": "lifecycle_source", "guard_recorded_at": guard_recorded_at,
        "selected_obligation_id": selected_obligation_id,
        "agent_id": agent_id, "items": items,
    })
    if not facts.get("items"):
        return None
    gaps = facts["items"]
    source = derive({"completed_without_successor_items": gaps,
                     "completed_without_successor_count": len(gaps)})
    if not source or source.get("obligation_id") != selected_obligation_id:
        return None
    result = project_replan_semantics({
        "operation": "lifecycle_obligation", "obligation": source,
        "selected_obligation_id": selected_obligation_id,
        "guard_recorded_at": guard_recorded_at, "agent_id": agent_id, "items": items,
    })
    from ..goals.goal_frontier.ack_policy import replan_successor_transition_ack

    return {"obligation": result["obligation"], "source_obligation": source,
            "guard_recorded_at": guard_recorded_at, "items": items,
            "ack": replan_successor_transition_ack(None, agent_id=agent_id,
                replan_obligation=source, agent_todo_items=items),
            "lifecycle_settled": facts["settled"]}


def attach_receipt_replan_context(
    current: dict[str, Any] | None, lifecycle_candidate: dict[str, Any] | None, *,
    goal_id: str, agent_id: str | None, source_status: Mapping[str, Any] | None,
    explore_reader: Callable[[str, str | None], Mapping[str, Any] | None] | None,
    goal_acceptance_contract: Mapping[str, Any] | None,
    todo_items: Iterable[Mapping[str, Any]] | None = None,
    staged_successor_id: str | None = None,
    receipt_bound_replan_obligation_id: str | None = None,
    preferred_todo_id: str | None = None,
    triaged_backlog_hygiene_digests: Iterable[str] | None = None,
) -> dict[str, Any] | None:
    """Build the context for the current review and the exact lifecycle source."""
    from .progress_observation import build_replan_context

    current = dict(current) if current else None
    if current and receipt_bound_replan_obligation_id and current.get("legacy_obligation_id") == receipt_bound_replan_obligation_id:
        # Resolve compatibility before computing context/delivery identities.
        # The typed owner verifies the exact source-derived alias; no receipt
        # or historical ACK is rewritten to the new digest.
        current = project_replan_semantics({
            "operation": "receipt_bound_obligation", "guard_scoped": True,
            "selected_obligation_id": receipt_bound_replan_obligation_id,
            "current_obligation": current, "transition_candidates": [],
            "replay_phase": "open", "agent_id": agent_id,
        })["obligation"]
    obligations = [current] if current else []
    if lifecycle_candidate:
        obligations.append(lifecycle_candidate["source_obligation"])
    if not obligations:
        return current
    todos = list(todo_items) if todo_items is not None else None
    explore_context = explore_reader(goal_id, agent_id) if explore_reader else None
    for obligation in obligations:
        # The frontier must see runnable work produced by this settlement.
        # Its own staged output was absent from the input reviewed by the host.
        review_items = todos
        if (todos and staged_successor_id and receipt_bound_replan_obligation_id
                and obligation.get("obligation_id") == receipt_bound_replan_obligation_id):
            review_items = [todo for todo in todos if todo.get("todo_id") != staged_successor_id]
        obligation["replan_context"] = build_replan_context(
            obligation, goal_id=goal_id, agent_id=agent_id, newest_first_runs=(),
            source_status=source_status,
            explore_context=explore_context, goal_acceptance_contract=goal_acceptance_contract,
            todo_items=review_items, preferred_todo_id=preferred_todo_id,
            triaged_backlog_hygiene_digests=triaged_backlog_hygiene_digests,
        )
    if lifecycle_candidate:
        lifecycle_candidate["obligation"]["replan_context"] = lifecycle_candidate["source_obligation"]["replan_context"]
    return current
