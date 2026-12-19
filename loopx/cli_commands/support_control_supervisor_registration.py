from __future__ import annotations

import argparse
from collections.abc import Callable

AddFormat = Callable[[argparse.ArgumentParser], None]

SUPERVISOR_CONTROL_COMMANDS = frozenset(
    {
        "supervisor-event",
        "supervisor-observe",
        "supervisor-prompt",
    }
)


def register_supervisor_control_commands(
    subparsers: argparse._SubParsersAction,
    add_subcommand_format: AddFormat,
) -> None:
    prompt_parser = subparsers.add_parser(
        "supervisor-prompt",
        help="Generate the dedicated prompt for an opt-in proposal-only peer supervisor.",
    )
    add_subcommand_format(prompt_parser)
    prompt_parser.add_argument("--goal-id", required=True, help="Stable LoopX goal id.")
    prompt_parser.add_argument(
        "--agent-id",
        required=True,
        help="Registered peer configured as coordination.supervisor.agent_id.",
    )
    prompt_parser.add_argument(
        "--active-state",
        help="Active goal state file. Defaults to the registry goal state_file.",
    )
    prompt_parser.add_argument(
        "--cli-bin",
        default="loopx",
        help="Command name embedded in generated observation commands.",
    )

    observe_parser = subparsers.add_parser(
        "supervisor-observe",
        help="Build one read-only supervisor packet over peer status and evidence.",
    )
    add_subcommand_format(observe_parser)
    observe_parser.add_argument("--goal-id", required=True, help="Stable LoopX goal id.")
    observe_parser.add_argument(
        "--agent-id",
        required=True,
        help="Registered peer configured as coordination.supervisor.agent_id.",
    )
    observe_parser.add_argument(
        "--peer-offset",
        type=int,
        default=0,
        help="Zero-based offset into the ranked supervised peer list for bounded pagination.",
    )
    observe_parser.add_argument(
        "--peer-order-digest",
        default=None,
        help="Ranked peer-order digest from page 0 required when paginating with --peer-offset > 0.",
    )

    event_parser = subparsers.add_parser(
        "supervisor-event",
        help="Preview, append, or read durable supervisor proposals and host receipts.",
    )
    add_subcommand_format(event_parser)
    event_parser.add_argument(
        "supervisor_event_action",
        choices=("propose", "receipt", "list"),
    )
    event_parser.add_argument("--goal-id", required=True)
    event_parser.add_argument(
        "--agent-id",
        required=True,
        help="Registered peer configured as coordination.supervisor.agent_id.",
    )
    event_parser.add_argument(
        "--decision-json",
        help="Local JSON object for `propose`; its path is never recorded.",
    )
    event_parser.add_argument(
        "--receipt-json",
        help="Local JSON object for `receipt`; its path is never recorded.",
    )
    event_parser.add_argument(
        "--execute",
        action="store_true",
        help="Append the validated event. Omit for a no-write preview.",
    )
