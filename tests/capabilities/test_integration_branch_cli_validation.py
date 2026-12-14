from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from loopx.cli import main

_UNKNOWN_TILDE_USER = "~loopx-missing-user-xyz-99999"


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def _commit(repo: Path, rel_path: str, content: str, message: str) -> str:
    target = repo / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    _git(repo, "add", rel_path)
    _git(repo, "commit", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def _repository(tmp_path: Path, name: str = "repo") -> Path:
    repo = tmp_path / name
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "LoopX Test")
    _git(repo, "config", "user.email", "loopx@example.invalid")
    _commit(repo, ".gitignore", ".loopx/\n", "ignore LoopX state")
    _commit(repo, "shared.txt", "base\n", "base")
    _git(repo, "switch", "-c", "feature-a")
    _commit(repo, "a.txt", "a1\n", "feature a")
    _git(repo, "switch", "main")
    return repo


def _run_entrypoint(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "loopx.entrypoint", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.skipif(os.name == "nt", reason="POSIX unknown ~user expansion error")
def test_entrypoint_unknown_tilde_user_fails_closed_without_traceback(
    tmp_path: Path,
) -> None:
    repo = _repository(tmp_path)
    commands = [
        [
            "integration-branch",
            "configure",
            "--repo-path",
            f"{_UNKNOWN_TILDE_USER}/repo",
            "--base-ref",
            "main",
            "--integration-branch",
            "codex/local-integration",
            "--source-branch",
            "feature-a",
            "--format",
            "json",
        ],
        [
            "integration-branch",
            "status",
            "--repo-path",
            f"{_UNKNOWN_TILDE_USER}/repo",
            "--format",
            "json",
        ],
        [
            "integration-branch",
            "sync",
            "--repo-path",
            f"{_UNKNOWN_TILDE_USER}/repo",
            "--format",
            "json",
        ],
        [
            "integration-branch",
            "configure",
            "--repo-path",
            str(repo),
            "--plan-file",
            f"{_UNKNOWN_TILDE_USER}/plan.json",
            "--base-ref",
            "main",
            "--integration-branch",
            "codex/local-integration",
            "--source-branch",
            "feature-a",
            "--format",
            "json",
        ],
        [
            "integration-branch",
            "status",
            "--repo-path",
            str(repo),
            "--plan-file",
            f"{_UNKNOWN_TILDE_USER}/plan.json",
            "--format",
            "json",
        ],
        [
            "integration-branch",
            "sync",
            "--repo-path",
            str(repo),
            "--plan-file",
            f"{_UNKNOWN_TILDE_USER}/plan.json",
            "--format",
            "json",
        ],
    ]
    for argv in commands:
        completed = _run_entrypoint(*argv, cwd=tmp_path)
        assert completed.returncode == 2
        assert "Traceback" not in completed.stderr
        assert "Traceback" not in completed.stdout
        payload = json.loads(completed.stdout)
        assert payload["ok"] is False
        assert payload["status"] == "invalid_state"
        assert "home directory" in payload["error"]


@pytest.mark.parametrize(
    "command_args",
    [
        [
            "integration-branch",
            "configure",
            "--base-ref",
            "main",
            "--integration-branch",
            "codex/local-integration",
            "--source-branch",
            "feature-a",
        ],
        ["integration-branch", "status"],
        ["integration-branch", "sync"],
    ],
)
def test_invalid_repo_path_fails_closed(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    command_args: list[str],
) -> None:
    regular_file = tmp_path / "not-a-dir"
    regular_file.write_text("file\n", encoding="utf-8")
    file_link = tmp_path / "file-link"
    file_link.symlink_to(regular_file)
    dangling = tmp_path / "dangling"
    dangling.symlink_to(tmp_path / "missing-target")

    cases = [
        ("", "--repo-path must be a non-empty path"),
        ("   ", "--repo-path must be a non-empty path"),
        ("\t\n", "--repo-path must be a non-empty path"),
        (f"{tmp_path}\x00bad", "NUL"),
        (str(tmp_path / "missing-repo"), "does not exist"),
        (str(regular_file), "must be a directory"),
        (str(regular_file / "nested"), "parent must be a directory"),
        (str(file_link), "must be a directory"),
        (str(dangling), "dangling symlink"),
        (str(dangling / "nested"), "parent is a dangling symlink"),
    ]
    for repo_arg, expected_phrase in cases:
        rc = main([*command_args, "--repo-path", repo_arg, "--format", "json"])
        assert rc == 2
        payload = json.loads(capsys.readouterr().out)
        assert payload["ok"] is False
        assert payload["status"] == "invalid_state"
        assert expected_phrase in payload["error"]


@pytest.mark.parametrize(
    "command_args",
    [
        [
            "integration-branch",
            "configure",
            "--base-ref",
            "main",
            "--integration-branch",
            "codex/local-integration",
            "--source-branch",
            "feature-a",
        ],
        ["integration-branch", "status"],
        ["integration-branch", "sync"],
    ],
)
def test_invalid_plan_file_and_non_utf8_fail_closed(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    command_args: list[str],
) -> None:
    repo = _repository(tmp_path)
    state_root = repo / ".loopx"
    state_root.mkdir()
    plan_dir = state_root / "plan-dir"
    plan_dir.mkdir()
    dir_link = state_root / "plan-dir-link"
    dir_link.symlink_to(plan_dir, target_is_directory=True)
    dangling_plan = state_root / "dangling.json"
    dangling_plan.symlink_to(state_root / "missing.json")
    dangling_parent = state_root / "dangling-parent"
    dangling_parent.symlink_to(state_root / "missing-dir")
    file_parent = state_root / "blocker-file"
    file_parent.write_text("not-a-dir\n", encoding="utf-8")
    bad_utf8 = state_root / "bad-utf8.json"
    bad_utf8.write_bytes(b"\xff\xfe\x00")

    cases = [
        ("", "--plan-file must be a non-empty path"),
        ("   ", "--plan-file must be a non-empty path"),
        (".loopx/bad\x00.json", "NUL"),
        (".loopx/plan-dir", "not a directory"),
        (".loopx/plan-dir-link", "not a directory"),
        (".loopx/dangling.json", "dangling symlink"),
        (".loopx/dangling-parent/plan.json", "parent is a dangling symlink"),
        (".loopx/blocker-file/plan.json", "parent must be a directory"),
        (".loopx/bad-utf8.json", "UTF-8"),
    ]
    for plan_arg, expected_phrase in cases:
        rc = main(
            [
                *command_args,
                "--repo-path",
                str(repo),
                "--plan-file",
                plan_arg,
                "--format",
                "json",
            ]
        )
        assert rc == 2
        payload = json.loads(capsys.readouterr().out)
        assert payload["ok"] is False
        assert payload["status"] == "invalid_state"
        assert expected_phrase in payload["error"]


def test_invalid_loopx_state_root_fails_closed(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo_file = _repository(tmp_path, "repo-file-state")
    (repo_file / ".loopx").write_text("file\n", encoding="utf-8")
    assert (
        main(
            [
                "integration-branch",
                "status",
                "--repo-path",
                str(repo_file),
                "--format",
                "json",
            ]
        )
        == 2
    )
    payload = json.loads(capsys.readouterr().out)
    assert "must be a directory" in payload["error"]

    repo_dangling = _repository(tmp_path, "repo-dangling-state")
    (repo_dangling / ".loopx").symlink_to(repo_dangling / "missing-state")
    assert (
        main(
            [
                "integration-branch",
                "status",
                "--repo-path",
                str(repo_dangling),
                "--format",
                "json",
            ]
        )
        == 2
    )
    payload = json.loads(capsys.readouterr().out)
    assert "dangling symlink" in payload["error"]


def test_blank_source_branch_and_candidate_ref_fail_closed(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = _repository(tmp_path)

    # Mixed valid + blank --source-branch must fail closed, never silently drop.
    rc = main(
        [
            "integration-branch",
            "configure",
            "--repo-path",
            str(repo),
            "--base-ref",
            "main",
            "--integration-branch",
            "codex/local-integration",
            "--source-branch",
            "feature-a",
            "--source-branch",
            "   ",
            "--format",
            "json",
        ]
    )
    assert rc == 2
    payload = json.loads(capsys.readouterr().out)
    assert "source branch must not be empty" in payload["error"]

    # Configure and sync so the integration branch is already in_sync.
    assert (
        main(
            [
                "integration-branch",
                "configure",
                "--repo-path",
                str(repo),
                "--base-ref",
                "main",
                "--integration-branch",
                "codex/local-integration",
                "--source-branch",
                "feature-a",
                "--execute",
                "--format",
                "json",
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert (
        main(
            [
                "integration-branch",
                "sync",
                "--repo-path",
                str(repo),
                "--execute",
                "--format",
                "json",
            ]
        )
        == 0
    )
    capsys.readouterr()

    # Blank --candidate-ref must still fail closed even when already_in_sync.
    for blank_candidate in ("", "   "):
        rc = main(
            [
                "integration-branch",
                "sync",
                "--repo-path",
                str(repo),
                "--candidate-ref",
                blank_candidate,
                "--format",
                "json",
            ]
        )
        assert rc == 2
        payload = json.loads(capsys.readouterr().out)
        assert "--candidate-ref must not be empty" in payload["error"]


def test_positive_controls_trailing_space_tilde_symlink_and_markdown_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plain = _repository(tmp_path, "repo")
    target_repo = _repository(tmp_path, "repo ") if os.name != "nt" else plain

    assert (
        main(
            [
                "integration-branch",
                "configure",
                "--repo-path",
                str(target_repo),
                "--base-ref",
                "main",
                "--integration-branch",
                "codex/local-integration",
                "--source-branch",
                "feature-a",
                "--execute",
                "--format",
                "json",
            ]
        )
        == 0
    )
    configured = json.loads(capsys.readouterr().out)
    assert Path(configured["plan_file"]) == (
        target_repo.resolve() / ".loopx" / "integration-branch.json"
    )
    if os.name != "nt":
        assert not (plain / ".loopx" / "integration-branch.json").exists()

    # Valid symlink to repository works cleanly.
    repo_link = tmp_path / "repo-link"
    repo_link.symlink_to(target_repo, target_is_directory=True)
    assert (
        main(
            [
                "integration-branch",
                "status",
                "--repo-path",
                str(repo_link),
                "--format",
                "json",
            ]
        )
        == 0
    )
    via_link = json.loads(capsys.readouterr().out)
    assert via_link["ok"] is True
    assert via_link["status"] == "drifted"

    # Valid ~/ expansion works for both --repo-path and --plan-file across POSIX and Windows.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.delenv("HOMEDRIVE", raising=False)
    monkeypatch.delenv("HOMEPATH", raising=False)
    tilde_name = target_repo.name
    assert (
        main(
            [
                "integration-branch",
                "status",
                "--repo-path",
                f"~/{tilde_name}",
                "--plan-file",
                f"~/{tilde_name}/.loopx/integration-branch.json",
                "--format",
                "json",
            ]
        )
        == 0
    )
    via_tilde = json.loads(capsys.readouterr().out)
    assert via_tilde["ok"] is True

    # Markdown error output includes `- error:`.
    assert (
        main(
            [
                "integration-branch",
                "status",
                "--repo-path",
                "   ",
                "--format",
                "markdown",
            ]
        )
        == 2
    )
    rendered = capsys.readouterr().out
    assert "- status: `invalid_state`" in rendered
    assert "- error: `--repo-path must be a non-empty path`" in rendered
