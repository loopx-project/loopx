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


def test_importing_attached_session_and_usage_ping_defers_heavy_modules() -> None:
    result = _run_fresh(
        """
import json, sys
from loopx import attached_session, usage_ping

forbidden = [
    "loopx.chat",
    "loopx.chat.store",
    "loopx.control_plane.effect_runtime",
    "loopx.control_plane.collaboration",
    "loopx.control_plane.projects.registry_codec",
    "loopx.control_plane.todos.contract",
    "loopx.control_plane.runtime.node_probe",
    "loopx.file_lock",
    "loopx.paths",
    "loopx.registry",
    "loopx.thread_agent_binding",
]
print(json.dumps({
    "schema": attached_session.ATTACHED_SESSION_BROKER_SCHEMA_VERSION,
    "state_filename": usage_ping.STATE_FILENAME,
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}))
"""
    )
    assert result["schema"] == "loopx_attached_agent_session_broker_v0"
    assert result["state_filename"] == "usage-ping.json"
    assert result["loaded_forbidden"] == []


def test_attached_session_and_usage_ping_lazy_exports_remain_compatible() -> None:
    from loopx import attached_session, usage_ping
    from loopx.chat import store as chat_store
    from loopx.control_plane.runtime import node_probe

    assert attached_session.CHAT_SESSION_MODE_ATTACHED == chat_store.CHAT_SESSION_MODE_ATTACHED
    assert usage_ping.NODE_BIN_ENV_VAR == node_probe.NODE_BIN_ENV_VAR
    assert callable(usage_ping.select_default_runtime_root)
