from __future__ import annotations

from collections.abc import Mapping, Sequence
import errno
import os
from pathlib import Path
from typing import Any


WRITE_DENIED_ERRNOS = {errno.EACCES, errno.EPERM, errno.EROFS}


def is_write_denied_error(exc: BaseException) -> bool:
    if isinstance(exc, PermissionError):
        return True
    return isinstance(exc, OSError) and getattr(exc, "errno", None) in WRITE_DENIED_ERRNOS


def probe_registry_write_path(path: Path, *, create_parent: bool = True) -> dict[str, Any]:
    path = path.expanduser()
    parent = path.parent
    probe_target = path.with_name(f".{path.name}.{os.getpid()}.write-probe")
    probe_temp = path.with_name(f".{path.name}.{os.getpid()}.write-probe.tmp")
    cleanup_paths = (probe_temp, probe_target)
    try:
        if create_parent:
            parent.mkdir(parents=True, exist_ok=True)
        elif not parent.exists():
            raise FileNotFoundError(f"registry parent directory does not exist: {parent}")
        probe_temp.write_text("loopx registry write probe\n", encoding="utf-8")
        probe_temp.replace(probe_target)
        probe_target.unlink()
        return {
            "schema_version": "loopx_registry_writability_v0",
            "ok": True,
            "path": str(path),
            "parent": str(parent),
            "create_parent": create_parent,
            "probe": str(probe_target),
        }
    except OSError as exc:
        return {
            "schema_version": "loopx_registry_writability_v0",
            "ok": False,
            "path": str(path),
            "parent": str(parent),
            "create_parent": create_parent,
            "probe": str(probe_target),
            "error_kind": "registry_write_denied" if is_write_denied_error(exc) else "registry_write_probe_failed",
            "errno": getattr(exc, "errno", None),
            "error": str(exc),
            "requires_host_permission": is_write_denied_error(exc),
            "recommended_action": (
                f"Grant write access to `{path}` and `{parent}`, then rerun the LoopX command. "
                "If this is a sandboxed host, re-run from a thread or shell that can write the "
                "shared LoopX runtime root."
            ),
        }
    finally:
        for candidate in cleanup_paths:
            try:
                if candidate.exists():
                    candidate.unlink()
            except OSError:
                pass


def global_write_denied_payload(
    *,
    registry_path: Path,
    global_path: Path,
    runtime_root: Path,
    dry_run: bool,
    goals: Sequence[Mapping[str, object]],
    merged_goals: Sequence[object],
    actions: Sequence[str],
    attempted_goal_ids: Sequence[str],
    route_collisions: Sequence[Mapping[str, object]],
    allow_route_replacement: bool,
    backup_path: str | None,
    synced_at: str,
    exc: BaseException,
    writability: Mapping[str, object] | None = None,
) -> dict[str, object]:
    writability_dict = dict(writability) if writability else {}
    return {
        "ok": False,
        "dry_run": dry_run,
        "skipped": False,
        "registry": str(registry_path),
        "global_registry": str(global_path),
        "runtime_root": str(runtime_root),
        "source_goal_count": len(goals),
        "global_goal_count": len(merged_goals),
        "synced_goal_ids": [],
        "attempted_goal_ids": list(attempted_goal_ids),
        "actions": list(actions),
        "route_collisions": [dict(collision) for collision in route_collisions],
        "route_replacement_allowed": allow_route_replacement,
        "backup_path": backup_path,
        "updated_at": synced_at,
        "wrote": False,
        "write_denied": True,
        "error_kind": "global_registry_write_denied",
        "errno": getattr(exc, "errno", None),
        "error": str(exc),
        "project_registry_usable": True,
        "fallback_registry": str(registry_path),
        "global_registry_writability": writability_dict,
        "requires_global_registry_repair": True,
        "requires_host_permission": bool(
            writability_dict.get("requires_host_permission") or is_write_denied_error(exc)
        ),
        "recommended_action": (
            f"Fix write access for `{global_path}` and rerun `loopx sync-global` "
            f"from `{registry_path}`. Project-local state is still available through "
            f"`loopx --registry {registry_path} ...`, but shared status/quota is not healthy "
            "until the global registry can be written."
        ),
    }
