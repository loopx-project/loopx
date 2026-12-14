"""Pair an already managed native-account venv with an archive's exact provider.

The optional distribution has a flat, dependency-free Python/TS package.
Only copy its build inputs. Building in the checkout can modify the source,
and installing over the old venv would mutate a running service and rollback.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import venv

_PROJECT = "packages/loopx-codex-provider-routing"
_PACKAGE = "loopx_codex_provider_routing"
_MANAGED = ".local/share/loopx/providers/native-accounts"
_FILES = ("pyproject.toml", "README.md")
PROVIDER_INPUTS = tuple(f"{_PROJECT}/{name}" for name in (*_FILES, f"src/{_PACKAGE}"))


def provider_pinned(python: str | Path) -> bool:
    # A generic Core update must not take over an independently installed
    # observer. Only a Core explicitly pinned to a venv's own provider can
    # adopt that observer. A venv's inherited system package does not qualify.
    bin_dir = Path(python).parent
    return (bin_dir.parent / "pyvenv.cfg").is_file() and (bin_dir / "loopx-native-account-provider").is_file()


def _payload(package: Path) -> dict[str, bytes]:
    if not package.is_dir():
        return {}
    if package.resolve() != package.absolute():
        raise RuntimeError("unverified native provider package path")
    files = {}
    for file in package.iterdir():
        if file.name == "__pycache__":
            continue
        if file.is_symlink() or not file.is_file() or file.suffix not in {".py", ".ts", ".toml"}:
            raise RuntimeError("unexpected native provider package entry")
        files[file.name] = file.read_bytes()
    return files


def _matches(prefix: Path, target: dict[str, bytes]) -> bool:
    lib = Path(sysconfig.get_path("purelib", scheme="venv", vars={"base": str(prefix)}))
    return provider_pinned(prefix / "bin/python") and _payload(lib / _PACKAGE) == target


def _install(source: Path, target: dict[str, bytes], prefix: Path, builder: str) -> None:
    with tempfile.TemporaryDirectory() as temp:
        project = Path(temp)
        for name in _FILES:
            shutil.copyfile(source / name, project / name)
        package = project / "src" / _PACKAGE
        package.mkdir(parents=True)
        for name, data in target.items():
            (package / name).write_bytes(data)
        subprocess.run([
            builder, "--offline", "--no-config", "--no-python-downloads", "pip", "install",
            "--no-deps", "--no-sources", "--python", str(prefix / "bin/python"), str(project),
        ], check=True, stdout=sys.stderr, timeout=90)
    if not _matches(prefix, target):
        raise RuntimeError("installed native provider differs from the release")


def _login_provider(parent: Path) -> bool:
    """A staged HOME may select the login user's existing managed interpreter."""
    if os.name != "posix" or not parent.match(_MANAGED):
        return False
    import pwd

    try:
        return parent == Path(pwd.getpwuid(os.getuid()).pw_dir) / _MANAGED
    except (KeyError, OSError):
        return False


def pair_python(root: Path, python: Path) -> Path:
    prefix = python.parent.parent
    managed = Path.home() / _MANAGED
    if prefix.parent != managed and not _login_provider(prefix.parent):
        return python
    if prefix.resolve() != prefix or not provider_pinned(python):
        raise RuntimeError("unverified native provider environment")
    source = root / _PROJECT
    target = _payload(source / "src" / _PACKAGE)
    if not {"__init__.py", "native.py", "native-extension.toml"}.issubset(target):
        raise RuntimeError("the release is missing native provider inputs")
    if _matches(prefix, target):
        return python
    builder = shutil.which("uv")
    if not builder:
        raise RuntimeError("updating the managed native provider requires uv or a matching preinstalled environment")
    # A staged update may read a matching login venv. Build only inside this install's HOME.
    if managed.resolve() != Path.home().resolve() / _MANAGED:
        raise RuntimeError("unverified native provider destination")
    managed.mkdir(mode=0o700, parents=True, exist_ok=True)
    candidate = Path(tempfile.mkdtemp(prefix="snapshot-", dir=managed))
    try:
        config = (prefix / "pyvenv.cfg").read_text(encoding="utf-8")
        inherit = "include-system-site-packages = true" in config.lower().splitlines()
        venv.EnvBuilder(symlinks=True, system_site_packages=inherit).create(candidate)
        _install(source, target, candidate, builder)
        return candidate / "bin/python"
    except BaseException:
        shutil.rmtree(candidate, ignore_errors=True)
        raise


if __name__ == "__main__":
    try:
        print(pair_python(Path(__file__).resolve().parents[2], Path(sys.executable)))
    except subprocess.SubprocessError:
        sys.exit("loopx installer error: offline native provider build failed. Preinstall a matching provider or prime uv.")
    except (OSError, RuntimeError) as error:
        sys.exit(f"loopx installer error: {error}")
