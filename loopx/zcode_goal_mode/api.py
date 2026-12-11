"""Compatibility shim forwarding ``loopx.zcode_goal_mode.api`` to ``loopx.hosts.zcode_goal_mode.api``."""

from __future__ import annotations

from ..hosts.zcode_goal_mode import api as _target


def __getattr__(name: str) -> object:
    return getattr(_target, name)


def __dir__() -> list[str]:
    return sorted(dir(_target))
