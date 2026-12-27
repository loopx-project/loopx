"""Thin Python transport for the canonical TypeScript Goal SuggestionProposal owner."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping
from uuid import uuid4

from ...agent_registry import registered_agent_ids_from_registry
from ...history import load_registry
from ...paths import resolve_runtime_root
from ...runtime import validate_goal_id_path_segment
from ..coordination.authority_source_capture import authority_registry_source
from ..coordination.local_authority import local_authority_is_promoted
from ..effect_runtime import (
    CANONICAL_AUTHORITY_WRITE_TIMEOUT_SECONDS,
    effect_runtime_request_scope,
    effect_runtime_result,
)
from ..runtime.time import now_utc_iso
from ..todos.provider_projection import settle_canonical_todo_projection


@effect_runtime_request_scope()
def execute_goal_suggestions(
    *,
    registry_path: Path,
    goal_id: str,
    operation: str,
    parameters: Mapping[str, Any] | None = None,
    runtime_root_override: str | Path | None = None,
    actor_agent_id: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    safe_goal_id = validate_goal_id_path_segment(goal_id)
    params = dict(parameters or {})
    reserved = {"runtime_root", "goal_id", "operation", "registered_agents", "registry_source", "observed_at", "dry_run"}
    if set(params) & reserved:
        raise ValueError("suggestion parameters cannot override source-owned routing facts")

    registry = load_registry(registry_path) if registry_path.exists() else {}
    runtime_root = resolve_runtime_root(
        registry,
        str(runtime_root_override) if runtime_root_override is not None else None,
        registry_path=registry_path,
    )
    if not local_authority_is_promoted(runtime_root=runtime_root, goal_id=safe_goal_id):
        if operation == "inspect":
            return {
                "schema_version": "goal_suggestion_result_v0",
                "ok": True,
                "status": "unpromoted_empty",
                "changed": False,
                "goal_id": safe_goal_id,
                "provider_revision": None,
                "queue_revision": 0,
                "active_proposals": [],
                "proposals": [],
                "suppressions": [],
                "reflect_metrics": {
                    "eligible_count": 0,
                    "decided_count": 0,
                    "adopted_count": 0,
                    "dismissed_count": 0,
                    "deferred_count": 0,
                    "open_count": 0,
                    "adoption_rate": None,
                    "decision_coverage": None,
                },
                "execution_authority_granted": False,
            }
        raise ValueError(f"canonical Goal authority is required for suggestion {operation} on {safe_goal_id}")

    if operation in {"propose", "decide"} and not params.get("operation_id"):
        params["operation_id"] = f"suggestion-{operation}:{uuid4().hex}"

    with authority_registry_source(registry_path) as registry_source:
        registered = registered_agent_ids_from_registry(registry_path, safe_goal_id)

    payload: dict[str, Any] = {
        **params,
        "runtime_root": str(runtime_root.resolve()),
        "goal_id": safe_goal_id,
        "operation": operation,
        "actor_agent_id": actor_agent_id,
        "registered_agents": registered,
        "registry_source": registry_source,
        "observed_at": now_utc_iso(),
        "dry_run": bool(dry_run),
    }
    result = effect_runtime_result(
        "goal.suggestions.execute",
        payload,
        timeout=CANONICAL_AUTHORITY_WRITE_TIMEOUT_SECONDS,
    )
    if not isinstance(result, dict):
        raise TypeError("Goal suggestions owner returned an invalid payload")

    if (
        operation == "decide"
        and not dry_run
        and result.get("ok") is True
        and result.get("adopted_todo_id")
        and isinstance(result.get("todo"), dict)
    ):
        todo_obj = result["todo"]
        settle_canonical_todo_projection(
            {
                "ok": True,
                "operation_id": params["operation_id"],
                "goal_id": safe_goal_id,
                "role": "agent",
                "todo_id": str(result["adopted_todo_id"]),
                "todo": str(todo_obj.get("text") or ""),
                "dry_run": False,
                "added": bool(result.get("todo_added")),
                "already_exists": not bool(result.get("todo_added")),
                "status": result.get("status"),
                "changed": bool(result.get("changed")),
                "provider_revision": result.get("provider_revision"),
                "cursor": result.get("cursor"),
                "source_authority": result.get("source_authority"),
                "decision_read_from_provider": result.get("decision_read_from_provider"),
                "legacy_fallback_used": result.get("legacy_fallback_used"),
                "projection_delivery": result.get("projection_delivery"),
            },
            registry_path=registry_path,
            runtime_root=runtime_root,
            goal_id=safe_goal_id,
        )
    return result
