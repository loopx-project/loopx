"""Exercise the private Node wheel and installed Core outside the checkout."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import venv


def verify(dist: Path, arch: str, root: Path) -> None:
    core, = dist.glob("loopx_core-*.whl")
    source, = dist.glob("loopx_node_runtime-*.tar.gz")
    venv.create(root / "env", with_pip=True)
    windows = os.name == "nt"
    scripts = root / "env" / ("Scripts" if windows else "bin")
    python = scripts / ("python.exe" if windows else "python")
    cli = scripts / ("loopx.exe" if windows else "loopx")
    pip = [python, "-I", "-m", "pip", "--no-cache-dir"]
    wheels = root / "wheels"
    subprocess.run([*pip, "wheel", "--wheel-dir", wheels, source, core], cwd=root, check=True)
    runtime, = wheels.glob("loopx_node_runtime-*.whl")
    print(f"{runtime.name}: {runtime.stat().st_size} bytes", flush=True)
    subprocess.run([*pip, "install", "--no-index", "--find-links", wheels, core, runtime],
                   cwd=root, check=True)
    subprocess.run([*pip, "check"], cwd=root, check=True)
    binary = Path(subprocess.check_output(
        [python, "-I", "-m", "loopx_node_runtime"], cwd=root, text=True,
    ).strip())
    assert binary.resolve().is_relative_to((root / "env").resolve())
    manifest = json.loads(binary.with_name("runtime.json").read_text(encoding="utf-8"))
    assert subprocess.check_output([binary, "-p", "process.arch"], text=True).strip() == arch

    # Keep both the serving runtime and its retirement in this disposable namespace.
    env = {**os.environ, "LOOPX_NODE_BIN": str(binary), "LOOPX_USAGE_PING": "0",
           "TMPDIR": str(root), "TEMP": str(root), "TMP": str(root),
           "LOOPX_EFFECT_RUNTIME_TRANSPORT": "tcp"}

    def doctor(expected: int) -> dict:
        result = subprocess.run(
            [cli, "doctor", "--installation-only", "--deep", "--format", "json"],
            cwd=root, env=env,
            stdout=subprocess.PIPE, text=True, timeout=120,
        )
        assert result.returncode == expected, result.stdout
        return json.loads(result.stdout)["typescript_control_plane"]

    try:
        ready = doctor(0)
    finally:
        # An active node.exe cannot be uninstalled on Windows.
        subprocess.run(
            [python, "-I", "-c", "from loopx.control_plane.effect_runtime import restart_effect_runtime; "
             "restart_effect_runtime(wait_for_exit=True)"],
            cwd=root, env=env, check=True, timeout=30,
        )
    identity = ready["runtime_identity"]
    assert ready["semantic_probe"] == "passed", ready
    assert identity["sqlite_authority_qualified"] is True, identity
    assert identity["node_version"] == "v" + manifest["node_version"], identity
    print(arch, identity["node_version"], identity["sqlite_version"], flush=True)
    subprocess.run([*pip, "uninstall", "-y", "loopx-node-runtime"], cwd=root, check=True)
    assert not binary.exists()
    missing = doctor(1)
    assert (missing["status"], missing["semantic_probe"]) == ("missing", "not_run"), missing


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        verify(Path(sys.argv[1]).resolve(), sys.argv[2], Path(temp))
