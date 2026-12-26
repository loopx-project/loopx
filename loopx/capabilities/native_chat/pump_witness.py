"""Shared failure-backoff witness and cache helpers for idle pump schedulers.

Neutral infrastructure shared by Managed LoopX continuation scheduling
(`loopx/managed_runtime/scheduler.py`) and Steward portfolio monitoring
(`steward_monitor_pump.py`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
import errno
import hashlib
import json
import logging
from pathlib import Path
import re
from typing import Protocol, TypeVar

from ...control_plane.projects.registry_codec import load_registry
from ...control_plane.scheduler.monitor_todo import monitor_todo_next_due_at
from ...registry import registry_goals
from .steward_monitor_turns import StewardControllerProtocol, StewardTodoRecord

_LOG = logging.getLogger("loopx.capabilities.native_chat.steward_monitor_pump")
DEFAULT_POLL_INTERVAL_SECONDS = 60.0
_MAX_FAILURE_BACKOFF_SECONDS = 3600.0
_SAFE_ERROR_CODE_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")

_SESSION_FAILURE_LANES = (
    "session.admit", "watch.session", "calendar.session", "report.session", "blocker_digest.session",
)


class _HashDigest(Protocol):
    def update(self, data: bytes, /) -> None: ...


_WitnessRecord = tuple[str, tuple[Path, ...]]
_StatVersion = tuple[int, int, int, int]
_RegistryCacheEntry = tuple[_StatVersion | None, dict[str, str], str | None]
_V = TypeVar("_V")


def _ensure_dict_cache(controller: StewardControllerProtocol, attr: str) -> dict[str, _V]:
    cache = getattr(controller, attr, None)
    if not isinstance(cache, dict):
        cache = {}
        setattr(controller, attr, cache)
    return cache


def _failure_key(lane: str, owner_id: str, item_id: str = "") -> str:
    return f"failure.{lane}.{owner_id}.{item_id}" if item_id else f"failure.{lane}.{owner_id}"


def _exception_diagnostics(stage: str, exc: BaseException) -> str:
    """Build structured, path-free diagnostic metadata from allowlisted fields only."""
    parts = [f"stage={stage}", f"error={type(exc).__name__}"]
    if isinstance(exc, OSError) and isinstance(exc.errno, int):
        parts.append(f"errno={errno.errorcode.get(exc.errno, str(exc.errno))}")
    raw_code = getattr(exc, "error_code", None)
    if isinstance(raw_code, str) and _SAFE_ERROR_CODE_RE.fullmatch(raw_code):
        parts.append(f"code={raw_code}")
    return ", ".join(parts)


def _update_path_stat_digest(digest: _HashDigest, label: str, path: object) -> None:
    if not isinstance(path, Path):
        return
    digest.update(label.encode("utf-8"))
    try:
        st = path.stat()
        digest.update(f":{st.st_mtime_ns}:{st.st_ctime_ns}:{st.st_size}:{st.st_ino};".encode("utf-8"))
    except OSError:
        digest.update(b":missing;")


def _canonical_json_bytes(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
        default=lambda item: dict(item) if isinstance(item, Mapping) else str(item),
    ).encode("utf-8")


def _canonical_json_digest(digest: _HashDigest, label: str, value: object) -> None:
    digest.update(label.encode("utf-8"))
    digest.update(b":")
    digest.update(_canonical_json_bytes(value))
    digest.update(b";")


def _registry_goal_witness_token(
    controller: StewardControllerProtocol, registry_path: Path, goal_id: str
) -> str:
    try:
        st = registry_path.stat()
        stat_version: _StatVersion | None = (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size)
    except FileNotFoundError:
        stat_version = None
    except OSError as exc:
        return f"stat_err:{type(exc).__name__}"
    reg_cache: dict[str, _RegistryCacheEntry] = _ensure_dict_cache(
        controller, "_steward_monitor_registry_cache"
    )
    key = str(registry_path)
    cached = reg_cache.get(key)
    if cached is not None and cached[0] == stat_version:
        _, goal_digests, error_tag = cached
        return error_tag if error_tag is not None else goal_digests.get(goal_id, "missing")
    if len(reg_cache) >= 8 and key not in reg_cache:
        reg_cache.clear()
    if stat_version is None:
        reg_cache[key] = (None, {}, None)
        return "missing"
    try:
        registry = load_registry(registry_path)
        goal_digests = {
            str(goal["id"]): hashlib.sha256(_canonical_json_bytes(goal)).hexdigest()
            for goal in registry_goals(registry)
            if isinstance(goal, Mapping) and goal.get("id") is not None
        }
        reg_cache[key] = (stat_version, goal_digests, None)
        return goal_digests.get(goal_id, "missing")
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        error_tag = f"err:{type(exc).__name__}"
        reg_cache[key] = (stat_version, {}, error_tag)
        return error_tag


def _safe_path_segment(value: object) -> bool:
    return isinstance(value, str) and bool(value and "/" not in value and "\\" not in value and Path(value).name == value and value not in {".", ".."})


def _collect_session_turn_targets(
    controller: StewardControllerProtocol, session_ids: Sequence[str], exc: BaseException | None = None
) -> tuple[Path, ...]:
    """Capture only active/failing turn paths at failure time (never scan historical turns)."""
    sessions_root = getattr(controller.store, "sessions_root", None)
    if not isinstance(sessions_root, Path):
        return ()
    targets: set[Path] = set()
    failed_map = getattr(controller.store, "_last_read_error_paths", None)
    exc_name = getattr(exc, "filename", None) if isinstance(exc, OSError) else None
    exc_path = Path(exc_name) if isinstance(exc_name, (str, Path)) else None
    for sid in session_ids:
        if not sid:
            continue
        turns_dir = sessions_root / sid / "turns"
        failed = failed_map.pop(sid, None) if isinstance(failed_map, dict) else None
        if isinstance(failed, Path):
            targets.add(failed)
        if exc_path is not None and exc_path.parent == turns_dir:
            targets.add(exc_path)
        try:
            raw = json.loads((sessions_root / sid / "session.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = None
        if isinstance(raw, Mapping):
            active_tid = raw.get("active_turn_id")
            if _safe_path_segment(active_tid):
                targets.add(turns_dir / f"{active_tid}.json")
    return tuple(sorted(targets))


def _session_storage_witness(
    controller: StewardControllerProtocol, session_ids: Sequence[str], *,
    goal_id: str = "", binding: Mapping[str, object] | None = None, turn_targets: Sequence[Path] = (),
    todo_id: str = "", target_key: str = "",
) -> str:
    """Compute an O(1) target-scoped witness so on-disk repairs invalidate backoff immediately."""
    digest = hashlib.sha256()
    sessions_root = getattr(controller.store, "sessions_root", None)
    if isinstance(sessions_root, Path):
        for sid in session_ids:
            if not sid:
                continue
            sdir = sessions_root / sid
            _update_path_stat_digest(digest, f"session:{sid}", sdir / "session.json")
            _update_path_stat_digest(digest, f"turns_dir:{sid}", sdir / "turns")
    for target in turn_targets:
        _update_path_stat_digest(digest, f"turn_target:{target.name}", target)
    registry_path = getattr(controller, "registry_path", None)
    if isinstance(registry_path, Path) and goal_id:
        token = _registry_goal_witness_token(controller, registry_path, goal_id)
        digest.update(f"registry_goal:{goal_id}:{token};".encode("utf-8"))
    if binding is not None:
        _canonical_json_digest(digest, "binding", binding)
    coord_root = getattr(controller, "coordination_runtime_root", None)
    if isinstance(coord_root, Path) and goal_id:
        gdir, goal_sha = coord_root / "goals" / goal_id, hashlib.sha256(goal_id.encode("utf-8")).hexdigest()
        sv0, mdir = coord_root / "authority" / "sqlite-v0", coord_root / "steward-monitors" / goal_id
        targets: list[tuple[str, Path]] = [
            ("goal_dir", gdir), ("goal_sqlite", gdir / "state.sqlite3"), ("goal_sqlite_wal", gdir / "state.sqlite3-wal"),
            ("goal_auth", gdir / "authority.sqlite"), ("goal_auth_wal", gdir / "authority.sqlite-wal"),
            ("provider_marker", coord_root / "authority" / f"provider-{goal_sha}.json"),
            ("sqlite_v0", sv0 / f"authority-{goal_sha}.sqlite"), ("sqlite_v0_wal", sv0 / f"authority-{goal_sha}.sqlite-wal"),
            ("periodic_cadence", gdir / "periodic_reports" / "cadence.json"),
        ]
        if _safe_path_segment(todo_id):
            targets.append(("monitor_snapshot", mdir / f"{todo_id}.latest.json"))
        if _safe_path_segment(target_key):
            targets.append(("monitor_scope", mdir / "scopes" / f"{target_key}.json"))
        for label, target in targets:
            _update_path_stat_digest(digest, label, target)
    return digest.hexdigest()


def _failure_active(cache: dict[str, float], failure_key: str, now_mono: float) -> bool:
    return bool(failure_key) and cache.get(failure_key, 0.0) > now_mono


def _witness_backoff_active(
    controller: StewardControllerProtocol, cache: dict[str, float], witnesses: dict[str, _WitnessRecord],
    failure_key: str, session_ids: Sequence[str], now_mono: float, *,
    goal_id: str = "", binding: Mapping[str, object] | None = None, throttle_key: str = "",
    todo_id: str = "", target_key: str = "",
) -> bool:
    if not _failure_active(cache, failure_key, now_mono):
        return False
    stored = witnesses.get(failure_key)
    if stored is None:
        return True
    current = (
        _session_storage_witness(
            controller, session_ids, goal_id=goal_id, binding=binding, turn_targets=stored[1],
            todo_id=todo_id, target_key=target_key,
        )
        if session_ids or binding is not None or goal_id else ""
    )
    if stored[0] and current != stored[0]:
        cache.pop(failure_key, None)
        if throttle_key:
            cache.pop(throttle_key, None)
        witnesses.pop(failure_key, None)
        return False
    return True


def _record_session_failure(
    controller: StewardControllerProtocol, cache: dict[str, float], failures: dict[str, tuple[int, str]],
    witnesses: dict[str, _WitnessRecord], failure_key: str, base_message: str, exc: BaseException, *,
    stage: str, now_mono: float, session_ids: Sequence[str],
    goal_id: str = "", binding: Mapping[str, object] | None = None, throttle_key: str = "",
    todo_id: str = "", target_key: str = "",
) -> None:
    if throttle_key:
        cache.pop(throttle_key, None)
    targets = _collect_session_turn_targets(controller, session_ids, exc)
    witness = (
        _session_storage_witness(
            controller, session_ids, goal_id=goal_id, binding=binding, turn_targets=targets,
            todo_id=todo_id, target_key=target_key,
        )
        if session_ids or binding is not None or goal_id else ""
    )
    _record_failure(
        cache, failures, failure_key, base_message, exc, stage=stage, now_mono=now_mono,
        witnesses=witnesses, witness=(witness, targets) if witness else None,
    )


@dataclass(frozen=True, slots=True)
class _WitnessCtx:
    controller: StewardControllerProtocol
    cache: dict[str, float]
    failures: dict[str, tuple[int, str]]
    witnesses: dict[str, _WitnessRecord]
    now_mono: float
    session_ids: Sequence[str]
    goal_id: str
    binding: Mapping[str, object] | None = None

    def active(self, failure_key: str, *, throttle_key: str = "", todo_id: str = "", target_key: str = "") -> bool:
        return _witness_backoff_active(
            self.controller, self.cache, self.witnesses, failure_key, self.session_ids, self.now_mono,
            goal_id=self.goal_id, binding=self.binding, throttle_key=throttle_key, todo_id=todo_id, target_key=target_key,
        )

    def clear(self, failure_key: str) -> None:
        if failure_key:
            self.cache.pop(failure_key, None)
            self.failures.pop(failure_key, None)
            self.witnesses.pop(failure_key, None)

    def fail(self, failure_key: str, base_message: str, exc: BaseException, *, stage: str, throttle_key: str = "", todo_id: str = "", target_key: str = "") -> None:
        _record_session_failure(
            self.controller, self.cache, self.failures, self.witnesses, failure_key, base_message, exc,
            stage=stage, now_mono=self.now_mono, session_ids=self.session_ids,
            goal_id=self.goal_id, binding=self.binding, throttle_key=throttle_key, todo_id=todo_id, target_key=target_key,
        )


def _any_session_failure_active(cache: dict[str, float], session_id: str, now_mono: float) -> bool:
    return any(_failure_active(cache, _failure_key(lane, session_id), now_mono) for lane in _SESSION_FAILURE_LANES)


def _record_failure(
    cache: dict[str, float], failures: dict[str, tuple[int, str]], failure_key: str,
    base_message: str, exc: BaseException, *, stage: str, now_mono: float,
    witnesses: dict[str, _WitnessRecord] | None = None, witness: _WitnessRecord | None = None,
) -> float:
    detail = _exception_diagnostics(stage, exc)
    count, prev_sig = failures.get(failure_key, (0, "")) if failure_key else (0, "")
    next_count = count + 1
    delay = float(min(_MAX_FAILURE_BACKOFF_SECONDS, DEFAULT_POLL_INTERVAL_SECONDS * (1 << min(6, next_count - 1))))
    if failure_key:
        failures[failure_key] = (next_count, detail)
        cache[failure_key] = max(cache.get(failure_key, 0.0), now_mono + delay)
        if witnesses is not None and witness is not None:
            witnesses[failure_key] = witness
    if detail != prev_sig:
        _LOG.warning("%s (%s)", base_message, detail)
    else:
        _LOG.debug("%s (suppressed repeat #%d: %s)", base_message, next_count, detail)
    return delay


def clear_steward_monitor_check_hints(controller: StewardControllerProtocol, owner_key: str) -> None:
    """Reset ephemeral pump throttle and failure-backoff hints for one owner."""
    _ensure_dict_cache(controller, "_steward_monitor_idle_streak").pop(owner_key, None)
    exact_keys = {
        owner_key, f"session.{owner_key}", f"stagger.{owner_key}",
        *(_failure_key(lane, owner_key) for lane in ("binding", "report", "continuation.session", *_SESSION_FAILURE_LANES)),
    }
    prefixes = (f"failure.monitor.{owner_key}.", f"failure.advancement.{owner_key}.")
    for attr in ("_steward_monitor_next_check", "_steward_monitor_failure_state", "_steward_monitor_failure_witnesses"):
        cache = getattr(controller, attr, None)
        if not isinstance(cache, dict):
            continue
        for key in list(cache.keys()):
            if key in exact_keys or any(key.startswith(prefix) for prefix in prefixes):
                cache.pop(key, None)


def _monitor_deadline(todo: StewardTodoRecord) -> datetime:
    deadline = monitor_todo_next_due_at(todo)
    if deadline is None:
        raise ValueError("invalid monitor deadline")
    return deadline
