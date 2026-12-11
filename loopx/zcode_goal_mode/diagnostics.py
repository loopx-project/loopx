"""Compatibility shim forwarding ``loopx.zcode_goal_mode.diagnostics`` to ``loopx.hosts.zcode_goal_mode.diagnostics``."""

from __future__ import annotations

from ..hosts.zcode_goal_mode import diagnostics as _target


def __getattr__(name: str) -> object:
    return getattr(_target, name)


def __dir__() -> list[str]:
    return sorted(dir(_target))
