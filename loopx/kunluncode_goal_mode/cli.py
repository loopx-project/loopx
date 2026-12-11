"""Compatibility entrypoint forwarding ``loopx.kunluncode_goal_mode.cli`` to ``loopx.hosts.kunluncode_goal_mode.cli``."""

from __future__ import annotations

from ..hosts.kunluncode_goal_mode import cli as _target
from ..hosts.kunluncode_goal_mode.cli import main


def __getattr__(name: str) -> object:
    return getattr(_target, name)


def __dir__() -> list[str]:
    return sorted(set(dir(_target)) | {"main"})


if __name__ == "__main__":
    raise SystemExit(main())
