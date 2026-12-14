"""The snapshot installer must not carry a stale optional provider into Chat."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from loopx.hosts import native_provider_distribution as distribution


def _provider(root: Path, contents: str) -> Path:
    package = root / "loopx_codex_provider_routing"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text('__version__ = "1.2.3"\n')
    (package / "native.py").write_text(contents)
    (package / "native_policy.ts").write_text("export const current = true;")
    (package / "native-extension.toml").write_text('version = "1.2.3"')
    return package


@pytest.fixture
def installed(tmp_path, monkeypatch):
    root = tmp_path / "release"
    source = root / "packages/loopx-codex-provider-routing"
    _provider(source / "src", "# target")
    (source / "README.md").write_text("Package")
    (source / "pyproject.toml").write_text('[project]\nname = "loopx-codex-provider-routing"\nversion = "1.2.3"')
    home = tmp_path / "owner"
    monkeypatch.setenv("HOME", str(home))
    prefix = home / ".local/share/loopx/providers/native-accounts/existing"
    (prefix / "bin").mkdir(parents=True)
    (prefix / "pyvenv.cfg").write_text("include-system-site-packages = false\n")
    (prefix / "bin/loopx-native-account-provider").touch()
    python = prefix / "bin/python"
    python.touch()
    lib = prefix / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages"
    target = _provider(lib, "# target")
    return root, python, target


def test_custom_or_unbound_python_does_not_bootstrap_a_provider(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    python = tmp_path / "custom/bin/python"
    assert distribution.pair_python(tmp_path, python) == python


@pytest.mark.skipif(os.name != "posix", reason="POSIX installer")
def test_staged_home_pairs_only_the_login_owners_provider(tmp_path, installed, monkeypatch):
    import pwd
    from types import SimpleNamespace

    root, python, package = installed
    owner = Path.home()
    stage = tmp_path / "stage"
    monkeypatch.setenv("HOME", str(stage))
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: SimpleNamespace(pw_dir=str(owner)))
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert distribution.pair_python(root, python) == python
    assert not stage.exists()

    (package / "native.py").write_text("# old")
    other = tmp_path / "other" / python.relative_to(owner)
    assert distribution.pair_python(root, other) == other
    with pytest.raises(RuntimeError, match="matching preinstalled"):
        distribution.pair_python(root, python)
    assert not stage.exists()

    monkeypatch.setattr(shutil, "which", lambda name: name)
    stage.mkdir()
    redirect = stage / ".local"
    redirect.symlink_to(owner / ".local", target_is_directory=True)
    with pytest.raises(RuntimeError, match="unverified native provider destination"):
        distribution.pair_python(root, python)
    redirect.unlink()

    built = []

    def install(source, target, prefix, builder):
        assert target["native.py"] == b"# target"
        built.append(prefix)

    monkeypatch.setattr(distribution, "_install", install)
    candidate = distribution.pair_python(root, python)
    assert built == [candidate.parents[1]]
    assert candidate.parents[2] == stage / ".local/share/loopx/providers/native-accounts"
    assert candidate.is_file()
    assert (package / "native.py").read_text() == "# old"
    assert list(python.parents[2].iterdir()) == [python.parents[1]]


def test_matching_payload_does_not_require_a_builder(installed, monkeypatch):
    root, python, package = installed
    (package / "__pycache__").mkdir()
    monkeypatch.setenv("PATH", "")
    assert distribution.pair_python(root, python) == python


@pytest.mark.parametrize("changed", ["native.py", "native_policy.ts", "native-extension.toml"])
def test_same_version_different_payload_never_reuses_stale_binding(installed, changed, monkeypatch):
    root, python, package = installed
    file = package / changed
    file.write_text("# previous build")
    monkeypatch.setenv("PATH", "")
    with pytest.raises(RuntimeError, match="uv"):
        distribution.pair_python(root, python)
    assert file.read_text() == "# previous build"
    assert list(python.parents[2].iterdir()) == [python.parents[1]]


def test_failed_build_uses_only_target_inputs_and_preserves_original(installed, monkeypatch):
    root, python, package = installed
    (package / "native.py").write_text("# old")
    (root / "packages/loopx-codex-provider-routing/build").mkdir()
    monkeypatch.setattr(shutil, "which", lambda name: name)

    def fail(command, **kwargs):
        assert "--offline" in command and "--no-deps" in command
        candidate = Path(command[command.index("--python") + 1])
        assert candidate.is_file() and candidate != python
        source = Path(command[-1])
        assert not (source / "build").exists()
        assert (source / "src/loopx_codex_provider_routing/native.py").read_text() == "# target"
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(subprocess, "run", fail)
    with pytest.raises(subprocess.CalledProcessError):
        distribution.pair_python(root, python)
    assert (package / "native.py").read_text() == "# old"
    assert list(python.parents[2].iterdir()) == [python.parents[1]]


def test_missing_provider_is_not_consent_to_install(installed):
    root, python, _ = installed
    (python.parent / "loopx-native-account-provider").unlink()
    with pytest.raises(RuntimeError, match="unverified"):
        distribution.pair_python(root, python)


@pytest.mark.parametrize("complete", [False, True])
def test_new_environment_is_verified_before_reuse(installed, monkeypatch, complete):
    root, python, package = installed
    (package / "native.py").write_text("# previous")
    (python.parents[1] / "pyvenv.cfg").write_text("include-system-site-packages = true\n")
    monkeypatch.setattr(shutil, "which", lambda name: name)

    def install(command, **kwargs):
        candidate = Path(command[command.index("--python") + 1])
        prefix = candidate.parents[1]
        destination = prefix / package.relative_to(python.parents[1])
        shutil.copytree(Path(command[-1]) / "src" / package.name, destination)
        (candidate.parent / "loopx-native-account-provider").touch()
        if not complete:
            (destination / "native_policy.ts").unlink()

    monkeypatch.setattr(subprocess, "run", install)
    if not complete:
        with pytest.raises(RuntimeError, match="differs"):
            distribution.pair_python(root, python)
        assert list(python.parents[2].iterdir()) == [python.parents[1]]
        return
    new = distribution.pair_python(root, python)
    assert new.is_file() and new != python
    assert "include-system-site-packages = true" in (new.parents[1] / "pyvenv.cfg").read_text()
    assert (package / "native.py").read_text() == "# previous"
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert distribution.pair_python(root, new) == new
