"""Lightweight descriptor for the Trae App scheduler surface."""

from __future__ import annotations

from .capabilities import (
    HostHarnessCapabilities,
    _register_builtin_host_capabilities,
)

TRAE_APP_HOST_CAPABILITIES: HostHarnessCapabilities = _register_builtin_host_capabilities(
    HostHarnessCapabilities(
        host_id="trae-app",
        integration_tier="orchestrated_app",
        adapter_module="loopx.host_loop_activation",
        supported_capabilities=("session_identity_binding",),
        native_scheduler_primitive=True,
        description=(
            "Trae App heartbeat scheduling with TRAECLI_THREAD_ID binding and "
            "LoopX-owned Goal admission."
        ),
    )
)
