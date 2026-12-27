"""Pure validation, compaction, and Markdown rendering facade for human rewards.

Public-safety text classification stays single-owned here via
``validate_public_safe_text`` and ``TEXT_OWNER_CATEGORIES``; reward/lesson
compaction, coordination summary assembly, YAML frontmatter timestamp updates,
Progress Ledger insertion, effect descriptions, and Markdown rendering are owned
by ``reward_rendering_policy.ts`` under ``runtime.reward_rendering.project``.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from datetime import datetime, timezone
from enum import Enum

from ...public_safe_text import TEXT_OWNER_CATEGORIES, classify_private_text
from ..effect_runtime import EffectRuntimeRejected, effect_runtime_projection_result
from .run_compaction import HUMAN_REWARD_LESSON_STRUCTURED_SCOPE_FIELDS

REWARD_VALUES = {"positive", "negative", "mixed", "neutral"}
LESSON_KINDS = {
    "route",
    "priority",
    "benchmark_protocol",
    "safety_boundary",
    "operating_rule",
}

_POLICY_METHOD = "runtime.reward_rendering.project"
_REQUEST_SCHEMA = "reward_rendering_policy_request_v0"
_RESULT_SCHEMA = "reward_rendering_policy_result_v0"


def now_utc() -> str:
    """Return UTC ISO-8601 timestamp truncated to whole seconds."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def now_local() -> str:
    """Return local ISO-8601 timestamp truncated to whole seconds."""
    return datetime.now(timezone.utc).astimezone().replace(microsecond=0).isoformat()


def public_safe_text_guidance(label: str) -> str:
    """Return operator guidance tailored to the rejected control-plane field."""
    normalized = label.lower().replace("-", "_")
    if "next_action" in normalized or "recommended_action" in normalized:
        return (
            "this field is usually local-control state; use validate_local_control_text "
            "for private project routing, or a public-safe alias only on exported surfaces"
        )
    if "todo" in normalized:
        return (
            "use a compact public-safe todo alias or summary here; keep raw local "
            "paths, private URLs, task bodies, and logs in evidence/private payloads"
        )
    if "evidence" in normalized:
        return (
            "use a compact public-safe evidence pointer here; keep raw logs, local "
            "paths, and private URLs in private payloads"
        )
    return (
        "use a public-safe summary or alias here; keep raw local paths, private "
        "URLs, and raw evidence in private payloads"
    )


def validate_public_safe_text(label: str, value: str | None) -> None:
    """Reject text that carries private paths, URLs, or credential-shaped values."""
    if classify_private_text(value, categories=TEXT_OWNER_CATEGORIES) is not None:
        raise ValueError(
            f"{label} contains a private-looking value; "
            + public_safe_text_guidance(label)
        )


def _unwrap(value: object) -> object:
    value_type = type(value)
    if value_type is str or value_type is int or value_type is bool or value_type is float or value is None:
        return value
    return value.value if isinstance(value, Enum) else value


def _wire_json(value: object) -> object:
    value_type = type(value)
    if value_type is str or value_type is int or value_type is bool or value is None:
        return value
    if value_type is float:
        return value if math.isfinite(value) else str(value)
    if value_type is dict:
        return {
            key if type(key) is str else str(key): _wire_json(entry)
            for key, entry in value.items()
        }
    if value_type is list or value_type is tuple:
        return [_wire_json(entry) for entry in value]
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


def _prepare_scope_value(field: str, value: object) -> object:
    raw = _unwrap(value)
    if raw is None or raw == "" or raw == []:
        return None
    if isinstance(raw, str):
        cleaned = raw.strip()
        if cleaned:
            validate_public_safe_text(f"lesson {field}", cleaned)
        return raw
    if isinstance(raw, (list, tuple, set, frozenset)):
        entries = (
            sorted(raw, key=lambda item: (type(item).__name__, str(item)))
            if isinstance(raw, (set, frozenset))
            else raw
        )
        wire_items: list[str] = []
        for entry in entries:
            cleaned = str(_unwrap(entry) or "").strip()
            if cleaned:
                validate_public_safe_text(f"lesson {field}", cleaned)
                wire_items.append(cleaned)
        return wire_items
    if isinstance(raw, Mapping):
        nested: dict[str, object] = {}
        for key, entry in raw.items():
            if not isinstance(key, str) or entry is None or entry == "":
                continue
            prepared = _prepare_scope_value(f"{field}.{key}", entry)
            if prepared is not None:
                nested[key] = prepared
        return nested or None
    return None


def _compact_reward_lesson_scope_value(
    field: str,
    value: object,
) -> str | list[str] | dict[str, object] | None:
    prepared = _prepare_scope_value(field, value)
    if prepared is None:
        return None
    result = _invoke_policy(
        "compact_reward_lesson_scope_value", {"value": prepared}
    ).get("value")
    if result is None or isinstance(result, str):
        return result
    if isinstance(result, list) and all(isinstance(item, str) for item in result):
        return result
    if isinstance(result, dict):
        return result
    raise RuntimeError("Invalid TypeScript compact_reward_lesson_scope_value response")


def _prepare_lesson_wire(lesson: Mapping[str, object]) -> dict[str, object]:
    kind = str(_unwrap(lesson.get("kind")) or "").strip()
    summary = str(_unwrap(lesson.get("summary")) or "").strip()
    if kind not in LESSON_KINDS:
        raise ValueError(f"lesson kind must be one of: {', '.join(sorted(LESSON_KINDS))}")
    if not summary:
        raise ValueError("lesson summary is required when lesson metadata is provided")
    validate_public_safe_text("lesson summary", summary)
    wire: dict[str, object] = {"kind": kind, "summary": summary}
    for field in ("avoid", "prefer"):
        raw_value = lesson.get(field) or []
        if isinstance(raw_value, str):
            raw_items: Iterable[object] = (raw_value,)
        elif isinstance(raw_value, Iterable) and not isinstance(raw_value, (bytes, bytearray)):
            raw_items = raw_value
        else:
            raise ValueError(f"lesson {field} must be iterable")
        cleaned_items: list[str] = []
        for raw_item in raw_items:
            item = str(_unwrap(raw_item) or "").strip()
            if not item:
                continue
            validate_public_safe_text(f"lesson {field}", item)
            cleaned_items.append(item)
        wire[field] = cleaned_items
    for field in HUMAN_REWARD_LESSON_STRUCTURED_SCOPE_FIELDS:
        if field in lesson:
            wire[field] = _prepare_scope_value(field, lesson[field])
    return wire


def _invoke_policy(operation: str, payload: dict[str, object]) -> dict[str, object]:
    try:
        response = effect_runtime_projection_result(
            _POLICY_METHOD,
            {"schema_version": _REQUEST_SCHEMA, "operation": operation, **payload},
        )
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from None
    if not isinstance(response, dict) or response.get("schema_version") != _RESULT_SCHEMA:
        raise RuntimeError("Invalid TypeScript reward rendering policy response")
    return response


def compact_reward_lesson(lesson: Mapping[str, object]) -> dict[str, object]:
    """Validate and compact structured lesson guidance attached to a reward."""
    result = _invoke_policy(
        "compact_reward_lesson",
        {
            "lesson": _prepare_lesson_wire(lesson),
            "structured_scope_fields": list(HUMAN_REWARD_LESSON_STRUCTURED_SCOPE_FIELDS),
        },
    ).get("lesson")
    if not isinstance(result, dict):
        raise RuntimeError("Invalid TypeScript compact_reward_lesson response")
    return result


def compact_reward(
    *,
    recorded_at: str | None,
    decision: str,
    reward: str,
    reason_summary: str,
    follow_up: str | None,
    lesson: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Validate and compact a human reward input payload."""
    reward_text = str(_unwrap(reward))
    if reward_text not in REWARD_VALUES:
        raise ValueError(f"reward must be one of: {', '.join(sorted(REWARD_VALUES))}")
    validate_public_safe_text("decision", decision)
    validate_public_safe_text("reason_summary", reason_summary)
    validate_public_safe_text("follow_up", follow_up)
    result = _invoke_policy(
        "compact_reward",
        {
            "recorded_at": recorded_at,
            "fallback_recorded_at": now_utc(),
            "decision": decision,
            "reward": reward_text,
            "reason_summary": reason_summary,
            "follow_up": follow_up,
            "lesson": _prepare_lesson_wire(lesson) if lesson else None,
            "structured_scope_fields": list(HUMAN_REWARD_LESSON_STRUCTURED_SCOPE_FIELDS),
        },
    ).get("reward")
    if not isinstance(result, dict):
        raise RuntimeError("Invalid TypeScript compact_reward response")
    return result


def build_reward_coordination(
    *,
    goal_id: str,
    selected_run: Mapping[str, object],
    reward: Mapping[str, object],
    dry_run: bool,
) -> dict[str, object]:
    """Build active-state coordination summary and readback pointer metadata."""
    result = _invoke_policy(
        "build_reward_coordination",
        {
            "goal_id": goal_id,
            "selected_run": _wire_json(selected_run),
            "reward": _wire_json(reward),
            "dry_run": bool(dry_run),
        },
    ).get("coordination")
    if not isinstance(result, dict):
        raise RuntimeError("Invalid TypeScript build_reward_coordination response")
    return result


def build_active_state_entry(
    *,
    reward: Mapping[str, object],
    active_state_summary: str,
    project_agent_visibility: Mapping[str, object],
) -> str:
    """Format one Progress Ledger entry summarizing a human reward decision."""
    entry = _invoke_policy(
        "build_active_state_entry",
        {
            "reward": _wire_json(reward),
            "fallback_recorded_at": now_local(),
            "active_state_summary": active_state_summary,
            "project_agent_visibility": _wire_json(project_agent_visibility),
        },
    ).get("entry")
    if not isinstance(entry, str):
        raise RuntimeError("Invalid TypeScript build_active_state_entry response")
    return entry


def update_frontmatter_timestamp(text: str, updated_at: str) -> str:
    """Update or append ``updated_at`` inside YAML frontmatter when present."""
    updated = _invoke_policy(
        "update_frontmatter_timestamp", {"text": text, "updated_at": updated_at}
    ).get("text")
    if not isinstance(updated, str):
        raise RuntimeError("Invalid TypeScript update_frontmatter_timestamp response")
    return updated


def insert_progress_ledger_entry(
    text: str, entry: str, updated_at: str
) -> tuple[str, bool]:
    """Insert ``entry`` under ``## Progress Ledger`` unless already present."""
    response = _invoke_policy(
        "insert_progress_ledger_entry",
        {"text": text, "entry": entry, "updated_at": updated_at},
    )
    updated_text, inserted = response.get("text"), response.get("inserted")
    if not isinstance(updated_text, str) or not isinstance(inserted, bool):
        raise RuntimeError("Invalid TypeScript insert_progress_ledger_entry response")
    return updated_text, inserted


def describe_active_state_effect(
    state_update: Mapping[str, object], *, dry_run: bool
) -> str:
    """Describe the active-state writeback outcome in user-facing Markdown."""
    description = _invoke_policy(
        "describe_active_state_effect",
        {"state_update": _wire_json(state_update), "dry_run": bool(dry_run)},
    ).get("description")
    if not isinstance(description, str):
        raise RuntimeError("Invalid TypeScript describe_active_state_effect response")
    return description


def describe_run_overlay_effect(
    *, appended: bool, dry_run: bool, index_path: str | None
) -> str:
    """Describe the run-index overlay write effect."""
    description = _invoke_policy(
        "describe_run_overlay_effect",
        {"appended": bool(appended), "dry_run": bool(dry_run), "index_path": index_path},
    ).get("description")
    if not isinstance(description, str):
        raise RuntimeError("Invalid TypeScript describe_run_overlay_effect response")
    return description


def render_reward_markdown(payload: Mapping[str, object]) -> str:
    """Render a compact Markdown report for ``loopx reward``."""
    markdown = _invoke_policy(
        "render_reward_markdown", {"payload": _wire_json(payload)}
    ).get("markdown")
    if not isinstance(markdown, str):
        raise RuntimeError("Invalid TypeScript render_reward_markdown response")
    return markdown
