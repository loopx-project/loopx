"""Public Workbench CLI: side-effect boundaries and the packaged application journey."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import socket
import shutil
import time
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "apps/workbench"


def cli(state, *args, env=None):
    result = subprocess.run(
        [sys.executable, "-m", "loopx.cli", "workbench", *args, "--state-dir", str(state), "--format", "json"],
        cwd=ROOT, env={**os.environ, "LOOPX_USAGE_PING": "0", **(env or {})},
        text=True, encoding="utf-8", capture_output=True, timeout=70,
    )
    return result.returncode, json.loads(result.stdout)


@pytest.mark.parametrize("action", ["status", "stop"])
def test_read_or_stop_absent_does_not_create_configuration(tmp_path, action):
    state = tmp_path / "absent"
    code, report = cli(state, action)
    assert (code, report["state"]) == (0, "stopped")
    assert not state.exists()
    if action == "status":
        assert isinstance(report["core"]["url"], str)
        assert isinstance(report["core"]["reachable"], bool)
        assert report["core"]["managed"] is False


def test_complete_and_selected_parsers_accept_the_same_operations(tmp_path):
    from loopx.cli import build_parser
    from loopx.cli_runtime import _build_selected_parser
    for action, flags in (
        ("start", ["--autostart", "--with-core", "--core-port", "8767", "--workdir", ".", "--workdir", "..", "--registry", "goals.json"]),
        ("status", []),
        ("stop", ["--disable-autostart", "--force"]),
    ):
        argv = ["workbench", action, *flags, "--state-dir", str(tmp_path), "--format", "json"]
        full = build_parser().parse_args(argv)
        selected = _build_selected_parser("workbench").parse_args(argv)
        assert (full.workbench_action, full.state_dir, full.subcommand_format) == (
            selected.workbench_action, selected.state_dir, selected.subcommand_format)
        for name in ("autostart", "with_core", "core_port", "workdir", "workbench_registry", "disable_autostart", "force"):
            assert getattr(full, name, None) == getattr(selected, name, None)


def test_missing_install_does_not_create_state(tmp_path):
    state = tmp_path / "absent"
    code, report = cli(state, "start", "--workbench-dir", str(tmp_path / "missing"))
    assert code == 1
    assert "installed separately" in report["error"]
    assert not state.exists()


def test_start_tolerates_dual_default_registry_conflict_without_runtime_root(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from loopx.cli_commands import workbench as wb_cmd

    captured: list[dict] = []

    def fake_global_registry(runtime_root=None):
        if runtime_root is None:
            raise ValueError("Both default LoopX registries exist.")
        return Path(runtime_root) / "registry.global.json"

    def fake_run(cmd, *, input, capture_output, text, encoding, timeout, env, check):
        captured.append(json.loads(input))
        return SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True, "state": "running"}))

    monkeypatch.setattr(wb_cmd, "probe_node", lambda: SimpleNamespace(ready=True, executable="node", version="24.21.0"))
    monkeypatch.setattr(wb_cmd, "global_registry_path", fake_global_registry)
    monkeypatch.setattr(wb_cmd.subprocess, "run", fake_run)
    printed: list[dict] = []
    args = SimpleNamespace(
        workbench_action="start",
        state_dir=str(tmp_path),
        runtime_root=None,
        workbench_registry=None,
        workdir=None,
        workbench_dir=None,
        env_file=None,
        port=None,
        with_core=False,
        core_port=None,
        force=False,
        autostart=False,
        disable_autostart=False,
    )
    code = wb_cmd.handle_workbench_command(
        args,
        print_payload=lambda payload, fmt, render: printed.append(payload),
        output_format=lambda _args: "json",
    )
    assert code == 0
    assert captured and captured[0]["defaultRegistry"] is None
    assert printed and printed[0]["ok"] is True


def test_legacy_listener_is_never_replaced_or_stopped(workbench_tmp_path):
    tmp_path = workbench_tmp_path
    sock = socket.socket(socket.AF_UNIX)
    sock.bind(str(tmp_path / "daemon.sock"))
    sock.listen(8)
    try:
        for action in ("status", "start", "stop"):
            code, report = cli(tmp_path, action)
            assert code == 1
            assert "independently managed" in report["error"]
            connection, _ = sock.accept()
            connection.close()
        assert not (tmp_path / ".env").exists()
    finally:
        sock.close()


def test_stale_start_lock_reports_unknown_without_deleting_it(tmp_path):
    lock = tmp_path / "lifecycle.lock"
    lock.mkdir()
    for action in ("status", "stop"):
        code, report = cli(tmp_path, action)
        assert code == 1 and report["state"] == "unverified"
        assert lock.is_dir()


@pytest.fixture
def workbench_tmp_path():
    # Unix-domain socket names must fit even after data/coordination/calli.sock.
    import tempfile
    with tempfile.TemporaryDirectory(prefix="wb-test-", dir="/tmp") as path:
        yield Path(path)


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def api(url, path, token=None, body=None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    if body is not None:
        headers["Content-Type"] = "application/json"
    with urlopen(Request(url + path, headers=headers, data=None if body is None else json.dumps(body).encode()), timeout=10) as response:
        return response.status, response.read()


@pytest.mark.skipif(
    not (APP / "packages/daemon/dist/adapters/oar.js").exists()
    or not (ROOT / "node_modules/@botiverse/oar/package.json").exists(),
    reason="Build Workbench and install the Core OAR dependency for the native service test",
)
def test_upgraded_workbench_service_creates_one_session_on_the_shared_core(workbench_tmp_path):
    from loopx.hosts.oar_client import OarSessionClient

    state = workbench_tmp_path
    app = state / "app"
    daemon = app / "packages/daemon"
    dist = daemon / "dist"
    dist.mkdir(parents=True)
    shipped = APP / "packages/daemon/dist"
    for name in ("adapters", "config.js", "workbench-lifecycle.js"):
        (dist / name).symlink_to(shipped / name)
    (app / "node_modules").symlink_to(APP / "node_modules")
    (app / "packages/web/dist").mkdir(parents=True)
    (app / "packages/web/dist/index.html").touch()
    (daemon / "package.json").write_text('{"type":"module"}')
    env_file = state / ".env"
    env_file.write_text(f"LOOPX_OAR_HOST_DIR={state / 'wrong-account-host'}\n")
    # Before the shared bridge, systemd and launchd registered only these three fields.
    (state / "launch.json").write_text(json.dumps({"appDir": str(app), "envFile": str(env_file), "port": 8796}))

    host_dir = state / "core-host"
    fixture = APP / "packages/daemon/test/fixtures/fake-oar-grok.mjs"
    inspect = (
        "import json,sys; from pathlib import Path; from loopx.hosts.oar_client import OarSessionClient; "
        "print(json.dumps(OarSessionClient(runtime_dir=Path(sys.argv[1])).list_sessions()))"
    )
    # Keep the session open while a separate Core client reads the owner's session table.
    (dist / "index.js").write_text(
        "import { OarAdapter } from './adapters/oar.js';\n"
        "import { execFileSync } from 'node:child_process';\n"
        f"const agent = new OarAdapter('grok', [{json.dumps(str(fixture))}]);\n"
        "const session = await agent.start({cwd: process.cwd(), permissionMode: 'full_access'});\n"
        "try {\n"
        f"  const live = JSON.parse(execFileSync({json.dumps(sys.executable)}, "
        f"{json.dumps(['-c', inspect, str(host_dir)])}, {{cwd: {json.dumps(str(ROOT))}}}));\n"
        "  console.log(JSON.stringify([session.agentSessionId, live.sessions.map(s => s.native_session_id)]));\n"
        "} finally { await session.close(); }\n"
    )
    try:
        service = subprocess.run(
            [shutil.which("node"), str(ROOT / "loopx/control_plane/runtime/workbench_service.ts"), str(state)],
            env={**os.environ, "LOOPX_USAGE_PING": "0", "DO_NOT_TRACK": "1", "LOOPX_OAR_HOST_DIR": str(host_dir),
                 "LOOPX_OAR_SESSIONS_DB": "", "LOOPX_OAR_LEGACY_CHAT_SESSIONS_DIR": ""},
            cwd=state, capture_output=True, text=True, timeout=40,
        )
        log = (state / "daemon.log").read_text()
        assert service.returncode == 0, service.stderr + log
        assert json.loads(log.splitlines()[-1]) == ["public-fixture-session", ["public-fixture-session"]]
        assert not (state / "wrong-account-host").exists()
    finally:
        OarSessionClient(runtime_dir=host_dir).shutdown()
        # Shutdown is acknowledged before the shared host finishes flushing.
        # Wait for this fixture's locator to retire before removing its directory.
        deadline = time.monotonic() + 10
        while list(host_dir.glob("oar-host-*.json")):
            assert time.monotonic() < deadline, "Workbench fixture host did not stop"
            time.sleep(0.05)


@pytest.mark.skipif(not (APP / "packages/daemon/dist/workbench-lifecycle.js").exists(), reason="Build Workbench before the real CLI integration check")
def test_packaged_cli_restart_preserves_conversation_and_external_core(workbench_tmp_path):
    tmp_path = workbench_tmp_path
    class Core(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"ok":true}')

        def log_message(self, *_):
            pass

    core = ThreadingHTTPServer(("127.0.0.1", 0), Core)
    thread = threading.Thread(target=core.serve_forever, daemon=True)
    thread.start()
    core_url = f"http://127.0.0.1:{core.server_port}"
    state = tmp_path / "state"
    state.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "example-project"
    project.mkdir()
    port = free_port()
    token = "test-only-workbench-secret"
    # A fixture agent and isolated HOME prohibit discovery or live model execution.
    agents = json.dumps({"agents": [{"id": "pi", "adapter": "pi", "command": [shutil.which("node"), str(APP / "packages/daemon/test/fixtures/fake-pi.mjs")]}]})
    (state / ".env").write_text(
        f"LOOCHAT_HOST=127.0.0.1\nCALLI_TOKEN={token}\nCALLI_AGENTS_JSON={agents}\nLOOCHAT_AUTO_JOIN=off\n"
        f"LOOCHAT_LOOPX_CORE_URL={core_url}\nLOOCHAT_WORKDIRS={tmp_path}\n"
        "LOOCHAT_CLAUDE_COMMAND=false\nLOOCHAT_CODEX_BIN=/nonexistent\n"
        "LOOCHAT_PI_BIN=/nonexistent\nLOOCHAT_AGY_BIN=/nonexistent\n"
        "LOOCHAT_TRAEX_BIN=/nonexistent\nLOOCHAT_DSH_BIN=/nonexistent\n",
        encoding="utf-8",
    )
    env = {"HOME": str(home)}
    try:
        # An unrelated listener is preserved; correcting the port recovers startup.
        code, conflict = cli(state, "start", "--port", str(core.server_port), env=env)
        assert code == 1 and "failed to start" in conflict["error"]
        assert api(core_url, "/healthz")[0] == 200
        assert not (state / "lifecycle.lock").exists()
        code, first = cli(state, "start", "--port", str(port), env=env)
        assert code == 0, first.get("error")
        assert first["core"]["reachable"] is True
        url = first["url"]
        assert url.endswith(f":{port}")
        assert api(url, "/")[0] == 200
        assert b'"name": "LoopX"' in api(url, "/manifest.webmanifest")[1]
        link = first["access_url"].split("#token=", 1)[1]
        assert json.loads(api(url, "/api/threads", link)[1]) == []
        code, again = cli(state, "start", env=env)
        assert code == 0, again.get("error")
        assert again["pid"] == first["pid"]
        assert again["instance_id"] == first["instance_id"]
        code, repeated = cli(state, "start", "--port", str(port), "--env-file", str(state / ".env"), "--workbench-dir", str(APP), env=env)
        assert code == 0, repeated.get("error")
        assert repeated["pid"] == first["pid"]
        # No lifecycle authority is reachable through the browser listener.
        with pytest.raises(HTTPError):
            api(url, "/api/lifecycle/stop", token, {})
        # Persist a real conversation through the daemon API; no model request.
        _, body = api(url, "/api/threads", token, {"agent": "pi", "cwd": str(project), "title": "Retained conversation"})
        conversation = json.loads(body)
        capture = os.environ.get("LOOPX_WORKBENCH_CAPTURE_DIR")
        if capture:
            capture_workbench(first["access_url"], Path(capture))
        code, status = cli(state, "status", env=env)
        assert code == 0 and "access_url" not in status
        assert token not in json.dumps(status) and link not in json.dumps(status)
        api(url, f"/api/threads/{conversation['id']}/turns", token, {"text": "slow"})
        for _ in range(30):
            current = json.loads(api(url, "/api/threads", token)[1])
            if any(row["status"] == "running" for row in current):
                break
            time.sleep(0.1)
        code, busy = cli(state, "stop", env=env)
        assert code == 1 and "running turn" in busy["error"]
        assert cli(state, "stop", "--force", env=env)[0] == 0
        assert api(core_url, "/healthz")[0] == 200
        core.shutdown()
        core.server_close()
        code, restarted = cli(state, "start", env=env)
        assert code == 0, restarted.get("error")
        assert restarted["url"] == url  # custom port retained without repeating flags
        assert restarted["instance_id"] != first["instance_id"]
        assert restarted["core"]["reachable"] is False
        rows = json.loads(api(url, "/api/threads", token)[1])
        assert any(row["id"] == conversation["id"] for row in rows)
        assert cli(state, "stop", env=env)[0] == 0
        assert cli(state, "stop", env=env)[0] == 0
        assert (state / "data/hub.db").exists()
    finally:
        cli(state, "stop", "--force", env=env)
        core.shutdown()
        core.server_close()


@pytest.mark.skipif(not (APP / "packages/daemon/dist/workbench-lifecycle.js").exists(), reason="Requires the built Workbench")
def test_local_agent_catalog_does_not_wait_for_project_discovery(workbench_tmp_path):
    root = workbench_tmp_path.resolve()
    state = root / "state"
    state.mkdir()
    home = root / "home"
    home.mkdir()
    project_reads = []
    delay_projects = threading.Event()

    class Core(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/api/chat/projects":
                project_reads.append(self.path)
                if delay_projects.is_set():
                    time.sleep(1.8)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"ok":true,"projects":[]}')

        def log_message(self, *_):
            pass

    core = ThreadingHTTPServer(("127.0.0.1", 0), Core)
    threading.Thread(target=core.serve_forever, daemon=True).start()
    token = "local-catalog-test"
    (state / ".env").write_text(
        f"LOOPX_WORKBENCH_TOKEN={token}\nLOOPX_WORKBENCH_LOOPX_CORE_URL=http://127.0.0.1:{core.server_port}\n"
        'LOOPX_WORKBENCH_AUTO_JOIN=off\nLOOPX_WORKBENCH_LOCAL_SCAN=off\nLOOPX_WORKBENCH_AGENTS_JSON={"agents":[]}\n'
    )
    env = {"HOME": str(home), "LOOPX_RUNTIME_ROOT": str(home / ".loopx")}
    try:
        code, wb = cli(state, "start", "--port", str(free_port()), env=env)
        assert code == 0, wb
        # The configuration request proves discovery is active on this instance.
        assert api(wb["url"], "/api/config", token)[0] == 200
        assert project_reads
        before = len(project_reads)
        delay_projects.set()
        status, catalog = api(wb["url"], "/api/agents/supported", token)
        assert status == 200 and json.loads(catalog)
        assert len(project_reads) == before
    finally:
        try:
            cli(state, "stop", "--force", env=env)
        finally:
            core.shutdown()
            core.server_close()


@pytest.mark.skipif(not (APP / "packages/daemon/dist/workbench-lifecycle.js").exists(), reason="Requires the built Workbench")
def test_workbench_updates_discovered_projects_while_external_core_runs(workbench_tmp_path):
    root = workbench_tmp_path.resolve()
    home, state, fixed, changing, manual = (root / name for name in ("home", "state", "fixed", "changing", "manual"))
    for directory in (home, state, fixed, changing, manual):
        directory.mkdir()
    grants = root / "projects.json"
    grants.write_text(json.dumps([str(changing)]))
    core_port = free_port()
    core_url = f"http://127.0.0.1:{core_port}"
    token = "isolated-workbench-test"
    (state / ".env").write_text(
        f"LOOPX_WORKBENCH_TOKEN={token}\nLOOPX_WORKBENCH_LOOPX_CORE_URL={core_url}\n"
        'LOOPX_WORKBENCH_AUTO_JOIN=off\nLOOPX_WORKBENCH_LOCAL_SCAN=off\nLOOPX_WORKBENCH_AGENTS_JSON={"agents":[]}\n'
    )
    env = {"HOME": str(home), "LOOPX_RUNTIME_ROOT": str(home / ".loopx"),
           "LOOPX_GOAL_WORKSPACES": f"{fixed},{changing}", "LOOPX_USAGE_PING": "0"}
    core = subprocess.Popen(
        [sys.executable, "-m", "loopx.entrypoint", "chat", "--global-registry", "--no-open",
         "--host", "127.0.0.1", "--port", str(core_port), "--scan-path", str(fixed),
         "--scan-roots-file", str(grants), "--assets-dir", str(APP / "packages/web/dist")],
        cwd=ROOT, env={**os.environ, **env},
    )
    try:
        for _ in range(100):
            assert core.poll() is None
            try:
                api(core_url, "/healthz")
                break
            except OSError:
                time.sleep(0.1)
        else:
            pytest.fail("Isolated external Core did not become healthy")
        code, wb = cli(state, "start", "--port", str(free_port()), env=env)
        assert code == 0, wb
        assert wb["core"]["managed"] is False

        def roots():
            return set(json.loads(api(wb["url"], "/api/config", token)[1])["workdirs"])

        assert {str(fixed), str(changing)} <= roots()
        api(wb["url"], "/api/workdirs", token, {"path": str(manual)})
        grants.write_text("[]")
        remaining = roots()
        assert str(changing) not in remaining
        assert {str(fixed), str(manual)} <= remaining
        for allowed in (fixed, manual):
            assert api(wb["url"], "/api/directories?" + urlencode({"path": allowed}), token)[0] == 200
        grants.write_text(json.dumps([str(changing)]))
        assert {str(fixed), str(changing), str(manual)} <= roots()
        assert cli(state, "status", env=env)[1]["instance_id"] == wb["instance_id"]
        assert cli(state, "stop", env=env)[0] == 0
        assert api(core_url, "/healthz")[0] == 200
    finally:
        try:
            cli(state, "stop", "--force", env=env)
        finally:
            core.terminate()
            core.wait(timeout=10)


@pytest.mark.skipif(not (APP / "packages/daemon/dist/index.js").exists(), reason="Requires the built Workbench")
@pytest.mark.parametrize("selection", ["discovered", "state_file", "launcher_env"])
def test_legacy_launcher_workspace_selection(workbench_tmp_path, selection):
    root = workbench_tmp_path.resolve()
    home, state, project, configured, override = (root / name for name in ("home", "state", "project", "config", "override"))
    for directory in (home, state, project, configured, override):
        directory.mkdir()
    ref = "workspace-" + hashlib.sha256(str(project).encode()).hexdigest()[:12]
    projects = [{"goal_workspace_ref": ref, "grant": "workspace_write"}]

    class Core(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/api/chat/projects":
                self.send_error(404)
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"projects": projects}).encode())

    core = ThreadingHTTPServer(("127.0.0.1", 0), Core)
    threading.Thread(target=core.serve_forever, daemon=True).start()
    token = "isolated-workbench-test"
    port = free_port()
    state_config = (
        f"LOOPX_WORKBENCH_TOKEN={token}\nLOOPX_WORKBENCH_LOOPX_CORE_URL=http://127.0.0.1:{core.server_port}\n"
        'LOOPX_WORKBENCH_AUTO_JOIN=off\nLOOPX_WORKBENCH_LOCAL_SCAN=off\nLOOPX_WORKBENCH_AGENTS_JSON={"agents":[]}\n'
    )
    if selection != "discovered":
        state_config += f"LOOPX_WORKBENCH_WORKDIRS={configured}\n"
    (state / ".env").write_text(state_config)
    env = {
        "PATH": os.environ["PATH"], "HOME": str(home), "WORKBENCH_STATE_DIR": str(state),
        "WORKBENCH_PRINT_LINK": "1", "WORKBENCH_EXTENSIONS": "", "WORKBENCH_PORT": str(port),
        "LOOPX_GOAL_WORKSPACES": str(project),
        "LOOPX_WORKBENCH_WORKDIRS": str(home), "LOOCHAT_WORKDIRS": str(home),
    }
    # A registry read can finish after the old three-second launcher delay.
    registry_probe = root / "slow-registry.py"
    registry_probe.write_text(
        "from pathlib import Path\nimport time\n"
        "Path(__file__).with_suffix('.called').touch()\ntime.sleep(4)\n"
        "print('{\"ok\":true,\"goals\":[]}')\n"
    )
    env["LOOPX_WORKBENCH_LOOPX_CMD"] = f"{sys.executable} {registry_probe}"
    if selection == "launcher_env":
        env["WORKBENCH_WORKDIRS"] = str(override)
    script = ["bash", str(APP / "scripts/workbench.sh")]

    def roots():
        _, body = api(f"http://127.0.0.1:{port}", "/api/config", token)
        return {Path(path).resolve() for path in json.loads(body)["workdirs"]}

    try:
        started = subprocess.run([*script, "start"], env=env, check=True, capture_output=True, text=True, timeout=60)
        link_tokens = [line.split("#token=", 1)[1] for line in started.stdout.splitlines() if "#token=" in line]
        assert len(link_tokens) == 1
        assert api(f"http://127.0.0.1:{port}", "/api/config", link_tokens[0])[0] == 200
        assert registry_probe.with_suffix(".called").exists() == (selection == "discovered")
        before = roots()
        assert Path("/tmp").resolve() not in before
        assert home not in before
        expected = {"discovered": project, "state_file": configured, "launcher_env": override}[selection]
        assert before & {project, configured, override} == {expected}
        projects.clear()
        after = roots()
        if selection == "discovered":
            assert project not in after
        else:
            assert expected in after
    finally:
        try:
            subprocess.run([*script, "stop"], env=env, check=True, capture_output=True, timeout=10)
        finally:
            core.shutdown()
            core.server_close()


@pytest.mark.skipif(not (APP / "packages/daemon/dist/index.js").exists(), reason="Requires the built Workbench")
def test_legacy_launcher_reports_bind_failure(workbench_tmp_path):
    state = workbench_tmp_path.resolve()
    (state / ".env").write_text(
        'LOOPX_WORKBENCH_TOKEN=isolated-workbench-test\nLOOPX_WORKBENCH_AGENTS_JSON={"agents":[]}\n'
        'LOOPX_WORKBENCH_LOCAL_SCAN=off\nLOOPX_WORKBENCH_AUTO_JOIN=off\n'
    )
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen()
        env = {
            "HOME": str(state), "PATH": os.environ["PATH"], "WORKBENCH_STATE_DIR": str(state),
            "WORKBENCH_WORKDIRS": str(state), "WORKBENCH_PORT": str(occupied.getsockname()[1]),
        }
        result = subprocess.run(["bash", str(APP / "scripts/workbench.sh"), "start"],
                                env=env, capture_output=True, text=True, timeout=15)
        assert result.returncode != 0
        assert "before HTTP was ready" in result.stderr
        assert "started pid" not in result.stdout
        occupied.setblocking(False)
        with pytest.raises(BlockingIOError):
            occupied.accept()


@pytest.mark.skipif(not (APP / "node_modules/.bin/tsc").exists(), reason="Requires Workbench build dependencies")
def test_legacy_launcher_rebuilds_old_daemon_once(workbench_tmp_path):
    root = workbench_tmp_path.resolve()
    app = root / "checkout/apps/workbench"
    daemon = app / "packages/daemon"
    (app / "scripts").mkdir(parents=True)
    shutil.copy(APP / "scripts/workbench.sh", app / "scripts")
    shutil.copy(APP / "package.json", app)
    # Keep shared TypeScript imports at their repository-relative paths.
    for source in ("packages/loopx-lark/src", "loopx/control_plane"):
        shared = root / "checkout" / source
        shared.parent.mkdir(parents=True)
        shared.symlink_to(ROOT / source, target_is_directory=True)
    for directory in ("src", "scripts"):
        shutil.copytree(APP / "packages/daemon" / directory, daemon / directory)
    for name in ("package.json", "tsconfig.json"):
        shutil.copy(APP / "packages/daemon" / name, daemon)
    (app / "node_modules").symlink_to(APP / "node_modules", target_is_directory=True)
    daemon_deps = APP / "packages/daemon/node_modules"
    if daemon_deps.exists():
        (daemon / "node_modules").symlink_to(daemon_deps, target_is_directory=True)
    web = app / "packages/web/dist"
    web.mkdir(parents=True)
    (web / "index.html").write_text("retained web build")
    (daemon / "dist").mkdir()
    (daemon / "dist/index.js").write_text("throw new Error('started obsolete daemon');")
    config = (
        'LOOPX_WORKBENCH_TOKEN=isolated-workbench-test\nLOOPX_WORKBENCH_AGENTS_JSON={"agents":[]}\n'
        'LOOPX_WORKBENCH_LOCAL_SCAN=off\nLOOPX_WORKBENCH_AUTO_JOIN=off\n'
    )
    env = {
        "HOME": str(root), "PATH": os.environ["PATH"],
        "WORKBENCH_EXTENSIONS": "", "WORKBENCH_WORKDIRS": str(app),
    }
    # Separate instances need separate PID files. Both use the same retained build.
    entry = daemon / "dist/daemon-main.js"
    built_at = None
    for attempt in range(2):
        instance = root / f"state-{attempt}"
        instance.mkdir()
        (instance / ".env").write_text(config)
        env["WORKBENCH_STATE_DIR"] = str(instance)
        env["WORKBENCH_PORT"] = str(free_port())
        try:
            started = subprocess.run(["npm", "start"], cwd=app, env=env, capture_output=True, text=True, timeout=60)
            assert started.returncode == 0, started.stderr
            link = next(line.split("#token=", 1)[1] for line in started.stdout.splitlines() if "#token=" in line)
            assert api(f"http://127.0.0.1:{env['WORKBENCH_PORT']}", "/api/config", link)[0] == 200
            if built_at is not None:
                assert entry.stat().st_mtime_ns == built_at
            built_at = entry.stat().st_mtime_ns
        finally:
            subprocess.run(["bash", str(app / "scripts/workbench.sh"), "stop"], cwd=app,
                           env=env, check=True, capture_output=True, timeout=10)
    assert (web / "index.html").read_text() == "retained web build"


@pytest.mark.skipif(not (APP / "packages/daemon/dist/workbench-lifecycle.js").exists(), reason="Build Workbench before the real CLI integration check")
def test_workbench_with_core_manages_owned_core_and_preserves_external_core(workbench_tmp_path):
    tmp_path = workbench_tmp_path
    state = tmp_path / "state"
    state.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "example-project"
    project.mkdir()
    wb_port = free_port()
    managed_core_port = free_port()
    token = "test-only-with-core-secret"
    agents = json.dumps({"agents": [{"id": "pi", "adapter": "pi", "command": [shutil.which("node"), str(APP / "packages/daemon/test/fixtures/fake-pi.mjs")]}]})
    (state / ".env").write_text(
        f"LOOPX_WORKBENCH_HOST=127.0.0.1\nLOOPX_WORKBENCH_TOKEN={token}\nLOOPX_WORKBENCH_AGENTS_JSON={agents}\nLOOPX_WORKBENCH_AUTO_JOIN=off\n"
        f"LOOPX_WORKBENCH_WORKDIRS={project}\n"
        "LOOPX_WORKBENCH_CLAUDE_COMMAND=false\nLOOPX_WORKBENCH_CODEX_BIN=/nonexistent\n"
        "LOOPX_WORKBENCH_PI_BIN=/nonexistent\nLOOPX_WORKBENCH_AGY_BIN=/nonexistent\n"
        "LOOPX_WORKBENCH_TRAEX_BIN=/nonexistent\nLOOPX_WORKBENCH_DSH_BIN=/nonexistent\n",
        encoding="utf-8",
    )
    env = {"HOME": str(home)}
    external_core = None
    try:
        # 1. --with-core launches a managed Core when nothing listens on --core-port.
        code, started = cli(state, "start", "--port", str(wb_port), "--with-core", "--core-port", str(managed_core_port), env=env)
        assert code == 0, started
        assert started["core"] == {"url": f"http://127.0.0.1:{managed_core_port}", "reachable": True, "managed": True}
        core_record = json.loads((state / "core.json").read_text(encoding="utf-8"))
        child_argv = subprocess.check_output(
            ["ps", "-p", str(core_record["pid"]), "-o", "args="], text=True, timeout=2,
        ).split()
        module = child_argv.index("-m")
        assert child_argv[module + 1:module + 3] == ["loopx.entrypoint", "chat"]
        assert api(started["url"], "/api/loopx/healthz", token)[0] == 200
        # Managed Core receives LOOPX_WORKBENCH_WORKDIRS as --scan-path, and the Workbench proxy rejects out-of-bounds paths.
        from loopx.chat.actions import goal_workspace_ref
        proj_status, proj_raw = api(started["url"], "/api/loopx/api/chat/projects", token)
        proj_payload = json.loads(proj_raw.decode("utf-8"))
        assert proj_status == 200
        assert any(p.get("goal_workspace_ref") == goal_workspace_ref(project.resolve()) for p in proj_payload.get("projects", []))
        outside = tmp_path / "outside-project"
        outside.mkdir()
        with pytest.raises(HTTPError) as denied:
            api(
                started["url"],
                "/api/loopx/api/actions/preview",
                token,
                {
                    "action_kind": "goal.create",
                    "context": {"kind": "manager", "goal_id": None},
                    "idempotency_key": "cli-outside-deny",
                    "summary": "Outside preview",
                    "normalized_parameters": {
                        "goal_id": "outside-goal",
                        "title": "Outside",
                        "agent_id": "codex",
                        "open_session": False,
                        "workspace_path": str(outside),
                    },
                },
            )
        assert denied.value.code == 403
        deny_payload = json.loads(denied.value.read().decode("utf-8"))
        assert deny_payload.get("error_code") == "workspace_not_allowed"
        code, st = cli(state, "status", env=env)
        assert code == 0 and st["core"] == {"url": f"http://127.0.0.1:{managed_core_port}", "reachable": True, "managed": True}

        # 2. stop gracefully stops both Workbench and the managed Core, reporting the original target Core URL
        #    (never falling back to default 8767 if another listener happens to exist).
        code, stopped = cli(state, "stop", env=env)
        assert code == 0, stopped
        assert not (state / "core.json").exists()
        assert stopped["core"]["url"] == f"http://127.0.0.1:{managed_core_port}"
        assert stopped["core"]["reachable"] is False and stopped["core"]["managed"] is False

        # 2b. Crash recovery + dynamic workdir sync:
        #     - Adding a compliant directory via POST /api/workdirs makes it immediately visible to managed Core
        #       for Goal creation without restarting Core, and DELETE /api/workdirs revokes it immediately.
        #     - If Workbench crashes while its managed Core stays healthy, restarting with a different --core-port
        #       refuses to spawn a second Core and preserves core.json ownership; omitting --core-port reuses it,
        #       and stop cleanly shuts down the original Core.
        import signal
        managed_core_port2 = free_port()
        other_core_port = free_port()
        extra_project = tmp_path / "second-project"
        extra_project.mkdir()
        code, live2 = cli(state, "start", "--port", str(wb_port), "--with-core", "--core-port", str(managed_core_port2), env=env)
        assert code == 0, live2
        assert live2["core"] == {"url": f"http://127.0.0.1:{managed_core_port2}", "reachable": True, "managed": True}
        extra_ref = goal_workspace_ref(extra_project.resolve())
        before_proj = json.loads(api(live2["url"], "/api/loopx/api/chat/projects", token)[1].decode("utf-8"))
        assert not any(p.get("goal_workspace_ref") == extra_ref for p in before_proj.get("projects", []))

        add_status, _ = api(live2["url"], "/api/workdirs", token, {"path": str(extra_project)})
        assert add_status == 200
        after_add = json.loads(api(live2["url"], "/api/loopx/api/chat/projects", token)[1].decode("utf-8"))
        assert any(p.get("goal_workspace_ref") == extra_ref for p in after_add.get("projects", []))

        # Revoking the added workdir removes it from managed Core immediately (default-deny preserved).
        del_req = Request(
            live2["url"] + f"/api/workdirs?path={str(extra_project)}",
            headers={"Authorization": f"Bearer {token}"},
            method="DELETE",
        )
        with urlopen(del_req, timeout=10) as del_resp:
            assert del_resp.status == 200
        after_del = json.loads(api(live2["url"], "/api/loopx/api/chat/projects", token)[1].decode("utf-8"))
        assert not any(p.get("goal_workspace_ref") == extra_ref for p in after_del.get("projects", []))

        # Adding a symlinked directory that later breaks into a symlink loop must isolate the broken root
        # (Python 3.11/3.12 raise RuntimeError on Path.resolve(strict=True) for symlink loops) while keeping
        # fixed roots visible, and deleting the broken entry recovers cleanly without restarting Core.
        sym_target = tmp_path / "symlink-target-project"
        sym_target.mkdir()
        sym_dir = tmp_path / "symlink-project"
        sym_loop_peer = tmp_path / "symlink-project-peer"
        sym_dir.symlink_to(sym_target)
        sym_ref = goal_workspace_ref(sym_target.resolve())
        fixed_ref = goal_workspace_ref(project.resolve())

        add_sym_status, _ = api(live2["url"], "/api/workdirs", token, {"path": str(sym_dir)})
        assert add_sym_status == 200
        before_break = json.loads(api(live2["url"], "/api/loopx/api/chat/projects", token)[1].decode("utf-8"))
        assert any(p.get("goal_workspace_ref") == fixed_ref for p in before_break.get("projects", []))
        assert any(p.get("goal_workspace_ref") == sym_ref for p in before_break.get("projects", []))

        # Turn the registered symlink into a real symlink loop: sym_dir -> sym_loop_peer -> sym_dir.
        sym_dir.unlink()
        sym_dir.symlink_to(sym_loop_peer)
        sym_loop_peer.symlink_to(sym_dir)
        broken_status, broken_raw = api(live2["url"], "/api/loopx/api/chat/projects", token)
        assert broken_status == 200
        after_break = json.loads(broken_raw.decode("utf-8"))
        assert any(p.get("goal_workspace_ref") == fixed_ref for p in after_break.get("projects", []))
        assert not any(p.get("goal_workspace_ref") == sym_ref for p in after_break.get("projects", []))

        # Deleting the broken dynamic root keeps fixed roots readable with HTTP 200.
        del_sym_req = Request(
            live2["url"] + f"/api/workdirs?path={str(sym_dir)}",
            headers={"Authorization": f"Bearer {token}"},
            method="DELETE",
        )
        with urlopen(del_sym_req, timeout=10) as del_sym_resp:
            assert del_sym_resp.status == 200
        recovered_status, recovered_raw = api(live2["url"], "/api/loopx/api/chat/projects", token)
        assert recovered_status == 200
        after_recover = json.loads(recovered_raw.decode("utf-8"))
        assert any(p.get("goal_workspace_ref") == fixed_ref for p in after_recover.get("projects", []))

        # Simulate Workbench daemon crash while leaving its managed Core healthy.
        os.kill(live2["pid"], signal.SIGKILL)
        for _ in range(30):
            try:
                os.kill(live2["pid"], 0)
            except OSError:
                break
            time.sleep(0.1)
        assert api(f"http://127.0.0.1:{managed_core_port2}", "/healthz")[0] == 200
        original_core_record = json.loads((state / "core.json").read_text(encoding="utf-8"))

        # Restarting with a different --core-port must refuse without spawning a second Core or overwriting core.json.
        code, conflict_port = cli(state, "start", "--port", str(wb_port), "--with-core", "--core-port", str(other_core_port), env=env)
        assert code == 1
        assert "already running" in conflict_port.get("error", "")
        assert json.loads((state / "core.json").read_text(encoding="utf-8")) == original_core_record
        with pytest.raises(Exception):
            api(f"http://127.0.0.1:{other_core_port}", "/healthz")

        # Restarting without changing --core-port reuses the healthy managed Core, and stop terminates it cleanly.
        code, recovered2 = cli(state, "start", "--port", str(wb_port), "--with-core", env=env)
        assert code == 0, recovered2
        assert recovered2["core"] == {"url": f"http://127.0.0.1:{managed_core_port2}", "reachable": True, "managed": True}
        assert json.loads((state / "launch.json").read_text())["corePort"] == managed_core_port2
        code, stopped2 = cli(state, "stop", env=env)
        assert code == 0, stopped2
        assert not (state / "core.json").exists()
        assert stopped2["core"]["url"] == f"http://127.0.0.1:{managed_core_port2}"
        assert stopped2["core"]["reachable"] is False and stopped2["core"]["managed"] is False
        with pytest.raises(Exception):
            api(f"http://127.0.0.1:{managed_core_port2}", "/healthz")

        # 3. When an external Core is already running, --with-core reuses it without taking ownership,
        #    and stop never kills it.
        class ExternalCore(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"ok":true}')

            def log_message(self, *_):
                pass

        external_core = ThreadingHTTPServer(("127.0.0.1", 0), ExternalCore)
        threading.Thread(target=external_core.serve_forever, daemon=True).start()
        ext_port = external_core.server_port

        code, attached = cli(state, "start", "--port", str(wb_port), "--with-core", "--core-port", str(ext_port), env=env)
        assert code == 0, attached
        assert attached["core"] == {"url": f"http://127.0.0.1:{ext_port}", "reachable": True, "managed": False}
        assert not (state / "core.json").exists()
        code, stopped_ext = cli(state, "stop", env=env)
        assert code == 0, stopped_ext
        assert api(f"http://127.0.0.1:{ext_port}", "/healthz")[0] == 200
    finally:
        cli(state, "stop", "--force", env=env)
        if external_core is not None:
            external_core.shutdown()
            external_core.server_close()


def capture_workbench(access_url: str, directory: Path):
    """Optional public-safe first viewport, using this test's real isolated backend."""
    directory.mkdir(parents=True, exist_ok=True)
    script = r"""
import {chromium} from 'playwright-core';
import {join} from 'node:path';
const [url, output] = process.argv.slice(1);
const browser = await chromium.launch({executablePath: process.env.CHROME_BIN || '/usr/bin/google-chrome', args: ['--no-sandbox']});
try {
  for (const [name, width, height, mode] of [['desktop', 1280, 900, 'light'], ['narrow', 390, 844, 'dark']]) {
    const context = await browser.newContext({viewport: {width, height}, colorScheme: mode});
    await context.addInitScript(mode => {
      localStorage.setItem('calli.appearance', JSON.stringify({mode, palette: 'codex'}));
    }, mode);
    const page = await context.newPage();
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.goto(url);
    await page.waitForFunction(() => !location.hash.includes('token='));
    const row = page.getByText('Retained conversation', {exact: true}).first();
    await row.waitFor({state: 'attached'});
    if (!await row.isVisible()) await page.locator('.menu-btn').click();
    await row.click();
    await page.screenshot({path: join(output, `workbench-${name}.png`), animations: 'disabled'});
    if (errors.length) throw new Error(errors.join('; '));
    await context.close();
  }
} finally { await browser.close(); }
"""
    subprocess.run([shutil.which("node"), "--input-type=module", "-e", script, access_url, str(directory)],
                   cwd=APP, check=True, timeout=70, capture_output=True, text=True, encoding="utf-8")


@pytest.mark.skipif(os.environ.get("LOOPX_TEST_USER_SERVICE") != "1", reason="Explicit opt-in: registers an isolated native user service")
def test_native_autostart_recovery_and_disable(workbench_tmp_path):
    """Real launchd/systemd journey; never uses the installed Workbench's state."""
    tmp_path = workbench_tmp_path
    import signal
    import pwd
    from functools import partial
    real_home = pwd.getpwuid(os.getuid()).pw_dir
    native_cli = partial(cli, env={'HOME': real_home, 'XDG_CONFIG_HOME': str(Path(real_home) / '.config')})
    state = tmp_path / 'native-state'
    state.mkdir()
    home = tmp_path / 'agent-home'
    home.mkdir()
    # Keep the real user service manager, isolate every child Agent and its data.
    agents = json.dumps({"agents": [{"id": "pi", "adapter": "pi", "command": [shutil.which("node"), str(APP / "packages/daemon/test/fixtures/fake-pi.mjs")]}]})
    token = 'native-test-only-secret'
    (state / '.env').write_text(
        f'HOME={home}\nLOOPX_WORKBENCH_TOKEN={token}\nLOOPX_WORKBENCH_AGENTS_JSON={agents}\n'
        f'LOOPX_WORKBENCH_WORKDIRS={tmp_path}\nLOOPX_WORKBENCH_HOST=127.0.0.1\n'
        'LOOPX_WORKBENCH_LOOPX_CORE_URL=http://127.0.0.1:1\nLOOPX_WORKBENCH_AUTO_JOIN=off\n'
        'LOOPX_WORKBENCH_CLAUDE_COMMAND=false\nLOOPX_WORKBENCH_CODEX_BIN=/nonexistent\n'
        'LOOPX_WORKBENCH_PI_BIN=/nonexistent\nLOOPX_WORKBENCH_AGY_BIN=/nonexistent\n'
        'LOOPX_WORKBENCH_TRAEX_BIN=/nonexistent\nLOOPX_WORKBENCH_DSH_BIN=/nonexistent\n', encoding='utf-8')
    native_file = None
    try:
        # Idle detached start migrates to supervision and retains the conversation.
        code, detached = native_cli(state, 'start', '--port', str(free_port()))
        assert code == 0, detached
        url = detached['url']
        _, body = api(url, '/api/threads', token, {'agent': 'pi', 'cwd': str(tmp_path), 'title': 'Retained conversation'})
        conversation = json.loads(body)
        api(url, f"/api/threads/{conversation['id']}/turns", token, {'text': 'slow'})
        time.sleep(0.3)
        code, busy_migration = native_cli(state, 'start', '--autostart')
        assert code == 1 and 'running turn' in busy_migration['error']
        assert not (state / 'autostart.json').exists()
        assert native_cli(state, 'stop', '--force')[0] == 0
        assert native_cli(state, 'start')[0] == 0
        code, first = native_cli(state, 'start', '--autostart')
        assert code == 0, first
        auto = first['autostart']
        assert auto['enabled'] is True and auto['running'] is True
        assert auto['pid'] == first['parent_pid']
        native_file = Path(json.loads((state / 'autostart.json').read_text())['file'])
        assert token not in native_file.read_text()
        assert json.loads(api(url, '/api/threads', first['access_url'].split('#token=', 1)[1])[1])[0]['id'] == conversation['id']
        capture = os.environ.get('LOOPX_WORKBENCH_CAPTURE_DIR')
        if capture:
            capture_workbench(first['access_url'], Path(capture))
        code, again = native_cli(state, 'start', '--autostart')
        assert code == 0 and again['pid'] == first['pid'], again
        status = native_cli(state, 'status')[1]
        assert 'access_url' not in status and token not in json.dumps(status)
        # Only the isolated child returned above is crashed, never a saved PID.
        os.kill(first['pid'], signal.SIGKILL)
        recovered = None
        for _ in range(40):
            time.sleep(0.5)
            code, candidate = native_cli(state, 'status')
            if code == 0 and candidate.get('state') == 'running' and candidate['pid'] != first['pid']:
                recovered = candidate
                break
        assert recovered is not None, candidate
        assert recovered['autostart']['enabled'] is True
        assert any(row['id'] == conversation['id'] for row in json.loads(api(url, '/api/threads', token)[1]))
        api(url, f"/api/threads/{conversation['id']}/turns", token, {'text': 'slow'})
        time.sleep(0.3)
        code, busy = native_cli(state, 'stop', '--disable-autostart')
        assert code == 1 and 'running turn' in busy['error']
        assert native_file.exists()
        assert native_cli(state, 'status')[1]['autostart']['enabled'] is True
        assert native_cli(state, 'stop', '--force')[0] == 0
        time.sleep(6)  # longer than native restart delay: an intentional stop stays stopped
        code, stopped = native_cli(state, 'status')
        assert code == 0 and stopped['state'] == 'stopped', stopped
        assert stopped['autostart']['enabled'] is True
        assert stopped['autostart']['running'] is False
        code, restarted = native_cli(state, 'start')
        assert code == 0 and restarted['autostart']['enabled'] is True, restarted
        code, disabled = native_cli(state, 'stop', '--disable-autostart')
        assert code == 0 and disabled['autostart']['configured'] is False, disabled
        assert not native_file.exists()
        assert (state / 'data/hub.db').exists()
    finally:
        code, cleanup = native_cli(state, 'stop', '--force', '--disable-autostart')
        assert code == 0, cleanup
        if native_file:
            assert not native_file.exists()


def test_dynamic_scan_roots_isolates_runtime_error_and_symlink_loop(tmp_path: Path, monkeypatch):
    from loopx.capabilities.native_chat.project_context import (
        ChatProjectContexts,
        load_dynamic_scan_roots,
        resolve_workspace_roots,
    )

    fixed = tmp_path / "fixed-project"
    fixed.mkdir()
    good_dyn = tmp_path / "good-dyn"
    good_dyn.mkdir()
    loop_a = tmp_path / "loop-a"
    loop_b = tmp_path / "loop-b"
    loop_a.symlink_to(loop_b)
    loop_b.symlink_to(loop_a)

    roots_file = tmp_path / "workdirs.json"
    roots_file.write_text(json.dumps([str(loop_a), str(good_dyn)]), encoding="utf-8")

    # 1. Real symlink loop on any Python version is skipped while valid dynamic & fixed roots survive.
    loaded = load_dynamic_scan_roots(roots_file)
    assert [c for _d, c in loaded] == [good_dyn.resolve()]
    merged = resolve_workspace_roots([fixed.resolve()], roots_file)
    assert merged == (fixed.resolve(), good_dyn.resolve())
    available_paths = {item["workspace_path"] for item in ChatProjectContexts([fixed], scan_roots_file=roots_file).available()}
    assert available_paths == {str(fixed.resolve()), str(good_dyn.resolve())}

    # 2. Explicitly simulate Python 3.11/3.12 Path.resolve(strict=True) raising RuntimeError on symlink loops.
    orig_resolve = Path.resolve

    def py311_resolve(self: Path, strict: bool = False) -> Path:
        if self == loop_a:
            raise RuntimeError(f"Symlink loop from {self}")
        return orig_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", py311_resolve)
    loaded_311 = load_dynamic_scan_roots(roots_file)
    assert [c for _d, c in loaded_311] == [good_dyn.resolve()]
    merged_311 = resolve_workspace_roots([fixed.resolve()], roots_file)
    assert merged_311 == (fixed.resolve(), good_dyn.resolve())
    available_311 = {item["workspace_path"] for item in ChatProjectContexts([fixed], scan_roots_file=roots_file).available()}
    assert available_311 == {str(fixed.resolve()), str(good_dyn.resolve())}


@pytest.mark.parametrize("use_saved_env_file", [False, True])
@pytest.mark.parametrize("data_dir_mode", ["relative", "inline_comment"])
def test_workbench_prepare_launch_data_dir_matches_core_project_discovery(
    workbench_tmp_path: Path, use_saved_env_file: bool, data_dir_mode: str
):
    from loopx.capabilities.native_chat.project_context import ChatProjectContexts
    from loopx.control_plane.runtime.node_probe import node_typescript_flags, probe_node

    probe = probe_node()
    if not probe.ready or not probe.executable:
        pytest.skip("Node.js runtime unavailable for workbench.ts prepareLaunch test")

    state = workbench_tmp_path / "state"
    state.mkdir()
    app = workbench_tmp_path / "app"
    daemon_dist = app / "packages/daemon/dist"
    daemon_dist.mkdir(parents=True)
    (app / "packages/web/dist").mkdir(parents=True)
    (app / "packages/web/dist/index.html").write_text("<html></html>", encoding="utf-8")
    (app / "node_modules").mkdir()
    (app / "packages/daemon/package.json").write_text('{"type":"module"}', encoding="utf-8")
    (daemon_dist / "index.js").write_text("export {};\n", encoding="utf-8")
    (daemon_dist / "workbench-lifecycle.js").write_text(
        "export function configuredOarSessionOwner() { return 'core'; }\n", encoding="utf-8"
    )
    (daemon_dist / "config.js").write_text(
        "export function adoptLegacyEnv() {}\n", encoding="utf-8"
    )

    commented_data = workbench_tmp_path / "abs-data"
    if data_dir_mode == "relative":
        env_line = "LOOPX_WORKBENCH_DATA_DIR=./archive-data\n"
        expected_data = (app / "packages/daemon/archive-data").resolve()
    else:
        env_line = f"LOOPX_WORKBENCH_DATA_DIR={commented_data} # data\n"
        expected_data = commented_data.resolve()

    if use_saved_env_file:
        external_env = workbench_tmp_path / "external.env"
        external_env.write_text(env_line, encoding="utf-8")
        (state / ".env").write_text(
            f"LOOPX_WORKBENCH_DATA_DIR={workbench_tmp_path / 'wrong-default-data'}\n",
            encoding="utf-8",
        )
        (state / "launch.json").write_text(
            json.dumps({"appDir": str(app), "envFile": str(external_env)}),
            encoding="utf-8",
        )
    else:
        (state / ".env").write_text(env_line, encoding="utf-8")

    workbench_ts = ROOT / "loopx/control_plane/runtime/workbench.ts"
    runner = (
        f"import {{ prepareLaunch }} from {json.dumps(workbench_ts.as_uri())};"
        f"const res = await prepareLaunch({json.dumps(str(state))}, "
        f"{{ action: 'start', appDir: {json.dumps(str(app))}, sourceRoot: {json.dumps(str(ROOT))} }}, false);"
        "console.log(JSON.stringify({ data_dir: res.env.LOOPX_WORKBENCH_DATA_DIR }));"
    )
    completed = subprocess.run(
        [
            probe.executable,
            "--no-warnings",
            "--experimental-strip-types",
            *node_typescript_flags(),
            "--input-type=module",
            "-e",
            runner,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    effective_data_dir = Path(json.loads(completed.stdout)["data_dir"]).resolve()
    assert effective_data_dir == expected_data

    # Write workdirs.json ONLY into Workbench's effective data_dir (not state/data).
    fixed_project = workbench_tmp_path / "fixed-project"
    fixed_project.mkdir()
    added_project = workbench_tmp_path / "added-project"
    added_project.mkdir()
    effective_data_dir.mkdir(parents=True, exist_ok=True)
    effective_workdirs = effective_data_dir / "workdirs.json"
    effective_workdirs.write_text(json.dumps([str(added_project)]), encoding="utf-8")

    # Core discovers the added project via Desktop's --scan-roots-file (effective_data_dir/workdirs.json),
    # whereas reading state/data/workdirs.json misses it.
    discovered = {
        item["workspace_path"]
        for item in ChatProjectContexts([fixed_project], scan_roots_file=effective_workdirs).available()
    }
    assert str(added_project.resolve()) in discovered

    wrong_default = {
        item["workspace_path"]
        for item in ChatProjectContexts([fixed_project], scan_roots_file=state / "data/workdirs.json").available()
    }
    assert str(added_project.resolve()) not in wrong_default


def test_isolated_desktop_workbench_env_uses_external_core_without_core_port_flag(workbench_tmp_path: Path):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading
    from loopx.capabilities.native_chat.project_context import ChatProjectContexts
    from loopx.control_plane.runtime.node_probe import node_typescript_flags, probe_node

    probe = probe_node()
    if not probe.ready or not probe.executable:
        pytest.skip("Node.js runtime unavailable for workbench CLI test")

    # 1. Real CLI rejects --core-port without --with-core (the broken Desktop isolated invocation).
    rejected_state = workbench_tmp_path / "rejected-state"
    rejected_state.mkdir()
    code, rejected = cli(
        rejected_state,
        "start",
        "--port",
        str(free_port()),
        "--core-port",
        str(free_port()),
    )
    assert code == 1
    assert "--core-port requires --with-core" in rejected.get("error", "")

    # 2. Isolated .env (LOOPX_WORKBENCH_TOKEN + LOOPX_WORKBENCH_LOOPX_CORE_URL) passes Desktop's
    #    external Core URL without --with-core or --core-port, keeping a single Chat/Core owner.
    class FakeDesktopCore(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"ok":true}')

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeDesktopCore)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    chat_port = server.server_port
    expected_core_url = f"http://127.0.0.1:{chat_port}"

    try:
        state = workbench_tmp_path / "iso-state"
        state.mkdir()
        (state / ".env").write_text(
            f"LOOPX_WORKBENCH_TOKEN={'a' * 48}\nLOOPX_WORKBENCH_LOOPX_CORE_URL={expected_core_url}\n",
            encoding="utf-8",
        )
        # If the real Workbench build is present, exercise the real `loopx workbench start` CLI end-to-end;
        # otherwise exercise prepareLaunch directly against a minimal fixture app.
        if (APP / "packages/daemon/dist/index.js").is_file():
            wb_port = free_port()
            code, started = cli(state, "start", "--port", str(wb_port))
            try:
                assert code == 0, started
                assert started["core"] == {"url": expected_core_url, "reachable": True, "managed": False}
                assert not (state / "core.json").exists()
                effective_data_dir = Path(started["data_dir"]).resolve()
            finally:
                cli(state, "stop", "--force")
        else:
            app = workbench_tmp_path / "iso-app"
            daemon_dist = app / "packages/daemon/dist"
            daemon_dist.mkdir(parents=True)
            (app / "packages/web/dist").mkdir(parents=True)
            (app / "packages/web/dist/index.html").write_text("<html></html>", encoding="utf-8")
            (app / "node_modules").mkdir()
            (app / "packages/daemon/package.json").write_text('{"type":"module"}', encoding="utf-8")
            (daemon_dist / "index.js").write_text("export {};\n", encoding="utf-8")
            (daemon_dist / "workbench-lifecycle.js").write_text(
                "export function configuredOarSessionOwner() { return 'core'; }\n", encoding="utf-8"
            )
            (daemon_dist / "config.js").write_text("export function adoptLegacyEnv() {}\n", encoding="utf-8")
            runner = (
                f"import {{ prepareLaunch }} from {json.dumps((ROOT / 'loopx/control_plane/runtime/workbench.ts').as_uri())};"
                f"const launch = await prepareLaunch({json.dumps(str(state))}, {{"
                f"  action: 'start', stateDir: {json.dumps(str(state))}, appDir: {json.dumps(str(app))},"
                f"  port: {free_port()}, sourceRoot: {json.dumps(str(ROOT))}"
                "}, true);"
                "console.log(JSON.stringify({ data_dir: launch.env.LOOPX_WORKBENCH_DATA_DIR, core_url: launch.env.LOOPX_WORKBENCH_LOOPX_CORE_URL }));"
            )
            completed = subprocess.run(
                [
                    probe.executable,
                    "--no-warnings",
                    "--experimental-strip-types",
                    *node_typescript_flags(),
                    "--input-type=module",
                    "-e",
                    runner,
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=20,
                check=False,
            )
            assert completed.returncode == 0, completed.stderr
            parsed = json.loads(completed.stdout)
            assert parsed["core_url"] == expected_core_url
            effective_data_dir = Path(parsed["data_dir"]).resolve()

        fixed_project = workbench_tmp_path / "iso-fixed"
        fixed_project.mkdir()
        added_project = workbench_tmp_path / "iso-added"
        added_project.mkdir()
        effective_data_dir.mkdir(parents=True, exist_ok=True)
        workdirs_file = effective_data_dir / "workdirs.json"
        workdirs_file.write_text(json.dumps([str(added_project)]), encoding="utf-8")
        discovered = {
            item["workspace_path"]
            for item in ChatProjectContexts([fixed_project], scan_roots_file=workdirs_file).available()
        }
        assert str(added_project.resolve()) in discovered
    finally:
        server.shutdown()
        server.server_close()
