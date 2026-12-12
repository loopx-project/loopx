"""Compatibility entrypoint forwarding ``loopx.kunluncode_goal_mode.server`` to ``loopx.hosts.kunluncode_goal_mode.server``."""

from __future__ import annotations

from pathlib import Path
import sys

if __package__ in (None, ""):
    _PACKAGE_PARENT = Path(__file__).resolve().parents[2]
    if str(_PACKAGE_PARENT) not in sys.path:
        sys.path.insert(0, str(_PACKAGE_PARENT))

from loopx.hosts.kunluncode_goal_mode import server as _target
from loopx.hosts.kunluncode_goal_mode.server import main


def __getattr__(name: str) -> object:
    return getattr(_target, name)


def __dir__() -> list[str]:
    return sorted(set(dir(_target)) | {"main"})


if __name__ == "__main__":
    main()
