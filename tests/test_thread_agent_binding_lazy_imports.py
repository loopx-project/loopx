from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]


def _run_fresh(code: str, *, extra_env: dict[str, str] | None = None) -> dict[str, object]:
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"LOOPX_RUNTIME_ROOT", "CODEX_HOME"}
    }
    env["PYTHONPATH"] = str(REPO_ROOT)
    env["PYTHONSAFEPATH"] = "1"
    if extra_env:
        env.update(extra_env)
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_importing_thread_agent_binding_and_host_thread_defers_heavy_modules() -> None:
    result = _run_fresh(
        """
import argparse, json, sys
from loopx.cli_commands._host_thread import (
    HOST_THREAD_ID_ENV,
    ambient_host_thread_id,
    current_host_thread_id,
)

args = argparse.Namespace(thread_id=None, host_surface="codex-app")
forbidden = [
    "loopx.history",
    "loopx.registry",
    "loopx.control_plane.projects.registry_codec",
    "loopx.control_plane.todos.contract",
]
print(json.dumps({
    "env_count": len(HOST_THREAD_ID_ENV),
    "ambient": ambient_host_thread_id("codex-app"),
    "current": current_host_thread_id(args),
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}))
""",
        extra_env={"CODEX_THREAD_ID": "thread-demo-123"},
    )
    assert result["env_count"] >= 9
    assert result["ambient"] == "thread-demo-123"
    assert result["current"] == "thread-demo-123"
    assert result["loaded_forbidden"] == []


def test_thread_agent_binding_lazy_wrappers_remain_callable() -> None:
    from loopx import thread_agent_binding

    assert thread_agent_binding.normalize_todo_claimed_by("peer-a") == "peer-a"
    assert thread_agent_binding.find_registry_goal({"goals": [{"id": "g1"}]}, "g1") == {"id": "g1"}
    assert list(thread_agent_binding.registry_goals({"goals": [{"id": "g1"}]})) == [{"id": "g1"}]
