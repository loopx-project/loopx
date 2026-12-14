"""CLI transport for the optional Workbench's TypeScript lifecycle owner."""
from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from typing import Any

from ..control_plane.runtime.node_probe import NODE_BIN_ENV_VAR, node_typescript_flags, probe_node
from ..paths import global_registry_path


def _stat_symlink_or_entry(
    path: Path, *, broken_message: str, access_message: str
) -> os.stat_result | None:
    try:
        lstat_info = path.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ValueError(access_message) from exc
    if not stat.S_ISLNK(lstat_info.st_mode):
        return lstat_info
    try:
        return path.stat()
    except OSError as exc:
        raise ValueError(broken_message) from exc


def _expand_non_empty_path(raw_value: object, *, flag: str) -> Path:
    if not isinstance(raw_value, str) or not raw_value.strip():
        raise ValueError(f"{flag} must be a non-empty path")
    if "\x00" in raw_value or "\n" in raw_value or "\r" in raw_value:
        raise ValueError(f"{flag} must not contain control characters")
    try:
        return Path(raw_value).expanduser()
    except RuntimeError as exc:
        raise ValueError(f"{flag} home directory could not be resolved") from exc


def _validate_ancestors(path: Path, *, flag: str) -> None:
    for parent in path.parents:
        parent_stat = _stat_symlink_or_entry(
            parent,
            broken_message=f"{flag} parent path must not be a broken symlink",
            access_message=f"{flag} parent path is not accessible",
        )
        if parent_stat is not None and not stat.S_ISDIR(parent_stat.st_mode):
            raise ValueError(f"{flag} parent path must be a directory")


def _validate_directory_path(raw_value: object, *, flag: str) -> Path:
    expanded = _expand_non_empty_path(raw_value, flag=flag)
    _validate_ancestors(expanded, flag=flag)
    target_stat = _stat_symlink_or_entry(
        expanded,
        broken_message=f"{flag} must not be a broken symlink",
        access_message=f"{flag} is not accessible",
    )
    if target_stat is not None and not stat.S_ISDIR(target_stat.st_mode):
        raise ValueError(f"{flag} must be a directory")
    return expanded


def _validate_file_path(raw_value: object, *, flag: str) -> Path:
    expanded = _expand_non_empty_path(raw_value, flag=flag)
    _validate_ancestors(expanded, flag=flag)
    target_stat = _stat_symlink_or_entry(
        expanded,
        broken_message=f"{flag} must not be a broken symlink",
        access_message=f"{flag} is not accessible",
    )
    if target_stat is not None:
        if stat.S_ISDIR(target_stat.st_mode):
            raise ValueError(f"{flag} must be a regular file, not a directory")
        if not stat.S_ISREG(target_stat.st_mode):
            raise ValueError(f"{flag} must be a regular file")
    return expanded


def _validate_port(value: object, *, flag: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not (1 <= value <= 65535):
        raise ValueError(f"{flag} must be an integer between 1 and 65535")
    return value


def _workdir_path(value: str) -> str:
    try:
        expanded = _validate_directory_path(value, flag="--workdir")
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc
    return str(expanded.resolve())


def register_workbench_command(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    add_format: Callable[[argparse.ArgumentParser], None],
) -> None:
    parser = subparsers.add_parser("workbench", help="Start, inspect or stop the optional LoopX Workbench.")
    actions = parser.add_subparsers(dest="workbench_action", required=True)
    for action in ("start", "status", "stop"):
        child = actions.add_parser(action)
        child.add_argument("--state-dir", help="Reuse a Workbench state directory (or WORKBENCH_STATE_DIR).")
        if action == "start":
            child.add_argument("--autostart", action="store_true", help="Enable current-user login startup and failure recovery (macOS/Linux).")
            child.add_argument("--workbench-dir", help="Built apps/workbench directory (or LOOPX_WORKBENCH_DIR).")
            child.add_argument("--workdir", action="append", help="Allow this project directory. Repeat for multiple roots. Saved across restarts.")
            child.add_argument("--registry", dest="workbench_registry", help="Use this local Goal registry across restarts.")
            child.add_argument("--env-file", help="Existing Workbench .env; defaults to STATE/.env.")
            child.add_argument("--port", type=int, help="HTTP port on first start (default: WORKBENCH_PORT or 8796).")
            child.add_argument("--with-core", action="store_true", help="Ensure a loopback LoopX Core is running (managed under this state dir if started here).")
            child.add_argument("--core-port", type=int, help="LoopX Core HTTP port when --with-core is used (default: 8767).")
        if action == "stop":
            child.add_argument("--disable-autostart", action="store_true", help="Stop and remove this instance's login-start registration; keep its data.")
            child.add_argument("--force", action="store_true", help="Also interrupt running agent turns.")
        add_format(child)


def render_workbench(payload: Mapping[str, Any]) -> str:
    lines = [f"LoopX Workbench: {payload.get('state', 'unavailable')}"]
    for field in ("url", "access_url", "state_dir", "data_dir", "log", "error", "next_action"):
        if payload.get(field):
            lines.append(f"{field}: {payload[field]}")
    core = payload.get("core")
    if isinstance(core, Mapping):
        ownership = " (managed)" if core.get("managed") else ""
        lines.append(f"Core: {'reachable' if core['reachable'] else 'unavailable (Goal features need Core)'}{ownership} — {core['url']}")
    auto = payload.get("autostart")
    if isinstance(auto, Mapping):
        state = "unknown" if auto.get("enabled") is None else "enabled" if auto["enabled"] else "disabled"
        lines.append(f"Login autostart: {state}" + (f" ({auto['manager']})" if auto.get("manager") else ""))
        if auto.get("error"):
            lines.append(f"Autostart: {auto['error']}")
    if payload.get("access_url"):
        lines.append("The login link is private; do not share it in public logs.")
    return "\n".join(lines)


def _build_request(
    args: argparse.Namespace,
    *,
    root: Path,
    explicit_registry: str | Path | None,
) -> dict[str, Any]:
    raw_state_dir = getattr(args, "state_dir", None)
    state_dir = (
        str(_validate_directory_path(raw_state_dir, flag="--state-dir"))
        if raw_state_dir is not None
        else None
    )
    raw_runtime_root = getattr(args, "runtime_root", None)
    validated_runtime_root = (
        _validate_directory_path(raw_runtime_root, flag="--runtime-root")
        if raw_runtime_root is not None
        else None
    )
    raw_workbench_registry = getattr(args, "workbench_registry", None)
    if raw_workbench_registry is not None and str(raw_workbench_registry) != "@host-global":
        if not isinstance(raw_workbench_registry, str) or not raw_workbench_registry.strip():
            raise ValueError("--registry must be a non-empty path")
    if explicit_registry is not None and str(explicit_registry) != "@host-global":
        if not str(explicit_registry).strip():
            raise ValueError("--registry must be a non-empty path")

    selected = raw_workbench_registry if raw_workbench_registry is not None else explicit_registry
    global_registry: Path | None = None
    if args.workbench_action == "start":
        if validated_runtime_root is not None or str(selected) == "@host-global":
            global_registry = global_registry_path(validated_runtime_root)
        elif selected is None:
            try:
                global_registry = global_registry_path(None)
            except ValueError:
                # Dual default registries exist; let workbench.ts reuse any configured
                # LOOCHAT_LOOPX_REGISTRY in STATE/.env instead of aborting on discovery.
                global_registry = None

    resolved_registry: str | None
    if str(selected) == "@host-global":
        resolved_registry = str(global_registry) if global_registry else None
    elif selected is not None:
        resolved_registry = str(
            _validate_file_path(str(selected), flag="--registry").resolve()
        )
    else:
        resolved_registry = None

    raw_workdirs = getattr(args, "workdir", None) or []
    workdirs = [
        str(_validate_directory_path(item, flag="--workdir").resolve())
        for item in raw_workdirs
    ]
    raw_app_dir = getattr(args, "workbench_dir", None)
    app_dir = (
        str(_validate_directory_path(raw_app_dir, flag="--workbench-dir"))
        if raw_app_dir is not None
        else None
    )
    raw_env_file = getattr(args, "env_file", None)
    env_file = (
        str(_validate_file_path(raw_env_file, flag="--env-file"))
        if raw_env_file is not None
        else None
    )
    port = _validate_port(getattr(args, "port", None), flag="--port")
    core_port = _validate_port(getattr(args, "core_port", None), flag="--core-port")

    return {
        "action": args.workbench_action,
        "stateDir": state_dir,
        "defaultRegistry": str(global_registry) if global_registry else None,
        "discoveryCwd": str(Path.cwd()) if args.workbench_action == "start" else None,
        "registry": resolved_registry,
        "workdirs": workdirs,
        "appDir": app_dir,
        "envFile": env_file,
        "port": port,
        "withCore": getattr(args, "with_core", False),
        "corePort": core_port,
        "pythonExecutable": sys.executable,
        "force": getattr(args, "force", False),
        "autostart": getattr(args, "autostart", False),
        "disableAutostart": getattr(args, "disable_autostart", False),
        "sourceRoot": str(root),
    }


def handle_workbench_command(
    args: argparse.Namespace,
    *,
    print_payload: Callable[..., None],
    output_format: Callable[..., str],
    explicit_registry: str | Path | None = None,
) -> int:
    root = Path(__file__).resolve().parents[2]
    try:
        request = _build_request(args, root=root, explicit_registry=explicit_registry)
    except ValueError as exc:
        payload: dict[str, Any] = {"ok": False, "error": str(exc)}
        print_payload(payload, output_format(args), render_workbench)
        return 1

    probe = probe_node()
    if not probe.ready or not probe.executable:
        payload = {"ok": False, "error": probe.failure_message, "next_action": probe.recommended_action}
    else:
        entry = root / "loopx/control_plane/runtime/workbench.ts"
        try:
            result = subprocess.run(
                [
                    probe.executable,
                    "--no-warnings",
                    "--experimental-strip-types",
                    *node_typescript_flags(),
                    str(entry),
                ],
                input=json.dumps(request), capture_output=True, text=True, encoding="utf-8",
                # Core changes cwd and Workbench accounts can replace PATH.
                env={**os.environ, NODE_BIN_ENV_VAR: probe.executable}, timeout=65, check=False,
            )
            payload = json.loads(result.stdout)
        except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
            payload = {"ok": False, "error": f"Workbench lifecycle could not answer: {type(exc).__name__}"}
    print_payload(payload, output_format(args), render_workbench)
    return 0 if payload.get("ok") else 1
