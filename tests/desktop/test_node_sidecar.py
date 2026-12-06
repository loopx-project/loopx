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
from typing import Self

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

        # Ambient NODE_OPTIONS must not break version verification.
        env_guard = self.root / "env-guard-node"
        env_guard.write_text(
            "#!/bin/sh\n"
            'if [ -n "${NODE_OPTIONS:-}" ]; then echo "unexpected NODE_OPTIONS" >&2; exit 9; fi\n'
            f"printf 'v{sidecar.BUNDLED_NODE_VERSION}\\n'\n",
            encoding="utf-8",
        )
        env_guard.chmod(0o755)
        prior_node_options = os.environ.get("NODE_OPTIONS")
        os.environ["NODE_OPTIONS"] = "--invalid-ambient-flag"
        try:
            self.assertEqual(
                sidecar.verify_staged_binary_version(env_guard),
                f"v{sidecar.BUNDLED_NODE_VERSION}",
            )
        finally:
            if prior_node_options is None:
                os.environ.pop("NODE_OPTIONS", None)
            else:
                os.environ["NODE_OPTIONS"] = prior_node_options

        old = self.root / "old-node"
        old.write_text("#!/bin/sh\nprintf 'v22.22.3\\n'\n", encoding="utf-8")
        old.chmod(0o755)
        with self.assertRaisesRegex(sidecar.SidecarStagingError, "expected"):
            sidecar.verify_staged_binary_version(old)

    def test_security_archive_traversal_duplicates_and_special_members_rejected(self) -> None:
        linux_triple = "x86_64-unknown-linux-gnu"
        linux_member = f"node-v{sidecar.BUNDLED_NODE_VERSION}-linux-x64/bin/node"
        win_triple = "x86_64-pc-windows-msvc"
        win_member = f"node-v{sidecar.BUNDLED_NODE_VERSION}-win-x64/node.exe"

        # 1. Tar path traversal, absolute paths, backslashes, drive letters, and zip-slip siblings.
        unsafe_tar_members = [
            f"../../../{linux_member}",
            f"../{linux_member}",
            f"./../{linux_member}",
            f"/{linux_member}",
            f"//{linux_member}",
            f"././{linux_member}",
            f"node-v{sidecar.BUNDLED_NODE_VERSION}-linux-x64/bin/../bin/node",
            f"node-v{sidecar.BUNDLED_NODE_VERSION}-linux-x64\\bin\\node",
            "C:/node.exe",
        ]
        for idx, bad_name in enumerate(unsafe_tar_members):
            with self.subTest(tar_unsafe=bad_name):
                archive = self.root / f"unsafe-{idx}.tar.gz"
                sha = _build_tar_archive(archive, "w:gz", bad_name, b"evil")
                tmap = {
                    linux_triple: sidecar.NodeSidecarTarget(
                        linux_triple, archive.name, sha, linux_member, False
                    )
                }
                with self.assertRaises(sidecar.SidecarStagingError):
                    sidecar.stage_sidecar(
                        self.root / f"stage-unsafe-tar-{idx}",
                        target_triple=linux_triple,
                        archive_override=archive,
                        skip_exec_verify=True,
                        targets=tmap,
                    )

        # Archive containing valid target PLUS an unrelated traversal sibling must still be rejected.
        sibling_trav = self.root / "sibling-trav.tar.gz"
        with tarfile.open(sibling_trav, "w:gz") as tf:
            for name, body in ((linux_member, b"good"), ("../../escape.txt", b"escape")):
                info = tarfile.TarInfo(name)
                info.size = len(body)
                info.mode = 0o755
                tf.addfile(info, io.BytesIO(body))
        sibling_sha = hashlib.sha256(sibling_trav.read_bytes()).hexdigest()
        with self.assertRaises(sidecar.SidecarStagingError):
            sidecar.stage_sidecar(
                self.root / "stage-sibling-trav",
                target_triple=linux_triple,
                archive_override=sibling_trav,
                skip_exec_verify=True,
                targets={
                    linux_triple: sidecar.NodeSidecarTarget(
                        linux_triple, sibling_trav.name, sibling_sha, linux_member, False
                    )
                },
            )

        # Single explicit `./` root prefix in a clean tar archive remains accepted.
        clean_dot_tar = self.root / "clean-dot.tar.gz"
        with tarfile.open(clean_dot_tar, "w:gz") as tf:
            root_dir = tarfile.TarInfo("./")
            root_dir.type = tarfile.DIRTYPE
            tf.addfile(root_dir)
            node_info = tarfile.TarInfo(f"./{linux_member}")
            node_info.size = 4
            node_info.mode = 0o755
            tf.addfile(node_info, io.BytesIO(b"node"))
        clean_dot_sha = hashlib.sha256(clean_dot_tar.read_bytes()).hexdigest()
        staged_dot = sidecar.stage_sidecar(
            self.root / "stage-clean-dot",
            target_triple=linux_triple,
            archive_override=clean_dot_tar,
            skip_exec_verify=True,
            targets={
                linux_triple: sidecar.NodeSidecarTarget(
                    linux_triple, clean_dot_tar.name, clean_dot_sha, linux_member, False
                )
            },
        )
        self.assertEqual(staged_dot.read_bytes(), b"node")

        # 2. Tar non-regular entries: hardlink, directory, FIFO.
        for label, entry_type in (
            ("hardlink", tarfile.LNKTYPE),
            ("directory", tarfile.DIRTYPE),
            ("fifo", tarfile.FIFOTYPE),
        ):
            with self.subTest(tar_non_regular=label):
                archive = self.root / f"nonreg-{label}.tar.gz"
                with tarfile.open(archive, "w:gz") as tf:
                    info = tarfile.TarInfo(linux_member)
                    info.type = entry_type
                    if entry_type == tarfile.LNKTYPE:
                        info.linkname = "/bin/sh"
                    tf.addfile(info)
                sha = hashlib.sha256(archive.read_bytes()).hexdigest()
                with self.assertRaisesRegex(sidecar.SidecarStagingError, "not a regular file"):
                    sidecar.stage_sidecar(
                        self.root / f"stage-tar-nonreg-{label}",
                        target_triple=linux_triple,
                        archive_override=archive,
                        skip_exec_verify=True,
                        targets={
                            linux_triple: sidecar.NodeSidecarTarget(
                                linux_triple, archive.name, sha, linux_member, False
                            )
                        },
                    )

        # 3. Tar duplicate member entries (same path or ./path + path) rejected.
        dup_tar = self.root / "dup.tar.gz"
        with tarfile.open(dup_tar, "w:gz") as tf:
            for name, payload in ((linux_member, b"first"), (f"./{linux_member}", b"second")):
                info = tarfile.TarInfo(name)
                info.size = len(payload)
                info.mode = 0o755
                tf.addfile(info, io.BytesIO(payload))
        dup_tar_sha = hashlib.sha256(dup_tar.read_bytes()).hexdigest()
        with self.assertRaisesRegex(sidecar.SidecarStagingError, "duplicate entries"):
            sidecar.stage_sidecar(
                self.root / "stage-dup-tar",
                target_triple=linux_triple,
                archive_override=dup_tar,
                skip_exec_verify=True,
                targets={
                    linux_triple: sidecar.NodeSidecarTarget(
                        linux_triple, dup_tar.name, dup_tar_sha, linux_member, False
                    )
                },
            )

        # 4. Zip traversal, special file types (FIFO/CHR/SOCK), and duplicate entries rejected.
        for idx, bad_zip_name in enumerate(
            (f"../{win_member}", f"/{win_member}", f"node-v{sidecar.BUNDLED_NODE_VERSION}-win-x64\\node.exe")
        ):
            with self.subTest(zip_unsafe=bad_zip_name):
                zpath = self.root / f"unsafe-{idx}.zip"
                zsha = _build_zip_archive(zpath, bad_zip_name, b"evil")
                with self.assertRaises(sidecar.SidecarStagingError):
                    sidecar.stage_sidecar(
                        self.root / f"stage-unsafe-zip-{idx}",
                        target_triple=win_triple,
                        archive_override=zpath,
                        skip_exec_verify=True,
                        targets={
                            win_triple: sidecar.NodeSidecarTarget(
                                win_triple, zpath.name, zsha, win_member, True
                            )
                        },
                    )

        for label, mode_bits in (
            ("fifo", stat.S_IFIFO),
            ("chr", stat.S_IFCHR),
            ("sock", stat.S_IFSOCK),
        ):
            with self.subTest(zip_non_regular=label):
                zpath = self.root / f"nonreg-{label}.zip"
                with zipfile.ZipFile(zpath, "w") as zf:
                    zi = zipfile.ZipInfo(win_member)
                    zi.external_attr = (mode_bits | 0o644) << 16
                    zf.writestr(zi, b"special")
                zsha = hashlib.sha256(zpath.read_bytes()).hexdigest()
                with self.assertRaisesRegex(sidecar.SidecarStagingError, "not a regular file"):
                    sidecar.stage_sidecar(
                        self.root / f"stage-zip-nonreg-{label}",
                        target_triple=win_triple,
                        archive_override=zpath,
                        skip_exec_verify=True,
                        targets={
                            win_triple: sidecar.NodeSidecarTarget(
                                win_triple, zpath.name, zsha, win_member, True
                            )
                        },
                    )

        dup_zip = self.root / "dup.zip"
        with zipfile.ZipFile(dup_zip, "w") as zf:
            zf.writestr(zipfile.ZipInfo(win_member), b"first")
            zf.writestr(zipfile.ZipInfo(f"./{win_member}"), b"second")
        dup_zip_sha = hashlib.sha256(dup_zip.read_bytes()).hexdigest()
        with self.assertRaisesRegex(sidecar.SidecarStagingError, "duplicate entries"):
            sidecar.stage_sidecar(
                self.root / "stage-dup-zip",
                target_triple=win_triple,
                archive_override=dup_zip,
                skip_exec_verify=True,
                targets={
                    win_triple: sidecar.NodeSidecarTarget(
                        win_triple, dup_zip.name, dup_zip_sha, win_member, True
                    )
                },
            )

        # 5. Corrupt archive bytes (matching sha256) fail cleanly with SidecarStagingError.
        corrupt_zip = self.root / "corrupt.zip"
        corrupt_zip.write_bytes(b"not-a-valid-zip-stream")
        corrupt_zip_sha = hashlib.sha256(corrupt_zip.read_bytes()).hexdigest()
        with self.assertRaisesRegex(sidecar.SidecarStagingError, "Corrupt ZIP"):
            sidecar.stage_sidecar(
                self.root / "stage-corrupt-zip",
                target_triple=win_triple,
                archive_override=corrupt_zip,
                skip_exec_verify=True,
                targets={
                    win_triple: sidecar.NodeSidecarTarget(
                        win_triple, corrupt_zip.name, corrupt_zip_sha, win_member, True
                    )
                },
            )

    def test_corrupt_manifest_symlinks_partial_download_and_cross_target_matrix(self) -> None:
        from unittest import mock

        linux_triple = "x86_64-unknown-linux-gnu"
        linux_member = f"node-v{sidecar.BUNDLED_NODE_VERSION}-linux-x64/bin/node"
        payload = b"clean-node-bytes"
        archive = self.root / "clean.tar.gz"
        sha = _build_tar_archive(archive, "w:gz", linux_member, payload)
        tmap = {
            linux_triple: sidecar.NodeSidecarTarget(
                linux_triple, archive.name, sha, linux_member, False
            )
        }
        stage_root = self.root / "manifest-matrix"
        staged = sidecar.stage_sidecar(
            stage_root,
            target_triple=linux_triple,
            archive_override=archive,
            skip_exec_verify=True,
            targets=tmap,
        )
        manifest_path = staged.parent / f"loopx-node-{linux_triple}.json"
        valid_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

        # Corrupt manifest mutations must all fail verify_only and self-heal on re-stage.
        mutations: list[tuple[str, str | bytes]] = [
            ("invalid_utf8", b"\xff"),
            ("truncated_json", "{not-json"),
            ("non_dict_json", "[]"),
            ("wrong_schema", json.dumps({**valid_manifest, "schema_version": "v0"})),
            ("wrong_node_version", json.dumps({**valid_manifest, "node_version": "22.22.3"})),
            ("wrong_target", json.dumps({**valid_manifest, "target_triple": "aarch64-apple-darwin"})),
            ("non_hex_sha", json.dumps({**valid_manifest, "binary_sha256": "z" * 64})),
            ("short_sha", json.dumps({**valid_manifest, "binary_sha256": "abcd"})),
        ]
        for label, bad_contents in mutations:
            with self.subTest(manifest_mutation=label):
                manifest_path.write_bytes(
                    bad_contents.encode("utf-8") if isinstance(bad_contents, str) else bad_contents
                )
                with self.assertRaises(sidecar.SidecarStagingError):
                    sidecar.stage_sidecar(
                        stage_root,
                        target_triple=linux_triple,
                        verify_only=True,
                        skip_exec_verify=True,
                        targets=tmap,
                    )
                healed = sidecar.stage_sidecar(
                    stage_root,
                    target_triple=linux_triple,
                    archive_override=archive,
                    skip_exec_verify=True,
                    targets=tmap,
                )
                self.assertEqual(healed.read_bytes(), payload)
                self.assertEqual(json.loads(manifest_path.read_text(encoding="utf-8")), valid_manifest)

        # Symlinked staged binary or manifest must be rejected by verify_only (POSIX).
        if os.name != "nt":
            outside_bin = self.root / "outside-bin"
            outside_bin.write_bytes(payload)
            outside_bin.chmod(0o755)
            staged.unlink()
            staged.symlink_to(outside_bin)
            with self.assertRaises(sidecar.SidecarStagingError):
                sidecar.stage_sidecar(
                    stage_root,
                    target_triple=linux_triple,
                    verify_only=True,
                    skip_exec_verify=True,
                    targets=tmap,
                )
            # Re-staging replaces the symlink with a regular executable file atomically.
            restaged = sidecar.stage_sidecar(
                stage_root,
                target_triple=linux_triple,
                archive_override=archive,
                skip_exec_verify=True,
                targets=tmap,
            )
            self.assertFalse(restaged.is_symlink())
            self.assertNotEqual(restaged.lstat().st_mode & 0o111, 0)

            # Non-executable staged binary fails verify_only on Unix.
            restaged.chmod(0o644)
            with self.assertRaises(sidecar.SidecarStagingError):
                sidecar.stage_sidecar(
                    stage_root,
                    target_triple=linux_triple,
                    verify_only=True,
                    skip_exec_verify=True,
                    targets=tmap,
                )

        # Partial download failure and SHA-256 mismatch leave zero temp/cached files behind.
        cache_dir = self.root / "dl-cache"
        spec = tmap[linux_triple]

        class _FakeResponse:
            def __init__(self, chunks: list[bytes], final_url: str, *, fail_midstream: bool = False) -> None:
                self._chunks = list(chunks)
                self._url = final_url
                self._fail = fail_midstream

            def __enter__(self) -> Self:
                return self

            def __exit__(self, *_exc: object) -> None:
                return None

            def geturl(self) -> str:
                return self._url

            def read(self, _size: int = -1) -> bytes:
                if self._chunks:
                    return self._chunks.pop(0)
                if self._fail:
                    raise OSError("connection reset")
                return b""

        class _FakeOpener:
            def __init__(self, resp: _FakeResponse) -> None:
                self._resp = resp

            def open(self, _req: object, timeout: float = 0) -> _FakeResponse:
                return self._resp

        with (
            mock.patch.object(
                sidecar.urllib.request,
                "build_opener",
                return_value=_FakeOpener(
                    _FakeResponse([b"wrong-bytes"], "https://nodejs.org/dist/v24.23.0/clean.tar.gz")
                ),
            ),
            self.assertRaisesRegex(sidecar.SidecarStagingError, "SHA-256 mismatch"),
        ):
            sidecar._download_verified_archive(spec, cache_dir)
        self.assertEqual(list(cache_dir.iterdir()), [], "SHA mismatch must clean up partial temp file")

        with (
            mock.patch.object(
                sidecar.urllib.request,
                "build_opener",
                return_value=_FakeOpener(
                    _FakeResponse(
                        [b"part1"],
                        "https://nodejs.org/dist/v24.23.0/clean.tar.gz",
                        fail_midstream=True,
                    )
                ),
            ),
            self.assertRaises(OSError),
        ):
            sidecar._download_verified_archive(spec, cache_dir)
        self.assertEqual(list(cache_dir.iterdir()), [], "mid-stream error must clean up partial temp file")

        # HTTPS -> HTTP redirect downgrade must be refused.
        handler = sidecar._HttpsOnlyRedirectHandler()
        req = sidecar.urllib.request.Request("https://nodejs.org/dist/v24.23.0/clean.tar.gz")
        with self.assertRaisesRegex(sidecar.SidecarStagingError, "non-HTTPS"):
            handler.redirect_request(req, None, 302, "Found", {}, "http://evil.invalid/node.tar.gz")

        # Cross-target staging (target != host) skips native --version execution automatically.
        cross_triple = (
            "aarch64-pc-windows-msvc"
            if sidecar.detect_host_target(env={}) != "aarch64-pc-windows-msvc"
            else "aarch64-apple-darwin"
        )
        cross_is_win = cross_triple.endswith("windows-msvc")
        cross_archive = self.root / ("cross.zip" if cross_is_win else "cross.tar.gz")
        cross_member = (
            f"node-v{sidecar.BUNDLED_NODE_VERSION}-win-arm64/node.exe"
            if cross_is_win
            else f"node-v{sidecar.BUNDLED_NODE_VERSION}-darwin-arm64/bin/node"
        )
        cross_sha = (
            _build_zip_archive(cross_archive, cross_member, b"not-host-executable-binary")
            if cross_is_win
            else _build_tar_archive(cross_archive, "w:gz", cross_member, b"not-host-executable-binary")
        )
        cross_staged = sidecar.stage_sidecar(
            self.root / "stage-cross",
            target_triple=cross_triple,
            archive_override=cross_archive,
            skip_exec_verify=False,
            targets={
                cross_triple: sidecar.NodeSidecarTarget(
                    cross_triple, cross_archive.name, cross_sha, cross_member, cross_is_win
                )
            },
        )
        self.assertEqual(cross_staged.name.endswith(".exe"), cross_is_win)
        self.assertEqual(cross_staged.read_bytes(), b"not-host-executable-binary")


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
