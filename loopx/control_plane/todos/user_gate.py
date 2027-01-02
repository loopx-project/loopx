"""Python facade for TypeScript-owned Todo user-gate notification, fallback, and prompt policies.

Per-item tight-loop predicates (`open_todo_count`, `is_user_gate_todo_item`)
remain in-process to avoid per-item RPC overhead; summary-level gate detection,
notification assembly, scoped fallback projection, and gate prompt rendering
are delegated to the single TypeScript owner (`todos/user_gate_policy.ts`) under
`todo.user_gate.evaluate`.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import Enum
from pathlib import Path
from typing import Any, cast

from ..effect_runtime import effect_runtime_projection_result
from ..quota.effective_action import EffectiveAction
from .contract import TODO_TASK_CLASS_USER_GATE
from .todo_semantics import todo_item_task_class

TODO_USER_GATE_METHOD = "todo.user_gate.evaluate"
TODO_USER_GATE_REQUEST_SCHEMA = "todo_user_gate_policy_request_v0"
TODO_USER_GATE_RESULT_SCHEMA = "todo_user_gate_policy_result_v0"

USER_GATE_ACTION_KIND_HINTS = (
    "approval",
    "approve",
    "boundary",
    "gate",
    "blocker",
    "credential",
    "private",
    "production",
    "leaderboard",
    "submission",
    "public_claim",
)


def _wire_value(value: Any) -> Any:
    if isinstance(value, Enum):
        return _wire_value(value.value)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Mapping):
        return {str(key): _wire_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_wire_value(item) for item in value]
    return value


def _call_policy(operation: str, payload: dict[str, Any]) -> Any:
    response = effect_runtime_projection_result(
        TODO_USER_GATE_METHOD,
        {
            "schema_version": TODO_USER_GATE_REQUEST_SCHEMA,
            "operation": operation,
            **payload,
        },
    )
    if (
        not isinstance(response, Mapping)
        or response.get("schema_version") != TODO_USER_GATE_RESULT_SCHEMA
    ):
        raise RuntimeError(
            "TypeScript todo.user_gate.evaluate returned an invalid response"
        )
    return response.get("result")


def open_todo_count(summary: dict[str, Any] | None) -> int:
    if not isinstance(summary, dict):
        return 0
    try:
        return max(0, int(summary.get("open_count") or 0))
    except (TypeError, ValueError):
        return 0


def is_user_gate_todo_item(item: dict[str, Any]) -> bool:
    explicit_task_class = str(item.get("task_class") or "").strip()
    if explicit_task_class:
        return todo_item_task_class(item) == TODO_TASK_CLASS_USER_GATE
    if todo_item_task_class(item) == TODO_TASK_CLASS_USER_GATE:
        return True
    action_kind = str(item.get("action_kind") or "").strip().lower()
    if not action_kind:
        return False
    return any(hint in action_kind for hint in USER_GATE_ACTION_KIND_HINTS)


_USER_GATE_CANDIDATE_KEYS = (
    "gate_open_items",
    "first_open_items",
    "items",
    "backlog_items",
)


def _has_user_gate_candidate_items(summary: dict[str, Any]) -> bool:
    return any(
        isinstance(summary.get(key), list) and len(summary[key]) > 0
        for key in _USER_GATE_CANDIDATE_KEYS
    )


def open_user_gate_todo_items(summary: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(summary, dict) or not _has_user_gate_candidate_items(summary):
        return []
    result = _call_policy("open_user_gate_todo_items", {"summary": _wire_value(summary)})
    return cast(list[dict[str, Any]], result) if isinstance(result, list) else []


def has_open_user_gate_todo(summary: dict[str, Any] | None) -> bool:
    if not isinstance(summary, dict) or not _has_user_gate_candidate_items(summary):
        return False
    return bool(_call_policy("has_open_user_gate_todo", {"summary": _wire_value(summary)}))


def has_only_open_user_actions(
    summary: dict[str, Any] | None, *, require_explicit_rows: bool = False,
) -> bool:
    """Return whether every open user Todo is an explicit non-gating action."""
    if not isinstance(summary, dict):
        return False
    return bool(
        _call_policy(
            "has_only_open_user_actions",
            {
                "summary": _wire_value(summary),
                "require_explicit_rows": require_explicit_rows,
            },
        )
    )


def user_gate_todo_notify_reason(summary: dict[str, Any] | None) -> str:
    return cast(
        str,
        _call_policy(
            "user_gate_todo_notify_reason",
            {"summary": _wire_value(summary) if isinstance(summary, dict) else None},
        ),
    )


def should_notify_user_on_open_todo(
    *,
    state: str,
    waiting_on: str,
    user_todo_summary: dict[str, Any] | None,
) -> bool:
    return bool(
        _call_policy(
            "should_notify_user_on_open_todo",
            {
                "state": state,
                "waiting_on": waiting_on,
                "user_todo_summary": _wire_value(user_todo_summary)
                if isinstance(user_todo_summary, dict)
                else None,
            },
        )
    )


def open_todo_notify_reason(*, state: str, waiting_on: str) -> str:
    return cast(
        str,
        _call_policy(
            "open_todo_notify_reason",
            {"state": state, "waiting_on": waiting_on},
        ),
    )


def build_user_todo_notification(
    summary: dict[str, Any] | None,
    *,
    state: str,
    waiting_on: str,
    repeat_notification_required: bool = False,
    repeat_notification_reason: Any = None,
) -> dict[str, Any]:
    if not isinstance(summary, dict):
        return {}
    result = _call_policy(
        "build_user_todo_notification",
        {
            "summary": _wire_value(summary),
            "state": state,
            "waiting_on": waiting_on,
            "repeat_notification_required": bool(repeat_notification_required),
            "repeat_notification_reason": _wire_value(repeat_notification_reason),
        },
    )
    return cast(dict[str, Any], result) if isinstance(result, dict) else {}


def scoped_user_gate_fallback_fields() -> dict[str, Any]:
    """Project the existing scoped-fallback readback independently of execution."""
    return cast(dict[str, Any], _call_policy("scoped_user_gate_fallback_fields", {}))


def apply_scoped_user_gate_fallback_projection(
    payload: dict[str, Any],
    *,
    fallback: dict[str, Any] | None,
    replan_decision_allowed: bool,
) -> dict[str, Any]:
    if not fallback or replan_decision_allowed:
        return payload
    patch = _call_policy(
        "apply_scoped_user_gate_fallback_patch",
        {
            "effective_action": _wire_value(payload.get("effective_action")),
            "decision": _wire_value(payload.get("decision")),
            "obligation": _wire_value(payload.get("execution_obligation")),
            "fallback": _wire_value(fallback),
            "replan_decision_allowed": bool(replan_decision_allowed),
        },
    )
    if not isinstance(patch, dict):
        return payload
    patch_fields = dict(patch)
    obligation_patch = patch_fields.pop("obligation_patch", None)
    projected = {**payload, **patch_fields}
    if isinstance(obligation_patch, dict):
        projected["execution_obligation"] = obligation_patch
    projected["scoped_user_gate_fallback"] = fallback
    if patch_fields.get("effective_action") == EffectiveAction.SCOPED_USER_GATE_FALLBACK.value:
        projected["effective_action"] = EffectiveAction.SCOPED_USER_GATE_FALLBACK.value
    return projected


def build_gate_prompt(
    item: dict[str, Any],
    *,
    user_todo_summary: dict[str, Any] | None = None,
) -> str | None:
    if user_todo_summary is None:
        from .quota_summary import summarize_user_todos_for_quota

        user_todo_summary = summarize_user_todos_for_quota(item.get("user_todos"))
    result = _call_policy(
        "build_gate_prompt",
        {
            "operator_question": _wire_value(item.get("operator_question")),
            "recommended_action": _wire_value(item.get("recommended_action")),
            "next_handoff_condition": _wire_value(item.get("next_handoff_condition")),
            "missing_gates": _wire_value(item.get("missing_gates")),
            "user_todo_summary": _wire_value(user_todo_summary)
            if isinstance(user_todo_summary, dict)
            else None,
        },
    )
    return result if isinstance(result, str) else None
