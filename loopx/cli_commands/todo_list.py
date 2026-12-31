"""Todo read CLI transport; provider rules stay in the existing read owner."""
from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .todo_event import RolloutEventAppender


def handle_todo_list_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
    print_payload: Callable[[dict[str, object], str, Callable[[dict[str, object]], str]], None],
    append_cli_rollout_event: RolloutEventAppender,
    format_name: str | None = None,
    list_reader: Callable[..., dict[str, object]] | None = None,
) -> int:
    try:
        from .todo_argument_validation import (
            validate_capability_gap_options,
            validate_shared_todo_options,
            validate_todo_list_options,
        )

        validate_shared_todo_options(args)
        validate_capability_gap_options(args)
        validate_todo_list_options(args)
        if list_reader is None:
            from ..control_plane.todos.list_readback import list_goal_todos

            reader = list_goal_todos
        else:
            reader = list_reader
        payload = reader(
            registry_path=registry_path,
            goal_id=args.goal_id,
            role=args.role,
            status=args.status,
            todo_id=args.todo_id,
            agent_id=args.agent_id,
            limit=args.todo_limit,
            thin=bool(args.todo_thin),
            **({"summary": True} if getattr(args, "todo_summary", False) else {}),
            **({"include_archived": True} if getattr(args, "include_archived", False) else {}),
            project=Path(args.project).expanduser() if args.project else None,
            state_file=Path(args.state_file).expanduser() if args.state_file else None,
            runtime_root_arg=runtime_root_arg,
            json_references=(format_name or str(getattr(args, "format", None) or "markdown")) == "json",
        )
    except Exception as exc:
        from ..usage_ping import capture_failure
        from .todo_event import todo_error_payload

        capture_failure(exc)
        payload = todo_error_payload(
            args, exc, registry_path=registry_path, runtime_root_arg=runtime_root_arg,
        )
    from .todo_event import append_todo_rollout_event

    append_todo_rollout_event(
        payload, args=args, registry_path=registry_path,
        runtime_root_arg=runtime_root_arg,
        append_cli_rollout_event=append_cli_rollout_event,
    )
    output_format = format_name or str(getattr(args, "format", None) or "markdown")

    def _render_todo_markdown(item: dict[str, object]) -> str:
        from ..control_plane.todos.markdown import render_todo_markdown

        return render_todo_markdown(item)

    print_payload(payload, output_format, _render_todo_markdown)
    return 0 if payload.get("ok") else 1
