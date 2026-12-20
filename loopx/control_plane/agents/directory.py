"""Python adapter for TypeScript-owned `peer_agent_directory_v0` projection."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from ...thread_agent_binding import summarize_agent_binding_routes
from ..collaboration.managed_peer_sessions import observe_managed_peer_sessions
from ..effect_runtime import effect_runtime_result
from ..runtime.public_safety import public_safe_compact_text, validate_public_safe_value
from ..runtime.time import now_utc_iso
from ..todos.contract import normalize_todo_id
from .management_projection import (
    build_agent_management_projection,
    registered_agent_ids,
)

PEER_AGENT_DIRECTORY_SCHEMA_VERSION = "peer_agent_directory_v0"
PEER_AGENT_DIRECTORY_SCOPE = "goal_registered_agents"
MAX_DIRECTORY_ROWS = 24
MAX_OBSERVATION_REFS = 1
MAX_DELIVERY_REFS = 1
MAX_ROUTE_CANDIDATES = 3
MAX_ROLLUP_AGENTS = 8

# Limitation codes are contract vocabulary, not prose: a reader switches on them.
LIMITATION_PRESENCE_PROVIDER_UNAVAILABLE = "presence_provider_unavailable"
LIMITATION_PRESENCE_IS_ADVISORY = "presence_is_advisory"
LIMITATION_LEASE_STATE_NOT_PROJECTED = "lease_state_not_projected"
LIMITATION_CALLER_IDENTITY_NOT_SUPPLIED = "caller_identity_not_supplied"
LIMITATION_ROWS_TRUNCATED = "rows_truncated_at_cap"
LIMITATION_ROUTE_CANDIDATE_WITHHELD = "route_candidate_withheld"

GAP_AUDIENCE_NOT_AUTHORIZED = "audience_not_authorized"

CLAIM_AGE_SUSPECTED_STALE = "suspected_stale"
CLAIM_AGE_FRESH = "fresh"
CLAIM_AGE_UNKNOWN = "unknown"


def _as_mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _as_list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, list) else []


def _compact(value: Any, *, limit: int = 200) -> str | None:
    return public_safe_compact_text(value, limit=limit)


def _compact_refs(value: Any, *, limit: int) -> list[str]:
    refs: list[str] = []
    for item in _as_list(value):
        text = _compact(item, limit=160)
        if text and text not in refs:
            refs.append(text)
        if len(refs) >= limit:
            break
    return refs


def _publishable_route(route: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """Cap the candidate list and withhold entries the public boundary rejects."""
    visible: list[dict[str, str]] = []
    withheld = 0
    for candidate in route["candidates"]:
        try:
            validate_public_safe_value(candidate, path="peer_route.candidate")
        except ValueError:
            withheld += 1
            continue
        visible.append(candidate)
    published = {key: value for key, value in route.items() if key != "candidates"}
    published["candidates"] = visible[:MAX_ROUTE_CANDIDATES]
    if withheld:
        published["withheld_candidate_count"] = withheld
    return published, withheld


def _sanitize_row(
    row: Mapping[str, Any],
    *,
    binding_goals: list[Any],
    include_route: bool,
    managed_bindings: Iterable[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    agent_id = _compact(row.get("agent_id"), limit=120)
    todo = _as_mapping(row.get("current_todo"))
    todo_id = _compact(todo.get("todo_id"), limit=80)
    stale_hint = _as_mapping(row.get("stale_claim_hint"))
    lease = _as_mapping(_as_mapping(row.get("execution")).get("lease"))
    peer_route: dict[str, Any] = {}
    withheld_candidates = 0
    if include_route and agent_id:
        peer_route, withheld_candidates = _publishable_route(
            summarize_agent_binding_routes(
                binding_goals,
                agent_id=agent_id,
                managed_bindings=managed_bindings,
            )
        )
    return {
        "raw_agent_id": str(row.get("agent_id") or "").strip(),
        "agent_id": agent_id,
        "agent_model": _compact(row.get("agent_model"), limit=60),
        "todo_id": todo_id,
        "normalized_todo_id": normalize_todo_id(todo_id) if todo_id else None,
        "todo_status": _compact(todo.get("status"), limit=40),
        "lease_status": _compact(lease.get("status"), limit=40),
        "lease_expired": lease.get("expired") if isinstance(lease.get("expired"), bool) else None,
        "task_class": _compact(todo.get("task_class"), limit=60),
        "action_kind": _compact(todo.get("action_kind"), limit=60),
        "priority": _compact(todo.get("priority"), limit=20),
        "claimed_by": _compact(todo.get("claimed_by"), limit=120),
        "stale_hint_state": _compact(stale_hint.get("state"), limit=60),
        "todo_updated_at": _compact(todo.get("updated_at"), limit=60),
        "last_activity_at": _compact(
            row.get("last_activity_at") or todo.get("updated_at"), limit=60
        ),
        "title": _compact(todo.get("title") or todo.get("text"), limit=220),
        "observation_refs": _compact_refs(row.get("evidence_refs"), limit=MAX_OBSERVATION_REFS),
        "delivery_refs": _compact_refs(row.get("handoff_refs"), limit=MAX_DELIVERY_REFS),
        "peer_route": peer_route,
        "withheld_route_candidates": withheld_candidates,
    }


def explain_agent_routing(
    goal: dict[str, Any], *, agent_id: str | None, action_kind: str,
) -> dict[str, Any]:
    """Use the same registry snapshot and profile codec as quota selection."""
    from ..todos.contract import normalize_todo_action_kind
    from .identity import build_quota_agent_identity

    action = normalize_todo_action_kind(action_kind)
    if not action:
        raise ValueError("--routing-for requires a single Todo action kind")
    validate_public_safe_value([goal["id"], agent_id, action])
    identity = build_quota_agent_identity(goal, agent_id=agent_id)
    if not identity or identity["agent_id"] != agent_id:
        raise ValueError("--routing-for requires an exact registered --agent-id")
    profile = identity.get("agent_profile")
    return effect_runtime_result("agent.directory.policy", {
        "operation": "routing", "resolved_goal": goal["id"], "caller": agent_id,
        "registered": identity["registered"], "has_peers": len(identity["registered_agents"]) > 1,
        "action_kind": action,
        "profile": {key: profile[key] for key in (
            "agent_id", "preferred_action_kinds", "avoid_action_kinds", "default_task_classes",
        ) if key in profile} if profile else None,
    })["result"]


def build_peer_agent_directory(
    status_payload: Mapping[str, Any],
    *,
    goal_id: str | None = None,
    caller_agent_id: str | None = None,
    available_capabilities: Any = None,
    execution_facts: Any = None,
    cursor: str | None = None,
    registry_path: Path | str | None = None,
    runtime_root: Path | str | None = None,
    chat_runtime_roots: Sequence[Path | str] | None = None,
) -> dict[str, Any]:
    """Return a bounded `peer_agent_directory_v0` packet for one Goal."""
    payload = status_payload if isinstance(status_payload, Mapping) else {}
    resolved_goal = _compact(goal_id or payload.get("goal_filter"), limit=120)
    caller = _compact(caller_agent_id, limit=120)
    cursor_value = _compact(cursor, limit=120)
    if cursor and not cursor_value:
        raise ValueError("cursor is not a publishable agent id")
    if execution_facts is None:
        raw_projection = payload.get("agent_management_projection")
        execution_facts = effect_runtime_result(
            "agent.directory.policy",
            {
                "operation": "projected_execution_facts",
                "projection": dict(raw_projection) if isinstance(raw_projection, Mapping) else {},
            },
        ).get("result")
    facts = execution_facts if isinstance(execution_facts, Mapping) else None
    status = dict(payload)
    projection = build_agent_management_projection(
        status,
        available_capabilities=available_capabilities,
        execution_facts=dict(facts) if facts is not None else None,
        after_agent_id=cursor_value,
    )
    agent_rows = [row for row in _as_list(projection.get("agents")) if isinstance(row, Mapping)]
    registered_ids = registered_agent_ids(status)
    caller_unauthorized = bool(caller and caller not in registered_ids)
    binding_goals = _as_list(_as_mapping(payload.get("run_history")).get("goals"))
    raw_registry = registry_path if registry_path is not None else payload.get("registry")
    resolved_registry = (
        Path(raw_registry).expanduser()
        if isinstance(raw_registry, (str, Path)) and str(raw_registry).strip()
        else None
    )
    if resolved_registry is not None and not resolved_registry.is_file():
        resolved_registry = None
    raw_runtime = runtime_root if runtime_root is not None else payload.get("runtime_root")
    resolved_runtime = (
        Path(raw_runtime).expanduser()
        if isinstance(raw_runtime, (str, Path)) and str(raw_runtime).strip()
        else None
    )
    managed_bindings: tuple[dict[str, str], ...] | None = None
    if not caller_unauthorized and (
        resolved_registry is not None
        or resolved_runtime is not None
        or bool(chat_runtime_roots)
    ):
        managed_snapshot = observe_managed_peer_sessions(
            goals=binding_goals,
            registry_path=resolved_registry,
            runtime_root=resolved_runtime,
            chat_runtime_roots=chat_runtime_roots,
        )
        if managed_snapshot.roots_scanned:
            managed_bindings = managed_snapshot.active_bindings

    sanitized_rows: list[dict[str, Any]] = []
    included_count = 0
    for row in agent_rows:
        candidate_id = _compact(row.get("agent_id"), limit=120)
        include_route = bool(
            candidate_id and not caller_unauthorized and included_count < MAX_DIRECTORY_ROWS
        )
        if include_route:
            included_count += 1
        sanitized_rows.append(
            _sanitize_row(
                row,
                binding_goals=binding_goals,
                include_route=include_route,
                managed_bindings=managed_bindings,
            )
        )

    return dict(
        effect_runtime_result(
            "agent.directory.policy",
            {
                "operation": "build_packet",
                "resolved_goal": resolved_goal,
                "caller": caller,
                "cursor_value": cursor_value,
                "collected_at": now_utc_iso(),
                "registered_ids": sorted(registered_ids),
                "facts_present": facts is not None,
                "fact_agent_ids": sorted(str(k) for k in facts) if facts is not None else [],
                "sanitized_rows": sanitized_rows,
                "source_summary": dict(_as_mapping(projection.get("source_summary"))),
                "max_directory_rows": MAX_DIRECTORY_ROWS,
                "max_rollup_agents": MAX_ROLLUP_AGENTS,
            },
        )["result"]
    )
