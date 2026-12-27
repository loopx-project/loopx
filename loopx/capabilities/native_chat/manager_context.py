"""Native host adaptation of already-authorized manager evidence.

The shared capture reader owns integrity and JSON Pointer selection. This
provider does not create a live reader, grant or retained-context baseline.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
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
    "Goal evidence can be loaded on demand. Sections marked not_read or remote_read=on_demand "
    "are unread coverage. If the current task depends on it, use the host's permitted shell to "
    "read the relevant Goal before answering, for example with `loopx status --goal-id <id>` "
    "or `loopx todo list --goal-id <id>`. If reading is unavailable, report the missing coverage."
)

NATIVE_MANAGER_READ_PRIMED_REMINDER = (
    "Active context_read contract applies: use read_reference.command or recovery_command "
    "for not_read/unchanged sections; never infer no progress.\n\n"
)

MANAGER_CONTEXT_DELTA_SCHEMA = "manager_context_delta_v0"
MANAGER_DELTA_DELIVERY_ENV_VAR = "LOOPX_MANAGER_DELTA_DELIVERY"

_INLINE_SECTION_BUDGET_BYTES = 2048
_SECONDARY_SECTION_BUDGET_BYTES = 1024
_PREVIEW_ITEM_LIMIT = 3
_PREVIEW_TEXT_CHARS = 96
_MONITOR_PREVIEW_ITEM_LIMIT = 4
_MONITOR_PREVIEW_TITLE_CHARS = 72
_DELTA_TOP_LEVEL_SECTIONS = (
    "bound_steward",
    "remote_evidence",
    "evidence_window",
    "context_execution",
    "model_defaults",
    "steward_memory",
)
_DELTA_GOAL_SUBSECTIONS = (
    "description",
    "current_todos",
    "attention",
    "agents",
    "goal_lifecycle",
    "recent_delivery_history",
    "deliveries",
)


@dataclass(frozen=True)
class ManagerContextDeltaBaseline:
    """Committed per-cascade semantic fingerprints from the last completed Turn."""

    cascade_id: str
    runtime_profile: str
    authorization_scope_id: str | None
    snapshot_id: str
    goal_fingerprints: dict[str, str]
    section_fingerprints: dict[str, str]
    delegation_instruction_sha256: str | None
    read_instruction_primed: bool = False
    goal_subsection_fingerprints: dict[str, dict[str, str]] = field(default_factory=dict)


@dataclass(frozen=True)
class PendingManagerContextDelta:
    """In-flight Turn snapshot and candidate baseline, committed only after Turn completion."""

    cascade_id: str
    full_offloaded_context: dict[str, Any]
    baseline: ManagerContextDeltaBaseline
    delta_applied: bool
    read_instruction_was_primed: bool


def _antigravity_context_settings(runtime_root: Path) -> dict[str, Any]:
    from ..machine_configuration.builtins import build_builtin_machine_configuration_registry
    from ..machine_configuration.store import read_machine_configuration

    registry = build_builtin_machine_configuration_registry()
    configuration = read_machine_configuration(
        runtime_root, registry=registry, namespace_ids=("context_delivery",),
    )
    namespaces = configuration.get("namespaces") if isinstance(configuration, dict) else None
    setting = namespaces.get("context_delivery") if isinstance(namespaces, dict) else None
    if not isinstance(setting, dict):
        descriptor = registry.resolve("context_delivery")
        template = (
            descriptor.public_descriptor().get("configuration_template")
            if descriptor is not None
            else None
        )
        setting = template if isinstance(template, dict) else {}
    return setting


def antigravity_on_demand_context_enabled(adapter: object, *, runtime_root: Path) -> bool:
    from .antigravity_adapter import AntigravityAdapter

    if (
        not isinstance(adapter, AntigravityAdapter)
        or adapter.runtime_profile != "trusted_owner"
        or getattr(adapter, "_read_only_review", False)
        or os.environ.get("LOOPX_CONTEXT_DELIVERY") == "off"
    ):
        return False
    try:
        return bool(_antigravity_context_settings(runtime_root).get("antigravity_mode", "on") != "off")
    except (OSError, ValueError, TypeError):
        return False


def _evidence_bytes(value: object) -> int:
    # Match the frozen evidence serialization in Chat's real manager input.
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def _semantic_fingerprint(value: object) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def _strip_volatile_goal_fields(goal: dict[str, Any]) -> dict[str, Any]:
    """Drop wall-clock observation timestamps while retaining all semantic & unknown fields."""
    normalized = dict(goal)
    source = normalized.get("source")
    if isinstance(source, dict):
        # `source.revision` hashes the full status payload including `generated_at`;
        # underlying state changes still surface through `file_metadata_revisions`
        # and the semantic goal sections themselves.
        normalized["source"] = {
            key: val
            for key, val in source.items()
            if key not in {"observed_at", "revision"}
        }
    current_todos = normalized.get("current_todos")
    if isinstance(current_todos, dict):
        drop = {"observed_at"}
        if isinstance(current_todos.get("todos"), list):
            drop.add("source_revision")
        normalized["current_todos"] = {
            key: val for key, val in current_todos.items() if key not in drop
        }
    history = normalized.get("recent_delivery_history")
    if isinstance(history, dict):
        normalized["recent_delivery_history"] = {
            key: val
            for key, val in history.items()
            if key not in {"observed_at", "window_start", "window_end"}
        }
    return normalized


def _strip_volatile_top_section(key: str, value: Any) -> Any:
    if key == "evidence_window" and isinstance(value, dict):
        return {
            sub_k: sub_v
            for sub_k, sub_v in value.items()
            if sub_k not in {"observed_at", "window_start", "window_end"}
        }
    if key == "context_delegation" and isinstance(value, dict):
        return {
            sub_k: sub_v
            for sub_k, sub_v in value.items()
            if sub_k != "source_id"
        }
    return value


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


def _compact_monitor_preview(monitors: list[Any]) -> list[dict[str, Any]]:
    preview: list[dict[str, Any]] = []
    for item in monitors:
        if not isinstance(item, dict):
            continue
        row: dict[str, Any] = {
            key: item[key]
            for key in ("todo_id", "status", "target_key", "task_class", "next_due_at", "unblocks_todo_id")
            if item.get(key) is not None
        }
        title = str(item.get("title") or "").strip()
        if title:
            row["title"] = (
                title[:_MONITOR_PREVIEW_TITLE_CHARS] + "…"
                if len(title) > _MONITOR_PREVIEW_TITLE_CHARS
                else title
            )
        preview.append(row)
        if len(preview) >= _MONITOR_PREVIEW_ITEM_LIMIT:
            break
    return preview


def _compact_agents_without_todos(agents: list[Any]) -> list[Any]:
    compact: list[Any] = []
    for item in agents:
        if isinstance(item, dict) and isinstance(item.get("todos"), list) and item["todos"]:
            compact.append(
                {
                    **{key: val for key, val in item.items() if key != "todos"},
                    "todos": [],
                    "todos_status": "not_read",
                }
            )
        else:
            compact.append(item)
    return compact


def _compact_goal_lifecycle(
    lifecycle: dict[str, Any], *, read_reference: dict[str, str],
) -> dict[str, Any]:
    milestones = lifecycle.get("milestones")
    guards = lifecycle.get("guards")
    milestone_list = milestones if isinstance(milestones, list) else []
    guard_list = guards if isinstance(guards, list) else []
    reached = sum(
        1
        for item in milestone_list
        if isinstance(item, dict) and (item.get("reached") is True or item.get("status") == "reached")
    )
    blocking_guards = sum(
        1
        for item in guard_list
        if isinstance(item, dict)
        and (item.get("blocking") is True or item.get("satisfied") is False or item.get("status") in {"blocked", "unmet"})
    )
    result: dict[str, Any] = {
        key: lifecycle[key]
        for key in ("schema_version", "goal_id", "lifecycle_phase", "next_transitions")
        if key in lifecycle
    }
    result["status"] = "not_read"
    result["milestone_count"] = len(milestone_list)
    result["reached_milestone_count"] = reached
    result["guard_count"] = len(guard_list)
    result["blocking_guard_count"] = blocking_guards
    result["read_reference"] = read_reference
    return result


def _compute_goal_subsection_fingerprints(goals: list[Any]) -> dict[str, dict[str, str]]:
    """Compute per-goal semantic fingerprints for heavy sub-sections inside active Goals."""
    result: dict[str, dict[str, str]] = {}
    for row in goals:
        if not isinstance(row, dict):
            continue
        gid = row.get("goal_id")
        if not isinstance(gid, str) or not gid:
            continue
        normalized = _strip_volatile_goal_fields(row)
        sub_fps: dict[str, str] = {}
        for subkey in _DELTA_GOAL_SUBSECTIONS:
            if subkey in normalized:
                sub_fps[subkey] = _semantic_fingerprint(normalized[subkey])
        if sub_fps:
            result[gid] = sub_fps
    return result


def _apply_changed_goal_subsection_delta(
    *,
    index: int,
    row: dict[str, Any],
    goal_id: str,
    prev_baseline: ManagerContextDeltaBaseline,
    goal_subsection_fingerprints: dict[str, dict[str, str]],
    path: Path,
    digest: str,
    reference: Path,
) -> tuple[dict[str, Any], list[str]]:
    """Elide unchanged heavy sub-sections inside a changed Goal on primed follow-up turns."""
    from ...control_plane.turn_driver.decision_capture import context_capture_read_command

    prev_subs = prev_baseline.goal_subsection_fingerprints.get(goal_id)
    curr_subs = goal_subsection_fingerprints.get(goal_id)
    if not prev_subs or not curr_subs:
        return row, []
    updated = dict(row)
    elided: list[str] = []
    for subkey in _DELTA_GOAL_SUBSECTIONS:
        if subkey not in updated or subkey not in curr_subs or curr_subs[subkey] != prev_subs.get(subkey):
            continue
        pointer = f"/goals/{index}/{subkey}"
        stub = {
            "unchanged_since_snapshot": prev_baseline.snapshot_id,
            "read_reference": {
                "pointer": pointer,
                "command": context_capture_read_command(
                    path, digest, reference_file=reference, select=[pointer],
                ),
            },
        }
        candidate = dict(updated)
        candidate[subkey] = stub
        if subkey == "agents" and "agents_read_reference" in candidate:
            candidate.pop("agents_read_reference", None)
        elif subkey == "deliveries" and "deliveries_summary" in candidate:
            candidate.pop("deliveries_summary", None)
        if _evidence_bytes(candidate) < _evidence_bytes(updated):
            updated = candidate
            elided.append(subkey)
    return updated, elided


def _active_delta_baseline(
    adapter: object, context: dict[str, Any], *, delta_enabled: bool,
) -> ManagerContextDeltaBaseline | None:
    if not delta_enabled:
        return None
    if not bool(getattr(adapter, "_system_primed", False)):
        return None
    if getattr(adapter, "_read_only_review", False):
        return None
    baseline = getattr(adapter, "_manager_context_delta_baseline", None)
    if not isinstance(baseline, ManagerContextDeltaBaseline):
        return None
    cascade_id = getattr(adapter, "cascade_id", None)
    if not isinstance(cascade_id, str) or not cascade_id or baseline.cascade_id != cascade_id:
        return None
    if baseline.runtime_profile != getattr(adapter, "runtime_profile", None):
        return None
    auth_scope = context.get("authorization_scope_id")
    auth_scope_str = auth_scope if isinstance(auth_scope, str) else None
    if baseline.authorization_scope_id != auth_scope_str:
        return None
    return baseline


def native_manager_context(
    context: dict[str, Any],
    adapter: object,
    *,
    runtime_root: Path,
    capture_root: Path,
    isolated_cascade: bool = False,
) -> dict[str, Any]:
    """Move oversized supporting sections into the private snapshot and emit primed deltas.

    Text-only hosts, explicit off, malformed configuration and unsupported private
    IO preserve the incumbent complete inline input. Tool approvals remain native.
    """
    from .antigravity_adapter import AntigravityAdapter

    if (
        not isinstance(adapter, AntigravityAdapter)
        or adapter.runtime_profile != "trusted_owner"
        or getattr(adapter, "_read_only_review", False)
        or "context_read" in context
    ):
        return context
    goals = context.get("goals")
    if not isinstance(goals, list) or os.environ.get("LOOPX_CONTEXT_DELIVERY") == "off":
        return context

    from ...control_plane.turn_driver.decision_capture import (
        capture_context_projection,
        context_capture_read_command,
        private_capture_uid,
        write_context_read_reference,
    )

    directory = None
    try:
        setting = _antigravity_context_settings(runtime_root)
        if setting.get("antigravity_mode", "on") == "off":
            return context

        delta_env = os.environ.get(MANAGER_DELTA_DELIVERY_ENV_VAR, "").strip().lower()
        delta_enabled = setting.get("delta_delivery", "auto") != "off" and delta_env != "off"
        prev_baseline = (
            None
            if isolated_cascade
            else _active_delta_baseline(adapter, context, delta_enabled=delta_enabled)
        )
        read_instruction_primed = bool(prev_baseline and prev_baseline.read_instruction_primed)
        reader_cost = len(
            (
                NATIVE_MANAGER_READ_PRIMED_REMINDER
                if read_instruction_primed
                else NATIVE_MANAGER_READ_INSTRUCTION
            ).encode("utf-8")
        )

        # Compute semantic fingerprints for candidate baseline & delta matching.
        goal_fingerprints: dict[str, str] = {}
        for row in goals:
            if isinstance(row, dict) and isinstance(row.get("goal_id"), str) and row["goal_id"]:
                goal_fingerprints[row["goal_id"]] = _semantic_fingerprint(
                    _strip_volatile_goal_fields(row)
                )
        goal_subsection_fingerprints = _compute_goal_subsection_fingerprints(goals)
        section_fingerprints: dict[str, str] = {}
        for key in (*_DELTA_TOP_LEVEL_SECTIONS, "context_delegation"):
            if key in context:
                section_fingerprints[key] = _semantic_fingerprint(
                    _strip_volatile_top_section(key, context[key])
                )
        raw_delegation = context.get("context_delegation")
        delegation_instruction = (
            raw_delegation.get("instruction")
            if isinstance(raw_delegation, dict) and isinstance(raw_delegation.get("instruction"), str)
            else None
        )
        delegation_instruction_sha256 = (
            _semantic_fingerprint(delegation_instruction)
            if delegation_instruction is not None
            else None
        )

        # Identify offloadable sections across goals and top-level bound_steward.
        histories = {
            index: row["recent_delivery_history"]
            for index, row in enumerate(goals)
            if isinstance(row, dict)
            and isinstance(row.get("recent_delivery_history"), dict)
            and row["recent_delivery_history"].get("status") == "read"
            and isinstance(row["recent_delivery_history"].get("deliveries"), list)
            and row["recent_delivery_history"]["deliveries"]
            and "read_reference" not in row["recent_delivery_history"]
        }
        oversized_todos = {
            index: row["current_todos"]
            for index, row in enumerate(goals)
            if isinstance(row, dict)
            and isinstance(row.get("current_todos"), dict)
            and row["current_todos"].get("status") == "read"
            and isinstance(row["current_todos"].get("todos"), list)
            and row["current_todos"]["todos"]
            and "read_reference" not in row["current_todos"]
            and _evidence_bytes(row["current_todos"]) > _INLINE_SECTION_BUDGET_BYTES
        }
        oversized_attentions = {
            index: row["attention"]
            for index, row in enumerate(goals)
            if isinstance(row, dict)
            and isinstance(row.get("attention"), dict)
            and row["attention"].get("status") == "read"
            and isinstance(row["attention"].get("items"), list)
            and row["attention"]["items"]
            and "read_reference" not in row["attention"]
            and _evidence_bytes(row["attention"]) > _INLINE_SECTION_BUDGET_BYTES
        }
        oversized_agents = {
            index: row["agents"]
            for index, row in enumerate(goals)
            if isinstance(row, dict)
            and isinstance(row.get("agents"), list)
            and "agents_read_reference" not in row
            and any(
                isinstance(agent, dict) and isinstance(agent.get("todos"), list) and agent["todos"]
                for agent in row["agents"]
            )
            and _evidence_bytes(row["agents"]) > _INLINE_SECTION_BUDGET_BYTES
        }
        oversized_deliveries = {
            index: row["deliveries"]
            for index, row in enumerate(goals)
            if isinstance(row, dict)
            and isinstance(row.get("deliveries"), list)
            and row["deliveries"]
            and "deliveries_summary" not in row
            and _evidence_bytes(row["deliveries"]) > _SECONDARY_SECTION_BUDGET_BYTES
        }
        oversized_lifecycles = {
            index: row["goal_lifecycle"]
            for index, row in enumerate(goals)
            if isinstance(row, dict)
            and isinstance(row.get("goal_lifecycle"), dict)
            and "read_reference" not in row["goal_lifecycle"]
            and (
                (isinstance(row["goal_lifecycle"].get("milestones"), list) and row["goal_lifecycle"]["milestones"])
                or (isinstance(row["goal_lifecycle"].get("guards"), list) and row["goal_lifecycle"]["guards"])
            )
            and _evidence_bytes(row["goal_lifecycle"]) > _SECONDARY_SECTION_BUDGET_BYTES
        }
        bound_steward = context.get("bound_steward")
        managed_steward = (
            bound_steward.get("managed_steward")
            if isinstance(bound_steward, dict) and isinstance(bound_steward.get("managed_steward"), dict)
            else None
        )
        oversized_monitors = (
            managed_steward["monitors"]
            if managed_steward is not None
            and isinstance(managed_steward.get("monitors"), list)
            and managed_steward["monitors"]
            and "monitors_read_reference" not in managed_steward
            and _evidence_bytes(managed_steward["monitors"]) > _INLINE_SECTION_BUDGET_BYTES
            else None
        )

        # Check whether any delta elision is possible even if individual sections are moderate.
        unchanged_goal_indices: set[int] = set()
        unchanged_section_keys: set[str] = set()
        subsection_delta_potential_bytes = 0
        if prev_baseline is not None:
            for index, row in enumerate(goals):
                if isinstance(row, dict):
                    gid = row.get("goal_id")
                    if (
                        isinstance(gid, str)
                        and gid in prev_baseline.goal_fingerprints
                        and goal_fingerprints.get(gid) == prev_baseline.goal_fingerprints[gid]
                    ):
                        unchanged_goal_indices.add(index)
                    elif isinstance(gid, str) and gid in prev_baseline.goal_subsection_fingerprints:
                        prev_subs = prev_baseline.goal_subsection_fingerprints[gid]
                        curr_subs = goal_subsection_fingerprints.get(gid, {})
                        for subkey in _DELTA_GOAL_SUBSECTIONS:
                            if subkey in row and subkey in curr_subs and curr_subs[subkey] == prev_subs.get(subkey):
                                subsection_delta_potential_bytes += _evidence_bytes(row[subkey])
            for key in (*_DELTA_TOP_LEVEL_SECTIONS, "context_delegation"):
                if (
                    key in section_fingerprints
                    and key in prev_baseline.section_fingerprints
                    and section_fingerprints[key] == prev_baseline.section_fingerprints[key]
                ):
                    unchanged_section_keys.add(key)

        has_offload_candidates = bool(
            histories
            or oversized_todos
            or oversized_attentions
            or oversized_agents
            or oversized_deliveries
            or oversized_lifecycles
            or oversized_monitors is not None
        )
        has_delta_candidates = bool(
            unchanged_goal_indices
            or unchanged_section_keys
            or subsection_delta_potential_bytes > 0
            or (
                prev_baseline is not None
                and delegation_instruction_sha256 is not None
                and delegation_instruction_sha256 == prev_baseline.delegation_instruction_sha256
            )
        )
        if not (has_offload_candidates or has_delta_candidates):
            return context

        # Fast pre-IO bound check: avoid creating private capture directories for short inputs.
        inline_history_bytes = {
            index: _evidence_bytes({"status": history["status"], "deliveries": history["deliveries"]})
            for index, history in histories.items()
        }
        inline_todo_bytes = {index: _evidence_bytes(todos) for index, todos in oversized_todos.items()}
        inline_attention_bytes = {index: _evidence_bytes(att) for index, att in oversized_attentions.items()}
        inline_agents_bytes = {index: _evidence_bytes(ag) for index, ag in oversized_agents.items()}
        inline_deliveries_bytes = {index: _evidence_bytes(dl) for index, dl in oversized_deliveries.items()}
        inline_lifecycle_bytes = {index: _evidence_bytes(lc) for index, lc in oversized_lifecycles.items()}
        inline_monitors_bytes = _evidence_bytes(oversized_monitors) if oversized_monitors is not None else 0
        delta_potential_bytes = sum(
            _evidence_bytes(goals[idx]) for idx in unchanged_goal_indices
        ) + sum(
            _evidence_bytes(context[key]) for key in unchanged_section_keys
        ) + subsection_delta_potential_bytes
        if (
            sum(inline_history_bytes.values())
            + sum(inline_todo_bytes.values())
            + sum(inline_attention_bytes.values())
            + sum(inline_agents_bytes.values())
            + sum(inline_deliveries_bytes.values())
            + sum(inline_lifecycle_bytes.values())
            + inline_monitors_bytes
            + delta_potential_bytes
            <= reader_cost
        ):
            return context

        private_capture_uid()
        # A new 0700 directory in Chat's existing private store, not the selected
        # project's checkout. Do not change another directory's permissions.
        directory = Path(tempfile.mkdtemp(prefix="manager-context-", dir=capture_root))
        recovery = capture_context_projection(context, directory=directory)
        raw_path, raw_digest = recovery["path"], recovery["sha256"]
        if not isinstance(raw_path, (str, Path)) or not isinstance(raw_digest, str):
            raise TypeError("context projection capture must return path and sha256 strings")
        path, digest = Path(raw_path), raw_digest
        reference = write_context_read_reference(path, digest)

        # Step 1: Build the complete Turn-1 / full offloaded view (used directly on
        # unprimed turns and as fallback if cascade rollover occurs before dispatch).
        full_rows = [dict(row) if isinstance(row, dict) else row for row in goals]
        full_savings = 0
        for index, history in histories.items():
            pointer = f"/goals/{index}/recent_delivery_history"
            read = {
                "pointer": pointer,
                "command": context_capture_read_command(
                    path, digest, reference_file=reference, select=[pointer],
                ),
            }
            deferred = {"status": "not_read", "deliveries": [], "read_reference": read}
            saved = inline_history_bytes[index] - _evidence_bytes(deferred)
            if saved > 0:
                full_savings += saved
                full_rows[index] = {**full_rows[index], "recent_delivery_history": {**history, **deferred}}
        for index, todos in oversized_todos.items():
            pointer = f"/goals/{index}/current_todos"
            read = {
                "pointer": pointer,
                "command": context_capture_read_command(
                    path, digest, reference_file=reference, select=[pointer],
                ),
            }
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
                full_savings += saved
                full_rows[index] = {**full_rows[index], "current_todos": deferred_todos}
        for index, attention in oversized_attentions.items():
            pointer = f"/goals/{index}/attention"
            read = {
                "pointer": pointer,
                "command": context_capture_read_command(
                    path, digest, reference_file=reference, select=[pointer],
                ),
            }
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
                full_savings += saved
                full_rows[index] = {**full_rows[index], "attention": deferred_attention}
        for index, agents in oversized_agents.items():
            pointer = f"/goals/{index}/agents"
            read = {
                "pointer": pointer,
                "command": context_capture_read_command(
                    path, digest, reference_file=reference, select=[pointer],
                ),
            }
            compact_agents = _compact_agents_without_todos(agents)
            replacement_bytes = _evidence_bytes(
                {"agents": compact_agents, "agents_read_reference": read}
            )
            original_bytes = _evidence_bytes({"agents": agents})
            saved = original_bytes - replacement_bytes
            if saved > 0:
                full_savings += saved
                full_rows[index] = {
                    **full_rows[index],
                    "agents": compact_agents,
                    "agents_read_reference": read,
                }
        for index, deliveries in oversized_deliveries.items():
            pointer = f"/goals/{index}/deliveries"
            read = {
                "pointer": pointer,
                "command": context_capture_read_command(
                    path, digest, reference_file=reference, select=[pointer],
                ),
            }
            latest_recorded_at = next(
                (
                    item.get("recorded_at")
                    for item in deliveries
                    if isinstance(item, dict) and item.get("recorded_at")
                ),
                None,
            )
            summary = {
                "status": "not_read",
                "count": len(deliveries),
                **({"latest_recorded_at": latest_recorded_at} if latest_recorded_at else {}),
                "read_reference": read,
            }
            replacement_bytes = _evidence_bytes({"deliveries": [], "deliveries_summary": summary})
            original_bytes = _evidence_bytes({"deliveries": deliveries})
            saved = original_bytes - replacement_bytes
            if saved > 0:
                full_savings += saved
                full_rows[index] = {
                    **full_rows[index],
                    "deliveries": [],
                    "deliveries_summary": summary,
                }
        for index, lifecycle in oversized_lifecycles.items():
            pointer = f"/goals/{index}/goal_lifecycle"
            read = {
                "pointer": pointer,
                "command": context_capture_read_command(
                    path, digest, reference_file=reference, select=[pointer],
                ),
            }
            deferred_lifecycle = _compact_goal_lifecycle(lifecycle, read_reference=read)
            saved = inline_lifecycle_bytes[index] - _evidence_bytes(deferred_lifecycle)
            if saved > 0:
                full_savings += saved
                full_rows[index] = {**full_rows[index], "goal_lifecycle": deferred_lifecycle}

        full_result: dict[str, Any] = {**context, "goals": full_rows}
        if oversized_monitors is not None and managed_steward is not None and isinstance(bound_steward, dict):
            pointer = "/bound_steward/managed_steward/monitors"
            read = {
                "pointer": pointer,
                "command": context_capture_read_command(
                    path, digest, reference_file=reference, select=[pointer],
                ),
            }
            compact_ms = {
                **managed_steward,
                "monitors": [],
                "monitors_status": "not_read",
                "monitor_preview": _compact_monitor_preview(oversized_monitors),
                "monitors_read_reference": read,
            }
            saved = _evidence_bytes(managed_steward) - _evidence_bytes(compact_ms)
            if saved > 0:
                full_savings += saved
                full_result["bound_steward"] = {**bound_steward, "managed_steward": compact_ms}

        reader = {
            "reference_file": str(reference),
            "recovery_command": context_capture_read_command(path, digest, reference_file=reference),
            "index_command": context_capture_read_command(
                path, digest, reference_file=reference, list_fields=True, list_depth=2,
            ),
        }
        full_result["context_read"] = reader

        # Step 2: When primed on the same cascade & authorization scope, apply semantic
        # delta elision on top of the offloaded view so unchanged Goals/sections do not
        # re-send verbatim on every follow-up turn.
        delivered: dict[str, Any] = full_result
        delta_applied = False
        if prev_baseline is not None:
            delta_rows = list(full_rows)
            unchanged_goal_ids: list[str] = []
            changed_goal_ids: list[str] = []
            unchanged_goal_subsections: dict[str, list[str]] = {}
            unchanged_sections: list[str] = []
            delta_result = dict(full_result)
            for index, row in enumerate(full_rows):
                if not isinstance(row, dict):
                    continue
                gid = str(row.get("goal_id") or "")
                if index in unchanged_goal_indices and gid:
                    pointer = f"/goals/{index}"
                    stub = {
                        "goal_id": gid,
                        "unchanged_since_snapshot": prev_baseline.snapshot_id,
                        "read_reference": {
                            "pointer": pointer,
                            "command": context_capture_read_command(
                                path, digest, reference_file=reference, select=[pointer],
                            ),
                        },
                    }
                    if _evidence_bytes(stub) < _evidence_bytes(row):
                        delta_rows[index] = stub
                        unchanged_goal_ids.append(gid)
                        continue
                if gid:
                    changed_goal_ids.append(gid)
                    updated_row, elided_subkeys = _apply_changed_goal_subsection_delta(
                        index=index,
                        row=row,
                        goal_id=gid,
                        prev_baseline=prev_baseline,
                        goal_subsection_fingerprints=goal_subsection_fingerprints,
                        path=path,
                        digest=digest,
                        reference=reference,
                    )
                    if elided_subkeys:
                        delta_rows[index] = updated_row
                        unchanged_goal_subsections[gid] = elided_subkeys
            delta_result["goals"] = delta_rows

            for key in _DELTA_TOP_LEVEL_SECTIONS:
                if key in unchanged_section_keys and key in delta_result:
                    pointer = f"/{key}"
                    stub = {
                        "unchanged_since_snapshot": prev_baseline.snapshot_id,
                        "read_reference": {
                            "pointer": pointer,
                            "command": context_capture_read_command(
                                path, digest, reference_file=reference, select=[pointer],
                            ),
                        },
                    }
                    if _evidence_bytes(stub) < _evidence_bytes(delta_result[key]):
                        delta_result[key] = stub
                        unchanged_sections.append(key)

            # context_delegation MUST always keep source_id inline for source binding
            # (`manager_input_matches`). Elide only repeated targets/instruction prose.
            if isinstance(delta_result.get("context_delegation"), dict):
                cd = dict(delta_result["context_delegation"])
                if "context_delegation" in unchanged_section_keys:
                    pointer = "/context_delegation"
                    targets = cd.get("targets")
                    cd_stub: dict[str, Any] = {
                        **({"source_id": cd["source_id"]} if "source_id" in cd else {}),
                        **({"mode": cd["mode"]} if "mode" in cd else {}),
                        "targets_count": len(targets) if isinstance(targets, list) else 0,
                        "unchanged_since_snapshot": prev_baseline.snapshot_id,
                        "read_reference": {
                            "pointer": pointer,
                            "command": context_capture_read_command(
                                path, digest, reference_file=reference, select=[pointer],
                            ),
                        },
                    }
                    if _evidence_bytes(cd_stub) < _evidence_bytes(cd):
                        delta_result["context_delegation"] = cd_stub
                        unchanged_sections.append("context_delegation")
                elif (
                    delegation_instruction_sha256 is not None
                    and delegation_instruction_sha256 == prev_baseline.delegation_instruction_sha256
                    and "instruction" in cd
                ):
                    cd_no_instr = {
                        key: val for key, val in cd.items() if key != "instruction"
                    }
                    cd_no_instr["instruction_unchanged_since_snapshot"] = prev_baseline.snapshot_id
                    if _evidence_bytes(cd_no_instr) < _evidence_bytes(cd):
                        delta_result["context_delegation"] = cd_no_instr
                        unchanged_sections.append("context_delegation.instruction")

            if unchanged_goal_ids or unchanged_sections or unchanged_goal_subsections:
                delta_result["context_delta"] = {
                    "schema_version": MANAGER_CONTEXT_DELTA_SCHEMA,
                    "base_snapshot_id": prev_baseline.snapshot_id,
                    "unchanged_goal_ids": unchanged_goal_ids,
                    "changed_goal_ids": changed_goal_ids,
                    "unchanged_sections": unchanged_sections,
                    **(
                        {"unchanged_goal_subsections": unchanged_goal_subsections}
                        if unchanged_goal_subsections
                        else {}
                    ),
                }
                if _evidence_bytes(delta_result) < _evidence_bytes(full_result):
                    delivered = delta_result
                    delta_applied = True

        net_savings = _evidence_bytes(context) - _evidence_bytes(delivered)
        if net_savings <= reader_cost:
            shutil.rmtree(directory)
            return context
        if Path(capture_root).name == "context-delivery":
            from ...cli_commands.context_delivery_retention import maybe_prune_context_delivery_root

            maybe_prune_context_delivery_root(
                Path(capture_root),
                runtime_root=runtime_root,
                protected_names=frozenset({directory.name}),
            )

        # Stage candidate baseline on the adapter; AntigravityAdapter commits it ONLY
        # after this exact Turn completes on the same cascade without rollover/failure.
        cascade_id = getattr(adapter, "cascade_id", None)
        if not isolated_cascade and isinstance(cascade_id, str) and cascade_id:
            auth_scope = context.get("authorization_scope_id")
            candidate_baseline = ManagerContextDeltaBaseline(
                cascade_id=cascade_id,
                runtime_profile=adapter.runtime_profile,
                authorization_scope_id=auth_scope if isinstance(auth_scope, str) else None,
                snapshot_id=str(context.get("snapshot_id") or ""),
                goal_fingerprints=goal_fingerprints,
                section_fingerprints=section_fingerprints,
                delegation_instruction_sha256=delegation_instruction_sha256,
                read_instruction_primed=True,
                goal_subsection_fingerprints=goal_subsection_fingerprints,
            )
            try:
                adapter._pending_context_delta_state = PendingManagerContextDelta(
                    cascade_id=cascade_id,
                    full_offloaded_context=full_result,
                    baseline=candidate_baseline,
                    delta_applied=delta_applied,
                    read_instruction_was_primed=read_instruction_primed,
                )
            except AttributeError:
                pass
        return delivered
    except (OSError, ValueError, TypeError):
        if directory is not None:
            shutil.rmtree(directory, ignore_errors=True)
        return context
