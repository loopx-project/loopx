from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from tests.capabilities.test_review_batch import _request


def _run_cli(
    args: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
    stdin_text: str | None = None,
    fmt: str = "json",
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "loopx.cli", "--format", fmt, *args],
        cwd=str(cwd),
        env=env,
        input=stdin_text,
        capture_output=True,
        text=True,
        check=False,
    )


def _assert_error(
    completed: subprocess.CompletedProcess[str],
    *,
    command: str,
    expected_substring: str,
    forbidden_fragments: tuple[str, ...] = (),
) -> dict[str, object]:
    assert completed.returncode == 1, completed.stderr
    assert "Traceback" not in completed.stderr
    payload = json.loads(completed.stdout)
    assert isinstance(payload, dict)
    assert payload["ok"] is False
    assert payload["schema_version"] == "review_batch_error_v0"
    assert payload["command"] == command
    assert expected_substring in str(payload["error"])
    for fragment in forbidden_fragments:
        assert fragment not in completed.stdout + completed.stderr
    return payload


@pytest.mark.parametrize("blank_path", ["", "   ", "\t"])
def test_review_batch_rejects_blank_paths_fail_closed(
    tmp_path: Path,
    blank_path: str,
) -> None:
    req_file = tmp_path / "req.json"
    req_file.write_text("{}", encoding="utf-8")

    compose_res = _run_cli(
        ["review-batch", "compose", "--request-json", blank_path],
        cwd=tmp_path,
    )
    _assert_error(compose_res, command="compose", expected_substring="--request-json")

    bind_batch = _run_cli(
        [
            "review-batch",
            "bind-decisions",
            "--batch-json",
            blank_path,
            "--decisions-json",
            str(req_file),
        ],
        cwd=tmp_path,
    )
    _assert_error(bind_batch, command="bind-decisions", expected_substring="--batch-json")

    bind_decisions = _run_cli(
        [
            "review-batch",
            "bind-decisions",
            "--batch-json",
            str(req_file),
            "--decisions-json",
            blank_path,
        ],
        cwd=tmp_path,
    )
    _assert_error(
        bind_decisions, command="bind-decisions", expected_substring="--decisions-json"
    )


def test_review_batch_bind_decisions_markdown_error_uses_decision_heading(
    tmp_path: Path,
) -> None:
    completed = _run_cli(
        [
            "review-batch",
            "bind-decisions",
            "--batch-json",
            "   ",
            "--decisions-json",
            "   ",
        ],
        cwd=tmp_path,
        fmt="markdown",
    )
    assert completed.returncode == 1, completed.stderr
    assert "Traceback" not in completed.stderr
    assert completed.stdout.startswith("# Review Batch Decision Error\n")
    assert "--batch-json" in completed.stdout


def test_review_batch_rejects_dual_stdin_and_sanitizes_path_in_errors(
    tmp_path: Path,
) -> None:
    dual = _run_cli(
        [
            "review-batch",
            "bind-decisions",
            "--batch-json",
            "-",
            "--decisions-json",
            "-",
        ],
        cwd=tmp_path,
        stdin_text="{}",
    )
    _assert_error(
        dual,
        command="bind-decisions",
        expected_substring="cannot both read from stdin",
    )

    secret_dir = tmp_path / "private-dir-secret"
    secret_dir.mkdir()
    dir_res = _run_cli(
        ["review-batch", "compose", "--request-json", str(secret_dir)],
        cwd=tmp_path,
    )
    _assert_error(
        dir_res,
        command="compose",
        expected_substring="not a directory",
        forbidden_fragments=("private-dir-secret",),
    )

    non_obj = tmp_path / "private-list-secret.json"
    non_obj.write_text("[1, 2, 3]", encoding="utf-8")
    list_res = _run_cli(
        ["review-batch", "compose", "--request-json", str(non_obj)],
        cwd=tmp_path,
    )
    _assert_error(
        list_res,
        command="compose",
        expected_substring="--request-json must contain a JSON object",
        forbidden_fragments=("private-list-secret.json",),
    )

    bad_json = tmp_path / "private-bad-secret.json"
    bad_json.write_text("{broken", encoding="utf-8")
    bad_res = _run_cli(
        ["review-batch", "compose", "--request-json", str(bad_json)],
        cwd=tmp_path,
    )
    _assert_error(
        bad_res,
        command="compose",
        expected_substring="--request-json must contain valid JSON",
        forbidden_fragments=("private-bad-secret.json",),
    )

    stdin_res = _run_cli(
        ["review-batch", "compose", "--request-json", "-"],
        cwd=tmp_path,
        stdin_text=json.dumps(_request()),
    )
    assert stdin_res.returncode == 0, stdin_res.stderr
    assert json.loads(stdin_res.stdout)["schema_version"] == "review_batch_v0"


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlinks and ~user home expansion")
def test_review_batch_handles_home_expansion_missing_user_and_dangling_symlink(
    tmp_path: Path,
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    req_file = fake_home / "request.json"
    req_file.write_text(json.dumps(_request()), encoding="utf-8")
    env = {**os.environ, "HOME": str(fake_home)}

    composed = _run_cli(
        ["review-batch", "compose", "--request-json", "~/request.json"],
        cwd=tmp_path,
        env=env,
    )
    assert composed.returncode == 0, composed.stderr
    assert json.loads(composed.stdout)["schema_version"] == "review_batch_v0"

    missing_user = _run_cli(
        [
            "review-batch",
            "compose",
            "--request-json",
            "~loopx-missing-account/req.json",
        ],
        cwd=tmp_path,
        env=env,
    )
    _assert_error(
        missing_user,
        command="compose",
        expected_substring="--request-json could not expand home directory",
        forbidden_fragments=("loopx-missing-account",),
    )

    broken = tmp_path / "dangling-secret.json"
    broken.symlink_to(tmp_path / "missing-target.json")
    dangling = _run_cli(
        [
            "review-batch",
            "bind-decisions",
            "--batch-json",
            str(broken),
            "--decisions-json",
            str(req_file),
        ],
        cwd=tmp_path,
        env=env,
    )
    _assert_error(
        dangling,
        command="bind-decisions",
        expected_substring="--batch-json must point to an existing JSON file",
        forbidden_fragments=("dangling-secret.json", "missing-target.json"),
    )
