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


def test_importing_worker_bridge_cli_defers_chat_and_attached_session_modules() -> None:
    result = _run_fresh(
        """
import argparse, json, sys
from loopx.cli_commands import worker_bridge

parser = argparse.ArgumentParser()
subparsers = parser.add_subparsers(dest="command")
worker_bridge.register_worker_bridge_commands(subparsers, lambda _p: None)

forbidden = [
    "loopx.attached_session",
    "loopx.chat",
    "loopx.chat.store",
    "loopx.paths",
    "loopx.registry",
    "loopx.control_plane.effect_runtime",
    "loopx.control_plane.collaboration",
]
print(json.dumps({
    "commands": sorted(worker_bridge.WORKER_BRIDGE_COMMANDS),
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}))
"""
    )
    assert "contract" in result["commands"]
    assert "attached-session-bind" in result["commands"]
    assert result["loaded_forbidden"] == []


def test_worker_bridge_cli_lazy_reexports_preserve_identity() -> None:
    from loopx import attached_session, paths
    from loopx.chat import store as chat_store
    from loopx.cli_commands import worker_bridge

    assert worker_bridge.ChatSessionStore is chat_store.ChatSessionStore
    assert worker_bridge.CHAT_SESSION_MODE_ATTACHED == chat_store.CHAT_SESSION_MODE_ATTACHED
    assert (
        worker_bridge.bind_attached_agent_session
        is attached_session.bind_attached_agent_session
    )
    assert worker_bridge.resolve_runtime_root is paths.resolve_runtime_root
    try:
        getattr(worker_bridge, "__nonexistent_worker_bridge_symbol__")
    except AttributeError:
        pass
    else:
        raise AssertionError("unknown attribute must raise AttributeError")
