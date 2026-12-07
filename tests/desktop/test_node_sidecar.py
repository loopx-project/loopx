"""Property-based and contract tests for Desktop bundled Node 24 sidecar staging."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import random
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import ModuleType
from typing import Self
from unittest import mock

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
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


sidecar = _load_module()


def _build_tar(
    archive_path: Path,
    mode: str,
    entries: list[tuple[str, bytes, bytes]],
) -> str:
    """Build a tar archive from `(member_name, tarfile_type, payload)` tuples and return SHA-256."""
    with tarfile.open(archive_path, mode) as tf:
        for name, entry_type, payload in entries:
            info = tarfile.TarInfo(name)
            info.type = entry_type
            if entry_type in (tarfile.SYMTYPE, tarfile.LNKTYPE):
                info.linkname = "/bin/sh"
                tf.addfile(info)
            elif entry_type == tarfile.REGTYPE:
                info.size = len(payload)
                info.mode = 0o755
                tf.addfile(info, io.BytesIO(payload))
            else:
                tf.addfile(info)
    return hashlib.sha256(archive_path.read_bytes()).hexdigest()


def _build_zip(
    archive_path: Path,
    entries: list[tuple[str, int, bytes]],
) -> str:
    """Build a zip archive from `(member_name, unix_mode_bits, payload)` tuples and return SHA-256."""
    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, mode_bits, payload in entries:
            info = zipfile.ZipInfo(name)
            info.external_attr = (mode_bits | 0o755) << 16
            zf.writestr(info, payload)
    return hashlib.sha256(archive_path.read_bytes()).hexdigest()


def _target_map(triple: str, archive_name: str, sha: str, member: str, *, is_windows: bool) -> dict[str, object]:
    return {
        triple: sidecar.NodeSidecarTarget(triple, archive_name, sha, member, is_windows)
    }


class NodeSidecarManifestTests(unittest.TestCase):
    def test_pinned_version_and_six_target_digests(self) -> None:
        self.assertTrue(
            is_supported_node_version(sidecar.BUNDLED_NODE_VERSION),
            f"Bundled Node {sidecar.BUNDLED_NODE_VERSION} must satisfy >= {MINIMUM_NODE_VERSION_TEXT}",
        )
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
            self.assertEqual(spec.staged_filename.endswith(".exe"), spec.is_windows)
            self.assertEqual(spec.archive_name.endswith(".zip"), spec.is_windows)

    def test_host_target_detection_and_env_overrides(self) -> None:
        for system, machine, expected in (
            ("Darwin", "arm64", "aarch64-apple-darwin"),
            ("Darwin", "x86_64", "x86_64-apple-darwin"),
            ("Linux", "x86_64", "x86_64-unknown-linux-gnu"),
            ("Linux", "aarch64", "aarch64-unknown-linux-gnu"),
            ("Windows", "AMD64", "x86_64-pc-windows-msvc"),
            ("Windows", "ARM64", "aarch64-pc-windows-msvc"),
        ):
            self.assertEqual(sidecar.detect_host_target(system=system, machine=machine, env={}), expected)

        self.assertEqual(
            sidecar.detect_host_target(
                system="Darwin", machine="arm64", env={"TAURI_ENV_TARGET_TRIPLE": "x86_64-apple-darwin"}
            ),
            "x86_64-apple-darwin",
        )
        for kwargs in (
            {"system": "FreeBSD", "machine": "x86_64", "env": {}},
            {"system": "Linux", "machine": "x86_64", "env": {"TAURI_ENV_TARGET_TRIPLE": "riscv64-unknown-linux-gnu"}},
        ):
            with self.assertRaises(sidecar.SidecarStagingError):
                sidecar.detect_host_target(**kwargs)


class NodeSidecarPropertyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.linux_triple = "x86_64-unknown-linux-gnu"
        self.linux_member = f"node-v{sidecar.BUNDLED_NODE_VERSION}-linux-x64/bin/node"
        self.win_triple = "x86_64-pc-windows-msvc"
        self.win_member = f"node-v{sidecar.BUNDLED_NODE_VERSION}-win-x64/node.exe"

    def test_property_formats_idempotency_and_cross_target_staging(self) -> None:
        """All archive formats stage atomically, verify cleanly, reuse idempotently, and fail on tampering."""
        cases = (
            ("aarch64-apple-darwin", f"node-v{sidecar.BUNDLED_NODE_VERSION}-darwin-arm64.tar.gz", f"node-v{sidecar.BUNDLED_NODE_VERSION}-darwin-arm64/bin/node", False, "w:gz"),
            (self.linux_triple, f"node-v{sidecar.BUNDLED_NODE_VERSION}-linux-x64.tar.xz", self.linux_member, False, "w:xz"),
            (self.win_triple, f"node-v{sidecar.BUNDLED_NODE_VERSION}-win-x64.zip", self.win_member, True, "zip"),
        )
        for triple, archive_name, member, is_win, fmt in cases:
            with self.subTest(triple=triple):
                payload = f"synthetic-node-{triple}\n".encode()
                archive = self.root / archive_name
                sha = (
                    _build_zip(archive, [(member, stat.S_IFREG, payload)])
                    if fmt == "zip"
                    else _build_tar(archive, fmt, [(member, tarfile.REGTYPE, payload)])
                )
                tmap = _target_map(triple, archive_name, sha, member, is_windows=is_win)
                staged = sidecar.stage_sidecar(
                    self.root, target_triple=triple, archive_override=archive, skip_exec_verify=True, targets=tmap
                )
                self.assertEqual(staged.name, f"loopx-node-{triple}{'.exe' if is_win else ''}")
                self.assertEqual(staged.read_bytes(), payload)
                if not is_win and os.name != "nt":
                    self.assertNotEqual(staged.stat().st_mode & 0o111, 0)

                manifest = json.loads((staged.parent / f"loopx-node-{triple}.json").read_text(encoding="utf-8"))
                self.assertEqual(manifest["binary_sha256"], hashlib.sha256(payload).hexdigest())
                self.assertEqual(manifest["minimum_node_version"], MINIMUM_NODE_VERSION_TEXT)

                # Verify-only passes and idempotent re-stage does not require archive.
                self.assertEqual(
                    sidecar.stage_sidecar(self.root, target_triple=triple, verify_only=True, skip_exec_verify=True, targets=tmap),
                    staged,
                )
                archive.unlink()
                self.assertEqual(
                    sidecar.stage_sidecar(self.root, target_triple=triple, archive_override=archive, skip_exec_verify=True, targets=tmap),
                    staged,
                )
                # Tampering breaks verify-only immediately.
                staged.write_bytes(b"tampered")
                with self.assertRaises(sidecar.SidecarStagingError):
                    sidecar.stage_sidecar(self.root, target_triple=triple, verify_only=True, skip_exec_verify=True, targets=tmap)

        # Cross-target staging skips native --version execution automatically even when skip_exec_verify=False.
        cross_triple = self.win_triple if sidecar.detect_host_target(env={}) != self.win_triple else "aarch64-apple-darwin"
        cross_win = cross_triple.endswith("windows-msvc")
        cross_member = self.win_member if cross_win else f"node-v{sidecar.BUNDLED_NODE_VERSION}-darwin-arm64/bin/node"
        cross_arch = self.root / ("cross.zip" if cross_win else "cross.tar.gz")
        cross_sha = (
            _build_zip(cross_arch, [(cross_member, stat.S_IFREG, b"cross-bin")])
            if cross_win
            else _build_tar(cross_arch, "w:gz", [(cross_member, tarfile.REGTYPE, b"cross-bin")])
        )
        cross_staged = sidecar.stage_sidecar(
            self.root / "cross-root",
            target_triple=cross_triple,
            archive_override=cross_arch,
            skip_exec_verify=False,
            targets=_target_map(cross_triple, cross_arch.name, cross_sha, cross_member, is_windows=cross_win),
        )
        self.assertEqual(cross_staged.read_bytes(), b"cross-bin")

    def test_property_archive_path_safety_and_extraction_fail_closed(self) -> None:
        """Property: every unsafe/duplicate/non-regular/corrupt archive path fails closed with zero staged artifacts."""
        rng = random.Random(20261206)

        # 1. Generative path-canonicalization fuzzer (250 adversarial paths + valid normalized paths).
        for i in range(250):
            kind = i % 8
            seg = f"s{rng.randint(0, 99)}"
            if kind == 0:
                bad = f"{'../' * rng.randint(1, 4)}{seg}/node"
            elif kind == 1:
                bad = f"./{'../' * rng.randint(1, 3)}{seg}"
            elif kind == 2:
                bad = f"{'/' * rng.randint(1, 3)}{seg}/bin/node"
            elif kind == 3:
                bad = f"{seg}\\{seg}\\node"
            elif kind == 4:
                bad = f"{seg}/a/../b"
            elif kind == 5:
                bad = f"{chr(ord('A') + rng.randint(0, 25))}:/{seg}/node"
            elif kind == 6:
                bad = f"{seg}/\x00/node"
            else:
                bad = f"././{seg}" if i % 16 == 7 else f"{seg}//{seg}"
            with self.assertRaises(sidecar.SidecarStagingError, msg=f"must reject {bad!r}"):
                sidecar._canonical_archive_member_path(bad, archive_name="fuzz.tar.gz")

        for valid_raw, expected in ((".", ""), ("./", ""), (f"./{self.linux_member}", self.linux_member), (f"{self.linux_member}/", self.linux_member)):
            self.assertEqual(sidecar._canonical_archive_member_path(valid_raw, archive_name="ok.tar.gz"), expected)

        # 2. Clean single `./` tar prefix succeeds.
        dot_tar = self.root / "clean-dot.tar.gz"
        dot_sha = _build_tar(dot_tar, "w:gz", [("./", tarfile.DIRTYPE, b""), (f"./{self.linux_member}", tarfile.REGTYPE, b"node")])
        staged_dot = sidecar.stage_sidecar(
            self.root / "ok-dot",
            target_triple=self.linux_triple,
            archive_override=dot_tar,
            skip_exec_verify=True,
            targets=_target_map(self.linux_triple, dot_tar.name, dot_sha, self.linux_member, is_windows=False),
        )
        self.assertEqual(staged_dot.read_bytes(), b"node")

        # 3. Tar adversarial matrix: traversal, trailing sibling traversal (streaming post-match catch!), duplicates, special types.
        tar_bad_specs: list[tuple[str, list[tuple[str, bytes, bytes]], str]] = [
            ("traversal", [(f"../{self.linux_member}", tarfile.REGTYPE, b"x")], "unsafe member path"),
            ("trailing_sibling_traversal", [(self.linux_member, tarfile.REGTYPE, b"good"), ("../../escape.txt", tarfile.REGTYPE, b"x")], "unsafe member path"),
            ("duplicate_canonical", [(self.linux_member, tarfile.REGTYPE, b"a"), (f"./{self.linux_member}", tarfile.REGTYPE, b"b")], "duplicate entries"),
            ("missing_member", [("other/bin/node", tarfile.REGTYPE, b"x")], "missing expected binary"),
            ("symlink", [(self.linux_member, tarfile.SYMTYPE, b"")], "not a regular file"),
            ("hardlink", [(self.linux_member, tarfile.LNKTYPE, b"")], "not a regular file"),
            ("directory", [(self.linux_member, tarfile.DIRTYPE, b"")], "not a regular file"),
            ("fifo", [(self.linux_member, tarfile.FIFOTYPE, b"")], "not a regular file"),
        ]
        for label, entries, pattern in tar_bad_specs:
            with self.subTest(tar_bad=label):
                arch = self.root / f"bad-{label}.tar.gz"
                sha = _build_tar(arch, "w:gz", entries)
                stage_root = self.root / f"stage-tar-{label}"
                with self.assertRaisesRegex(sidecar.SidecarStagingError, pattern):
                    sidecar.stage_sidecar(
                        stage_root,
                        target_triple=self.linux_triple,
                        archive_override=arch,
                        skip_exec_verify=True,
                        targets=_target_map(self.linux_triple, arch.name, sha, self.linux_member, is_windows=False),
                    )
                bins = stage_root / "apps/desktop/loopx-control-plane/src-tauri/binaries"
                self.assertEqual(list(bins.iterdir()) if bins.exists() else [], [])

        # 4. Zip adversarial matrix: traversal, duplicates, special modes, corrupt stream.
        zip_bad_specs: list[tuple[str, list[tuple[str, int, bytes]], str]] = [
            ("traversal", [(f"../{self.win_member}", stat.S_IFREG, b"x")], "unsafe member path"),
            ("backslash", [(self.win_member.replace("/", "\\"), stat.S_IFREG, b"x")], "unsafe member path"),
            ("duplicate", [(self.win_member, stat.S_IFREG, b"a"), (f"./{self.win_member}", stat.S_IFREG, b"b")], "duplicate entries"),
            ("symlink", [(self.win_member, stat.S_IFLNK, b"/bin/sh")], "not a regular file"),
            ("fifo", [(self.win_member, stat.S_IFIFO, b"x")], "not a regular file"),
            ("chr", [(self.win_member, stat.S_IFCHR, b"x")], "not a regular file"),
            ("sock", [(self.win_member, stat.S_IFSOCK, b"x")], "not a regular file"),
        ]
        for label, entries, pattern in zip_bad_specs:
            with self.subTest(zip_bad=label):
                zpath = self.root / f"bad-{label}.zip"
                zsha = _build_zip(zpath, entries)
                with self.assertRaisesRegex(sidecar.SidecarStagingError, pattern):
                    sidecar.stage_sidecar(
                        self.root / f"stage-zip-{label}",
                        target_triple=self.win_triple,
                        archive_override=zpath,
                        skip_exec_verify=True,
                        targets=_target_map(self.win_triple, zpath.name, zsha, self.win_member, is_windows=True),
                    )

        # Corrupt ZIP and SHA-256 mismatch fail closed.
        corrupt_zip = self.root / "corrupt.zip"
        corrupt_zip.write_bytes(b"not-a-zip")
        corrupt_sha = hashlib.sha256(b"not-a-zip").hexdigest()
        with self.assertRaisesRegex(sidecar.SidecarStagingError, "Corrupt ZIP"):
            sidecar.stage_sidecar(
                self.root / "stage-corrupt-zip",
                target_triple=self.win_triple,
                archive_override=corrupt_zip,
                skip_exec_verify=True,
                targets=_target_map(self.win_triple, corrupt_zip.name, corrupt_sha, self.win_member, is_windows=True),
            )
        with self.assertRaisesRegex(sidecar.SidecarStagingError, "SHA-256 mismatch"):
            sidecar.stage_sidecar(self.root / "stage-sha-mismatch", target_triple=self.linux_triple, archive_override=dot_tar, skip_exec_verify=True)

    def test_property_manifest_corruption_and_exec_self_heal(self) -> None:
        """Property: every manifest/file/exec corruption fails verify_only and self-heals on stage_sidecar."""
        payload = f"#!/bin/sh\nprintf 'v{sidecar.BUNDLED_NODE_VERSION}\\n'\n".encode()
        archive = self.root / "good.tar.gz"
        sha = _build_tar(archive, "w:gz", [(self.linux_member, tarfile.REGTYPE, payload)])
        tmap = _target_map(self.linux_triple, archive.name, sha, self.linux_member, is_windows=False)
        stage_root = self.root / "heal-root"

        staged = sidecar.stage_sidecar(stage_root, target_triple=self.linux_triple, archive_override=archive, skip_exec_verify=True, targets=tmap)
        manifest_path = staged.parent / f"loopx-node-{self.linux_triple}.json"
        valid_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

        # Mutate manifest across invalid UTF-8, non-dict JSON, every required field, and bad SHA formats.
        bad_manifests: list[bytes] = [
            b"\xff\xfe",
            b"{broken",
            b"[]",
            b"null",
            b"42",
            json.dumps({**valid_manifest, "binary_sha256": "z" * 64}).encode(),
            json.dumps({**valid_manifest, "binary_sha256": "abcd"}).encode(),
            json.dumps({**valid_manifest, "binary_sha256": valid_manifest["binary_sha256"].upper()}).encode(),
        ]
        for key in ("schema_version", "node_version", "minimum_node_version", "target_triple", "archive_name", "archive_sha256", "binary_filename"):
            bad_manifests.append(json.dumps({**valid_manifest, key: "wrong"}).encode())
            dropped = dict(valid_manifest)
            dropped.pop(key)
            bad_manifests.append(json.dumps(dropped).encode())

        for idx, raw_bad in enumerate(bad_manifests):
            with self.subTest(manifest_case=idx):
                manifest_path.write_bytes(raw_bad)
                with self.assertRaises(sidecar.SidecarStagingError):
                    sidecar.stage_sidecar(stage_root, target_triple=self.linux_triple, verify_only=True, skip_exec_verify=True, targets=tmap)
                healed = sidecar.stage_sidecar(stage_root, target_triple=self.linux_triple, archive_override=archive, skip_exec_verify=True, targets=tmap)
                self.assertEqual(healed.read_bytes(), payload)
                self.assertEqual(json.loads(manifest_path.read_text(encoding="utf-8")), valid_manifest)

        if os.name != "nt":
            # Symlinked staged binary & non-executable binary fail verify_only and self-heal.
            outside = self.root / "outside-bin"
            outside.write_bytes(payload)
            outside.chmod(0o755)
            staged.unlink()
            staged.symlink_to(outside)
            with self.assertRaises(sidecar.SidecarStagingError):
                sidecar.stage_sidecar(stage_root, target_triple=self.linux_triple, verify_only=True, skip_exec_verify=True, targets=tmap)
            restaged = sidecar.stage_sidecar(stage_root, target_triple=self.linux_triple, archive_override=archive, skip_exec_verify=True, targets=tmap)
            self.assertFalse(restaged.is_symlink())

            restaged.chmod(0o644)
            with self.assertRaises(sidecar.SidecarStagingError):
                sidecar.stage_sidecar(stage_root, target_triple=self.linux_triple, verify_only=True, skip_exec_verify=True, targets=tmap)

            # Matching manifest on a broken exec binary: verify_only fails closed, stage_sidecar self-heals!
            native_target = sidecar.detect_host_target(env={})
            if native_target in sidecar.NODE_SIDECAR_TARGETS and os.name != "nt":
                from dataclasses import replace

                native_base_spec = sidecar.NODE_SIDECAR_TARGETS[native_target]
                native_archive = self.root / f"native-node-{native_target}.tar.gz"
                native_sha = _build_tar(native_archive, "w:gz", [(native_base_spec.member_relpath, tarfile.REGTYPE, payload)])
                native_spec = replace(native_base_spec, archive_name=native_archive.name, archive_sha256=native_sha)
                native_tmap = {**tmap, native_target: native_spec}
                native_staged = sidecar.stage_sidecar(
                    stage_root, target_triple=native_target, archive_override=native_archive, skip_exec_verify=False, targets=native_tmap
                )
                native_manifest = native_staged.parent / native_spec.manifest_filename
                native_valid_manifest = json.loads(native_manifest.read_text(encoding="utf-8"))
                broken_payload = b"#!/bin/sh\nprintf 'v22.22.3\\n'\n"
                native_staged.write_bytes(broken_payload)
                native_staged.chmod(0o755)
                native_manifest.write_text(
                    json.dumps({**native_valid_manifest, "binary_sha256": hashlib.sha256(broken_payload).hexdigest()}),
                    encoding="utf-8",
                )
                with self.assertRaises(sidecar.SidecarStagingError):
                    sidecar.stage_sidecar(stage_root, target_triple=native_target, verify_only=True, skip_exec_verify=False, targets=native_tmap)
                healed_exec = sidecar.stage_sidecar(stage_root, target_triple=native_target, archive_override=native_archive, skip_exec_verify=False, targets=native_tmap)
                self.assertEqual(healed_exec.read_bytes(), payload)

            # Failed manifest commit rolls back binary_path so no mismatched pair is left on disk.
            rollback_root = self.root / "rollback-repo"
            rollback_bin_dir = rollback_root / "apps/desktop/loopx-control-plane/src-tauri/binaries"
            rollback_bin_dir.mkdir(parents=True, exist_ok=True)
            rollback_manifest = rollback_bin_dir / tmap[self.linux_triple].manifest_filename
            rollback_binary = rollback_bin_dir / tmap[self.linux_triple].staged_filename
            rollback_manifest.mkdir()
            with self.assertRaises(sidecar.SidecarStagingError):
                sidecar.stage_sidecar(rollback_root, target_triple=self.linux_triple, archive_override=archive, skip_exec_verify=True, targets=tmap)
            self.assertFalse(rollback_binary.exists())

            # Directory collision at staged target fails cleanly with SidecarStagingError (not raw IsADirectoryError).
            restaged.unlink()
            restaged.mkdir()
            with self.assertRaises(sidecar.SidecarStagingError):
                sidecar.stage_sidecar(stage_root, target_triple=self.linux_triple, archive_override=archive, skip_exec_verify=True, targets=tmap)

    @unittest.skipIf(os.name == "nt", "POSIX shell stub version probe")
    def test_native_version_verification_ascii_whitespace_and_node_options_isolation(self) -> None:
        good = self.root / "good-node"
        good.write_text(
            "#!/bin/sh\n"
            'if [ -n "${NODE_OPTIONS:-}" ]; then echo "unexpected NODE_OPTIONS" >&2; exit 9; fi\n'
            f"printf 'v{sidecar.BUNDLED_NODE_VERSION}\\r\\n'\n",
            encoding="utf-8",
        )
        good.chmod(0o755)
        with mock.patch.dict(os.environ, {"NODE_OPTIONS": "--invalid-ambient-flag"}):
            self.assertEqual(sidecar.verify_staged_binary_version(good), f"v{sidecar.BUNDLED_NODE_VERSION}")

        # Non-ASCII whitespace (NBSP / BOM) and mismatched version must be rejected identically to node_probe.py.
        for label, body in (
            ("wrong_version", "#!/bin/sh\nprintf 'v22.22.3\\n'\n"),
            ("nbsp_prefix", f"#!/bin/sh\nprintf '\\302\\240v{sidecar.BUNDLED_NODE_VERSION}\\n'\n"),
            ("bom_prefix", f"#!/bin/sh\nprintf '\\357\\273\\277v{sidecar.BUNDLED_NODE_VERSION}\\n'\n"),
        ):
            stub = self.root / f"bad-{label}"
            stub.write_text(body, encoding="utf-8")
            stub.chmod(0o755)
            with self.assertRaises(sidecar.SidecarStagingError, msg=label):
                sidecar.verify_staged_binary_version(stub)

    def test_property_download_https_only_and_zero_temp_leaks(self) -> None:
        """Property: non-HTTPS URLs, HTTP redirect downgrades, mid-stream I/O failures, and bad SHAs leak zero cache files."""
        for bad_url in (
            "http://nodejs.org/dist/v24.23.0/node.tar.xz",
            "ftp://nodejs.org/dist/v24.23.0/node.tar.xz",
            "file:///etc/passwd",
            "https://",
            "",
        ):
            with self.assertRaisesRegex(sidecar.SidecarStagingError, "non-HTTPS"):
                sidecar._validate_https_url(bad_url)

        handler = sidecar._HttpsOnlyRedirectHandler()
        req = sidecar.urllib.request.Request("https://nodejs.org/dist/v24.23.0/node.tar.gz")
        for code in (301, 302, 307, 308):
            with self.assertRaisesRegex(sidecar.SidecarStagingError, "non-HTTPS"):
                handler.redirect_request(req, None, code, "Redirect", {}, "http://evil.invalid/node.tar.gz")

        spec = sidecar.NodeSidecarTarget(self.linux_triple, "node.tar.gz", "a" * 64, self.linux_member, False)
        cache_dir = self.root / "dl-cache"

        class _FakeResponse:
            def __init__(self, chunks: list[bytes], *, fail_midstream: bool = False) -> None:
                self._chunks = list(chunks)
                self._fail = fail_midstream

            def __enter__(self) -> Self:
                return self

            def __exit__(self, *_exc: object) -> None:
                return None

            def geturl(self) -> str:
                return "https://nodejs.org/dist/v24.23.0/node.tar.gz"

            def read(self, _size: int = -1) -> bytes:
                if self._chunks:
                    return self._chunks.pop(0)
                if self._fail:
                    raise OSError("connection reset")
                return b""

        for chunks, fail_mid, exc_type in (
            ([b"wrong-bytes"], False, sidecar.SidecarStagingError),
            ([b"part1"], True, OSError),
        ):
            fake_opener = mock.Mock(open=mock.Mock(return_value=_FakeResponse(chunks, fail_midstream=fail_mid)))
            with (
                mock.patch.object(sidecar.urllib.request, "build_opener", return_value=fake_opener),
                self.assertRaises(exc_type),
            ):
                sidecar._download_verified_archive(spec, cache_dir)
            self.assertEqual(list(cache_dir.iterdir()), [], "failed download must leave zero temp files")

        # Directory collision in cache fails closed cleanly.
        (cache_dir / spec.archive_name).mkdir()
        with self.assertRaisesRegex(sidecar.SidecarStagingError, "directory"):
            sidecar._download_verified_archive(spec, cache_dir)


class DesktopBundlingContractTests(unittest.TestCase):
    def test_npm_build_stages_for_tauris_effective_target(self) -> None:
        npm = shutil.which("npm")
        if not npm or not shutil.which("cargo") or not shutil.which("rustc"):
            self.skipTest("requires npm and Rust tooling")
        modules = DESKTOP_DIR / "node_modules"
        if not (modules / "@tauri-apps/cli/package.json").is_file():
            self.skipTest("run npm ci in the desktop package to exercise the pinned Tauri CLI")

        host = sidecar.detect_host_target(env={})
        cross = next(target for target in sidecar.NODE_SIDECAR_TARGETS if target != host)
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            desktop = root / "apps/desktop/loopx-control-plane"
            for name in ("package.json", "scripts/build.cjs", "src-tauri/tauri.conf.json"):
                destination = desktop / name
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(DESKTOP_DIR / name, destination)
            (desktop / "src-tauri/src").mkdir()
            (desktop / "src-tauri/src/main.rs").write_text("fn main() {}")
            (desktop / "src-tauri/Cargo.toml").write_text(
                '[package]\nname="stage-target-test"\nversion="0.1.0"\nedition="2021"\n'
            )
            scripts = root / "scripts"
            scripts.mkdir()
            (scripts / "desktop_runtime_bundle.py").write_text("")
            observed = root / "observed-target"
            # End at the sidecar boundary before Cargo compilation or any network request.
            (scripts / "desktop_node_sidecar.py").write_text(
                "import os, sys\nfrom pathlib import Path\n"
                f"Path({str(observed)!r}).write_text(os.environ['TAURI_ENV_TARGET_TRIPLE'])\n"
                "sys.exit(57)\n"
            )
            env = os.environ.copy()
            env["NODE_PATH"] = str(modules)
            env.pop("CARGO_BUILD_TARGET", None)
            env.pop("TAURI_ENV_TARGET_TRIPLE", None)
            for args, overrides, expected in (
                ([], {}, host),
                (["--target", cross], {"CARGO_BUILD_TARGET": host}, cross),
                (["-dt", cross], {"CARGO_BUILD_TARGET": host}, cross),
                ([], {"CARGO_BUILD_TARGET": cross}, cross),
                ([f"--target={host}"], {"TAURI_ENV_TARGET_TRIPLE": cross}, host),
            ):
                with self.subTest(args=args, overrides=overrides):
                    observed.unlink(missing_ok=True)
                    result = subprocess.run(
                        [npm, "run", "build", "--", *args], cwd=desktop,
                        env={**env, **overrides}, capture_output=True, text=True, timeout=60, check=False,
                    )
                    self.assertNotEqual(result.returncode, 0)
                    self.assertTrue(observed.is_file(), result.stdout + result.stderr)
                    self.assertEqual(observed.read_text(), expected)

    def test_tauri_config_entitlements_package_scripts_and_workflows_align(self) -> None:
        tauri_conf = json.loads((DESKTOP_DIR / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
        self.assertIn(f"binaries/{sidecar.SIDECAR_NAME}", tauri_conf["bundle"].get("externalBin", []))
        self.assertEqual(tauri_conf["bundle"]["macOS"].get("entitlements"), "Entitlements.plist")

        entitlements = (DESKTOP_DIR / "src-tauri" / "Entitlements.plist").read_text(encoding="utf-8")
        self.assertIn("com.apple.security.cs.allow-jit", entitlements)
        self.assertIn("com.apple.security.cs.allow-unsigned-executable-memory", entitlements)

        pkg = json.loads((DESKTOP_DIR / "package.json").read_text(encoding="utf-8"))
        self.assertIn("scripts/desktop_node_sidecar.py", pkg["scripts"]["stage:node"])
        self.assertEqual(tauri_conf["build"]["beforeBuildCommand"], "npm run stage:node")
        self.assertNotIn("desktop_node_sidecar.py", pkg["scripts"]["prebuild"])

        services_rs = (DESKTOP_DIR / "src-tauri" / "src" / "services.rs").read_text(encoding="utf-8")
        self.assertIn(f'"{sidecar.SIDECAR_NAME}"', services_rs)
        self.assertIn(f'"{sidecar.SIDECAR_NAME}.exe"', services_rs)

        updater_yml = (REPO_ROOT / ".github" / "workflows" / "desktop-updater.yml").read_text(encoding="utf-8")
        self.assertGreaterEqual(updater_yml.count("scripts/desktop_node_sidecar.py"), 2)

        release_yml = (REPO_ROOT / ".github" / "workflows" / "desktop-release-artifacts.yml").read_text(encoding="utf-8")
        self.assertIn("scripts/desktop_node_sidecar.py", release_yml)


if __name__ == "__main__":
    unittest.main()
