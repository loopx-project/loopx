"""Ark Managed Agent host descriptor, readable without loading the Turn adapter."""

from __future__ import annotations

from .capabilities import HostHarnessCapabilities, _register_builtin_host_capabilities

ARK_MANAGED_AGENT_HOST_CAPABILITIES: HostHarnessCapabilities = _register_builtin_host_capabilities(
    HostHarnessCapabilities(
        host_id="ark-managed-agent",
        integration_tier="boundary_cli",
        adapter_module="loopx.control_plane.turn_driver.ark_ma_turn_host",
        supported_capabilities=("session_identity_binding",),
        hook_events=(),
        requires_utf8_stdio=True,
        native_goal_primitive=False,
        native_scheduler_primitive=False,
        description=(
            "Ark Managed Agent remote session Turn host with lineage-bound remote sessions, "
            "compaction epoch tracking, and LoopX-owned Goal admission."
        ),
    )
)
