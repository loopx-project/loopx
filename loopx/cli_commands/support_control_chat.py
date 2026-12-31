"""Native Chat argument registration and shared startup option composition.

Dashboard registration shares the local presentation defaults. The runtime
retains adapter timeout policy and server/transport lifecycle ownership.
"""

from __future__ import annotations

import argparse
from importlib import import_module
import math
from collections.abc import Callable
from pathlib import Path
from typing import Any

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "DEFAULT_CHAT_HOST": ("..chat.server_defaults", "DEFAULT_CHAT_HOST"),
    "DEFAULT_CHAT_PORT": ("..chat.server_defaults", "DEFAULT_CHAT_PORT"),
    "KIRO_CLI_BIN": ("..hosts.kiro_cli", "KIRO_CLI_BIN"),
    "default_public_scan_root": ("..paths", "default_public_scan_root"),
    "ensure_agent_runtime_path": (
        ".support_control_agent_runtime",
        "ensure_agent_runtime_path",
    ),
    "register_agent_runtime_arguments": (
        ".support_control_agent_runtime",
        "register_agent_runtime_arguments",
    ),
    "register_chat_endpoint_command": (
        ".support_control_chat_endpoint",
        "register_chat_endpoint_command",
    ),
    "explicit_global_registry": (
        ".support_control_registry",
        "explicit_global_registry",
    ),
}


def _resolve(name: str) -> Any:
    if name in globals():
        return globals()[name]
    module_name, attr_name = _LAZY_IMPORTS[name]
    return getattr(import_module(module_name, __package__), attr_name)


def __getattr__(name: str) -> Any:
    if name in _LAZY_IMPORTS:
        return _resolve(name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def chat_server_options(
    args: argparse.Namespace, *, registry_path: Path
) -> dict[str, Any]:
    """Compose native Chat options for the CLI and trusted local launchers.

    Keep parser-to-server conversion here. In particular, an omitted startup
    timeout must reach the runtime as None so slow startup can complete.
    This function does not start, replace, or authorize a server or transport.
    """
    if args.command != "chat":
        raise ValueError("native Chat options require the chat command")
    _resolve("ensure_agent_runtime_path")()
    explicit_global_registry = _resolve("explicit_global_registry")
    chat_registry_path = (
        explicit_global_registry(args.runtime_root, registry_path=registry_path)
        if args.global_registry else registry_path
    )
    startup_timeout = float(args.startup_timeout_seconds or 0)
    if not math.isfinite(startup_timeout) or startup_timeout < 0:
        raise ValueError("startup timeout must be a nonnegative finite number (0 disables it)")
    idle_timeout = float(args.idle_timeout_seconds)
    if not math.isfinite(idle_timeout) or idle_timeout < 0:
        raise ValueError("idle timeout must be a nonnegative finite number (0 disables it)")
    hard_timeout = float(args.hard_timeout_seconds)
    if not math.isfinite(hard_timeout) or hard_timeout < 0:
        raise ValueError("hard timeout must be a nonnegative finite number (0 disables it)")
    scan_roots = [Path(item).expanduser() for item in args.scan_path]
    return {
        "project_workspace_grant": args.project_workspace_grant,
        "project_filesystem_scope": args.project_filesystem_scope,
        "private_reactions": not getattr(args, "no_private_reactions", False),
        "registry_path": chat_registry_path,
        "runtime_root_override": args.runtime_root,
        "scan_roots": scan_roots or [Path(args.scan_root).expanduser()],
        "scan_roots_file": (
            Path(args.scan_roots_file).expanduser()
            if getattr(args, "scan_roots_file", None) else None
        ),
        "limit": max(0, args.limit),
        "host": args.host,
        "port": args.port,
        "goal_id": args.goal_id,
        "codex_bin": args.codex_bin,
        "claude_bin": args.claude_bin,
        "kiro_cli_bin": getattr(args, "kiro_cli_bin", _resolve("KIRO_CLI_BIN")),
        "lark_cli_bin": args.lark_cli_bin,
        "startup_timeout_sec": startup_timeout or None,
        "idle_timeout_sec": idle_timeout if idle_timeout else None,
        "hard_timeout_sec": hard_timeout if hard_timeout else None,
        "assets_dir": Path(args.assets_dir).expanduser() if args.assets_dir else None,
        "open_browser": not bool(args.no_open),
        "verbose": bool(args.verbose),
        "enable_goal_subagent_configuration": bool(args.enable_goal_subagent_configuration),
    }


class _TrackScanRootAction(argparse.Action):
    """Record whether `--scan-root` was explicitly passed on the CLI."""

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: Any,
        option_string: str | None = None,
    ) -> None:
        setattr(namespace, self.dest, values)
        setattr(namespace, "scan_root_supplied", True)


def register_chat_and_dashboard_commands(
    subparsers: argparse._SubParsersAction,
    add_subcommand_format: Callable[[argparse.ArgumentParser], None],
) -> None:
    default_chat_host = _resolve("DEFAULT_CHAT_HOST")
    default_chat_port = _resolve("DEFAULT_CHAT_PORT")
    kiro_cli_bin = _resolve("KIRO_CLI_BIN")
    default_public_scan_root = _resolve("default_public_scan_root")
    register_agent_runtime_arguments = _resolve("register_agent_runtime_arguments")
    register_chat_endpoint_command = _resolve("register_chat_endpoint_command")
    chat_parser = subparsers.add_parser(
        "chat",
        help="Open the local Goal Studio and review Agent-proposed LoopX Todos.",
    )
    chat_parser.add_argument(
        "--goal-id", help="Restrict this workspace to one Goal. Omit to browse the registered Goal hierarchy."
    )
    chat_parser.add_argument(
        "--host", default=default_chat_host, help="Loopback bind host."
    )
    chat_parser.add_argument("--port", type=int, default=default_chat_port)
    register_agent_runtime_arguments(chat_parser, kiro_cli_bin=kiro_cli_bin)
    chat_parser.add_argument(
        "--startup-timeout-seconds",
        type=float,
        help=(
            "Optional timeout for executor startup and native responses. "
            "Omit or use 0 to wait without a time limit."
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

    dashboard_help = (
        "Deprecated browser workspace. Use `loopx workbench start --with-core` "
        "in the full LoopX installation. Pass --legacy only for emergency fallback."
    )
    dashboard_parser = subparsers.add_parser(
        "dashboard", help=dashboard_help, description=dashboard_help
    )
    add_subcommand_format(dashboard_parser)
    dashboard_parser.add_argument(
        "--legacy",
        action="store_true",
        help="Explicitly start the deprecated legacy browser dashboard fallback.",
    )
    dashboard_parser.add_argument(
        "--goal-id", help="Restrict this workspace to one Goal. Omit to browse the registered Goal hierarchy."
    )
    dashboard_parser.add_argument(
        "--host", default=default_chat_host, help="Loopback bind host."
    )
    dashboard_parser.add_argument("--port", type=int, default=default_chat_port)
    register_agent_runtime_arguments(dashboard_parser, kiro_cli_bin=kiro_cli_bin)
    dashboard_parser.add_argument(
        "--assets-dir",
        help="Optional LoopX Chat web bundle directory. Defaults to packaged assets.",
    )
    dashboard_parser.set_defaults(scan_root_supplied=False)
    dashboard_parser.add_argument(
        "--scan-root",
        action=_TrackScanRootAction,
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
