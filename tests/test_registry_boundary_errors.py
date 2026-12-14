"""Regression tests for structured public-safe error handling in registry-boundary."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from loopx import registry as registry_module
from loopx.registry import inspect_registry_boundary, render_registry_boundary_markdown


def _run_registry_boundary_cli(
    *args: str,
    cwd: Path,
    fmt: str = "json",
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.entrypoint",
            "--format",
            fmt,
            *args,
        ],
        cwd=str(cwd),
        text=True,
        capture_output=True,
        timeout=60,
        env={**os.environ, "LOOPX_USAGE_PING": "0"},
    )


def _assert_public_safe_boundary_error(
    payload: dict[str, Any],
    *,
    expected_path_label: str,
    expected_exists: bool,
    forbidden_substrings: tuple[str, ...] = (),
) -> None:
    assert payload["ok"] is False
    assert payload["schema_version"] == "loopx_registry_boundary_v0"
    assert payload["path_label"] == expected_path_label
    assert payload["path_recorded"] is False
    assert payload["exists"] is expected_exists
    assert isinstance(payload.get("error"), str) and payload["error"].strip()
    rendered = json.dumps(payload, ensure_ascii=False)
    for secret in forbidden_substrings:
        if secret:
            assert secret not in rendered, f"leaked {secret!r} in {rendered!r}"


@pytest.mark.parametrize(
    ("filename", "raw_bytes", "error_fragment"),
    [
        ("corrupt.json", b"{not json", "Expecting property name"),
        ("array.json", b"[]", "strict project registry envelope"),
        ("string.json", b'"hello"', "JSON object"),
        ("registry.global.json", b"[]", "global registry root must be a JSON object"),
        ("binary.json", b"\xff\xfe\x00", "utf-8"),
        ("bad-goals-dict.json", b'{"goals": {"g1": {}}}', "goals must be a list"),
        ("bad-goals-str.json", b'{"goals": "not-a-list"}', "goals must be a list"),
    ],
)
def test_inspect_registry_boundary_fails_closed_on_invalid_registry_contents(
    tmp_path: Path,
    filename: str,
    raw_bytes: bytes,
    error_fragment: str,
) -> None:
    target = tmp_path / filename
    target.write_bytes(raw_bytes)

    payload = inspect_registry_boundary(target)
    _assert_public_safe_boundary_error(
        payload,
        expected_path_label=filename,
        expected_exists=True,
        forbidden_substrings=(str(tmp_path), str(tmp_path.resolve())),
    )
    assert error_fragment.lower() in payload["error"].lower()

    cli_result = _run_registry_boundary_cli(
        "registry-boundary",
        "--path",
        str(target),
        "--require-not-tracked",
        "--require-gitignored",
        cwd=tmp_path,
    )
    assert cli_result.returncode == 1
    assert cli_result.stderr == ""
    cli_payload = json.loads(cli_result.stdout)
    assert cli_payload == payload

    md_result = _run_registry_boundary_cli(
        "--registry",
        str(target),
        "registry-boundary",
        cwd=tmp_path,
        fmt="markdown",
    )
    assert md_result.returncode == 1
    assert md_result.stderr == ""
    assert md_result.stdout.strip() == render_registry_boundary_markdown(payload)
    assert "- ok: `False`" in md_result.stdout
    assert "- error:" in md_result.stdout


def test_inspect_registry_boundary_rejects_directory_without_path_leak(tmp_path: Path) -> None:
    directory = tmp_path / "dir-registry"
    directory.mkdir()

    payload = inspect_registry_boundary(directory)
    _assert_public_safe_boundary_error(
        payload,
        expected_path_label="dir-registry",
        expected_exists=True,
        forbidden_substrings=(str(tmp_path), str(tmp_path.resolve())),
    )
    assert payload["error"] == "registry path is a directory, not a file"

    cli_result = _run_registry_boundary_cli(
        "--registry",
        str(directory),
        "registry-boundary",
        cwd=tmp_path,
    )
    assert cli_result.returncode == 1
    assert cli_result.stderr == ""
    assert json.loads(cli_result.stdout) == payload


def test_inspect_registry_boundary_rejects_blank_path(tmp_path: Path) -> None:
    payload = inspect_registry_boundary(Path("   "))
    _assert_public_safe_boundary_error(
        payload,
        expected_path_label="",
        expected_exists=False,
    )
    assert payload["error"] == "registry path must not be blank"

    cli_result = _run_registry_boundary_cli(
        "registry-boundary",
        "--path",
        "   ",
        cwd=tmp_path,
    )
    assert cli_result.returncode == 1
    assert cli_result.stderr == ""
    assert json.loads(cli_result.stdout) == payload


def test_inspect_registry_boundary_handles_missing_and_symlinks(tmp_path: Path) -> None:
    missing = tmp_path / "missing.json"
    missing_payload = inspect_registry_boundary(missing)
    _assert_public_safe_boundary_error(
        missing_payload,
        expected_path_label="missing.json",
        expected_exists=False,
        forbidden_substrings=(str(tmp_path), str(tmp_path.resolve())),
    )
    assert missing_payload["error"] == "registry file does not exist"

    dangling = tmp_path / "dangling.json"
    dangling.symlink_to(tmp_path / "does-not-exist.json")
    dangling_payload = inspect_registry_boundary(dangling)
    _assert_public_safe_boundary_error(
        dangling_payload,
        expected_path_label="dangling.json",
        expected_exists=False,
        forbidden_substrings=(str(tmp_path), str(tmp_path.resolve())),
    )
    assert dangling_payload["error"] == "registry file does not exist"

    real_file = tmp_path / ".loopx" / "registry.json"
    real_file.parent.mkdir(parents=True)
    real_file.write_text('{"schema_version": "0.1", "goals": []}\n', encoding="utf-8")
    link = tmp_path / ".loopx" / "linked-registry.json"
    link.symlink_to(real_file)
    linked_payload = inspect_registry_boundary(link)
    assert linked_payload["ok"] is True
    assert linked_payload["exists"] is True
    assert linked_payload["path_label"] == "linked-registry.json"
    assert linked_payload["goal_count"] == 0


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink loop behavior")
def test_inspect_registry_boundary_handles_symlink_loop_without_path_leak(tmp_path: Path) -> None:
    loop_a = tmp_path / "loop-a.json"
    loop_b = tmp_path / "loop-b.json"
    loop_a.symlink_to(loop_b)
    loop_b.symlink_to(loop_a)

    payload = inspect_registry_boundary(loop_a)
    _assert_public_safe_boundary_error(
        payload,
        expected_path_label="loop-a.json",
        expected_exists=False,
        forbidden_substrings=(str(tmp_path), str(tmp_path.resolve())),
    )
    assert payload["error"].startswith("registry file could not be read")


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs POSIX permission bits")
def test_inspect_registry_boundary_handles_unreadable_file_and_parent_without_path_leak(
    tmp_path: Path,
) -> None:
    unreadable_file = tmp_path / "secret-registry.json"
    unreadable_file.write_text('{"goals": []}\n', encoding="utf-8")
    unreadable_file.chmod(0o000)

    locked_dir = tmp_path / "locked-dir"
    locked_dir.mkdir()
    hidden_file = locked_dir / "registry.json"
    hidden_file.write_text('{"goals": []}\n', encoding="utf-8")
    locked_dir.chmod(0o000)
    try:
        file_payload = inspect_registry_boundary(unreadable_file)
        dir_payload = inspect_registry_boundary(hidden_file)
        cli_result = _run_registry_boundary_cli(
            "--registry",
            str(unreadable_file),
            "registry-boundary",
            cwd=tmp_path,
        )
    finally:
        unreadable_file.chmod(0o600)
        locked_dir.chmod(0o700)

    _assert_public_safe_boundary_error(
        file_payload,
        expected_path_label="secret-registry.json",
        expected_exists=True,
        forbidden_substrings=(str(tmp_path), str(tmp_path.resolve())),
    )
    assert file_payload["error"].startswith("registry file could not be read")

    _assert_public_safe_boundary_error(
        dir_payload,
        expected_path_label="registry.json",
        expected_exists=False,
        forbidden_substrings=(str(tmp_path), str(tmp_path.resolve())),
    )
    assert dir_payload["error"].startswith("registry file could not be read")

    assert cli_result.returncode == 1
    assert cli_result.stderr == ""
    assert json.loads(cli_result.stdout) == file_payload


def test_inspect_registry_boundary_sanitizes_value_error_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "registry.json"
    target.write_text('{"goals": []}\n', encoding="utf-8")

    def fake_load_registry(path: Path) -> dict[str, Any]:
        raise ValueError(f"broken registry at {path.resolve()} and {path}")

    monkeypatch.setattr(registry_module, "load_registry", fake_load_registry)
    payload = inspect_registry_boundary(target)
    _assert_public_safe_boundary_error(
        payload,
        expected_path_label="registry.json",
        expected_exists=True,
        forbidden_substrings=(str(tmp_path), str(tmp_path.resolve())),
    )
    assert "registry.json" in payload["error"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX ~user home expansion behavior")
def test_inspect_registry_boundary_handles_unknown_tilde_user_without_traceback() -> None:
    bad_tilde = Path("~loopx-missing-account/registry.json")
    payload = inspect_registry_boundary(bad_tilde)
    _assert_public_safe_boundary_error(
        payload,
        expected_path_label="registry.json",
        expected_exists=False,
        forbidden_substrings=("~loopx-missing-account",),
    )
    rendered_md = render_registry_boundary_markdown(payload)
    assert "- ok: `False`" in rendered_md
    assert "- error:" in rendered_md

