"""Transport for the typed current-work Yardstick owner; no policy or store."""
from __future__ import annotations

from functools import lru_cache
import json
from typing import Any, cast

from ..effect_runtime import (
    EffectRuntimeRejected,
    effect_runtime_projection_result,
    effect_runtime_request_scope,
    effect_runtime_result,
)
from ..runtime.public_safety import validate_public_safe_value


@lru_cache(maxsize=256)
def _capture(encoded: str) -> str:
    try:
        return json.dumps(effect_runtime_result("work_item.yardstick.capture", json.loads(encoded)), sort_keys=True)
    except EffectRuntimeRejected as error:
        raise ValueError(str(error)) from error


def normalize_work_yardstick_capture(capture: Any, *, goal_id: str, agent_id: str, evidence_refs: Any) -> dict[str, Any]:
    params = dict(capture=capture, goal_id=goal_id, agent_id=agent_id, evidence_refs=evidence_refs)
    validate_public_safe_value(params, path="work_yardstick")
    with effect_runtime_request_scope():
        normalized = json.loads(_capture(json.dumps(params, sort_keys=True, allow_nan=False)))
    return cast(dict[str, Any], normalized)


def project_work_yardstick_presentations(
    rows: list[dict[str, Any]], *, goal_id: str | None = None, history_sources: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """One typed projection call for the captures in an entire read snapshot."""
    requests = [{"capture": row["work_yardstick"], "goal_id": goal_id or row["goal_id"],
        "agent_id": row.get("agent_id", ""), "evidence_refs": row.get("evidence_refs", []),
        **({"event_id": row["event_id"]} if history_sources else {})}
        for row in rows if "work_yardstick" in row]
    if not requests:
        return rows
    params = {"captures": requests, **({"history_sources": history_sources} if history_sources else {})}
    validate_public_safe_value(params, path="work_yardsticks")
    with effect_runtime_request_scope():
        result = effect_runtime_projection_result("work_item.yardstick.presentation", params)
    projected = iter(result["captures"])
    comparisons = result.get("comparisons", {})
    return [
        {**row, "work_yardstick": next(projected),
         **({"yardstick_measurements": comparisons[row["event_id"]]} if row.get("event_id") in comparisons else {})}
        if "work_yardstick" in row else row
        for row in rows
    ]
