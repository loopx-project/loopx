"""Real-CLI fail-closed validation tests for loopx spend-ceiling."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _run_cli(
    *args: str,
    cwd: Path,
    home: Path,
) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "HOME": str(home),
        "PYTHONPATH": str(REPO_ROOT),
    }
    return subprocess.run(
        [sys.executable, "-m", "loopx.entrypoint", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )


def _write_registry(path: Path, payload: dict[str, Any]) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(payload, indent=2) + "\n").encode("utf-8")
    path.write_bytes(raw)
    return raw


def _assert_json_error(
    proc: subprocess.CompletedProcess[str],
    *,
    expected_substring: str,
) -> dict[str, Any]:
    assert proc.returncode == 1, (proc.returncode, proc.stdout, proc.stderr)
    assert proc.stderr == "", proc.stderr
    payload = json.loads(proc.stdout)
    assert isinstance(payload, dict), payload
    assert payload["ok"] is False, payload
    assert expected_substring in str(payload.get("error") or ""), payload
    return payload


@pytest.mark.parametrize("bad_value", ["nan", "inf", "-inf"])
@pytest.mark.parametrize(
    ("flag", "extra_args"),
    [
        (
            "--amount",
            [
                "--unit",
                "usd",
                "--mode",
                "hard",
                "--window",
                "24h",
                "--owner-reference",
                "owner:1",
                "--expected-revision",
                "0",
            ],
        ),
        (
            "--observed-amount",
            ["--observed-unit", "usd", "--preview"],
        ),
        (
            "--launch-bound-amount",
            [
                "--observed-amount",
                "1",
                "--observed-unit",
                "usd",
                "--launch-bound-source",
                "host",
                "--launch-bound-readback-id",
                "rb-1",
                "--preview",
            ],
        ),
        (
            "--actual-amount",
            [
                "--settle",
                "--request-id",
                "req-1",
                "--run-id",
                "run-1",
                "--terminal-evidence",
                "host-proof",
            ],
        ),
    ],
)
def test_spend_ceiling_rejects_non_finite_floats_without_runtime_timeout(
    tmp_path: Path,
    bad_value: str,
    flag: str,
    extra_args: list[str],
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    runtime_root = tmp_path / "runtime"
    registry = tmp_path / "proj" / ".loopx" / "registry.json"
    before = _write_registry(
        registry,
        {
            "schema_version": "0.1",
            "common_runtime_root": str(runtime_root),
            "goals": [{"id": "g1"}],
        },
    )

    proc = _run_cli(
        "--format",
        "json",
        "--registry",
        str(registry),
        "spend-ceiling",
        "--goal-id",
        "g1",
        f"{flag}={bad_value}",
        *extra_args,
        cwd=tmp_path,
        home=home,
    )
    payload = _assert_json_error(proc, expected_substring=f"{flag} must be a finite number")
    assert "no verifiable response" not in payload["error"]
    assert registry.read_bytes() == before
    assert not runtime_root.exists()


@pytest.mark.parametrize(
    ("goals_value", "expected_error"),
    [
        (None, "goals must be a list"),
        ("not-a-list", "goals must be a list"),
        ({"g1": {}}, "goals must be a list"),
        ([123], "registry goals entries must be objects"),
    ],
)
def test_spend_ceiling_rejects_malformed_registry_goals_without_traceback(
    tmp_path: Path,
    goals_value: Any,
    expected_error: str,
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    registry = tmp_path / "registry.json"
    before = _write_registry(registry, {"goals": goals_value})

    proc = _run_cli(
        "--format",
        "json",
        "--registry",
        str(registry),
        "spend-ceiling",
        "--goal-id",
        "g1",
        cwd=tmp_path,
        home=home,
    )
    _assert_json_error(proc, expected_substring=expected_error)
    assert registry.read_bytes() == before


@pytest.mark.parametrize(
    ("bad_goal_id", "expected_error"),
    [
        ("", "goal id is required"),
        ("   ", "goal id is required"),
        (" g1 ", "leading or trailing whitespace"),
        ("../escape", "single path segment"),
        ("nested/goal", "single path segment"),
    ],
)
def test_spend_ceiling_rejects_blank_or_traversal_goal_ids(
    tmp_path: Path,
    bad_goal_id: str,
    expected_error: str,
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    registry = tmp_path / "registry.json"
    # Even if a crafted registry lists the traversal string, fail closed.
    before = _write_registry(
        registry,
        {"goals": [{"id": "g1"}, {"id": bad_goal_id}]},
    )

    proc = _run_cli(
        "--format",
        "json",
        "--registry",
        str(registry),
        "spend-ceiling",
        "--goal-id",
        bad_goal_id,
        cwd=tmp_path,
        home=home,
    )
    _assert_json_error(proc, expected_substring=expected_error)
    assert registry.read_bytes() == before


@pytest.mark.parametrize("blank_runtime_root", ["", "   "])
def test_spend_ceiling_rejects_blank_runtime_root_flag(
    tmp_path: Path,
    blank_runtime_root: str,
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    cwd = tmp_path / "caller-cwd"
    cwd.mkdir()
    registry = tmp_path / "registry.json"
    before = _write_registry(registry, {"goals": [{"id": "g1"}]})

    proc = _run_cli(
        "--format",
        "json",
        "--registry",
        str(registry),
        "--runtime-root",
        blank_runtime_root,
        "spend-ceiling",
        "--goal-id",
        "g1",
        cwd=cwd,
        home=home,
    )
    _assert_json_error(proc, expected_substring="--runtime-root must not be blank")
    assert registry.read_bytes() == before
    assert list(cwd.iterdir()) == []
    assert list(home.iterdir()) == []


@pytest.mark.parametrize("bad_configured_root", ["", "   ", 123])
def test_spend_ceiling_rejects_blank_or_non_string_common_runtime_root(
    tmp_path: Path,
    bad_configured_root: Any,
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    cwd = tmp_path / "caller-cwd"
    cwd.mkdir()
    registry = tmp_path / "registry.json"
    before = _write_registry(
        registry,
        {"common_runtime_root": bad_configured_root, "goals": [{"id": "g1"}]},
    )

    proc = _run_cli(
        "--format",
        "json",
        "--registry",
        str(registry),
        "spend-ceiling",
        "--goal-id",
        "g1",
        cwd=cwd,
        home=home,
    )
    _assert_json_error(
        proc,
        expected_substring="registry common_runtime_root must be a non-empty string",
    )
    assert registry.read_bytes() == before
    assert list(cwd.iterdir()) == []

    # An explicit valid --runtime-root override still succeeds.
    override_root = tmp_path / "override-rt"
    ok_proc = _run_cli(
        "--format",
        "json",
        "--registry",
        str(registry),
        "--runtime-root",
        str(override_root),
        "spend-ceiling",
        "--goal-id",
        "g1",
        cwd=cwd,
        home=home,
    )
    assert ok_proc.returncode == 0, (ok_proc.stdout, ok_proc.stderr)
    assert ok_proc.stderr == ""
    assert json.loads(ok_proc.stdout)["goal_id"] == "g1"


def test_spend_ceiling_handles_unresolvable_tilde_runtime_root_structurally(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    registry = tmp_path / "registry.json"
    before = _write_registry(registry, {"goals": [{"id": "g1"}]})

    proc = _run_cli(
        "--format",
        "json",
        "--registry",
        str(registry),
        "--runtime-root",
        "~loopx-missing-account-xyz/runtime",
        "spend-ceiling",
        "--goal-id",
        "g1",
        cwd=tmp_path,
        home=home,
    )
    _assert_json_error(proc, expected_substring="home directory")
    assert registry.read_bytes() == before


@pytest.mark.parametrize(
    ("extra_args", "expected_error"),
    [
        (["--owner-reference", ""], "configuration flags require a ceiling change"),
        (["--expected-revision", "0"], "configuration flags require a ceiling change"),
        (["--unknown-spend", "deny"], "configuration flags require a ceiling change"),
        (
            ["--request-id", "req-1"],
            "admission and settlement flags require --preview, --admit, --settle or --release",
        ),
        (
            ["--observed-amount", "10", "--observed-unit", "usd"],
            "admission and settlement flags require --preview, --admit, --settle or --release",
        ),
        (
            ["--preview", "--owner-reference", "owner:1"],
            "--preview does not configure policy",
        ),
        (
            [
                "--settle",
                "--request-id",
                "req-1",
                "--run-id",
                "run-1",
                "--actual-amount",
                "1",
                "--terminal-evidence",
                "proof",
                "--owner-reference",
                "owner:1",
            ],
            "--settle and --release do not configure policy",
        ),
        (
            [
                "--amount",
                "10",
                "--unit",
                "usd",
                "--mode",
                "hard",
                "--window",
                "24h",
                "--owner-reference",
                "owner:1",
                "--expected-revision",
                "0",
                "--request-id",
                "req-1",
            ],
            "configuration cannot be combined with admission or settlement flags",
        ),
    ],
)
def test_spend_ceiling_rejects_mismatched_mode_flags(
    tmp_path: Path,
    extra_args: list[str],
    expected_error: str,
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    registry = tmp_path / "registry.json"
    _write_registry(registry, {"goals": [{"id": "g1"}]})

    proc = _run_cli(
        "--format",
        "json",
        "--registry",
        str(registry),
        "spend-ceiling",
        "--goal-id",
        "g1",
        *extra_args,
        cwd=tmp_path,
        home=home,
    )
    _assert_json_error(proc, expected_substring=expected_error)


def test_spend_ceiling_anchors_relative_common_runtime_root_from_off_repo_cwd(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    registry = project / ".loopx" / "registry.json"
    _write_registry(
        registry,
        {"common_runtime_root": ".loopx-rt", "goals": [{"id": "g1"}]},
    )
    other_cwd = tmp_path / "elsewhere"
    other_cwd.mkdir()

    proc = _run_cli(
        "--format",
        "json",
        "--registry",
        str(registry),
        "spend-ceiling",
        "--goal-id",
        "g1",
        "--unit",
        "tokens",
        "--mode",
        "hard",
        "--window",
        "24h",
        "--amount",
        "500",
        "--owner-reference",
        "owner:1",
        "--expected-revision",
        "0",
        "--execute",
        cwd=other_cwd,
        home=home,
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert proc.stderr == ""
    assert json.loads(proc.stdout)["configuration_revision"] == 1
    assert list(other_cwd.iterdir()) == []
    assert (project / ".loopx-rt").is_dir()

    reread = _run_cli(
        "--format",
        "json",
        "--registry",
        str(registry),
        "spend-ceiling",
        "--goal-id",
        "g1",
        cwd=other_cwd,
        home=home,
    )
    assert reread.returncode == 0, (reread.stdout, reread.stderr)
    assert json.loads(reread.stdout)["configuration_revision"] == 1


def test_spend_ceiling_renders_markdown_errors_cleanly(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    registry = tmp_path / "registry.json"
    _write_registry(registry, {"goals": "bad"})

    proc = _run_cli(
        "--format",
        "markdown",
        "--registry",
        str(registry),
        "spend-ceiling",
        "--goal-id",
        "g1",
        cwd=tmp_path,
        home=home,
    )
    assert proc.returncode == 1
    assert proc.stderr == ""
    assert "goals must be a list" in proc.stdout
