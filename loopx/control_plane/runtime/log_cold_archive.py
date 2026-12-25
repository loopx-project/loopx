"""Thin Python lock, archive-readback, and CLI transport adapter for
TypeScript-owned runtime log cold-archival (`log_cold_archive_policy.ts`).

Retention policy, semantic-anchor preservation, atomic equivalence-group
closure, and crash-safe write ordering live in TypeScript under
``runtime.log_cold_archive.execute``. Python owns only:
1. acquiring the existing cross-runtime exclusive writer locks
   (``exclusive_run_index_lock`` / ``exclusive_cross_runtime_file_lock``),
2. computing the Goal quota active-window safety floor and active Todo IDs, and
3. fail-closed SHA-256 verified readback of archived segments when callers
   explicitly request ``include_archives=True``.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import stat
from collections.abc import Iterator, Mapping, Sequence
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ...file_lock import exclusive_cross_runtime_file_lock, exclusive_run_index_lock
from ...paths import resolve_runtime_root, validate_goal_id_path_segment
from ...registry import registry_goals
from ..effect_runtime import EffectRuntimeRejected, effect_runtime_result
from ..projects.registry_codec import load_registry
from .time import now_utc_iso

LOG_COLD_ARCHIVE_REQUEST_SCHEMA = "runtime_log_cold_archive_request_v0"
LOG_COLD_ARCHIVE_RESULT_SCHEMA = "runtime_log_cold_archive_result_v0"
LOG_COLD_ARCHIVE_MANIFEST_SCHEMA = "log_cold_archive_manifest_v0"

DEFAULT_LOG_ARCHIVE_RETAIN_DAYS = 7.0
DEFAULT_RUN_INDEX_RETAIN_MIN_RECORDS = 200
DEFAULT_ROLLOUT_RETAIN_MIN_RECORDS = 500
QUOTA_WINDOW_SAFETY_BUFFER_HOURS = 1.0
VALID_ARCHIVE_TARGETS = ("both", "runs", "rollout")

_BARE_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_SEGMENT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,199}\.jsonl$")
_REPARSE_POINT = 0x400


def run_index_archive_dir(index_path: Path) -> Path:
    return index_path.parent / "archive"


def rollout_archive_dir(log_path: Path) -> Path:
    return log_path.parent / "rollout-archive"


def has_cold_archive_manifest(archive_dir: Path) -> bool:
    manifest = archive_dir / "manifest.json"
    try:
        info = os.lstat(manifest)
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and not stat.S_ISLNK(info.st_mode)


def _is_reparse_point(info: os.stat_result) -> bool:
    return bool(getattr(info, "st_file_attributes", 0) & _REPARSE_POINT)


def _assert_safe_archive_dir(archive_dir: Path) -> bool:
    try:
        info = os.lstat(archive_dir)
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(info.st_mode) or _is_reparse_point(info) or not stat.S_ISDIR(info.st_mode):
        raise ValueError("cold archive directory must be a real directory, not a symlink")
    return True


def _open_exclusive_regular_readonly(path: Path, *, label: str) -> tuple[int, os.stat_result]:
    try:
        before = os.lstat(path)
    except FileNotFoundError as exc:
        raise ValueError(f"{label} is missing: {path.name}") from exc
    if stat.S_ISLNK(before.st_mode) or _is_reparse_point(before):
        raise ValueError(f"{label} must not be a symlink: {path.name}")
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
        raise ValueError(f"{label} must be an exclusive regular file: {path.name}")
    no_follow = getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, os.O_RDONLY | no_follow)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError(f"{label} must not be a symlink: {path.name}") from exc
        raise
    try:
        opened = os.fstat(fd)
        if (
            not stat.S_ISREG(opened.st_mode)
            or opened.st_nlink != 1
            or opened.st_dev != before.st_dev
            or opened.st_ino != before.st_ino
        ):
            raise ValueError(f"{label} changed identity during open: {path.name}")
    except Exception:
        os.close(fd)
        raise
    return fd, opened


def read_cold_archive_manifest(
    archive_dir: Path,
    *,
    expected_source_kind: str,
) -> list[dict[str, object]]:
    """Read and strictly validate cold-archive manifest entries (fail-closed)."""
    if not _assert_safe_archive_dir(archive_dir):
        return []
    manifest_path = archive_dir / "manifest.json"
    try:
        os.lstat(manifest_path)
    except FileNotFoundError:
        return []

    fd, _ = _open_exclusive_regular_readonly(manifest_path, label="cold archive manifest")
    with os.fdopen(fd, "rb") as stream:
        raw_bytes = stream.read()
    try:
        parsed = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("cold archive manifest is not valid UTF-8 JSON") from exc
    if not isinstance(parsed, dict):
        raise ValueError("cold archive manifest must be a JSON object")
    if parsed.get("schema_version") != LOG_COLD_ARCHIVE_MANIFEST_SCHEMA:
        raise ValueError("cold archive manifest has unsupported schema_version")
    if parsed.get("source_kind") != expected_source_kind:
        raise ValueError("cold archive manifest source_kind mismatch")
    segments = parsed.get("segments")
    if not isinstance(segments, list):
        raise ValueError("cold archive manifest segments must be a list")

    validated: list[dict[str, object]] = []
    for index, entry in enumerate(segments):
        if not isinstance(entry, dict):
            raise ValueError(f"cold archive manifest segment[{index}] must be an object")
        segment_file = entry.get("segment_file")
        sha256_value = entry.get("sha256")
        byte_size = entry.get("byte_size")
        record_count = entry.get("record_count")
        if (
            not isinstance(segment_file, str)
            or not _SAFE_SEGMENT_NAME_RE.match(segment_file)
            or "/" in segment_file
            or "\\" in segment_file
            or ".." in segment_file
        ):
            raise ValueError(f"cold archive manifest segment[{index}] has unsafe segment_file")
        if not isinstance(sha256_value, str) or not _BARE_SHA256_RE.match(sha256_value):
            raise ValueError(f"cold archive manifest segment[{index}] has invalid sha256")
        if isinstance(byte_size, bool) or not isinstance(byte_size, int) or byte_size <= 0:
            raise ValueError(f"cold archive manifest segment[{index}] has invalid byte_size")
        if isinstance(record_count, bool) or not isinstance(record_count, int) or record_count <= 0:
            raise ValueError(f"cold archive manifest segment[{index}] has invalid record_count")
        validated.append(
            {
                "segment_file": segment_file,
                "sha256": sha256_value,
                "byte_size": byte_size,
                "record_count": record_count,
                "min_timestamp": entry.get("min_timestamp"),
                "max_timestamp": entry.get("max_timestamp"),
                "archived_at": entry.get("archived_at"),
            }
        )
    return validated


def iter_verified_cold_archive_lines(
    archive_dir: Path,
    *,
    expected_source_kind: str,
) -> Iterator[bytes]:
    """Yield verified raw JSONL lines (with trailing LF) from cold archive segments.

    Each segment is fully verified against its manifest SHA-256, byte size, and
    record count before its lines are yielded, so a tampered or truncated
    archive segment fails closed without returning partial unverified data.
    """
    segments = read_cold_archive_manifest(
        archive_dir, expected_source_kind=expected_source_kind
    )
    for entry in segments:
        segment_file = str(entry["segment_file"])
        expected_sha = str(entry["sha256"])
        expected_bytes = int(entry["byte_size"])  # type: ignore[arg-type]
        expected_records = int(entry["record_count"])  # type: ignore[arg-type]
        segment_path = archive_dir / segment_file
        fd, _ = _open_exclusive_regular_readonly(
            segment_path, label=f"cold archive segment {segment_file}"
        )
        with os.fdopen(fd, "rb") as stream:
            data = stream.read()
        if len(data) != expected_bytes:
            raise ValueError(
                f"cold archive segment {segment_file} byte size mismatch "
                f"(expected {expected_bytes}, observed {len(data)})"
            )
        actual_sha = hashlib.sha256(data).hexdigest()
        if actual_sha != expected_sha:
            raise ValueError(
                f"cold archive segment {segment_file} sha256 integrity mismatch"
            )
        if not data.endswith(b"\n"):
            raise ValueError(
                f"cold archive segment {segment_file} ends with an unterminated line"
            )
        raw_lines = [line + b"\n" for line in data[:-1].split(b"\n") if line.strip()]
        if len(raw_lines) != expected_records:
            raise ValueError(
                f"cold archive segment {segment_file} record count mismatch "
                f"(expected {expected_records}, observed {len(raw_lines)})"
            )
        yield from raw_lines


def _active_todo_ids_for_goal(
    *,
    registry_path: Path,
    runtime_root: Path,
    goal_id: str,
    registry_member: bool,
) -> list[str]:
    if not registry_member:
        return []
    from ...todos import list_goal_todos

    try:
        payload = list_goal_todos(
            registry_path=registry_path,
            goal_id=goal_id,
            runtime_root_arg=str(runtime_root),
            thin=True,
            include_archived=False,
            include_acceptance=False,
        )
    except Exception:
        return []
    if not isinstance(payload, Mapping) or not payload.get("ok"):
        return []
    items = payload.get("todos")
    if not isinstance(items, Sequence) or isinstance(items, (str, bytes)):
        return []
    active_ids: list[str] = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        if item.get("done") is True or str(item.get("status") or "").lower() == "done":
            continue
        todo_id = str(item.get("todo_id") or "").strip()
        if todo_id:
            active_ids.append(todo_id)
    return sorted(set(active_ids))


def _goal_retain_after_iso(
    goal_meta: Mapping[str, object] | None,
    *,
    retain_days: float,
    now_dt: datetime,
) -> tuple[str, float]:
    from ..quota.policy_constants import DEFAULT_WINDOW_HOURS

    raw_quota = goal_meta.get("quota") if isinstance(goal_meta, Mapping) else None
    raw_window = raw_quota.get("window_hours") if isinstance(raw_quota, Mapping) else None
    if isinstance(raw_window, bool) or not isinstance(raw_window, (int, float)):
        window_hours = float(DEFAULT_WINDOW_HOURS)
    else:
        window_hours = float(max(1.0, raw_window))
    effective_hours = max(
        float(retain_days) * 24.0,
        window_hours + QUOTA_WINDOW_SAFETY_BUFFER_HOURS,
    )
    cutoff = now_dt - timedelta(hours=effective_hours)
    return cutoff.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"), effective_hours


def _string_list(value: object) -> list[str]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return []
    return [str(item) for item in value if isinstance(item, str) and item.strip()]


def _int_val(mapping: Mapping[str, object], key: str) -> int:
    value = mapping.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value


def _invoke_cold_archive(
    *,
    source_kind: str,
    target_path: Path,
    archive_dir: Path,
    retain_after_iso: str,
    now_iso: str,
    retain_min_records: int,
    active_todo_ids: list[str],
    execute: bool,
    extra: Mapping[str, object] | None = None,
) -> Mapping[str, object]:
    payload: dict[str, object] = {
        "schema_version": LOG_COLD_ARCHIVE_REQUEST_SCHEMA,
        "source_kind": source_kind,
        "target_path": str(target_path),
        "archive_dir": str(archive_dir),
        "retain_after_iso": retain_after_iso,
        "now_iso": now_iso,
        "retain_min_records": retain_min_records,
        "active_todo_ids": active_todo_ids,
        "execute": bool(execute),
        **(dict(extra) if extra else {}),
    }
    try:
        result = effect_runtime_result("runtime.log_cold_archive.execute", payload)
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from None
    if not isinstance(result, Mapping):
        raise ValueError(f"runtime.log_cold_archive.execute returned invalid {source_kind} result")
    return result


def _accumulate_totals(totals: dict[str, int], result: Mapping[str, object]) -> None:
    for field in (
        "archived_record_count",
        "retained_record_count",
        "before_bytes",
        "after_bytes",
        "archived_bytes",
    ):
        totals[field] += _int_val(result, field)
    if result.get("executed") is True:
        totals["executed_log_count"] += 1


def archive_goal_runtime_logs(
    *,
    registry_path: Path,
    runtime_root_override: str | None,
    goal_id: str | None = None,
    target: str = "both",
    retain_days: float = DEFAULT_LOG_ARCHIVE_RETAIN_DAYS,
    retain_min_records: int | None = None,
    execute: bool = False,
    registry: Mapping[str, object] | None = None,
    now_iso: str | None = None,
    lock_timeout_seconds: float | None = None,
) -> dict[str, object]:
    """Cold-archive aged rows from ``runs/index.jsonl`` and/or ``rollout-event-log.jsonl``."""
    from ...history import discover_goal_ids
    from ...rollout_event_log import rollout_event_log_path

    if target not in VALID_ARCHIVE_TARGETS:
        raise ValueError(f"target must be one of {', '.join(VALID_ARCHIVE_TARGETS)}, got {target!r}")
    if isinstance(retain_days, bool) or not isinstance(retain_days, (int, float)) or retain_days < 0:
        raise ValueError("retain_days must be a non-negative number")
    if retain_min_records is not None and (
        isinstance(retain_min_records, bool) or not isinstance(retain_min_records, int) or retain_min_records < 0
    ):
        raise ValueError("retain_min_records must be a non-negative integer")

    normalized_goal_id = validate_goal_id_path_segment(goal_id) if goal_id is not None else None
    loaded_registry = (
        load_registry(registry_path)
        if registry is None
        else (dict(registry) if not isinstance(registry, dict) else registry)
    )
    runtime_root = resolve_runtime_root(loaded_registry, runtime_root_override, registry_path=registry_path)
    goal_meta = {
        str(goal.get("id")): goal
        for goal in registry_goals(loaded_registry)
        if isinstance(goal, Mapping) and goal.get("id")
    }
    goal_ids = discover_goal_ids(runtime_root, loaded_registry, normalized_goal_id)

    effective_now_iso = now_iso or now_utc_iso()
    now_dt = datetime.fromisoformat(effective_now_iso.replace("Z", "+00:00"))
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)

    runs_min = retain_min_records if retain_min_records is not None else DEFAULT_RUN_INDEX_RETAIN_MIN_RECORDS
    rollout_min = retain_min_records if retain_min_records is not None else DEFAULT_ROLLOUT_RETAIN_MIN_RECORDS

    goal_results: list[dict[str, object]] = []
    totals = {
        "archived_record_count": 0,
        "retained_record_count": 0,
        "before_bytes": 0,
        "after_bytes": 0,
        "archived_bytes": 0,
        "executed_log_count": 0,
    }

    for current_goal_id in goal_ids:
        meta = goal_meta.get(current_goal_id)
        retain_after_iso, effective_hours = _goal_retain_after_iso(
            meta, retain_days=float(retain_days), now_dt=now_dt
        )
        # Collect active Todo IDs BEFORE acquiring log locks to avoid lock inversion.
        active_todo_ids = _active_todo_ids_for_goal(
            registry_path=registry_path,
            runtime_root=runtime_root,
            goal_id=current_goal_id,
            registry_member=meta is not None,
        )
        goal_entry: dict[str, object] = {
            "goal_id": current_goal_id,
            "retain_after_iso": retain_after_iso,
            "effective_retain_hours": effective_hours,
            "active_todo_count": len(active_todo_ids),
        }
        retained_turn_ids: list[str] = []
        retained_replan_ids: list[str] = []
        retained_run_ids: list[str] = []

        if target in ("both", "runs"):
            index_path = runtime_root / "goals" / current_goal_id / "runs" / "index.jsonl"
            lock = exclusive_run_index_lock(index_path, operation="history_log_cold_archive") if execute else nullcontext()
            with lock:
                run_result = _invoke_cold_archive(
                    source_kind="run_index",
                    target_path=index_path,
                    archive_dir=run_index_archive_dir(index_path),
                    retain_after_iso=retain_after_iso,
                    now_iso=effective_now_iso,
                    retain_min_records=runs_min,
                    active_todo_ids=active_todo_ids,
                    execute=execute,
                )
            group_ids = run_result.get("retained_group_ids")
            if isinstance(group_ids, Mapping):
                retained_turn_ids = _string_list(group_ids.get("turn_instance_ids"))
                retained_replan_ids = _string_list(group_ids.get("replan_obligation_ids"))
                retained_run_ids = _string_list(group_ids.get("run_ids"))
            goal_entry["run_index"] = {k: v for k, v in run_result.items() if k != "retained_group_ids"}
            _accumulate_totals(totals, run_result)

        if target in ("both", "rollout"):
            rollout_path = rollout_event_log_path(runtime_root, current_goal_id)
            lock = (
                exclusive_cross_runtime_file_lock(
                    rollout_path, timeout_seconds=lock_timeout_seconds, operation="rollout_log_cold_archive",
                )
                if execute
                else nullcontext()
            )
            with lock:
                rollout_result = _invoke_cold_archive(
                    source_kind="rollout_event_log",
                    target_path=rollout_path,
                    archive_dir=rollout_archive_dir(rollout_path),
                    retain_after_iso=retain_after_iso,
                    now_iso=effective_now_iso,
                    retain_min_records=rollout_min,
                    active_todo_ids=active_todo_ids,
                    execute=execute,
                    extra={
                        "required_turn_instance_ids": retained_turn_ids,
                        "required_replan_obligation_ids": retained_replan_ids,
                        "required_run_ids": retained_run_ids,
                    },
                )
            goal_entry["rollout_event_log"] = {k: v for k, v in rollout_result.items() if k != "retained_group_ids"}
            _accumulate_totals(totals, rollout_result)

        goal_results.append(goal_entry)

    return {
        "ok": True,
        "dry_run": not execute,
        "executed": bool(execute and totals["executed_log_count"] > 0),
        "registry": str(registry_path),
        "runtime_root": str(runtime_root),
        "goal_filter": normalized_goal_id,
        "target": target,
        "retain_days": float(retain_days),
        "retain_min_records": retain_min_records,
        "checked_goal_count": len(goal_ids),
        "totals": totals,
        "goals": goal_results,
    }
