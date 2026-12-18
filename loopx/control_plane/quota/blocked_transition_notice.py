"""Typed blocked-transition notice contract (#4381).

Public-safety text compaction stays owned here via ``public_safe_compact_text``;
notice construction, responsible-party classification, recovery-condition
synthesis, canonical SHA-256 ``blocker_revision`` digesting, owner-reason
rendering, and O(1) batch collection/reconciliation are owned by
``blocked_transition_notice_policy.ts`` under
``quota.blocked_transition_notice.project``.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Mapping
from enum import Enum
from typing import Any

from ..effect_runtime import effect_runtime_projection_result
from ..runtime.public_safety import public_safe_compact_text
from ..todos.contract import normalize_todo_role, normalize_todo_status
from ..todos.resume_condition import normalize_todo_resume_when

BLOCKED_TRANSITION_NOTICE_SCHEMA_VERSION = "blocked_transition_notice_v0"
BLOCKED_TRANSITION_NOTICE_KIND = "blocked_transition_notice"
BLOCKED_TRANSITION_NOTICE_POLICY_METHOD = "quota.blocked_transition_notice.project"
BLOCKED_TRANSITION_NOTICE_POLICY_REQUEST_SCHEMA = (
    "blocked_transition_notice_policy_request_v0"
)
BLOCKED_TRANSITION_NOTICE_POLICY_RESULT_SCHEMA = (
    "blocked_transition_notice_policy_result_v0"
)

# The transport-neutral notice remains pending until an authorized adapter
# records delivery/readback in its own receipt store.
NOTICE_DELIVERY_PENDING = "pending"

RESPONSIBLE_AGENT = "agent"
RESPONSIBLE_OWNER = "owner"
RESPONSIBLE_EXTERNAL = "external_dependency"


def _unwrap(value: Any) -> Any:
    return value.value if isinstance(value, Enum) else value


def _compact(value: Any, limit: int = 180) -> str:
    text = public_safe_compact_text(_unwrap(value), limit=limit)
    if text is None:
        return ""
    return str(text).strip()


def _wire_json(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _wire_json(entry) for key, entry in value.items()}
    if isinstance(value, (list, tuple)):
        return [_wire_json(entry) for entry in value]
    if isinstance(value, (set, frozenset)):
        items = [_wire_json(entry) for entry in value]
        return sorted(items, key=lambda item: (type(item).__name__, str(item)))
    raw = _unwrap(value)
    if raw is None or isinstance(raw, (bool, int, float, str)):
        return str(raw) if isinstance(raw, float) and not math.isfinite(raw) else raw
    return str(raw)


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def blocked_transition_notice_identity(item: Mapping[str, Any]) -> str | None:
    """Return the stable identity of a blocker, or ``None`` when unidentifiable."""
    todo_id = _compact(item.get("todo_id"), limit=120)
    if todo_id:
        return f"todo:{todo_id}"
    text = _compact(item.get("text"))
    if not text:
        return None
    return f"text:{hashlib.sha256(text.encode('utf-8')).hexdigest()[:16]}"


def _item_wire_facts(item: Mapping[str, Any]) -> dict[str, Any]:
    raw_ready = _unwrap(item.get("resume_ready"))
    return {
        "todo_id": _compact(item.get("todo_id"), limit=120),
        "text": _compact(item.get("text")),
        "status": normalize_todo_status(_unwrap(item.get("status"))) or "open",
        "role": normalize_todo_role(_unwrap(item.get("role"))) or "",
        "task_class": _compact(item.get("task_class"), limit=60),
        "priority": _compact(item.get("priority"), limit=40),
        "reason": _compact(item.get("reason"), limit=240),
        "claimed_by": _compact(item.get("claimed_by"), limit=80),
        "superseded_by": _compact(item.get("superseded_by"), limit=120),
        "normalized_resume_when": normalize_todo_resume_when(_unwrap(item.get("resume_when"))),
        "resume_ready_is_false": raw_ready is False,
        "resume_ready_label": str(raw_ready).lower(),
    }


def _invoke_policy(operation: str, payload: dict[str, Any]) -> dict[str, Any]:
    response = effect_runtime_projection_result(
        BLOCKED_TRANSITION_NOTICE_POLICY_METHOD,
        {
            "schema_version": BLOCKED_TRANSITION_NOTICE_POLICY_REQUEST_SCHEMA,
            "operation": operation,
            **payload,
        },
    )
    if (
        not isinstance(response, dict)
        or response.get("schema_version")
        != BLOCKED_TRANSITION_NOTICE_POLICY_RESULT_SCHEMA
    ):
        raise RuntimeError(
            "Invalid TypeScript blocked transition notice policy response"
        )
    return response


def build_blocked_transition_notice(
    item: Mapping[str, Any],
    *,
    selected_executable: Mapping[str, Any] | None = None,
    fallback_assessed: bool = True,
) -> dict[str, Any] | None:
    """Build the typed first-transition notice for one blocked Todo."""
    if not isinstance(item, Mapping):
        return None
    selected_text = _compact(
        selected_executable.get("text") if isinstance(selected_executable, Mapping) else None
    )
    notice = _invoke_policy(
        "build",
        {
            "item": _item_wire_facts(item),
            "selected_executable_text": selected_text,
            "fallback_assessed": bool(fallback_assessed),
        },
    ).get("notice")
    if notice is not None and not isinstance(notice, dict):
        raise RuntimeError(
            "Invalid TypeScript blocked transition notice policy response"
        )
    return notice


def blocked_transition_notice_owner_reason(notice: Mapping[str, Any]) -> str | None:
    """Render one typed notice as the single sentence the owner reads."""
    if not isinstance(notice, Mapping):
        return None
    reason = _invoke_policy(
        "render_owner_reason", {"notice": _wire_json(notice)}
    ).get("reason")
    return reason if isinstance(reason, str) else None


def blocked_priority_fallback_owner_reason(fallback: Mapping[str, Any]) -> str | None:
    """Render the owner-facing reason for a blocked-priority-fallback payload."""
    if not isinstance(fallback, Mapping):
        return None
    reason = _invoke_policy(
        "render_fallback_reason", {"fallback": _wire_json(fallback)}
    ).get("reason")
    return reason if isinstance(reason, str) else None


def collect_blocked_transition_notices(
    status: Mapping[str, Any],
    goal_id: str,
    quota_packet: Mapping[str, Any],
    *,
    fallback_assessed: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Collect canonical blockers; shared by local attention and Lark delivery."""
    fallback = _mapping(quota_packet.get("blocked_priority_fallback"))
    selected = _mapping(fallback.get("selected_executable"))
    raw_fallback_notices = fallback.get("blocked_transition_notices", [])
    wire_fallback_notices = (
        [
            _wire_json(entry)
            for entry in raw_fallback_notices
            if isinstance(entry, Mapping)
        ]
        if isinstance(raw_fallback_notices, (list, tuple))
        else []
    )
    raw_items: list[Mapping[str, Any]] = []
    wire_items: list[dict[str, Any]] = []
    queue = _mapping(status.get("attention_queue"))
    queue_items = queue.get("items", [])
    if isinstance(queue_items, (list, tuple)):
        for goal in queue_items:
            if not isinstance(goal, Mapping) or str(_unwrap(goal.get("goal_id")) or "") != goal_id:
                continue
            for lane in ("agent_todos", "user_todos"):
                group = _mapping(goal.get(lane))
                lane_items = group.get("items", [])
                if not isinstance(lane_items, (list, tuple)):
                    continue
                for item in lane_items:
                    if not isinstance(item, Mapping):
                        continue
                    raw_items.append(item)
                    wire_items.append(_item_wire_facts(item))

    response = _invoke_policy(
        "collect",
        {
            "fallback_notices": wire_fallback_notices,
            "selected_executable_text": _compact(selected.get("text")),
            "fallback_assessed": bool(fallback_assessed),
            "observed_items": wire_items,
        },
    )
    notices = response.get("notices")
    identities = response.get("item_identities")
    if (
        not isinstance(notices, list)
        or any(not isinstance(row, dict) for row in notices)
        or not isinstance(identities, list)
        or len(identities) != len(raw_items)
    ):
        raise RuntimeError(
            "Invalid TypeScript blocked transition notice collect policy response"
        )
    observed: dict[str, dict[str, Any]] = {}
    for raw_item, identity in zip(raw_items, identities, strict=True):
        if isinstance(identity, str) and identity:
            observed[identity] = dict(raw_item)
    return notices, observed
