"""Machine configuration namespace owner for per-agent Ark Managed Agent bindings."""

from __future__ import annotations

from ...control_plane.turn_driver.ark_ma_machine_config import (
    ARK_MANAGED_AGENT_NAMESPACE,
    ARK_MANAGED_AGENT_SCHEMA,
    default_ark_managed_agent_configuration,
    normalize_ark_managed_agent_configuration,
)
from .contract import MachineConfigurationNamespace


def ark_managed_agent_machine_configuration_namespace() -> MachineConfigurationNamespace:
    """Describe the ark_managed_agent machine configuration owner."""
    return MachineConfigurationNamespace(
        namespace=ARK_MANAGED_AGENT_NAMESPACE,
        schema_versions=frozenset({ARK_MANAGED_AGENT_SCHEMA}),
        normalize=normalize_ark_managed_agent_configuration,
        project_public=lambda value: dict(value),
        apply_public_update=lambda _current, update: dict(update),
        title="Ark Managed Agent bindings",
        description=(
            "Per-managed-agent upstream Ark Managed Agent ID, environment, vault, "
            "and read-only self-hosted tool bindings."
        ),
        default_configuration=default_ark_managed_agent_configuration(),
    )


__all__ = ["ark_managed_agent_machine_configuration_namespace"]
