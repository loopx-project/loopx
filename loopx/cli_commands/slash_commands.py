from __future__ import annotations

import argparse
from collections.abc import Callable
import os
import sys
from pathlib import Path

from ..hosts.pi.installation import inspect_pi_installations, render_pi_installation_markdown
from ..slash_command_install import (
    SCHEMA_VERSION as SLASH_COMMAND_INSTALL_SCHEMA_VERSION,
    _normalize_surfaces,
    install_slash_commands,
    render_slash_command_install_markdown,
)
from ..slash_commands import (
    SCHEMA_VERSION as SLASH_COMMAND_CATALOG_SCHEMA_VERSION,
    build_slash_command_catalog,
    render_slash_command_catalog_markdown,
)

PI_INSTALLATION_SCHEMA_VERSION = "loopx_pi_installation_readback_v0"


PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]],
    None,
]
FormatSelector = Callable[..., str]


def register_slash_commands_command(
    subparsers: argparse._SubParsersAction,
    add_subcommand_format: Callable[[argparse.ArgumentParser], None],
) -> None:
    parser = subparsers.add_parser(
        "slash-commands",
        help="List LoopX chat slash commands, onboarding hints, and CLI references.",
    )
    add_subcommand_format(parser)
    parser.add_argument(
        "--cli-bin",
        default="loopx",
        help="LoopX CLI binary name to show in command references.",
    )
    parser.add_argument(
        "--no-legacy-aliases",
        action="store_true",
        help="Hide legacy /loop-global-* aliases from the command catalog.",
    )
    install_group = parser.add_mutually_exclusive_group()
    install_group.add_argument(
        "--install",
        action="store_true",
        help="Install LoopX command skill files for supported hosts.",
    )
    install_group.add_argument(
        "--uninstall",
        action="store_true",
        help="Remove LoopX-managed command skill files for supported hosts while preserving user-owned files.",
    )
    install_group.add_argument(
        "--inspect",
        action="store_true",
        help="Read project and user Pi extension installation state without writing files.",
    )
    parser.add_argument(
        "--surface",
        action="append",
        choices=[
            "all",
            "codex",
            "codex-cli",
            "codex-app",
            "codex-app-ssh",
            "codex-ide-plugin",
            "codex-ide",
            "claude-code",
            "opencode",
            "gemini",
            "gemini-cli",
            "cursor",
            "cursor-agent",
            "zcode",
            "z-code",
            "agy",
            "antigravity",
            "antigravity-app",
            "kiro",
            "kiro-cli",
            "pi",
        ],
        help=(
            "Host surface to install. Repeatable. Defaults to static command facades "
            "for Codex, Claude Code, OpenCode, and Antigravity App (`~/.gemini/config/skills`). "
            "`gemini`, `cursor`, `zcode`, `agy`, `kiro-cli`, `pi` are opt-in: they write into "
            "those hosts' own homes only when requested."
        ),
    )
    parser.add_argument(
        "--with-goal-bridge",
        action="store_true",
        help=(
            "Also install or uninstall the executable OpenCode goal bridge. Requires "
            "an effective OpenCode surface and explicit opt-in."
        ),
    )
    parser.add_argument(
        "--codex-home",
        help="Codex home for skill installation. Defaults to CODEX_HOME or ~/.codex.",
    )
    parser.add_argument(
        "--claude-home",
        help="Claude Code home for skill installation. Defaults to CLAUDE_HOME or ~/.claude.",
    )
    parser.add_argument(
        "--gemini-home",
        help="Gemini CLI home for skill installation. Defaults to GEMINI_HOME or ~/.gemini.",
    )
    parser.add_argument(
        "--cursor-home",
        help="Cursor CLI home for MCP registration. Defaults to CURSOR_HOME or ~/.cursor.",
    )
    parser.add_argument(
        "--zcode-home",
        dest="zcode_home",
        help="ZCode home for skill installation. Defaults to ZCODE_HOME or ~/.zcode.",
    )
    parser.add_argument(
        "--zcode-agents-home",
        dest="zcode_home",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--agy-home",
        help=(
            "Antigravity config home for skill, MCP, and hooks installation. "
            "Defaults to AGY_HOME or ~/.gemini/config (and ~/.gemini/antigravity-cli for legacy CLI)."
        ),
    )
    parser.add_argument(
        "--with-agy-mcp",
        action="store_true",
        help="Optionally register the LoopX MCP server in Antigravity mcp_config.json.",
    )
    parser.add_argument(
        "--trust-codex-context-hooks",
        action="store_true",
        help="Authorize this install to trust only LoopX SessionStart, PreCompact and PostCompact in Codex.",
    )
    parser.add_argument(
        "--with-agy-hooks",
        action="store_true",
        help="Optionally install an Antigravity Stop recovery hook; pass --goal-id, --agent-id, and --conversation-id (or bind via bind-agent-thread --with-agy-hooks) to enable it.",
    )
    parser.add_argument(
        "--goal-id",
        help="Optional Goal id bound into the Antigravity Stop recovery hook when using --with-agy-hooks.",
    )
    parser.add_argument(
        "--agent-id",
        help="Optional Agent id bound into the Antigravity Stop recovery hook when using --with-agy-hooks.",
    )
    parser.add_argument(
        "--conversation-id",
        help="Optional Antigravity Conversation ID bound into the Stop recovery hook when using --with-agy-hooks.",
    )
    parser.add_argument(
        "--opencode-home",
        help="OpenCode config directory. Defaults to OPENCODE_CONFIG_DIR or ~/.config/opencode.",
    )
    parser.add_argument(
        "--pi-project",
        default=".",
        help="Project directory for the Pi goal extension install. Defaults to the current directory.",
    )
    parser.add_argument(
        "--pi-scope",
        choices=("project", "user"),
        default="project",
        help="Install Pi extension code for one project or the current user. Defaults to project.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what slash-command files would be installed without writing them.",
    )


def _require_non_empty_text(value: object, flag: str) -> str:
    text = str(value)
    if not text.strip():
        raise ValueError(f"{flag} must not be empty")
    return text


def _require_non_empty_path(value: object, flag: str) -> Path:
    text = str(value)
    if not text.strip():
        raise ValueError(f"{flag} must be a non-empty path")
    try:
        return Path(text).expanduser()
    except RuntimeError as exc:
        raise ValueError(f"{flag} home directory could not be resolved") from exc


def _require_directory_candidate(path: Path, flag: str) -> Path:
    if path.is_symlink() and not path.exists():
        raise ValueError(f"{flag} must not be a broken symbolic link")
    if path.exists() and not path.is_dir():
        raise ValueError(f"{flag} must be a directory path, not a regular file")
    for parent in path.parents:
        if parent.is_symlink() and not parent.exists():
            raise ValueError(f"{flag} must not traverse a broken symbolic link")
        if parent.exists():
            if not parent.is_dir():
                raise ValueError(
                    f"{flag} parent must be a directory path, not a regular file"
                )
            break
    return path


def _validate_optional_home_dir(value: object, flag: str) -> str | None:
    if value is None:
        return None
    return str(
        _require_directory_candidate(
            _require_non_empty_path(value, flag),
            flag,
        )
    )


def _validate_optional_non_empty_text(value: object, flag: str) -> str | None:
    if value is None:
        return None
    return _require_non_empty_text(value, flag)


def _render_pi_markdown(payload: dict[str, object]) -> str:
    if payload.get("ok") is False and payload.get("reason"):
        return "\n".join(
            [
                "# Pi installation readback",
                "",
                "- ok: `False`",
                f"- location: `{payload.get('location')}`",
                f"- reason: {payload['reason']}",
                "",
            ]
        )
    return render_pi_installation_markdown(payload)


def _render_install_markdown(payload: dict[str, object]) -> str:
    if payload.get("ok") is False and payload.get("reason"):
        operation = str(payload.get("operation") or "install")
        heading = (
            "# LoopX Slash Command Uninstall"
            if operation == "uninstall"
            else "# LoopX Slash Command Install"
        )
        lines = [
            heading,
            "",
            "- ok: `False`",
            f"- operation: `{operation}`",
            f"- execute: `{payload.get('execute')}`",
        ]
        if payload.get("failure_phase"):
            lines.append(f"- failure_phase: `{payload['failure_phase']}`")
        if "partial_write_possible" in payload:
            lines.append(
                f"- partial_write_possible: `{payload['partial_write_possible']}`"
            )
        raw_surfaces = payload.get("effective_surfaces")
        if isinstance(raw_surfaces, list) and raw_surfaces:
            lines.append(
                f"- surfaces: `{','.join(str(item) for item in raw_surfaces)}`"
            )
        lines.append(f"- reason: {payload['reason']}")
        return "\n".join(lines)
    return render_slash_command_install_markdown(payload)


def _render_catalog_markdown(payload: dict[str, object]) -> str:
    if payload.get("ok") is False and payload.get("reason"):
        return "\n".join(
            [
                "# LoopX Slash Commands",
                "",
                "- ok: `False`",
                f"- reason: {payload['reason']}",
            ]
        )
    return render_slash_command_catalog_markdown(payload)


def _resolve_effective_cli_bin(args: argparse.Namespace) -> str:
    raw_control_cli_bin = getattr(args, "control_cli_bin", None)
    if args.cli_bin != "loopx":
        return _require_non_empty_text(args.cli_bin, "--cli-bin")
    if raw_control_cli_bin is not None:
        return _require_non_empty_text(raw_control_cli_bin, "--cli-bin")
    return str(args.cli_bin)


def _resolve_agy_binding_paths(
    args: argparse.Namespace,
    *,
    agy_goal_id: str | None,
    registry_path: Path | None,
    registry_was_configured: bool | None,
) -> tuple[str | None, str | None]:
    raw_reg = getattr(args, "registry", None)
    validated_registry = (
        _require_non_empty_path(raw_reg, "--registry") if raw_reg is not None else None
    )
    if registry_was_configured is None:
        from ..paths import default_registry_path

        configured_registry = bool(os.environ.get("LOOPX_REGISTRY")) or (
            validated_registry is not None
            and str(raw_reg) != str(default_registry_path())
        )
    else:
        configured_registry = registry_was_configured
    resolved_registry = (
        registry_path if registry_path is not None else validated_registry
    )
    agy_registry = (
        str(resolved_registry.resolve())
        if agy_goal_id and configured_registry and resolved_registry is not None
        else None
    )
    raw_runtime_root = getattr(args, "runtime_root", None)
    resolved_runtime_root = (
        _require_directory_candidate(
            _require_non_empty_path(raw_runtime_root, "--runtime-root"),
            "--runtime-root",
        )
        if raw_runtime_root is not None
        else None
    )
    agy_runtime_root = (
        str(resolved_runtime_root.resolve())
        if agy_goal_id and resolved_runtime_root is not None
        else None
    )
    return agy_registry, agy_runtime_root


def _prepare_install_options(
    args: argparse.Namespace,
    *,
    execute: bool,
    registry_path: Path | None,
    registry_was_configured: bool | None,
) -> dict[str, object]:
    effective_cli_bin = _resolve_effective_cli_bin(args)
    pi_project = _require_directory_candidate(
        _require_non_empty_path(args.pi_project, "--pi-project"),
        "--pi-project",
    )
    agy_goal_id = _validate_optional_non_empty_text(
        getattr(args, "goal_id", None), "--goal-id"
    )
    agy_agent_id = _validate_optional_non_empty_text(
        getattr(args, "agent_id", None), "--agent-id"
    )
    agy_conversation_id = _validate_optional_non_empty_text(
        getattr(args, "conversation_id", None), "--conversation-id"
    )
    agy_registry, agy_runtime_root = _resolve_agy_binding_paths(
        args,
        agy_goal_id=agy_goal_id,
        registry_path=registry_path,
        registry_was_configured=registry_was_configured,
    )
    return {
        "execute": execute,
        "uninstall": bool(args.uninstall),
        "with_goal_bridge": bool(args.with_goal_bridge),
        "with_agy_mcp": bool(getattr(args, "with_agy_mcp", False)),
        "with_agy_hooks": bool(getattr(args, "with_agy_hooks", False)),
        "trust_codex_context_hooks": bool(getattr(args, "trust_codex_context_hooks", False)),
        "surfaces": args.surface,
        "cli_bin": effective_cli_bin,
        "include_legacy_aliases": not bool(args.no_legacy_aliases),
        "codex_home": _validate_optional_home_dir(args.codex_home, "--codex-home"),
        "claude_home": _validate_optional_home_dir(args.claude_home, "--claude-home"),
        "opencode_home": _validate_optional_home_dir(
            args.opencode_home, "--opencode-home"
        ),
        "gemini_home": _validate_optional_home_dir(args.gemini_home, "--gemini-home"),
        "cursor_home": _validate_optional_home_dir(args.cursor_home, "--cursor-home"),
        "zcode_home": _validate_optional_home_dir(
            getattr(args, "zcode_home", None), "--zcode-home"
        ),
        "agy_home": _validate_optional_home_dir(
            getattr(args, "agy_home", None), "--agy-home"
        ),
        "agy_goal_id": agy_goal_id,
        "agy_agent_id": agy_agent_id,
        "agy_conversation_id": agy_conversation_id,
        "agy_runtime_root": agy_runtime_root,
        "agy_registry": agy_registry,
        "pi_project": str(pi_project),
        "pi_scope": args.pi_scope,
    }


def _install_error_payload(
    *,
    operation: str,
    execute: bool,
    requested_surfaces: list[str],
    effective_surfaces: list[str],
    failure_phase: str,
    partial_write_possible: bool,
    reason: str,
) -> dict[str, object]:
    return {
        "ok": False,
        "schema_version": SLASH_COMMAND_INSTALL_SCHEMA_VERSION,
        "operation": operation,
        "execute": execute,
        "failure_phase": failure_phase,
        "partial_write_possible": partial_write_possible,
        "requested_surfaces": requested_surfaces,
        "effective_surfaces": effective_surfaces,
        "reason": reason,
    }


def handle_slash_commands_command(
    args: argparse.Namespace,
    *,
    output_format: FormatSelector,
    print_payload: PrintPayload,
    registry_path: Path | None = None,
    registry_was_configured: bool | None = None,
) -> int | None:
    if args.command != "slash-commands":
        return None
    if getattr(args, "trust_codex_context_hooks", False) and (not args.install or args.inspect or args.uninstall):
        print("--trust-codex-context-hooks requires --install", file=sys.stderr)
        return 2
    if args.inspect:
        if args.surface != ["pi"]:
            print("--inspect requires exactly --surface pi", file=sys.stderr)
            return 2
        if args.dry_run or args.with_goal_bridge:
            print(
                "--inspect cannot be combined with --dry-run or --with-goal-bridge",
                file=sys.stderr,
            )
            return 2
        try:
            pi_project = _require_directory_candidate(
                _require_non_empty_path(args.pi_project, "--pi-project"),
                "--pi-project",
            )
            payload: dict[str, object] = inspect_pi_installations(
                pi_project=str(pi_project)
            )
        except (ValueError, OSError) as exc:
            payload = {
                "ok": False,
                "schema_version": PI_INSTALLATION_SCHEMA_VERSION,
                "location": "invalid",
                "scopes": {},
                "duplicate_load_warning": None,
                "reason": str(exc),
            }
        print_payload(payload, output_format(args), _render_pi_markdown)
        return 0 if payload.get("ok") is True else 1
    if args.install or args.uninstall or args.dry_run:
        execute = bool((args.install or args.uninstall) and not args.dry_run)
        operation = "uninstall" if args.uninstall else "install"
        requested_surfaces = list(args.surface) if args.surface else ["all"]
        try:
            options = _prepare_install_options(
                args,
                execute=execute,
                registry_path=registry_path,
                registry_was_configured=registry_was_configured,
            )
        except (ValueError, OSError) as exc:
            payload = _install_error_payload(
                operation=operation,
                execute=execute,
                requested_surfaces=requested_surfaces,
                effective_surfaces=[],
                failure_phase="preflight_validation",
                partial_write_possible=False,
                reason=str(exc),
            )
        else:
            try:
                payload = install_slash_commands(**options)  # type: ignore[arg-type]
            except (ValueError, OSError) as exc:
                payload = _install_error_payload(
                    operation=operation,
                    execute=execute,
                    requested_surfaces=requested_surfaces,
                    effective_surfaces=_normalize_surfaces(args.surface),
                    failure_phase="execution",
                    partial_write_possible=execute,
                    reason=str(exc),
                )
        print_payload(payload, output_format(args), _render_install_markdown)
        return 0 if payload.get("ok") is True else 1
    try:
        cli_bin = _require_non_empty_text(args.cli_bin, "--cli-bin")
        payload = build_slash_command_catalog(
            cli_bin=cli_bin,
            include_legacy_aliases=not bool(args.no_legacy_aliases),
        )
    except ValueError as exc:
        payload = {
            "ok": False,
            "schema_version": SLASH_COMMAND_CATALOG_SCHEMA_VERSION,
            "reason": str(exc),
        }
    print_payload(payload, output_format(args), _render_catalog_markdown)
    return 0 if payload.get("ok") is True else 1
