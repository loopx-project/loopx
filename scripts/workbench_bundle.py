"""Prepare the Workbench runtime inside a private, not-yet-active source release."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import stat
import subprocess

RECEIPT = ".loopx-workbench-build.json"
REQUIRED = ("node_modules", "packages/daemon/dist/index.js",
            "packages/daemon/dist/workbench-lifecycle.js", "packages/web/dist/index.html")


def outputs(app: Path) -> list[Path]:
    # npm may also install a workspace-local dependency when versions differ.
    roots = [app, *sorted((app / "packages").iterdir())]
    return [directory / name for directory in roots if directory.is_dir()
            for name in ("node_modules", "dist") if (directory / name).exists()]


def digest(root: Path, paths: list[Path], *, source: bool = False) -> str:
    result = hashlib.sha256()

    def visit(path: Path) -> None:
        relative = path.relative_to(root)
        mode = path.lstat().st_mode
        result.update(os.fsencode(relative) + b"\0" + str(mode).encode() + b"\0")
        if stat.S_ISLNK(mode):
            target = path.readlink()
            if target.is_absolute() or not path.resolve().is_relative_to(root):
                raise ValueError(f"Workbench link leaves staged application: {relative}")
            result.update(os.fsencode(target) + b"\0")
        elif stat.S_ISDIR(mode):
            for child in sorted(path.iterdir()):
                if source and child.name in {"node_modules", "dist", RECEIPT}:
                    continue
                visit(child)
        elif stat.S_ISREG(mode):
            with path.open("rb") as stream:
                result.update(hashlib.file_digest(stream, "sha256").digest())
        else:
            raise ValueError(f"Unexpected Workbench file type: {relative}")

    for path in paths:
        visit(path)
    return result.hexdigest()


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


def verified(app: Path, inputs: dict, source_app: Path) -> bool:
    try:
        receipt = json.loads((app / RECEIPT).read_text())
        return (
            receipt["inputs"] == inputs
            and all((app / name).exists() for name in REQUIRED)
            and receipt["outputs"] == digest(app, outputs(app))
            and receipt["shared_source"] == shared_source_digest(source_app, app)
        )
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        return False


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
        "node": subprocess.check_output(
            ["node", "-p", "JSON.stringify([process.version,process.platform,process.arch])"], text=True,
        ).strip(),
        "npm": subprocess.check_output(["npm", "--version"], text=True).strip(),
    }
    if previous is not None:
        previous = previous.resolve()
    if previous and verified(previous, inputs, app):
        for src in outputs(previous):
            dst = app / src.relative_to(previous)
            if platform.system() == "Darwin":
                # APFS clone: old releases stay independent when either copy changes.
                if subprocess.run(["cp", "-cR", str(src), str(dst)], capture_output=True).returncode == 0:
                    continue
                if dst.exists():
                    shutil.rmtree(dst)
            shutil.copytree(src, dst, symlinks=True)
        shutil.copyfile(previous / RECEIPT, app / RECEIPT)
        if not verified(app, inputs, app):
            raise ValueError("Copied Workbench runtime failed verification")
        print("Workbench runtime reused and verified")
        return
    subprocess.run(["npm", "ci", "--include=dev", "--no-audit", "--no-fund"], cwd=app, check=True)
    subprocess.run(["npm", "run", "build"], cwd=app, check=True,
                   env={**os.environ, "LOOPX_WORKBENCH_RELEASE_BUILD": "1"})
    if not all((app / name).exists() for name in REQUIRED):
        raise ValueError("Incomplete Workbench runtime after build")
    receipt = {
        "inputs": inputs,
        "shared_source": shared_source_digest(app, app),
        "outputs": digest(app, outputs(app)),
    }
    (app / RECEIPT).write_text(json.dumps(receipt) + "\n")
    print("Workbench runtime built and verified")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", type=Path)
    parser.add_argument("--previous", type=Path)
    args = parser.parse_args()
    prepare(args.app, args.previous)
