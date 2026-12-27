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


def test_importing_dash_cluster_defers_heavy_runtime_modules() -> None:
    result = _run_fresh(
        """
import json, sys
from loopx import dash_server, dashboard_launcher
from loopx.cli_commands import dash

forbidden = [
    "loopx.chat",
    "loopx.chat.server_defaults",
    "loopx.command_invocation",
    "loopx.control_plane.coordination.local_authority",
    "loopx.hosts.kiro_cli",
    "loopx.presentation.projections.session_dash",
    "loopx.presentation.public_safety",
    "loopx.presentation.renderers.session_dash_html",
    "loopx.release_manifest",
    "loopx.status",
]
print(json.dumps({
    "dash_command": dash.DASH_COMMAND,
    "dash_port": dash_server.DEFAULT_DASH_PORT,
    "chat_path": dashboard_launcher.DASHBOARD_CHAT_PATH,
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}))
"""
    )
    assert result["dash_command"] == "dash"
    assert result["dash_port"] == 8767
    assert result["chat_path"] == "/chat/"
    assert result["loaded_forbidden"] == []


def test_dash_cluster_lazy_reexports_preserve_identity() -> None:
    from loopx import dash_server, dashboard_launcher, release_manifest, status
    from loopx.chat import server_defaults
    from loopx.cli_commands import dash
    from loopx.hosts import kiro_cli

    assert dash.collect_status is status.collect_status
    assert dash_server.collect_status is status.collect_status
    assert dashboard_launcher.DEFAULT_CHAT_HOST == server_defaults.DEFAULT_CHAT_HOST
    assert dashboard_launcher.DEFAULT_CHAT_PORT == server_defaults.DEFAULT_CHAT_PORT
    assert dashboard_launcher.KIRO_CLI_BIN == kiro_cli.KIRO_CLI_BIN
    assert (
        dashboard_launcher.release_runtime_identity
        is release_manifest.release_runtime_identity
    )
    for mod in (dash, dash_server, dashboard_launcher):
        try:
            getattr(mod, "__nonexistent_dash_symbol__")
        except AttributeError:
            pass
        else:
            raise AssertionError("unknown attribute must raise AttributeError")
