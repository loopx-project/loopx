#!/usr/bin/env python3
"""Build (with source-fingerprint reuse) and install the thin local macOS LoopX.app.

LoopX.app defaults to LoopX Workbench (apps/workbench on loopback :8796) and reuses
the locally installed `loopx` CLI without embedding a 95MB source tarball.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import plistlib
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path

RECEIPT_NAME = ".loopx-desktop-app-build.json"
BUNDLE_NAME = "LoopX.app"
EXECUTABLE_NAME = "loopx-control-plane"
BUNDLE_IDENTIFIER = "io.loopx.control-plane"
ICON_FILENAME = "LoopX.icns"
EXCLUDED_DIRS = {"target", "node_modules", "runtime", "binaries", ".git", "__pycache__"}


def source_fingerprint(desktop_dir: Path) -> str:
    """Compute a deterministic SHA-256 fingerprint over Desktop App sources."""
    hasher = hashlib.sha256()
    roots = [
        desktop_dir / "package.json",
        desktop_dir / "static",
        desktop_dir / "src-tauri",
    ]

    def visit(path: Path) -> None:
        rel = path.relative_to(desktop_dir)
        st = path.lstat()
        hasher.update(os.fsencode(rel) + b"\0" + str(st.st_mode).encode() + b"\0")
        if stat.S_ISLNK(st.st_mode):
            hasher.update(os.fsencode(path.readlink()) + b"\0")
        elif stat.S_ISDIR(st.st_mode):
            for child in sorted(path.iterdir()):
                if child.name in EXCLUDED_DIRS:
                    continue
                visit(child)
        elif stat.S_ISREG(st.st_mode):
            with path.open("rb") as stream:
                hasher.update(hashlib.file_digest(stream, "sha256").digest())

    for root in roots:
        if root.exists():
            visit(root)
    return hasher.hexdigest()


def resolve_app_dir(explicit: str | None = None) -> Path:
    """Choose /Applications for real macOS home dirs when writable, else ~/Applications."""
    if explicit:
        return Path(explicit).expanduser().resolve()
    home_str = str(Path.home().resolve())
    in_temp_home = home_str.startswith(("/tmp/", "/private/tmp/", "/var/folders/", "/private/var/folders/"))
    system_apps = Path("/Applications")
    if not in_temp_home and system_apps.is_dir() and os.access(system_apps, os.W_OK):
        return system_apps
    return (Path.home() / "Applications").resolve()


def _read_json_dict(path: Path) -> dict[str, object] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _desktop_version(desktop_dir: Path) -> str:
    conf = _read_json_dict(desktop_dir / "src-tauri" / "tauri.conf.json")
    value = conf.get("version") if conf else None
    return value.strip() if isinstance(value, str) and value.strip() else "0.1.0"


def can_reuse_installed_app(app_path: Path, expected_fingerprint: str) -> bool:
    executable = app_path / "Contents" / "MacOS" / EXECUTABLE_NAME
    if not (executable.is_file() and os.access(executable, os.X_OK)):
        return False
    receipt = _read_json_dict(app_path / "Contents" / "Resources" / RECEIPT_NAME)
    return bool(
        receipt
        and receipt.get("schema_version") == "loopx_desktop_app_build_v1"
        and receipt.get("source_fingerprint") == expected_fingerprint
        and receipt.get("default_surface") == "workbench"
        and receipt.get("custom_protocol") is True
    )


def _generate_icns(icons_dir: Path, output_icns: Path) -> bool:
    """Build LoopX.icns from shipped PNG icons using macOS sips + iconutil."""
    src_256 = icons_dir / "128x128@2x.png"
    src_128 = icons_dir / "128x128.png"
    src_32 = icons_dir / "32x32.png"
    if not src_256.is_file():
        return False
    if not (shutil.which("sips") and shutil.which("iconutil")):
        return False
    with tempfile.TemporaryDirectory(prefix="loopx-iconset-") as raw:
        iconset = Path(raw) / "LoopX.iconset"
        iconset.mkdir()
        sizes = [
            ("icon_16x16.png", 16),
            ("icon_16x16@2x.png", 32),
            ("icon_32x32.png", 32),
            ("icon_32x32@2x.png", 64),
            ("icon_128x128.png", 128),
            ("icon_128x128@2x.png", 256),
            ("icon_256x256.png", 256),
            ("icon_256x256@2x.png", 512),
            ("icon_512x512.png", 512),
            ("icon_512x512@2x.png", 1024),
        ]
        for filename, px in sizes:
            target = iconset / filename
            if px == 32 and src_32.is_file():
                shutil.copy2(src_32, target)
            elif px == 128 and src_128.is_file():
                shutil.copy2(src_128, target)
            elif px == 256:
                shutil.copy2(src_256, target)
            else:
                res = subprocess.run(
                    ["sips", "-z", str(px), str(px), str(src_256), "--out", str(target)],
                    capture_output=True,
                    check=False,
                )
                if res.returncode != 0:
                    return False
        res = subprocess.run(
            ["iconutil", "-c", "icns", str(iconset), "-o", str(output_icns)],
            capture_output=True,
            check=False,
        )
        return res.returncode == 0 and output_icns.is_file()


def stage_app_bundle(
    *,
    binary_path: Path,
    desktop_dir: Path,
    staging_app: Path,
    fingerprint: str,
    release_id: str | None = None,
) -> Path:
    """Assemble a self-contained macOS LoopX.app bundle from a compiled binary."""
    contents = staging_app / "Contents"
    macos_dir = contents / "MacOS"
    resources_dir = contents / "Resources"
    macos_dir.mkdir(parents=True, exist_ok=True)
    resources_dir.mkdir(parents=True, exist_ok=True)

    installed_bin = macos_dir / EXECUTABLE_NAME
    shutil.copy2(binary_path, installed_bin)
    installed_bin.chmod(0o755)

    has_icns = _generate_icns(desktop_dir / "src-tauri" / "icons", resources_dir / ICON_FILENAME)

    version = _desktop_version(desktop_dir)
    plist_data: dict[str, object] = {
        "CFBundleDevelopmentRegion": "English",
        "CFBundleDisplayName": "LoopX",
        "CFBundleExecutable": EXECUTABLE_NAME,
        "CFBundleIdentifier": BUNDLE_IDENTIFIER,
        "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleName": "LoopX",
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": version,
        "CFBundleVersion": release_id or version,
        "CSResourcesFileMapped": True,
        "LSApplicationCategoryType": "public.app-category.developer-tools",
        "LSMinimumSystemVersion": "10.13",
        "NSHighResolutionCapable": True,
        "LoopXUpgradePreparation": 1,
    }
    if has_icns:
        plist_data["CFBundleIconFile"] = ICON_FILENAME
    with (contents / "Info.plist").open("wb") as stream:
        plistlib.dump(plist_data, stream)

    receipt = {
        "schema_version": "loopx_desktop_app_build_v1",
        "custom_protocol": True,
        "default_surface": "workbench",
        "source_fingerprint": fingerprint,
        "release_id": release_id,
        "version": version,
    }
    (resources_dir / RECEIPT_NAME).write_text(
        json.dumps(receipt, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    if platform.system() == "Darwin" and shutil.which("codesign"):
        subprocess.run(
            ["codesign", "--force", "--deep", "--sign", "-", str(staging_app)],
            capture_output=True,
            check=False,
        )
    return staging_app


def install_staged_bundle(staged_app: Path, target_app: Path) -> None:
    """Atomically swap staged LoopX.app into target_app, restoring backup on error."""
    target_app.parent.mkdir(parents=True, exist_ok=True)
    backup: Path | None = None
    if target_app.exists() or target_app.is_symlink():
        backup = target_app.parent / f".{target_app.name}.backup.{os.getpid()}"
        if backup.exists():
            shutil.rmtree(backup)
        os.rename(target_app, backup)
    try:
        os.rename(staged_app, target_app)
    except Exception:
        if backup is not None and backup.exists() and not target_app.exists():
            os.rename(backup, target_app)
        raise
    else:
        if backup is not None and backup.exists():
            shutil.rmtree(backup, ignore_errors=True)


def build_release_binary(desktop_dir: Path, target_dir: Path) -> Path:
    cargo = shutil.which("cargo")
    if not cargo:
        raise RuntimeError("cargo is required to build LoopX.app")
    manifest = desktop_dir / "src-tauri" / "Cargo.toml"
    env = os.environ.copy()
    env["CARGO_TARGET_DIR"] = str(target_dir)
    # Thin installs use the installed CLI and host Node, with the Workbench UI
    # embedded via Tauri's custom protocol so it can start without a dev server.
    env["TAURI_CONFIG"] = json.dumps({"bundle": {"resources": [], "externalBin": []}})
    subprocess.run(
        [
            cargo,
            "build",
            "--release",
            "--features",
            "tauri/custom-protocol",
            "--manifest-path",
            str(manifest),
        ],
        cwd=desktop_dir / "src-tauri",
        env=env,
        check=True,
    )
    binary = target_dir / "release" / EXECUTABLE_NAME
    if not binary.is_file():
        raise RuntimeError(f"Expected compiled desktop binary missing: {binary}")
    return binary


def clear_stale_managed_runtime_selection(
    *,
    release_id: str | None,
    home: Path | None = None,
) -> bool:
    """Drop a remembered desktop runtime-selection.json pinned to an older local release.

    LoopX.app remembers explicit CLI selections under
    `~/Library/Application Support/io.loopx.control-plane/runtime-selection.json`.
    When `install-local.sh` promotes a newer managed release under
    `~/.local/share/loopx/releases/<release_id>/scripts/loopx`, leaving an older
    release pinned causes LoopX.app to stall aligning the older CLI against the
    newly upgraded Core service. Custom executables outside the managed releases
    root are always preserved.
    """
    if platform.system() != "Darwin" or not release_id:
        return False
    resolved_home = (home or Path.home()).resolve()
    selection_path = (
        resolved_home
        / "Library"
        / "Application Support"
        / BUNDLE_IDENTIFIER
        / "runtime-selection.json"
    )
    payload = _read_json_dict(selection_path)
    if payload is None:
        return False
    executable = payload.get("executable")
    if not isinstance(executable, str) or not executable.strip():
        return False
    releases_root = (resolved_home / ".local" / "share" / "loopx" / "releases").resolve()
    exe_path = Path(executable)
    try:
        rel = exe_path.resolve().relative_to(releases_root)
    except ValueError:
        return False
    if not rel.parts or rel.parts[0] == release_id:
        return False
    try:
        selection_path.unlink()
        return True
    except OSError:
        return False


def install_desktop_app(
    desktop_dir: Path,
    *,
    app_dir: Path,
    target_dir: Path,
    release_id: str | None = None,
    prebuilt_binary: Path | None = None,
) -> dict[str, object]:
    desktop_dir = desktop_dir.resolve()
    app_dir = app_dir.resolve()
    target_app = app_dir / BUNDLE_NAME
    fingerprint = source_fingerprint(desktop_dir)

    if can_reuse_installed_app(target_app, fingerprint):
        cleared_selection = clear_stale_managed_runtime_selection(release_id=release_id)
        return {
            "ok": True,
            "reused": True,
            "app_path": str(target_app),
            "default_surface": "workbench",
            "source_fingerprint": fingerprint,
            "cleared_stale_runtime_selection": cleared_selection,
        }

    binary = prebuilt_binary.resolve() if prebuilt_binary else build_release_binary(desktop_dir, target_dir)
    app_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".loopx-app-stage-", dir=app_dir) as raw:
        staged = stage_app_bundle(
            binary_path=binary,
            desktop_dir=desktop_dir,
            staging_app=Path(raw) / BUNDLE_NAME,
            fingerprint=fingerprint,
            release_id=release_id,
        )
        install_staged_bundle(staged, target_app)

    cleared_selection = clear_stale_managed_runtime_selection(release_id=release_id)
    return {
        "ok": True,
        "reused": False,
        "app_path": str(target_app),
        "default_surface": "workbench",
        "source_fingerprint": fingerprint,
        "cleared_stale_runtime_selection": cleared_selection,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build and install local macOS LoopX.app (Workbench default).")
    parser.add_argument("desktop_dir", type=Path, help="Path to apps/desktop/loopx-control-plane")
    parser.add_argument("--app-dir", help="Destination Applications directory (default: /Applications or ~/Applications)")
    parser.add_argument(
        "--cargo-target-dir",
        type=Path,
        default=Path.home() / ".local" / "share" / "loopx" / "desktop-cargo-target",
        help="Persistent Cargo target directory for fast incremental rebuilds",
    )
    parser.add_argument("--release-id", help="Optional LoopX release id recorded in bundle metadata")
    parser.add_argument("--prebuilt-binary", type=Path, help="Skip cargo build and package an existing binary (for tests)")
    parser.add_argument("--json", action="store_true", help="Emit JSON result")
    args = parser.parse_args(argv)

    app_dir = resolve_app_dir(args.app_dir)
    if os.environ.get("LOOPX_INSTALL_DESKTOP_APP") == "auto":
        # A thin build cannot carry the bundled runtime required by the native
        # updater. Check both default locations to avoid a second installation.
        roots = [app_dir] if args.app_dir else [Path("/Applications"), Path.home() / "Applications"]
        for root in roots:
            app = root / BUNDLE_NAME
            if (app / "Contents/Resources/runtime/identity.json").is_file():
                if args.json:
                    print(json.dumps({"ok": True, "preserved": True, "app_path": str(app)}))
                else:
                    print(f"Preserved bundled LoopX.app at {app}")
                return 0

    result = install_desktop_app(
        args.desktop_dir,
        app_dir=app_dir,
        target_dir=args.cargo_target_dir.expanduser().resolve(),
        release_id=args.release_id,
        prebuilt_binary=args.prebuilt_binary,
    )
    if args.json:
        print(json.dumps(result))
    else:
        action = "reused" if result["reused"] else "installed"
        print(f"LoopX.app {action}: {result['app_path']} (default_surface={result['default_surface']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
