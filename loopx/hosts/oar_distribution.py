"""Build-time delivery of OAR's locked, platform-independent Node dependencies.

Distribution builders and source installers prepare these files before use.
Installed clients resolve the packaged node_modules normally.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
from itertools import islice
import json
import os
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator

OAR_DIRECTORY = Path("loopx/control_plane/oar")
BUNDLE_MANIFEST = "npm-runtime-manifest.json"
NPM_INPUTS = ("package.json", "package-lock.json")
_BUNDLE_SCHEMA = "loopx_oar_npm_bundle_v1"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _inputs(root: Path) -> dict[str, str]:
    try:
        return {name: _sha256(root / name) for name in NPM_INPUTS}
    except OSError as exc:
        raise RuntimeError("OAR distributions require package.json and package-lock.json") from exc


def committed_oar_inputs(root: Path, revision: str) -> tuple[str, ...]:
    """Release archives must use npm inputs from their exact Git revision."""
    entry = OAR_DIRECTORY / "session_host_server.ts"
    committed_entry = subprocess.check_output(
        ["git", "ls-tree", "--name-only", revision, "--", entry.as_posix()], cwd=root,
    ).strip()
    if bool(committed_entry) != (root / entry).is_file():
        raise RuntimeError("OAR runtime presence differs from committed source")
    if not committed_entry:
        return ()
    for name in NPM_INPUTS:
        committed = subprocess.check_output(["git", "show", f"{revision}:{name}"], cwd=root)
        if (root / name).read_bytes() != committed:
            raise RuntimeError(f"OAR dependency input differs from committed source: {name}")
    return NPM_INPUTS


def _locked_packages(root: Path) -> dict[str, dict]:
    project = json.loads((root / "package.json").read_text(encoding="utf-8"))
    lock = json.loads((root / "package-lock.json").read_text(encoding="utf-8"))
    packages = lock.get("packages", {})
    pinned = project.get("dependencies", {}).get("@botiverse/oar")
    if (lock.get("lockfileVersion") != 3 or not pinned
            or packages.get("", {}).get("dependencies") != project.get("dependencies")
            or packages.get("node_modules/@botiverse/oar", {}).get("version") != pinned):
        raise RuntimeError("OAR npm manifest and lock must declare the same pinned runtime")
    selected = {}
    for name, metadata in packages.items():
        if not name or any(metadata.get(flag) for flag in ("dev", "optional", "devOptional")):
            continue
        path = PurePosixPath(name)
        if (not name.startswith("node_modules/") or path.is_absolute()
                or ".." in path.parts or "\\" in name or path.as_posix() != name
                or metadata.get("link") or not metadata.get("integrity")):
            raise RuntimeError("OAR runtime dependencies must be integrity-locked npm packages")
        if any(metadata.get(field) for field in ("os", "cpu", "libc", "hasInstallScript")):
            raise RuntimeError(f"OAR dependency is not qualified for a pure-JS wheel: {name}")
        selected[name] = metadata
    return selected


def _bundle_files(directory: Path) -> dict[str, str]:
    modules = directory / "node_modules"
    if modules.is_symlink() or not modules.is_dir():
        raise RuntimeError("OAR dependency bundle has no private node_modules tree")

    def read_entry(path: Path) -> tuple[str, str] | None:
        if path.is_symlink():
            raise RuntimeError("OAR dependency bundles cannot contain symbolic links")
        if not path.is_file():
            return None
        if path.suffix.lower() in {".node", ".dll", ".dylib", ".so", ".exe"}:
            raise RuntimeError("OAR dependency bundle contains a platform-specific binary")
        return path.relative_to(directory).as_posix(), _sha256(path)

    paths = iter(sorted(modules.rglob("*")))
    if sys.platform != "darwin":
        return dict(entry for entry in map(read_entry, paths) if entry is not None)

    files = {}
    # Overlap file opens while keeping the verified tree order and a bounded batch.
    with ThreadPoolExecutor(max_workers=8) as pool:
        while batch := list(islice(paths, 64)):
            files.update(entry for entry in pool.map(read_entry, batch) if entry is not None)
    return files


def _validate_package_versions(directory: Path, packages: dict[str, dict]) -> None:
    for name, metadata in packages.items():
        package = json.loads((directory / name / "package.json").read_text(encoding="utf-8"))
        if package.get("version") != metadata["version"]:
            raise RuntimeError(f"OAR bundled package version differs from the lock: {name}")


def validate_oar_bundle(root: Path, directory: Path | None = None) -> Path:
    """Reject stale or changed prebuilt dependencies before reusing an sdist."""
    directory = directory or root / OAR_DIRECTORY
    try:
        manifest = json.loads((directory / BUNDLE_MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError("OAR dependency bundle manifest is missing or unreadable") from exc
    if (manifest.get("schema_version") != _BUNDLE_SCHEMA
            or manifest.get("inputs") != _inputs(root)):
        raise RuntimeError("OAR dependency bundle does not match the npm manifest/lock")
    packages = _locked_packages(root)
    if manifest.get("packages") != {name: row["version"] for name, row in packages.items()}:
        raise RuntimeError("OAR dependency bundle does not match the locked package set")
    if manifest.get("files") != _bundle_files(directory):
        raise RuntimeError("OAR dependency bundle files changed or are missing")
    _validate_package_versions(directory, packages)
    return directory


def _strip_nested_module_trees(directory: Path) -> bool:
    has_hard_links = False
    with os.scandir(directory) as scanner:
        entries = list(scanner)
    for entry in entries:
        path = Path(entry.path)
        if entry.name == "node_modules":
            if entry.is_dir(follow_symlinks=False):
                shutil.rmtree(path)
            else:
                path.unlink()
        elif entry.is_dir(follow_symlinks=False):
            has_hard_links |= _strip_nested_module_trees(path)
        elif entry.is_file(follow_symlinks=False):
            has_hard_links |= entry.stat(follow_symlinks=False).st_nlink > 1
        elif not entry.is_symlink():
            raise RuntimeError("OAR dependency bundle contains an unexpected file type")
    return has_hard_links


def _relocate_package(source: Path, target: Path, *, copy_required: bool = False) -> None:
    if not copy_required:
        try:
            source.rename(target)
            return
        except PermissionError:
            pass
    shutil.copytree(source, target, symlinks=True, ignore=shutil.ignore_patterns("node_modules"))


def _move_locked_packages(install: Path, bundle: Path, packages: dict[str, dict]) -> None:
    install = install.resolve()
    holding = install.parent / "locked-packages"
    holding.mkdir()
    staged: dict[str, Path] = {}
    # Park locked descendants first so a parent can discard its remaining
    # node_modules without removing any of the dependencies the lock selects.
    for index, name in enumerate(sorted(packages, reverse=True)):
        source = install / name
        if source.resolve() != source or not source.is_dir():
            raise RuntimeError(f"OAR package must be a private installed directory: {name}")
        package = json.loads((source / "package.json").read_text(encoding="utf-8"))
        if package.get("version") != packages[name]["version"]:
            raise RuntimeError(f"npm installed a different OAR dependency: {name}")
        parked = holding / str(index)
        _relocate_package(source, parked)
        staged[name] = parked
    for name in sorted(staged):
        parked = staged[name]
        target = bundle / name
        target.parent.mkdir(parents=True, exist_ok=True)
        # A copied package has its own files even if npm supplied hard links.
        # Copy for that case and when file permissions prevent pruning in place.
        try:
            copy_required = _strip_nested_module_trees(parked)
        except PermissionError:
            copy_required = True
        _relocate_package(parked, target, copy_required=copy_required)


def _npm_cwd(install: PurePath) -> PurePath:
    # cmd.exe can reject an extended drive path as a UNC working directory
    # before npm.cmd reads the staged lock. Keep extended paths for file I/O.
    if isinstance(install, PureWindowsPath):
        drive = install.drive.removeprefix('\\\\?\\')
        if drive != install.drive and len(drive) == 2 and drive.endswith(":"):
            return PureWindowsPath(drive + install.root, *install.parts[1:])
    return install


@contextmanager
def prepared_oar_bundle(root: Path, *, staging_parent: Path | None = None) -> Iterator[Path | None]:
    """Reuse a verified sdist bundle, or prepare one in an isolated build tree."""
    if not (root / OAR_DIRECTORY / "session_host_server.ts").is_file():
        yield None  # Small non-OAR distributions retain their existing build behavior.
        return
    embedded = root / OAR_DIRECTORY
    if any(path.exists() or path.is_symlink() for path in
           (embedded / BUNDLE_MANIFEST, embedded / "node_modules")):
        yield validate_oar_bundle(root)
        return
    inputs = _inputs(root)
    packages = _locked_packages(root)
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    if npm is None:
        raise RuntimeError("Building OAR from a checkout requires Node.js and npm; install a wheel to use its bundled runtime")
    with tempfile.TemporaryDirectory(prefix="loopx-oar-build-", dir=staging_parent) as temporary:
        staging = Path(temporary)
        install = staging / "install"
        install.mkdir()
        for name in NPM_INPUTS:
            shutil.copyfile(root / name, install / name)
        result = subprocess.run(
            [npm, "ci", "--omit=dev", "--omit=optional", "--ignore-scripts", "--no-audit", "--no-fund"],
            cwd=_npm_cwd(install), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
        )
        if result.returncode:
            raise RuntimeError(f"Locked OAR dependency build failed:\n{result.stderr[-4000:]}")
        if _inputs(root) != inputs:
            raise RuntimeError("OAR npm manifest/lock changed during the build")
        bundle = staging / "bundle"
        _move_locked_packages(install, bundle, packages)
        manifest = {
            "schema_version": _BUNDLE_SCHEMA,
            "inputs": inputs,
            "packages": {name: row["version"] for name, row in packages.items()},
            "files": _bundle_files(bundle),
        }
        (bundle / BUNDLE_MANIFEST).write_text(
            json.dumps(manifest, sort_keys=True, indent=2) + "\n", encoding="utf-8",
        )
        # The manifest hashes come directly from this private staged tree.
        # Recheck the source inputs before handing it to the installer or builder.
        if _inputs(root) != inputs:
            raise RuntimeError("OAR npm manifest/lock changed during the build")
        _validate_package_versions(bundle, packages)
        yield bundle


def copy_oar_bundle(bundle: Path | None, destination: Path) -> None:
    """Copy only the build-owned bundle into a wheel or source release tree."""
    if bundle is None:
        return
    target = destination / OAR_DIRECTORY
    if (target.resolve().is_relative_to(bundle.resolve())
            or bundle.resolve().is_relative_to(target.resolve())):
        raise RuntimeError("OAR bundle destination must be outside its source")
    target.mkdir(parents=True, exist_ok=True)
    modules = target / "node_modules"
    if modules.is_symlink():
        raise RuntimeError("OAR bundle destination must not be a symbolic link")
    if modules.exists():
        shutil.rmtree(modules)
    shutil.copytree(bundle / "node_modules", modules)
    # sdist may have hardlinked this declared package-data file from its source.
    # Replace that link, never overwrite or copy a file onto the same inode.
    (target / BUNDLE_MANIFEST).unlink(missing_ok=True)
    shutil.copyfile(bundle / BUNDLE_MANIFEST, target / BUNDLE_MANIFEST)


def stage_installed_oar(root: Path, destination: Path, *, prebuilt: bool) -> None:
    """Complete the copied release while it is still an installation candidate."""
    if not (root / OAR_DIRECTORY / "session_host_server.ts").is_file():
        return
    for name in NPM_INPUTS:
        shutil.copyfile(root / name, destination / name)
    target = destination / OAR_DIRECTORY
    if prebuilt or (target / BUNDLE_MANIFEST).exists() or (target / "node_modules").exists():
        validate_oar_bundle(destination)
        return

    # The source installer owns this candidate. Prepare the verified tree on
    # the same filesystem so it can be moved into place without another copy.
    with prepared_oar_bundle(destination, staging_parent=target) as bundle:
        if bundle is None or bundle == target:
            return
        prepared_modules = bundle / "node_modules"
        installed_modules = target / "node_modules"
        prepared_modules.rename(installed_modules)
        try:
            (bundle / BUNDLE_MANIFEST).rename(target / BUNDLE_MANIFEST)
        except OSError:
            installed_modules.rename(prepared_modules)
            raise


if __name__ == "__main__":
    stage_installed_oar(Path(sys.argv[1]), Path(sys.argv[2]),
                        prebuilt=os.environ.get("LOOPX_PREBUILT_RUNTIME") == "1")
