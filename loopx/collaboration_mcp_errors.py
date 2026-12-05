"""Translate recoverable mailbox failures into agent-facing MCP errors."""

from __future__ import annotations

import json
from functools import wraps
from typing import TYPE_CHECKING, cast

from .control_plane.collaboration.peers import InboxReadResponseAmbiguous
from .file_lock import LockAcquireTimeoutError

if TYPE_CHECKING:
    from mcp.server.fastmcp import FastMCP


def mailbox_tool(server: FastMCP, **options):
    register_tool = server.tool(**options)

    def register(function):
        @wraps(function)
        def call(*args, **kwargs):
            try:
                return function(*args, **kwargs)
            except InboxReadResponseAmbiguous as exc:
                from mcp.server.fastmcp.exceptions import ToolError

                raise ToolError(json.dumps(exc.result, ensure_ascii=False)) from exc
            except LockAcquireTimeoutError as exc:
                from mcp.server.fastmcp.exceptions import ToolError

                action = cast(dict[str, object], exc.incident["operator_action"])
                raise ToolError(json.dumps({
                    "ok": False,
                    "error_code": exc.code,
                    "error": "Mailbox lock acquisition timed out. Follow the recovery mode before repeating the same operation.",
                    "operator_action": {key: action[key] for key in ("action", "required", "retry_mode")},
                })) from exc

        return register_tool(call)

    return register
