from __future__ import annotations

from datetime import datetime, timezone
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from loopx import __version__
from loopx.doctor import (
    REQUIRED_INSTALLED_SKILL_PHRASES,
    build_install_freshness,
    current_script_invocation_path,
    installed_skill_summary,
    python_distribution_install,
)
from loopx.doctor_git import git_revision_relation, trusted_release_ref_for_root
from loopx.skill_install_readback import PACKAGED_HOST_SKILL_IDS


class _FakeDistributionFile:
    def __init__(self, module_path: Path) -> None:
        self._module_path = module_path

    def as_posix(self) -> str:
        return "loopx/doctor.py"

    def locate(self) -> Path:
        return self._module_path


class _FakeDistribution:
    version = "0.4.8"

    def __init__(self, module_path: Path, root: Path) -> None:
        self.files = [_FakeDistributionFile(module_path)]
        self._root = root

    def read_text(self, name: str) -> str:
        assert name == "INSTALLER"
        return "pip"

    def locate_file(self, name: str) -> Path:
        if not name:
            return self._root
        item = self.files[0]
        assert name == item.as_posix()
        return item.locate()


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def _commit(root: Path, text: str) -> str:
    (root / "fixture.txt").write_text(text, encoding="utf-8")
    _git(root, "add", "fixture.txt")
    _git(root, "commit", "-m", text)
    return _git(root, "rev-parse", "HEAD")


def _write_required_skills(root: Path) -> None:
    for skill_name in PACKAGED_HOST_SKILL_IDS:
        phrases = REQUIRED_INSTALLED_SKILL_PHRASES.get(skill_name, ())
        skill_path = root / skill_name / "SKILL.md"
        skill_path.parent.mkdir(parents=True, exist_ok=True)
        skill_path.write_text("\n".join(phrases) + f"\n# {skill_name}\n", encoding="utf-8")


def _freshness(
    tmp_path: Path,
    *,
    installed_commit: str,
    comparison_commit: str,
    revision_relation: str,
    freshness_commit: str | None = None,
    freshness_relation: str | None = None,
    source_ref: str | None = None,
) -> dict[str, object]:
    return build_install_freshness(
        command_path=tmp_path / "loopx",
        release_root=tmp_path / "releases" / "20260713T030000Z",
        repo_root=tmp_path,
        skills={"loopx-project": {"exists": True, "required_phrases": True}},
        release_manifest={
            "available": True,
            "manifest": {
                "package": {"version": __version__},
                "source": {
                    "git_commit": installed_commit,
                    "ref": source_ref,
                },
            },
        },
        comparison_source={
            "label": "loopx-canary",
            "root": str(tmp_path),
            "git_commit": comparison_commit,
            "revision_relation": revision_relation,
        },
        freshness_source=(
            {
                "label": "loopx/loopx@main",
                "root": str(tmp_path),
                "git_commit": freshness_commit,
                "git_ref": "origin/main",
                "revision_relation": freshness_relation,
            }
            if freshness_commit
            else None
        ),
        now=datetime(2026, 7, 13, 4, tzinfo=timezone.utc),
    )


def test_older_canary_does_not_stale_newer_default_release(tmp_path: Path) -> None:
    _git(tmp_path, "init")
    _git(tmp_path, "config", "user.email", "loopx@example.invalid")
    _git(tmp_path, "config", "user.name", "LoopX Test")
    older = _commit(tmp_path, "older")
    newer = _commit(tmp_path, "newer")

    relation = git_revision_relation(
        tmp_path,
        installed_commit=newer,
        comparison_commit=older,
    )
    freshness = _freshness(
        tmp_path,
        installed_commit=newer,
        comparison_commit=older,
        revision_relation=relation,
        freshness_commit=newer,
        freshness_relation="same",
    )

    assert relation == "installed_ahead"
    assert freshness["status"] == "fresh"
    assert freshness["requires_upgrade"] is False
    assert freshness["manifest_source_matches_comparison"] is False
    assert freshness["manifest_source_comparison_relation"] == "installed_ahead"


def test_newer_canary_does_not_stale_current_default_release(tmp_path: Path) -> None:
    _git(tmp_path, "init")
    _git(tmp_path, "config", "user.email", "loopx@example.invalid")
    _git(tmp_path, "config", "user.name", "LoopX Test")
    older = _commit(tmp_path, "older")
    newer = _commit(tmp_path, "newer")

    relation = git_revision_relation(
        tmp_path,
        installed_commit=older,
        comparison_commit=newer,
    )
    freshness = _freshness(
        tmp_path,
        installed_commit=older,
        comparison_commit=newer,
        revision_relation=relation,
        freshness_commit=older,
        freshness_relation="same",
    )

    assert relation == "installed_behind"
    assert freshness["status"] == "fresh"
    assert freshness["requires_upgrade"] is False
    assert freshness["manifest_source_comparison_relation"] == "installed_behind"
    assert freshness["manifest_source_freshness_relation"] == "same"


def test_trusted_main_ref_stales_older_default_release(tmp_path: Path) -> None:
    _git(tmp_path, "init")
    _git(tmp_path, "config", "user.email", "loopx@example.invalid")
    _git(tmp_path, "config", "user.name", "LoopX Test")
    older = _commit(tmp_path, "older")
    newer = _commit(tmp_path, "newer")

    freshness = _freshness(
        tmp_path,
        installed_commit=older,
        comparison_commit=newer,
        revision_relation="diverged",
        freshness_commit=newer,
        freshness_relation="installed_behind",
    )

    assert freshness["status"] == "stale"
    assert freshness["requires_upgrade"] is True
    assert "is behind loopx/loopx@main" in str(freshness["reason"])


def test_main_channel_upgrade_command_preserves_source_ref(tmp_path: Path) -> None:
    current = "a" * 40
    freshness = _freshness(
        tmp_path,
        installed_commit=current,
        comparison_commit=current,
        revision_relation="same",
        freshness_commit=current,
        freshness_relation="same",
        source_ref="main",
    )

    command = str(freshness["no_clone_upgrade_command"])
    if os.name == "nt":
        assert "pwsh -NoLogo -NoProfile -File" in command
        assert "install-windows.ps1" in command
    else:
        assert (
            "curl -fsSL https://loopx-project.github.io/loopx/install.sh "
            "| env LOOPX_REF=main bash"
        ) in command
    assert freshness["upgrade_command"] == command


def test_stable_channel_upgrade_command_keeps_public_default(tmp_path: Path) -> None:
    current = "a" * 40
    freshness = _freshness(
        tmp_path,
        installed_commit=current,
        comparison_commit=current,
        revision_relation="same",
        freshness_commit=current,
        freshness_relation="same",
        source_ref="stable",
    )

    command = str(freshness["no_clone_upgrade_command"])
    assert "LOOPX_REF=" not in command
    if os.name == "nt":
        assert "install-windows.ps1" in command
    else:
        assert "loopx-project.github.io/loopx/install.sh | bash" in command
    assert freshness["upgrade_command"] == command


def test_unknown_canary_relation_does_not_stale_current_default_release(
    tmp_path: Path,
) -> None:
    current = "a" * 40
    freshness = _freshness(
        tmp_path,
        installed_commit=current,
        comparison_commit="b" * 40,
        revision_relation="unknown",
        freshness_commit=current,
        freshness_relation="same",
    )

    assert freshness["status"] == "fresh"
    assert freshness["requires_upgrade"] is False
    assert freshness["manifest_source_comparison_relation"] == "unknown"
    assert freshness["manifest_source_freshness_relation"] == "same"


def test_other_agent_freshness_does_not_require_codex_skill_directory(
    tmp_path: Path,
) -> None:
    freshness = build_install_freshness(
        command_path=tmp_path / "loopx",
        release_root=None,
        repo_root=tmp_path,
        skills={
            "loopx-project": {
                "exists": False,
                "required_phrases": False,
            }
        },
        require_installed_skills=False,
        doctor_agent_type="other-agent",
    )

    assert freshness["status"] == "live_checkout"
    assert freshness["requires_upgrade"] is False
    assert freshness["installed_skills_required"] is False
    assert freshness["doctor_after_upgrade"] == "loopx doctor --agent-type other-agent"
    expected_suffix = (
        "loopx doctor --agent-type 'other-agent'"
        if os.name == "nt"
        else "loopx doctor --agent-type other-agent"
    )
    assert str(freshness["upgrade_command"]).endswith(expected_suffix)


def test_external_agents_skill_root_is_accepted_without_copying(tmp_path: Path) -> None:
    codex_skills = tmp_path / ".codex" / "skills"
    agents_skills = tmp_path / ".agents" / "skills"
    _write_required_skills(agents_skills)

    skills = installed_skill_summary((codex_skills, agents_skills))
    freshness = build_install_freshness(
        command_path=tmp_path / "loopx",
        release_root=None,
        repo_root=tmp_path,
        skills=skills,
    )

    assert all(skill["exists"] for skill in skills.values())
    assert all(skill["required_phrases"] for skill in skills.values())
    assert all(skill["managed_externally"] for skill in skills.values())
    assert all(skill["route_count"] == 1 for skill in skills.values())
    assert freshness["status"] == "live_checkout"
    assert freshness["externally_managed_skills"] is True
    expected_skip = "-SkipSkills" if os.name == "nt" else "LOOPX_INSTALL_SKILL=0"
    assert expected_skip in str(freshness["upgrade_command"])
    assert expected_skip in str(freshness["contributor_upgrade_command"])


def test_duplicate_skill_routes_fail_closed(tmp_path: Path) -> None:
    codex_skills = tmp_path / ".codex" / "skills"
    agents_skills = tmp_path / ".agents" / "skills"
    _write_required_skills(codex_skills)
    _write_required_skills(agents_skills)

    skills = installed_skill_summary((codex_skills, agents_skills))
    freshness = build_install_freshness(
        command_path=tmp_path / "loopx",
        release_root=None,
        repo_root=tmp_path,
        skills=skills,
    )

    assert all(skill["route_conflict"] for skill in skills.values())
    assert all(skill["route_count"] == 2 for skill in skills.values())
    assert all(not skill["required_phrases"] for skill in skills.values())
    assert freshness["status"] == "repair_recommended"
    assert freshness["externally_managed_skills"] is False


def _installed_distribution(*, installer):
    return {
        "available": True,
        "kind": "python_distribution",
        "version": "0.4.8",
        "installer": installer,
    }


def test_python_distribution_uses_pip_native_upgrade_path(tmp_path: Path) -> None:
    freshness = build_install_freshness(
        command_path=tmp_path / "loopx",
        release_root=None,
        repo_root=tmp_path,
        skills={
            "loopx-project": {
                "exists": True,
                "required_phrases": True,
            }
        },
        python_distribution=_installed_distribution(installer="pip"),
    )

    assert freshness["status"] == "python_distribution"
    assert freshness["requires_upgrade"] is False
    assert freshness["install_kind"] == "python_distribution"
    assert freshness["python_distribution_version"] == "0.4.8"
    assert "-m pip install --upgrade loopx" in str(freshness["upgrade_command"])
    assert "loopx workflow-skills --install" in str(freshness["upgrade_command"])
    if os.name == "nt":
        assert "install-windows.ps1" in str(freshness["no_clone_upgrade_command"])
    else:
        assert "loopx-project.github.io" in str(freshness["no_clone_upgrade_command"])


def test_pipx_distribution_preserves_the_pipx_owner(tmp_path: Path) -> None:
    freshness = build_install_freshness(
        command_path=tmp_path / "loopx",
        release_root=None,
        repo_root=tmp_path,
        skills={
            "loopx-project": {
                "exists": True,
                "required_phrases": True,
            }
        },
        python_distribution={
            "available": True,
            "kind": "python_distribution",
            "version": "0.4.8",
            "installer": "pipx",
            "installer_environment": "loopx-preview",
        },
    )

    assert freshness["python_distribution_installer"] == "pipx"
    assert freshness["python_distribution_installer_environment"] == "loopx-preview"
    assert freshness["upgrade_command"].startswith("pipx upgrade loopx-preview\n")
    assert "python -m pip" not in freshness["upgrade_command"]


@pytest.mark.parametrize("installer", ["pip", "pipx"])
@pytest.mark.parametrize("matched_release", [False, True, None],
                         ids=["standalone", "version-constrained", "unqualified"])
def test_core_upgrade_guidance_follows_installed_dependencies(
    tmp_path: Path, installer: str, matched_release: bool | None,
) -> None:
    freshness = build_install_freshness(
        command_path=tmp_path / "loopx",
        release_root=None,
        repo_root=tmp_path,
        skills={},
        python_distribution={
            "available": True,
            "kind": "python_distribution",
            "version": "2.4.1",
            "installer": installer,
            "distribution_name": "loopx-core",
            **({"requires_matched_release": matched_release} if matched_release is not None else {}),
        },
    )

    assert freshness["python_distribution_installer"] == installer
    if matched_release is True:
        assert freshness["upgrade_command"] is None
        assert "separate environment" in freshness["upgrade_guidance"]
        assert "doctor --installation-only --deep" in freshness["upgrade_guidance"]
        assert "Keep the current environment for rollback." in freshness["upgrade_guidance"]
    elif matched_release is False:
        command = freshness["upgrade_command"]
        assert command.endswith("loopx-core\nloopx doctor")
        assert "upgrade_guidance" not in freshness
    else:
        assert freshness["upgrade_command"] is None


def test_unknown_distribution_installer_has_no_guessed_upgrade_command(tmp_path: Path) -> None:
    freshness = build_install_freshness(
        command_path=tmp_path / "loopx",
        release_root=None,
        repo_root=tmp_path,
        skills={"loopx-project": {"exists": True, "required_phrases": True}},
        python_distribution=_installed_distribution(installer="custom-manager"),
    )

    assert freshness["python_distribution_installer"] == "custom-manager"
    assert freshness["upgrade_command"] is None


def test_python_distribution_detects_pipx_metadata_owner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    venv = tmp_path / "venvs" / "loopx-preview"
    module_path = venv / "lib" / "python" / "site-packages" / "loopx" / "doctor.py"
    module_path.parent.mkdir(parents=True)
    module_path.write_text("# fixture\n", encoding="utf-8")
    (venv / "pipx_metadata.json").write_text(
        '{"pipx_metadata_version":"0.12","environment":"loopx-preview"}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "loopx.doctor.distribution",
        lambda _name: _FakeDistribution(module_path, module_path.parents[2]),
    )
    monkeypatch.setattr("loopx.doctor.sys.prefix", str(venv))

    installed = python_distribution_install(module_path)

    assert installed["available"] is True
    assert installed["installer"] == "pipx"
    assert installed["installer_environment"] == "loopx-preview"


def test_python_distribution_ignores_archive_manifest_version(tmp_path: Path) -> None:
    freshness = build_install_freshness(
        command_path=tmp_path / "bin" / "loopx",
        release_root=tmp_path / "releases" / "20260713T030000Z",
        repo_root=tmp_path,
        skills={"loopx-project": {"exists": True, "required_phrases": True}},
        release_manifest={
            "available": True,
            "manifest": {
                "package": {"version": "0.4.7"},
                "source": {"git_commit": "a" * 40},
            },
        },
        freshness_source={
            "label": "loopx/loopx@main",
            "git_commit": "b" * 40,
            "revision_relation": "installed_behind",
        },
        python_distribution=_installed_distribution(installer="pip"),
        now=datetime(2026, 7, 13, 4, tzinfo=timezone.utc),
    )

    assert freshness["status"] == "python_distribution"
    assert freshness["requires_upgrade"] is False
    assert freshness["manifest_package_version_matches_runtime"] is False


@pytest.mark.parametrize("filename", ["loopx", "loopx.exe"])
def test_current_python_console_script_is_recognized(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    filename: str,
) -> None:
    console_script = tmp_path / "venv" / "bin" / filename
    console_script.parent.mkdir(parents=True)
    console_script.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr("loopx.doctor.sys.argv", [str(console_script), "doctor"])

    assert current_script_invocation_path() == console_script.resolve()


@pytest.mark.parametrize("matching_path", [True, False])
def test_windows_console_script_uses_the_original_executable_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, matching_path: bool,
) -> None:
    console_script = tmp_path / "loopx.exe"
    console_script.touch()
    other_script = tmp_path / "other" / console_script.name
    other_script.parent.mkdir()
    other_script.touch()
    original = console_script if matching_path else other_script
    monkeypatch.setattr("loopx.doctor.os", SimpleNamespace(name="nt"))
    monkeypatch.setattr("loopx.doctor.sys.argv", [str(console_script.with_suffix("")), "doctor"])
    monkeypatch.setattr("loopx.doctor.sys.orig_argv", ["python.exe", str(original), "doctor"])

    assert current_script_invocation_path() == (console_script.resolve() if matching_path else None)


def test_python_distribution_missing_skills_recommends_repair(tmp_path: Path) -> None:
    freshness = build_install_freshness(
        command_path=tmp_path / "loopx",
        release_root=None,
        repo_root=tmp_path,
        skills={
            "loopx-project": {
                "exists": False,
                "required_phrases": False,
            }
        },
        python_distribution=_installed_distribution(installer="pip"),
    )

    assert freshness["status"] == "repair_recommended"
    assert freshness["requires_upgrade"] is True
    assert "loopx workflow-skills --install" in str(freshness["upgrade_command"])


def test_trusted_release_ref_matches_manifest_repository(tmp_path: Path) -> None:
    _git(tmp_path, "init")
    _git(tmp_path, "config", "user.email", "loopx@example.invalid")
    _git(tmp_path, "config", "user.name", "LoopX Test")
    commit = _commit(tmp_path, "main")
    _git(tmp_path, "remote", "add", "origin", "git@github.com:loopx/loopx.git")
    _git(tmp_path, "update-ref", "refs/remotes/origin/main", commit)

    trusted = trusted_release_ref_for_root(
        tmp_path,
        repository="loopx/loopx",
        ref="main",
    )

    assert trusted is not None
    assert trusted["git_commit"] == commit
    assert trusted["git_ref"] == "origin/main"
    assert (
        trusted_release_ref_for_root(
            tmp_path,
            repository="someone-else/loopx",
            ref="main",
        )
        is None
    )


@pytest.mark.parametrize(
    ("remote_url", "github_host"),
    [
        ("https://github.com/example/project.git", True),
        ("http://github.com/example/project", True),
        ("git://github.com/example/project.git", True),
        ("ssh://git@github.com:22/example/project.git", True),
        ("git+ssh://git@github.com/example/project.git", True),
        ("ssh+git://git@github.com/example/project.git", True),
        ("git@github.com:example/project.git", True),
        ("github.com:example/project", True),
        ("https://GITHUB.COM/example/project.git", True),
        ("https://notgithub.com/example/project.git", False),
        ("git@notgithub.com:example/project.git", False),
        ("https://example.invalid/github.com/example/project.git", False),
        ("https://github.com.example.invalid/github.com/example/project.git", False),
        ("https://github.com@example.invalid/github.com/example/project.git", False),
        ("file:///tmp/github.com/example/project.git", False),
        ("https://github.com/other/project?next=github.com/example/project.git", False),
        ("https://github.com/other/project#github.com/example/project.git", False),
        pytest.param("https://git\thub.com/example/project.git", False, id="embedded-tab"),
        pytest.param("https://github.com:invalid/example/project.git", False, id="invalid-port"),
        pytest.param("https://github.com:65536/example/project.git", False, id="out-of-range-port"),
    ],
)
def test_only_exact_github_remote_hosts_supply_install_freshness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    remote_url: str, github_host: bool,
) -> None:
    # A hook or outer checkout must not select the synthetic repository's index.
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE"):
        monkeypatch.delenv(key, raising=False)
    _git(tmp_path, "init")
    _git(tmp_path, "config", "user.email", "loopx@example.invalid")
    _git(tmp_path, "config", "user.name", "LoopX Test")
    installed = _commit(tmp_path, "installed")
    latest = _commit(tmp_path, "latest")
    _git(tmp_path, "remote", "add", "origin", remote_url)
    _git(tmp_path, "update-ref", "refs/remotes/origin/main", latest)

    trusted = trusted_release_ref_for_root(
        tmp_path, repository="example/project", ref="main",
    )
    if github_host:
        assert trusted is not None
        assert trusted["git_commit"] == latest
        assert trusted["label"] == "example/project@main"
    else:
        assert trusted is None

    relation = git_revision_relation(
        tmp_path, installed_commit=installed, comparison_commit=latest,
    )
    freshness = _freshness(
        tmp_path, installed_commit=installed, comparison_commit=latest,
        revision_relation=relation,
        freshness_commit=trusted["git_commit"] if trusted else None,
        freshness_relation=relation if trusted else None,
    )
    assert freshness["status"] == ("stale" if github_host else "fresh")
    assert freshness["requires_upgrade"] is github_host
    assert freshness["freshness_source_git_commit"] == (latest if github_host else None)
