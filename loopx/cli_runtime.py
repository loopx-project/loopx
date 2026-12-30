from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from typing import Any, NoReturn

from . import __version__
from .cli_commands.summary_all_registration import GLOBAL_READ_COMMANDS
from .paths import default_registry_path, global_registry_path, select_default_runtime_root


HOST_GLOBAL_REGISTRY_SELECTOR = "@host-global"


GLOBAL_OPTIONS_WITH_VALUE = frozenset({"--registry", "--runtime-root", "--format", "--cli-bin"})
GLOBAL_OPTIONS_WITH_EQUALS = tuple(
    f"{option}=" for option in sorted(GLOBAL_OPTIONS_WITH_VALUE)
)

_REGISTRY_OPTIONAL_COMMANDS = frozenset(
    {
        "bootstrap",
        "bootstrap-command-pack",
        "agent-onboard",
        "connect",
        "codex-cli-bootstrap-message",
        "commands",
        "demo",
        "doctor",
        "dsh-launch",
        "first-run-report",
        "usage-ping",
        "performance-diagnosis",
        "preset",
        "integration-branch",
        "new-project-prompt",
        "resolve-agent-thread",
        "resolve-peer-route",
        "start-goal",
        "slash-commands",
        "workflow-skills",
        "heartbeat-prompt",
        "supervisor-event",
        "supervisor-observe",
        "supervisor-prompt",
        "sync-global",
        "uninstall-project",
        "version",
        "lark-bridge",
        "workbench",
        "host-mode-plan",
        "migrate-local-state",
    }
)

_STATUS_COMMANDS = frozenset({"check", "status", "diagnose", "review-packet"})
PROJECT_LIFECYCLE_COMMANDS = {
    "refresh-state", "checkpoint-context", "read-only-map", "reward", "operator-gate",
}
# Existing CLI vocabulary; this group selects loading, not registry authority.
_REGISTRY_INSPECTION_COMMANDS = frozenset({"registry", "registry-boundary"})
_SELECTED_COMMANDS = _STATUS_COMMANDS | GLOBAL_READ_COMMANDS | PROJECT_LIFECYCLE_COMMANDS | _REGISTRY_INSPECTION_COMMANDS | {
    "todo", "quota", "task-lease", "change-window", "delegation", "turn", "doctor", "commands", "version",
    "bootstrap", "connect", "configure-goal", "start-goal", "bootstrap-command-pack", "agent-onboard",
    "register-agent", "bind-agent-thread",
    "authority-archive", "remote-authority", "coordination-shadow", "extension", "slash-commands", "workflow-skills",
    "manager-inbox", "lark-inbox",
    "agent-context", "agent-directory", "agent-capabilities",
    "handoff", "handoff-mode", "automation-cadence",
    "performance-diagnosis",
    "heartbeat-prompt",
    "heartbeat-prequota",
    "goal-acceptance",
    "goal-lifecycle",
    "host-mode-plan",
    "capability",
    "workbench",
    "history",
}
# Retired from Core-only suppression once Explore CLI ships via RESEARCH_DISTRIBUTION.
# Full-install selected commands bypass the eager full-CLI facade while
# preserving standalone-core distribution checks and install-hint refusals.
_WORKSPACE_CHAT_COMMANDS = frozenset({"chat", "chat-endpoint", "dashboard"})
_WORKSPACE_COMMANDS = _WORKSPACE_CHAT_COMMANDS | {"serve-status"}
_FULL_INSTALL_SELECTED_COMMANDS: frozenset[str] = frozenset(
    {
        "explore",
        "canary",
        "pr-review",
        "benchmark",
        "issue-fix",
        "material-lifecycle",
        "content-ops",
        "value-connectors",
        "deepresearch",
        "external-evidence",
        "agent-turn-recall",
        "preset",
        "upgrade-plan",
    }
) | _WORKSPACE_CHAT_COMMANDS
# Existing CLI vocabulary; this set chooses loading, not operation authority.
_CAPABILITY_DISCOVERY_COMMANDS = frozenset({"list", "show"})
_CORE_UPDATE_COMMANDS = frozenset({"update", "upgrade"})
_CORE_BACKUP_COMMANDS = frozenset({"backup-state", "configuration-backup"})


# Above this many choices an invalid-choice error names the closest match
# instead of repeating every choice. Without a close match, show a bounded
# command family or an indexed action list alongside the full lookup.
_INLINE_CHOICE_LIMIT = 12
_INLINE_INDEX_BYTES = 160
# A usage line longer than this (24 of 470 parsers; `todo` and `quota` exceed
# 4 KB) is replaced in error output by a pointer to the command's --help.
_ERROR_USAGE_LIMIT = 1000
_ARGUMENT_VALIDATOR_FORMATTER = argparse.HelpFormatter(prog="", width=80)
_STDLIB_VALIDATOR_FORMATTER_CLASSES = (
    argparse.HelpFormatter,
    argparse.RawDescriptionHelpFormatter,
    argparse.RawTextHelpFormatter,
    argparse.ArgumentDefaultsHelpFormatter,
)


class LoopXArgumentParser(argparse.ArgumentParser):
    """Require complete option names across the automation-facing CLI."""

    def __init__(self, *args, **kwargs) -> None:
        kwargs.setdefault("allow_abbrev", False)
        super().__init__(*args, **kwargs)

    def add_argument(self, *args: Any, **kwargs: Any) -> argparse.Action:
        if self.formatter_class not in _STDLIB_VALIDATOR_FORMATTER_CLASSES:
            return super().add_argument(*args, **kwargs)
        previous = self.__dict__.get("_validating_argument_metavar", False)
        self._validating_argument_metavar = True
        try:
            return super().add_argument(*args, **kwargs)
        finally:
            self._validating_argument_metavar = previous

    def _get_formatter(self, *args: Any, **kwargs: Any) -> argparse.HelpFormatter:
        if self.__dict__.get("_validating_argument_metavar"):
            return _ARGUMENT_VALIDATOR_FORMATTER
        return super()._get_formatter(*args, **kwargs)

    def _hint_prog(self) -> str:
        """Keep short PATH launches, but never redirect a hint to another install."""
        script = sys.argv[0] if sys.argv else ""
        name = self.prog.partition(" ")[0]
        if (name not in ("loopx", "loopx.exe") or os.path.basename(script) != name
                or not os.path.dirname(script)):
            return self.prog
        import shutil

        from .install_contract import render_host_cli_command

        # Windows console wrappers can strip .exe from argv[0].
        if os.name == "nt" and not script.endswith(".exe"):
            script += ".exe"
        if shutil.which(name) == script:
            return self.prog
        return render_host_cli_command([script]) + self.prog[len(name):]

    def error(self, message: str) -> NoReturn:
        usage = self.format_usage()
        if len(usage) > _ERROR_USAGE_LIMIT:
            usage = f"usage: {self.prog} [options]  (see: {self._hint_prog()} --help)\n"
        self.exit(2, f"{usage}{self.prog}: error: {message}\n")

    def _check_value(self, action: argparse.Action, value: Any) -> None:
        choices = action.choices
        if choices is None or value in choices:
            return
        import difflib

        names = [str(choice) for choice in choices]
        close = difflib.get_close_matches(str(value), names, n=3)
        if not names:
            detail = f"see: {self._hint_prog()} --help"
        elif len(names) > _INLINE_CHOICE_LIMIT:
            root = getattr(action, "_loopx_root_commands", False)
            lookup = "commands --registered" if root else "--help"
            detail = f"{len(names)} choices; see: {self._hint_prog()} {lookup}"
            if not close:
                # Use the current parser's registrations, never aliases or a
                # guessed operation. Other enums keep the compact diagnostic.
                help_action = self._option_string_actions.get("--help")
                index = ""
                if root and value:
                    family = sorted(name for name in names if name.startswith(f"{value}-"))
                    if family:
                        index = "Related commands: " + " ".join(family)
                elif (
                    getattr(help_action, "show_index", False)
                    and action.dest == getattr(help_action, "command_dest", None)
                ):
                    index = "Actions: " + " ".join(names)
                if index and len(index.encode()) <= _INLINE_INDEX_BYTES:
                    detail = f"{index}; {detail}"
        else:
            detail = f"choose from {', '.join(map(repr, names))}"
        suggestion = f"; did you mean {' or '.join(map(repr, close))}?" if close else ""
        raise argparse.ArgumentError(action, f"invalid choice: {value!r} ({detail}){suggestion}")


class _SelectedParseRejected(Exception):
    """A usage error from a command-specific parser."""

    def __init__(self, parser: LoopXArgumentParser, message: str) -> None:
        super().__init__(message)
        self.parser = parser


class _SelectedArgumentParser(LoopXArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise _SelectedParseRejected(self, message)


def report_json_text(payload: object) -> str:
    r"""Encode one machine report as strictly UTF-8 decodable JSON.

    Ordinary text keeps its literal spelling. A report can still carry a code
    point no UTF-8 stream can encode - the lone surrogate that spells one
    undecodable path byte inside a structured identity. Those become ``\uXXXX``
    escapes, which JSON reads back as the same value, so identity round trips
    and the report stays parseable byte for byte.
    """

    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


def print_payload(
    payload: dict[str, object],
    fmt: str,
    markdown_renderer: Callable[[dict[str, object]], str],
) -> None:
    from .usage_ping import capture_result
    capture_result(payload)
    if fmt == "json":
        # JSON is the machine contract; retain every value and remove only
        # presentation whitespace. Human-readable output remains Markdown.
        print(report_json_text(payload), flush=True)
    else:
        print(markdown_renderer(payload), flush=True)


def add_subcommand_format(arg_parser: argparse.ArgumentParser) -> None:
    arg_parser.add_argument(
        "--format",
        dest="subcommand_format",
        choices=["markdown", "json"],
        help="Output format for this subcommand. Equivalent to global --format before the command.",
    )


def output_format(args: argparse.Namespace, *local_dests: str) -> str:
    for dest in (*local_dests, "subcommand_format"):
        value = getattr(args, dest, None)
        if value:
            return str(value)
    return str(getattr(args, "format", None) or "markdown")


def resolve_global_output_format(args: argparse.Namespace) -> str:
    if getattr(args, "format", None):
        return str(args.format)
    if args.command == "manager-inbox":
        return "json"
    if args.command == "quota" and getattr(args, "quota_command", None) == "should-run":
        return "json"
    return "markdown"


def _module_invocation_prog() -> str | None:
    """Name a module launch by the command that re-runs it.

    Before Python 3.14 argparse names `python -m loopx.cli` after the file
    (`cli.py`), so a usage or `--help` hint copied from an error cannot run.
    Console scripts and other launches keep argparse's own name.
    """
    main = sys.modules.get("__main__")
    spec = getattr(main, "__spec__", None)
    module = getattr(spec, "name", None)
    if not isinstance(module, str) or not module.startswith("loopx") or not sys.executable:
        return None
    from .install_contract import render_host_cli_command

    module = module.removesuffix(".__main__")
    return render_host_cli_command([sys.executable, "-m", module])


def build_cli_parser(
    *, parser_class: type[LoopXArgumentParser] = LoopXArgumentParser
) -> tuple[LoopXArgumentParser, argparse._SubParsersAction]:
    """Build the one canonical global grammar and return its command registrar."""

    prog = _module_invocation_prog()
    parser = parser_class(description="LoopX control-plane helper.", **({"prog": prog} if prog else {}))
    parser.add_argument("--version", action="version", version=f"loopx {__version__}")
    parser.add_argument(
        "--registry",
        default=str(default_registry_path()),
        help="Registry path, or @host-global for this host's selected default global registry.",
    )
    parser.add_argument("--runtime-root", help="Override registry common_runtime_root.")
    parser.add_argument("--format", choices=["markdown", "json"])
    from .command_invocation import validate_cli_bin
    parser.add_argument(
        "--cli-bin", dest="control_cli_bin", type=validate_cli_bin,
        help="Preserve this executable name/path in generated control commands; does not execute it or change permissions.",
    )
    # Only the selected root lacks the full command list. Its children use
    # the canonical grammar and can render their own errors without a reparse.
    child_class = LoopXArgumentParser if parser_class is _SelectedArgumentParser else parser_class
    # The complete name list is `commands --registered`, read from this parser.
    # Spelling every command into each usage line made one mistyped word print
    # several kilobytes. `loopx --help` stays the short home page.
    subparsers = parser.add_subparsers(
        dest="command",
        required=True,
        parser_class=child_class,
        metavar="<command>",
    )
    setattr(subparsers, "_loopx_root_commands", True)
    return parser, subparsers


def user_supplied_registry(argv: list[str] | None) -> bool:
    values = sys.argv[1:] if argv is None else argv
    return any(value == "--registry" or value.startswith("--registry=") for value in values)


def _static_plan_batch_schema_request(args: argparse.Namespace) -> bool:
    """True when plan-batch --schema has no --text and reads no Goal state."""

    return (
        getattr(args, "command", None) == "todo"
        and getattr(args, "todo_command", None) == "plan-batch"
        and bool(getattr(args, "schema", False))
        and getattr(args, "text", None) is None
    )


def resolve_cli_registry(
    args: argparse.Namespace, raw_argv: list[str]
) -> tuple[Path, bool]:
    """Resolve the shared registry path after canonical argument parsing."""

    registry_path = Path(args.registry).expanduser()
    registry_was_configured = user_supplied_registry(raw_argv) or bool(
        os.environ.get("LOOPX_REGISTRY")
    )
    if args.command == "update" and getattr(args, "update_action", None) == "activate":
        # Service activation reads its route from the loaded original manager.

        return registry_path, registry_was_configured
    if args.command == "quota" and getattr(args, "quota_command", None) in {"context-read", "context-project", "replan-view"}:
        from .cli_commands.context_machine import has_explicit_context_read_source

        # Saved views own source validation (including missing references) and
        # native-session scope; machine defaults keep their separate route owner.
        if args.quota_command in {"context-project", "replan-view"} or has_explicit_context_read_source(args):
            return registry_path, registry_was_configured
    if _static_plan_batch_schema_request(args):
        # Static plan-batch schema reads no Goal or runtime-root state;
        # option validation still runs in handle_todo_command.
        return registry_path, registry_was_configured
    if args.command == "preset":
        # Beginner preset catalog/rendering is static and reads no registry or
        # runtime-root state; dual-registry conflicts must not break it.
        return registry_path, registry_was_configured
    if str(args.registry) == HOST_GLOBAL_REGISTRY_SELECTOR:
        try:
            runtime_root = (
                Path(args.runtime_root).expanduser()
                if args.runtime_root
                else select_default_runtime_root()
            )
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc
        return global_registry_path(runtime_root), True
    project_register_uses_default_registry = (
        args.command == "project"
        and args.project_command == "register"
        and not registry_was_configured
    )
    if project_register_uses_default_registry:
        registry_path = Path(args.knowledge_root).expanduser() / ".loopx" / "registry.json"
    if (
        args.command == "resolve-agent-thread"
        and not registry_was_configured
        and not _registry_path_exists(registry_path)
    ):
        try:
            runtime_root = (
                Path(args.runtime_root).expanduser()
                if args.runtime_root
                else select_default_runtime_root()
            )
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc
        from .project_alias import resolve_canonical_project_alias

        alias = resolve_canonical_project_alias(
            Path.cwd(), global_registry=global_registry_path(runtime_root)
        )
        source_registry = alias.get("source_registry")
        canonical_project = alias.get("canonical_project")
        if alias.get("applied") and source_registry and canonical_project:
            source_path = Path(str(source_registry)).expanduser().resolve()
            expected_path = (
                Path(str(canonical_project)).expanduser().resolve()
                / ".loopx"
                / "registry.json"
            )
            if source_path == expected_path and source_path.is_file():
                registry_path = source_path
    if (
        args.command not in _REGISTRY_OPTIONAL_COMMANDS
        and not (args.command == "canary" and not getattr(args, "goal_id", None))
        and not project_register_uses_default_registry
        and not registry_was_configured
        and not _registry_path_exists(registry_path)
    ):
        try:
            runtime_root = (
                Path(args.runtime_root).expanduser()
                if args.runtime_root
                else select_default_runtime_root()
            )
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc
        fallback_registry = global_registry_path(runtime_root)
        if fallback_registry.exists():
            registry_path = fallback_registry
    return registry_path, registry_was_configured


def _registry_path_exists(registry_path: Path) -> bool:
    """Stop on an unsearchable registry directory instead of falling back to another registry.

    Path.exists() raises for it before Python 3.14 and returns False from 3.14 on, so ask stat().
    """
    try:
        registry_path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as exc:
        raise SystemExit(
            f"Cannot inspect registry {registry_path} ({exc.strerror}). "
            "Allow read access to it, or pass --registry explicitly."
        ) from exc
    return True


def enforce_native_controller_guard(args: argparse.Namespace) -> int | None:
    if os.environ.get("LOOPX_KUNLUNCODE_OUTER_CONTROLLER") != "1":
        return None
    from .hosts.kunluncode_goal_mode.guards import native_controller_cli_write_block

    native_write_block = native_controller_cli_write_block(args)
    if native_write_block is None:
        return None
    print(json.dumps(native_write_block, ensure_ascii=False, indent=2), file=sys.stderr)
    return 2


def _global_prefix_length(argv: list[str]) -> int:
    index = 0
    while index < len(argv):
        value = argv[index]
        if value in GLOBAL_OPTIONS_WITH_VALUE:
            index += 2
        elif value.startswith(GLOBAL_OPTIONS_WITH_EQUALS):
            index += 1
        else:
            break
    return min(index, len(argv))


def _command_argv(argv: list[str]) -> list[str]:
    index = _global_prefix_length(argv)
    return [] if index == len(argv) or argv[index].startswith("-") else argv[index:]


def _top_level_command(argv: list[str]) -> str | None:
    command_argv = _command_argv(argv)
    return command_argv[0] if command_argv else None


def parse_cli_args(parser: LoopXArgumentParser, argv: list[str]) -> argparse.Namespace:
    if _top_level_command(argv) == "quota":
        from .cli_commands.quota_registration import normalize_context_list_args

        argv = normalize_context_list_args(argv)
    return parser.parse_args(argv)


@contextmanager
def cli_invocation_route(argv: list[str]):
    """Read the global route only; the canonical parser still validates argv."""
    from .command_invocation import loopx_cli_route
    program = None
    index = 0
    while index < len(argv):
        value = argv[index]
        option = value.split("=", 1)[0]
        if option not in GLOBAL_OPTIONS_WITH_VALUE:
            break
        if "=" in value:
            argument = value.split("=", 1)[1]
        else:
            index += 1
            argument = argv[index] if index < len(argv) else None
        if option == "--cli-bin":
            program = argument
        index += 1
    # A standalone core may be invoked without activating its environment. Its
    # returned commands must stay on this artifact, even when PATH/PYTHONPATH
    # names another LoopX installation. Explicit routes remain caller-owned.
    default_argv = [sys.executable, "-I", "-m", "loopx.entrypoint"] if _standalone_core() else None
    with loopx_cli_route(program, default_argv=default_argv):
        yield


def _register_registry_inspection_commands(subparsers: argparse._SubParsersAction) -> None:
    """Share the existing registry grammar with the complete support parser."""
    registry_parser = subparsers.add_parser(
        "registry", help="Inspect registry goals and adapter declarations."
    )
    registry_parser.add_argument("--goal-id", help="Show one exact Goal id; keep registry-wide diagnostics.")
    registry_parser.add_argument("--query", help="Case-insensitive literal search in Goal id, repo, domain, status or adapter kind.")
    registry_parser.add_argument("--limit", type=int, help="Maximum matching Goal rows (default 20 when selecting).")
    registry_parser.add_argument("--offset", type=int, help="Skip this many matches in registry order (default 0).")
    registry_boundary_parser = subparsers.add_parser(
        "registry-boundary",
        help="Classify a registry file as local-only, global-local, public projection, or public fixture.",
    )
    registry_boundary_parser.add_argument(
        "--path",
        help="Registry path to classify. Defaults to the active --registry path.",
    )
    registry_boundary_parser.add_argument(
        "--require-not-tracked",
        action="store_true",
        help=(
            "For registries that cannot be pushed, return non-zero if tracked "
            "or if Git cannot verify the tracking state."
        ),
    )
    registry_boundary_parser.add_argument(
        "--require-gitignored",
        action="store_true",
        help="Return non-zero if the registry should be ignored but is neither ignored nor tracked.",
    )


def _handle_registry_inspection_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    print_payload: Callable[[dict[str, Any], str, Callable[[dict[str, Any]], str]], None],
    inspect_registry: Callable[[Path], dict[str, Any]],
    render_registry_markdown: Callable[[dict[str, Any]], str],
    inspect_registry_boundary: Callable[[Path], dict[str, Any]],
    render_registry_boundary_markdown: Callable[[dict[str, Any]], str],
) -> int:
    """Keep one inspection adapter and the full CLI's existing patch points."""
    if args.command == "registry":
        try:
            payload = inspect_registry(registry_path)
        except (OSError, ValueError) as exc:
            # A registry that exists but cannot be read or decoded is reported like a missing one.
            payload = {"ok": False, "registry": str(registry_path), "error": str(exc)}
            print_payload(payload, args.format, render_registry_markdown)
            return 1
        from .cli_commands.registry_inspection import select_registry_goals

        try:
            payload = select_registry_goals(payload, goal_id=args.goal_id, query=args.query,
                limit=args.limit, offset=args.offset)
        except ValueError as exc:
            payload = {**payload, "ok": False, "error": str(exc), "goals": []}
        print_payload(payload, args.format, render_registry_markdown)
        return 0 if payload.get("ok") else 1

    boundary_path = Path(args.path).expanduser() if args.path else registry_path
    payload = inspect_registry_boundary(boundary_path)
    git = payload.get("git") if isinstance(payload.get("git"), dict) else {}
    if (
        args.require_not_tracked
        and payload.get("ok")
        and not payload.get("github_push_allowed")
        and git.get("probe_status") == "git_unavailable"
        and (git.get("inside_worktree") or git.get("worktree_discovery_unknown"))
    ):
        payload["ok"] = False
        payload["error"] = "Could not determine whether the registry is tracked by Git."
    if (
        args.require_gitignored
        and payload.get("ok")
        and payload.get("should_be_gitignored")
    ):
        if (
            git.get("inside_worktree")
            and not git.get("ignored")
            and not git.get("tracked")
        ):
            payload = dict(payload)
            payload["ok"] = False
            payload.setdefault("risks", []).append("registry_should_be_gitignored")
    print_payload(payload, args.format, render_registry_boundary_markdown)
    return 0 if payload.get("ok") else 1


def _build_selected_parser(command: str) -> LoopXArgumentParser:
    parser_class = LoopXArgumentParser if command in _CORE_UPDATE_COMMANDS else _SelectedArgumentParser
    parser, subparsers = build_cli_parser(parser_class=parser_class)
    if command in _CORE_UPDATE_COMMANDS:
        from .cli_commands.support_control_update import register_update_command

        register_update_command(subparsers, add_subcommand_format, standalone_core=True)
    elif command == "workbench":
        from .cli_commands.workbench import register_workbench_command

        register_workbench_command(subparsers, add_subcommand_format)
    elif command == "start-goal":
        from .cli_commands.start_goal import register_start_goal_command

        register_start_goal_command(subparsers)
    elif command in {"bootstrap-command-pack", "agent-onboard"}:
        from .cli_commands.starter_bootstrap_registration import register_starter_bootstrap_commands

        register_starter_bootstrap_commands(subparsers)
    elif command in {"register-agent", "bind-agent-thread"}:
        from .cli_commands.registry_admin import register_registry_admin_commands

        register_registry_admin_commands(subparsers)
    elif command in {"bootstrap", "connect"}:
        from .cli_commands.bootstrap_connect import register_bootstrap_connect_command

        register_bootstrap_connect_command(subparsers)
    elif command == "configure-goal":
        from .cli_commands.registry_admin_configure import register_configure_goal_command

        register_configure_goal_command(subparsers)
    elif command in _REGISTRY_INSPECTION_COMMANDS:
        _register_registry_inspection_commands(subparsers)
    elif command in _STATUS_COMMANDS:
        from .cli_commands.status_registration import register_status_commands

        register_status_commands(subparsers, add_subcommand_format)
    elif command in GLOBAL_READ_COMMANDS:
        from .cli_commands.summary_all_registration import register_summary_all_command

        register_summary_all_command(subparsers, add_subcommand_format)
    elif command in PROJECT_LIFECYCLE_COMMANDS:
        from .cli_commands.project_lifecycle import register_project_lifecycle_commands

        register_project_lifecycle_commands(subparsers, add_subcommand_format, command=command)
    elif command == "todo":
        from .cli_commands.todo_registration import register_todo_command

        register_todo_command(subparsers, add_subcommand_format)
    elif command == "quota":
        from .cli_commands.quota_registration import register_quota_command

        register_quota_command(subparsers)
    elif command == "automation-cadence":
        from .cli_commands.automation_cadence import register_automation_cadence_command

        register_automation_cadence_command(subparsers, add_subcommand_format)
    elif command == "task-lease":
        from .cli_commands.task_lease import register_task_lease_command

        register_task_lease_command(subparsers, add_subcommand_format)
    elif command == "handoff":
        from .cli_commands.todo_continuation import register_todo_continuation

        register_todo_continuation(subparsers, add_subcommand_format)
    elif command == "handoff-mode":
        from .cli_commands.handoff_mode import register_handoff_mode_command

        register_handoff_mode_command(subparsers, add_subcommand_format)
    elif command == "change-window":
        from .capabilities.repository_change_window.cli import register_repository_change_window_commands

        register_repository_change_window_commands(subparsers, add_subcommand_format)
    elif command == "delegation":
        from .cli_commands.delegation import register_delegation

        register_delegation(subparsers, add_subcommand_format)
    elif command == "turn":
        from .cli_commands.turn_registration import register_turn_commands

        register_turn_commands(subparsers, add_subcommand_format)
    elif command == "manager-inbox":
        from .cli_commands.manager_inbox import register_manager_inbox

        register_manager_inbox(subparsers, add_subcommand_format)
    elif command == "lark-inbox":
        from .cli_commands.lark_inbox import register_lark_inbox_commands

        register_lark_inbox_commands(subparsers, add_subcommand_format)
    elif command == "agent-context":
        from .cli_commands.agent_context import register_agent_context

        register_agent_context(subparsers, add_subcommand_format)
    elif command == "agent-directory":
        from .cli_commands.agent_directory import register_agent_directory

        register_agent_directory(subparsers, add_subcommand_format)
    elif command == "agent-capabilities":
        from .cli_commands.agent_capabilities import register_agent_capabilities

        register_agent_capabilities(subparsers, add_subcommand_format)
    elif command == "remote-authority":
        from .cli_commands.remote_authority import register_remote_authority_command

        register_remote_authority_command(subparsers, add_subcommand_format)
    elif command == "authority-archive":
        from .cli_commands.authority_archive import register_authority_archive_command

        register_authority_archive_command(subparsers, add_subcommand_format)
    elif command == "coordination-shadow":
        from .cli_commands.coordination_shadow import register_coordination_shadow_command

        register_coordination_shadow_command(subparsers, add_subcommand_format)
    elif command == "extension":
        from .cli_commands.extension import register_extension_commands

        register_extension_commands(subparsers, add_subcommand_format)
    elif command == "slash-commands":
        from .cli_commands.slash_commands import register_slash_commands_command

        register_slash_commands_command(subparsers, add_subcommand_format)
    elif command == "workflow-skills":
        from .cli_commands.workflow_skills import register_workflow_skills_command

        register_workflow_skills_command(subparsers, add_subcommand_format)
    elif command == "doctor":
        from .cli_commands.doctor import register_doctor_command

        register_doctor_command(subparsers, add_subcommand_format)
    elif command == "commands":
        from .help_surface import register_command_reference

        register_command_reference(subparsers)
    elif command == "version":
        from .cli_commands.version import register_version_command

        register_version_command(subparsers, add_subcommand_format)
    elif command == "performance-diagnosis":
        from .capabilities.performance_diagnosis.cli import register_performance_diagnosis_commands

        register_performance_diagnosis_commands(subparsers, add_subcommand_format)
    elif command in {"heartbeat-prompt", "heartbeat-prequota"}:
        from .cli_commands.support_control_heartbeat_registration import register_heartbeat_control_commands

        register_heartbeat_control_commands(subparsers, add_subcommand_format)
    elif command == "goal-acceptance":
        from .cli_commands.goal_acceptance import register_goal_acceptance_command

        register_goal_acceptance_command(subparsers, add_subcommand_format)
    elif command == "goal-lifecycle":
        from .cli_commands.goal_lifecycle import register_goal_lifecycle_command

        register_goal_lifecycle_command(subparsers)
    elif command == "host-mode-plan":
        from .cli_commands.host_mode_plan import register_host_mode_plan_command

        register_host_mode_plan_command(subparsers, add_subcommand_format)
    elif command == "capability":
        from .cli_commands.capability import register_capability_commands

        register_capability_commands(subparsers, add_subcommand_format)
    elif command == "history":
        from .cli_commands.history import register_history_command

        register_history_command(subparsers)
    elif command == "explore":
        from .cli_commands.explore import register_explore_commands

        register_explore_commands(subparsers, add_subcommand_format)
    elif command == "canary":
        from .cli_commands.canary import register_canary_commands

        register_canary_commands(subparsers, add_subcommand_format)
    elif command == "pr-review":
        from .cli_commands.pr_review import register_pr_review_command

        register_pr_review_command(subparsers, add_subcommand_format)
    elif command == "benchmark":
        from .cli_commands.benchmark_dispatch import register_benchmark_command_group

        register_benchmark_command_group(subparsers, add_subcommand_format)
    elif command == "agent-turn-recall":
        from .capabilities.agent_turn_recall.cli import register_agent_turn_recall_commands

        register_agent_turn_recall_commands(subparsers, add_subcommand_format)
    elif command == "issue-fix":
        from .capabilities.issue_fix.cli import register_issue_fix_commands

        register_issue_fix_commands(subparsers, add_subcommand_format)
    elif command == "material-lifecycle":
        from .capabilities.material_lifecycle.cli import register_material_lifecycle_commands

        register_material_lifecycle_commands(subparsers, add_subcommand_format)
    elif command == "content-ops":
        from .capabilities.content_ops.cli import register_content_ops_commands

        register_content_ops_commands(subparsers, add_subcommand_format)
    elif command == "value-connectors":
        from .capabilities.value_connectors.cli import register_value_connector_commands

        register_value_connector_commands(subparsers, add_subcommand_format)
    elif command == "deepresearch":
        from .cli_commands.deepresearch import register_deepresearch_command

        register_deepresearch_command(subparsers, add_subcommand_format)
    elif command == "external-evidence":
        from .capabilities.external_research.cli import register_external_evidence_commands

        register_external_evidence_commands(subparsers, add_subcommand_format)
    elif command == "preset":
        from .cli_commands.preset import register_preset_commands

        register_preset_commands(subparsers, add_subcommand_format)
    elif command == "upgrade-plan":
        from .cli_commands.support_control_promotion import register_promotion_control_commands

        register_promotion_control_commands(subparsers, add_subcommand_format)
    elif command in _WORKSPACE_COMMANDS:
        from .cli_commands.support_control_chat import register_chat_and_dashboard_commands

        register_chat_and_dashboard_commands(subparsers, add_subcommand_format)
    else:  # pragma: no cover - caller guards the private interface
        raise ValueError(f"unsupported selected command: {command}")
    return parser


def _dispatch_common_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    allow_missing_registry: bool,
    registry_was_configured: bool | None = None,
) -> int | None:
    if args.command == "start-goal":
        from .cli_commands.start_goal import handle_start_goal_command

        return handle_start_goal_command(
            args, print_payload, runtime_root_arg=args.runtime_root,
            explicit_registry=registry_path if registry_was_configured else None,
        )
    if args.command in {"bootstrap-command-pack", "agent-onboard"}:
        from .cli_commands.starter_bootstrap import (
            handle_agent_onboard_command, handle_loopx_bootstrap_command_pack_command,
        )

        runtime_root_arg = args.runtime_root
        # Project commands use a registry anchor only when it was supplied on the CLI.
        if runtime_root_arg and not allow_missing_registry:
            from .paths import resolve_runtime_root

            runtime_root_arg = (
                str(registry_path.parent.absolute())
                if str(args.registry) == HOST_GLOBAL_REGISTRY_SELECTOR
                else str(resolve_runtime_root({}, runtime_root_arg, registry_path=registry_path))
            )
        handler = (
            handle_agent_onboard_command if args.command == "agent-onboard"
            else handle_loopx_bootstrap_command_pack_command
        )
        explicit_project_registry = (
            registry_path
            if not allow_missing_registry and str(args.registry) != HOST_GLOBAL_REGISTRY_SELECTOR
            else None
        )
        return handler(args, print_payload, runtime_root_arg=runtime_root_arg,
            explicit_project_registry=explicit_project_registry)
    if args.command in {"bootstrap", "connect"}:
        from .cli_commands.bootstrap_connect import handle_bootstrap_connect_command

        return handle_bootstrap_connect_command(
            args, registry_path=registry_path, print_payload=print_payload,
        )
    if args.command in {"configure-goal", "register-agent", "bind-agent-thread"}:
        from .cli_commands.registry_admin import handle_registry_admin_command

        return handle_registry_admin_command(
            args,
            registry_path=registry_path,
            print_payload=print_payload,
            registry_was_supplied=bool(registry_was_configured),
        )
    if args.command == "host-mode-plan":
        from .cli_commands.host_mode_plan import handle_host_mode_plan_command

        return handle_host_mode_plan_command(
            args, output_format=output_format, print_payload=print_payload,
            registry_path=registry_path if registry_was_configured else None,
            runtime_root=args.runtime_root,
        )
    if args.command == "heartbeat-prompt":
        from .cli_commands.support_control_heartbeat import handle_heartbeat_prompt_command

        return handle_heartbeat_prompt_command(
            args, registry_path=registry_path,
            registry_was_supplied=not allow_missing_registry,
            print_payload=print_payload, output_format=output_format,
        )
    if args.command == "goal-acceptance":
        from .cli_commands.goal_acceptance import handle_goal_acceptance_command

        return handle_goal_acceptance_command(
            args, registry_path=registry_path, runtime_root_arg=args.runtime_root,
            output_format=output_format, print_payload=print_payload,
        )
    if args.command == "goal-lifecycle":
        from .cli_commands.goal_lifecycle import handle_goal_lifecycle_command

        return handle_goal_lifecycle_command(
            args, registry_path=registry_path, print_payload=print_payload,
        )
    if args.command == "performance-diagnosis":
        from .capabilities.performance_diagnosis.cli import handle_performance_diagnosis_command

        return handle_performance_diagnosis_command(
            args, output_format=output_format, print_payload=print_payload,
        )
    if args.command in {"agent-context", "agent-directory", "agent-capabilities"}:
        from .control_plane.projects.registry_codec import load_registry
        from .paths import resolve_runtime_root
        from .registry import validated_registry_goals

        if args.command == "agent-context":
            from .cli_commands.agent_context import handle_agent_context as handle
        elif args.command == "agent-directory":
            from .cli_commands.agent_directory import handle_agent_directory as handle
        else:
            from .cli_commands.agent_capabilities import handle_agent_capabilities as handle
        try:
            registry = load_registry(registry_path)
            validated_registry_goals(registry)
            override = str(args.runtime_root) if args.runtime_root is not None else None
            runtime_root = resolve_runtime_root(registry, override, registry_path=registry_path)
        except (OSError, ValueError) as exc:
            # An unreadable or undecodable registry; report it the way registry resolution does.
            raise SystemExit(str(exc)) from exc
        return handle(args, registry_path, runtime_root, print_payload, output_format)
    if args.command in PROJECT_LIFECYCLE_COMMANDS:
        from .cli_commands.project_lifecycle import handle_project_lifecycle_command
        from .cli_rollout import append_cli_rollout_event
        if args.command == "refresh-state":
            from .control_plane.runtime.runtime_projection_route import resolve_goal_command_source

            try:
                lifecycle_registry = None
                administrative_closeout = bool(
                    getattr(args, "execution_loss_closeout", False)
                    or getattr(args, "archive_unsettled_turn", False)
                )
                if administrative_closeout and not args.runtime_root:
                    from .control_plane.projects.registry_codec import load_project_registry

                    lifecycle_registry = load_project_registry(registry_path)
                registry_path, args.runtime_root = resolve_goal_command_source(
                    registry_path, args.runtime_root, args.goal_id, registry=lifecycle_registry,
                )
            except (OSError, RuntimeError, ValueError) as exc:
                from .presentation.renderers.state_refresh_markdown import render_state_refresh_markdown

                print_payload(
                    {
                        "ok": False, "registry": str(registry_path), "runtime_root": args.runtime_root,
                        "goal_id": args.goal_id, "classification": args.classification,
                        "appended": False, "dry_run": bool(args.dry_run), "error": str(exc),
                        "external_sink_delivery_authorized": False,
                    },
                    output_format(args),
                    render_state_refresh_markdown,
                )
                return 1
        if (
            args.command != "refresh-state"
            or getattr(args, "execution_loss_closeout", False)
            or getattr(args, "archive_unsettled_turn", False)
        ):
            return handle_project_lifecycle_command(
                args, registry_path=registry_path, print_payload=print_payload,
                output_format=output_format, append_cli_rollout_event=append_cli_rollout_event,
            )
        from .capabilities.periodic_report.runtime_hooks import periodic_report_post_writeback_for_goal
        from .paths import effective_runtime_root

        post_writeback_hooks, post_writeback_projection_builder = periodic_report_post_writeback_for_goal(
            registry_path=registry_path, goal_id=args.goal_id,
            runtime_root=effective_runtime_root(registry_path, args.runtime_root),
        )
        return handle_project_lifecycle_command(
            args, registry_path=registry_path, print_payload=print_payload,
            output_format=output_format, append_cli_rollout_event=append_cli_rollout_event,
            post_writeback_hooks=post_writeback_hooks,
            post_writeback_projection_builder=post_writeback_projection_builder,
        )
    if args.command == "manager-inbox":
        from .cli_commands.manager_inbox import handle_manager_inbox
        from .control_plane.projects.registry_codec import load_project_registry
        from .paths import resolve_runtime_root

        return handle_manager_inbox(args, registry_path, resolve_runtime_root(
            load_project_registry(registry_path), args.runtime_root, registry_path=registry_path,
        ))
    if args.command == "task-lease":
        from .cli_commands.task_lease import handle_task_lease_command

        return handle_task_lease_command(
            args, registry_path=registry_path, runtime_root_arg=args.runtime_root,
            output_format=output_format, print_payload=print_payload,
        )
    if args.command in {"handoff", "handoff-mode"}:
        if args.command == "handoff":
            from .cli_commands.todo_continuation import handle_todo_continuation as handoff_handler
        else:
            from .cli_commands.handoff_mode import handle_handoff_mode_command as handoff_handler
        return handoff_handler(
            args, registry_path=registry_path, runtime_root_arg=args.runtime_root,
            output_format=output_format, print_payload=print_payload,
        )
    if args.command == "remote-authority":
        from .cli_commands.remote_authority import handle_remote_authority_command

        return handle_remote_authority_command(
            args, registry_path=registry_path, output_format=output_format, print_payload=print_payload,
        )
    if args.command == "authority-archive":
        from .cli_commands.authority_archive import handle_authority_archive_command

        return handle_authority_archive_command(
            args, registry_path=registry_path, runtime_root_arg=args.runtime_root,
            output_format=output_format, print_payload=print_payload,
        )
    if args.command == "coordination-shadow":
        from .cli_commands.coordination_shadow import handle_coordination_shadow_command

        return handle_coordination_shadow_command(
            args, registry_path=registry_path, runtime_root_arg=args.runtime_root,
            output_format=output_format, print_payload=print_payload,
        )
    if args.command == "extension":
        from .cli_commands.extension import handle_extension_command

        return handle_extension_command(
            args, registry_path=registry_path, runtime_root_arg=args.runtime_root,
            output_format=output_format, print_payload=print_payload,
        )
    if args.command == "slash-commands":
        from .cli_commands.slash_commands import handle_slash_commands_command

        return handle_slash_commands_command(
            args,
            output_format=output_format,
            print_payload=print_payload,
            registry_path=registry_path,
            registry_was_configured=registry_was_configured,
        )
    if args.command == "doctor":
        from .cli_commands.doctor import handle_doctor_command

        return handle_doctor_command(args, print_payload, registry_path=registry_path)
    if args.command == "commands":
        from .help_surface import (
            build_command_reference_payload, render_command_reference_markdown,
            render_registered_commands_markdown,
        )

        from .python_install_owner import split_cli_compatibility_ready

        available_commands: frozenset[str] | None = None
        if _standalone_core() and not split_cli_compatibility_ready():
            selected = set(_available_selected_commands())
            if _workspace_installed():
                selected |= _WORKSPACE_COMMANDS
            available_commands = frozenset(selected)
        if getattr(args, "registered", False):
            print_payload(
                {"ok": True, "commands": _registered_root_command_names(available_commands)},
                output_format(args),
                render_registered_commands_markdown,
            )
            return 0
        print_payload(build_command_reference_payload(available_commands=available_commands),
            output_format(args), render_command_reference_markdown)
        return 0
    if args.command == "delegation":
        from .cli_commands.delegation import handle_delegation
        from .paths import (
            effective_runtime_root,
        )

        return handle_delegation(
            args, registry_path,
            effective_runtime_root(registry_path, args.runtime_root),
        )
    if args.command == "turn":
        from .cli_commands.turn import handle_turn_command

        return handle_turn_command(
            args,
            registry_path=registry_path,
            runtime_root_arg=args.runtime_root,
            output_format=output_format,
            print_payload=print_payload,
        )
    if args.command == "change-window":
        from .capabilities.repository_change_window.cli import handle_repository_change_window_command

        return handle_repository_change_window_command(
            args, registry_path=registry_path, runtime_root_arg=args.runtime_root,
            output_format=output_format, print_payload=print_payload,
        )
    if args.command in GLOBAL_READ_COMMANDS:
        from .cli_commands.summary_all import handle_summary_all_command

        return handle_summary_all_command(
            args, registry_path=registry_path, runtime_root_arg=args.runtime_root,
            output_format=output_format, print_payload=print_payload,
        )
    if args.command in _STATUS_COMMANDS:
        from .cli_commands.status import (
            handle_check_command,
            handle_diagnose_command,
            handle_review_packet_command,
            handle_status_command,
        )

        if args.command == "check":
            return handle_check_command(
                args,
                registry_path=registry_path,
                runtime_root_arg=args.runtime_root,
                allow_missing_registry=allow_missing_registry,
                print_payload=print_payload,
            )
        if args.command == "status":
            return handle_status_command(
                args,
                registry_path=registry_path,
                runtime_root_arg=args.runtime_root,
                output_format=output_format,
                print_payload=print_payload,
                standalone_core=_standalone_core(),
                registry_was_configured=bool(registry_was_configured),
            )
        if args.command == "diagnose":
            return handle_diagnose_command(
                args,
                registry_path=registry_path,
                runtime_root_arg=args.runtime_root,
                output_format=output_format,
                print_payload=print_payload,
            )
        return handle_review_packet_command(
            args,
            registry_path=registry_path,
            runtime_root_arg=args.runtime_root,
            output_format=output_format,
            print_payload=print_payload,
        )
    if args.command == "todo":
        if getattr(args, "goal_id", None) and not _static_plan_batch_schema_request(args):
            from .control_plane.runtime.runtime_projection_route import resolve_goal_command_source

            try:
                registry_path, args.runtime_root = resolve_goal_command_source(
                    registry_path, args.runtime_root, args.goal_id,
                )
            except ValueError as exc:
                from .cli_commands.todo_event import todo_error_payload
                from .control_plane.todos.markdown import render_todo_markdown

                print_payload(
                    todo_error_payload(args, exc, registry_path=registry_path, runtime_root_arg=args.runtime_root),
                    output_format(args),
                    render_todo_markdown,
                )
                return 1
        if args.todo_command == "list":
            from .cli_commands.todo_list import handle_todo_list_command
            from .cli_rollout import append_cli_rollout_event

            return handle_todo_list_command(
                args,
                registry_path=registry_path,
                runtime_root_arg=args.runtime_root,
                format_name=output_format(args),
                print_payload=print_payload,
                append_cli_rollout_event=append_cli_rollout_event,
            )
        from .cli_commands.todo import handle_todo_command
        from .cli_rollout import append_cli_rollout_event
        if args.todo_command == "complete":
            from .capabilities.periodic_report.runtime_hooks import periodic_report_post_writeback_for_goal
            from .paths import effective_runtime_root

            post_writeback_hooks, post_writeback_projection_builder = periodic_report_post_writeback_for_goal(
                registry_path=registry_path, goal_id=args.goal_id,
                runtime_root=effective_runtime_root(registry_path, args.runtime_root),
            )
        else:
            post_writeback_hooks = ()
            post_writeback_projection_builder = None

        return handle_todo_command(
            args,
            registry_path=registry_path,
            runtime_root_arg=args.runtime_root,
            format_name=output_format(args),
            print_payload=print_payload,
            append_cli_rollout_event=append_cli_rollout_event,
            post_writeback_hooks=post_writeback_hooks,
            post_writeback_projection_builder=post_writeback_projection_builder,
        )
    if args.command == "quota":
        from .cli_commands.quota import handle_quota_command
        from .cli_rollout import append_cli_rollout_event

        return handle_quota_command(
            args,
            registry_path=registry_path,
            runtime_root_arg=args.runtime_root,
            print_payload=print_payload,
            append_cli_rollout_event=append_cli_rollout_event,
        )
    if args.command == "explore":
        explore_handler: Callable[..., int | None]
        if args.explore_command == "turn-context":
            from .cli_commands.explore_turn_context import handle_explore_turn_context

            explore_handler = handle_explore_turn_context
        else:
            from .cli_commands.explore import handle_explore_command

            explore_handler = handle_explore_command

        return explore_handler(
            args,
            registry_path=registry_path,
            runtime_root_arg=args.runtime_root,
            print_payload=print_payload,
            output_format=output_format,
        )
    return None


def dispatch_common_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    allow_missing_registry: bool,
    registry_was_configured: bool | None = None,
) -> int | None:
    from .control_plane.effect_runtime import effect_runtime_request_scope

    with effect_runtime_request_scope():
        return _dispatch_common_command(
            args,
            registry_path=registry_path,
            allow_missing_registry=allow_missing_registry,
            registry_was_configured=registry_was_configured,
        )


def _dispatch_selected(args: argparse.Namespace, raw_argv: list[str]) -> int:
    if args.command not in _WORKSPACE_COMMANDS and args.command not in {"version", "workbench"}:
        from .control_plane.effect_runtime import effect_runtime_request_scope

        with effect_runtime_request_scope():
            return _dispatch_selected_body(args, raw_argv)
    return _dispatch_selected_body(args, raw_argv)


def _dispatch_selected_body(args: argparse.Namespace, raw_argv: list[str]) -> int:
    from .usage_ping import select_operation
    select_operation(args)
    args.format = resolve_global_output_format(args)
    guard_result = enforce_native_controller_guard(args)
    if guard_result is not None:
        return guard_result
    registry_path, registry_was_configured = resolve_cli_registry(args, raw_argv)
    result: int | None
    if args.command == "workbench":
        from .cli_commands.workbench import handle_workbench_command

        result = handle_workbench_command(args, print_payload=print_payload, output_format=output_format,
            explicit_registry=registry_path if registry_was_configured else None)
    elif args.command == "workflow-skills":
        from .cli_commands.workflow_skills import handle_workflow_skills_command

        result = handle_workflow_skills_command(args, print_payload=print_payload, output_format=output_format)
    elif args.command in _REGISTRY_INSPECTION_COMMANDS:
        from .registry import (
            inspect_registry, inspect_registry_boundary,
            render_registry_markdown, render_registry_boundary_markdown,
        )

        result = _handle_registry_inspection_command(
            args, registry_path=registry_path, print_payload=print_payload,
            inspect_registry=inspect_registry, render_registry_markdown=render_registry_markdown,
            inspect_registry_boundary=inspect_registry_boundary,
            render_registry_boundary_markdown=render_registry_boundary_markdown,
        )
    elif args.command == "version":
        from .cli_commands.version import handle_version_command

        result = handle_version_command(
            args, output_format=output_format, print_payload=print_payload,
        )
    elif args.command == "lark-inbox":
        from .cli_commands.lark_inbox import handle_lark_inbox_command

        result = handle_lark_inbox_command(
            args, registry_path=registry_path, runtime_root_arg=args.runtime_root,
            output_format=output_format, print_payload=print_payload,
        )
    elif args.command == "capability":
        from .cli_commands.capability import handle_capability_command

        # Keep the explicit full CLI's handler and protected operations unchanged.
        result = handle_capability_command(
            args, registry_path=registry_path, runtime_root_arg=args.runtime_root,
            registry_was_configured=registry_was_configured,
            output_format=output_format, print_payload=print_payload,
        )
    elif args.command in _CORE_UPDATE_COMMANDS:
        from .cli_commands.support_control_update import handle_update_command

        result = handle_update_command(
            args, registry_path=registry_path,
            registry_was_supplied=user_supplied_registry(raw_argv),
            output_format=output_format, print_payload=print_payload,
            standalone_core=True,
        )
    elif args.command == "automation-cadence":
        from .cli_commands.automation_cadence import handle_automation_cadence_command

        result = handle_automation_cadence_command(
            args, registry_path=registry_path, runtime_root_arg=args.runtime_root,
            output_format=output_format, print_payload=print_payload,
        )
    elif args.command == "heartbeat-prequota":
        from .cli_commands.support_control_heartbeat import handle_heartbeat_prequota_command

        result = handle_heartbeat_prequota_command(
            args, registry_path=registry_path,
            registry_was_supplied=user_supplied_registry(raw_argv),
            output_format=output_format, print_payload=print_payload,
        )
    elif args.command == "machine-config":
        from .capabilities.machine_configuration.cli import handle_machine_configuration_command

        result = handle_machine_configuration_command(
            args, runtime_root_arg=args.runtime_root, registry_path=registry_path,
            output_format=output_format, print_payload=print_payload,
        )
    elif args.command == "history":
        from .cli_commands.history import handle_history_command

        # Direct full-CLI callers retain their original facade-bound handler.
        result = handle_history_command(
            args, registry_path=registry_path, runtime_root_arg=args.runtime_root,
            print_payload=print_payload,
        )
    elif args.command in _CORE_BACKUP_COMMANDS:
        if args.command == "backup-state":
            from .cli_commands.support_control_backup import handle_backup_state_command as handle_backup
        else:
            from .cli_commands.configuration_backup import handle_configuration_backup as handle_backup

        result = handle_backup(
            args, registry_path=registry_path, print_payload=print_payload, output_format=output_format,
        )
    elif args.command == "benchmark":
        from .cli_commands.benchmark_dispatch import handle_benchmark_command

        result = handle_benchmark_command(
            args, registry_path=registry_path, print_payload=print_payload, output_format=output_format,
        )
    elif args.command == "agent-turn-recall":
        from .capabilities.agent_turn_recall.cli import handle_agent_turn_recall_command

        result = handle_agent_turn_recall_command(
            args, registry_path=registry_path, output_format=output_format, print_payload=print_payload,
        )
    elif args.command == "issue-fix":
        from .capabilities.issue_fix.cli import handle_issue_fix_command
        from .cli_commands.lark_inbox import build_lark_issue_fix_reviewer_provider_hooks

        result = handle_issue_fix_command(
            args, registry_path=registry_path, runtime_root_arg=args.runtime_root,
            reviewer_provider_hooks_factory=lambda: build_lark_issue_fix_reviewer_provider_hooks(
                runtime_root_arg=args.runtime_root,
            ),
            output_format=output_format, print_payload=print_payload,
        )
    elif args.command == "pr-review":
        from .cli_commands.pr_review import (
            handle_pr_review_command,
            resolve_pr_review_runtime_root,
        )

        result = handle_pr_review_command(
            args, registry_path=registry_path, output_format=output_format, print_payload=print_payload,
            runtime_root=resolve_pr_review_runtime_root(args, registry_path),
        )
    elif args.command == "preset":
        from .cli_commands.preset import handle_preset_command

        result = handle_preset_command(args, output_format=output_format, print_payload=print_payload)
    elif args.command == "upgrade-plan":
        from .cli_commands.support_control_promotion import handle_promotion_control_command

        result = handle_promotion_control_command(
            args, registry_path=registry_path, output_format=output_format, print_payload=print_payload,
        )
    elif args.command == "worker-bridge":
        from .cli_commands.worker_bridge import handle_worker_bridge_command

        result = handle_worker_bridge_command(
            args, registry_path=registry_path, print_payload=print_payload, output_format=output_format,
        )
    elif args.command in _WORKSPACE_COMMANDS:
        from .cli_commands.support_control import handle_support_control_command

        result = handle_support_control_command(
            args, registry_path=registry_path,
            registry_was_supplied=user_supplied_registry(raw_argv),
            print_payload=print_payload, output_format=output_format,
        )
    elif args.command == "canary":
        from .cli_commands.canary import handle_canary_command

        result = handle_canary_command(
            args,
            registry_path=registry_path,
            runtime_root_arg=args.runtime_root,
            output_format=output_format,
            print_payload=print_payload,
        )
    elif args.command == "material-lifecycle":
        from .capabilities.material_lifecycle.cli import handle_material_lifecycle_command

        result = handle_material_lifecycle_command(
            args, output_format=output_format, print_payload=print_payload,
        )
    elif args.command == "content-ops":
        from .capabilities.content_ops.cli import handle_content_ops_command

        result = handle_content_ops_command(
            args, output_format=output_format, print_payload=print_payload,
        )
    elif args.command == "value-connectors":
        from .capabilities.value_connectors.cli import handle_value_connector_command

        result = handle_value_connector_command(
            args, output_format=output_format, print_payload=print_payload,
        )
    elif args.command == "deepresearch":
        from .cli_commands.deepresearch import handle_deepresearch_command

        result = handle_deepresearch_command(args, output_format=output_format, print_payload=print_payload)
    elif args.command == "external-evidence":
        from .capabilities.external_research.cli import handle_external_evidence_command

        result = handle_external_evidence_command(
            args, output_format=output_format, print_payload=print_payload,
            registry_path=registry_path,
        )
    else:
        result = dispatch_common_command(
            args,
            registry_path=registry_path,
            allow_missing_registry=not user_supplied_registry(raw_argv),
            registry_was_configured=registry_was_configured,
        )
    if result is None:  # pragma: no cover - caller guards the private interface
        raise AssertionError(f"selected command was not dispatched: {args.command}")
    return result


def _registered_root_command_names(available_commands: frozenset[str] | None) -> list[str]:
    """Use the active command reference scope, including Core's direct backup routes."""
    if available_commands is not None:
        return sorted(available_commands | _CORE_BACKUP_COMMANDS)
    from .cli import build_parser

    for action in build_parser()._actions:
        if getattr(action, "_loopx_root_commands", False) and action.choices is not None:
            return sorted(str(name) for name in action.choices)
    raise RuntimeError("missing root command registrar")


def _available_selected_commands() -> frozenset[str]:
    from .capabilities.agent_turn_recall.catalog_entry import agent_turn_recall_installed
    from .capabilities.benchmark_catalog.catalog_entry import benchmark_toolkit_installed
    from .capabilities.content_ops.catalog_entry import content_ops_installed
    from .capabilities.deep_research.catalog_entry import research_workflows_installed
    from .capabilities.issue_fix.catalog_entry import issue_fix_workflow_installed
    from .capabilities.material_lifecycle.catalog_entry import material_lifecycle_installed
    from .capabilities.pr_review_queue.catalog_entry import pull_request_review_installed

    commands = set(_SELECTED_COMMANDS | _CORE_UPDATE_COMMANDS | {"machine-config"})
    if benchmark_toolkit_installed(builtin_cli_present=False):
        commands.add("benchmark")
    if agent_turn_recall_installed(builtin_cli_present=False):
        commands.add("agent-turn-recall")
    if pull_request_review_installed(builtin_cli_present=False):
        commands.add("pr-review")
    if issue_fix_workflow_installed(builtin_cli_present=False):
        commands.add("issue-fix")
    if material_lifecycle_installed(builtin_cli_present=False):
        commands.add("material-lifecycle")
    if content_ops_installed(builtin_cli_present=False):
        commands.update(("content-ops", "value-connectors"))
    if research_workflows_installed(builtin_cli_present=False):
        commands.update(("explore", "deepresearch", "external-evidence"))
    return frozenset(commands)


def _select_full_install_command(command: str | None) -> bool:
    if command not in _FULL_INSTALL_SELECTED_COMMANDS:
        return False
    if not _standalone_core():
        return True
    # Both Core commands require the complete CLI compatibility installation.
    if command in {"preset", "upgrade-plan"}:
        from .python_install_owner import split_cli_compatibility_ready

        return split_cli_compatibility_ready()
    return False


def _standalone_core() -> bool:
    from .python_install_owner import active_core_distribution

    return active_core_distribution() is not None


def inspect_workspace_distribution(*, builtin_cli_present: bool | None = None) -> dict[str, Any]:
    """Inspect whether the optional Workspace wheel is installed and matches Core."""
    from .python_install_owner import (
        WORKSPACE_DISTRIBUTION,
        WORKSPACE_NATIVE_CHAT_MODULES,
        inspect_builtin_capability_distribution,
    )

    return inspect_builtin_capability_distribution(
        WORKSPACE_DISTRIBUTION,
        (
            "loopx.chat",
            "loopx.chat_server",
            "loopx.dashboard_launcher",
            "loopx.cli_commands.support_control",
            "loopx.cli_commands.support_control_chat",
            "loopx.cli_commands.support_control_chat_endpoint",
            "loopx.attached_session",
            "loopx.attached_session_api",
            "loopx.cli_commands.worker_bridge",
            *WORKSPACE_NATIVE_CHAT_MODULES,
            "loopx.extensions.lark.steward_reports",
            "loopx.presentation.codex_attached_api",
            "loopx.presentation.configuration_api",
            "loopx.presentation.explore_results_api",
            "loopx.presentation.goal_amendment_api",
            "loopx.presentation.goal_direction_api",
            "loopx.presentation.request_control_api",
            "loopx.presentation.research_analysis_api",
            "loopx.presentation.runtime_workspace",
        ),
        builtin_cli_present=builtin_cli_present,
        resources=(
            "loopx/chat/actions.py",
            "loopx/chat/agent.py",
            "loopx/chat/endpoints.py",
            "loopx/chat/lark_api.py",
            "loopx/chat/loopx_mode.py",
            "loopx/chat/manager.py",
            "loopx/chat/runtime.py",
            "loopx/chat/server.py",
            "loopx/chat/session_open.py",
            "loopx/chat/store.py",
            "loopx/control_plane/collaboration/steward_reports.ts",
        ),
    )


def _workspace_installed() -> bool:
    return bool(inspect_workspace_distribution(builtin_cli_present=False)["ready"])


def _wants_attached_worker_bridge(raw_argv: list[str]) -> bool:
    from .worker_bridge import ATTACHED_SESSION_BRIDGE_COMMANDS

    subcommand = _command_argv(raw_argv)[1:2]
    if subcommand and subcommand[0] in ATTACHED_SESSION_BRIDGE_COMMANDS:
        return True
    if subcommand not in ([], ["-h"], ["--help"]):
        return False

    # A complete CLI keeps its full Worker Bridge help and legacy commands.
    from importlib.util import find_spec

    return find_spec("loopx.cli") is None


def _run_full_cli(raw_argv: list[str], *, rejection: _SelectedParseRejected | None = None) -> int:
    from .python_install_owner import inspect_cli_compatibility_distribution

    compatibility = inspect_cli_compatibility_distribution() if _standalone_core() else None
    if compatibility is not None and not compatibility["ready"]:
        if rejection is not None:
            LoopXArgumentParser.error(rejection.parser, str(rejection))
        parser, commands = build_cli_parser()
        commands.metavar = "COMMAND"
        if compatibility["installed"]:
            dependencies = compatibility.get("unavailable_dependencies")
            detail = f" Requires {', '.join(dependencies)}." if dependencies else ""
            parser.error(
                f"{compatibility['distribution']} is installed but unavailable.{detail} "
                "Run loopx doctor --installation-only --deep to check this installation."
            )
        parser.error(
            "this command or argument is unavailable in the standalone core; "
            "use its supported CLI options or the ordinary LoopX installation"
        )
    if _standalone_core():
        from .python_install_owner import split_cli_command_order

        command = _top_level_command(raw_argv)
        order = split_cli_command_order()
        if order and command not in order:
            # Validate the ordered choices only. A global option can mask a
            # known command, whose remaining arguments need the full parser.
            parser, subparsers = build_cli_parser()
            subparsers.add_parser(order[0], aliases=order[1:], add_help=False)
            parser.parse_known_args(raw_argv)
    from .cli import main as cli_main

    return cli_main(raw_argv)


def main(argv: list[str] | None = None) -> int:
    raw_argv = sys.argv[1:] if argv is None else list(argv)
    if raw_argv == ["--version"]:
        print(f"loopx {__version__}")
        return 0

    from .help_surface import render_concise_help, top_level_help_requested

    if top_level_help_requested(raw_argv):
        from .python_install_owner import split_cli_compatibility_ready

        standalone = _standalone_core() and not split_cli_compatibility_ready()
        print(render_concise_help(sys.argv[0] if argv is None else "loopx",
            standalone_core=standalone, workspace_installed=standalone and _workspace_installed()), end="")
        return 0
    command = _top_level_command(raw_argv)
    if command != "doctor" and os.environ.get("LOOPX_BYOC_ZERO_EGRESS", "0") != "0":
        from .control_plane.runtime.byoc_zero_egress import inspect_byoc_zero_egress

        byoc = inspect_byoc_zero_egress()
        if byoc is not None and not byoc["ready"]:
            print(f"LoopX BYOC runtime blocked ({byoc['reason']}). Run loopx doctor for details.", file=sys.stderr)
            return 2
    if command is None and _standalone_core():
        # Keep version local. Only a complete installation can render the full command list.
        parser, commands = build_cli_parser(parser_class=_SelectedArgumentParser)
        commands.metavar = "COMMAND"
        # Stop at the first unbound option. Otherwise the empty registrar
        # rejects the following command before argparse reports the option.
        prefix = _global_prefix_length(raw_argv)
        if prefix < len(raw_argv):
            commands.required = False
        try:
            parser.parse_args(raw_argv[:prefix + 1])
        except _SelectedParseRejected as exc:
            return _run_full_cli(raw_argv, rejection=exc)
        return 0
    from .usage_ping import begin, finish

    ticket = begin(command or "")
    code = 1
    error = None
    try:
        with cli_invocation_route(raw_argv):
            code = _run_command(command, raw_argv)
        return code
    except BaseException as exc:
        error = exc
        if isinstance(exc, SystemExit):
            code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
        raise
    finally:
        finish(ticket, command or "", code, error)


def _run_command(command: str | None, raw_argv: list[str]) -> int:
    if command == "machine-config" and _standalone_core():
        from .capabilities.machine_configuration.cli import register_machine_configuration_commands

        parser, subparsers = build_cli_parser()
        register_machine_configuration_commands(subparsers, add_subcommand_format)
        return _dispatch_selected(parse_cli_args(parser, raw_argv), raw_argv)
    if command == "benchmark" and _standalone_core():
        from .capabilities.benchmark_catalog.catalog_entry import (
            BENCHMARK_TOOLKIT_INSTALL_HINT, benchmark_toolkit_installed,
        )

        parser, subparsers = build_cli_parser()
        if not benchmark_toolkit_installed(builtin_cli_present=False):
            parser.error(f"benchmark is unavailable in the standalone core. {BENCHMARK_TOOLKIT_INSTALL_HINT}")
        try:
            from .cli_commands.benchmark_dispatch import register_benchmark_command_group

            register_benchmark_command_group(subparsers, add_subcommand_format)
        except ModuleNotFoundError as exc:
            if not (exc.name or "").startswith(
                ("loopx.capabilities.benchmark_toolkit", "loopx.cli_commands.benchmark_")
            ):
                raise
            parser.error(f"benchmark is unavailable in the standalone core. {BENCHMARK_TOOLKIT_INSTALL_HINT}")
        return _dispatch_selected(parse_cli_args(parser, raw_argv), raw_argv)
    if command in {"agent-turn-recall", "pr-review", "issue-fix"} and _standalone_core():
        parser, subparsers = build_cli_parser()
        if command == "agent-turn-recall":
            from .capabilities.agent_turn_recall.catalog_entry import RECALL_INSTALL_HINT, agent_turn_recall_installed

            if not agent_turn_recall_installed(builtin_cli_present=False):
                parser.error(f"agent-turn-recall is unavailable in the standalone core. {RECALL_INSTALL_HINT}")
            from .capabilities.agent_turn_recall.cli import register_agent_turn_recall_commands as register
        elif command == "pr-review":
            from .capabilities.pr_review_queue.catalog_entry import PR_REVIEW_INSTALL_HINT, pull_request_review_installed

            if not pull_request_review_installed(builtin_cli_present=False):
                parser.error(f"pr-review is unavailable in the standalone core. {PR_REVIEW_INSTALL_HINT}")
            from .cli_commands.pr_review import register_pr_review_command as register
        else:
            from .capabilities.issue_fix.catalog_entry import ISSUE_FIX_INSTALL_HINT, issue_fix_workflow_installed

            if not issue_fix_workflow_installed(builtin_cli_present=False):
                parser.error(f"issue-fix is unavailable in the standalone core. {ISSUE_FIX_INSTALL_HINT}")
            from .capabilities.issue_fix.cli import register_issue_fix_commands as register

        register(subparsers, add_subcommand_format)
        return _dispatch_selected(parse_cli_args(parser, raw_argv), raw_argv)
    if command == "material-lifecycle" and _standalone_core():
        parser, subparsers = build_cli_parser()
        from .capabilities.material_lifecycle.catalog_entry import (
            MATERIAL_LIFECYCLE_INSTALL_HINT,
            material_lifecycle_installed,
        )

        if not material_lifecycle_installed(builtin_cli_present=False):
            parser.error(f"material-lifecycle is unavailable in the standalone core. {MATERIAL_LIFECYCLE_INSTALL_HINT}")
        from .capabilities.material_lifecycle.cli import register_material_lifecycle_commands

        register_material_lifecycle_commands(subparsers, add_subcommand_format)
        return _dispatch_selected(parse_cli_args(parser, raw_argv), raw_argv)
    if command in {"content-ops", "value-connectors"} and _standalone_core():
        parser, subparsers = build_cli_parser()
        from .capabilities.content_ops.catalog_entry import CONTENT_OPS_INSTALL_HINT, content_ops_installed

        if not content_ops_installed(builtin_cli_present=False):
            parser.error(f"{command} is unavailable in the standalone core. {CONTENT_OPS_INSTALL_HINT}")
        if command == "content-ops":
            from .capabilities.content_ops.cli import register_content_ops_commands

            register_content_ops_commands(subparsers, add_subcommand_format)
        else:
            from .capabilities.value_connectors.cli import register_value_connector_commands

            register_value_connector_commands(subparsers, add_subcommand_format)
        return _dispatch_selected(parse_cli_args(parser, raw_argv), raw_argv)
    if command in {"explore", "deepresearch", "external-evidence"} and _standalone_core():
        parser, subparsers = build_cli_parser()
        if _command_argv(raw_argv)[:2] == ["explore", "turn-context"]:
            from .cli_commands.explore_turn_context import register_explore_turn_context

            explore = subparsers.add_parser("explore")
            register_explore_turn_context(
                explore.add_subparsers(dest="explore_command", required=True), add_subcommand_format
            )
            return _dispatch_selected(parse_cli_args(parser, raw_argv), raw_argv)
        from .capabilities.deep_research.catalog_entry import RESEARCH_INSTALL_HINT, research_workflows_installed

        if not research_workflows_installed(builtin_cli_present=False):
            parser.error(f"{command} is unavailable in the standalone core. {RESEARCH_INSTALL_HINT}")
        if command == "explore":
            from .cli_commands.explore import register_explore_commands

            register_explore_commands(subparsers, add_subcommand_format)
        elif command == "deepresearch":
            from .cli_commands.deepresearch import register_deepresearch_command

            register_deepresearch_command(subparsers, add_subcommand_format)
        else:
            from .capabilities.external_research.cli import register_external_evidence_commands

            register_external_evidence_commands(subparsers, add_subcommand_format)
        return _dispatch_selected(parse_cli_args(parser, raw_argv), raw_argv)
    attached_worker_bridge = (
        command == "worker-bridge" and _standalone_core() and _wants_attached_worker_bridge(raw_argv)
    )
    if attached_worker_bridge or (command in _WORKSPACE_COMMANDS and _standalone_core()):
        parser, subparsers = build_cli_parser()
        if not _workspace_installed():
            parser.error(
                "this command is unavailable in the standalone core; "
                "install the matching loopx-workspace wheel in this environment"
            )
        if attached_worker_bridge:
            from .cli_commands.worker_bridge import register_worker_bridge_commands

            register_worker_bridge_commands(subparsers, add_subcommand_format, attached_only=True)
        elif command == "serve-status":
            from .cli_commands.support_control import register_serve_status_command

            register_serve_status_command(subparsers)
        else:
            from .cli_commands.support_control_chat import register_chat_and_dashboard_commands

            register_chat_and_dashboard_commands(subparsers, add_subcommand_format)
        return _dispatch_selected(parse_cli_args(parser, raw_argv), raw_argv)
    if command in _CORE_BACKUP_COMMANDS and _standalone_core():
        from importlib.util import find_spec

        # A complete CLI supplied alongside Core still owns its grammar and diagnostics.
        if find_spec("loopx.cli") is not None:
            return _run_full_cli(raw_argv)
        parser, subparsers = build_cli_parser()
        if command == "backup-state":
            from .cli_commands.support_control_backup import register_backup_state_command as register_backup
        else:
            from .cli_commands.configuration_backup import register_configuration_backup as register_backup

        register_backup(subparsers, add_subcommand_format)
        return _dispatch_selected(parse_cli_args(parser, raw_argv), raw_argv)
    if command == "version":
        version_exports = sys.modules.get("loopx.cli_commands")
        # Inspect bound exports without triggering the lazy facade. Explicit
        # package/full-CLI imports retain their registrar and handler patch points.
        if "loopx.cli" in sys.modules or (
            version_exports is not None
            and ("handle_version_command" in vars(version_exports)
                or "register_version_command" in vars(version_exports))
        ):
            return _run_full_cli(raw_argv)
    if command == "history" and "loopx.cli" in sys.modules:
        # An explicitly loaded facade keeps its existing handler/renderer bindings.
        return _run_full_cli(raw_argv)
    if command in _CORE_UPDATE_COMMANDS and _standalone_core():
        args = parse_cli_args(_build_selected_parser(command), raw_argv)
        return _dispatch_selected(args, raw_argv)
    if command in _SELECTED_COMMANDS or _select_full_install_command(command):
        parser = _build_selected_parser(command)
        try:
            args = parse_cli_args(parser, raw_argv)
        except _SelectedParseRejected as exc:
            if command == "lark-inbox" and _standalone_core():
                LoopXArgumentParser.error(exc.parser, str(exc))
            # The same registrar owns both subcommand grammars. Only root errors need full usage.
            if command == "performance-diagnosis":
                if exc.parser is not parser:
                    LoopXArgumentParser.error(exc.parser, str(exc))
                return _run_full_cli(raw_argv, rejection=exc)
            return _run_full_cli(raw_argv)
        if command == "capability" and args.capability_command == "inspect" and _standalone_core():
            return _dispatch_selected(args, raw_argv)
        if command == "history" and args.history_action is not None and not _standalone_core():
            # Select ordinary reads; maintenance keeps its complete original route.
            return _run_full_cli(raw_argv)
        if command == "capability" and args.capability_command not in _CAPABILITY_DISCOVERY_COMMANDS:
            return _run_full_cli(raw_argv)
        try:
            return _dispatch_selected(args, raw_argv)
        except _SelectedParseRejected as exc:
            # The handler already selected the parser that owns the diagnostic.
            # Render its usage without loading the facade or invoking the handler again.
            LoopXArgumentParser.error(exc.parser, str(exc))
    return _run_full_cli(raw_argv)


if __name__ == "__main__":
    raise SystemExit(main())
