#!/usr/bin/env python3
"""Download, verify (SHA-256), and stage the pinned Node 24 LTS Desktop sidecar.

Produces the Tauri ``externalBin`` binary at:
  apps/desktop/loopx-control-plane/src-tauri/binaries/loopx-node-<target>[.exe]
together with a companion ``desktop_node_sidecar_v1`` metadata manifest.

All target archives are pinned by exact official nodejs.org SHA-256 digests and
must satisfy LoopX's unified Node 24 floor (``MINIMUM_NODE_VERSION``).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from loopx.control_plane.runtime.node_probe import (
    MINIMUM_NODE_VERSION_TEXT,
    is_supported_node_version,
)
from loopx.file_lock import exclusive_file_lock

BUNDLED_NODE_VERSION = "24.23.0"
NODE_DIST_BASE_URL = "https://nodejs.org/dist"
SIDECAR_NAME = "loopx-node"
MANIFEST_SCHEMA_VERSION = "desktop_node_sidecar_v1"
DOWNLOAD_TIMEOUT_SECONDS = 120
VERSION_CHECK_TIMEOUT_SECONDS = 15


@dataclass(frozen=True)
class NodeSidecarTarget:
    """Official Node.js release artifact pinned for one Tauri target triple."""

    target_triple: str
    archive_name: str
    archive_sha256: str
    member_relpath: str
    is_windows: bool

    @property
    def archive_url(self) -> str:
        return f"{NODE_DIST_BASE_URL}/v{BUNDLED_NODE_VERSION}/{self.archive_name}"

    @property
    def staged_filename(self) -> str:
        suffix = ".exe" if self.is_windows else ""
        return f"{SIDECAR_NAME}-{self.target_triple}{suffix}"

    @property
    def manifest_filename(self) -> str:
        return f"{SIDECAR_NAME}-{self.target_triple}.json"


# Official SHA-256 digests from https://nodejs.org/dist/v24.23.0/SHASUMS256.txt
# Node.js v24.23.0 (LTS Krypton, 2026-11-30): OpenSSL 3.5.9, SQLite 3.54.1
# (WAL-reset fix + synchronous finalization), satisfies unified >= 24.21.0 floor.
NODE_SIDECAR_TARGETS: Mapping[str, NodeSidecarTarget] = {
    "aarch64-apple-darwin": NodeSidecarTarget(
        target_triple="aarch64-apple-darwin",
        archive_name=f"node-v{BUNDLED_NODE_VERSION}-darwin-arm64.tar.gz",
        archive_sha256="fceeebf57c1f4f18aa6aa92114e60e3a55fa8a31210fffac52a2886b24a957c6",
        member_relpath=f"node-v{BUNDLED_NODE_VERSION}-darwin-arm64/bin/node",
        is_windows=False,
    ),
    "x86_64-apple-darwin": NodeSidecarTarget(
        target_triple="x86_64-apple-darwin",
        archive_name=f"node-v{BUNDLED_NODE_VERSION}-darwin-x64.tar.gz",
        archive_sha256="fea7684ed898b204119a840a8283e7062eb61c5a185c1965996d2ebfc36ef666",
        member_relpath=f"node-v{BUNDLED_NODE_VERSION}-darwin-x64/bin/node",
        is_windows=False,
    ),
    "x86_64-unknown-linux-gnu": NodeSidecarTarget(
        target_triple="x86_64-unknown-linux-gnu",
        archive_name=f"node-v{BUNDLED_NODE_VERSION}-linux-x64.tar.xz",
        archive_sha256="2fc22187ff0f84142061112bb34fa8e1f5161172f0735b8aa98ba45917fa2369",
        member_relpath=f"node-v{BUNDLED_NODE_VERSION}-linux-x64/bin/node",
        is_windows=False,
    ),
    "aarch64-unknown-linux-gnu": NodeSidecarTarget(
        target_triple="aarch64-unknown-linux-gnu",
        archive_name=f"node-v{BUNDLED_NODE_VERSION}-linux-arm64.tar.xz",
        archive_sha256="2887a787e600588c0bac69748f8544b5627aff1e6957634225e6f59940297d7b",
        member_relpath=f"node-v{BUNDLED_NODE_VERSION}-linux-arm64/bin/node",
        is_windows=False,
    ),
    "x86_64-pc-windows-msvc": NodeSidecarTarget(
        target_triple="x86_64-pc-windows-msvc",
        archive_name=f"node-v{BUNDLED_NODE_VERSION}-win-x64.zip",
        archive_sha256="7f8cb5585b380e593928948c25f94dedea987f5f5a8d51fbbf3b2a1511cc8772",
        member_relpath=f"node-v{BUNDLED_NODE_VERSION}-win-x64/node.exe",
        is_windows=True,
    ),
    "aarch64-pc-windows-msvc": NodeSidecarTarget(
        target_triple="aarch64-pc-windows-msvc",
        archive_name=f"node-v{BUNDLED_NODE_VERSION}-win-arm64.zip",
        archive_sha256="aae1d7736df4a9ba8d29aa4e15690b067f3444d19c1988ffddc9edfa7e9fc348",
        member_relpath=f"node-v{BUNDLED_NODE_VERSION}-win-arm64/node.exe",
        is_windows=True,
    ),
}


class SidecarStagingError(RuntimeError):
    """Raised when downloading, verifying, or staging the Node 24 sidecar fails."""


def detect_host_target(
    *,
    system: str | None = None,
    machine: str | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """Resolve the Rust/Tauri target triple for the active host or cross-build env."""
    source_env = os.environ if env is None else env
    for var in ("TAURI_ENV_TARGET_TRIPLE", "CARGO_BUILD_TARGET"):
        override = source_env.get(var, "").strip()
        if override:
            if override not in NODE_SIDECAR_TARGETS:
                raise SidecarStagingError(
                    f"Unsupported Desktop Node sidecar target from {var}: {override!r}"
                )
            return override

    resolved_system = (platform.system() if system is None else system).strip().lower()
    resolved_machine = (platform.machine() if machine is None else machine).strip().lower()
    arch_map = {
        "arm64": "aarch64",
        "aarch64": "aarch64",
        "x86_64": "x86_64",
        "amd64": "x86_64",
    }
    arch = arch_map.get(resolved_machine)
    if resolved_system == "darwin" and arch in {"aarch64", "x86_64"}:
        return f"{arch}-apple-darwin"
    if resolved_system == "linux" and arch in {"aarch64", "x86_64"}:
        return f"{arch}-unknown-linux-gnu"
    if resolved_system == "windows" and arch in {"aarch64", "x86_64"}:
        return f"{arch}-pc-windows-msvc"
    raise SidecarStagingError(
        f"Unsupported Desktop Node sidecar host platform: system={resolved_system!r}, "
        f"machine={resolved_machine!r}"
    )


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _validate_https_url(url: str) -> None:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or not parsed.netloc:
        raise SidecarStagingError(
            f"Refusing non-HTTPS Node sidecar download URL: {url!r}"
        )


class _HttpsOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse HTTP redirects that downgrade or escape HTTPS."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        _validate_https_url(resolved)
        return super().redirect_request(req, fp, code, msg, headers, resolved)


def _canonical_archive_member_path(raw_name: str, *, archive_name: str) -> str:
    """Validate that an archive member uses a safe relative POSIX path."""
    if not raw_name or "\x00" in raw_name or "\\" in raw_name:
        raise SidecarStagingError(
            f"Archive {archive_name} contains unsafe member path {raw_name!r}"
        )
    if raw_name in {".", "./"}:
        return ""
    if raw_name.startswith("/"):
        raise SidecarStagingError(
            f"Archive {archive_name} contains absolute member path {raw_name!r}"
        )
    # Only strip a single explicit `./` root prefix (never `lstrip("./")`,
    # which would silently collapse `../` traversal or leading slashes).
    trimmed = raw_name.removeprefix("./").removesuffix("/")
    if not trimmed:
        raise SidecarStagingError(
            f"Archive {archive_name} contains unsafe member path {raw_name!r}"
        )
    parts = trimmed.split("/")
    if any(part in {"", ".", ".."} for part in parts) or ":" in parts[0]:
        raise SidecarStagingError(
            f"Archive {archive_name} contains unsafe member path {raw_name!r}"
        )
    return "/".join(parts)


def _download_verified_archive(
    spec: NodeSidecarTarget,
    cache_dir: Path,
    *,
    base_url: str = NODE_DIST_BASE_URL,
) -> Path:
    cache_dir.mkdir(parents=True, exist_ok=True)
    cached = cache_dir / spec.archive_name
    if cached.is_symlink():
        raise SidecarStagingError(f"Refusing symlink in Node sidecar cache: {cached}")
    if cached.is_file() and sha256_file(cached) == spec.archive_sha256:
        return cached

    url = f"{base_url.rstrip('/')}/v{BUNDLED_NODE_VERSION}/{spec.archive_name}"
    _validate_https_url(url)

    fd, raw_tmp = tempfile.mkstemp(prefix=f".{spec.archive_name}.", dir=cache_dir)
    tmp_path = Path(raw_tmp)
    try:
        hasher = hashlib.sha256()
        with os.fdopen(fd, "wb") as output:
            fd = -1
            request = urllib.request.Request(
                url,
                headers={"User-Agent": "loopx-desktop-node-sidecar/1"},
            )
            opener = urllib.request.build_opener(_HttpsOnlyRedirectHandler())
            with opener.open(request, timeout=DOWNLOAD_TIMEOUT_SECONDS) as response:
                _validate_https_url(response.geturl())
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    hasher.update(chunk)
                    output.write(chunk)
        actual_sha = hasher.hexdigest()
        if actual_sha != spec.archive_sha256:
            raise SidecarStagingError(
                f"SHA-256 mismatch for {spec.archive_name}: "
                f"expected {spec.archive_sha256}, observed {actual_sha}"
            )
        tmp_path.replace(cached)
    except BaseException:
        if fd >= 0:
            os.close(fd)
        tmp_path.unlink(missing_ok=True)
        raise
    return cached


def _extract_node_binary(
    archive: Path,
    spec: NodeSidecarTarget,
    destination_file: Path,
) -> str:
    """Safely extract only the exact Node binary member and return its SHA-256."""
    hasher = hashlib.sha256()
    if spec.archive_name.endswith(".zip"):
        try:
            with zipfile.ZipFile(archive, "r") as zf:
                zip_matches: list[zipfile.ZipInfo] = []
                for entry in zf.infolist():
                    normalized = _canonical_archive_member_path(
                        entry.filename, archive_name=archive.name
                    )
                    if normalized == spec.member_relpath:
                        zip_matches.append(entry)
                if not zip_matches:
                    raise SidecarStagingError(
                        f"Archive {archive.name} missing expected binary {spec.member_relpath!r}"
                    )
                if len(zip_matches) > 1:
                    raise SidecarStagingError(
                        f"Archive {archive.name} contains duplicate entries for {spec.member_relpath!r}"
                    )
                info = zip_matches[0]
                mode = (info.external_attr >> 16) & 0o170000
                if info.is_dir() or mode not in (0, stat.S_IFREG):
                    raise SidecarStagingError(
                        f"Archive entry {spec.member_relpath!r} is not a regular file"
                    )
                with zf.open(info, "r") as source, destination_file.open("wb") as target:
                    while True:
                        chunk = source.read(1024 * 1024)
                        if not chunk:
                            break
                        hasher.update(chunk)
                        target.write(chunk)
        except zipfile.BadZipFile as exc:
            raise SidecarStagingError(
                f"Corrupt ZIP archive {archive.name}: {exc}"
            ) from exc
    elif spec.archive_name.endswith((".tar.gz", ".tar.xz")):
        try:
            with tarfile.open(archive, "r:*") as tf:
                tar_matches: list[tarfile.TarInfo] = []
                for member in tf.getmembers():
                    normalized = _canonical_archive_member_path(
                        member.name, archive_name=archive.name
                    )
                    if normalized == spec.member_relpath:
                        tar_matches.append(member)
                if not tar_matches:
                    raise SidecarStagingError(
                        f"Archive {archive.name} missing expected binary {spec.member_relpath!r}"
                    )
                if len(tar_matches) > 1:
                    raise SidecarStagingError(
                        f"Archive {archive.name} contains duplicate entries for {spec.member_relpath!r}"
                    )
                matched = tar_matches[0]
                if (
                    matched.issym()
                    or matched.islnk()
                    or matched.type not in (tarfile.REGTYPE, tarfile.AREGTYPE)
                ):
                    raise SidecarStagingError(
                        f"Archive entry {spec.member_relpath!r} is not a regular file "
                        f"(type={matched.type!r})"
                    )
                extracted = tf.extractfile(matched)
                if extracted is None:
                    raise SidecarStagingError(
                        f"Unable to read {spec.member_relpath!r} from {archive.name}"
                    )
                with extracted as source, destination_file.open("wb") as target:
                    while True:
                        chunk = source.read(1024 * 1024)
                        if not chunk:
                            break
                        hasher.update(chunk)
                        target.write(chunk)
        except (tarfile.TarError, EOFError) as exc:
            raise SidecarStagingError(
                f"Corrupt tar archive {archive.name}: {exc}"
            ) from exc
    else:
        raise SidecarStagingError(f"Unsupported archive format: {spec.archive_name!r}")

    if not spec.is_windows:
        destination_file.chmod(0o755)
    if sys.platform == "darwin" and shutil.which("xattr"):
        subprocess.run(
            ["xattr", "-d", "com.apple.quarantine", str(destination_file)],
            check=False,
            capture_output=True,
        )
    return hasher.hexdigest()


def verify_staged_binary_version(binary_path: Path, expected_version: str = BUNDLED_NODE_VERSION) -> str:
    """Execute ``<binary> --version`` and require exact pinned version & floor compliance."""
    env = os.environ.copy()
    env.pop("NODE_OPTIONS", None)
    try:
        completed = subprocess.run(
            [str(binary_path), "--version"],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=VERSION_CHECK_TIMEOUT_SECONDS,
            env=env,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise SidecarStagingError(
            f"Failed to execute staged Node sidecar {binary_path}: {exc}"
        ) from exc
    if completed.returncode != 0:
        raise SidecarStagingError(
            f"Staged Node sidecar {binary_path} exited {completed.returncode}: "
            f"{completed.stderr.strip()}"
        )
    observed = completed.stdout.strip()
    expected_banner = f"v{expected_version}"
    if observed != expected_banner:
        raise SidecarStagingError(
            f"Staged Node sidecar reported {observed!r}, expected {expected_banner!r}"
        )
    if not is_supported_node_version(observed):
        raise SidecarStagingError(
            f"Staged Node sidecar {observed!r} does not satisfy minimum floor "
            f"{MINIMUM_NODE_VERSION_TEXT}"
        )
    return observed


def _manifest_matches_staged(
    binary_path: Path,
    manifest_path: Path,
    spec: NodeSidecarTarget,
) -> bool:
    if (
        binary_path.is_symlink()
        or manifest_path.is_symlink()
        or not binary_path.is_file()
        or not manifest_path.is_file()
    ):
        return False
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    if not isinstance(manifest, dict):
        return False
    expected_fields = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "node_version": BUNDLED_NODE_VERSION,
        "minimum_node_version": MINIMUM_NODE_VERSION_TEXT,
        "target_triple": spec.target_triple,
        "archive_name": spec.archive_name,
        "archive_sha256": spec.archive_sha256,
        "binary_filename": spec.staged_filename,
    }
    for key, expected in expected_fields.items():
        if manifest.get(key) != expected:
            return False
    binary_sha = manifest.get("binary_sha256")
    if (
        not isinstance(binary_sha, str)
        or len(binary_sha) != 64
        or any(ch not in "0123456789abcdef" for ch in binary_sha)
    ):
        return False
    if sha256_file(binary_path) != binary_sha:
        return False
    return spec.is_windows or os.name == "nt" or (binary_path.lstat().st_mode & 0o111) != 0


def stage_sidecar(
    root: Path,
    *,
    target_triple: str | None = None,
    archive_override: Path | None = None,
    cache_dir: Path | None = None,
    base_url: str = NODE_DIST_BASE_URL,
    verify_only: bool = False,
    skip_exec_verify: bool = False,
    targets: Mapping[str, NodeSidecarTarget] = NODE_SIDECAR_TARGETS,
) -> Path:
    """Download/verify (or verify existing) and atomically stage the Node 24 sidecar."""
    if not is_supported_node_version(BUNDLED_NODE_VERSION):
        raise SidecarStagingError(
            f"Pinned BUNDLED_NODE_VERSION {BUNDLED_NODE_VERSION!r} is below "
            f"MINIMUM_NODE_VERSION {MINIMUM_NODE_VERSION_TEXT!r}"
        )

    resolved_target = target_triple or detect_host_target()
    spec = targets.get(resolved_target)
    if spec is None:
        raise SidecarStagingError(
            f"Unsupported Desktop Node sidecar target: {resolved_target!r} "
            f"(supported: {', '.join(sorted(targets))})"
        )

    binaries_dir = root / "apps/desktop/loopx-control-plane/src-tauri/binaries"
    binary_path = binaries_dir / spec.staged_filename
    manifest_path = binaries_dir / spec.manifest_filename

    try:
        native_target = detect_host_target(env={})
    except SidecarStagingError:
        native_target = None
    can_exec_verify = (not skip_exec_verify) and (native_target == spec.target_triple)

    if verify_only:
        if not _manifest_matches_staged(binary_path, manifest_path, spec):
            raise SidecarStagingError(
                f"Staged Node sidecar missing or checksum mismatch at {binary_path}"
            )
        if can_exec_verify:
            verify_staged_binary_version(binary_path)
        return binary_path

    binaries_dir.mkdir(parents=True, exist_ok=True)
    lock_path = root / ".local/desktop-node-sidecar"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_file_lock(lock_path, operation="desktop-node-sidecar"):
        if _manifest_matches_staged(binary_path, manifest_path, spec):
            if can_exec_verify:
                verify_staged_binary_version(binary_path)
            return binary_path

        if archive_override is not None:
            archive_path = archive_override.resolve()
            if not archive_path.is_file():
                raise SidecarStagingError(f"Provided archive does not exist: {archive_path}")
            observed_sha = sha256_file(archive_path)
            if observed_sha != spec.archive_sha256:
                raise SidecarStagingError(
                    f"SHA-256 mismatch for local archive {archive_path.name}: "
                    f"expected {spec.archive_sha256}, observed {observed_sha}"
                )
        else:
            env_cache = os.environ.get("LOOPX_DESKTOP_NODE_CACHE_DIR", "").strip()
            resolved_cache = (
                cache_dir
                if cache_dir is not None
                else (Path(env_cache) if env_cache else root / ".local/desktop-node-cache")
            )
            archive_path = _download_verified_archive(spec, resolved_cache, base_url=base_url)

        with tempfile.TemporaryDirectory(prefix=".node-sidecar-", dir=binaries_dir) as raw_tmp:
            tmp_dir = Path(raw_tmp)
            staged_tmp = tmp_dir / spec.staged_filename
            binary_sha = _extract_node_binary(archive_path, spec, staged_tmp)
            if can_exec_verify:
                verify_staged_binary_version(staged_tmp)
            manifest = {
                "schema_version": MANIFEST_SCHEMA_VERSION,
                "node_version": BUNDLED_NODE_VERSION,
                "minimum_node_version": MINIMUM_NODE_VERSION_TEXT,
                "target_triple": spec.target_triple,
                "archive_name": spec.archive_name,
                "archive_sha256": spec.archive_sha256,
                "binary_filename": spec.staged_filename,
                "binary_sha256": binary_sha,
            }
            manifest_tmp = tmp_dir / spec.manifest_filename
            manifest_tmp.write_text(
                json.dumps(manifest, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            staged_tmp.replace(binary_path)
            manifest_tmp.replace(manifest_path)

    return binary_path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--target",
        default=None,
        help="Rust/Tauri target triple (defaults to host platform or TAURI_ENV_TARGET_TRIPLE).",
    )
    parser.add_argument(
        "--archive",
        type=Path,
        default=None,
        help="Use a pre-downloaded local Node.js archive (still SHA-256 verified).",
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=None,
        help="Directory to cache verified Node.js archives.",
    )
    parser.add_argument(
        "--base-url",
        default=NODE_DIST_BASE_URL,
        help=f"HTTPS mirror base URL (default: {NODE_DIST_BASE_URL}).",
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="Verify that the staged Node 24 sidecar and manifest are valid without downloading.",
    )
    parser.add_argument(
        "--skip-exec-verify",
        action="store_true",
        help="Skip running `<staged-node> --version` (useful for cross-platform staging).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = Path(__file__).resolve().parents[1]
    try:
        staged = stage_sidecar(
            root,
            target_triple=args.target,
            archive_override=args.archive,
            cache_dir=args.cache_dir,
            base_url=args.base_url,
            verify_only=args.verify_only,
            skip_exec_verify=args.skip_exec_verify,
        )
    except SidecarStagingError as exc:
        print(f"desktop_node_sidecar error: {exc}", file=sys.stderr)
        return 1
    print(f"Prepared Node {BUNDLED_NODE_VERSION} Desktop sidecar: {staged}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
