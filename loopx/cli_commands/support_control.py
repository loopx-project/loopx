from __future__ import annotations

import argparse
from collections.abc import Callable
import os
from pathlib import Path
from typing import Any

from ..cli_runtime import (
    _handle_registry_inspection_command,
    _register_registry_inspection_commands,
)
from ..chat.server_defaults import DEFAULT_CHAT_HOST, DEFAULT_CHAT_PORT
from ..dashboard_launcher import launch_dashboard
from ..runtime_activation import replace_managed_loopx_chat as replace_existing_loopx_chat
from ..heartbeat_prequota import (
    render_heartbeat_pre_quota_markdown,
    run_heartbeat_pre_quota,
)
from ..hosts.kiro_cli import KIRO_CLI_BIN
from ..paths import default_public_scan_root
from ..registry import (
    inspect_registry,
    inspect_registry_boundary,
    render_registry_boundary_markdown,
    render_registry_markdown,
)
from ..status_server import (
    DEFAULT_STATUS_HOST,
    DEFAULT_STATUS_PATH,
    DEFAULT_STATUS_PORT,
    is_loopback_host,
    serve_status,
)
from .support_control_backup import (
    handle_backup_state_command,
    register_backup_state_command,
)
from .support_control_chat import chat_server_options, register_chat_and_dashboard_commands
from .support_control_chat_endpoint import (
    handle_chat_endpoint_command,
)
from .dsh_launch import handle_dsh_launch_command, register_dsh_launch_command
from .support_control_heartbeat_registration import (
    register_heartbeat_control_commands,
)
from .support_control_promotion import (
    handle_promotion_control_command,
    register_promotion_control_commands,
)
from .support_control_registry import explicit_global_registry
from .support_control_supervisor import (
    SUPERVISOR_CONTROL_COMMANDS,
    handle_supervisor_control_command,
    register_supervisor_control_commands,
)
from .support_control_update import (
    UPDATE_CONTROL_COMMANDS,
    handle_update_command,
    register_update_command,
)

PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]],
    None,
]
FormatSelector = Callable[..., str]
AddFormat = Callable[[argparse.ArgumentParser], None]

SUPPORT_CONTROL_COMMANDS = {
    "research-checkpoint",
    "configuration-backup",
    "automation-prompts",
    "backup-state",
    "chat",
    "chat-endpoint",
    "lark-bridge",
    "dashboard",
    "workbench",
    "dsh-launch",
    "heartbeat-prequota",
    "promotion-gate",
    "promotion-readiness",
    "upgrade-plan",
    "update",
    "upgrade",
    "registry",
    "registry-boundary",
    "serve-status",
} | SUPERVISOR_CONTROL_COMMANDS



def register_support_control_commands(
    subparsers: argparse._SubParsersAction,
    add_subcommand_format: AddFormat,
) -> None:
    from .automation_prompts import register_automation_prompts
    from .lark_bridge import register_lark_bridge_command
    register_lark_bridge_command(subparsers, add_subcommand_format)
    register_automation_prompts(subparsers, add_subcommand_format)
    register_backup_state_command(subparsers, add_subcommand_format)
    from .research_checkpoint import register_research_checkpoint
    register_research_checkpoint(subparsers, add_subcommand_format)
    from .configuration_backup import register_configuration_backup
    register_configuration_backup(subparsers, add_subcommand_format)
    register_heartbeat_control_commands(subparsers, add_subcommand_format)

    register_supervisor_control_commands(subparsers, add_subcommand_format)

    register_promotion_control_commands(subparsers, add_subcommand_format)

    register_update_command(subparsers, add_subcommand_format)
    register_dsh_launch_command(subparsers, add_subcommand_format)
    from .workbench import register_workbench_command
    register_workbench_command(subparsers, add_subcommand_format)

    _register_registry_inspection_commands(subparsers)
    register_serve_status_command(subparsers)
    register_chat_and_dashboard_commands(subparsers, add_subcommand_format)


def serve_chat(**options: Any) -> None:
    from ..chat_server import serve_chat as start_chat

    start_chat(**options)


def register_serve_status_command(subparsers: argparse._SubParsersAction) -> None:
    serve_status_parser = subparsers.add_parser(
        "serve-status", help="Serve live status JSON for the local dashboard."
    )
    serve_status_parser.add_argument(
        "--host",
        default=DEFAULT_STATUS_HOST,
        help="Loopback bind host only (defaults to 127.0.0.1).",
    )
    serve_status_parser.add_argument("--port", type=int, default=DEFAULT_STATUS_PORT)
    serve_status_parser.add_argument(
        "--path", default=DEFAULT_STATUS_PATH, help="Status JSON route."
    )
    serve_status_parser.add_argument(
        "--scan-root",
        default=default_public_scan_root(),
        help="Public files to scan for obvious private material. Defaults to the LoopX install root.",
    )
    serve_status_parser.add_argument(
        "--scan-path",
        action="append",
        default=[],
        help="Specific public file or directory to scan. Repeatable. Overrides --scan-root when set.",
    )
    serve_status_parser.add_argument("--limit", type=int, default=5)
    serve_status_parser.add_argument(
        "--enable-reward-write-api",
        action="store_true",
        help="Enable POST /reward/append on loopback only so the dashboard can append human_reward overlays.",
    )
    serve_status_parser.add_argument(
        "--enable-control-plane-write-api",
        action="store_true",
        help="Enable POST /control-plane/configure-goal/apply on loopback only so the dashboard can write registry settings.",
    )
    serve_status_parser.add_argument(
        "--enable-goal-subagent-configuration",
        action="store_true",
        help=(
            "Expose the Goal sub-agent status projection. Disabled by default."
        ),
    )
    serve_status_parser.add_argument(
        "--global-registry",
        action="store_true",
        help="Serve the shared global registry view even when invoked from a project directory.",
    )
    serve_status_parser.add_argument(
        "--verbose", action="store_true", help="Print HTTP request logs."
    )


def _expand_cli_path(value: object, *, label: str) -> Path:
    if not isinstance(value, (str, Path)):
        raise ValueError(f"{label} must be a non-empty path")
    raw = os.fspath(value)
    if not raw.strip() or "\x00" in raw:
        raise ValueError(f"{label} must be a non-empty path")
    try:
        return Path(raw).expanduser()
    except RuntimeError as exc:
        raise ValueError(f"{label} home directory could not be expanded") from exc


def _validate_loopback_host(host: object, *, command: str) -> str:
    if not isinstance(host, str) or not host.strip() or "\x00" in host:
        raise ValueError(f"loopx {command} requires a loopback --host such as 127.0.0.1")
    normalized = host.strip()
    if not is_loopback_host(normalized):
        raise ValueError(f"loopx {command} requires a loopback --host such as 127.0.0.1")
    return normalized


def _validate_port(port: object, *, allow_zero: bool) -> int:
    minimum = 0 if allow_zero else 1
    if isinstance(port, bool) or not isinstance(port, int) or not minimum <= port <= 65535:
        raise ValueError(f"--port must be an integer between {minimum} and 65535")
    return port


def _validate_non_negative_limit(limit: object) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
        raise ValueError("--limit must be a non-negative integer")
    return limit


def _validate_status_path(path: object) -> str:
    if not isinstance(path, str) or not path.strip() or "\x00" in path:
        raise ValueError("--path must be a non-empty URL path without whitespace, query, or fragment")
    if any(ch.isspace() or ord(ch) < 0x20 or ch in "?#" for ch in path):
        raise ValueError("--path must be a non-empty URL path without whitespace, query, or fragment")
    return path


def _validate_scan_roots(args: argparse.Namespace) -> list[Path]:
    raw_scan_paths = getattr(args, "scan_path", None) or []
    scan_roots = [_expand_cli_path(item, label="--scan-path") for item in raw_scan_paths]
    if scan_roots:
        return scan_roots
    raw_scan_root = getattr(args, "scan_root", None)
    if raw_scan_root is not None:
        return [_expand_cli_path(raw_scan_root, label="--scan-root")]
    return []


def _validate_optional_runtime_root(value: object) -> str | None:
    if value is None:
        return None
    return str(_expand_cli_path(value, label="--runtime-root"))


def _validate_executable_arg(value: object, *, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError(f"{label} must be a non-empty executable name or path")
    if value.startswith("~"):
        return str(_expand_cli_path(value, label=label))
    return value


def _validate_optional_goal_id(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError("--goal-id must be a non-empty identifier")
    normalized = value.strip()
    if "/" in normalized or "\\" in normalized or ".." in normalized:
        raise ValueError("--goal-id must not contain path separators or traversal segments")
    return normalized


def _validate_optional_assets_dir(value: object) -> Path | None:
    if value is None:
        return None
    expanded = _expand_cli_path(value, label="--assets-dir")
    if not expanded.is_dir():
        raise ValueError("--assets-dir must be an existing directory")
    return expanded.resolve()


def _start_failure_markdown(
    command: str,
) -> Callable[[dict[str, object]], str]:
    """Render a local service start failure without the status projection.

    A failed start has no status payload, so the status renderer would print an
    empty status table and drop the error that tells the operator what to fix.
    """

    def render(payload: dict[str, object]) -> str:
        lines = [f"# LoopX {command} could not start", "", f"- error: {payload.get('error')}"]
        if payload.get("registry"):
            lines.append(f"- registry: `{payload['registry']}`")
        gate = payload.get("gate")
        if isinstance(gate, dict) and gate.get("next_action"):
            lines.append(f"- next action: {gate['next_action']}")
        return "\n".join(lines)

    return render


def handle_support_control_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    registry_was_supplied: bool,
    print_payload: PrintPayload,
    output_format: FormatSelector,
) -> int | None:
    if args.command not in SUPPORT_CONTROL_COMMANDS:
        return None

    if args.command == "automation-prompts":
        from .automation_prompts import render, run
        try:
            payload = run(args, registry_path)
        except Exception as error:
            payload = {"ok": False, "error": str(error)}
        print_payload(payload, output_format(args), render)
        return 0 if payload.get("ok") else 1

    if args.command == "chat-endpoint":
        return handle_chat_endpoint_command(
            args,
            registry_path=registry_path,
            print_payload=print_payload,
        )

    if args.command == "lark-bridge":
        from .lark_bridge import handle_lark_bridge_command
        return handle_lark_bridge_command(args, print_payload=print_payload, output_format=output_format)

    if args.command == "workbench":
        from .workbench import handle_workbench_command
        return handle_workbench_command(args, print_payload=print_payload, output_format=output_format,
                                        explicit_registry=registry_path if registry_was_supplied else None)

    if args.command == "dsh-launch":
        return handle_dsh_launch_command(args)

    if args.command == "configuration-backup":
        from .configuration_backup import handle_configuration_backup
        return handle_configuration_backup(args, registry_path=registry_path,
            print_payload=print_payload, output_format=output_format)

    if args.command == "research-checkpoint":
        from .research_checkpoint import handle_research_checkpoint
        return handle_research_checkpoint(args, registry_path=registry_path,
            print_payload=print_payload, output_format=output_format)

    if args.command == "backup-state":
        return handle_backup_state_command(
            args,
            registry_path=registry_path,
            print_payload=print_payload,
            output_format=output_format,
        )

    if args.command == "heartbeat-prequota":
        from .support_control_heartbeat import handle_heartbeat_prequota_command

        return handle_heartbeat_prequota_command(
            args, registry_path=registry_path,
            registry_was_supplied=registry_was_supplied,
            print_payload=print_payload, output_format=output_format,
            runner=run_heartbeat_pre_quota,
            markdown_renderer=render_heartbeat_pre_quota_markdown,
            global_registry_resolver=explicit_global_registry,
        )

    supervisor_result = handle_supervisor_control_command(
        args,
        registry_path=registry_path,
        registry_was_supplied=registry_was_supplied,
        print_payload=print_payload,
        output_format=output_format,
    )
    if supervisor_result is not None:
        return supervisor_result

    promotion_result = handle_promotion_control_command(
        args,
        registry_path=registry_path,
        print_payload=print_payload,
        output_format=output_format,
    )
    if promotion_result is not None:
        return promotion_result

    if args.command in UPDATE_CONTROL_COMMANDS:
        return handle_update_command(
            args,
            registry_path=registry_path,
            registry_was_supplied=registry_was_supplied,
            print_payload=print_payload,
            output_format=output_format,
        )

    if args.command in {"registry", "registry-boundary"}:
        return _handle_registry_inspection_command(
            args, registry_path=registry_path, print_payload=print_payload,
            inspect_registry=inspect_registry, render_registry_markdown=render_registry_markdown,
            inspect_registry_boundary=inspect_registry_boundary,
            render_registry_boundary_markdown=render_registry_boundary_markdown,
        )

    if args.command == "serve-status":
        try:
            runtime_root_override = _validate_optional_runtime_root(args.runtime_root)
            host = _validate_loopback_host(args.host, command="serve-status")
            port = _validate_port(args.port, allow_zero=True)
            status_path = _validate_status_path(args.path)
            limit = _validate_non_negative_limit(args.limit)
            scan_roots = _validate_scan_roots(args)
            status_registry_path = (
                explicit_global_registry(runtime_root_override, registry_path=registry_path)
                if args.global_registry
                else registry_path
            )
            serve_status(
                registry_path=status_registry_path,
                runtime_root_override=runtime_root_override,
                scan_roots=scan_roots,
                limit=limit,
                host=host,
                port=port,
                status_path=status_path,
                enable_reward_write_api=bool(args.enable_reward_write_api),
                enable_control_plane_write_api=bool(
                    args.enable_control_plane_write_api
                ),
                verbose=bool(args.verbose),
                enable_goal_subagent_configuration=bool(
                    args.enable_goal_subagent_configuration
                ),
                allow_missing_registry=bool(
                    args.global_registry or not registry_was_supplied
                ),
            )
        except Exception as exc:
            payload = {
                "ok": False,
                "registry": str(
                    status_registry_path
                    if "status_registry_path" in locals()
                    else registry_path
                ),
                "runtime_root": args.runtime_root,
                "error": str(exc),
            }
            print_payload(
                payload, output_format(args), _start_failure_markdown("serve-status")
            )
            return 1
        return 0

    if args.command == "dashboard":
        try:
            runtime_root_override = _validate_optional_runtime_root(args.runtime_root)
            host = _validate_loopback_host(
                getattr(args, "host", DEFAULT_CHAT_HOST), command="dashboard"
            )
            port = _validate_port(
                getattr(args, "port", DEFAULT_CHAT_PORT), allow_zero=False
            )
            limit = _validate_non_negative_limit(getattr(args, "limit", 20))
            scan_roots = _validate_scan_roots(args)
            goal_id = _validate_optional_goal_id(getattr(args, "goal_id", None))
            codex_bin = _validate_executable_arg(
                getattr(args, "codex_bin", "codex"), label="--codex-bin"
            )
            claude_bin = _validate_executable_arg(
                getattr(args, "claude_bin", "claude"), label="--claude-bin"
            )
            kiro_cli_bin = _validate_executable_arg(
                getattr(args, "kiro_cli_bin", KIRO_CLI_BIN), label="--kiro-cli-bin"
            )
            raw_lark_bin = getattr(args, "lark_cli_bin", None)
            lark_cli_bin = (
                _validate_executable_arg(raw_lark_bin, label="--lark-cli-bin")
                if raw_lark_bin is not None
                else None
            )
            assets_dir = _validate_optional_assets_dir(getattr(args, "assets_dir", None))
            dashboard_registry_path = (
                explicit_global_registry(runtime_root_override, registry_path=registry_path)
                if getattr(args, "global_registry", False)
                else registry_path
            )
            return launch_dashboard(
                registry_path=dashboard_registry_path,
                runtime_root_override=runtime_root_override,
                scan_roots=scan_roots,
                limit=limit,
                host=host,
                port=port,
                goal_id=goal_id,
                codex_bin=codex_bin,
                claude_bin=claude_bin,
                kiro_cli_bin=kiro_cli_bin,
                lark_cli_bin=lark_cli_bin,
                assets_dir=assets_dir,
                verbose=getattr(args, "verbose", False),
                open_browser=not getattr(args, "no_open", False),
                prefer_dev=getattr(args, "dev", False),
                enable_goal_subagent_configuration=bool(
                    getattr(args, "enable_goal_subagent_configuration", False)
                ),
            )
        except Exception as exc:
            payload = {
                "ok": False,
                "schema_version": "loopx_dashboard_start_v0",
                "error": str(exc),
            }
            print_payload(
                payload, output_format(args), _start_failure_markdown("dashboard")
            )
            return 1

    if args.command == "chat":
        try:
            options = chat_server_options(args, registry_path=registry_path)
            if bool(getattr(args, "replace_existing_loopx_chat", False)):
                replace_existing_loopx_chat(args.host, args.port)
            import os
            from ..hosts.chat_rollout import BINDING, serve_supervised
            if BINDING in os.environ:
                serve_supervised(args.host, args.port)
            else:
                serve_chat(**options)
        except Exception as exc:
            payload = {
                "ok": False,
                "schema_version": "loopx_chat_start_v0",
                "error": str(exc),
                "gate": {
                    "kind": "host_tool_gate",
                    "summary": "LoopX Chat could not start on this host.",
                    "next_action": "Resolve the reported local host capability, then retry loopx chat.",
                },
            }
            print_payload(payload, args.format, _start_failure_markdown("chat"))
            return 1
        return 0

    return None
