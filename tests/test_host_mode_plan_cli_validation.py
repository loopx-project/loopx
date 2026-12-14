from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


_BASE_PLAN_ARGS = [
    "host-mode-plan",
    "--goal-id",
    "goal-1",
    "--intent",
    "watch_each_turn",
    "--host-capability",
    "visible_session",
    "--host-identity",
    "codex-cli",
]


def _run_cli(
    args: list[str],
    *,
    tmp_path: Path,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env["HOME"] = str(home)
    env.pop("LOOPX_REGISTRY", None)
    cwd = tmp_path / "cwd"
    cwd.mkdir(exist_ok=True)
    return subprocess.run(
        [sys.executable, "-m", "loopx.cli", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize("bad_goal_id", ["", "   ", "../escape", "a/b"])
def test_host_mode_plan_rejects_blank_or_traversal_goal_id(
    tmp_path: Path,
    bad_goal_id: str,
) -> None:
    proc = _run_cli(
        [
            "--format",
            "json",
            "host-mode-plan",
            "--goal-id",
            bad_goal_id,
            "--intent",
            "watch_each_turn",
            "--host-capability",
            "visible_session",
            "--host-identity",
            "codex-cli",
        ],
        tmp_path=tmp_path,
    )
    assert proc.returncode == 1, proc.stderr
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["schema_version"] == "host_mode_plan_error_v0"
    assert payload["field"] == "goal_id"


@pytest.mark.parametrize("bad_cli_bin", ["", "   ", "loopx\necho"])
def test_host_mode_plan_rejects_blank_or_invalid_cli_bin_without_traceback(
    tmp_path: Path,
    bad_cli_bin: str,
) -> None:
    proc = _run_cli(
        ["--format", "json", *_BASE_PLAN_ARGS, "--cli-bin", bad_cli_bin],
        tmp_path=tmp_path,
    )
    assert proc.returncode == 1, proc.stderr
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["schema_version"] == "host_mode_plan_error_v0"
    assert payload["field"] == "cli_bin"
    assert "--cli-bin" in payload["reason"]


@pytest.mark.parametrize(
    ("flag", "expected_field"),
    [
        ("--agent-id", "agent_id"),
        ("--registered-agent", "registered_agents"),
        ("--available-capability", "available_capabilities"),
    ],
)
@pytest.mark.parametrize("blank_value", ["", "   "])
def test_host_mode_plan_rejects_blank_optional_identifiers(
    tmp_path: Path,
    flag: str,
    expected_field: str,
    blank_value: str,
) -> None:
    proc = _run_cli(
        ["--format", "json", *_BASE_PLAN_ARGS, flag, blank_value],
        tmp_path=tmp_path,
    )
    assert proc.returncode == 1, proc.stderr
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["schema_version"] == "host_mode_plan_error_v0"
    assert payload["field"] == expected_field
    assert flag in payload["reason"]


@pytest.mark.parametrize(
    "target_kind",
    ["empty", "whitespace", "file", "file_ancestor", "broken_symlink", "missing_tilde_user"],
)
def test_host_mode_plan_rejects_invalid_runtime_root(
    tmp_path: Path,
    target_kind: str,
) -> None:
    regular_file = tmp_path / "not-a-dir"
    regular_file.write_text("x", encoding="utf-8")
    if target_kind == "empty":
        target = ""
    elif target_kind == "whitespace":
        target = "   "
    elif target_kind == "file":
        target = str(regular_file)
    elif target_kind == "file_ancestor":
        target = str(regular_file / "nested")
    elif target_kind == "broken_symlink":
        link = tmp_path / "dangling-runtime"
        link.symlink_to(tmp_path / "missing-target")
        target = str(link)
    else:
        target = "~loopx-missing-account/runtime"

    proc = _run_cli(
        ["--format", "json", "--runtime-root", target, *_BASE_PLAN_ARGS],
        tmp_path=tmp_path,
    )
    assert proc.returncode == 1, proc.stderr
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["schema_version"] == "host_mode_plan_error_v0"
    assert payload["field"] == "runtime_root"
    assert "--runtime-root" in payload["reason"]


@pytest.mark.parametrize("blank_registry", ["", "   "])
def test_host_mode_plan_rejects_blank_registry(
    tmp_path: Path,
    blank_registry: str,
) -> None:
    proc = _run_cli(
        ["--format", "json", "--registry", blank_registry, *_BASE_PLAN_ARGS],
        tmp_path=tmp_path,
    )
    assert proc.returncode == 1, proc.stderr
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["schema_version"] == "host_mode_plan_error_v0"
    assert payload["field"] == "registry"
    assert "--registry" in payload["reason"]


def test_host_mode_plan_markdown_error_and_valid_tilde_runtime_root(
    tmp_path: Path,
) -> None:
    err_md = _run_cli(
        ["--format", "markdown", *_BASE_PLAN_ARGS, "--cli-bin", "   "],
        tmp_path=tmp_path,
    )
    assert err_md.returncode == 1, err_md.stderr
    assert "Traceback" not in err_md.stderr
    assert "# LoopX Host Mode Plan Error" in err_md.stdout
    assert "--cli-bin" in err_md.stdout

    ok_proc = _run_cli(
        ["--format", "json", "--runtime-root", "~/custom-rt", *_BASE_PLAN_ARGS],
        tmp_path=tmp_path,
    )
    assert ok_proc.returncode == 0, ok_proc.stderr
    payload = json.loads(ok_proc.stdout)
    assert payload["ok"] is True
    assert payload["schema_version"] == "host_mode_plan_v0"
    assert payload["goal_id"] == "goal-1"
