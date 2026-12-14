"""CLI error-handling and runtime-root tests for `loopx change-quality`."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _run_cli(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "loopx.cli", *args],
        cwd=cwd,
        env={
            **os.environ,
            "PYTHONPATH": str(REPO_ROOT),
            "LOOPX_USAGE_PING": "0",
        },
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )


def _assert_change_quality_error(
    result: subprocess.CompletedProcess[str],
    *,
    goal_id: str,
    error_substring: str | None = None,
) -> dict[str, object]:
    assert result.returncode == 1
    assert "Traceback" not in result.stderr
    assert "Traceback" not in result.stdout
    payload = json.loads(result.stdout)
    assert isinstance(payload, dict)
    assert payload["schema_version"] == "change_quality_error_v0"
    assert payload["ok"] is False
    assert payload["goal_id"] == goal_id
    assert payload["status"] == "error"
    if error_substring is not None:
        assert error_substring in str(payload.get("error") or "")
    return payload


def _make_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True)
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "LoopX Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "LoopX Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "init"],
        cwd=repo,
        env=env,
        check=True,
        capture_output=True,
    )
    (repo / "app.py").write_text("x = 2\n", encoding="utf-8")


@pytest.mark.parametrize("subcommand", ["prepare", "verify", "record"])
@pytest.mark.parametrize(
    "registry_kind",
    ["malformed_json", "non_object_json", "directory", "broken_symlink"],
)
def test_invalid_registry_returns_structured_change_quality_error(
    tmp_path: Path,
    subcommand: str,
    registry_kind: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    registry = tmp_path / f"registry-{registry_kind}"
    if registry_kind == "malformed_json":
        registry.write_text("{broken", encoding="utf-8")
    elif registry_kind == "non_object_json":
        registry.write_text("[]", encoding="utf-8")
    elif registry_kind == "directory":
        registry.mkdir()
    else:
        registry.symlink_to(tmp_path / "missing-registry.json")

    cmd = [
        "--format",
        "json",
        "--registry",
        str(registry),
        "change-quality",
        subcommand,
        "--goal-id",
        "goal-1",
    ]
    if subcommand == "record":
        cmd.extend(["--result-json", str(tmp_path / "result.json")])

    result = _run_cli(*cmd, cwd=outside)
    _assert_change_quality_error(result, goal_id="goal-1")
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("subcommand", ["prepare", "verify", "record"])
@pytest.mark.parametrize("blank_runtime_root", ["", "   "])
def test_blank_runtime_root_fails_closed(
    tmp_path: Path,
    subcommand: str,
    blank_runtime_root: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"goals": []}), encoding="utf-8")

    cmd = [
        "--format",
        "json",
        "--registry",
        str(registry),
        "--runtime-root",
        blank_runtime_root,
        "change-quality",
        subcommand,
        "--goal-id",
        "goal-1",
    ]
    if subcommand == "record":
        cmd.extend(["--result-json", str(tmp_path / "result.json")])

    result = _run_cli(*cmd, cwd=outside)
    _assert_change_quality_error(
        result,
        goal_id="goal-1",
        error_substring="--runtime-root must be a non-empty path",
    )
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("bad_common_root", ["", "   ", 123])
def test_blank_or_non_string_common_runtime_root_fails_closed(
    tmp_path: Path,
    bad_common_root: object,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps({"common_runtime_root": bad_common_root, "goals": []}),
        encoding="utf-8",
    )

    result = _run_cli(
        "--format",
        "json",
        "--registry",
        str(registry),
        "change-quality",
        "prepare",
        "--goal-id",
        "goal-1",
        cwd=outside,
    )
    _assert_change_quality_error(
        result,
        goal_id="goal-1",
        error_substring="common_runtime_root must be a non-empty path",
    )
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("blank_value", ["", "   "])
def test_blank_goal_id_repo_path_base_ref_and_result_json_fail_closed(
    tmp_path: Path,
    blank_value: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"goals": []}), encoding="utf-8")

    common = [
        "--format",
        "json",
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime_root),
        "change-quality",
    ]

    bad_goal = _run_cli(*common, "prepare", "--goal-id", blank_value, cwd=outside)
    _assert_change_quality_error(
        bad_goal,
        goal_id=blank_value,
        error_substring="--goal-id must not be empty",
    )

    bad_repo = _run_cli(
        *common,
        "prepare",
        "--goal-id",
        "goal-1",
        "--repo-path",
        blank_value,
        cwd=outside,
    )
    _assert_change_quality_error(
        bad_repo,
        goal_id="goal-1",
        error_substring="--repo-path must be a non-empty path",
    )

    bad_base = _run_cli(
        *common,
        "verify",
        "--goal-id",
        "goal-1",
        "--base-ref",
        blank_value,
        cwd=outside,
    )
    _assert_change_quality_error(
        bad_base,
        goal_id="goal-1",
        error_substring="--base-ref must not be empty",
    )

    bad_result = _run_cli(
        *common,
        "record",
        "--goal-id",
        "goal-1",
        "--result-json",
        blank_value,
        cwd=outside,
    )
    _assert_change_quality_error(
        bad_result,
        goal_id="goal-1",
        error_substring="--result-json must be a non-empty path",
    )
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("mode", ["common_runtime_root", "explicit_relative_flag"])
def test_prepare_anchors_relative_runtime_root_from_external_cwd(
    tmp_path: Path,
    mode: str,
) -> None:
    project = tmp_path / "project"
    _make_git_repo(project)
    registry = project / ".loopx" / "registry.json"
    registry.parent.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()

    relative_root = ".loopx/custom-runtime"
    (project / relative_root).mkdir(parents=True)
    registry.write_text(
        json.dumps(
            {
                "goals": [
                    {
                        "id": "goal-1",
                        "repo": str(project),
                        "status": "active",
                    }
                ],
                **(
                    {"common_runtime_root": relative_root}
                    if mode == "common_runtime_root"
                    else {}
                ),
            }
        ),
        encoding="utf-8",
    )

    cmd = ["--format", "json", "--registry", str(registry)]
    if mode == "explicit_relative_flag":
        cmd.extend(["--runtime-root", relative_root])
    cmd.extend(
        [
            "change-quality",
            "prepare",
            "--goal-id",
            "goal-1",
            "--repo-path",
            str(project),
            "--base-ref",
            "HEAD",
        ]
    )

    result = _run_cli(*cmd, cwd=outside)
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["goal_id"] == "goal-1"
    assert list(outside.iterdir()) == []


@pytest.mark.skipif(
    os.name == "nt", reason="POSIX ~user home lookup raises RuntimeError"
)
def test_missing_home_user_paths_return_structured_change_quality_error(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    registry = tmp_path / "registry.json"
    registry_bytes = json.dumps({"goals": []}).encode("utf-8")
    registry.write_bytes(registry_bytes)

    for cmd, expected_flag in (
        (
            [
                "--format",
                "json",
                "--registry",
                str(registry),
                "--runtime-root",
                "~loopx-missing-account/runtime",
                "change-quality",
                "prepare",
                "--goal-id",
                "goal-1",
            ],
            "--runtime-root could not expand home directory",
        ),
        (
            [
                "--format",
                "json",
                "--registry",
                str(registry),
                "change-quality",
                "prepare",
                "--goal-id",
                "goal-1",
                "--repo-path",
                "~loopx-missing-account/repo",
            ],
            "--repo-path could not expand home directory",
        ),
    ):
        result = _run_cli(*cmd, cwd=outside)
        _assert_change_quality_error(
            result,
            goal_id="goal-1",
            error_substring=expected_flag,
        )
    assert registry.read_bytes() == registry_bytes
    assert list(outside.iterdir()) == []
