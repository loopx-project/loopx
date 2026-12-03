from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

root = Path(sys.argv[1]).resolve()
source = sys.argv[2]
released = "2.4.1"
candidate = "2.4.2rc1"
old_wheel = root / "released" / f"loopx-{released}-py3-none-any.whl"
assert sha256(old_wheel.read_bytes()).hexdigest() == "69f855512a01a79504e3ad14f7bcf0652135ba4782124f02bd4673888b12e007"
wheels = sorted((root / "candidate").glob("loopx*-*.whl"))
assert len(wheels) == 9
goal = "pipx-assembly-fixture"
text = "[P1] Preserve the original installed task."

def command(args, *, env=None, cwd=None, check=True):
    result = subprocess.run(args, env=env, cwd=cwd, capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=105)
    if check and result.returncode:
        raise RuntimeError(f"{Path(args[0]).name}: {result.returncode}: {result.stderr[-1300:]} {result.stdout[-1400:]}")
    return result

def assemble(backend):
    trial = root / backend
    trial.mkdir()
    wheelhouse = trial / "wheelhouse"
    wheelhouse.mkdir()
    for wheel in (root / "released").glob("*.whl"):
        shutil.copy2(wheel, wheelhouse)
    empty_index = trial / "simple"
    empty_index.mkdir()
    for name in ("loopx", "pip", "packaging", "tzdata"):
        (empty_index / name).mkdir()
        (empty_index / name / "index.html").write_text("<html></html>")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PIP_", "PIPX_", "UV_")) and k not in {
        "PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "LOOPX_REGISTRY", "LOOPX_RUNTIME_ROOT",
    }}
    env.update(
        PIPX_HOME=str(trial / "pipx"), PIPX_BIN_DIR=str(trial / "bin"), PIPX_MAN_DIR=str(trial / "man"),
        PIPX_SHARED_LIBS=str(trial / "shared"), PIPX_VENV_CACHEDIR=str(trial / "venv-cache"),
        PIPX_DEFAULT_BACKEND=backend, PIP_CONFIG_FILE=os.devnull, PIP_DISABLE_PIP_VERSION_CHECK="1",
        UV_CACHE_DIR=str(trial / "uv-cache"), TMPDIR=str(trial), LOOPX_USAGE_PING="0",
    )
    args = f"--index-url={empty_index.as_uri()} --find-links={wheelhouse.as_uri()}"
    pipx = [sys.executable, "-m", "pipx"]
    old_cli = trial / "bin" / "loopx"
    new_cli = trial / "bin" / "loopx-split"
    project = trial / "project"
    project.mkdir()
    command(["git", "init", "-q"], env=env, cwd=project)
    runtime = trial / "state"
    runtime.mkdir()
    config = runtime / "machine" / "configuration.json"
    config.parent.mkdir()
    config.write_text(json.dumps({"schema_version": "loopx_machine_configuration_v0", "namespaces": {
        "goal_storage": {"schema_version": "loopx_goal_storage_defaults_v1", "new_goal_provider": "sqlite",
                         "canonical_creation": True, "new_goal_handoff_mode": "soft_claim"},
    }}))
    registry = project / ".loopx" / "registry.json"

    def cli(launcher, *arguments):
        return json.loads(command(
            [str(launcher), "--format", "json", "--registry", str(registry),
             "--runtime-root", str(runtime), *arguments],
            env=env, cwd=project,
        ).stdout)

    def doctor(launcher, version, companions):
        outcome = cli(launcher, "doctor", "--installation-only", "--deep")
        assert outcome["ok"] and outcome["service_runtime_identity"]["package_version"] == version
        assert sum(entry["ready"] for entry in outcome.get("companion_distributions", [])) == companions
        return outcome["service_runtime_identity"].get("package_fingerprint")

    command([*pipx, "install", "--backend", backend, "--python", sys.executable,
             "--pip-args=" + args, "loopx"], env=env, cwd=trial)
    old_fingerprint = doctor(old_cli, released, 0)
    created = cli(old_cli, "bootstrap", "--project", str(project), "--goal-id", goal,
                  "--objective", "Read a preserved Todo across an isolated package switch.", "--no-global-sync")
    assert created["ok"] and created["storage_target"]["provider"] == "sqlite", created
    added = cli(old_cli, "todo", "add", "--goal-id", goal, "--role", "agent",
                "--task-class", "advancement_task", "--action-kind", "smoke", "--text", text)
    assert added["added"] and added["todo_id"], added
    todo_id = added["todo_id"]
    def todo(launcher):
        reply = cli(launcher, "todo", "list", "--goal-id", goal, "--todo-id", todo_id)
        assert reply["authority_read"]["source_authority"] == "sqlite_v0"
        return reply["todo"]
    original = todo(old_cli)
    assert original["text"] == text and original["status"] == "open"
    registry_bytes = registry.read_bytes()

    for wheel in (*wheels, *((root / "dependencies").glob("*.whl"))):
        shutil.copy2(wheel, wheelhouse)
    command([*pipx, "install", "--backend", backend, "--python", sys.executable,
             "--include-deps", "--suffix=-split", "--pip-args=" + args + " --pre",
             f"loopx=={candidate}"], env=env, cwd=trial)
    split_fingerprint = doctor(new_cli, candidate, 7)
    assert split_fingerprint and split_fingerprint != old_fingerprint
    presets = cli(new_cli, "preset", "list")
    assert presets["ok"] and len(presets["presets"]) == 5
    selection = todo(new_cli)
    assert selection["text"] == original["text"] and selection["status"] == original["status"]
    assert doctor(old_cli, released, 0) == old_fingerprint
    command([*pipx, "uninstall", "loopx-split"], env=env, cwd=trial)
    assert not new_cli.exists() and doctor(old_cli, released, 0) == old_fingerprint
    assert todo(old_cli) == original and registry.read_bytes() == registry_bytes
    isolated = {"verified": True, "release_fingerprint": old_fingerprint, "split_fingerprint": split_fingerprint,
                "split_companions_ready": 7, "presets": 5, "original_sqlite_todo_readable": True,
                "prior_launcher_healthy_after_split_uninstall": True}
    print(json.dumps({"backend": backend, "isolated": isolated}), flush=True)
    return {"trial": trial, "args": args, "env": env, "pipx": pipx, "old_cli": old_cli,
            "project": project, "runtime": runtime, "registry": registry, "isolated": isolated}

def in_place(context):
    trial, env = context["trial"], context["env"]
    launcher = context["old_cli"]
    upgraded = command([*context["pipx"], "upgrade", "--pip-args=" + context["args"] + " --pre", "loopx"],
                       env=env, cwd=trial, check=False)
    located_python = trial / "pipx" / "venvs" / "loopx" / "bin" / "python"
    inventory = '''
from importlib.metadata import PackageNotFoundError, distribution
import json
data = {}
for name in ("loopx", "loopx-core"):
    try:
        installed = distribution(name)
    except PackageNotFoundError:
        data[name] = None
        continue
    rows = [row for row in installed.files or () if not row.name.endswith(".pyc")]
    module_path = installed.locate_file("loopx/entrypoint.py")
    data[name] = {"version": installed.version, "record_files": len(rows),
                  "record_files_missing": sum(not installed.locate_file(row).is_file() for row in rows),
                  "entrypoint_file_present": module_path.is_file()}
print(json.dumps(data))
'''
    observed = json.loads(command([str(located_python), "-I", "-c", inventory], env=env, cwd=trial).stdout)
    checked = None
    if launcher.is_file():
        result = command([str(launcher), "--format", "json", "doctor", "--installation-only", "--deep"],
                         env=env, cwd=trial, check=False)
        checked = result.returncode
    return {"upgrade_exit": upgraded.returncode, "installed": observed, "launcher_present": launcher.is_file(),
            "deep_doctor_exit": checked, "split_version_selected": observed["loopx"]["version"] == candidate}

cases = {}
for backend in ("pip", "uv"):
    row = {}
    try:
        context = assemble(backend)
        row["isolated"] = context["isolated"]
        row["in_place"] = in_place(context)
    except (AssertionError, RuntimeError, ValueError, KeyError, OSError, subprocess.TimeoutExpired) as error:
        row["qualification_error"] = str(error)[-1600:]
    cases[backend] = row
    print(json.dumps({"backend": backend, "result": row}), flush=True)

receipt = {
    "source": source, "candidate_version": candidate, "released_version": released, "version_override_only": True,
    "released_wheel_sha256": sha256(old_wheel.read_bytes()).hexdigest(),
    "candidate_wheel_sha256": {wheel.name: sha256(wheel.read_bytes()).hexdigest() for wheel in wheels},
    "pipx": command([sys.executable, "-m", "pipx", "--version"]).stdout.strip(),
    "uv": command(["uv", "--version"]).stdout.strip(),
    "python": sys.version.split()[0], "cases": cases,
}
(root / "pipx-release-proof.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
assert all("qualification_error" not in row and row["in_place"]["split_version_selected"] for row in cases.values())
