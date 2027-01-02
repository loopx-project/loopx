from __future__ import annotations

from datetime import datetime, timezone
from importlib.metadata import Distribution, PackageNotFoundError, distribution
import hashlib
import json
import os
from pathlib import Path
from typing import Any

from . import __version__
from .control_plane.content_digest import BARE_SHA256_PATTERN
from .doctor_git import GitSourceState, git_source_metadata
from .python_install_owner import (
    CLI_COMPAT_DISTRIBUTION,
    CORE_RUNTIME_COMPANION_DISTRIBUTIONS,
    distribution_recorded_files,
    installed_loopx_distribution,
    is_distribution_artifact,
    read_editable_direct_url,
)


RELEASE_MANIFEST_SCHEMA_VERSION = "loopx_release_manifest_v0"
RELEASE_MANIFEST_FILENAME = "release.json"
PACKAGE_VERSION_SOURCE = "loopx.__version__"
RUNTIME_IDENTITY_SCHEMA_VERSION = "loopx_runtime_identity_v1"


def release_version_tag(version: str | None = None) -> str | None:
    selected = __version__ if version is None else version
    if not isinstance(selected, str):
        return None
    text = selected.strip()
    if not text:
        return None
    return text if text.startswith("v") else f"v{text}"


def package_release_metadata() -> dict[str, str | None]:
    return {
        "name": "loopx",
        "version": __version__,
        "version_tag": release_version_tag(__version__),
        "version_source": PACKAGE_VERSION_SOURCE,
    }


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _hash_tree(root: Path) -> dict[str, Any]:
    if not root.exists():
        return {
            "available": False,
            "sha256": None,
            "file_count": 0,
            "reason": "path does not exist",
        }

    digest = hashlib.sha256()
    file_count = 0
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        relative = path.relative_to(root).as_posix()
        file_hash = _sha256_file(path)
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(file_hash.encode("ascii"))
        digest.update(b"\n")
        file_count += 1
    return {
        "available": True,
        "sha256": digest.hexdigest(),
        "file_count": file_count,
    }


def _manifest_source_metadata(source_root: Path | None) -> dict[str, Any]:
    if source_root is None:
        return {
            "git_commit": None,
            "git_ref": None,
            "git_dirty": None,
            "kind": None,
            "repo": None,
            "ref": None,
            "archive_url": None,
            "archive_sha256": None,
            "promotion_mode": None,
        }
    manifest_path = source_root.expanduser() / RELEASE_MANIFEST_FILENAME
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {
            "git_commit": None,
            "git_ref": None,
            "git_dirty": None,
            "kind": None,
            "repo": None,
            "ref": None,
            "archive_url": None,
            "archive_sha256": None,
            "promotion_mode": None,
        }
    source = manifest.get("source") if isinstance(manifest, dict) else None
    if not isinstance(source, dict):
        return {
            "git_commit": None,
            "git_ref": None,
            "git_dirty": None,
            "kind": None,
            "repo": None,
            "ref": None,
            "archive_url": None,
            "archive_sha256": None,
            "promotion_mode": None,
        }
    return {
        "git_commit": source.get("git_commit"),
        "git_ref": source.get("git_ref") or source.get("ref"),
        "git_dirty": source.get("git_dirty"),
        "kind": source.get("kind"),
        "repo": source.get("repo"),
        "ref": source.get("ref"),
        "archive_url": source.get("archive_url"),
        "archive_sha256": source.get("archive_sha256"),
        "promotion_mode": source.get("promotion_mode"),
    }


def _source_metadata(source_root: Path | None) -> dict[str, Any]:
    git_metadata, git_state = git_source_metadata(source_root)
    git_metadata.pop("root")
    if git_state is not GitSourceState.ABSENT:
        # A checkout with a `.git` of its own is its own source of truth. When
        # Git cannot answer this run, the `release.json` next to it describes an
        # earlier install, so it must not be written back as this one: an
        # unanswered read stays unknown instead of claiming the old commit.
        return {
            **git_metadata,
            "kind": None,
            "repo": None,
            "ref": None,
            "archive_url": None,
            "archive_sha256": None,
            "promotion_mode": None,
        }
    return _manifest_source_metadata(source_root)


def build_release_manifest(
    *,
    release_root: Path,
    release_id: str,
    source_root: Path | None = None,
    installed_at: str | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    source_env = env or os.environ
    source_metadata = _source_metadata(source_root)
    resolved_source_git_commit = source_env.get("LOOPX_RESOLVED_SOURCE_GIT_COMMIT")
    archive_url = source_env.get("LOOPX_ARCHIVE_URL") or source_metadata.get("archive_url")
    archive_sha256 = source_env.get("LOOPX_ARCHIVE_SHA256") or source_metadata.get("archive_sha256")
    repo = source_env.get("LOOPX_REPO") or source_metadata.get("repo")
    ref = source_env.get("LOOPX_UPDATE_CHANNEL") or source_env.get("LOOPX_REF") or source_metadata.get("ref")
    source_kind = "github_archive" if archive_url else (source_metadata.get("kind") or "local_checkout")
    promotion_mode = source_env.get("LOOPX_PROMOTION_MODE") or source_metadata.get("promotion_mode")
    skills_root = release_root / "skills"
    skills: dict[str, Any] = {}
    if skills_root.exists():
        for skill_dir in sorted(item for item in skills_root.iterdir() if item.is_dir()):
            skills[skill_dir.name] = _hash_tree(skill_dir)
    skills_digest = hashlib.sha256(
        json.dumps(skills, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    return {
        "schema_version": RELEASE_MANIFEST_SCHEMA_VERSION,
        "release_id": release_id,
        "installed_at": installed_at or datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "package": package_release_metadata(),
        "source": {
            "kind": source_kind,
            "promotion_mode": promotion_mode,
            "repo": repo,
            "ref": ref,
            "git_commit": resolved_source_git_commit or source_metadata["git_commit"],
            "git_ref": source_metadata["git_ref"],
            "git_dirty": source_metadata["git_dirty"],
            "archive_url": archive_url,
            "archive_sha256": archive_sha256,
        },
        "skills": {
            "digest": skills_digest,
            "items": skills,
        },
    }


def write_release_manifest(
    *,
    release_root: Path,
    release_id: str,
    source_root: Path | None = None,
    installed_at: str | None = None,
    env: dict[str, str] | None = None,
) -> Path:
    manifest = build_release_manifest(
        release_root=release_root,
        release_id=release_id,
        source_root=source_root,
        installed_at=installed_at,
        env=env,
    )
    manifest_path = release_root / RELEASE_MANIFEST_FILENAME
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return manifest_path


def load_release_manifest(release_root: Path | None) -> dict[str, Any]:
    if release_root is None:
        return {
            "available": False,
            "path": None,
            "reason": "release root is not available",
            "manifest": None,
        }
    manifest_path = release_root / RELEASE_MANIFEST_FILENAME
    if not manifest_path.exists():
        return {
            "available": False,
            "path": str(manifest_path),
            "reason": "release manifest does not exist",
            "manifest": None,
        }
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {
            "available": False,
            "path": str(manifest_path),
            "reason": f"release manifest is unreadable: {exc}",
            "manifest": None,
        }
    if not isinstance(manifest, dict):
        return {
            "available": False,
            "path": str(manifest_path),
            "reason": "release manifest is not an object",
            "manifest": None,
        }
    return {
        "available": True,
        "path": str(manifest_path),
        "reason": None,
        "manifest": manifest,
    }


def release_runtime_identity(release_root: Path | None = None) -> dict[str, str | None]:
    """Return a public-safe identity for version-fencing local services.

    Installed snapshots carry an immutable release id and source revision. A
    source checkout has neither. Non-editable Python distributions instead
    carry a digest of their owned package files. This fences local service
    reuse.
    """

    root = release_root
    if root is None:
        configured_root = os.environ.get("LOOPX_RELEASE_ROOT")
        root = (
            Path(configured_root).expanduser().resolve()
            if configured_root
            else Path(__file__).resolve().parents[1]
        )
    loaded = load_release_manifest(root)
    manifest = loaded.get("manifest") if loaded.get("available") else None
    manifest = manifest if isinstance(manifest, dict) else {}
    identity = _manifest_runtime_identity(manifest)
    if not identity["release_id"] and root.resolve() == Path(__file__).resolve().parents[1]:
        fingerprint = _distribution_runtime_fingerprint()
        if fingerprint is not None:
            identity["package_fingerprint"] = fingerprint
    return identity


def installed_source_runtime_identity() -> dict[str, str | None] | None:
    """Read source provenance from the installed snapshot containing this module."""
    try:
        root = Path(__file__).resolve().parents[1]
        manifest = load_release_manifest(root).get("manifest")
        if (
            not isinstance(manifest, dict)
            or manifest.get("schema_version") != RELEASE_MANIFEST_SCHEMA_VERSION
            or manifest.get("release_id") != root.name
            or (root / ".git").exists()
        ):
            return None
    except (OSError, RuntimeError, UnicodeError):
        return None
    package, source = manifest.get("package"), manifest.get("source")
    if not isinstance(package, dict) or package.get("version") != __version__ or not isinstance(source, dict):
        return None
    archive_digest = source.get("archive_sha256")
    clean_archive = (
        source.get("git_dirty") is None
        and source.get("kind") == "github_archive"
        and isinstance(archive_digest, str)
        and BARE_SHA256_PATTERN.fullmatch(archive_digest) is not None
    )
    if source.get("git_dirty") is not False and not clean_archive:
        return None
    return _manifest_runtime_identity(manifest)


def _manifest_runtime_identity(manifest: dict[str, Any]) -> dict[str, str | None]:
    package = manifest.get("package")
    package = package if isinstance(package, dict) else {}
    source = manifest.get("source")
    source = source if isinstance(source, dict) else {}
    return {
        "schema_version": RUNTIME_IDENTITY_SCHEMA_VERSION,
        "package_version": (
            package.get("version")
            if isinstance(package.get("version"), str)
            else __version__
        ),
        "release_id": (
            manifest.get("release_id")
            if isinstance(manifest.get("release_id"), str)
            else None
        ),
        "source_revision": (
            source.get("git_commit")
            if isinstance(source.get("git_commit"), str)
            else None
        ),
    }


_CORE_COMPANION_DISTRIBUTIONS = (*CORE_RUNTIME_COMPANION_DISTRIBUTIONS, CLI_COMPAT_DISTRIBUTION)


def _owned_runtime_files(installed: Distribution) -> dict[str, Path]:
    editable_flag = read_editable_direct_url(installed)
    if editable_flag is None or editable_flag or installed.version != __version__:
        return {}
    entries = distribution_recorded_files(installed)
    if entries is None:
        return {}
    return {
        name: path
        for name, path in entries
        if name.startswith("loopx/") and is_distribution_artifact(Path(name))
    }


def _matches_runtime_inventory(package_root: Path, files: dict[str, Path]) -> bool:
    # Keep scan errors visible to the caller. Even ignored bytecode directories
    # must be inspected for links before accepting the installed tree.
    pending = [Path()]
    actual: set[str] = set()
    while pending:
        directory = pending.pop()
        with os.scandir(package_root / directory) as entries:
            for entry in entries:
                if entry.is_symlink():
                    return False
                if entry.is_dir(follow_symlinks=False):
                    pending.append(directory / entry.name)
                elif entry.is_file(follow_symlinks=False):
                    relative = directory / entry.name
                    if is_distribution_artifact(relative):
                        actual.add("loopx/" + relative.as_posix())
    return actual == files.keys()


def _distribution_runtime_fingerprint() -> str | None:
    """Hash the actual imported, RECORD-owned wheel contents, not RECORD hashes.

    Include verified, disjoint Core companion distributions when installed.
    Refuse editable, redirected, incomplete or ambiguous ownership. Bytecode
    caches are generated by Python and are not part of the installed artifact.
    """
    try:
        installed = installed_loopx_distribution(distribution)
        package_root = Path(__file__).resolve().parent
        files = _owned_runtime_files(installed)
        module = files.get("loopx/release_manifest.py")
        if module is None or module.resolve() != Path(__file__).resolve():
            return None
        if getattr(installed, "name", None) == "loopx-core":
            for name in _CORE_COMPANION_DISTRIBUTIONS:
                try:
                    companion = distribution(name)
                except PackageNotFoundError:
                    continue
                owned = _owned_runtime_files(companion)
                if not owned or files.keys() & owned.keys():
                    return None
                files.update(owned)
        if not _matches_runtime_inventory(package_root, files):
            return None
        digest = hashlib.sha256()
        for name, path in sorted(files.items()):
            expected = package_root.parent / name
            if ".." in Path(name).parts or path.is_symlink() or path.resolve() != expected:
                return None
            digest.update(name.encode("utf-8") + b"\0")
            digest.update(_sha256_file(path).encode("ascii") + b"\n")
        return "sha256:" + digest.hexdigest()
    except (PackageNotFoundError, OSError, ValueError, AttributeError, TypeError):
        return None


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Write a LoopX release manifest.")
    parser.add_argument("release_root")
    parser.add_argument("--release-id", required=True)
    parser.add_argument("--source-root")
    parser.add_argument("--installed-at")
    args = parser.parse_args(argv)
    write_release_manifest(
        release_root=Path(args.release_root),
        release_id=args.release_id,
        source_root=Path(args.source_root) if args.source_root else None,
        installed_at=args.installed_at,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
