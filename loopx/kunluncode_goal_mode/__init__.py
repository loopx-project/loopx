"""Compatibility shim forwarding ``loopx.kunluncode_goal_mode`` to ``loopx.hosts.kunluncode_goal_mode``."""

from __future__ import annotations

import importlib
import warnings

from ..hosts import kunluncode_goal_mode as _target

_SUBMODULES = frozenset(
    {"app_server", "cli", "context", "control_plane", "guards", "runtime", "server"}
)
__all__ = ["DEFAULT_AGENT_ID", "MCP_SERVER_NAME"]


# Reloads reuse this module's namespace.
if not globals().get("_deprecation_warning_emitted", False):
    warnings.warn(
        "loopx.kunluncode_goal_mode is deprecated. Use loopx.hosts.kunluncode_goal_mode.",
        DeprecationWarning,
        stacklevel=2,
    )
    _deprecation_warning_emitted = True


def __getattr__(name: str) -> object:
    if name in _SUBMODULES:
        return importlib.import_module(f"loopx.hosts.kunluncode_goal_mode.{name}")
    return getattr(_target, name)


def __dir__() -> list[str]:
    return sorted(set(dir(_target)) | _SUBMODULES)
