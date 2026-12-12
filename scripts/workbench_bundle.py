"""Prepare the Workbench runtime inside a private, not-yet-active source release."""
from __future__ import annotations

import argparse
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
import hashlib
from itertools import islice
import json
import os
from pathlib import Path
import platform
import shutil
import stat
import subprocess

RECEIPT = ".loopx-workbench-build.json"
# The browser runs bundled assets. Only the daemon and its shipped extensions load npm
# packages at run time; npm resolves their complete production dependency graph.
RUNTIME_WORKSPACES = ["packages/daemon", "packages/ext-*", "packages/extension-api"]
REQUIRED = ("node_modules", "packages/daemon/dist/index.js", "packages/daemon/dist/daemon-main.js",
            "packages/daemon/dist/workbench-lifecycle.js", "packages/web/dist/index.html")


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


def digest(root: Path, paths: list[Path], *, source: bool = False, parallel_files: bool = False) -> str:
    def visit(path: Path) -> Iterator[tuple[bytes, Path | None]]:
        relative = path.relative_to(root)
        mode = path.lstat().st_mode
        metadata = os.fsencode(relative) + b"\0" + str(mode).encode() + b"\0"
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
    names = json.loads(manifest.read_text())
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


def copy_regular(src: str, dst: str) -> str:
    if not stat.S_ISREG(os.lstat(src).st_mode):
        raise ValueError("Unexpected Workbench output file type")
    return shutil.copy2(src, dst)


def clone_workbench_modules(src: Path, dst: Path) -> bool:
    if src.stat().st_dev != dst.parent.stat().st_dev:
        return False
    workers = 4
    entries = sorted(src.iterdir())
    if len(entries) < workers:
        return False
    dst.mkdir()

    def clone_group(group: list[Path]) -> bool:
        command = ["cp", "-cRP", *map(str, group), str(dst)]
        return subprocess.run(command, capture_output=True).returncode == 0

    # Each worker owns different entries. Join them before removing a failed copy.
    groups = [entries[index::workers] for index in range(workers)]
    try:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            copied = all(pool.map(clone_group, groups))
        if copied:
            shutil.copystat(src, dst, follow_symlinks=False)
            return True
    except OSError:
        pass
    shutil.rmtree(dst)
    return False


def reuse(app: Path, previous: Path, inputs: dict) -> bool:
    copied = []
    created_parents = []
    try:
        receipt_path = previous / RECEIPT
        if not stat.S_ISREG(receipt_path.lstat().st_mode):
            return False
        receipt_text = receipt_path.read_text()
        receipt = json.loads(receipt_text)
        if receipt["inputs"] != inputs or receipt["shared_source"] != shared_source_digest(app, previous):
            return False
        for src in outputs(previous):
            dst = app / src.relative_to(previous)
            if src.resolve() != src or not src.is_dir() or dst.parent.resolve() != dst.parent:
                raise ValueError("Expected local Workbench output directories")
            if not dst.parent.exists():
                dst.parent.mkdir()
                created_parents.append(dst.parent)
            copied.append(dst)
            if platform.system() == "Darwin":
                # Recursive physical copy preserves links; APFS clones are independent.
                if src == previous / "node_modules" and clone_workbench_modules(src, dst):
                    continue
                if subprocess.run(["cp", "-cRP", str(src), str(dst)], capture_output=True).returncode == 0:
                    continue
                if dst.exists():
                    shutil.rmtree(dst)
            shutil.copytree(src, dst, symlinks=True, copy_function=copy_regular)
        # Verify the generation that will actually run, even if the old one changed during copy.
        if (not all((app / name).exists() for name in REQUIRED)
                or receipt["outputs"] != output_digest(app)
                or receipt["shared_source"] != shared_source_digest(app, app)):
            raise ValueError("Copied Workbench runtime failed verification")
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        for path in copied:
            if path.exists():
                shutil.rmtree(path)
        for parent in created_parents:
            parent.rmdir()
        return False
    (app / RECEIPT).write_text(receipt_text)
    return True


def prune_build_dependencies(app: Path) -> None:
    # Use npm's workspace resolver on the already installed tree, including native modules.
    # This is private staging. Keep the source manifest for future builds and diagnostics.
    manifest = app / "package.json"
    original = manifest.read_bytes()
    package = json.loads(original)
    package["workspaces"] = RUNTIME_WORKSPACES
    try:
        manifest.write_text(json.dumps(package))
        subprocess.run(
            ["npm", "prune", "--omit=dev", "--offline", "--ignore-scripts", "--no-save",
             "--no-audit", "--no-fund"],
            cwd=app, check=True,
        )
    finally:
        manifest.write_bytes(original)


def prepare(app: Path, previous: Path | None) -> None:
    if app.is_symlink() or app.parent.is_symlink():
        raise ValueError("Workbench build requires a local staging directory")
    app = app.resolve()
    # The installer owns this fresh staging directory. Never mix build generations.
    if outputs(app):
        raise ValueError("Expected a clean Workbench staging directory")
    (app / RECEIPT).unlink(missing_ok=True)  # Do not follow a receipt copied from the checkout.
    inputs = {
        "source": digest(app, [app], source=True),
        "runtime_workspaces": RUNTIME_WORKSPACES,
        "node": subprocess.check_output(
            ["node", "-p", "JSON.stringify([process.version,process.platform,process.arch])"], text=True,
        ).strip(),
        "npm": subprocess.check_output(["npm", "--version"], text=True).strip(),
    }
    if previous is not None:
        previous = previous.resolve()
    if previous and reuse(app, previous, inputs):
        print("Workbench runtime reused and verified")
        return
    subprocess.run(["npm", "ci", "--include=dev", "--prefer-offline", "--no-audit", "--no-fund"], cwd=app, check=True)
    subprocess.run(["npm", "run", "build"], cwd=app, check=True,
                   env={**os.environ, "LOOPX_WORKBENCH_RELEASE_BUILD": "1"})
    prune_build_dependencies(app)
    if not all((app / name).exists() for name in REQUIRED):
        raise ValueError("Incomplete Workbench runtime after build")
    receipt = {
        "inputs": inputs,
        "shared_source": shared_source_digest(app, app),
        "outputs": output_digest(app),
    }
    (app / RECEIPT).write_text(json.dumps(receipt) + "\n")
    print("Workbench runtime built and verified")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", type=Path)
    parser.add_argument("--previous", type=Path)
    args = parser.parse_args()
    prepare(args.app, args.previous)
