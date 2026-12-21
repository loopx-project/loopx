#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path, PurePosixPath


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from examples.legacy_dashboard_paths import legacy_dashboard_relpath  # noqa: E402
from loopx.hosts.oar_distribution import BUNDLE_MANIFEST, OAR_DIRECTORY, prepared_oar_bundle  # noqa: E402
from loopx.presentation.chat_bundle import source_inputs, validate_bundle  # noqa: E402


def add_tree(tar: tarfile.TarFile, root: Path, name: str) -> None:
    relative = PurePosixPath(name)
    if ".git" in relative.parts or "__pycache__" in relative.parts:
        return
    # Skip generated Chat before stat reads a directory a build can replace.
    if relative.parts[:3] == ("loopx", "web", "chat"):
        return
    path = root / name
    tar.add(path, arcname=f"loopx-main/{name}", recursive=False)
    if not path.is_symlink() and path.is_dir():
        for child in sorted(path.iterdir()):
            add_tree(tar, root, child.relative_to(root).as_posix())


def main() -> None:
    script = REPO_ROOT / "scripts" / "install-from-github.sh"
    subprocess.run(["bash", "-n", str(script)], check=True)

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        archive = tmp / "loopx.tar.gz"
        home = tmp / "home"
        fake_bin = tmp / "fake-bin"
        unexpected_python_marker = tmp / "unexpected-python3"
        home.mkdir()
        fake_bin.mkdir()
        fake_python = fake_bin / "python3"
        fake_python.write_text(
            "#!/usr/bin/env bash\n"
            f"touch {unexpected_python_marker!s}\n"
            "exit 86\n",
            encoding="utf-8",
        )
        fake_python.chmod(0o755)

        with (
            prepared_oar_bundle(REPO_ROOT) as oar_bundle,
            tarfile.open(archive, "w:gz") as tar,
        ):
            for name in (
                "loopx",
                "packages/loopx-lark/src",
                "scripts",
                "skills",
                "docs",
                "man",
                "examples",
                "README.md",
                "pyproject.toml",
                "package.json",
                "package-lock.json",
                "LICENSE",
            ):
                add_tree(tar, REPO_ROOT, name)
            # The source archive builds Chat from the same inputs as a checkout.
            legacy_dashboard_prefix = f"{legacy_dashboard_relpath(REPO_ROOT)}/"
            for name in source_inputs(REPO_ROOT):
                if name.startswith(legacy_dashboard_prefix):
                    add_tree(tar, REPO_ROOT, name)
            if oar_bundle is not None and oar_bundle != REPO_ROOT / OAR_DIRECTORY:
                for name in (BUNDLE_MANIFEST, "node_modules"):
                    tar.add(oar_bundle / name, arcname=(Path("loopx-main") / OAR_DIRECTORY / name).as_posix())

        env = os.environ.copy()
        env.update(
            {
                "HOME": str(home),
                "CODEX_HOME": str(home / ".codex"),
                "LOOPX_BIN_DIR": str(home / ".local" / "bin"),
                "LOOPX_RELEASES_DIR": str(home / ".local" / "share" / "loopx" / "releases"),
                "LOOPX_SHELL_PROFILE": str(home / ".profile"),
                "LOOPX_ARCHIVE_URL": f"file://{archive}",
                "LOOPX_INSTALL_DESKTOP_APP": "0",
                "LOOPX_INSTALL_CANARY": "0",
                "LOOPX_PREBUILT_RUNTIME": "0",
                "LOOPX_PYTHON": sys.executable,
                "PATH": f"{fake_bin}:{env.get('PATH', '')}",
            }
        )
        subprocess.run(["bash", str(script)], check=True, env=env, cwd=tmp)
        assert not unexpected_python_marker.exists(), unexpected_python_marker

        installed = home / ".local" / "bin" / "loopx"
        assert installed.exists(), installed
        assert (home / ".local" / "share" / "man" / "man1" / "loopx.1.gz").is_file()
        assert not (home / ".local" / "bin" / "goal-harness").exists()
        doctor = subprocess.run(
            [str(installed), "doctor"],
            check=True,
            env={**env, "PATH": f"{home / '.local' / 'bin'}:{env.get('PATH', '')}"},
            text=True,
            capture_output=True,
        )
        assert "ok: `True`" in doctor.stdout, doctor.stdout
        assert "## Install Freshness" in doctor.stdout, doctor.stdout
        assert "release_manifest_available: `True`" in doctor.stdout, doctor.stdout
        assert "loopx-project.github.io/loopx/install.sh" in doctor.stdout, doctor.stdout
        doctor_json = subprocess.run(
            [str(installed), "--format", "json", "doctor"],
            check=True,
            env={**env, "PATH": f"{home / '.local' / 'bin'}:{env.get('PATH', '')}"},
            text=True,
            capture_output=True,
        )
        doctor_payload = json.loads(doctor_json.stdout)
        release_root = Path(doctor_payload["package"]["release_root"])
        validate_bundle(release_root / "loopx" / "web" / "chat", source_root=REPO_ROOT)
        # Exercise the shipped provider through the installed CLI outside the checkout.
        lark = subprocess.run(
            [str(installed), "--runtime-root", str(tmp / "isolated-runtime"), "--format", "json",
             "extension", "install", "--bundled", "loopx-lark", "--execute"],
            env=env, cwd=tmp, check=True, capture_output=True, text=True,
        )
        assert json.loads(lark.stdout)["doctor"]["verified"] is True
        manifest_path = release_root / "release.json"
        assert manifest_path.is_file(), manifest_path
        manifest = doctor_payload["release_manifest"]["manifest"]
        assert manifest["source"]["promotion_mode"] == "trusted_github_archive", manifest
        assert manifest["schema_version"] == "loopx_release_manifest_v0", manifest
        assert manifest["source"]["kind"] == "github_archive", manifest
        assert manifest["source"]["repo"] == "loopx-project/loopx", manifest
        assert manifest["source"]["ref"] == "stable", manifest
        assert manifest["source"]["archive_url"] == f"file://{archive}", manifest
        assert manifest["source"]["archive_sha256"], manifest
        assert manifest["skills"]["digest"], manifest

        for skill in (
            "loopx-project",
            "loopx-pr-program",
            "loopx-pr-review",
            "loopx-doc-registry",
            "loopx-benchmark",
            "loopx-self-repair",
        ):
            assert (home / ".codex" / "skills" / skill / "SKILL.md").exists(), skill
        assert not (
            home / ".codex" / "skills" / "loopx-change-quality"
        ).exists()

        assert not (home / ".local" / "bin" / "loopx-canary").exists()
        assert not (home / ".local" / "bin" / "goal-harness-canary").exists()
        # Retire this disposable installed runtime before its HOME is removed;
        # an idle server can otherwise publish an exit-time cache during rmtree.
        subprocess.run([sys.executable, "-c",
            "from loopx.control_plane.effect_runtime import restart_effect_runtime; "
            "restart_effect_runtime(wait_for_exit=True)"],
            env={**env, "PYTHONPATH": str(release_root)}, cwd=release_root,
            check=True, timeout=15, stdout=subprocess.DEVNULL)


if __name__ == "__main__":
    main()
