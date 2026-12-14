from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest


def _run_cli(args: list[str], *, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "loopx.cli", "--format", "json", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )


def _write_registry(tmp_path: Path) -> Path:
    registry = tmp_path / "project" / ".loopx" / "registry.json"
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text(
        json.dumps(
            {
                "common_runtime_root": ".loopx-runtime",
                "goals": [{"id": "goal-a", "domain": "engineering", "status": "active"}],
            }
        ),
        encoding="utf-8",
    )
    return registry


@pytest.mark.parametrize("action", ["drain", "status"])
@pytest.mark.parametrize(
    ("bad_goal_id", "expected_substring"),
    [
        ("", "goal id is required"),
        ("   ", "goal id is required"),
        ("../escape", "single path segment"),
        ("nested/goal", "single path segment"),
        ("missing-goal", "is not registered"),
    ],
)
def test_authority_shadow_rejects_invalid_and_unregistered_goal_id(
    tmp_path: Path,
    action: str,
    bad_goal_id: str,
    expected_substring: str,
) -> None:
    registry = _write_registry(tmp_path)
    completed = _run_cli(
        ["--registry", str(registry), "authority-shadow", action, "--goal-id", bad_goal_id],
        cwd=tmp_path,
    )
    assert completed.returncode == 1, completed.stderr
    assert "Traceback" not in completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["ok"] is False
    assert payload["schema_version"] == "loopx_authority_shadow_cli_v0"
    assert payload["action"] == action
    assert payload["error_code"] == "ValueError"
    assert expected_substring in payload["error"]
    assert payload.get("reason_code") != "shadow_drain_outcome_unknown"


@pytest.mark.parametrize(
    ("flag_args", "expected_substring"),
    [
        (["--max-entries", "0"], "--max-entries"),
        (["--budget-seconds", "0"], "--budget-seconds"),
        (["--budget-seconds", "-5"], "--budget-seconds"),
        (["--budget-seconds", "nan"], "--budget-seconds"),
        (["--budget-seconds", "inf"], "--budget-seconds"),
        (["--lock-timeout-seconds", "-1"], "--lock-timeout-seconds"),
        (["--lock-timeout-seconds", "nan"], "--lock-timeout-seconds"),
        (["--lock-timeout-seconds", "inf"], "--lock-timeout-seconds"),
    ],
)
def test_authority_shadow_drain_rejects_invalid_numeric_bounds_fail_closed(
    tmp_path: Path,
    flag_args: list[str],
    expected_substring: str,
) -> None:
    registry = _write_registry(tmp_path)
    completed = _run_cli(
        [
            "--registry",
            str(registry),
            "authority-shadow",
            "drain",
            "--goal-id",
            "goal-a",
            *flag_args,
        ],
        cwd=tmp_path,
    )
    assert completed.returncode == 1, completed.stderr
    assert "Traceback" not in completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["ok"] is False
    assert payload["action"] == "drain"
    assert payload["error_code"] == "ValueError"
    assert expected_substring in payload["error"]


@pytest.mark.parametrize("action", ["drain", "status"])
@pytest.mark.parametrize("blank_runtime_root", ["", "   "])
def test_authority_shadow_rejects_blank_runtime_root_fail_closed(
    tmp_path: Path,
    action: str,
    blank_runtime_root: str,
) -> None:
    registry = _write_registry(tmp_path)
    completed = _run_cli(
        [
            "--registry",
            str(registry),
            "--runtime-root",
            blank_runtime_root,
            "authority-shadow",
            action,
            "--goal-id",
            "goal-a",
        ],
        cwd=tmp_path,
    )
    assert completed.returncode == 1, completed.stderr
    assert "Traceback" not in completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["ok"] is False
    assert payload["error_code"] == "ValueError"
    assert "--runtime-root" in payload["error"]


def test_authority_shadow_valid_goal_succeeds_from_external_cwd(
    tmp_path: Path,
) -> None:
    registry = _write_registry(tmp_path)
    external_cwd = tmp_path / "elsewhere"
    external_cwd.mkdir()

    status_res = _run_cli(
        ["--registry", str(registry), "authority-shadow", "status", "--goal-id", "goal-a"],
        cwd=external_cwd,
    )
    assert status_res.returncode == 0, status_res.stderr
    status_payload = json.loads(status_res.stdout)
    assert status_payload["ok"] is True
    assert status_payload["goal_id"] == "goal-a"
    assert not (external_cwd / ".loopx-runtime").exists()

    drain_res = _run_cli(
        ["--registry", str(registry), "authority-shadow", "drain", "--goal-id", "goal-a"],
        cwd=external_cwd,
    )
    assert drain_res.returncode == 0, drain_res.stderr
    drain_payload = json.loads(drain_res.stdout)
    assert drain_payload["ok"] is True
    assert drain_payload["outcome"] == "nothing_pending"
    assert not (external_cwd / ".loopx-runtime").exists()
