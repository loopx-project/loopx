"""Workbench build evidence shared by source staging and standalone upgrades.

This owner only reads files. It does not run tools from the target checkout.
"""
from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
import hashlib
from itertools import islice
import json
import os
from pathlib import Path
import platform
import stat

RECEIPT = ".loopx-workbench-build.json"


def outputs(app: Path) -> list[Path]:
    # npm may also install a workspace-local dependency when versions differ.
    packages = app / "packages"
    if packages.is_symlink():
        raise ValueError("Workbench packages directory must be local")
    roots = [app]
    for package in sorted(packages.iterdir()):
        if package.is_symlink():
            raise ValueError("Workbench workspace directory must be local")
        if package.is_dir():
            roots.append(package)
    candidates = (directory / name for directory in roots for name in ("node_modules", "dist"))
    return [path for path in candidates if path.is_symlink() or path.exists()]


def file_digest(path: Path) -> bytes:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest()


def digest(
    root: Path, paths: list[Path], *, source: bool = False, parallel_files: bool = False,
    include_file_identity: bool = False,
) -> str:
    def visit(path: Path) -> Iterator[tuple[bytes, Path | None]]:
        relative = path.relative_to(root)
        info = path.lstat()
        mode = info.st_mode
        metadata = os.fsencode(relative) + b"\0" + str(mode).encode() + b"\0"
        if include_file_identity:
            # Local pytest resume must notice rebuilds even if the original bytes
            # return. Staging and upgrade digests must still match across copies.
            metadata += f"{info.st_dev}:{info.st_ino}:{info.st_mtime_ns}:{info.st_ctime_ns}\0".encode()
        if stat.S_ISLNK(mode):
            target = path.readlink()
            if target.is_absolute() or not path.resolve().is_relative_to(root):
                raise ValueError(f"Workbench link leaves staged application: {relative}")
            yield metadata + os.fsencode(target) + b"\0", None
        elif stat.S_ISDIR(mode):
            yield metadata, None
            for child in sorted(path.iterdir()):
                if source and child.name in {"node_modules", "dist", RECEIPT}:
                    continue
                yield from visit(child)
        elif stat.S_ISREG(mode):
            yield metadata, path
        else:
            raise ValueError(f"Unexpected Workbench file type: {relative}")

    result = hashlib.sha256()
    entries = (entry for path in paths for entry in visit(path))
    if parallel_files:
        # Overlap file opens on macOS while keeping the digest in traversal order.
        with ThreadPoolExecutor(max_workers=8) as pool:
            while batch := list(islice(entries, 64)):
                contents = pool.map(file_digest, (path for _, path in batch if path is not None))
                for metadata, path in batch:
                    result.update(metadata)
                    if path is not None:
                        result.update(next(contents))
    else:
        for metadata, path in entries:
            result.update(metadata)
            if path is not None:
                result.update(file_digest(path))
    return result.hexdigest()


def output_digest(app: Path) -> str:
    return digest(app, outputs(app), parallel_files=platform.system() == "Darwin")


def shared_source_digest(app: Path, manifest_app: Path) -> str:
    repo = app.parent.parent
    manifest = manifest_app / "node_modules/.loopx-web-inputs.json"
    if manifest.resolve() != manifest or not manifest.is_file():
        raise ValueError("Missing or invalid Workbench build input manifest")
    names = json.loads(manifest.read_text(encoding="utf-8"))
    if not isinstance(names, list):
        raise ValueError("Invalid Workbench build inputs")
    paths = []
    for name in names:
        if not isinstance(name, str) or Path(name).is_absolute() or ".." in Path(name).parts:
            raise ValueError("Invalid shared Workbench source path")
        path = repo / name
        if path.resolve() != path or not path.is_file():
            raise ValueError("Shared Workbench input must be a regular repository file")
        paths.append(path)
    return digest(repo, paths)


def standalone_evidence(app: Path, revision: str) -> dict[str, str]:
    """Cover the built UI, daemon, dependencies and Vite's shared input list."""
    app = app.resolve()
    return {
        # Reuse already requires a clean Git checkout at this revision.
        # Leave unrelated ignored files outside the build unexamined.
        "revision": revision,
        "shared_source": shared_source_digest(app, app),
        "outputs": output_digest(app),
    }


def standalone_matches(app: Path, revision: str) -> bool:
    path = app.parent.parent / ".git" / RECEIPT
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            return False
        saved = json.loads(path.read_text(encoding="utf-8"))
        return (isinstance(saved, dict) and saved.get("revision") == revision
                and saved == standalone_evidence(app, revision))
    except (OSError, ValueError, RuntimeError):
        return False
