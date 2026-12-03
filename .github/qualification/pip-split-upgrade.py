from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile

root = Path(sys.argv[1])
expected_source = sys.argv[2]
assert subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip() == expected_source
[wheel] = (root / "dist").glob("loopx-*.whl")
index = root / "index"
index.mkdir()
state = root / "state"
state.mkdir()
registry = state / "registry.json"
registry.write_text(json.dumps({"schema_version": "0.1", "goals": [], "common_runtime_root": str(state)}))
registry_before = registry.read_bytes()

def fixture_wheel(name, version, *, requirement=None, payload=None):
    distribution = name.replace("-", "_")
    info = f"{distribution}-{version}.dist-info"
    entries = dict(payload or {})
    requires = f"Requires-Dist: {requirement}\n" if requirement else ""
    entries[f"{info}/METADATA"] = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n{requires}\n"
    entries[f"{info}/WHEEL"] = (
        "Wheel-Version: 1.0\nGenerator: loopx-split-layout-fixture\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    )
    entries[f"{info}/RECORD"] = "\n".join(f"{entry},," for entry in (*entries, f"{info}/RECORD")) + "\n"
    with ZipFile(index / f"{distribution}-{version}-py3-none-any.whl", "w") as target:
        for member, data in entries.items():
            target.writestr(member, data)

fixture_wheel("loopx-core", "99.0.0rc1", payload={
    "loopx/entrypoint.py": "raise RuntimeError('This candidate must never be installed in the existing environment')\n",
})
fixture_wheel("loopx", "99.0.0rc1", requirement="loopx-core==99.0.0rc1")
env = {key: value for key, value in os.environ.items()
       if not key.startswith("PIP_") and key not in {"PYTHONPATH", "PYTHONHOME", "LOOPX_REGISTRY", "LOOPX_RELEASE_ROOT"}}
env.update(PIP_CONFIG_FILE=os.devnull, PIP_NO_INDEX="1", PIP_FIND_LINKS=index.as_uri(),
           PIP_PRE="1", PIP_DISABLE_PIP_VERSION_CHECK="1", LOOPX_USAGE_PING="0",
           LOOPX_UPDATE_STATE_DIR=str(state / "update-operations"))
subprocess.run([sys.executable, "-m", "venv", str(root / "installed")], check=True, env=env)
python = str(root / "installed" / "bin" / "python")
loopx = str(root / "installed" / "bin" / "loopx")

def run(command, expected=0):
    result = subprocess.run(command, cwd=state, env=env, text=True, encoding="utf-8", errors="replace",
                            capture_output=True, timeout=120)
    if result.returncode != expected:
        raise RuntimeError(f"{Path(command[0]).name}: exit {result.returncode}, expected {expected}\n"
                           + result.stdout[-1600:] + "\n" + result.stderr[-1600:])
    return result.stdout

run([python, "-m", "pip", "install", "--no-deps", str(wheel)])
pip_selection = json.loads(run([python, "-m", "pip", "install", "-U", "--dry-run", "--report", "-", "--quiet", "loopx"]))
assert {row["metadata"]["name"]: row["metadata"]["version"] for row in pip_selection["install"]} == {
    "loopx": "99.0.0rc1", "loopx-core": "99.0.0rc1",
}
metadata_inventory = '''
from hashlib import sha256
from importlib.metadata import PackageNotFoundError, distribution
import json
package = distribution("loopx")
try:
    distribution("loopx-core")
except PackageNotFoundError:
    pass
else:
    raise RuntimeError("The split dependency was installed")
files = {}
for row in package.files:
    if str(row).endswith(".pyc"):
        continue
    path = package.locate_file(row)
    if not path.is_file():
        raise RuntimeError(f"Owned package file vanished: {row.name}")
    files[str(row)] = sha256(path.read_bytes()).hexdigest()
print(json.dumps({"version": package.version, "files": files}, sort_keys=True))
'''
before = run([python, "-I", "-c", metadata_inventory])
result = json.loads(run([loopx, "--registry", str(registry), "--runtime-root", str(state),
                         "--format", "json", "update", "apply"], expected=1))
assert result["ok"] is False and result["changes_applied"] is False
assert "split layout" in result.get("error", ""), result.get("error")
assert result["execution"] is None
assert result["plan"]["mutates_release_install"] is False
assert result["next_action"]["kind"] == "review_update_target"
assert "split layout" in result["error"] and "separate environment" in result["error"]
assert result["automation_prompt_upgrade"]["status"] == "skipped_runtime_update_failed"
[operation_result] = (state / "update-operations").glob("*/result.json")
persisted = json.loads(operation_result.read_text(encoding="utf-8"))
assert persisted["error"] == result["error"] and persisted["changes_applied"] is False
assert run([python, "-I", "-c", metadata_inventory]) == before
assert registry.read_bytes() == registry_before
assert "loopx " + json.loads(before)["version"] in run([loopx, "--version"])
receipt = {"source": expected_source, "installed_version": json.loads(before)["version"],
           "wheel_sha256": sha256(wheel.read_bytes()).hexdigest(),
           "resolved_split_target": "99.0.0rc1", "changed_package_files": 0,
           "checked_owned_files": len(json.loads(before)["files"]),
           "installed_cli_still_usable": True, "split_dependency_installed": False,
           "operation_receipt_preserved": True, "status": "refused_before_mutation"}
(root / "installed-updater-receipt.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
print(json.dumps(receipt))
