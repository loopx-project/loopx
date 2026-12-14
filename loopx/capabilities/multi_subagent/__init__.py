"""Bounded multi-subagent host integration helpers."""

from importlib import import_module
from typing import Any

__all__ = [
    "apply_codex_subagent_capacity",
    "plan_codex_subagent_capacity",
    "public_codex_host_capacity",
]


def __getattr__(name: str) -> Any:
    # Reading native child receipts does not require Codex capacity management.
    if name not in __all__:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(".codex_host_capacity", __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
