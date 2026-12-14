from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


def _write_registry(
    project: Path,
    *,
    goal_id: str = "goal-1",
    common_runtime_root: object = None,
    include_common_runtime_root: bool = False,
) -> Path:
    reg_dir = project / ".loopx"
    reg_dir.mkdir(parents=True, exist_ok=True)
    data: dict[str, object] = {
        "goals": [{"id": goal_id, "status": "active"}],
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
def test_automation_cadence_rejects_blank_runtime_root_and_blank_registry(
    tmp_path: Path,
    blank_value: str,
) -> None:
    project = tmp_path / "proj"
    registry = _write_registry(project)

    proc = _run_cli(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            "--runtime-root",
            blank_value,
            "automation-cadence",
            "--goal-id",
            "goal-1",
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
            "automation-cadence",
            "--goal-id",
            "goal-1",
        ],
        tmp_path=tmp_path,
    )
    assert reg_proc.returncode == 1, reg_proc.stderr
    assert "Traceback" not in reg_proc.stderr
    reg_payload = json.loads(reg_proc.stdout)
    assert reg_payload["ok"] is False
    assert "--registry" in reg_payload["error"]


@pytest.mark.parametrize("target_kind", ["file", "file_ancestor", "broken_symlink", "missing_tilde_user"])
def test_automation_cadence_rejects_invalid_runtime_root_targets(
    tmp_path: Path,
    target_kind: str,
) -> None:
    project = tmp_path / "proj"
    registry = _write_registry(project)
    regular_file = tmp_path / "not-a-dir"
    regular_file.write_text("file", encoding="utf-8")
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
            "automation-cadence",
            "--goal-id",
            "goal-1",
        ],
        tmp_path=tmp_path,
    )
    assert proc.returncode == 1, proc.stderr
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert "--runtime-root" in payload["error"]


@pytest.mark.parametrize("bad_common_root", ["", "   ", 123, ["a"]])
def test_automation_cadence_rejects_invalid_registry_common_runtime_root(
    tmp_path: Path,
    bad_common_root: object,
) -> None:
    project = tmp_path / "proj"
    registry = _write_registry(
        project,
        common_runtime_root=bad_common_root,
        include_common_runtime_root=True,
    )
    proc = _run_cli(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            "automation-cadence",
            "--goal-id",
            "goal-1",
        ],
        tmp_path=tmp_path,
    )
    assert proc.returncode == 1, proc.stderr
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert "common_runtime_root" in payload["error"]


@pytest.mark.parametrize("bad_goal_id", ["", "   ", "../escape", "a/b"])
def test_automation_cadence_rejects_blank_or_traversal_goal_id(
    tmp_path: Path,
    bad_goal_id: str,
) -> None:
    project = tmp_path / "proj"
    registry = _write_registry(project, goal_id=bad_goal_id)
    proc = _run_cli(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            "automation-cadence",
            "--goal-id",
            bad_goal_id,
        ],
        tmp_path=tmp_path,
    )
    assert proc.returncode == 1, proc.stderr
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["error"]


def test_automation_cadence_rejects_empty_owner_reference_without_min_interval(
    tmp_path: Path,
) -> None:
    project = tmp_path / "proj"
    registry = _write_registry(project)
    proc = _run_cli(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            "automation-cadence",
            "--goal-id",
            "goal-1",
            "--owner-reference",
            "",
        ],
        tmp_path=tmp_path,
    )
    assert proc.returncode == 1, proc.stderr
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert "--min-interval-minutes" in payload["error"]


def test_automation_cadence_anchors_relative_common_runtime_root_from_other_cwd(
    tmp_path: Path,
) -> None:
    project = tmp_path / "proj"
    registry = _write_registry(
        project,
        common_runtime_root=".loopx-runtime",
        include_common_runtime_root=True,
    )
    other_cwd = tmp_path / "other-cwd"
    proc = _run_cli(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            "automation-cadence",
            "--goal-id",
            "goal-1",
            "--min-interval-minutes",
            "30",
            "--expected-revision",
            "0",
            "--owner-reference",
            "owner-doc-1",
            "--execute",
        ],
        tmp_path=tmp_path,
        cwd=other_cwd,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True
    assert payload["min_interval_minutes"] == 30
    assert (project / ".loopx-runtime").is_dir()
    assert not (other_cwd / ".loopx-runtime").exists()
