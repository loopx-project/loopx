"""OAR host descriptor, readable without loading the Turn adapter."""

from __future__ import annotations

from .capabilities import HostHarnessCapabilities, _register_builtin_host_capabilities

OAR_HOST_CAPABILITIES: HostHarnessCapabilities = _register_builtin_host_capabilities(
    HostHarnessCapabilities(
        host_id="oar",
        integration_tier="boundary_cli",
        adapter_module="loopx.control_plane.turn_driver.oar_turn_host",
        supported_capabilities=("session_identity_binding",),
        hook_events=(),
        requires_utf8_stdio=True,
        native_goal_primitive=False,
        native_scheduler_primitive=False,
        description=(
            "Open Agent Runtime boundary CLI Turn host with lineage-bound local "
            "sessions and LoopX-owned Goal admission."
        ),
    )
)
