"""Thin Python adapter for TS-owned Todo Markdown rendering."""
from __future__ import annotations

from typing import Any, cast

from ...project_prompt import host_command, shell_arg_for_host
from ..effect_runtime import effect_runtime_result
from ..quota.settlement import render_settlement_progress_markdown
from ..runtime.effect_client_errors import (
    EffectRuntimeIOError,
    EffectRuntimeLockTimeout,
    EffectRuntimeStartupError,
)


def _render_host_fallback_markdown(
    payload: dict[str, Any], exc: Exception, *,
    rendered_recovery_command: str | None, settlement_progress_lines: list[str],
) -> str:
    """Preserve already-computed errors and committed receipts when TS rendering fails."""
    lines = ["# LoopX Todo", ""]
    keys = (
        "ok", "goal_id", "command", "todo_command", "role", "section", "state_file",
        "changed", "added", "todo_id", "status", "claimed_by", "claimed", "released",
        "provider_revision", "cursor", "claim_operation_id", "operation_id", "error_code", "error",
    )
    for key in keys:
        if (val := payload.get(key)) is not None:
            lines.append(f"- {key}: {val}" if key == "error" else f"- {key}: `{val}`")
    if isinstance(r := payload.get("rollout_event"), dict) and r.get("event_id"):
        lines.append(f"- rollout_event: `event_id={r.get('event_id')}` `kind={r.get('event_kind')}` `status={r.get('status')}`")
    if isinstance(rec := payload.get("recovery"), dict) and rec.get("reason"):
        lines.append(f"- recovery: {rec['reason']}")
    if rendered_recovery_command:
        lines.extend(["", "Read the original operation receipt:", "```sh", rendered_recovery_command, "```"])
    lines.extend(settlement_progress_lines)
    lines.extend(["", "## Host Render Diagnostic", "", f"- render_fallback_reason: {exc}"])
    return "\n".join(lines)


def render_todo_markdown(payload: dict[str, Any]) -> str:
    rendered_recovery_command = (
        " ".join([host_command(rc[0]), *(shell_arg_for_host(arg) for arg in rc[1:])])
        if payload.get("error") and (rc := payload.get("recovery_command")) else None
    )
    settlement_progress_lines = render_settlement_progress_markdown(payload) if not payload.get("error") else []
    try:
        return cast(str, effect_runtime_result("todo.markdown.render", {
            "payload": payload, "rendered_recovery_command": rendered_recovery_command,
            "settlement_progress_lines": settlement_progress_lines,
        }))
    except (EffectRuntimeStartupError, EffectRuntimeIOError, EffectRuntimeLockTimeout) as exc:
        return _render_host_fallback_markdown(
            payload, exc, rendered_recovery_command=rendered_recovery_command,
            settlement_progress_lines=settlement_progress_lines,
        )
