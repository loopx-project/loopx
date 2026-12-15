"""Unit tests for scripts/desktop_app_install.py (fingerprinted macOS LoopX.app installer)."""
from __future__ import annotations

import json
import os
import plistlib
import subprocess
import sys
from pathlib import Path

from scripts import desktop_app_install as installer

ROOT = Path(__file__).resolve().parents[1]


def _make_fake_desktop_dir(tmp_path: Path) -> Path:
    desktop = tmp_path / "apps" / "desktop" / "loopx-control-plane"
    (desktop / "static").mkdir(parents=True)
    (desktop / "src-tauri" / "src").mkdir(parents=True)
    (desktop / "src-tauri" / "icons").mkdir(parents=True)
    (desktop / "package.json").write_text('{"name":"@loopx/control-plane-desktop"}\n', encoding="utf-8")
    (desktop / "static" / "index.html").write_text("<html>LoopX</html>\n", encoding="utf-8")
    (desktop / "src-tauri" / "tauri.conf.json").write_text('{"version":"0.2.0"}\n', encoding="utf-8")
    (desktop / "src-tauri" / "src" / "lib.rs").write_text("pub fn run() {}\n", encoding="utf-8")
    # Excluded dirs should not influence source fingerprint
    (desktop / "src-tauri" / "target").mkdir(parents=True)
    (desktop / "src-tauri" / "target" / "ignored.bin").write_bytes(b"123")
    return desktop


def test_source_fingerprint_ignores_target_and_detects_source_edits(tmp_path: Path):
    desktop = _make_fake_desktop_dir(tmp_path)
    (desktop / "src-tauri" / "binaries").mkdir(parents=True)
    (desktop / "src-tauri" / "binaries" / "loopx-node-aarch64-apple-darwin").write_bytes(b"sidecar")
    fp1 = installer.source_fingerprint(desktop)
    (desktop / "src-tauri" / "target" / "ignored.bin").write_bytes(b"changed")
    (desktop / "src-tauri" / "binaries" / "loopx-node-aarch64-apple-darwin").write_bytes(b"changed-sidecar")
    assert installer.source_fingerprint(desktop) == fp1
    (desktop / "src-tauri" / "src" / "lib.rs").write_text("pub fn run() { /* changed */ }\n", encoding="utf-8")
    assert installer.source_fingerprint(desktop) != fp1


def test_install_desktop_app_stages_bundle_and_reuses_matching_fingerprint(tmp_path: Path):
    desktop = _make_fake_desktop_dir(tmp_path)
    fake_bin = tmp_path / "loopx-control-plane"
    fake_bin.write_bytes(b"#!/bin/sh\nexit 0\n")
    fake_bin.chmod(0o755)
    app_dir = tmp_path / "Applications"

    first = installer.install_desktop_app(
        desktop,
        app_dir=app_dir,
        target_dir=tmp_path / "cargo-target",
        release_id="20261206T140000Z",
        prebuilt_binary=fake_bin,
    )
    assert first["ok"] is True
    assert first["reused"] is False
    assert first["default_surface"] == "workbench"
    app_path = Path(str(first["app_path"]))
    assert app_path == (app_dir / "LoopX.app").resolve()
    assert (app_path / "Contents" / "MacOS" / "loopx-control-plane").is_file()
    assert os.access(app_path / "Contents" / "MacOS" / "loopx-control-plane", os.X_OK)

    with (app_path / "Contents" / "Info.plist").open("rb") as stream:
        plist = plistlib.load(stream)
    assert plist["CFBundleIdentifier"] == "io.loopx.control-plane"
    assert plist["CFBundleExecutable"] == "loopx-control-plane"
    assert plist["CFBundleShortVersionString"] == "0.2.0"
    assert plist["CFBundleVersion"] == "20261206T140000Z"

    receipt = json.loads((app_path / "Contents" / "Resources" / installer.RECEIPT_NAME).read_text(encoding="utf-8"))
    assert receipt["default_surface"] == "workbench"
    assert receipt["custom_protocol"] is True
    assert receipt["source_fingerprint"] == first["source_fingerprint"]

    # Second run with unchanged sources reuses cleanly without rebuilding
    second = installer.install_desktop_app(
        desktop,
        app_dir=app_dir,
        target_dir=tmp_path / "cargo-target",
        release_id="20261206T140500Z",
        prebuilt_binary=None,  # Must not even invoke cargo build on reuse!
    )
    assert second["reused"] is True
    assert second["source_fingerprint"] == first["source_fingerprint"]

    # Source edit invalidates fingerprint and triggers rebuild/swap
    (desktop / "src-tauri" / "src" / "lib.rs").write_text("pub fn run() { /* v2 */ }\n", encoding="utf-8")
    third = installer.install_desktop_app(
        desktop,
        app_dir=app_dir,
        target_dir=tmp_path / "cargo-target",
        release_id="20261206T141000Z",
        prebuilt_binary=fake_bin,
    )
    assert third["reused"] is False
    assert third["source_fingerprint"] != first["source_fingerprint"]


def test_install_local_help_documents_desktop_app_env_flags():
    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / "install-local.sh"), "--help"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "LOOPX_INSTALL_DESKTOP_APP" in result.stdout
    assert "LOOPX_DESKTOP_APP_DIR" in result.stdout


def test_resolve_app_dir_never_writes_system_applications_under_temp_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    resolved = installer.resolve_app_dir(None)
    assert resolved == (tmp_path / "Applications").resolve()


def test_thin_release_build_embeds_workbench_without_bundled_resources_or_sidecar(tmp_path, monkeypatch):
    desktop = _make_fake_desktop_dir(tmp_path)
    target_dir = tmp_path / "cargo-target"
    recorded: dict[str, object] = {}

    def fake_run(cmd, *, cwd, env, check):
        recorded["cmd"] = list(cmd)
        recorded["cwd"] = cwd
        recorded["env"] = dict(env)
        recorded["check"] = check
        out = target_dir / "release" / installer.EXECUTABLE_NAME
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"#!/bin/sh\nexit 0\n")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(installer.shutil, "which", lambda name: "/usr/bin/cargo" if name == "cargo" else None)
    monkeypatch.setattr(installer.subprocess, "run", fake_run)

    binary = installer.build_release_binary(desktop, target_dir)
    assert binary == target_dir / "release" / installer.EXECUTABLE_NAME
    cmd = recorded["cmd"]
    assert isinstance(cmd, list)
    assert "--release" in cmd
    idx = cmd.index("--features")
    assert cmd[idx + 1] == "tauri/custom-protocol"
    assert recorded["env"]["CARGO_TARGET_DIR"] == str(target_dir)
    assert json.loads(recorded["env"]["TAURI_CONFIG"]) == {"bundle": {"resources": [], "externalBin": []}}


def test_can_reuse_rejects_legacy_receipt_missing_custom_protocol(tmp_path):
    desktop = _make_fake_desktop_dir(tmp_path)
    fake_bin = tmp_path / "loopx-control-plane"
    fake_bin.write_bytes(b"#!/bin/sh\nexit 0\n")
    fake_bin.chmod(0o755)
    app_dir = tmp_path / "Applications"

    installed = installer.install_desktop_app(
        desktop,
        app_dir=app_dir,
        target_dir=tmp_path / "cargo-target",
        release_id="20261206T111800Z",
        prebuilt_binary=fake_bin,
    )
    app_path = Path(str(installed["app_path"]))
    fp = str(installed["source_fingerprint"])
    assert installer.can_reuse_installed_app(app_path, fp) is True

    # Simulate pre-fix #10254 receipt compiled without tauri/custom-protocol
    receipt_path = app_path / "Contents" / "Resources" / installer.RECEIPT_NAME
    legacy = json.loads(receipt_path.read_text(encoding="utf-8"))
    legacy.pop("custom_protocol", None)
    receipt_path.write_text(json.dumps(legacy), encoding="utf-8")
    assert installer.can_reuse_installed_app(app_path, fp) is False


def test_clear_stale_managed_runtime_selection_only_drops_older_managed_releases(tmp_path, monkeypatch):
    monkeypatch.setattr(installer.platform, "system", lambda: "Darwin")
    selection = tmp_path / "Library" / "Application Support" / installer.BUNDLE_IDENTIFIER / "runtime-selection.json"
    selection.parent.mkdir(parents=True)

    # Older managed release -> cleared
    old_exe = tmp_path / ".local" / "share" / "loopx" / "releases" / "20261205T143601Z" / "scripts" / "loopx"
    old_exe.parent.mkdir(parents=True)
    old_exe.write_text("#!/bin/sh\n", encoding="utf-8")
    selection.write_text(
        json.dumps({"schema_version": "desktop_runtime_selection_v1", "executable": str(old_exe)}),
        encoding="utf-8",
    )
    assert installer.clear_stale_managed_runtime_selection(release_id="20261206T105736Z", home=tmp_path) is True
    assert not selection.exists()

    # Same release -> preserved
    selection.write_text(
        json.dumps({"schema_version": "desktop_runtime_selection_v1", "executable": str(old_exe)}),
        encoding="utf-8",
    )
    assert installer.clear_stale_managed_runtime_selection(release_id="20261205T143601Z", home=tmp_path) is False
    assert selection.exists()

    # Custom executable outside managed releases root -> preserved
    custom_exe = tmp_path / "dev" / "loopx" / "scripts" / "loopx"
    custom_exe.parent.mkdir(parents=True)
    custom_exe.write_text("#!/bin/sh\n", encoding="utf-8")
    selection.write_text(
        json.dumps({"schema_version": "desktop_runtime_selection_v1", "executable": str(custom_exe)}),
        encoding="utf-8",
    )
    assert installer.clear_stale_managed_runtime_selection(release_id="20261206T105736Z", home=tmp_path) is False
    assert selection.exists()


def test_property_corrupt_utf8_and_non_dict_json_never_crash_installer(tmp_path, monkeypatch):
    """Property: corrupt bytes, invalid UTF-8, and non-dict JSON in receipt/config/selection fail closed safely."""
    monkeypatch.setattr(installer.platform, "system", lambda: "Darwin")
    desktop = _make_fake_desktop_dir(tmp_path)
    fake_bin = tmp_path / "loopx-control-plane"
    fake_bin.write_bytes(b"#!/bin/sh\nexit 0\n")
    fake_bin.chmod(0o755)
    installed = installer.install_desktop_app(
        desktop,
        app_dir=tmp_path / "Applications",
        target_dir=tmp_path / "cargo-target",
        prebuilt_binary=fake_bin,
    )
    app_path = Path(str(installed["app_path"]))
    fp = str(installed["source_fingerprint"])
    receipt_path = app_path / "Contents" / "Resources" / installer.RECEIPT_NAME
    conf_path = desktop / "src-tauri" / "tauri.conf.json"
    selection_path = tmp_path / "Library" / "Application Support" / installer.BUNDLE_IDENTIFIER / "runtime-selection.json"
    selection_path.parent.mkdir(parents=True, exist_ok=True)

    for bad_payload in (b"", b"\xff\xfe\xfd", b"{not-json", b"[]", b"null", b"42", b'"string"', b"true"):
        receipt_path.write_bytes(bad_payload)
        assert installer.can_reuse_installed_app(app_path, fp) is False
        conf_path.write_bytes(bad_payload)
        assert installer._desktop_version(desktop) == "0.1.0"
        selection_path.write_bytes(bad_payload)
        assert installer.clear_stale_managed_runtime_selection(release_id="20261206T105736Z", home=tmp_path) is False


def test_automatic_source_install_preserves_bundled_app_until_forced(tmp_path):
    desktop = _make_fake_desktop_dir(tmp_path)
    app_dir = tmp_path / "App destination"
    resources = app_dir / "LoopX.app" / "Contents" / "Resources"
    identity = resources / "runtime" / "identity.json"
    identity.parent.mkdir(parents=True)
    # Even an unreadable or damaged identity is not permission to replace the App.
    identity.write_bytes(b"incomplete")
    binary = tmp_path / "thin"
    binary.write_bytes(b"#!/bin/sh\nexit 0\n")
    command = [
        sys.executable, str(ROOT / "scripts" / "desktop_app_install.py"), str(desktop),
        "--app-dir", str(app_dir), "--prebuilt-binary", str(binary), "--json",
    ]

    def install(mode):
        env = dict(os.environ, HOME=str(tmp_path), LOOPX_INSTALL_DESKTOP_APP=mode)
        return json.loads(subprocess.check_output(command, env=env, text=True))

    result = install("auto")
    assert identity.read_bytes() == b"incomplete"
    assert result["preserved"] and result["app_path"] == str(app_dir / "LoopX.app")
    assert not (resources / installer.RECEIPT_NAME).exists()
    assert install("1")["reused"] is False
    assert not identity.exists()
    assert install("auto")["reused"] is True
