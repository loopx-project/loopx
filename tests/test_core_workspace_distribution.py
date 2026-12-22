"""Exercise the split Workspace over work first accepted by an installed Core."""

from contextlib import contextmanager
from hashlib import sha256
import http.client
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import socket
import subprocess
import sys
import time
from urllib.parse import urlencode
from zipfile import ZipFile

import pytest

from loopx.paths import global_registry_path
from tests.control_plane.codex_checkpoint_fixture import reference_metadata_oracle, read_cli_policy_payload
from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime
from tests.control_plane.test_peer_source_store import source_request
from tests.test_core_distribution import AGENT, GOAL, _assert_committed, _environment, _run
from tests.test_core_distribution import task as task


@pytest.fixture
def wheels():
    core = os.environ.get("LOOPX_CORE_TEST_WHEEL")
    workspace = os.environ.get("LOOPX_WORKSPACE_TEST_WHEEL")
    if not core or not workspace:
        pytest.skip("set LOOPX_CORE_TEST_WHEEL and LOOPX_WORKSPACE_TEST_WHEEL to the built artifacts")
    return Path(core).resolve(strict=True), Path(workspace).resolve(strict=True)


@pytest.fixture
def core_python(tmp_path, wheels):
    uv = shutil.which("uv")
    assert uv, "uv is required to qualify a clean split installation"
    environment = tmp_path / "environment"
    subprocess.run([uv, "venv", "--python", sys.executable, str(environment)], check=True, timeout=45)
    python = str(environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python"))
    subprocess.run([uv, "pip", "install", "--offline", "--python", python, str(wheels[0])],
                   check=True, timeout=45)
    return python


def test_installed_doctor_rejects_changed_workspace_assets_and_recovers(core_python, wheels, tmp_path):
    subprocess.run(["uv", "pip", "install", "--offline", "--python", core_python, str(wheels[1])],
                   check=True, timeout=45)
    entry = Path(_python_json(core_python, tmp_path, """
import json
from loopx.dashboard_launcher import default_packaged_assets_dir
print(json.dumps(str(default_packaged_assets_dir() / "index.html")))
"""))
    assert entry.resolve().is_relative_to(tmp_path.resolve())
    original = entry.read_bytes()
    # Replace the file instead of writing through a potential uv cache hardlink.
    entry.unlink()
    entry.write_bytes(original + b"<!-- changed -->")
    command = ["--format", "json", "doctor", "--installation-only", "--deep"]
    broken = json.loads(_run(core_python, command, tmp_path, expected=1).stdout)
    workspace, = broken["companion_distributions"]
    assert not broken["ok"] and not workspace["ready"]
    assert workspace["distribution"] == "loopx-workspace"
    assert workspace["reason"] == "invalid_chat_bundle"
    assert f"loopx-workspace=={workspace['core_version']}" in broken["fix"]

    entry.write_bytes(original)
    restored = json.loads(_run(core_python, command, tmp_path).stdout)
    assert restored["ok"] and restored["companion_distributions"][0]["ready"]


def test_workspace_wheel_owns_the_complete_bundle_without_core_files(wheels):
    core, workspace = wheels
    with ZipFile(core) as core_zip, ZipFile(workspace) as workspace_zip:
        assert not (set(core_zip.namelist()) & set(workspace_zip.namelist()))
        prefix = "loopx/web/chat/"
        manifest = json.loads(workspace_zip.read(prefix + "bundle-manifest.json"))
        assets = {name.removeprefix(prefix) for name in workspace_zip.namelist() if name.startswith(prefix)}
        assert assets == manifest["files"].keys() | {"bundle-manifest.json"}
        assert all(sha256(workspace_zip.read(prefix + name)).hexdigest() == digest
                   for name, digest in manifest["files"].items())
        for path in ("loopx/chat_server.py", "loopx/chat/server.py"):
            assert path in workspace_zip.namelist()
            assert path not in core_zip.namelist()
        assert "loopx/chat/actions.py" in workspace_zip.namelist()
        assert "loopx/chat_actions.py" not in set(workspace_zip.namelist()) | set(core_zip.namelist())
        assert "loopx/chat/manager_context.py" in workspace_zip.namelist()
        assert "loopx/chat/loopx_mode.py" in workspace_zip.namelist()
        assert "loopx/chat_loopx_mode.py" not in workspace_zip.namelist()
        assert "loopx/chat_loopx_mode.py" not in core_zip.namelist()
        assert "loopx/chat/agent.py" in workspace_zip.namelist()
        assert "loopx/chat/agent.py" not in core_zip.namelist()
        assert "loopx/chat_agent.py" not in set(workspace_zip.namelist()) | set(core_zip.namelist())
        assert "loopx/chat/manager.py" in workspace_zip.namelist()
        assert "loopx/chat/manager.py" not in core_zip.namelist()
        assert "loopx/chat_manager.py" not in workspace_zip.namelist()
        assert "loopx/chat_manager.py" not in core_zip.namelist()
        assert "loopx/chat_manager_context.py" not in workspace_zip.namelist()
        assert "loopx/chat_manager_context.py" not in core_zip.namelist()
        assert "loopx/chat/runtime.py" in workspace_zip.namelist()
        assert "loopx/chat/runtime.py" not in core_zip.namelist()
        assert "loopx/chat_runtime.py" not in set(core_zip.namelist()) | set(workspace_zip.namelist())
        assert "loopx/chat/store.py" in workspace_zip.namelist()
        assert "loopx/chat/store.py" not in core_zip.namelist()
        assert "loopx/chat_store.py" not in set(core_zip.namelist()) | set(workspace_zip.namelist())
        receipt_store = "loopx/control_plane/collaboration/action_store.py"
        assert receipt_store in core_zip.namelist()
        assert receipt_store not in workspace_zip.namelist()
        assert "loopx/chat_action_store.py" not in set(core_zip.namelist()) | set(workspace_zip.namelist())
        assert "loopx/dashboard_launcher.py" in workspace_zip.namelist()
        assert "loopx/cli_commands/support_control.py" in workspace_zip.namelist()
        assert "loopx/cli_commands/registry_inspection.py" in core_zip.namelist()
        assert {
            "loopx/capabilities/native_chat/codex_task_fold.py",
            "loopx/capabilities/native_chat/managed_goal_continuation.py",
            "loopx/capabilities/native_chat/managed_inbox_read.py",
            "loopx/capabilities/native_chat/managed_session_poll.py",
            "loopx/capabilities/native_chat/managed_worktree.py",
            "loopx/capabilities/native_chat/model_settings_api.py",
            "loopx/capabilities/native_chat/queue_api.py",
            "loopx/capabilities/native_chat/report_failure_proof.py",
            "loopx/capabilities/native_chat/session_queue.py",
            "loopx/capabilities/native_chat/steward_monitor_pump.py",
            "loopx/capabilities/native_chat/transports.py",
            "loopx/capabilities/native_chat/turn_feedback.py",
            "loopx/capabilities/native_chat/turn_release.py",
            "loopx/capabilities/native_chat/steward_turn.py",
            "loopx/capabilities/native_chat/steward_turn_common.py",
            "loopx/capabilities/native_chat/steward_turn_context.py",
            "loopx/capabilities/native_chat/steward_turn_execution.py",
            "loopx/capabilities/native_chat/steward_turn_recovery.py",
            "loopx/capabilities/native_chat/steward_managed_mode.py",
            "loopx/capabilities/native_chat/steward_monitor.py",
            "loopx/capabilities/native_chat/steward_reports.py",
            "loopx/capabilities/native_chat/session_calendar_tasks.py",
            "loopx/attached_session.py",
            "loopx/attached_session_api.py",
            "loopx/cli_commands/worker_bridge.py",
            "loopx/control_plane/collaboration/steward_reports.ts",
            "loopx/presentation/codex_attached_api.py",
            "loopx/presentation/configuration_api.py",
            "loopx/presentation/explore_results_api.py",
            "loopx/presentation/goal_amendment_api.py",
            "loopx/presentation/goal_direction_api.py",
            "loopx/presentation/request_control_api.py",
            "loopx/extensions/lark/steward_reports.py",
        } <= set(workspace_zip.namelist())
        assert {
            "loopx/capabilities/native_chat/machine_defaults.py",
            "loopx/capabilities/native_chat/github_pr_evidence.py",
            "loopx/capabilities/native_chat/queued_admission.py",
        } <= set(core_zip.namelist())
        assert "loopx/cli.py" not in workspace_zip.namelist()
        assert "loopx/control_plane/turn_driver/executor.py" in core_zip.namelist()
        assert "loopx/control_plane/collaboration/inbox_turn_start.py" in core_zip.namelist()
        assert "loopx/control_plane/collaboration/steward_managed_mode.ts" in core_zip.namelist()


def test_core_requests_and_returns_peer_work_without_workspace(core_python, task):
    workspace, runtime, registry, _ = task
    route = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json"]
    source = "source-fixture"
    # Core must still read the typed store left by a previously installed Workspace.
    from loopx.control_plane.collaboration.action_store import ChatActionStore

    actions = ChatActionStore(runtime / "chat" / "actions").path
    original_actions = actions.read_bytes()
    _run(core_python, [*route, "configure-goal", "--goal-id", GOAL, "--registered-agent", AGENT,
                       "--registered-agent", source, "--execute"], workspace)
    brief = workspace / "brief.json"
    brief.write_text(json.dumps({
        "schema_version": "collaboration_brief_v0",
        "purpose": "Check the inventory totals",
        "context": "Verify the supplied total independently.",
        "constraints": [],
        "inputs": [],
        "acceptance": ["Return a checked total"],
        "return_requirement": "Share the result with the original sender.",
    }), encoding="utf-8")

    def inbox(action, agent, *args):
        out = _run(core_python, [*route, "manager-inbox", action, "--goal-id", GOAL,
                                 "--agent-id", agent, *args], workspace)
        return json.loads(out.stdout)

    request_id = inbox("request", source, "--peer-agent-id", AGENT, "--operation-id", "core-peer-review",
                       "--brief-file", str(brief))["request_id"]
    row, = inbox("status", AGENT, "--request-id", request_id)["rows"]
    assert row["request_id"] == request_id and row["decision"]["status"] == "not_recorded"
    assert "followthrough" in row
    probe = '''
import json, sys
from loopx.entrypoint import main

assert main(json.loads(sys.argv[1])) == 0
assert "loopx.capabilities.manager_context" not in sys.modules
assert "loopx.chat.store" not in sys.modules
'''
    for agent in (AGENT, source):
        arguments = [*route, "quota", "should-run", "--goal-id", GOAL, "--agent-id", agent, "--dry-run"]
        result = subprocess.run([core_python, "-I", "-c", probe, json.dumps(arguments)],
                                cwd=workspace, env=_environment(core_python), capture_output=True, text=True, timeout=45)
        assert result.returncode == 0, (result.stdout, result.stderr)
        view = reference_metadata_oracle(json.loads(result.stdout))
        payload = read_cli_policy_payload(json.dumps(view), returncode=result.returncode)
        hook = payload["turn_start_capability_hook_dispatch"]
        assert any(read["hook_id"] == "manager.context_inbox" for read in hook["required_reads"])
        if agent == AGENT:
            assert [row["request_id"] for row in inbox("read", agent)["items"]] == [request_id]
            inbox("acknowledge", agent, "--request-id", request_id, "--decision", "adopt",
                  "--reason", "Review the fixture independently.")
            inbox("report", agent, "--request-id", request_id, "--reply-text", "The checked total is 35.")
        else:
            row = inbox("read", agent)["peer_returns"]["items"][0]
            assert row["request_id"] == request_id and row["text"] == "The checked total is 35."
    assert actions.read_bytes() == original_actions


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_core_forwards_source_backed_peer_context_without_workspace(core_python, tmp_path, monkeypatch, provider):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    runtime, registry, store, session, turn, receipt = source_request(tmp_path, monkeypatch, provider=provider)
    route = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json"]
    brief = tmp_path / "forwarding-brief.json"
    brief.write_text(json.dumps({
        "schema_version": "collaboration_brief_v0",
        "purpose": "Check the exact source",
        "context": "Preserve the original correction.",
        "constraints": ["No work launch"],
        "inputs": [],
        "acceptance": ["Return evidence and unresolved gaps"],
        "return_requirement": "Return to the requester.",
    }), encoding="utf-8")
    source_session = store._session_dir(session["session_id"])

    def source_records():
        return {path.relative_to(source_session): path.read_bytes()
                for path in source_session.rglob("*.json")}

    def inbox(action, agent, *args, expected=0):
        out = _run(core_python, [*route, "manager-inbox", action, "--goal-id", "goal-a",
                                 "--agent-id", agent, *args], tmp_path, expected=expected)
        return json.loads(out.stdout)

    def forward(agent, *, expected=0):
        return inbox("request", "agent-a", "--peer-agent-id", agent,
                     "--parent-request-id", receipt["request_id"], "--operation-id", f"review-{agent}",
                     "--brief-file", str(brief), expected=expected)

    before = source_records()
    assert not _python_json(core_python, tmp_path, """
import importlib.util, json
print(json.dumps(importlib.util.find_spec("loopx.chat") is not None and importlib.util.find_spec("loopx.chat.store") is not None))
""")
    assert inbox("read", "agent-a")["items"][0]["request_id"] == receipt["request_id"]
    # The third agent is registered to the same Goal but outside the original audience grant.
    denied = forward("third", expected=1)
    assert "not authorized" in str(denied)
    assert inbox("read", "third")["items"] == []
    child = forward("reviewer")
    received = inbox("read", "reviewer")["items"]
    assert len(received) == 1
    assert received[0]["request_id"] == child["request_id"]
    assert received[0]["parent_request_id"] == receipt["request_id"]
    assert received[0]["inherited_context"]["message"] == turn["message"]
    assert source_records() == before
    assert not (runtime / "chat").exists()


def _python_json(python, cwd, source):
    result = subprocess.run([python, "-I", "-c", source], cwd=cwd, env=_environment(python),
                            capture_output=True, text=True, check=True, timeout=30)
    return json.loads(result.stdout)


_RUNTIME_IDENTITY = "from loopx.release_manifest import release_runtime_identity; print(json.dumps(release_runtime_identity()))"


def _read(port, path, *, status=200):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    try:
        connection.request("GET", path, headers={"Origin": f"http://127.0.0.1:{port}"})
        response = connection.getresponse()
        body = response.read()
        assert response.status == status, (path, response.status, body[:500])
        return body
    finally:
        connection.close()


@contextmanager
def _running_workspace(python, cwd, arguments, log_path, port, *, ready_path="/api/chat/readiness"):
    with log_path.open("w", encoding="utf-8") as log, subprocess.Popen(
        [python, "-I", "-X", "importtime", "-m", "loopx.entrypoint", *arguments],
        cwd=cwd, env=_environment(python), stdout=log, stderr=log,
    ) as process:
        try:
            deadline = time.monotonic() + 25
            while process.poll() is None and time.monotonic() < deadline:
                try:
                    ready = json.loads(_read(port, ready_path))
                except (ConnectionError, TimeoutError):
                    time.sleep(0.1)
                else:
                    assert ready.get("readiness", ready)["state"] == "ready"
                    yield ready["runtime_identity"]
                    return
            pytest.fail(log_path.read_text(encoding="utf-8", errors="replace")[-4000:])
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    process.kill()



def test_workspace_attached_session_broker_uses_core_entrypoint(core_python, task, wheels):
    workspace, runtime, registry, _ = task
    prefix = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json"]
    bridge = [*prefix, "worker-bridge"]
    selection = ["--goal-id", GOAL, "--agent-id", AGENT]

    absent = _run(core_python, [*bridge, "attached-session-list", *selection], workspace, expected=2)
    assert "install the matching loopx-workspace wheel" in absent.stderr

    subprocess.run(["uv", "pip", "install", "--offline", "--python", core_python, str(wheels[1])],
                   check=True, timeout=45)
    help_text = _run(core_python, [*bridge, "--help"], workspace).stdout
    assert "attached-session-bind" in help_text and "active-user-contract" not in help_text
    workspace_help = _run(core_python, [*prefix, "--help"], workspace).stdout
    assert "loopx worker-bridge --help" in workspace_help

    host_surface, thread = "codex-app-ssh", "broker-fixture-thread"
    _run(core_python, [*prefix, "bind-agent-thread", *selection, "--host-surface", host_surface,
                       "--thread-id", thread, "--execute"], workspace)
    host = ["--host-surface", host_surface, "--host-session-id", thread]
    bound = json.loads(_run(core_python, [*bridge, "attached-session-bind", *selection, *host,
        "--executor-endpoint-id", "codex", "--execute"], workspace).stdout)
    assert bound["ok"] and "upstream_thread_id" not in bound["session"]
    session_id = bound["session"]["session_id"]

    queued = _python_json(core_python, workspace, f"""import importlib.util
import json
from pathlib import Path
from loopx.attached_session import enqueue_attached_agent_turn
from loopx.chat.store import ChatSessionStore
assert importlib.util.find_spec("loopx.cli") is None
turn, created = enqueue_attached_agent_turn(
    store=ChatSessionStore(Path({str(runtime)!r})), registry_path=Path({str(registry)!r}),
    session_id={session_id!r}, client_turn_id="original-attached-request",
    message="Check the fixture total.", origin="web")
assert created
print(json.dumps(turn["turn_id"]))
""")

    claim = [*bridge, "attached-session-claim", "--session-id", session_id,
             "--claim-id", "workspace-fixture-claim"]
    denied = json.loads(_run(core_python, [*claim, "--host-surface", host_surface,
        "--host-session-id", "other-thread"], workspace, expected=1).stdout)
    assert not denied["ok"]
    observed = json.loads(_run(core_python, [*claim, *host], workspace).stdout)
    assert observed["claimed"] and observed["turn"]["turn_id"] == queued
    assert observed["turn"]["message"] == "Check the fixture total."
    assert json.loads(_run(core_python, [*claim, *host], workspace).stdout) == observed

    response = workspace / "attached-response.json"
    response.write_text(json.dumps({"message": "The checked total is 35."}), encoding="utf-8")
    complete = [*bridge, "attached-session-complete", "--session-id", session_id, "--turn-id", queued,
        *host, "--claim-id", "workspace-fixture-claim", "--completion-id", "workspace-fixture-completion",
        "--response-json", str(response)]
    first = json.loads(_run(core_python, complete, workspace).stdout)
    replay = json.loads(_run(core_python, complete, workspace).stdout)
    assert first["ok"] and first["created"]
    assert replay["ok"] and not replay["created"]
    sessions = json.loads(_run(core_python, [*bridge, "attached-session-list", *selection], workspace).stdout)
    assert [session["session_id"] for session in sessions["sessions"]] == [session_id]
    status = _python_json(core_python, workspace, f"""import json
from pathlib import Path
from loopx.chat.store import ChatSessionStore
turn = ChatSessionStore(Path({str(runtime)!r})).load_turn({session_id!r}, {queued!r})
print(json.dumps(turn["status"]))
""")
    assert status == "completed"

    subprocess.run(["uv", "pip", "uninstall", "--python", core_python, "loopx-workspace"],
                   check=True, timeout=45)
    absent = _run(core_python, [*bridge, "attached-session-list", *selection], workspace, expected=2)
    assert "install the matching loopx-workspace wheel" in absent.stderr


def test_workspace_reads_the_original_task_and_core_replays_after_removal(core_python, task, wheels, tmp_path):
    workspace, runtime, registry, arguments = task

    def manager_view(view, *, expected=0):
        return json.loads(_run(core_python, [
            "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
            "goal-portfolio", "--goal-id", GOAL, "--manager-view", view,
        ], workspace, expected=expected).stdout)

    def registry_goals():
        report = json.loads(_run(core_python, [
            "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
            "registry", "--goal-id", GOAL,
        ], workspace).stdout)
        return [row["id"] for row in report["goals"]]

    assert registry_goals() == [GOAL]
    agents = manager_view("agents")
    assert [(row["goal_id"], row["agent_id"]) for row in agents["rows"]] == [(GOAL, AGENT)]
    workspace_views = ("portfolio", "todos", "deliveries")
    for view in workspace_views:
        denied = manager_view(view, expected=1)
        assert denied["error"] == "workspace_unavailable"
        assert denied["reason"] == "not_installed" and denied["rows"] == []
        assert "loopx-workspace" in denied["next_action"]

    before = _python_json(core_python, workspace, "import json; " + _RUNTIME_IDENTITY)
    assert before["package_fingerprint"]
    for command in ("dashboard", "serve-status"):
        absent = _run(core_python, [command], workspace, expected=2)
        assert "install the matching loopx-workspace wheel" in absent.stderr
    completed = json.loads(_run(core_python, arguments, workspace).stdout)
    turn_key = _assert_committed(core_python, workspace, runtime, completed)
    journal = runtime / "goals" / GOAL / "turns" / f"{turn_key.removeprefix('sha256:')}.json"
    journal_bytes = journal.read_bytes()
    todo_id = json.loads(journal_bytes)["plan"]["work_contract"]["selected_todo"]["todo_id"]
    registry_bytes = registry.read_bytes()

    subprocess.run(["uv", "pip", "install", "--offline", "--python", core_python, str(wheels[1])],
                   check=True, timeout=45)
    assert registry_goals() == [GOAL]
    assert manager_view("agents") == agents
    for view in workspace_views:
        assert manager_view(view)["ok"]

    installed = _python_json(core_python, workspace, """import contextlib, importlib.metadata as m, importlib.util as u
import io, json, sys
from pathlib import Path
from loopx.entrypoint import main
core = m.distribution("loopx-core")
owner = m.distribution("loopx-workspace")
assert owner.requires == [f"loopx-core=={core.version}"]
assert u.find_spec("loopx.cli") is None
with contextlib.redirect_stdout(io.StringIO()):
    assert main(["--help"]) == 0
    assert main(["commands", "--format", "json"]) == 0
from loopx.cli_runtime import inspect_workspace_distribution
assert inspect_workspace_distribution(builtin_cli_present=False)["ready"]
# A stale Core file cannot stand in for an adapter omitted by Workspace.
record = next(path.locate() for path in owner.files if path.name == "RECORD")
original = record.read_bytes()
try:
    record.write_bytes(b"".join(line for line in original.splitlines(keepends=True)
                                if not line.startswith(b"loopx/presentation/configuration_api.py,")))
    partial = inspect_workspace_distribution(builtin_cli_present=False)
    assert not partial["ready"] and "loopx.presentation.configuration_api" in partial["unowned_modules"]
finally:
    record.write_bytes(original)
assert inspect_workspace_distribution(builtin_cli_present=False)["ready"]
assert "loopx.presentation.configuration_api" not in sys.modules
assert "loopx.chat" not in sys.modules
assert "loopx.chat.server" not in sys.modules
assert "loopx.chat_server" not in sys.modules
assert "loopx.chat.store" not in sys.modules
assert "loopx.dashboard_launcher" not in sys.modules
# A stale Core file must not mask an incomplete Workspace RECORD.
from loopx.cli_runtime import inspect_workspace_distribution
record = next(entry.locate() for entry in owner.files if entry.name == "RECORD")
module = "loopx.capabilities.native_chat.managed_goal_continuation"
prefix = (module.replace(".", "/") + ".py,").encode()
original = record.read_bytes()
try:
    record.write_bytes(b"".join(line for line in original.splitlines(keepends=True)
                                if not line.startswith(prefix)))
    partial = inspect_workspace_distribution(builtin_cli_present=False)
    assert not partial["ready"] and module in partial["unowned_modules"]
finally:
    record.write_bytes(original)
assert inspect_workspace_distribution(builtin_cli_present=False)["ready"]
assert module not in sys.modules
analysis = "loopx/capabilities/benchmark_toolkit/trajectory_assessment_store.py"
print(json.dumps({
    "module": str(Path(owner.locate_file("loopx/dashboard_launcher.py"))),
    "chat_store": str(Path(owner.locate_file("loopx/chat/store.py"))),
    "record": str(next(item.locate() for item in owner.files if item.name == "RECORD")),
    "loopx_mode": str(Path(owner.locate_file("loopx/chat/loopx_mode.py"))),
    "bundle_manifest": str(Path(owner.locate_file("loopx/web/chat/bundle-manifest.json"))),
    "support_control": str(Path(owner.locate_file("loopx/cli_commands/support_control.py"))),
    "has_analysis": any(p.as_posix() == analysis for p in core.files),
}))
""")
    record = Path(installed["record"])
    original_record = record.read_bytes()
    try:
        for resource in (
            b"loopx/chat/actions.py,",
            b"loopx/chat/agent.py,",
            b"loopx/chat/manager.py,",
            b"loopx/chat/runtime.py,",
            b"loopx/chat/server.py,",
            b"loopx/chat/session_open.py,",
            b"loopx/chat/store.py,",
        ):
            reduced = b"".join(row for row in original_record.splitlines(keepends=True)
                               if not row.startswith(resource))
            assert reduced != original_record
            record.write_bytes(reduced)
            assert "loopx dashboard" not in _run(core_python, ["--help"], workspace).stdout
    finally:
        record.write_bytes(original_record)
    combined = _python_json(core_python, workspace, "import json; " + _RUNTIME_IDENTITY)
    assert combined["package_fingerprint"] != before["package_fingerprint"]
    help_text = _run(core_python, ["--help"], workspace).stdout
    assert "loopx chat" in help_text and "loopx dashboard" not in help_text
    endpoint_help = _run(core_python, ["chat-endpoint", "--help"], workspace).stdout
    assert "chat-endpoint" in endpoint_help

    for label, suffix in (
        ("support_control", ".py.missing"),
        ("chat_store", ".py.missing"),
        ("loopx_mode", ".py.missing"),
        ("bundle_manifest", ".json.missing"),
    ):
        target = Path(installed[label])
        backup = target.with_name(target.name + suffix)
        target.rename(backup)
        try:
            assert "loopx chat" not in _run(core_python, ["--help"], workspace).stdout
            commands_payload = json.loads(_run(core_python, ["commands", "--format", "json"], workspace).stdout)
            listed_names = {
                match[1]
                for group in commands_payload["groups"]
                for entry in group.get("commands", [])
                if (match := re.match(r"loopx ([a-z0-9-]+)(?: |$)", entry.get("command", "")))
            }
            assert not (listed_names & {"chat", "chat-endpoint", "dashboard", "serve-status"})
            partial_identity = _python_json(core_python, workspace, "import json; " + _RUNTIME_IDENTITY)
            assert "package_fingerprint" not in partial_identity
            assert registry_goals() == [GOAL]
            assert manager_view("agents") == agents
            assert manager_view("portfolio", expected=1)["reason"] == "missing_files"
            for blocked in (
                ["dashboard", "--help"], ["dashboard"], ["chat-endpoint", "--help"], ["chat"], ["serve-status"],
            ):
                denied = _run(core_python, blocked, workspace, expected=2)
                assert "install the matching loopx-workspace wheel" in denied.stderr
        finally:
            backup.rename(target)
        assert _python_json(core_python, workspace, "import json; " + _RUNTIME_IDENTITY) == combined
        assert "loopx chat" in _run(core_python, ["--help"], workspace).stdout
        assert "chat-endpoint" in _run(core_python, ["chat-endpoint", "--help"], workspace).stdout
        assert "dashboard" in _run(core_python, ["dashboard", "--help"], workspace).stdout
    native_spend = _python_json(core_python, workspace, f"""
import json
from pathlib import Path
from types import SimpleNamespace
from loopx.capabilities.native_chat.steward_commands import native_command

controller = SimpleNamespace(registry_path=Path({str(registry)!r}), coordination_runtime_root=Path({str(runtime)!r}))
status = native_command(controller, ["quota", "status", "--goal-id", {GOAL!r}])
print(json.dumps([row["quota"]["spent_slots"] for group in status["groups"].values()
                  for row in group if row["goal_id"] == {GOAL!r}]))
""")
    assert native_spend == [1]

    route = ["--registry", str(registry), "--runtime-root", str(runtime)]
    endpoint_list = json.loads(_run(core_python, [*route, "chat-endpoint", "list", "--format", "json"], workspace).stdout)
    assert endpoint_list["ok"] and endpoint_list["endpoints"] == []
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    options = ["--port", str(port), "--no-open", "--goal-id", GOAL, "--scan-path", str(workspace)]
    for option in ("--codex-bin", "--claude-bin", "--kiro-cli-bin", "--lark-cli-bin"):
        options.extend([option, str(tmp_path / "unconfigured-host")])
    history_query = urlencode({"goal_id": GOAL, "agent_id": AGENT})
    detail_query = urlencode({"goal_id": GOAL, "todo_id": todo_id})
    native_status_options = ["--host", "127.0.0.1", "--port", str(port), "--limit", "80"]
    local_status = [*route, "serve-status", *native_status_options]
    desktop_runtime = tmp_path / "desktop-runtime"
    global_status = ["--runtime-root", str(desktop_runtime), "serve-status", "--global-registry", *native_status_options]
    for argv, expected_registry, expected_runtime, goal_count in (
        (local_status, registry, runtime, 1),
        (global_status, global_registry_path(desktop_runtime), desktop_runtime, 0),
    ):
        with _running_workspace(
            core_python, workspace, argv, tmp_path / "serve-status.log", port, ready_path="/?readiness=1",
        ) as identity:
            assert identity == combined
            status = json.loads(_read(port, "/status.json"))
            assert Path(status["registry"]).resolve() == expected_registry.resolve()
            assert Path(status["runtime_root"]).resolve() == expected_runtime.resolve()
            assert status["goal_count"] == goal_count

    deprecated_dashboard = json.loads(
        _run(core_python, [*route, "dashboard", "--format", "json"], workspace, expected=1).stdout
    )
    assert deprecated_dashboard["deprecated"] is True
    assert deprecated_dashboard["workbench_cli_available"] is False
    recommended_tokens = shlex.split(deprecated_dashboard["recommended_command"])
    if os.name == "nt" and recommended_tokens[:1] == ["&"]:
        recommended_tokens = recommended_tokens[1:]
    assert Path(recommended_tokens[0]).resolve() == Path(core_python).resolve()
    assert recommended_tokens[1:4] == ["-I", "-m", "loopx.entrypoint"]
    assert [recommended_tokens[4], recommended_tokens[6], *recommended_tokens[8:]] == [
        "--registry",
        "--runtime-root",
        "chat",
    ]
    assert Path(recommended_tokens[5]).resolve() == registry.resolve()
    assert Path(recommended_tokens[7]).resolve() == runtime.resolve()

    observed = []
    for command in ("dashboard", "chat"):
        log = tmp_path / f"{command}.log"
        argv = [*route, command, *(["--legacy"] if command == "dashboard" else []), *options]
        if command == "chat":
            argv.append("--no-private-reactions")
        with _running_workspace(core_python, workspace, argv, log, port) as identity:
            assert identity == combined
            html = _read(port, "/chat/")
            script = re.search(rb'src="(/chat/assets/[^"]+\.js)"', html)
            assert script and _read(port, script[1].decode())
            task_view = json.loads(_read(port, f"/api/chat/todo/detail?{detail_query}"))
            assert task_view["todo_id"] == todo_id and task_view["status"] == "done"
            completed_view = json.loads(_read(port, f"/api/chat/completed-todos?{history_query}"))
            assert [(item["todo_id"], item["done"]) for item in completed_view["items"]] == [(todo_id, True)]
            assert completed_view["items"][0]["evidence"] == (
                "LoopX Turn validated completion: Produced squared integers zero through seven."
            )
            assert "benchmark_toolkit.trajectory_assessment_store" not in log.read_text(encoding="utf-8")
            if not installed["has_analysis"]:
                response = json.loads(_read(port, f"/api/chat/research-analysis?goal_id={GOAL}", status=503))
                assert response["error_code"] == "research_analysis_unavailable"
            observed.append((task_view, completed_view))
            if command == "dashboard":
                assert "Reusing existing LoopX Chat service" in _run(core_python, argv, workspace).stdout
                module = Path(installed["module"])
                original = module.read_bytes()
                try:
                    module.write_bytes(original + b"\n# Disposable service revision check.\n")
                    stale = _run(core_python, argv, workspace, expected=1)
                    assert "different installed runtime" in stale.stdout
                finally:
                    module.write_bytes(original)
    assert observed[0] == observed[1]

    subprocess.run(["uv", "pip", "uninstall", "--python", core_python, "loopx-workspace"],
                   check=True, timeout=45)
    assert registry_goals() == [GOAL]
    assert manager_view("agents") == agents
    for view in workspace_views:
        assert manager_view(view, expected=1)["error"] == "workspace_unavailable"

    assert _python_json(core_python, workspace, "import json; " + _RUNTIME_IDENTITY) == before
    assert "loopx chat" not in _run(core_python, ["--help"], workspace).stdout
    _run(core_python, ["dashboard"], workspace, expected=2)
    absent = _run(core_python, ["serve-status"], workspace, expected=2)
    assert "install the matching loopx-workspace wheel" in absent.stderr
    replay = json.loads(_run(core_python, [*arguments, "--resume-turn-key", turn_key], workspace).stdout)
    assert not any(replay["effects"][name] for name in ("host_invoked", "state_written", "quota_spent"))
    assert _assert_committed(core_python, workspace, runtime, replay) == turn_key
    assert registry.read_bytes() == registry_bytes and journal.read_bytes() == journal_bytes
