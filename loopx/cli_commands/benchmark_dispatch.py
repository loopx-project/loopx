from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path

from ..control_plane.runtime.goal_project_route import resolve_goal_project_route
from ..history import load_registry
from ..registry import registry_goals
from .benchmark_boundary import (
    handle_benchmark_boundary_command,
    register_benchmark_boundary_commands,
)
from .benchmark_concurrency import (
    BENCHMARK_CONCURRENCY_COMMANDS,
    BENCHMARK_CONCURRENCY_PROJECT_COMMANDS,
    handle_benchmark_concurrency_command,
    register_benchmark_concurrency_commands,
)
from .benchmark_experiment_board import (
    BENCHMARK_EXPERIMENT_BOARD_COMMANDS,
    handle_benchmark_experiment_board_command,
    register_benchmark_experiment_board_commands,
)
from .benchmark_golden_cases import (
    BENCHMARK_GOLDEN_CASES_COMMANDS,
    handle_benchmark_golden_cases_command,
    register_benchmark_golden_cases_commands,
)
from .benchmark_rebalance import (
    BENCHMARK_REBALANCE_COMMANDS,
    handle_benchmark_rebalance_command,
    register_benchmark_rebalance_commands,
)
from .benchmark_continuation import (
    BENCHMARK_CONTINUATION_COMMANDS,
    handle_benchmark_continuation_command,
    register_benchmark_continuation_commands,
)
from .benchmark_study import (
    handle_benchmark_study_command,
    register_benchmark_study_commands,
)
from .benchmark_token_capacity import (
    BENCHMARK_TOKEN_CAPACITY_COMMANDS,
    handle_benchmark_token_capacity_command,
    register_benchmark_token_capacity_commands,
)

from .benchmark_trajectory import (
    handle_benchmark_trajectory_command,
    register_benchmark_trajectory_commands,
)
from .benchmark_frontier import (
    handle_benchmark_frontier_command,
    register_benchmark_frontier_commands,
)

AddSubcommandFormat = Callable[[argparse.ArgumentParser], None]
OutputFormat = Callable[..., str]
PrintPayload = Callable[..., None]

BENCHMARK_PROJECT_COMMANDS = (
    BENCHMARK_CONCURRENCY_PROJECT_COMMANDS
    | BENCHMARK_EXPERIMENT_BOARD_COMMANDS
    | BENCHMARK_TOKEN_CAPACITY_COMMANDS
)


def _registry_has_goal(registry_path: Path, goal_id: str) -> bool:
    registry = load_registry(registry_path.expanduser().resolve())
    return any(
        str(item.get("id") or "") == goal_id for item in registry_goals(registry)
    )


def _resolve_benchmark_project(
    args: argparse.Namespace,
    *,
    registry_path: Path,
) -> Path | None:
    if args.benchmark_command in BENCHMARK_GOLDEN_CASES_COMMANDS:
        if not getattr(args, "goal_id", None):
            return None
    elif args.benchmark_command not in BENCHMARK_PROJECT_COMMANDS:
        return None
    goal_id = str(args.goal_id)
    project_override = getattr(args, "project", None)
    if project_override is None:
        _, project, _ = resolve_goal_project_route(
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
        _, project, _ = resolve_goal_project_route(
            registry_path=route_registry,
            goal_id=goal_id,
            project_override=requested,
        )
        return project
    if args.benchmark_command == "terminal-reconcile":
        raise ValueError("managed terminal reconciliation requires a registered Goal")
    return requested


def _benchmark_project_parser(args: argparse.Namespace) -> argparse.ArgumentParser:
    if args.benchmark_command in BENCHMARK_GOLDEN_CASES_COMMANDS:
        return args.benchmark_golden_cases_parser
    if args.benchmark_command in BENCHMARK_CONTINUATION_COMMANDS:
        return args.benchmark_continuation_parser
    if args.benchmark_command in BENCHMARK_REBALANCE_COMMANDS:
        return args.benchmark_rebalance_parser
    if args.benchmark_command in BENCHMARK_CONCURRENCY_COMMANDS:
        return args.benchmark_concurrency_parser
    if args.benchmark_command in BENCHMARK_TOKEN_CAPACITY_COMMANDS:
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
    register_benchmark_boundary_commands(benchmark_sub, add_subcommand_format)
    register_benchmark_continuation_commands(benchmark_sub, add_subcommand_format)
    register_benchmark_concurrency_commands(benchmark_sub, add_subcommand_format)
    register_benchmark_token_capacity_commands(
        benchmark_sub, add_subcommand_format
    )
    register_benchmark_rebalance_commands(benchmark_sub, add_subcommand_format)
    register_benchmark_experiment_board_commands(
        benchmark_sub,
        add_subcommand_format,
    )
    register_benchmark_study_commands(benchmark_sub, add_subcommand_format)
    register_benchmark_golden_cases_commands(benchmark_sub, add_subcommand_format)
    register_benchmark_trajectory_commands(benchmark_sub, add_subcommand_format)
    register_benchmark_frontier_commands(benchmark_sub, add_subcommand_format)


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
        handled = handle_benchmark_frontier_command(
            args, print_payload=print_payload, output_format=output_format,
        )
    except (OSError, UnicodeError, ValueError) as exc:
        print_payload({"ok": False, "error": str(exc)}, output_format(args), lambda p: f"Error: {p.get('error')}\n")
        return 1
    if handled is not None:
        return handled
    handled = handle_benchmark_trajectory_command(
        args, registry_path=registry_path, print_payload=print_payload, output_format=output_format,
    )
    if handled is not None:
        return handled
    handled = handle_benchmark_continuation_command(
        args,
        print_payload=print_payload,
        output_format=output_format,
    )
    if handled is not None:
        return handled
    handled = handle_benchmark_rebalance_command(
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
    handled = handle_benchmark_boundary_command(
        args,
        print_payload=print_payload,
        output_format=output_format,
    )
    if handled is not None:
        return handled
    handled = handle_benchmark_study_command(
        args,
        print_payload=print_payload,
        output_format=output_format,
    )
    if handled is not None:
        return handled
    handled = handle_benchmark_golden_cases_command(
        args,
        project=project,
        print_payload=print_payload,
        output_format=output_format,
    )
    if handled is not None:
        return handled
    handled = handle_benchmark_concurrency_command(
        args,
        project=project,
        print_payload=print_payload,
        output_format=output_format,
    )
    if handled is not None:
        return handled
    handled = handle_benchmark_token_capacity_command(
        args,
        project=project,
        print_payload=print_payload,
        output_format=output_format,
    )
    if handled is not None:
        return handled
    return handle_benchmark_experiment_board_command(
        args,
        project=project,
        print_payload=print_payload,
        output_format=output_format,
    )
