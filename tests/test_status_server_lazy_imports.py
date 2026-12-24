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


def test_importing_status_server_defers_heavy_runtime_dependencies() -> None:
    result = _run_fresh(
        """
import json, sys
from loopx import status_server

forbidden = [
    "loopx.control_plane.effect_runtime",
    "loopx.control_plane.goals.configure_goal_service",
    "loopx.control_plane.status.ssh_host_catalog",
    "loopx.capabilities.multi_subagent",
    "loopx.capabilities.periodic_report.workspace",
    "loopx.extensions.presentation",
    "loopx.extensions.runtime",
    "loopx.feedback",
    "loopx.history",
    "loopx.materials",
    "loopx.paths",
    "loopx.release_manifest",
    "loopx.status",
]
print(json.dumps({
    "host": status_server.DEFAULT_STATUS_HOST,
    "port": status_server.DEFAULT_STATUS_PORT,
    "ssh_path": status_server.DEFAULT_SSH_HOSTS_PATH,
    "loopback_ok": status_server.is_loopback_host("127.0.0.1"),
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}))
"""
    )
    assert result["host"] == "127.0.0.1"
    assert result["port"] == 8765
    assert result["ssh_path"] == "/ssh-hosts"
    assert result["loopback_ok"] is True
    assert result["loaded_forbidden"] == []


def test_status_server_lazy_reexports_preserve_identity() -> None:
    from loopx import feedback, history, paths, release_manifest, status, status_server
    from loopx.control_plane.status import ssh_host_catalog

    assert status_server.DEFAULT_SSH_HOSTS_PATH == ssh_host_catalog.SSH_HOST_CATALOG_PATH
    assert status_server.collect_status is status.collect_status
    assert status_server.load_registry is history.load_registry
    assert status_server.resolve_runtime_root is paths.resolve_runtime_root
    assert status_server.append_human_reward is feedback.append_human_reward
    assert status_server.release_runtime_identity is release_manifest.release_runtime_identity
    try:
        getattr(status_server, "__nonexistent_status_server_symbol__")
    except AttributeError:
        pass
    else:
        raise AssertionError("unknown attribute must raise AttributeError")
