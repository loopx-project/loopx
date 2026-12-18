"""Zero-LLM deterministic blocker digest collector and renderer.

Reads canonical Goal Todo authority without invoking a model turn, partitions
agent blockers and active owner gates from passive report-review items, scrubs
rendered text through the public-safety boundary, and computes a deterministic
digest for empty-state suppression and change tracking.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any

from ...control_plane.digest_envelope import sha256_envelope
from ...control_plane.scheduler.monitor_todo import (
    monitor_todo_is_due,
    monitor_todo_task_class,
)
from ...control_plane.todos.user_gate import is_user_gate_todo_item
from ...presentation.public_safety import redact_public_text
from .todo_source import read_report_todo_source


BLOCKER_DIGEST_SCHEMA = "periodic_report_blocker_digest_v0"
BLOCKER_DIGEST_SOURCE_ID = "goal_blockers"
BLOCKER_DIGEST_SOURCE_KIND = "canonical_goal_blockers"
BLOCKER_DIGEST_ADAPTER_ID = "goal_blockers_v0"

_PASSIVE_USER_ACTION_KINDS = frozenset({"review_periodic_report"})
_CLOSED_STATUSES = frozenset({"done", "completed", "cancelled", "archived"})
_BLOCKED_AGENT_STATUSES = frozenset({"blocked", "deferred"})
_MONITOR_TASK_CLASS = "continuous_monitor"
_PRIORITY_ORDER = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
_SUPPORTED_LOCALES = ("en", "zh")
_DEFAULT_MAX_ITEMS = 10
_MAX_ALLOWED_ITEMS = 50
_MAX_TITLE_CHARS = 180
_MAX_REASON_CHARS = 240
_PRIVATE_IPV4_RE = re.compile(
    r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}"
    r"|192\.168\.\d{1,3}\.\d{1,3}"
    r"|172\.(?:1[6-9]|2\d|3[0-1])\.\d{1,3}\.\d{1,3})"
    r"(?::\d{1,5})?\b"
)
_SECRET_ASSIGNMENT_RE = re.compile(
    r"(?i)\b(bearer\s+[A-Za-z0-9._~+/=-]{8,}|(?:api[_-]?key|token|secret|password)\s*[:=]\s*[^\s,;]+)"
)


def _parse_iso_utc(raw: object) -> datetime | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _coerce_now(raw: datetime | str | None) -> datetime:
    if raw is None:
        return datetime.now(timezone.utc)
    if isinstance(raw, datetime):
        if raw.tzinfo is None or raw.utcoffset() is None:
            raise ValueError("blocker digest evaluation time must include a UTC offset")
        return raw.astimezone(timezone.utc)
    parsed = _parse_iso_utc(raw)
    if parsed is None:
        raise ValueError("blocker digest --now must be an ISO-8601 timestamp with UTC offset")
    return parsed


def _normalize_locale(raw: object) -> str:
    locale = str(raw or "en").strip().lower()
    if locale not in _SUPPORTED_LOCALES:
        supported = ", ".join(_SUPPORTED_LOCALES)
        raise ValueError(f"unsupported blocker digest locale {raw!r}; supported: {supported}")
    return locale


def _normalize_max_items(raw: object) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ValueError("max_items_per_section must be an integer")
    if raw < 1 or raw > _MAX_ALLOWED_ITEMS:
        raise ValueError(
            f"max_items_per_section must be between 1 and {_MAX_ALLOWED_ITEMS}"
        )
    return raw


def _scrub_text(raw: object, *, limit: int) -> str:
    text = " ".join(str(raw or "").split())
    if not text:
        return ""
    text = _PRIVATE_IPV4_RE.sub("<private-host-redacted>", text)
    text = _SECRET_ASSIGNMENT_RE.sub("<secret-redacted>", text)
    return redact_public_text(text, limit=limit)


def _elapsed_days(timestamp: datetime | None, *, now: datetime) -> float | None:
    if timestamp is None:
        return None
    seconds = max(0.0, (now - timestamp).total_seconds())
    return round(seconds / 86400.0, 1)


def _priority_rank(priority: object) -> int:
    return _PRIORITY_ORDER.get(str(priority or "").strip().upper(), 9)


def _extract_reason(item: Mapping[str, Any]) -> str:
    for key in ("blocked_reason", "reason", "note"):
        candidate = _scrub_text(item.get(key), limit=_MAX_REASON_CHARS)
        if candidate:
            return candidate
    return ""


def _normalize_agent_blocker(
    item: Mapping[str, Any], *, now: datetime
) -> tuple[datetime | None, dict[str, Any]]:
    created_at = _parse_iso_utc(item.get("created_at"))
    updated_at = _parse_iso_utc(item.get("updated_at"))
    age_anchor = created_at or updated_at
    status = str(item.get("status") or "blocked").strip().lower()
    if status not in _BLOCKED_AGENT_STATUSES:
        status = "blocked"
    priority = str(item.get("priority") or "P2").strip().upper() or "P2"
    resume_when = _scrub_text(item.get("resume_when"), limit=120) or None
    claimed_by = _scrub_text(item.get("claimed_by"), limit=80) or None
    unblocks_todo_id = _scrub_text(item.get("unblocks_todo_id"), limit=80) or None
    return age_anchor, {
        "todo_id": str(item.get("todo_id") or "").strip(),
        "priority": priority,
        "status": status,
        "title": _scrub_text(item.get("title") or item.get("text"), limit=_MAX_TITLE_CHARS),
        "reason": _extract_reason(item),
        "resume_when": resume_when,
        "claimed_by": claimed_by,
        "unblocks_todo_id": unblocks_todo_id,
        "age_days": _elapsed_days(age_anchor, now=now),
        "stale_days": _elapsed_days(updated_at or created_at, now=now),
    }


def _normalize_user_gate(
    item: Mapping[str, Any], *, now: datetime
) -> tuple[datetime | None, dict[str, Any]]:
    created_at = _parse_iso_utc(item.get("created_at"))
    updated_at = _parse_iso_utc(item.get("updated_at"))
    age_anchor = created_at or updated_at
    priority = str(item.get("priority") or "P1").strip().upper() or "P1"
    action_kind = _scrub_text(item.get("action_kind"), limit=80) or None
    return age_anchor, {
        "todo_id": str(item.get("todo_id") or "").strip(),
        "priority": priority,
        "status": str(item.get("status") or "open").strip().lower(),
        "action_kind": action_kind,
        "title": _scrub_text(item.get("title") or item.get("text"), limit=_MAX_TITLE_CHARS),
        "reason": _extract_reason(item),
        "age_days": _elapsed_days(age_anchor, now=now),
        "stale_days": _elapsed_days(updated_at or created_at, now=now),
    }


def _blocker_sort_key(
    pair: tuple[datetime | None, Mapping[str, Any]],
) -> tuple[int, int, float, str]:
    anchor_timestamp, entry = pair
    return (
        _priority_rank(entry.get("priority")),
        0 if anchor_timestamp is not None else 1,
        anchor_timestamp.timestamp() if anchor_timestamp is not None else 0.0,
        str(entry.get("todo_id") or ""),
    )


def _is_agent_todo_executable_at(
    item: Mapping[str, Any], *, evaluated_at: datetime
) -> bool:
    """Match canonical open advancement + active due-monitor eligibility at evaluated_at."""

    if str(item.get("status") or "").strip().lower() != "open" or item.get("done") is True:
        return False
    if item.get("acceptance_blocked") is True:
        return False
    guard = item.get("goal_acceptance_guard")
    if isinstance(guard, Mapping) and guard.get("allowed") is False:
        return False

    resume_when = str(item.get("resume_when") or "").strip()
    if resume_when:
        if resume_when.startswith("resume_at:"):
            resume_at = _parse_iso_utc(resume_when.removeprefix("resume_at:"))
            if resume_at is None or resume_at > evaluated_at:
                return False
        elif item.get("resume_ready") is False:
            return False

    task_class = str(item.get("task_class") or "").strip().lower()
    if task_class == _MONITOR_TASK_CLASS or monitor_todo_task_class(dict(item)) == _MONITOR_TASK_CLASS:
        return monitor_todo_is_due(dict(item), now=evaluated_at)

    return task_class != "blocker"


def _compute_items_digest(
    *,
    goal_id: str,
    agent_blockers: list[dict[str, Any]],
    user_gates: list[dict[str, Any]],
) -> str:
    ordered_agent_blockers = sorted(
        agent_blockers,
        key=lambda entry: (_priority_rank(entry.get("priority")), str(entry.get("todo_id") or "")),
    )
    ordered_user_gates = sorted(
        user_gates,
        key=lambda entry: (_priority_rank(entry.get("priority")), str(entry.get("todo_id") or "")),
    )
    canonical = {
        "goal_id": goal_id,
        "blocked_agent_todos": [
            {
                "todo_id": entry["todo_id"],
                "priority": entry["priority"],
                "status": entry["status"],
                "resume_when": entry["resume_when"],
                "title": entry["title"],
                "reason": entry["reason"],
            }
            for entry in ordered_agent_blockers
        ],
        "open_user_gates": [
            {
                "todo_id": entry["todo_id"],
                "priority": entry["priority"],
                "action_kind": entry["action_kind"],
                "title": entry["title"],
                "reason": entry["reason"],
            }
            for entry in ordered_user_gates
        ],
    }
    encoded = json.dumps(
        canonical,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return sha256_envelope(encoded)


def build_goal_blocker_digest(
    *,
    registry_path: Path,
    goal_id: str,
    runtime_root: Path | None = None,
    state_path: Path | None = None,
    now: datetime | str | None = None,
    max_items_per_section: int = _DEFAULT_MAX_ITEMS,
    suppress_empty: bool = True,
    locale: str = "en",
) -> dict[str, Any]:
    """Build a read-only, deterministic, public-safe blocker digest for one Goal."""

    evaluated_at = _coerce_now(now)
    resolved_locale = _normalize_locale(locale)
    section_limit = _normalize_max_items(max_items_per_section)

    fields, user_todos = read_report_todo_source(
        registry_path=registry_path,
        goal_id=goal_id,
        runtime_root=runtime_root,
        state_path=state_path,
    )
    agent_section = fields.get("agent_todos")
    agent_items = (
        list(agent_section.get("items") or [])
        if isinstance(agent_section, Mapping)
        else []
    )

    all_agent_blocker_pairs: list[tuple[datetime | None, dict[str, Any]]] = []
    executable_agent_count = 0
    for raw_item in agent_items:
        if not isinstance(raw_item, Mapping):
            continue
        status = str(raw_item.get("status") or "").strip().lower()
        if status in _CLOSED_STATUSES:
            continue
        has_blocked_reason = bool(str(raw_item.get("blocked_reason") or "").strip())
        if status in _BLOCKED_AGENT_STATUSES or has_blocked_reason:
            all_agent_blocker_pairs.append(_normalize_agent_blocker(raw_item, now=evaluated_at))
        elif _is_agent_todo_executable_at(raw_item, evaluated_at=evaluated_at):
            executable_agent_count += 1

    all_user_gate_pairs: list[tuple[datetime | None, dict[str, Any]]] = []
    passive_review_count = 0
    for raw_user in user_todos:
        if not isinstance(raw_user, Mapping):
            continue
        status = str(raw_user.get("status") or "").strip().lower()
        if status in _CLOSED_STATUSES or raw_user.get("done") is True:
            continue
        if is_user_gate_todo_item(dict(raw_user)):
            all_user_gate_pairs.append(_normalize_user_gate(raw_user, now=evaluated_at))
            continue
        action_kind = str(raw_user.get("action_kind") or "").strip().lower()
        if action_kind in _PASSIVE_USER_ACTION_KINDS:
            passive_review_count += 1

    all_agent_blocker_pairs.sort(key=_blocker_sort_key)
    all_user_gate_pairs.sort(key=_blocker_sort_key)
    all_agent_blockers = [entry for _, entry in all_agent_blocker_pairs]
    all_user_gates = [entry for _, entry in all_user_gate_pairs]

    visible_agent_blockers = all_agent_blockers[:section_limit]
    visible_user_gates = all_user_gates[:section_limit]
    total_blockers = len(all_agent_blockers) + len(all_user_gates)
    should_deliver = total_blockers > 0 or not suppress_empty
    suppression_reason = None if should_deliver else "empty_blockers"
    digest_sha256 = _compute_items_digest(
        goal_id=goal_id,
        agent_blockers=all_agent_blockers,
        user_gates=all_user_gates,
    )

    payload: dict[str, Any] = {
        "ok": True,
        "schema_version": BLOCKER_DIGEST_SCHEMA,
        "goal_id": goal_id,
        "generated_at": evaluated_at.isoformat().replace("+00:00", "Z"),
        "execution_mode": "deterministic",
        "locale": resolved_locale,
        "suppress_empty": bool(suppress_empty),
        "should_deliver": should_deliver,
        "suppression_reason": suppression_reason,
        "external_write_allowed": False,
        "mentions": [],
        "digest_sha256": digest_sha256,
        "max_items_per_section": section_limit,
        "counts": {
            "total_blockers": total_blockers,
            "blocked_agent_todos": len(all_agent_blockers),
            "open_user_gates": len(all_user_gates),
            "passive_review_todos": passive_review_count,
            "executable_agent_todos": executable_agent_count,
        },
        "blocked_agent_todos": visible_agent_blockers,
        "blocked_agent_truncated_count": max(
            0, len(all_agent_blockers) - len(visible_agent_blockers)
        ),
        "open_user_gates": visible_user_gates,
        "open_user_gates_truncated_count": max(
            0, len(all_user_gates) - len(visible_user_gates)
        ),
    }
    payload["markdown"] = render_blocker_digest_markdown(payload, locale=resolved_locale)
    return payload


def render_blocker_digest_markdown(
    payload: Mapping[str, Any], *, locale: str | None = None
) -> str:
    """Render a deterministic, public-safe Markdown blocker digest without mentions."""

    resolved_locale = _normalize_locale(locale or payload.get("locale") or "en")
    goal_id = str(payload.get("goal_id") or "")
    generated_at = str(payload.get("generated_at") or "")
    counts = payload.get("counts") if isinstance(payload.get("counts"), Mapping) else {}
    agent_items = (
        payload.get("blocked_agent_todos")
        if isinstance(payload.get("blocked_agent_todos"), list)
        else []
    )
    user_items = (
        payload.get("open_user_gates")
        if isinstance(payload.get("open_user_gates"), list)
        else []
    )
    agent_truncated = int(payload.get("blocked_agent_truncated_count") or 0)
    user_truncated = int(payload.get("open_user_gates_truncated_count") or 0)

    if resolved_locale == "zh":
        lines = [
            f"### 周期卡点汇总 · `{goal_id}`（{generated_at[:10]}）",
            "",
            (
                f"> 外部阻塞/延期 Agent Todo：**{counts.get('blocked_agent_todos', 0)}** 条"
                f" ｜ 待 Owner 门禁：**{counts.get('open_user_gates', 0)}** 条"
                f" ｜ 可执行 Agent 队列：**{counts.get('executable_agent_todos', 0)}** 条"
                f" ｜ 被动汇报待阅（不计入卡点）：**{counts.get('passive_review_todos', 0)}** 条"
            ),
            "",
        ]
        if not payload.get("should_deliver"):
            lines.append("- 当前无活跃卡点，已按 `suppress_empty=true` 自动静默。")
            lines.append("")
            return "\n".join(lines)
        if agent_items:
            lines.append("#### 1. 阻塞 / 延期 Agent Todo")
            for entry in agent_items:
                if not isinstance(entry, Mapping):
                    continue
                meta = [f"`{entry.get('status')}`"]
                if entry.get("age_days") is not None:
                    meta.append(f"已等待 `{entry['age_days']}d`")
                if entry.get("resume_when"):
                    meta.append(f"恢复条件 `{entry['resume_when']}`")
                lines.append(
                    f"- **[{entry.get('priority')}] `{entry.get('todo_id')}`**"
                    f"（{' · '.join(meta)}）：{entry.get('title')}"
                )
                if entry.get("reason"):
                    lines.append(f"  - 卡点说明：{entry['reason']}")
            if agent_truncated > 0:
                lines.append(f"- … 另有 {agent_truncated} 条阻塞/延期 Todo 未展开。")
            lines.append("")
        if user_items:
            lines.append("#### 2. 待 Owner 审批 / 门禁 Todo")
            for entry in user_items:
                if not isinstance(entry, Mapping):
                    continue
                age_part = (
                    f"（已等待 `{entry['age_days']}d`）"
                    if entry.get("age_days") is not None
                    else ""
                )
                lines.append(
                    f"- **[{entry.get('priority')}] `{entry.get('todo_id')}`**"
                    f"{age_part}：{entry.get('title')}"
                )
                if entry.get("reason"):
                    lines.append(f"  - 说明：{entry['reason']}")
            if user_truncated > 0:
                lines.append(f"- … 另有 {user_truncated} 条 Owner 门禁未展开。")
            lines.append("")
        if not agent_items and not user_items:
            lines.append("- 当前无活跃卡点。")
            lines.append("")
        return "\n".join(lines)

    lines = [
        f"### Scheduled Blocker Digest · `{goal_id}` ({generated_at[:10]})",
        "",
        (
            f"> Blocked/Deferred Agent Todos: **{counts.get('blocked_agent_todos', 0)}**"
            f" | Open Owner Gates: **{counts.get('open_user_gates', 0)}**"
            f" | Runnable Agent Queue: **{counts.get('executable_agent_todos', 0)}**"
            f" | Passive Report Reviews (excluded): **{counts.get('passive_review_todos', 0)}**"
        ),
        "",
    ]
    if not payload.get("should_deliver"):
        lines.append("- No active blockers; suppressed under `suppress_empty=true`.")
        lines.append("")
        return "\n".join(lines)
    if agent_items:
        lines.append("#### 1. Blocked / Deferred Agent Todos")
        for entry in agent_items:
            if not isinstance(entry, Mapping):
                continue
            meta = [f"`{entry.get('status')}`"]
            if entry.get("age_days") is not None:
                meta.append(f"age `{entry['age_days']}d`")
            if entry.get("resume_when"):
                meta.append(f"resume `{entry['resume_when']}`")
            lines.append(
                f"- **[{entry.get('priority')}] `{entry.get('todo_id')}`**"
                f" ({' · '.join(meta)}): {entry.get('title')}"
            )
            if entry.get("reason"):
                lines.append(f"  - Blocker detail: {entry['reason']}")
        if agent_truncated > 0:
            lines.append(f"- ... {agent_truncated} additional blocked/deferred Todo(s) omitted.")
        lines.append("")
    if user_items:
        lines.append("#### 2. Open Owner Gates")
        for entry in user_items:
            if not isinstance(entry, Mapping):
                continue
            age_part = (
                f" (age `{entry['age_days']}d`)"
                if entry.get("age_days") is not None
                else ""
            )
            lines.append(
                f"- **[{entry.get('priority')}] `{entry.get('todo_id')}`**"
                f"{age_part}: {entry.get('title')}"
            )
            if entry.get("reason"):
                lines.append(f"  - Detail: {entry['reason']}")
        if user_truncated > 0:
            lines.append(f"- ... {user_truncated} additional open owner gate(s) omitted.")
        lines.append("")
    if not agent_items and not user_items:
        lines.append("- No active blockers.")
        lines.append("")
    return "\n".join(lines)
