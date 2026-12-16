"""Machine-local consent. Extension installation alone grants no turn access."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..machine_configuration.contract import MachineConfigurationNamespace

TURN_MEMORY_CAPABILITY_ID = "turn-memory"
TURN_MEMORY_PROVIDER_PROTOCOL = "turn_memory_provider_v1"
TURN_MEMORY_RECALL_SCHEMA = "turn_memory_recall_v1"
TURN_MEMORY_SYNC_SCHEMA = "turn_memory_sync_v1"
_SETTINGS = "turn_memory_defaults_v1"


def _normalize(raw: Mapping[str, Any]) -> dict[str, Any]:
    if set(raw) != {"schema_version", "bindings"} or raw["schema_version"] != _SETTINGS:
        raise ValueError("turn_memory requires a versioned list of bindings")
    entries = raw["bindings"]
    if not isinstance(entries, list) or len(entries) > 128:
        raise ValueError("turn_memory supports up to 128 bindings")
    if not entries:
        return {"schema_version": _SETTINGS, "bindings": []}
    from ...control_plane.effect_runtime import EffectRuntimeRejected, effect_runtime_result
    from ...extensions.manifest import validate_extension_id

    try:
        normalized = effect_runtime_result("turn.memory", {"action": "configure", "bindings": entries})
    except EffectRuntimeRejected as exc:
        raise ValueError("invalid turn_memory bindings") from exc
    if not isinstance(normalized, dict) or not isinstance(normalized.get("bindings"), list):
        raise ValueError("invalid turn_memory bindings")
    for entry in normalized["bindings"]:
        validate_extension_id(entry["extension_id"])
    return {"schema_version": _SETTINGS, "bindings": normalized["bindings"]}


def _public_update(current: Mapping[str, Any] | None, update: Mapping[str, Any]) -> dict[str, Any]:
    if set(update) != {"schema_version"} or update["schema_version"] != _SETTINGS:
        raise ValueError("turn_memory bindings require local machine-config")
    return _normalize(current or {"schema_version": _SETTINGS, "bindings": []})


def turn_memory_machine_configuration_namespace() -> MachineConfigurationNamespace:
    return MachineConfigurationNamespace(
        namespace="turn_memory",
        schema_versions=frozenset({_SETTINGS}),
        normalize=_normalize,
        project_public=lambda value: {"schema_version": _SETTINGS, "binding_count": len(value["bindings"])},
        apply_public_update=_public_update,
        local_only_fields=frozenset({"bindings"}),
        apply_local_update=lambda current, update: _normalize(
            {"schema_version": _SETTINGS, **(current or {}), **update}
        ),
        title="Turn memory",
        description="Local operator bindings for optional agent-scoped recall and capture.",
        documentation={"path": "loopx/capabilities/turn_memory/README.md"},
        default_configuration={"schema_version": _SETTINGS, "bindings": []},
    )


@dataclass(frozen=True)
class Binding:
    root: Path
    goal_id: str
    goal_instance_id: str | None
    agent_id: str
    extension_id: str
    source: str
    registry_path: Path | None = None

    def is_current(self) -> bool:
        """A pending observation cannot follow a changed grant or a recreated Goal."""
        return self == configured_binding(
            self.root, self.goal_id, self.agent_id, self.source,
            registry_path=self.registry_path, goal_instance_id=self.goal_instance_id,
        )


def configured_binding(
    root: Path, goal_id: str, agent_id: str, source: str, *,
    registry_path: Path | None = None, goal_instance_id: str | None = None,
) -> Binding | None:
    """Read only the selected namespace. A legacy binding never follows a recreated Goal."""
    from ..machine_configuration.builtins import build_builtin_machine_configuration_registry
    from ..machine_configuration.store import read_machine_configuration

    if not goal_id or not agent_id:
        return None
    try:
        stored = read_machine_configuration(
            root, registry=build_builtin_machine_configuration_registry(), namespace_ids=("turn_memory",),
        )
        settings = (stored or {}).get("namespaces", {}).get("turn_memory", {})
        for entry in settings.get("bindings", []):
            if (entry["goal_id"], entry["agent_id"]) != (goal_id, agent_id):
                continue
            if not (entry["recall"] if source == "recall" else source in entry["capture"]):
                return None
            if registry_path is not None:
                from ...agent_registry import load_current_goal_from_registry, registered_agent_ids_for_goal

                goal = load_current_goal_from_registry(registry_path, goal_id)
                if not goal or agent_id not in registered_agent_ids_for_goal(goal):
                    return None
                goal_instance_id = goal.get("goal_instance_id")
            if goal_instance_id == entry["goal_instance_id"]:
                return Binding(root, goal_id, goal_instance_id, agent_id, entry["extension_id"], source, registry_path)
    except Exception:  # Unreadable consent disables only this optional observation.
        return None
    return None
