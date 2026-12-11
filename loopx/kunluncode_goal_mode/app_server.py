"""Compatibility shim forwarding ``loopx.kunluncode_goal_mode.app_server`` to ``loopx.hosts.kunluncode_goal_mode.app_server``."""

from __future__ import annotations

from ..hosts.kunluncode_goal_mode import app_server as _target


def __getattr__(name: str) -> object:
    return getattr(_target, name)


def __dir__() -> list[str]:
    return sorted(dir(_target))
