"""Shared-chat fast-burst cross-bot hop and cooldown state owner for Lark Topics.

Eligibility and transition rules live in TypeScript
(`loopx/control_plane/collaboration/conversation_trigger.ts`). This module owns
private state persistence, locking, thread-scope resolution, and public-safe
decision projection under ``<runtime_root>/.loopx/state/lark-goal-topic-bot-loops/<digest[:2]>/``
beside ``lark-goal-topic-sources/``.
"""

from __future__ import annotations

import atexit
import hashlib
import json
import os
import re
import stat
from collections import OrderedDict
from collections.abc import Generator, Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock

from ...control_plane.collaboration import conversation_bot_loop_guard
from ...control_plane.runtime.effect_client_errors import (
    EffectRuntimeRemoteError,
    EffectRuntimeStartupError,
)
from ...file_lock import LockAcquireTimeoutError, exclusive_file_lock
from .event_inbox import (
    acknowledge_lark_event_inbox,
    is_lark_event_inbox_bot_loop_admitted,
    is_lark_event_inbox_processed,
    mark_lark_event_inbox_bot_loop_admitted,
    mark_lark_event_inbox_bot_loop_guarded,
)
from .goal_channel_contracts import (
    LarkTopicEventDecisionReason,
    normalize_lark_topic_event_rejection_reason,
)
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
_PRUNE_BUCKET_COUNT = 256
_PRUNE_SLOT_COUNT = _PRUNE_BUCKET_COUNT + 1  # 0..255 hex buckets + 256 legacy flat root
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
    return runtime_root / BOT_LOOP_STATE_DIR / digest[:2] / f"{digest}.json"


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

    try:
        raw_text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None, "missing"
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


def _load_state_with_legacy(
    path: Path, state_root: Path
) -> tuple[dict[str, object] | None, str, Path | None]:
    """Load sharded state, falling back to a pre-sharding flat file on upgrade."""

    payload, status = _load_raw_state(path)
    if status != "missing":
        return payload, status, None
    legacy_path = state_root / path.name
    legacy_payload, legacy_status = _load_raw_state(legacy_path)
    if legacy_status != "missing":
        return legacy_payload, legacy_status, legacy_path
    return None, "missing", None


def _cleanup_migrated_legacy_file(legacy_path: Path | None) -> None:
    if legacy_path is None:
        return
    try:
        with exclusive_file_lock(
            legacy_path,
            operation="lark_bot_loop_guard_migrate",
            timeout_seconds=0.0,
        ):
            legacy_path.unlink(missing_ok=True)
    except (LockAcquireTimeoutError, OSError):
        pass


def _read_prune_meta(meta_path: Path) -> tuple[float | None, int]:
    try:
        raw = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None, 0
    if not isinstance(raw, dict):
        return None, 0
    last_sweep = raw.get("last_sweep_epoch")
    bucket = raw.get("bucket")
    last_sweep_val = (
        float(last_sweep)
        if isinstance(last_sweep, (int, float)) and not isinstance(last_sweep, bool)
        else None
    )
    bucket_val = (
        bucket
        if isinstance(bucket, int) and not isinstance(bucket, bool) and 0 <= bucket < _PRUNE_SLOT_COUNT
        else 0
    )
    return last_sweep_val, bucket_val


def _prune_one_stale_file(entry_path: Path, *, cutoff: float) -> bool:
    try:
        with exclusive_file_lock(
            entry_path,
            operation="lark_bot_loop_guard_prune",
            timeout_seconds=0.0,
        ):
            try:
                st = entry_path.lstat()
            except OSError:
                return False
            if not stat.S_ISREG(st.st_mode) or st.st_mtime >= cutoff:
                return False
            entry_path.unlink(missing_ok=True)
            return True
    except (LockAcquireTimeoutError, OSError):
        return False


# Only a running listener can retain a portable scandir position. The on-disk
# next bucket still rotates across processes, restarts and cache evictions.
_PruneEntries = Generator[os.DirEntry[str], None, None]


@dataclass
class _PruneCursor:
    slot: int
    directory: Path
    dir_identity: tuple[int, int]
    entries: _PruneEntries
    last_sweep: float
    scandir_fn: object


_prune_cursors: OrderedDict[Path, _PruneCursor] = OrderedDict()
_prune_cursor_lock = Lock()
_prune_cursor_generation = 0
_MAX_PRUNE_CURSORS = 8


def _resolve_prune_path(path: Path) -> Path:
    try:
        return path.resolve(strict=False)
    except OSError:
        return path


def _prune_cursor_key(state_root: Path) -> Path:
    return Path(os.path.normcase(str(_resolve_prune_path(state_root))))


def _directory_identity(directory: Path) -> tuple[int, int] | None:
    try:
        st = os.lstat(directory)
    except OSError:
        return None
    if not stat.S_ISDIR(st.st_mode):
        return None
    return st.st_dev, st.st_ino


def _close_prune_entries(entries: _PruneEntries | None) -> None:
    if entries is None:
        return
    with suppress(OSError, RuntimeError, ValueError):
        entries.close()


def close_bot_loop_prune_cursors(state_root: Path | None = None) -> None:
    """Close cached directory cursors retained for bounded bot-loop state pruning."""
    global _prune_cursor_generation
    to_close: list[_PruneEntries] = []
    with _prune_cursor_lock:
        _prune_cursor_generation += 1
        if state_root is None:
            while _prune_cursors:
                _, cursor = _prune_cursors.popitem()
                to_close.append(cursor.entries)
        else:
            existing = _prune_cursors.pop(_prune_cursor_key(state_root), None)
            if existing is not None:
                to_close.append(existing.entries)
    for entries in to_close:
        _close_prune_entries(entries)


def _acquire_prune_cursor_lock_for_fork() -> None:
    _prune_cursor_lock.acquire()


def _release_prune_cursor_lock_after_fork() -> None:
    _prune_cursor_lock.release()


def _discard_inherited_prune_cursors() -> None:
    global _prune_cursor_lock, _prune_cursor_generation
    _prune_cursor_lock = Lock()
    _prune_cursor_generation += 1
    cursors = list(_prune_cursors.values())
    _prune_cursors.clear()
    for cursor in cursors:
        _close_prune_entries(cursor.entries)


if hasattr(os, "register_at_fork"):
    os.register_at_fork(
        before=_acquire_prune_cursor_lock_for_fork,
        after_in_parent=_release_prune_cursor_lock_after_fork,
        after_in_child=_discard_inherited_prune_cursors,
    )
atexit.register(close_bot_loop_prune_cursors)


def _bucket_entries(directory: Path) -> _PruneEntries:
    with os.scandir(directory) as entries:
        yield from entries


def _prune_batch(
    entries: _PruneEntries,
    limit: int,
    current_path: Path,
    cutoff: float,
    *,
    current_resolved: Path | None = None,
) -> tuple[int, int, bool]:
    consumed = pruned = 0
    current_name = current_path.name
    try:
        for _ in range(limit):
            entry = next(entries, None)
            if entry is None:
                return max(1, consumed), pruned, True
            consumed += 1
            if not entry.name.endswith(".json"):
                continue
            path = Path(entry.path)
            if entry.name == current_name and (
                path == current_path
                or (current_resolved is not None and _resolve_prune_path(path) == current_resolved)
            ):
                continue
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode) and st.st_mtime < cutoff:
                pruned += _prune_one_stale_file(path, cutoff=cutoff)
    except OSError:
        return max(1, consumed), pruned, True
    return consumed, pruned, False


def _prune_stale_state_files(
    state_root: Path,
    *,
    current_path: Path,
    now_epoch: float,
    budget: int = _PRUNE_BUDGET_ENTRIES,
    interval_seconds: float = _PRUNE_INTERVAL_SECONDS,
) -> int:
    """Rate-limited, fixed-budget bucket sweep outside the per-event lock.

    Sweeps 256 hex buckets (plus slot 256 for legacy flat files) with a hard
    cap on total directory probes and iterated entries so hot-path latency stays
    O(1) regardless of total state-file count. A partial scan resumes in this
    process while the on-disk cursor continues to service other buckets.
    """

    if budget <= 0:
        return 0
    meta_path = state_root / _PRUNE_META_FILENAME
    last_sweep, _ = _read_prune_meta(meta_path)
    if last_sweep is not None and 0.0 <= (now_epoch - last_sweep) < interval_seconds:
        return 0
    try:
        with exclusive_file_lock(
            state_root / _PRUNE_SWEEP_LOCK_NAME,
            operation="lark_bot_loop_guard_prune_sweep",
            timeout_seconds=0.0,
        ):
            last_sweep, slot = _read_prune_meta(meta_path)
            if last_sweep is not None and 0.0 <= (now_epoch - last_sweep) < interval_seconds:
                return 0
            cutoff = now_epoch - _PRUNE_STALE_AGE_SECONDS
            cursor_key = _prune_cursor_key(state_root)
            current_resolved = _resolve_prune_path(current_path)
            scandir_fn = os.scandir
            with _prune_cursor_lock:
                pending = _prune_cursors.pop(cursor_key, None)
                cursor_generation = _prune_cursor_generation
            work = pruned = 0
            to_close: list[_PruneEntries] = []
            try:
                if pending is not None:
                    current_id = _directory_identity(pending.directory)
                    if pending.scandir_fn is not scandir_fn or current_id != pending.dir_identity:
                        _close_prune_entries(pending.entries)
                        if pending.scandir_fn is scandir_fn and pending.last_sweep == last_sweep:
                            slot = (
                                pending.slot
                                if current_id is not None
                                else (pending.slot + 1) % _PRUNE_SLOT_COUNT
                            )
                        pending = None
                if pending is not None:
                    # Keep progressing through the dense bucket while leaving work
                    # for other buckets (including sharded data during a legacy sweep).
                    work, pruned, exhausted = _prune_batch(
                        pending.entries,
                        max(1, budget // 2),
                        current_path,
                        cutoff,
                        current_resolved=current_resolved,
                    )
                    if exhausted:
                        _close_prune_entries(pending.entries)
                        if pending.last_sweep == last_sweep:
                            slot = (pending.slot + 1) % _PRUNE_SLOT_COUNT
                        pending = None
                for _ in range(_PRUNE_SLOT_COUNT):
                    if work >= budget:
                        break
                    next_slot = slot
                    slot = (slot + 1) % _PRUNE_SLOT_COUNT
                    if pending is not None and pending.slot == next_slot:
                        continue
                    directory = state_root if next_slot == _PRUNE_BUCKET_COUNT else state_root / f"{next_slot:02x}"
                    dir_identity = _directory_identity(directory)
                    if dir_identity is None:
                        work += 1
                        continue
                    entries = _bucket_entries(directory)
                    try:
                        used, removed, exhausted = _prune_batch(
                            entries,
                            budget - work,
                            current_path,
                            cutoff,
                            current_resolved=current_resolved,
                        )
                    except BaseException:
                        _close_prune_entries(entries)
                        raise
                    work += used
                    pruned += removed
                    if not exhausted and pending is None:
                        pending = _PruneCursor(
                            next_slot,
                            _resolve_prune_path(directory),
                            dir_identity,
                            entries,
                            now_epoch,
                            scandir_fn,
                        )
                    else:
                        _close_prune_entries(entries)
                if pending is not None:
                    with _prune_cursor_lock:
                        if cursor_generation != _prune_cursor_generation or _MAX_PRUNE_CURSORS <= 0:
                            to_close.append(pending.entries)
                        else:
                            replaced = _prune_cursors.pop(cursor_key, None)
                            if replaced is not None:
                                to_close.append(replaced.entries)
                            pending.last_sweep = now_epoch
                            _prune_cursors[cursor_key] = pending
                            while len(_prune_cursors) > _MAX_PRUNE_CURSORS:
                                _, evicted = _prune_cursors.popitem(last=False)
                                to_close.append(evicted.entries)
                    pending = None
            finally:
                if pending is not None:
                    to_close.append(pending.entries)
                for stale_entries in to_close:
                    _close_prune_entries(stale_entries)
            try:
                write_private_json_atomic(
                    meta_path,
                    {"last_sweep_epoch": now_epoch, "bucket": slot},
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
    state_root = path.parent.parent
    try:
        state_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(state_root, 0o700)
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
            existing_state, load_status, legacy_path = _load_state_with_legacy(path, state_root)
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
                    _cleanup_migrated_legacy_file(legacy_path)
                    return _guard_result(allowed=True, reason="human_reset")
                return _blocked_cooldown_result()
            if (
                evaluated.get("mutated") is True
                or (corrupted and sender_kind == "human")
                or (legacy_path is not None and load_status == "ok")
            ):
                write_private_json_atomic(path, evaluated["state"])
                _cleanup_migrated_legacy_file(legacy_path)
                should_prune = True
    except (LockAcquireTimeoutError, OSError, EffectRuntimeRemoteError, EffectRuntimeStartupError):
        return unavailable
    if should_prune:
        now_dt = datetime.now(UTC) if now is None else (now if now.tzinfo else now.replace(tzinfo=UTC))
        _prune_stale_state_files(state_root, current_path=path, now_epoch=now_dt.timestamp())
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


def gate_worker_bot_loop_ingress(
    shared_runtime_root: Path,
    *,
    project: Path,
    config_path: Path,
    config_ref: str,
    goal_id: object,
    route: Mapping[str, object],
    event: Mapping[str, object],
    canonical: dict[str, object],
    message_id: str,
    ingress_mode: str,
    recipient_key: str | None,
) -> dict[str, object] | None:
    """Apply worker bot-loop-guard checks and durable admission/rejection receipts."""

    if is_lark_event_inbox_processed(
        project=project, config_path=config_path, message_id=message_id
    ):
        return {
            "ok": True,
            "status": "already_acknowledged",
            "goal_id": goal_id,
            "inbox_config_ref": config_ref,
        }
    if ingress_mode == "async_inbox" and is_lark_event_inbox_bot_loop_admitted(
        project=project,
        config_path=config_path,
        message_id=message_id,
        recipient_key=recipient_key,
    ):
        return {
            "ok": True,
            "status": "queued_for_agent",
            "goal_id": goal_id,
            "agent_id": route.get("agent_id"),
            "inbox_config_ref": config_ref,
            **({"reason": "async_inbox_requires_bound_session"} if route.get("native_mention") else {}),
        }
    loop_guard = evaluate_lark_bot_loop_guard(
        shared_runtime_root,
        event=event,
        message_id=message_id,
        turn_authorized=True,
        recipient_key=recipient_key,
    )
    if not loop_guard["allowed"]:
        acknowledge_lark_event_inbox(
            project=project,
            config_path=config_path,
            message_ids=[message_id],
            execute=True,
        )
        return {
            "ok": True,
            "status": "ignored",
            "reason": normalize_lark_topic_event_rejection_reason(loop_guard["reason"])
            or LarkTopicEventDecisionReason.BOT_LOOP_COOLDOWN.value,
            "goal_id": goal_id,
            "turn_authorized": False,
            "model_invoked": False,
            "external_write_performed": False,
        }
    if ingress_mode == "async_inbox":
        canonical["bot_loop_admitted"] = True
        if recipient_key is not None:
            canonical["bot_loop_admitted_recipient"] = recipient_key
    return None


def sync_bot_loop_inbox_markers(
    *,
    project: Path,
    config_path: Path,
    message_id: str,
    canonical: Mapping[str, object],
    manager: bool,
    ingress_mode: str,
    recipient_key: str | None,
    trigger_reason: object,
) -> None:
    """Persist loop-guard admission/guarded markers onto already-ingested inbox items."""

    if manager and canonical.get("bot_loop_guarded") is True:
        mark_lark_event_inbox_bot_loop_guarded(
            project=project,
            config_path=config_path,
            message_id=message_id,
            reason=str(canonical.get("bot_loop_guard_reason") or trigger_reason or ""),
        )
    if (
        not manager
        and ingress_mode == "async_inbox"
        and canonical.get("bot_loop_admitted") is True
    ):
        mark_lark_event_inbox_bot_loop_admitted(
            project=project,
            config_path=config_path,
            message_id=message_id,
            recipient_key=recipient_key,
        )
