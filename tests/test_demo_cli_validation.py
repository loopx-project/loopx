"""Real-CLI preflight validation regressions for `loopx demo`."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _run(
    cwd: Path,
    *args: str,
    home: Path | None = None,
    output_format: str = "json",
) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "LOOPX_USAGE_PING": "0"}
    if home is not None:
        env["HOME"] = str(home)
        env["USERPROFILE"] = str(home)
    return subprocess.run(
        [sys.executable, "-m", "loopx.entrypoint", "--format", output_format, *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=45,
    )


def test_demo_rejects_invalid_project_paths_without_mutating_cwd_or_targets(
    tmp_path: Path,
) -> None:
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    rt = tmp_path / "rt"
    existing_file = tmp_path / "existing.txt"
    existing_file.write_text("file", encoding="utf-8")
    broken_dir = tmp_path / "broken-dir"
    broken_dir.symlink_to(tmp_path / "missing-target")

    cases = [
        ("", "non-empty directory path"),
        ("   ", "non-empty directory path"),
        (str(existing_file), "directory, not a file"),
        (str(existing_file / "nested"), "non-directory parent"),
        (str(broken_dir), "broken symlink"),
        (str(broken_dir / "nested"), "broken symlink parent"),
    ]
    if os.name != "nt":
        cases.append(("~loopx-missing-account/demo", "home directory"))

    for bad_project, expected in cases:
        res = _run(cwd, "--runtime-root", str(rt), "demo", "--project", bad_project)
        assert res.returncode == 1, (bad_project, res.stdout, res.stderr)
        assert "Traceback" not in res.stderr
        payload = json.loads(res.stdout)
        assert payload["ok"] is False
        assert "--project" in payload["error"]
        assert expected in payload["error"]

    assert list(cwd.iterdir()) == []
    assert not (tmp_path / "missing-target").exists()
    assert not rt.exists()


def test_demo_rejects_invalid_runtime_root_without_fallback_to_default_home(
    tmp_path: Path,
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    project = tmp_path / "demo-project"
    existing_file = tmp_path / "rt-file.txt"
    existing_file.write_text("file", encoding="utf-8")
    broken_rt = tmp_path / "broken-rt"
    broken_rt.symlink_to(tmp_path / "missing-rt")

    cases = [
        ("", "non-empty directory path"),
        ("   ", "non-empty directory path"),
        (str(existing_file), "directory, not a file"),
        (str(existing_file / "nested"), "non-directory parent"),
        (str(broken_rt), "broken symlink"),
        (str(broken_rt / "nested"), "broken symlink parent"),
    ]
    if os.name != "nt":
        cases.append(("~loopx-missing-account/rt", "home directory"))

    for bad_rt, expected in cases:
        res = _run(
            tmp_path,
            "--runtime-root",
            bad_rt,
            "demo",
            "--project",
            str(project),
            home=fake_home,
        )
        assert res.returncode == 1, (bad_rt, res.stdout, res.stderr)
        assert "Traceback" not in res.stderr
        payload = json.loads(res.stdout)
        assert payload["ok"] is False
        assert "--runtime-root" in payload["error"]
        assert expected in payload["error"]

    assert not project.exists()
    assert not (fake_home / ".loopx").exists()


def test_demo_rejects_invalid_goal_and_text_flags_before_creating_files(
    tmp_path: Path,
) -> None:
    rt = tmp_path / "rt"
    project = tmp_path / "demo-project"
    cases = [
        (["--goal-id", ""], "goal id"),
        (["--goal-id", "   "], "goal id"),
        (["--goal-id", "../escape"], "single path segment"),
        (["--objective", "   "], "--objective"),
        (["--user-todo", "   "], "--user-todo"),
        (["--agent-todo", "   "], "--agent-todo"),
    ]
    for extra, expected in cases:
        res = _run(
            tmp_path,
            "--runtime-root",
            str(rt),
            "demo",
            "--project",
            str(project),
            *extra,
        )
        assert res.returncode == 1, (extra, res.stdout, res.stderr)
        assert "Traceback" not in res.stderr
        payload = json.loads(res.stdout)
        assert payload["ok"] is False
        assert expected in payload["error"]

    assert not project.exists()
    assert not rt.exists()


def test_demo_rejects_directory_or_broken_symlink_goal_doc(tmp_path: Path) -> None:
    rt = tmp_path / "rt"
    proj_dir = tmp_path / "proj-dir-goal"
    (proj_dir / "GOAL.md").mkdir(parents=True)
    res_dir = _run(tmp_path, "--runtime-root", str(rt), "demo", "--project", str(proj_dir))
    assert res_dir.returncode == 1
    assert "GOAL.md" in json.loads(res_dir.stdout)["error"]
    assert not (proj_dir / ".loopx").exists()

    proj_link = tmp_path / "proj-broken-goal"
    proj_link.mkdir()
    (proj_link / "GOAL.md").symlink_to(tmp_path / "missing-goal.md")
    res_link = _run(tmp_path, "--runtime-root", str(rt), "demo", "--project", str(proj_link))
    assert res_link.returncode == 1
    assert "broken symlink" in json.loads(res_link.stdout)["error"]
    assert not (proj_link / ".loopx").exists()


def test_demo_expands_tilde_paths_under_isolated_home(tmp_path: Path) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    res = _run(
        tmp_path,
        "--runtime-root",
        "~/demo-rt",
        "demo",
        "--project",
        "~/demo-proj",
        "--goal-id",
        "demo-tilde-goal",
        home=fake_home,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    payload = json.loads(res.stdout)
    assert payload["ok"] is True
    assert payload["project"] == str((fake_home / "demo-proj").resolve())
    assert payload["runtime_root"] == str((fake_home / "demo-rt").resolve())
    assert (fake_home / "demo-proj" / "GOAL.md").is_file()
    assert (fake_home / "demo-rt" / "goals" / "demo-tilde-goal" / "runs" / "index.jsonl").is_file()
