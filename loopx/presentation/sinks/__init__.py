"""External display sinks for LoopX presentation surfaces."""

from __future__ import annotations

from importlib import import_module


def __getattr__(name: str) -> object:
    if name == "periodic_report_openviking_sink_adapter":
        return getattr(import_module(".openviking_periodic_report", __name__), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))


__all__ = ["periodic_report_openviking_sink_adapter"]
