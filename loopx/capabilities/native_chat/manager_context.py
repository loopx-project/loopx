"""Native host adaptation of already-authorized manager evidence.

The shared capture reader owns integrity and JSON Pointer selection. This
provider does not create a live reader, grant or retained-context baseline.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import tempfile
from typing import Any


NATIVE_MANAGER_READ_INSTRUCTION = (
    "This native manager has no loopx_manager_read or loopx_context_read custom tool. "
    "When Core includes context_read, sections marked not_read (such as recent_delivery_history "
    "or oversized current_todos/attention) are in the same complete private snapshot; inline "
    "todo_preview and item_preview are compact overview leads only. "
    "Use a section's exact read_reference.command through the host's already-permitted shell "
    "before relying on its full details. JSON Pointer selects an address in that snapshot; "
    "use the supplied index command only when the address is unknown. Follow reader "
    "pages through EOF for a selected section, preserving errors and source identity. "
    "After context loss use the same recovery reference, never resend the user request "
    "or rerun admission. A capture, source-read status or EOF is not model retention, "
    "a fresh live observation or execution authority. If reading is denied or unavailable, "
    "report that exact unread coverage; do not infer no progress or expand permissions.\n\n"
)

NATIVE_ON_DEMAND_MANAGER_GUIDANCE = (
    "Goal status, todos, delivery history, and remote sources were deferred on demand to avoid "
    "blocking turn startup. Sections marked not_read or remote_read=on_demand are unread coverage, "
    "never proof of idle or zero progress. When the user's question depends on live Goal status, "
    "todos, blockers, or remote evidence, read them on demand through the host's permitted shell "
    "(for example `loopx status --goal-id <id>`, `loopx todo list --goal-id <id>`, or "
    "`loopx global-summary`) before answering."
)

_INLINE_SECTION_BUDGET_BYTES = 2048
_PREVIEW_ITEM_LIMIT = 3
_PREVIEW_TEXT_CHARS = 96


def _antigravity_context_delivery_enabled(runtime_root: Path) -> bool:
    """Return True unless env or machine configuration explicitly disables Antigravity slimming."""
    if os.environ.get("LOOPX_CONTEXT_DELIVERY") == "off":
        return False
    from ..machine_configuration.builtins import build_builtin_machine_configuration_registry
    from ..machine_configuration.store import read_machine_configuration

    try:
        registry = build_builtin_machine_configuration_registry()
        configuration = read_machine_configuration(
            runtime_root, registry=registry, namespace_ids=("context_delivery",),
        )
        namespaces = configuration.get("namespaces") if isinstance(configuration, dict) else None
        setting = namespaces.get("context_delivery") if isinstance(namespaces, dict) else None
        if not isinstance(setting, dict):
            descriptor = registry.resolve("context_delivery")
            template = descriptor.public_descriptor().get("configuration_template") if descriptor is not None else None
            setting = template if isinstance(template, dict) else {}
        return bool(setting.get("antigravity_mode", "on") != "off")
    except (OSError, ValueError, TypeError):
        return False


def antigravity_on_demand_context_enabled(adapter: object, *, runtime_root: Path) -> bool:
    """Enable on-demand Goal context reads only for trusted-owner Antigravity shell hosts."""
    from .antigravity_adapter import AntigravityAdapter

    return (
        isinstance(adapter, AntigravityAdapter)
        and adapter.runtime_profile == "trusted_owner"
        and not getattr(adapter, "_read_only_review", False)
        and _antigravity_context_delivery_enabled(runtime_root)
    )


def _evidence_bytes(value: object) -> int:
    # Match the frozen evidence serialization in Chat's real manager input.
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def _compact_todo_preview(todos: list[Any]) -> list[dict[str, Any]]:
    preview: list[dict[str, Any]] = []
    for item in todos:
        if not isinstance(item, dict):
            continue
        row: dict[str, Any] = {
            key: item[key]
            for key in ("todo_id", "priority", "status", "task_class", "claimed_by")
            if item.get(key) is not None
        }
        title = str(item.get("title") or item.get("text") or "").strip()
        if title:
            row["title"] = (
                title[:_PREVIEW_TEXT_CHARS] + "…"
                if len(title) > _PREVIEW_TEXT_CHARS
                else title
            )
        preview.append(row)
        if len(preview) >= _PREVIEW_ITEM_LIMIT:
            break
    return preview


def _compact_attention_preview(items: list[Any]) -> list[dict[str, Any]]:
    preview: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        raw_blocker = item.get("blocker")
        blocker = raw_blocker if isinstance(raw_blocker, dict) else {}
        raw_task = blocker.get("task")
        task = raw_task if isinstance(raw_task, dict) else {}
        row: dict[str, Any] = {
            key: val
            for key, val in (
                ("todo_id", item.get("todo_id")),
                ("owner_must_act", item.get("owner_must_act")),
                ("priority", task.get("priority")),
            )
            if val is not None
        }
        cause = str(blocker.get("cause") or "").strip()
        if cause:
            row["cause"] = (
                cause[:_PREVIEW_TEXT_CHARS] + "…"
                if len(cause) > _PREVIEW_TEXT_CHARS
                else cause
            )
        preview.append(row)
        if len(preview) >= _PREVIEW_ITEM_LIMIT:
            break
    return preview


def native_manager_context(context: dict[str, Any], adapter: object, *, runtime_root: Path,
                           capture_root: Path) -> dict[str, Any]:
    """Move oversized supporting sections into the private snapshot; keep small/unknown facts inline.

    Text-only hosts, explicit off, malformed configuration and unsupported private
    IO preserve the incumbent complete inline input. Tool approvals remain native.
    """
    from .antigravity_adapter import AntigravityAdapter

    if (not isinstance(adapter, AntigravityAdapter) or adapter.runtime_profile != "trusted_owner"
            or getattr(adapter, "_read_only_review", False) or "context_read" in context):
        return context
    goals = context.get("goals")
    if not isinstance(goals, list) or os.environ.get("LOOPX_CONTEXT_DELIVERY") == "off":
        return context
    histories = {
        index: row["recent_delivery_history"]
        for index, row in enumerate(goals)
        if isinstance(row, dict) and isinstance(row.get("recent_delivery_history"), dict)
        and row["recent_delivery_history"].get("status") == "read"
        and isinstance(row["recent_delivery_history"].get("deliveries"), list)
        and row["recent_delivery_history"]["deliveries"]
        and "read_reference" not in row["recent_delivery_history"]
    }
    oversized_todos = {
        index: row["current_todos"]
        for index, row in enumerate(goals)
        if isinstance(row, dict) and isinstance(row.get("current_todos"), dict)
        and row["current_todos"].get("status") == "read"
        and isinstance(row["current_todos"].get("todos"), list)
        and row["current_todos"]["todos"]
        and "read_reference" not in row["current_todos"]
        and _evidence_bytes(row["current_todos"]) > _INLINE_SECTION_BUDGET_BYTES
    }
    oversized_attentions = {
        index: row["attention"]
        for index, row in enumerate(goals)
        if isinstance(row, dict) and isinstance(row.get("attention"), dict)
        and row["attention"].get("status") == "read"
        and isinstance(row["attention"].get("items"), list)
        and row["attention"]["items"]
        and "read_reference" not in row["attention"]
        and _evidence_bytes(row["attention"]) > _INLINE_SECTION_BUDGET_BYTES
    }
    if not (histories or oversized_todos or oversized_attentions):
        return context
    if not _antigravity_context_delivery_enabled(runtime_root):
        return context
    from ...control_plane.turn_driver.decision_capture import (
        capture_context_projection, context_capture_read_command,
        private_capture_uid, write_context_read_reference,
    )

    directory = None
    try:
        # Even the reader instructions alone must fit inside the removed text.
        # Avoid private capture IO entirely for common short inputs.
        inline_history_bytes = {
            index: _evidence_bytes({"status": history["status"], "deliveries": history["deliveries"]})
            for index, history in histories.items()
        }
        inline_todo_bytes = {index: _evidence_bytes(todos) for index, todos in oversized_todos.items()}
        inline_attention_bytes = {index: _evidence_bytes(att) for index, att in oversized_attentions.items()}
        reader_cost = len(NATIVE_MANAGER_READ_INSTRUCTION.encode("utf-8"))
        if (sum(inline_history_bytes.values()) + sum(inline_todo_bytes.values()) + sum(inline_attention_bytes.values())
                <= reader_cost):
            return context
        private_capture_uid()
        # A new 0700 directory in Chat's existing private store, not the selected
        # project's checkout. Do not change another directory's permissions.
        directory = Path(tempfile.mkdtemp(prefix="manager-context-", dir=capture_root))
        recovery = capture_context_projection(context, directory=directory)
        path, digest = Path(recovery["path"]), recovery["sha256"]
        reference = write_context_read_reference(path, digest)
        rows = [dict(row) if isinstance(row, dict) else row for row in goals]
        savings = 0
        for index, history in histories.items():
            pointer = f"/goals/{index}/recent_delivery_history"
            read = {"pointer": pointer, "command": context_capture_read_command(
                path, digest, reference_file=reference, select=[pointer])}
            deferred = {"status": "not_read", "deliveries": [], "read_reference": read}
            saved = inline_history_bytes[index] - _evidence_bytes(deferred)
            if saved > 0:
                savings += saved
                rows[index] = {**rows[index], "recent_delivery_history": {**history, **deferred}}
        for index, todos in oversized_todos.items():
            pointer = f"/goals/{index}/current_todos"
            read = {"pointer": pointer, "command": context_capture_read_command(
                path, digest, reference_file=reference, select=[pointer])}
            deferred_todos = {
                **{
                    key: todos[key]
                    for key in ("source", "source_revision", "observed_at", "authority_revision", "coverage")
                    if key in todos
                },
                "status": "not_read",
                "todos": [],
                "todo_preview": _compact_todo_preview(todos["todos"]),
                "read_reference": read,
            }
            saved = inline_todo_bytes[index] - _evidence_bytes(deferred_todos)
            if saved > 0:
                savings += saved
                rows[index] = {**rows[index], "current_todos": deferred_todos}
        for index, attention in oversized_attentions.items():
            pointer = f"/goals/{index}/attention"
            read = {"pointer": pointer, "command": context_capture_read_command(
                path, digest, reference_file=reference, select=[pointer])}
            items = attention["items"]
            deferred_attention = {
                **{
                    key: attention[key]
                    for key in ("source", "authority_revision", "coverage")
                    if key in attention
                },
                "status": "not_read",
                "items": [],
                "owner_must_act_count": sum(
                    bool(it.get("owner_must_act")) for it in items if isinstance(it, dict)
                ),
                "item_preview": _compact_attention_preview(items),
                "read_reference": read,
            }
            saved = inline_attention_bytes[index] - _evidence_bytes(deferred_attention)
            if saved > 0:
                savings += saved
                rows[index] = {**rows[index], "attention": deferred_attention}
        reader = {
            "reference_file": str(reference),
            "recovery_command": context_capture_read_command(path, digest, reference_file=reference),
            "index_command": context_capture_read_command(path, digest, reference_file=reference,
                list_fields=True, list_depth=2),
        }
        if savings <= reader_cost + _evidence_bytes({"context_read": reader}):
            shutil.rmtree(directory)
            return context
        return {**context, "goals": rows, "context_read": reader}
    except (OSError, ValueError, TypeError):
        if directory is not None:
            shutil.rmtree(directory, ignore_errors=True)
        return context
