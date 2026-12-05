"""Shared-chat cross-bot hop and cooldown state owner for Lark Goal Topics.

Eligibility and transition rules live in TypeScript
(`loopx/control_plane/collaboration/conversation_trigger.ts`). This module owns
only private state persistence, locking, and public-safe decision projection
under ``<runtime_root>/.loopx/state/lark-goal-topic-bot-loops/`` beside
``lark-goal-topic-sources/``.
"""

from __future__ import annotations

import hashlib
import json
import os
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


def bot_loop_state_path(
    runtime_root: Path, *, chat_id: str, thread_scope: str = ""
) -> Path | None:
    """Resolve the owner-only state file for one chat or topic thread."""

    if not CHAT_ID_PATTERN.fullmatch(chat_id):
        return None
    normalized_scope = (
        thread_scope if MESSAGE_ID_PATTERN.fullmatch(thread_scope) else "chat_root"
    )
    digest = hashlib.sha256(
        f"{chat_id}\0{normalized_scope}".encode()
    ).hexdigest()[:32]
    return runtime_root / BOT_LOOP_STATE_DIR / f"{digest}.json"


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


def _load_raw_state(path: Path) -> tuple[dict[str, object] | None, bool]:
    """Return ``(payload, corrupted)`` for an existing private guard file."""

    if not path.is_file():
        return None, False
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None, True
    if not isinstance(loaded, dict):
        return None, True
    return loaded, False


def evaluate_lark_bot_loop_guard(
    runtime_root: Path,
    *,
    event: Mapping[str, object],
    message_id: str,
    turn_authorized: bool,
    turn_trigger: str = "addressed",
    now: datetime | None = None,
    max_bot_hops: int | None = None,
    hop_window_seconds: int | None = None,
    cooldown_seconds: int | None = None,
) -> dict[str, object]:
    """Evaluate and persist per-chat/thread cross-bot hop/cooldown state.

    Single-hop ``worker -> steward`` bot mentions remain admitted within
    ``max_bot_hops``. Unbounded multi-hop bot ping-pong trips
    ``bot_loop_hop_limit`` and activates ``bot_loop_cooldown`` until either the
    cooldown expires or a verified human message resets the conversation streak.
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
    thread_scope = str(event.get("root_id") or "")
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
    # Pure human conversations with no prior bot hop state incur zero disk I/O.
    if sender_kind == "human" and not path.is_file():
        return {
            "allowed": True,
            "reason": "human_reset",
            "bot_loop_hop_limit_reached": False,
            "bot_loop_cooldown_active": False,
            "consecutive_bot_hops": 0,
        }
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path.parent, 0o700)
    now_iso = _utc_iso(now)
    with exclusive_file_lock(path, operation="lark_bot_loop_guard"):
        existing_state, corrupted = _load_raw_state(path)
        if corrupted:
            if sender_kind == "human":
                existing_state = None
            else:
                return {
                    "allowed": False,
                    "reason": LarkTopicEventDecisionReason.BOT_LOOP_COOLDOWN.value,
                    "bot_loop_hop_limit_reached": False,
                    "bot_loop_cooldown_active": True,
                    "consecutive_bot_hops": 0,
                }
        try:
            evaluated = conversation_bot_loop_guard(
                state=existing_state,
                sender_kind=sender_kind,
                message_id=message_id,
                now=now_iso,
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
            return {
                "allowed": False,
                "reason": LarkTopicEventDecisionReason.BOT_LOOP_COOLDOWN.value,
                "bot_loop_hop_limit_reached": False,
                "bot_loop_cooldown_active": True,
                "consecutive_bot_hops": 0,
            }
        if evaluated.get("mutated") is True or (corrupted and sender_kind == "human"):
            write_private_json_atomic(path, evaluated["state"])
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
