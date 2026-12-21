from __future__ import annotations

import argparse
from importlib import import_module
from collections.abc import Callable
from pathlib import Path
from typing import Any

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "resolve_goal_project_route": (
        "..control_plane.runtime.goal_project_route",
        "resolve_goal_project_route",
    ),
    "load_registry": ("..history", "load_registry"),
    "registry_goals": ("..registry", "registry_goals"),
    "handle_benchmark_boundary_command": (
        ".benchmark_boundary",
        "handle_benchmark_boundary_command",
    ),
    "register_benchmark_boundary_commands": (
        ".benchmark_boundary",
        "register_benchmark_boundary_commands",
    ),
    "BENCHMARK_CONCURRENCY_COMMANDS": (
        ".benchmark_concurrency",
        "BENCHMARK_CONCURRENCY_COMMANDS",
    ),
    "BENCHMARK_CONCURRENCY_PROJECT_COMMANDS": (
        ".benchmark_concurrency",
        "BENCHMARK_CONCURRENCY_PROJECT_COMMANDS",
    ),
    "handle_benchmark_concurrency_command": (
        ".benchmark_concurrency",
        "handle_benchmark_concurrency_command",
    ),
    "register_benchmark_concurrency_commands": (
        ".benchmark_concurrency",
        "register_benchmark_concurrency_commands",
    ),
    "BENCHMARK_EXPERIMENT_BOARD_COMMANDS": (
        ".benchmark_experiment_board",
        "BENCHMARK_EXPERIMENT_BOARD_COMMANDS",
    ),
    "handle_benchmark_experiment_board_command": (
        ".benchmark_experiment_board",
        "handle_benchmark_experiment_board_command",
    ),
    "register_benchmark_experiment_board_commands": (
        ".benchmark_experiment_board",
        "register_benchmark_experiment_board_commands",
    ),
    "BENCHMARK_GOLDEN_CASES_COMMANDS": (
        ".benchmark_golden_cases",
        "BENCHMARK_GOLDEN_CASES_COMMANDS",
    ),
    "handle_benchmark_golden_cases_command": (
        ".benchmark_golden_cases",
        "handle_benchmark_golden_cases_command",
    ),
    "register_benchmark_golden_cases_commands": (
        ".benchmark_golden_cases",
        "register_benchmark_golden_cases_commands",
    ),
    "BENCHMARK_REBALANCE_COMMANDS": (
        ".benchmark_rebalance",
        "BENCHMARK_REBALANCE_COMMANDS",
    ),
    "handle_benchmark_rebalance_command": (
        ".benchmark_rebalance",
        "handle_benchmark_rebalance_command",
    ),
    "register_benchmark_rebalance_commands": (
        ".benchmark_rebalance",
        "register_benchmark_rebalance_commands",
    ),
    "BENCHMARK_CONTINUATION_COMMANDS": (
        ".benchmark_continuation",
        "BENCHMARK_CONTINUATION_COMMANDS",
    ),
    "handle_benchmark_continuation_command": (
        ".benchmark_continuation",
        "handle_benchmark_continuation_command",
    ),
    "register_benchmark_continuation_commands": (
        ".benchmark_continuation",
        "register_benchmark_continuation_commands",
    ),
    "handle_benchmark_study_command": (".benchmark_study", "handle_benchmark_study_command"),
    "register_benchmark_study_commands": (
        ".benchmark_study",
        "register_benchmark_study_commands",
    ),
    "BENCHMARK_TOKEN_CAPACITY_COMMANDS": (
        ".benchmark_token_capacity",
        "BENCHMARK_TOKEN_CAPACITY_COMMANDS",
    ),
    "handle_benchmark_token_capacity_command": (
        ".benchmark_token_capacity",
        "handle_benchmark_token_capacity_command",
    ),
    "register_benchmark_token_capacity_commands": (
        ".benchmark_token_capacity",
        "register_benchmark_token_capacity_commands",
    ),
    "handle_benchmark_trajectory_command": (
        ".benchmark_trajectory",
        "handle_benchmark_trajectory_command",
    ),
    "register_benchmark_trajectory_commands": (
        ".benchmark_trajectory",
        "register_benchmark_trajectory_commands",
    ),
    "handle_benchmark_frontier_command": (
        ".benchmark_frontier",
        "handle_benchmark_frontier_command",
    ),
    "register_benchmark_frontier_commands": (
        ".benchmark_frontier",
        "register_benchmark_frontier_commands",
    ),
}


def _benchmark_project_commands() -> set[str]:
    return (
        set(_lazy("BENCHMARK_CONCURRENCY_PROJECT_COMMANDS"))
        | set(_lazy("BENCHMARK_EXPERIMENT_BOARD_COMMANDS"))
        | set(_lazy("BENCHMARK_TOKEN_CAPACITY_COMMANDS"))
    )


def __getattr__(name: str) -> Any:
    if name == "BENCHMARK_PROJECT_COMMANDS":
        value = _benchmark_project_commands()
        globals()[name] = value
        return value
    spec = _LAZY_EXPORTS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = spec
    value = getattr(import_module(module_name, __package__), attr_name)
    globals()[name] = value
    return value


def _lazy(name: str) -> Any:
    return globals()[name] if name in globals() else __getattr__(name)

AddSubcommandFormat = Callable[[argparse.ArgumentParser], None]
OutputFormat = Callable[..., str]
PrintPayload = Callable[..., None]


def _registry_has_goal(registry_path: Path, goal_id: str) -> bool:
    registry = _lazy("load_registry")(registry_path.expanduser().resolve())
    return any(
        str(item.get("id") or "") == goal_id for item in _lazy("registry_goals")(registry)
    )


def _resolve_benchmark_project(
    args: argparse.Namespace,
    *,
    registry_path: Path,
) -> Path | None:
    if args.benchmark_command in _lazy("BENCHMARK_GOLDEN_CASES_COMMANDS"):
        if not getattr(args, "goal_id", None):
            return None
    elif args.benchmark_command not in _benchmark_project_commands():
        return None
    goal_id = str(args.goal_id)
    project_override = getattr(args, "project", None)
    if project_override is None:
        _, project, _ = _lazy("resolve_goal_project_route")(
            registry_path=registry_path,
            goal_id=goal_id,
        )
        return project

    requested = Path(project_override).expanduser().resolve()
    requested_registry = requested / ".loopx" / "registry.json"
    route_registry = registry_path
    if not _registry_has_goal(route_registry, goal_id) and _registry_has_goal(
        requested_registry, goal_id
    ):
        route_registry = requested_registry
    if _registry_has_goal(route_registry, goal_id):
        _, project, _ = _lazy("resolve_goal_project_route")(
            registry_path=route_registry,
            goal_id=goal_id,
            project_override=requested,
        )
        return project
    if args.benchmark_command == "terminal-reconcile":
        raise ValueError("managed terminal reconciliation requires a registered Goal")
    return requested


def _benchmark_project_parser(args: argparse.Namespace) -> argparse.ArgumentParser:
    if args.benchmark_command in _lazy("BENCHMARK_GOLDEN_CASES_COMMANDS"):
        return args.benchmark_golden_cases_parser
    if args.benchmark_command in _lazy("BENCHMARK_CONTINUATION_COMMANDS"):
        return args.benchmark_continuation_parser
    if args.benchmark_command in _lazy("BENCHMARK_REBALANCE_COMMANDS"):
        return args.benchmark_rebalance_parser
    if args.benchmark_command in _lazy("BENCHMARK_CONCURRENCY_COMMANDS"):
        return args.benchmark_concurrency_parser
    if args.benchmark_command in _lazy("BENCHMARK_TOKEN_CAPACITY_COMMANDS"):
        return args.benchmark_token_capacity_parser
    return args.benchmark_experiment_board_parser


def register_benchmark_command_group(
    subparsers: argparse._SubParsersAction,
    add_subcommand_format: AddSubcommandFormat,
) -> None:
    benchmark_parser = subparsers.add_parser(
        "benchmark",
        help="Provider-neutral benchmark integrity and evidence boundaries.",
    )
    benchmark_sub = benchmark_parser.add_subparsers(
        dest="benchmark_command",
        required=True,
    )
    _lazy("register_benchmark_boundary_commands")(benchmark_sub, add_subcommand_format)
    _lazy("register_benchmark_continuation_commands")(benchmark_sub, add_subcommand_format)
    _lazy("register_benchmark_concurrency_commands")(benchmark_sub, add_subcommand_format)
    _lazy("register_benchmark_token_capacity_commands")(
        benchmark_sub, add_subcommand_format
    )
    _lazy("register_benchmark_rebalance_commands")(benchmark_sub, add_subcommand_format)
    _lazy("register_benchmark_experiment_board_commands")(
        benchmark_sub,
        add_subcommand_format,
    )
    _lazy("register_benchmark_study_commands")(benchmark_sub, add_subcommand_format)
    _lazy("register_benchmark_golden_cases_commands")(benchmark_sub, add_subcommand_format)
    _lazy("register_benchmark_trajectory_commands")(benchmark_sub, add_subcommand_format)
    _lazy("register_benchmark_frontier_commands")(benchmark_sub, add_subcommand_format)


def handle_benchmark_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    print_payload: PrintPayload,
    output_format: OutputFormat,
) -> int | None:
    if args.command != "benchmark":
        return None
    try:
        handled = _lazy("handle_benchmark_frontier_command")(
            args, print_payload=print_payload, output_format=output_format,
        )
    except (OSError, UnicodeError, ValueError) as exc:
        print_payload({"ok": False, "error": str(exc)}, output_format(args), lambda p: f"Error: {p.get('error')}\n")
        return 1
    if handled is not None:
        return handled
    handled = _lazy("handle_benchmark_trajectory_command")(
        args, registry_path=registry_path, print_payload=print_payload, output_format=output_format,
    )
    if handled is not None:
        return handled
    handled = _lazy("handle_benchmark_continuation_command")(
        args,
        print_payload=print_payload,
        output_format=output_format,
    )
    if handled is not None:
        return handled
    handled = _lazy("handle_benchmark_rebalance_command")(
        args,
        print_payload=print_payload,
        output_format=output_format,
    )
    if handled is not None:
        return handled
    try:
        project = _resolve_benchmark_project(args, registry_path=registry_path)
    except (OSError, UnicodeError, ValueError) as exc:
        _benchmark_project_parser(args).error(str(exc))
    handled = _lazy("handle_benchmark_boundary_command")(
        args,
        print_payload=print_payload,
        output_format=output_format,
    )
    if handled is not None:
        return handled
    handled = _lazy("handle_benchmark_study_command")(
        args,
        print_payload=print_payload,
        output_format=output_format,
    )
    if handled is not None:
        return handled
    handled = _lazy("handle_benchmark_golden_cases_command")(
        args,
        project=project,
        print_payload=print_payload,
        output_format=output_format,
    )
    if handled is not None:
        return handled
    handled = _lazy("handle_benchmark_concurrency_command")(
        args,
        project=project,
        print_payload=print_payload,
        output_format=output_format,
    )
    if handled is not None:
        return handled
    handled = _lazy("handle_benchmark_token_capacity_command")(
        args,
        project=project,
        print_payload=print_payload,
        output_format=output_format,
    )
    if handled is not None:
        return handled
    return _lazy("handle_benchmark_experiment_board_command")(
        args,
        project=project,
        print_payload=print_payload,
        output_format=output_format,
    )
