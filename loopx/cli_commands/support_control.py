from __future__ import annotations

import argparse
import importlib
import os
import shlex
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..chat.server_defaults import DEFAULT_CHAT_HOST, DEFAULT_CHAT_PORT
    from ..cli_runtime import (
        _handle_registry_inspection_command,
        _register_registry_inspection_commands,
        _standalone_core,
    )
    from ..command_invocation import (
        cli_option_args,
        explicit_global_cli_argv,
        pin_cli_path,
    )
    from ..dashboard_launcher import launch_dashboard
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
    from ..runtime_activation import (
        replace_managed_loopx_chat as replace_existing_loopx_chat,
    )
    from ..status_server import (
        DEFAULT_STATUS_HOST,
        DEFAULT_STATUS_PATH,
        DEFAULT_STATUS_PORT,
        serve_status,
    )
    from .dsh_launch import handle_dsh_launch_command, register_dsh_launch_command
    from .support_control_backup import (
        handle_backup_state_command,
        register_backup_state_command,
    )
    from .support_control_chat import (
        chat_server_options,
        register_chat_and_dashboard_commands,
    )
    from .support_control_chat_endpoint import handle_chat_endpoint_command
    from .support_control_heartbeat_registration import (
        register_heartbeat_control_commands,
    )
    from .support_control_promotion import (
        handle_promotion_control_command,
        register_promotion_control_commands,
    )
    from .support_control_registry import explicit_global_registry
    from .support_control_supervisor import (
        handle_supervisor_control_command,
        register_supervisor_control_commands,
    )
    from .support_control_update import (
        handle_update_command,
        register_update_command,
    )

SUPERVISOR_CONTROL_COMMANDS = {
    "supervisor-event",
    "supervisor-observe",
    "supervisor-prompt",
}
UPDATE_CONTROL_COMMANDS = {"update", "upgrade"}
_PROMOTION_CONTROL_COMMANDS = {
    "promotion-gate",
    "promotion-readiness",
    "upgrade-plan",
}

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "_handle_registry_inspection_command": (
        "..cli_runtime",
        "_handle_registry_inspection_command",
    ),
    "_register_registry_inspection_commands": (
        "..cli_runtime",
        "_register_registry_inspection_commands",
    ),
    "_standalone_core": ("..cli_runtime", "_standalone_core"),
    "cli_option_args": ("..command_invocation", "cli_option_args"),
    "explicit_global_cli_argv": ("..command_invocation", "explicit_global_cli_argv"),
    "pin_cli_path": ("..command_invocation", "pin_cli_path"),
    "DEFAULT_CHAT_HOST": ("..chat.server_defaults", "DEFAULT_CHAT_HOST"),
    "DEFAULT_CHAT_PORT": ("..chat.server_defaults", "DEFAULT_CHAT_PORT"),
    "launch_dashboard": ("..dashboard_launcher", "launch_dashboard"),
    "replace_existing_loopx_chat": (
        "..runtime_activation",
        "replace_managed_loopx_chat",
    ),
    "render_heartbeat_pre_quota_markdown": (
        "..heartbeat_prequota",
        "render_heartbeat_pre_quota_markdown",
    ),
    "run_heartbeat_pre_quota": ("..heartbeat_prequota", "run_heartbeat_pre_quota"),
    "KIRO_CLI_BIN": ("..hosts.kiro_cli", "KIRO_CLI_BIN"),
    "default_public_scan_root": ("..paths", "default_public_scan_root"),
    "inspect_registry": ("..registry", "inspect_registry"),
    "inspect_registry_boundary": ("..registry", "inspect_registry_boundary"),
    "render_registry_boundary_markdown": (
        "..registry",
        "render_registry_boundary_markdown",
    ),
    "render_registry_markdown": ("..registry", "render_registry_markdown"),
    "DEFAULT_STATUS_HOST": ("..status_server", "DEFAULT_STATUS_HOST"),
    "DEFAULT_STATUS_PATH": ("..status_server", "DEFAULT_STATUS_PATH"),
    "DEFAULT_STATUS_PORT": ("..status_server", "DEFAULT_STATUS_PORT"),
    "serve_status": ("..status_server", "serve_status"),
    "handle_backup_state_command": (
        ".support_control_backup",
        "handle_backup_state_command",
    ),
    "register_backup_state_command": (
        ".support_control_backup",
        "register_backup_state_command",
    ),
    "chat_server_options": (".support_control_chat", "chat_server_options"),
    "register_chat_and_dashboard_commands": (
        ".support_control_chat",
        "register_chat_and_dashboard_commands",
    ),
    "handle_chat_endpoint_command": (
        ".support_control_chat_endpoint",
        "handle_chat_endpoint_command",
    ),
    "handle_dsh_launch_command": (".dsh_launch", "handle_dsh_launch_command"),
    "register_dsh_launch_command": (".dsh_launch", "register_dsh_launch_command"),
    "register_heartbeat_control_commands": (
        ".support_control_heartbeat_registration",
        "register_heartbeat_control_commands",
    ),
    "handle_promotion_control_command": (
        ".support_control_promotion",
        "handle_promotion_control_command",
    ),
    "register_promotion_control_commands": (
        ".support_control_promotion",
        "register_promotion_control_commands",
    ),
    "explicit_global_registry": (".support_control_registry", "explicit_global_registry"),
    "handle_supervisor_control_command": (
        ".support_control_supervisor",
        "handle_supervisor_control_command",
    ),
    "register_supervisor_control_commands": (
        ".support_control_supervisor",
        "register_supervisor_control_commands",
    ),
    "handle_update_command": (".support_control_update", "handle_update_command"),
    "register_update_command": (".support_control_update", "register_update_command"),
}


def _ensure_lazy_exports(*names: str) -> None:
    module_cache: dict[str, Any] = {}
    module_globals = globals()
    for name in names:
        if name in module_globals:
            continue
        module_name, attr_name = _LAZY_EXPORTS[name]
        module = module_cache.get(module_name)
        if module is None:
            module = importlib.import_module(module_name, __package__)
            module_cache[module_name] = module
        module_globals[name] = getattr(module, attr_name)


def __getattr__(name: str) -> Any:
    if name in _LAZY_EXPORTS:
        _ensure_lazy_exports(name)
        return globals()[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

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
    _ensure_lazy_exports(
        "register_backup_state_command",
        "register_heartbeat_control_commands",
        "register_supervisor_control_commands",
        "register_promotion_control_commands",
        "register_update_command",
        "register_dsh_launch_command",
        "_register_registry_inspection_commands",
        "register_chat_and_dashboard_commands",
    )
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
    from ..chat.server import serve_chat as start_chat

    start_chat(**options)


def register_serve_status_command(subparsers: argparse._SubParsersAction) -> None:
    _ensure_lazy_exports(
        "DEFAULT_STATUS_HOST",
        "DEFAULT_STATUS_PATH",
        "DEFAULT_STATUS_PORT",
        "default_public_scan_root",
    )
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


def _workbench_bundle_installed() -> bool:
    source_root = Path(__file__).resolve().parents[2]
    explicit = os.environ.get("LOOPX_WORKBENCH_DIR")
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    else:
        if bundled := os.environ.get("LOOPX_WORKBENCH_BUNDLED_DIR"):
            candidates.append(Path(bundled).expanduser())
        if wb_home := os.environ.get("LOOPX_WORKBENCH_HOME"):
            candidates.append(Path(wb_home).expanduser() / "apps" / "workbench")
        if loochat_home := os.environ.get("LOOCHAT_HOME"):
            candidates.append(Path(loochat_home).expanduser() / "apps" / "workbench")
        candidates.append(source_root / "apps" / "workbench")
        home = Path.home()
        candidates.append(home / ".local" / "share" / "loopx-workbench" / "apps" / "workbench")
        candidates.append(home / ".local" / "share" / "loochat" / "apps" / "workbench")
    return any((candidate / "packages" / "daemon" / "package.json").is_file() for candidate in candidates)


def _is_eligible_workbench_workdir(
    raw_path: str,
    *,
    original_path: str | Path | None = None,
) -> bool:
    """Return True iff `raw_path` satisfies Workbench `projectDirectory()` rules.

    `loopx workbench start --workdir` requires an existing individual project
    directory (never a regular file, missing path, filesystem root, `$HOME`,
    ancestor of `$HOME`, comma-containing path, or leading/trailing whitespace)
    whose filesystem target matches `original_path` (`samefile`). File
    `--scan-path` inputs keep exact file scan semantics and never widen to
    their parent directory.
    """
    if not raw_path or raw_path.strip() != raw_path:
        return False
    if original_path is not None:
        orig_text = str(original_path)
        if not orig_text or orig_text.strip() != orig_text:
            return False
    try:
        expanded = Path(raw_path).expanduser()
        if not expanded.exists() or not expanded.is_dir():
            return False
        resolved = expanded.resolve(strict=True)
        if original_path is not None:
            orig_expanded = Path(original_path).expanduser()
            if (
                not orig_expanded.exists()
                or not orig_expanded.is_dir()
                or not os.path.samefile(orig_expanded, resolved)
            ):
                return False
        home = Path.home().expanduser().resolve(strict=True)
    except OSError:
        return False
    resolved_str = str(resolved)
    home_str = str(home)
    if (
        not resolved.is_dir()
        or "," in resolved_str
        or resolved_str.strip() != resolved_str
        or resolved == resolved.parent
        or resolved == home
        or home_str.startswith(resolved_str.rstrip(os.sep) + os.sep)
    ):
        return False
    return True


def _dashboard_scan_root_was_supplied(args: argparse.Namespace) -> bool:
    if hasattr(args, "scan_root_supplied"):
        return bool(getattr(args, "scan_root_supplied"))
    _ensure_lazy_exports("default_public_scan_root")
    raw_scan_root = getattr(args, "scan_root", None)
    return bool(
        isinstance(raw_scan_root, str)
        and raw_scan_root
        and raw_scan_root != default_public_scan_root()
    )


def _resolve_dashboard_inputs(
    args: argparse.Namespace,
    *,
    registry_path: Path | None,
    strict_registry: bool,
) -> tuple[Path | None, str | None, list[tuple[str, str]], list[Path]]:
    _ensure_lazy_exports("explicit_global_registry", "pin_cli_path")
    """Resolve the shared effective registry and scan targets for `loopx dashboard`.

    Both deprecation guidance and `--legacy` startup call this helper so
    `--global-registry` precedence (over `--registry` and `LOOPX_REGISTRY`),
    explicit `--scan-path` / `--scan-root` preservation, relative-path pinning
    (without folding `..` before filesystem symlink resolution), and implicit
    default `scan_root` handling never diverge.
    """
    use_global_registry = bool(getattr(args, "global_registry", False))
    registry_override: str | None = None
    effective_registry_path: Path | None = registry_path
    if use_global_registry:
        try:
            global_reg = explicit_global_registry(
                getattr(args, "runtime_root", None),
                registry_path=registry_path,
            )
            effective_registry_path = global_reg
            registry_override = pin_cli_path(global_reg)
        except (OSError, ValueError):
            if strict_registry:
                raise
            registry_override = "@host-global"

    raw_scan_paths = [
        str(item)
        for item in (getattr(args, "scan_path", []) or [])
        if str(item)
    ]
    raw_scan_root = getattr(args, "scan_root", None)
    if raw_scan_paths:
        explicit_scan_pairs = [(item, pin_cli_path(item)) for item in raw_scan_paths]
    elif _dashboard_scan_root_was_supplied(args) and raw_scan_root and str(raw_scan_root):
        raw_root_text = str(raw_scan_root)
        explicit_scan_pairs = [(raw_root_text, pin_cli_path(raw_root_text))]
    else:
        explicit_scan_pairs = []

    if explicit_scan_pairs:
        launcher_scan_roots = [Path(pinned) for _raw, pinned in explicit_scan_pairs]
    elif raw_scan_root:
        launcher_scan_roots = [Path(str(raw_scan_root)).expanduser()]
    else:
        launcher_scan_roots = []

    return (
        effective_registry_path,
        registry_override,
        explicit_scan_pairs,
        launcher_scan_roots,
    )


def _inspect_dashboard_migration(
    args: argparse.Namespace,
    *,
    registry_path: Path | None = None,
    registry_was_supplied: bool = False,
) -> dict[str, object]:
    _ensure_lazy_exports(
        "_standalone_core",
        "explicit_global_cli_argv",
        "cli_option_args",
        "DEFAULT_CHAT_HOST",
        "DEFAULT_CHAT_PORT",
    )
    from urllib.parse import quote
    from .workbench import workbench_cli_is_available

    workbench_cli_available = workbench_cli_is_available(standalone_core=_standalone_core())
    workbench_installed = workbench_cli_available and _workbench_bundle_installed()
    (
        effective_registry_path,
        registry_override,
        explicit_scan_pairs,
        _launcher_scan_roots,
    ) = _resolve_dashboard_inputs(
        args,
        registry_path=registry_path,
        strict_registry=False,
    )
    scan_paths = [pinned for _raw, pinned in explicit_scan_pairs]
    workbench_workdir_compatible = all(
        _is_eligible_workbench_workdir(pinned, original_path=raw)
        for raw, pinned in explicit_scan_pairs
    )
    goal_id = getattr(args, "goal_id", None)
    use_global_registry = bool(getattr(args, "global_registry", False))
    global_prefix = explicit_global_cli_argv(
        args,
        registry_path=effective_registry_path,
        registry_was_supplied=registry_was_supplied,
        registry_override=registry_override,
    )
    focus_goal_hash = (
        f"#/goals/{quote(str(goal_id).strip(), safe='')}/overview"
        if isinstance(goal_id, str) and goal_id.strip()
        else None
    )
    file_check_command: str | None = None

    if workbench_cli_available and workbench_workdir_compatible:
        rec_parts = [*global_prefix, "workbench", "start", "--with-core"]
        for item in scan_paths:
            rec_parts.extend(cli_option_args("--workdir", item))
        recommended_command = shlex.join(rec_parts)
    else:
        rec_parts = [*global_prefix, "chat"]
        if use_global_registry:
            rec_parts.append("--global-registry")
        if goal_id:
            rec_parts.extend(cli_option_args("--goal-id", str(goal_id)))
        for item in scan_paths:
            rec_parts.extend(cli_option_args("--scan-path", item))
        if getattr(args, "host", DEFAULT_CHAT_HOST) != DEFAULT_CHAT_HOST:
            rec_parts.extend(cli_option_args("--host", str(args.host)))
        if getattr(args, "port", DEFAULT_CHAT_PORT) != DEFAULT_CHAT_PORT:
            rec_parts.extend(["--port", str(args.port)])
        if getattr(args, "no_open", False):
            rec_parts.append("--no-open")
        recommended_command = shlex.join(rec_parts)
        if not workbench_workdir_compatible and scan_paths:
            check_parts = [*global_prefix, "check"]
            for item in scan_paths:
                check_parts.extend(cli_option_args("--scan-path", item))
            file_check_command = shlex.join(check_parts)

    legacy_parts = [*global_prefix, "dashboard", "--legacy"]
    if use_global_registry:
        legacy_parts.append("--global-registry")
    if goal_id:
        legacy_parts.extend(cli_option_args("--goal-id", str(goal_id)))
    for item in scan_paths:
        legacy_parts.extend(cli_option_args("--scan-path", item))
    if getattr(args, "host", DEFAULT_CHAT_HOST) != DEFAULT_CHAT_HOST:
        legacy_parts.extend(cli_option_args("--host", str(args.host)))
    if getattr(args, "port", DEFAULT_CHAT_PORT) != DEFAULT_CHAT_PORT:
        legacy_parts.extend(["--port", str(args.port)])
    if getattr(args, "no_open", False):
        legacy_parts.append("--no-open")
    legacy_fallback_command = shlex.join(legacy_parts)

    if not workbench_workdir_compatible:
        next_action = (
            "`--scan-path` includes a file or non-project path that `loopx workbench start --workdir` "
            f"cannot accept without widening scope; run `{recommended_command}` to preserve the exact "
            f"`--scan-path` target in Goal Studio"
            + (f", `{file_check_command}` for a one-shot boundary check" if file_check_command else "")
            + f", or `{legacy_fallback_command}` as an explicit temporary fallback."
        )
    elif workbench_cli_available and workbench_installed:
        next_action = (
            f"Run `{recommended_command}` to open LoopX Workbench"
            + (f" (focus `{focus_goal_hash}`)." if focus_goal_hash else ".")
        )
    elif workbench_cli_available:
        next_action = (
            f"Workbench app bundle was not found in default paths; install Workbench or pass "
            f"`--workbench-dir <path>` to `{recommended_command}`, or use `loopx chat` / `{legacy_fallback_command}`."
        )
    else:
        next_action = (
            f"Standalone loopx-core does not bundle `loopx workbench`; run `{recommended_command}` for Goal Studio "
            f"or install the full LoopX release for `loopx workbench start --with-core`."
        )

    result: dict[str, object] = {
        "workbench_cli_available": workbench_cli_available,
        "workbench_installed": workbench_installed,
        "workbench_workdir_compatible": workbench_workdir_compatible,
        "recommended_command": recommended_command,
        "legacy_fallback_command": legacy_fallback_command,
        "next_action": next_action,
    }
    if file_check_command is not None:
        result["file_check_command"] = file_check_command
    if focus_goal_hash is not None:
        result["focus_goal_hash"] = focus_goal_hash
    return result


def _dashboard_deprecated_markdown(payload: dict[str, object]) -> str:
    lines = [
        "# LoopX dashboard is deprecated",
        "",
        f"- recommended command: `{payload.get('recommended_command')}`",
        f"- error: {payload.get('error')}",
    ]
    if payload.get("file_check_command"):
        lines.append(f"- file boundary check: `{payload['file_check_command']}`")
    if payload.get("next_action"):
        lines.append(f"- next action: {payload['next_action']}")
    if payload.get("legacy_fallback_command"):
        lines.append(f"- legacy fallback: `{payload['legacy_fallback_command']}`")
    return "\n".join(lines)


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
        _ensure_lazy_exports("handle_chat_endpoint_command")
        return handle_chat_endpoint_command(
            args,
            registry_path=registry_path,
            print_payload=print_payload,
        )

    if args.command == "lark-bridge":
        from .lark_bridge import handle_lark_bridge_command
        return handle_lark_bridge_command(args, print_payload=print_payload, output_format=output_format)

    if args.command == "workbench":
        import os
        from .workbench import handle_workbench_command
        registry_configured = registry_was_supplied or bool(os.environ.get("LOOPX_REGISTRY", "").strip())
        return handle_workbench_command(args, print_payload=print_payload, output_format=output_format,
                                        explicit_registry=registry_path if registry_configured else None)

    if args.command == "dsh-launch":
        _ensure_lazy_exports("handle_dsh_launch_command")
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
        _ensure_lazy_exports("handle_backup_state_command")
        return handle_backup_state_command(
            args,
            registry_path=registry_path,
            print_payload=print_payload,
            output_format=output_format,
        )

    if args.command == "heartbeat-prequota":
        _ensure_lazy_exports(
            "run_heartbeat_pre_quota",
            "render_heartbeat_pre_quota_markdown",
            "explicit_global_registry",
        )
        from .support_control_heartbeat import handle_heartbeat_prequota_command

        return handle_heartbeat_prequota_command(
            args, registry_path=registry_path,
            registry_was_supplied=registry_was_supplied,
            print_payload=print_payload, output_format=output_format,
            runner=run_heartbeat_pre_quota,
            markdown_renderer=render_heartbeat_pre_quota_markdown,
            global_registry_resolver=explicit_global_registry,
        )

    if args.command in SUPERVISOR_CONTROL_COMMANDS:
        _ensure_lazy_exports("handle_supervisor_control_command")
        supervisor_result = handle_supervisor_control_command(
            args,
            registry_path=registry_path,
            registry_was_supplied=registry_was_supplied,
            print_payload=print_payload,
            output_format=output_format,
        )
        if supervisor_result is not None:
            return supervisor_result

    if args.command in _PROMOTION_CONTROL_COMMANDS:
        _ensure_lazy_exports("handle_promotion_control_command")
        promotion_result = handle_promotion_control_command(
            args,
            registry_path=registry_path,
            print_payload=print_payload,
            output_format=output_format,
        )
        if promotion_result is not None:
            return promotion_result

    if args.command in UPDATE_CONTROL_COMMANDS:
        _ensure_lazy_exports("handle_update_command")
        return handle_update_command(
            args,
            registry_path=registry_path,
            registry_was_supplied=registry_was_supplied,
            print_payload=print_payload,
            output_format=output_format,
        )

    if args.command in {"registry", "registry-boundary"}:
        _ensure_lazy_exports(
            "_handle_registry_inspection_command",
            "inspect_registry",
            "render_registry_markdown",
            "inspect_registry_boundary",
            "render_registry_boundary_markdown",
        )
        return _handle_registry_inspection_command(
            args, registry_path=registry_path, print_payload=print_payload,
            inspect_registry=inspect_registry, render_registry_markdown=render_registry_markdown,
            inspect_registry_boundary=inspect_registry_boundary,
            render_registry_boundary_markdown=render_registry_boundary_markdown,
        )

    if args.command == "serve-status":
        _ensure_lazy_exports("explicit_global_registry", "serve_status")
        try:
            status_registry_path = (
                explicit_global_registry(args.runtime_root, registry_path=registry_path)
                if args.global_registry
                else registry_path
            )
            scan_roots = [Path(item).expanduser() for item in args.scan_path]
            if not scan_roots:
                scan_roots = [Path(args.scan_root).expanduser()]
            serve_status(
                registry_path=status_registry_path,
                runtime_root_override=args.runtime_root,
                scan_roots=scan_roots,
                limit=max(0, args.limit),
                host=args.host,
                port=args.port,
                status_path=args.path,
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
            print_payload(payload, args.format, _start_failure_markdown("serve-status"))
            return 1
        return 0

    if args.command == "dashboard":
        fmt = output_format(args)
        if not bool(getattr(args, "legacy", False)):
            migration = _inspect_dashboard_migration(
                args,
                registry_path=registry_path,
                registry_was_supplied=registry_was_supplied,
            )
            recommended_command = str(migration["recommended_command"])
            legacy_fallback_command = str(migration["legacy_fallback_command"])
            payload = {
                "ok": False,
                "schema_version": "loopx_dashboard_start_v0",
                "deprecated": True,
                "started": False,
                "error_code": "dashboard_deprecated",
                **migration,
                "error": (
                    f"`loopx dashboard` is deprecated and does not start the legacy browser UI by default. "
                    f"Use `{recommended_command}` instead, or pass `--legacy` (`{legacy_fallback_command}`) "
                    "as an explicit temporary fallback."
                ),
            }
            print_payload(payload, fmt, _dashboard_deprecated_markdown)
            return 1
        try:
            _ensure_lazy_exports(
                "launch_dashboard",
                "DEFAULT_CHAT_HOST",
                "DEFAULT_CHAT_PORT",
                "KIRO_CLI_BIN",
            )
            (
                resolved_dashboard_registry,
                _registry_override,
                _explicit_scan_targets,
                scan_roots,
            ) = _resolve_dashboard_inputs(
                args,
                registry_path=registry_path,
                strict_registry=True,
            )
            assert resolved_dashboard_registry is not None
            return launch_dashboard(
                registry_path=resolved_dashboard_registry,
                runtime_root_override=args.runtime_root,
                scan_roots=scan_roots,
                limit=max(0, getattr(args, "limit", 20)),
                host=getattr(args, "host", DEFAULT_CHAT_HOST),
                port=getattr(args, "port", DEFAULT_CHAT_PORT),
                goal_id=getattr(args, "goal_id", None),
                codex_bin=getattr(args, "codex_bin", "codex"),
                claude_bin=getattr(args, "claude_bin", "claude"),
                kiro_cli_bin=getattr(args, "kiro_cli_bin", KIRO_CLI_BIN),
                lark_cli_bin=getattr(args, "lark_cli_bin", None),
                assets_dir=Path(args.assets_dir).expanduser().resolve()
                if getattr(args, "assets_dir", None)
                else None,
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
            print_payload(payload, fmt, _start_failure_markdown("dashboard"))
            return 1

    if args.command == "chat":
        _ensure_lazy_exports("chat_server_options", "replace_existing_loopx_chat")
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
