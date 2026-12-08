"""Compatibility codecs for the typed, read-only Todo resume planning owner."""

from __future__ import annotations

import json
from collections import Counter
from typing import Any

from ..effect_runtime import EffectRuntimeRejected, effect_runtime_result
from .contract import (
    normalize_required_capabilities,
    normalize_todo_claimed_by, normalize_todo_id,
    normalize_todo_resume_when,
    normalize_todo_status, normalize_todo_task_class, normalize_todo_excluded_agents,
)
from .compact_projection import compact_todo_projection_item
from .todo_semantics import todo_projection_sort_key

_SOURCE_KEYS = (
    "items", "backlog_items", "first_open_items", "deferred_items",
    "deferred_resume_candidates", "resume_blocked_items", "monitor_open_items",
    "current_agent_claimed_monitor_items", "claimed_monitor_open_items",
)

_REFERENCE_REQUEST_SCHEMA = "todo_resume_planning_request_v1"


def _planning_item(item: dict[str, Any]) -> dict[str, Any]:
    payload = compact_todo_projection_item(
        item, text=str(item.get("text") or "").strip(), extra_fields=("content_revision", "blocked_retry")
    )
    condition = item.get("resume_condition")
    condition = condition if isinstance(condition, dict) else {}
    priority, index = todo_projection_sort_key(payload)
    ready = item.get("resume_ready")
    return {
        "payload": payload, "id": normalize_todo_id(item.get("todo_id")),
        "status": normalize_todo_status(item.get("status")),
        "claim": normalize_todo_claimed_by(item.get("claimed_by")),
        "excluded": normalize_todo_excluded_agents(item.get("excluded_agents")),
        "resume": normalize_todo_resume_when(item.get("resume_when")),
        "done": item.get("done") is True,
        "ready": ready if isinstance(ready, bool) else None,
        "ready_truthy": bool(ready), "priority": priority, "index": index,
        "target_id": normalize_todo_id(condition.get("target_todo_id") or condition.get("target")),
        "target_status": normalize_todo_status(condition.get("target_status")),
        "target_class": normalize_todo_task_class(condition.get("target_task_class"), text=""),
    }


def _planning_sources(value: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    encoded: dict[int, dict[str, Any]] = {}

    def encode(item: Any) -> dict[str, Any]:
        # Ignored rows still make an explicit lane nonempty; dropping them
        # here could activate the legacy fallback to a different source.
        identity = id(item) if isinstance(item, dict) else -1
        if identity not in encoded:
            encoded[identity] = _planning_item(item if isinstance(item, dict) else {})
        return encoded[identity]

    sources = {}
    for key in _SOURCE_KEYS:
        raw = value.get(key)
        sources[key] = [encode(item) for item in raw] if isinstance(raw, list) else []
    return sources


def build_todo_resume_planning_request(
    value: Any, *, agent_id: str | None = None, item_limit: int = 5,
    available_capabilities: Any = None,
) -> dict[str, Any]:
    """Encode legacy input facts for the typed planning owner."""
    value = value if isinstance(value, dict) else {}
    return {
        "schema_version": "todo_resume_planning_request_v0",
        "sources": _planning_sources(value),
        "agent_id": normalize_todo_claimed_by(agent_id), "item_limit": item_limit,
        "has_deferred_count": "deferred_count" in value,
        "has_visible_deferred_count": bool(value.get("deferred_count")),
        "deferred_count": value.get("deferred_count"),
        "deferred_work_counts": value.get("deferred_work_counts"),
        "available_capabilities": (
            normalize_required_capabilities(available_capabilities)
            if available_capabilities is not None else None
        ),
    }


def build_referenced_todo_resume_planning_request(
    value: Any, *, agent_id: str | None = None, item_limit: int = 5,
    available_capabilities: Any = None,
) -> dict[str, Any]:
    """Encode one semantic snapshot without repeating full payloads per lane.

    The ordinary v0 builder remains the compatibility contract for callers that
    inspect or rewrite its source rows. The v1 wire changes only repeated lane
    bodies: every record retains its complete v0 facts for all typed consumers.
    """
    request = build_todo_resume_planning_request(
        value,
        agent_id=agent_id,
        item_limit=item_limit,
        available_capabilities=available_capabilities,
    )
    distinct_rows = {id(row): row for rows in request["sources"].values() for row in rows}
    id_counts = Counter(row["id"] for row in distinct_rows.values())
    records: list[dict[str, Any]] = []
    references: dict[tuple[str | None, str | None], int] = {}
    sources: dict[str, list[int]] = {}
    for source_name, source_rows in request["sources"].items():
        source_refs: list[int] = []
        for row in source_rows:
            # Distinct ids cannot share a full record; repeated ids still need exact facts.
            identity = (
                row["id"],
                json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                if id_counts[row["id"]] > 1 else None,
            )
            reference = references.get(identity)
            if reference is None:
                reference = len(records)
                references[identity] = reference
                records.append(row)
            source_refs.append(reference)
        sources[source_name] = source_refs
    return {**request, "schema_version": _REFERENCE_REQUEST_SCHEMA,
            "sources": sources, "records": records}


def project_todo_resume_planning(
    value: Any, *, agent_id: str | None = None, item_limit: int = 5,
    available_capabilities: Any = None,
    competing_priority: int | None = None,
    include_same_priority: bool = False,
) -> dict[str, Any]:
    """Project one snapshot; no business write or additional authority is granted."""
    request = build_todo_resume_planning_request(
        value, agent_id=agent_id, item_limit=item_limit,
        available_capabilities=available_capabilities,
    )
    if competing_priority is not None:
        request["competing_priority"] = competing_priority
        if include_same_priority:
            request["include_same_priority"] = True
    try:
        result = effect_runtime_result("todo.resume_planning.project", request)
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from None
    if not isinstance(result, dict) or result.get("schema_version") != "todo_resume_planning_v0":
        raise RuntimeError("TypeScript Todo resume planning shape mismatch")
    return result


def read_todo_deferred_work_counts(value: Any) -> dict[str, Any]:
    """Decode source counts; only historical nonempty inputs need a typed projection."""
    if not isinstance(value, dict) or not value:
        return {"ready": 0, "blocked": 0, "unknown": None, "complete": False,
                "ready_by_agent": {}}
    counts = value.get("deferred_work_counts")
    if counts is None:
        counts = project_todo_resume_planning(value)["deferred_lanes"]["deferred_work_counts"]

    def count(raw: Any) -> bool:
        # Match the co-deployed TypeScript Number.isSafeInteger wire decoder.
        return type(raw) is int and 0 <= raw <= 2**53 - 1

    if (not isinstance(counts, dict)
        or "unknown" not in counts
        or not all(count(counts.get(key)) for key in ("ready", "blocked"))
        or counts.get("unknown") is not None and not count(counts.get("unknown"))
        or type(counts.get("complete")) is not bool
        or counts["complete"] and counts.get("unknown") != 0):
        raise ValueError("invalid deferred work counts")
    claims = counts.get("ready_by_agent")
    if (not isinstance(claims, dict)
        or any(not isinstance(agent, str) or not agent or not count(total)
               for agent, total in claims.items())
        or sum(claims.values()) > counts["ready"]):
        raise ValueError("invalid deferred ready claimant counts")
    total = value.get("deferred_count")
    if (count(total) and counts.get("unknown") is not None
        and counts["ready"] + counts["blocked"] + counts["unknown"] != total):
        raise ValueError("deferred work counts disagree with the source total")
    return {**counts, "ready_by_agent": dict(claims)}
