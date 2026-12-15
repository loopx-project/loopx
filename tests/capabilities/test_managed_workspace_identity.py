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
