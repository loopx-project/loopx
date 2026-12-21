"""Local integration-branch reconciliation."""

from importlib import import_module
from typing import Any

__all__ = [
    "configure_integration_branch",
    "integration_branch_status",
    "sync_integration_branch",
]

_EXPORTS: frozenset[str] = frozenset(__all__)


def __getattr__(name: str) -> Any:
    if name not in _EXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(".core", __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | _EXPORTS)
