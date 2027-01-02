#!/usr/bin/env python3
"""Verify the Codex CLI no-clone first-run release route."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
from examples.legacy_dashboard_paths import legacy_dashboard_relpath  # noqa: E402

DOC = REPO_ROOT / "docs" / "product" / "runtimes" / "codex-cli" / "codex-cli-no-clone-release-verification.md"
FIRST_RUN_DOC = REPO_ROOT / "docs" / "product" / "runtimes" / "codex-cli" / "codex-cli-first-run-rehearsal.md"
PRODUCT_README = (
    REPO_ROOT / "docs" / "product" / "runtimes" / "codex-cli" / "README.md"
)
GOAL_ID = "public-no-clone-release-goal"
AGENT_ID = "codex-side-bypass"
FIRST_RUN_COMMANDS = (
    "codex-cli-bootstrap-message",
)


def normalize(text: str) -> str:
    return " ".join(text.split())


def package_version(root: Path) -> str:
    match = re.search(
        r'^__version__\s*=\s*"([^"]+)"$',
        (root / "loopx" / "__init__.py").read_text(encoding="utf-8"),
        re.MULTILINE,
    )
    if not match:
        raise AssertionError(f"missing LoopX version in {root}")
    return match.group(1)


def run(
    command: list[str],
    *,
    env: dict[str, str],
    cwd: Path,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        check=True,
        env=env,
        cwd=cwd,
        text=True,
        capture_output=True,
    )


def add_tree(tar: tarfile.TarFile, root: Path, name: str) -> None:
    # Prune before descent. A parent of the checkout may itself be named dist.
    def add_children(directory: Path) -> None:
        for child in sorted(directory.iterdir()):
            if child.name in {".git", "__pycache__", "node_modules", "dist"}:
                continue
            tar.add(child, arcname=f"loopx-main/{child.relative_to(root).as_posix()}", recursive=False)
            if not child.is_symlink() and child.is_dir():
                add_children(child)

    path = root / name
    if not path.is_symlink() and path.is_dir():
        add_children(path)
    else:
        tar.add(path, arcname=f"loopx-main/{name}", recursive=False)


def assert_docs() -> None:
    doc = DOC.read_text(encoding="utf-8")
    first_run = FIRST_RUN_DOC.read_text(encoding="utf-8")
    product_readme = PRODUCT_README.read_text(encoding="utf-8")
    normalized = normalize(doc)

    must_have = (
        "Codex CLI No-Clone Release Verification",
        "scripts/install-from-github.sh",
        "codex-cli-bootstrap-message",
        "Current archive route: **qualified as the recovery fallback, with one boundary**.",
        "network access to GitHub archive endpoints",
        "same-TUI automation is not the default path",
        "python3 examples/release/codex-cli-no-clone-release-verification-smoke.py",
        "no raw Codex transcript or session material",
        "no Codex execution as part of the verifier",
    )
    for phrase in must_have:
        assert phrase in normalized, phrase

    for command in FIRST_RUN_COMMANDS:
        assert command in doc, command
    assert "codex-cli-no-clone-release-verification.md" in first_run, first_run
    assert "codex-cli-no-clone-release-verification.md" in product_readme, product_readme


def assert_installed_release(
    *,
    installed: Path,
    release_dir: Path,
    env: dict[str, str],
    fresh_repo: Path,
    codex_called_marker: Path,
) -> None:
    runtime_env = {
        **env,
        "PATH": f"{installed.parent}:{env.get('PATH', '')}",
    }
    doctor = run([str(installed), "doctor"], env=runtime_env, cwd=fresh_repo)
    assert "ok: `True`" in doctor.stdout, doctor.stdout
    doctor_payload = json.loads(
        run(
            [str(installed), "--format", "json", "doctor"],
            env=runtime_env,
            cwd=fresh_repo,
        ).stdout
    )
    expected_version = package_version(REPO_ROOT)
    assert package_version(release_dir) == expected_version
    manifest_package = doctor_payload["release_manifest"]["manifest"]["package"]
    assert manifest_package["version"] == expected_version, manifest_package
    assert manifest_package["version_tag"] == f"v{expected_version}", manifest_package
    assert doctor_payload["install_freshness"]["manifest_package_version_matches_runtime"] is True, doctor_payload

    help_text = run([str(installed), "--help"], env=runtime_env, cwd=fresh_repo).stdout
    assert "loopx commands" in help_text, help_text
    commands_text = run([str(installed), "commands"], env=runtime_env, cwd=fresh_repo).stdout
    for command in FIRST_RUN_COMMANDS:
        assert command in commands_text, commands_text

    assert (release_dir / "docs" / "product" / "runtimes" / "codex-cli" / "codex-cli-first-run-rehearsal.md").exists()
    assert (release_dir / "docs" / "product" / "runtimes" / "codex-cli" / "codex-cli-no-clone-release-verification.md").exists()

    message = run(
        [
            str(installed),
            "codex-cli-bootstrap-message",
            "--project",
            str(fresh_repo),
            "--goal-id",
            GOAL_ID,
            "--agent-id",
            AGENT_ID,
            "--message-only",
        ],
        env=runtime_env,
        cwd=fresh_repo,
    ).stdout
    normalized_message = normalize(message)
    assert message.startswith("Install and connect LoopX for this repo"), message
    assert not message.startswith("/goal "), message
    assert "setup/bootstrap instruction" in normalized_message, message
    assert "/goal <loader task_body>" in normalized_message, message
    assert "loopx doctor" in normalized_message, message
    if os.name == "nt":
        assert "| bash" not in normalized_message, message
        assert (
            "install-windows.ps1" in normalized_message
            or "-m pip install --upgrade loopx" in normalized_message
        ), message
    else:
        assert "python3 -m pip install --upgrade loopx" in normalized_message, message
        assert "workflow-skills --install" in normalized_message, message
    assert "Codex CLI TUI" in normalized_message, message
    assert "quota should-run" in normalized_message, message
    assert "settlement_plan.ordered_steps" in normalized_message, message
    assert "raw Codex transcripts" in normalized_message, message

    assert not codex_called_marker.exists(), codex_called_marker


def main() -> None:
    assert_docs()

    install_script = REPO_ROOT / "scripts" / "install-from-github.sh"
    subprocess.run(["bash", "-n", str(install_script)], check=True)

    with tempfile.TemporaryDirectory(prefix="loopx-no-clone-release-") as td:
        tmp = Path(td)
        archive = tmp / "loopx.tar.gz"
        home = tmp / "home"
        fake_bin = tmp / "fake-bin"
        fresh_repo = tmp / "public-fresh-project"
        stale_checkout = tmp / "stale-loopx-checkout"
        releases_dir = home / ".local" / "share" / "loopx" / "releases"
        codex_called_marker = tmp / "codex-called"
        home.mkdir()
        fake_bin.mkdir()
        fresh_repo.mkdir()
        (fresh_repo / "README.md").write_text("# Public fresh project\n", encoding="utf-8")
        shutil.copytree(
            REPO_ROOT / "loopx", stale_checkout / "loopx",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        stale_init = stale_checkout / "loopx" / "__init__.py"
        stale_init.write_text(
            re.sub(
                r'^__version__\s*=\s*"[^"]+"$',
                '__version__ = "9.9.9"',
                stale_init.read_text(encoding="utf-8"),
                flags=re.MULTILINE,
            ),
            encoding="utf-8",
        )

        assert package_version(stale_checkout) != package_version(REPO_ROOT)
        fake_codex = fake_bin / "codex"
        fake_codex.write_text(
            "#!/usr/bin/env bash\n"
            "echo called > \"${CODEX_CALLED_MARKER:?}\"\n"
            "exit 77\n",
            encoding="utf-8",
        )
        fake_codex.chmod(0o755)

        with tarfile.open(archive, "w:gz", compresslevel=1) as tar:
            for name in (
                "loopx",
                "packages/loopx-lark/src",
                "scripts",
                "skills",
                "docs",
                "examples",
                legacy_dashboard_relpath(REPO_ROOT),
                "package.json",
                "package-lock.json",
                "README.md",
                "pyproject.toml",
                "LICENSE",
            ):
                add_tree(tar, REPO_ROOT, name)

        # Install every supported host under the fixture, including slash commands.
        env = {
            key: value for key, value in os.environ.items()
            if key in {"PATH", "SHELL", "TMPDIR", "TEMP", "TMP", "LANG", "LC_ALL", "LC_CTYPE",
                       "npm_config_cache", "NPM_CONFIG_CACHE"}
        }
        if not env.get("npm_config_cache") and not env.get("NPM_CONFIG_CACHE"):
            host_npm_cache = Path.home() / ".npm"
            if host_npm_cache.is_dir():
                env["npm_config_cache"] = str(host_npm_cache)
        env.update(
            {
                "HOME": str(home),
                "LOOPX_USAGE_PING": "0",
                "OPENCODE_CONFIG_DIR": str(home / ".config" / "opencode"),
                "LOOPX_REGISTRY": str(home / ".loopx" / "registry.global.json"),
                "LOOPX_RUNTIME_ROOT": str(home / ".loopx"),
                "CODEX_HOME": str(home / ".codex"),
                "LOOPX_BIN_DIR": str(home / ".local" / "bin"),
                "LOOPX_RELEASES_DIR": str(releases_dir),
                "LOOPX_SHELL_PROFILE": str(home / ".profile"),
                "LOOPX_ARCHIVE_URL": f"file://{archive}",
                "LOOPX_INSTALL_DESKTOP_APP": "0",
                "LOOPX_INSTALL_CANARY": "0",
                "LOOPX_INSTALL_WORKBENCH": "0",
                "LOOPX_PYTHON": sys.executable,
                "CODEX_CALLED_MARKER": str(codex_called_marker),
                "PATH": f"{fake_bin}:{env.get('PATH', '')}",
            }
        )
        install = run(["bash", str(install_script)], env=env, cwd=stale_checkout)
        assert "loopx installed locally" in install.stdout, install.stdout
        assert "canary executable: skipped" in install.stdout, install.stdout

        installed = home / ".local" / "bin" / "loopx"
        assert installed.exists(), installed
        release_dirs = [path for path in releases_dir.iterdir() if path.is_dir()]
        assert len(release_dirs) == 1, release_dirs

        assert_installed_release(
            installed=installed,
            release_dir=release_dirs[0],
            env=env,
            fresh_repo=fresh_repo,
            codex_called_marker=codex_called_marker,
        )

    print("codex-cli-no-clone-release-verification-smoke ok")


if __name__ == "__main__":
    main()
