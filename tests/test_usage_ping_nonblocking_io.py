from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from loopx import usage_ping


def _isolated_env(home: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env["LOOPX_BYOC_ZERO_EGRESS"] = "0"
    for key in ("LOOPX_USAGE_PING", "DO_NOT_TRACK", "CI", "LOOPX_RUNTIME_ROOT"):
        env.pop(key, None)
    return env


def _run_cli(args: list[str], *, env: dict[str, str], timeout: float = 3.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "loopx.entrypoint", *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def test_read_state_hint_handles_missing_valid_bom_symlink_oversized_directory_and_bad_utf8(tmp_path: Path) -> None:
    missing = tmp_path / "missing.json"
    assert usage_ping._read_state_hint(missing) == {}

    valid = tmp_path / "valid.json"
    valid.write_bytes(b"\xef\xbb\xbf" + json.dumps({"consent": "disabled"}).encode("utf-8"))
    assert usage_ping._read_state_hint(valid) == {"consent": "disabled"}

    if hasattr(os, "symlink"):
        link = tmp_path / "link.json"
        link.symlink_to(valid)
        assert usage_ping._read_state_hint(link) == {"consent": "disabled"}

    directory = tmp_path / "as-dir"
    directory.mkdir()
    assert usage_ping._read_state_hint(directory) is None

    oversized = tmp_path / "oversized.json"
    oversized.write_bytes(b" " * (usage_ping._MAX_STATE_HINT_BYTES + 1))
    assert usage_ping._read_state_hint(oversized) is None

    bad_utf8 = tmp_path / "bad-utf8.json"
    bad_utf8.write_bytes(b"\xff\xfe\xfd")
    assert usage_ping._read_state_hint(bad_utf8) is None

    non_object = tmp_path / "list.json"
    non_object.write_text("[]", encoding="utf-8")
    assert usage_ping._read_state_hint(non_object) is None


def test_pin_caller_paths_handles_unresolvable_tilde_without_runtime_error() -> None:
    raw = "~loopx-missing-user-xyz/usage-ping.json"
    pinned = usage_ping._pin_caller_paths({"action": "status", "path": raw})
    assert pinned["path"] == raw


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFOs are required")
def test_fifo_usage_ping_state_does_not_block_cli_or_usage_ping_commands(tmp_path: Path) -> None:
    rt = tmp_path / ".loopx"
    rt.mkdir()
    state_file = rt / usage_ping.STATE_FILENAME
    os.mkfifo(state_file)
    env = _isolated_env(tmp_path)

    # Every normal CLI command runs usage_ping.begin(); a FIFO must never hang it.
    started = time.monotonic()
    version_proc = _run_cli(["--format", "json", "version"], env=env, timeout=3.0)
    assert time.monotonic() - started < 3.0
    assert version_proc.returncode == 0
    assert json.loads(version_proc.stdout)["ok"] is True
    assert "Traceback" not in version_proc.stderr

    # `usage-ping status` must fail closed immediately (well below the 4s bridge timeout).
    started = time.monotonic()
    status_proc = _run_cli(["--format", "json", "usage-ping", "status"], env=env, timeout=3.0)
    assert time.monotonic() - started < 3.0
    assert status_proc.returncode == 1
    assert status_proc.stderr == ""
    failure = json.loads(status_proc.stdout)
    assert failure["ok"] is False
    assert failure["error"] == "usage_statistics_unavailable"
    assert str(tmp_path) not in status_proc.stdout

    # `usage-ping disable` must atomically repair the FIFO into a regular disabled file.
    disable_proc = _run_cli(["--format", "json", "usage-ping", "disable"], env=env, timeout=3.0)
    assert disable_proc.returncode == 0
    assert json.loads(disable_proc.stdout)["consent"] == "disabled"
    assert stat.S_ISREG(state_file.stat().st_mode)

    # Valid enabled state with FIFO sidecars (.goals / .installation) must inspect promptly.
    enable_proc = _run_cli(["--format", "json", "usage-ping", "enable"], env=env, timeout=3.0)
    assert enable_proc.returncode == 0
    os.mkfifo(rt / f"{usage_ping.STATE_FILENAME}.goals")
    os.mkfifo(rt / f"{usage_ping.STATE_FILENAME}.installation")
    started = time.monotonic()
    status_after = _run_cli(["--format", "json", "usage-ping", "status"], env=env, timeout=3.0)
    assert time.monotonic() - started < 3.0
    assert status_after.returncode == 0
    payload = json.loads(status_after.stdout)
    assert payload["consent"] == "enabled"
    assert payload["goal_preview"] is None
    assert payload["installation_preview"] is None


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFOs are required")
def test_observe_verified_return_does_not_block_on_fifo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fifo = tmp_path / usage_ping.STATE_FILENAME
    os.mkfifo(fifo)
    monkeypatch.setattr(usage_ping, "state_path", lambda runtime_root=None: fifo)
    started = time.monotonic()
    usage_ping.observe_verified_return()
    assert time.monotonic() - started < 1.0


def test_oversized_and_directory_usage_ping_state_fail_closed_without_hanging(tmp_path: Path) -> None:
    rt = tmp_path / ".loopx"
    rt.mkdir()
    state_file = rt / usage_ping.STATE_FILENAME
    env = _isolated_env(tmp_path)

    # Oversized state file (> 1 MiB)
    state_file.write_bytes(b" " * (usage_ping._MAX_STATE_HINT_BYTES + 16))
    version_proc = _run_cli(["--format", "json", "version"], env=env, timeout=3.0)
    assert version_proc.returncode == 0
    status_proc = _run_cli(["--format", "json", "usage-ping", "status"], env=env, timeout=3.0)
    assert status_proc.returncode == 1
    assert json.loads(status_proc.stdout)["error"] == "usage_statistics_unavailable"

    # Directory in place of usage-ping.json
    state_file.unlink()
    state_file.mkdir()
    version_proc2 = _run_cli(["--format", "json", "version"], env=env, timeout=3.0)
    assert version_proc2.returncode == 0
    status_proc2 = _run_cli(["--format", "json", "usage-ping", "status"], env=env, timeout=3.0)
    assert status_proc2.returncode == 1
    assert json.loads(status_proc2.stdout)["error"] == "usage_statistics_unavailable"
