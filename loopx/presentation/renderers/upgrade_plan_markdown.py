"""Pure Markdown renderer for ``loopx upgrade-plan`` payloads."""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from ..markdown import markdown_scalar

Payload = dict[str, object]
PayloadView = Mapping[str, object]

_SUMMARY_MARKDOWN_FIELDS = (
    "ready_for_default_promotion",
    "managed_goal_count",
    "current_prompt_count",
    "stale_prompt_count",
    "unknown_prompt_count",
    "not_installed_prompt_count",
    "stage_deferred_goal_count",
    "installed_manifest_source",
    "installed_manifest_entry_count",
    "installed_manifest_parse_error_count",
    "installed_manifest_has_task_body",
    "installed_prompt_policy_warning_count",
    "installed_prompt_policy_warning_prompt_count",
    "host_loop_activated_goal_count",
    "host_loop_missing_goal_count",
    "peer_runtime_automation_migration_count",
)
_MANIFEST_MARKDOWN_FIELDS = (
    "available",
    "path",
    "reason",
    "parse_error_count",
    "parse_errors_complete",
)
_PROPAGATION_MARKDOWN_FIELDS = (
    "schema_version",
    "ready_for_default_promotion",
    "managed_target_count",
    "deferred_target_count",
    "update_count",
    "deferred_install_count",
    "recommended_action",
)
_MIGRATION_MARKDOWN_FIELDS = (
    "migration_id",
    "delivery_semantics",
    "host_update_required_once",
    "completion_command",
)


def _dict_view(value: object) -> PayloadView:
    return cast(PayloadView, value) if isinstance(value, dict) else {}


def _dict_list(value: object) -> list[Payload]:
    return [cast(Payload, item) for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _str_list(value: object) -> list[str]:
    return [str(item) for item in value] if isinstance(value, (list, tuple)) else []


def _int_value(value: object) -> int:
    if not value:
        return 0
    return int(value) if isinstance(value, (int, float, str, bytes, bytearray)) else int(str(value))


def _bullet_fields(mapping: PayloadView, keys: tuple[str, ...]) -> list[str]:
    return [f"- {key}: `{mapping.get(key)}`" for key in keys]


def render_upgrade_plan_markdown(payload: PayloadView) -> str:
    """Render an upgrade-plan payload as Markdown."""
    summary = _dict_view(payload.get("summary"))
    lines = [
        "# LoopX Upgrade Plan",
        "",
        *_bullet_fields(payload, ("ok",)),
        *([f"- error: {markdown_scalar(payload.get('error'))}"] if payload.get("error") else []),
        *_bullet_fields(payload, ("registry", "runtime_root", "cli_bin")),
        f"- prompt_modes: `{', '.join(_str_list(payload.get('prompt_modes')))}`",
        *_bullet_fields(summary, _SUMMARY_MARKDOWN_FIELDS),
        f"- recommended_action: `{payload.get('recommended_action')}`",
    ]
    manifest = _dict_view(payload.get("installed_manifest"))
    lines.extend(["", "## Installed Manifest", "", *_bullet_fields(manifest, _MANIFEST_MARKDOWN_FIELDS)])
    for error in _dict_list(manifest.get("parse_errors")):
        lines.append(
            f"- parse_error automation_id=`{error.get('automation_id')}` "
            f"reason=`{error.get('reason')}`"
        )
    propagation = _dict_view(payload.get("default_upgrade_propagation"))
    lines.extend(["", "## Default Upgrade Propagation", "", *_bullet_fields(propagation, _PROPAGATION_MARKDOWN_FIELDS)])
    for target in _dict_list(propagation.get("managed_targets")):
        lines.append(
            f"- managed `{target.get('goal_id')}` action=`{target.get('action')}` "
            f"requires_update=`{target.get('requires_update')}` reason=`{target.get('reason')}`"
        )
    managed_heartbeats = _dict_list(payload.get("managed_heartbeats"))
    for goal in managed_heartbeats:
        migration = _dict_view(goal.get("peer_runtime_automation_migration"))
        if migration.get("required") is not True:
            continue
        lines.extend(
            [
                "",
                f"## Peer Runtime Migration: {goal.get('goal_id')}",
                "",
                *_bullet_fields(migration, _MIGRATION_MARKDOWN_FIELDS),
            ]
        )
    for target in _dict_list(propagation.get("stage_deferred_targets")):
        lines.append(
            f"- deferred `{target.get('goal_id')}` action=`{target.get('action')}` "
            f"requires_update=`{target.get('requires_update')}`"
        )
    lines.extend(["", "## Managed Heartbeats", ""])
    for goal in managed_heartbeats:
        installed = _dict_view(goal.get("installed_prompts"))
        generated = _dict_view(goal.get("generated_prompts"))
        activation = _dict_view(goal.get("host_loop_activation"))
        status_parts: list[str] = []
        warning_lines: list[str] = []
        for mode, status_entry in installed.items():
            if not isinstance(status_entry, dict):
                continue
            audit = _dict_view(status_entry.get("prompt_policy_audit"))
            audit_warning_count = _int_value(audit.get("warning_count"))
            audit_suffix = f",audit_warnings={audit_warning_count}" if audit_warning_count else ""
            status_parts.append(f"{mode}={status_entry.get('status')}{audit_suffix}")
            warnings = _dict_list(audit.get("warnings"))
            if warnings:
                kinds = ", ".join(str(warning.get("kind")) for warning in warnings if warning.get("kind"))
                warning_lines.append(f"  prompt_policy_warnings[{mode}]: `{kinds}`")
        prompt_parts = [
            f"{mode}:sha={str(prompt.get('sha256') or '')[:12]} chars={prompt.get('char_count')}"
            for mode, prompt in generated.items()
            if isinstance(prompt, dict)
        ]
        lines.extend(
            [
                f"- `{goal.get('goal_id')}` state_file_exists=`{goal.get('state_file_exists')}` "
                f"requires_update=`{goal.get('requires_update')}` installed=`{', '.join(status_parts)}`",
                f"  host_loop_activation: surface=`{activation.get('host_surface')}` "
                f"status=`{activation.get('status')}` "
                f"activated=`{activation.get('activated')}` current=`{activation.get('current_count')}` "
                f"missing=`{activation.get('missing_count')}` stale=`{activation.get('stale_count')}`",
                f"  prompts: `{'; '.join(prompt_parts)}`",
                *warning_lines,
            ]
        )
    deferred_goals = _dict_list(payload.get("stage_deferred_heartbeats"))
    if deferred_goals:
        lines.extend(["", "## Stage Deferred Heartbeats", ""])
        for goal in deferred_goals:
            lines.append(
                f"- `{goal.get('goal_id')}` adapter=`{goal.get('adapter_kind')}:{goal.get('adapter_status')}` "
                f"attention_status=`{goal.get('attention_status')}` requires_update=`{goal.get('requires_update')}`"
            )
    return "\n".join(lines) + "\n"
