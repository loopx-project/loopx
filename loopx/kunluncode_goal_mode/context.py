"""Compatibility shim forwarding ``loopx.kunluncode_goal_mode.context`` to ``loopx.hosts.kunluncode_goal_mode.context``."""

from __future__ import annotations

from ..hosts.kunluncode_goal_mode import context as _target


def __getattr__(name: str) -> object:
    return getattr(_target, name)


def __dir__() -> list[str]:
    return sorted(dir(_target))
