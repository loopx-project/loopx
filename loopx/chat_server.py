"""Deprecated Chat launcher. Import from loopx.chat.server instead."""

from __future__ import annotations

import warnings

from .chat import server as _server
from .chat.server import serve_chat as serve_chat

__all__ = [name for name in vars(_server) if not name.startswith("_")]


if not globals().get("_deprecation_warning_emitted", False):
    warnings.warn(
        "loopx.chat_server is deprecated. Use loopx.chat.server.",
        DeprecationWarning,
        stacklevel=2,
    )
    _deprecation_warning_emitted = True


def __getattr__(name: str) -> object:
    return getattr(_server, name)


def __dir__() -> list[str]:
    return sorted(set(dir(_server)) | set(globals()))
