"""Thin Python adapter for TS-owned Todo Markdown rendering."""
from __future__ import annotations

from typing import Any, cast

from ...project_prompt import host_command, shell_arg_for_host
from ..effect_runtime import effect_runtime_result
from ..quota.settlement import render_settlement_progress_markdown


def render_todo_markdown(payload: dict[str, Any]) -> str:
    rendered_recovery_command: str | None = None
    if payload.get("error") and (recovery_command := payload.get("recovery_command")):
        rendered_recovery_command = " ".join(
            [host_command(recovery_command[0]), *(shell_arg_for_host(arg) for arg in recovery_command[1:])]
        )
    settlement_progress_lines = (
        render_settlement_progress_markdown(payload) if not payload.get("error") else []
    )
    return cast(
        str,
        effect_runtime_result(
            "todo.markdown.render",
            {
                "payload": payload,
                "rendered_recovery_command": rendered_recovery_command,
                "settlement_progress_lines": settlement_progress_lines,
            },
        ),
    )
