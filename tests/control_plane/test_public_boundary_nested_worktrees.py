from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from loopx import contract

PRIVATE_DOC_MARKER = "https://" + "la" + "rk" + "office.example/doc/secret"


def _git(repo: Path, *args: str) -> None:
    completed = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout


def _init_repo_with_nested_worktree(tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    (repo / ".gitignore").write_text(".worktrees/\n", encoding="utf-8")
    (repo / "README.md").write_text("public documentation\n", encoding="utf-8")
    _git(repo, "add", ".gitignore", "README.md")
    _git(repo, "commit", "-m", "initial")

    nested = repo / ".worktrees" / "feature"
    nested.parent.mkdir(parents=True, exist_ok=True)
    _git(repo, "worktree", "add", "-b", "codex/feature", str(nested), "HEAD")
    return repo, nested


def test_parent_scan_skips_nested_linked_worktree_but_scans_stray_siblings(
    tmp_path: Path,
) -> None:
    repo, nested = _init_repo_with_nested_worktree(tmp_path)
    (nested / "wip-private.md").write_text(f"internal: {PRIVATE_DOC_MARKER}\n", encoding="utf-8")

    files = contract.iter_scan_files(repo)
    assert not any(path.is_relative_to(nested.resolve()) for path in files)
    assert (repo / "README.md").resolve() in files

    clean_parent = contract.scan_public_boundary([repo], registry={})
    assert clean_parent["ok"] is True
    assert clean_parent["blocking_hits"] == []

    # A stray file directly under .worktrees/ outside any registered linked
    # worktree is still scanned by the parent checkout.
    stray = repo / ".worktrees" / "stray-note.md"
    stray.write_text(f"leak: {PRIVATE_DOC_MARKER}\n", encoding="utf-8")
    with_stray = contract.scan_public_boundary([repo], registry={})
    assert with_stray["ok"] is False
    assert any("stray-note.md" in hit for hit in with_stray["blocking_hits"])


def test_direct_scan_of_linked_worktree_scans_contents_and_skips_gitdir_pointer(
    tmp_path: Path,
) -> None:
    _repo, nested = _init_repo_with_nested_worktree(tmp_path)
    untracked = nested / "draft.md"
    untracked.write_text(f"draft: {PRIVATE_DOC_MARKER}\n", encoding="utf-8")

    files = contract.iter_scan_files(nested)
    assert (nested / ".git").resolve() not in files
    assert (nested / "README.md").resolve() in files
    assert untracked.resolve() in files

    boundary = contract.scan_public_boundary([nested], registry={})
    assert boundary["ok"] is False
    assert any("draft.md" in hit for hit in boundary["blocking_hits"])

    # An explicit single-file scan root never drops the requested file.
    assert contract.iter_scan_files(nested / ".git") == [(nested / ".git").resolve()]


def test_fake_git_pointer_directory_cannot_hide_untracked_secrets(tmp_path: Path) -> None:
    repo, _nested = _init_repo_with_nested_worktree(tmp_path)
    decoy = repo / ".worktrees" / "not-a-worktree"
    decoy.mkdir(parents=True)
    (decoy / ".git").write_text(f"gitdir: {repo / '.git'}\n", encoding="utf-8")
    (decoy / "secret.md").write_text(f"leaked: {PRIVATE_DOC_MARKER}\n", encoding="utf-8")

    boundary = contract.scan_public_boundary([repo], registry={})
    assert boundary["ok"] is False
    assert any("not-a-worktree/secret.md" in hit for hit in boundary["blocking_hits"])


def test_tampered_or_symlinked_git_pointer_file_is_not_skipped(tmp_path: Path) -> None:
    repo, nested = _init_repo_with_nested_worktree(tmp_path)
    git_pointer = nested / ".git"
    original = git_pointer.read_bytes()

    # Multi-line .git file carrying an appended secret must be rejected as a
    # valid gitdir pointer and scanned normally.
    git_pointer.write_bytes(original + f"{PRIVATE_DOC_MARKER}\n".encode("utf-8"))
    assert contract._is_worktree_gitdir_pointer_file(git_pointer, nested) is False

    # Restore valid pointer and verify a symlink named .git elsewhere is never skipped.
    git_pointer.write_bytes(original)
    assert contract._is_worktree_gitdir_pointer_file(git_pointer, nested) is True

    alias_dir = tmp_path / "alias"
    alias_dir.mkdir()
    secret_target = tmp_path / "secret.txt"
    secret_target.write_bytes(original)
    symlink_git = alias_dir / ".git"
    symlink_git.symlink_to(secret_target)
    assert contract._is_worktree_gitdir_pointer_file(symlink_git, alias_dir) is False
    assert contract._is_worktree_gitdir_pointer_file(git_pointer, repo) is False


def test_legacy_worktree_list_fallback_and_fail_closed_parsing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, nested = _init_repo_with_nested_worktree(tmp_path)
    real_query = contract._git_query_bytes

    def simulate_git_without_z(*args: str):
        if "worktree" in args and "-z" in args:
            return contract._GitBytesAnswer(
                returncode=129,
                stdout=b"",
                stderr=b"error: unknown switch `z'\nusage: git worktree list [<options>]\n",
            )
        return real_query(*args)

    monkeypatch.setattr(contract, "_git_query_bytes", simulate_git_without_z)
    assert contract._nested_linked_worktrees(repo, repo) == {nested.resolve()}

    # Malformed line-framed porcelain output (e.g. a path containing a newline)
    # must fail closed and return no directories to skip.
    malformed = (
        f"worktree {repo}\nHEAD 1111111111111111111111111111111111111111\n\n"
        f"worktree {nested}\nunexpected_continuation_line\nHEAD 22222222\n\n"
    ).encode("utf-8")
    assert contract._parse_worktree_list_paths(malformed, nul_delimited=False) == set()

    # Unavailable Git probe fails closed (prunes nothing).
    monkeypatch.setattr(contract, "_git_query_bytes", lambda *args: None)
    assert contract._nested_linked_worktrees(repo, repo) == set()
