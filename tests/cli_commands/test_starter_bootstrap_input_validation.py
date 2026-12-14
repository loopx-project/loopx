from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from loopx.agent_onboarding import build_agent_onboarding_packet
from loopx.bootstrap_command_pack import (
    build_loopx_bootstrap_command_pack,
    build_start_goal_guided_packet,
)


def _run_loopx(*argv: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env.pop("LOOPX_REGISTRY", None)
    env.pop("LOOPX_RUNTIME_ROOT", None)
    return subprocess.run(
        [sys.executable, "-m", "loopx.cli", *argv],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(
    "bad_goal_id",
    ["", "   ", ".", "..", "../escape", "nested/goal", "nested\\goal", "bad\ngoal"],
)
def test_starter_bootstrap_builders_reject_invalid_goal_id(
    tmp_path: Path, bad_goal_id: str
) -> None:
    with pytest.raises(ValueError):
        build_agent_onboarding_packet(
            project=tmp_path, agent_type="codex-cli", goal_id=bad_goal_id
        )
    with pytest.raises(ValueError):
        build_loopx_bootstrap_command_pack(
            project=tmp_path,
            goal_id=bad_goal_id,
            agent_id=None,
            cli_bin="loopx",
            host_surface="codex-cli",
        )
    with pytest.raises(ValueError):
        build_start_goal_guided_packet(
            project=tmp_path,
            goal_id=bad_goal_id,
            agent_id=None,
            cli_bin="loopx",
            host_surface="codex-cli",
            goal_text="verify validation",
        )


@pytest.mark.parametrize("bad_cli_bin", ["", "   ", "-x", "loopx\necho bad"])
def test_starter_bootstrap_builders_reject_invalid_cli_bin(
    tmp_path: Path, bad_cli_bin: str
) -> None:
    with pytest.raises(ValueError, match="--cli-bin"):
        build_agent_onboarding_packet(
            project=tmp_path, agent_type="codex-cli", cli_bin=bad_cli_bin
        )
    with pytest.raises(ValueError, match="--cli-bin"):
        build_loopx_bootstrap_command_pack(
            project=tmp_path,
            goal_id=None,
            agent_id=None,
            cli_bin=bad_cli_bin,
            host_surface="codex-cli",
        )
    with pytest.raises(ValueError, match="--cli-bin"):
        build_start_goal_guided_packet(
            project=tmp_path,
            goal_id=None,
            agent_id=None,
            cli_bin=bad_cli_bin,
            host_surface="codex-cli",
            goal_text="verify validation",
        )


@pytest.mark.parametrize("bad_agent_id", ["", "   ", "../bad", "bad/agent"])
def test_starter_bootstrap_builders_reject_explicit_invalid_agent_id(
    tmp_path: Path, bad_agent_id: str
) -> None:
    with pytest.raises(ValueError, match="agent_id"):
        build_agent_onboarding_packet(
            project=tmp_path, agent_type="codex-cli", agent_id=bad_agent_id
        )
    with pytest.raises(ValueError, match="agent_id"):
        build_loopx_bootstrap_command_pack(
            project=tmp_path,
            goal_id=None,
            agent_id=bad_agent_id,
            cli_bin="loopx",
            host_surface="codex-cli",
        )
    with pytest.raises(ValueError, match="agent_id"):
        build_start_goal_guided_packet(
            project=tmp_path,
            goal_id=None,
            agent_id=bad_agent_id,
            cli_bin="loopx",
            host_surface="codex-cli",
            goal_text="verify validation",
        )


def test_starter_bootstrap_builders_trim_valid_goal_id(tmp_path: Path) -> None:
    onboard = build_agent_onboarding_packet(
        project=tmp_path, agent_type="codex-cli", goal_id="  demo-goal  "
    )
    assert onboard["goal_id"] == "demo-goal"

    pack = build_loopx_bootstrap_command_pack(
        project=tmp_path,
        goal_id="  demo-goal  ",
        agent_id=None,
        cli_bin="loopx",
        host_surface="codex-cli",
    )
    assert pack["project_connection"]["goal_id"] == "demo-goal"

    guided = build_start_goal_guided_packet(
        project=tmp_path,
        goal_id="  demo-goal  ",
        agent_id=None,
        cli_bin="loopx",
        host_surface="codex-cli",
        goal_text="verify trimmed goal",
    )
    assert guided["goal_id"] == "demo-goal"


@pytest.mark.parametrize(
    ("command_args", "expected_schema", "expected_md_header"),
    [
        (
            ["agent-onboard", "--agent-type", "codex-cli", "--goal-id", "   "],
            "loopx_agent_onboarding_v0",
            "# LoopX Agent Onboarding Error",
        ),
        (
            ["agent-onboard", "--agent-type", "codex-cli", "--goal-id", "../escape"],
            "loopx_agent_onboarding_v0",
            "# LoopX Agent Onboarding Error",
        ),
        (
            ["agent-onboard", "--agent-type", "codex-cli", "--cli-bin", "   "],
            "loopx_agent_onboarding_v0",
            "# LoopX Agent Onboarding Error",
        ),
        (
            ["agent-onboard", "--agent-type", "codex-cli", "--agent-id", "../bad"],
            "loopx_agent_onboarding_v0",
            "# LoopX Agent Onboarding Error",
        ),
        (
            ["bootstrap-command-pack", "--goal-id", "   "],
            "loopx_bootstrap_command_pack_v0",
            "goal id is required",
        ),
        (
            ["bootstrap-command-pack", "--cli-bin", "   "],
            "loopx_bootstrap_command_pack_v0",
            "--cli-bin requires one non-empty executable name or path",
        ),
        (
            ["bootstrap-command-pack", "--agent-id", "../bad"],
            "loopx_bootstrap_command_pack_v0",
            "agent_id must be a valid LoopX agent id",
        ),
        (
            ["start-goal", "--guided", "--goal-text", "ship it", "--goal-id", "../escape"],
            "loopx_start_goal_guided_v0",
            "# Guided Start Goal",
        ),
        (
            ["start-goal", "--guided", "--goal-text", "ship it", "--cli-bin", "   "],
            "loopx_start_goal_guided_v0",
            "# Guided Start Goal",
        ),
        (
            ["start-goal", "--guided", "--goal-text", "ship it", "--agent-id", "../bad"],
            "loopx_start_goal_guided_v0",
            "# Guided Start Goal",
        ),
    ],
)
def test_starter_bootstrap_cli_fails_closed_without_traceback(
    tmp_path: Path,
    command_args: list[str],
    expected_schema: str,
    expected_md_header: str,
) -> None:
    project_args = ["--project", str(tmp_path)]
    json_proc = _run_loopx("--format", "json", *command_args, *project_args, cwd=tmp_path)
    assert json_proc.returncode == 2, json_proc.stderr or json_proc.stdout
    assert json_proc.stderr == ""
    payload = json.loads(json_proc.stdout)
    assert payload["ok"] is False
    assert payload["schema_version"] == expected_schema
    assert payload["error"]

    md_proc = _run_loopx("--format", "markdown", *command_args, *project_args, cwd=tmp_path)
    assert md_proc.returncode == 2, md_proc.stderr or md_proc.stdout
    assert md_proc.stderr == ""
    assert expected_md_header in md_proc.stdout


def test_bootstrap_command_pack_message_only_fails_closed_on_invalid_cli_bin(
    tmp_path: Path,
) -> None:
    proc = _run_loopx(
        "bootstrap-command-pack",
        "--project",
        str(tmp_path),
        "--cli-bin",
        "   ",
        "--message-only",
        cwd=tmp_path,
    )
    assert proc.returncode == 2
    assert proc.stderr == ""
    assert "--cli-bin requires one non-empty executable name or path" in proc.stdout
