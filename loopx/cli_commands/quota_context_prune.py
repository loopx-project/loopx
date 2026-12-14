"""Storage diagnostics and CLI handler for ``loopx quota context-prune``."""
from __future__ import annotations

import argparse
from collections.abc import Callable
import json
import math
import os
from pathlib import Path
import stat
import time
from typing import Any

from ..control_plane.effect_runtime import effect_runtime_request_scope
from ..paths import configured_runtime_route
from .context_delivery_retention import (
    CONTEXT_DELIVERY_EPHEMERAL_PREFIXES,
    DEFAULT_KEEP_RECENT_PER_PREFIX,
    DEFAULT_MAX_DELETE_PER_SWEEP,
    DEFAULT_MIN_AGE_SECONDS,
    maybe_prune_context_delivery_root,
)
from .context_delivery_session_retention import (
    AUXILIARY_TOP_LEVEL_PREFIXES,
    DEFAULT_KEEP_RECENT_PER_SESSION_PREFIX,
    SESSION_EPHEMERAL_PREFIXES,
    _is_verified_native_session_dir,
    _matching_session_child_prefix,
    load_protected_witness_cache,
)

DEFAULT_DRAIN_MAX_SWEEPS = 64
DRAIN_MAX_DELETE_PER_SWEEP = 1024
DRAIN_MAX_INSPECT_PER_SWEEP = 1024
DRAIN_MAX_INSPECT_BYTES_PER_SWEEP = 128 * 1024 * 1024
DRAIN_MAX_REF_SCAN_BYTES_PER_SWEEP = 8 * 1024 * 1024 * 1024
DOCTOR_EPHEMERAL_DIR_WARN_THRESHOLD = 2500
DOCTOR_MAX_STAT_ENTRIES = 10000


def collect_context_delivery_storage_diagnostics(
    runtime_root: Path,
    *,
    min_age_seconds: float = 86400.0,
    keep_recent_per_prefix: int = 64,
    warn_ephemeral_dirs: int = DOCTOR_EPHEMERAL_DIR_WARN_THRESHOLD,
    now: float | None = None,
) -> dict[str, Any]:
    """Bounded fast shallow diagnostic of ``<runtime_root>/context-delivery`` for Doctor/CLI."""
    current_now = time.time() if now is None else now
    cutoff = current_now - min_age_seconds
    uid = os.getuid() if os.name == "posix" and hasattr(os, "getuid") else None
    root = runtime_root.expanduser().resolve() / "context-delivery"

    top_counts: dict[str, int] = {
        p: 0 for p in (*CONTEXT_DELIVERY_EPHEMERAL_PREFIXES, *AUXILIARY_TOP_LEVEL_PREFIXES)
    }
    session_counts: dict[str, int] = {p: 0 for p in SESSION_EPHEMERAL_PREFIXES}
    top_mtimes: dict[str, list[float]] = {p: [] for p in top_counts}
    aged_excess = 0
    session_dir_count = 0
    stat_budget = DOCTOR_MAX_STAT_ENTRIES
    truncated = False

    if not root.exists():
        return {
            "schema_version": "context_delivery_storage_diagnostics_v0",
            "available": False,
            "healthy": True,
            "status": "absent",
            "top_level_ephemeral_count": 0,
            "session_dir_count": 0,
            "session_ephemeral_count": 0,
            "total_ephemeral_count": 0,
            "aged_excess_estimate": 0,
            "top_level_by_prefix": top_counts,
            "session_by_prefix": session_counts,
            "paused_refscan_checkpoint": False,
            "protected_witness_cache_entries": 0,
            "scan_truncated": False,
            "warn_threshold": warn_ephemeral_dirs,
            "recommended_action": None,
        }

    paused_ckpt = (root / ".retention-refscan.json").is_file()
    prot_cache = load_protected_witness_cache(root, uid=uid)
    session_dirs: list[Path] = []

    try:
        with os.scandir(root) as it:
            for entry in it:
                if stat_budget <= 0:
                    truncated = True
                    break
                stat_budget -= 1
                try:
                    if entry.is_symlink():
                        continue
                    est = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if not stat.S_ISDIR(est.st_mode):
                    continue
                matched_top: str | None = None
                for pfx in top_counts:
                    if entry.name.startswith(pfx):
                        matched_top = pfx
                        break
                if matched_top is not None:
                    top_counts[matched_top] += 1
                    top_mtimes[matched_top].append(est.st_mtime)
                elif _is_verified_native_session_dir(Path(entry.path), uid=uid):
                    session_dir_count += 1
                    session_dirs.append(Path(entry.path))
    except OSError:
        pass

    for mtimes in top_mtimes.values():
        if len(mtimes) > keep_recent_per_prefix:
            mtimes.sort()
            aged_excess += sum(
                1 for t in mtimes[: len(mtimes) - keep_recent_per_prefix] if t <= cutoff
            )

    sess_keep = min(keep_recent_per_prefix, DEFAULT_KEEP_RECENT_PER_SESSION_PREFIX)
    for sdir in session_dirs:
        if stat_budget <= 0:
            truncated = True
            break
        s_mtimes: dict[str, list[float]] = {p: [] for p in SESSION_EPHEMERAL_PREFIXES}
        try:
            with os.scandir(sdir) as sit:
                for sentry in sit:
                    if stat_budget <= 0:
                        truncated = True
                        break
                    stat_budget -= 1
                    spfx = _matching_session_child_prefix(sentry.name)
                    if spfx is None:
                        continue
                    try:
                        if sentry.is_symlink():
                            continue
                        sst = sentry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if stat.S_ISDIR(sst.st_mode):
                        session_counts[spfx] += 1
                        s_mtimes[spfx].append(sst.st_mtime)
        except OSError:
            continue
        for sm_list in s_mtimes.values():
            if len(sm_list) > sess_keep:
                sm_list.sort()
                aged_excess += sum(
                    1 for t in sm_list[: len(sm_list) - sess_keep] if t <= cutoff
                )

    top_total = sum(top_counts.values())
    sess_total = sum(session_counts.values())
    grand_total = top_total + sess_total
    healthy = grand_total <= warn_ephemeral_dirs and not truncated
    return {
        "schema_version": "context_delivery_storage_diagnostics_v0",
        "available": True,
        "healthy": healthy,
        "status": "healthy" if healthy else "backlog_accumulated",
        "top_level_ephemeral_count": top_total,
        "session_dir_count": session_dir_count,
        "session_ephemeral_count": sess_total,
        "total_ephemeral_count": grand_total,
        "aged_excess_estimate": aged_excess,
        "top_level_by_prefix": top_counts,
        "session_by_prefix": session_counts,
        "paused_refscan_checkpoint": paused_ckpt,
        "protected_witness_cache_entries": len(prot_cache),
        "scan_truncated": truncated,
        "warn_threshold": warn_ephemeral_dirs,
        "recommended_action": (
            None
            if healthy
            else "Run `loopx quota context-prune --execute --drain` to reclaim expired context-delivery captures safely."
        ),
    }


def _expand_non_blank_path(raw: object, *, flag: str) -> Path:
    text = str(raw) if isinstance(raw, Path) else raw
    if not isinstance(text, str) or not text.strip():
        raise ValueError(f"{flag} must be a non-empty path")
    if "\x00" in text:
        raise ValueError(f"{flag} contains an invalid NUL byte")
    try:
        return Path(text).expanduser()
    except RuntimeError as exc:
        raise ValueError(f"{flag} home directory could not be expanded") from exc


def _stat_path_if_present(path: Path, *, flag: str) -> os.stat_result | None:
    for ancestor in path.parents:
        try:
            lst = ancestor.lstat()
        except FileNotFoundError:
            continue
        except NotADirectoryError as exc:
            raise ValueError(f"{flag} parent path must be a directory") from exc
        except OSError as exc:
            raise ValueError(f"{flag} parent directory is not accessible") from exc
        if stat.S_ISLNK(lst.st_mode):
            try:
                st = ancestor.stat()
            except FileNotFoundError as exc:
                raise ValueError(f"{flag} parent path contains a broken symlink") from exc
            except NotADirectoryError as exc:
                raise ValueError(f"{flag} parent path must be a directory") from exc
            except OSError as exc:
                raise ValueError(f"{flag} parent directory is not accessible") from exc
        else:
            st = lst
        if not stat.S_ISDIR(st.st_mode):
            raise ValueError(f"{flag} parent path must be a directory")
        break
    try:
        lst = path.lstat()
    except FileNotFoundError:
        return None
    except NotADirectoryError as exc:
        raise ValueError(f"{flag} parent path must be a directory") from exc
    except OSError as exc:
        raise ValueError(f"{flag} is not accessible") from exc
    if not stat.S_ISLNK(lst.st_mode):
        return lst
    try:
        return path.stat()
    except FileNotFoundError as exc:
        raise ValueError(f"{flag} must not be a broken symlink") from exc
    except NotADirectoryError as exc:
        raise ValueError(f"{flag} parent path must be a directory") from exc
    except OSError as exc:
        raise ValueError(f"{flag} is not accessible") from exc


def _validate_optional_directory(path: Path, *, flag: str) -> Path:
    st = _stat_path_if_present(path, flag=flag)
    if st is not None and not stat.S_ISDIR(st.st_mode):
        raise ValueError(f"{flag} must be a directory")
    return path


def _validate_registry_file_for_prune(registry_path: Path) -> Path:
    expanded = _expand_non_blank_path(registry_path, flag="--registry")
    st = _stat_path_if_present(expanded, flag="--registry")
    if st is None:
        return expanded
    if stat.S_ISDIR(st.st_mode):
        raise ValueError("--registry must be a regular file, not a directory")
    if not stat.S_ISREG(st.st_mode):
        raise ValueError("--registry must be a regular file")
    try:
        with expanded.open("rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise ValueError("--registry must be a regular file")
            raw = handle.read()
    except ValueError:
        raise
    except OSError as exc:
        raise ValueError("--registry could not be read") from exc
    try:
        decoded = json.loads(raw.decode("utf-8-sig"))
    except UnicodeDecodeError as exc:
        raise ValueError("--registry must be valid UTF-8") from exc
    except json.JSONDecodeError as exc:
        raise ValueError("--registry must contain valid JSON") from exc
    if not isinstance(decoded, dict):
        raise ValueError("--registry must contain a JSON object")
    return expanded


def _validate_context_delivery_dir(root: Path) -> None:
    try:
        lst = root.lstat()
    except FileNotFoundError:
        return
    except NotADirectoryError as exc:
        raise ValueError("context-delivery parent path must be a directory") from exc
    except OSError as exc:
        raise ValueError("context-delivery directory is not accessible") from exc
    if stat.S_ISLNK(lst.st_mode) or not stat.S_ISDIR(lst.st_mode):
        raise ValueError("context-delivery path must be a directory")


def render_context_prune_markdown(payload: dict[str, Any]) -> str:
    if payload.get("ok") is False:
        lines = [
            "# LoopX Context-Delivery Prune",
            "",
            "- ok: `False`",
        ]
        if payload.get("reason"):
            lines.append(f"- reason: {payload['reason']}")
        if payload.get("error"):
            lines.append(f"- error: {payload['error']}")
        return "\n".join(lines)
    mode = payload.get("mode", "dry_run")
    before = payload.get("before") or {}
    after = payload.get("after") or before
    lines = [
        "# LoopX Context-Delivery Prune",
        "",
        f"- ok: `{payload.get('ok')}`",
        f"- mode: `{mode}`",
        f"- sweeps_executed: `{payload.get('sweeps_executed', 0)}`",
        f"- deleted: `{payload.get('deleted', 0)}`",
        f"- failed: `{payload.get('failed', 0)}`",
        f"- before_total_ephemeral_dirs: `{before.get('total_ephemeral_count', 0)}`"
        f" (top_level=`{before.get('top_level_ephemeral_count', 0)}`,"
        f" session_subdirs=`{before.get('session_ephemeral_count', 0)}`,"
        f" sessions=`{before.get('session_dir_count', 0)}`)",
        f"- after_total_ephemeral_dirs: `{after.get('total_ephemeral_count', 0)}`"
        f" (top_level=`{after.get('top_level_ephemeral_count', 0)}`,"
        f" session_subdirs=`{after.get('session_ephemeral_count', 0)}`)",
        f"- healthy: `{after.get('healthy')}`",
    ]
    action = after.get("recommended_action")
    if action:
        lines.append(f"- recommended_action: {action}")
    return "\n".join(lines)


def handle_context_prune_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
    print_payload: Callable[[dict[str, Any], str, Callable[[dict[str, Any]], str]], None],
) -> int:
    fmt = str(getattr(args, "subcommand_format", None) or getattr(args, "format", "markdown"))

    def _fail(reason: str) -> int:
        print_payload(
            {"ok": False, "reason": reason},
            fmt,
            render_context_prune_markdown,
        )
        return 1

    if bool(getattr(args, "dry_run", False)) and bool(getattr(args, "execute", False)):
        return _fail("choose either --dry-run or --execute for quota context-prune")

    min_age = getattr(args, "prune_min_age_seconds", None)
    effective_min_age = DEFAULT_MIN_AGE_SECONDS if min_age is None else float(min_age)
    keep_recent = getattr(args, "prune_keep_recent", None)
    effective_keep_recent = (
        DEFAULT_KEEP_RECENT_PER_PREFIX if keep_recent is None else int(keep_recent)
    )
    raw_max_sweeps = getattr(args, "prune_max_sweeps", None)
    max_sweeps = (
        DEFAULT_DRAIN_MAX_SWEEPS if raw_max_sweeps is None else int(raw_max_sweeps)
    )
    drain = bool(getattr(args, "drain", False))
    execute = bool(getattr(args, "execute", False))

    if (
        not math.isfinite(effective_min_age)
        or effective_min_age < 0
        or effective_keep_recent < 0
        or max_sweeps <= 0
    ):
        return _fail(
            "context-prune age/keep-recent must be finite and >= 0, and max-sweeps > 0"
        )

    try:
        if runtime_root_arg is not None:
            runtime_root = _validate_optional_directory(
                _expand_non_blank_path(runtime_root_arg, flag="--runtime-root"),
                flag="--runtime-root",
            ).resolve()
        else:
            validated_registry = _validate_registry_file_for_prune(registry_path)
            route = configured_runtime_route(
                registry_path=validated_registry, runtime_root_override=None
            )
            runtime_root = _validate_optional_directory(
                _expand_non_blank_path(
                    route["selected_runtime_root"], flag="--runtime-root"
                ),
                flag="--runtime-root",
            ).resolve()
        root = runtime_root / "context-delivery"
        _validate_context_delivery_dir(root)
    except ValueError as exc:
        return _fail(str(exc))
    except RuntimeError:
        return _fail("runtime root home directory could not be expanded")
    except OSError:
        return _fail("context-prune runtime root is not accessible")

    before = collect_context_delivery_storage_diagnostics(
        runtime_root,
        min_age_seconds=effective_min_age,
        keep_recent_per_prefix=effective_keep_recent,
    )
    if not execute:
        payload: dict[str, Any] = {
            "ok": True,
            "schema_version": "context_delivery_prune_report_v0",
            "mode": "dry_run",
            "drain": drain,
            "min_age_seconds": effective_min_age,
            "keep_recent_per_prefix": effective_keep_recent,
            "sweeps_executed": 0,
            "deleted": 0,
            "failed": 0,
            "before": before,
            "after": before,
        }
        print_payload(payload, fmt, render_context_prune_markdown)
        return 0

    sweep_limit = max_sweeps if drain else 1
    sweeps_executed = 0
    total_deleted = 0
    total_failed = 0
    last_skipped_reason: str | None = None

    uid = os.getuid() if os.name == "posix" and hasattr(os, "getuid") else None
    with effect_runtime_request_scope():
        for _ in range(sweep_limit):
            prev_prot_keys = set(load_protected_witness_cache(root, uid=uid))
            res = maybe_prune_context_delivery_root(
                root,
                runtime_root=runtime_root,
                min_age_seconds=effective_min_age,
                keep_recent_per_prefix=effective_keep_recent,
                max_delete_per_sweep=(
                    DRAIN_MAX_DELETE_PER_SWEEP if drain else DEFAULT_MAX_DELETE_PER_SWEEP
                ),
                max_inspect_per_sweep=DRAIN_MAX_INSPECT_PER_SWEEP if drain else None,
                max_inspect_bytes_per_sweep=(
                    DRAIN_MAX_INSPECT_BYTES_PER_SWEEP if drain else None
                ),
                max_ref_scan_bytes_per_sweep=(
                    DRAIN_MAX_REF_SCAN_BYTES_PER_SWEEP if drain else None
                ),
                min_sweep_interval_seconds=0.0,
            )
            if not res.swept:
                last_skipped_reason = res.skipped_reason
                break
            sweeps_executed += 1
            total_deleted += res.deleted
            total_failed += res.failed
            has_paused_ckpt = (root / ".retention-refscan.json").is_file()
            curr_prot_keys = set(load_protected_witness_cache(root, uid=uid))
            cache_progressed = bool(curr_prot_keys - prev_prot_keys)
            if not drain:
                break
            if res.deleted == 0 and not has_paused_ckpt and not cache_progressed:
                break

    after = collect_context_delivery_storage_diagnostics(
        runtime_root,
        min_age_seconds=effective_min_age,
        keep_recent_per_prefix=effective_keep_recent,
    )
    payload = {
        "ok": True,
        "schema_version": "context_delivery_prune_report_v0",
        "mode": "execute",
        "drain": drain,
        "min_age_seconds": effective_min_age,
        "keep_recent_per_prefix": effective_keep_recent,
        "sweeps_executed": sweeps_executed,
        "deleted": total_deleted,
        "failed": total_failed,
        "skipped_reason": last_skipped_reason,
        "before": before,
        "after": after,
    }
    print_payload(payload, fmt, render_context_prune_markdown)
    return 0
