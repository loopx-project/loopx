"""Integrity and source freshness for the generated, packaged Chat frontend."""

from __future__ import annotations

import hashlib
import json
import os
import re
from fnmatch import fnmatch
from pathlib import Path, PurePosixPath
# Absolute by necessity: setup.py and the two build scripts exec this module by file
# path, so there is no package context for a relative import. Each of those loaders puts
# the checkout root on sys.path before exec'ing it, which is what keeps a source build
# working when LoopX is not installed.
from loopx.control_plane.content_digest import BARE_SHA256_PATTERN

MANIFEST = "bundle-manifest.json"
CHAT_BUNDLE_SCHEMA_VERSION = "loopx_chat_bundle_v1"
LEGACY_DASHBOARD_CANDIDATES = (
    "deprecated/dashboard",
    "apps/presentation/dashboard",
)
_DASHBOARD_SUBROOTS = ("src", "chat", "public")
_DASHBOARD_FILES = (
    "package.json",
    "package-lock.json",
    "repo-root-anchor.mjs",
    "vite.chat.config.ts",
    "tsconfig.json",
)
_SHARED_CONTRACT_FILES = (
    "loopx/hosts/zcode_goal_mode/contract.ts",
    "loopx/hosts/zcode_goal_mode/contract.json",
)
SOURCE_ROOTS = tuple(f"apps/presentation/dashboard/{sub}" for sub in _DASHBOARD_SUBROOTS)
SOURCE_FILES = (
    *(f"apps/presentation/dashboard/{name}" for name in _DASHBOARD_FILES),
    *_SHARED_CONTRACT_FILES,
)
BUILD_HELP = (
    "Run npm ci and npm run build:chat in the legacy dashboard directory "
    "(apps/presentation/dashboard or deprecated/dashboard), or reinstall a complete LoopX package."
)
# The OAR npm runtime is a build-owned distribution payload verified separately by
# ``loopx.hosts.oar_distribution.validate_oar_bundle`` against its own manifest.
# Installed releases carry it and checkouts may not; hashing it as Chat source
# made an archive install look stale against a clean checkout.
PACKAGED_DEPENDENCY_DIRECTORY = "loopx/control_plane/oar/node_modules"
PACKAGED_DEPENDENCY_MANIFEST = "loopx/control_plane/oar/npm-runtime-manifest.json"


def legacy_dashboard_relpath(root: Path) -> str:
    """Resolve the legacy dashboard directory across its active and deprecated locations."""
    for candidate in LEGACY_DASHBOARD_CANDIDATES:
        if (root / candidate / "package.json").is_file():
            return candidate
    return LEGACY_DASHBOARD_CANDIDATES[-1]


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def source_digest(path: Path, content: bytes | None = None) -> str:
    # Git may check text out with CRLF on Windows; binary assets remain exact.
    data = path.read_bytes() if content is None else content
    if path.name == ".gitkeep" or path.suffix in {
        ".ts",
        ".tsx",
        ".js",
        ".mjs",
        ".json",
        ".html",
        ".css",
        ".svg",
        ".webmanifest",
        ".py",
    }:
        data = data.replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()


def source_inputs(root: Path) -> dict[str, str]:
    dashboard_rel = legacy_dashboard_relpath(root)
    source_files = (
        *(f"{dashboard_rel}/{name}" for name in _DASHBOARD_FILES),
        *_SHARED_CONTRACT_FILES,
    )
    source_roots = tuple(f"{dashboard_rel}/{sub}" for sub in _DASHBOARD_SUBROOTS)
    paths = [root / name for name in source_files]
    for name in source_roots:
        paths.extend(
            path
            for path in (root / name).rglob("*")
            if path.is_file() and path.name != ".gitkeep"
            and not path.name.endswith(".local.json")
        )
    # Shared typed contracts imported by the frontend are build inputs too.
    packaged_dependencies = root / PACKAGED_DEPENDENCY_DIRECTORY
    packaged_manifest = root / PACKAGED_DEPENDENCY_MANIFEST
    for directory, subdirectories, filenames in os.walk(root / "loopx/control_plane"):
        parent = Path(directory)
        if parent == packaged_dependencies.parent and packaged_dependencies.name in subdirectories:
            subdirectories.remove(packaged_dependencies.name)
        paths.extend(
            parent / name for name in filenames if fnmatch(name, "*.ts") or fnmatch(name, "*.json")
        )
    paths.append(root / "scripts/chat_bundle.py")
    paths.append(root / "loopx/presentation/chat_bundle.py")
    return {
        path.relative_to(root).as_posix(): source_digest(path)
        for path in sorted(paths)
        if path != packaged_manifest and path.is_file()
    }


def runtime_source_root(root: Path) -> Path | None:
    """Return the frontend source root when live source-freshness checks apply.

    Immutable installed releases carry a `release.json` manifest with a
    non-empty `release_id` and no `.git` checkout marker; they already passed
    build-time source verification and skip redundant 700+ file source hashing
    at server startup while keeping full served-bundle digest checks.
    """
    resolved = root.expanduser().resolve()
    if (resolved / ".git").exists():
        return resolved
    try:
        manifest = json.loads((resolved / "release.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return resolved
    release_id = manifest.get("release_id") if isinstance(manifest, dict) else None
    if isinstance(release_id, str) and release_id.strip():
        return None
    return resolved


def safe_relative(value: str) -> bool:
    if not isinstance(value, str):
        return False
    path = PurePosixPath(value)
    return (
        bool(value)
        and not path.is_absolute()
        and ".." not in path.parts
        and "\\" not in value
        and ":" not in value
        and "\0" not in value
        and str(path) == value
    )


def validate_bundle(bundle: Path, *, source_root: Path | None = None) -> dict:
    try:
        manifest = json.loads((bundle / MANIFEST).read_text(encoding="utf-8"))
        if (
            not isinstance(manifest, dict)
            or manifest.get("schema_version") != CHAT_BUNDLE_SCHEMA_VERSION
        ):
            raise ValueError("unsupported bundle manifest")
        files = manifest["files"]
        if (
            not isinstance(files, dict)
            or not {"index.html", "manifest.webmanifest", "asset-retention.json"}
            <= files.keys()
        ):
            raise ValueError("incomplete bundle")
        actual = {
            p.relative_to(bundle).as_posix()
            for p in bundle.rglob("*")
            if p.is_file() and p.relative_to(bundle).as_posix() != MANIFEST
        }
        if actual != files.keys():
            raise ValueError("bundle file inventory changed")
        for name, expected in files.items():
            if (
                not safe_relative(name)
                or not isinstance(expected, str)
                or not BARE_SHA256_PATTERN.fullmatch(expected)
            ):
                raise ValueError("invalid bundle witness")
            path = bundle / name
            if (
                path.is_symlink()
                or any(
                    (bundle / Path(*PurePosixPath(name).parts[:i])).is_symlink()
                    for i in range(1, len(PurePosixPath(name).parts) + 1)
                )
                or digest(path) != expected
            ):
                raise ValueError(f"bundle file changed: {name}")
        current = manifest["current_assets"]
        retention = json.loads(
            (bundle / "asset-retention.json").read_text(encoding="utf-8")
        )
        generations = retention["generations"]
        if not isinstance(generations, list) or any(
            not isinstance(g, list)
            or not g
            or any(
                not isinstance(n, str)
                or not safe_relative(n)
                or not n.startswith("assets/")
                for n in g
            )
            or len(g) != len(set(g))
            for g in generations
        ):
            raise ValueError("invalid asset generation entries")
        if (
            retention.get("schema_version") != "loopx_chat_asset_retention_v1"
            or not 1 <= len(generations) <= 2
            or generations[0] != current
        ):
            raise ValueError("invalid asset generations")
        if set().union(*(set(g) for g in generations)) != {
            name for name in files if name.startswith("assets/")
        }:
            raise ValueError("asset retention is incomplete")
        entries = re.findall(
            r'(?:src|href)="/chat/(assets/[^\"]+)"',
            (bundle / "index.html").read_text(encoding="utf-8"),
        )
        if not entries or not set(entries) <= set(current):
            raise ValueError("entry references missing assets")
        if (
            source_root is not None
            and (source_root / legacy_dashboard_relpath(source_root) / "package.json").is_file()
        ):
            if manifest.get("source_files") != source_inputs(source_root):
                raise ValueError("frontend source changed since the last build")
        return manifest
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise RuntimeError(
            f"LoopX Chat bundle is missing, stale or invalid: {error}. {BUILD_HELP}"
        ) from error
