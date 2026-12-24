"""OpenViking subprocess provider for the semantic-preference capability."""

from __future__ import annotations

from importlib import import_module


def __getattr__(name: str) -> object:
    if name == "provider":
        return import_module(".provider", __name__)
    if name in {"main", "run"}:
        return getattr(import_module(".provider", __name__), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))


__all__ = ["main", "run"]
