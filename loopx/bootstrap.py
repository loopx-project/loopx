from __future__ import annotations

import os
import shlex
from collections.abc import Mapping
from contextlib import nullcontext
from importlib import import_module
from uuid import uuid4
from pathlib import Path
from typing import Any

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "new_goal_storage_target": (
        ".capabilities.machine_configuration.goal_storage",
        "new_goal_storage_target",
    ),
    "initialize_goal_storage_target": (
        ".control_plane.coordination.new_goal_storage_transport",
        "initialize_goal_storage_target",
    ),
    "GoalCreationConflictError": (
        ".control_plane.projects.identity",
        "GoalCreationConflictError",
    ),
    "slugify_goal_id": (".control_plane.projects.identity", "slugify_goal_id"),
    "default_goal_id": (".control_plane.projects.identity", "default_goal_id"),
    "derive_goal_display_name": (
        ".control_plane.projects.identity",
        "derive_goal_display_name",
    ),
    "find_registry_goal": (".registry", "find_registry_goal"),
    "registry_goals": (".registry", "registry_goals"),
    "resolve_state_file": (".registry", "resolve_state_file"),
    "read_canonical_todos_if_promoted": (
        ".control_plane.coordination.local_authority",
        "read_canonical_todos_if_promoted",
    ),
    "require_canonical_authority": (
        ".control_plane.coordination.local_authority",
        "require_canonical_authority",
    ),
    "require_legacy_state_replacement_allowed": (
        ".control_plane.coordination.legacy_writer_fence",
        "require_legacy_state_replacement_allowed",
    ),
    "require_registry_source_write_allowed": (
        ".control_plane.coordination.legacy_writer_fence",
        "require_registry_source_write_allowed",
    ),
    "load_project_registry": (
        ".control_plane.projects.registry_codec",
        "load_project_registry",
    ),
    "load_registry": (
        ".control_plane.projects.registry_codec",
        "load_registry",
    ),
    "project_registry_transaction": (
        ".control_plane.projects.registry_codec",
        "project_registry_transaction",
    ),
    "require_runtime_compatible_project_registry": (
        ".control_plane.projects.registry_codec",
        "require_runtime_compatible_project_registry",
    ),
    "now_local_iso": (".control_plane.runtime.time", "now_local_iso"),
    "atomic_write_state_text": (
        ".control_plane.runtime.document_io",
        "atomic_write_state_text",
    ),
    "fsync_state_directory": (
        ".control_plane.runtime.document_io",
        "fsync_state_directory",
    ),
    "TODO_SECTION_HEADINGS": (
        ".control_plane.todos.active_state_editing",
        "TODO_SECTION_HEADINGS",
    ),
    "insertion_anchor": (
        ".control_plane.todos.active_state_editing",
        "insertion_anchor",
    ),
    "section_bounds": (".control_plane.todos.active_state_editing", "section_bounds"),
    "HANDOFF_MODE_LEGACY": (".control_plane.todos.handoff_mode", "HANDOFF_MODE_LEGACY"),
    "goal_handoff_mode": (".control_plane.todos.handoff_mode", "goal_handoff_mode"),
    "build_execution_profile": (".execution_profile", "build_execution_profile"),
    "compact_execution_profile": (".execution_profile", "compact_execution_profile"),
    "execution_profile_summary": (".execution_profile", "execution_profile_summary"),
    "exclusive_cross_runtime_file_lock": (
        ".file_lock",
        "exclusive_cross_runtime_file_lock",
    ),
    "sync_project_registry_to_global": (
        ".global_registry",
        "sync_project_registry_to_global",
    ),
    "archive_fallback_install_command": (
        ".install_contract",
        "archive_fallback_install_command",
    ),
    "install_repair_command": (".install_contract", "install_repair_command"),
    "DEFAULT_ORCHESTRATION_MODE": (".orchestration", "DEFAULT_ORCHESTRATION_MODE"),
    "MULTI_SUBAGENT_ORCHESTRATION_MODE": (
        ".orchestration",
        "MULTI_SUBAGENT_ORCHESTRATION_MODE",
    ),
    "global_registry_path": (".paths", "global_registry_path"),
    "registered_goal_state_file": (".paths", "registered_goal_state_file"),
    "rel_or_abs": (".paths", "rel_or_abs"),
    "require_single_goal_state_route": (".paths", "require_single_goal_state_route"),
    "resolve_runtime_root": (".paths", "resolve_runtime_root"),
    "validate_goal_id_path_segment": (".paths", "validate_goal_id_path_segment"),
    "markdown_blockquote": (
        ".control_plane.goals.active_state_metadata",
        "markdown_blockquote",
    ),
    "markdown_frontmatter_string": (
        ".control_plane.goals.active_state_metadata",
        "markdown_frontmatter_string",
    ),
    "probe_registry_write_path": (".registry_writability", "probe_registry_write_path"),
}


def _resolve(name: str) -> Any:
    if name in globals():
        return globals()[name]
    module_name, attr_name = _LAZY_IMPORTS[name]
    return getattr(import_module(module_name, __package__), attr_name)


def __getattr__(name: str) -> Any:
    if name in _LAZY_IMPORTS:
        return _resolve(name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


DEFAULT_OBJECTIVE = "Improve this project through bounded, verified goal segments."
DEFAULT_DOMAIN = "project-goal-control-plane"
DEFAULT_NEXT_ACTION = "Initial routing is owned by the connected domain adapter."


def now_iso() -> str:
    return _resolve("now_local_iso")()


def read_json_if_exists(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    payload = _resolve("load_project_registry")(path)
    _resolve("require_runtime_compatible_project_registry")(
        payload,
        operation="bootstrap",
    )
    return payload


def _same_directory(path: str, project: Path) -> bool:
    candidate = Path(path)
    try:
        return candidate.is_absolute() and candidate.samefile(project)
    except (OSError, ValueError):
        return False


def resolve_project_path(project: Path, path: Path | None) -> Path | None:
    if path is None:
        return None
    path = path.expanduser()
    return path if path.is_absolute() else project / path


def render_authority_sources(project: Path, goal_doc: Path | None) -> str:
    if not goal_doc:
        return "- No explicit goal document was provided during bootstrap."
    return f"- Primary goal document: `{_resolve('rel_or_abs')(goal_doc, project)}`"


def repair_missing_todo_source_sections(state_text: str) -> tuple[str, list[str]]:
    """Add missing durable todo sources without replacing existing state content."""

    lines = state_text.splitlines()
    added_roles: list[str] = []
    section_bounds = _resolve("section_bounds")
    insertion_anchor = _resolve("insertion_anchor")
    todo_section_headings = _resolve("TODO_SECTION_HEADINGS")
    for role in ("user", "agent"):
        if section_bounds(lines, role) is not None:
            continue
        anchor = insertion_anchor(lines, role)
        section = [f"## {todo_section_headings[role]}", ""]
        if anchor > 0 and lines[anchor - 1].strip():
            section.insert(0, "")
        lines[anchor:anchor] = section
        added_roles.append(role)
    if not added_roles:
        return state_text, []
    trailing_newline = "\n" if state_text.endswith("\n") else ""
    return "\n".join(lines) + trailing_newline, added_roles


def render_state_markdown(
    *,
    project: Path,
    goal_id: str,
    adapter_kind: str,
    objective: str,
    updated_at: str,
    goal_doc: Path | None,
    execution_profile: dict[str, Any] | None,
    handoff_mode: str = "legacy",
) -> str:
    safe_objective = _resolve("markdown_frontmatter_string")(objective)
    profile_summary = _resolve("execution_profile_summary")(execution_profile)
    next_action = DEFAULT_NEXT_ACTION
    # ``handoff_mode`` travels in the state front matter (RFC shared-goal
    # authority, Appendix B). Legacy is the absent default and is never
    # materialized, so an untouched goal keeps its byte-for-byte shape.
    handoff_mode_legacy = _resolve("HANDOFF_MODE_LEGACY")
    handoff_mode_line = (
        f"handoff_mode: {handoff_mode}\n" if handoff_mode != handoff_mode_legacy else ""
    )
    state_text = f"""---
status: active
owner_mode: goal
objective: {safe_objective}
updated_at: {updated_at}
adapter_id: {goal_id}
{handoff_mode_line}---

# Active Goal State

## Objective

{_resolve("markdown_blockquote")(objective)}

## Authority Sources

{render_authority_sources(project, goal_doc)}

## Operating Contract

- Treat this file as the durable goal state for future agent ticks.
- Treat the authority sources above as the first context to inspect before acting.
- Read current project evidence before choosing the next action.
- Run a bounded progress segment when useful; it does not have to be one tiny step.
- Keep private evidence, credentials, local paths, and raw logs out of public commits.
- End each tick with changed files, validation, residual risk, and the next action.

## Execution Profile

- `{profile_summary}`
- Repeated small-scale follow-through should expand the next delivery batch or report a blocker before spending quota.

## Non-Goals

- Do not perform irreversible production operations without explicit approval.
- Do not publish private project evidence.
- Do not optimize for activity if no useful artifact or decision can be produced.

## User Todo / Owner Review Reading Queue

## Agent Todo

## Next Action

- {next_action}

## Recent User Feedback

- Initialized by `loopx bootstrap`.

## Progress Ledger

- Created the initial goal state and registry connection.
"""
    return state_text


def relative_state_file(project: Path, state_file: Path) -> str:
    return _resolve("rel_or_abs")(state_file, project)


def initialize_first_goal_storage(
    runtime_root: Path, goal: dict[str, Any], *, registry_path: Path, objective: str,
    goal_doc: Path | None = None,
) -> dict[str, Any]:
    """Prepare the registered initial source only when the authority owner needs it."""
    project = Path(goal["repo"])
    goal_id = str(goal["id"])
    state_file = _resolve("resolve_state_file")(project, goal.get("state_file"))
    if state_file is None or not state_file.resolve().is_relative_to(project):
        raise ValueError("The first goal requires a state file inside its project")

    def prepare_source() -> None:
        from .control_plane.goals.activation import goal_is_stopped

        with (
            _resolve("project_registry_transaction")(
                registry_path, operation="bootstrap_registry"
            ) as transaction,
            _resolve("exclusive_cross_runtime_file_lock")(
                state_file, operation="bootstrap_state"
            ),
        ):
            registry = transaction.payload_copy()
            if _resolve("find_registry_goal")(registry, goal_id) != goal or _resolve(
                "resolve_runtime_root"
            )(
                registry, None, registry_path=registry_path,
            ).resolve() != runtime_root:
                raise _resolve("GoalCreationConflictError")(
                    "The first goal registration changed; retry the original start request"
                )
            if state_file.exists():
                return
            if goal_is_stopped(goal):
                raise ValueError("The goal is stopped. Resume it before retrying the original start request.")
            _resolve("require_single_goal_state_route")(project, goal_id, state_file)
            _resolve("require_legacy_state_replacement_allowed")(
                runtime_root=runtime_root, goal_id=goal_id, goal=goal
            )
            _resolve("require_registry_source_write_allowed")(
                registry_path=registry_path, runtime_root=runtime_root, goal_id=goal_id, state_file=state_file,
            )
            _resolve("fsync_state_directory")(registry_path)
            _resolve("atomic_write_state_text")(state_file, render_state_markdown(
                project=project, goal_id=goal_id, adapter_kind=goal["adapter"]["kind"],
                objective=objective, updated_at=now_iso(), goal_doc=goal_doc,
                execution_profile=goal.get("execution_profile"),
                handoff_mode=goal["coordination"]["storage_target"]["handoff_mode"],
            ), create_only=True)

    result = _resolve("initialize_goal_storage_target")(
        runtime_root, goal, registry_path=registry_path, prepare_source=prepare_source,
    )
    if result is None or result.get("authority_initialized") is not True:
        raise RuntimeError("The first goal authority could not be initialized")
    return result


def build_goal_entry(
    *,
    project: Path,
    goal_id: str,
    domain: str,
    role: str,
    parent_goal_id: str | None,
    state_file: Path,
    goal_doc: Path | None,
    adapter_kind: str,
    adapter_status: str,
    next_probe: str | None,
    spawn_allowed: bool,
    max_children: int,
    allowed_domains: list[str],
    write_scope: list[str],
    execution_profile: dict[str, Any] | None,
    display_name: str | None = None,
) -> dict[str, Any]:
    authority_sources = []
    if goal_doc:
        authority_sources.append(
            {
                "kind": "goal_doc",
                "path": _resolve("rel_or_abs")(goal_doc, project),
                "role": "primary_goal_document",
            }
        )
    adapter = {
        "kind": adapter_kind,
        "status": adapter_status,
    }
    return {
        "id": goal_id,
        **({"display_name": display_name} if display_name else {}),
        "domain": domain,
        "status": "active",
        "role": role,
        "parent_goal_id": parent_goal_id,
        "repo": str(project),
        "state_file": relative_state_file(project, state_file),
        "authority_sources": authority_sources,
        "adapter": adapter,
        "spawn_policy": {
            "mode": (
                _resolve("MULTI_SUBAGENT_ORCHESTRATION_MODE")
                if spawn_allowed and max(0, max_children) > 0
                else _resolve("DEFAULT_ORCHESTRATION_MODE")
            ),
            "allowed": spawn_allowed,
            "max_children": max(0, max_children),
            "allowed_domains": allowed_domains,
        },
        "coordination": {"write_scope": write_scope},
        "execution_profile": _resolve("compact_execution_profile")(execution_profile),
        "next_probe": next_probe
        or f"loopx --registry .loopx/registry.json check --scan-root {project}",
        "guards": [
            "read-only by default",
            "do not mutate production systems without explicit user approval",
            "keep private evidence out of public commits",
        ],
    }


def merge_goal(registry: dict[str, Any], goal_entry: dict[str, Any], *, force: bool) -> tuple[dict[str, Any], str]:
    goals = registry.get("goals")
    if not isinstance(goals, list):
        goals = []
    merged: list[Any] = []
    action = "appended"
    replaced = False
    for item in goals:
        if isinstance(item, dict) and item.get("id") == goal_entry["id"]:
            if force:
                merged.append(goal_entry)
                action = "replaced"
            else:
                merged.append(item)
                action = "kept-existing"
            replaced = True
        else:
            merged.append(item)
    if not replaced:
        merged.append(goal_entry)
    registry["goals"] = merged
    return registry, action


def bootstrap_project(
    *,
    project: Path,
    registry_path: Path,
    runtime_root: Path | None,
    goal_id: str | None,
    objective: str,
    domain: str,
    role: str,
    parent_goal_id: str | None,
    state_file: Path | None,
    goal_doc: Path | None,
    adapter_kind: str,
    adapter_status: str,
    next_probe: str | None,
    spawn_allowed: bool,
    max_children: int,
    allowed_domains: list[str] | None,
    write_scope: list[str] | None,
    execution_minimum_scale: str | None = None,
    execution_must_include: list[str] | None = None,
    execution_small_streak_threshold: int | None = None,
    execution_outcome_markers: list[str] | None = None,
    execution_surface_only_hints: list[str] | None = None,
    execution_surface_streak_threshold: int | None = None,
    execution_outcome_must_advance: list[str] | None = None,
    execution_turn_granularity: str | None = None,
    preserve_todos: bool = False,
    display_name: str | None = None,
    force: bool,
    dry_run: bool,
    sync_global: bool,
    allow_global_route_replacement: bool = False,
    creation_operation_id: str | None = None,
    initial_agent_id: str | None = None,
) -> dict[str, Any]:
    project = project.expanduser().resolve()
    find_registry_goal = _resolve("find_registry_goal")
    resolve_runtime_root = _resolve("resolve_runtime_root")
    GoalCreationConflictError = _resolve("GoalCreationConflictError")
    HANDOFF_MODE_LEGACY = _resolve("HANDOFF_MODE_LEGACY")
    goal_handoff_mode = _resolve("goal_handoff_mode")
    initialize_goal_storage_target = _resolve("initialize_goal_storage_target")
    require_legacy_state_replacement_allowed = _resolve(
        "require_legacy_state_replacement_allowed"
    )
    goal_id = _resolve("validate_goal_id_path_segment")(
        goal_id or _resolve("default_goal_id")(project)
    )
    registry_path = registry_path.expanduser()
    project_registry = None if registry_path.is_absolute() else registry_path
    if project_registry is not None:
        registry_path = project / project_registry
    registry = read_json_if_exists(registry_path)
    registered_repo = (find_registry_goal(registry, goal_id) or {}).get("repo")
    if isinstance(registered_repo, str) and _same_directory(registered_repo, project):
        # A Goal registered under another spelling of this directory keeps it;
        # its canonical creation binding records that spelling.
        project = Path(registered_repo)
        if project_registry is not None:
            registry_path = project / project_registry
    explicit_state_file = state_file is not None
    state_file = state_file or _resolve("registered_goal_state_file")(
        project, goal_id, registry
    )
    if not explicit_state_file:
        _resolve("require_single_goal_state_route")(project, goal_id, state_file)
    state_file = state_file.expanduser()
    if not state_file.is_absolute():
        state_file = project / state_file
    goal_doc = resolve_project_path(project, goal_doc)
    runtime_root = resolve_runtime_root(registry, str(runtime_root) if runtime_root else None, registry_path=registry_path).resolve()
    updated_at = now_iso()
    execution_profile = _resolve("build_execution_profile")(
        minimum_scale=execution_minimum_scale,
        must_include=execution_must_include,
        small_scale_streak_threshold=execution_small_streak_threshold,
        outcome_markers=execution_outcome_markers,
        surface_only_hints=execution_surface_only_hints,
        surface_streak_threshold=execution_surface_streak_threshold,
        outcome_must_advance=execution_outcome_must_advance,
        turn_granularity=execution_turn_granularity,
    )

    registry.setdefault("schema_version", "0.1")
    registry["updated_at"] = updated_at.split("T")[0]
    registry.setdefault("common_runtime_root", str(runtime_root))
    if runtime_root:
        registry["common_runtime_root"] = str(runtime_root)

    goal_entry = build_goal_entry(
        project=project,
        goal_id=goal_id,
        domain=domain,
        role=role,
        parent_goal_id=parent_goal_id,
        state_file=state_file,
        goal_doc=goal_doc,
        adapter_kind=adapter_kind,
        adapter_status=adapter_status,
        next_probe=next_probe,
        spawn_allowed=spawn_allowed,
        max_children=max_children,
        allowed_domains=allowed_domains or [],
        write_scope=write_scope or [],
        execution_profile=execution_profile,
        display_name=display_name,
    )
    if creation_operation_id is not None:
        goal_entry["creation_operation_id"] = creation_operation_id
    previous_goal = find_registry_goal(registry, goal_id)
    if creation_operation_id is not None and previous_goal is not None:
        raise GoalCreationConflictError("Goal id was registered by another operation")
    storage_target = ((previous_goal or {}).get("coordination") or {}).get("storage_target")
    if previous_goal is None and not state_file.exists():
        storage_target = _resolve("new_goal_storage_target")(runtime_root)
    if storage_target is not None:
        goal_entry.setdefault("coordination", {})["storage_target"] = storage_target
    canonical_creation = (storage_target or {}).get("schema_version") == "loopx_new_goal_storage_target_v1"
    if initial_agent_id is not None:
        from .control_plane.todos.contract import normalize_todo_claimed_by

        agent_id = normalize_todo_claimed_by(initial_agent_id)
        if not canonical_creation or creation_operation_id is None or agent_id != initial_agent_id:
            raise ValueError("First task creation requires a new canonical Goal and an exact Agent identity")
        if not state_file.resolve().is_relative_to(project):
            raise ValueError("The first goal requires a state file inside its project")
        goal_entry["coordination"].update(agent_model="peer_v1", registered_agents=[agent_id])
    # Imported/promoted Goals have no canonical *creation* receipt. Resolve
    # their current authority through the existing typed reader, never by
    # manufacturing a creation target or reviving their old Markdown source.
    existing_authority = (_resolve("read_canonical_todos_if_promoted")(runtime_root=runtime_root, goal_id=goal_id)
        if previous_goal is not None and not canonical_creation else None)
    canonical_existing = existing_authority is not None
    if not canonical_creation and not canonical_existing:
        _resolve("require_canonical_authority")(goal_id=goal_id, operation="goal_create")
    if canonical_creation and previous_goal is not None and force:
        raise ValueError("Canonical creation cannot rebuild existing state; restore or migrate through its owning operation")
    if canonical_existing and force:
        raise ValueError("Canonical authority cannot rebuild existing state; restore or migrate through its owning operation")
    if canonical_existing:
        registered_state = _resolve("resolve_state_file")(
            Path(previous_goal["repo"]), previous_goal["state_file"]
        )
        if (registered_state is None or registered_state.resolve(strict=False) != state_file.resolve(strict=False)
            or Path(previous_goal["repo"]).expanduser().resolve() != project.resolve()):
            raise ValueError("Canonical reconnect must use its registered project and state route")
    if canonical_creation:
        goal_entry["creation_operation_id"] = creation_operation_id or (previous_goal or {}).get("creation_operation_id") or f"goal-create:{uuid4().hex}"
    registry, registry_goal_action = merge_goal(registry, goal_entry, force=force)

    state_exists = state_file.exists()
    state_action = "kept-existing" if canonical_existing or (canonical_creation and previous_goal is not None) else "created"
    if state_exists and force and preserve_todos:
        state_action = "kept-existing-preserve-todos"
    elif state_exists and not force:
        state_action = "kept-existing"
    elif state_exists and force:
        state_action = "replaced"

    repaired_state_text: str | None = None
    repaired_todo_source_roles: list[str] = []
    if not canonical_creation and not canonical_existing and state_exists and state_action in {
        "kept-existing",
        "kept-existing-preserve-todos",
    }:
        repaired_state_text, repaired_todo_source_roles = repair_missing_todo_source_sections(
            state_file.read_text(encoding="utf-8")
        )
    todo_source_migration = (
        {
            "schema_version": "todo_source_section_migration_v0",
            "added_roles": repaired_todo_source_roles,
            "applied": False,
        }
        if repaired_todo_source_roles
        else None
    )

    dry_state_actions = {
        "created": "would-create",
        "kept-existing": "would-keep-existing",
        "kept-existing-preserve-todos": "would-keep-existing-preserve-todos",
        "replaced": "would-replace",
    }
    force_bootstrap_warning = None
    declared_handoff_mode = HANDOFF_MODE_LEGACY
    if not canonical_creation and state_exists and force:
        # A forced rebuild replaces todos, never the goal's handoff contract:
        # the declared mode is carried into the rewritten front matter, and an
        # invalid declaration fails closed before anything is rewritten.
        declared_handoff_mode = goal_handoff_mode(state_file.read_text(encoding="utf-8"))
        force_bootstrap_warning = {
            "kind": "force_reconnect_existing_active_state",
            "state_file": str(state_file),
            "state_action": state_action,
            "will_replace_active_state": state_action == "replaced",
            "handoff_mode": declared_handoff_mode,
            "preserve_todos_requested": bool(preserve_todos),
            "recommended_scope_migration": (
                "Use configure-goal --write-scope ... --execute to change write scope "
                "without rebuilding the active state."
            ),
            "preserve_todos_option": "--preserve-todos",
        }
    actions = [
        {"path": str(registry_path), "action": "would-write" if dry_run else "wrote", "goal": registry_goal_action},
        {
            "path": str(state_file),
            "action": dry_state_actions.get(state_action, "would-write") if dry_run else state_action,
            **({"todo_source_migration": todo_source_migration} if todo_source_migration else {}),
        },
    ]
    if sync_global:
        actions.append(
            {
                "path": str(runtime_root / "registry.global.json"),
                "action": "would-sync" if dry_run else "synced",
                "goal": goal_id,
            }
        )

    global_sync: dict[str, Any] | None = None
    global_writability: dict[str, Any] | None = None
    if sync_global and not dry_run:
        global_writability = _resolve("probe_registry_write_path")(
            runtime_root / "registry.global.json", create_parent=True
        )
        if not global_writability.get("ok"):
            for action in actions:
                if action.get("path") == str(runtime_root / "registry.global.json"):
                    action["action"] = "blocked-write-denied"
            global_sync = {
                "ok": False,
                "enabled": True,
                "dry_run": dry_run,
                "global_registry": str(runtime_root / "registry.global.json"),
                "synced_goal_ids": [],
                "wrote": False,
                "write_denied": True,
                "error_kind": "global_registry_write_denied",
                "global_registry_writability": global_writability,
                "requires_global_registry_repair": True,
                "requires_host_permission": bool(global_writability.get("requires_host_permission")),
                "recommended_action": global_writability.get("recommended_action"),
            }
            return {
                "ok": False,
                "dry_run": dry_run,
                "project": str(project),
                "goal_id": goal_id,
                "registry": str(registry_path),
                "state_file": str(state_file),
                "goal_doc": str(goal_doc) if goal_doc else None,
                "goal_doc_exists": bool(goal_doc and goal_doc.exists()),
                "runtime_root": str(runtime_root),
                "registry_goal_action": registry_goal_action,
                "state_action": state_action,
                "todo_source_migration": todo_source_migration,
                "force_bootstrap_warning": force_bootstrap_warning,
                "execution_profile": execution_profile,
                "global_sync": global_sync,
                "actions": actions,
                "next_commands": [
                    "Fix global registry write access, then rerun this command.",
                    "Use --no-global-sync only for an explicit local-only setup.",
                ],
                "install_repair_command": _resolve("install_repair_command")(),
                "archive_fallback_install_command": _resolve(
                    "archive_fallback_install_command"
                )(),
                "install_repair_note": (
                    "If this local LoopX install is missing or stale, repair the PyPI distribution "
                    "and packaged workflow skills, then confirm with loopx doctor before continuing."
                ),
                "private_boundary_note": "Add .loopx/ to the project .gitignore if the goal state contains private evidence; keep .codex/goals/ ignored while legacy state remains.",
                "error": str(global_writability.get("error") or "global registry is not writable"),
            }
    storage_selection = None
    shadow_evidence: dict[str, Any] = {}
    if not dry_run:
        # Reconnect enters the same typed receipt owner before compatibility
        # reads or rebuild checks. It alone decides whether unfinished creation
        # needs a full source capture; completed authority never needs Markdown.
        if canonical_creation and previous_goal is not None:
            storage_selection = initialize_goal_storage_target(runtime_root,
                {**previous_goal, "state_file": str(state_file)}, registry_path=registry_path)
        canonical_reconnect = canonical_existing or (storage_selection is not None and storage_selection.get("authority_initialized") is True)
        canonical_bootstrap_transport = canonical_creation
        with _resolve("project_registry_transaction")(
            registry_path,
            operation="bootstrap_registry",
            create=dict,
        ) as registry_transaction, nullcontext():
            current_registry = registry_transaction.payload_copy()
            current_goal = find_registry_goal(current_registry, goal_id)
            if initial_agent_id is not None and current_registry.get("goals"):
                raise GoalCreationConflictError("First task creation requires a fresh local project registry")
            if canonical_existing and current_goal != previous_goal:
                raise ValueError("Canonical Goal registration changed; retry bootstrap")
            if creation_operation_id is not None and current_goal is not None:
                # The App is creating a new Goal, not reconnecting one. Recheck
                # under the publication lock before state/provider side effects.
                raise GoalCreationConflictError("Goal id was registered by another operation")
            # A concurrent creator or reconnect owns its frozen target, including absence.
            if current_goal is not None or state_file.exists():
                frozen = ((current_goal or {}).get("coordination") or {}).get("storage_target")
                goal_entry.setdefault("coordination", {}).pop("storage_target", None)
                if frozen is not None:
                    goal_entry["coordination"]["storage_target"] = frozen
            frozen_target = goal_entry.get("coordination", {}).get("storage_target") or {}
            canonical_creation = frozen_target.get("schema_version") == "loopx_new_goal_storage_target_v1"
            if initial_agent_id is not None and not canonical_creation:
                raise ValueError("First task creation could not establish its original canonical storage target")
            if canonical_creation and force and (current_goal is not None or state_file.exists()):
                raise ValueError("Canonical creation cannot rebuild existing state; restore or migrate through its owning operation")

            # A first explicit bootstrap has no previous Goal authority to fence.
            # Existing Goals still resolve and authorize their original route.
            if current_registry.get("goals"):
                previous_root = resolve_runtime_root(current_registry, None, registry_path=registry_path).resolve()
                if previous_root != runtime_root:
                    for previous_goal in current_registry["goals"]:
                        if isinstance(previous_goal, dict) and previous_goal.get("id"):
                            require_legacy_state_replacement_allowed(runtime_root=previous_root,
                                goal_id=str(previous_goal["id"]), goal=previous_goal)
            original = state_file.read_text(encoding="utf-8") if not canonical_reconnect and state_file.exists() else ""
            if not canonical_reconnect and (force or not state_file.exists()):
                require_legacy_state_replacement_allowed(runtime_root=runtime_root,
                    goal_id=goal_id, goal=current_goal)
            if canonical_reconnect:
                state_action = "kept-existing"
            else:
                state_action = ("kept-existing-preserve-todos" if force and preserve_todos else "kept-existing") if state_file.exists() and (not force or preserve_todos) else "replaced" if state_file.exists() else "created"
            for action in actions:
                if action.get("path") == str(state_file):
                    action["action"] = state_action
            planned = original
            if state_action in {"created", "replaced"} and initial_agent_id is None:
                declared_handoff_mode = goal_handoff_mode(original) if original and force else frozen_target.get("handoff_mode", HANDOFF_MODE_LEGACY)
                planned = render_state_markdown(
                    project=project,
                    goal_id=goal_id,
                    adapter_kind=adapter_kind,
                    objective=objective,
                    updated_at=updated_at,
                    goal_doc=goal_doc,
                    execution_profile=execution_profile,
                    handoff_mode=declared_handoff_mode,
                )
            elif not canonical_creation and not canonical_reconnect:
                planned, repaired_todo_source_roles = repair_missing_todo_source_sections(original)
            if planned != original:
                if canonical_bootstrap_transport:
                    _resolve("require_registry_source_write_allowed")(
                        registry_path=registry_path, runtime_root=runtime_root,
                        goal_id=goal_id, state_file=state_file)
                _resolve("atomic_write_state_text")(state_file, planned)
                if todo_source_migration is not None:
                    todo_source_migration["applied"] = True
            current_registry.setdefault("schema_version", "0.1")
            current_registry["updated_at"] = updated_at.split("T")[0]
            current_registry["common_runtime_root"] = str(runtime_root)
            registry, registry_goal_action = merge_goal(current_registry, goal_entry, force=force)
            registry_transaction.commit(registry)
        # Registry intent survives an interrupted initialization. Reconnect retries
        # it outside the legacy/registry locks; changing machine defaults cannot
        # retarget that Goal. The TS owner refuses replacing an existing provider.
        if initial_agent_id is not None:
            # Publish the existing creation intent first. The same operation
            # can supply its missing initial source after a process exit.
            storage_selection = initialize_first_goal_storage(
                runtime_root, goal_entry, registry_path=registry_path, objective=objective, goal_doc=goal_doc,
            )
        elif not canonical_existing:
            storage_selection = initialize_goal_storage_target(runtime_root, find_registry_goal(registry, goal_id) or {}, registry_path=registry_path)
        if sync_global:
            global_sync = _resolve("sync_project_registry_to_global")(
                registry_path=registry_path,
                runtime_root_override=str(runtime_root),
                goal_id=goal_id,
                dry_run=False,
                allow_route_replacement=allow_global_route_replacement,
            )

    return {
        **shadow_evidence,
        **({"authority_read": {key: existing_authority[key] for key in (
            "provider_revision", "cursor", "source_authority", "decision_read_from_provider", "legacy_fallback_used",
        )}} if existing_authority is not None else {}),
        "storage_selection": storage_selection,
        "storage_target": (find_registry_goal(registry, goal_id) or {}).get("coordination", {}).get("storage_target"),
        "ok": True,
        "dry_run": dry_run,
        "project": str(project),
        "goal_id": goal_id,
        "registry": str(registry_path),
        "state_file": str(state_file),
        "goal_doc": str(goal_doc) if goal_doc else None,
        "goal_doc_exists": bool(goal_doc and goal_doc.exists()),
        "runtime_root": str(runtime_root),
        "registry_goal_action": registry_goal_action,
        "state_action": state_action,
        "todo_source_migration": todo_source_migration,
        "force_bootstrap_warning": force_bootstrap_warning,
        "execution_profile": execution_profile,
        "global_sync": global_sync
        or {
            "enabled": sync_global,
            "dry_run": dry_run,
            "global_registry": str(runtime_root / "registry.global.json"),
            "synced_goal_ids": [goal_id] if sync_global else [],
            "wrote": False,
            "route_replacement_allowed": allow_global_route_replacement,
        },
        "actions": actions,
        "next_commands": [
            f"loopx --registry {relative_state_file(project, registry_path)} registry",
            f"loopx --registry {relative_state_file(project, registry_path)} status",
            f"loopx --registry {relative_state_file(project, registry_path)} check --scan-root {project}",
            f"loopx --format json --registry {runtime_root / 'registry.global.json'} quota should-run --goal-id {goal_id} --runtime-profile generic_cli",
            f"loopx --registry {relative_state_file(project, registry_path)} refresh-state --goal-id {goal_id}",
            f"loopx --registry {runtime_root / 'registry.global.json'} status",
            f"loopx --registry {relative_state_file(project, registry_path)} history --goal-id {goal_id}",
        ],
        "install_repair_command": _resolve("install_repair_command")(),
        "archive_fallback_install_command": _resolve(
            "archive_fallback_install_command"
        )(),
        "install_repair_note": (
            "If this local LoopX install is missing or stale, repair the PyPI distribution "
            "and packaged workflow skills, then confirm with loopx doctor before continuing."
        ),
        "private_boundary_note": "Add .loopx/ to the project .gitignore if the goal state contains private evidence; keep .codex/goals/ ignored while legacy state remains.",
    }


# Fields the global projection carries instead of the project entry.
_GLOBAL_PROJECTION_FIELDS = ("source_registry", "synced_at", "authority_registry", "authority_source_count")


def _same_route(path: str, target: Path) -> bool:
    try:
        return os.path.realpath(Path(path).expanduser()) == os.path.realpath(target)
    except (OSError, RuntimeError, ValueError):
        return False


# LoopX reads ``--registry`` before the subcommand, so every hint names it there.
PUBLISH_GOAL_ROUTE_COMMAND = "loopx --registry @host-global publish-goal-route"


def publish_goal_route_command(
    registry_path: Path | str | None = None,
    *,
    runtime_root: Path | str | None = None,
    goal_id: str | None = None,
    execute: bool = False,
) -> str:
    """Build a copy-paste repair command pinned to the caller's actual route."""
    tokens = ["loopx", "--registry", shlex.quote(str(registry_path or "@host-global"))]
    if runtime_root is not None:
        tokens.extend(["--runtime-root", shlex.quote(str(runtime_root))])
    tokens.append("publish-goal-route")
    if goal_id:
        tokens.extend(["--goal-id", shlex.quote(str(goal_id))])
    if execute:
        tokens.append("--execute")
    return " ".join(tokens)


def _require_canonical_global_registry(registry_path: Path, runtime_root: Path) -> Path:
    canonical = _resolve("global_registry_path")(runtime_root).expanduser().resolve()
    if registry_path.expanduser().resolve() != canonical:
        raise ValueError(
            f"{registry_path} is not the canonical shared registry {canonical}; "
            "route publication only updates the canonical shared registry"
        )
    return canonical


def publish_project_route(
    *,
    project: Path,
    goal: Mapping[str, Any],
    runtime_root: Path | None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Declare the project registry as the source of a Goal the global registry holds alone.

    A Goal created through the global registry has no project entry, so a host thread
    cannot bind to it and ``/loopx`` reads it as orphaned. Append this Goal to the
    project registry without replacing a different entry, then let the ordinary sync
    record ``source_registry`` on the global projection.
    """
    project = project.expanduser().resolve()
    project_registry = project / ".loopx" / "registry.json"
    goal_id = str(goal.get("id") or "").strip()
    if not goal_id:
        raise ValueError("goal id is required")
    repo = str(goal.get("repo") or "")
    if not repo or not _same_directory(repo, project):
        raise ValueError(f"{goal_id}: the Goal is not registered in this project")
    declared = str(goal.get("source_registry") or "")
    if declared and not _same_route(declared, project_registry):
        raise ValueError(f"{goal_id}: the Goal already declares another source registry")
    if declared and not project_registry.exists():
        raise FileNotFoundError(f"declared source registry does not exist: {project_registry}")
    runtime_root = runtime_root.expanduser().resolve() if runtime_root else None
    entry = {key: value for key, value in goal.items() if key not in _GLOBAL_PROJECTION_FIELDS}
    entry.setdefault("authority_sources", [])

    def result(action: str, **extra: Any) -> dict[str, Any]:
        return {
            "ok": True, "dry_run": dry_run, "project": str(project), "goal_id": goal_id,
            "registry": str(project_registry), "action": action, "written": False, **extra,
        }

    def require_same_goal(existing: Mapping[str, Any]) -> None:
        if not _same_directory(str(existing.get("repo") or ""), project):
            raise ValueError(f"{goal_id}: the project registry holds a different Goal under this id")

    def require_same_runtime(current: Mapping[str, Any]) -> None:
        # Existing project Goals keep the runtime root they were created under.
        if not runtime_root or not current.get("goals"):
            return
        previous_root = _resolve("resolve_runtime_root")(current, None, registry_path=project_registry).resolve()
        if previous_root != runtime_root:
            raise ValueError(
                f"{goal_id}: the project registry routes its Goals to {previous_root}; "
                f"this Goal was created under {runtime_root}"
            )

    if dry_run:
        current = read_json_if_exists(project_registry) if project_registry.exists() else {}
        # Keep the same validation order as execute for entries that conflict on
        # both repo and runtime root.
        require_same_runtime(current)
        existing = _resolve("find_registry_goal")(current, goal_id) if project_registry.exists() else None
        if existing is not None:
            require_same_goal(existing)
        elif declared:
            raise ValueError(f"{goal_id}: the declared source registry has no entry for this Goal")
        return result(
            "kept-existing" if existing is not None else "appended",
            global_sync={"enabled": not declared, "dry_run": True, "wrote": False},
        )

    action = "kept-existing"
    with _resolve("project_registry_transaction")(
        project_registry, operation="publish_project_route", create=dict,
    ) as transaction:
        current = transaction.payload_copy()
        # An existing entry and a new one share this check. The preview refuses a
        # project registry that routes its Goals to another runtime root, and the
        # sync below would otherwise copy that runtime's entry into this one.
        require_same_runtime(current)
        existing = _resolve("find_registry_goal")(current, goal_id)
        if existing is not None:
            require_same_goal(existing)
        elif declared:
            raise ValueError(f"{goal_id}: the declared source registry has no entry for this Goal")
        else:
            current.setdefault("schema_version", "0.1")
            current["updated_at"] = now_iso().split("T")[0]
            if runtime_root:
                current["common_runtime_root"] = str(runtime_root)
            current, action = merge_goal(current, entry, force=False)
            transaction.commit(current)
    project_written = action == "appended"
    written = project_written
    sync_uncertain = False
    global_sync: dict[str, Any] = {"enabled": False, "wrote": False, "ok": True}
    if not declared:
        # The projection is written by the sync owner, which also stamps source_registry.
        try:
            global_sync = dict(_resolve("sync_project_registry_to_global")(
                registry_path=project_registry,
                runtime_root_override=str(runtime_root) if runtime_root else None,
                goal_id=goal_id,
                dry_run=False,
                expected_runtime_root=str(runtime_root) if runtime_root else None,
                expected_project=project,
            ))
        except (OSError, RuntimeError, ValueError) as exc:
            # The project transaction may already be durable. Do not let the outer
            # error row discard that fact and invite a blind retry of an append.
            sync_uncertain = True
            global_sync = {
                "enabled": True, "wrote": False, "ok": False,
                "error": str(exc), "write_uncertain": True,
            }
        written = written or global_sync.get("wrote") is True
    published = result(action, written=written, global_sync=global_sync)
    if not declared and global_sync.get("ok") is not True:
        repair_command = publish_goal_route_command(
            _resolve("global_registry_path")(runtime_root) if runtime_root else None,
            runtime_root=runtime_root, goal_id=goal_id, execute=True,
        )
        # The project entry is durable; the Goal stays without a route until a retry syncs it.
        published.update(
            ok=False, partial_write=written, project_written=project_written,
            error=str(global_sync.get("error") or "the shared registry projection was not updated"),
            recommended_action=f"rerun `{repair_command}`",
        )
        if sync_uncertain:
            published["write_uncertain"] = True
    return published



def publish_created_goal_route(
    *,
    registry: Mapping[str, Any],
    registry_path: Path,
    runtime_root: Path,
    project: Path,
    goal_id: str,
) -> dict[str, Any] | None:
    """Publish the project route of a Goal that a creation wrote to the shared registry alone.

    Returns ``None`` when the served registry is a project registry. An already declared
    source is validated without syncing and also returns ``None``. Raises ``ValueError``
    when the route is absent or invalid: the Goal itself stays registered, and a replay of
    its creation reaches this call again.
    """
    from .control_plane.runtime.runtime_projection_route import registry_is_global

    if not registry_is_global(registry_path, runtime_root, registry):
        return None
    _require_canonical_global_registry(registry_path, runtime_root)
    goal = next((row for row in _resolve("registry_goals")(registry) if str(row.get("id") or "") == goal_id), None)
    if goal is None:
        return None
    already_declared = bool(goal.get("source_registry"))
    if already_declared:
        declared_path = Path(str(goal["source_registry"])).expanduser()
        if not declared_path.is_absolute():
            declared_path = registry_path.parent / declared_path
        goal = {**goal, "source_registry": str(declared_path)}
    try:
        published = publish_project_route(project=project, goal=goal, runtime_root=runtime_root)
    except (OSError, RuntimeError, ValueError) as exc:
        published = {"ok": False, "error": str(exc)}
    if published.get("ok") is not True:
        raise ValueError(str(published.get("error") or "the project route was not published"))
    return None if already_declared else published


def publish_goal_routes(
    *,
    registry_path: Path,
    runtime_root_override: str | None = None,
    goal_ids: list[str] | None = None,
    project: Path | None = None,
    execute: bool = False,
) -> dict[str, Any]:
    """Give Goals that only the shared registry holds their project registry entry.

    Without ``goal_ids`` every served Goal without a declared source registry is
    selected. Each Goal is published to the registry of its own ``repo`` unless
    ``project`` names one directory for all of them.
    """
    from .control_plane.runtime.runtime_projection_route import registry_is_global

    registry = _resolve("load_registry")(registry_path)
    runtime_root = _resolve("resolve_runtime_root")(
        registry, runtime_root_override, registry_path=registry_path,
    ).expanduser().resolve()
    if not registry_is_global(registry_path, runtime_root, registry):
        raise ValueError(
            f"{registry_path} is a project registry; `{PUBLISH_GOAL_ROUTE_COMMAND}` serves the shared registry "
            f"{_resolve('global_registry_path')(runtime_root)}"
        )
    _require_canonical_global_registry(registry_path, runtime_root)
    goals = {str(goal["id"]): goal for goal in _resolve("registry_goals")(registry) if goal.get("id")}
    if goal_ids is None:
        selected = [goal_id for goal_id, goal in goals.items() if not goal.get("source_registry")]
    else:
        missing = [goal_id for goal_id in goal_ids if goal_id not in goals]
        if missing:
            raise ValueError(f"shared registry does not contain: {', '.join(missing)}")
        selected = list(dict.fromkeys(goal_ids))

    results: list[dict[str, Any]] = []
    for goal_id in selected:
        goal = goals[goal_id]
        declared = str(goal.get("source_registry") or "")
        if declared:
            declared_path = Path(declared).expanduser()
            if not declared_path.is_absolute():
                declared_path = registry_path.parent / declared_path
            # `publish_project_route` validates the declared entry and its runtime even
            # when no sync is needed; existence of the file alone is not a valid route.
            goal = {**goal, "source_registry": str(declared_path)}
        target = project if project is not None else Path(str(goal.get("repo") or ""))
        try:
            if not str(target) or not target.expanduser().is_dir():
                raise ValueError(f"{goal_id}: project directory does not exist: {target}")
            published = publish_project_route(
                project=target, goal=goal, runtime_root=runtime_root, dry_run=not execute,
            )
            if published.get("recommended_action"):
                repair_command = publish_goal_route_command(
                    registry_path, runtime_root=runtime_root, goal_id=goal_id, execute=True,
                )
                published["recommended_action"] = f"rerun `{repair_command}`"
            if declared and published.get("action") == "kept-existing":
                published["action"] = "already-routed"
            results.append(published)
        except (OSError, RuntimeError, ValueError) as exc:
            results.append({
                "ok": False, "dry_run": not execute, "goal_id": goal_id,
                "project": str(target) if str(target) else None, "written": False, "error": str(exc),
            })
    routed = [row["goal_id"] for row in results if row.get("ok")]
    return {
        "schema_version": "loopx_goal_route_publication_v0",
        "ok": len(routed) == len(results),
        "dry_run": not execute,
        "registry": str(registry_path),
        "runtime_root": str(runtime_root),
        "selected_goal_ids": selected,
        "routed_goal_ids": routed,
        "unrouted_goal_ids": [row["goal_id"] for row in results if not row.get("ok")],
        "written": any(row.get("written") for row in results),
        "results": results,
    }


def render_goal_route_markdown(payload: Mapping[str, Any]) -> str:
    lines = [
        "# LoopX Goal Routes",
        "",
        *(
            f"- {key}: `{payload.get(key)}`"
            for key in ("ok", "dry_run", "registry", "runtime_root")
        ),
    ]
    if payload.get("error"):
        lines.append(f"- error: {payload.get('error')}")
    rows = payload.get("results") if isinstance(payload.get("results"), list) else []
    if rows:
        lines.extend(
            [
                "",
                "| Goal | Action | Project registry | Written |",
                "|---|---|---|---|",
                *(
                    f"| `{row.get('goal_id')}` | {row.get('action') or 'refused'} "
                    f"| `{row.get('registry') or row.get('project') or row.get('source_registry') or ''}` "
                    f"| {'yes' if row.get('written') else 'no'} |"
                    for row in rows
                    if isinstance(row, Mapping)
                ),
            ],
        )
        refused = [row for row in rows if isinstance(row, Mapping) and row.get("error")]
        if refused:
            lines.extend(["", "## Refused", *(f"- `{row.get('goal_id')}`: {row.get('error')}" for row in refused)])
    elif not payload.get("error"):
        lines.append("- every Goal in this registry declares a source registry")
    return "\n".join(lines)


def render_bootstrap_markdown(payload: dict[str, Any]) -> str:
    execution_profile = (
        payload.get("execution_profile")
        if isinstance(payload.get("execution_profile"), dict)
        else None
    )
    execution_profile_text = _resolve("execution_profile_summary")(execution_profile)
    lines = [
        "# LoopX Bootstrap",
        "",
        f"- ok: `{payload.get('ok')}`",
        f"- dry_run: `{payload.get('dry_run')}`",
        f"- project: `{payload.get('project')}`",
        f"- goal_id: `{payload.get('goal_id')}`",
        f"- registry: `{payload.get('registry')}`",
        f"- state_file: `{payload.get('state_file')}`",
        f"- goal_doc: `{payload.get('goal_doc')}`",
        f"- goal_doc_exists: `{payload.get('goal_doc_exists')}`",
        f"- runtime_root: `{payload.get('runtime_root')}`",
        f"- registry_goal_action: `{payload.get('registry_goal_action')}`",
        f"- state_action: `{payload.get('state_action')}`",
        f"- execution_profile: `{execution_profile_text}`",
        f"- global_sync: `{(payload.get('global_sync') or {}).get('wrote')}`",
    ]
    if error := payload.get("error"):
        lines.extend(["", "## Error", str(error)])
        if diagnostic_code := payload.get("diagnostic_code"):
            lines.append(f"- diagnostic_code: `{diagnostic_code}`")
        if recommended_action := payload.get("recommended_action"):
            lines.append(f"- {recommended_action}")
    lines.extend(["", "## Actions"])
    for action in payload.get("actions") or []:
        lines.append(f"- `{action.get('path')}`: {action.get('action')} ({action.get('goal', '')})")

    force_warning = payload.get("force_bootstrap_warning")
    if isinstance(force_warning, dict):
        lines.extend(
            [
                "",
                "## Force Bootstrap Warning",
                f"- state_file: `{force_warning.get('state_file')}`",
                f"- will_replace_active_state: `{force_warning.get('will_replace_active_state')}`",
                f"- preserve_todos_requested: `{force_warning.get('preserve_todos_requested')}`",
                f"- recommended_scope_migration: {force_warning.get('recommended_scope_migration')}",
                f"- preserve_todos_option: `{force_warning.get('preserve_todos_option')}`",
            ]
        )

    lines.extend(["", "## Next Commands"])
    for command in payload.get("next_commands") or []:
        lines.append(f"- `{command}`")

    if payload.get("install_repair_command"):
        lines.extend(
            [
                "",
                "## Install / Update Hint",
                str(payload.get("install_repair_note") or ""),
                "```bash",
                str(payload.get("install_repair_command")),
                "```",
            ]
        )
    if payload.get("archive_fallback_install_command"):
        lines.extend(
            [
                "",
                "### Archive Fallback",
                "Use this only when an appropriate Python package environment is unavailable.",
                "```bash",
                str(payload.get("archive_fallback_install_command")),
                "```",
            ]
        )

    if payload.get("private_boundary_note"):
        lines.extend(["", "## Boundary Note", str(payload.get("private_boundary_note"))])
    return "\n".join(lines)
