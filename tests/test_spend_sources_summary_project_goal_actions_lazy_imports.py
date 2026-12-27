from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def _run_probe(code: str) -> dict[str, object]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO_ROOT)
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)


def test_quota_registration_and_spend_sources_defer_todo_contract_import() -> None:
    probe = _run_probe(
        """
import argparse, json, sys
from loopx.cli_commands.quota_registration import register_quota_command
from loopx.cli_commands.quota_request import TODO_CONTINUATION_POLICY_CHOICES
parser = argparse.ArgumentParser()
sub = parser.add_subparsers(dest="command")
register_quota_command(sub)
loaded = sorted(
    name for name in (
        "loopx.control_plane.todos.contract",
        "loopx.control_plane.todos.text",
        "loopx.control_plane.effect_runtime",
        "loopx.control_plane.quota.error_codes",
        "loopx.public_safe_text",
        "loopx.status",
    )
    if name in sys.modules
)
from loopx.control_plane.todos.contract import TODO_CONTINUATION_POLICY_VALUES
print(json.dumps({
    "loaded": loaded,
    "choices_match": list(TODO_CONTINUATION_POLICY_CHOICES) == sorted(TODO_CONTINUATION_POLICY_VALUES),
}))
"""
    )
    assert probe["loaded"] == []
    assert probe["choices_match"] is True


def test_summary_all_import_and_branch_dispatch_stay_isolated() -> None:
    probe = _run_probe(
        """
import argparse, json, sys
from pathlib import Path
import loopx.cli_commands.summary_all as manager_cli

loaded_on_import = sorted(
    name for name in (
        "loopx.goal_portfolio",
        "loopx.global_risks",
        "loopx.global_todos",
        "loopx.summary_all",
        "loopx.cli_commands.global_lifecycle",
    )
    if name in sys.modules
)

manager_cli.build_global_todos = lambda **_kwargs: {"ok": True, "todos": []}
manager_cli.render_global_todos_markdown = lambda _payload: "ok"
args = argparse.Namespace(command="global-todos", agent_id=None, limit=5, format="json")
rc = manager_cli.handle_summary_all_command(
    args,
    registry_path=Path("registry.json"),
    runtime_root_arg=None,
    output_format=lambda _a: "json",
    print_payload=lambda _p, _f, _r: None,
)
loaded_after_todos = sorted(
    name for name in (
        "loopx.goal_portfolio",
        "loopx.global_risks",
        "loopx.summary_all",
        "loopx.cli_commands.global_lifecycle",
    )
    if name in sys.modules
)
print(json.dumps({
    "rc": rc,
    "loaded_on_import": loaded_on_import,
    "loaded_after_todos": loaded_after_todos,
}))
"""
    )
    assert probe["rc"] == 0
    assert probe["loaded_on_import"] == []
    assert probe["loaded_after_todos"] == []


def test_goal_actions_and_project_registration_defer_heavy_imports() -> None:
    probe = _run_probe(
        """
import argparse, json, sys
from loopx.cli_commands.goal_actions import register_goal_actions_command
from loopx.cli_commands.project import PROJECT_KIND_CHOICES, register_project_commands

parser = argparse.ArgumentParser()
sub = parser.add_subparsers(dest="command")
register_goal_actions_command(sub)
register_project_commands(sub, lambda p: p.add_argument("--format", default="json"))
loaded = sorted(
    name for name in (
        "loopx.control_plane.goals.operator_actions",
        "loopx.control_plane.projects.registry",
        "loopx.control_plane.effect_runtime",
        "loopx.control_plane.coordination.local_authority",
        "loopx.capabilities.machine_configuration.goal_storage",
    )
    if name in sys.modules
)
from loopx.control_plane.projects.registry import PROJECT_KINDS
print(json.dumps({
    "loaded": loaded,
    "project_kinds_match": tuple(PROJECT_KIND_CHOICES) == tuple(PROJECT_KINDS),
}))
"""
    )
    assert probe["loaded"] == []
    assert probe["project_kinds_match"] is True
