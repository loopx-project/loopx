from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .scanner import (
        RULES,
        SCHEMA_VERSION,
        ScanHit,
        ScanResult,
        compact_json,
        scan_git_diff,
        scan_paths,
        scan_texts,
    )

__all__ = [
    "RULES",
    "SCHEMA_VERSION",
    "ScanHit",
    "ScanResult",
    "compact_json",
    "scan_git_diff",
    "scan_paths",
    "scan_texts",
]


def __getattr__(name: str) -> Any:
    if name not in __all__:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(".scanner", __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
