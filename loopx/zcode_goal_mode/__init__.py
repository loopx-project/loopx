"""Compatibility shim forwarding ``loopx.zcode_goal_mode`` to ``loopx.hosts.zcode_goal_mode``."""

from __future__ import annotations

import importlib
import warnings

from ..hosts import zcode_goal_mode as _target

_SUBMODULES = frozenset({"api", "bridge", "diagnostics"})
__all__ = [
    "DEFAULT_ZCODE_HOME",
    "SKILLS_ROOT_LABEL",
    "SKILLS_SUBDIR",
    "ZCODE_HOME_ENV",
    "ZCODE_INSTALL_SURFACE",
    "native_goal_activation",
    "zcode_home",
]


# Reloads reuse this module's namespace.
if not globals().get("_deprecation_warning_emitted", False):
    warnings.warn(
        "loopx.zcode_goal_mode is deprecated. Use loopx.hosts.zcode_goal_mode.",
        DeprecationWarning,
        stacklevel=2,
    )
    _deprecation_warning_emitted = True


def __getattr__(name: str) -> object:
    if name in _SUBMODULES:
        return importlib.import_module(f"loopx.hosts.zcode_goal_mode.{name}")
    return getattr(_target, name)


def __dir__() -> list[str]:
    return sorted(set(dir(_target)) | _SUBMODULES)
