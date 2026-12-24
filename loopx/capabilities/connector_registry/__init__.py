"""Unified public-connector registry for LoopX.

Manages the supported / pending public connectors (layered L0-L5, see the
finance research docs/16 blueprint), their value tiers, usage counters, and an
evolving value-priority ranking so any consumer can discover and rank
connectors in one place.
"""

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .catalog_entry import CONNECTOR_REGISTRY_CATALOG_ENTRY
    from .core import (
        BUILTIN_CONNECTOR_CATALOG,
        CONNECTOR_REGISTRY_SCHEMA_VERSION,
        default_registry_path,
        list_connectors,
        load_connector_registry,
        rank_connectors,
        record_connector_use,
        register_connector,
        save_connector_registry,
    )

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

_EXPORT_MODULES = {
    "CONNECTOR_REGISTRY_CATALOG_ENTRY": ".catalog_entry",
    **dict.fromkeys(
        (
            "BUILTIN_CONNECTOR_CATALOG",
            "CONNECTOR_REGISTRY_SCHEMA_VERSION",
            "default_registry_path",
            "list_connectors",
            "load_connector_registry",
            "rank_connectors",
            "record_connector_use",
            "register_connector",
            "save_connector_registry",
        ),
        ".core",
    ),
}


def __getattr__(name: str) -> Any:
    module = _EXPORT_MODULES.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module, __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
