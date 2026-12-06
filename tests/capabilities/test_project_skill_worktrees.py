from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess

import pytest

from loopx.cli import main
from loopx.capabilities.project_skill_delivery import (
    install_project_skill,
    inspect_project_skill,
    uninstall_project_skill,
)
from loopx.capabilities.project_skill_delivery import worktrees

pytestmark = pytest.mark.skipif(os.name == "nt", reason="requires POSIX directory symlinks")


def _git(project, *args):
    return subprocess.run(
        ["git", "-C", str(project), *args],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    ).stdout.strip()


@pytest.fixture
def repository(tmp_path):
    project = tmp_path / "main checkout"
    project.mkdir()
    _git(project, "init", "--initial-branch=main")
    _git(
        project,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "--allow-empty",
        "-m",
        "fixture",
    )
    peer = tmp_path / "peer checkout"
    _git(project, "worktree", "add", "-b", "feature", str(peer))
    registry = project / ".loopx" / "registry.json"
    registry.parent.mkdir()
    registry.write_text("{}\n")
    source = tmp_path / "source" / "example"
    source.mkdir(parents=True)
    (source / ".loopx-skill-scope").write_text("project\n")
    (source / "SKILL.md").write_text(
        "---\nname: example\ndescription: Test skill\n---\nVersion one\n"
    )
    return project, peer, source


def _target(project):
    return project / ".agents" / "skills" / "example"


def _manage(project, source, operation="install", **kwargs):
    return worktrees.manage_repository_skill(
        project,
        "example",
        operation=operation,
        source_root=source,
        **kwargs,
    )


def test_existing_install_is_worktree_local(repository):
    project, peer, source = repository
    install_project_skill(project, "example", source_root=source, execute=True)
    assert (
        inspect_project_skill(peer, "example", source_root=source)["status"]
        == "missing"
    )
    assert not _target(peer).exists()


def test_share_preview_adoption_upgrade_and_uninstall(repository, tmp_path):
    project, peer, source = repository
    install_project_skill(project, "example", source_root=source, execute=True)
    before_registry = (project / ".loopx" / "registry.json").read_bytes()
    preview = _manage(project, source)
    assert preview["changed"]
    assert not _target(project).is_symlink()
    assert not _target(peer).exists()
    assert not (project / ".git" / "loopx").exists()

    applied = _manage(project, source, execute=True)
    assert applied["status"] == "current"
    assert _target(project).is_symlink() and _target(peer).is_symlink()
    assert _target(project).resolve() == _target(peer).resolve()
    assert (
        inspect_project_skill(peer, "example", source_root=source)["status"]
        == "current"
    )
    assert not _manage(peer, source, execute=True)["changed"]

    (source / "SKILL.md").write_text("Version two\n")
    upgraded = _manage(peer, source, execute=True)
    assert (_target(project) / "SKILL.md").read_text() == "Version two\n"
    assert (_target(peer) / "SKILL.md").read_text() == "Version two\n"
    assert (project / ".loopx" / "registry.json").read_bytes() == before_registry
    assert not (peer / ".loopx").exists()

    _git(peer, "switch", "-c", "another-branch")
    assert (_target(peer) / "SKILL.md").read_text() == "Version two\n"
    shared = _target(project).resolve()
    old_shared = next(
        Path(copy["path"]) for copy in upgraded["recovery_copies"]
        if copy["target"] == str(shared)
    )
    old_content = (old_shared / "SKILL.md").read_bytes()
    with pytest.raises(ValueError, match="move the retained skill copy"):
        _manage(peer, source, "uninstall", execute=True)
    assert _target(project).is_symlink() and _target(peer).is_symlink()
    assert (old_shared / "SKILL.md").read_bytes() == old_content

    archive = tmp_path / "archived previous shared copy"
    old_shared.rename(archive)
    removed = _manage(peer, source, "uninstall", execute=True)
    assert removed["status"] == "missing"
    assert not _target(project).is_symlink() and not _target(peer).is_symlink()
    assert (archive / "SKILL.md").read_bytes() == old_content
    assert (old_shared / "SKILL.md").read_text() == "Version two\n"


def test_sync_attaches_new_worktree_without_copying_goal_state(repository, tmp_path):
    project, peer, source = repository
    _manage(project, source, execute=True)
    new = tmp_path / "new checkout"
    _git(project, "worktree", "add", "--detach", str(new))
    preview = worktrees.sync_repository_skills(new)
    assert preview["changed"]
    assert not _target(new).exists()
    worktrees.sync_repository_skills(new, execute=True)
    assert _target(new).resolve() == _target(peer).resolve()
    assert not (new / ".loopx").exists()


def test_cli_explicit_sync_attaches_future_worktree(repository, tmp_path, capsys):
    project, peer, _ = repository
    common = ["--project", str(project), "--format", "json"]
    skill = ["--skill", "loopx-change-quality", "--all-worktrees"]
    hook = project / ".git" / "hooks" / "post-checkout"
    original_hook = b"#!/bin/sh\nexit 0\n"
    hook.write_bytes(original_hook)
    hook.chmod(0o755)

    assert main(["project-skill", "install", *common, *skill, "--execute"]) == 0
    installed = json.loads(capsys.readouterr().out)
    assert installed["status"] == "current"
    assert {item["project"] for item in installed["worktrees"]} == {
        str(project), str(peer)
    }

    new = tmp_path / "future worktree"
    _git(project, "worktree", "add", "--detach", str(new))
    skill_path = Path(".agents/skills/loopx-change-quality")
    assert not (new / skill_path).exists()
    assert main(["project-skill", "sync", *common, "--execute"]) == 0
    synced = json.loads(capsys.readouterr().out)
    assert synced["changed"]
    assert (new / skill_path).is_symlink()
    assert (new / skill_path).resolve() == (peer / skill_path).resolve()

    assert main(["project-skill", "uninstall", *common, *skill, "--execute"]) == 0
    removed = json.loads(capsys.readouterr().out)
    assert {item["project"] for item in removed["worktrees"]} == {
        str(project), str(peer), str(new)
    }
    assert all(item["status"] == "missing" for item in removed["worktrees"])
    assert all(not (root / skill_path).is_symlink() for root in (project, peer, new))
    assert hook.read_bytes() == original_hook


@pytest.mark.parametrize("conflict", ["unmanaged", "modified", "tracked", "symlink"])
def test_conflict_in_one_worktree_preserves_every_other_target(
    repository, tmp_path, conflict
):
    project, peer, source = repository
    target = _target(peer)
    if conflict == "modified":
        registry = peer / ".loopx" / "registry.json"
        registry.parent.mkdir()
        registry.write_text("{}\n")
        install_project_skill(peer, "example", source_root=source, execute=True)
        (target / "SKILL.md").write_text("user edit\n")
    elif conflict == "symlink":
        target.parent.mkdir(parents=True)
        foreign = tmp_path / "foreign"
        foreign.mkdir()
        target.symlink_to(foreign, target_is_directory=True)
    else:
        target.mkdir(parents=True)
        (target / "SKILL.md").write_text("user file\n")
        if conflict == "tracked":
            _git(peer, "add", ".agents")
    status = _manage(project, source, "status")
    assert {item["project"]: item["status"] for item in status["worktrees"]} == {
        str(project): "missing",
        str(peer): "blocked",
    }
    with pytest.raises(ValueError):
        _manage(project, source, execute=True)
    assert not _target(project).exists()
    assert not (project / ".git" / "loopx" / "project-skills" / ".agents").exists()
    assert target.exists()


def test_shared_edits_block_upgrade_and_removal(repository):
    project, peer, source = repository
    _manage(project, source, execute=True)
    (_target(peer) / "SKILL.md").write_text("shared local edit\n")
    assert _manage(project, source, "status")["status"] == "locally_modified"
    for operation in ("install", "uninstall"):
        with pytest.raises(ValueError, match="locally modified shared"):
            _manage(project, source, operation, execute=True)
    assert (_target(project) / "SKILL.md").read_text() == "shared local edit\n"


def test_local_commands_do_not_replace_or_remove_shared_links(repository):
    project, peer, source = repository
    _manage(project, source, execute=True)
    for action in (install_project_skill, uninstall_project_skill):
        with pytest.raises(ValueError, match="--all-worktrees"):
            action(project, "example", source_root=source, execute=True)
    assert _target(peer).is_symlink()


def test_failed_projection_rolls_back_shared_upgrade_and_local_adoption(
    repository, monkeypatch
):
    project, peer, source = repository
    install_project_skill(project, "example", source_root=source, execute=True)
    original = (_target(project) / "SKILL.md").read_bytes()
    real_link = worktrees._link

    def fail_peer(item, *args):
        if Path(item["project"]) == peer:
            raise OSError("synthetic publication failure")
        real_link(item, *args)

    monkeypatch.setattr(worktrees, "_link", fail_peer)
    with pytest.raises(OSError, match="synthetic"):
        _manage(project, source, execute=True)
    assert not _target(project).is_symlink()
    assert (_target(project) / "SKILL.md").read_bytes() == original
    assert not _target(peer).exists()
    assert not (
        project / ".git" / "loopx" / "project-skills" / ".agents" / "skills" / "example"
    ).exists()


def test_concurrent_installs_are_serialized(repository):
    project, peer, source = repository
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(lambda root: _manage(root, source, execute=True), (project, peer))
        )
    assert all(result["status"] == "current" for result in results)
    assert sum(result["changed"] for result in results) == 1
    assert _target(project).resolve() == _target(peer).resolve()


def test_separate_clone_does_not_inherit_shared_skills(repository, tmp_path):
    project, peer, source = repository
    _manage(project, source, execute=True)
    clone = tmp_path / "separate clone"
    _git(tmp_path, "clone", str(project), str(clone))
    assert not _target(clone).exists()
    assert not worktrees.sync_repository_skills(clone, execute=True)["changed"]


def test_shared_upgrade_failure_restores_original_content(repository, monkeypatch):
    project, peer, source = repository
    _manage(project, source, execute=True)
    original = (_target(project) / "SKILL.md").read_bytes()
    (source / "SKILL.md").write_text("Version two\n")

    def fail_link(item, *args):
        raise OSError("synthetic upgrade failure")

    monkeypatch.setattr(worktrees, "_link", fail_link)
    with pytest.raises(OSError, match="synthetic upgrade"):
        _manage(project, source, execute=True)
    assert (_target(project) / "SKILL.md").read_bytes() == original
    assert (_target(peer) / "SKILL.md").read_bytes() == original


def test_cli_preserves_edit_saved_after_worktree_preflight(repository, monkeypatch, capsys):
    project, _, _ = repository
    common = [
        "--project", str(project), "--skill", "loopx-change-quality",
        "--format", "json", "--execute",
    ]
    assert main(["project-skill", "install", *common]) == 0
    capsys.readouterr()
    target = project / ".agents/skills/loopx-change-quality"
    real_link = worktrees._link

    def save_before_adoption(item, *args):
        if Path(item["target"]) == target:
            (target / "SKILL.md").write_text("saved after preflight\n")
        real_link(item, *args)

    monkeypatch.setattr(worktrees, "_link", save_before_adoption)
    result = main(["project-skill", "install", *common, "--all-worktrees"])
    assert not target.is_symlink()
    assert (target / "SKILL.md").read_text() == "saved after preflight\n"
    assert result == 2
    assert json.loads(capsys.readouterr().out)["status"] == "blocked"


def test_failed_publication_preserves_new_files_at_untouched_worktree(repository, monkeypatch):
    project, peer, source = repository
    real_link = worktrees._link

    def fail_after_peer_save(item, *args):
        if Path(item["project"]) == peer:
            target = _target(peer)
            target.mkdir(parents=True)
            (target / "SKILL.md").write_text("created during install\n")
            raise OSError("synthetic publication failure")
        real_link(item, *args)

    monkeypatch.setattr(worktrees, "_link", fail_after_peer_save)
    with pytest.raises(OSError, match="synthetic"):
        _manage(project, source, execute=True)
    assert not _target(project).is_symlink()
    assert (_target(peer) / "SKILL.md").read_text() == "created during install\n"


def test_rollback_preserves_a_replacement_of_its_published_link(repository, monkeypatch):
    project, peer, source = repository
    real_link = worktrees._link

    def replace_link_then_fail(item, *args):
        if Path(item["project"]) == peer:
            target = _target(project)
            target.unlink()
            target.mkdir()
            (target / "SKILL.md").write_text("replacement during install\n")
            raise OSError("synthetic publication failure")
        real_link(item, *args)

    monkeypatch.setattr(worktrees, "_link", replace_link_then_fail)
    with pytest.raises(OSError, match="synthetic"):
        _manage(project, source, execute=True)
    assert (_target(project) / "SKILL.md").read_text() == "replacement during install\n"


def test_edit_to_detached_copy_is_detected_before_cleanup(repository, monkeypatch):
    project, peer, source = repository
    install_project_skill(project, "example", source_root=source, execute=True)
    target = _target(project)
    real_publish = worktrees._SkillChange.publish

    with (target / "SKILL.md").open("r+") as editor:
        def save_detached(change, *args):
            real_publish(change, *args)
            if change.target == target:
                editor.seek(0)
                editor.write("saved through the open editor\n")
                editor.truncate()
                editor.flush()

        monkeypatch.setattr(worktrees._SkillChange, "publish", save_detached)
        with pytest.raises(ValueError, match="locally modified"):
            _manage(project, source, execute=True)
    assert not target.is_symlink()
    assert (target / "SKILL.md").read_text() == "saved through the open editor\n"
    assert not _target(peer).is_symlink()


def test_cli_retains_save_while_second_worktree_is_in_final_validation(
    repository, monkeypatch, capsys
):
    project, peer, _ = repository
    peer_registry = peer / ".loopx" / "registry.json"
    peer_registry.parent.mkdir()
    peer_registry.write_text("{}\n")
    args = ["--skill", "loopx-change-quality", "--format", "json"]
    for root in (project, peer):
        assert main(["project-skill", "install", *args, "--project", str(root), "--execute"]) == 0
    capsys.readouterr()
    skill = Path(".agents/skills/loopx-change-quality")
    original_save = "saved after the first worktree passed final validation\n"
    validate_previous = worktrees._SkillChange.validate_previous
    validations = []

    with (project / skill / "SKILL.md").open("r+") as editor:
        def save_during_second_validation(change):
            validations.append(change.target)
            if change.target == peer / skill and validations.count(peer / skill) == 2:
                assert validations.count(project / skill) == 2
                editor.seek(0)
                editor.write(original_save)
                editor.truncate()
                editor.flush()
            validate_previous(change)

        monkeypatch.setattr(worktrees._SkillChange, "validate_previous", save_during_second_validation)
        common = [*args, "--project", str(project), "--all-worktrees"]
        assert main(["project-skill", "install", *common, "--execute"]) == 0
        result = json.loads(capsys.readouterr().out)
        assert result["status"] == "current"

    assert (project / skill).is_symlink() and (peer / skill).is_symlink()
    retained = {copy["target"]: Path(copy["path"]) for copy in result["recovery_copies"]}
    assert set(retained) == {str(project / skill), str(peer / skill)}
    assert not retained[str(project / skill)].is_relative_to((project / skill).parent)
    assert (retained[str(project / skill)] / "SKILL.md").read_text() == original_save
    assert (retained[str(peer / skill)] / "SKILL.md").read_bytes() == (
        peer / skill / "SKILL.md"
    ).read_bytes()
    assert main(["project-skill", "status", *common]) == 0
    assert json.loads(capsys.readouterr().out)["recovery_copies"] == result["recovery_copies"]


def test_failed_upgrade_preserves_edited_publication_and_previous_shared_copy(
    repository, monkeypatch
):
    project, peer, source = repository
    _manage(project, source, execute=True)
    shared = _target(project).resolve()
    original = (shared / "SKILL.md").read_bytes()
    (source / "SKILL.md").write_text("new release\n")

    def save_and_fail(item, *args):
        (_target(peer) / "SKILL.md").write_text("user edit to the new release\n")
        raise OSError("synthetic publication failure")

    monkeypatch.setattr(worktrees, "_link", save_and_fail)
    with pytest.raises(ValueError, match="preserved skill recovery data"):
        _manage(project, source, execute=True)
    assert (_target(project) / "SKILL.md").read_text() == "user edit to the new release\n"
    status = _manage(project, source, "status")
    previous = next(
        Path(copy["path"]) for copy in status["recovery_copies"]
        if copy["target"] == str(shared)
    )
    assert (previous / "SKILL.md").read_bytes() == original


def test_multiple_host_surfaces_share_separate_verified_copies(repository):
    project, peer, source = repository
    result = _manage(project, source, execute=True, surfaces=("codex", "claude-code"))
    assert result["status"] == "current"
    for root in (".agents", ".claude"):
        main_skill = project / root / "skills/example"
        peer_skill = peer / root / "skills/example"
        assert main_skill.resolve() == peer_skill.resolve()
        assert (main_skill / "SKILL.md").read_bytes() == (
            source / "SKILL.md"
        ).read_bytes()


def test_shared_storage_cannot_escape_git_common_directory(repository, tmp_path):
    project, peer, source = repository
    foreign = tmp_path / "foreign storage"
    foreign.mkdir()
    (project / ".git" / "loopx").symlink_to(foreign, target_is_directory=True)
    with pytest.raises(ValueError, match="boundary"):
        _manage(project, source, execute=True)
    assert not _target(project).exists() and not _target(peer).exists()
    assert not list(foreign.iterdir())
