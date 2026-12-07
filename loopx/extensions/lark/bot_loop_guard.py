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

from ...control_plane.collaboration import conversation_bot_loop_guard
from ...control_plane.runtime.effect_client_errors import (
    EffectRuntimeRemoteError,
    EffectRuntimeStartupError,
)
from ...file_lock import LockAcquireTimeoutError, exclusive_file_lock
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
_MAX_MESSAGE_ID_LEN = 200
_PRUNE_INTERVAL_SECONDS = 300.0
_PRUNE_BUDGET_ENTRIES = 32
_PRUNE_STALE_AGE_SECONDS = 7 * 24 * 3600
_PRUNE_META_FILENAME = ".prune-meta"
_PRUNE_SWEEP_LOCK_NAME = ".prune-sweep"


def resolve_bot_loop_thread_scope(event: Mapping[str, object]) -> str:
    """Resolve a deterministic provider thread scope from verified event fields.

    Flat-chat quoted replies carry only ``parent_id`` and belong to ``chat_root``;
    scoping by ``parent_id`` would spawn a fresh state file on every quote hop.
    """

    root_id = str(event.get("root_id") or "").strip()
    if MESSAGE_ID_PATTERN.fullmatch(root_id):
        return f"root:{root_id}"
    thread_id = str(event.get("thread_id") or "").strip()
    if _THREAD_ID_PATTERN.fullmatch(thread_id):
        return f"thread:{thread_id}"
    return "chat_root"


def bot_loop_state_path(
    runtime_root: Path, *, chat_id: str, thread_scope: str = ""
) -> Path | None:
    """Resolve the owner-only state file for one chat or topic thread."""

    if not CHAT_ID_PATTERN.fullmatch(chat_id):
        return None
    raw_scope = thread_scope.strip()
    if raw_scope.startswith(("root:", "thread:")) or raw_scope == "chat_root":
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


def classify_lark_event_sender(event: Mapping[str, object]) -> str:
    """Classify one Lark event sender consistently across routing and loop guard."""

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


_event_sender_kind = classify_lark_event_sender


def _utc_iso(now: datetime | None) -> str:
    current = datetime.now(UTC) if now is None else now
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    return current.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _epoch_to_utc_iso(value: float) -> str | None:
    if not (value == value) or value in {float("inf"), float("-inf")} or value < 0:
        return None
    if value >= 1e14:
        seconds = value / 1_000_000.0
    elif value >= 1e11:
        seconds = value / 1_000.0
    else:
        seconds = value
    # Guard against corrupt epochs far outside realistic wall-clock bounds.
    if seconds > 4_102_444_800.0:  # 2100-01-01T00:00:00Z
        return None
    try:
        return datetime.fromtimestamp(seconds, tz=UTC).isoformat().replace("+00:00", "Z")
    except (OverflowError, OSError, ValueError):
        return None


def _normalize_event_at(event: Mapping[str, object]) -> str | None:
    raw = event.get("create_time")
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        try:
            return _epoch_to_utc_iso(float(raw))
        except OverflowError:
            return None
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        numeric = float(text)
    except ValueError:
        numeric = None
    if numeric is not None:
        return _epoch_to_utc_iso(numeric)
    candidate = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        parsed = datetime.fromisoformat(candidate)
        if parsed.tzinfo is None:
            return None
        return parsed.astimezone(UTC).isoformat().replace("+00:00", "Z")
    except (ValueError, OverflowError):
        return None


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


def _guard_result(
    *,
    allowed: bool,
    reason: str,
    hop_limit: bool = False,
    cooldown: bool = False,
    hops: int = 0,
) -> dict[str, object]:
    return {
        "allowed": allowed,
        "reason": reason,
        "bot_loop_hop_limit_reached": hop_limit,
        "bot_loop_cooldown_active": cooldown,
        "consecutive_bot_hops": hops,
    }


def _blocked_cooldown_result() -> dict[str, object]:
    return _guard_result(
        allowed=False,
        reason=LarkTopicEventDecisionReason.BOT_LOOP_COOLDOWN.value,
        cooldown=True,
    )


def _read_prune_meta(meta_path: Path) -> tuple[float | None, int]:
    try:
        raw = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None, 0
    if not isinstance(raw, dict):
        return None, 0
    last_sweep = raw.get("last_sweep_epoch")
    offset = raw.get("offset")
    last_sweep_val = (
        float(last_sweep)
        if isinstance(last_sweep, (int, float)) and not isinstance(last_sweep, bool)
        else None
    )
    offset_val = (
        offset
        if isinstance(offset, int) and not isinstance(offset, bool) and offset >= 0
        else 0
    )
    return last_sweep_val, offset_val


def _prune_stale_state_files(
    state_dir: Path,
    *,
    current_path: Path,
    now_epoch: float,
    budget: int = _PRUNE_BUDGET_ENTRIES,
    interval_seconds: float = _PRUNE_INTERVAL_SECONDS,
) -> int:
    """Rate-limited, fixed-budget maintenance sweep outside the per-event lock.

    Acquires each candidate target's exclusive lock non-blockingly and rechecks
    freshness before unlinking the JSON state file, retaining sibling `.lock`
    inodes so concurrent writers never split locks.
    """

    meta_path = state_dir / _PRUNE_META_FILENAME
    last_sweep, _ = _read_prune_meta(meta_path)
    if last_sweep is not None and 0.0 <= (now_epoch - last_sweep) < interval_seconds:
        return 0
    try:
        with exclusive_file_lock(
            state_dir / _PRUNE_SWEEP_LOCK_NAME,
            operation="lark_bot_loop_guard_prune_sweep",
            timeout_seconds=0.0,
        ):
            last_sweep, offset = _read_prune_meta(meta_path)
            if last_sweep is not None and 0.0 <= (now_epoch - last_sweep) < interval_seconds:
                return 0
            cutoff = now_epoch - _PRUNE_STALE_AGE_SECONDS
            seen_json = 0
            inspected = 0
            pruned = 0
            exhausted = True
            try:
                with os.scandir(state_dir) as entries:
                    for entry in entries:
                        if not entry.name.endswith(".json"):
                            continue
                        seen_json += 1
                        if seen_json <= offset:
                            continue
                        if inspected >= budget:
                            exhausted = False
                            break
                        inspected += 1
                        entry_path = Path(entry.path)
                        if entry_path == current_path:
                            continue
                        try:
                            if entry.stat().st_mtime >= cutoff:
                                continue
                        except OSError:
                            continue
                        try:
                            with exclusive_file_lock(
                                entry_path,
                                operation="lark_bot_loop_guard_prune",
                                timeout_seconds=0.0,
                            ):
                                try:
                                    if entry_path.stat().st_mtime >= cutoff:
                                        continue
                                except OSError:
                                    continue
                                entry_path.unlink(missing_ok=True)
                                pruned += 1
                        except (LockAcquireTimeoutError, OSError):
                            continue
            except OSError:
                return pruned
            next_offset = 0 if exhausted else (offset + inspected)
            try:
                write_private_json_atomic(
                    meta_path,
                    {"last_sweep_epoch": now_epoch, "offset": next_offset},
                )
            except OSError:
                pass
            return pruned
    except (LockAcquireTimeoutError, OSError):
        return 0


def _validate_policy_bounds(
    *,
    max_bot_hops: int | None,
    hop_window_seconds: int | None,
    cooldown_seconds: int | None,
) -> None:
    for value, limit, label in (
        (max_bot_hops, 10, "max_bot_hops"),
        (hop_window_seconds, 3600, "hop_window_seconds"),
        (cooldown_seconds, 3600, "cooldown_seconds"),
    ):
        if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 1 or value > limit):
            raise ValueError(f"{label} must be an integer between 1 and {limit}")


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

    sender_kind = classify_lark_event_sender(event)
    if event.get("historical_context_only") is True:
        return _guard_result(
            allowed=sender_kind != "bot",
            reason=LarkTopicEventDecisionReason.HISTORICAL_CONTEXT_ONLY.value,
        )
    if sender_kind == "other":
        return _guard_result(allowed=True, reason="non_bot_passthrough")
    if sender_kind == "bot" and not turn_authorized:
        return _guard_result(allowed=True, reason="not_turn_authorized")
    _validate_policy_bounds(
        max_bot_hops=max_bot_hops,
        hop_window_seconds=hop_window_seconds,
        cooldown_seconds=cooldown_seconds,
    )
    chat_id = str(event.get("chat_id") or "")
    thread_scope = resolve_bot_loop_thread_scope(event)
    path = bot_loop_state_path(
        runtime_root, chat_id=chat_id, thread_scope=thread_scope
    )
    if len(message_id) > _MAX_MESSAGE_ID_LEN:
        return _blocked_cooldown_result() if sender_kind == "bot" else _guard_result(allowed=True, reason="scope_unbounded")
    if path is None or not MESSAGE_ID_PATTERN.fullmatch(message_id):
        return _guard_result(allowed=True, reason="scope_unbounded")
    event_at = _normalize_event_at(event)
    unavailable = (
        _blocked_cooldown_result()
        if sender_kind == "bot"
        else _guard_result(allowed=True, reason="guard_state_unavailable")
    )
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(path.parent, 0o700)
    except OSError:
        return unavailable
    effective_trigger = (
        turn_trigger
        if sender_kind == "bot" and turn_trigger in {"addressed", "human_messages"}
        else None
    )
    should_prune = False
    try:
        with exclusive_file_lock(path, operation="lark_bot_loop_guard"):
            # Sample wall clock inside the lock so concurrent writers preserve
            # monotonic hop and cooldown timestamps.
            now_iso = _utc_iso(now)
            existing_state, load_status = _load_raw_state(path)
            if load_status == "io_error":
                return unavailable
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
                    turn_trigger=effective_trigger,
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
                    return _guard_result(allowed=True, reason="human_reset")
                return _blocked_cooldown_result()
            if evaluated.get("mutated") is True or (corrupted and sender_kind == "human"):
                write_private_json_atomic(path, evaluated["state"])
                should_prune = True
    except (LockAcquireTimeoutError, OSError, EffectRuntimeRemoteError, EffectRuntimeStartupError):
        return unavailable
    if should_prune:
        now_dt = datetime.now(UTC) if now is None else (now if now.tzinfo else now.replace(tzinfo=UTC))
        _prune_stale_state_files(path.parent, current_path=path, now_epoch=now_dt.timestamp())
    reason = str(evaluated.get("reason") or "")
    if reason == "stale_bot_event":
        # A provider event superseded by a newer human intervention is now
        # context only. Expose the existing Lark disposition on initial delivery and replay.
        reason = LarkTopicEventDecisionReason.HISTORICAL_CONTEXT_ONLY.value
    return _guard_result(
        allowed=bool(evaluated.get("allowed")),
        reason=reason,
        hop_limit=bool(evaluated.get("bot_loop_hop_limit_reached")),
        cooldown=bool(evaluated.get("bot_loop_cooldown_active")),
        hops=int(evaluated.get("consecutive_bot_hops") or 0),
    )
