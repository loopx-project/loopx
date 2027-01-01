from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    "module_name",
    [
        "loopx.cli_commands.todo_registration",
        "loopx.cli_commands.todo_argument_validation",
    ],
)
def test_todo_registration_modules_do_not_eagerly_import_todo_runtime_or_effect_runtime(
    module_name: str,
) -> None:
    forbidden = [
        "loopx.control_plane.todos.contract",
        "loopx.control_plane.todos.completed_archive",
        "loopx.control_plane.todos.active_state_editing",
        "loopx.control_plane.todos.todo_summary",
        "loopx.control_plane.todos.text",
        "loopx.control_plane.effect_runtime",
    ]
    script = (
        "import importlib, json, sys\n"
        f"importlib.import_module({module_name!r})\n"
        f"forbidden = {forbidden!r}\n"
        "print(json.dumps([name for name in forbidden if name in sys.modules]))\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", script],
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT), "PYTHONSAFEPATH": "1"},
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(completed.stdout) == []


def test_todo_cli_constants_reexport_identity_parity() -> None:
    from loopx.control_plane.todos import cli_constants, completed_archive, contract, text

    assert text.TodoContinuationPolicy is cli_constants.TodoContinuationPolicy
    assert text.TODO_CONTINUATION_POLICY_VALUES is cli_constants.TODO_CONTINUATION_POLICY_VALUES
    assert contract.TODO_CONTINUATION_POLICY_VALUES is cli_constants.TODO_CONTINUATION_POLICY_VALUES
    assert (
        completed_archive.ARCHIVE_COMPLETED_DEFAULT_MAX_ACTIVE_DONE
        == cli_constants.ARCHIVE_COMPLETED_DEFAULT_MAX_ACTIVE_DONE
    )
    assert completed_archive.ARCHIVE_COMPLETED_DEFAULT_MAX_ACTIVE_DONE == 10
