"""Regression tests for local installer staging, runtime-root forwarding, and the source entrypoint."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


REPO_ROOT = Path(__file__).resolve().parents[1]
INSTALL_SCRIPT = REPO_ROOT / "scripts" / "install-local.sh"


def _clean_install_env(home: Path) -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"LOOPX_REGISTRY", "LOOPX_RUNTIME_ROOT", "LOOPX_RELEASE_ROOT"}
    }
    codex_home = home / ".codex"
    env.update(
        {
            "HOME": str(home),
            "CODEX_HOME": str(codex_home),
            "OPENCODE_CONFIG_DIR": str(home / ".config" / "opencode"),
            "LOOPX_BIN_DIR": str(home / ".local" / "bin"),
            "LOOPX_RELEASES_DIR": str(home / ".local" / "share" / "loopx" / "releases"),
            "LOOPX_MAN_ROOT": str(home / ".local" / "share" / "man"),
            "LOOPX_SHELL_PROFILE": str(home / ".zshrc"),
            "LOOPX_PYTHON": sys.executable,
            "LOOPX_USAGE_PING": "0",
            "LOOPX_INSTALL_DESKTOP_APP": "0",
            "LOOPX_INSTALL_WORKBENCH": "0",
            "LOOPX_INSTALL_GUARD_HELD": "0",
            "SHELL": "/bin/zsh",
        }
    )
    return env


@pytest.mark.parametrize(
    "shell",
    [
        pytest.param(["bash"], id="normal"),
        pytest.param(
            ["/bin/bash", "-c", 'ulimit -f 0; exec "$@"', "bash", "/bin/bash"],
            id="no-file-writes",
            marks=pytest.mark.skipif(
                sys.platform != "darwin",
                reason="macOS system Bash 3.2 writes here-documents to files",
            ),
        ),
    ],
)
def test_install_local_help_documents_runtime_root(shell: list[str]) -> None:
    result = subprocess.run(
        [*shell, str(INSTALL_SCRIPT), "--help"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert "LOOPX_RUNTIME_ROOT=/path" in result.stdout, result.stdout


@pytest.mark.parametrize(
    ("runtime_root_env", "expected_prefix"),
    [
        (None, []),
        ("", []),
        (" /tmp/my loopx root ", ["--runtime-root", " /tmp/my loopx root "]),
    ],
)
def test_run_loopx_cli_forwards_literal_runtime_root_only_when_non_empty(
    tmp_path: Path,
    runtime_root_env: str | None,
    expected_prefix: list[str],
) -> None:
    script = INSTALL_SCRIPT.read_text(encoding="utf-8")
    function = script.split("run_loopx_cli() {", 1)[1].split("\n}\n", 1)[0]
    recorder = tmp_path / "record-argv"
    recorder.write_text(
        f"#!{sys.executable}\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\n",
        encoding="utf-8",
    )
    recorder.chmod(0o755)

    env = {k: v for k, v in os.environ.items() if k != "LOOPX_RUNTIME_ROOT"}
    if runtime_root_env is not None:
        env["LOOPX_RUNTIME_ROOT"] = runtime_root_env

    result = subprocess.run(
        [
            "bash",
            "-c",
            "set -euo pipefail\nrun_loopx_cli() {"
            + function
            + '\n}\nrun_loopx_cli "$1" --format json authority-archive upgrade --all-known --execute',
            "runtime-root-test",
            str(recorder),
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [
        *expected_prefix,
        "--format",
        "json",
        "authority-archive",
        "upgrade",
        "--all-known",
        "--execute",
    ]


@pytest.mark.skipif(os.name == "nt", reason="requires POSIX symlink semantics")
def test_copy_apps_preserves_raw_top_level_symlink_targets(tmp_path: Path) -> None:
    script = INSTALL_SCRIPT.read_text(encoding="utf-8")
    function = script.split("copy_apps() {", 1)[1].split("\n}\n", 1)[0]
    source = tmp_path / "apps"
    source.mkdir()
    (source / "payload").write_text("content", encoding="utf-8")
    os.symlink("./payload", source / "relative")
    os.symlink("payload/", source / "dangling")
    destination = tmp_path / "staged-apps"

    subprocess.run(
        [
            "bash",
            "-c",
            "set -euo pipefail\ncopy_apps() {" + function + '\n}\ncopy_apps "$1" "$2"',
            "copy-apps-test",
            str(source),
            str(destination),
        ],
        env={**os.environ, "LOOPX_PYTHON": sys.executable},
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
    )

    assert os.readlink(destination / "relative") == "./payload"
    assert os.readlink(destination / "dangling") == "payload/"
    assert not (destination / "dangling").exists()


def test_install_local_dual_default_registries_conflict_and_runtime_root_override(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    current_root = home / ".loopx"
    legacy_root = home / ".codex" / "loopx"
    current_root.mkdir(parents=True)
    legacy_root.mkdir(parents=True)
    (current_root / "registry.global.json").write_text('{"goals": []}\n', encoding="utf-8")
    (legacy_root / "registry.global.json").write_text('{"goals": []}\n', encoding="utf-8")
    empty_cwd = tmp_path / "clean-cwd"
    empty_cwd.mkdir()

    base_env = _clean_install_env(home)
    bin_dir = Path(base_env["LOOPX_BIN_DIR"])

    # With LOOPX_RUNTIME_ROOT explicitly set, authority-archive upgrade and extension doctor succeed.
    succeeded = subprocess.run(
        [str(INSTALL_SCRIPT)],
        cwd=empty_cwd,
        env={
            **base_env,
            "LOOPX_RUNTIME_ROOT": str(current_root),
            "LOOPX_PROMOTE_DEFAULT": "1",
            "LOOPX_INSTALL_CANARY": "0",
            "LOOPX_INSTALL_SKILL": "1",
            "LOOPX_INSTALL_SLASH_COMMANDS": "0",
            "LOOPX_INSTALL_REVALIDATE_EXTENSIONS": "1",
            "LOOPX_RELEASE_ID": "dual-conflict-pass",
        },
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert succeeded.returncode == 0, f"stdout:\n{succeeded.stdout}\nstderr:\n{succeeded.stderr}"
    assert "loopx installed locally" in succeeded.stdout, succeeded.stdout
    assert (bin_dir / "loopx").is_symlink()
    active_target = (bin_dir / "loopx").resolve()
    assert active_target.parents[1].name == "dual-conflict-pass"
    assert "failed post-install doctor revalidation" not in succeeded.stderr, succeeded.stderr

    # Without LOOPX_RUNTIME_ROOT, dual default registries must still fail closed before activation
    # and keep the active release unchanged.
    failed = subprocess.run(
        [str(INSTALL_SCRIPT)],
        cwd=empty_cwd,
        env={
            **base_env,
            "LOOPX_PROMOTE_DEFAULT": "1",
            "LOOPX_INSTALL_CANARY": "0",
            "LOOPX_INSTALL_SKILL": "0",
            "LOOPX_INSTALL_SLASH_COMMANDS": "0",
            "LOOPX_RELEASE_ID": "dual-conflict-fail",
        },
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert failed.returncode != 0, failed.stdout
    combined_failure = failed.stdout + "\n" + failed.stderr
    assert "Both default LoopX registries exist" in combined_failure, combined_failure
    assert (bin_dir / "loopx").resolve() == active_target

    # Canary-only doctor path also fails closed without LOOPX_RUNTIME_ROOT and succeeds with it.
    # Run from the staged release copy so @botiverse/oar is present in fresh git worktrees too.
    release_installer = active_target.parents[1] / "scripts" / "install-local.sh"
    canary_failed = subprocess.run(
        [str(release_installer)],
        cwd=empty_cwd,
        env={
            **base_env,
            "LOOPX_PROMOTE_DEFAULT": "0",
            "LOOPX_INSTALL_CANARY": "1",
        },
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert canary_failed.returncode != 0, canary_failed.stdout

    canary_succeeded = subprocess.run(
        [str(release_installer)],
        cwd=empty_cwd,
        env={
            **base_env,
            "LOOPX_RUNTIME_ROOT": str(current_root),
            "LOOPX_PROMOTE_DEFAULT": "0",
            "LOOPX_INSTALL_CANARY": "1",
        },
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert canary_succeeded.returncode == 0, (
        f"stdout:\n{canary_succeeded.stdout}\nstderr:\n{canary_succeeded.stderr}"
    )
    assert "loopx checkout installed as canary only" in canary_succeeded.stdout, canary_succeeded.stdout


def _stage_offline_installer_checkout(tmp_path: Path) -> Path:
    checkout = tmp_path / "offline-checkout"
    checkout.mkdir()
    for name in (
        "skills",
        "docs",
        "man",
        "examples",
        ".github",
        "README.md",
        "LICENSE",
        "NOTICE",
        "LICENSE-MIT",
        "pyproject.toml",
        "setup.py",
        "MANIFEST.in",
    ):
        source = REPO_ROOT / name
        if source.exists():
            (checkout / name).symlink_to(source)
    # Candidate doctor verifies that the launcher and package belong to the
    # same self-contained release. Symlinks into the real checkout hide it.
    ignore_cache = shutil.ignore_patterns("__pycache__", "*.pyc")
    shutil.copytree(REPO_ROOT / "loopx", checkout / "loopx", ignore=ignore_cache)
    shutil.copytree(REPO_ROOT / "scripts", checkout / "scripts", ignore=ignore_cache)
    lark = Path("packages/loopx-lark/src")
    shutil.copytree(REPO_ROOT / lark, checkout / lark)
    (checkout / "apps").mkdir()
    for name in ("loopx/hosts/oar_distribution.py", "scripts/chat_bundle.py"):
        (checkout / name).write_text("import sys\nsys.exit(0)\n", encoding="utf-8")
    return checkout / "scripts" / "install-local.sh"


@pytest.mark.skipif(os.name == "nt", reason="POSIX snapshot installer")
def test_managed_provider_missing_from_upgrade_keeps_current_default(tmp_path: Path) -> None:
    import venv

    home = tmp_path / "owner"
    env = _clean_install_env(home)
    prefix = home / ".local/share/loopx/providers/native-accounts/current"
    venv.EnvBuilder(symlinks=True).create(prefix)
    (prefix / "bin/loopx-native-account-provider").touch()
    previous = home / "current/scripts/loopx"
    previous.parent.mkdir(parents=True)
    previous.touch()
    active = Path(env["LOOPX_BIN_DIR"]) / "loopx"
    active.parent.mkdir(parents=True)
    active.symlink_to(previous)
    installer = _stage_offline_installer_checkout(tmp_path)
    failed = subprocess.run(
        ["bash", str(installer)], env={**env, "LOOPX_PROMOTE_DEFAULT": "1",
            "LOOPX_PYTHON": str(prefix / "bin/python")}, text=True, capture_output=True, timeout=60,
    )
    assert failed.returncode != 0 and "missing native provider inputs" in failed.stderr
    assert active.resolve() == previous
    assert list(prefix.parent.iterdir()) == [prefix]


def test_install_local_installs_antigravity_skills_by_default_and_respects_explicit_skills_dir(
    tmp_path: Path,
) -> None:
    from loopx.skill_install_readback import (
        REQUIRED_HOST_SKILL_IDS,
        inspect_skill_install_readback,
    )
    from loopx.slash_command_install import inspect_skill_facades

    installer = _stage_offline_installer_checkout(tmp_path)
    home = tmp_path / "home"
    empty_cwd = tmp_path / "clean-cwd"
    empty_cwd.mkdir()
    base_env = _clean_install_env(home)
    base_env.pop("AGY_HOME", None)
    base_env.pop("ANTIGRAVITY_HOME", None)

    result = subprocess.run(
        ["bash", str(installer)],
        cwd=empty_cwd,
        env={
            **base_env,
            "LOOPX_PREBUILT_RUNTIME": "1",
            "LOOPX_RUNTIME_ROOT": str(home / ".loopx"),
            "LOOPX_PROMOTE_DEFAULT": "1",
            "LOOPX_INSTALL_CANARY": "0",
            "LOOPX_INSTALL_SKILL": "1",
            "LOOPX_INSTALL_SLASH_COMMANDS": "1",
            "LOOPX_INSTALL_REVALIDATE_EXTENSIONS": "0",
            "LOOPX_RELEASE_ID": "antigravity-default-skills",
        },
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    release = Path(base_env["LOOPX_RELEASES_DIR"]) / "antigravity-default-skills"
    card = Path("packages/loopx-lark/src/card-templates.ts")
    assert (release / card).read_bytes() == (REPO_ROOT / card).read_bytes()
    vendor_dir = REPO_ROOT / "packages/loopx-lark/src/vendor/agent-lark-ui"
    assert (release / "packages/loopx-lark/src/vendor/agent-lark-ui/index.mjs").is_file()
    for asset in vendor_dir.iterdir():
        if asset.is_file():
            assert (release / asset.relative_to(REPO_ROOT)).read_bytes() == asset.read_bytes()
    agy_skills = home / ".gemini" / "config" / "skills"
    assert (agy_skills / "loopx" / "SKILL.md").is_file()
    assert (agy_skills / "loopx-project" / "SKILL.md").is_file()
    assert (agy_skills / "loopx-global-summary" / "SKILL.md").is_file()
    assert not (home / ".gemini" / "config" / "mcp_config.json").exists()
    assert not (home / ".gemini" / "config" / "hooks.json").exists()
    assert f"- antigravity skills: {agy_skills}" in result.stdout, result.stdout
    assert f"antigravity skills: {agy_skills}" in result.stdout, result.stdout

    readback = inspect_skill_install_readback(
        skills_dir=agy_skills,
        required_skill_ids=REQUIRED_HOST_SKILL_IDS,
    )
    assert readback["ready"] is True, readback
    assert readback["integrity_ok"] is True, readback
    assert readback["digest_mismatches"] == []
    facades = inspect_skill_facades(agy_skills, host_surface="antigravity-app")
    assert facades["loopx"]["readback_status"] == "ready", facades["loopx"]

    # Explicit LOOPX_SKILLS_DIR with slash commands skipped keeps workflow writes scoped.
    scoped_home = tmp_path / "scoped-home"
    scoped_skills = tmp_path / "custom-skills"
    scoped_env = _clean_install_env(scoped_home)
    scoped_env.pop("AGY_HOME", None)
    scoped_env.pop("ANTIGRAVITY_HOME", None)
    scoped = subprocess.run(
        ["bash", str(installer)],
        cwd=empty_cwd,
        env={
            **scoped_env,
            "LOOPX_PREBUILT_RUNTIME": "1",
            "LOOPX_RUNTIME_ROOT": str(scoped_home / ".loopx"),
            "LOOPX_PROMOTE_DEFAULT": "1",
            "LOOPX_INSTALL_CANARY": "0",
            "LOOPX_INSTALL_SKILL": "1",
            "LOOPX_SKILLS_DIR": str(scoped_skills),
            "LOOPX_INSTALL_SLASH_COMMANDS": "0",
            "LOOPX_INSTALL_REVALIDATE_EXTENSIONS": "0",
            "LOOPX_RELEASE_ID": "antigravity-scoped-skills",
        },
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert scoped.returncode == 0, f"stdout:\n{scoped.stdout}\nstderr:\n{scoped.stderr}"
    assert (scoped_skills / "loopx" / "SKILL.md").is_file()
    assert not (scoped_home / ".gemini" / "config" / "skills").exists()


def test_install_local_preserves_unmanaged_antigravity_workflow(tmp_path: Path) -> None:
    installer = _stage_offline_installer_checkout(tmp_path)
    home = tmp_path / "home"
    cwd = tmp_path / "clean-cwd"
    cwd.mkdir()
    skills = home / ".gemini" / "config" / "skills"
    custom = skills / "loopx-project"
    custom.mkdir(parents=True)
    entry = custom / "SKILL.md"
    attachment = custom / "notes.txt"
    entry.write_text("# Project skill written by the user\n", encoding="utf-8")
    attachment.write_text("Keep this attachment.\n", encoding="utf-8")
    env = _clean_install_env(home)
    env.pop("AGY_HOME", None)
    env.pop("ANTIGRAVITY_HOME", None)
    result = subprocess.run(
        ["bash", str(installer)],
        cwd=cwd,
        env={
            **env,
            "LOOPX_PREBUILT_RUNTIME": "1",
            "LOOPX_RUNTIME_ROOT": str(home / ".loopx"),
            "LOOPX_PROMOTE_DEFAULT": "1",
            "LOOPX_INSTALL_CANARY": "0",
            "LOOPX_INSTALL_REVALIDATE_EXTENSIONS": "0",
            "LOOPX_RELEASE_ID": "antigravity-skill-conflict",
        },
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert entry.read_text(encoding="utf-8") == "# Project skill written by the user\n"
    assert attachment.read_text(encoding="utf-8") == "Keep this attachment.\n"
    assert "existing Antigravity workflow directories were preserved (loopx-project)" in result.stdout
    assert not (skills / ".loopx-skill-install.json").exists()
    assert (skills / "loopx-global-summary" / "SKILL.md").is_file()
