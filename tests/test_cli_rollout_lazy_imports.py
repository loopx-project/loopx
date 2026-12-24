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


def test_importing_cli_rollout_defers_registry_paths_and_event_log() -> None:
    result = _run_fresh(
        """
import json, sys
from loopx import cli_rollout

fields = cli_rollout.turn_rollout_identity_fields(goal_ref=None, include_todo=True)
noop = cli_rollout.append_cli_rollout_event(
    {"ok": False, "goal_id": "demo-goal"},
    registry_path=cli_rollout.Path("registry.json"),
    runtime_root_arg=None,
    event_kind="todo_update",
)
forbidden = [
    "loopx.control_plane.projects.registry_codec",
    "loopx.paths",
    "loopx.rollout_event_log",
]
print(json.dumps({
    "fields": fields,
    "noop_ok": noop.get("ok"),
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}))
"""
    )
    assert result["fields"] == ["goal_id", "event_kind", "agent_id", "todo_id", "run_id"]
    assert result["noop_ok"] is False
    assert result["loaded_forbidden"] == []


def test_cli_rollout_preserves_monkeypatch_and_exception_reexport(monkeypatch, tmp_path: Path) -> None:
    from loopx import cli_rollout, rollout_event_log

    assert cli_rollout.RolloutAppendPreconditionChanged is rollout_event_log.RolloutAppendPreconditionChanged
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        cli_rollout,
        "append_rollout_event_once",
        lambda _path, event, **_kw: (calls.append(event) or event, True),
    )
    payload = {"ok": True, "goal_id": "demo-goal", "runtime_root": str(tmp_path)}
    out = cli_rollout.append_cli_rollout_event(
        payload,
        registry_path=tmp_path / "registry.json",
        runtime_root_arg=str(tmp_path),
        event_kind="todo_update",
        idempotency_fields=["goal_id", "event_kind"],
    )
    assert len(calls) == 1
    assert out["rollout_event"]["appended"] is True
