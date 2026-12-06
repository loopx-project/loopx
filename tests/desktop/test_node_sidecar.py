"""Unit and contract tests for Desktop bundled Node 24 sidecar staging."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import stat
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import ModuleType

from loopx.control_plane.runtime.node_probe import (
    MINIMUM_NODE_VERSION_TEXT,
    is_supported_node_version,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPO_ROOT / "scripts" / "desktop_node_sidecar.py"
DESKTOP_DIR = REPO_ROOT / "apps" / "desktop" / "loopx-control-plane"


def _load_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("desktop_node_sidecar", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    import sys

    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


sidecar = _load_module()


def _build_tar_archive(
    archive_path: Path,
    mode: str,
    member_path: str,
    payload: bytes,
    *,
    as_symlink: bool = False,
) -> str:
    with tarfile.open(archive_path, mode) as tf:
        info = tarfile.TarInfo(member_path)
        if as_symlink:
            info.type = tarfile.SYMTYPE
            info.linkname = "/bin/sh"
            tf.addfile(info)
        else:
            info.size = len(payload)
            info.mode = 0o755
            tf.addfile(info, io.BytesIO(payload))
    return hashlib.sha256(archive_path.read_bytes()).hexdigest()


def _build_zip_archive(
    archive_path: Path,
    member_path: str,
    payload: bytes,
    *,
    as_symlink: bool = False,
) -> str:
    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        info = zipfile.ZipInfo(member_path)
        if as_symlink:
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(info, "/bin/sh")
        else:
            info.external_attr = (stat.S_IFREG | 0o755) << 16
            zf.writestr(info, payload)
    return hashlib.sha256(archive_path.read_bytes()).hexdigest()


class NodeSidecarManifestTests(unittest.TestCase):
    def test_pinned_version_satisfies_unified_node24_floor(self) -> None:
        self.assertTrue(
            is_supported_node_version(sidecar.BUNDLED_NODE_VERSION),
            f"Bundled Node {sidecar.BUNDLED_NODE_VERSION} must satisfy >= {MINIMUM_NODE_VERSION_TEXT}",
        )

    def test_all_six_platform_targets_have_pinned_sha256_digests(self) -> None:
        expected_targets = {
            "aarch64-apple-darwin",
            "x86_64-apple-darwin",
            "x86_64-unknown-linux-gnu",
            "aarch64-unknown-linux-gnu",
            "x86_64-pc-windows-msvc",
            "aarch64-pc-windows-msvc",
        }
        self.assertEqual(set(sidecar.NODE_SIDECAR_TARGETS.keys()), expected_targets)
        for triple, spec in sidecar.NODE_SIDECAR_TARGETS.items():
            self.assertEqual(spec.target_triple, triple)
            self.assertEqual(len(spec.archive_sha256), 64)
            self.assertTrue(all(ch in "0123456789abcdef" for ch in spec.archive_sha256))
            self.assertTrue(spec.archive_url.startswith("https://nodejs.org/dist/v"))
            if spec.is_windows:
                self.assertTrue(spec.staged_filename.endswith(".exe"))
                self.assertTrue(spec.archive_name.endswith(".zip"))
            else:
                self.assertFalse(spec.staged_filename.endswith(".exe"))

    def test_host_target_detection_and_env_overrides(self) -> None:
        matrix = [
            ("Darwin", "arm64", "aarch64-apple-darwin"),
            ("Darwin", "x86_64", "x86_64-apple-darwin"),
            ("Linux", "x86_64", "x86_64-unknown-linux-gnu"),
            ("Linux", "aarch64", "aarch64-unknown-linux-gnu"),
            ("Windows", "AMD64", "x86_64-pc-windows-msvc"),
            ("Windows", "ARM64", "aarch64-pc-windows-msvc"),
        ]
        for system, machine, expected in matrix:
            with self.subTest(system=system, machine=machine):
                self.assertEqual(
                    sidecar.detect_host_target(system=system, machine=machine, env={}),
                    expected,
                )

        self.assertEqual(
            sidecar.detect_host_target(
                system="Darwin",
                machine="arm64",
                env={"TAURI_ENV_TARGET_TRIPLE": "x86_64-apple-darwin"},
            ),
            "x86_64-apple-darwin",
        )
        with self.assertRaises(sidecar.SidecarStagingError):
            sidecar.detect_host_target(system="FreeBSD", machine="x86_64", env={})
        with self.assertRaises(sidecar.SidecarStagingError):
            sidecar.detect_host_target(
                system="Linux",
                machine="x86_64",
                env={"TAURI_ENV_TARGET_TRIPLE": "riscv64-unknown-linux-gnu"},
            )


class NodeSidecarStagingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_stages_and_verifies_tar_gz_tar_xz_and_zip_targets(self) -> None:
        fixtures = [
            (
                "aarch64-apple-darwin",
                f"node-v{sidecar.BUNDLED_NODE_VERSION}-darwin-arm64.tar.gz",
                f"node-v{sidecar.BUNDLED_NODE_VERSION}-darwin-arm64/bin/node",
                False,
                "tar.gz",
            ),
            (
                "x86_64-unknown-linux-gnu",
                f"node-v{sidecar.BUNDLED_NODE_VERSION}-linux-x64.tar.xz",
                f"node-v{sidecar.BUNDLED_NODE_VERSION}-linux-x64/bin/node",
                False,
                "tar.xz",
            ),
            (
                "x86_64-pc-windows-msvc",
                f"node-v{sidecar.BUNDLED_NODE_VERSION}-win-x64.zip",
                f"node-v{sidecar.BUNDLED_NODE_VERSION}-win-x64/node.exe",
                True,
                "zip",
            ),
        ]
        for triple, archive_name, member_path, is_windows, fmt in fixtures:
            with self.subTest(triple=triple):
                payload = f"synthetic-node-binary-{triple}\n".encode()
                archive_path = self.root / archive_name
                if fmt == "tar.gz":
                    digest = _build_tar_archive(archive_path, "w:gz", member_path, payload)
                elif fmt == "tar.xz":
                    digest = _build_tar_archive(archive_path, "w:xz", member_path, payload)
                else:
                    digest = _build_zip_archive(archive_path, member_path, payload)

                target_map = {
                    triple: sidecar.NodeSidecarTarget(
                        target_triple=triple,
                        archive_name=archive_name,
                        archive_sha256=digest,
                        member_relpath=member_path,
                        is_windows=is_windows,
                    )
                }
                staged = sidecar.stage_sidecar(
                    self.root,
                    target_triple=triple,
                    archive_override=archive_path,
                    skip_exec_verify=True,
                    targets=target_map,
                )
                expected_name = f"loopx-node-{triple}{'.exe' if is_windows else ''}"
                self.assertEqual(staged.name, expected_name)
                self.assertEqual(staged.read_bytes(), payload)
                if not is_windows and os.name != "nt":
                    self.assertNotEqual(staged.stat().st_mode & 0o111, 0)

                manifest_path = staged.parent / f"loopx-node-{triple}.json"
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                self.assertEqual(manifest["schema_version"], sidecar.MANIFEST_SCHEMA_VERSION)
                self.assertEqual(manifest["node_version"], sidecar.BUNDLED_NODE_VERSION)
                self.assertEqual(manifest["minimum_node_version"], MINIMUM_NODE_VERSION_TEXT)
                self.assertEqual(manifest["archive_sha256"], digest)
                self.assertEqual(
                    manifest["binary_sha256"],
                    hashlib.sha256(payload).hexdigest(),
                )

                # Verify-only mode passes for clean staged artifacts.
                verified = sidecar.stage_sidecar(
                    self.root,
                    target_triple=triple,
                    verify_only=True,
                    skip_exec_verify=True,
                    targets=target_map,
                )
                self.assertEqual(verified, staged)

                # Idempotent re-run does not re-read the archive once staged.
                archive_path.unlink()
                reused = sidecar.stage_sidecar(
                    self.root,
                    target_triple=triple,
                    archive_override=archive_path,
                    skip_exec_verify=True,
                    targets=target_map,
                )
                self.assertEqual(reused, staged)

                # Tampering with staged binary fails verify-only immediately.
                staged.write_bytes(b"tampered")
                with self.assertRaises(sidecar.SidecarStagingError):
                    sidecar.stage_sidecar(
                        self.root,
                        target_triple=triple,
                        verify_only=True,
                        skip_exec_verify=True,
                        targets=target_map,
                    )

    def test_rejects_checksum_mismatch_and_non_https_download(self) -> None:
        archive_path = self.root / f"node-v{sidecar.BUNDLED_NODE_VERSION}-linux-x64.tar.xz"
        _build_tar_archive(
            archive_path,
            "w:xz",
            f"node-v{sidecar.BUNDLED_NODE_VERSION}-linux-x64/bin/node",
            b"tampered-bytes",
        )
        with self.assertRaisesRegex(sidecar.SidecarStagingError, "SHA-256 mismatch"):
            sidecar.stage_sidecar(
                self.root,
                target_triple="x86_64-unknown-linux-gnu",
                archive_override=archive_path,
                skip_exec_verify=True,
            )

        with self.assertRaisesRegex(sidecar.SidecarStagingError, "non-HTTPS"):
            sidecar._validate_https_url("http://nodejs.org/dist/v24.23.0/node.tar.xz")

    def test_rejects_symlink_entries_in_tar_and_zip(self) -> None:
        tar_path = self.root / "symlink.tar.gz"
        tar_member = f"node-v{sidecar.BUNDLED_NODE_VERSION}-darwin-arm64/bin/node"
        tar_sha = _build_tar_archive(tar_path, "w:gz", tar_member, b"", as_symlink=True)
        tar_targets = {
            "aarch64-apple-darwin": sidecar.NodeSidecarTarget(
                target_triple="aarch64-apple-darwin",
                archive_name="symlink.tar.gz",
                archive_sha256=tar_sha,
                member_relpath=tar_member,
                is_windows=False,
            )
        }
        with self.assertRaisesRegex(sidecar.SidecarStagingError, "not a regular file"):
            sidecar.stage_sidecar(
                self.root,
                target_triple="aarch64-apple-darwin",
                archive_override=tar_path,
                skip_exec_verify=True,
                targets=tar_targets,
            )

        zip_path = self.root / "symlink.zip"
        zip_member = f"node-v{sidecar.BUNDLED_NODE_VERSION}-win-x64/node.exe"
        zip_sha = _build_zip_archive(zip_path, zip_member, b"", as_symlink=True)
        zip_targets = {
            "x86_64-pc-windows-msvc": sidecar.NodeSidecarTarget(
                target_triple="x86_64-pc-windows-msvc",
                archive_name="symlink.zip",
                archive_sha256=zip_sha,
                member_relpath=zip_member,
                is_windows=True,
            )
        }
        with self.assertRaisesRegex(sidecar.SidecarStagingError, "not a regular file"):
            sidecar.stage_sidecar(
                self.root,
                target_triple="x86_64-pc-windows-msvc",
                archive_override=zip_path,
                skip_exec_verify=True,
                targets=zip_targets,
            )

    @unittest.skipIf(os.name == "nt", "POSIX shell stub version probe")
    def test_native_version_verification_accepts_pinned_and_rejects_mismatch(self) -> None:
        good = self.root / "good-node"
        good.write_text(f"#!/bin/sh\nprintf 'v{sidecar.BUNDLED_NODE_VERSION}\\n'\n", encoding="utf-8")
        good.chmod(0o755)
        self.assertEqual(
            sidecar.verify_staged_binary_version(good),
            f"v{sidecar.BUNDLED_NODE_VERSION}",
        )

        old = self.root / "old-node"
        old.write_text("#!/bin/sh\nprintf 'v22.22.3\\n'\n", encoding="utf-8")
        old.chmod(0o755)
        with self.assertRaisesRegex(sidecar.SidecarStagingError, "expected"):
            sidecar.verify_staged_binary_version(old)


class DesktopBundlingContractTests(unittest.TestCase):
    def test_tauri_config_entitlements_package_scripts_and_workflows_align(self) -> None:
        tauri_conf = json.loads((DESKTOP_DIR / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
        self.assertIn(f"binaries/{sidecar.SIDECAR_NAME}", tauri_conf["bundle"].get("externalBin", []))
        self.assertEqual(tauri_conf["bundle"]["macOS"].get("entitlements"), "Entitlements.plist")

        entitlements = (DESKTOP_DIR / "src-tauri" / "Entitlements.plist").read_text(encoding="utf-8")
        self.assertIn("com.apple.security.cs.allow-jit", entitlements)
        self.assertIn("com.apple.security.cs.allow-unsigned-executable-memory", entitlements)

        pkg = json.loads((DESKTOP_DIR / "package.json").read_text(encoding="utf-8"))
        self.assertIn("scripts/desktop_node_sidecar.py", pkg["scripts"]["stage:node"])
        self.assertIn("scripts/desktop_node_sidecar.py", pkg["scripts"]["prebuild"])

        services_rs = (DESKTOP_DIR / "src-tauri" / "src" / "services.rs").read_text(encoding="utf-8")
        self.assertIn(f'"{sidecar.SIDECAR_NAME}"', services_rs)
        self.assertIn(f'"{sidecar.SIDECAR_NAME}.exe"', services_rs)

        updater_yml = (REPO_ROOT / ".github" / "workflows" / "desktop-updater.yml").read_text(encoding="utf-8")
        self.assertGreaterEqual(updater_yml.count("scripts/desktop_node_sidecar.py"), 2)

        release_yml = (REPO_ROOT / ".github" / "workflows" / "desktop-release-artifacts.yml").read_text(encoding="utf-8")
        self.assertIn("scripts/desktop_node_sidecar.py", release_yml)


if __name__ == "__main__":
    unittest.main()
