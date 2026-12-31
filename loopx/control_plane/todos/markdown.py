from __future__ import annotations

from collections.abc import Mapping
from enum import Enum
from pathlib import Path
from typing import Any

from ...project_prompt import host_command, shell_arg_for_host
from ..effect_runtime import effect_runtime_projection_result
from ..quota.settlement import render_settlement_progress_markdown

TODO_MARKDOWN_RENDER_METHOD = "todo.markdown.render"
TODO_MARKDOWN_RENDER_REQUEST_SCHEMA = "todo_markdown_render_request_v0"
TODO_MARKDOWN_RENDER_RESULT_SCHEMA = "todo_markdown_render_result_v0"


def _wire_value(value: Any) -> Any:
    if isinstance(value, Enum):
        return _wire_value(value.value)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Mapping):
        return {str(key): _wire_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_wire_value(item) for item in value]
    return value


def _render_recovery_command(payload: Mapping[str, Any]) -> str | None:
    if not payload.get("error"):
        return None
    recovery_command = payload.get("recovery_command")
    if not recovery_command:
        return None
    return " ".join(
        [
            host_command(recovery_command[0]),
            *(shell_arg_for_host(arg) for arg in recovery_command[1:]),
        ]
    )


def render_todo_markdown(payload: dict[str, Any]) -> str:
    """Delegate Todo CLI markdown rendering to the TypeScript policy owner."""
    settlement_progress_lines = (
        [] if payload.get("error") else render_settlement_progress_markdown(payload)
    )
    response = effect_runtime_projection_result(
        TODO_MARKDOWN_RENDER_METHOD,
        {
            "schema_version": TODO_MARKDOWN_RENDER_REQUEST_SCHEMA,
            "payload": _wire_value(payload),
            "rendered_recovery_command": _render_recovery_command(payload),
            "settlement_progress_lines": settlement_progress_lines,
        },
    )
    markdown = response.get("markdown") if isinstance(response, Mapping) else None
    if (
        not isinstance(response, Mapping)
        or response.get("schema_version") != TODO_MARKDOWN_RENDER_RESULT_SCHEMA
        or not isinstance(markdown, str)
    ):
        raise RuntimeError(
            "TypeScript todo.markdown.render returned an invalid response"
        )
    return markdown
