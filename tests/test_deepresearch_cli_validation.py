"""CLI validation and error-boundary tests for `loopx deepresearch`."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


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


def _assert_cli_error(
    result: subprocess.CompletedProcess[str],
    *,
    action: str,
    error_substring: str | None = None,
) -> dict[str, object]:
    assert result.returncode == 1
    assert "Traceback" not in result.stderr
    assert "Traceback" not in result.stdout
    payload = json.loads(result.stdout)
    assert isinstance(payload, dict)
    assert payload["ok"] is False
    assert payload["action"] == action
    if error_substring is not None:
        assert error_substring in str(payload.get("error") or "")
    return payload


@pytest.mark.parametrize(
    ("action", "extra_args"),
    [
        ("start", ["--question", "test question"]),
        ("status", []),
        ("report", []),
        ("close", []),
    ],
)
@pytest.mark.parametrize("blank_project", ["", "   "])
def test_blank_project_fails_closed_without_mutating_cwd(
    tmp_path: Path,
    action: str,
    extra_args: list[str],
    blank_project: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()

    result = _run_cli(
        "--format",
        "json",
        "deepresearch",
        action,
        "--project",
        blank_project,
        *extra_args,
        cwd=outside,
    )
    _assert_cli_error(
        result,
        action=action,
        error_substring="--project must be a non-empty directory path",
    )
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize(
    ("action", "extra_args"),
    [
        ("start", ["--question", "test question"]),
        ("status", []),
        ("report", []),
        ("close", []),
    ],
)
def test_regular_file_project_fails_closed_without_traceback(
    tmp_path: Path,
    action: str,
    extra_args: list[str],
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    target = tmp_path / "not-a-dir"
    target.write_text("occupied\n", encoding="utf-8")

    result = _run_cli(
        "--format",
        "json",
        "deepresearch",
        action,
        "--project",
        str(target),
        *extra_args,
        cwd=outside,
    )
    _assert_cli_error(
        result,
        action=action,
        error_substring="--project must be a directory path, not a regular file",
    )
    assert target.read_text(encoding="utf-8") == "occupied\n"
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize(
    ("action", "extra_args"),
    [
        ("start", ["--question", "test question"]),
        ("status", []),
        ("report", []),
    ],
)
def test_broken_symlink_project_fails_closed_without_materializing_target(
    tmp_path: Path,
    action: str,
    extra_args: list[str],
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    missing_target = tmp_path / "missing-target"
    broken_link = tmp_path / "broken-project"
    broken_link.symlink_to(missing_target)

    result = _run_cli(
        "--format",
        "json",
        "deepresearch",
        action,
        "--project",
        str(broken_link),
        *extra_args,
        cwd=outside,
    )
    _assert_cli_error(
        result,
        action=action,
        error_substring="--project must not be a broken symbolic link",
    )
    assert not missing_target.exists()
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("action", ["status", "report"])
def test_directory_state_file_returns_structured_os_error(
    tmp_path: Path,
    action: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    project = tmp_path / "project"
    (project / ".loopx" / "deepresearch" / "research.json").mkdir(parents=True)

    result = _run_cli(
        "--format",
        "json",
        "deepresearch",
        action,
        "--project",
        str(project),
        cwd=outside,
    )
    _assert_cli_error(result, action=action)
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("blank_claims", ["", "   "])
def test_add_source_blank_claims_json_fails_closed(
    tmp_path: Path,
    blank_claims: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    project = tmp_path / "project"
    project.mkdir()

    started = _run_cli(
        "--format",
        "json",
        "deepresearch",
        "start",
        "--project",
        str(project),
        "--question",
        "Does validation hold?",
        cwd=outside,
    )
    assert started.returncode == 0, started.stderr

    added = _run_cli(
        "--format",
        "json",
        "deepresearch",
        "add-source",
        "--project",
        str(project),
        "--url-or-path",
        "https://example.invalid/doc",
        "--claims-json",
        blank_claims,
        cwd=outside,
    )
    _assert_cli_error(
        added,
        action="add-source",
        error_substring="--claims-json must be a JSON array",
    )

    status = _run_cli(
        "--format",
        "json",
        "deepresearch",
        "status",
        "--project",
        str(project),
        cwd=outside,
    )
    assert status.returncode == 0, status.stderr
    assert json.loads(status.stdout)["packet"]["ledger_summary"]["sources"] == 0
    assert list(outside.iterdir()) == []


def test_markdown_error_output_for_invalid_project(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()

    result = _run_cli(
        "--format",
        "markdown",
        "deepresearch",
        "start",
        "--project",
        "   ",
        "--question",
        "test",
        cwd=outside,
    )
    assert result.returncode == 1
    assert "Traceback" not in result.stderr
    assert "# LoopX Deepresearch" in result.stdout
    assert "--project must be a non-empty directory path" in result.stdout
    assert list(outside.iterdir()) == []


@pytest.mark.skipif(
    os.name == "nt", reason="POSIX ~user home lookup raises RuntimeError"
)
@pytest.mark.parametrize(
    ("action", "extra_args"),
    [
        ("start", ["--question", "test question"]),
        ("status", []),
    ],
)
def test_missing_home_user_project_fails_closed_without_traceback(
    tmp_path: Path,
    action: str,
    extra_args: list[str],
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()

    result = _run_cli(
        "--format",
        "json",
        "deepresearch",
        action,
        "--project",
        "~loopx-missing-account/project",
        *extra_args,
        cwd=outside,
    )
    _assert_cli_error(
        result,
        action=action,
        error_substring="--project could not expand home directory",
    )
    assert list(outside.iterdir()) == []


def test_deepresearch_rejects_broken_and_file_parent_ancestors_allows_valid_symlink_parent(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    broken_link = tmp_path / "broken-parent"
    broken_link.symlink_to(tmp_path / "missing-target")
    regular_file = tmp_path / "regular-parent"
    regular_file.write_text("file\n", encoding="utf-8")
    valid_target = tmp_path / "valid-target"
    valid_target.mkdir()
    valid_link = tmp_path / "valid-parent"
    valid_link.symlink_to(valid_target)

    for parent, fragment in ((broken_link, "broken symbolic link"), (regular_file, "regular file")):
        proc = _run_cli(
            "--format",
            "json",
            "deepresearch",
            "status",
            "--project",
            str(parent / "new-proj"),
            cwd=outside,
        )
        assert proc.returncode == 1
        payload = json.loads(proc.stdout)
        assert payload["ok"] is False
        assert "--project" in payload["error"]
        assert fragment in payload["error"]

    proc_ok = _run_cli(
        "--format",
        "json",
        "deepresearch",
        "status",
        "--project",
        str(valid_link / "new-proj"),
        cwd=outside,
    )
    payload_ok = json.loads(proc_ok.stdout)
    assert "broken symbolic link" not in str(payload_ok.get("error") or "")
    assert "regular file" not in str(payload_ok.get("error") or "")
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("project_rel", ["missing/../broken", "missing/../broken/child"])
def test_deepresearch_start_rejects_broken_link_reached_after_missing_dotdot(
    tmp_path: Path,
    project_rel: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    absent = outside / "absent"
    broken = outside / "broken"
    broken.symlink_to(absent)
    assert not (outside / "missing").exists()
    assert not absent.exists()

    proc = _run_cli(
        "--format",
        "json",
        "deepresearch",
        "start",
        "--project",
        project_rel,
        "--question",
        "Should broken links via missing/.. be rejected?",
        cwd=outside,
    )

    assert proc.returncode == 1
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["action"] == "start"
    assert "broken symbolic link" in payload["error"]
    assert not absent.exists()
    assert not (outside / "missing").exists()


def test_deepresearch_start_allows_new_project_below_valid_symlink(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    real_root = tmp_path / "real-root"
    real_root.mkdir()
    valid_link = outside / "valid-link"
    valid_link.symlink_to(real_root)

    proc = _run_cli(
        "--format",
        "json",
        "deepresearch",
        "start",
        "--project",
        "valid-link/new-study",
        "--question",
        "Can a new project start below a valid symlink?",
        cwd=outside,
    )

    assert proc.returncode == 0
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True
    assert (real_root / "new-study" / ".loopx" / "deepresearch" / "research.json").is_file()
