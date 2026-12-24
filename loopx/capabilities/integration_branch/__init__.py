"""Local integration-branch reconciliation."""

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .core import (
        configure_integration_branch,
        integration_branch_status,
        sync_integration_branch,
    )

__all__ = [
    "configure_integration_branch",
    "integration_branch_status",
    "sync_integration_branch",
]


def __getattr__(name: str) -> Any:
    if name not in __all__:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(".core", __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
