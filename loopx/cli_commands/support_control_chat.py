"""Native Chat argument registration and shared startup option composition.

Dashboard registration shares the local presentation defaults. The runtime
retains adapter timeout policy and server/transport lifecycle ownership.
"""

from __future__ import annotations

import argparse
import math
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..chat.server_defaults import DEFAULT_CHAT_HOST, DEFAULT_CHAT_PORT
from ..hosts.kiro_cli import KIRO_CLI_BIN
from ..paths import default_public_scan_root, validate_goal_id_path_segment
from .support_control_agent_runtime import (
    ensure_agent_runtime_path,
    register_agent_runtime_arguments,
)
from .support_control_chat_endpoint import register_chat_endpoint_command
from .support_control_registry import explicit_global_registry


def _expand_non_empty_path(value: object, flag: str) -> Path:
    text = str(value)
    if not text.strip():
        raise ValueError(f"{flag} must be a non-empty path")
    try:
        return Path(text).expanduser()
    except RuntimeError as exc:
        raise ValueError(f"{flag} home directory could not be resolved") from exc


def _validate_path_ancestors(path: Path, flag: str) -> None:
    if path.is_symlink() and not path.exists():
        raise ValueError(f"{flag} must not be a broken symbolic link")
    for parent in path.parents:
        if parent.is_symlink() and not parent.exists():
            raise ValueError(f"{flag} must not traverse a broken symbolic link")
        if parent.exists():
            if not parent.is_dir():
                raise ValueError(
                    f"{flag} parent must be a directory path, not a regular file"
                )
            break


def _require_directory_candidate(path: Path, flag: str) -> Path:
    _validate_path_ancestors(path, flag)
    if path.exists() and not path.is_dir():
        raise ValueError(f"{flag} must be a directory path, not a regular file")
    return path


def _require_file_candidate(path: Path, flag: str) -> Path:
    _validate_path_ancestors(path, flag)
    if path.exists() and path.is_dir():
        raise ValueError(f"{flag} must be a file path, not a directory")
    return path


def _require_non_empty_text(value: object, flag: str) -> str:
    text = str(value)
    if not text.strip():
        raise ValueError(f"{flag} must not be empty")
    return text


def chat_server_options(
    args: argparse.Namespace, *, registry_path: Path
) -> dict[str, Any]:
    """Compose native Chat options for the CLI and trusted local launchers.

    Keep parser-to-server conversion here. In particular, an omitted startup
    timeout must reach the runtime as None so each adapter owns its default.
    This function does not start, replace, or authorize a server or transport.
    """
    if args.command != "chat":
        raise ValueError("native Chat options require the chat command")
    raw_registry = getattr(args, "registry", None)
    if raw_registry is not None and not str(raw_registry).strip():
        raise ValueError("--registry must be a non-empty path")
    if args.runtime_root is not None:
        _require_directory_candidate(
            _expand_non_empty_path(args.runtime_root, "--runtime-root"),
            "--runtime-root",
        )
    host = _require_non_empty_text(args.host, "--host")
    port = int(args.port)
    if not (0 <= port <= 65535):
        raise ValueError("--port must be between 0 and 65535")
    goal_id = (
        validate_goal_id_path_segment(args.goal_id)
        if args.goal_id is not None
        else None
    )
    codex_bin = _require_non_empty_text(args.codex_bin, "--codex-bin")
    claude_bin = _require_non_empty_text(args.claude_bin, "--claude-bin")
    kiro_cli_bin = _require_non_empty_text(
        getattr(args, "kiro_cli_bin", KIRO_CLI_BIN), "--kiro-cli-bin"
    )
    lark_cli_bin = _require_non_empty_text(args.lark_cli_bin, "--lark-cli-bin")
    startup_timeout: float | None = None
    if args.startup_timeout_seconds is not None:
        raw_startup = float(args.startup_timeout_seconds)
        if not math.isfinite(raw_startup) or raw_startup < 0:
            raise ValueError("startup timeout must be a nonnegative finite number")
        startup_timeout = max(0.1, raw_startup)
    idle_timeout = float(args.idle_timeout_seconds)
    if not math.isfinite(idle_timeout) or idle_timeout < 0:
        raise ValueError("idle timeout must be a nonnegative finite number (0 disables it)")
    hard_timeout = float(args.hard_timeout_seconds)
    if not math.isfinite(hard_timeout) or hard_timeout < 0:
        raise ValueError("hard timeout must be a nonnegative finite number (0 disables it)")
    scan_roots: list[Path] = []
    for item in args.scan_path:
        candidate = _expand_non_empty_path(item, "--scan-path")
        _validate_path_ancestors(candidate, "--scan-path")
        scan_roots.append(candidate)
    if not scan_roots:
        scan_root = _expand_non_empty_path(args.scan_root, "--scan-root")
        _validate_path_ancestors(scan_root, "--scan-root")
        scan_roots = [scan_root]
    raw_scan_roots_file = getattr(args, "scan_roots_file", None)
    scan_roots_file = (
        _require_file_candidate(
            _expand_non_empty_path(raw_scan_roots_file, "--scan-roots-file"),
            "--scan-roots-file",
        )
        if raw_scan_roots_file is not None
        else None
    )
    assets_dir = (
        _require_directory_candidate(
            _expand_non_empty_path(args.assets_dir, "--assets-dir"),
            "--assets-dir",
        )
        if args.assets_dir is not None
        else None
    )
    ensure_agent_runtime_path()
    try:
        chat_registry_path = (
            explicit_global_registry(args.runtime_root, registry_path=registry_path)
            if args.global_registry else registry_path
        )
    except RuntimeError as exc:
        raise ValueError("--runtime-root home directory could not be resolved") from exc
    return {
        "project_workspace_grant": args.project_workspace_grant,
        "project_filesystem_scope": args.project_filesystem_scope,
        "private_reactions": not getattr(args, "no_private_reactions", False),
        "registry_path": chat_registry_path,
        "runtime_root_override": args.runtime_root,
        "scan_roots": scan_roots,
        "scan_roots_file": scan_roots_file,
        "limit": max(0, args.limit),
        "host": host,
        "port": port,
        "goal_id": goal_id,
        "codex_bin": codex_bin,
        "claude_bin": claude_bin,
        "kiro_cli_bin": kiro_cli_bin,
        "lark_cli_bin": lark_cli_bin,
        "startup_timeout_sec": startup_timeout,
        "idle_timeout_sec": idle_timeout if idle_timeout else None,
        "hard_timeout_sec": hard_timeout if hard_timeout else None,
        "assets_dir": assets_dir,
        "open_browser": not bool(args.no_open),
        "verbose": bool(args.verbose),
        "enable_goal_subagent_configuration": bool(args.enable_goal_subagent_configuration),
    }


def register_chat_and_dashboard_commands(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    add_subcommand_format: Callable[[argparse.ArgumentParser], None],
) -> None:
    chat_parser = subparsers.add_parser(
        "chat",
        help="Open the local Goal Studio and review Agent-proposed LoopX Todos.",
    )
    chat_parser.add_argument(
        "--goal-id", help="Restrict this workspace to one Goal. Omit to browse the registered Goal hierarchy."
    )
    chat_parser.add_argument(
        "--host", default=DEFAULT_CHAT_HOST, help="Loopback bind host."
    )
    chat_parser.add_argument("--port", type=int, default=DEFAULT_CHAT_PORT)
    register_agent_runtime_arguments(chat_parser, kiro_cli_bin=KIRO_CLI_BIN)
    chat_parser.add_argument(
        "--startup-timeout-seconds",
        type=float,
        help=(
            "Maximum seconds allowed for Agent startup and session creation. "
            "Defaults to 30 seconds for Codex startup and 45 seconds for ACP session creation."
        ),
    )
    chat_parser.add_argument(
        "--idle-timeout-seconds",
        type=float,
        default=0.0,
        help="Maximum seconds without an upstream event before interrupting the active turn; 0 (default) disables it.",
    )
    chat_parser.add_argument(
        "--hard-timeout-seconds",
        type=float,
        default=0.0,
        help="Absolute maximum seconds for one interactive Agent turn; 0 (default) disables it. Explicit idle and startup limits remain.",
    )
    chat_parser.add_argument(
        "--assets-dir",
        help="Optional LoopX Chat web bundle directory. Defaults to packaged assets.",
    )
    chat_parser.add_argument(
        "--scan-root",
        default=default_public_scan_root(),
        help="Public files used by the underlying status projection.",
    )
    chat_parser.add_argument(
        "--scan-path",
        action="append",
        default=[],
        help="Specific public file or directory to scan. Repeatable.",
    )
    chat_parser.add_argument(
        "--scan-roots-file",
        help="Optional JSON file listing additional authorized project directories managed by Workbench.",
    )
    chat_parser.add_argument("--limit", type=int, default=20)
    chat_parser.add_argument(
        "--project-workspace-grant",
        choices=("workspace_read", "workspace_write"),
        default="workspace_write",
        help="Ordinary project Chat workspace access. Defaults to workspace_write; workspace_read prevents App write grants.",
    )
    chat_parser.add_argument(
        "--project-filesystem-scope",
        choices=("host_default", "workspace_only"),
        default="host_default",
        help="Restrict project Codex filesystem tools to the workspace with minimal system reads; workspace_only also disables tool network access. Does not isolate host-loaded skills or context.",
    )
    chat_parser.add_argument(
        "--global-registry",
        action="store_true",
        help="Use the shared global registry even when the command runs in a project directory.",
    )
    chat_parser.add_argument(
        "--enable-goal-subagent-configuration",
        action="store_true",
        help=(
            "Enable the preview-locked Goal sub-agent configuration API, "
            "status projection, and dashboard controls."
        ),
    )
    chat_parser.add_argument(
        "--no-open",
        action="store_true",
        help="Start the local server without opening a browser.",
    )
    chat_parser.add_argument(
        "--replace-existing-loopx-chat",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    chat_parser.add_argument(
        "--verbose", action="store_true", help="Print HTTP request logs."
    )

    register_chat_endpoint_command(subparsers, add_subcommand_format)

    dashboard_parser = subparsers.add_parser(
        "dashboard",
        help="Start the local LoopX dashboard, status service, and Chat service.",
    )
    dashboard_parser.add_argument(
        "--goal-id", help="Restrict this workspace to one Goal. Omit to browse the registered Goal hierarchy."
    )
    dashboard_parser.add_argument(
        "--host", default=DEFAULT_CHAT_HOST, help="Loopback bind host."
    )
    dashboard_parser.add_argument("--port", type=int, default=DEFAULT_CHAT_PORT)
    register_agent_runtime_arguments(dashboard_parser, kiro_cli_bin=KIRO_CLI_BIN)
    dashboard_parser.add_argument(
        "--assets-dir",
        help="Optional LoopX Chat web bundle directory. Defaults to packaged assets.",
    )
    dashboard_parser.add_argument(
        "--scan-root",
        default=default_public_scan_root(),
        help="Public files used by the underlying status projection.",
    )
    dashboard_parser.add_argument(
        "--scan-path",
        action="append",
        default=[],
        help="Specific public file or directory to scan. Repeatable.",
    )
    dashboard_parser.add_argument("--limit", type=int, default=20)
    dashboard_parser.add_argument(
        "--global-registry",
        action="store_true",
        help="Use the shared global registry even when the command runs in a project directory.",
    )
    dashboard_parser.add_argument(
        "--enable-goal-subagent-configuration",
        action="store_true",
        help=(
            "Enable the preview-locked Goal sub-agent configuration API, "
            "status projection, and dashboard controls."
        ),
    )
    dashboard_parser.add_argument(
        "--no-open",
        action="store_true",
        help="Start the local server without opening a browser.",
    )
    dashboard_parser.add_argument(
        "--dev",
        action="store_true",
        help="Prefer the Vite HMR dev launcher if running from a local repository checkout.",
    )
    dashboard_parser.add_argument(
        "--verbose", action="store_true", help="Print HTTP request logs."
    )
    chat_parser.add_argument(
        "--no-private-reactions", action="store_true",
        help="Disable received/processing reactions for native Lark private conversations. Enabled by default.",
    )


__all__ = ["chat_server_options", "register_chat_and_dashboard_commands"]
