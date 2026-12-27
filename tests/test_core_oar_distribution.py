"""The standalone Core wheel owns a usable, offline-rebuildable OAR bridge."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import venv
import zipfile

import pytest

from tests.test_core_distribution import _prepare_module

ROOT = Path(__file__).resolve().parents[1]
LARK_VENDOR_FILES = (
    "LICENSE",
    "hitl-card.mjs",
    "index.d.mts",
    "index.mjs",
    "package.json",
    "table-card.mjs",
)


def test_core_wheel_installs_oar_and_rebuilds_offline(tmp_path, monkeypatch):
    pytest.importorskip("setuptools", reason="requires the declared build backend")
    node = shutil.which("node")
    if node is None or shutil.which("npm.cmd" if os.name == "nt" else "npm") is None:
        pytest.skip("building the source bridge requires Node.js and npm")
    source = _prepare_module().prepare_core_source(tmp_path / "source")

    def build(root, output, kind="bdist_wheel", *, success=True):
        command = [sys.executable, "setup.py", kind, "--dist-dir", str(output)]
        if not (root / "setup.py").is_file():
            command = [sys.executable, "-c", "from setuptools import setup; setup()", kind, "--dist-dir", str(output)]
        result = subprocess.run(command, cwd=root, capture_output=True, text=True, timeout=120)
        assert (result.returncode == 0) is success, result.stdout + result.stderr
        return result

    dist = tmp_path / "dist"
    build(source, dist)
    artifact = next(dist.glob("*.whl"))
    prefix = "loopx/control_plane/oar/"
    vendor_prefix = "loopx/packages/loopx-lark/src/vendor/agent-lark-ui/"
    vendor_assets = {
        f"{vendor_prefix}{name}": (
            ROOT / "packages/loopx-lark/src/vendor/agent-lark-ui" / name
        ).read_bytes()
        for name in LARK_VENDOR_FILES
    }
    with zipfile.ZipFile(artifact) as wheel:
        assert prefix + "node_modules/@botiverse/oar/LICENSE" in wheel.namelist()
        assert prefix + "node_modules/@botiverse/oar/assets/brands/NOTICE.md" in wheel.namelist()
        manifest = json.loads(wheel.read(prefix + "npm-runtime-manifest.json"))
        assert manifest["packages"]["node_modules/@botiverse/oar"] == "0.145.0"
        assert not any(name.endswith(".node") for name in wheel.namelist())
        assert {name: wheel.read(name) for name in vendor_assets} == vendor_assets
        bundled = {name: wheel.read(name) for name in wheel.namelist() if name.startswith(prefix)}
    assert not (source / prefix / "node_modules").exists()

    installed = tmp_path / "installed"
    venv.EnvBuilder(with_pip=True).create(installed)
    python = installed / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    subprocess.run([str(python), "-m", "pip", "install", "--no-index", "--no-deps", str(artifact)],
                   check=True, capture_output=True, timeout=60)
    provider = tmp_path / "codex-fixture.mjs"
    provider.write_text(f"#!{node}\n" + '''
import { createInterface } from "node:readline";
if (process.argv.includes("--version")) { console.log("codex-cli 0.169.1"); process.exit(0); }
if (process.argv.includes("--help")) { console.log("Usage: codex app-server [OPTIONS]"); process.exit(0); }
const thread = "00000000-0000-4000-8000-000000000001";
const emit = value => process.stdout.write(JSON.stringify(value) + "\\n");
createInterface({ input: process.stdin }).on("line", line => {
  const request = JSON.parse(line);
  if (request.id === undefined) return;
  const result = request.method === "initialize" ? { userAgent: "codex-cli/0.169.1" }
    : request.method === "thread/start" ? {
      thread: { id: thread, cwd: request.params.cwd, turns: [] },
      model: "fixture", sandbox: { type: "readOnly" },
    } : request.method === "turn/start" ? { turn: { id: "turn-1", status: "inProgress" } } : {};
  emit({ id: request.id, result });
  if (request.method === "turn/start") {
    emit({ method: "turn/started", params: { threadId: thread, turn: { id: "turn-1" } } });
    emit({ method: "item/completed", params: { threadId: thread, turnId: "turn-1",
      item: { id: "answer-1", type: "agentMessage", text: "installed core roundtrip" } } });
    emit({ method: "turn/completed", params: { threadId: thread,
      turn: { id: "turn-1", status: "completed", items: [] } } });
  }
});
''', encoding="utf-8")
    provider.chmod(0o755)
    executable = provider
    if os.name == "nt":
        executable = tmp_path / "codex-fixture.cmd"
        executable.write_text(f'@"{node}" "{provider}" %*\n', encoding="utf-8")
    environment = {key: value for key, value in os.environ.items() if key not in {"PYTHONPATH", "NODE_PATH"}}
    environment["OAR_CODEX_BIN"] = str(executable)
    environment["CODEX_HOME"] = str(tmp_path / "codex-home")
    lark_provider = installed / (
        "Scripts/loopx-lark-provider.exe" if os.name == "nt" else "bin/loopx-lark-provider"
    )
    provider_doctor = subprocess.run(
        [str(lark_provider), "--doctor"],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert provider_doctor.returncode == 0, provider_doctor.stdout + provider_doctor.stderr
    result = subprocess.run([str(python), "-I", "-c", '''
import importlib.metadata as metadata
from pathlib import Path
import sys
import loopx
from loopx.hosts.oar_client import OarSessionClient, collect_oar_runtime_readiness, oar_package_manifest_path
assert metadata.version("loopx-core") == loopx.__version__
assert Path(loopx.__file__).resolve().is_relative_to(Path(sys.prefix).resolve())
assert oar_package_manifest_path().is_relative_to(Path(sys.prefix))
assert collect_oar_runtime_readiness()["ready"] is True
try: metadata.distribution("loopx")
except metadata.PackageNotFoundError: pass
else: raise AssertionError("the monolithic package must not supply Core dependencies")
client = OarSessionClient(runtime_dir=Path(sys.prefix) / "oar-host")
try:
    assert client.health()["ok"] is True
    opened = client.open_session({"runtimeId": "codex", "cwd": sys.prefix, "permissionMode": "read_only"})
    outcome = client.prompt({"sessionKey": opened["session_key"], "input": "qualification"}, timeout=10)
    assert outcome["kind"] == "ended" and outcome["outcome"]["kind"] == "completed", outcome
    assert outcome["text"] == "installed core roundtrip", outcome
    client.close_session(opened["session_key"])
finally:
    client.shutdown()
    client.close_transport()
'''], cwd=tmp_path, env=environment, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr

    build(source, tmp_path / "sdist", "sdist")
    expanded = tmp_path / "expanded"
    with tarfile.open(next((tmp_path / "sdist").glob("*.tar.gz"))) as archive:
        archive.extractall(expanded, filter="data")
    rebuilt_source = next(expanded.iterdir())
    blocked_tools = tmp_path / "blocked-tools"
    blocked_tools.mkdir()
    npm = blocked_tools / ("npm.cmd" if os.name == "nt" else "npm")
    npm.write_text("@exit /b 91\n" if os.name == "nt" else "#!/bin/sh\nexit 91\n")
    npm.chmod(0o755)
    monkeypatch.setenv("PATH", str(blocked_tools) + os.pathsep + os.environ["PATH"])
    build(rebuilt_source, tmp_path / "rebuilt")
    with zipfile.ZipFile(next((tmp_path / "rebuilt").glob("*.whl"))) as wheel:
        assert {name: wheel.read(name) for name in wheel.namelist() if name.startswith(prefix)} == bundled
        assert {name: wheel.read(name) for name in vendor_assets} == vendor_assets
    lock = rebuilt_source / "package-lock.json"
    lock.write_bytes(lock.read_bytes() + b"\n")
    rejected = build(rebuilt_source, tmp_path / "rejected", success=False)
    assert "does not match the npm manifest/lock" in rejected.stderr
