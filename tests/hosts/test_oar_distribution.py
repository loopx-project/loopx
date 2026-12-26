from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from loopx.hosts import oar_distribution


@pytest.fixture
def locked_release(tmp_path, monkeypatch):
    source = tmp_path / "checkout"
    release = tmp_path / "candidate"
    for root in (source, release):
        oar_dir = root / oar_distribution.OAR_DIRECTORY
        oar_dir.mkdir(parents=True)
        (oar_dir / "session_host_server.ts").write_text("export {};\n", encoding="utf-8")

    dependencies = {"@botiverse/oar": "1.0.0"}
    locked_packages = {
        "node_modules/@botiverse/oar": "1.0.0",
        "node_modules/@botiverse/oar/node_modules/undici": "2.0.0",
    }
    (source / "package.json").write_text(json.dumps({"dependencies": dependencies}), encoding="utf-8")
    (source / "package-lock.json").write_text(
        json.dumps({
            "lockfileVersion": 3,
            "packages": {
                "": {"dependencies": dependencies},
                **{
                    path: {"version": version, "integrity": "sha512-fixture"}
                    for path, version in locked_packages.items()
                },
            },
        }),
        encoding="utf-8",
    )

    npm_calls = []

    def npm_ci(args, *, cwd, **kwargs):
        npm_calls.append(args)
        for path, version in locked_packages.items():
            module = cwd / path
            module.mkdir(parents=True, exist_ok=True)
            (module / "package.json").write_text(json.dumps({"version": version}), encoding="utf-8")
            (module / "index.js").write_text(f"export default '{version}';\n", encoding="utf-8")
        fixtures = cwd / "node_modules" / "@botiverse" / "oar" / "examples"
        fixtures.mkdir()
        (fixtures / "node_modules").write_text("excluded", encoding="utf-8")
        (fixtures / "README.md").write_text("retained", encoding="utf-8")
        (cwd / "node_modules" / ".package-lock.json").write_text("{}", encoding="utf-8")
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(oar_distribution.shutil, "which", lambda executable: executable)
    monkeypatch.setattr(oar_distribution.subprocess, "run", npm_ci)
    return source, release, npm_calls


def test_source_stage_assembles_fresh_packages_without_a_copy(locked_release, monkeypatch):
    source, release, npm_calls = locked_release
    target = release / oar_distribution.OAR_DIRECTORY
    copied_to = []
    inspected = []
    copytree = oar_distribution.shutil.copytree
    bundle_files = oar_distribution._bundle_files

    def track_copy(src, dst, *args, **kwargs):
        copied_to.append(Path(dst))
        return copytree(src, dst, *args, **kwargs)

    def track_inventory(directory):
        inspected.append(directory)
        return bundle_files(directory)

    monkeypatch.setattr(oar_distribution.shutil, "copytree", track_copy)
    monkeypatch.setattr(oar_distribution, "_bundle_files", track_inventory)
    oar_distribution.stage_installed_oar(source, release, prebuilt=False)

    assert not copied_to
    assert len(inspected) == 1
    assert oar_distribution.validate_oar_bundle(release) == target
    outer_module = target / "node_modules" / "@botiverse" / "oar"
    assert (outer_module / "index.js").read_text(encoding="utf-8") == "export default '1.0.0';\n"
    assert (outer_module / "node_modules" / "undici" / "index.js").read_text(
        encoding="utf-8",
    ) == "export default '2.0.0';\n"
    assert not (target / "node_modules" / ".package-lock.json").exists()
    assert not (outer_module / "examples" / "node_modules").exists()
    assert (outer_module / "examples" / "README.md").read_text(encoding="utf-8") == "retained"
    assert {entry.name for entry in target.iterdir()} == {
        oar_distribution.BUNDLE_MANIFEST, "node_modules", "session_host_server.ts",
    }

    oar_distribution.stage_installed_oar(source, release, prebuilt=True)
    assert len(npm_calls) == 1
    assert len(inspected) == 3


def test_fresh_stage_rejects_lock_changed_during_inventory(locked_release, monkeypatch):
    source, release, _ = locked_release
    target = release / oar_distribution.OAR_DIRECTORY
    bundle_files = oar_distribution._bundle_files
    lock = release / "package-lock.json"

    def change_lock_during_inventory(directory):
        entries = bundle_files(directory)
        lock.write_text(lock.read_text(encoding="utf-8") + "\n", encoding="utf-8")
        return entries

    monkeypatch.setattr(oar_distribution, "_bundle_files", change_lock_during_inventory)
    with pytest.raises(RuntimeError, match="npm manifest/lock changed"):
        oar_distribution.stage_installed_oar(source, release, prebuilt=False)
    assert list(target.iterdir()) == [target / "session_host_server.ts"]


def test_moving_locked_packages_keeps_hardlinked_files_independent(tmp_path):
    install = tmp_path / "install"
    name = "node_modules/fixture"
    package = install / name
    package.mkdir(parents=True)
    (package / "package.json").write_text('{"version": "1.0.0"}', encoding="utf-8")
    content = package / "entry.js"
    content.write_text("original", encoding="utf-8")
    try:
        (package / "alias.js").hardlink_to(content)
    except OSError:
        pytest.skip("hard links are unavailable in this test filesystem")
    bundle = tmp_path / "bundle"

    oar_distribution._move_locked_packages(install, bundle, {name: {"version": "1.0.0"}})

    (bundle / name / "entry.js").write_text("edited", encoding="utf-8")
    assert (bundle / name / "alias.js").read_text(encoding="utf-8") == "original"


def test_source_stage_retries_after_manifest_move_failure(locked_release, monkeypatch):
    source, release, npm_calls = locked_release
    target = release / oar_distribution.OAR_DIRECTORY
    manifest = target / oar_distribution.BUNDLE_MANIFEST
    rename = Path.rename

    def fail_manifest(path, destination):
        if Path(destination) == manifest:
            raise OSError("manifest move failed")
        return rename(path, destination)

    with monkeypatch.context() as rename_patch:
        rename_patch.setattr(Path, "rename", fail_manifest)
        with pytest.raises(OSError, match="manifest move failed"):
            oar_distribution.stage_installed_oar(source, release, prebuilt=False)

    assert not (target / "node_modules").exists()
    assert not manifest.exists()
    assert list(target.iterdir()) == [target / "session_host_server.ts"]
    oar_distribution.stage_installed_oar(source, release, prebuilt=False)
    assert oar_distribution.validate_oar_bundle(release) == target
    assert len(npm_calls) == 2


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_bundle_digest_verifies_entries_beyond_the_first_batch(tmp_path, monkeypatch, platform):
    modules = tmp_path / "node_modules"
    modules.mkdir()
    expected = {}
    for index in range(70):
        filename = f"{index:02d}.js"
        contents = f"file {index}\n".encode()
        (modules / filename).write_bytes(contents)
        expected[f"node_modules/{filename}"] = hashlib.sha256(contents).hexdigest()

    monkeypatch.setattr(oar_distribution, "sys", SimpleNamespace(platform=platform))
    assert oar_distribution._bundle_files(tmp_path) == expected

    (modules / "unexpected.node").write_bytes(b"invalid")
    with pytest.raises(RuntimeError, match="contains a platform-specific binary"):
        oar_distribution._bundle_files(tmp_path)


def test_npm_cmd_uses_local_drive_cwd_for_extended_windows_staging():
    from pathlib import PureWindowsPath

    staging = PureWindowsPath(r"\\?\D:\candidate path\install")
    assert oar_distribution._npm_cwd(staging) == PureWindowsPath(r"D:\candidate path\install")
    for other in (PureWindowsPath(r"\\?\UNC\server\share\install"), Path("install")):
        assert oar_distribution._npm_cwd(other) == other
