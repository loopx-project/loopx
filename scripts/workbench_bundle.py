"""Prepare the Workbench runtime inside a private, not-yet-active source release."""
from __future__ import annotations

import argparse
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import os
from pathlib import Path
import platform
import shutil
import stat
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from loopx.cli_commands.workbench_build import RECEIPT, digest, output_digest, outputs, shared_source_digest

# The browser runs bundled assets. Only the daemon and its shipped extensions load npm
# packages at run time; npm resolves their complete production dependency graph.
RUNTIME_WORKSPACES = ["packages/daemon", "packages/ext-*", "packages/extension-api"]
# The daemon loads individual OAR runtimes. Its Pi adapter runs a user-installed
# CLI, and it has no Bottega adapter. Keep platform binaries for other adapters.
UNUSED_OAR_OPTIONALS = ("@botiverse/bottega", "@earendil-works/pi-ai", "@earendil-works/pi-coding-agent")
REQUIRED = ("node_modules", "packages/daemon/dist/index.js", "packages/daemon/dist/daemon-main.js",
            "packages/daemon/dist/workbench-lifecycle.js", "packages/web/dist/index.html")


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


@contextmanager
def release_dependencies(app: Path) -> Iterator[None]:
    # npm gives shrinkwrap precedence. Drop only these optional edges and let
    # npm retain anything reachable through another workspace or dependency.
    lock = json.loads((app / "package-lock.json").read_bytes())
    oar = lock.get("packages", {}).get("node_modules/@botiverse/oar", {})
    optional = oar.get("optionalDependencies", {})
    if not any(name in optional for name in UNUSED_OAR_OPTIONALS):
        yield
        return
    for name in UNUSED_OAR_OPTIONALS:
        optional.pop(name, None)
    temporary = app / "npm-shrinkwrap.json"
    stream = temporary.open("x", encoding="utf-8")
    try:
        with stream:
            json.dump(lock, stream)
        yield
    finally:
        temporary.unlink()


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
        "source": digest(app, [app], source=True, parallel_files=platform.system() == "Darwin"),
        "runtime_workspaces": RUNTIME_WORKSPACES,
        "unused_oar_optionals": list(UNUSED_OAR_OPTIONALS),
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
    with release_dependencies(app):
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
