"""Real Core CLI/server + packaged Workbench + a replaceable model backend."""
import hashlib
import importlib
import json
from pathlib import Path
import pytest
import select
import shlex
import socket
import subprocess
import sys
import time

from loopx.chat.store import ChatSessionStore
from loopx.control_plane.effect_runtime import restart_effect_runtime

ROOT = Path(__file__).resolve().parents[5]
sys.path.insert(0, str(ROOT / "tests/control_plane"))
isolate_sqlite_runtime = importlib.import_module("canonical_authority_fixture").isolate_sqlite_runtime

LEGACY_DASHBOARD_CANDIDATES: tuple[str, ...] = (
    "deprecated/dashboard",
    "apps/presentation/dashboard",
)


def _legacy_dashboard_dir(repo_root: Path = ROOT) -> Path:
    for candidate in LEGACY_DASHBOARD_CANDIDATES:
        if (repo_root / candidate / "package.json").is_file():
            return repo_root / candidate
    for candidate in LEGACY_DASHBOARD_CANDIDATES:
        if (repo_root / candidate).is_dir():
            return repo_root / candidate
    return repo_root / LEGACY_DASHBOARD_CANDIDATES[-1]


def _run_packaged_journey(tmp_path, monkeypatch, *, with_picture: bool, shared: bool):
    """Drive the packaged Workbench against a real Core.

    A project registry names its own runtime root. The shared registry lives in the selected
    default runtime root, which is where Core's `chat --global-registry` reads it, as the
    Workbench's resident Core does.
    """
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CODEX_HOME", str(home / ".codex"))
    monkeypatch.setenv("LOOPX_HOME", str(home / ".loopx"))
    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    project = tmp_path / "project"
    project.mkdir()
    runtime = home / ".loopx" if shared else tmp_path / "runtime"
    configuration = runtime / "machine/configuration.json"
    configuration.parent.mkdir(parents=True)
    configuration.write_text(json.dumps({
        "schema_version": "loopx_machine_configuration_v0", "namespaces": {"goal_storage": {
            "schema_version": "loopx_goal_storage_defaults_v1", "new_goal_provider": "sqlite",
            "canonical_creation": True, "new_goal_handoff_mode": "hard_lease",
        }},
    }))
    registry = runtime / ("registry.global.json" if shared else "registry.json")
    registry.write_text(json.dumps({
        "schema_version": 1, "common_runtime_root": str(runtime), "goals": [],
        **({"registry_role": "global-local"} if shared else {}),
    }))
    with socket.socket() as listener:
        listener.bind(("localhost", 0))
        port = listener.getsockname()[1]
    command = [sys.executable, "-m", "loopx.cli"]
    command += ["--registry", str(registry), "--runtime-root", str(runtime)] if not shared else []
    # Only Workbench's prebuilt UI is visited; Core serves its real API from the CLI.
    # Core opens a session before Workbench joins. Keep its RPCs separate from the joined thread.
    fixture = ROOT / "apps/workbench/packages/daemon/test/fixtures/fake-codex.mjs"
    core_rpc = tmp_path / "core-rpc.jsonl"
    codex = tmp_path / "fixture-codex"
    codex.write_text(
        "#!/bin/sh\n"
        f"export FAKE_CODEX_RPC_LOG={shlex.quote(str(core_rpc))}\n"
        f'exec node {shlex.quote(str(fixture))} "$@"\n'
    )
    codex.chmod(0o700)
    core_log = tmp_path / "core.log"
    with core_log.open("w+") as log:
        core = subprocess.Popen(command + [
            "chat", *(["--global-registry"] if shared else []),
            "--host", "localhost", "--port", str(port), "--no-open",
            "--scan-path", str(project), "--scan-root", str(project),
            "--project-workspace-grant", "workspace_read", "--codex-bin", str(codex),
            "--assets-dir", str(_legacy_dashboard_dir(ROOT)),
        ], cwd=ROOT, stdout=subprocess.PIPE, stderr=log, text=True)
        try:
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                assert core.poll() is None, core_log.read_text()
                ready, _, _ = select.select([core.stdout], [], [], max(0, deadline - time.monotonic()))
                assert ready, core_log.read_text()
                line = core.stdout.readline()
                log.write(line)
                log.flush()
                if "Serving LoopX Chat at" in line:
                    break
            else:
                raise AssertionError("Core did not announce readiness within the harness startup budget")
            result = subprocess.run(
                ["node", str(Path(__file__).with_suffix(".mjs"))], cwd=ROOT / "apps/workbench",
                input=json.dumps({"root": str(tmp_path), "project": str(project), "home": str(home),
                                  "core": f"http://localhost:{port}", "registry": str(registry),
                                  "python": sys.executable, "repository": str(ROOT),
                                  "withPicture": with_picture}),
                capture_output=True, text=True, timeout=60,
            )
            assert result.returncode == 0, result.stdout + result.stderr + "\n" + core_log.read_text()
            methods = [json.loads(line)["method"] for line in core_rpc.read_text().splitlines()]
            assert "thread/start" in methods
            assert "turn/start" not in methods
            report = json.loads(result.stdout)
            store = ChatSessionStore(runtime, startup_maintenance=False, compact_on_init=False)
            session = store.load_session(report["managedSessionId"])
            assert session and session["goal_id"] == report["goalId"] and session["managed_agent_id"]
            initial = store.load_unconsumed_initial_input(report["managedSessionId"])
            assert initial and initial["text"] == report["initialText"]
            images = ["data:image/png;base64," + report.pop("imageData")] if with_picture else []
            assert [item["data_url"] for item in initial["attachments"]] == images
            assert report["withPicture"] == with_picture
            marker = runtime / "authority" / f"provider-{hashlib.sha256(report['goalId'].encode()).hexdigest()}.json"
            assert json.loads(marker.read_text())["provider"] == "sqlite"
            assert report["completedResults"] == 2
            assert report["interruptedTurns"] == 1
            print(json.dumps(report))
            return report, registry, project
        finally:
            core.terminate()
            try:
                core.wait(timeout=5)
            except subprocess.TimeoutExpired:
                core.kill()
                core.wait(timeout=5)
            restart_effect_runtime(wait_for_exit=True)


# The second run starts the Goal with a picture, the way the composer sends one.
@pytest.mark.parametrize("with_picture", [False, True])
def test_packaged_goal_creation_interruption_and_readback(tmp_path, monkeypatch, with_picture):
    _run_packaged_journey(tmp_path, monkeypatch, with_picture=with_picture, shared=False)


def test_goal_created_through_the_shared_registry_gets_its_project_route(tmp_path, monkeypatch):
    report, shared, project = _run_packaged_journey(tmp_path, monkeypatch, with_picture=False, shared=True)
    goal_id = report["goalId"]
    project_registry = project / ".loopx" / "registry.json"
    projected = next(goal for goal in json.loads(shared.read_text())["goals"] if goal["id"] == goal_id)
    assert projected["source_registry"] == str(project_registry.resolve())
    source = next(goal for goal in json.loads(project_registry.read_text())["goals"] if goal["id"] == goal_id)
    assert "source_registry" not in source
    # The conversation that does the Goal's work is recorded in Core as its Agent lane.
    assert [(binding["host_surface"], binding["thread_id"], binding["agent_id"])
            for binding in source["coordination"]["thread_agent_bindings"]] == [("workbench", report["threadId"], "codex")]
