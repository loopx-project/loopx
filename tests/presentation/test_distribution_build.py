"""Real setuptools builds must reflect current source, including deletions.

Run with the project's build-system dependency installed. The tiny source tree
uses the shipped setup hook and bundle validator without installing LoopX.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tomllib
import venv
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def checkout(tmp_path):
    pytest.importorskip("setuptools", reason="requires the declared build backend")
    source = tmp_path / "source"
    source.mkdir()
    shutil.copyfile(ROOT / "setup.py", source / "setup.py")
    (source / "pyproject.toml").write_text(
        '[project]\nname="loopx-build-fixture"\nversion="0.0.0"\n'
        '[tool.setuptools.packages.find]\ninclude=["loopx*"]\n'
        'exclude=["loopx.control_plane.oar.node_modules*"]\n'
        '[tool.setuptools.package-data]\n"loopx"=["web/chat/**/*", "*.json"]\n'
        '"loopx.control_plane"=["*.ts", "*.json"]\n',
        encoding="utf-8",
    )
    for package in (
        "loopx",
        "loopx/presentation",
        "loopx/control_plane",
        "loopx/retired",
    ):
        directory = source / package
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "__init__.py").write_text("", encoding="utf-8")
    for name in (
        "loopx/presentation/chat_bundle.py",
        "loopx/control_plane/content_digest.py",
    ):
        shutil.copyfile(ROOT / name, source / name)
    for name, content in {
        "loopx/current.py": "VALUE = 'first'\n",
        "loopx/obsolete.py": "VALUE = 'retired'\n",
        "loopx/retired/writer.py": "VALUE = 'retired package'\n",
        "loopx/control_plane/current.ts": "export const current = true;\n",
        "loopx/control_plane/obsolete.ts": "export const obsolete = true;\n",
        "loopx/retained.json": '{"current":true}',
        "loopx/obsolete.json": '{"obsolete":true}',
    }.items():
        (source / name).write_text(content, encoding="utf-8")
    bundle = source / "loopx/web/chat"
    (bundle / "assets").mkdir(parents=True)
    files = {
        "index.html": '<script src="/chat/assets/current.js"></script>',
        "manifest.webmanifest": "{}",
        "assets/current.js": "current code",
        "assets/previous.js": "previous delivery code",
        "asset-retention.json": json.dumps(
            {
                "schema_version": "loopx_chat_asset_retention_v1",
                "generations": [["assets/current.js"], ["assets/previous.js"]],
            }
        ),
    }
    for name, content in files.items():
        (bundle / name).write_text(content, encoding="utf-8")
    (bundle / "bundle-manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "loopx_chat_bundle_v1",
                "current_assets": ["assets/current.js"],
                "files": {
                    name: hashlib.sha256((bundle / name).read_bytes()).hexdigest()
                    for name in files
                },
            }
        ),
        encoding="utf-8",
    )
    return source


def run_setup(source, *arguments):
    environment = {
        key: value for key, value in os.environ.items() if key != "PYTHONPATH"
    }
    return subprocess.run(
        [sys.executable, "setup.py", *arguments],
        cwd=source,
        env=environment,
        text=True,
        capture_output=True,
        timeout=180,
        check=False,
    )


def wheel(source, output, *, keep_temp=False, skip_build=False):
    arguments = ["bdist_wheel", "--dist-dir", str(output)]
    if keep_temp:
        arguments.append("--keep-temp")
    if skip_build:
        arguments.append("--skip-build")
    result = run_setup(source, *arguments)
    assert result.returncode == 0, result.stdout + result.stderr
    with zipfile.ZipFile(next(output.glob("*.whl"))) as archive:
        return {
            name: archive.read(name)
            for name in archive.namelist()
            if name.startswith("loopx/")
        }


def test_manager_discovery_projection_ships_with_its_skill(checkout, tmp_path):
    """The installed lazy handler must have its original typed dependency."""
    package = "loopx.capabilities.manager_context"
    data = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["setuptools"]["package-data"]
    with (checkout / "pyproject.toml").open("a") as configuration:
        configuration.write(f'"{package}"={json.dumps(data[package])}\n')
    for name in ("loopx/capabilities", "loopx/capabilities/manager_context"):
        directory = checkout / name
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "__init__.py").write_text("", encoding="utf-8")
    resources = (
        "loopx/capabilities/manager_context/discovery_projection.ts",
        "loopx/capabilities/manager_context/skills/loopx-manager/SKILL.md",
        "loopx/capabilities/manager_context/templates/REPORTING.md",
        "loopx/capabilities/manager_context/templates/SESSION_REPORTING.md",
        "loopx/capabilities/manager_context/templates/FOLLOWTHROUGH.md",
    )
    for name in resources:
        target = checkout / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, target)
    packaged = wheel(checkout, tmp_path / "manager-wheel")
    for name in resources:
        assert name in packaged, f"installed manager discovery dependency missing: {name}"
        assert packaged[name] == (ROOT / name).read_bytes()


def test_root_wheel_ships_control_plane_policies_and_restores_via_cli(
    checkout, tmp_path
):
    """Exercise the TypeScript owners through an isolated root wheel installation."""
    from loopx.control_plane.handoff.handoff_fragments import (
        render_handoff_transport,
        split_handoff_text,
    )

    package_data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))[
        "tool"
    ]["setuptools"]["package-data"]
    assert "*.ts" in package_data.get("loopx.control_plane.handoff", [])

    # Build with root [tool.setuptools.package-data] (keeping lightweight chat bundle, no OAR npm).
    pyproject_lines = [
        '[project]\nname = "loopx-build-fixture"\nversion = "0.0.0"',
        '[project.scripts]\nloopx = "loopx.entrypoint:main"',
        '[tool.setuptools.packages.find]\ninclude = ["loopx*"]\nexclude = ["loopx.control_plane.oar*"]',
        '[tool.setuptools.package-data]\n"loopx" = ["web/chat/**/*", "*.json"]',
        *(
            f"{json.dumps(pkg)} = {json.dumps(patterns)}"
            for pkg, patterns in package_data.items()
            if pkg not in {"loopx", "loopx.control_plane.oar"}
        ),
    ]
    (checkout / "pyproject.toml").write_text("\n".join(pyproject_lines) + "\n", encoding="utf-8")
    shutil.copytree(
        ROOT / "loopx",
        checkout / "loopx",
        dirs_exist_ok=True,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "web", "node_modules", "oar"),
    )

    lark = Path("packages/loopx-lark/src")
    shutil.copytree(ROOT / lark, checkout / lark)
    wheel_dir = tmp_path / "handoff-wheel"
    packaged = wheel(checkout, wheel_dir)
    for module in (ROOT / lark).glob("*.ts"):
        assert packaged["loopx/" + module.relative_to(ROOT).as_posix()] == module.read_bytes()
    for policy_rel in (
        "loopx/control_plane/domain_pack/external_event_ledger.ts",
        "loopx/control_plane/domain_pack/manifest.ts",
        "loopx/control_plane/handoff/handoff_fragments_policy.ts",
        "loopx/control_plane/status/agent_lane_projection_policy.ts",
        "loopx/control_plane/verify_tree/frontier.ts",
        "loopx/control_plane/verify_tree/release.ts",
    ):
        assert policy_rel in packaged, f"root wheel missing packaged TS owner: {policy_rel}"
        assert packaged[policy_rel] == (ROOT / policy_rel).read_bytes()

    destination = tmp_path / "installed-handoff"
    venv.EnvBuilder(with_pip=True).create(destination)
    python = destination / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    install = subprocess.run(
        [str(python), "-m", "pip", "install", "--no-index", "--no-deps", str(next(wheel_dir.glob("*.whl")))],
        check=False, text=True, capture_output=True, timeout=60,
    )
    assert install.returncode == 0, install.stdout + install.stderr

    env = {k: v for k, v in os.environ.items() if k not in {"PYTHONPATH", "NODE_PATH"}}
    isolated = subprocess.run(
        [str(python), "-I", "-c",
         """
from pathlib import Path
import sys
import loopx
from loopx.control_plane.domain_pack_manifest import validate_domain_pack_manifest
from loopx.control_plane.effect_runtime import effect_runtime_result
from loopx.extensions.lark.provider import doctor_lark_provider

doctor_lark_provider()
assert Path(loopx.__file__).resolve().is_relative_to(Path(sys.prefix).resolve())
invalid = validate_domain_pack_manifest({})
assert not invalid["ok"] and any(v["code"] == "invalid_schema_version" for v in invalid["violations"])
assert effect_runtime_result("verify_tree.release", {"operation": "requirements"})["pack_ids"]
assert effect_runtime_result("verify_tree.release", {"operation": "verify"}) == {"valid": False}
"""],
        cwd=tmp_path, env=env, text=True, capture_output=True, timeout=30, check=False,
    )
    assert isolated.returncode == 0, isolated.stdout + isolated.stderr

    for resource in (
        "loopx/canary/module_metric_baseline.json",
        "loopx/capabilities/reward_memory/OUTBOUND.md",
        "loopx/capabilities/reward_memory/OUTBOUND.zh-CN.md",
    ):
        assert packaged[resource] == (ROOT / resource).read_bytes()

    plain_text = "# Plain Handoff\n\nVerify installed wheel restores plain markdown.\n"
    oversized_text = "\n".join([
        "# Fragmented Handoff",
        "```bash",
        "loopx " + " ".join(f"--opt-{i}=val-{i}" for i in range(180)),
        "```",
        "tail-marker",
    ])
    shards = split_handoff_text(oversized_text)
    assert len(shards) > 1
    plain_file, fragmented_file = tmp_path / "plain.md", tmp_path / "fragmented.md"
    plain_file.write_text(plain_text, encoding="utf-8")
    fragmented_file.write_text(render_handoff_transport(oversized_text, shards), encoding="utf-8")

    cli_bin = destination / ("Scripts/loopx.exe" if os.name == "nt" else "bin/loopx")
    for fixture_file, expected_text in ((plain_file, plain_text), (fragmented_file, oversized_text)):
        restored = subprocess.run(
            [str(cli_bin), "handoff", "restore", "--input-format", "markdown",
             "--format", "markdown", "--input", str(fixture_file)],
            cwd=tmp_path, env=env, text=True, capture_output=True, timeout=30, check=False,
        )
        assert restored.returncode == 0, restored.stdout + restored.stderr
        assert restored.stdout == expected_text


def test_oar_session_host_survives_wheel_install_and_offline_sdist_rebuild(checkout, tmp_path, monkeypatch):
    """A clean install must start the real daemon without checkout npm packages."""
    if shutil.which("npm.cmd" if os.name == "nt" else "npm") is None:
        pytest.skip("source distribution build requires npm")
    package = "loopx.control_plane.oar"
    data = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["setuptools"]["package-data"]
    with (checkout / "pyproject.toml").open("a") as configuration:
        configuration.write(f'"{package}"={json.dumps(data.get(package, []))}\n')
        configuration.write('"*"=["*.ts", "*.json", "*.js", "*.mjs"]\n')
    # Keep the real daemon and its TS imports. Rebuilding unrelated Python
    # capabilities in every wheel and sdist can exhaust the test timeout.
    plane = Path("loopx/control_plane")
    shutil.copytree(ROOT / plane, checkout / plane, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("*.py", "__pycache__", "*.pyc", "node_modules"))
    for name in ("package.json", "package-lock.json", "MANIFEST.in"):
        shutil.copyfile(ROOT / name, checkout / name)
    resources = [
        Path("loopx/__init__.py"),
        Path("loopx/file_lock.py"),
        Path("loopx/extensions/__init__.py"),
        Path("loopx/extensions/process_runtime.py"),
        Path("loopx/hosts/__init__.py"),
        Path("loopx/hosts/oar_client.py"),
        Path("loopx/hosts/oar_deadline.py"),
        Path("loopx/hosts/oar_distribution.py"),
        Path("loopx/hosts/oar_error_details.py"),
        Path("loopx/hosts/oar_guarded_turn.py"),
        plane / "__init__.py",
        plane / "runtime/__init__.py",
        plane / "runtime/file_paths.py",
        plane / "runtime/node_probe.py",
        plane / "runtime/startup_timing.py",
        plane / "runtime/private_permissions.py",
        plane / "turn_driver/__init__.py",
        plane / "turn_driver/windows_host_job.py",
        *(path.relative_to(ROOT) for path in (ROOT / "loopx/control_plane/oar").glob("*.ts")),
    ]
    assert Path("loopx/control_plane/oar/session_host_server.ts") in resources
    for name in resources:
        target = checkout / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, target)
    packaged = wheel(checkout, tmp_path / "oar-wheel")
    for name in resources:
        assert name.as_posix() in packaged, f"installed OAR runtime dependency missing: {name}"
        assert packaged[name.as_posix()] == (ROOT / name).read_bytes()
    prefix = "loopx/control_plane/oar/"
    assert prefix + "node_modules/@botiverse/oar/LICENSE" in packaged
    assert prefix + "node_modules/@botiverse/oar/assets/brands/NOTICE.md" in packaged
    assert not any(name.endswith(".node") for name in packaged)
    assert not (checkout / prefix / "node_modules").exists()

    def installed_roundtrip(artifact: Path, destination: Path) -> None:
        venv.EnvBuilder(with_pip=True).create(destination)
        python = destination / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        subprocess.run([str(python), "-m", "pip", "install", "--no-index", "--no-deps", str(artifact)],
                       check=True, capture_output=True, timeout=60)
        environment = {key: value for key, value in os.environ.items() if key not in {"PYTHONPATH", "NODE_PATH"}}
        environment["CODEX_HOME"] = str(destination / "codex-home")
        provider = destination / "codex-fixture.py"
        provider.write_text(f"#!{python}\n" + '''
import json, sys
if "--version" in sys.argv:
    print("codex-cli 0.169.1")
    raise SystemExit
if "--help" in sys.argv:
    print("Usage: codex app-server [OPTIONS]")
    raise SystemExit
thread = "00000000-0000-4000-8000-000000000001"
def emit(value):
    print(json.dumps(value), flush=True)
for line in sys.stdin:
    frame = json.loads(line)
    if "id" not in frame:
        continue
    method, params = frame.get("method"), frame.get("params", {})
    result = {}
    if method == "initialize":
        result = {"userAgent": "codex-cli/0.169.1"}
    elif method in {"thread/start", "thread/resume"}:
        result = {"thread": {"id": thread, "cwd": params.get("cwd"), "turns": []},
                  "model": "fixture", "sandbox": {"type": "readOnly"}}
    elif method == "turn/start":
        result = {"turn": {"id": "turn-1", "status": "inProgress"}}
    emit({"id": frame["id"], "result": result})
    if method == "turn/start":
        emit({"method": "turn/started", "params": {"threadId": thread, "turn": {"id": "turn-1"}}})
        emit({"method": "item/completed", "params": {"threadId": thread, "turnId": "turn-1",
              "item": {"id": "answer-1", "type": "agentMessage", "text": "packaged roundtrip"}}})
        emit({"method": "turn/completed", "params": {"threadId": thread,
              "turn": {"id": "turn-1", "status": "completed", "items": []}}})
''', encoding="utf-8")
        provider.chmod(0o755)
        executable = provider
        if os.name == "nt":
            executable = destination / "codex-fixture.cmd"
            executable.write_text(f'@"{python}" -u "{provider}" %*\n', encoding="utf-8")
        environment["OAR_CODEX_BIN"] = str(executable)
        result = subprocess.run([str(python), "-I", "-c", '''
from pathlib import Path
import sys
import loopx
from loopx.hosts.oar_client import OarSessionClient, collect_oar_runtime_readiness, oar_package_manifest_path
assert Path(loopx.__file__).resolve().is_relative_to(Path(sys.prefix).resolve())
assert oar_package_manifest_path().resolve().is_relative_to(Path(sys.prefix).resolve())
assert collect_oar_runtime_readiness()["ready"] is True
client = OarSessionClient(runtime_dir=Path(sys.prefix) / "oar-host")
try:
    assert client.health()["ok"] is True
    opened = client.open_session({"runtimeId": "codex", "cwd": sys.prefix,
                                  "permissionMode": "read_only"})
    result = client.prompt({"sessionKey": opened["session_key"], "input": "qualification"}, timeout=10)
    assert result["text"] == "packaged roundtrip", result
    client.close_session(opened["session_key"])
finally:
    client.shutdown()
    client.close_transport()
'''], cwd=tmp_path, env=environment, text=True, capture_output=True, timeout=30)
        assert result.returncode == 0, result.stdout + result.stderr

    installed_roundtrip(next((tmp_path / "oar-wheel").glob("*.whl")), tmp_path / "installed")
    source_output = tmp_path / "sdist"
    result = run_setup(checkout, "sdist", "--dist-dir", str(source_output))
    assert result.returncode == 0, result.stdout + result.stderr
    expanded = tmp_path / "expanded"
    with tarfile.open(next(source_output.glob("*.tar.gz"))) as archive:
        archive.extractall(expanded, filter="data")
    source = next(expanded.iterdir())
    for name in ("package.json", "package-lock.json"):
        assert (source / name).read_bytes() == (ROOT / name).read_bytes()
    # npm would fail even in offline cache mode: rebuilding must use the sdist.
    tools = tmp_path / "tools"
    tools.mkdir()
    npm = tools / ("npm.cmd" if os.name == "nt" else "npm")
    npm.write_text("@exit /b 91\n" if os.name == "nt" else "#!/bin/sh\nexit 91\n")
    npm.chmod(0o755)
    monkeypatch.setenv("PATH", str(tools) + os.pathsep + os.environ["PATH"])
    rebuilt = wheel(source, tmp_path / "rebuilt")
    assert {name: content for name, content in rebuilt.items() if name.startswith(prefix)} == {
        name: content for name, content in packaged.items() if name.startswith(prefix)
    }
    installed_roundtrip(next((tmp_path / "rebuilt").glob("*.whl")), tmp_path / "reinstalled")
    repacked = run_setup(source, "sdist", "--dist-dir", str(tmp_path / "repacked"))
    assert repacked.returncode == 0, repacked.stdout + repacked.stderr
    lock = source / "package-lock.json"
    original_lock = lock.read_bytes()
    lock.write_bytes(original_lock + b"\n")
    stale = run_setup(source, "build_py")
    assert stale.returncode != 0 and "does not match the npm manifest/lock" in stale.stderr
    lock.write_bytes(original_lock)
    script = source / prefix / "node_modules/@botiverse/oar/dist/brands.js"
    script.write_text("throw new Error('corrupt dependency');\n")
    changed = run_setup(source, "build_py")
    assert changed.returncode != 0 and "files changed or are missing" in changed.stderr


@pytest.mark.parametrize("keep_temp", [False, True])
def test_reused_build_removes_deleted_sources_and_keeps_current_resources(
    checkout, tmp_path, keep_temp
):
    first = wheel(checkout, tmp_path / "first", keep_temp=keep_temp)
    obsolete = {
        "loopx/obsolete.py",
        "loopx/control_plane/obsolete.ts",
        "loopx/obsolete.json",
        "loopx/retired/__init__.py",
        "loopx/retired/writer.py",
    }
    assert obsolete <= first.keys()
    for name in obsolete:
        (checkout / name).unlink()
    (checkout / "loopx/retired").rmdir()
    (checkout / "loopx/current.py").write_text("VALUE = 'second'\n", encoding="utf-8")
    # An unrelated build output is outside the LoopX package hook's ownership.
    unrelated = checkout / "build/lib/other-package.bin"
    unrelated.write_bytes(b"preserve unrelated build output")
    second = wheel(checkout, tmp_path / "second", keep_temp=keep_temp)
    assert not obsolete & second.keys()
    assert second["loopx/current.py"] == b"VALUE = 'second'\n"
    assert (
        second["loopx/control_plane/current.ts"]
        == first["loopx/control_plane/current.ts"]
    )
    assert second["loopx/retained.json"] == first["loopx/retained.json"]
    for name in first:
        if name.startswith("loopx/web/chat/"):
            assert second[name] == first[name]
    assert unrelated.read_bytes() == b"preserve unrelated build output"
    assert wheel(checkout, tmp_path / "third", keep_temp=keep_temp) == second


def test_invalid_frontend_does_not_clear_previous_build(checkout, tmp_path):
    first = wheel(checkout, tmp_path / "first")
    (checkout / "loopx/web/chat/assets/current.js").write_text(
        "corrupt", encoding="utf-8"
    )
    result = run_setup(checkout, "build_py")
    assert result.returncode != 0
    assert "bundle file changed" in result.stderr
    assert (checkout / "build/lib/loopx/current.py").read_bytes() == first[
        "loopx/current.py"
    ]


def test_explicit_skip_build_packages_the_selected_existing_build(checkout, tmp_path):
    first = wheel(checkout, tmp_path / "first", keep_temp=True)
    (checkout / "loopx/current.py").write_text(
        "VALUE = 'not built'\n", encoding="utf-8"
    )
    second = wheel(checkout, tmp_path / "second", skip_build=True)
    assert second == first


@pytest.mark.parametrize(
    "command,option", [("build_py", "--build-lib"), ("bdist_wheel", "--bdist-dir")]
)
def test_build_destination_cannot_overlap_source(checkout, command, option):
    original = (checkout / "loopx/current.py").read_bytes()
    result = run_setup(checkout, command, option, ".")
    assert result.returncode != 0
    assert "outside the LoopX source package" in result.stderr
    assert (checkout / "loopx/current.py").read_bytes() == original


def test_editable_build_does_not_require_assets_or_clear_outputs(checkout):
    shutil.rmtree(checkout / "loopx/web/chat")
    marker = checkout / "build/lib/loopx/marker"
    marker.parent.mkdir(parents=True)
    marker.write_bytes(b"preserve editable output")
    # Exercise setuptools' same declared command class in editable mode.
    script = (
        "import runpy; from setuptools import Distribution; import setuptools; "
        "setuptools.setup=lambda **kwargs: None; "
        "hook=runpy.run_path('setup.py')['BuildWithFrontend']; "
        "command=hook(Distribution({'packages':['loopx']})); "
        "command.ensure_finalized(); command.editable_mode=True; command.run()"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=checkout,
        text=True,
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert marker.read_bytes() == b"preserve editable output"


def test_wheel_and_sdist_package_vendored_agent_lark_ui_assets(checkout, tmp_path):
    extension = checkout / "loopx/extensions/lark/extension.toml"
    extension.parent.mkdir(parents=True, exist_ok=True)
    extension.write_text('id = "loopx-lark"\n', encoding="utf-8")
    lark = Path("packages/loopx-lark/src")
    shutil.copytree(ROOT / lark, checkout / lark)
    shutil.copyfile(ROOT / "MANIFEST.in", checkout / "MANIFEST.in")
    (checkout / "package.json").write_text('{"name":"fixture"}\n', encoding="utf-8")
    (checkout / "package-lock.json").write_text('{"lockfileVersion":3}\n', encoding="utf-8")
    vendor_files = (
        "LICENSE",
        "hitl-card.mjs",
        "index.d.mts",
        "index.mjs",
        "package.json",
        "table-card.mjs",
    )

    packaged = wheel(checkout, tmp_path / "vendor-wheel")
    for name in vendor_files:
        relative = Path("packages/loopx-lark/src/vendor/agent-lark-ui") / name
        assert f"loopx/{relative.as_posix()}" in packaged, f"wheel omitted {name}"
        assert packaged[f"loopx/{relative.as_posix()}"] == (ROOT / relative).read_bytes()

    source_output = tmp_path / "vendor-sdist"
    result = run_setup(checkout, "sdist", "--dist-dir", str(source_output))
    assert result.returncode == 0, result.stdout + result.stderr
    with tarfile.open(next(source_output.glob("*.tar.gz"))) as archive:
        names = set(archive.getnames())
    root = next(name for name in names if name).split("/", 1)[0]
    for name in vendor_files:
        relative = f"packages/loopx-lark/src/vendor/agent-lark-ui/{name}"
        assert f"{root}/{relative}" in names, f"sdist omitted {name}"
