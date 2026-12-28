from __future__ import annotations

import argparse
import json
from pathlib import Path
from collections.abc import Callable


PrintPayload = Callable[[dict[str, object], str, Callable[[dict[str, object]], str]], None]
OutputFormat = Callable[[argparse.Namespace], str]


def register_explore_turn_context(
    subcommands: argparse._SubParsersAction[argparse.ArgumentParser],
    add_subcommand_format: Callable[[argparse.ArgumentParser], None],
) -> None:
    context = subcommands.add_parser(
        "turn-context", help="Read bounded enabled Explore evidence and planning guidance for an agent turn."
    )
    add_subcommand_format(context)
    context.add_argument("--goal-id", required=True)
    context.add_argument("--agent-id", required=True)
    context.add_argument("--todo-id", help="Prioritize this current task's explicit question links; does not select or claim work.")
    context.add_argument("--result-limit", type=int, default=3, help="Evidence details and measurement groups per page (1..20); default 3.")
    context.add_argument("--result-offset", type=int, default=0, help="Continue using the previous page's result_revision.")
    context.add_argument("--result-node", help="Read evidence for one question node.")
    context.add_argument("--result-revision", help="Evidence revision returned by the previous page; rejects changed evidence.")


def render_explore_turn_context_markdown(payload: dict[str, object]) -> str:
    if "graph_enabled" in payload and "harness_enabled" in payload:
        return "# Explore Harness turn context\n\n```json\n" + json.dumps(payload, ensure_ascii=False, indent=2) + "\n```\n"
    return f"# LoopX Explore\n\n- ok: `{payload.get('ok')}`\n- error: `{payload.get('error')}`\n"


def handle_explore_turn_context(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
    print_payload: PrintPayload,
    output_format: OutputFormat,
) -> int:
    from ..capabilities.explore.turn_context import explore_turn_context
    from ..control_plane.runtime.runtime_projection_route import (
        compact_goal_source_runtime_route,
        resolve_goal_source_runtime_route,
    )

    fmt = output_format(args)
    try:
        route = resolve_goal_source_runtime_route(
            registry_path=registry_path,
            goal_id=args.goal_id,
            runtime_root_override=runtime_root_arg,
        )
        payload = explore_turn_context(
            registry_path=Path(str(route["source_registry"])),
            runtime_root=Path(str(route["source_runtime_root"])),
            goal_id=args.goal_id,
            agent_id=args.agent_id,
            todo_id=args.todo_id,
            result_limit=args.result_limit,
            result_offset=args.result_offset,
            result_node=args.result_node,
            result_revision=args.result_revision,
        )
        payload["source_runtime_route"] = compact_goal_source_runtime_route(route)
    except Exception as exc:
        payload = {"ok": False, "schema_version": "loopx_explore_error_v0", "error": str(exc)}
    print_payload(payload, fmt, render_explore_turn_context_markdown)
    return 0 if payload.get("ok") else 1
