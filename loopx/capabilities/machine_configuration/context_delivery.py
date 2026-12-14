"""Registered machine settings for the existing native Codex transport."""
from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .contract import MachineConfigurationNamespace


CONTEXT_DELIVERY_MACHINE_SCHEMA = "context_delivery_machine_defaults_v0"
INDEPENDENT_CONTEXT_SCHEMA = "context_delivery_machine_defaults_v1"


def normalize_context_delivery_machine_defaults(raw: Mapping[str, Any]) -> dict[str, Any]:
    keys = set(raw)
    if not ({"schema_version", "mode"} <= keys <= {"schema_version", "mode", "delta_delivery", "antigravity_mode"}) or (
        raw.get("schema_version") not in (CONTEXT_DELIVERY_MACHINE_SCHEMA, INDEPENDENT_CONTEXT_SCHEMA)
    ):
        raise ValueError("context_delivery requires its schema_version and mode")
    if raw["schema_version"] == INDEPENDENT_CONTEXT_SCHEMA and "delta_delivery" not in raw:
        raise ValueError("independent context preferences require delta_delivery")
    antigravity_mode = raw.get("antigravity_mode", "on")
    delta = raw.get("delta_delivery", "auto")
    if (raw["mode"] not in ("off", "on") or antigravity_mode not in ("off", "on")
            or delta not in ("off", "auto")):
        raise ValueError("context_delivery mode and antigravity_mode must be off/on; delta_delivery off/auto")
    return {
        "schema_version": raw["schema_version"],
        "mode": raw["mode"],
        "delta_delivery": delta,
        **({"antigravity_mode": antigravity_mode} if "antigravity_mode" in raw else {}),
    }


def _public_context_preferences(value: Mapping[str, Any]) -> dict[str, Any]:
    # Older editors saved an implicit auto even when the master switch was off.
    if value["schema_version"] == CONTEXT_DELIVERY_MACHINE_SCHEMA and value["mode"] == "off":
        return {**value, "delta_delivery": "off"}
    return dict(value)


def read_context_delivery_defaults(runtime_root: Path) -> tuple[dict[str, Any], bool]:
    """Return effective machine preferences and whether the namespace was absent."""
    from .builtins import build_builtin_machine_configuration_registry
    from .store import read_machine_configuration

    registry = build_builtin_machine_configuration_registry()
    config = read_machine_configuration(runtime_root, registry=registry, namespace_ids=("context_delivery",))
    saved = (config or {}).get("namespaces", {}).get("context_delivery")
    if saved is None:
        return registry.resolve("context_delivery").public_descriptor()["configuration_template"], True
    return _public_context_preferences(saved), False


def context_delivery_machine_configuration_namespace() -> MachineConfigurationNamespace:
    return MachineConfigurationNamespace(
        namespace="context_delivery",
        schema_versions=frozenset({CONTEXT_DELIVERY_MACHINE_SCHEMA, INDEPENDENT_CONTEXT_SCHEMA}),
        normalize=normalize_context_delivery_machine_defaults,
        project_public=_public_context_preferences,
        apply_public_update=lambda current, update: {**dict(current or {}), **dict(update)},
        title="Progressive context",
        description=(
            "Read current requirements before expandable supporting material on every host (`mode`). "
            "Supported continuity hosts may reuse unchanged context across turns. "
            "Completed Codex reads use an explicit native-hook continuity assumption. "
            "A saved preference does not establish host readiness or actual delta use."
        ),
        documentation={"path": "docs/reference/required-work-context.md#machine-default"},
        default_configuration={
            "schema_version": INDEPENDENT_CONTEXT_SCHEMA,
            "mode": "on",
            "delta_delivery": "auto",
        },
    )
