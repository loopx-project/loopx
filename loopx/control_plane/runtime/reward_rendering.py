"""Python adapter delegating human reward shaping and Markdown rendering to TS."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timezone

from ...public_safe_text import TEXT_OWNER_CATEGORIES, classify_private_text
from ..effect_runtime import (
    EffectRuntimeIOError,
    EffectRuntimeLockTimeout,
    EffectRuntimeStartupError,
    effect_runtime_result,
)
from .run_compaction import HUMAN_REWARD_LESSON_STRUCTURED_SCOPE_FIELDS

REWARD_VALUES = {"positive", "negative", "mixed", "neutral"}
LESSON_KINDS = {
    "route",
    "priority",
    "benchmark_protocol",
    "safety_boundary",
    "operating_rule",
}


def now_utc() -> str:
    """Return UTC ISO-8601 timestamp truncated to whole seconds."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def now_local() -> str:
    """Return local ISO-8601 timestamp truncated to whole seconds."""
    return datetime.now(timezone.utc).astimezone().replace(microsecond=0).isoformat()


def _plain_json(value: object) -> object:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Mapping):
        return {
            key: _plain_json(entry)
            for key, entry in value.items()
            if isinstance(key, str)
        }
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        return [_plain_json(entry) for entry in value]
    if isinstance(value, (bytes, bytearray)):
        return None
    return str(value)


def _plain_scope_value(value: object) -> object:
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, list):
        return [str(entry or "") for entry in value]
    if isinstance(value, Mapping):
        return {
            key: _plain_scope_value(entry)
            for key, entry in value.items()
            if isinstance(key, str)
        }
    return None


def _normalize_lesson_input(lesson: Mapping[str, object]) -> dict[str, object]:
    normalized: dict[str, object] = {
        "kind": str(lesson.get("kind") or ""),
        "summary": str(lesson.get("summary") or ""),
    }
    for field in ("avoid", "prefer"):
        raw_value = lesson.get(field) or []
        if isinstance(raw_value, str):
            normalized[field] = raw_value
        elif isinstance(raw_value, Iterable) and not isinstance(raw_value, (bytes, bytearray)):
            normalized[field] = [str(item or "") for item in raw_value]
        else:
            normalized[field] = {"__invalid_iterable__": True}
    for field in HUMAN_REWARD_LESSON_STRUCTURED_SCOPE_FIELDS:
        if field in lesson:
            normalized[field] = _plain_scope_value(lesson[field])
    return normalized


def public_safe_text_guidance(label: str) -> str:
    """Return operator guidance tailored to the rejected control-plane field."""
    result = effect_runtime_result(
        "runtime.reward_rendering.public_safe_text_guidance",
        {"label": label},
    )
    return str(result)


def validate_public_safe_text(label: str, value: str | None) -> None:
    """Reject text that carries private paths, URLs, or credential-shaped values."""
    # The named policy, not a bare pattern sweep: this is LoopX's own state, so a
    # mention of "Bearer"/"password"/"secret" is a fact about a credential, not
    # one. Value and assignment shapes stay rejected (Refs #5136, direction 2).
    if classify_private_text(value, categories=TEXT_OWNER_CATEGORIES) is not None:
        raise ValueError(
            f"{label} contains a private-looking value; "
            + public_safe_text_guidance(label)
        )


def _replay_lesson_steps(steps: object) -> None:
    if not isinstance(steps, list):
        return
    for step in steps:
        if not isinstance(step, Mapping):
            continue
        if step.get("kind") == "error":
            raise ValueError(str(step.get("message") or "invalid lesson"))
        validate_public_safe_text(str(step.get("label") or ""), str(step.get("value") or ""))


def _compact_reward_lesson_scope_value(
    field: str,
    value: object,
) -> str | list[str] | dict[str, object] | None:
    result = effect_runtime_result(
        "runtime.reward_rendering.compact_reward_lesson_scope_value",
        {"field": field, "value": _plain_scope_value(value)},
    )
    if not isinstance(result, Mapping):
        return None
    _replay_lesson_steps(result.get("steps"))
    compacted = result.get("value")
    if isinstance(compacted, str):
        return compacted
    if isinstance(compacted, list):
        return [str(entry) for entry in compacted]
    if isinstance(compacted, dict):
        return dict(compacted)
    return None


def compact_reward_lesson(lesson: Mapping[str, object]) -> dict[str, object]:
    """Validate and compact structured lesson guidance attached to a reward."""
    result = effect_runtime_result(
        "runtime.reward_rendering.compact_reward_lesson",
        {
            "lesson": _normalize_lesson_input(lesson),
            "lesson_kinds": sorted(LESSON_KINDS),
            "structured_scope_fields": list(HUMAN_REWARD_LESSON_STRUCTURED_SCOPE_FIELDS),
        },
    )
    if not isinstance(result, Mapping):
        raise ValueError("compact_reward_lesson returned unexpected result")
    _replay_lesson_steps(result.get("steps"))
    payload = result.get("payload")
    if not isinstance(payload, dict):
        raise ValueError("compact_reward_lesson did not produce a payload")
    return dict(payload)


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
    if reward not in REWARD_VALUES:
        raise ValueError(f"reward must be one of: {', '.join(sorted(REWARD_VALUES))}")
    validate_public_safe_text("decision", decision)
    validate_public_safe_text("reason_summary", reason_summary)
    validate_public_safe_text("follow_up", follow_up)
    payload: dict[str, object] = {
        "recorded_at": recorded_at or now_utc(),
        "decision": decision,
        "reward": reward,
        "reason_summary": reason_summary,
    }
    if follow_up:
        payload["follow_up"] = follow_up
    if lesson:
        payload["lesson"] = compact_reward_lesson(lesson)
    return payload


def build_reward_coordination(
    *,
    goal_id: str,
    selected_run: Mapping[str, object],
    reward: Mapping[str, object],
    dry_run: bool,
) -> dict[str, object]:
    """Build active-state coordination summary and readback pointer metadata."""
    result = effect_runtime_result(
        "runtime.reward_rendering.build_reward_coordination",
        {
            "goal_id": goal_id,
            "selected_run": _plain_json(selected_run),
            "reward": _plain_json(reward),
            "dry_run": dry_run,
        },
    )
    return dict(result) if isinstance(result, Mapping) else {}


def build_active_state_entry(
    *,
    reward: Mapping[str, object],
    active_state_summary: str,
    project_agent_visibility: Mapping[str, object],
) -> str:
    """Format one Progress Ledger entry summarizing a human reward decision."""
    fallback_recorded_at = "" if reward.get("recorded_at") else now_local()
    result = effect_runtime_result(
        "runtime.reward_rendering.build_active_state_entry",
        {
            "reward": _plain_json(reward),
            "active_state_summary": active_state_summary,
            "project_agent_visibility": _plain_json(project_agent_visibility),
            "fallback_recorded_at": fallback_recorded_at,
        },
    )
    return str(result)


def update_frontmatter_timestamp(text: str, updated_at: str) -> str:
    """Update or append ``updated_at`` inside YAML frontmatter when present."""
    result = effect_runtime_result(
        "runtime.reward_rendering.update_frontmatter_timestamp",
        {"text": text, "updated_at": updated_at},
        large_local_snapshot=True,
    )
    return str(result)


def insert_progress_ledger_entry(
    text: str,
    entry: str,
    updated_at: str,
) -> tuple[str, bool]:
    """Insert ``entry`` under ``## Progress Ledger`` unless already present."""
    result = effect_runtime_result(
        "runtime.reward_rendering.insert_progress_ledger_entry",
        {"text": text, "entry": entry, "updated_at": updated_at},
        large_local_snapshot=True,
    )
    if not isinstance(result, Mapping):
        return text, False
    return str(result.get("text") or ""), bool(result.get("inserted"))


def describe_active_state_effect(
    state_update: Mapping[str, object],
    *,
    dry_run: bool,
) -> str:
    """Describe the active-state writeback outcome in user-facing Markdown."""
    result = effect_runtime_result(
        "runtime.reward_rendering.describe_active_state_effect",
        {"state_update": _plain_json(state_update), "dry_run": dry_run},
    )
    return str(result)


def describe_run_overlay_effect(
    *,
    appended: bool,
    dry_run: bool,
    index_path: str | None,
) -> str:
    """Describe the run-index overlay write effect."""
    result = effect_runtime_result(
        "runtime.reward_rendering.describe_run_overlay_effect",
        {"appended": appended, "dry_run": dry_run, "index_path": index_path},
    )
    return str(result)


def _render_host_fallback_markdown(payload: Mapping[str, object], exc: Exception) -> str:
    lines = [
        "# LoopX Human Reward",
        "",
        f"- ok: `{payload.get('ok')}`",
        f"- goal: `{payload.get('goal_id')}`",
        f"- index: `{payload.get('index_path')}`",
        f"- appended: `{payload.get('appended')}`",
        f"- dry_run: `{payload.get('dry_run')}`",
    ]
    if payload.get("error"):
        lines.append(f"- error: {payload['error']}")
    lines.extend(["", "## Host Render Diagnostic", f"- runtime_fallback_error: {type(exc).__name__}: {exc}"])
    return "\n".join(lines)


def render_reward_markdown(payload: Mapping[str, object]) -> str:
    """Render a compact Markdown report for ``loopx reward``."""
    try:
        result = effect_runtime_result(
            "runtime.reward_rendering.render_reward_markdown",
            {"payload": _plain_json(payload)},
            large_local_snapshot=True,
        )
    except (EffectRuntimeStartupError, EffectRuntimeIOError, EffectRuntimeLockTimeout) as exc:
        return _render_host_fallback_markdown(payload, exc)
    return str(result)
