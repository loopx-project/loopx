from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import stat
from typing import Callable


PrintPayload = Callable[[dict[str, object], str, Callable[[dict[str, object]], str]], None]
OutputFormat = Callable[[argparse.Namespace], str]

_MAX_REGISTRY_BYTES = 16 * 1024 * 1024


def _require_non_empty_text(value: object, *, flag: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{flag} must be a non-empty string")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError(f"{flag} must not contain control characters")
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{flag} must not be empty")
    return stripped


def _optional_non_empty_text(value: object, *, flag: str) -> str | None:
    if value is None:
        return None
    return _require_non_empty_text(value, flag=flag)


def _require_safe_goal_id(value: object) -> str:
    goal_id = _require_non_empty_text(value, flag="--goal-id")
    if goal_id in {".", ".."} or "/" in goal_id or "\\" in goal_id:
        raise ValueError("--goal-id must be a single path-safe identifier")
    return goal_id


def _validate_bounded_int(
    value: object,
    *,
    flag: str,
    min_value: int,
    max_value: int | None = None,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{flag} must be an integer")
    if value < min_value:
        raise ValueError(f"{flag} must be >= {min_value}")
    if max_value is not None and value > max_value:
        raise ValueError(f"{flag} must be <= {max_value}")
    return value


def _validate_existing_parent_dirs(path: Path, *, flag: str) -> None:
    for ancestor in reversed(path.parents):
        try:
            ancestor_lstat = os.lstat(ancestor)
        except FileNotFoundError:
            break
        except NotADirectoryError as exc:
            raise ValueError(f"{flag} parent must be a directory") from exc
        except OSError as exc:
            raise ValueError(f"{flag} parent is not accessible") from exc
        if stat.S_ISLNK(ancestor_lstat.st_mode):
            try:
                ancestor_stat = os.stat(ancestor)
            except FileNotFoundError as exc:
                raise ValueError(f"{flag} parent must not be a broken symlink") from exc
            except OSError as exc:
                raise ValueError(f"{flag} parent is not accessible") from exc
        else:
            ancestor_stat = ancestor_lstat
        if not stat.S_ISDIR(ancestor_stat.st_mode):
            raise ValueError(f"{flag} parent must be a directory")


def _require_non_empty_path_text(value: object, *, flag: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{flag} must be a non-empty string")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError(f"{flag} must not contain control characters")
    if not value.strip():
        raise ValueError(f"{flag} must not be empty")
    return value


def _validate_registry_file_path(
    registry_path: Path,
    *,
    flag: str = "--registry",
    raw_value: object = None,
) -> Path:
    if raw_value is not None:
        raw_text = _require_non_empty_path_text(raw_value, flag=flag)
        candidate = Path(raw_text)
    else:
        candidate = registry_path
    try:
        resolved = candidate.expanduser()
    except RuntimeError as exc:
        raise ValueError(f"{flag} contains an unresolvable user home directory") from exc
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in str(resolved)):
        raise ValueError(f"{flag} must not contain control characters")
    _validate_existing_parent_dirs(resolved, flag=flag)
    try:
        lstat_info = os.lstat(resolved)
    except FileNotFoundError as exc:
        raise ValueError(f"{flag} file does not exist") from exc
    except NotADirectoryError as exc:
        raise ValueError(f"{flag} parent must be a directory") from exc
    except OSError as exc:
        raise ValueError(f"{flag} is not accessible") from exc
    if stat.S_ISLNK(lstat_info.st_mode):
        try:
            stat_info = os.stat(resolved)
        except FileNotFoundError as exc:
            raise ValueError(f"{flag} must not be a broken symlink") from exc
        except OSError as exc:
            raise ValueError(f"{flag} is not accessible") from exc
    else:
        stat_info = lstat_info
    if stat.S_ISDIR(stat_info.st_mode):
        raise ValueError(f"{flag} must reference a regular file, not a directory")
    if not stat.S_ISREG(stat_info.st_mode):
        raise ValueError(f"{flag} must reference a regular file")
    if stat_info.st_size > _MAX_REGISTRY_BYTES:
        raise ValueError(f"{flag} exceeds maximum size limit")
    open_flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(resolved, open_flags)
    except OSError as exc:
        raise ValueError(f"{flag} is not readable") from exc
    try:
        fd_stat = os.fstat(fd)
        if not stat.S_ISREG(fd_stat.st_mode):
            raise ValueError(f"{flag} must reference a regular file")
        if fd_stat.st_size > _MAX_REGISTRY_BYTES:
            raise ValueError(f"{flag} exceeds maximum size limit")
    finally:
        os.close(fd)
    return resolved


def _validate_runtime_root_dir(
    raw_value: object,
    *,
    flag: str = "--runtime-root",
) -> Path:
    raw_text = _require_non_empty_path_text(raw_value, flag=flag)
    try:
        resolved = Path(raw_text).expanduser()
    except RuntimeError as exc:
        raise ValueError(f"{flag} contains an unresolvable user home directory") from exc
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in str(resolved)):
        raise ValueError(f"{flag} must not contain control characters")
    _validate_existing_parent_dirs(resolved, flag=flag)
    try:
        lstat_info = os.lstat(resolved)
    except FileNotFoundError:
        return resolved
    except NotADirectoryError as exc:
        raise ValueError(f"{flag} parent must be a directory") from exc
    except OSError as exc:
        raise ValueError(f"{flag} is not accessible") from exc
    if stat.S_ISLNK(lstat_info.st_mode):
        try:
            stat_info = os.stat(resolved)
        except FileNotFoundError as exc:
            raise ValueError(f"{flag} must not be a broken symlink") from exc
        except OSError as exc:
            raise ValueError(f"{flag} is not accessible") from exc
    else:
        stat_info = lstat_info
    if not stat.S_ISDIR(stat_info.st_mode):
        raise ValueError(f"{flag} must reference a directory")
    return resolved


def _public_safe_error(exc: Exception) -> str:
    if isinstance(exc, RuntimeError) and "home directory" in str(exc).lower():
        return "path contains an unresolvable user home directory"
    if isinstance(exc, FileNotFoundError):
        return "required explore file does not exist"
    if isinstance(exc, PermissionError):
        return "permission denied while reading explore turn context"
    if isinstance(exc, IsADirectoryError):
        return "expected a regular file, not a directory"
    if isinstance(exc, NotADirectoryError):
        return "expected a directory path"
    if isinstance(exc, OSError):
        return "filesystem error while reading explore turn context"
    return str(exc)


def register_explore_turn_context(
    subcommands: argparse._SubParsersAction[argparse.ArgumentParser],
    add_subcommand_format: Callable[[argparse.ArgumentParser], None],
) -> None:
    context = subcommands.add_parser(
        "turn-context", help="Read bounded enabled Explore evidence and planning guidance for an agent turn."
    )
    add_subcommand_format(context)
    context.add_argument("--goal-id", required=True)
    context.add_argument("--agent-id", required=True)
    context.add_argument("--todo-id", help="Prioritize this current task's explicit question links; does not select or claim work.")
    context.add_argument("--result-limit", type=int, default=3, help="Evidence details and measurement groups per page (1..20); default 3.")
    context.add_argument("--result-offset", type=int, default=0, help="Continue using the previous page's result_revision.")
    context.add_argument("--result-node", help="Read evidence for one question node.")
    context.add_argument("--result-revision", help="Evidence revision returned by the previous page; rejects changed evidence.")


def render_explore_turn_context_markdown(payload: dict[str, object]) -> str:
    if "graph_enabled" in payload and "harness_enabled" in payload:
        return "# Explore Harness turn context\n\n```json\n" + json.dumps(payload, ensure_ascii=False, indent=2) + "\n```\n"
    return f"# LoopX Explore\n\n- ok: `{payload.get('ok')}`\n- error: `{payload.get('error')}`\n"


def handle_explore_turn_context(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
    print_payload: PrintPayload,
    output_format: OutputFormat,
) -> int:
    from ..capabilities.explore.turn_context import explore_turn_context
    from ..control_plane.runtime.runtime_projection_route import (
        compact_goal_source_runtime_route,
        resolve_goal_source_runtime_route,
    )

    fmt = output_format(args)
    try:
        goal_id = _require_safe_goal_id(getattr(args, "goal_id", None))
        agent_id = _require_non_empty_text(getattr(args, "agent_id", None), flag="--agent-id")
        todo_id = _optional_non_empty_text(getattr(args, "todo_id", None), flag="--todo-id")
        result_node = _optional_non_empty_text(getattr(args, "result_node", None), flag="--result-node")
        result_revision = _optional_non_empty_text(
            getattr(args, "result_revision", None),
            flag="--result-revision",
        )
        result_limit = _validate_bounded_int(
            getattr(args, "result_limit", 3),
            flag="--result-limit",
            min_value=1,
            max_value=20,
        )
        result_offset = _validate_bounded_int(
            getattr(args, "result_offset", 0),
            flag="--result-offset",
            min_value=0,
        )
        validated_registry = _validate_registry_file_path(
            registry_path,
            flag="--registry",
            raw_value=getattr(args, "registry", None),
        )
        validated_runtime_override = (
            str(_validate_runtime_root_dir(runtime_root_arg, flag="--runtime-root"))
            if runtime_root_arg is not None
            else None
        )
        route = resolve_goal_source_runtime_route(
            registry_path=validated_registry,
            goal_id=goal_id,
            runtime_root_override=validated_runtime_override,
        )
        source_registry = _validate_registry_file_path(
            Path(str(route["source_registry"])),
            flag="source registry",
        )
        source_runtime_root = _validate_runtime_root_dir(
            str(route["source_runtime_root"]),
            flag="source runtime root",
        )
        payload = explore_turn_context(
            registry_path=source_registry,
            runtime_root=source_runtime_root,
            goal_id=goal_id,
            agent_id=agent_id,
            todo_id=todo_id,
            result_limit=result_limit,
            result_offset=result_offset,
            result_node=result_node,
            result_revision=result_revision,
        )
        payload["source_runtime_route"] = compact_goal_source_runtime_route(route)
    except Exception as exc:
        payload = {
            "ok": False,
            "schema_version": "loopx_explore_error_v0",
            "error": _public_safe_error(exc),
        }
    print_payload(payload, fmt, render_explore_turn_context_markdown)
    return 0 if payload.get("ok") else 1
