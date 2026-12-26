"""Optional OpenViking archive implementation for periodic-report."""

from __future__ import annotations

from importlib import import_module

_ACTIVATION_EXPORTS = frozenset(
    {
        "OPENVIKING_PERIODIC_REPORT_EXTENSION_ID",
        "OPENVIKING_PERIODIC_REPORT_PERMISSION",
        "PERIODIC_REPORT_SINK_PROTOCOL",
        "resolve_openviking_periodic_report_activation",
        "validate_openviking_periodic_report_activation",
    }
)


def __getattr__(name: str) -> object:
    if name in _ACTIVATION_EXPORTS:
        return getattr(import_module(".activation", __name__), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_ACTIVATION_EXPORTS))


__all__ = [
    "OPENVIKING_PERIODIC_REPORT_EXTENSION_ID",
    "OPENVIKING_PERIODIC_REPORT_PERMISSION",
    "PERIODIC_REPORT_SINK_PROTOCOL",
    "resolve_openviking_periodic_report_activation",
    "validate_openviking_periodic_report_activation",
]
