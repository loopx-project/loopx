"""CLI validation and error-boundary tests for `loopx workflow-skills`."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


def _run_cli(
    *args: str,
    cwd: Path,
    home: Path,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "loopx.cli", *args],
        cwd=cwd,
        env={
            **os.environ,
            "PYTHONPATH": str(REPO_ROOT),
            "LOOPX_USAGE_PING": "0",
            "HOME": str(home),
            "USERPROFILE": str(home),
            "CODEX_HOME": str(home / ".codex"),
            "AGY_HOME": str(home / ".gemini" / "config"),
        },
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )


def _assert_workflow_skills_error(
    result: subprocess.CompletedProcess[str],
    *,
    operation: str,
    reason_substring: str,
) -> dict[str, object]:
    assert result.returncode == 1
    assert "Traceback" not in result.stderr
    assert "Traceback" not in result.stdout
    payload = json.loads(result.stdout)
    assert isinstance(payload, dict)
    assert payload["schema_version"] == "loopx_workflow_skill_install_v0"
    assert payload["ok"] is False
    assert payload["operation"] == operation
    assert reason_substring in str(payload.get("reason") or "")
    return payload


@pytest.mark.parametrize(
    ("mode_flags", "expected_operation"),
    [
        ([], "inspect"),
        (["--install", "--dry-run"], "inspect"),
        (["--install"], "install"),
        (["--uninstall", "--dry-run"], "uninstall_preview"),
        (["--uninstall"], "uninstall"),
    ],
)
@pytest.mark.parametrize("blank_dir", ["", "   "])
def test_blank_skills_dir_fails_closed_without_writing_or_fallback(
    tmp_path: Path,
    mode_flags: list[str],
    expected_operation: str,
    blank_dir: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    home = tmp_path / "home"
    home.mkdir()

    result = _run_cli(
        "--format",
        "json",
        "workflow-skills",
        *mode_flags,
        "--skills-dir",
        blank_dir,
        cwd=outside,
        home=home,
    )
    _assert_workflow_skills_error(
        result,
        operation=expected_operation,
        reason_substring="--skills-dir must be a non-empty path",
    )
    assert list(outside.iterdir()) == []
    assert list(home.iterdir()) == []


@pytest.mark.parametrize("blank_value", ["", "   "])
@pytest.mark.parametrize(
    ("flag", "expected_reason"),
    [
        ("--agy-home", "--agy-home must be a non-empty path"),
        ("--cli-bin", "--cli-bin must not be empty"),
    ],
)
def test_blank_agy_home_and_cli_bin_fail_closed(
    tmp_path: Path,
    blank_value: str,
    flag: str,
    expected_reason: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    home = tmp_path / "home"
    home.mkdir()

    result = _run_cli(
        "--format",
        "json",
        "workflow-skills",
        "--install",
        flag,
        blank_value,
        cwd=outside,
        home=home,
    )
    _assert_workflow_skills_error(
        result,
        operation="install",
        reason_substring=expected_reason,
    )
    assert list(outside.iterdir()) == []
    assert list(home.iterdir()) == []


@pytest.mark.parametrize("flag", ["--skills-dir", "--agy-home"])
@pytest.mark.parametrize("target_kind", ["regular_file", "broken_symlink"])
@pytest.mark.parametrize(
    ("mode_flags", "expected_operation"),
    [
        (["--dry-run"], "inspect"),
        (["--install"], "install"),
    ],
)
def test_file_or_broken_symlink_target_fails_closed_without_traceback(
    tmp_path: Path,
    flag: str,
    target_kind: str,
    mode_flags: list[str],
    expected_operation: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    target = tmp_path / f"bad-{target_kind}"
    if target_kind == "regular_file":
        target.write_text("occupied\n", encoding="utf-8")
        expected_reason = f"{flag} must be a directory path, not a regular file"
    else:
        target.symlink_to(tmp_path / "missing-dir")
        expected_reason = f"{flag} must not be a broken symbolic link"

    result = _run_cli(
        "--format",
        "json",
        "workflow-skills",
        *mode_flags,
        flag,
        str(target),
        cwd=outside,
        home=home,
    )
    _assert_workflow_skills_error(
        result,
        operation=expected_operation,
        reason_substring=expected_reason,
    )
    if target_kind == "regular_file":
        assert target.read_text(encoding="utf-8") == "occupied\n"
    assert list(outside.iterdir()) == []
    assert list(home.iterdir()) == []


def test_markdown_error_and_valid_install_round_trip(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    home = tmp_path / "home"
    home.mkdir()

    md_err = _run_cli(
        "--format",
        "markdown",
        "workflow-skills",
        "--install",
        "--skills-dir",
        "   ",
        cwd=outside,
        home=home,
    )
    assert md_err.returncode == 1
    assert "Traceback" not in md_err.stderr
    assert "# LoopX Workflow Skills" in md_err.stdout
    assert "--skills-dir must be a non-empty path" in md_err.stdout

    skills_dir = tmp_path / "valid-skills"
    install = _run_cli(
        "--format",
        "json",
        "workflow-skills",
        "--install",
        "--skills-dir",
        str(skills_dir),
        cwd=outside,
        home=home,
    )
    assert install.returncode == 0, install.stderr
    payload = json.loads(install.stdout)
    assert payload["ok"] is True
    assert payload["operation"] == "install"
    assert (skills_dir / "loopx" / "SKILL.md").is_file()
    assert list(outside.iterdir()) == []


@pytest.mark.skipif(
    os.name == "nt", reason="POSIX ~user home lookup raises RuntimeError"
)
@pytest.mark.parametrize("flag", ["--skills-dir", "--agy-home"])
def test_missing_home_user_target_fails_closed_without_traceback(
    tmp_path: Path,
    flag: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    home = tmp_path / "home"
    home.mkdir()

    result = _run_cli(
        "--format",
        "json",
        "workflow-skills",
        "--install",
        flag,
        "~loopx-missing-account/skills",
        cwd=outside,
        home=home,
    )
    _assert_workflow_skills_error(
        result,
        operation="install",
        reason_substring=f"{flag} could not expand home directory",
    )
    assert list(outside.iterdir()) == []
    assert list(home.iterdir()) == []


def test_workflow_skills_rejects_broken_and_file_parent_ancestors_allows_valid_symlink_parent(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    fake_home = tmp_path / "home"
    fake_home.mkdir()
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
            "workflow-skills",
            "--skills-dir",
            str(parent / "new-skills"),
            cwd=outside,
            home=fake_home,
        )
        assert proc.returncode == 1
        payload = json.loads(proc.stdout)
        assert payload["ok"] is False
        assert "--skills-dir" in str(payload.get("reason") or "")
        assert fragment in str(payload.get("reason") or "")

    proc_ok = _run_cli(
        "--format",
        "json",
        "workflow-skills",
        "--skills-dir",
        str(valid_link / "new-skills"),
        cwd=outside,
        home=fake_home,
    )
    assert proc_ok.returncode == 0
    assert json.loads(proc_ok.stdout)["ok"] is True
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("rel_path", ["missing/../broken", "missing/../broken/child"])
def test_workflow_skills_rejects_broken_link_via_missing_dotdot(
    tmp_path: Path,
    rel_path: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    absent = outside / "absent"
    (outside / "broken").symlink_to(absent)

    proc = _run_cli(
        "--format",
        "json",
        "workflow-skills",
        "--skills-dir",
        rel_path,
        cwd=outside,
        home=fake_home,
    )
    assert proc.returncode == 1
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert "--skills-dir" in str(payload.get("reason") or "")
    assert "broken symbolic link" in str(payload.get("reason") or "")
    assert not absent.exists()
