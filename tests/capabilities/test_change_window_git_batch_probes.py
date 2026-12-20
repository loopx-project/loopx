"""Regression tests for batched git probes in repository_change_window."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from loopx.capabilities.repository_change_window import git_hook, repository


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.email", "fixture@example.invalid"],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.name", "Fixture"],
        check=True,
    )
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "init"], check=True)
    return repo


def test_git_hook_provider_status_batches_git_probes_for_uninstalled_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _init_repo(tmp_path)
    subdir = repo / "nested" / "dir"
    subdir.mkdir(parents=True)

    calls: list[tuple[str, ...]] = []
    orig_git = repository.git

    def _spy_git(target: Path, *args: str, **kwargs):
        calls.append(args)
        return orig_git(target, *args, **kwargs)

    monkeypatch.setattr(repository, "git", _spy_git)
    monkeypatch.setattr(git_hook, "git", _spy_git)

    status = git_hook.git_hook_provider_status(repo_path=subdir)
    assert status["ok"] is True
    assert status["installed"] is False
    # 3 batched calls: rev-parse (--show-toplevel --git-common-dir --git-path hooks --verify HEAD^{commit}),
    # remote get-url origin, and single git config --show-scope --null --get-regexp.
    assert len(calls) == 3, f"expected 3 batched git calls, got {len(calls)}: {calls}"


def test_effective_config_scopes_resolves_multiple_keys_and_precedence(
    tmp_path: Path,
) -> None:
    repo = _init_repo(tmp_path)
    empty = repository.effective_config_scopes(repo, ("core.hooksPath", "core.sshCommand"))
    assert empty == {"core.hooksPath": None, "core.sshCommand": None}

    subprocess.run(
        ["git", "-C", str(repo), "config", "--local", "core.hooksPath", str(tmp_path / "custom-hooks")],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "config", "--local", "core.sshCommand", "ssh -F /dev/null"],
        check=True,
    )
    configured = repository.effective_config_scopes(repo, ("core.hooksPath", "core.sshCommand"))
    assert configured == {"core.hooksPath": "local", "core.sshCommand": "local"}

    root, common_dir, hooks_path, head_oid = repository.repository_paths(
        repo, require_commit=True, include_hooks_path=True
    )
    assert root == repo.resolve()
    assert common_dir == (repo / ".git").resolve()
    assert hooks_path == (tmp_path / "custom-hooks").resolve()
    assert head_oid is not None and len(head_oid) == 40
