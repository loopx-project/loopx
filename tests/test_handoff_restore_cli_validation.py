from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

import pytest


def _run_cli(
    *args: str,
    cwd: Path,
    env: dict[str, str] | None = None,
    stdin_text: str | None = None,
) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
    merged_env = dict(os.environ)
    if env:
        merged_env.update(env)
    proc = subprocess.run(
        [sys.executable, "-m", "loopx.cli", "--format", "json", "handoff", "restore", *args],
        cwd=cwd,
        env=merged_env,
        input=stdin_text,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert "Traceback" not in proc.stdout
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert isinstance(payload, dict)
    return proc, payload


@pytest.mark.parametrize("blank_input", ["", "   "])
def test_handoff_restore_rejects_blank_input(tmp_path: Path, blank_input: str) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()

    proc, payload = _run_cli("--input", blank_input, cwd=outside)

    assert proc.returncode == 1
    assert payload["ok"] is False
    assert payload["error_code"] == "input"
    assert "--input" in payload["error"]
    assert list(outside.iterdir()) == []


def test_handoff_restore_rejects_directory_broken_symlink_and_bad_ancestors(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    directory = tmp_path / "some-dir"
    directory.mkdir()
    broken_link = tmp_path / "broken-link"
    broken_link.symlink_to(tmp_path / "missing-target")
    regular_file = tmp_path / "regular-parent"
    regular_file.write_text("file\n", encoding="utf-8")

    for bad_path, expected in (
        (directory, "directory"),
        (broken_link, "broken symbolic link"),
        (broken_link / "handoff.json", "broken symbolic link"),
        (regular_file / "handoff.json", "regular file"),
    ):
        proc, payload = _run_cli("--input", str(bad_path), cwd=outside)
        assert proc.returncode == 1
        assert payload["ok"] is False
        assert payload["error_code"] == "input"
        assert "--input" in payload["error"]
        assert expected in payload["error"]
        assert str(tmp_path) not in payload["error"]
        assert list(outside.iterdir()) == []


@pytest.mark.skipif(os.name != "posix", reason="POSIX ~user expansion behavior")
def test_handoff_restore_rejects_unresolvable_tilde_user(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()

    proc, payload = _run_cli("--input", "~loopx-missing-account/handoff.json", cwd=outside)

    assert proc.returncode == 1
    assert payload["ok"] is False
    assert payload["error_code"] == "input"
    assert "--input" in payload["error"]
    assert "home directory" in payload["error"]


def test_handoff_restore_expands_tilde_preserves_trailing_space_and_allows_valid_symlink_parent(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    fake_home = tmp_path / "fake-home"
    fake_home.mkdir()
    packet_json = json.dumps({"ok": True, "handoff_text": "Restored handoff body."})
    (fake_home / "handoff.json").write_text(packet_json, encoding="utf-8")

    env = {"HOME": str(fake_home), "USERPROFILE": str(fake_home)}
    proc_tilde, payload_tilde = _run_cli("--input", "~/handoff.json", cwd=outside, env=env)
    assert proc_tilde.returncode == 0
    assert payload_tilde == {"ok": True, "handoff_text": "Restored handoff body."}

    # Valid symlink parent remains accepted.
    valid_target = tmp_path / "valid-target"
    valid_target.mkdir()
    (valid_target / "handoff.json").write_text(packet_json, encoding="utf-8")
    valid_link = tmp_path / "valid-link"
    valid_link.symlink_to(valid_target)
    proc_link, payload_link = _run_cli("--input", str(valid_link / "handoff.json"), cwd=outside)
    assert proc_link.returncode == 0
    assert payload_link == {"ok": True, "handoff_text": "Restored handoff body."}

    # Non-blank paths with trailing spaces are preserved verbatim on POSIX.
    if os.name == "posix":
        spaced_dir = tmp_path / "dir "
        spaced_dir.mkdir()
        (spaced_dir / "handoff.json").write_text(packet_json, encoding="utf-8")
        proc_space, payload_space = _run_cli(
            "--input",
            str(spaced_dir / "handoff.json"),
            cwd=outside,
        )
        assert proc_space.returncode == 0
        assert payload_space == {"ok": True, "handoff_text": "Restored handoff body."}

    # Stdin '-' remains supported.
    proc_stdin, payload_stdin = _run_cli("--input", "-", cwd=outside, stdin_text=packet_json)
    assert proc_stdin.returncode == 0
    assert payload_stdin == {"ok": True, "handoff_text": "Restored handoff body."}
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("rel_path", ["missing/../broken", "missing/../broken/handoff.json"])
def test_handoff_restore_rejects_broken_link_via_missing_dotdot(
    tmp_path: Path,
    rel_path: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    absent = outside / "absent"
    (outside / "broken").symlink_to(absent)

    proc, payload = _run_cli("--input", rel_path, cwd=outside)
    assert proc.returncode == 1
    assert payload["ok"] is False
    assert payload["error_code"] == "input"
    assert "--input" in payload["error"]
    assert "broken symbolic link" in payload["error"]
    assert not absent.exists()
