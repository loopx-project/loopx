"""Multi-session Antigravity ``hooks.json`` merge and thread-persistence sync helpers."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shlex
import stat
from typing import cast

from . import (
    ANTIGRAVITY_CONVERSATION_ID_ENV,
    _HOST_RUNTIME_MODULE,
    _LEGACY_HOST_RUNTIME_MODULE,
    build_antigravity_hooks_template,
)
from .launchd_watchdog import (
    DEFAULT_LAUNCHD_INTERVAL_SECONDS,
    DEFAULT_LONG_IDLE_SECONDS,
    MIN_STALL_COOLDOWN_SECONDS,
    install_launchd,
)
from ..slash_command_config_io import read_json_marker_section, write_json_atomic

_PLACEHOLDER_CONVERSATION_ID = "<native-conversation-id>"
MAX_HOOKS_JSON_BYTES = 2 * 1024 * 1024
_MANAGED_RUNTIME_MARKERS = (
    _HOST_RUNTIME_MODULE,
    _LEGACY_HOST_RUNTIME_MODULE,
    "loopx-agy-host-runtime",
)


def _expand_non_empty_path(value: object, *, label: str) -> Path:
    if not isinstance(value, (str, Path)):
        raise ValueError(f"{label} must be a non-empty path")
    raw = os.fspath(value)
    if not raw.strip() or "\x00" in raw:
        raise ValueError(f"{label} must be a non-empty path")
    try:
        return Path(raw).expanduser()
    except RuntimeError as exc:
        raise ValueError(f"{label} home directory could not be expanded") from exc


def _validate_directory_target(value: object, *, label: str) -> str:
    expanded = _expand_non_empty_path(value, label=label)
    try:
        expanded.lstat()
    except FileNotFoundError:
        pass
    except NotADirectoryError as exc:
        raise ValueError(f"{label} parent path must be a directory") from exc
    except OSError as exc:
        raise ValueError(f"{label} path is not accessible") from exc
    else:
        if expanded.is_symlink() and not expanded.exists():
            raise ValueError(f"{label} must not be a broken symlink")
        if not expanded.is_dir():
            raise ValueError(f"{label} must be a directory")
    ancestor = expanded.parent
    while True:
        try:
            ancestor.lstat()
        except FileNotFoundError:
            parent = ancestor.parent
            if parent == ancestor:
                break
            ancestor = parent
            continue
        except OSError as exc:
            raise ValueError(f"{label} parent path is not accessible") from exc
        if ancestor.is_symlink() and not ancestor.exists():
            raise ValueError(f"{label} parent path must not be a broken symlink")
        if not ancestor.is_dir():
            raise ValueError(f"{label} parent path must be a directory")
        break
    return str(expanded)


def validate_antigravity_thread_binding_args(
    args: argparse.Namespace,
    *,
    with_hooks: bool,
    with_watchdog: bool,
) -> dict[str, str | None]:
    """Fail closed on orphan, blank, unexpandable, or out-of-range AGY bind/unbind flags."""
    raw_agy_home = getattr(args, "agy_home", None)
    raw_cli_bin = getattr(args, "cli_bin", None)
    raw_launch_agents = getattr(args, "launch_agents_dir", None)
    raw_state_dir = getattr(args, "watchdog_state_dir", None)
    raw_interval = getattr(args, "watchdog_interval_seconds", None)
    raw_long_idle = getattr(args, "watchdog_long_idle_seconds", None)
    raw_cooldown = getattr(args, "watchdog_cooldown_seconds", None)
    no_load = bool(getattr(args, "no_load", False))

    if not with_hooks and raw_agy_home is not None:
        raise ValueError("--agy-home requires --with-agy-hooks")
    if not with_watchdog:
        for value, flag in (
            (raw_launch_agents, "--launch-agents-dir"),
            (raw_state_dir, "--watchdog-state-dir"),
            (raw_interval, "--watchdog-interval-seconds"),
            (raw_long_idle, "--watchdog-long-idle-seconds"),
            (raw_cooldown, "--watchdog-cooldown-seconds"),
        ):
            if value is not None:
                raise ValueError(f"{flag} requires --with-agy-watchdog")
        if no_load:
            raise ValueError("--no-load requires --with-agy-watchdog")
    if not (with_hooks or with_watchdog) and raw_cli_bin is not None:
        raise ValueError("--cli-bin requires --with-agy-hooks or --with-agy-watchdog")

    validated_cli_bin: str | None = None
    if raw_cli_bin is not None:
        if not isinstance(raw_cli_bin, str) or not raw_cli_bin.strip() or "\x00" in raw_cli_bin:
            raise ValueError("--cli-bin must be a non-empty executable name or path")
        validated_cli_bin = (
            str(_expand_non_empty_path(raw_cli_bin, label="--cli-bin"))
            if raw_cli_bin.startswith("~")
            else raw_cli_bin
        )

    validated_agy_home = (
        _validate_directory_target(raw_agy_home, label="--agy-home")
        if with_hooks and raw_agy_home is not None
        else None
    )
    validated_launch_agents = (
        _validate_directory_target(raw_launch_agents, label="--launch-agents-dir")
        if with_watchdog and raw_launch_agents is not None
        else None
    )
    validated_state_dir = (
        _validate_directory_target(raw_state_dir, label="--watchdog-state-dir")
        if with_watchdog and raw_state_dir is not None
        else None
    )
    if with_watchdog:
        for value, flag in (
            (raw_interval, "--watchdog-interval-seconds"),
            (raw_long_idle, "--watchdog-long-idle-seconds"),
            (raw_cooldown, "--watchdog-cooldown-seconds"),
        ):
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or value <= 0
            ):
                raise ValueError(f"{flag} must be a positive integer")

    return {
        "agy_home": validated_agy_home,
        "cli_bin": validated_cli_bin,
        "launch_agents_dir": validated_launch_agents,
        "watchdog_state_dir": validated_state_dir,
    }


def _read_bounded_hooks_json(config_path: Path) -> dict[str, object] | None:
    try:
        config_path.lstat()
    except FileNotFoundError:
        return {}
    except OSError:
        return None
    try:
        st = config_path.stat()
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_HOOKS_JSON_BYTES:
        return None
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(config_path, flags)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            raw_bytes = handle.read(MAX_HOOKS_JSON_BYTES + 1)
    except OSError:
        return None
    finally:
        if fd >= 0:
            os.close(fd)
    if len(raw_bytes) > MAX_HOOKS_JSON_BYTES:
        return None
    try:
        text = raw_bytes.decode("utf-8-sig")
        raw_obj: object = json.loads(text) if text.strip() else {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(raw_obj, dict):
        return None
    return cast(dict[str, object], raw_obj)


def extract_stop_hook_conversation_id(command: str) -> str | None:
    """Return the bound conversation ID for a LoopX Antigravity ``stop-hook`` command."""
    if not isinstance(command, str) or not command.strip():
        return None
    try:
        tokens = shlex.split(command)
    except ValueError:
        return None
    if "stop-hook" not in tokens:
        return None
    if not any(
        marker in token for token in tokens for marker in _MANAGED_RUNTIME_MARKERS
    ):
        return None
    for idx, token in enumerate(tokens):
        if token == "--conversation-id" and idx + 1 < len(tokens):
            value = tokens[idx + 1].strip()
            return value or None
        if token.startswith("--conversation-id="):
            value = token.split("=", 1)[1].strip()
            return value or None
    return None


def is_loopx_managed_hooks_entry(entry: object) -> bool:
    """Return True when ``entry`` strictly matches LoopX's Antigravity ``Stop`` schema."""
    if not isinstance(entry, dict):
        return False
    entry_dict = cast(dict[str, object], entry)
    if not set(entry_dict.keys()).issubset({"enabled", "Stop"}):
        return False
    enabled_obj = entry_dict.get("enabled")
    if enabled_obj is not None and not isinstance(enabled_obj, bool):
        return False
    stop_obj = entry_dict.get("Stop")
    if not isinstance(stop_obj, list) or not stop_obj:
        return False
    for hook in stop_obj:
        if not isinstance(hook, dict):
            return False
        hook_dict = cast(dict[str, object], hook)
        if hook_dict.get("type") != "command":
            return False
        cmd_obj = hook_dict.get("command")
        if not isinstance(cmd_obj, str):
            return False
        if extract_stop_hook_conversation_id(cmd_obj) is None:
            return False
    return True


def _stop_hook_entries(entry: object) -> list[dict[str, object]] | None:
    if not is_loopx_managed_hooks_entry(entry):
        return None
    stop_obj = cast(list[object], cast(dict[str, object], entry)["Stop"])
    return [cast(dict[str, object], dict(cast(dict[str, object], item))) for item in stop_obj]


def _has_real_bound_hook(hooks: list[dict[str, object]]) -> bool:
    for hook in hooks:
        cid = extract_stop_hook_conversation_id(str(hook.get("command", "")))
        if cid is not None and cid != _PLACEHOLDER_CONVERSATION_ID:
            return True
    return False


def _merge_stop_hooks(
    *,
    existing_hooks: list[dict[str, object]],
    candidate_entry: dict[str, object],
    target_conversation_id: str | None,
) -> dict[str, object]:
    candidate_stop = cast(list[dict[str, object]], candidate_entry["Stop"])
    if not candidate_stop:
        return candidate_entry
    new_hook = candidate_stop[0]
    if not target_conversation_id:
        if _has_real_bound_hook(existing_hooks):
            return {"enabled": True, "Stop": existing_hooks}
        return candidate_entry

    merged_hooks: list[dict[str, object]] = []
    replaced = False
    for hook in existing_hooks:
        cid = extract_stop_hook_conversation_id(str(hook.get("command", "")))
        if cid == _PLACEHOLDER_CONVERSATION_ID:
            continue
        if cid == target_conversation_id:
            if not replaced:
                merged_hooks.append(new_hook)
                replaced = True
            continue
        merged_hooks.append(hook)
    if not replaced:
        merged_hooks.append(new_hook)
    return {"enabled": True, "Stop": merged_hooks}


def _retire_conversation_hook(
    *,
    existing_hooks: list[dict[str, object]],
    conversation_id: str,
) -> tuple[bool, dict[str, object] | None]:
    remaining: list[dict[str, object]] = []
    matched = False
    for hook in existing_hooks:
        cid = extract_stop_hook_conversation_id(str(hook.get("command", "")))
        if cid == conversation_id:
            matched = True
            continue
        remaining.append(hook)
    if not matched:
        return False, None
    if not remaining:
        return True, None
    return True, {"enabled": _has_real_bound_hook(remaining), "Stop": remaining}


def _write_hooks_and_marker(
    *,
    config_path: Path,
    marker_path: Path,
    marker_schema_version: str,
    raw: dict[str, object],
    merged_entry: dict[str, object] | None,
    entry_key: str,
    legacy_owned: bool,
    legacy_container: dict[str, object] | None,
    legacy_container_key: str | None,
) -> None:
    if legacy_owned and legacy_container is not None:
        legacy_container.pop(entry_key, None)
        if not legacy_container and legacy_container_key is not None:
            raw.pop(legacy_container_key, None)
    if merged_entry is None:
        raw.pop(entry_key, None)
        write_json_atomic(config_path, raw)
        marker_path.unlink(missing_ok=True)
        return
    raw[entry_key] = merged_entry
    write_json_atomic(config_path, raw)
    write_json_atomic(
        marker_path,
        {
            "schema_version": marker_schema_version,
            "hooks": {entry_key: merged_entry},
        },
    )


def merge_antigravity_hooks_json(
    *,
    config_path: Path,
    marker_path: Path,
    marker_schema_version: str,
    entry_key: str = "loopx",
    cli_bin: str = "loopx",
    uninstall: bool,
    execute: bool,
    goal_id: str | None = None,
    agent_id: str | None = None,
    runtime_root: str | None = None,
    conversation_id: str | None = None,
    registry: str | None = None,
    resolve_local_executable: bool = True,
) -> str:
    """Upsert or retire one LoopX ``Stop`` recovery hook without clobbering siblings.

    Preserves unrelated top-level hooks, upgrades legacy ``loopx.agy_goal_mode``
    hooks on matching ``conversation_id``, leaves custom user-authored ``loopx``
    configs untouched (fail-closed ``skipped_user_owned_hooks_entry``), and keeps
    dry-run strictly read-only.
    """
    raw = _read_bounded_hooks_json(config_path)
    if raw is None:
        return "blocked_invalid_antigravity_hooks_json"

    recorded = read_json_marker_section(marker_path, "hooks").get(entry_key)
    existing = raw.get(entry_key)
    legacy_container: dict[str, object] | None = None
    legacy_owned = False
    raw_legacy = raw.get("hooks")
    if isinstance(raw_legacy, dict):
        legacy_container = cast(dict[str, object], raw_legacy)
        legacy_entry = legacy_container.get(entry_key)
        legacy_owned = (
            existing is None and legacy_entry is not None and legacy_entry == recorded
        )
        if legacy_owned:
            existing = legacy_entry
        elif existing is None and legacy_entry is not None:
            return "skipped_user_owned_hooks_entry"

    editable = existing is not None and (
        existing == recorded or (not legacy_owned and is_loopx_managed_hooks_entry(existing))
    )
    if execute and recorded is not None and not editable:
        marker_path.unlink(missing_ok=True)

    if uninstall:
        if existing is None:
            return "absent"
        if not editable:
            return "skipped_user_owned_hooks_entry"
        existing_hooks = None if legacy_owned else _stop_hook_entries(existing)
        updated_entry: dict[str, object] | None = None
        if conversation_id and existing_hooks is not None:
            matched, updated_entry = _retire_conversation_hook(
                existing_hooks=existing_hooks,
                conversation_id=conversation_id,
            )
            if not matched:
                return "absent"
        if not execute:
            return "would_retire"
        _write_hooks_and_marker(
            config_path=config_path,
            marker_path=marker_path,
            marker_schema_version=marker_schema_version,
            raw=raw,
            merged_entry=updated_entry,
            entry_key=entry_key,
            legacy_owned=legacy_owned,
            legacy_container=legacy_container,
            legacy_container_key="hooks",
        )
        return "retired"

    if existing is not None and not editable:
        return "skipped_user_owned_hooks_entry"

    candidate_entry = cast(
        dict[str, object],
        build_antigravity_hooks_template(
            cli_bin=cli_bin,
            goal_id=goal_id,
            agent_id=agent_id,
            runtime_root=runtime_root,
            conversation_id=conversation_id,
            registry=registry,
            resolve_local_executable=resolve_local_executable,
        )[entry_key],
    )
    target_cid = conversation_id or os.environ.get(ANTIGRAVITY_CONVERSATION_ID_ENV)
    existing_hooks = None if legacy_owned else _stop_hook_entries(existing)
    if existing_hooks is not None:
        merged_entry = _merge_stop_hooks(
            existing_hooks=existing_hooks,
            candidate_entry=candidate_entry,
            target_conversation_id=target_cid,
        )
    else:
        merged_entry = candidate_entry

    if existing == merged_entry and not legacy_owned:
        if execute and recorded != merged_entry:
            write_json_atomic(
                marker_path,
                {
                    "schema_version": marker_schema_version,
                    "hooks": {entry_key: merged_entry},
                },
            )
        return "unchanged"
    if not execute:
        return "would_write"
    _write_hooks_and_marker(
        config_path=config_path,
        marker_path=marker_path,
        marker_schema_version=marker_schema_version,
        raw=raw,
        merged_entry=merged_entry,
        entry_key=entry_key,
        legacy_owned=legacy_owned,
        legacy_container=legacy_container,
        legacy_container_key="hooks",
    )
    return "written"


def sync_antigravity_thread_binding(
    *,
    args: argparse.Namespace,
    payload: dict[str, object],
    source_path: Path,
    runtime_root: str,
    with_hooks: bool,
    with_watchdog: bool,
    uninstall: bool,
    validated_options: dict[str, str | None] | None = None,
) -> None:
    """Apply optional Antigravity ``hooks.json`` and ``launchd`` watchdog updates for bind/unbind."""
    options = (
        validated_options
        if validated_options is not None
        else validate_antigravity_thread_binding_args(
            args, with_hooks=with_hooks, with_watchdog=with_watchdog
        )
    )
    cli_bin = (
        options.get("cli_bin")
        or getattr(args, "control_cli_bin", None)
        or "loopx"
    )
    execute = bool(getattr(args, "execute", False) and payload.get("ok"))
    if with_hooks:
        from ...slash_command_install import sync_antigravity_hooks

        hooks_result = sync_antigravity_hooks(
            cli_bin=cli_bin,
            agy_home=options.get("agy_home"),
            uninstall=uninstall,
            execute=execute,
            goal_id=args.goal_id,
            agent_id=args.agent_id,
            runtime_root=runtime_root,
            conversation_id=args.thread_id,
            registry=str(source_path),
        )
        payload["antigravity_hooks"] = hooks_result
        if hooks_result["status"].startswith(("blocked_", "skipped_")):
            payload["ok"] = False
            payload["error_kind"] = hooks_result["status"]

    if with_watchdog:
        interval = getattr(args, "watchdog_interval_seconds", None)
        long_idle = getattr(args, "watchdog_long_idle_seconds", None)
        cooldown = getattr(args, "watchdog_cooldown_seconds", None)
        watchdog_args = argparse.Namespace(
            cli_bin=cli_bin,
            goal_id=args.goal_id,
            agent_id=args.agent_id,
            conversation_id=args.thread_id,
            registry=str(source_path),
            runtime_root=runtime_root,
            state_dir=options.get("watchdog_state_dir"),
            log_dir=None,
            label=None,
            launch_agents_dir=options.get("launch_agents_dir"),
            interval_seconds=(
                DEFAULT_LAUNCHD_INTERVAL_SECONDS if interval is None else int(interval)
            ),
            long_idle_seconds=(
                DEFAULT_LONG_IDLE_SECONDS if long_idle is None else int(long_idle)
            ),
            cooldown_seconds=(
                MIN_STALL_COOLDOWN_SECONDS if cooldown is None else int(cooldown)
            ),
            execute=bool(execute and payload.get("ok")),
            uninstall=uninstall,
            no_load=bool(getattr(args, "no_load", False)),
        )
        watchdog_result = install_launchd(watchdog_args)
        payload["antigravity_watchdog"] = watchdog_result
        if watchdog_result.get("ok") is not True:
            payload["ok"] = False
            payload["error_kind"] = str(
                watchdog_result.get("error_kind") or "antigravity_watchdog_failed"
            )
