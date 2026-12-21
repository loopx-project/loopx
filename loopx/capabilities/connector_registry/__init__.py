"""Unified public-connector registry for LoopX.

Manages the supported / pending public connectors (layered L0-L5, see the
finance research docs/16 blueprint), their value tiers, usage counters, and an
evolving value-priority ranking so any consumer can discover and rank
connectors in one place.
"""

from importlib import import_module
from typing import Any

__all__ = [
    "BUILTIN_CONNECTOR_CATALOG",
    "CONNECTOR_REGISTRY_CATALOG_ENTRY",
    "CONNECTOR_REGISTRY_SCHEMA_VERSION",
    "default_registry_path",
    "list_connectors",
    "load_connector_registry",
    "rank_connectors",
    "record_connector_use",
    "register_connector",
    "save_connector_registry",
]

_EXPORTS: dict[str, str] = {
    "BUILTIN_CONNECTOR_CATALOG": "core",
    "CONNECTOR_REGISTRY_CATALOG_ENTRY": "catalog_entry",
    "CONNECTOR_REGISTRY_SCHEMA_VERSION": "core",
    "default_registry_path": "core",
    "list_connectors": "core",
    "load_connector_registry": "core",
    "rank_connectors": "core",
    "record_connector_use": "core",
    "register_connector": "core",
    "save_connector_registry": "core",
}


def __getattr__(name: str) -> Any:
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(f".{module}", __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
