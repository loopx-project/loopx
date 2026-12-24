from __future__ import annotations

import importlib
import json
from pathlib import Path
from typing import Any


_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "registered_agent_ids_for_goal": (".agent_registry", "registered_agent_ids_for_goal"),
    "validate_cli_bin": (".command_invocation", "validate_cli_bin"),
    "default_goal_id": (".control_plane.projects.identity", "default_goal_id"),
    "normalize_todo_claimed_by": (".control_plane.todos.contract", "normalize_todo_claimed_by"),
    "registered_goal_state_file": (".paths", "registered_goal_state_file"),
    "validate_goal_id_path_segment": (".paths", "validate_goal_id_path_segment"),
    "ISSUE_FIX_GOAL_CANDIDATE_DISCOVERY_COMMAND_TEMPLATE": (".capabilities.issue_fix.command_templates", "ISSUE_FIX_GOAL_CANDIDATE_DISCOVERY_COMMAND_TEMPLATE"),
    "build_issue_fix_goal_command_templates": (".capabilities.issue_fix.command_templates", "build_issue_fix_goal_command_templates"),
    "absent_goal_connection": (".control_plane.goals.orphaned_goal_state", "absent_goal_connection"),
    "fence_command_pack": (".control_plane.goals.orphaned_goal_state", "fence_command_pack"),
    "guided_fence": (".control_plane.goals.orphaned_goal_state", "guided_fence"),
    "build_goal_start_contract": (".control_plane.goals.start_contract", "build_goal_start_contract"),
    "build_goal_start_prompt": (".control_plane.goals.start_contract", "build_goal_start_prompt"),
    "existing_runnable_agent_frontier": (".control_plane.goals.start_goal_todo_delta", "existing_runnable_agent_frontier"),
    "start_goal_initial_batch_applicable": (".control_plane.goals.start_goal_todo_delta", "start_goal_initial_batch_applicable"),
    "todo_authoring_steps": (".control_plane.goals.start_goal_todo_delta", "todo_authoring_steps"),
    "GUIDED_START_TURN_RUNTIME_PROFILES": (".control_plane.scheduler.execution_context", "GUIDED_START_TURN_RUNTIME_PROFILES"),
    "agent_type_for_host_surface": (".host_loop_activation", "agent_type_for_host_surface"),
    "build_host_loop_activation_packet": (".host_loop_activation", "build_host_loop_activation_packet"),
    "scheduler_command_binding_for_agent_type": (".host_loop_activation", "scheduler_command_binding_for_agent_type"),
    "load_registry": (".history", "load_registry"),
    "CANONICAL_SLASH_COMMAND": (".presentation.renderers.start_goal_markdown", "CANONICAL_SLASH_COMMAND"),
    "render_loopx_bootstrap_command_pack_markdown": (".presentation.renderers.start_goal_markdown", "render_loopx_bootstrap_command_pack_markdown"),
    "render_loopx_bootstrap_command_pack_message": (".presentation.renderers.start_goal_markdown", "render_loopx_bootstrap_command_pack_message"),
    "render_start_goal_guided_markdown": (".presentation.renderers.start_goal_markdown", "render_start_goal_guided_markdown"),
    "resolve_canonical_project_alias": (".project_alias", "resolve_canonical_project_alias"),
    "DEFAULT_HANDOFF_ADAPTER_KIND": (".project_prompt", "DEFAULT_HANDOFF_ADAPTER_KIND"),
    "DEFAULT_HANDOFF_ADAPTER_STATUS": (".project_prompt", "DEFAULT_HANDOFF_ADAPTER_STATUS"),
    "render_available_capability_args": (".project_prompt", "render_available_capability_args"),
    "render_cli_command_prefix": (".project_prompt", "render_cli_command_prefix"),
    "render_goal_start_bootstrap_command": (".project_prompt", "render_goal_start_bootstrap_command"),
    "render_optional_cli_arg": (".project_prompt", "render_optional_cli_arg"),
    "render_quota_guard_command": (".project_prompt", "render_quota_guard_command"),
    "render_refresh_state_command": (".project_prompt", "render_refresh_state_command"),
    "shell_arg_for_host": (".project_prompt", "shell_arg_for_host"),
    "global_registry_path": (".paths", "global_registry_path"),
    "resolve_runtime_root": (".paths", "resolve_runtime_root"),
    "registry_goals": (".registry", "registry_goals"),
    "resolve_state_file": (".registry", "resolve_state_file"),
    "build_slash_command_catalog": (".slash_commands", "build_slash_command_catalog"),
    "normalize_thread_id": (".thread_agent_binding", "normalize_thread_id"),
    "resolve_thread_agent_binding": (".thread_agent_binding", "resolve_thread_agent_binding"),
}


def _lazy(name: str) -> object:
    if name in globals():
        return globals()[name]
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise KeyError(name)
    module_name, attr_name = target
    module = importlib.import_module(module_name, __package__)
    return getattr(module, attr_name)


def __getattr__(name: str) -> object:
    if name in _LAZY_EXPORTS:
        return _lazy(name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def shell_arg_for_host(*args: object, **kwargs: object) -> str:
    from .project_prompt import shell_arg_for_host as _shell_arg_for_host

    return _shell_arg_for_host(*args, **kwargs)


def render_cli_command_prefix(*args: object, **kwargs: object) -> str:
    from .project_prompt import render_cli_command_prefix as _render_cli_command_prefix

    return _render_cli_command_prefix(*args, **kwargs)

SCHEMA_VERSION = "loopx_bootstrap_command_pack_v0"
GUIDED_START_SCHEMA_VERSION = "loopx_start_goal_guided_v0"
PACKET_SUMMARY_SCHEMA_VERSION = "loopx_start_goal_packet_summary_v0"
PACKET_MEASUREMENT_SCHEMA_VERSION = "loopx_packet_duplication_measurement_v0"
GUIDED_COMMAND_PACK_PROJECTION_SCHEMA_VERSION = (
    "loopx_guided_command_pack_projection_v0"
)
HOST_SURFACE_SELECTION_SCHEMA_VERSION = "loopx_host_surface_selection_gate_v0"
GOAL_CAPABILITY_ROUTE_SCHEMA_VERSION = "loopx_goal_capability_route_v0"
START_GOAL_CAPABILITY_ROUTES = ("issue-fix",)
START_GOAL_HOST_SURFACES = (
    "codex-app",
    "trae_app",
    "codex-app-ssh",
    "codex-ide-plugin",
    "codex-cli-tui",
    "claude-code",
    "opencode",
    "opencode2",
    "traex-cli",
    "pi",
    "gemini-cli",
    "cursor-agent",
    "zcode",
    "agy",
    "antigravity-app",
    "kiro-cli",
    "deepseek-harness",
    "deepseek-harness-native",
    "shell",
    "other-agent",
)
DEFAULT_HOST_SURFACE_SELECTION_CHOICES = (
    "codex-app",
    "trae_app",
    "codex-app-ssh",
    "codex-cli-tui",
    "claude-code",
    "shell",
    "other-agent",
)


def _iter_string_leaves(
    value: Any, path: tuple[str, ...] = ()
) -> list[tuple[tuple[str, ...], str]]:
    leaves: list[tuple[tuple[str, ...], str]] = []
    if isinstance(value, dict):
        for key, child in value.items():
            if key == "packet_summary":
                continue
            leaves.extend(_iter_string_leaves(child, (*path, str(key))))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            leaves.extend(_iter_string_leaves(child, (*path, str(index))))
    elif isinstance(value, str):
        leaves.append((path, value))
    return leaves


def _without_packet_summary(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _without_packet_summary(child)
            for key, child in value.items()
            if key != "packet_summary"
        }
    if isinstance(value, list):
        return [_without_packet_summary(child) for child in value]
    return value


def _is_command_value(path: tuple[str, ...]) -> bool:
    if not path:
        return False
    leaf = path[-1]
    return (
        (len(path) >= 2 and path[-2] == "commands")
        or leaf in {"command", "command_template", "prompt", "canonical_cli_command"}
        or leaf.endswith(("_command", "_prompt", "_command_if_needed"))
    )


def _measure_packet_duplication(
    payload: dict[str, Any], *, objective: str | None
) -> dict[str, Any]:
    compatibility_payload = _without_packet_summary(payload)
    leaves = _iter_string_leaves(compatibility_payload)
    objective_occurrences = 0
    objective_field_count = 0
    if objective:
        for _, value in leaves:
            count = value.count(objective)
            if count:
                objective_occurrences += count
                objective_field_count += 1

    command_values: list[str] = []
    for path, value in leaves:
        if not value or not _is_command_value(path):
            continue
        command_values.append(value)
    unique_command_count = len(set(command_values))

    compatibility_json = json.dumps(
        compatibility_payload,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    return {
        "schema_version": PACKET_MEASUREMENT_SCHEMA_VERSION,
        "measurement_scope": "compatibility_projection_without_packet_summary",
        "serialized_bytes": len(compatibility_json.encode("utf-8")),
        "objective_content": {
            "substring_occurrences": objective_occurrences,
            "containing_field_count": objective_field_count,
            "duplicate_occurrences": max(0, objective_occurrences - 1),
        },
        "command_content": {
            "candidate_occurrences": len(command_values),
            "unique_values": unique_command_count,
            "duplicate_occurrences": len(command_values) - unique_command_count,
        },
    }


def _build_packet_summary(
    payload: dict[str, Any],
    *,
    packet_kind: str,
    detail_refs: dict[str, str],
    legacy_fields_retained: bool = True,
    compact_projection_default: bool = False,
) -> dict[str, Any]:
    next_step = payload.get("recommended_next_step")
    next_step = next_step if isinstance(next_step, dict) else {}
    return {
        "schema_version": PACKET_SUMMARY_SCHEMA_VERSION,
        "packet_kind": packet_kind,
        "goal_id": payload.get("goal_id"),
        "objective": payload.get("goal_text"),
        "next_step_kind": next_step.get("kind"),
        "detail_refs": {
            name: {
                "schema_version": "loopx_packet_json_pointer_ref_v0",
                "json_pointer": pointer,
            }
            for name, pointer in detail_refs.items()
        },
        "compatibility": {
            "legacy_fields_retained": legacy_fields_retained,
            "compact_projection_default": compact_projection_default,
            "removal_gate": "explicit_host_shadow_parity",
        },
        "duplication_measurement": _measure_packet_duplication(
            payload,
            objective=str(payload.get("goal_text"))
            if payload.get("goal_text")
            else None,
        ),
    }


_SLASH_FORMS = (
    {"form": "/loopx", "mode": "inspect_or_connect_preview"},
    {"form": "/loopx <goal text>", "mode": "goal_plan_write_and_activate"},
)
_PRESERVE_TODOS_POLICY = {
    "force_bootstrap_default": "forbidden_in_guided_flow",
    "before_destructive_reconnect": "run backup-state and stop for an explicit preserve-todos confirmation",
    "preferred_scope_change": "use configure-goal incremental updates instead of force bootstrap when state already exists",
}


def _slash_forms() -> list[dict[str, str]]:
    return [dict(form) for form in _SLASH_FORMS]


def _guided_safety_contract(
    *,
    mutation_commands_are_previewed: bool,
    orphaned_goal_state_blocks_continuation: bool | None = None,
) -> dict[str, bool]:
    contract = {
        "writes_registry": False,
        "writes_state_file": False,
        "creates_heartbeat": False,
        "spends_quota": False,
        "mutation_commands_are_previewed": mutation_commands_are_previewed,
        "force_bootstrap_allowed": False,
    }
    if orphaned_goal_state_blocks_continuation is not None:
        contract["orphaned_goal_state_blocks_continuation"] = (
            orphaned_goal_state_blocks_continuation
        )
    return contract


def _start_goal_common_tail(
    *,
    agent_id: str | None,
    thread_id: str | None,
    new_peer: bool,
    host_surface: str | None,
    available_capabilities: list[str] | None,
    fine_grained: bool,
    capability_route: str | None,
    goal_text: str | None,
    display_name: str | None = None,
    include_command_pack_detail: bool = False,
) -> str:
    return (
        (f" --agent-id {shell_arg_for_host(agent_id)}" if agent_id else "")
        + (f" --thread-id {shell_arg_for_host(thread_id)}" if thread_id else "")
        + (" --new-peer" if new_peer else "")
        + (f" --host-surface {shell_arg_for_host(host_surface)}" if host_surface else "")
        + _lazy("render_available_capability_args")(available_capabilities)
        + (" --fine-grained" if fine_grained else "")
        + (f" --capability-route {shell_arg_for_host(capability_route)}" if capability_route else "")
        + (f" --goal-text {shell_arg_for_host(goal_text)}" if goal_text else "")
        + _lazy("render_optional_cli_arg")("--display-name", display_name)
        + (" --include-command-pack-detail" if include_command_pack_detail else "")
    )


def _start_goal_command(
    *,
    project: str,
    goal_id: str | None,
    agent_id: str | None,
    thread_id: str | None,
    new_peer: bool,
    cli_bin: str,
    runtime_root: str | None = None,
    host_surface: str | None,
    goal_text: str,
    available_capabilities: list[str] | None,
    capability_route: str | None,
    fine_grained: bool,
    include_command_pack_detail: bool = False,
    display_name: str | None = None,
    include_format_json: bool = True,
) -> str:
    return (
        f"{render_cli_command_prefix(cli_bin=cli_bin, runtime_root=runtime_root)} "
        + ("--format json " if include_format_json else "")
        + f"start-goal --guided --project {shell_arg_for_host(project)}"
        + (f" --goal-id {shell_arg_for_host(goal_id)}" if goal_id else "")
        + _start_goal_common_tail(
            agent_id=agent_id,
            thread_id=thread_id,
            new_peer=new_peer,
            host_surface=host_surface,
            available_capabilities=available_capabilities,
            fine_grained=fine_grained,
            capability_route=capability_route,
            goal_text=goal_text,
            display_name=display_name,
            include_command_pack_detail=include_command_pack_detail,
        )
    )


def _guided_command_pack_projection(
    command_pack: dict[str, Any],
    *,
    detail_command: str,
) -> dict[str, Any]:
    """Keep the guided hot path actionable without nesting the full host packet."""

    connection = command_pack.get("project_connection")
    registry_path = connection.get("registry") if isinstance(connection, dict) else None

    projection: dict[str, Any] = {
        "ok": command_pack.get("ok"),
        "schema_version": command_pack.get("schema_version"),
        "projection_schema_version": GUIDED_COMMAND_PACK_PROJECTION_SCHEMA_VERSION,
        "projection_mode": "guided_start_compatibility",
        "read_only": command_pack.get("read_only"),
        "project": command_pack.get("project"),
        "registry_path": registry_path,
        "goal_id": command_pack.get("goal_id"),
        "agent_id": command_pack.get("agent_id"),
        "host_surface": command_pack.get("host_surface"),
        "canonical_cli_command": command_pack.get("canonical_cli_command"),
        "goal_start_contract": command_pack.get("goal_start_contract"),
        "commands": command_pack.get("commands"),
        "host_loop_activation": command_pack.get("host_loop_activation"),
        "safety_contract": command_pack.get("safety_contract"),
        "detail_command": detail_command,
    }
    projection["packet_summary"] = _build_packet_summary(
        projection,
        packet_kind="bootstrap_command_pack_projection",
        detail_refs={
            "goal_start_contract": "#/goal_start_contract",
            "commands": "#/commands",
            "host_loop_activation": "#/host_loop_activation",
            "safety_contract": "#/safety_contract",
            "full_command_pack": "#/detail_command",
        },
        legacy_fields_retained=False,
        compact_projection_default=True,
    )
    return projection


def build_start_goal_host_surface_selection_packet(
    *,
    project: Path,
    goal_id: str | None,
    agent_id: str | None,
    cli_bin: str,
    goal_text: str,
    thread_id: str | None = None,
    new_peer: bool = False,
    available_capabilities: list[str] | None = None,
    capability_route: str | None = None,
    fine_grained: bool = False,
    include_command_pack_detail: bool = False,
    display_name: str | None = None,
    runtime_root_arg: str | None = None,
) -> dict[str, Any]:
    """Fail closed when the caller has not identified the current Codex host."""

    goal_id, agent_id, cli_bin = validate_optional_bootstrap_inputs(
        goal_id=goal_id,
        agent_id=agent_id,
        cli_bin=cli_bin,
    )
    _require_goal_capability_route(capability_route)
    resolved_project = str(_resolve_project(project))
    registry_path = Path(resolved_project) / ".loopx" / "registry.json"
    registry_payload, _registry_error = _read_registry(registry_path)
    command_runtime_root, _ = _runtime_roots(
        registry_payload,
        registry_path=registry_path,
        runtime_root_arg=runtime_root_arg,
    )
    normalized_goal_text = " ".join(goal_text.split())
    host_descriptions = {
        "codex-app": "Codex desktop app with heartbeat automation support",
        "trae_app": "Trae desktop app with heartbeat automation support",
        "codex-app-ssh": "Codex desktop app over SSH with visible /goal support",
        "codex-ide-plugin": "Codex IDE plugin; activate its visible goal mode",
        "codex-cli-tui": "terminal Codex TUI with visible /goal support",
        "claude-code": "Claude Code with native /loop",
        "opencode": "OpenCode LoopX goal bridge",
        "opencode2": "OpenCode 2 session driven by the LoopX goal worker",
        "traex-cli": "terminal TraeX TUI with visible /goal support (needs [features] goals = true)",
        "pi": "Pi LoopX goal extension",
        "gemini-cli": "Gemini CLI driving its own loop through the LoopX skill facade",
        "cursor-agent": "cursor-agent driving its own loop through the LoopX skill facade and MCP server",
        "zcode": "ZCode loop via the LoopX skill facade",
        "agy": "agy CLI loop (/goal + schedule wakes)",
        "antigravity-app": "Antigravity App (schedule + sidecar)",
        "kiro-cli": "Kiro CLI loop via the LoopX skill facade; native /goal iteration budget",
        "deepseek-harness": "DeepSeek Harness automation loop through loopx.hosts.dsh (compat: scripts/dsh_turn_host_adapter.py)",
        "deepseek-harness-native": "DeepSeek Harness same-session LoopX skill and plugin driver",
        "shell": "manual shell or an explicitly configured external scheduler",
        "other-agent": "custom agent host using the returned activation contract",
    }

    all_choices: list[dict[str, Any]] = [
        {
            "host_surface": host_surface,
            "description": host_descriptions[host_surface],
            "rerun_command": _start_goal_command(
                project=resolved_project,
                goal_id=goal_id,
                agent_id=agent_id,
                thread_id=thread_id,
                new_peer=new_peer,
                cli_bin=cli_bin,
                runtime_root=command_runtime_root,
                host_surface=host_surface,
                goal_text=normalized_goal_text,
                available_capabilities=available_capabilities,
                capability_route=capability_route,
                fine_grained=fine_grained,
                include_command_pack_detail=include_command_pack_detail,
                display_name=display_name,
                include_format_json=False,
            ),
        }
        for host_surface in START_GOAL_HOST_SURFACES
    ]
    default_host_surfaces = set(DEFAULT_HOST_SURFACE_SELECTION_CHOICES)
    choices = (
        all_choices
        if include_command_pack_detail
        else [
            choice
            for choice in all_choices
            if choice["host_surface"] in default_host_surfaces
        ]
    )
    reason = (
        "LoopX needs to know where this agent is running before it can start a durable goal."
    )
    detail = _start_goal_command(
        project=resolved_project,
        goal_id=goal_id,
        agent_id=agent_id,
        thread_id=thread_id,
        new_peer=new_peer,
        cli_bin=cli_bin,
        runtime_root=command_runtime_root,
        host_surface=None,
        goal_text=normalized_goal_text,
        available_capabilities=available_capabilities,
        capability_route=capability_route,
        fine_grained=fine_grained,
        include_command_pack_detail=True,
        display_name=display_name,
        include_format_json=False,
    )
    gate = {
        "schema_version": HOST_SURFACE_SELECTION_SCHEMA_VERSION,
        "state": "selection_required",
        "action_required": True,
        "reason": reason,
        "required_cli_arg": "--host-surface <exact-host-surface>",
        "choices": choices,
        "choice_projection": "complete" if include_command_pack_detail else "compact",
        "all_host_surfaces": list(START_GOAL_HOST_SURFACES),
        "omitted_choice_count": 0
        if include_command_pack_detail
        else len(START_GOAL_HOST_SURFACES) - len(choices),
        "full_choices_detail_command": None if include_command_pack_detail else detail,
    }
    transaction = {
        "schema_version": GUIDED_START_SCHEMA_VERSION,
        "mode": "dry_run_preview",
        "writes_now": False,
        "spends_quota_now": False,
        "goal_text": normalized_goal_text,
        "display_name": display_name,
        "blocked_by": "host_surface_selection",
        "host_surface_selection_gate": gate,
        "ordered_steps": [
            {
                "id": "select_host_surface",
                "kind": "host_surface_selection_gate",
                "choices": choices,
                "purpose": "select the current host before planning, mutation, or loop activation",
                "full_choices_detail_command": None
                if include_command_pack_detail
                else detail,
            }
        ],
        "idempotency_policy": {"safe_to_rerun_preview": True},
        "preserve_todos_policy": {
            **_PRESERVE_TODOS_POLICY,
            "before_destructive_reconnect": "select a host before any mutation",
            "preferred_scope_change": "select a host before any mutation",
        },
    }
    payload: dict[str, Any] = {
        "ok": True,
        "schema_version": GUIDED_START_SCHEMA_VERSION,
        "read_only": True,
        "guided": True,
        "project": resolved_project,
        "goal_id": goal_id,
        "agent_id": agent_id,
        "thread_id": _lazy("normalize_thread_id")(thread_id),
        "new_peer": new_peer,
        "host_surface": None,
        "goal_text": normalized_goal_text,
        "display_name": display_name,
        "host_surface_selection_gate": gate,
        "recommended_next_step": {
            "kind": "select_host_surface",
            "requires_user_confirmation": False,
            "requires_host_surface_selection": True,
            "summary": reason,
        },
        "guided_transaction": transaction,
        "command_pack_detail_included": include_command_pack_detail,
        "safety_contract": _guided_safety_contract(mutation_commands_are_previewed=False),
    }
    payload["message"] = _lazy("render_start_goal_guided_markdown")(payload)
    payload["packet_summary"] = _build_packet_summary(
        payload,
        packet_kind="guided_start_host_surface_selection",
        detail_refs={
            "host_surface_selection_gate": "#/host_surface_selection_gate",
            "guided_transaction": "#/guided_transaction",
            "safety_contract": "#/safety_contract",
            "compatibility_message": "#/message",
        },
        compact_projection_default=not include_command_pack_detail,
    )
    return payload


def _resolve_project(project: Path) -> Path:
    project = project.expanduser()
    try:
        return project.resolve()
    except OSError:
        return project.absolute()


def _read_registry(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    if not path.is_file():
        return None, None
    try:
        payload = _lazy("load_registry")(path)
    except (OSError, ValueError) as exc:
        return None, str(exc)
    return payload, None


def resolve_bootstrap_activation_registry(
    agent_type: str, registry_path: Path, *, connected: bool, runtime_root_override: str | None,
) -> str | None:
    """Carry the selected project into activation from an explicit App runtime."""
    if agent_type == "antigravity-app" or (
        agent_type == "codex-app" and connected and runtime_root_override is not None
    ):
        return str(registry_path)
    return None


def _runtime_roots(
    registry: dict[str, Any] | None,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
) -> tuple[str | None, str | None]:
    if runtime_root_arg:
        resolved = str(
            _lazy("resolve_runtime_root")(
                registry or {},
                override=runtime_root_arg,
                registry_path=registry_path,
            )
        )
        return resolved, resolved
    if not isinstance(registry, dict) or not registry.get("common_runtime_root"):
        return None, None
    return None, str(_lazy("resolve_runtime_root")(registry, registry_path=registry_path))


def _select_goal(goals: list[dict[str, Any]], goal_id: str | None) -> tuple[str, dict[str, Any] | None]:
    if goal_id:
        for goal in goals:
            if goal.get("id") == goal_id:
                return goal_id, goal
        return goal_id, None
    if goals:
        first_goal_id = str(goals[0].get("id"))
        return first_goal_id, goals[0]
    return "", None


_BootstrapConnectionSnapshot = tuple[dict[str, object], dict[str, object] | None]


def _declared_project_runtime(registry_path: Path) -> str | None:
    if (registry_path.parent.name, registry_path.name) != (".loopx", "registry.json"):
        return None
    registry, _ = _read_registry(registry_path)
    if registry and registry.get("common_runtime_root"):
        return str(_lazy("resolve_runtime_root")(registry, registry_path=registry_path))
    return None


def resolve_bootstrap_project_route(
    project: Path,
    *,
    goal_id: str | None,
    runtime_root_arg: str | None,
    explicit_project_registry: Path | None = None,
    resolve_linked_worktree_alias: bool = True,
    connection_snapshot: _BootstrapConnectionSnapshot | None = None,
) -> tuple[str | None, _BootstrapConnectionSnapshot]:
    """Resolve the connection and the runtime carried into emitted host commands."""
    runtime_root = None
    if runtime_root_arg:
        registry_path = _resolve_project(project) / ".loopx" / "registry.json"
        runtime_root = str(_lazy("resolve_runtime_root")({}, runtime_root_arg, registry_path=registry_path))
    if connection_snapshot is not None:
        return runtime_root, connection_snapshot

    if runtime_root is None and explicit_project_registry is not None:
        registry_path = explicit_project_registry.resolve()
        declared_runtime = _declared_project_runtime(registry_path)
        if declared_runtime is not None:
            snapshot = _inspect_bootstrap_connection(
                project, goal_id=goal_id, runtime_root=declared_runtime,
                resolve_linked_worktree_alias=resolve_linked_worktree_alias,
            )
            connection, _ = snapshot
            if (
                connection["connection_state"] == "connected"
                and Path(str(connection["registry"])).resolve() == registry_path
            ):
                return declared_runtime, snapshot

    return runtime_root, _inspect_bootstrap_connection(
        project, goal_id=goal_id, runtime_root=runtime_root,
        resolve_linked_worktree_alias=resolve_linked_worktree_alias,
    )


def inspect_bootstrap_connection(
    project: Path,
    *,
    goal_id: str | None = None,
    resolve_linked_worktree_alias: bool = True,
    runtime_root: str | None = None,
) -> dict[str, Any]:
    """Inspect either the canonical project route or the caller's exact route."""
    return _inspect_bootstrap_connection(
        project, goal_id=goal_id, resolve_linked_worktree_alias=resolve_linked_worktree_alias,
        runtime_root=runtime_root,
    )[0]


def _inspect_bootstrap_connection(
    project: Path,
    *,
    goal_id: str | None,
    resolve_linked_worktree_alias: bool,
    runtime_root: str | None = None,
) -> _BootstrapConnectionSnapshot:
    """Capture the connection and the registry used to build it together."""
    input_project = _resolve_project(project)
    input_registry = input_project / ".loopx" / "registry.json"
    alias = (
        _lazy("resolve_canonical_project_alias")(
            input_project,
            goal_id=goal_id,
            global_registry=_lazy("global_registry_path")(Path(runtime_root)) if runtime_root else None,
            # A nested project with its own registry keeps its route. A
            # directory without one can still discover its enclosing checkout.
            require_worktree_root=input_registry.is_file(),
        )
        if resolve_linked_worktree_alias
        else {
            "applied": False,
            "kind": "exact_project_route",
            "input_project": str(input_project),
            "reason": "the caller requires the explicitly requested project route",
        }
    )
    resolved_project = (
        _resolve_project(Path(str(alias.get("canonical_project"))))
        if alias.get("applied") and alias.get("canonical_project")
        else input_project
    )
    registry_path = resolved_project / ".loopx" / "registry.json"
    registry_exists = registry_path.exists()
    registry, registry_error = _read_registry(registry_path) if registry_exists else (None, None)
    inferred_goal_id = goal_id or _lazy("default_goal_id")(resolved_project)
    state_file = _lazy("registered_goal_state_file")(resolved_project, inferred_goal_id, registry)
    base_connection = {
        "input_project": str(input_project),
        "project": str(resolved_project),
        "canonical_project_alias": alias,
        "registry": str(registry_path),
    }

    def shared_registry_path() -> Path:
        return _lazy("global_registry_path")(_lazy("resolve_runtime_root")(
            registry or {}, override=runtime_root, registry_path=registry_path,
        ))

    if registry_error:
        return _lazy("absent_goal_connection")(
            base_connection=base_connection,
            shared_registry=shared_registry_path(),
            goal_id=inferred_goal_id,
            state_file=state_file,
            registry_exists=registry_exists,
            absence_connection="registry_invalid",
            absence_reason=registry_error,
        ), registry

    if not registry:
        return _lazy("absent_goal_connection")(
            base_connection=base_connection,
            shared_registry=shared_registry_path(),
            goal_id=inferred_goal_id,
            state_file=state_file,
            registry_exists=False,
            absence_connection="not_connected",
            absence_reason="project-local .loopx/registry.json is missing",
        ), registry

    goals = _lazy("registry_goals")(registry)
    selected_goal_id, selected_goal = _select_goal(goals, goal_id)
    resolved_goal_id = selected_goal_id or inferred_goal_id
    fallback_state_file = _lazy("registered_goal_state_file")(resolved_project, resolved_goal_id, registry)
    goal_state_file = (
        _lazy("resolve_state_file")(resolved_project, str(selected_goal.get("state_file")))
        if selected_goal and selected_goal.get("state_file")
        else None
    )
    state_file = goal_state_file or fallback_state_file

    if selected_goal is None:
        return _lazy("absent_goal_connection")(
            base_connection=base_connection,
            shared_registry=shared_registry_path(),
            goal_id=resolved_goal_id,
            state_file=state_file,
            registry_exists=True,
            absence_connection="registry_without_goal",
            absence_reason="registry exists but no matching goal entry was found",
            known_goal_ids=[str(goal.get("id")) for goal in goals],
        ), registry

    if not selected_goal.get("state_file"):
        return {
            **base_connection,
            "registry_exists": True,
            "goal_id": resolved_goal_id,
            "goal_found": True,
            "state_file": str(state_file),
            "state_file_exists": state_file.exists(),
            "connection_state": "registry_goal_missing_state_file",
            "mutation_confirmation_required": True,
            "reason": "goal entry does not declare state_file",
        }, registry

    if not state_file.exists():
        return {
            **base_connection,
            "registry_exists": True,
            "goal_id": resolved_goal_id,
            "goal_found": True,
            "state_file": str(state_file),
            "state_file_exists": False,
            "connection_state": "state_file_missing",
            "mutation_confirmation_required": True,
            "reason": "registry goal points at a state_file that is missing",
        }, registry

    return {
        **base_connection,
        "registry_exists": True,
        "goal_id": resolved_goal_id,
        "goal_found": True,
        "state_file": str(state_file),
        "state_file_exists": True,
        "connection_state": "connected",
        "mutation_confirmation_required": False,
        "reason": "registry goal and active state_file are present",
    }, registry


def _bootstrap_command(
    *,
    project: str,
    goal_id: str,
    cli_bin: str,
    runtime_root: str | None,
    dry_run: bool,
    fine_grained: bool = False,
) -> str:
    adapter_kind = _lazy("DEFAULT_HANDOFF_ADAPTER_KIND")
    adapter_status = _lazy("DEFAULT_HANDOFF_ADAPTER_STATUS")
    command = (
        f"{render_cli_command_prefix(cli_bin=cli_bin, runtime_root=runtime_root)}"
        " bootstrap"
        " --project ."
        f" --goal-id {shell_arg_for_host(goal_id)}"
        f" --adapter-kind {shell_arg_for_host(adapter_kind)}"
        f" --adapter-status {shell_arg_for_host(adapter_status)}"
    )
    if fine_grained:
        command += " --fine-grained"
    if dry_run:
        command += " --dry-run"
    return "\n".join([f"cd {shell_arg_for_host(project)}", command])


def _project_command(project: str, command: str) -> str:
    return "\n".join([f"cd {shell_arg_for_host(project)}", command])


class GoalCapabilityUnavailable(ValueError):
    """The caller selected a workflow missing from this installation."""


def _require_goal_capability_route(capability_route: str | None) -> None:
    if capability_route is None:
        return
    if capability_route not in START_GOAL_CAPABILITY_ROUTES:
        raise ValueError(
            "unsupported --capability-route; expected one of: "
            + ", ".join(START_GOAL_CAPABILITY_ROUTES)
        )
    from .capabilities.issue_fix.catalog_entry import ISSUE_FIX_INSTALL_HINT, issue_fix_workflow_installed

    if not issue_fix_workflow_installed():
        raise GoalCapabilityUnavailable(ISSUE_FIX_INSTALL_HINT)


def _selected_goal_capability_route(
    capability_route: str | None,
) -> dict[str, Any] | None:
    if capability_route is None:
        return None
    _require_goal_capability_route(capability_route)
    from .capabilities.issue_fix.candidate_preflight import candidate_preflight_input_contract

    return {
        "schema_version": GOAL_CAPABILITY_ROUTE_SCHEMA_VERSION,
        "capability_id": "issue-fix",
        "selection_source": "explicit_capability_route",
        "selection_reason_code": "capability_route_enabled",
        "entry_command_key": "issue_fix_workflow_plan_template",
        "admission_command_key": "issue_fix_feasibility_template",
        "candidate_authority": "public_open_tracker_issue",
        "authority_refresh_required": "current issue body and latest comments",
        "candidate_preflight": candidate_preflight_input_contract(),
        "implementation_admission": {
            "status": "qualification_required",
            "state_owner": "issue_fix",
            "route_scope": "start_goal_bootstrap_only",
            "candidate_receipt_stream": "candidate-preflight",
            "feasibility_required_for_route": "proceed",
            "durable_execution_binding": {
                "schema_version": "capability_execution_binding_v0",
                "capability_id": "issue-fix",
                "todo_binding_ref_field": "capability_binding_ref",
                "authority_source": "admission_result.capability_execution_binding",
                "authority_stream": "feasibility",
                "authority_packet_schema_version": "issue_fix_feasibility_v0",
                "bound_todo_fields": ["action_kind", "target_key"],
                "legacy_unbound_todo_fallback": {
                    "authority": "current_feasibility_row",
                    "match": "exact_action_kind_and_target_key",
                    "prefix_match_allowed": False,
                },
            },
        },
        "activation_condition": (
            "after selecting a public issue candidate and before substantive "
            "implementation"
        ),
    }



def _goal_issue_fix_commands(
    *, capability_route: str | None, cli_bin: str, goal_id: str, agent_id: str = "<agent-id>",
) -> dict[str, str]:
    from .python_install_owner import monolithic_cli_available

    if capability_route is None and not monolithic_cli_available():
        return {}
    return _lazy("build_issue_fix_goal_command_templates")(cli_bin=cli_bin, goal_id=goal_id, agent_id=agent_id)


class BootstrapInputValidationError(ValueError):
    """Raised when starter bootstrap selector or cli_bin arguments fail validation."""


def validate_optional_bootstrap_inputs(
    *,
    goal_id: str | None,
    agent_id: str | None,
    cli_bin: str,
) -> tuple[str | None, str | None, str]:
    """Validate optional goal/agent selectors and cli_bin before command rendering."""
    normalized_goal_id: str | None = None
    if goal_id is not None:
        if any(ord(char) < 32 for char in goal_id):
            raise BootstrapInputValidationError(
                "goal id must not include control characters"
            )
        try:
            normalized_goal_id = _lazy("validate_goal_id_path_segment")(goal_id)
        except ValueError as exc:
            raise BootstrapInputValidationError(str(exc)) from exc
    normalized_agent_id: str | None = None
    if agent_id is not None:
        normalized_agent_id = _lazy("normalize_todo_claimed_by")(agent_id)
        if normalized_agent_id is None:
            raise BootstrapInputValidationError("agent_id must be a valid LoopX agent id")
    try:
        validated_cli_bin = _lazy("validate_cli_bin")(cli_bin)
    except ValueError as exc:
        raise BootstrapInputValidationError(str(exc)) from exc
    return normalized_goal_id, normalized_agent_id, validated_cli_bin


def build_loopx_bootstrap_command_pack(
    *,
    project: Path,
    goal_id: str | None,
    agent_id: str | None,
    cli_bin: str,
    host_surface: str,
    goal_text: str | None = None,
    thread_id: str | None = None,
    new_peer: bool = False,
    available_capabilities: list[str] | None = None,
    capability_route: str | None = None,
    fine_grained: bool = False,
    resolve_linked_worktree_alias: bool = True,
    display_name: str | None = None,
    runtime_root_arg: str | None = None,
    explicit_project_registry: Path | None = None,
    _connection_snapshot: _BootstrapConnectionSnapshot | None = None,
) -> dict[str, Any]:
    goal_id, agent_id, cli_bin = validate_optional_bootstrap_inputs(
        goal_id=goal_id,
        agent_id=agent_id,
        cli_bin=cli_bin,
    )
    agent_type = _lazy("agent_type_for_host_surface")(host_surface)
    runtime_root_override, (inspection, registry_payload) = resolve_bootstrap_project_route(
        project, goal_id=goal_id, runtime_root_arg=runtime_root_arg,
        explicit_project_registry=explicit_project_registry if agent_type == "codex-app" else None,
        resolve_linked_worktree_alias=resolve_linked_worktree_alias,
        connection_snapshot=_connection_snapshot,
    )
    resolved_project = str(inspection["project"])
    resolved_goal_id = str(inspection["goal_id"])
    connected = inspection.get("connection_state") == "connected"
    mutation_confirmation_required = bool(inspection.get("mutation_confirmation_required"))
    normalized_goal_text = " ".join(goal_text.split()) if goal_text else None
    normalized_thread_id = _lazy("normalize_thread_id")(thread_id)
    explicit_goal_start = bool(normalized_goal_text)
    selected_capability_route = _selected_goal_capability_route(capability_route)
    issue_fix_hint_commands = _goal_issue_fix_commands(
        capability_route=capability_route, cli_bin=cli_bin, goal_id="<goal-id>",
    )
    registry_path = Path(str(inspection["registry"]))
    registry_goal = next(
        (
            goal
            for goal in _lazy("registry_goals")(registry_payload or {})
            if str(goal.get("id")) == resolved_goal_id
        ),
        None,
    )
    registered_agents = _lazy("registered_agent_ids_for_goal")(registry_goal)
    command_runtime_root, identity_runtime_root = _runtime_roots(
        registry_payload,
        registry_path=registry_path,
        runtime_root_arg=runtime_root_override,
    )
    activation_registry = resolve_bootstrap_activation_registry(
        agent_type, registry_path, connected=connected, runtime_root_override=runtime_root_override,
    )
    thread_binding = _lazy("resolve_thread_agent_binding")(
        registry_goal,
        host_surface=host_surface,
        thread_id=normalized_thread_id,
    )
    has_registered_agents = bool(registered_agents)
    binding_missing = thread_binding.get("status") == "missing"
    stable_unbound_thread = bool(normalized_thread_id and binding_missing)
    thread_binding["selection_required"] = bool(
        explicit_goal_start
        and not new_peer
        and has_registered_agents
        and (not normalized_thread_id or binding_missing)
    )
    effective_agent_id = agent_id
    if not effective_agent_id and thread_binding.get("status") == "bound":
        effective_agent_id = str(thread_binding.get("agent_id"))

    fresh_agent_default = bool(
        explicit_goal_start
        and (new_peer or not has_registered_agents or stable_unbound_thread)
    )

    bootstrap_preview_command = _bootstrap_command(
        project=resolved_project,
        goal_id=resolved_goal_id,
        cli_bin=cli_bin,
        runtime_root=command_runtime_root,
        dry_run=True,
        fine_grained=fine_grained,
    )
    bootstrap_after_confirmation_command = _bootstrap_command(
        project=resolved_project,
        goal_id=resolved_goal_id,
        cli_bin=cli_bin,
        runtime_root=command_runtime_root,
        dry_run=False,
        fine_grained=fine_grained,
    )
    host_loop_activation = _lazy("build_host_loop_activation_packet")(
        agent_type=agent_type,
        goal_id=resolved_goal_id,
        cli_bin=cli_bin,
        runtime_root=command_runtime_root,
        registry=activation_registry,
        identity_runtime_root=identity_runtime_root,
        agent_id=effective_agent_id,
        registered_agents=registered_agents,
        available_capabilities=available_capabilities,
        fresh_agent_default=fresh_agent_default,
        thread_binding=thread_binding,
        resolve_local_executable=True,
    )
    selected_agent_id = host_loop_activation.get("agent_id")
    thread_binding_projection = {"status": thread_binding.get("status")}
    if thread_binding.get("agent_id"):
        thread_binding_projection["agent_id"] = thread_binding["agent_id"]
    issue_fix_commands = _goal_issue_fix_commands(
        capability_route=capability_route,
        cli_bin=cli_bin,
        goal_id=resolved_goal_id,
        agent_id=str(selected_agent_id) if selected_agent_id else "<agent-id>",
    )
    activation_allowed = bool(host_loop_activation.get("activation_allowed"))
    activation_commands = host_loop_activation.get("commands")
    activation_commands = activation_commands if isinstance(activation_commands, dict) else {}
    heartbeat_prompt_command = activation_commands.get("heartbeat_prompt")
    heartbeat_prompt_json_command = activation_commands.get("heartbeat_prompt_json")
    scheduler_command_binding = _lazy("scheduler_command_binding_for_agent_type")(agent_type)
    guided_start_begins_turn = bool(
        explicit_goal_start
        and selected_agent_id
        and scheduler_command_binding.get("runtime_profile")
        in {profile.value for profile in _lazy("GUIDED_START_TURN_RUNTIME_PROFILES")}
    )
    quota_guard_command = (
        _lazy("render_quota_guard_command")(
            resolved_goal_id,
            cli_bin=cli_bin,
            runtime_root=command_runtime_root,
            registry_path=activation_registry,
            agent_id=str(selected_agent_id) if selected_agent_id else None,
            available_capabilities=available_capabilities,
            begin_turn=guided_start_begins_turn,
            include_shared_registry=False,
            **scheduler_command_binding,
        )
        if activation_allowed
        else None
    )
    goal_start_quota_should_run = quota_guard_command
    command_prefix = _lazy("render_cli_command_prefix")(
        cli_bin=cli_bin,
        runtime_root=command_runtime_root,
    )
    status_command = _project_command(resolved_project, f"{command_prefix} status")
    goal_start_bootstrap_command = _lazy("render_goal_start_bootstrap_command")(
        project=resolved_project,
        goal_id=resolved_goal_id,
        goal_text=normalized_goal_text,
        cli_bin=cli_bin,
        runtime_root=command_runtime_root,
        fine_grained=fine_grained,
        display_name=display_name,
    )
    goal_start_plan_prompt = _lazy("build_goal_start_prompt")(
        goal_text=normalized_goal_text,
        goal_id=resolved_goal_id,
        agent_id=str(selected_agent_id) if selected_agent_id else None,
        fine_grained=fine_grained,
    )
    slash_command_catalog = _lazy("build_slash_command_catalog")(cli_bin=cli_bin)
    from .hosts.agy.thread_activity import render_goal_start_bind_thread_command

    identity_selection_gate = host_loop_activation.get("identity_selection_gate")
    if isinstance(identity_selection_gate, dict):
        recommended_next_step = {
            "kind": "select_agent_identity",
            "requires_user_confirmation": False,
            "requires_agent_selection": True,
            "summary": identity_selection_gate.get("reason"),
            "identity_selection_gate": identity_selection_gate,
        }
    elif explicit_goal_start:
        recommended_next_step = {
            "kind": "goal_plan_write_and_activate",
            "requires_user_confirmation": False,
            "confirmation_source": "/loopx <goal text>",
            "summary": (
                "The slash command includes an explicit goal. Connect the project if needed, plan ranked todos, "
                "write them in exact plan order, refresh state, activate the host loop if missing/stale, "
                "and enter the quota-gated automation flow."
            ),
            "connect_command_if_needed": goal_start_bootstrap_command,
            "plan_prompt": goal_start_plan_prompt,
        }
    else:
        recommended_next_step = {
            "kind": "status_and_loop_activation" if connected else "confirm_before_bootstrap_mutation",
            "requires_user_confirmation": mutation_confirmation_required,
            "summary": (
                "Project is connected; show status, then generate the heartbeat prompt only if the user wants a loop surface."
                if connected
                else "Project is not fully connected; show the dry-run preview and ask before running bootstrap/connect."
            ),
        }
        if mutation_confirmation_required:
            recommended_next_step["dry_run_command"] = bootstrap_preview_command
            recommended_next_step["after_confirmation_command"] = bootstrap_after_confirmation_command

    payload: dict[str, Any] = {
        "ok": True,
        "schema_version": SCHEMA_VERSION,
        "slash_command": _lazy("CANONICAL_SLASH_COMMAND"),
        "slash_forms": _slash_forms(),
        "canonical_cli_command": (
            f"{command_prefix} bootstrap-command-pack --project {shell_arg_for_host(resolved_project)} "
            f"--goal-id {shell_arg_for_host(resolved_goal_id)}"
            + _start_goal_common_tail(
                agent_id=str(selected_agent_id) if selected_agent_id else None,
                thread_id=normalized_thread_id,
                new_peer=new_peer,
                host_surface=host_surface,
                available_capabilities=available_capabilities,
                fine_grained=fine_grained,
                capability_route=capability_route,
                goal_text=normalized_goal_text,
                display_name=display_name,
            )
        ),
        "read_only": True,
        "goal_text": normalized_goal_text,
        "display_name": display_name,
        "project": resolved_project,
        "goal_id": resolved_goal_id,
        "agent_id": selected_agent_id,
        "requested_agent_id": agent_id,
        "command_runtime_root": command_runtime_root,
        "agent_type": agent_type,
        "host_surface": host_surface,
        "project_connection": inspection,
        "host_loop_activation": host_loop_activation,
        "available_slash_commands": slash_command_catalog,
        "onboarding_hint": slash_command_catalog["onboarding"],
        "recommended_next_step": recommended_next_step,
        "goal_start_contract": _lazy("build_goal_start_contract")(
            goal_text=normalized_goal_text,
            selected_capability_route=selected_capability_route,
            connected=connected,
            agent_type=agent_type,
            issue_fix_commands=issue_fix_hint_commands,
            fine_grained=fine_grained,
        ),
        "commands": {
            "doctor": f"{command_prefix} doctor",
            "status": status_command,
            "quota_guard": quota_guard_command,
            "heartbeat_prompt": heartbeat_prompt_command,
            "heartbeat_prompt_json": heartbeat_prompt_json_command,
            "bootstrap_dry_run_preview": bootstrap_preview_command,
            "bootstrap_after_user_confirmation": bootstrap_after_confirmation_command,
            "goal_start_connect_if_needed": goal_start_bootstrap_command,
            **(
                {
                    "goal_start_configure_turn_granularity": _project_command(
                        resolved_project,
                        f"{command_prefix} configure-goal --goal-id "
                        f"{shell_arg_for_host(resolved_goal_id)} "
                        "--execution-turn-granularity fine --execute",
                    )
                }
                if fine_grained
                else {}
            ),
            "goal_start_plan_prompt": goal_start_plan_prompt,
            "goal_start_bind_thread": render_goal_start_bind_thread_command(
                cli_bin=cli_bin,
                identity_runtime_root=identity_runtime_root,
                goal_id=resolved_goal_id,
                thread_id=normalized_thread_id,
                host_surface=host_surface,
                agent_id=selected_agent_id,
                binding_status=thread_binding.get("status"),
            ),
            "goal_start_refresh_state": _lazy("render_refresh_state_command")(
                resolved_goal_id,
                cli_bin=cli_bin,
                runtime_root=command_runtime_root,
                project=".",
                agent_id=str(selected_agent_id) if selected_agent_id else None,
                progress_scope="agent_lane" if selected_agent_id else None,
            ),
            "goal_start_host_loop_activation": host_loop_activation.get("activation_input_command"),
            "goal_start_agent_onboard_recheck": (
                f"{command_prefix} agent-onboard "
                f"--agent-type {shell_arg_for_host(agent_type)} "
                f"--project {shell_arg_for_host(resolved_project)} "
                f"--goal-id {shell_arg_for_host(resolved_goal_id)}"
                + (
                    f" --agent-id {shell_arg_for_host(str(selected_agent_id))}"
                    if selected_agent_id
                    else ""
                )
                + _lazy("render_available_capability_args")(available_capabilities)
            ),
            "goal_start_quota_should_run": goal_start_quota_should_run,
            "identity_selection_choices": (
                identity_selection_gate.get("choices")
                if isinstance(identity_selection_gate, dict)
                else []
            ),
            "fresh_agent_registration": (
                identity_selection_gate.get("fresh_agent_registration")
                if isinstance(identity_selection_gate, dict)
                else None
            ),
            **issue_fix_commands,
        },
        "safety_contract": {
            "runs_bootstrap": False,
            "writes_registry": False,
            "writes_state_file": False,
            "creates_heartbeat": False,
            "spends_quota": False,
            "mutation_requires_user_confirmation": mutation_confirmation_required and not explicit_goal_start,
            "bare_command_mutation_requires_user_confirmation": mutation_confirmation_required,
            "explicit_goal_start_may_write_project_local_state": explicit_goal_start,
            "explicit_goal_start_must_activate_host_loop": explicit_goal_start,
            "host_loop_activation_allowed": activation_allowed,
        },
    }
    _lazy("fence_command_pack")(payload, command_prefix=command_prefix)
    if normalized_thread_id:
        payload["thread_id"] = normalized_thread_id
        payload["thread_agent_binding"] = thread_binding_projection
    if new_peer:
        payload["new_peer"] = True
    payload["message"] = _lazy("render_loopx_bootstrap_command_pack_message")(payload)
    payload["packet_summary"] = _build_packet_summary(
        payload,
        packet_kind="bootstrap_command_pack",
        detail_refs={
            "project_connection": "#/project_connection",
            "host_loop_activation": "#/host_loop_activation",
            "recommended_next_step": "#/recommended_next_step",
            "goal_start_contract": "#/goal_start_contract",
            "commands": "#/commands",
            "safety_contract": "#/safety_contract",
            "compatibility_message": "#/message",
        },
    )
    return payload


def _build_multi_goal_start_selection_packet(
    *,
    connection_snapshot: _BootstrapConnectionSnapshot,
    agent_id: str | None,
    thread_id: str | None,
    new_peer: bool,
    cli_bin: str,
    runtime_root_arg: str | None,
    host_surface: str,
    goal_text: str,
    available_capabilities: list[str] | None,
    capability_route: str | None,
    fine_grained: bool,
    include_command_pack_detail: bool,
    display_name: str | None = None,
) -> dict[str, Any] | None:
    inspection, registry = connection_snapshot
    if not registry:
        return None
    registry_path = Path(str(inspection["registry"]))
    goals = _lazy("registry_goals")(registry)
    if len(goals) <= 1:
        return None

    normalized_goal_text = " ".join(goal_text.split())
    normalized_thread_id = _lazy("normalize_thread_id")(thread_id)
    resolved_project = str(inspection["project"])
    command_runtime_root, _ = _runtime_roots(
        registry,
        registry_path=registry_path,
        runtime_root_arg=runtime_root_arg,
    )
    selected_capability_route = _selected_goal_capability_route(capability_route)
    issue_fix_commands = _goal_issue_fix_commands(
        capability_route=capability_route, cli_bin=cli_bin, goal_id="<selected-goal-id>",
    )
    choices: list[dict[str, Any]] = []
    for goal in goals:
        candidate_goal_id = str(goal.get("id") or "").strip()
        if not candidate_goal_id:
            continue
        rerun_command = _start_goal_command(
            project=resolved_project,
            goal_id=candidate_goal_id,
            agent_id=agent_id,
            thread_id=normalized_thread_id,
            new_peer=new_peer,
            cli_bin=cli_bin,
            runtime_root=command_runtime_root,
            host_surface=host_surface,
            goal_text=normalized_goal_text,
            available_capabilities=available_capabilities,
            capability_route=capability_route,
            fine_grained=fine_grained,
            include_format_json=False,
        )
        choices.append(
            {
                "goal_id": candidate_goal_id,
                "status": goal.get("status"),
                "state_file": goal.get("state_file"),
                "registered_agents": _lazy("registered_agent_ids_for_goal")(goal),
                "rerun_command": rerun_command,
            }
        )

    reason = (
        "multiple registered goals exist for this project; select one explicitly before "
        "planning todos, registering an agent, or activating a host loop"
    )
    goal_selection_gate = {
        "schema_version": "loopx_goal_selection_gate_v0",
        "state": "selection_required",
        "action_required": True,
        "reason": reason,
        "required_cli_arg": "--goal-id <registered-goal-id>",
        "choices": choices,
    }
    connection = {
        **inspection,
        "goal_id": None,
        "goal_found": False,
        "state_file": None,
        "state_file_exists": None,
        "known_goal_ids": [choice["goal_id"] for choice in choices],
        "connection_state": "goal_selection_required",
        "mutation_confirmation_required": False,
        "reason": reason,
    }
    recommended_next_step = {
        "kind": "select_goal",
        "requires_user_confirmation": False,
        "requires_goal_selection": True,
        "summary": reason,
        "goal_selection_gate": goal_selection_gate,
    }
    slash_command_catalog = _lazy("build_slash_command_catalog")(cli_bin=cli_bin)
    command_pack: dict[str, Any] = {
        "ok": True,
        "schema_version": SCHEMA_VERSION,
        "slash_command": _lazy("CANONICAL_SLASH_COMMAND"),
        "slash_forms": _slash_forms(),
        "canonical_cli_command": None,
        "read_only": True,
        "goal_text": normalized_goal_text,
        "project": resolved_project,
        "goal_id": None,
        "agent_id": None,
        "requested_agent_id": agent_id,
        "agent_type": _lazy("agent_type_for_host_surface")(host_surface),
        "host_surface": host_surface,
        "project_connection": connection,
        "goal_selection_gate": goal_selection_gate,
        "host_loop_activation": {
            "activation_state": "goal_selection_required",
            "activation_allowed": False,
            "activation_required_after_todo_write": False,
            "host_surface": None,
            "activation_method": None,
        },
        "available_slash_commands": slash_command_catalog,
        "onboarding_hint": slash_command_catalog["onboarding"],
        "recommended_next_step": recommended_next_step,
        "goal_start_contract": _lazy("build_goal_start_contract")(
            goal_text=normalized_goal_text,
            selected_capability_route=selected_capability_route,
            connected=True,
            agent_type=_lazy("agent_type_for_host_surface")(host_surface),
            issue_fix_commands=issue_fix_commands,
            fine_grained=fine_grained,
        ),
        "commands": {
            "doctor": f"{render_cli_command_prefix(cli_bin=cli_bin)} doctor",
            "status": _project_command(resolved_project, f"{render_cli_command_prefix(cli_bin=cli_bin)} status"),
            "goal_selection_choices": choices,
        },
        "safety_contract": {
            "runs_bootstrap": False,
            "writes_registry": False,
            "writes_state_file": False,
            "creates_heartbeat": False,
            "spends_quota": False,
            "explicit_goal_start_may_write_project_local_state": False,
            "explicit_goal_start_must_activate_host_loop": False,
            "host_loop_activation_allowed": False,
        },
    }
    command_pack["message"] = (
        f"{reason}. Rerun exactly one goal_selection_gate choice; no mutation or host-loop "
        "command is valid before that selection."
    )
    command_pack["packet_summary"] = _build_packet_summary(
        command_pack,
        packet_kind="bootstrap_command_pack",
        detail_refs={
            "project_connection": "#/project_connection",
            "goal_selection_gate": "#/goal_selection_gate",
            "recommended_next_step": "#/recommended_next_step",
            "commands": "#/commands",
            "safety_contract": "#/safety_contract",
            "compatibility_message": "#/message",
        },
    )
    guided_transaction = {
        "schema_version": GUIDED_START_SCHEMA_VERSION,
        "mode": "dry_run_preview",
        "writes_now": False,
        "spends_quota_now": False,
        "command_cwd_source": "#/project",
        "goal_text": normalized_goal_text,
        "blocked_by": "goal_selection",
        "goal_selection_gate": goal_selection_gate,
        "ordered_steps": [
            {
                "id": "inspect_connection",
                "kind": "read_only",
                "purpose": "inspect the requested project route and discover registered goals",
            },
            {
                "id": "select_goal",
                "kind": "goal_selection_gate",
                "choices": choices,
                "purpose": "select one registered goal before any todo, agent, state, or host-loop mutation",
            },
        ],
        "idempotency_policy": {
            "safe_to_rerun_preview": True,
            "reuse_connected_goal": True,
        },
        "preserve_todos_policy": dict(_PRESERVE_TODOS_POLICY),
    }
    detail_command = _start_goal_command(
        project=resolved_project,
        goal_id=None,
        agent_id=agent_id,
        thread_id=thread_id,
        new_peer=new_peer,
        cli_bin=cli_bin,
        host_surface=host_surface,
        goal_text=normalized_goal_text,
        available_capabilities=available_capabilities,
        capability_route=capability_route,
        fine_grained=fine_grained,
        include_command_pack_detail=True,
        display_name=display_name,
    )
    selected_command_pack = (
        command_pack
        if include_command_pack_detail
        else _guided_command_pack_projection(
            command_pack,
            detail_command=detail_command,
        )
    )
    payload: dict[str, Any] = {
        "ok": True,
        "schema_version": GUIDED_START_SCHEMA_VERSION,
        "read_only": True,
        "guided": True,
        "project": resolved_project,
        "goal_id": None,
        "agent_id": None,
        "host_surface": host_surface,
        "goal_text": normalized_goal_text,
        "project_connection": connection,
        "goal_selection_gate": goal_selection_gate,
        "recommended_next_step": recommended_next_step,
        "guided_transaction": guided_transaction,
        "command_pack": selected_command_pack,
        "command_pack_detail_included": include_command_pack_detail,
        "safety_contract": _guided_safety_contract(mutation_commands_are_previewed=False),
    }
    payload["message"] = _lazy("render_start_goal_guided_markdown")(payload)
    payload["packet_summary"] = _build_packet_summary(
        payload,
        packet_kind="guided_start_goal",
        detail_refs={
            "command_pack_summary": "#/command_pack/packet_summary",
            "project_connection": "#/project_connection",
            "goal_selection_gate": "#/goal_selection_gate",
            "recommended_next_step": "#/recommended_next_step",
            "guided_transaction": "#/guided_transaction",
            "commands": "#/guided_transaction/ordered_steps",
            "safety_contract": "#/safety_contract",
            "compatibility_message": "#/message",
        },
        legacy_fields_retained=include_command_pack_detail,
        compact_projection_default=not include_command_pack_detail,
    )
    return payload


def build_start_goal_guided_packet(
    *,
    project: Path,
    goal_id: str | None,
    agent_id: str | None,
    cli_bin: str,
    host_surface: str,
    goal_text: str,
    thread_id: str | None = None,
    new_peer: bool = False,
    available_capabilities: list[str] | None = None,
    capability_route: str | None = None,
    fine_grained: bool = False,
    include_command_pack_detail: bool = False,
    display_name: str | None = None,
    runtime_root_arg: str | None = None,
) -> dict[str, Any]:
    goal_id, agent_id, cli_bin = validate_optional_bootstrap_inputs(
        goal_id=goal_id,
        agent_id=agent_id,
        cli_bin=cli_bin,
    )
    _, snapshot = resolve_bootstrap_project_route(
        project, goal_id=goal_id, resolve_linked_worktree_alias=False, runtime_root_arg=runtime_root_arg,
    )
    if goal_id is None:
        selection_packet = _build_multi_goal_start_selection_packet(
            connection_snapshot=snapshot,
            agent_id=agent_id,
            thread_id=thread_id,
            new_peer=new_peer,
            cli_bin=cli_bin,
            runtime_root_arg=runtime_root_arg,
            host_surface=host_surface,
            goal_text=goal_text,
            available_capabilities=available_capabilities,
            capability_route=capability_route,
            fine_grained=fine_grained,
            include_command_pack_detail=include_command_pack_detail,
            display_name=display_name,
        )
        if selection_packet is not None:
            return selection_packet
    command_pack = build_loopx_bootstrap_command_pack(
        project=project,
        goal_id=goal_id,
        agent_id=agent_id,
        thread_id=thread_id,
        new_peer=new_peer,
        cli_bin=cli_bin,
        host_surface=host_surface,
        goal_text=goal_text,
        available_capabilities=available_capabilities,
        capability_route=capability_route,
        fine_grained=fine_grained,
        _connection_snapshot=snapshot,
        display_name=display_name,
        runtime_root_arg=runtime_root_arg,
    )
    commands = command_pack.get("commands")
    commands = commands if isinstance(commands, dict) else {}
    plan_prompt = commands.get("goal_start_plan_prompt")
    activation = command_pack.get("host_loop_activation")
    activation = activation if isinstance(activation, dict) else {}
    identity_selection_gate = activation.get("identity_selection_gate")
    if isinstance(identity_selection_gate, dict):
        def rerun_start_goal(selected_agent_id: str) -> str:
            return _start_goal_command(
                project=str(command_pack.get("project") or project),
                goal_id=str(command_pack.get("goal_id") or "") or None,
                agent_id=selected_agent_id,
                thread_id=thread_id,
                new_peer=new_peer,
                cli_bin=cli_bin,
                runtime_root=command_pack.get("command_runtime_root"),
                host_surface=host_surface,
                goal_text=str(command_pack.get("goal_text") or goal_text),
                available_capabilities=available_capabilities,
                capability_route=capability_route,
                fine_grained=fine_grained,
                include_command_pack_detail=False,
                display_name=str(command_pack.get("display_name") or display_name or ""),
            )

        fresh_registration = identity_selection_gate.get("fresh_agent_registration")
        if isinstance(fresh_registration, dict):
            fresh_agent_id = str(
                fresh_registration.get("agent_id") or "<new-public-safe-agent-id>"
            )
            fresh_registration["connect_if_needed_command"] = commands.get(
                "goal_start_connect_if_needed"
            )
            fresh_registration["rerun_start_goal_command"] = rerun_start_goal(
                fresh_agent_id
            )
        for choice in identity_selection_gate.get("choices") or []:
            if not isinstance(choice, dict) or not choice.get("agent_id"):
                continue
            choice["rerun_start_goal_command"] = rerun_start_goal(
                str(choice["agent_id"])
            )
    goal_start_contract = command_pack.get("goal_start_contract")
    goal_start_contract = (
        goal_start_contract if isinstance(goal_start_contract, dict) else {}
    )
    selected_capability_route = goal_start_contract.get("selected_capability_route")
    selected_capability_route = (
        selected_capability_route
        if isinstance(selected_capability_route, dict)
        else None
    )
    scheduler_ack_steps = (
        [
            {
                "id": "scheduler_ack_when_needed",
                "kind": "scheduler_state",
                "command_source": "quota.should-run.scheduler_hint.app_automation.ack_hint.cli_args",
                "purpose": "ack an applied App automation RRULE without spending quota",
            }
        ]
        if host_surface in {"codex-app", "trae_app"}
        else []
    )
    from .hosts.agy.thread_activity import build_goal_start_bind_thread_steps

    bind_thread_steps = build_goal_start_bind_thread_steps(
        commands.get("goal_start_bind_thread")
    )
    fine_mode_steps = (
        [
            {
                "id": "configure_fine_grained_turn_mode",
                "kind": "conditional_mutation",
                "command": commands.get("goal_start_configure_turn_granularity"),
                "purpose": (
                    "persist fine turn granularity for new or already-connected goals "
                    "before planning and heartbeat activation"
                ),
            }
        ]
        if fine_grained
        else []
    )
    project_connection = command_pack.get("project_connection")
    guided_frontier = (
        _lazy("existing_runnable_agent_frontier")(
            project_connection,
            resolved_goal_id=str(command_pack.get("goal_id") or ""),
            effective_agent_id=str(command_pack.get("agent_id") or "") or None,
            runtime_root_arg=runtime_root_arg,
            registry_payload=snapshot[1],
        )
        if isinstance(project_connection, dict)
        and not isinstance(identity_selection_gate, dict)
        else None
    )
    guided_batch_applicable = (
        _lazy("start_goal_initial_batch_applicable")(
            project_connection,
            resolved_goal_id=str(command_pack.get("goal_id") or ""),
            runtime_root_arg=runtime_root_arg,
            registry_payload=snapshot[1],
        )
        if isinstance(project_connection, dict)
        and not isinstance(identity_selection_gate, dict)
        and not guided_frontier
        else False
    )
    ordered_steps = [
        {
            "id": "inspect_connection",
            "kind": "read_only",
            "command_source": "#/command_pack/canonical_cli_command",
            "purpose": "resolve the requested project route, goal id, registry, and active state before any mutation",
        },
        {
            "id": "connect_if_needed",
            "kind": "conditional_mutation",
            "command": commands.get("goal_start_connect_if_needed"),
            "purpose": "create or reuse project-local LoopX state only when no matching goal exists",
        },
        *bind_thread_steps,
        *fine_mode_steps,
        *_lazy("todo_authoring_steps")(
            existing_runnable_frontier=guided_frontier,
            plan_prompt=plan_prompt,
            fine_grained=fine_grained,
            cli_bin=cli_bin,
            runtime_root=command_pack.get("command_runtime_root"),
            goal_id=str(command_pack.get("goal_id") or ""),
            agent_id=command_pack.get("agent_id"),
            batch_applicable=guided_batch_applicable,
        ),
        {
            "id": "refresh_state",
            "kind": "state_sync",
            "command": commands.get("goal_start_refresh_state"),
            "purpose": "project the accepted plan and next action into active state/history",
        },
        {
            "id": "activate_host_loop",
            "kind": "identity_gate" if identity_selection_gate else "host_loop",
            "command": commands.get("goal_start_host_loop_activation"),
            "purpose": "install or refresh the host loop only when it is missing, unknown, stale, or agent type changed",
        },
        {
            "id": "quota_guard",
            "kind": "guard",
            "command": commands.get("goal_start_quota_should_run"),
            "purpose": "let LoopX choose the first bounded segment and scheduler cadence",
        },
        *scheduler_ack_steps,
    ]
    guided_transaction = {
        "schema_version": GUIDED_START_SCHEMA_VERSION,
        "mode": "dry_run_preview",
        "writes_now": False,
        "spends_quota_now": False,
        "command_cwd_source": "#/project",
        **(
            {
                "checkpoint_policy": {
                    "task_frontier": "agent_advancement_todos_only",
                    "protocol_step_todo_projection": "forbidden",
                    "protocol_step_advancement_checkpoint": False,
                    "protocol_step_turn_settlement": False,
                    "settlement": "once_after_task_facing_slice",
                }
            }
            if fine_grained
            else {}
        ),
        "ordered_steps": ordered_steps,
        "idempotency_policy": {
            "safe_to_rerun_preview": True,
            "reuse_connected_goal": True,
            "do_not_duplicate_existing_todos": (
                "Do not duplicate existing todos; before writing, compare active todos by text/action_kind "
                "and update or skip matching items."
            ),
            "host_loop_recheck": (
                "Only regenerate or update automation when the host loop is missing, unknown, stale, or agent type changed."
            ),
        },
        "preserve_todos_policy": dict(_PRESERVE_TODOS_POLICY),
    }
    if isinstance(identity_selection_gate, dict):
        guided_transaction["blocked_by"] = "agent_identity_selection"
        guided_transaction["identity_selection_gate"] = identity_selection_gate
        ordered_steps.insert(
            2,
            {
                "id": "select_agent_identity",
                "kind": "identity_gate",
                "default_action": identity_selection_gate.get("default_action"),
                "fresh_agent_registration": identity_selection_gate.get(
                    "fresh_agent_registration"
                ),
                "choices": identity_selection_gate.get("choices") or [],
                "purpose": (
                    "follow identity_selection_gate.default_action: select an existing "
                    "lane (and persist the thread binding when a thread id is available) "
                    "unless default_action is register_fresh_agent for a genuinely new "
                    "peer or a goal with no registered lanes"
                ),
            },
        )
    if selected_capability_route is not None:
        entry_key = str(selected_capability_route["entry_command_key"])
        admission_key = str(selected_capability_route["admission_command_key"])
        ordered_steps.insert(
            3 if isinstance(identity_selection_gate, dict) else 2,
            {
                "id": "qualify_selected_capability",
                "kind": "capability_guard",
                "candidate_discovery_command_template": (
                    _lazy("ISSUE_FIX_GOAL_CANDIDATE_DISCOVERY_COMMAND_TEMPLATE")
                ),
                "candidate_authority": selected_capability_route[
                    "candidate_authority"
                ],
                "authority_refresh_required": selected_capability_route[
                    "authority_refresh_required"
                ],
                "candidate_preflight": selected_capability_route[
                    "candidate_preflight"
                ],
                "command_source": f"#/command_pack/commands/{entry_key}",
                "admission_command_source": (
                    f"#/command_pack/commands/{admission_key}"
                ),
                "activation_condition": selected_capability_route[
                    "activation_condition"
                ],
                "durable_successor_sources": {
                    "proceed": "admission_result.transition.projected_todo",
                    "non_proceed": (
                        "entry_result.ordered_loopx_todo_writeback_preview"
                    ),
                },
                "completion_condition": (
                    "persist candidate preflight; for proceed, persist feasibility "
                    "and write its exact successor Todo; for non-proceed, write the "
                    "preflight successor or record no-follow-up"
                ),
                "when_condition_unmet": (
                    "keep candidate discovery or qualification as a normal Todo, "
                    "then re-enter this guard after selecting a public candidate"
                ),
                "purpose": (
                    "select public issue authority and persist capability-owned "
                    "qualification before planning implementation"
                ),
            }
        )
        guided_transaction["selected_capability_route"] = selected_capability_route
    detail_command = _start_goal_command(
        project=str(command_pack.get("project") or project),
        goal_id=str(command_pack.get("goal_id") or "") or None,
        agent_id=str(command_pack.get("agent_id") or "") or None,
        thread_id=thread_id,
        new_peer=new_peer,
        cli_bin=cli_bin,
        runtime_root=command_pack.get("command_runtime_root"),
        host_surface=host_surface,
        goal_text=str(command_pack.get("goal_text") or goal_text),
        available_capabilities=available_capabilities,
        capability_route=capability_route,
        fine_grained=fine_grained,
        include_command_pack_detail=True,
        display_name=str(command_pack.get("display_name") or display_name or ""),
    )
    selected_command_pack = (
        command_pack
        if include_command_pack_detail
        else _guided_command_pack_projection(
            command_pack,
            detail_command=detail_command,
        )
    )
    orphaned_gate = command_pack.get("orphaned_goal_state")
    if isinstance(orphaned_gate, dict):
        guided_transaction.update(_lazy("guided_fence")(orphaned_gate))
        guided_transaction.pop("identity_selection_gate", None)
    recommendation = command_pack.get("recommended_next_step")
    if (not include_command_pack_detail and isinstance(recommendation, dict)
            and isinstance(plan_prompt, str) and plan_prompt
            and recommendation.get("plan_prompt") == plan_prompt):
        # The same packet already carries the complete prompt in its commands.
        recommendation = dict(recommendation)
        del recommendation["plan_prompt"]
        recommendation["plan_prompt_ref"] = "#/command_pack/commands/goal_start_plan_prompt"
    payload = {
        "ok": True,
        "schema_version": GUIDED_START_SCHEMA_VERSION,
        "read_only": True,
        "guided": True,
        "project": command_pack.get("project"),
        "goal_id": command_pack.get("goal_id"),
        "agent_id": command_pack.get("agent_id"),
        "host_surface": command_pack.get("host_surface"),
        "goal_text": command_pack.get("goal_text"),
        "project_connection": command_pack.get("project_connection"),
        "recommended_next_step": recommendation,
        "guided_transaction": guided_transaction,
        "command_pack": selected_command_pack,
        "command_pack_detail_included": include_command_pack_detail,
        "safety_contract": _guided_safety_contract(
            mutation_commands_are_previewed=True,
            orphaned_goal_state_blocks_continuation=isinstance(orphaned_gate, dict),
        ),
    }
    if command_pack.get("thread_id"):
        payload["thread_id"] = command_pack["thread_id"]
        payload["thread_agent_binding"] = command_pack.get("thread_agent_binding")
    if command_pack.get("new_peer"):
        payload["new_peer"] = True
    payload["message"] = _lazy("render_start_goal_guided_markdown")(payload)
    payload["packet_summary"] = _build_packet_summary(
        payload,
        packet_kind="guided_start_goal",
        detail_refs={
            "command_pack_summary": "#/command_pack/packet_summary",
            "project_connection": "#/project_connection",
            "recommended_next_step": "#/recommended_next_step",
            "guided_transaction": "#/guided_transaction",
            "commands": "#/guided_transaction/ordered_steps",
            "safety_contract": "#/safety_contract",
            "compatibility_message": "#/message",
        },
        legacy_fields_retained=include_command_pack_detail,
        compact_projection_default=not include_command_pack_detail,
    )
    return payload
