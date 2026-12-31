from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]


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


def test_importing_todo_list_and_todo_event_defers_heavy_modules() -> None:
    result = _run_fresh(
        """
import json, sys
import loopx.cli_commands.todo_event as todo_event
import loopx.cli_commands.todo_list as todo_list

forbidden = [
    "loopx.control_plane.todos.markdown",
    "loopx.control_plane.todos.list_readback",
    "loopx.control_plane.todos.contract",
    "loopx.cli_rollout",
    "loopx.command_invocation",
    "loopx.file_lock",
    "loopx.cli_commands.todo_argument_validation",
]
print(json.dumps({
    "list_callable": callable(todo_list.handle_todo_list_command),
    "event_callable": callable(todo_event.append_todo_rollout_event),
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}))
"""
    )
    assert result["list_callable"] is True
    assert result["event_callable"] is True
    assert result["loaded_forbidden"] == []


def test_todo_list_json_dispatch_defers_markdown_and_error_recovery_modules(tmp_path: Path) -> None:
    result = _run_fresh(
        f"""
import argparse, json, sys
from pathlib import Path
from loopx.cli_commands.todo_list import handle_todo_list_command
from loopx.cli_commands.todo_registration import register_todo_command

parser = argparse.ArgumentParser()
subparsers = parser.add_subparsers(dest="command")
register_todo_command(
    subparsers,
    lambda sub: sub.add_argument("--format", choices=("markdown", "json"), default="markdown"),
)
args = parser.parse_args(["todo", "list", "--goal-id", "demo-goal", "--status", "open", "--format", "json"])
before = set(sys.modules)
captured = []
rc = handle_todo_list_command(
    args,
    registry_path=Path({str(tmp_path / 'registry.json')!r}),
    runtime_root_arg=str(Path({str(tmp_path / 'runtime')!r})),
    print_payload=lambda payload, _fmt, _render: captured.append(payload),
    append_cli_rollout_event=lambda *_args, **_kwargs: None,
    format_name="json",
    list_reader=lambda **_kwargs: {{"ok": True, "todos": []}},
)
loaded_during_dispatch = set(sys.modules) - before
forbidden = [
    "loopx.control_plane.todos.markdown",
    "loopx.control_plane.todos.list_readback",
    "loopx.cli_rollout",
    "loopx.command_invocation",
    "loopx.file_lock",
]
print(json.dumps({{
    "rc": rc,
    "ok": bool(captured and captured[0].get("ok")),
    "loaded_forbidden": [mod for mod in forbidden if mod in loaded_during_dispatch],
}}))
"""
    )
    assert result["rc"] == 0
    assert result["ok"] is True
    assert result["loaded_forbidden"] == []
