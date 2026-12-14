from __future__ import annotations

import io
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from loopx.capabilities.project_skill_delivery.core import (
    inspect_project_skill,
    project_skill_target,
    resolve_project_root,
)
from loopx.capabilities.project_skill_delivery.worktrees import (
    manage_repository_skill,
    sync_repository_skills,
)
from loopx.cli import main

_UNKNOWN_TILDE_USER = "~loopx-missing-user-xyz-99999"


def _connected_project(root: Path, name: str = "project") -> Path:
    project = root / name
    registry = project / ".loopx" / "registry.json"
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text("{}\n", encoding="utf-8")
    return project


def _wave_request_json() -> str:
    return json.dumps(
        {
            "ordered_material_refs": ["material-a", "material-b"],
            "top_window_size": 2,
        }
    )


def _run_entrypoint(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "loopx.entrypoint", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.skipif(os.name == "nt", reason="POSIX unknown ~user expansion error")
@pytest.mark.parametrize(
    "argv",
    [
        [
            "project-skill",
            "status",
            "--project",
            f"{_UNKNOWN_TILDE_USER}/project",
            "--skill",
            "loopx-material",
            "--format",
            "json",
        ],
        [
            "project-skill",
            "sync",
            "--project",
            f"{_UNKNOWN_TILDE_USER}/project",
            "--format",
            "json",
        ],
        [
            "material-lifecycle",
            "skill-status",
            "--project",
            f"{_UNKNOWN_TILDE_USER}/project",
            "--format",
            "json",
        ],
        [
            "material-lifecycle",
            "plan-wave-rerank",
            "--input",
            f"{_UNKNOWN_TILDE_USER}/request.json",
            "--format",
            "json",
        ],
    ],
)
def test_entrypoint_unknown_tilde_user_fails_closed_without_traceback(
    tmp_path: Path,
    argv: list[str],
) -> None:
    completed = _run_entrypoint(*argv, cwd=tmp_path)
    assert completed.returncode == 2
    assert "Traceback" not in completed.stderr
    assert "Traceback" not in completed.stdout
    payload = json.loads(completed.stdout)
    assert payload["ok"] is False
    assert payload["status"] == "blocked"
    assert "home directory" in payload["error"]


@pytest.mark.parametrize("blank_project", ["", "   ", "\t\n"])
@pytest.mark.parametrize(
    "command_args",
    [
        ["project-skill", "status", "--skill", "loopx-material"],
        ["project-skill", "install", "--skill", "loopx-material"],
        ["project-skill", "uninstall", "--skill", "loopx-material"],
        ["project-skill", "status", "--skill", "loopx-material", "--all-worktrees"],
        ["project-skill", "sync"],
        ["material-lifecycle", "skill-status"],
        ["material-lifecycle", "install-skill"],
        ["material-lifecycle", "uninstall-skill"],
    ],
)
def test_blank_project_flag_fails_closed(
    capsys: pytest.CaptureFixture[str],
    blank_project: str,
    command_args: list[str],
) -> None:
    rc = main([*command_args, "--project", blank_project, "--format", "json"])
    assert rc == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["status"] == "blocked"
    assert payload["surfaces"] == []
    assert "--project must be a non-empty path" in payload["error"]


@pytest.mark.parametrize(
    "command_args",
    [
        ["project-skill", "status", "--skill", "loopx-material"],
        ["project-skill", "install", "--skill", "loopx-material", "--execute"],
        ["project-skill", "uninstall", "--skill", "loopx-material", "--execute"],
        ["project-skill", "sync"],
        ["material-lifecycle", "skill-status"],
        ["material-lifecycle", "install-skill", "--execute"],
        ["material-lifecycle", "uninstall-skill", "--execute"],
    ],
)
def test_invalid_project_targets_fail_closed(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    command_args: list[str],
) -> None:
    regular_file = tmp_path / "not-a-dir"
    regular_file.write_text("file\n", encoding="utf-8")
    missing_dir = tmp_path / "does-not-exist"
    dangling = tmp_path / "dangling-link"
    dangling.symlink_to(tmp_path / "missing-target")
    file_link = tmp_path / "file-link"
    file_link.symlink_to(regular_file)

    cases = [
        (str(missing_dir), "does not exist"),
        (str(regular_file), "must be a directory"),
        (str(regular_file / "nested"), "parent must be a directory"),
        (str(file_link), "must be a directory"),
        (str(dangling), "dangling symlink"),
        (str(dangling / "nested"), "parent is a dangling symlink"),
        (f"{tmp_path}\x00bad", "NUL"),
    ]
    for project_arg, expected_phrase in cases:
        rc = main([*command_args, "--project", project_arg, "--format", "json"])
        assert rc == 2
        payload = json.loads(capsys.readouterr().out)
        assert payload["ok"] is False
        assert payload["status"] == "blocked"
        assert expected_phrase in payload["error"]
    assert not missing_dir.exists()


def test_project_path_preserves_trailing_space_supports_valid_tilde_and_symlink(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Coexisting directories differing only by a trailing space stay distinct.
    plain = _connected_project(tmp_path, "proj")
    spaced = _connected_project(tmp_path, "proj ")

    assert (
        main(
            [
                "project-skill",
                "install",
                "--project",
                str(spaced),
                "--skill",
                "loopx-material",
                "--execute",
                "--format",
                "json",
            ]
        )
        == 0
    )
    installed = json.loads(capsys.readouterr().out)
    assert Path(installed["project"]) == spaced.resolve()
    assert (spaced / ".agents" / "skills" / "loopx-material").is_dir()
    assert not (plain / ".agents").exists()

    # Valid symlink to an existing connected project works cleanly.
    valid_link = tmp_path / "proj-link"
    valid_link.symlink_to(spaced, target_is_directory=True)
    assert (
        main(
            [
                "material-lifecycle",
                "skill-status",
                "--project",
                str(valid_link),
                "--format",
                "json",
            ]
        )
        == 0
    )
    via_link = json.loads(capsys.readouterr().out)
    assert via_link["status"] == "current"
    assert via_link["managed"] is True

    # Valid ~/ expansion works when HOME points to an existing parent directory.
    monkeypatch.setenv("HOME", str(tmp_path))
    assert (
        main(
            [
                "project-skill",
                "status",
                "--project",
                "~/proj",
                "--skill",
                "loopx-material",
                "--format",
                "json",
            ]
        )
        == 0
    )
    via_tilde = json.loads(capsys.readouterr().out)
    assert Path(via_tilde["project"]) == plain.resolve()
    assert via_tilde["status"] == "missing"

    # Markdown rendering reports validation errors cleanly.
    assert (
        main(
            [
                "material-lifecycle",
                "skill-status",
                "--project",
                "   ",
                "--format",
                "markdown",
            ]
        )
        == 2
    )
    rendered = capsys.readouterr().out
    assert "- status: `blocked`" in rendered
    assert "--project must be a non-empty path" in rendered


def test_plan_wave_rerank_input_validation_and_positive_controls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    regular_file = tmp_path / "blocker"
    regular_file.write_text("not-a-dir\n", encoding="utf-8")
    subdir = tmp_path / "dir-input"
    subdir.mkdir()
    dir_link = tmp_path / "dir-link"
    dir_link.symlink_to(subdir, target_is_directory=True)
    dangling = tmp_path / "dangling-input"
    dangling.symlink_to(tmp_path / "missing-input.json")
    bad_utf8 = tmp_path / "bad-utf8.json"
    bad_utf8.write_bytes(b"\xff\xfe\x00")
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not-json", encoding="utf-8")

    invalid_cases = [
        ("", "non-empty file path"),
        ("   ", "non-empty file path"),
        (f"{tmp_path}\x00req.json", "NUL"),
        (str(tmp_path / "missing.json"), "does not exist"),
        (str(subdir), "not a directory"),
        (str(dir_link), "not a directory"),
        (str(dangling), "dangling symlink"),
        (str(dangling / "request.json"), "parent is a dangling symlink"),
        (str(regular_file / "request.json"), "parent must be a directory"),
        (str(bad_utf8), "utf-8"),
        (str(bad_json), "Expecting"),
    ]
    for input_arg, expected_phrase in invalid_cases:
        rc = main(
            [
                "material-lifecycle",
                "plan-wave-rerank",
                "--input",
                input_arg,
                "--format",
                "json",
            ]
        )
        assert rc == 2
        payload = json.loads(capsys.readouterr().out)
        assert payload["ok"] is False
        assert payload["status"] == "blocked"
        assert payload["apply_authorized"] is False
        assert payload["capability"]["capability_id"] == "material_lifecycle"
        assert expected_phrase in payload["error"]

    # Positive controls: trailing-space filename, valid symlink, ~/ path, and stdin.
    spaced_file = tmp_path / "wave-request.json "
    spaced_file.write_text(_wave_request_json(), encoding="utf-8")
    file_link = tmp_path / "wave-link.json"
    file_link.symlink_to(spaced_file)
    monkeypatch.setenv("HOME", str(tmp_path))

    for valid_input in (str(spaced_file), str(file_link), "~/wave-request.json "):
        rc = main(
            [
                "material-lifecycle",
                "plan-wave-rerank",
                "--input",
                valid_input,
                "--format",
                "json",
            ]
        )
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["ok"] is True
        assert payload["status"] == "planned"
        assert payload["reordered_material_refs"] == ["material-a", "material-b"]

    monkeypatch.setattr("sys.stdin", io.StringIO(_wave_request_json()))
    assert (
        main(
            [
                "material-lifecycle",
                "plan-wave-rerank",
                "--input",
                "-",
                "--format",
                "json",
            ]
        )
        == 0
    )
    stdin_payload = json.loads(capsys.readouterr().out)
    assert stdin_payload["ok"] is True
    assert stdin_payload["reordered_material_refs"] == ["material-a", "material-b"]


def test_direct_project_skill_api_preserves_uncreated_dir_and_rejects_bad_paths(
    tmp_path: Path,
) -> None:
    uncreated = tmp_path / "future-store"
    assert resolve_project_root(uncreated) == uncreated.resolve()
    assert project_skill_target(uncreated, "loopx-material", "codex") == (
        uncreated.resolve() / ".agents" / "skills" / "loopx-material"
    )

    regular_file = tmp_path / "file.txt"
    regular_file.write_text("x\n", encoding="utf-8")
    dangling = tmp_path / "dangling"
    dangling.symlink_to(tmp_path / "nowhere")

    for bad_path in ("", "   ", regular_file, regular_file / "sub", dangling, dangling / "sub"):
        with pytest.raises(ValueError):
            resolve_project_root(bad_path)
        with pytest.raises(ValueError):
            inspect_project_skill(bad_path, "loopx-material")
        with pytest.raises(ValueError):
            manage_repository_skill(bad_path, "loopx-material", operation="status")
        with pytest.raises(ValueError):
            sync_repository_skills(bad_path)
