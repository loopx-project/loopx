"""CLI input and path-expansion validation tests for `loopx anti-entropy`."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


def _run_cli(
    args: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    run_env = os.environ.copy()
    if env:
        run_env.update(env)
    return subprocess.run(
        [sys.executable, "-m", "loopx.cli", *args],
        cwd=str(cwd),
        env=run_env,
        capture_output=True,
        text=True,
        check=False,
    )


def _write_retirement_fixture(root: Path) -> tuple[Path, Path, Path]:
    workspace = root / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "service.py").write_text(
        "def new_api() -> int:\n    return 2\n",
        encoding="utf-8",
    )
    diff_file = root / "retire.diff"
    diff_file.write_text(
        "--- a/service.py\n"
        "+++ b/service.py\n"
        "@@ -1,2 +1,2 @@\n"
        "-def old_api() -> int:\n"
        "-    return 1\n"
        "+def new_api() -> int:\n"
        "+    return 2\n",
        encoding="utf-8",
    )
    basis_file = root / "basis.json"
    basis_file.write_text(
        json.dumps({"target_symbols": ["old_api"]}),
        encoding="utf-8",
    )
    return diff_file, basis_file, workspace


@pytest.mark.parametrize(
    ("subcommand", "option", "bad_value"),
    [
        ("inspect", "--diff-file", "~loopx-missing-account/retire.diff"),
        ("inspect", "--basis-json", "~loopx-missing-account/basis.json"),
        ("inspect", "--workspace", "~loopx-missing-account/workspace"),
        ("verify", "--diff-file", "~loopx-missing-account/retire.diff"),
        ("verify", "--basis-json", "~loopx-missing-account/basis.json"),
        ("verify", "--workspace", "~loopx-missing-account/workspace"),
    ],
)
def test_unknown_tilde_user_paths_fail_closed_without_traceback(
    tmp_path: Path,
    subcommand: str,
    option: str,
    bad_value: str,
) -> None:
    cmd = ["anti-entropy", subcommand, "--format", "json"]
    if subcommand == "verify" and option != "--basis-json":
        cmd.extend(["--basis-json", '{"target_symbols":["old_api"]}'])
    cmd.extend([option, bad_value])

    proc = _run_cli(cmd, cwd=tmp_path)
    assert proc.returncode == 2
    assert proc.stdout == ""
    assert "Traceback" not in proc.stderr
    assert "error: anti-entropy-governance:" in proc.stderr
    assert f"invalid {option} path" in proc.stderr


@pytest.mark.parametrize("subcommand", ["inspect", "verify"])
@pytest.mark.parametrize(
    ("option", "blank_value"),
    [
        ("--diff-file", ""),
        ("--diff-file", "   "),
        ("--basis-json", ""),
        ("--basis-json", "   "),
        ("--workspace", ""),
        ("--workspace", "   "),
    ],
)
def test_blank_path_and_basis_options_fail_closed(
    tmp_path: Path,
    subcommand: str,
    option: str,
    blank_value: str,
) -> None:
    cmd = ["anti-entropy", subcommand, "--format", "json"]
    if subcommand == "verify" and option != "--basis-json":
        cmd.extend(["--basis-json", '{"target_symbols":["old_api"]}'])
    cmd.extend([option, blank_value])

    proc = _run_cli(cmd, cwd=tmp_path)
    assert proc.returncode == 2
    assert proc.stdout == ""
    assert "Traceback" not in proc.stderr
    assert "error: anti-entropy-governance:" in proc.stderr
    assert option in proc.stderr


@pytest.mark.parametrize("subcommand", ["inspect", "verify"])
@pytest.mark.parametrize(
    "bad_goal_id",
    ["", "   ", ".", "..", "../evil", "nested/goal", "nested\\goal"],
)
def test_blank_or_traversal_goal_id_fails_closed(
    tmp_path: Path,
    subcommand: str,
    bad_goal_id: str,
) -> None:
    cmd = ["anti-entropy", subcommand, "--format", "json", "--goal-id", bad_goal_id]
    if subcommand == "verify":
        cmd.extend(["--basis-json", '{"target_symbols":["old_api"]}'])

    proc = _run_cli(cmd, cwd=tmp_path)
    assert proc.returncode == 2
    assert proc.stdout == ""
    assert "Traceback" not in proc.stderr
    assert "error: anti-entropy-governance:" in proc.stderr


def test_directory_file_and_broken_symlink_targets_fail_closed(tmp_path: Path) -> None:
    target_dir = tmp_path / "a_dir"
    target_dir.mkdir()
    target_file = tmp_path / "a_file.txt"
    target_file.write_text("content\n", encoding="utf-8")
    broken_link = tmp_path / "broken_link"
    broken_link.symlink_to(tmp_path / "does_not_exist")

    dir_diff = _run_cli(
        ["anti-entropy", "inspect", "--format", "json", "--diff-file", str(target_dir)],
        cwd=tmp_path,
    )
    assert dir_diff.returncode == 2
    assert "directory, not a file" in dir_diff.stderr

    dir_basis = _run_cli(
        ["anti-entropy", "inspect", "--format", "json", "--basis-json", str(target_dir)],
        cwd=tmp_path,
    )
    assert dir_basis.returncode == 2
    assert "directory, not a file" in dir_basis.stderr

    file_ws = _run_cli(
        ["anti-entropy", "inspect", "--format", "json", "--workspace", str(target_file)],
        cwd=tmp_path,
    )
    assert file_ws.returncode == 2
    assert "workspace directory not found" in file_ws.stderr

    broken_ws = _run_cli(
        ["anti-entropy", "inspect", "--format", "json", "--workspace", str(broken_link)],
        cwd=tmp_path,
    )
    assert broken_ws.returncode == 2
    assert "workspace directory not found" in broken_ws.stderr

    broken_diff = _run_cli(
        ["anti-entropy", "inspect", "--format", "json", "--diff-file", str(broken_link)],
        cwd=tmp_path,
    )
    assert broken_diff.returncode == 2
    assert "diff file not found" in broken_diff.stderr

    broken_basis = _run_cli(
        ["anti-entropy", "inspect", "--format", "json", "--basis-json", str(broken_link)],
        cwd=tmp_path,
    )
    assert broken_basis.returncode == 2
    assert "basis file not found" in broken_basis.stderr


def test_valid_tilde_paths_and_trimmed_goal_id_succeed_end_to_end(
    tmp_path: Path,
) -> None:
    fake_home = tmp_path / "home"
    work_cwd = tmp_path / "other-cwd"
    work_cwd.mkdir()
    _write_retirement_fixture(fake_home / "fixture")

    verify_proc = _run_cli(
        [
            "anti-entropy",
            "verify",
            "--format",
            "json",
            "--goal-id",
            "  goal-alpha  ",
            "--diff-file",
            "~/fixture/retire.diff",
            "--basis-json",
            "~/fixture/basis.json",
            "--workspace",
            "~/fixture/workspace",
        ],
        cwd=work_cwd,
        env={"HOME": str(fake_home)},
    )
    assert verify_proc.returncode == 0, verify_proc.stderr
    verify_payload = json.loads(verify_proc.stdout)
    assert verify_payload["ok"] is True
    assert verify_payload["verdict"] == "passed"
    assert verify_payload["goal_id"] == "goal-alpha"
    assert verify_payload["receipt"]["source_evidence"] == "workspace_sources"

    inspect_proc = _run_cli(
        [
            "anti-entropy",
            "inspect",
            "--format",
            "json",
            "--goal-id",
            "goal-alpha",
            "--diff-file",
            "~/fixture/retire.diff",
            "--basis-json",
            "~/fixture/basis.json",
            "--workspace",
            "~/fixture/workspace",
        ],
        cwd=work_cwd,
        env={"HOME": str(fake_home)},
    )
    assert inspect_proc.returncode == 0, inspect_proc.stderr
    inspect_payload = json.loads(inspect_proc.stdout)
    assert inspect_payload["ok"] is True
    assert inspect_payload["verdict"] == "passed"
    assert inspect_payload["goal_id"] == "goal-alpha"
    assert inspect_payload["source_evidence"] == "workspace_sources"


def test_inspect_with_omitted_optional_flags_preserves_default_behavior(
    tmp_path: Path,
) -> None:
    proc = _run_cli(
        ["anti-entropy", "inspect", "--format", "json"],
        cwd=tmp_path,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True
    assert payload["goal_id"] is None
    assert payload["source_evidence"] == "diff_only"


_REPARSE_SHADOW_HELPER = """\
def _is_reparse_point(path: Path) -> bool:
    info = path.lstat()
    if getattr(info, "st_file_attributes", 0) & 0x400:
        return True
    if path.is_symlink():
        return False
    if not path.exists():
        return True
    return False
"""


def test_shadow_duplicate_kernels_is_default_off_and_opt_in_reads_workspace_sources(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(repo), *args],
            check=True,
            capture_output=True,
            text=True,
        ).stdout

    git("init")
    git("config", "user.name", "Shadow Fixture")
    git("config", "user.email", "shadow@example.invalid")
    (repo / "service.py").write_text("def existing():\n    return 1\n", encoding="utf-8")
    git("add", "service.py")
    git("commit", "-m", "base fixture")
    (repo / "service.py").write_text(
        "def existing():\n    return 1\n\n" + _REPARSE_SHADOW_HELPER,
        encoding="utf-8",
    )
    diff_file = tmp_path / "change.diff"
    diff_file.write_text(git("diff", "--no-color"), encoding="utf-8")

    base_args = [
        "anti-entropy",
        "inspect",
        "--format",
        "json",
        "--diff-file",
        str(diff_file),
        "--workspace",
        str(repo),
    ]
    default_proc = _run_cli(base_args, cwd=tmp_path)
    assert default_proc.returncode == 0, default_proc.stderr
    default_payload = json.loads(default_proc.stdout)
    assert default_payload["ok"] is True
    assert default_payload["verdict"] == "passed"
    assert "shadow_duplicate_kernels" not in default_payload

    opt_in_proc = _run_cli([*base_args, "--shadow-duplicate-kernels"], cwd=tmp_path)
    assert opt_in_proc.returncode == 0, opt_in_proc.stderr
    opt_in_payload = json.loads(opt_in_proc.stdout)
    assert opt_in_payload["ok"] is True
    assert opt_in_payload["verdict"] == "passed"
    shadow = opt_in_payload["shadow_duplicate_kernels"]
    assert (shadow["shadow"], shadow["blocking"], shadow["finding_count"]) == (True, False, 1)
    finding = shadow["findings"][0]
    assert (finding["kind"], finding["path"], finding["symbol"]) == (
        "canonical_kernel",
        "service.py",
        "_is_reparse_point",
    )
    assert finding["canonical_kernel"] == "windows-reparse-0x400"
    assert finding["line"] == 4
