"""Bind an ordinary registered watch to one native read-only observation window."""
from __future__ import annotations

from collections.abc import Mapping
from collections import OrderedDict
from datetime import datetime
import json
import os
from pathlib import Path
import threading
from typing import Any

from ...control_plane.runtime.time import now_utc
from ...control_plane.scheduler.monitor_todo import (
    monitor_next_due_at,
    monitor_todo_is_due,
    parse_monitor_timestamp,
)
from ...control_plane.todos.contract import normalize_todo_watch_only
from ...control_plane.turn_driver.journal_store import turn_journal_path
from ...control_plane.turn_driver.loop_controller import ScheduledTurnCheck, scheduled_turn_followups
from .managed_retry import _journal_observation, completed_native_execution, recovery_probe, retry_candidate
from .steward_followup_reconcile import has_steward_delivery_output
from .steward_monitor_turns import ADVANCEMENT_ATTEMPT_SUFFIXES, FOLLOWUP_TARGET_PREFIX, TARGET, monitor_turn_id

_WATCH_PREFIX_CACHE_MAX_ENTRIES = 64
_WATCH_PREFIX_CACHE_LOCK = threading.Lock()
_WATCH_PREFIX_CACHE: OrderedDict[tuple[str, ...], dict[str, Any]] = OrderedDict()


def _stat_signature(path: Path) -> tuple[int, int, int] | None:
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return (stat.st_ino, stat.st_size, stat.st_mtime_ns)


def _step_has_open_retry_slot(primary: Mapping[str, Any], final: Mapping[str, Any]) -> bool:
    if primary is not final:
        client = str(final.get("client_turn_id") or "")
        if client.endswith(".admission-retry"):
            return False
    native = (primary.get("response") or {}).get("native_loopx") or {}
    if primary.get("status") != "completed":
        return True
    if native.get("ok") is False and (
        native.get("result_kind") == "host_failure"
        or native.get("error_code") in {"lock_acquire_timeout", "stale_canonical_quota_source", "stale_goal_authority"}
    ):
        return True
    return False


def _watch_prefix_cache_key(
    service: Any, actor: Mapping[str, Any], source: Mapping[str, Any],
) -> tuple[tuple[str, ...] | None, Path | None, Path | None]:
    store = getattr(service, "store", None)
    controller = getattr(service, "controller", None)
    store_root = getattr(store, "root", None)
    runtime_root = getattr(controller, "coordination_runtime_root", None)
    if (
        not isinstance(store_root, Path)
        or not isinstance(runtime_root, Path)
        or not callable(getattr(store, "_turn_path", None))
    ):
        return None, None, None
    try:
        probe_req = service._request(actor["session_id"], actor["agent_id"], "preview", source["todo_id"])
        host = str(probe_req["host"])
        key = (
            str(store_root.resolve()),
            str(runtime_root.resolve()),
            str(actor["session_id"]),
            json.dumps(actor, sort_keys=True, separators=(",", ":")),
            json.dumps(source, sort_keys=True, separators=(",", ":")),
            host,
        )
    except (KeyError, OSError, TypeError, ValueError):
        return None, None, None
    return key, store_root, runtime_root


def _step_proof_files(
    store: Any,
    runtime_root: Path,
    actor: Mapping[str, Any],
    primary: Mapping[str, Any],
    final: Mapping[str, Any],
    check: ScheduledTurnCheck,
) -> tuple[tuple[str, tuple[int, int, int]], ...] | None:
    session = str(actor["session_id"])
    paths: list[Path] = []
    for row in (primary, final):
        turn_id = row.get("turn_id")
        if not isinstance(turn_id, str) or not turn_id:
            return None
        path = store._turn_path(session, turn_id)
        if path not in paths:
            paths.append(path)
    watch_obs = check.watch_observation if isinstance(check.watch_observation, Mapping) else None
    journal_obs = watch_obs.get("journal") if isinstance(watch_obs, Mapping) else None
    if isinstance(journal_obs, Mapping):
        turn_key = journal_obs.get("turn_key")
        if not isinstance(turn_key, str) or not turn_key:
            return None
        jpath = turn_journal_path(runtime_root, goal_id=str(actor["goal_id"]), turn_key=turn_key)
        if jpath not in paths:
            paths.append(jpath)
    proof: list[tuple[str, tuple[int, int, int]]] = []
    for path in paths:
        sig = _stat_signature(path)
        if sig is None:
            return None
        proof.append((str(path), sig))
    return tuple(proof)


def _lookup_verified_watch_prefix(
    key: tuple[str, ...], turns_dir: Path | None,
) -> tuple[str, list[tuple[str, tuple[int, int, int]]], bool] | None:
    with _WATCH_PREFIX_CACHE_LOCK:
        entry = _WATCH_PREFIX_CACHE.get(key)
        if entry is None:
            return None
        _WATCH_PREFIX_CACHE.move_to_end(key)
        tail_deadline = str(entry["tail_deadline"])
        proof_files: tuple[tuple[str, tuple[int, int, int]], ...] = entry["proof_files"]
        requires_dir_sig = bool(entry["requires_dir_sig"])
        cached_dir_sig = entry["turns_dir_sig"]
    if requires_dir_sig:
        if turns_dir is None or _stat_signature(turns_dir) != cached_dir_sig:
            with _WATCH_PREFIX_CACHE_LOCK:
                _WATCH_PREFIX_CACHE.pop(key, None)
            return None
    for path_str, expected_sig in proof_files:
        if _stat_signature(Path(path_str)) != expected_sig:
            with _WATCH_PREFIX_CACHE_LOCK:
                _WATCH_PREFIX_CACHE.pop(key, None)
            return None
    return tail_deadline, list(proof_files), requires_dir_sig


def _store_verified_watch_prefix(
    key: tuple[str, ...],
    *,
    tail_deadline: str,
    proof_files: list[tuple[str, tuple[int, int, int]]],
    requires_dir_sig: bool,
    turns_dir: Path | None,
) -> None:
    if not proof_files:
        return
    dir_sig = _stat_signature(turns_dir) if (requires_dir_sig and turns_dir is not None) else None
    if requires_dir_sig and dir_sig is None:
        return
    with _WATCH_PREFIX_CACHE_LOCK:
        _WATCH_PREFIX_CACHE[key] = {
            "tail_deadline": tail_deadline,
            "proof_files": tuple(proof_files),
            "requires_dir_sig": requires_dir_sig,
            "turns_dir_sig": dir_sig,
        }
        _WATCH_PREFIX_CACHE.move_to_end(key)
        while len(_WATCH_PREFIX_CACHE) > _WATCH_PREFIX_CACHE_MAX_ENTRIES:
            _WATCH_PREFIX_CACHE.popitem(last=False)


def watch_source(row: dict[str, Any], agent: str) -> dict[str, Any] | None:
    """Dedicated local watches, reports and native Steward presets keep their own adapters."""
    key = row.get("target_key")
    if (agent == "steward" or not isinstance(key, str) or not key or key == TARGET
            or key.startswith(("managed-session-watch.", FOLLOWUP_TARGET_PREFIX, "cadence_"))
            or row.get("action_kind") not in (None, "", "external_evidence_poll", "monitor")
            or row.get("task_class") != "continuous_monitor" or row.get("claimed_by") != agent
            or row.get("status") != "open" or row.get("resume_ready") is False
            or normalize_todo_watch_only(row.get("watch_only")) is not True or not monitor_todo_is_due(row)):
        return None
    return {k: row.get(k) for k in ("todo_id", "target_key", "next_due_at", "cadence", "action_kind")}


def _observation(
    service: Any, actor: dict[str, Any], source: dict[str, Any], operation: str, turn: Mapping[str, Any],
) -> ScheduledTurnCheck | None:
    result = completed_native_execution(turn)
    client = turn.get("client_turn_id")
    if (not result or not isinstance(client, str) or turn.get("session_id") != actor["session_id"]
            or client not in {"managed." + operation + suffix for suffix in ADVANCEMENT_ATTEMPT_SUFFIXES}
            or turn.get("origin") != "native_loopx" or turn.get("loopx_execution") is not True
            # An older native watch may have a recorded quiet stop before
            # the automatic bit existed. A failed host needs explicit proof.
            or turn.get("_automatic_continuation", result.get("result_kind") == "wait") is not True
            or any(result.get(key) is not None and not isinstance(result[key], Mapping)
                   for key in ("agent_selection", "settlement_result", "scheduler"))
            or has_steward_delivery_output(turn)):
        return None
    expected = service._request(actor["session_id"], actor["agent_id"], client.removeprefix("managed."), source["todo_id"])
    if expected["actor"] != actor or turn.get("loopx_request") != {**expected, "registered_watch": source}:
        return None
    facts: dict[str, Any] = {"source": source, "host": expected["host"]}
    if (result.get("result_kind") == "host_failure"
            or (result.get("result_kind") == "validation_failed"
                and result.get("validation_stage") == "host_result_contract")):
        facts["journal"] = _journal_observation(service.controller, actor, turn, result, watch=True)
    elif (
        result.get("result_kind") == "wait"
        and isinstance(result.get("effects"), Mapping)
        and result["effects"].get("state_written") is True
    ):
        facts["journal"] = _journal_observation(service.controller, actor, turn, result)
    return ScheduledTurnCheck(result, watch_observation=facts)


def observation_window(
    service: Any, actor: dict[str, Any], source: dict[str, Any], guard: Mapping[str, Any],
) -> tuple[str | None, datetime | None]:
    """A retry stays in the original window. Only a fresh window can start a new observation."""
    store, session = service.store, actor["session_id"]
    deadline = source["next_due_at"]
    recover = recovery_probe(service, actor, todo_id=source["todo_id"], watch=source)
    cache_key, store_root, runtime_root = _watch_prefix_cache_key(service, actor, source)
    session_dir_fn = getattr(store, "_session_dir", None)
    turns_dir = (
        (session_dir_fn(session) / "turns")
        if callable(session_dir_fn)
        else ((store_root / "sessions" / session / "turns") if store_root is not None else None)
    )
    verified_proof_files: list[tuple[str, tuple[int, int, int]]] = []
    requires_dir_sig = False
    cache_active = cache_key is not None and runtime_root is not None
    if cache_key is not None:
        cached = _lookup_verified_watch_prefix(cache_key, turns_dir)
        if cached is not None:
            deadline, verified_proof_files, requires_dir_sig = cached
    # Keep the latest verified step outside the cached prefix so every call still
    # validates the live guard through scheduled_turn_followups.
    last_verified_deadline: str | None = None
    last_verified_proof: tuple[tuple[str, tuple[int, int, int]], ...] | None = None
    last_verified_open_retry = False
    while True:
        checks: list[ScheduledTurnCheck] = []
        batch_steps: list[tuple[str, tuple[tuple[str, tuple[int, int, int]], ...] | None, bool]] = []
        candidate, due = None, None
        for _ in range(16):
            operation = monitor_turn_id({"todo_id": source["todo_id"], "next_due_at": deadline})
            primary_turn = store.turn_for_client(session, "managed." + operation)
            if primary_turn is None:
                candidate = operation
                break
            candidate, turn = retry_candidate(store, actor, operation, primary_turn, recover)
            if candidate:
                break
            check = _observation(service, actor, source, operation, turn)
            if not check or not source.get("cadence") or not parse_monitor_timestamp(turn.get("completed_at")):
                return None, None
            checks.append(check)
            step_proof = (
                _step_proof_files(store, runtime_root, actor, primary_turn, turn, check)
                if cache_active and runtime_root is not None
                else None
            )
            if step_proof is None:
                cache_active = False
            batch_steps.append((deadline, step_proof, _step_has_open_retry_slot(primary_turn, turn)))
            # Never mark a failed or quiet observation as polled. The existing
            # scheduler owns the cadence, measured from the actual end.
            next_due = monitor_next_due_at(generated_at=turn["completed_at"], cadence=source["cadence"])
            due, prior = parse_monitor_timestamp(next_due), parse_monitor_timestamp(deadline)
            if not due or not prior or due <= prior:
                return None, None
            if due > now_utc():
                break
            deadline, due = next_due, None
        results = scheduled_turn_followups(guard, checks, actor=actor)
        if len(results) != len(checks) or any(row.get("next_window") is not True for row in results):
            return None, None
        if cache_active:
            for step_deadline, step_proof, open_retry in batch_steps:
                if last_verified_deadline is not None and last_verified_proof is not None:
                    verified_proof_files.extend(last_verified_proof)
                    requires_dir_sig = requires_dir_sig or last_verified_open_retry
                last_verified_deadline = step_deadline
                last_verified_proof = step_proof
                last_verified_open_retry = open_retry
        if candidate or due:
            if cache_active and cache_key is not None and last_verified_deadline is not None and verified_proof_files:
                _store_verified_watch_prefix(
                    cache_key,
                    tail_deadline=last_verified_deadline,
                    proof_files=verified_proof_files,
                    requires_dir_sig=requires_dir_sig,
                    turns_dir=turns_dir,
                )
            return candidate, due
