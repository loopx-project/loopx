from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


def _write_project_registry(
    project: Path,
    *,
    goal_id: str = "goal-1",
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
            }
        ],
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


@pytest.mark.parametrize(
    ("subcommand", "extra_args", "expected_schema"),
    [
        ("goal-actions", [], "loopx_goal_action_catalog_v1"),
        (
            "goal-lifecycle",
            ["--operation", "stop"],
            "loopx_goal_activation_transition_v1",
        ),
    ],
)
@pytest.mark.parametrize("blank_value", ["", "   "])
def test_goal_operator_commands_reject_blank_runtime_root_and_registry(
    tmp_path: Path,
    subcommand: str,
    extra_args: list[str],
    expected_schema: str,
    blank_value: str,
) -> None:
    project = tmp_path / "proj"
    registry = _write_project_registry(project)

    proc = _run_cli(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            "--runtime-root",
            blank_value,
            subcommand,
            "--goal-id",
            "goal-1",
            *extra_args,
        ],
        tmp_path=tmp_path,
    )
    assert proc.returncode == 1, proc.stderr
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["schema_version"] == expected_schema
    assert "--runtime-root" in payload["error"]

    reg_proc = _run_cli(
        [
            "--format",
            "json",
            "--registry",
            blank_value,
            subcommand,
            "--goal-id",
            "goal-1",
            *extra_args,
        ],
        tmp_path=tmp_path,
    )
    assert reg_proc.returncode == 1, reg_proc.stderr
    assert "Traceback" not in reg_proc.stderr
    reg_payload = json.loads(reg_proc.stdout)
    assert reg_payload["ok"] is False
    assert reg_payload["schema_version"] == expected_schema
    assert "--registry" in reg_payload["error"]


@pytest.mark.parametrize(
    ("subcommand", "extra_args", "expected_schema"),
    [
        ("goal-actions", [], "loopx_goal_action_catalog_v1"),
        (
            "goal-lifecycle",
            ["--operation", "stop"],
            "loopx_goal_activation_transition_v1",
        ),
    ],
)
@pytest.mark.parametrize(
    "target_kind",
    ["file", "file_ancestor", "broken_symlink", "missing_tilde_user"],
)
def test_goal_operator_commands_reject_invalid_runtime_root_targets(
    tmp_path: Path,
    subcommand: str,
    extra_args: list[str],
    expected_schema: str,
    target_kind: str,
) -> None:
    project = tmp_path / "proj"
    registry = _write_project_registry(project)
    regular_file = tmp_path / "not-a-dir"
    regular_file.write_text("x", encoding="utf-8")
    if target_kind == "file":
        target = str(regular_file)
    elif target_kind == "file_ancestor":
        target = str(regular_file / "nested")
    elif target_kind == "broken_symlink":
        link = tmp_path / "dangling-runtime"
        link.symlink_to(tmp_path / "missing-target")
        target = str(link)
    else:
        target = "~loopx-missing-account/runtime"

    proc = _run_cli(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            "--runtime-root",
            target,
            subcommand,
            "--goal-id",
            "goal-1",
            *extra_args,
        ],
        tmp_path=tmp_path,
    )
    assert proc.returncode == 1, proc.stderr
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["schema_version"] == expected_schema
    assert "--runtime-root" in payload["error"]


@pytest.mark.parametrize(
    ("subcommand", "extra_args", "expected_schema"),
    [
        ("goal-actions", [], "loopx_goal_action_catalog_v1"),
        (
            "goal-lifecycle",
            ["--operation", "stop"],
            "loopx_goal_activation_transition_v1",
        ),
    ],
)
@pytest.mark.parametrize("bad_common", ["", "   ", 123, ["a"]])
def test_goal_operator_commands_reject_invalid_common_runtime_root(
    tmp_path: Path,
    subcommand: str,
    extra_args: list[str],
    expected_schema: str,
    bad_common: object,
) -> None:
    project = tmp_path / "proj"
    registry = _write_project_registry(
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
            subcommand,
            "--goal-id",
            "goal-1",
            *extra_args,
        ],
        tmp_path=tmp_path,
    )
    assert proc.returncode == 1, proc.stderr
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["schema_version"] == expected_schema
    assert "common_runtime_root" in payload["error"]


@pytest.mark.parametrize(
    ("subcommand", "extra_args", "expected_schema"),
    [
        ("goal-actions", [], "loopx_goal_action_catalog_v1"),
        (
            "goal-lifecycle",
            ["--operation", "stop"],
            "loopx_goal_activation_transition_v1",
        ),
    ],
)
@pytest.mark.parametrize("bad_goal_id", ["", "   ", "../escape", "a/b"])
def test_goal_operator_commands_reject_blank_or_traversal_goal_id(
    tmp_path: Path,
    subcommand: str,
    extra_args: list[str],
    expected_schema: str,
    bad_goal_id: str,
) -> None:
    project = tmp_path / "proj"
    registry = _write_project_registry(project, goal_id=bad_goal_id)
    proc = _run_cli(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            subcommand,
            "--goal-id",
            bad_goal_id,
            *extra_args,
        ],
        tmp_path=tmp_path,
    )
    assert proc.returncode == 1, proc.stderr
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["schema_version"] == expected_schema
    assert payload["error"]


@pytest.mark.parametrize("blank_fp", ["", "   "])
def test_goal_lifecycle_rejects_blank_expected_state_fingerprint(
    tmp_path: Path,
    blank_fp: str,
) -> None:
    project = tmp_path / "proj"
    registry = _write_project_registry(project)
    proc = _run_cli(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            "goal-lifecycle",
            "--goal-id",
            "goal-1",
            "--operation",
            "stop",
            "--expected-state-fingerprint",
            blank_fp,
        ],
        tmp_path=tmp_path,
    )
    assert proc.returncode == 1, proc.stderr
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["schema_version"] == "loopx_goal_activation_transition_v1"
    assert "--expected-state-fingerprint" in payload["error"]


def test_goal_operator_commands_anchor_relative_runtime_root_from_other_cwd(
    tmp_path: Path,
) -> None:
    project = tmp_path / "proj"
    registry = _write_project_registry(project)
    other_cwd = tmp_path / "other-cwd"

    actions_proc = _run_cli(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            "--runtime-root",
            ".loopx-rel-rt",
            "goal-actions",
            "--goal-id",
            "goal-1",
        ],
        tmp_path=tmp_path,
        cwd=other_cwd,
    )
    assert actions_proc.returncode == 0, actions_proc.stderr
    actions_payload = json.loads(actions_proc.stdout)
    assert actions_payload["ok"] is True

    lifecycle_proc = _run_cli(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            "--runtime-root",
            ".loopx-rel-rt",
            "goal-lifecycle",
            "--goal-id",
            "goal-1",
            "--operation",
            "stop",
        ],
        tmp_path=tmp_path,
        cwd=other_cwd,
    )
    assert lifecycle_proc.returncode == 0, lifecycle_proc.stderr
    lifecycle_payload = json.loads(lifecycle_proc.stdout)
    assert lifecycle_payload["ok"] is True
    assert lifecycle_payload["dry_run"] is True
    assert not (other_cwd / ".loopx-rel-rt").exists()
