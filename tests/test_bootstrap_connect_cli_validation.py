"""CLI input and path-validation tests for `loopx bootstrap` / `loopx connect`."""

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
    run_env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"LOOPX_REGISTRY", "LOOPX_RUNTIME_ROOT"}
    }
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


@pytest.mark.parametrize("subcommand", ["bootstrap", "connect"])
@pytest.mark.parametrize("blank_value", ["", "   "])
@pytest.mark.parametrize(
    ("option", "is_global"),
    [
        ("--project", False),
        ("--registry", True),
        ("--runtime-root", True),
        ("--state-file", False),
        ("--goal-doc", False),
    ],
)
def test_blank_path_options_fail_closed(
    tmp_path: Path,
    subcommand: str,
    blank_value: str,
    option: str,
    is_global: bool,
) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    global_args = ["--format", "json"]
    sub_args = [subcommand, "--dry-run", "--no-global-sync"]
    if is_global:
        global_args.extend([option, blank_value])
        sub_args.extend(["--project", str(proj)])
    else:
        if option != "--project":
            sub_args.extend(["--project", str(proj)])
        sub_args.extend([option, blank_value])

    proc = _run_cli([*global_args, *sub_args], cwd=tmp_path)
    assert proc.returncode == 1
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert option in payload["error"]


@pytest.mark.parametrize(
    ("option", "is_global"),
    [
        ("--project", False),
        ("--runtime-root", True),
        ("--state-file", False),
        ("--goal-doc", False),
    ],
)
def test_unknown_tilde_user_paths_fail_closed_with_option_name(
    tmp_path: Path,
    option: str,
    is_global: bool,
) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    bad_path = "~loopx-missing-account/target"
    global_args = ["--format", "json"]
    sub_args = ["bootstrap", "--dry-run", "--no-global-sync"]
    if is_global:
        global_args.extend([option, bad_path])
        sub_args.extend(["--project", str(proj)])
    else:
        if option != "--project":
            sub_args.extend(["--project", str(proj)])
        sub_args.extend([option, bad_path])

    proc = _run_cli([*global_args, *sub_args], cwd=tmp_path)
    assert proc.returncode == 1
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert f"invalid {option} path" in payload["error"]


def test_invalid_directory_and_file_targets_including_dangling_parent_links_fail_closed(
    tmp_path: Path,
) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    a_dir = tmp_path / "a_dir"
    a_dir.mkdir()
    a_file = tmp_path / "a_file.txt"
    a_file.write_text("file\n", encoding="utf-8")
    broken_link = tmp_path / "broken_link"
    broken_link.symlink_to(tmp_path / "missing_target")

    dir_bad_cases = [
        str(a_file),
        str(a_file / "nested"),
        str(broken_link),
        str(broken_link / "new-child"),
    ]
    for bad in dir_bad_cases:
        p1 = _run_cli(
            ["--format", "json", "bootstrap", "--project", bad, "--dry-run", "--no-global-sync"],
            cwd=tmp_path,
        )
        assert p1.returncode == 1 and json.loads(p1.stdout)["ok"] is False

        p2 = _run_cli(
            [
                "--format",
                "json",
                "--runtime-root",
                bad,
                "bootstrap",
                "--project",
                str(proj),
                "--dry-run",
                "--no-global-sync",
            ],
            cwd=tmp_path,
        )
        assert p2.returncode == 1 and json.loads(p2.stdout)["ok"] is False

    file_bad_cases = [str(a_dir), str(broken_link), str(broken_link / "child.md")]
    for bad in file_bad_cases:
        for opt in ("--state-file", "--goal-doc"):
            pf = _run_cli(
                [
                    "--format",
                    "json",
                    "bootstrap",
                    "--project",
                    str(proj),
                    opt,
                    bad,
                    "--dry-run",
                    "--no-global-sync",
                ],
                cwd=tmp_path,
            )
            assert pf.returncode == 1 and json.loads(pf.stdout)["ok"] is False

        pr = _run_cli(
            [
                "--format",
                "json",
                "--registry",
                bad,
                "bootstrap",
                "--project",
                str(proj),
                "--dry-run",
                "--no-global-sync",
            ],
            cwd=tmp_path,
        )
        assert pr.returncode == 1 and json.loads(pr.stdout)["ok"] is False


@pytest.mark.parametrize(
    "bad_common_runtime_root",
    ["", "   ", 42, ["rt"], "~loopx-missing-account/rt"],
)
def test_malformed_existing_registry_common_runtime_root_fails_closed(
    tmp_path: Path,
    bad_common_runtime_root: object,
) -> None:
    proj = tmp_path / "proj"
    (proj / ".loopx").mkdir(parents=True)
    registry = proj / ".loopx" / "registry.json"
    registry.write_text(
        json.dumps({"common_runtime_root": bad_common_runtime_root, "goals": []}),
        encoding="utf-8",
    )

    proc = _run_cli(
        [
            "--format",
            "json",
            "bootstrap",
            "--project",
            str(proj),
            "--dry-run",
            "--no-global-sync",
        ],
        cwd=tmp_path,
    )
    assert proc.returncode == 1
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert "common_runtime_root" in payload["error"]


@pytest.mark.parametrize("option", ["--goal-id", "--fork-goal", "--parent-goal-id"])
@pytest.mark.parametrize(
    "bad_id",
    ["", "   ", ".", "..", "../evil", "nested/goal", "nested\\goal"],
)
def test_blank_or_traversal_goal_identifiers_fail_closed(
    tmp_path: Path,
    option: str,
    bad_id: str,
) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()

    proc = _run_cli(
        [
            "--format",
            "json",
            "bootstrap",
            "--project",
            str(proj),
            option,
            bad_id,
            "--dry-run",
            "--no-global-sync",
        ],
        cwd=tmp_path,
    )
    assert proc.returncode == 1
    assert "Traceback" not in proc.stderr
    assert json.loads(proc.stdout)["ok"] is False


@pytest.mark.parametrize(
    ("option", "bad_value"),
    [
        ("--objective", ""),
        ("--objective", "   "),
        ("--display-name", "   "),
        ("--domain", "   "),
        ("--adapter-kind", "   "),
        ("--adapter-status", "   "),
        ("--next-probe", "   "),
        ("--max-children", "-1"),
    ],
)
def test_blank_text_and_negative_numeric_options_fail_closed(
    tmp_path: Path,
    option: str,
    bad_value: str,
) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()

    proc = _run_cli(
        [
            "--format",
            "json",
            "bootstrap",
            "--project",
            str(proj),
            option,
            bad_value,
            "--dry-run",
            "--no-global-sync",
        ],
        cwd=tmp_path,
    )
    assert proc.returncode == 1
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert option in payload["error"]


def test_preserves_trailing_space_project_dir_valid_parent_symlink_and_tilde_paths(
    tmp_path: Path,
) -> None:
    plain_dir = tmp_path / "workspace"
    spaced_dir = tmp_path / "workspace "
    plain_dir.mkdir()
    spaced_dir.mkdir()

    spaced_proc = _run_cli(
        [
            "--format",
            "json",
            "--runtime-root",
            str(tmp_path / "rt"),
            "bootstrap",
            "--project",
            str(spaced_dir),
            "--goal-id",
            "spaced-goal",
            "--dry-run",
            "--no-global-sync",
        ],
        cwd=tmp_path,
    )
    assert spaced_proc.returncode == 0, spaced_proc.stdout + spaced_proc.stderr
    spaced_payload = json.loads(spaced_proc.stdout)
    assert spaced_payload["ok"] is True
    assert Path(spaced_payload["project"]) == spaced_dir.resolve()
    assert Path(spaced_payload["project"]) != plain_dir.resolve()

    real_parent = tmp_path / "real_parent"
    real_parent.mkdir()
    valid_link = tmp_path / "valid_link"
    valid_link.symlink_to(real_parent)
    link_proc = _run_cli(
        [
            "--format",
            "json",
            "--runtime-root",
            str(valid_link / "new-rt"),
            "connect",
            "--project",
            str(valid_link / "new-proj"),
            "--goal-id",
            "linked-goal",
            "--dry-run",
            "--no-global-sync",
        ],
        cwd=tmp_path,
    )
    assert link_proc.returncode == 0, link_proc.stdout + link_proc.stderr
    assert json.loads(link_proc.stdout)["ok"] is True

    fake_home = tmp_path / "home"
    (fake_home / "myproj").mkdir(parents=True)
    tilde_proc = _run_cli(
        [
            "--format",
            "json",
            "--runtime-root",
            "~/myrt",
            "connect",
            "--project",
            "~/myproj",
            "--goal-id",
            "tilde-goal",
            "--state-file",
            "~/myproj/STATE.md",
            "--goal-doc",
            "~/myproj/GOAL.md",
            "--dry-run",
            "--no-global-sync",
        ],
        cwd=tmp_path,
        env={"HOME": str(fake_home)},
    )
    assert tilde_proc.returncode == 0, tilde_proc.stdout + tilde_proc.stderr
    tilde_payload = json.loads(tilde_proc.stdout)
    assert tilde_payload["ok"] is True
    assert Path(tilde_payload["project"]).resolve() == (fake_home / "myproj").resolve()
    assert Path(tilde_payload["runtime_root"]).resolve() == (fake_home / "myrt").resolve()
    assert Path(tilde_payload["state_file"]).resolve() == (fake_home / "myproj" / "STATE.md").resolve()
