"""A restart must preserve the actual checkout, not the OS's temporary mount number."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from loopx.capabilities.native_chat import managed_worktree as checkout
from test_managed_delivery_worktree import git


@pytest.fixture
def linked(tmp_path):
    project, profile = tmp_path / "project", tmp_path / "profile"
    project.mkdir()
    git(project, "init", "-b", "main")
    git(project, "-c", "user.name=Fixture", "-c", "user.email=fixture", "-c", "commit.gpgSign=false",
        "commit", "--allow-empty", "-m", "initial")
    row = {"session_id": "a" * 32, "managed_workspace_path": str(project), "continue_goal": True}
    store = SimpleNamespace(root=profile)
    _, target, branch = checkout._location(store, row)
    git(project, "worktree", "add", "-b", branch, str(target))
    row.update(managed_worktree=str(target))
    return store, row, project, target, branch


def test_remount_keeps_original_work_and_distinguishes_replacements(linked, monkeypatch):
    store, row, project, target, branch = linked
    tip = git(target, "rev-parse", "HEAD")
    common = project / ".git"
    admin = Path(git(target, "rev-parse", "--absolute-git-dir"))
    real_stat = Path.stat
    # Preserve ordinary Path operations and vary only the physical identity inputs.
    device, births = 101, {common: 1010., admin: 1020., target: 1030.}

    def stat(path, *args, **kwargs):
        current = real_stat(path, *args, **kwargs)
        if path not in births:
            return current
        return SimpleNamespace(st_dev=device, st_ino=current.st_ino, st_birthtime=births[path],
                               st_mode=current.st_mode)

    (target / "draft").write_text("unfinished")
    monkeypatch.setattr(Path, "stat", stat)
    row["managed_worktree_registration"] = checkout._registration(project, target, branch)
    source = checkout._branch_source(project, branch, tip)
    device = 107
    assert checkout.observed_worktree(store, row) == target
    assert checkout._branch_source(project, branch, tip) == source
    for directory in births:
        births[directory] += 1
        with pytest.raises(ValueError, match="worktree"):
            checkout.observed_worktree(store, row)
        births[directory] -= 1
    git(target, "switch", "--detach")
    with pytest.raises(ValueError, match="worktree"):
        checkout.observed_worktree(store, row)
    assert (target / "draft").read_text() == "unfinished"


def test_old_identity_is_promoted_only_after_a_verified_observation(linked):
    from hashlib import sha256

    store, row, project, target, branch = linked
    common = project / ".git"
    admin = Path(git(target, "rev-parse", "--absolute-git-dir"))
    tip = git(target, "rev-parse", "HEAD")

    def old(path):
        return f"{path.stat().st_dev}:{path.stat().st_ino}"

    row["managed_worktree_registration"] = sha256(
        "".join(old(d) + ";" for d in (common, admin, target)).encode()
    ).hexdigest()
    row["managed_worktree_source"] = sha256(f"{old(common)}:{branch}:{tip}".encode()).hexdigest()
    promoted = []
    store.bind_managed_worktree = lambda *args, **kw: promoted.append((args, kw))
    assert checkout.observed_worktree(store, row) == target
    assert not promoted
    _, registration = checkout.verified_worktree(store, row)
    if registration is None:
        assert checkout._registration(project, target, branch) == row["managed_worktree_registration"]
        return
    checkout.renew_binding(store, row, target, registration)
    assert promoted == [((row, target, registration), {"source": checkout._branch_source(project, branch, tip),
                                                      "restored": True})]
    git(target, "switch", "-c", "other")
    with pytest.raises(ValueError, match="worktree"):
        checkout.renew_binding(store, row, target, registration)
    assert len(promoted) == 1


def test_fast_worktree_registration_matches_git_with_zero_subprocesses(linked, monkeypatch):
    import subprocess

    store, row, project, target, branch = linked
    git_calls: list[list[str]] = []
    real_run = subprocess.run

    def observe_run(argv, *args, **kwargs):
        if isinstance(argv, (list, tuple)) and argv and argv[0] == "git":
            git_calls.append(list(argv))
        return real_run(argv, *args, **kwargs)

    # First verify bit-for-bit equality against the git-subprocess fallback.
    fast_pair = checkout._fast_registrations(project, target, branch)
    assert fast_pair is not None
    monkeypatch.setattr(checkout, "_fast_registrations", lambda *_: None)
    git_pair = checkout._registrations(project, target, branch)
    assert fast_pair == git_pair
    monkeypatch.undo()

    # Now verify steady-state observed_worktree / verified_worktree spawns 0 git processes.
    row["managed_worktree_registration"] = fast_pair[0]
    monkeypatch.setattr(subprocess, "run", observe_run)
    assert checkout.observed_worktree(store, row) == target
    assert checkout.verified_worktree(store, row) == (target, None)
    assert git_calls == []

    # Exotic config (e.g. [include] or core.bare=true) refuses fast-path and falls back to git.
    config_path = project / ".git" / "config"
    original_config = config_path.read_text(encoding="utf-8")
    try:
        config_path.write_text(original_config + "\n[include]\n\tpath = /nonexistent\n", encoding="utf-8")
        assert checkout._fast_registrations(project, target, branch) is None
        assert checkout.observed_worktree(store, row) == target
        assert len(git_calls) >= 2
    finally:
        config_path.write_text(original_config, encoding="utf-8")

    # Symlinked target/.git refuses fast-path.
    dot_git = target / ".git"
    dot_git_text = dot_git.read_text(encoding="utf-8")
    real_pointer = target.parent / "dot-git-pointer"
    real_pointer.write_text(dot_git_text, encoding="utf-8")
    dot_git.unlink()
    dot_git.symlink_to(real_pointer)
    try:
        assert checkout._fast_registrations(project, target, branch) is None
    finally:
        dot_git.unlink()
        dot_git.write_text(dot_git_text, encoding="utf-8")
        real_pointer.unlink()

    # Switching branch or detaching HEAD still fails closed via fallback.
    git(target, "switch", "--detach")
    assert checkout._fast_registrations(project, target, branch) is None
    with pytest.raises(ValueError, match="worktree"):
        checkout.observed_worktree(store, row)
