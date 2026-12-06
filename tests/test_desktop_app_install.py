"""Unit tests for scripts/desktop_app_install.py (fingerprinted macOS LoopX.app installer)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import desktop_app_install as installer  # noqa: E402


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
    fp1 = installer.source_fingerprint(desktop)
    (desktop / "src-tauri" / "target" / "ignored.bin").write_bytes(b"changed")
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
