"""Build a private Node wheel using the Desktop artifact owner bundled in the sdist."""
from dataclasses import replace
import importlib.util
import json
import os
from pathlib import Path
import sys

from setuptools import setup
from setuptools.command.bdist_wheel import bdist_wheel
from setuptools.command.build_py import build_py

ROOT = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("desktop_node_sidecar", ROOT / "desktop_node_sidecar.py")
sidecar = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = sidecar
SPEC.loader.exec_module(sidecar)
# Node 24 official binaries require macOS 13.5; wheel tags cannot express a
# post-11 macOS minor floor, so admit only macOS 14+ rather than overclaim 13.0.
PLATFORMS = {
    "aarch64-apple-darwin": "macosx_14_0_arm64",
    "x86_64-apple-darwin": "macosx_14_0_x86_64",
    "x86_64-unknown-linux-gnu": "manylinux_2_28_x86_64",
    "aarch64-unknown-linux-gnu": "manylinux_2_28_aarch64",
    "x86_64-pc-windows-msvc": "win_amd64",
    "aarch64-pc-windows-msvc": "win_arm64",
}


def selected_target():
    target = os.environ.get("LOOPX_NODE_RUNTIME_TARGET") or sidecar.detect_host_target(env={})
    if target not in PLATFORMS:
        raise ValueError(f"Unsupported Node runtime target: {target!r}")
    return target


class BuildRuntime(build_py):
    def run(self):
        if self.editable_mode:
            raise ValueError("Use a platform wheel; editable Node runtime installs are unsupported")
        target = selected_target()
        spec = sidecar.NODE_SIDECAR_TARGETS[target]
        cache = Path(os.environ.get("LOOPX_DESKTOP_NODE_CACHE_DIR", ROOT / ".node-cache"))
        archive = sidecar._download_verified_archive(spec, cache, base_url=sidecar.NODE_DIST_BASE_URL)
        super().run()
        package = Path(self.build_lib) / "loopx_node_runtime"
        for name in ("node", "node.exe", "LICENSE.node", "runtime.json"):
            (package / name).unlink(missing_ok=True)
        binary = package / ("node.exe" if spec.is_windows else "node")
        binary_sha = sidecar._extract_node_binary(archive, spec, binary)
        license_spec = replace(spec, member_relpath=spec.member_relpath.split("/")[0] + "/LICENSE")
        extract = sidecar._extract_zip_binary if spec.is_windows else sidecar._extract_tar_binary
        license_sha = extract(archive, license_spec, package / "LICENSE.node")
        if target == sidecar.detect_host_target(env={}):
            sidecar._verify_pinned_binary_version(binary)
        (package / "runtime.json").write_text(json.dumps({
            "node_version": sidecar.BUNDLED_NODE_VERSION,
            "target_triple": target,
            "archive_sha256": spec.archive_sha256,
            "archive_name": spec.archive_name,
            "binary_sha256": binary_sha,
            "license_sha256": license_sha,
        }, indent=2) + "\n", encoding="utf-8")


class RuntimeWheel(bdist_wheel):
    def finalize_options(self):
        super().finalize_options()
        self.root_is_pure = False

    def get_tag(self):
        return "py3", "none", PLATFORMS[selected_target()]


setup(cmdclass={"build_py": BuildRuntime, "bdist_wheel": RuntimeWheel})
