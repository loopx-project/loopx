from __future__ import annotations

import argparse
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


def test_importing_todo_cli_defers_heavy_runtime_modules() -> None:
    result = _run_fresh(
        """
import json, sys
import loopx.cli_commands.todo as todo_cli

forbidden = [
    "loopx.history",
    "loopx.control_plane.goals.planning_batch",
    "loopx.control_plane.goals.task_planning",
    "loopx.control_plane.todos.mutation_api",
    "loopx.control_plane.todos.completion_result",
    "loopx.control_plane.todos.provider_projection",
    "loopx.control_plane.quota.settlement",
    "loopx.control_plane.quota.heartbeat_receipt",
    "loopx.cli_commands.todo_recovery",
    "loopx.cli_commands.todo_settlement",
    "loopx.cli_commands.post_writeback",
]
print(json.dumps({
    "callable": callable(todo_cli.handle_todo_command),
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}))
"""
    )
    assert result["callable"] is True
    assert result["loaded_forbidden"] == []


def test_todo_list_dispatch_does_not_load_mutation_or_planning_modules(tmp_path: Path) -> None:
    result = _run_fresh(
        f"""
import argparse, json, sys
from pathlib import Path
from loopx.cli_commands import todo as todo_cli
from loopx.cli_commands.todo_registration import register_todo_command

parser = argparse.ArgumentParser()
subparsers = parser.add_subparsers(dest="command")
register_todo_command(
    subparsers,
    lambda sub: sub.add_argument("--format", choices=("markdown", "json"), default="markdown"),
)
args = parser.parse_args(["todo", "list", "--goal-id", "demo-goal", "--status", "open", "--format", "json"])
captured = []
todo_cli.list_goal_todos = lambda **_kwargs: {{"ok": True, "todos": []}}
rc = todo_cli.handle_todo_command(
    args,
    registry_path=Path({str(tmp_path / 'registry.json')!r}),
    runtime_root_arg=str(Path({str(tmp_path / 'runtime')!r})),
    print_payload=lambda payload, _fmt, _render: captured.append(payload),
    append_cli_rollout_event=lambda *_args, **_kwargs: None,
    format_name="json",
)
forbidden = [
    "loopx.history",
    "loopx.control_plane.goals.planning_batch",
    "loopx.control_plane.goals.task_planning",
    "loopx.control_plane.todos.mutation_api",
    "loopx.cli_commands.todo_recovery",
    "loopx.cli_commands.todo_settlement",
    "loopx.cli_commands.post_writeback",
]
print(json.dumps({{
    "rc": rc,
    "ok": bool(captured and captured[0].get("ok")),
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}}))
"""
    )
    assert result["rc"] == 0
    assert result["ok"] is True
    assert result["loaded_forbidden"] == []


def test_todo_cli_lazy_reexports_and_unknown_attr() -> None:
    from loopx.cli_commands import todo as todo_cli
    from loopx.cli_commands import todo_recovery, todo_settlement

    assert todo_cli._recover_todo_execution_once is todo_recovery._recover_todo_execution_once
    assert todo_cli._completion_settlement_error is todo_settlement._completion_settlement_error
    assert todo_cli._todo_settlement_plan is todo_settlement._todo_settlement_plan
    assert todo_cli._validated_replan_successor_obligation is todo_settlement._validated_replan_successor_obligation
    try:
        getattr(todo_cli, "__nonexistent_lazy_todo_symbol__")
    except AttributeError:
        pass
    else:
        raise AssertionError("unknown attribute must raise AttributeError")


def test_todo_cli_monkeypatch_list_goal_todos(monkeypatch, tmp_path: Path) -> None:
    from loopx.cli_commands import todo as todo_cli
    from loopx.cli_commands.todo_registration import register_todo_command

    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command")
    register_todo_command(
        subparsers,
        lambda sub: sub.add_argument("--format", choices=("markdown", "json"), default="markdown"),
    )
    args = parser.parse_args(["todo", "list", "--goal-id", "demo-goal", "--status", "open", "--format", "json"])
    printed: list[dict[str, object]] = []
    monkeypatch.setattr(todo_cli, "list_goal_todos", lambda **_kwargs: {"ok": True, "todos": []})
    rc = todo_cli.handle_todo_command(
        args,
        registry_path=tmp_path / "registry.json",
        runtime_root_arg=str(tmp_path / "runtime"),
        print_payload=lambda payload, _fmt, _render: printed.append(payload),
        append_cli_rollout_event=lambda *_args, **_kwargs: None,
        format_name="json",
    )
    assert rc == 0
    assert printed == [{"ok": True, "todos": []}]
