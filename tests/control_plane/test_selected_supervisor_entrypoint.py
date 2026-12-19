from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


REPO_ROOT = Path(__file__).resolve().parents[2]


def _write_supervisor_fixture(tmp_path: Path) -> tuple[Path, Path]:
    from tests.control_plane.canonical_authority_fixture import (
        initialize_canonical_source_fixture,
    )

    project = tmp_path / "project"
    state = project / ".codex" / "goals" / "goal-sup" / "ACTIVE_GOAL_STATE.md"
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text("# Active Goal State\n\n## Objective\nExercise selected supervisor CLI.\n", encoding="utf-8")
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir(parents=True, exist_ok=True)
    initialize_canonical_source_fixture(runtime_root, "goal-sup", state_path=state, provider="sqlite")
    registry = project / ".loopx" / "registry.json"
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "common_runtime_root": str(runtime_root),
                "goals": [
                    {
                        "id": "goal-sup",
                        "repo": str(project),
                        "state_file": str(state),
                        "coordination": {
                            "registered_agents": ["sup-agent", "peer-agent"],
                            "supervisor": {
                                "agent_id": "sup-agent",
                                "mode": "proposal_only",
                                "supervised_agents": ["peer-agent"],
                            }
                        },
                    }
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return registry, runtime_root


def _run_entry(
    entry_module: str,
    argv: list[str],
    *,
    forbidden_modules: tuple[str, ...] = (),
) -> dict[str, object]:
    script = f"""
import contextlib, io, json, sys
from {entry_module} import main

stdout_buf = io.StringIO()
stderr_buf = io.StringIO()
code = 0
with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
    try:
        code = int(main({argv!r}))
    except SystemExit as exc:
        code = int(exc.code) if isinstance(exc.code, int) else (0 if exc.code is None else 1)
loaded_forbidden = [name for name in {list(forbidden_modules)!r} if name in sys.modules]
print(json.dumps({{
    "returncode": code,
    "stdout": stdout_buf.getvalue(),
    "stderr": stderr_buf.getvalue(),
    "loaded_forbidden": loaded_forbidden,
}}))
"""
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("LOOPX_RUNTIME_ROOT", "CODEX_HOME")
    }
    env["PYTHONPATH"] = str(REPO_ROOT)
    env["LOOPX_USAGE_PING"] = "0"
    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


@pytest.mark.parametrize(
    "subcommand",
    ["supervisor-prompt", "supervisor-observe", "supervisor-event"],
)
def test_supervisor_help_stays_on_selected_registration_only(subcommand: str) -> None:
    result = _run_entry(
        "loopx.entrypoint",
        [subcommand, "--help"],
        forbidden_modules=(
            "loopx.cli",
            "loopx.cli_commands.support_control",
            "loopx.cli_commands.support_control_supervisor",
            "loopx.status",
            "loopx.history",
            "loopx.control_plane.agents.execution_facts",
        ),
    )
    assert result["returncode"] == 0, result
    assert result["loaded_forbidden"] == [], result["loaded_forbidden"]
    assert subcommand in str(result["stdout"])


def test_selected_supervisor_commands_defer_heavy_subsystems_and_match_full_cli(
    tmp_path: Path,
) -> None:
    registry, runtime_root = _write_supervisor_fixture(tmp_path)
    base = [
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime_root),
        "--format",
        "json",
    ]
    cases = [
        (
            [*base, "supervisor-prompt", "--goal-id", "goal-sup", "--agent-id", "sup-agent"],
            (
                "loopx.cli",
                "loopx.cli_commands.support_control",
                "loopx.status",
                "loopx.history",
                "loopx.control_plane.agents.execution_facts",
            ),
        ),
        (
            [*base, "supervisor-event", "list", "--goal-id", "goal-sup", "--agent-id", "sup-agent"],
            (
                "loopx.cli",
                "loopx.cli_commands.support_control",
                "loopx.status",
                "loopx.history",
                "loopx.control_plane.agents.execution_facts",
            ),
        ),
        (
            [*base, "supervisor-observe", "--goal-id", "goal-sup", "--agent-id", "sup-agent"],
            (
                "loopx.cli",
                "loopx.cli_commands.support_control",
                "loopx.chat.server",
                "loopx.doctor",
            ),
        ),
    ]
    for argv, forbidden in cases:
        selected = _run_entry("loopx.entrypoint", argv, forbidden_modules=forbidden)
        full = _run_entry("loopx.cli", argv)
        assert selected["returncode"] == 0, selected
        assert selected["loaded_forbidden"] == [], (argv, selected["loaded_forbidden"])
        assert selected["returncode"] == full["returncode"]
        assert selected["stderr"] == full["stderr"]
        selected_payload = json.loads(str(selected["stdout"]))
        full_payload = json.loads(str(full["stdout"]))
        selected_payload.pop("observed_at", None)
        full_payload.pop("observed_at", None)
        assert selected_payload == full_payload

    usage_error_argv = ["supervisor-observe"]
    selected_err = _run_entry(
        "loopx.entrypoint",
        usage_error_argv,
        forbidden_modules=(
            "loopx.cli",
            "loopx.cli_commands.support_control",
            "loopx.cli_commands.support_control_supervisor",
        ),
    )
    full_err = _run_entry("loopx.cli", usage_error_argv)
    assert selected_err["returncode"] == 2
    assert selected_err["loaded_forbidden"] == []
    assert selected_err["stderr"] == full_err["stderr"]
