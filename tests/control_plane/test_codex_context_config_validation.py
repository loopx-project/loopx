"""CLI and private-root validation regression tests for `loopx quota context-config`."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from loopx.control_plane.turn_driver.codex_context import (
    codex_context_configuration,
    codex_context_directory,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
UNKNOWN_TILDE_USER = "~loopx-missing-user-xyz"


def _run_json(
    *args: str,
    module: str = "loopx.entrypoint",
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> tuple[int, dict[str, object]]:
    run_env = os.environ.copy()
    if env:
        run_env.update(env)
    proc = subprocess.run(
        [sys.executable, "-m", module, *args],
        cwd=str(cwd or REPO_ROOT),
        env=run_env,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert "Traceback" not in proc.stdout
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert isinstance(payload, dict)
    return proc.returncode, payload


@pytest.mark.skipif(os.name == "nt", reason="POSIX 0700 private context root semantics")
@pytest.mark.parametrize(
    ("goal_id", "agent_id", "expected_fragment"),
    [
        ("   ", "a1", "exact goal-id and agent-id"),
        ("g1", "   ", "exact goal-id and agent-id"),
        (" g1 ", "a1", "leading or trailing whitespace"),
        ("g1", " a1 ", "leading or trailing whitespace"),
        ("../escape", "a1", "single path segment"),
        ("g1\nbad", "a1", "control characters"),
        ("g1", "a1\x1f", "control characters"),
    ],
)
def test_context_config_rejects_invalid_goal_and_agent_ids(
    tmp_path: Path,
    goal_id: str,
    agent_id: str,
    expected_fragment: str,
) -> None:
    ctx_root = tmp_path / "ctx"
    ctx_root.mkdir(mode=0o700)
    os.chmod(ctx_root, 0o700)
    rc, payload = _run_json(
        "--format",
        "json",
        "quota",
        "context-config",
        "--codex-app",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--codex-context-root",
        str(ctx_root),
        cwd=tmp_path,
    )
    assert rc == 1
    assert payload["ok"] is False
    assert expected_fragment in str(payload["reason"])


@pytest.mark.skipif(os.name == "nt", reason="POSIX 0700 private context root semantics")
@pytest.mark.parametrize("option", ["--codex-context-root", "--codex-context-dir"])
def test_context_config_rejects_blank_missing_tilde_file_symlink_fifo_without_path_leak(
    tmp_path: Path,
    option: str,
) -> None:
    private_cwd = tmp_path / "secret-cwd"
    private_cwd.mkdir(mode=0o700)
    os.chmod(private_cwd, 0o700)
    regular_file = tmp_path / "secret-file.txt"
    regular_file.write_text("hi", encoding="utf-8")
    os.chmod(regular_file, 0o600)
    real_dir = tmp_path / "real-private"
    real_dir.mkdir(mode=0o700)
    os.chmod(real_dir, 0o700)
    link_dir = tmp_path / "secret-link"
    link_dir.symlink_to(real_dir)
    missing_dir = tmp_path / "secret-missing"
    world_dir = tmp_path / "secret-world"
    world_dir.mkdir(mode=0o755)
    os.chmod(world_dir, 0o755)

    cases: list[tuple[str, str]] = [
        ("   ", "non-empty path"),
        (f"{UNKNOWN_TILDE_USER}/ctx", "home path could not be expanded"),
        (str(missing_dir), "must already exist, be private"),
        (str(regular_file), "must already exist, be private"),
        (str(link_dir), "must already exist, be private"),
        (str(world_dir), "must already exist, be private"),
    ]
    if hasattr(os, "mkfifo"):
        fifo = tmp_path / "secret.fifo"
        os.mkfifo(fifo, 0o600)
        cases.append((str(fifo), "must already exist, be private"))

    for bad_path, expected in cases:
        rc, payload = _run_json(
            "--format",
            "json",
            "quota",
            "context-config",
            "--codex-app",
            "--goal-id",
            "demo-goal",
            "--agent-id",
            "agent-1",
            option,
            bad_path,
            cwd=private_cwd,
        )
        assert rc == 1
        assert payload["ok"] is False
        reason = str(payload["reason"])
        assert expected in reason
        assert str(tmp_path) not in reason


@pytest.mark.skipif(os.name == "nt", reason="POSIX 0700 private context root semantics")
@pytest.mark.parametrize("module", ["loopx.entrypoint", "loopx.cli"])
def test_context_config_positive_tilde_and_trailing_space_directory(
    tmp_path: Path,
    module: str,
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    ctx_dir = fake_home / "ctx "
    ctx_dir.mkdir(mode=0o700)
    os.chmod(ctx_dir, 0o700)

    env = {"HOME": str(fake_home), "USERPROFILE": str(fake_home)}
    rc, payload = _run_json(
        "--format",
        "json",
        "quota",
        "context-config",
        "--codex-app",
        "--goal-id",
        "demo-goal",
        "--agent-id",
        "agent-1",
        "--codex-context-root",
        "~/ctx ",
        module=module,
        cwd=tmp_path,
        env=env,
    )
    assert rc == 0, payload
    assert payload["ok"] is True
    assert "native_config" in payload


def test_direct_helpers_reject_blank_and_nul_context_paths() -> None:
    with pytest.raises(ValueError, match="non-empty path"):
        codex_context_directory(directory="   ")
    with pytest.raises(ValueError, match="NUL byte"):
        codex_context_directory(directory="bad\x00dir")
    with pytest.raises(ValueError, match="non-empty path"):
        codex_context_configuration(
            "",
            goal_id="demo-goal",
            agent_id="agent-1",
            cli_argv=["loopx"],
            scenario="codex_app_heartbeat",
        )
