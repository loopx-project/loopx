from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path

from ..command_invocation import validate_cli_bin
from ..host_mode_planner import (
    SUPPORTED_HOST_CAPABILITIES,
    SUPPORTED_INTENTS,
    SUPPORTED_TURN_HOST_IDENTITIES,
    HostModePlanError,
    build_host_mode_plan,
    render_host_mode_plan_markdown,
)
from ..paths import validate_goal_id_path_segment


def _require_directory_candidate(path: Path, *, flag: str, field: str) -> Path:
    if path.is_symlink() and not path.exists():
        raise HostModePlanError(
            field=field, reason=f"{flag} must not be a broken symbolic link"
        )
    if path.exists() and not path.is_dir():
        raise HostModePlanError(
            field=field, reason=f"{flag} must be a directory path, not a regular file"
        )
    for parent in path.parents:
        if parent.is_symlink() and not parent.exists():
            raise HostModePlanError(
                field=field,
                reason=f"{flag} must not traverse a broken symbolic link",
            )
        if parent.exists():
            if not parent.is_dir():
                raise HostModePlanError(
                    field=field,
                    reason=f"{flag} parent must be a directory path, not a regular file",
                )
            break
    return path


def _validate_host_mode_plan_cli_inputs(
    args: argparse.Namespace,
    *,
    runtime_root: str | None,
) -> tuple[str, str | None]:
    raw_registry = getattr(args, "registry", None)
    if raw_registry is not None and not str(raw_registry).strip():
        raise HostModePlanError(
            field="registry", reason="--registry must be a non-empty path"
        )
    try:
        goal_id = validate_goal_id_path_segment(args.goal_id)
    except ValueError as exc:
        raise HostModePlanError(field="goal_id", reason=str(exc)) from exc
    try:
        validate_cli_bin(str(args.cli_bin))
    except ValueError as exc:
        raise HostModePlanError(field="cli_bin", reason=str(exc)) from exc
    if args.agent_id is not None and not str(args.agent_id).strip():
        raise HostModePlanError(
            field="agent_id", reason="--agent-id must not be empty"
        )
    for item in args.registered_agents or []:
        if not str(item).strip():
            raise HostModePlanError(
                field="registered_agents",
                reason="--registered-agent must not be empty",
            )
    for item in args.available_capabilities or []:
        if not str(item).strip():
            raise HostModePlanError(
                field="available_capabilities",
                reason="--available-capability must not be empty",
            )
    validated_runtime_root: str | None = None
    if runtime_root is not None:
        if not str(runtime_root).strip():
            raise HostModePlanError(
                field="runtime_root", reason="--runtime-root must be a non-empty path"
            )
        try:
            expanded = Path(str(runtime_root)).expanduser()
        except RuntimeError as exc:
            raise HostModePlanError(
                field="runtime_root",
                reason="--runtime-root home directory could not be resolved",
            ) from exc
        _require_directory_candidate(
            expanded, flag="--runtime-root", field="runtime_root"
        )
        validated_runtime_root = str(expanded)
    return goal_id, validated_runtime_root


PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]],
    None,
]
FormatSelector = Callable[..., str]
AddFormat = Callable[[argparse.ArgumentParser], None]


def register_host_mode_plan_command(
    subparsers: argparse._SubParsersAction,
    add_subcommand_format: AddFormat,
) -> None:
    parser = subparsers.add_parser(
        "host-mode-plan",
        help="Select a read-only LoopX Turn/connector host mode from intent and host capabilities.",
        description=(
            "Build a public-safe host-mode selector plan on top of the shipped "
            "LoopX Turn and runtime connector contracts. It maps visible TUI, "
            "isolated headless Turn, IM/gateway intake, shell/service timer, "
            "and hybrid handoff modes to preview commands without launching a "
            "host, writing state, or spending quota."
        ),
    )
    add_subcommand_format(parser)
    parser.add_argument("--goal-id", required=True, help="Goal id the host-mode plan is scoped to.")
    parser.add_argument(
        "--intent",
        dest="user_intent",
        action="append",
        default=[],
        help="User intent signal. Repeatable. One of: " + ", ".join(SUPPORTED_INTENTS) + ".",
    )
    parser.add_argument(
        "--host-capability",
        dest="host_capabilities",
        action="append",
        default=[],
        help=(
            "Advertised host capability. Repeatable. One of: "
            + ", ".join(SUPPORTED_HOST_CAPABILITIES)
            + "."
        ),
    )
    parser.add_argument("--agent-id", help="Registered agent id to scope Turn and quota preview commands.")
    parser.add_argument(
        "--host-identity",
        choices=[*SUPPORTED_TURN_HOST_IDENTITIES, "opencode", "pi"],
        help=(
            "Explicit visible host identity. Required to keep visible_tui mapped to the "
            "actual host instead of assuming Codex CLI. One of: "
            + ", ".join([*SUPPORTED_TURN_HOST_IDENTITIES, "opencode", "pi"])
            + " (`opencode` maps to the generic-cli Turn host with the opencode_goal_loop connector; `pi` maps to the generic-cli Turn host with the pi_goal_loop connector)."
        ),
    )
    parser.add_argument(
        "--registered-agent",
        dest="registered_agents",
        action="append",
        default=[],
        help="Registered agent id for identity resolution. Repeatable.",
    )
    parser.add_argument(
        "--available-capability",
        dest="available_capabilities",
        action="append",
        default=[],
        help="Capability passed into generated Turn/quota preview commands. Repeatable.",
    )
    parser.add_argument(
        "--cli-bin",
        default="loopx",
        help="LoopX CLI binary name embedded in generated preview commands.",
    )


def handle_host_mode_plan_command(
    args: argparse.Namespace,
    *,
    output_format: FormatSelector,
    print_payload: PrintPayload,
    registry_path: Path | None = None,
    runtime_root: str | None = None,
) -> int | None:
    if args.command != "host-mode-plan":
        return None
    try:
        goal_id, validated_runtime_root = _validate_host_mode_plan_cli_inputs(
            args, runtime_root=runtime_root
        )
        payload = build_host_mode_plan(
            goal_id=goal_id,
            user_intent=args.user_intent,
            host_capabilities=args.host_capabilities,
            agent_id=args.agent_id,
            registered_agents=args.registered_agents or None,
            cli_bin=args.cli_bin,
            available_capabilities=args.available_capabilities or None,
            host_identity=args.host_identity,
            registry_path=registry_path,
            runtime_root=validated_runtime_root,
        )
    except HostModePlanError as exc:
        payload = exc.to_payload()
    except (ValueError, OSError, RuntimeError) as exc:
        payload = HostModePlanError(field="cli_input", reason=str(exc)).to_payload()
    print_payload(payload, output_format(args), render_host_mode_plan_markdown)
    return 0 if payload.get("ok") else 1
