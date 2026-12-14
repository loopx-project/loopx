"""Regression tests for presentation CLI validation, Markdown errors, and target-dir safety."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from loopx.presentation.static_site import (
    StaticSiteContractError,
    package_static_site,
    verify_static_site_readback,
)


def _make_site(root: Path, *, body: str = "<h1>ok</h1>") -> Path:
    site = root / "site"
    site.mkdir(parents=True, exist_ok=True)
    (site / "index.html").write_text(f"<!doctype html><html><body>{body}</body></html>\n", encoding="utf-8")
    return site


def _run_presentation_cli(
    *argv: str,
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
            "presentation",
            *argv,
        ],
        cwd=str(cwd),
        text=True,
        capture_output=True,
        timeout=60,
        env={**os.environ, "LOOPX_USAGE_PING": "0"},
    )


def _package_args(site: Path, output_dir: str, *extra: str) -> list[str]:
    return [
        "package",
        "--site-dir",
        str(site),
        "--output-dir",
        output_dir,
        "--site-id",
        "demo-site",
        "--desktop-visual-check",
        "passed",
        "--mobile-visual-check",
        "passed",
        "--link-check",
        "passed",
        *extra,
    ]


def test_markdown_errors_include_ok_mode_and_error_message(tmp_path: Path) -> None:
    proc = _run_presentation_cli(
        "rollback",
        "--output-dir",
        str(tmp_path / "missing-output"),
        cwd=tmp_path,
        fmt="markdown",
    )
    assert proc.returncode == 2
    assert proc.stderr == ""
    assert "- **ok**: `False`" in proc.stdout
    assert "- **mode**: `rollback`" in proc.stdout
    assert "- **error**: rollback requires an existing static presentation manifest" in proc.stdout


def test_package_rejects_regular_file_output_dir_without_destroying_file(tmp_path: Path) -> None:
    site = _make_site(tmp_path)
    existing_file = tmp_path / "keep-me.txt"
    existing_file.write_text("important user content\n", encoding="utf-8")

    proc = _run_presentation_cli(
        *_package_args(site, str(existing_file), "--execute"),
        cwd=tmp_path,
    )
    assert proc.returncode == 2
    assert proc.stderr == ""
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["mode"] == "package"
    assert "must be a directory" in payload["error"]
    assert existing_file.is_file()
    assert existing_file.read_text(encoding="utf-8") == "important user content\n"
    assert not (tmp_path / ".keep-me.txt.loopx-backup").exists()


def test_package_rejects_regular_file_state_dir_before_writing_output(tmp_path: Path) -> None:
    site = _make_site(tmp_path)
    output_dir = tmp_path / "out"
    state_file = tmp_path / "state-file.txt"
    state_file.write_text("do-not-overwrite\n", encoding="utf-8")

    proc = _run_presentation_cli(
        *_package_args(site, str(output_dir), "--state-dir", str(state_file), "--execute"),
        cwd=tmp_path,
    )
    assert proc.returncode == 2
    assert proc.stderr == ""
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert "state_dir must be a directory" in payload["error"]
    assert not output_dir.exists()
    assert state_file.read_text(encoding="utf-8") == "do-not-overwrite\n"


def test_package_rejects_dangling_symlink_output_dir(tmp_path: Path) -> None:
    site = _make_site(tmp_path)
    dangling = tmp_path / "broken-out"
    dangling.symlink_to(tmp_path / "nonexistent-target")

    proc = _run_presentation_cli(
        *_package_args(site, str(dangling), "--execute"),
        cwd=tmp_path,
    )
    assert proc.returncode == 2
    assert proc.stderr == ""
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert "output_dir must be a directory" in payload["error"]
    assert dangling.is_symlink()


@pytest.mark.parametrize(
    ("sub_argv_fn", "expected_fragment"),
    [
        (lambda site, out: ["package", "--site-dir", "", "--output-dir", str(out), "--site-id", "demo", "--desktop-visual-check", "passed", "--mobile-visual-check", "passed", "--link-check", "passed"], "--site-dir must not be blank"),
        (lambda site, out: ["package", "--site-dir", "   ", "--output-dir", str(out), "--site-id", "demo", "--desktop-visual-check", "passed", "--mobile-visual-check", "passed", "--link-check", "passed"], "--site-dir must not be blank"),
        (lambda site, out: _package_args(site, ""), "--output-dir must not be blank"),
        (lambda site, out: _package_args(site, "   ", "--execute"), "--output-dir must not be blank"),
        (lambda site, out: _package_args(site, str(out), "--state-dir", ""), "--state-dir must not be blank"),
        (lambda site, out: _package_args(site, str(out), "--state-dir", "   "), "--state-dir must not be blank"),
        (lambda site, out: _package_args(site, str(out), "--revision", ""), "revision must not be blank"),
        (lambda site, out: _package_args(site, str(out), "--revision", "   "), "revision must not be blank"),
        (lambda site, out: _package_args(site, str(out), "--base-url", ""), "--base-url must not be blank"),
        (lambda site, out: _package_args(site, str(out), "--base-url", "   "), "--base-url must not be blank"),
        (lambda site, out: ["rollback", "--output-dir", ""], "--output-dir must not be blank"),
        (lambda site, out: ["rollback", "--output-dir", str(out), "--state-dir", ""], "--state-dir must not be blank"),
        (lambda site, out: ["rollback", "--output-dir", str(out), "--revision", "   "], "rollback revision must not be blank"),
        (lambda site, out: ["verify-readback", "--output-dir", ""], "--output-dir must not be blank"),
        (lambda site, out: ["verify-readback", "--output-dir", str(out), "--state-dir", "   "], "--state-dir must not be blank"),
        (lambda site, out: ["verify-readback", "--output-dir", str(out), "--receipt-url", "   "], "receipt_url must not be blank"),
    ],
)
def test_cli_rejects_blank_flags_across_subcommands(
    tmp_path: Path,
    sub_argv_fn: Any,
    expected_fragment: str,
) -> None:
    site = _make_site(tmp_path)
    out = tmp_path / "published"
    package_static_site(
        site_dir=site,
        output_dir=out,
        site_id="demo-site",
        desktop_visual_check="passed",
        mobile_visual_check="passed",
        link_check="passed",
        execute=True,
    )
    other_cwd = tmp_path / "cwd"
    other_cwd.mkdir()

    proc = _run_presentation_cli(*sub_argv_fn(site, out), cwd=other_cwd)
    assert proc.returncode == 2
    assert proc.stderr == ""
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert expected_fragment in payload["error"]
    assert not (other_cwd / "   ").exists()


@pytest.mark.parametrize("bad_delay", [float("nan"), float("inf"), float("-inf")])
def test_verify_readback_rejects_non_finite_retry_delay(
    tmp_path: Path,
    bad_delay: float,
) -> None:
    site = _make_site(tmp_path)
    out = tmp_path / "published"
    package_static_site(
        site_dir=site,
        output_dir=out,
        site_id="demo-site",
        desktop_visual_check="passed",
        mobile_visual_check="passed",
        link_check="passed",
        execute=True,
    )
    called = False

    def fail_opener(*args: Any, **kwargs: Any) -> Any:
        nonlocal called
        called = True
        raise AssertionError("opener should not be called")

    with pytest.raises(StaticSiteContractError, match="retry_delay_seconds"):
        verify_static_site_readback(
            output_dir=out,
            receipt_url="https://example.com/.loopx-static-site-receipt.json",
            retry_delay_seconds=bad_delay,
            opener=fail_opener,
        )
    assert called is False


def test_verify_readback_rejects_file_state_dir_before_network_call(tmp_path: Path) -> None:
    site = _make_site(tmp_path)
    out = tmp_path / "published"
    package_static_site(
        site_dir=site,
        output_dir=out,
        site_id="demo-site",
        desktop_visual_check="passed",
        mobile_visual_check="passed",
        link_check="passed",
        execute=True,
    )
    state_file = tmp_path / "state.txt"
    state_file.write_text("file\n", encoding="utf-8")
    called = False

    def fail_opener(*args: Any, **kwargs: Any) -> Any:
        nonlocal called
        called = True
        raise AssertionError("opener should not be called")

    with pytest.raises(StaticSiteContractError, match="state_dir must be a directory"):
        verify_static_site_readback(
            output_dir=out,
            state_dir=state_file,
            receipt_url="https://example.com/.loopx-static-site-receipt.json",
            opener=fail_opener,
        )
    assert called is False


def test_cli_package_and_rollback_success_round_trip(tmp_path: Path) -> None:
    site = _make_site(tmp_path, body="v1")
    out = tmp_path / "out"
    state = tmp_path / "state"

    p1 = _run_presentation_cli(
        *_package_args(site, str(out), "--state-dir", str(state), "--revision", "rev-1", "--execute"),
        cwd=tmp_path,
    )
    assert p1.returncode == 0, p1.stderr or p1.stdout
    assert json.loads(p1.stdout)["active_revision"] == "rev-1"

    _make_site(tmp_path, body="v2")
    p2 = _run_presentation_cli(
        *_package_args(site, str(out), "--state-dir", str(state), "--revision", "rev-2", "--execute"),
        cwd=tmp_path,
    )
    assert p2.returncode == 0, p2.stderr or p2.stdout
    assert json.loads(p2.stdout)["active_revision"] == "rev-2"

    rb = _run_presentation_cli(
        "rollback",
        "--output-dir",
        str(out),
        "--state-dir",
        str(state),
        "--execute",
        cwd=tmp_path,
        fmt="markdown",
    )
    assert rb.returncode == 0, rb.stderr or rb.stdout
    assert "- **mode**: `rollback`" in rb.stdout
    assert "- **active_revision**: `rev-1`" in rb.stdout


@pytest.mark.skipif(os.name == "nt", reason="POSIX ~user home expansion behavior")
@pytest.mark.parametrize(
    ("sub_argv_fn", "expected_flag"),
    [
        (
            lambda site, out: _package_args(Path("~loopx-missing-account/site"), str(out)),
            "--site-dir",
        ),
        (
            lambda site, out: _package_args(site, "~loopx-missing-account/out"),
            "--output-dir",
        ),
        (
            lambda site, out: _package_args(site, str(out), "--state-dir", "~loopx-missing-account/state"),
            "--state-dir",
        ),
        (
            lambda site, out: ["rollback", "--output-dir", "~loopx-missing-account/out"],
            "--output-dir",
        ),
        (
            lambda site, out: ["verify-readback", "--output-dir", "~loopx-missing-account/out"],
            "--output-dir",
        ),
    ],
)
def test_cli_handles_unknown_tilde_user_without_traceback(
    tmp_path: Path,
    sub_argv_fn: Any,
    expected_flag: str,
) -> None:
    site = _make_site(tmp_path)
    out = tmp_path / "out"
    proc = _run_presentation_cli(*sub_argv_fn(site, out), cwd=tmp_path)
    assert proc.returncode == 2
    assert proc.stderr == ""
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert expected_flag in payload["error"]


def test_package_rejects_nested_dangling_symlink_ancestor_and_preserves_trailing_space_paths(
    tmp_path: Path,
) -> None:
    site = _make_site(tmp_path)
    dangling_parent = tmp_path / "dangling-parent"
    dangling_parent.symlink_to(tmp_path / "missing-parent")
    file_parent = tmp_path / "file-parent"
    file_parent.write_text("file", encoding="utf-8")

    for bad_out in (
        dangling_parent / "nested" / "out",
        file_parent / "nested" / "out",
    ):
        proc = _run_presentation_cli(*_package_args(site, str(bad_out)), cwd=tmp_path)
        assert proc.returncode == 2
        assert proc.stderr == ""
        payload = json.loads(proc.stdout)
        assert payload["ok"] is False
        assert "must be a directory" in payload["error"]
    assert not (tmp_path / "missing-parent").exists()

    # Valid symlink parent directory and non-empty path with trailing space succeed.
    real_parent = tmp_path / "real-parent"
    real_parent.mkdir()
    symlink_parent = tmp_path / "symlink-parent"
    symlink_parent.symlink_to(real_parent)
    spaced_out = symlink_parent / "site-out "
    ok_proc = _run_presentation_cli(
        *_package_args(site, str(spaced_out)), cwd=tmp_path
    )
    assert ok_proc.returncode == 0, (ok_proc.stdout, ok_proc.stderr)
    ok_payload = json.loads(ok_proc.stdout)
    assert ok_payload["ok"] is True
    assert Path(ok_payload["output_dir"]).name == "site-out "

