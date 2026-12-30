"""Optional runtime packaging preserves private ownership and upstream provenance."""
from dataclasses import replace
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import runpy
import stat
import tarfile
from unittest.mock import Mock, patch
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]


def prepare(output):
    spec = importlib.util.spec_from_file_location("prepare_core", ROOT / "packages/loopx-core/prepare.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.prepare_node_runtime_source(output)


def backend(source):
    pytest.importorskip("setuptools", reason="requires the declared build backend")
    with patch("setuptools.setup"):
        return runpy.run_path(str(source / "setup.py"))


def test_source_owns_no_binary_core_or_install_dependency(tmp_path):
    source = prepare(tmp_path / "source")
    version = runpy.run_path(str(ROOT / "loopx/__init__.py"))["__version__"]
    assert (source / "VERSION").read_text().strip() == version
    assert (source / "desktop_node_sidecar.py").read_bytes() == (ROOT / "scripts/desktop_node_sidecar.py").read_bytes()
    assert not (source / "loopx").exists()
    assert not (source / "loopx_node_runtime/node").exists()
    import tomllib
    project = tomllib.loads((source / "pyproject.toml").read_text())
    assert project["project"]["dependencies"] == []
    assert "scripts" not in project["project"]
    assert project["tool"]["setuptools"]["packages"] == ["loopx_node_runtime"]
    with pytest.raises(ValueError, match="empty"):
        prepare(source)


def test_core_runtime_extra_pins_only_the_optional_same_release_package(tmp_path):
    import tomllib

    spec = importlib.util.spec_from_file_location("prepare_core", ROOT / "packages/loopx-core/prepare.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    source = module.prepare_core_source(tmp_path / "core")
    version = runpy.run_path(str(ROOT / "loopx/__init__.py"))["__version__"]
    project = tomllib.loads((source / "pyproject.toml").read_text())
    assert project["tool"]["setuptools"]["dynamic"]["optional-dependencies"]["runtime"] == {"file": "requires-runtime.txt"}
    assert (source / "requires-runtime.txt").read_text() == f"loopx-node-runtime=={version}\n"
    assert all("node-runtime" not in requirement for requirement in project["project"]["dependencies"])
    meta = module.prepare_meta_source(tmp_path / "meta")
    assert "loopx-node-runtime" not in (meta / "requires-release.txt").read_text()


@pytest.mark.parametrize("license_kind", ["regular", "missing", "duplicate", "symlink"])
@pytest.mark.parametrize("target,tag", [
    ("aarch64-apple-darwin", "macosx_14_0_arm64"),
    ("x86_64-apple-darwin", "macosx_14_0_x86_64"),
    ("x86_64-unknown-linux-gnu", "manylinux_2_28_x86_64"),
    ("aarch64-unknown-linux-gnu", "manylinux_2_28_aarch64"),
    ("x86_64-pc-windows-msvc", "win_amd64"),
    ("aarch64-pc-windows-msvc", "win_arm64"),
])
def test_private_payload_license_and_platform_tag(tmp_path, monkeypatch, target, tag, license_kind):
    source = prepare(tmp_path / "source")
    module = backend(source)
    from setuptools import Distribution
    sidecar = module["sidecar"]
    spec = sidecar.NODE_SIDECAR_TARGETS[target]
    cache = tmp_path / "cache"
    cache.mkdir()
    archive = cache / spec.archive_name
    binary, license_text = b"synthetic executable", b"Complete upstream license and third-party notices\n"
    license_member = spec.member_relpath.split("/")[0] + "/LICENSE"
    entries = [(spec.member_relpath, binary)]
    if license_kind != "missing":
        entries.append((license_member, license_text))
    if license_kind == "duplicate":
        entries.append(("./" + license_member, license_text))
    if spec.is_windows:
        with zipfile.ZipFile(archive, "w") as output:
            for name, payload in entries:
                entry = zipfile.ZipInfo(name)
                mode = stat.S_IFLNK if name == license_member and license_kind == "symlink" else stat.S_IFREG
                entry.external_attr = (mode | 0o755) << 16
                output.writestr(entry, payload)
    else:
        with tarfile.open(archive, "w:gz" if spec.archive_name.endswith(".gz") else "w:xz") as output:
            for name, payload in entries:
                entry = tarfile.TarInfo(name)
                entry.size, entry.mode = len(payload), 0o755
                if name == license_member and license_kind == "symlink":
                    entry.type, entry.linkname = tarfile.SYMTYPE, "outside-license"
                output.addfile(entry, io.BytesIO(payload))
    monkeypatch.setitem(sidecar.NODE_SIDECAR_TARGETS, target, replace(spec, archive_sha256=hashlib.sha256(archive.read_bytes()).hexdigest()))
    monkeypatch.setattr(sidecar, "detect_host_target", lambda **_: "synthetic-build-host")
    monkeypatch.setenv("LOOPX_NODE_RUNTIME_TARGET", target)
    monkeypatch.setenv("LOOPX_DESKTOP_NODE_CACHE_DIR", str(cache))
    monkeypatch.chdir(source)
    distribution = Distribution({
        "name": "loopx-node-runtime", "version": "1.2.3",
        "packages": ["loopx_node_runtime"],
        "cmdclass": {"build_py": module["BuildRuntime"], "bdist_wheel": module["RuntimeWheel"]},
    })
    distribution.script_name = "setup.py"
    command = module["BuildRuntime"](distribution)
    command.ensure_finalized()
    command.build_lib = str(tmp_path / "built")
    if license_kind != "regular":
        with pytest.raises(sidecar.SidecarStagingError):
            command.run()
        assert not (Path(command.build_lib) / "loopx_node_runtime/runtime.json").exists()
        return
    command.run()
    package = Path(command.build_lib) / "loopx_node_runtime"
    name = "node.exe" if spec.is_windows else "node"
    assert {p.name for p in package.iterdir()} == {"__init__.py", "__main__.py", name, "LICENSE.node", "runtime.json"}
    assert (package / name).read_bytes() == binary
    assert (package / "LICENSE.node").read_bytes() == license_text
    manifest = json.loads((package / "runtime.json").read_text())
    assert manifest["binary_sha256"] == hashlib.sha256(binary).hexdigest()
    assert manifest["license_sha256"] == hashlib.sha256(license_text).hexdigest()
    wheel = module["RuntimeWheel"](distribution)
    wheel.ensure_finalized()
    assert wheel.get_tag() == ("py3", "none", tag)
    assert not wheel.root_is_pure
    wheel.dist_dir = str(tmp_path / "wheels")
    wheel.run()
    built_wheel = next(Path(wheel.dist_dir).glob("*.whl"))
    assert built_wheel.name.endswith(f"-py3-none-{tag}.whl")
    with zipfile.ZipFile(built_wheel) as packaged:
        names = packaged.namelist()
        binary_member = next(n for n in names if n.endswith("/loopx_node_runtime/" + name))
        assert packaged.read(binary_member) == binary
        assert packaged.read(binary_member.rsplit("/", 1)[0] + "/LICENSE.node") == license_text
        assert not any("/scripts/" in n or n.startswith("loopx/") for n in names)
    archive.write_bytes(b"tampered archive")
    response = io.BytesIO(b"tampered download")
    response.geturl = lambda: spec.archive_url
    opener = Mock()
    opener.open.return_value = response
    monkeypatch.setattr(sidecar.urllib.request, "build_opener", lambda *_: opener)
    with pytest.raises(sidecar.SidecarStagingError, match="SHA-256"):
        command.run()


def test_unsupported_target_refused_before_download(tmp_path, monkeypatch):
    module = backend(prepare(tmp_path / "source"))
    monkeypatch.setenv("LOOPX_NODE_RUNTIME_TARGET", "riscv64-unknown-linux-gnu")
    with pytest.raises(ValueError, match="Unsupported"):
        module["selected_target"]()
