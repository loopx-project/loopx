"""Compatibility entrypoint forwarding ``loopx.zcode_goal_mode.bridge`` to ``loopx.hosts.zcode_goal_mode.bridge``."""

from __future__ import annotations

from pathlib import Path
import sys

if __package__ in (None, ""):
    _PACKAGE_PARENT = Path(__file__).resolve().parents[2]
    if str(_PACKAGE_PARENT) not in sys.path:
        sys.path.insert(0, str(_PACKAGE_PARENT))

from loopx.hosts.zcode_goal_mode import bridge as _target


def __getattr__(name: str) -> object:
    return getattr(_target, name)


def __dir__() -> list[str]:
    return sorted(dir(_target))


if __name__ == "__main__":
    raise SystemExit(_target._validate_main())
