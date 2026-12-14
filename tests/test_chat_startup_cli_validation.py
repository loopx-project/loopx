from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from loopx.cli import build_parser
from loopx.cli_commands.support_control_chat import chat_server_options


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


@pytest.mark.parametrize("bad_timeout", ["-1", "nan", "inf", "-inf"])
def test_chat_rejects_negative_or_non_finite_startup_timeout(
    tmp_path: Path,
    bad_timeout: str,
) -> None:
    proc = _run_cli(
        [
            "--format",
            "json",
            "chat",
            "--no-open",
            f"--startup-timeout-seconds={bad_timeout}",
        ],
        tmp_path=tmp_path,
    )
    assert proc.returncode == 1, proc.stderr
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["schema_version"] == "loopx_chat_start_v0"
    assert "startup timeout" in payload["error"]


@pytest.mark.parametrize("bad_port", ["-1", "65536", "99999"])
def test_chat_rejects_out_of_range_port(tmp_path: Path, bad_port: str) -> None:
    proc = _run_cli(
        ["--format", "json", "chat", "--no-open", f"--port={bad_port}"],
        tmp_path=tmp_path,
    )
    assert proc.returncode == 1, proc.stderr
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["schema_version"] == "loopx_chat_start_v0"
    assert "--port" in payload["error"]


@pytest.mark.parametrize(
    "flag",
    [
        "--host",
        "--codex-bin",
        "--claude-bin",
        "--kiro-cli-bin",
        "--lark-cli-bin",
    ],
)
@pytest.mark.parametrize("blank_value", ["", "   "])
def test_chat_rejects_blank_host_and_agent_binary_flags(
    tmp_path: Path,
    flag: str,
    blank_value: str,
) -> None:
    proc = _run_cli(
        ["--format", "json", "chat", "--no-open", f"{flag}={blank_value}"],
        tmp_path=tmp_path,
    )
    assert proc.returncode == 1, proc.stderr
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["schema_version"] == "loopx_chat_start_v0"
    assert flag in payload["error"]


@pytest.mark.parametrize("bad_goal_id", ["", "   ", "../escape", "a/b"])
def test_chat_rejects_blank_or_traversal_goal_id(
    tmp_path: Path,
    bad_goal_id: str,
) -> None:
    proc = _run_cli(
        ["--format", "json", "chat", "--no-open", f"--goal-id={bad_goal_id}"],
        tmp_path=tmp_path,
    )
    assert proc.returncode == 1, proc.stderr
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["schema_version"] == "loopx_chat_start_v0"
    assert payload["error"]


@pytest.mark.parametrize("flag", ["--runtime-root", "--assets-dir"])
@pytest.mark.parametrize(
    "target_kind",
    ["empty", "whitespace", "file", "file_ancestor", "broken_symlink", "missing_tilde_user"],
)
def test_chat_rejects_invalid_directory_flags(
    tmp_path: Path,
    flag: str,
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
        link = tmp_path / "dangling-dir"
        link.symlink_to(tmp_path / "missing-target")
        target = str(link)
    else:
        target = "~loopx-missing-account/path"

    if flag == "--runtime-root":
        cli_args = [
            "--format",
            "json",
            "--registry",
            str(tmp_path / "registry.json"),
            f"--runtime-root={target}",
            "chat",
            "--no-open",
        ]
    else:
        cli_args = [
            "--format",
            "json",
            "chat",
            "--no-open",
            f"--assets-dir={target}",
        ]
    proc = _run_cli(cli_args, tmp_path=tmp_path)
    assert proc.returncode == 1, proc.stderr
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["schema_version"] == "loopx_chat_start_v0"
    assert flag in payload["error"]


@pytest.mark.parametrize(
    "target_kind",
    ["empty", "whitespace", "directory", "file_ancestor", "broken_symlink", "missing_tilde_user"],
)
def test_chat_rejects_invalid_scan_roots_file(
    tmp_path: Path,
    target_kind: str,
) -> None:
    regular_file = tmp_path / "file-ancestor"
    regular_file.write_text("x", encoding="utf-8")
    existing_dir = tmp_path / "dir-not-file"
    existing_dir.mkdir()
    if target_kind == "empty":
        target = ""
    elif target_kind == "whitespace":
        target = "   "
    elif target_kind == "directory":
        target = str(existing_dir)
    elif target_kind == "file_ancestor":
        target = str(regular_file / "roots.json")
    elif target_kind == "broken_symlink":
        link = tmp_path / "dangling-roots.json"
        link.symlink_to(tmp_path / "missing.json")
        target = str(link)
    else:
        target = "~loopx-missing-account/roots.json"

    proc = _run_cli(
        [
            "--format",
            "json",
            "chat",
            "--no-open",
            f"--scan-roots-file={target}",
        ],
        tmp_path=tmp_path,
    )
    assert proc.returncode == 1, proc.stderr
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["schema_version"] == "loopx_chat_start_v0"
    assert "--scan-roots-file" in payload["error"]


@pytest.mark.parametrize("flag", ["--scan-path", "--scan-root"])
@pytest.mark.parametrize(
    "target_kind",
    ["empty", "whitespace", "file_ancestor", "broken_symlink", "missing_tilde_user"],
)
def test_chat_rejects_invalid_scan_path_and_scan_root(
    tmp_path: Path,
    flag: str,
    target_kind: str,
) -> None:
    regular_file = tmp_path / "file-ancestor"
    regular_file.write_text("x", encoding="utf-8")
    if target_kind == "empty":
        target = ""
    elif target_kind == "whitespace":
        target = "   "
    elif target_kind == "file_ancestor":
        target = str(regular_file / "child")
    elif target_kind == "broken_symlink":
        link = tmp_path / "dangling-scan"
        link.symlink_to(tmp_path / "missing-target")
        target = str(link)
    else:
        target = "~loopx-missing-account/scan"

    proc = _run_cli(
        ["--format", "json", "chat", "--no-open", f"{flag}={target}"],
        tmp_path=tmp_path,
    )
    assert proc.returncode == 1, proc.stderr
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["schema_version"] == "loopx_chat_start_v0"
    assert flag in payload["error"]


def test_chat_rejects_blank_registry_and_accepts_regular_file_scan_path(
    tmp_path: Path,
) -> None:
    proc = _run_cli(
        ["--format", "json", "--registry=   ", "chat", "--no-open"],
        tmp_path=tmp_path,
    )
    assert proc.returncode == 1, proc.stderr
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert "--registry" in payload["error"]

    sample_file = tmp_path / "README.md"
    sample_file.write_text("# hi\n", encoding="utf-8")
    args = build_parser().parse_args(
        ["chat", "--no-open", "--scan-path", str(sample_file)]
    )
    options = chat_server_options(args, registry_path=tmp_path / "registry.json")
    assert options["scan_roots"] == [sample_file]
