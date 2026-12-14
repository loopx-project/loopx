"""CLI input validation and fail-closed error handling for `loopx pr-review`."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


def _write_fixture(path: Path) -> Path:
    path.write_text(
        json.dumps(
            {
                "repository": "owner/repo",
                "reviewer_login": "alice",
                "pull_requests": [],
            }
        ),
        encoding="utf-8",
    )
    return path


def _run_pr_review_cli(
    *args: str,
    cwd: Path,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    merged_env = os.environ.copy()
    merged_env["LOOPX_USAGE_PING"] = "0"
    if env:
        merged_env.update(env)
    return subprocess.run(
        [sys.executable, "-m", "loopx.entrypoint", "--format", "json", "pr-review", *args],
        cwd=cwd,
        env=merged_env,
        capture_output=True,
        text=True,
        check=False,
    )


def _assert_json_failure(
    result: subprocess.CompletedProcess[str],
    *,
    expected_substring: str,
) -> dict[str, object]:
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "Traceback" not in result.stderr, result.stderr
    assert "Traceback" not in result.stdout, result.stdout
    payload = json.loads(result.stdout)
    assert isinstance(payload, dict), payload
    assert payload["ok"] is False, payload
    assert expected_substring in str(payload.get("error") or ""), payload
    return payload


@pytest.mark.parametrize("bad_limit", ["0", "-1", "-50"])
def test_pr_review_rejects_non_positive_limit(tmp_path: Path, bad_limit: str) -> None:
    fixture = _write_fixture(tmp_path / "fixture.json")
    result = _run_pr_review_cli(
        "--fixture", str(fixture), "--limit", bad_limit, cwd=tmp_path
    )
    _assert_json_failure(result, expected_substring="--limit must be a positive integer")


@pytest.mark.parametrize(
    ("extra_args", "expected_error"),
    [
        (["--goal-id", ""], "--goal-id must not be empty"),
        (["--goal-id", "   "], "--goal-id must not be empty"),
        (["--goal-id", "../evil-goal"], "single path segment"),
        (["--agent-id", ""], "--agent-id must not be empty"),
        (["--agent-id", "   "], "--agent-id must not be empty"),
        (["--repo", ""], "--repo must not be empty"),
        (["--repo", "   "], "--repo must not be empty"),
        (["--since", ""], "--since must not be empty"),
        (["--since", "   "], "--since must not be empty"),
        (["--check-merge-readiness", ""], "--check-merge-readiness must not be empty"),
        (["--check-merge-readiness", "   "], "--check-merge-readiness must not be empty"),
        (["--check-approval-closeout", ""], "--check-approval-closeout must not be empty"),
        (["--check-approval-closeout", "   "], "--check-approval-closeout must not be empty"),
        (["--check-result", "", "--packet", ""], "--check-result must not be empty"),
        (["--check-result", "result.json", "--packet", "   "], "--packet must not be empty"),
        (
            ["--autonomous-observation", "--previous-observation-json", "   "],
            "--previous-observation-json must not be empty",
        ),
        (
            ["--autonomous-observation", "--observation-state-file", ""],
            "--observation-state-file must not be empty",
        ),
        (
            ["--autonomous-observation", "--observation-state-file", "   "],
            "--observation-state-file must not be empty",
        ),
        (["--target-exact-head", "   "], "--target-exact-head entries must not be empty"),
        (["--fresh-audit-exact-head", "   "], "--fresh-audit-exact-head entries must not be empty"),
        (
            ["--autonomous-observation", "--projected-exact-head", "   "],
            "--projected-exact-head entries must not be empty",
        ),
        (
            ["--autonomous-observation", "--handled-exact-head", "   "],
            "--handled-exact-head entries must not be empty",
        ),
    ],
)
def test_pr_review_rejects_blank_or_traversal_flags_without_side_effects(
    tmp_path: Path,
    extra_args: list[str],
    expected_error: str,
) -> None:
    work_dir = tmp_path / "cwd"
    work_dir.mkdir()
    fixture = _write_fixture(tmp_path / "fixture.json")

    result = _run_pr_review_cli(
        "--fixture", str(fixture), *extra_args, cwd=work_dir
    )
    _assert_json_failure(result, expected_substring=expected_error)
    assert list(work_dir.iterdir()) == []


@pytest.mark.parametrize("blank_fixture", ["", "   "])
def test_pr_review_rejects_blank_fixture_instead_of_live_scan(
    tmp_path: Path,
    blank_fixture: str,
) -> None:
    result = _run_pr_review_cli("--fixture", blank_fixture, cwd=tmp_path)
    _assert_json_failure(result, expected_substring="--fixture must not be empty")


def test_pr_review_rejects_invalid_observation_state_file_targets(
    tmp_path: Path,
) -> None:
    fixture = _write_fixture(tmp_path / "fixture.json")
    dir_target = tmp_path / "checkpoint-dir"
    dir_target.mkdir()
    dangling_target = tmp_path / "dangling-checkpoint.json"
    dangling_target.symlink_to(tmp_path / "missing-checkpoint-target.json")
    file_parent = tmp_path / "file-parent"
    file_parent.write_text("not a dir", encoding="utf-8")
    dangling_parent = tmp_path / "dangling-parent"
    dangling_parent.symlink_to(tmp_path / "missing-parent-dir")

    cases = [
        (dir_target, "--observation-state-file must be a file path, not a directory"),
        (dangling_target, "--observation-state-file must not be a dangling symlink"),
        (file_parent / "state.json", "--observation-state-file parent must be a directory"),
        (
            file_parent / "nested" / "state.json",
            "--observation-state-file parent must be a directory",
        ),
        (
            dangling_parent / "state.json",
            "--observation-state-file parent must not be a dangling symlink",
        ),
        (
            dangling_parent / "nested" / "state.json",
            "--observation-state-file parent must not be a dangling symlink",
        ),
    ]
    for target, expected_error in cases:
        result = _run_pr_review_cli(
            "--fixture",
            str(fixture),
            "--autonomous-observation",
            "--observation-state-file",
            str(target),
            cwd=tmp_path,
        )
        _assert_json_failure(result, expected_substring=expected_error)
    assert not (tmp_path / "missing-checkpoint-target.json").exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX ~user home lookup failure")
@pytest.mark.parametrize(
    ("extra_args", "expected_flag"),
    [
        (["--fixture", "~loopx-missing-account/fixture.json"], "--fixture"),
        (
            [
                "--autonomous-observation",
                "--previous-observation-json",
                "~loopx-missing-account/prev.json",
            ],
            "--previous-observation-json",
        ),
        (
            [
                "--autonomous-observation",
                "--observation-state-file",
                "~loopx-missing-account/state.json",
            ],
            "--observation-state-file",
        ),
        (
            [
                "--check-result",
                "~loopx-missing-account/result.json",
                "--packet",
                "~loopx-missing-account/packet.json",
            ],
            "--packet",
        ),
    ],
)
def test_pr_review_handles_unknown_tilde_user_without_traceback(
    tmp_path: Path,
    extra_args: list[str],
    expected_flag: str,
) -> None:
    fixture = _write_fixture(tmp_path / "fixture.json")
    cli_args = (
        extra_args
        if "--fixture" in extra_args or "--check-result" in extra_args
        else ["--fixture", str(fixture), *extra_args]
    )
    result = _run_pr_review_cli(*cli_args, cwd=tmp_path)
    _assert_json_failure(
        result,
        expected_substring=f"{expected_flag} home directory could not be expanded",
    )


def test_pr_review_positive_parity_and_tilde_expansion(tmp_path: Path) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    _write_fixture(fake_home / "fixture.json")

    queue_res = _run_pr_review_cli(
        "--fixture",
        "~/fixture.json",
        "--limit",
        "5",
        "--autonomous-observation",
        "--observation-state-file",
        "~/state.json",
        cwd=tmp_path,
        env={"HOME": str(fake_home)},
    )
    assert queue_res.returncode == 0, (queue_res.stdout, queue_res.stderr)
    queue_payload = json.loads(queue_res.stdout)
    assert queue_payload["ok"] is True
    assert queue_payload["request"]["limit"] == 5
    assert (fake_home / "state.json").is_file()

    packet_path = fake_home / "packet.json"
    packet_path.write_text(queue_res.stdout, encoding="utf-8")
    result_path = fake_home / "result.json"
    result_path.write_text(json.dumps({"not": "complete"}), encoding="utf-8")
    check_res = _run_pr_review_cli(
        "--packet",
        "~/packet.json",
        "--check-result",
        "~/result.json",
        cwd=tmp_path,
        env={"HOME": str(fake_home)},
    )
    assert "Traceback" not in check_res.stderr
    check_payload = json.loads(check_res.stdout)
    assert check_payload["ok"] is False
    assert "unreadable" not in str(check_payload.get("error") or "")

    # Preserve non-empty paths containing trailing spaces and allow valid symlink parent dirs.
    real_dir = tmp_path / "real-dir"
    real_dir.mkdir()
    symlink_dir = tmp_path / "symlink-dir"
    symlink_dir.symlink_to(real_dir)
    spaced_fixture = _write_fixture(tmp_path / "fixture-trailing ")
    symlink_res = _run_pr_review_cli(
        "--fixture",
        str(spaced_fixture),
        "--autonomous-observation",
        "--observation-state-file",
        str(symlink_dir / "nested" / "state.json"),
        cwd=tmp_path,
    )
    assert symlink_res.returncode == 0, (symlink_res.stdout, symlink_res.stderr)
    assert json.loads(symlink_res.stdout)["ok"] is True
    assert (real_dir / "nested" / "state.json").is_file()
