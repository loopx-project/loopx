from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]


def _run_fresh(code: str) -> dict[str, object]:
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"LOOPX_RUNTIME_ROOT", "CODEX_HOME"}
    }
    env["PYTHONPATH"] = str(REPO_ROOT)
    env["PYTHONSAFEPATH"] = "1"
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_importing_support_control_modules_defers_heavy_runtime_dependencies() -> None:
    result = _run_fresh(
        """
import json, sys
from loopx.cli_commands import (
    support_control,
    support_control_chat,
    support_control_chat_endpoint,
)

forbidden = [
    "loopx.chat",
    "loopx.chat.endpoints",
    "loopx.chat.server_defaults",
    "loopx.cli_runtime",
    "loopx.dashboard_launcher",
    "loopx.heartbeat_prequota",
    "loopx.history",
    "loopx.hosts.kiro_cli",
    "loopx.paths",
    "loopx.registry",
    "loopx.runtime_activation",
    "loopx.status_server",
    "loopx.cli_commands.support_control_backup",
    "loopx.cli_commands.support_control_heartbeat",
    "loopx.cli_commands.support_control_promotion",
    "loopx.cli_commands.support_control_supervisor",
    "loopx.cli_commands.support_control_update",
]
print(json.dumps({
    "has_serve_status": "serve-status" in support_control.SUPPORT_CONTROL_COMMANDS,
    "has_supervisor_observe": "supervisor-observe" in support_control.SUPPORT_CONTROL_COMMANDS,
    "chat_options_callable": callable(support_control_chat.chat_server_options),
    "endpoint_handler_callable": callable(
        support_control_chat_endpoint.handle_chat_endpoint_command
    ),
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}))
"""
    )
    assert result["has_serve_status"] is True
    assert result["has_supervisor_observe"] is True
    assert result["chat_options_callable"] is True
    assert result["endpoint_handler_callable"] is True
    assert result["loaded_forbidden"] == []


def test_support_control_lazy_reexports_preserve_identity() -> None:
    from loopx import registry, status_server
    from loopx.chat import endpoints as chat_endpoints
    from loopx.chat import server_defaults
    from loopx.cli_commands import (
        support_control,
        support_control_chat,
        support_control_chat_endpoint,
    )

    assert support_control.serve_status is status_server.serve_status
    assert support_control.inspect_registry is registry.inspect_registry
    assert support_control_chat.DEFAULT_CHAT_PORT == server_defaults.DEFAULT_CHAT_PORT
    assert (
        support_control_chat_endpoint.AgentEndpointRegistry
        is chat_endpoints.AgentEndpointRegistry
    )
    for mod in (support_control, support_control_chat, support_control_chat_endpoint):
        try:
            getattr(mod, "__nonexistent_support_control_symbol__")
        except AttributeError:
            pass
        else:
            raise AssertionError("unknown attribute must raise AttributeError")
