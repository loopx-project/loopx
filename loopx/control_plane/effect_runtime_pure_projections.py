"""Audited pure, revision-pinned request-scoped projection reuse for Effect runtime."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import json

# Strictly synchronous, deterministic TypeScript handlers with zero filesystem,
# authority, clock, environment, randomness, or mutable-state access. Results
# are shared ONLY inside an active ``effect_runtime_request_scope()`` under an
# exact JSON-serialized key and returned as fresh parsed copies.
PURE_REQUEST_SCOPED_METHODS: frozenset[str] = frozenset({
    "agents.scope.evaluate",
    "goal.replan_rules.evaluate",
    "quota.delivery_workspace_causality.evaluate",
    "quota.selected_todo.project",
    "scheduler.automation_liveness.evaluate",
    "status.diagnose_projection.project",
    "todo.context.page",
    "todo.frontier_revision.project",
    "work_item.lifecycle.evaluate",
})


def is_pure_request_scoped_method(method: str) -> bool:
    """Return True when ``method`` is audited for exact-key request-scoped reuse."""
    return method in PURE_REQUEST_SCOPED_METHODS


def pure_projection_cache_key(
    method: str,
    params: Mapping[str, object],
    *,
    timeout: float,
    retry_safe: bool,
    large_local_snapshot: bool,
) -> bytes | None:
    """Serialize an exact, order- and type-preserving request-scope lookup key."""
    # Preserve JSON key order and scalar types (bool/int, signed zero, exact
    # integers) and include the method name so distinct handlers never collide.
    try:
        return json.dumps(
            [method, params, timeout, retry_safe, large_local_snapshot],
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError, OverflowError, UnicodeError, RecursionError):
        # Invalid/non-JSON inputs must still reach the TypeScript validator.
        return None


def encode_pure_projection_result(result: object) -> bytes | None:
    """Encode a dictionary result for mutation-isolated request-scope storage."""
    if not isinstance(result, dict):
        return None
    try:
        return json.dumps(
            result,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError, OverflowError, UnicodeError, RecursionError):
        return None


def validate_todo_context_result(
    method: str,
    params: Mapping[str, object],
    result: object,
) -> object:
    """Validate ``todo.context.page`` display-view bundle responses."""
    if method != "todo.context.page" or set(params) != {"summary_display_views"}:
        return result
    views = params["summary_display_views"]
    if not isinstance(views, Mapping):
        raise AttributeError("summary_display_views must be a mapping")
    requested = views.get("view_names", ("summary", "planning", "terminal"))
    if not isinstance(result, dict):
        raise RuntimeError("invalid TypeScript Todo source views")
    if not isinstance(requested, Iterable):
        raise TypeError(f"{type(requested).__name__!r} object is not iterable")
    if any(
        not isinstance(result.get(view), list)
        or any(not isinstance(row, dict) for row in result[view])
        for view in requested
    ):
        raise RuntimeError("invalid TypeScript Todo source views")
    return result
