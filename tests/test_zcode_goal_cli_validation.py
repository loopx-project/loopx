from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


def _write_registered_goal(
    project: Path,
    *,
    goal_id: str = "goal-1",
    agent_id: str = "agent-1",
    common_runtime_root: object = None,
    include_common_runtime_root: bool = False,
) -> Path:
    reg_dir = project / ".loopx"
    reg_dir.mkdir(parents=True, exist_ok=True)
    state_dir = reg_dir / "goals" / "goal-1"
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "ACTIVE_GOAL_STATE.md").write_text(
        "---\nstatus: active\n---\n# Goal\n", encoding="utf-8"
    )
    data: dict[str, object] = {
        "goals": [
            {
                "id": goal_id,
                "status": "active",
                "repo": str(project),
                "state_file": ".loopx/goals/goal-1/ACTIVE_GOAL_STATE.md",
                "coordination": {"registered_agents": [{"agent_id": agent_id}]},
            }
        ]
    }
    if include_common_runtime_root:
        data["common_runtime_root"] = common_runtime_root
    reg_path = reg_dir / "registry.json"
    reg_path.write_text(json.dumps(data), encoding="utf-8")
    return reg_path


def _run_cli(
    args: list[str],
    *,
    tmp_path: Path,
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env["HOME"] = str(home)
    env.pop("LOOPX_REGISTRY", None)
    run_cwd = cwd or (tmp_path / "other-cwd")
    run_cwd.mkdir(parents=True, exist_ok=True)
    return subprocess.run(
        [sys.executable, "-m", "loopx.cli", *args],
        cwd=run_cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize("blank_value", ["", "   "])
def test_zcode_goal_rejects_blank_runtime_root_and_blank_registry(
    tmp_path: Path,
    blank_value: str,
) -> None:
    project = tmp_path / "proj"
    registry = _write_registered_goal(project)

    proc = _run_cli(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            "--runtime-root",
            blank_value,
            "zcode-goal",
            "status",
            "--goal-id",
            "goal-1",
            "--agent-id",
            "agent-1",
        ],
        tmp_path=tmp_path,
    )
    assert proc.returncode == 1, proc.stderr
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert "--runtime-root" in payload["error"]

    reg_proc = _run_cli(
        [
            "--format",
            "json",
            "--registry",
            blank_value,
            "zcode-goal",
            "status",
            "--goal-id",
            "goal-1",
            "--agent-id",
            "agent-1",
        ],
        tmp_path=tmp_path,
    )
    assert reg_proc.returncode == 1, reg_proc.stderr
    assert "Traceback" not in reg_proc.stderr
    reg_payload = json.loads(reg_proc.stdout)
    assert reg_payload["ok"] is False
    assert "--registry" in reg_payload["error"]


@pytest.mark.parametrize("flag", ["--runtime-root", "--project"])
@pytest.mark.parametrize(
    "target_kind",
    ["empty", "whitespace", "file", "file_ancestor", "broken_symlink", "missing_tilde_user"],
)
def test_zcode_goal_rejects_invalid_directory_flags_without_traceback(
    tmp_path: Path,
    flag: str,
    target_kind: str,
) -> None:
    project = tmp_path / "proj"
    registry = _write_registered_goal(project)
    regular_file = tmp_path / "not-a-dir"
    regular_file.write_text("x", encoding="utf-8")
    if target_kind == "empty":
        target = ""
    elif target_kind == "whitespace":
        target = "   "
    elif target_kind == "file":
        target = str(regular_file)
    elif target_kind == "file_ancestor":
        target = str(regular_file / "nested")
    elif target_kind == "broken_symlink":
        link = tmp_path / "dangling-dir"
        link.symlink_to(tmp_path / "missing-target")
        target = str(link)
    else:
        target = "~loopx-missing-account/path"

    if flag == "--runtime-root":
        cli_args = [
            "--format",
            "json",
            "--registry",
            str(registry),
            "--runtime-root",
            target,
            "zcode-goal",
            "status",
            "--goal-id",
            "goal-1",
            "--agent-id",
            "agent-1",
        ]
    else:
        cli_args = [
            "--format",
            "json",
            "--registry",
            str(registry),
            "zcode-goal",
            "status",
            "--goal-id",
            "goal-1",
            "--agent-id",
            "agent-1",
            "--project",
            target,
        ]

    proc = _run_cli(cli_args, tmp_path=tmp_path)
    assert proc.returncode == 1, proc.stderr
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert flag in payload["error"]


@pytest.mark.parametrize("bad_common", ["", "   ", 123, ["a"]])
def test_zcode_goal_rejects_invalid_common_runtime_root(
    tmp_path: Path,
    bad_common: object,
) -> None:
    project = tmp_path / "proj"
    registry = _write_registered_goal(
        project,
        common_runtime_root=bad_common,
        include_common_runtime_root=True,
    )
    proc = _run_cli(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            "zcode-goal",
            "status",
            "--goal-id",
            "goal-1",
            "--agent-id",
            "agent-1",
        ],
        tmp_path=tmp_path,
    )
    assert proc.returncode == 1, proc.stderr
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert "common_runtime_root" in payload["error"]


@pytest.mark.parametrize("flag", ["--provider-id", "--model-id", "--reasoning-level"])
def test_zcode_goal_rejects_empty_model_flags_on_non_select_model_and_select_model(
    tmp_path: Path,
    flag: str,
) -> None:
    project = tmp_path / "proj"
    registry = _write_registered_goal(project)

    status_proc = _run_cli(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            "zcode-goal",
            "status",
            "--goal-id",
            "goal-1",
            "--agent-id",
            "agent-1",
            flag,
            "",
        ],
        tmp_path=tmp_path,
    )
    assert status_proc.returncode == 1, status_proc.stderr
    assert "Traceback" not in status_proc.stderr
    status_payload = json.loads(status_proc.stdout)
    assert status_payload["ok"] is False
    assert "select-model" in status_payload["error"]

    select_proc = _run_cli(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            "zcode-goal",
            "select-model",
            "--goal-id",
            "goal-1",
            "--agent-id",
            "agent-1",
            flag,
            "   ",
        ],
        tmp_path=tmp_path,
    )
    assert select_proc.returncode == 1, select_proc.stderr
    assert "Traceback" not in select_proc.stderr
    select_payload = json.loads(select_proc.stdout)
    assert select_payload["ok"] is False
    assert flag in select_payload["error"]


@pytest.mark.parametrize("bad_cli", ["", "   ", "~loopx-missing-account/zcode"])
def test_zcode_goal_bind_rejects_blank_or_unresolvable_zcode_cli(
    tmp_path: Path,
    bad_cli: str,
) -> None:
    project = tmp_path / "proj"
    registry = _write_registered_goal(project)
    proc = _run_cli(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            "zcode-goal",
            "bind",
            "--goal-id",
            "goal-1",
            "--agent-id",
            "agent-1",
            "--zcode-cli",
            bad_cli,
        ],
        tmp_path=tmp_path,
    )
    assert proc.returncode == 1, proc.stderr
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert "--zcode-cli" in payload["error"]


@pytest.mark.parametrize("bad_goal_id", ["", "   ", "../escape", "a/b"])
def test_zcode_goal_rejects_blank_or_traversal_goal_id(
    tmp_path: Path,
    bad_goal_id: str,
) -> None:
    project = tmp_path / "proj"
    registry = _write_registered_goal(project, goal_id=bad_goal_id)
    proc = _run_cli(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            "zcode-goal",
            "status",
            "--goal-id",
            bad_goal_id,
            "--agent-id",
            "agent-1",
        ],
        tmp_path=tmp_path,
    )
    assert proc.returncode == 1, proc.stderr
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["error"]


def test_zcode_goal_valid_status_and_tilde_project_expansion(tmp_path: Path) -> None:
    home_proj = tmp_path / "home" / "my-proj"
    registry = _write_registered_goal(home_proj)
    other_cwd = tmp_path / "other-cwd"
    proc = _run_cli(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            "--runtime-root",
            ".loopx-rel-rt",
            "zcode-goal",
            "status",
            "--goal-id",
            "goal-1",
            "--agent-id",
            "agent-1",
            "--project",
            "~/my-proj",
        ],
        tmp_path=tmp_path,
        cwd=other_cwd,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True
    assert payload["reason"] == "binding_missing"
    assert not (other_cwd / ".loopx-rel-rt").exists()
