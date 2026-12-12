#!/usr/bin/env python3
"""Compatibility entrypoint forwarding ``loopx.claude_goal_mode.statusline.goal_status`` to ``loopx.hosts.claude_goal_mode.statusline.goal_status``."""

from __future__ import annotations

from pathlib import Path
import sys

if __package__ in (None, ""):
    _PACKAGE_PARENT = Path(__file__).resolve().parents[3]
    if str(_PACKAGE_PARENT) not in sys.path:
        sys.path.insert(0, str(_PACKAGE_PARENT))

from loopx.hosts.claude_goal_mode.statusline import goal_status as _target


def __getattr__(name: str) -> object:
    return getattr(_target, name)


def __dir__() -> list[str]:
    return sorted(dir(_target))


if __name__ == "__main__":
    _target.pin_utf8_stdio()
    raise SystemExit(_target.main())
