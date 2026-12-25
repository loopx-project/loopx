"""Idle-pump dispatch loops for Steward portfolio and managed-session watches."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import errno
import hashlib
import json
import logging
from pathlib import Path
import re
import time
from typing import Protocol, TypeVar

from ...control_plane.effect_runtime import effect_runtime_request_scope
from ...control_plane.projects.registry_codec import load_registry
from ...control_plane.scheduler.monitor_todo import monitor_todo_is_due, monitor_todo_next_due_at
from ...registry import registry_goals
from .managed_session_poll import (
    idle_for_poll,
    launch_resource,
    launching_resources,
    poll_continuation_only,
    prioritize_deferred,
    reconcile_draining_peer_inbox,
)
from .steward_commands import native_agent_todos, native_goal_periodic_report_config
from .steward_managed_mode import StewardManagedMode
from .steward_monitor_turns import (
    FOLLOWUP_TARGET_PREFIX,
    StewardControllerProtocol,
    StewardMonitorProtocol,
    StewardTodoRecord,
    _coerce_dict,
    monitor_turn_id,
    resolve_advancement_turn_id,
    steward_background_session_id,
)

_LOG = logging.getLogger(__name__)
_DEFAULT_POLL_INTERVAL_SECONDS = 60.0
_MAX_FAILURE_BACKOFF_SECONDS = 3600.0
_SAFE_ERROR_CODE_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


class _BindingsReaderProtocol(Protocol):
    def read(self) -> Mapping[str, object]: ...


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


_SESSION_FAILURE_LANES = (
    "session.admit", "watch.session", "calendar.session", "report.session", "blocker_digest.session",
)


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
    delay = float(min(_MAX_FAILURE_BACKOFF_SECONDS, _DEFAULT_POLL_INTERVAL_SECONDS * (1 << min(6, next_count - 1))))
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


def wake_managed_continuation(
    controller: StewardControllerProtocol, session_id: str, turn: Mapping[str, object], *,
    recovered: Mapping[str, object] | None = None,
) -> None:
    """Let the next idle tick recheck admission once. Keep every failure deadline."""
    from .managed_goal_continuation import should_wake_managed_continuation

    if should_wake_managed_continuation(turn, store=controller.store, recovered=recovered):
        cache: dict[str, float] = _ensure_dict_cache(controller, "_steward_monitor_next_check")
        cache.pop("session." + session_id, None)
        cache.pop("stagger." + session_id, None)
        _ensure_dict_cache(controller, "_steward_monitor_idle_streak").pop(session_id, None)
        if callable(notify := getattr(controller, "_steward_monitor_pump_notify", None)):
            notify()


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


def _schedule_soonest_monitor_backoff(
    cache: dict[str, float], binding_id: str, todos: Sequence[StewardTodoRecord]
) -> None:
    all_monitors = [
        row for row in todos
        if row.get("task_class") == "continuous_monitor" and row.get("status") == "open"
        and isinstance(row.get("target_key"), str)
        and not row["target_key"].startswith("managed-session-watch.")
        and not row["target_key"].startswith(FOLLOWUP_TARGET_PREFIX) and row.get("next_due_at")
    ]
    if not all_monitors:
        return
    soonest = min(_monitor_deadline(row) for row in all_monitors)
    remaining = (soonest - datetime.now(timezone.utc)).total_seconds()
    if remaining > 0:
        cache[binding_id] = time.monotonic() + min(60, remaining)


def _process_steward_binding(
    controller: StewardControllerProtocol,
    service: StewardMonitorProtocol,
    binding: Mapping[str, object],
    *,
    cache: dict[str, float],
    failures: dict[str, tuple[int, str]],
    witnesses: dict[str, _WitnessRecord],
    fg_checked: dict[str, bool],
    changed: list[dict[str, object]],
) -> None:
    from .steward_turn import StewardTurnHost

    actor_raw = binding.get("managed_actor")
    if binding.get("enabled") is not True or not isinstance(actor_raw, Mapping):
        return
    actor = _coerce_dict(actor_raw)
    session_id = str(actor["session_id"])
    parent_session = controller.store.load_session(session_id)
    if not parent_session or parent_session.get("status") == "closed":
        return
    active_fg_id = parent_session.get("active_turn_id")
    queued_fg = controller.store.queued_turns(session_id)
    human_idle = not active_fg_id and not queued_fg
    active_fg_turn = (
        controller.store.load_turn(session_id, str(active_fg_id))
        if active_fg_id
        else None
    )
    fg_native_active = bool(
        (isinstance(active_fg_turn, Mapping) and active_fg_turn.get("origin") == "native_loopx")
        or any(isinstance(row, Mapping) and row.get("origin") == "native_loopx" for row in queued_fg)
    )
    binding_id = str(binding["binding_id"])
    bg_session_id = StewardTurnHost.background_session_id(binding_id)
    bg_session = controller.store.load_session(bg_session_id)
    recover_fn = getattr(controller, "recover_exited_turn", None)
    if bg_session is not None and bg_session.get("active_turn_id") and callable(recover_fn):
        recover_fn(bg_session_id)
        bg_session = controller.store.load_session(bg_session_id)
    if bg_session is not None and bg_session.get("status") == "closed":
        bg_idle = False
        bg_active = False
    else:
        bg_active = bool(bg_session is not None and (bg_session.get("active_turn_id") or controller.store.queued_turns(bg_session_id)))
        bg_idle = not bg_active
    # Background monitor polls and foreground native turns share the same
    # steward Goal's runs/ ledger; serialize them against each other while
    # keeping human conversations parallel with steward.background.
    fg_can_dispatch = human_idle and not bg_active
    bg_can_dispatch = bg_idle and not fg_native_active
    if not fg_can_dispatch and not bg_can_dispatch:
        if human_idle and binding_id in cache:
            fg_checked[binding_id] = False
        return
    now_mono = time.monotonic()
    bypass_fg_throttle = (
        fg_can_dispatch and binding_id in cache and fg_checked.get(binding_id) is False
    )
    if not bypass_fg_throttle and cache.get(binding_id, 0) > now_mono:
        return
    # An ephemeral wake hint only, never authority. Configuration clears it immediately;
    # external edits are observed within a minute. Every dispatch rechecks native state.
    cache[binding_id] = now_mono + _DEFAULT_POLL_INTERVAL_SECONDS
    fg_checked[binding_id] = fg_can_dispatch
    goal_id = str(actor["goal_id"])
    bindings_reader = getattr(getattr(controller, "project_contexts", None), "conversation_bindings", None)
    if StewardManagedMode(controller, bindings_reader).heal_disconnected_goal(binding_id, binding=binding):
        clear_steward_monitor_check_hints(controller, binding_id)
        cache[binding_id] = now_mono + _DEFAULT_POLL_INTERVAL_SECONDS
    wctx = _WitnessCtx(controller, cache, failures, witnesses, now_mono, [session_id, bg_session_id], goal_id, binding)
    # The existing pump also observes the optional report frontier without adding timers.
    if fg_can_dispatch:
        report_config = native_goal_periodic_report_config(controller, goal_id)
        report_fail_key = _failure_key("report", binding_id)
        if report_config.get("enabled") is True and report_config.get("profile_preset") == "portfolio-progress" and not wctx.active(report_fail_key):
            from .steward_reports import StewardReports

            try:
                accepted, created = StewardReports(controller).frontier(_coerce_dict(binding))
                wctx.clear(report_fail_key)
                if created:
                    changed.append(_coerce_dict(accepted))
                    if bg_idle:
                        cache.pop(binding_id, None)
                    return
            except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
                wctx.fail(report_fail_key, "An original steward report is unavailable; its window and other work are retained", exc, stage="steward_report")
    todos = service.todos(actor)
    if bg_can_dispatch:
        for todo in service.due_monitors(actor, todos=todos):
            todo_id_str, target_key_str = str(todo["todo_id"]), str(todo.get("target_key") or "")
            monitor_fail_key = _failure_key("monitor", binding_id, todo_id_str)
            if wctx.active(monitor_fail_key, todo_id=todo_id_str, target_key=target_key_str):
                continue
            try:
                accepted, created = StewardTurnHost(controller).submit(
                    binding_id, turn_instance_id=monitor_turn_id(todo), todo_id=todo["todo_id"],
                    work_kind="monitor", monitor_deadline=todo["next_due_at"],
                )
            except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
                wctx.fail(monitor_fail_key, "A native steward monitor is unavailable; original work retained", exc, stage="steward_monitor", todo_id=todo_id_str, target_key=target_key_str)
                continue
            wctx.clear(monitor_fail_key)
            if created:
                changed.append(_coerce_dict(accepted))
            if created or (isinstance(accepted, dict) and accepted.get("status") in {"queued", "running"}):
                if fg_can_dispatch:
                    fg_checked[binding_id] = False
                return
    if fg_can_dispatch:
        for adv in service.runnable_advancement_todos(actor, todos=todos):
            turn_id_token = resolve_advancement_turn_id(controller.store, actor, adv, controller=controller)
            if turn_id_token is None:
                continue
            adv_todo_id = str(adv["todo_id"])
            adv_fail_key = _failure_key("advancement", binding_id, adv_todo_id)
            if wctx.active(adv_fail_key, todo_id=adv_todo_id):
                continue
            try:
                accepted, created = StewardTurnHost(controller).submit(
                    binding_id, turn_instance_id=turn_id_token, todo_id=adv["todo_id"], work_kind="native_turn",
                )
            except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
                wctx.fail(adv_fail_key, "A native steward monitor is unavailable; original work retained", exc, stage="steward_advancement", todo_id=adv_todo_id)
                continue
            wctx.clear(adv_fail_key)
            if created:
                changed.append(_coerce_dict(accepted))
            return
    _schedule_soonest_monitor_backoff(cache, binding_id, todos)


# Pin the runtime for one session only. Other agents and later ticks resolve independently.
@effect_runtime_request_scope()
def _process_managed_session(
    controller: StewardControllerProtocol,
    session: Mapping[str, object],
    *,
    launching: set[str],
    cache: dict[str, float],
    failures: dict[str, tuple[int, str]],
    witnesses: dict[str, _WitnessRecord],
    changed: list[dict[str, object]],
    cancelled: Callable[[], bool] = lambda: False,
) -> None:
    from .steward_managed_mode import ManagedContinuationPaused, ManagedSessionTurn

    session_id, managed_agent_id = str(session["session_id"]), session.get("managed_agent_id")
    key, deferred = "session." + session_id, "stagger." + session_id
    if not idle_for_poll(controller, session, _ensure_dict_cache(controller, "_managed_inbox_live_observations")):
        cache.pop(deferred, None)
        return
    now_mono = time.monotonic()
    session_goal_id = str(session["goal_id"])
    goal_fail_key = _failure_key("continuation.session", session_id)
    enrolled = session.get("continue_goal") is True
    resource = launch_resource(controller.store, session) if enrolled and launching else None
    continuation_only = poll_continuation_only(
        cache, key, deferred, now_mono, _DEFAULT_POLL_INTERVAL_SECONDS, enrolled=enrolled,
        held=resource in launching, retry_at=cache.get(goal_fail_key, 0))
    if continuation_only is None:
        return
    service = ManagedSessionTurn(controller)
    from .managed_worktree import admit_idle_request
    request = admit_idle_request(service, session_id, str(managed_agent_id))
    wctx = _WitnessCtx(controller, cache, failures, witnesses, now_mono, [session_id], session_goal_id)
    report_config = {} if continuation_only else native_goal_periodic_report_config(controller, session_goal_id)
    route_ref = "managed-session:" + session_id
    preset = report_config.get("profile_preset") if report_config.get("enabled") is True and report_config.get("route_ref") == route_ref else None
    if preset in {"session-task", "weekly-progress"}:
        is_task = preset == "session-task"
        slot_key = _failure_key("calendar.session" if is_task else "report.session", session_id)
        if not wctx.active(slot_key):
            from .session_calendar_tasks import SessionCalendarTasks
            from .steward_reports import ManagedSessionReports
            try:
                runner = SessionCalendarTasks(controller) if is_task else ManagedSessionReports(controller)
                accepted, created = runner.frontier(session_id)
                wctx.clear(slot_key)
                if created:
                    cache.pop(deferred, None)
                    changed.append(_coerce_dict(accepted))
                    return
            except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
                wctx.fail(slot_key, "A managed calendar task is unavailable; its original window and work are retained" if is_task else "A managed Session report is unavailable; its original window and other work are retained", exc, stage="managed_calendar" if is_task else "managed_report")
    elif preset == "blocker-digest" and not wctx.active(_failure_key("blocker_digest.session", session_id)):
        digest_key = _failure_key("blocker_digest.session", session_id)
        from .managed_blocker_digest import ManagedSessionBlockerDigest
        try:
            delivered, mutated = ManagedSessionBlockerDigest(controller).deliver_due(session_id)
            wctx.clear(digest_key)
            if mutated:
                changed.append(_coerce_dict(delivered))
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
            wctx.fail(digest_key, "A managed blocker digest is unavailable; its original window and other work are retained", exc, stage="managed_blocker_digest")
    backed_off = enrolled and wctx.active(goal_fail_key)
    if enrolled and (backed_off or resource in launching):
        from .managed_goal_continuation import record_deferred_check
        cache[deferred] = now_mono + _DEFAULT_POLL_INTERVAL_SECONDS
        if not backed_off:
            record_deferred_check(controller, session_id)
    elif enrolled:
        from .managed_goal_continuation import advance_idle_session, continuation_status, record_check

        idle_streaks: dict[str, int] = _ensure_dict_cache(controller, "_steward_monitor_idle_streak")
        cache.pop(deferred, None)
        try:
            accepted = advance_idle_session(service, request["actor"], cancelled=cancelled)
            wctx.clear(goal_fail_key)
            if accepted is not None:
                idle_streaks.pop(session_id, None)
                launching.add(launch_resource(controller.store, session))
                record_check(controller, session_id, "submitted")
                changed.append(_coerce_dict(accepted))
                return
            status = continuation_status(controller, session)
            state = status.get("state")
            if state == "eligible":
                record_check(controller, session_id, "no_new_work")
                state = "no_new_work"
            if state == "scheduled" and isinstance(status.get("next_eligible_at_ms"), int):
                idle_streaks.pop(session_id, None)
                remaining_s = (status["next_eligible_at_ms"] / 1000.0) - datetime.now(timezone.utc).timestamp()
                if remaining_s > _DEFAULT_POLL_INTERVAL_SECONDS:
                    cache[key] = max(cache.get(key, 0.0), time.monotonic() + min(600.0, remaining_s))
            elif state in {"retained_wait", "no_new_work", "blocked", "waiting"}:
                streak = idle_streaks.get(session_id, 0) + 1
                idle_streaks[session_id] = streak
                backoff_s = min(300.0, _DEFAULT_POLL_INTERVAL_SECONDS * (1 << min(3, streak - 1)))
                cache[key] = max(cache.get(key, 0.0), time.monotonic() + backoff_s)
        except ManagedContinuationPaused:
            # Preserve the owner's pause or subsequent resume without adding a failure backoff.
            pass
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
            from ...hosts.errors import CodexChatAgentError

            if isinstance(exc, CodexChatAgentError) and exc.error_code == "model_auth_unavailable":
                # A restored account observer is rechecked on the normal idle interval.
                record_check(controller, session_id, "waiting", reason=exc.error_code)
                return
            if continuation_status(controller, session)["state"] != "workspace_required":
                record_check(controller, session_id, "admission_failed")
            wctx.fail(goal_fail_key, "The original employee could not continue its Goal", exc, stage="managed_continuation")
    if continuation_only:
        return
    watch_fail_key, watch_target_key = _failure_key("watch.session", session_id), "managed-session-watch." + session_id
    if wctx.active(watch_fail_key, target_key=watch_target_key):
        return
    try:
        rows = [StewardTodoRecord(row) for row in native_agent_todos(controller, request["actor"]) if row.get("target_key") == watch_target_key]
        if len(rows) != 1:
            if rows:
                raise ValueError("the original managed Session watch is ambiguous")
            wctx.clear(watch_fail_key)
            return
        todo = rows[0]
        if not monitor_todo_is_due(todo):
            wctx.clear(watch_fail_key)
            if session.get("continue_goal") is not True and todo.get("status") == "open" and todo.get("next_due_at") and not _any_session_failure_active(cache, session_id, now_mono):
                remaining = (_monitor_deadline(todo) - datetime.now(timezone.utc)).total_seconds()
                cache[key] = time.monotonic() + min(60, max(0, remaining))
            return
        accepted, created = service.submit(
            session_id, agent_id=str(managed_agent_id), operation_id=monitor_turn_id(todo),
            todo_id=todo["todo_id"], monitor_deadline=todo["next_due_at"],
        )
        wctx.clear(watch_fail_key)
        if created:
            cache.pop(deferred, None)
            changed.append(_coerce_dict(accepted))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        wctx.fail(watch_fail_key, "A managed Session watch is unavailable; its original task and deadline are retained", exc, stage="managed_session_watch", target_key=watch_target_key)


def pump_steward_monitors(
    controller: StewardControllerProtocol, *, cancelled: Callable[[], bool] = lambda: False,
) -> list[dict[str, object]]:
    """One cheap frontier check in the existing host; never consume messages."""
    from ...chat.runtime import ChatTurnAcceptanceUnavailableError
    if controller.closed.is_set() or cancelled():
        return []
    changed = pump_managed_session_monitors(controller, cancelled=cancelled)
    try:
        bindings: _BindingsReaderProtocol | None = getattr(
            getattr(controller, "project_contexts", None), "conversation_bindings", None
        )
        binding_rows = bindings.read().get("bindings") if bindings is not None else []
        if not binding_rows or not isinstance(binding_rows, Sequence) or isinstance(binding_rows, (str, bytes)):
            return changed
        from .steward_monitor import StewardMonitor
        service = StewardMonitor(controller)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        _LOG.warning("Steward bindings unavailable (%s); retaining watches", type(exc).__name__)
        return changed
    cache: dict[str, float] = _ensure_dict_cache(controller, "_steward_monitor_next_check")
    failures: dict[str, tuple[int, str]] = _ensure_dict_cache(controller, "_steward_monitor_failure_state")
    witnesses: dict[str, _WitnessRecord] = _ensure_dict_cache(controller, "_steward_monitor_failure_witnesses")
    fg_checked: dict[str, bool] = _ensure_dict_cache(controller, "_steward_monitor_fg_idle_checked")
    for binding in binding_rows:
        if cancelled():
            break
        if not isinstance(binding, Mapping):
            continue
        raw_binding_id = binding.get("binding_id")
        throttle_key = raw_binding_id if isinstance(raw_binding_id, str) else ""
        binding_fail_key = _failure_key("binding", throttle_key) if throttle_key else ""
        actor = binding.get("managed_actor")
        session_ids = [str(actor.get("session_id") or ""), steward_background_session_id(throttle_key)] if isinstance(actor, Mapping) and throttle_key else []
        goal_id = str(actor.get("goal_id") or "") if isinstance(actor, Mapping) else ""
        wctx = _WitnessCtx(controller, cache, failures, witnesses, time.monotonic(), session_ids, goal_id, binding)
        if wctx.active(binding_fail_key, throttle_key=throttle_key):
            continue
        try:
            _process_steward_binding(controller, service, binding, cache=cache, failures=failures, witnesses=witnesses, fg_checked=fg_checked, changed=changed)
            wctx.clear(binding_fail_key)
        except ChatTurnAcceptanceUnavailableError:
            continue
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
            # One unreadable conversation or unavailable provider must not starve other monitors.
            wctx.fail(binding_fail_key, "A native steward monitor is unavailable; original work retained", exc, stage="steward_binding", throttle_key=throttle_key)
    return changed


def pump_managed_session_monitors(
    controller: StewardControllerProtocol, *, cancelled: Callable[[], bool] = lambda: False,
) -> list[dict[str, object]]:
    """Advance enrolled Goals and explicit session watches on the existing host."""
    from ...chat.runtime import ChatTurnAcceptanceUnavailableError
    from .turn_release import session_owner
    changed: list[dict[str, object]] = []
    cache: dict[str, float] = _ensure_dict_cache(controller, "_steward_monitor_next_check")
    failures: dict[str, tuple[int, str]] = _ensure_dict_cache(controller, "_steward_monitor_failure_state")
    witnesses: dict[str, _WitnessRecord] = _ensure_dict_cache(controller, "_steward_monitor_failure_witnesses")
    sessions = list(controller.store.list_sessions())
    prioritize_deferred(sessions, cache)
    launching = launching_resources(controller.store, sessions, hold_seconds=2 * _DEFAULT_POLL_INTERVAL_SECONDS)
    for session in sessions:
        if cancelled():
            break
        raw_session_id = session.get("session_id") if isinstance(session, Mapping) else None
        raw_goal_id = session.get("goal_id") if isinstance(session, Mapping) else None
        session_id = raw_session_id if isinstance(raw_session_id, str) else ""
        goal_id = raw_goal_id if isinstance(raw_goal_id, str) else ""
        admit_fail_key = _failure_key("session.admit", session_id) if session_id else ""
        session_throttle_key = f"session.{session_id}" if session_id else ""
        wctx = _WitnessCtx(controller, cache, failures, witnesses, time.monotonic(), [session_id] if session_id else [], goal_id)
        if wctx.active(admit_fail_key, throttle_key=session_throttle_key):
            continue
        try:
            if not session.get("managed_agent_id"):
                continue
            # A draining peer still owns live Inbox delivery and recovery.
            # Defer only its Session, before recording any admission evidence.
            with session_owner(controller, session_id):
                _process_managed_session(controller, session, launching=launching,
                                         cache=cache, failures=failures, witnesses=witnesses,
                                         changed=changed, cancelled=cancelled)
            wctx.clear(admit_fail_key)
        except ChatTurnAcceptanceUnavailableError:
            reconcile_draining_peer_inbox(
                controller,
                session,
                _ensure_dict_cache(controller, "_managed_inbox_live_observations"),
            )
            continue
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
            if session_id and session.get("continue_goal") is True:
                from .managed_goal_continuation import record_check
                record_check(controller, session_id, "admission_failed")
            wctx.fail(admit_fail_key, "A managed Session watch is unavailable; its original task and deadline are retained", exc, stage="managed_session_admit", throttle_key=session_throttle_key)
    return changed
