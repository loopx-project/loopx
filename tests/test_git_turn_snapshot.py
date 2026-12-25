from __future__ import annotations

import json
from pathlib import Path
import subprocess

from loopx.chat.git_turn_snapshot import (
    capture_git_turn_baseline,
    compute_git_turn_changes,
)


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    (repo / "README.md").write_text("line1\nline2\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "initial")
    return repo


def test_non_git_directory_and_noop_turn_return_none(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    assert capture_git_turn_baseline(plain) is None

    repo = _init_repo(tmp_path)
    baseline = capture_git_turn_baseline(repo)
    assert baseline is not None
    assert compute_git_turn_changes(baseline) is None


def test_uncommitted_and_untracked_changes_without_mutating_real_index(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    baseline = capture_git_turn_baseline(repo)
    assert baseline is not None

    (repo / "README.md").write_text("line1\nline2-updated\nline3\n", encoding="utf-8")
    (repo / "notes.txt").write_text("hello\nworld\n", encoding="utf-8")

    before_status = _git(repo, "status", "--porcelain")
    changes = compute_git_turn_changes(baseline)
    after_status = _git(repo, "status", "--porcelain")
    assert before_status == after_status

    assert changes is not None
    assert changes["schema_version"] == "git_turn_changes_v0"
    assert changes["worktree_rel"] == ""
    assert changes["branch"] == "main"
    assert changes["total_files"] == 2
    assert changes["added"] == 4
    assert changes["removed"] == 1
    assert {f["path"]: (f["status"], f["added"], f["removed"]) for f in changes["files"]} == {
        "README.md": ("M", 2, 1),
        "notes.txt": ("A", 2, 0),
    }
    # Ensure no absolute host paths leak into the serialized payload
    assert str(tmp_path) not in json.dumps(changes)
    # Diff between before_ref and after_ref reproduces the exact patch
    diff = _git(repo, "diff", changes["before_ref"], changes["after_ref"], "--", "README.md")
    assert "+line2-updated" in diff
    assert "-line2" in diff


def test_committed_edits_and_mid_turn_new_worktree_are_captured(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    baseline = capture_git_turn_baseline(repo)
    assert baseline is not None

    wt = repo / ".local" / "worktrees" / "slice-1"
    wt.parent.mkdir(parents=True)
    _git(repo, "worktree", "add", "-b", "codex/slice-1", str(wt), "main")
    (wt / "feature.py").write_text("def run():\n    return 42\n", encoding="utf-8")
    _git(wt, "add", "feature.py")
    _git(wt, "commit", "-m", "add feature")

    changes = compute_git_turn_changes(baseline)
    assert changes is not None
    assert changes["worktree_rel"] == ".local/worktrees/slice-1"
    assert changes["branch"] == "codex/slice-1"
    assert changes["total_files"] == 1
    assert changes["added"] == 2
    assert changes["removed"] == 0
    assert changes["files"] == [{"path": "feature.py", "status": "A", "added": 2, "removed": 0}]
    assert str(tmp_path) not in json.dumps(changes)
    diff = _git(wt, "diff", changes["before_ref"], changes["after_ref"], "--", "feature.py")
    assert "+    return 42" in diff


def test_linked_worktree_baseline_excludes_nested_gitlinks_and_keeps_main_relative_path(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    wt = repo / ".worktrees" / "slice-auth"
    _git(repo, "worktree", "add", "-b", "codex/slice-auth", str(wt), "main")

    # Capture baseline from inside the linked worktree itself (no .gitignore for .worktrees).
    baseline = capture_git_turn_baseline(wt)
    assert baseline is not None

    (wt / "guard.py").write_text("ALLOW = True\n", encoding="utf-8")
    _git(wt, "add", "guard.py")
    _git(wt, "commit", "-m", "add guard")

    changes = compute_git_turn_changes(baseline)
    assert changes is not None
    assert changes["worktree_rel"] == ".worktrees/slice-auth"
    assert changes["branch"] == "codex/slice-auth"
    assert changes["total_files"] == 1
    assert changes["files"] == [{"path": "guard.py", "status": "A", "added": 1, "removed": 0}]
    assert "other_worktrees" not in changes
