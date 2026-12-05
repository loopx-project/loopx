"""Shared-chat fast-burst cross-bot hop and cooldown state owner for Lark Topics.

Eligibility and transition rules live in TypeScript
(`loopx/control_plane/collaboration/conversation_trigger.ts`). This module owns
private state persistence, locking, thread-scope resolution, and public-safe
decision projection under ``<runtime_root>/.loopx/state/lark-goal-topic-bot-loops/``
beside ``lark-goal-topic-sources/``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

from ...control_plane.collaboration import (
    conversation_bot_loop_guard,
    conversation_trigger,
)
from ...file_lock import exclusive_file_lock
from .goal_channel_contracts import LarkTopicEventDecisionReason
from .identity_shapes import (
    LARK_CHAT_ID_PATTERN as CHAT_ID_PATTERN,
)
from .identity_shapes import (
    LARK_MESSAGE_ID_PATTERN as MESSAGE_ID_PATTERN,
)
from .private_json import write_private_json_atomic

BOT_LOOP_STATE_DIR = ".loopx/state/lark-goal-topic-bot-loops"
_THREAD_ID_PATTERN = re.compile(r"omt_[A-Za-z0-9_-]{1,120}")


def resolve_bot_loop_thread_scope(event: Mapping[str, object]) -> str:
    """Resolve a deterministic provider thread scope from verified event fields."""

    root_id = str(event.get("root_id") or "").strip()
    if MESSAGE_ID_PATTERN.fullmatch(root_id):
        return f"root:{root_id}"
    thread_id = str(event.get("thread_id") or "").strip()
    if _THREAD_ID_PATTERN.fullmatch(thread_id):
        return f"thread:{thread_id}"
    parent_id = str(event.get("parent_id") or "").strip()
    if MESSAGE_ID_PATTERN.fullmatch(parent_id):
        return f"parent:{parent_id}"
    return "chat_root"


def bot_loop_state_path(
    runtime_root: Path, *, chat_id: str, thread_scope: str = ""
) -> Path | None:
    """Resolve the owner-only state file for one chat or topic thread."""

    if not CHAT_ID_PATTERN.fullmatch(chat_id):
        return None
    raw_scope = thread_scope.strip()
    if raw_scope.startswith(("root:", "thread:", "parent:")) or raw_scope == "chat_root":
        normalized_scope = raw_scope
    elif MESSAGE_ID_PATTERN.fullmatch(raw_scope):
        normalized_scope = f"root:{raw_scope}"
    elif _THREAD_ID_PATTERN.fullmatch(raw_scope):
        normalized_scope = f"thread:{raw_scope}"
    else:
        normalized_scope = "chat_root"
    digest = hashlib.sha256(
        f"{chat_id}\0{normalized_scope}".encode()
    ).hexdigest()[:32]
    return runtime_root / BOT_LOOP_STATE_DIR / f"{digest}.json"


def bot_loop_recipient_key(route: Mapping[str, object] | None) -> str | None:
    """Derive a compact opaque key identifying one receiving route binding."""

    if not isinstance(route, Mapping):
        return None
    parts = [
        str(route.get("conversation_kind") or "worker").strip(),
        str(route.get("connection_id") or "").strip(),
        str(route.get("goal_id") or "").strip(),
        str(route.get("agent_id") or "").strip(),
    ]
    if not any(parts[1:]):
        return None
    return "r_" + hashlib.sha256("\0".join(parts).encode()).hexdigest()[:16]


def _event_sender_kind(event: Mapping[str, object]) -> str:
    raw_sender = event.get("sender")
    sender = raw_sender if isinstance(raw_sender, Mapping) else {}
    sender_type = str(
        event.get("sender_type") or sender.get("sender_type") or ""
    ).strip().lower()
    sender_id = str(event.get("sender_id") or sender.get("id") or "").strip()
    if sender_type in {"app", "bot"}:
        return "bot"
    if sender_type == "user" and bool(sender_id):
        return "human"
    return "other"


def _utc_iso(now: datetime | None) -> str:
    current = datetime.now(UTC) if now is None else now
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    return current.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _normalize_event_at(event: Mapping[str, object]) -> str | None:
    raw = event.get("create_time")
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        seconds = float(raw) / 1000.0 if float(raw) > 1e11 else float(raw)
        try:
            return datetime.fromtimestamp(seconds, tz=UTC).isoformat().replace("+00:00", "Z")
        except (OverflowError, OSError, ValueError):
            return None
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    if text.isdigit():
        num = int(text)
        seconds = num / 1000.0 if num > 10**11 else float(num)
        try:
            return datetime.fromtimestamp(seconds, tz=UTC).isoformat().replace("+00:00", "Z")
        except (OverflowError, OSError, ValueError):
            return None
    candidate = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _load_raw_state(path: Path) -> tuple[dict[str, object] | None, str]:
    """Return ``(payload, status)`` where status is ok, missing, corrupted, or io_error."""

    if not path.exists():
        return None, "missing"
    try:
        raw_text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return None, "corrupted"
    except OSError:
        return None, "io_error"
    try:
        loaded = json.loads(raw_text)
    except json.JSONDecodeError:
        return None, "corrupted"
    if not isinstance(loaded, dict):
        return None, "corrupted"
    return loaded, "ok"


def _blocked_cooldown_result() -> dict[str, object]:
    return {
        "allowed": False,
        "reason": LarkTopicEventDecisionReason.BOT_LOOP_COOLDOWN.value,
        "bot_loop_hop_limit_reached": False,
        "bot_loop_cooldown_active": True,
        "consecutive_bot_hops": 0,
    }


def evaluate_lark_bot_loop_guard(
    runtime_root: Path,
    *,
    event: Mapping[str, object],
    message_id: str,
    turn_authorized: bool,
    turn_trigger: str = "addressed",
    recipient_key: str | None = None,
    now: datetime | None = None,
    max_bot_hops: int | None = None,
    hop_window_seconds: int | None = None,
    cooldown_seconds: int | None = None,
) -> dict[str, object]:
    """Evaluate and persist per-chat/thread fast-burst cross-bot hop/cooldown state.

    Single-hop ``worker -> steward`` bot mentions remain admitted within
    ``max_bot_hops``. Rapid consecutive bot hops trip ``bot_loop_hop_limit`` and
    activate ``bot_loop_cooldown`` until either cooldown expires or a new live
    verified human message resets the conversation streak. Decisions are stored
    per receiving binding so retries and redeliveries remain stable.
    """

    if event.get("historical_context_only") is True:
        return {
            "allowed": True,
            "reason": LarkTopicEventDecisionReason.HISTORICAL_CONTEXT_ONLY.value,
            "bot_loop_hop_limit_reached": False,
            "bot_loop_cooldown_active": False,
            "consecutive_bot_hops": 0,
        }
    sender_kind = _event_sender_kind(event)
    if sender_kind == "other":
        return {
            "allowed": True,
            "reason": "non_bot_passthrough",
            "bot_loop_hop_limit_reached": False,
            "bot_loop_cooldown_active": False,
            "consecutive_bot_hops": 0,
        }
    if sender_kind == "bot" and not turn_authorized:
        return {
            "allowed": True,
            "reason": "not_turn_authorized",
            "bot_loop_hop_limit_reached": False,
            "bot_loop_cooldown_active": False,
            "consecutive_bot_hops": 0,
        }
    chat_id = str(event.get("chat_id") or "")
    thread_scope = resolve_bot_loop_thread_scope(event)
    path = bot_loop_state_path(
        runtime_root, chat_id=chat_id, thread_scope=thread_scope
    )
    if path is None or not MESSAGE_ID_PATTERN.fullmatch(message_id):
        return {
            "allowed": True,
            "reason": "scope_unbounded",
            "bot_loop_hop_limit_reached": False,
            "bot_loop_cooldown_active": False,
            "consecutive_bot_hops": 0,
        }
    event_at = _normalize_event_at(event)
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(path.parent, 0o700)
    except OSError:
        return _blocked_cooldown_result() if sender_kind == "bot" else {
            "allowed": True,
            "reason": "guard_state_unavailable",
            "bot_loop_hop_limit_reached": False,
            "bot_loop_cooldown_active": False,
            "consecutive_bot_hops": 0,
        }
    try:
        with exclusive_file_lock(path, operation="lark_bot_loop_guard"):
            # Sample wall clock inside the lock so concurrent writers preserve
            # monotonic hop and cooldown timestamps.
            now_iso = _utc_iso(now)
            existing_state, load_status = _load_raw_state(path)
            if load_status == "io_error":
                return _blocked_cooldown_result() if sender_kind == "bot" else {
                    "allowed": True,
                    "reason": "guard_state_unavailable",
                    "bot_loop_hop_limit_reached": False,
                    "bot_loop_cooldown_active": False,
                    "consecutive_bot_hops": 0,
                }
            corrupted = load_status == "corrupted"
            if corrupted:
                if sender_kind == "human":
                    existing_state = None
                else:
                    return _blocked_cooldown_result()
            try:
                evaluated = conversation_bot_loop_guard(
                    state=existing_state,
                    sender_kind=sender_kind,
                    message_id=message_id,
                    now=now_iso,
                    recipient_key=recipient_key,
                    event_at=event_at,
                    historical=False,
                    max_bot_hops=max_bot_hops,
                    hop_window_seconds=hop_window_seconds,
                    cooldown_seconds=cooldown_seconds,
                )
            except ValueError:
                if existing_state is None:
                    raise
                if sender_kind == "human":
                    evaluated = conversation_bot_loop_guard(
                        state=None,
                        sender_kind="human",
                        message_id=message_id,
                        now=now_iso,
                        recipient_key=recipient_key,
                        event_at=event_at,
                        historical=False,
                        max_bot_hops=max_bot_hops,
                        hop_window_seconds=hop_window_seconds,
                        cooldown_seconds=cooldown_seconds,
                    )
                    write_private_json_atomic(path, evaluated["state"])
                    return {
                        "allowed": True,
                        "reason": "human_reset",
                        "bot_loop_hop_limit_reached": False,
                        "bot_loop_cooldown_active": False,
                        "consecutive_bot_hops": 0,
                    }
                return _blocked_cooldown_result()
            if evaluated.get("mutated") is True or (corrupted and sender_kind == "human"):
                write_private_json_atomic(path, evaluated["state"])
    except OSError:
        return _blocked_cooldown_result() if sender_kind == "bot" else {
            "allowed": True,
            "reason": "guard_state_unavailable",
            "bot_loop_hop_limit_reached": False,
            "bot_loop_cooldown_active": False,
            "consecutive_bot_hops": 0,
        }
    hop_limit = bool(evaluated.get("bot_loop_hop_limit_reached"))
    cooldown = bool(evaluated.get("bot_loop_cooldown_active"))
    hops = int(evaluated.get("consecutive_bot_hops") or 0)
    if sender_kind == "bot" and turn_trigger in {"addressed", "human_messages"}:
        verdict = conversation_trigger(
            turn_trigger,
            addressed=True,
            bot_message=True,
            bot_loop_hop_limit_reached=hop_limit,
            bot_loop_cooldown_active=cooldown,
        )
        return {
            "allowed": bool(verdict["authorized"]),
            "reason": str(verdict["reason"]),
            "bot_loop_hop_limit_reached": hop_limit,
            "bot_loop_cooldown_active": cooldown,
            "consecutive_bot_hops": hops,
        }
    return {
        "allowed": bool(evaluated.get("allowed")),
        "reason": str(evaluated.get("reason") or ""),
        "bot_loop_hop_limit_reached": hop_limit,
        "bot_loop_cooldown_active": cooldown,
        "consecutive_bot_hops": hops,
    }
