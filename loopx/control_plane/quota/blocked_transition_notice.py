"""Python transport facade for the TypeScript-owned blocked-transition notice policy (#4381).

Public-safety path/secret redaction remains owned by ``public_safe_compact_text``.
All notice identity, admission, recovery-condition, responsible-party, digest,
owner-reason rendering, and canonical supersession rules live in
``loopx/control_plane/quota/blocked_transition_notice_policy.ts``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from ..effect_runtime import effect_runtime_projection_result
from ..runtime.public_safety import public_safe_compact_text

BLOCKED_TRANSITION_NOTICE_SCHEMA_VERSION = "blocked_transition_notice_v0"
BLOCKED_TRANSITION_NOTICE_KIND = "blocked_transition_notice"

# The transport-neutral notice remains pending until an authorized adapter
# records delivery/readback in its own receipt store.
NOTICE_DELIVERY_PENDING = "pending"

RESPONSIBLE_AGENT = "agent"
RESPONSIBLE_OWNER = "owner"
RESPONSIBLE_EXTERNAL = "external_dependency"

_POLICY_METHOD = "quota.blocked_transition_notice.evaluate"
_POLICY_REQUEST_SCHEMA = "blocked_transition_notice_policy_request_v0"
_POLICY_RESULT_SCHEMA = "blocked_transition_notice_policy_result_v0"


def _compact(value: Any, limit: int = 180) -> str:
    text = public_safe_compact_text(value, limit=limit)
    if text is None:
        return ""
    return str(text).strip()


def _wire_scalar(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


def _wire_item(item: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "todo_id": _compact(item.get("todo_id"), limit=120),
        "text": _compact(item.get("text"), limit=180),
        "status": _wire_scalar(item.get("status")),
        "role": _wire_scalar(item.get("role")),
        "task_class": _compact(item.get("task_class"), limit=60),
        "priority": _compact(item.get("priority"), limit=40),
        "reason": _compact(item.get("reason"), limit=240),
        "resume_when": _wire_scalar(item.get("resume_when")),
        "resume_ready": _wire_scalar(item.get("resume_ready")),
        "claimed_by": _compact(item.get("claimed_by"), limit=80),
        "superseded_by": _compact(item.get("superseded_by"), limit=120),
    }


def _wire_notice_reason_input(notice: Mapping[str, Any]) -> dict[str, Any]:
    task = notice.get("task")
    return {
        "task": {"text": _wire_scalar(task.get("text"))} if isinstance(task, Mapping) else None,
        "cause": _wire_scalar(notice.get("cause")),
        "impact": _wire_scalar(notice.get("impact")),
        "next_action": _wire_scalar(notice.get("next_action")),
    }


def _evaluate(operation: str, **payload: Any) -> dict[str, Any]:
    response = effect_runtime_projection_result(
        _POLICY_METHOD,
        {"schema_version": _POLICY_REQUEST_SCHEMA, "operation": operation, **payload},
    )
    if not isinstance(response, dict) or response.get("schema_version") != _POLICY_RESULT_SCHEMA:
        raise RuntimeError("TypeScript blocked transition notice policy result shape mismatch")
    return response


def blocked_transition_notice_identity(item: Mapping[str, Any]) -> str | None:
    """Return the stable identity of a blocker, or ``None`` when unidentifiable."""
    if not isinstance(item, Mapping):
        return None
    return cast(str | None, _evaluate("identity", item=_wire_item(item)).get("identity"))


def build_blocked_transition_notice(
    item: Mapping[str, Any],
    *,
    selected_executable: Mapping[str, Any] | None = None,
    fallback_assessed: bool = True,
) -> dict[str, Any] | None:
    """Build the typed first-transition notice for one blocked Todo."""
    if not isinstance(item, Mapping):
        return None
    selected = (
        {"text": _compact(selected_executable.get("text"))}
        if isinstance(selected_executable, Mapping)
        else None
    )
    return cast(
        dict[str, Any] | None,
        _evaluate(
            "build",
            item=_wire_item(item),
            selected_executable=selected,
            fallback_assessed=bool(fallback_assessed),
        ).get("notice"),
    )


def blocked_transition_notice_owner_reason(notice: Mapping[str, Any]) -> str | None:
    """Render one typed notice as the single sentence the owner reads."""
    if not isinstance(notice, Mapping):
        return None
    return cast(
        str | None,
        _evaluate("owner_reason", notice=_wire_notice_reason_input(notice)).get("reason"),
    )


def blocked_priority_fallback_owner_reason(fallback: Mapping[str, Any]) -> str | None:
    """Render the owner-facing reason for a blocked-priority-fallback payload."""
    if not isinstance(fallback, Mapping):
        return None
    raw_notices = fallback.get("blocked_transition_notices")
    wire_notices = (
        [_wire_notice_reason_input(entry) for entry in raw_notices if isinstance(entry, Mapping)]
        if isinstance(raw_notices, list)
        else None
    )
    return cast(
        str | None,
        _evaluate(
            "fallback_owner_reason",
            fallback={
                "blocked_transition_notices": wire_notices,
                "reason": _wire_scalar(fallback.get("reason")),
            },
        ).get("reason"),
    )


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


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
    raw_existing = fallback.get("blocked_transition_notices", [])
    existing_notices = (
        [dict(entry) for entry in raw_existing if isinstance(entry, Mapping)]
        if isinstance(raw_existing, list)
        else []
    )
    raw_items: list[dict[str, Any]] = []
    wire_items: list[dict[str, Any]] = []
    queue = _mapping(status.get("attention_queue"))
    for goal in queue.get("items", []):
        if not isinstance(goal, Mapping) or str(goal.get("goal_id") or "") != goal_id:
            continue
        for lane in ("agent_todos", "user_todos"):
            group = _mapping(goal.get(lane))
            for item in group.get("items", []):
                if not isinstance(item, Mapping):
                    continue
                raw_items.append(dict(item))
                wire_items.append(_wire_item(item))

    result = _evaluate(
        "collect",
        existing_notices=existing_notices,
        observed_items=wire_items,
        selected_executable={"text": _compact(selected.get("text"))} if selected else None,
        fallback_assessed=bool(fallback_assessed),
    )
    notices = cast(list[dict[str, Any]], result.get("notices") or [])
    observed_identities = cast(list[str | None], result.get("observed_identities") or [])
    observed: dict[str, dict[str, Any]] = {}
    for identity, raw_item in zip(observed_identities, raw_items, strict=True):
        if identity is not None:
            observed[identity] = raw_item
    return notices, observed
