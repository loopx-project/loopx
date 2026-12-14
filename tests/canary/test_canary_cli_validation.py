"""CLI input validation and fail-closed error handling for `loopx canary`."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _run_canary_cli(
    *args: str,
    cwd: Path = REPO_ROOT,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    merged_env = os.environ.copy()
    merged_env["LOOPX_USAGE_PING"] = "0"
    if env:
        merged_env.update(env)
    return subprocess.run(
        [sys.executable, "-m", "loopx.entrypoint", *args],
        cwd=cwd,
        env=merged_env,
        capture_output=True,
        text=True,
        check=False,
    )


def _assert_json_failure(
    result: subprocess.CompletedProcess[str],
    *,
    expected_substring: str | None = None,
) -> dict[str, object]:
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "Traceback" not in result.stderr, result.stderr
    assert "Traceback" not in result.stdout, result.stdout
    payload = json.loads(result.stdout)
    assert isinstance(payload, dict), payload
    assert payload["ok"] is False, payload
    if expected_substring is not None:
        assert expected_substring in str(payload.get("error") or ""), payload
    return payload


@pytest.mark.parametrize(
    "subcommand_args",
    [
        ("profiles",),
        ("plan", "--changed-file", "README.md"),
        ("run", "--no-execute", "--changed-file", "README.md"),
        ("smoke-suite", "--no-execute"),
        ("coverage-audit",),
        ("premerge", "--no-execute", "--changed-file", "README.md"),
    ],
)
@pytest.mark.parametrize(
    ("bad_catalog_kind", "expected_error"),
    [
        ("blank", "--catalog must not be empty"),
        ("missing", "canary catalog is missing"),
        ("directory", "canary catalog is missing"),
        ("dangling", "canary catalog is missing"),
    ],
)
def test_canary_subcommands_fail_closed_on_invalid_catalog_path(
    tmp_path: Path,
    subcommand_args: tuple[str, ...],
    bad_catalog_kind: str,
    expected_error: str,
) -> None:
    if bad_catalog_kind == "blank":
        catalog_arg = "   "
    elif bad_catalog_kind == "missing":
        catalog_arg = str(tmp_path / "missing-catalog.md")
    elif bad_catalog_kind == "directory":
        catalog_arg = str(tmp_path)
    else:
        dangling = tmp_path / "dangling-catalog.md"
        dangling.symlink_to(tmp_path / "nonexistent-target.md")
        catalog_arg = str(dangling)

    result = _run_canary_cli(
        "--format",
        "json",
        "canary",
        *subcommand_args,
        "--catalog",
        catalog_arg,
    )
    _assert_json_failure(result, expected_substring=expected_error)


@pytest.mark.skipif(os.name == "nt", reason="POSIX ~user home lookup failure")
@pytest.mark.parametrize(
    "subcommand_args",
    [
        ("profiles",),
        ("plan", "--changed-file", "README.md"),
        ("run", "--no-execute", "--changed-file", "README.md"),
        ("smoke-suite", "--no-execute"),
        ("coverage-audit",),
        ("premerge", "--no-execute", "--changed-file", "README.md"),
    ],
)
def test_canary_catalog_unknown_tilde_user_returns_json_error_without_traceback(
    subcommand_args: tuple[str, ...],
) -> None:
    result = _run_canary_cli(
        "--format",
        "json",
        "canary",
        *subcommand_args,
        "--catalog",
        "~loopx-missing-account/catalog.md",
    )
    _assert_json_failure(
        result,
        expected_substring="--catalog home directory could not be expanded",
    )


def test_canary_profiles_rejects_non_utf8_catalog_without_traceback(
    tmp_path: Path,
) -> None:
    bad_catalog = tmp_path / "bad-utf8-catalog.md"
    bad_catalog.write_bytes(b"\xff\xfe\xfd")

    json_result = _run_canary_cli(
        "--format",
        "json",
        "canary",
        "profiles",
        "--catalog",
        str(bad_catalog),
    )
    _assert_json_failure(json_result)

    md_result = _run_canary_cli(
        "--format",
        "markdown",
        "canary",
        "profiles",
        "--catalog",
        str(bad_catalog),
    )
    assert md_result.returncode == 1
    assert "Traceback" not in md_result.stderr
    assert md_result.stdout.strip()


def test_canary_smoke_health_validates_receipts_threshold_and_review_limit() -> None:
    blank_receipt = _run_canary_cli(
        "--format", "json", "canary", "smoke-health", "--receipt", "   "
    )
    _assert_json_failure(
        blank_receipt, expected_substring="--receipt must not be empty"
    )

    for bad_threshold in ("nan", "inf", "-inf", "-1"):
        res = _run_canary_cli(
            "--format",
            "json",
            "canary",
            "smoke-health",
            f"--slow-threshold-seconds={bad_threshold}",
        )
        _assert_json_failure(res, expected_substring="--slow-threshold-seconds")

    for bad_limit in ("0", "-5"):
        res = _run_canary_cli(
            "--format",
            "json",
            "canary",
            "smoke-health",
            "--review-limit",
            bad_limit,
        )
        _assert_json_failure(
            res, expected_substring="--review-limit must be a positive integer"
        )

    ok_zero_threshold = _run_canary_cli(
        "--format",
        "json",
        "canary",
        "smoke-health",
        "--slow-threshold-seconds",
        "0",
    )
    assert ok_zero_threshold.returncode == 0, ok_zero_threshold.stderr
    assert json.loads(ok_zero_threshold.stdout)["ok"] is True


@pytest.mark.skipif(os.name == "nt", reason="POSIX ~user home lookup failure")
def test_canary_smoke_health_unknown_tilde_user_receipt_without_traceback() -> None:
    result = _run_canary_cli(
        "--format",
        "json",
        "canary",
        "smoke-health",
        "--receipt",
        "~loopx-missing-account/receipt.json",
    )
    _assert_json_failure(
        result,
        expected_substring="--receipt home directory could not be expanded",
    )


@pytest.mark.parametrize(
    ("args", "expected_error"),
    [
        (
            ("plan", "--changed-file", "README.md", "--max-checks-per-family", "0"),
            "--max-checks-per-family must be a positive integer",
        ),
        (
            ("plan", "--changed-file", "README.md", "--max-checks-per-profile", "-1"),
            "--max-checks-per-profile must be a positive integer",
        ),
        (
            ("run", "--no-execute", "--changed-file", "README.md", "--check-limit", "0"),
            "--check-limit must be a positive integer",
        ),
        (
            ("run", "--no-execute", "--changed-file", "README.md", "--timeout-seconds", "0"),
            "--timeout-seconds must be greater than 0",
        ),
        (
            ("run", "--no-execute", "--changed-file", "README.md", "--timeout-seconds", "nan"),
            "--timeout-seconds must be a finite number",
        ),
        (
            ("smoke-suite", "--no-execute", "--offset", "-1"),
            "--offset must be a non-negative integer",
        ),
        (
            ("smoke-suite", "--no-execute", "--limit", "-2"),
            "--limit must be a non-negative integer",
        ),
        (
            ("smoke-suite", "--no-execute", "--jobs", "0"),
            "--jobs must be a positive integer",
        ),
        (
            ("smoke-suite", "--no-execute", "--timeout-seconds", "inf"),
            "--timeout-seconds must be a finite number",
        ),
        (
            ("premerge", "--no-execute", "--changed-file", "README.md", "--jobs", "-2"),
            "--jobs must be a positive integer",
        ),
        (
            ("premerge", "--no-execute", "--changed-file", "README.md", "--timeout-seconds", "nan"),
            "--timeout-seconds must be a finite number",
        ),
        (
            ("premerge", "--no-execute", "--changed-file", "README.md", "--git-diff-base", "   "),
            "--git-diff-base must not be empty",
        ),
        (
            ("plan", "--from-git-diff", "--git-diff-base", "   "),
            "--git-diff-base must not be empty",
        ),
    ],
)
def test_canary_numeric_and_base_flags_fail_closed(
    args: tuple[str, ...],
    expected_error: str,
) -> None:
    result = _run_canary_cli("--format", "json", "canary", *args)
    _assert_json_failure(result, expected_substring=expected_error)


def test_canary_premerge_goal_id_and_runtime_root_fail_closed(
    tmp_path: Path,
) -> None:
    blank_goal = _run_canary_cli(
        "--format",
        "json",
        "canary",
        "premerge",
        "--no-execute",
        "--changed-file",
        "README.md",
        "--goal-id",
        "   ",
    )
    _assert_json_failure(blank_goal, expected_substring="--goal-id must not be empty")

    traversal_goal = _run_canary_cli(
        "--format",
        "json",
        "canary",
        "premerge",
        "--no-execute",
        "--changed-file",
        "README.md",
        "--goal-id",
        "../evil-goal",
    )
    _assert_json_failure(traversal_goal, expected_substring="single path segment")

    bad_registry = tmp_path / "broken-registry.json"
    bad_registry.write_text("{not-json", encoding="utf-8")
    broken_reg_result = _run_canary_cli(
        "--format",
        "json",
        "--registry",
        str(bad_registry),
        "canary",
        "premerge",
        "--no-execute",
        "--changed-file",
        "README.md",
        "--goal-id",
        "valid-goal",
    )
    _assert_json_failure(broken_reg_result)

    valid_registry = tmp_path / "registry.json"
    valid_registry.write_text(
        json.dumps(
            {
                "schema_version": "loopx_registry_v0",
                "common_runtime_root": str(tmp_path / "rt"),
                "goals": [],
            }
        ),
        encoding="utf-8",
    )
    file_runtime = tmp_path / "runtime-file"
    file_runtime.write_text("not a dir", encoding="utf-8")
    dangling_runtime = tmp_path / "dangling-runtime"
    dangling_runtime.symlink_to(tmp_path / "missing-runtime")

    for bad_runtime, expected in (
        ("   ", "--runtime-root must not be empty"),
        (str(file_runtime), "--runtime-root must be a directory"),
        (str(file_runtime / "nested" / "rt"), "--runtime-root must be a directory"),
        (str(dangling_runtime), "--runtime-root must be a directory"),
        (str(dangling_runtime / "nested" / "rt"), "--runtime-root must be a directory"),
    ):
        res = _run_canary_cli(
            "--format",
            "json",
            "--registry",
            str(valid_registry),
            "--runtime-root",
            bad_runtime,
            "canary",
            "premerge",
            "--no-execute",
            "--changed-file",
            "README.md",
            "--goal-id",
            "valid-goal",
        )
        _assert_json_failure(res, expected_substring=expected)


def test_canary_release_qualification_validates_paths_utf8_and_blank_flags(
    tmp_path: Path,
) -> None:
    valid_manifest = tmp_path / "manifest.json"
    valid_manifest.write_text(json.dumps({}), encoding="utf-8")
    bad_utf8_manifest = tmp_path / "bad-utf8.json"
    bad_utf8_manifest.write_bytes(b"\xff\xfe")
    file_repo = tmp_path / "not-a-repo-dir"
    file_repo.write_text("file", encoding="utf-8")
    dangling_repo = tmp_path / "dangling-repo"
    dangling_repo.symlink_to(tmp_path / "missing-repo")

    cases = [
        (["--manifest-json", "   "], "--manifest-json must not be empty"),
        (
            ["--manifest-json", str(valid_manifest), "--repo-root", "   "],
            "--repo-root must not be empty",
        ),
        (
            ["--manifest-json", str(valid_manifest), "--repo-root", str(file_repo)],
            "--repo-root must be a directory",
        ),
        (
            [
                "--manifest-json",
                str(valid_manifest),
                "--repo-root",
                str(file_repo / "nested" / "repo"),
            ],
            "--repo-root must be a directory",
        ),
        (
            ["--manifest-json", str(valid_manifest), "--repo-root", str(dangling_repo)],
            "--repo-root must be a directory",
        ),
        (
            [
                "--manifest-json",
                str(valid_manifest),
                "--repo-root",
                str(dangling_repo / "nested" / "repo"),
            ],
            "--repo-root must be a directory",
        ),
        (
            ["--manifest-json", str(valid_manifest), "--evaluations-dir", "   "],
            "--evaluations-dir must not be empty",
        ),
        (
            ["--manifest-json", str(valid_manifest), "--evaluation-json", "   "],
            "--evaluation-json must not be empty",
        ),
        (
            ["--manifest-json", str(valid_manifest), "--prior-stable-version", "   "],
            "--prior-stable-version must not be empty",
        ),
        (["--manifest-json", str(bad_utf8_manifest)], "manifest_invalid_utf8"),
    ]
    for extra_args, expected_error in cases:
        result = _run_canary_cli(
            "--format",
            "json",
            "canary",
            "release-qualification",
            *extra_args,
        )
        payload = _assert_json_failure(result, expected_substring=expected_error)
        assert payload["ready_for_release"] is False
        assert payload["decision"] == "invalid_input"
        assert payload["read_boundary"]["local_paths_recorded"] is False  # type: ignore[index]


@pytest.mark.skipif(os.name == "nt", reason="POSIX ~user home lookup failure")
@pytest.mark.parametrize(
    ("flag_name", "flag_value"),
    [
        ("--manifest-json", "~loopx-missing-account/manifest.json"),
        ("--repo-root", "~loopx-missing-account/repo"),
        ("--evaluations-dir", "~loopx-missing-account/evals"),
        ("--evaluation-json", "~loopx-missing-account/eval.json"),
    ],
)
def test_canary_release_qualification_unknown_tilde_user_without_traceback_or_path_leak(
    tmp_path: Path,
    flag_name: str,
    flag_value: str,
) -> None:
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({}), encoding="utf-8")
    args = ["--format", "json", "canary", "release-qualification"]
    if flag_name == "--manifest-json":
        args.extend([flag_name, flag_value])
    else:
        args.extend(["--manifest-json", str(manifest), flag_name, flag_value])

    result = _run_canary_cli(*args)
    payload = _assert_json_failure(
        result,
        expected_substring=f"{flag_name} home directory could not be expanded",
    )
    assert "~loopx-missing-account" not in result.stdout
    assert payload["ready_for_release"] is False
    assert payload["read_boundary"]["local_paths_recorded"] is False  # type: ignore[index]


def test_canary_positive_parity_for_valid_cli_invocations(tmp_path: Path) -> None:
    profiles = _run_canary_cli("--format", "json", "canary", "profiles")
    assert profiles.returncode == 0, profiles.stderr
    assert json.loads(profiles.stdout)["ok"] is True

    premerge = _run_canary_cli(
        "--format",
        "json",
        "canary",
        "premerge",
        "--no-execute",
        "--changed-file",
        "README.md",
    )
    assert premerge.returncode == 0, premerge.stderr
    assert json.loads(premerge.stdout)["ok"] is True

    fake_home = tmp_path / "home"
    fake_home.mkdir()
    tilde_manifest = fake_home / "manifest.json"
    tilde_manifest.write_text(json.dumps({"not": "complete"}), encoding="utf-8")
    tilde_res = _run_canary_cli(
        "--format",
        "json",
        "canary",
        "release-qualification",
        "--manifest-json",
        "~/manifest.json",
        env={"HOME": str(fake_home)},
    )
    assert tilde_res.returncode == 1
    assert "Traceback" not in tilde_res.stderr
    tilde_payload = json.loads(tilde_res.stdout)
    assert tilde_payload["ok"] is False
    assert tilde_payload.get("error") != "manifest_unreadable"
