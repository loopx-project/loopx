from __future__ import annotations

import argparse
from collections.abc import Callable

from ..command_invocation import validate_cli_bin
from ..presets import (
    PRESET_IDS,
    PRESET_PICKER_SCHEMA_VERSION,
    build_beginner_preset_packet,
    render_beginner_preset_markdown,
)


PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]],
    None,
]
FormatSelector = Callable[..., str]
AddFormat = Callable[[argparse.ArgumentParser], None]


def _require_non_empty_single_line(value: object, flag: str) -> str:
    text = str(value)
    if not text.strip():
        raise ValueError(f"{flag} must not be empty")
    if any(ord(ch) < 32 for ch in text):
        raise ValueError(f"{flag} must not contain control characters")
    return text


def _render_preset_markdown(payload: dict[str, object]) -> str:
    if payload.get("ok") is False and payload.get("error"):
        return "\n".join(
            [
                "# LoopX beginner preset picker",
                "",
                "- ok: `False`",
                f"- error: {payload['error']}",
            ]
        )
    return render_beginner_preset_markdown(payload)


def _add_preset_runtime_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--cli-bin",
        default="loopx",
        help="LoopX CLI binary name to show in rendered commands.",
    )
    parser.add_argument(
        "--project",
        default=".",
        help="Project path to show in the start-goal fallback command.",
    )
    parser.add_argument(
        "--goal-id",
        default="<goal-id>",
        help="Goal id placeholder or concrete goal id to show in follow-up commands.",
    )
    parser.add_argument(
        "--agent-id",
        default="<agent-id>",
        help="Agent id placeholder or concrete registered agent id to show in follow-up commands.",
    )
    parser.add_argument(
        "--agent-scope",
        default="<agent-scope>",
        help="Agent scope placeholder or concrete scope text to show in heartbeat commands.",
    )


def register_preset_commands(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    add_subcommand_format: AddFormat,
) -> None:
    preset_parser = subparsers.add_parser(
        "preset",
        help="List beginner LoopX presets and render safe start packets.",
    )
    preset_sub = preset_parser.add_subparsers(dest="preset_command", required=True)

    list_parser = preset_sub.add_parser(
        "list",
        help="List beginner presets with copyable LoopX start and heartbeat commands.",
    )
    add_subcommand_format(list_parser)
    _add_preset_runtime_args(list_parser)

    show_parser = preset_sub.add_parser(
        "show",
        help="Show one beginner preset with its exact start packet.",
    )
    add_subcommand_format(show_parser)
    show_parser.add_argument(
        "preset_id",
        choices=PRESET_IDS,
        help="Beginner preset id to render.",
    )
    _add_preset_runtime_args(show_parser)


def handle_preset_command(
    args: argparse.Namespace,
    *,
    output_format: FormatSelector,
    print_payload: PrintPayload,
) -> int | None:
    if args.command != "preset":
        return None
    try:
        cli_bin = validate_cli_bin(str(args.cli_bin))
        project = _require_non_empty_single_line(args.project, "--project")
        goal_id = _require_non_empty_single_line(args.goal_id, "--goal-id")
        agent_id = _require_non_empty_single_line(args.agent_id, "--agent-id")
        agent_scope = _require_non_empty_single_line(
            args.agent_scope, "--agent-scope"
        )
        payload = build_beginner_preset_packet(
            preset_id=getattr(args, "preset_id", None),
            cli_bin=cli_bin,
            project=project,
            goal_id=goal_id,
            agent_id=agent_id,
            agent_scope=agent_scope,
        )
    except ValueError as exc:
        payload = {
            "ok": False,
            "schema_version": PRESET_PICKER_SCHEMA_VERSION,
            "error": str(exc),
        }
    print_payload(payload, output_format(args), _render_preset_markdown)
    return 0 if payload.get("ok") is True else 1
