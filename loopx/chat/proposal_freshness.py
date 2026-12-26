"""Freshness projection facade for Core Chat action proposals.

All semantic config digest, expiration, and supersession rules live in
``loopx/control_plane/collaboration/chat_proposal_freshness.ts``.
This module retains only canonical monitor Todo lookups and batches projection
into one TypeScript Effect runtime call.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
import json
import math
from typing import Any

from ..control_plane.effect_runtime import effect_runtime_result
from ..control_plane.runtime.time import now_utc, parse_timestamp
from ..control_plane.todos.list_readback import list_goal_todos
from .todo_source import resolve_chat_todo_source

# Semantic monitor configuration fields whose change genuinely supersedes a
# pending `monitor.update` edit proposal (retained as public export; owned by TS).
MONITOR_SEMANTIC_CONFIG_FIELDS: tuple[str, ...] = (
    "text",
    "status",
    "done",
    "archive_state",
    "target_key",
    "cadence",
    "watch_only",
    "expires_at",
    "resume_when",
    "task_repository",
    "claimed_by",
    "priority",
    "material_change_generation",
)


def _as_dict(value: object) -> dict[str, object]:
    return dict(value) if isinstance(value, Mapping) else {}


def _todo_lookup_key(goal_id: str, todo_id: str) -> str:
    return f"{goal_id}\0{todo_id}"


def _now_iso(now_dt: object | None) -> str:
    current_now = now_dt if now_dt is not None else now_utc()
    return current_now.isoformat().replace("+00:00", "Z")  # type: ignore[union-attr]


def _json_safe_value(value: object) -> object:
    """Match Python ``json.dumps(..., default=str)`` before JSON RPC transport."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, Mapping):
        return {str(key): _json_safe_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe_value(item) for item in value]
    return str(value)


def _exact_number_tokens(value: object, *, prefix: list[object]) -> list[list[object]]:
    """Record exact Python spellings for floats and ints outside JS safe range."""
    tokens: list[list[object]] = []

    def visit(item: object, path: list[object]) -> None:
        if type(item) is float and math.isfinite(item):
            tokens.append([path, json.dumps(item, allow_nan=False)])
        elif type(item) is int and abs(item) > 2**53 - 1:
            tokens.append([path, json.dumps(item, allow_nan=False)])
        elif isinstance(item, Mapping):
            for key, child in item.items():
                visit(child, [*path, key])
        elif isinstance(item, list):
            for index, child in enumerate(item):
                visit(child, [*path, index])

    visit(value, prefix)
    return tokens


def monitor_semantic_config_digest(todo: Mapping[str, object]) -> str:
    """Delegate semantic monitor configuration digest to TypeScript owner."""
    safe_todo = _json_safe_value(todo)
    payload: dict[str, object] = {"mode": "monitor_digest", "todo": safe_todo}
    tokens = _exact_number_tokens(safe_todo, prefix=["todo"])
    if tokens:
        payload["source_number_tokens"] = tokens
    result = effect_runtime_result("chat.proposal.project_freshness", payload)
    return str(result["digest"])


def lookup_monitor_todo(
    host: Any,
    goal_id: str,
    todo_id: str,
    *,
    cache: dict[tuple[str, str], dict[str, object] | None] | None = None,
) -> dict[str, object] | None:
    """Read the canonical target Todo dict (fail-open returning ``None`` on error)."""
    key = (goal_id, todo_id)
    if cache is not None and key in cache:
        return cache[key]
    todo_dict: dict[str, object] | None = None
    try:
        source = resolve_chat_todo_source(host, goal_id)
        listed = list_goal_todos(
            **source.writer_scope(),
            goal_id=goal_id,
            role="agent",
            todo_id=todo_id,
        )
        todo = listed.get("todo")
        if isinstance(todo, Mapping):
            todo_dict = dict(todo)
    except Exception:
        todo_dict = None
    if cache is not None:
        cache[key] = todo_dict
    return todo_dict


def capture_monitor_config_digest(
    host: Any,
    action_kind: str,
    normalized_parameters: Mapping[str, object],
) -> str | None:
    """Capture the target monitor's semantic config digest at preview time."""
    if action_kind != "monitor.update":
        return None
    raw_goal = normalized_parameters.get("goal_id")
    raw_todo = normalized_parameters.get("todo_id")
    if not (isinstance(raw_goal, str) and raw_goal.strip() and isinstance(raw_todo, str) and raw_todo.strip()):
        return None
    todo = lookup_monitor_todo(host, raw_goal.strip(), raw_todo.strip())
    return monitor_semantic_config_digest(todo) if todo is not None else None


def _monitor_target_for_proposal(proposal: Mapping[str, object]) -> tuple[str, str] | None:
    """Return ``(goal_id, todo_id)`` when a proposal needs a monitor Todo lookup."""
    if proposal.get("status") != "preview_ready" or proposal.get("action_kind") != "monitor.update":
        return None
    raw_created = proposal.get("created_at")
    if not (isinstance(raw_created, str) and parse_timestamp(raw_created) is not None):
        return None
    context = _as_dict(proposal.get("context"))
    params = _as_dict(proposal.get("normalized_parameters"))
    raw_goal = params.get("goal_id") or context.get("goal_id")
    raw_todo = params.get("todo_id")
    if isinstance(raw_goal, str) and raw_goal.strip() and isinstance(raw_todo, str) and raw_todo.strip():
        return raw_goal.strip(), raw_todo.strip()
    return None


def project_proposal_freshness(
    host: Any,
    proposal: dict[str, object],
    *,
    now_dt: object | None = None,
    todo_cache: dict[tuple[str, str], dict[str, object] | None] | None = None,
) -> dict[str, object]:
    """Project a single ``preview_ready`` proposal via the TypeScript freshness owner."""
    if proposal.get("status") != "preview_ready":
        return proposal
    target = _monitor_target_for_proposal(proposal)
    raw_todo = (
        lookup_monitor_todo(host, target[0], target[1], cache=todo_cache)
        if target is not None
        else None
    )
    safe_todo = _json_safe_value(raw_todo) if raw_todo is not None else None
    payload: dict[str, object] = {
        "proposal": proposal,
        "monitor_todo": safe_todo,
        "now_iso": _now_iso(now_dt),
    }
    if safe_todo is not None:
        tokens = _exact_number_tokens(safe_todo, prefix=["monitor_todo"])
        if tokens:
            payload["source_number_tokens"] = tokens
    result = effect_runtime_result("chat.proposal.project_freshness", payload)
    return dict(result["proposal"])  # type: ignore[arg-type]


def list_proposals_with_freshness(
    host: Any,
    *,
    goal_id: str | None,
    context_kind: str | None,
    status: str | None,
    project_recovery: Callable[[dict[str, object]], dict[str, object]],
) -> list[dict[str, object]]:
    """List proposals and project the entire batch in one TypeScript call."""
    query_status = None if status in {"preview_ready", "stale"} else status
    proposals = host.store.list(
        goal_id=goal_id, context_kind=context_kind, status=query_status
    )
    if not proposals:
        return []
    recovered = [project_recovery(proposal) for proposal in proposals]
    todo_cache: dict[tuple[str, str], dict[str, object] | None] = {}
    todos_by_key: dict[str, object] = {}
    tokens: list[list[object]] = []
    for proposal in recovered:
        target = _monitor_target_for_proposal(proposal)
        if target is not None:
            lookup_key = _todo_lookup_key(target[0], target[1])
            if lookup_key not in todos_by_key:
                raw_todo = lookup_monitor_todo(
                    host, target[0], target[1], cache=todo_cache
                )
                safe_todo = _json_safe_value(raw_todo) if raw_todo is not None else None
                todos_by_key[lookup_key] = safe_todo
                if safe_todo is not None:
                    tokens.extend(
                        _exact_number_tokens(
                            safe_todo,
                            prefix=["monitor_todos_by_key", lookup_key],
                        )
                    )
    payload: dict[str, object] = {
        "proposals": recovered,
        "monitor_todos_by_key": todos_by_key,
        "now_iso": _now_iso(None),
    }
    if tokens:
        payload["source_number_tokens"] = tokens
    projected_raw = effect_runtime_result(
        "chat.proposal.project_freshness",
        payload,
    )["proposals"]
    projected = [dict(item) for item in projected_raw]  # type: ignore[union-attr]
    if status is None:
        return projected
    return [proposal for proposal in projected if proposal.get("status") == status]
