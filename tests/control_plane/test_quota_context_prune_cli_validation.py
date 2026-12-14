"""CLI and I/O validation regression tests for `loopx quota context-prune`."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from loopx.cli_commands.quota_context_prune import handle_context_prune_command

REPO_ROOT = Path(__file__).resolve().parents[2]
UNKNOWN_TILDE_USER = "~loopx-missing-user-xyz"


def _run_cli(
    *args: str,
    module: str = "loopx.entrypoint",
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> tuple[int, str, str]:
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
    return proc.returncode, proc.stdout, proc.stderr


def _run_json(
    *args: str,
    module: str = "loopx.entrypoint",
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> tuple[int, dict[str, object]]:
    rc, stdout, stderr = _run_cli(*args, module=module, cwd=cwd, env=env)
    assert "Traceback" not in stdout
    assert "Traceback" not in stderr
    payload = json.loads(stdout)
    assert isinstance(payload, dict)
    return rc, payload


@pytest.mark.parametrize(
    ("extra_args", "expected_fragment"),
    [
        (["--prune-max-sweeps", "0"], "max-sweeps > 0"),
        (["--prune-max-sweeps", "-2"], "max-sweeps > 0"),
        (["--prune-min-age-seconds", "nan"], "finite"),
        (["--prune-min-age-seconds", "inf"], "finite"),
        (["--prune-min-age-seconds=-inf"], "finite"),
        (["--prune-min-age-seconds", "-1"], ">= 0"),
        (["--prune-keep-recent", "-1"], ">= 0"),
        (["--dry-run", "--execute"], "either --dry-run or --execute"),
    ],
)
def test_rejects_invalid_numeric_and_mutually_exclusive_flags(
    tmp_path: Path,
    extra_args: list[str],
    expected_fragment: str,
) -> None:
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    rc, payload = _run_json(
        "--runtime-root",
        str(runtime),
        "--format",
        "json",
        "quota",
        "context-prune",
        *extra_args,
        cwd=tmp_path,
    )
    assert rc == 1
    assert payload["ok"] is False
    assert expected_fragment in str(payload["reason"])


def test_markdown_error_renders_reason_without_misleading_stats(tmp_path: Path) -> None:
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    rc, stdout, stderr = _run_cli(
        "--runtime-root",
        str(runtime),
        "--format",
        "markdown",
        "quota",
        "context-prune",
        "--dry-run",
        "--execute",
        cwd=tmp_path,
    )
    assert rc == 1
    assert "Traceback" not in stderr
    assert "- ok: `False`" in stdout
    assert "choose either --dry-run or --execute" in stdout
    assert "sweeps_executed" not in stdout


def test_rejects_invalid_runtime_root_without_traceback_or_path_leak(
    tmp_path: Path,
) -> None:
    regular_file = tmp_path / "secret-file.txt"
    regular_file.write_text("hi", encoding="utf-8")
    broken_link = tmp_path / "secret-broken-link"
    broken_link.symlink_to(tmp_path / "missing-target")

    cases: list[tuple[str, str]] = [
        ("", "--runtime-root must be a non-empty path"),
        ("   ", "--runtime-root must be a non-empty path"),
        (str(regular_file), "--runtime-root must be a directory"),
        (str(broken_link), "--runtime-root must not be a broken symlink"),
        (str(regular_file / "child"), "--runtime-root parent path must be a directory"),
        (str(broken_link / "child"), "--runtime-root parent path contains a broken symlink"),
    ]
    if os.name != "nt":
        cases.append(
            (
                f"{UNKNOWN_TILDE_USER}/rt",
                "--runtime-root home directory could not be expanded",
            )
        )

    registry = tmp_path / "registry.json"
    registry.write_text('{"goals": []}', encoding="utf-8")
    for bad_rt, expected in cases:
        rc, payload = _run_json(
            "--registry",
            str(registry),
            "--runtime-root",
            bad_rt,
            "--format",
            "json",
            "quota",
            "context-prune",
            cwd=tmp_path,
        )
        assert rc == 1
        assert payload["ok"] is False
        reason = str(payload["reason"])
        assert expected in reason
        assert str(tmp_path) not in reason


def test_rejects_invalid_registry_and_context_delivery_targets_without_path_leak(
    tmp_path: Path,
) -> None:
    reg_dir = tmp_path / "secret-reg-dir"
    reg_dir.mkdir()
    broken_reg = tmp_path / "secret-broken-reg.json"
    broken_reg.symlink_to(tmp_path / "missing-reg.json")
    corrupt_reg = tmp_path / "secret-corrupt.json"
    corrupt_reg.write_text("{bad", encoding="utf-8")
    non_utf8_reg = tmp_path / "secret-nonutf8.json"
    non_utf8_reg.write_bytes(b"\xff\xfe\xfd")
    list_reg = tmp_path / "secret-list.json"
    list_reg.write_text("[]", encoding="utf-8")
    regular_file = tmp_path / "secret-file.txt"
    regular_file.write_text("hi", encoding="utf-8")
    bad_rt_reg = tmp_path / "bad-rt-reg.json"
    bad_rt_reg.write_text(
        json.dumps({"common_runtime_root": str(regular_file), "goals": []}),
        encoding="utf-8",
    )

    cases: list[tuple[Path, str]] = [
        (reg_dir, "--registry must be a regular file, not a directory"),
        (broken_reg, "--registry must not be a broken symlink"),
        (corrupt_reg, "--registry must contain valid JSON"),
        (non_utf8_reg, "--registry must be valid UTF-8"),
        (list_reg, "--registry must contain a JSON object"),
        (bad_rt_reg, "--runtime-root must be a directory"),
    ]
    if hasattr(os, "mkfifo"):
        fifo_reg = tmp_path / "secret-reg.fifo"
        os.mkfifo(fifo_reg)
        cases.append((fifo_reg, "--registry must be a regular file"))
    if os.name != "nt":
        bad_tilde_rt_reg = tmp_path / "bad-tilde-rt.json"
        bad_tilde_rt_reg.write_text(
            json.dumps({"common_runtime_root": f"{UNKNOWN_TILDE_USER}/rt", "goals": []}),
            encoding="utf-8",
        )
        cases.append((bad_tilde_rt_reg, "home directory could not be expanded"))

    for reg_path, expected in cases:
        rc, payload = _run_json(
            "--registry",
            str(reg_path),
            "--format",
            "json",
            "quota",
            "context-prune",
            cwd=tmp_path,
        )
        assert rc == 1
        assert payload["ok"] is False
        reason = str(payload["reason"])
        assert expected in reason
        assert str(tmp_path) not in reason

    # Explicit valid --runtime-root bypasses an unrelated corrupt registry
    valid_rt = tmp_path / "valid-rt"
    valid_rt.mkdir()
    rc, ok_payload = _run_json(
        "--registry",
        str(corrupt_reg),
        "--runtime-root",
        str(valid_rt),
        "--format",
        "json",
        "quota",
        "context-prune",
        cwd=tmp_path,
    )
    assert rc == 0
    assert ok_payload["ok"] is True

    # Non-directory context-delivery child fails closed instead of healthy=True
    (valid_rt / "context-delivery").write_text("not a dir", encoding="utf-8")
    rc, cd_payload = _run_json(
        "--runtime-root",
        str(valid_rt),
        "--format",
        "json",
        "quota",
        "context-prune",
        cwd=tmp_path,
    )
    assert rc == 1
    assert cd_payload["ok"] is False
    assert "context-delivery path must be a directory" in str(cd_payload["reason"])

    # Direct handler call with unknown ~user registry
    if os.name != "nt":
        captured: list[dict[str, object]] = []
        ns = argparse.Namespace(
            format="json",
            dry_run=False,
            execute=False,
            drain=False,
            prune_min_age_seconds=None,
            prune_keep_recent=None,
            prune_max_sweeps=None,
        )
        rc = handle_context_prune_command(
            ns,
            registry_path=Path(f"{UNKNOWN_TILDE_USER}/registry.json"),
            runtime_root_arg=None,
            print_payload=lambda payload, _fmt, _renderer: captured.append(payload),
        )
        assert rc == 1
        assert captured and captured[0]["ok"] is False
        assert "--registry home directory could not be expanded" in str(
            captured[0]["reason"]
        )


@pytest.mark.parametrize("module", ["loopx.entrypoint", "loopx.cli"])
def test_positive_tilde_symlink_trailing_space_and_zero_age_edge_cases(
    tmp_path: Path,
    module: str,
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    rt_name = "rt " if os.name != "nt" else "rt"
    real_rt = fake_home / rt_name
    real_rt.mkdir()
    rt_link = fake_home / "rt-link"
    rt_link.symlink_to(real_rt)

    env = {"HOME": str(fake_home), "USERPROFILE": str(fake_home)}
    for rt_arg in (f"~/{rt_name}", "~/rt-link"):
        rc, payload = _run_json(
            "--runtime-root",
            rt_arg,
            "--format",
            "json",
            "quota",
            "context-prune",
            "--prune-min-age-seconds",
            "0",
            "--prune-keep-recent",
            "0",
            "--prune-max-sweeps",
            "1",
            module=module,
            cwd=tmp_path,
            env=env,
        )
        assert rc == 0, payload
        assert payload["ok"] is True
        assert payload["min_age_seconds"] == 0.0
        assert payload["keep_recent_per_prefix"] == 0
