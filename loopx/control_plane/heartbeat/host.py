"""Heartbeat host detection helpers inside the heartbeat bounded context."""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Any

from ...turn_identity import normalize_turn_instance_id
from ..scheduler.execution_context import (
    APP_HEARTBEAT_SETTLEMENT_RUNTIME_PROFILES,
    ExecutionMode,
    HostSurface,
    NATIVE_GOAL_RUNTIME_PROFILES,
    SchedulerOwner,
    SchedulerRuntimeProfile,
    resolve_scheduler_execution_context,
    scheduler_runtime_profile_for_execution_context,
)

HEARTBEAT_PROMPT_SCHEMA_VERSION = "loopx_heartbeat_prompt_v0"


def resolve_heartbeat_capture_root(
    root: str | Path | None,
    *,
    thin: bool,
    full: bool,
    compact: bool,
    brief: bool,
    native_goal_host: bool,
    turn_instance_id: str | None,
    decision_handoff_socket: str | None = None,
    codex_context_dir: str | None = None,
    codex_context_root: str | None = None,
    context_delivery: str = "off",
    captured_file: bool = False,
) -> Path | None:
    """Validate capture transport for an already resolved host-owned Turn."""
    enabled = context_delivery == "on"
    if enabled and captured_file:
        if root is None or codex_context_dir or codex_context_root or decision_handoff_socket:
            raise ValueError("Antigravity context delivery needs a capture root without Codex context or socket options")
    elif enabled and not (codex_context_dir or codex_context_root):
        raise ValueError("context-delivery requires a native context location")
    if codex_context_dir is not None and codex_context_root is not None:
        raise ValueError("choose codex-context-dir or codex-context-root")
    if (codex_context_dir is not None or codex_context_root is not None) and root is None:
        raise ValueError("native context delivery requires a capture root")
    if root is None:
        if decision_handoff_socket is not None:
            raise ValueError("decision handoff requires an explicit decision capture root")
        return None
    if (not thin or full or compact or brief or (native_goal_host and not enabled)
            or (not turn_instance_id and codex_context_root is None)):
        raise ValueError("--decision-output-root requires thin mode and an explicit host-owned Turn ID")
    directory = Path(root).expanduser().absolute()
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("--decision-output-root must be an existing directory, not a symlink")
    if decision_handoff_socket is not None:
        from ..turn_driver.decision_capture import validate_handoff_socket

        validate_handoff_socket(decision_handoff_socket, capture_root=directory)
    return directory


def uses_native_goal_host_loop(
    *,
    runtime_profile: str | None,
    scheduler_execution_context: dict[str, Any] | None,
) -> bool:
    if runtime_profile:
        try:
            profile = SchedulerRuntimeProfile(runtime_profile)
        except ValueError:
            return False
        return profile in NATIVE_GOAL_RUNTIME_PROFILES
    if scheduler_execution_context is None:
        return False
    resolution = resolve_scheduler_execution_context(scheduler_execution_context)
    if not resolution.ok or resolution.context is None:
        return False
    context = resolution.context
    if context.execution_mode is not ExecutionMode.INTERACTIVE:
        return False
    if context.host_surface is HostSurface.ARK_MANAGED_AGENT:
        return context.scheduler_owner is SchedulerOwner.GOAL_RUNTIME
    return (
        context.host_surface in {HostSurface.CODEX_APP_SSH, HostSurface.CODEX_CLI}
        and context.scheduler_owner is SchedulerOwner.AGENT_CLI_LOOP
    )


def uses_ark_managed_agent_goal_host(
    *,
    runtime_profile: str | None,
    scheduler_execution_context: dict[str, Any] | None,
) -> bool:
    if runtime_profile:
        try:
            return (
                SchedulerRuntimeProfile(runtime_profile)
                is SchedulerRuntimeProfile.ARK_MANAGED_AGENT_GOAL
            )
        except ValueError:
            return False
    if scheduler_execution_context is None:
        return False
    resolution = resolve_scheduler_execution_context(scheduler_execution_context)
    return bool(
        resolution.ok
        and resolution.context is not None
        and resolution.context.host_surface is HostSurface.ARK_MANAGED_AGENT
    )


def resolve_exact_heartbeat_turn_identity(
    *,
    turn_instance_id: str | None,
    agent_id: str | None,
    runtime_profile: str | None,
    scheduler_execution_context: dict[str, Any] | None,
) -> tuple[str | None, str, dict[str, str]]:
    """Validate and project an optional receipt-producing heartbeat identity."""

    normalized = normalize_turn_instance_id(turn_instance_id)
    if normalized is None:
        return None, "", {}
    if not agent_id:
        raise ValueError("--turn-instance-id requires exact --agent-id identity")
    profile = (
        SchedulerRuntimeProfile(runtime_profile)
        if runtime_profile is not None
        else scheduler_runtime_profile_for_execution_context(
            scheduler_execution_context
        )
    )
    supported = APP_HEARTBEAT_SETTLEMENT_RUNTIME_PROFILES | {
        SchedulerRuntimeProfile.GENERIC_CLI_AGENT_LOOP
    }
    if profile not in supported:
        choices = ", ".join(sorted(item.value for item in supported))
        raise ValueError(
            f"--turn-instance-id is supported by these heartbeat-prompt profiles: {choices}. "
            "Keep the current profile and omit --turn-instance-id and --decision-output-root "
            "for a standard prompt. Use the original Turn ID when running its quota should-run guard."
        )
    return normalized, f" --turn-instance-id {shlex.quote(normalized)}", {
        "schema_version": HEARTBEAT_PROMPT_SCHEMA_VERSION,
        "turn_instance_id": normalized,
    }
