"""Local snapshot transport for the existing TypeScript replan decision owner."""
from __future__ import annotations

from typing import Any, cast

from collections.abc import Mapping

from ..effect_runtime import effect_runtime_result


def project_replan_semantics(params: Mapping[str, Any]) -> dict[str, Any]:
    # Lifecycle recovery carries canonical rows, including retained evidence;
    # both its input and result can exceed the ordinary RPC wire budget.
    return cast(dict[str, Any], effect_runtime_result(
        "work_item.replan_semantics.project", params, large_local_snapshot=True,
    ))


def receipt_bound_successor_review(
    *, obligation_id: str | None, agent_id: str | None, review: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Read a supported original source after its admitted identity was verified."""
    if not obligation_id or not agent_id or review is None:
        return None
    kind = review.get("kind")
    if kind != "vision_acceptance_gap" and not (
        kind == "unlinked_incoming_delegation"
        and (review.get("frontier_revision") or review.get("trigger_checkpoints"))
    ):
        return None
    return project_replan_semantics({
        "operation": "receipt_bound_obligation",
        "guard_scoped": True,
        "selected_obligation_id": obligation_id,
        "agent_id": agent_id,
        "replay_phase": "open",
        "current_obligation": None,
        "transition_candidates": [],
        "receipt_review": review,
    })["obligation"]
