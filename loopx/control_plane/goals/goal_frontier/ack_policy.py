from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import TypeGuard, cast

from ...todos.contract import (
    TODO_TASK_CLASS_ADVANCEMENT,
    normalize_todo_claimed_by,
    normalize_todo_id,
    normalize_todo_replan_obligation_id,
    replan_successor_semantic_binding,
)
from ...todos.todo_semantics import todo_item_is_actionable_open, todo_item_task_class
from ...todos.succession_warning import TODO_SUCCESSION_WARNING_REASON_CODE
from ...work_items.progress_observation import (
    replan_obligation_trigger_checkpoints,
    replan_obligation_trigger_kinds,
    replan_successor_transition_allowed,
    required_semantic_outcomes,
)
from ...work_items.autonomous_replan_obligation import ensure_replan_novelty_policy
from .long_todo_chain import (
    LONG_TODO_CHAIN_TRIGGER,
    long_todo_chain_successor_checkpoints,
)


Payload = dict[str, object]
PayloadView = Mapping[str, object]


def autonomous_replan_ack_has_frontier_delta(ack: Payload | None) -> TypeGuard[Payload]:
    if not isinstance(ack, dict) or ack.get("recorded") is not True:
        return False
    semantic_delta = ack.get("semantic_delta")
    return bool(
        isinstance(semantic_delta, dict)
        and semantic_delta.get("accepted") is True
        and semantic_delta.get("outcomes")
    )


def autonomous_replan_ack_satisfies_obligation(
    ack: Payload | None,
    *,
    replan_obligation: PayloadView | None,
    acceptance_gaps: Sequence[PayloadView] | None,
    todo_succession_gap_open: bool = False,
) -> bool:
    """Reject ACKs that miss the obligation's typed semantic outcome."""

    if not autonomous_replan_ack_has_frontier_delta(ack):
        return False
    if ack.get("source") == "todo_replan_successor_transition" and not replan_successor_transition_allowed(
        replan_obligation or {},
    ):
        return False
    semantic_delta = cast(PayloadView, ack.get("semantic_delta"))
    obligation_id = str((replan_obligation or {}).get("obligation_id") or "").strip()
    acknowledged_obligation_id = str(semantic_delta.get("obligation_id")).strip()
    if not obligation_id or acknowledged_obligation_id != obligation_id:
        return False
    outcomes = {
        str(item or "").strip()
        for item in cast(Iterable[object], semantic_delta.get("outcomes") or [])
        if str(item or "").strip()
    }
    required = set(required_semantic_outcomes(replan_obligation or {}))
    # Other completed work keeps its own succession duty. It must not veto an
    # exact accepted receipt for an independent monitor or review obligation.
    if (
        todo_succession_gap_open
        and TODO_SUCCESSION_WARNING_REASON_CODE
        in replan_obligation_trigger_kinds(replan_obligation or {})
    ):
        outcomes.intersection_update({"new_runnable_successor"})
    return bool(outcomes & required)


def replan_successor_transition_ack(
    agent_todo_summary: PayloadView | None,
    *,
    agent_id: str | None,
    replan_obligation: PayloadView | None,
    agent_todo_items: Iterable[Payload] | None = None,
) -> Payload | None:
    """Project an exact runnable-successor Todo as the replan receipt.

    The Todo row is the durable fact.  No prose classification and no second
    ACK command are involved.  A receipt applies only while the bound Todo is
    still open, advancement-class, runnable, and owned by the same agent.
    """

    obligation_id = normalize_todo_replan_obligation_id(
        (replan_obligation or {}).get("obligation_id")
    )
    safe_agent_id = normalize_todo_claimed_by(agent_id)
    if not obligation_id or not safe_agent_id:
        return None
    if agent_todo_items is None:
        executable_items = (
            agent_todo_summary.get("first_executable_items") if isinstance(agent_todo_summary, dict) else None
        )
        source_items = cast(list[Payload], executable_items) if isinstance(executable_items, list) else []
    else:
        source_items = [
            item for item in agent_todo_items if isinstance(item, dict)
        ]
    trigger_kinds = replan_obligation_trigger_kinds(replan_obligation or {})
    candidates = [item for item in source_items
        if todo_item_is_actionable_open(item)
        and todo_item_task_class(item) == TODO_TASK_CLASS_ADVANCEMENT
        and normalize_todo_claimed_by(item.get("claimed_by")) == safe_agent_id
        and normalize_todo_replan_obligation_id(item.get("replan_obligation_id"))
        and normalize_todo_id(item.get("todo_id"))
        and replan_successor_semantic_binding(action_kind=item.get("action_kind"),
            target_key=item.get("target_key"), explore_result_node_refs=item.get("explore_result_node_refs"))]
    if not candidates:
        return None
    trigger_checkpoints: list[dict[str, str]] | None = None
    eligible_ids = {item["todo_id"] for item in candidates if item["replan_obligation_id"] == obligation_id}
    if LONG_TODO_CHAIN_TRIGGER in trigger_kinds:
        triggers = cast(list[Payload], (replan_obligation or {}).get("triggers") or [])
        source_checkpoint = long_todo_chain_successor_checkpoints(
            source_items,
            agent_id=safe_agent_id,
            triggers=triggers,
            obligation_id=obligation_id,
            candidates=[{"todo_id": item["todo_id"], "updated_at": item.get("updated_at"),
                "origin_obligation_id": item["replan_obligation_id"]} for item in candidates],
            frontier_revision_index=(agent_todo_summary or {}).get(
                "advancement_frontier_revision_index"
            ),
        )
        if source_checkpoint is None:
            return None
        trigger_checkpoints = cast(list[dict[str, str]], source_checkpoint["trigger_checkpoints"])
        eligible_ids = set()
        origins = {item["todo_id"]: item["replan_obligation_id"] for item in candidates}
        bindings = cast(Sequence[Mapping[str, str]], source_checkpoint["bindings"])
        for binding in bindings:
            if binding["kind"] == "exact":
                eligible_ids.add(binding["todo_id"])
            elif binding["kind"] == "predecessor":
                prior = ensure_replan_novelty_policy({**(replan_obligation or {}), "triggers": [
                    {**trigger, "frontier_revision": binding["frontier_revision"],
                     "obligation_identity_revision": binding["obligation_identity_revision"]}
                    for trigger in triggers]})
                if prior["obligation_id"] == origins[binding["todo_id"]]:
                    eligible_ids.add(binding["todo_id"])
    successor = next((item for item in candidates if item["todo_id"] in eligible_ids), None)
    if successor is None:
        return None
    successor_todo_id = normalize_todo_id(successor.get("todo_id"))
    successor_binding = replan_successor_semantic_binding(
        action_kind=successor.get("action_kind"),
        target_key=successor.get("target_key"),
        explore_result_node_refs=successor.get("explore_result_node_refs"),
    )
    if successor_binding is None:
        return None
    if not replan_successor_transition_allowed(
        replan_obligation or {},
    ):
        return None
    if trigger_checkpoints is None:
        trigger_checkpoints = replan_obligation_trigger_checkpoints(replan_obligation or {})
    semantic_delta_payload: Payload = {
        "schema_version": "replan_semantic_delta_v0",
        "accepted": True,
        "outcomes": ["new_runnable_successor"],
        "satisfying_outcomes": ["new_runnable_successor"],
        "required_any_of": required_semantic_outcomes(replan_obligation or {}),
        "trigger_kinds": trigger_kinds,
        "trigger_checkpoints": trigger_checkpoints,
        "obligation_id": obligation_id,
        "successor_todo_id": successor_todo_id,
        "successor_origin_obligation_id": successor["replan_obligation_id"],
        "successor_binding": successor_binding,
        "reason": (
            "an exact or source-proven predecessor Todo transition created a runnable "
            "successor"
        ),
    }
    ack: Payload = {
        "schema_version": "autonomous_replan_ack_v0",
        "recorded": True,
        "source": "todo_replan_successor_transition",
        "agent_id": safe_agent_id,
        "generated_at": successor.get("updated_at"),
        "semantic_delta": semantic_delta_payload,
    }
    frontier_identity = str(
        (replan_obligation or {}).get("frontier_identity") or ""
    ).strip()
    if frontier_identity:
        ack["frontier_identity"] = frontier_identity
    return ack


def attach_rejected_replan_feedback(
    obligation: Payload | None, feedback: Payload | None,
) -> Payload | None:
    """Preserve the existing rejected-claim readback without changing the duty."""
    if not obligation or not feedback:
        return obligation
    obligation = dict(obligation)
    obligation["replan_ack_feedback"] = feedback
    rejected_claims = cast(Iterable[object], feedback.get("rejected_claims") or [])
    first_claim = next((item for item in rejected_claims if isinstance(item, dict)), None)
    if first_claim:
        obligation["recommended_action"] = (
            "previous replan ACK was rejected: "
            f"{first_claim.get('kind')}: {first_claim.get('reason')}; "
            + str(obligation.get("recommended_action") or "replan again"))
    return obligation
