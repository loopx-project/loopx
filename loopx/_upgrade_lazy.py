"""Lazy export table for loopx.upgrade cold-import deferral."""

from __future__ import annotations

UPGRADE_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "agent_profile_for_goal": (".agent_registry", "agent_profile_for_goal"),
    "registered_agent_ids_for_goal": (
        ".agent_registry",
        "registered_agent_ids_for_goal",
    ),
    "completed_peer_agent_runtime_migration": (
        ".control_plane.agents.legacy_migration",
        "completed_peer_agent_runtime_migration",
    ),
    "legacy_agent_hierarchy_present": (
        ".control_plane.agents.legacy_migration",
        "legacy_agent_hierarchy_present",
    ),
    "peer_agent_runtime_migration_completed": (
        ".control_plane.agents.legacy_migration",
        "peer_agent_runtime_migration_completed",
    ),
    "peer_agent_runtime_migration_id": (
        ".control_plane.agents.legacy_migration",
        "peer_agent_runtime_migration_id",
    ),
    "build_heartbeat_prompt": (
        ".control_plane.heartbeat.builder",
        "build_heartbeat_prompt",
    ),
    "normalize_required_capabilities": (
        ".control_plane.todos.contract",
        "normalize_required_capabilities",
    ),
    "execution_profile_turn_granularity": (
        ".execution_profile",
        "execution_profile_turn_granularity",
    ),
    "load_registry": (".history", "load_registry"),
    "global_registry_path": (".paths", "global_registry_path"),
    "resolve_runtime_root": (".paths", "resolve_runtime_root"),
    "select_default_runtime_root": (".paths", "select_default_runtime_root"),
    "render_upgrade_plan_markdown": (
        ".presentation.renderers.upgrade_plan_markdown",
        "render_upgrade_plan_markdown",
    ),
    "registry_goals": (".registry", "registry_goals"),
    "resolve_state_file": (".registry", "resolve_state_file"),
}
