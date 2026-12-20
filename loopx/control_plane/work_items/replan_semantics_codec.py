"""Local snapshot transport for the existing TypeScript replan decision owner."""
from __future__ import annotations

from typing import Any, cast

from collections.abc import Mapping

from ..effect_runtime import effect_runtime_projection_result, effect_runtime_result

_METHOD = "work_item.replan_semantics.project"


def project_replan_semantics(params: Mapping[str, Any]) -> dict[str, Any]:
    # Bounded handoff facts normally fit inline. Avoid a snapshot file on every Turn.
    if params.get("operation") == "executor_handoff":
        return cast(dict[str, Any], effect_runtime_projection_result(_METHOD, params))
    # Lifecycle recovery carries canonical rows, including retained evidence;
    # both its input and result can exceed the ordinary RPC wire budget.
    return cast(dict[str, Any], effect_runtime_result(
        _METHOD, params, large_local_snapshot=True,
    ))


def receipt_bound_successor_review(
    *, obligation_id: str | None, agent_id: str | None, review: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Read a supported original source after its admitted identity was verified."""
    if not obligation_id or not agent_id or review is None:
        return None
    return project_replan_semantics({
        "operation": "receipt_bound_successor_review",
        "selected_obligation_id": obligation_id,
        "agent_id": agent_id,
        "receipt_review": review,
    })["obligation"]
