from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from loopx.control_plane.goals.activation import build_goal_activation
from loopx.hosts.zcode_goal_mode import bridge
from loopx.hosts.zcode_goal_mode.api import ZCodeGoalRequestMixin, public_zcode_goal_readback

INSTANCE_A = "ginst_" + "a" * 32
INSTANCE_B = "ginst_" + "b" * 32


@pytest.fixture
def authority(tmp_path: Path) -> tuple[Path, Path, dict]:
    project = tmp_path / "project"
    project.mkdir()
    registry = project / ".loopx" / "registry.json"
    registry.parent.mkdir()
    payload = {"schema_version": "0.2", "common_runtime_root": str(tmp_path / "runtime"), "goals": [{
        "id": "delivery", "goal_instance_id": INSTANCE_A, "status": "active", "repo": str(project),
        "coordination": {"registered_agents": ["zcode-worker"], "agent_profiles": {"zcode-worker": {"agent_type": "zcode"}}},
    }]}
    registry.write_text(json.dumps(payload), encoding="utf-8")
    return registry, project, payload


def _validate(authority, **extra):
    registry, _, _ = authority
    return bridge.validate_zcode_binding(registry_path=registry, goal_id="delivery", agent_id="zcode-worker", **extra)


def test_existing_exact_goal_and_zcode_agent_are_read_only(authority):
    registry, project, _ = authority
    before = registry.read_bytes()
    result = _validate(authority, project=project)
    assert result["goal_ref"] == {"goal_id": "delivery", "goal_instance_id": INSTANCE_A}
    assert result["agent_id"] == "zcode-worker"
    assert registry.read_bytes() == before
    assert not (registry.parent / "zcode-goal").exists()


@pytest.mark.parametrize("mutation", ["unregistered", "other_host", "invalid_instance", "stopped", "archived", "duplicate"])
def test_invalid_authority_cannot_launch_provider(authority, monkeypatch, mutation):
    registry, _, payload = authority
    goal = payload["goals"][0]
    if mutation == "unregistered":
        goal["coordination"]["registered_agents"] = []
    elif mutation == "other_host":
        goal["coordination"]["agent_profiles"]["zcode-worker"]["agent_type"] = "codex-cli"
    elif mutation == "invalid_instance":
        goal["goal_instance_id"] = 123
    elif mutation == "stopped":
        goal["activation"] = build_goal_activation(
            state="stopped",
            updated_at="2026-01-01T00:00:00Z",
            reason="fixture stop",
        )
    elif mutation == "archived":
        goal["status"] = "archived"
    else:
        payload["goals"].append(dict(goal))
    registry.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setattr(bridge, "_node_command", lambda: pytest.fail("invalid authority must fail before provider discovery"))
    with pytest.raises(ValueError):
        bridge.zcode_goal_operation(action="start", registry_path=registry, goal_id="delivery", agent_id="zcode-worker")


@pytest.mark.parametrize("profiles_as_list", [False, True])
def test_provider_eligibility_reuses_binding_rule_and_registration_fallbacks(authority, monkeypatch, profiles_as_list):
    registry, _, payload = authority
    goal = payload["goals"][0]
    profiles = {
        "zcode-looking": {"agent_type": "codex-cli"},
        "host-unset": {"scope_summary": "Advisory profile"},
        "build-worker": {"host_surface": "z-code"},
        "invalid-host": {"agent_type": 42},
        "unregistered": {"agent_type": "zcode"},
    }
    goal["coordination"] = {
        "registered_agents": ["zcode-looking", "host-unset"],
        "agent_profiles": [{"agent_id": agent_id, **profile} for agent_id, profile in profiles.items()]
        if profiles_as_list else profiles,
    }
    goal["registered_agents"] = ["build-worker", "invalid-host"]
    goal["spawn_policy"] = {"registered_agents": ["host-unset"]}
    registry.write_text(json.dumps(payload), encoding="utf-8")
    before = registry.read_bytes()
    monkeypatch.setattr(bridge, "_node_command", lambda: pytest.fail("metadata eligibility must not discover or launch a host"))
    assert bridge.zcode_goal_eligible_agent_ids(goal) == ["host-unset", "build-worker"]
    for agent_id in ("host-unset", "build-worker"):
        assert bridge.validate_zcode_binding(registry_path=registry, goal_id="delivery", agent_id=agent_id)["agent_id"] == agent_id
    for agent_id in ("zcode-looking", "invalid-host"):
        with pytest.raises(bridge.ZCodeGoalBridgeError, match="different host"):
            bridge.validate_zcode_binding(registry_path=registry, goal_id="delivery", agent_id=agent_id)
    with pytest.raises(ValueError, match="not registered"):
        bridge.validate_zcode_binding(registry_path=registry, goal_id="delivery", agent_id="unregistered")
    assert registry.read_bytes() == before


def test_pure_other_host_goal_has_no_provider_candidates(authority):
    _, _, payload = authority
    goal = payload["goals"][0]
    goal["coordination"]["agent_profiles"]["zcode-worker"]["agent_type"] = "codex-cli"
    assert bridge.zcode_goal_eligible_agent_ids(goal) == []


def test_canonical_source_observer_reuses_existing_read_and_runs_on_caller(authority, tmp_path, monkeypatch):
    import threading
    from loopx.control_plane.runtime import runtime_projection_route as routes

    registry, project, payload = authority
    source_goal = payload["goals"][0]
    source_goal["coordination"] = {"agent_profiles": {"plain-worker": {"scope_summary": "Advisory"}}}
    source_goal["registered_agents"] = ["plain-worker"]
    source_goal["spawn_policy"] = {"registered_agents": ["fallback-worker"]}
    payload["goals"].append({**source_goal, "id": "second"})
    registry.write_text(json.dumps(payload), encoding="utf-8")
    shared = {"registry_role": "global-local", "common_runtime_root": str(tmp_path / "shared-runtime"), "goals": [
        {"id": goal_id, "source_registry": str(registry), "repo": str(project),
         "coordination": {"registered_agents": ["stale-other"], "agent_profiles": {"stale-other": {"agent_type": "codex-cli"}}}}
        for goal_id in ("delivery", "second")
    ]}
    reads = []
    read_source = routes._read_source_registry_with_deadline
    def read(path, **kwargs):
        reads.append(path)
        return read_source(path, **kwargs)
    monkeypatch.setattr(routes, "_read_source_registry_with_deadline", read)
    monkeypatch.setattr(bridge, "_node_command", lambda: pytest.fail("eligibility must not probe a host"))
    kwargs = {"registry_path": tmp_path / "shared.json", "runtime_root": tmp_path / "shared-runtime", "goal_id": None, "registry": shared}
    baseline = routes._source_routes_for_registry(**kwargs)
    assert reads == [registry]
    reads.clear()
    observed = {}
    caller = threading.get_ident()
    def observe(goal_id, goal):
        assert threading.get_ident() == caller
        observed[goal_id] = bridge.zcode_goal_eligible_agent_ids(goal) if goal is not None else []
    projected = routes._source_routes_for_registry(**kwargs, source_goal_observer=observe)
    assert projected == baseline
    assert reads == [registry], "Chat eligibility must reuse the existing once-per-source read"
    assert observed == {"delivery": ["plain-worker", "fallback-worker"], "second": ["plain-worker", "fallback-worker"]}
    for agent_id in observed["delivery"]:
        assert bridge.validate_zcode_binding(registry_path=registry, goal_id="delivery", agent_id=agent_id)["agent_id"] == agent_id


@pytest.mark.parametrize("failure", ["missing", "unreadable", "timeout", "duplicate", "absent"])
def test_canonical_source_observer_never_uses_stale_projected_profiles(authority, tmp_path, monkeypatch, failure):
    from loopx.control_plane.runtime import runtime_projection_route as routes

    registry, _, payload = authority
    shared = {"registry_role": "global-local", "common_runtime_root": str(tmp_path / "shared-runtime"), "goals": [{
        "id": "delivery", "source_registry": str(registry),
        "coordination": {"registered_agents": ["projected-worker"]},
    }]}
    if failure in ("missing", "unreadable", "timeout"):
        monkeypatch.setattr(routes, "_read_source_registry_with_deadline", lambda *args, **kwargs: (None, "source_registry_" + failure))
    else:
        payload["goals"] = payload["goals"] * 2 if failure == "duplicate" else []
        registry.write_text(json.dumps(payload), encoding="utf-8")
    seen = []
    routes._source_routes_for_registry(
        registry_path=tmp_path / "shared.json", runtime_root=tmp_path / "shared-runtime", goal_id=None,
        registry=shared, source_goal_observer=lambda goal_id, goal: seen.append((goal_id, goal)),
    )
    assert seen == [("delivery", None)]


def test_actual_chat_status_projects_canonical_host_eligibility_without_extra_reads(authority, tmp_path, monkeypatch):
    import threading
    from http.server import ThreadingHTTPServer
    from urllib.request import urlopen
    from loopx.chat_server import ChatRequestHandler
    from loopx.control_plane.runtime import runtime_projection_route as routes
    from loopx.status import collect_status

    registry, project, payload = authority
    goal = payload["goals"][0]
    goal["coordination"]["agent_profiles"]["zcode-worker"]["agent_type"] = "codex-cli"
    registry.write_text(json.dumps(payload), encoding="utf-8")
    runtime = tmp_path / "runtime"
    runtime.mkdir(exist_ok=True)
    server = ThreadingHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    for key, value in {"registry_path": registry, "runtime_root_override": None, "runtime_root": runtime,
                       "scan_roots": [project], "limit": 8, "selected_goal_id": None, "verbose": False}.items():
        setattr(server, key, value)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(bridge, "_node_command", lambda: pytest.fail("Chat metadata must not discover or launch ZCode"))
    def read_candidates():
        with urlopen(f"http://127.0.0.1:{server.server_port}/status.json", timeout=30) as response:
            status = json.load(response)
        return next(row for row in status["run_history"]["goals"] if row["id"] == "delivery")["zcode_goal_eligible_agent_ids"]
    try:
        assert read_candidates() == []
        goal["registered_agents"] = ["native-worker", "host-unset"]
        goal["coordination"]["agent_profiles"].update({
            "native-worker": {"host_surface": "z-code"}, "host-unset": {"scope_summary": "Advisory"},
        })
        registry.write_text(json.dumps(payload), encoding="utf-8")
        assert read_candidates() == ["native-worker", "host-unset"]
        for agent_id in ("native-worker", "host-unset"):
            assert bridge.validate_zcode_binding(registry_path=registry, goal_id="delivery", agent_id=agent_id)["agent_id"] == agent_id
        shared = tmp_path / "shared.json"
        shared.write_text(json.dumps({"schema_version": "0.2", "registry_role": "global-local",
            "common_runtime_root": str(tmp_path / "shared-runtime"), "goals": [{
                **goal, "source_registry": str(registry), "registered_agents": ["forged-native"],
                "coordination": {"registered_agents": ["forged-native"], "agent_profiles": {"forged-native": {"agent_type": "zcode"}}},
            }]}), encoding="utf-8")
        server.registry_path = shared
        assert read_candidates() == ["native-worker", "host-unset"]
        reads = []
        original_read = routes._read_source_registry_with_deadline
        def counted(path, **kwargs):
            reads.append(path)
            return original_read(path, **kwargs)
        monkeypatch.setattr(routes, "_read_source_registry_with_deadline", counted)
        kwargs = {"registry_path": shared, "runtime_root_override": None, "limit": 8}
        baseline = collect_status(**kwargs)
        baseline_reads = list(reads)
        assert all("zcode_goal_eligible_agent_ids" not in row for row in baseline["run_history"]["goals"])
        reads.clear()
        current = collect_status(**kwargs, include_zcode_goal_eligibility=True)
        assert reads == baseline_reads, "The Chat-only projection adds zero canonical source reads"
        assert next(row for row in current["run_history"]["goals"] if row["id"] == "delivery")["zcode_goal_eligible_agent_ids"] == ["native-worker", "host-unset"]
        registry.write_text("{invalid-json", encoding="utf-8")
        assert read_candidates() == []
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
    assert not thread.is_alive()


def test_project_and_goal_instance_are_consistency_assertions(authority, tmp_path):
    with pytest.raises(ValueError, match="canonical"):
        _validate(authority, project=tmp_path)
    with pytest.raises(bridge.ZCodeGoalBridgeError, match="instance changed"):
        _validate(authority, goal_ref={"goal_id": "delivery", "goal_instance_id": INSTANCE_B})


def test_shared_projection_follows_canonical_source_registry(authority, tmp_path):
    registry, project, payload = authority
    projection = tmp_path / "shared.json"
    projection.write_text(json.dumps({"schema_version": "0.2", "registry_role": "global-local", "common_runtime_root": str(tmp_path / "shared-runtime"), "goals": [{**payload["goals"][0], "source_registry": str(registry), "repo": str(tmp_path / "wrong")}]}), encoding="utf-8")
    result = bridge.validate_zcode_binding(registry_path=projection, goal_id="delivery", agent_id="zcode-worker", project=project)
    assert result["registry"] == str(registry.resolve())
    assert result["project"] == str(project.resolve())
    assert result["runtime_root"] == payload["common_runtime_root"]


def _stub_operation(monkeypatch, *, callback=None):
    requests = []
    monkeypatch.setattr(bridge, "_node_command", lambda: "qualified-node")
    def run(command, *, project, request=None):
        requests.append((command, request))
        if request is None:
            return {"ok": True, "task_body": "Canonical thin heartbeat instructions"}
        if callback:
            callback(request)
        return {"ok": True, "available": False, "goal_id": request["goal_id"], "goal_ref": request["goal_ref"], "goal_creation_operation_id": request["goal_creation_operation_id"], "agent_id": request["agent_id"], "actions": ["bind", "status"]}
    monkeypatch.setattr(bridge, "_run_json", run)
    return requests


def test_cli_bridge_pins_interpreter_and_scopes_runtime_state(authority, monkeypatch, tmp_path):
    registry, project, _ = authority
    cli = tmp_path / "zcode.mjs"
    cli.write_text("", encoding="utf-8")
    requests = _stub_operation(monkeypatch)
    result = bridge.zcode_goal_operation(action="bind", registry_path=registry, goal_id="delivery", agent_id="zcode-worker", project=project, cli_path=str(cli))
    heartbeat_command, _ = requests[0]
    command, native_request = requests[1]
    assert heartbeat_command[:3] == [sys.executable, "-m", "loopx.cli"]
    assert "--thin" in heartbeat_command
    assert heartbeat_command[heartbeat_command.index("--runtime-profile") + 1] == "generic_cli"
    assert native_request["loopx_command"] == [sys.executable, "-m", "loopx.cli"]
    assert native_request["validation_command"] == [sys.executable, "-m", "loopx.hosts.zcode_goal_mode.bridge", "--validate-binding"]
    assert native_request["cli_command"] == ["qualified-node", str(cli.resolve()), "app-server"]
    assert native_request["cli_path"] == str(cli.resolve())
    assert Path(native_request["state_path"]).parent == tmp_path / "runtime" / "zcode-goal"
    assert native_request["task_body"] == "Canonical thin heartbeat instructions"
    assert result["goal_ref"]["goal_instance_id"] == INSTANCE_A


def test_status_does_not_generate_prompt_or_select_cli(authority, monkeypatch):
    registry, _, _ = authority
    requests = _stub_operation(monkeypatch)
    bridge.zcode_goal_operation(action="status", registry_path=registry, goal_id="delivery", agent_id="zcode-worker")
    assert len(requests) == 1
    assert "task_body" not in requests[0][1]
    assert "cli_command" not in requests[0][1]
    with pytest.raises(ValueError, match="only.*bind"):
        bridge.zcode_goal_operation(action="resume", registry_path=registry, goal_id="delivery", agent_id="zcode-worker", cli_path="another-cli")


def test_replaced_goal_after_operation_is_not_reported_as_success(authority, monkeypatch):
    registry, _, payload = authority
    def replace(request):
        payload["goals"][0]["goal_instance_id"] = INSTANCE_B
        registry.write_text(json.dumps(payload), encoding="utf-8")
    _stub_operation(monkeypatch, callback=replace)
    with pytest.raises(bridge.ZCodeGoalBridgeError, match="instance changed"):
        bridge.zcode_goal_operation(action="status", registry_path=registry, goal_id="delivery", agent_id="zcode-worker")


def test_foreign_provider_readback_is_rejected(authority, monkeypatch):
    registry, _, _ = authority
    _stub_operation(monkeypatch)
    monkeypatch.setattr(bridge, "_run_json", lambda *args, **kwargs: {"ok": True, "goal_id": "another", "goal_ref": {"goal_id": "delivery", "goal_instance_id": INSTANCE_A}, "agent_id": "zcode-worker"})
    with pytest.raises(bridge.ZCodeGoalBridgeError, match="did not match"):
        bridge.zcode_goal_operation(action="status", registry_path=registry, goal_id="delivery", agent_id="zcode-worker")


def test_internal_binding_guard_runs_on_selected_interpreter(authority):
    registry, project, payload = authority
    request = {"action": "start", "registry": str(registry), "project": str(project), "goal_id": "delivery", "agent_id": "zcode-worker", "goal_ref": {"goal_id": "delivery", "goal_instance_id": INSTANCE_A}}
    command = [sys.executable, "-X", "utf8", "-B", "-m", "loopx.hosts.zcode_goal_mode.bridge", "--validate-binding"]
    valid = subprocess.run(command, input=json.dumps(request), encoding="utf-8", capture_output=True, timeout=15)
    assert valid.returncode == 0, valid.stderr
    assert json.loads(valid.stdout)["goal_ref"] == request["goal_ref"]
    payload["goals"][0]["goal_instance_id"] = INSTANCE_B
    registry.write_text(json.dumps(payload), encoding="utf-8")
    stale = subprocess.run(command, input=json.dumps(request), encoding="utf-8", capture_output=True, timeout=15)
    assert stale.returncode == 1
    assert json.loads(stale.stdout)["error_code"] == "zcode_goal_authority_changed"


def test_cli_parser_and_forwarding(authority, monkeypatch, capsys):
    from loopx import cli
    from loopx.cli_commands import zcode_goal
    registry, project, _ = authority
    seen = []
    monkeypatch.setattr(zcode_goal, "zcode_goal_operation", lambda **kwargs: seen.append(kwargs) or {"ok": True, "actions": ["status"]})
    assert cli.main(["--registry", str(registry), "zcode-goal", "bind", "--goal-id", "delivery", "--agent-id", "zcode-worker", "--project", str(project), "--zcode-cli", "bundle.mjs", "--format", "json"]) == 0
    assert seen == [{"action": "bind", "registry_path": registry, "goal_id": "delivery", "agent_id": "zcode-worker", "project": str(project), "cli_path": "bundle.mjs", "runtime_root": None, "model_selection": None}]
    assert json.loads(capsys.readouterr().out)["ok"] is True


class Handler(ZCodeGoalRequestMixin):
    def __init__(self, registry, *, host="127.0.0.1", allowed=True, body=None):
        self.server = SimpleNamespace(registry_path=registry, runtime_root_override=None, server_address=(host, 4321))
        self.path = "/api/goals/delivery/agents/zcode-worker/zcode-goal"
        self.allowed = allowed
        self.body = body or {}
        self.sent = []
    def _require_loopback_origin(self):
        if not self.allowed:
            self._send_error("forbidden origin", status=403)
        return self.allowed
    def _read_json(self):
        return self.body
    def _send_json(self, payload, **kwargs):
        self.sent.append((payload, kwargs))
    def _send_error(self, message, **kwargs):
        self.sent.append(({"ok": False, "error": message}, kwargs))


def test_api_public_projection_keeps_same_session_evidence():
    public = public_zcode_goal_readback({"ok": True, "goal_id": "delivery", "agent_id": "zcode-worker", "goal_ref": {"goal_id": "delivery", "goal_instance_id": INSTANCE_A}, "project": "private", "state_path": "private", "binding": {"mode": "managed_cli", "connected": True, "cli_path": "private", "protocol": "zcode-ndjson-session-goal"}, "native": {"session_id": "native-session", "target_id": "native-target", "status": "paused", "running": False, "transcript": "private"}, "quota": {"should_run": False, "reason": "no slots"}, "actions": ["resume", "stop"]})
    assert public["native"]["session_id"] == "native-session"
    assert public["native"]["target_id"] == "native-target"
    assert public["binding"]["cli_path"] == "private"
    assert "transcript" not in public["native"]
    assert "project" not in public and "state_path" not in public


@pytest.mark.parametrize("case", ["remote_server", "foreign_origin", "project_injection", "missing_action", "invalid_cli", "query"])
def test_api_rejects_outside_authority_before_provider(authority, monkeypatch, case):
    from loopx.hosts.zcode_goal_mode import api
    registry, _, _ = authority
    handler = Handler(registry, host="0.0.0.0" if case == "remote_server" else "127.0.0.1", allowed=case != "foreign_origin", body={"action": "bind"})
    if case == "project_injection":
        handler.body["project"] = "elsewhere"
    if case == "missing_action":
        handler.body = {}
    if case == "invalid_cli":
        handler.body["cli_path"] = None
    if case == "query":
        handler.path += "?registry=elsewhere"
    monkeypatch.setattr(api, "zcode_goal_operation", lambda **kwargs: pytest.fail("rejected API request reached provider"))
    assert handler._dispatch_zcode_goal(handler.path.split("?")[0], apply=True)
    assert handler.sent[0][1]["status"] in {400, 403}


@pytest.mark.parametrize("injected", [
    {"project_ref": "ordinary-project-ref"},
    {"project_context": {"kind": "project_workspace", "grant": "workspace_read"}},
    {"conversation_binding_id": "ordinary-conversation-binding"},
    {"source_context": {"source_ref": "a" * 24, "sender_ref": "b" * 24, "private_human_message": True}},
])
def test_api_cannot_borrow_ordinary_project_chat_authority(authority, monkeypatch, injected):
    registry, _, _ = authority
    handler = Handler(registry, body={
        "action": "start",
        "expected_binding": {
            "goal_ref": {"goal_id": "delivery", "goal_instance_id": INSTANCE_A},
            "goal_creation_operation_id": None,
        },
        **injected,
    })
    monkeypatch.setattr(bridge, "_node_command", lambda: pytest.fail("ordinary Chat authority reached native Node discovery"))
    monkeypatch.setattr(bridge, "_run_json", lambda *args, **kwargs: pytest.fail("ordinary Chat authority reached native effects"))
    assert handler._dispatch_zcode_goal(handler.path, apply=True)
    assert handler.sent[0][1]["status"] == 400
    assert "ZCode Goal accepts" in handler.sent[0][0]["error"]


def test_api_get_and_post_share_canonical_bridge(authority, monkeypatch):
    from loopx.hosts.zcode_goal_mode import api
    registry, _, _ = authority
    seen = []
    def operation(**kwargs):
        seen.append(kwargs)
        return {"ok": True, "available": False, "goal_id": "delivery", "agent_id": "zcode-worker", "goal_ref": {"goal_id": "delivery", "goal_instance_id": INSTANCE_A}, "binding": None, "native": None, "quota": None, "actions": ["bind", "status"]}
    monkeypatch.setattr(api, "zcode_goal_operation", operation)
    get = Handler(registry)
    assert get._dispatch_zcode_goal(get.path)
    post = Handler(registry, body={"action": "bind", "cli_path": "bundle.mjs", "expected_binding": {"goal_ref": {"goal_id": "delivery", "goal_instance_id": INSTANCE_A}, "goal_creation_operation_id": None}})
    assert post._dispatch_zcode_goal(post.path, apply=True)
    assert seen[0]["action"] == "status" and seen[1]["action"] == "bind"
    assert seen[1]["cli_path"] == "bundle.mjs"
    assert all(item["registry_path"] == registry and "project" not in item for item in seen)
    assert not get._dispatch_zcode_goal("/api/chat/status")


@pytest.mark.parametrize("kind", ["missing", "desktop", "windows_shim"])
def test_cli_binding_does_not_launch_unsupported_surface(tmp_path, kind):
    path = tmp_path / ("zcode.cmd" if kind == "windows_shim" else "zcode.exe")
    if kind != "missing":
        path.write_text("", encoding="utf-8")
    if kind == "desktop":
        bundle = tmp_path / "resources/glm/zcode.cjs"
        bundle.parent.mkdir(parents=True)
        bundle.write_text("", encoding="utf-8")
    with pytest.raises(bridge.ZCodeGoalBridgeError):
        bridge._cli_command(str(path), "node")


def test_real_chat_http_route_preserves_scoped_readback(authority, monkeypatch):
    import threading
    from http.server import ThreadingHTTPServer
    from urllib.request import Request, urlopen
    from urllib.error import HTTPError
    from loopx.chat_server import ChatRequestHandler
    from loopx.hosts.zcode_goal_mode import api
    registry, _, _ = authority
    seen = []
    def operation(**kwargs):
        seen.append(kwargs)
        return {"ok": True, "available": False, "goal_id": "delivery", "agent_id": "zcode-worker", "goal_ref": {"goal_id": "delivery", "goal_instance_id": INSTANCE_A}, "binding": None, "native": None, "quota": None, "actions": ["bind", "status"]}
    monkeypatch.setattr(api, "zcode_goal_operation", operation)
    server = ThreadingHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.registry_path = registry
    server.runtime_root_override = None
    server.verbose = False
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/api/goals/delivery/agents/zcode-worker/zcode-goal"
    try:
        with urlopen(url, timeout=10) as response:
            assert json.load(response)["goal_ref"]["goal_instance_id"] == INSTANCE_A
        with urlopen(Request(url, data=json.dumps({"action": "bind", "cli_path": "bundle.mjs", "expected_binding": {"goal_ref": {"goal_id": "delivery", "goal_instance_id": INSTANCE_A}, "goal_creation_operation_id": None}}).encode(), headers={"Content-Type": "application/json"}), timeout=10) as response:
            assert json.load(response)["actions"] == ["bind", "status"]
        with pytest.raises(HTTPError) as failure:
            urlopen(Request(url, data=b'{"action":"start"}', headers={"Origin": "https://outside.example"}), timeout=10)
        assert failure.value.code == 403
        assert [entry["action"] for entry in seen] == ["status", "bind"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_real_provider_status_is_read_only_with_exact_identity(authority):
    registry, _, _ = authority
    try:
        bridge._node_command()
    except bridge.ZCodeGoalBridgeError as exc:
        pytest.skip(str(exc))
    result = bridge.zcode_goal_operation(action="status", registry_path=registry, goal_id="delivery", agent_id="zcode-worker")
    assert result["ok"] is True
    assert result["available"] is False
    assert result["binding"] is None
    assert result["goal_ref"] == {"goal_id": "delivery", "goal_instance_id": INSTANCE_A}
    assert not (Path(authority[2]["common_runtime_root"]) / "zcode-goal").exists()


@pytest.mark.parametrize("action", ["status", "pause", "stop"])
def test_same_exact_inactive_binding_can_be_read_or_cleaned(authority, monkeypatch, action):
    registry, _, payload = authority
    payload["goals"][0]["activation"] = build_goal_activation(
        state="stopped",
        updated_at="2026-01-01T00:00:00Z",
        reason="fixture stop",
    )
    registry.write_text(json.dumps(payload), encoding="utf-8")
    requests = _stub_operation(monkeypatch)
    result = bridge.zcode_goal_operation(action=action, registry_path=registry, goal_id="delivery", agent_id="zcode-worker")
    assert result["goal_ref"]["goal_instance_id"] == INSTANCE_A
    assert requests[0][1]["action"] == action
    with pytest.raises(bridge.ZCodeGoalBridgeError, match="no longer active"):
        _validate(authority)


@pytest.mark.parametrize("action", ["bind", "start", "resume"])
def test_inactive_binding_cannot_admit_execution(authority, monkeypatch, action):
    registry, _, payload = authority
    payload["goals"][0]["activation"] = build_goal_activation(
        state="stopped",
        updated_at="2026-01-01T00:00:00Z",
        reason="fixture stop",
    )
    registry.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setattr(bridge, "_node_command", lambda: pytest.fail("inactive Goal reached provider"))
    with pytest.raises(bridge.ZCodeGoalBridgeError, match="no longer active"):
        bridge.zcode_goal_operation(action=action, registry_path=registry, goal_id="delivery", agent_id="zcode-worker")


def test_inactive_cleanup_still_rejects_changed_instance_or_unregistered_agent(authority, monkeypatch):
    registry, _, payload = authority
    payload["goals"][0]["activation"] = build_goal_activation(
        state="stopped",
        updated_at="2026-01-01T00:00:00Z",
        reason="fixture stop",
    )
    registry.write_text(json.dumps(payload), encoding="utf-8")
    def replace(request):
        payload["goals"][0]["goal_instance_id"] = INSTANCE_B
        registry.write_text(json.dumps(payload), encoding="utf-8")
    _stub_operation(monkeypatch, callback=replace)
    with pytest.raises(bridge.ZCodeGoalBridgeError, match="instance changed"):
        bridge.zcode_goal_operation(action="pause", registry_path=registry, goal_id="delivery", agent_id="zcode-worker")
    payload["goals"][0]["coordination"]["registered_agents"] = []
    registry.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="Register"):
        bridge.zcode_goal_operation(action="stop", registry_path=registry, goal_id="delivery", agent_id="zcode-worker")



def test_legacy_goal_retains_existing_alias_and_creation_witness(authority, monkeypatch):
    registry, _, payload = authority
    payload.pop("profile_id", None)
    del payload["goals"][0]["goal_instance_id"]
    payload["goals"][0]["creation_operation_id"] = "goal-create:first"
    registry.write_text(json.dumps(payload), encoding="utf-8")
    binding = _validate(authority)
    assert binding["goal_ref"] == {"goal_id": "delivery"}
    assert binding["identity_scope"] == "legacy_goal_alias"
    assert binding["goal_creation_operation_id"] == "goal-create:first"
    assert "goal_instance_id" not in json.loads(registry.read_text(encoding="utf-8"))["goals"][0]
    requests = _stub_operation(monkeypatch)
    bridge.zcode_goal_operation(action="status", registry_path=registry, goal_id="delivery", agent_id="zcode-worker")
    assert requests[0][1]["goal_creation_operation_id"] == "goal-create:first"
    with pytest.raises(bridge.ZCodeGoalBridgeError, match="creation witness changed"):
        _validate(authority, goal_ref={"goal_id": "delivery"}, goal_creation_operation_id="goal-create:other")


def test_legacy_recreated_alias_cannot_return_old_binding_success(authority, monkeypatch):
    registry, _, payload = authority
    payload.pop("profile_id", None)
    del payload["goals"][0]["goal_instance_id"]
    payload["goals"][0]["creation_operation_id"] = "goal-create:first"
    registry.write_text(json.dumps(payload), encoding="utf-8")
    def replace(request):
        payload["goals"][0]["creation_operation_id"] = "goal-create:second"
        registry.write_text(json.dumps(payload), encoding="utf-8")
    _stub_operation(monkeypatch, callback=replace)
    with pytest.raises(bridge.ZCodeGoalBridgeError, match="creation witness changed"):
        bridge.zcode_goal_operation(action="status", registry_path=registry, goal_id="delivery", agent_id="zcode-worker")



def test_registered_actor_needs_no_advisory_host_field(authority):
    registry, _, payload = authority
    payload["goals"][0]["coordination"]["agent_profiles"] = {}
    registry.write_text(json.dumps(payload), encoding="utf-8")
    assert _validate(authority)["agent_id"] == "zcode-worker"


def test_lifecycle_only_source_profile_stays_outside_business_runtime(authority, monkeypatch):
    registry, _, payload = authority
    payload["profile_id"] = "source_session_v1"
    registry.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setattr(bridge, "_node_command", lambda: pytest.fail("lifecycle-only profile reached runtime"))
    with pytest.raises(ValueError, match="lifecycle-only"):
        bridge.zcode_goal_operation(action="bind", registry_path=registry, goal_id="delivery", agent_id="zcode-worker")


@pytest.mark.parametrize("selection", [None, {}, {"providerId": "local", "modelId": "m", "apiKey": "secret"}, {"providerId": "local", "modelId": "m", "options": {"unknown": "x"}}])
def test_model_selection_validates_transport_without_credentials(authority, monkeypatch, selection):
    registry, _, _ = authority
    monkeypatch.setattr(bridge, "_node_command", lambda: pytest.fail("invalid selection reached runtime"))
    with pytest.raises(ValueError):
        bridge.zcode_goal_operation(action="select_model", registry_path=registry, goal_id="delivery", agent_id="zcode-worker", model_selection=selection)


def test_model_selection_forwards_existing_model_only(authority, monkeypatch):
    registry, _, _ = authority
    requests = _stub_operation(monkeypatch)
    selection = {"providerId": "local", "modelId": "synthetic", "options": {"reasoningLevel": "low"}}
    bridge.zcode_goal_operation(action="select_model", registry_path=registry, goal_id="delivery", agent_id="zcode-worker", model_selection=selection)
    assert requests[0][1]["model_selection"] == selection
    assert "task_body" not in requests[0][1]
    with pytest.raises(ValueError, match="only.*select_model"):
        bridge.zcode_goal_operation(action="start", registry_path=registry, goal_id="delivery", agent_id="zcode-worker", model_selection=selection)



def test_internal_guard_requires_known_action_and_validates_inactive_cleanup(authority):
    registry, project, payload = authority
    payload["goals"][0]["activation"] = build_goal_activation(
        state="stopped",
        updated_at="2026-01-01T00:00:00Z",
        reason="fixture stop",
    )
    registry.write_text(json.dumps(payload), encoding="utf-8")
    request = {"registry": str(registry), "project": str(project), "goal_id": "delivery", "agent_id": "zcode-worker", "goal_ref": {"goal_id": "delivery", "goal_instance_id": INSTANCE_A}}
    command = [sys.executable, "-X", "utf8", "-B", "-m", "loopx.hosts.zcode_goal_mode.bridge", "--validate-binding"]
    def invoke(action):
        body = dict(request)
        if action is not None:
            body["action"] = action
        result = subprocess.run(command, input=json.dumps(body), encoding="utf-8", capture_output=True, timeout=15)
        return result.returncode, json.loads(result.stdout)
    for action in (None, "unknown", "bind", "start", "resume", "select_model"):
        code, result = invoke(action)
        assert code == 1 and result["ok"] is False
    for action in ("status", "pause", "stop"):
        code, result = invoke(action)
        assert code == 0 and result["goal_ref"] == request["goal_ref"]
    payload["goals"][0]["goal_instance_id"] = INSTANCE_B
    registry.write_text(json.dumps(payload), encoding="utf-8")
    code, result = invoke("stop")
    assert code == 1 and result["error_code"] == "zcode_goal_authority_changed"


def test_cli_select_model_maps_alias_and_preserves_selection(authority, monkeypatch, capsys):
    from loopx import cli
    from loopx.cli_commands import zcode_goal
    registry, _, _ = authority
    seen = []
    monkeypatch.setattr(zcode_goal, "zcode_goal_operation", lambda **kwargs: seen.append(kwargs) or {"ok": True})
    assert cli.main(["--registry", str(registry), "--format", "json", "zcode-goal", "select-model", "--goal-id", "delivery", "--agent-id", "zcode-worker", "--provider-id", "local", "--model-id", "synthetic", "--reasoning-level", "disabled"]) == 0
    assert seen[0]["action"] == "select_model"
    assert seen[0]["model_selection"] == {"providerId": "local", "modelId": "synthetic", "options": {"reasoningLevel": "disabled"}}
    assert json.loads(capsys.readouterr().out)["ok"] is True



@pytest.mark.parametrize("identity", ["exact", "legacy_creation"])
def test_stale_expected_binding_rejects_before_any_provider_effect(authority, monkeypatch, identity):
    registry, _, payload = authority
    expected = {"goal_ref": {"goal_id": "delivery", "goal_instance_id": INSTANCE_A}, "goal_creation_operation_id": None}
    if identity == "exact":
        payload["goals"][0]["goal_instance_id"] = INSTANCE_B
    else:
        del payload["goals"][0]["goal_instance_id"]
        payload["goals"][0]["creation_operation_id"] = "goal-create:new"
        expected = {"goal_ref": {"goal_id": "delivery"}, "goal_creation_operation_id": "goal-create:old"}
    registry.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setattr(bridge, "_node_command", lambda: pytest.fail("stale expectation reached Node discovery"))
    monkeypatch.setattr(bridge, "_run_json", lambda *args, **kwargs: pytest.fail("stale expectation reached provider effect"))
    with pytest.raises(bridge.ZCodeGoalBridgeError) as failure:
        bridge.zcode_goal_operation(action="start", registry_path=registry, goal_id="delivery", agent_id="zcode-worker", expected_binding=expected)
    assert failure.value.status == 409


def test_api_mutations_require_readback_expectation(authority, monkeypatch):
    from loopx.hosts.zcode_goal_mode import api
    registry, _, _ = authority
    handler = Handler(registry, body={"action": "start"})
    monkeypatch.setattr(api, "zcode_goal_operation", lambda **kwargs: pytest.fail("missing expectation reached provider"))
    assert handler._dispatch_zcode_goal(handler.path, apply=True)
    assert handler.sent[0][1]["status"] == 400


def test_api_creation_replacement_is_conflict_before_provider(authority, monkeypatch):
    registry, _, payload = authority
    del payload["goals"][0]["goal_instance_id"]
    payload["goals"][0]["creation_operation_id"] = "goal-create:new"
    registry.write_text(json.dumps(payload), encoding="utf-8")
    handler = Handler(registry, body={"action": "start", "expected_binding": {"goal_ref": {"goal_id": "delivery"}, "goal_creation_operation_id": "goal-create:old"}})
    monkeypatch.setattr(bridge, "_node_command", lambda: pytest.fail("old panel reached Node"))
    assert handler._dispatch_zcode_goal(handler.path, apply=True)
    assert handler.sent[0][1]["status"] == 409


@pytest.mark.parametrize("expected", [{}, {"goal_ref": {}}, {"goal_ref": {"goal_id": "delivery", "other": "x"}, "goal_creation_operation_id": None}, {"goal_ref": {"goal_id": "delivery"}, "goal_creation_operation_id": True}])
def test_expected_binding_has_one_exact_transport_shape(authority, monkeypatch, expected):
    registry, _, _ = authority
    monkeypatch.setattr(bridge, "_node_command", lambda: pytest.fail("malformed expectation reached provider"))
    with pytest.raises(ValueError):
        bridge.zcode_goal_operation(action="bind", registry_path=registry, goal_id="delivery", agent_id="zcode-worker", expected_binding=expected)



def test_provider_must_echo_creation_witness_even_when_null(authority, monkeypatch):
    registry, _, _ = authority
    _stub_operation(monkeypatch)
    monkeypatch.setattr(bridge, "_run_json", lambda *args, **kwargs: {"ok": True, "goal_id": "delivery", "goal_ref": {"goal_id": "delivery", "goal_instance_id": INSTANCE_A}, "agent_id": "zcode-worker"})
    with pytest.raises(bridge.ZCodeGoalBridgeError, match="did not match"):
        bridge.zcode_goal_operation(action="status", registry_path=registry, goal_id="delivery", agent_id="zcode-worker")


def test_bind_start_and_resume_carry_the_current_goal_basis(authority, monkeypatch, tmp_path):
    registry, project, payload = authority
    payload["goals"][0]["authority_sources"] = [
        {"id": "src-b", "revision": 2}, {"source_id": "src-a", "revision": "r7"}, {"id": "src-c"}, "not-a-source"]
    registry.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setattr(bridge, "inspect_goal_acceptance", lambda **kwargs: pytest.fail("an unpromoted Goal has no acceptance owner to read"))
    requests = _stub_operation(monkeypatch)
    cli = tmp_path / "zcode.mjs"
    cli.write_text("", encoding="utf-8")
    bridge.zcode_goal_operation(action="bind", registry_path=registry, goal_id="delivery", agent_id="zcode-worker", project=project, cli_path=str(cli))
    bridge.zcode_goal_operation(action="start", registry_path=registry, goal_id="delivery", agent_id="zcode-worker")
    bridge.zcode_goal_operation(action="resume", registry_path=registry, goal_id="delivery", agent_id="zcode-worker")
    expected = {"acceptance": None, "authority_sources": [
        {"id": "src-a", "revision": "r7"}, {"id": "src-b", "revision": 2}, {"id": "src-c", "revision": None}]}
    native = [request for _, request in requests if request is not None]
    assert [request["action"] for request in native] == ["bind", "start", "resume"]
    assert all(request["goal_basis"] == expected for request in native)
    assert "task_body" not in native[2], "resume re-reads the basis, not a whole prompt"


def test_promoted_acceptance_revision_is_part_of_the_basis(authority, monkeypatch):
    registry, _, _ = authority
    seen = []
    monkeypatch.setattr(bridge, "local_authority_is_promoted", lambda **kwargs: True)
    monkeypatch.setattr(bridge, "inspect_goal_acceptance", lambda **kwargs: seen.append(kwargs) or {
        "ok": True, "status": "loaded", "revision": 5, "contract_digest": "c" * 64, "provider_revision": "p9"})
    requests = _stub_operation(monkeypatch)
    bridge.zcode_goal_operation(action="resume", registry_path=registry, goal_id="delivery", agent_id="zcode-worker")
    assert seen[0]["goal_id"] == "delivery" and "agent_id" not in seen[0]
    _, native = requests[0]
    assert native["goal_basis"] == {"acceptance": {"revision": 5, "contract_digest": "c" * 64}, "authority_sources": []}


def test_unreadable_acceptance_basis_fails_closed_before_the_provider(authority, monkeypatch):
    registry, _, _ = authority
    monkeypatch.setattr(bridge, "local_authority_is_promoted", lambda **kwargs: True)
    monkeypatch.setattr(bridge, "inspect_goal_acceptance", lambda **kwargs: (_ for _ in ()).throw(ValueError("authority unavailable")))
    requests = _stub_operation(monkeypatch)
    with pytest.raises(bridge.ZCodeGoalBridgeError, match="acceptance basis is unavailable") as failure:
        bridge.zcode_goal_operation(action="resume", registry_path=registry, goal_id="delivery", agent_id="zcode-worker")
    assert failure.value.code == "zcode_goal_basis_unavailable" and failure.value.status == 503
    assert requests == [], "no provider effect is issued under an unknown basis"


def test_status_pause_and_stop_do_not_read_the_basis(authority, monkeypatch):
    registry, _, _ = authority
    monkeypatch.setattr(bridge, "local_authority_is_promoted", lambda **kwargs: pytest.fail("read-only and stop operations need no basis"))
    requests = _stub_operation(monkeypatch)
    for action in ("status", "pause", "stop"):
        bridge.zcode_goal_operation(action=action, registry_path=registry, goal_id="delivery", agent_id="zcode-worker")
    assert all("goal_basis" not in request for _, request in requests)


# A stateful NDJSON stand-in for the external ZCode host. It persists its one session in the
# isolated ZCODE_STORAGE_DIR so a rebuilt broker restores the same paused target. Nothing else in
# the path below is simulated: the Python bridge, the TS broker, binding validation, quota admission,
# the heartbeat task and the file-backed acceptance owner are the real ones.
_NATIVE_HOST_STUB = r"""
const fs = require("node:fs"); const path = require("node:path"); const readline = require("node:readline");
if (process.argv[2] !== "app-server") process.exit(2);
const file = path.join(process.env.ZCODE_STORAGE_DIR, "fixture-state.json");
let s = {target: null, revision: 0, running: false, selectedModel: {providerId: "synthetic", modelId: "synthetic"}};
try { s = JSON.parse(fs.readFileSync(file, "utf8")); } catch {}
const save = () => fs.writeFileSync(file, JSON.stringify(s));
const snapshot = () => ({protocol: {name: "ZCode Protocol", version: 1}, session: {sessionId: "sess_fixture"},
  settings: {model: {current: s.selectedModel, available: [{ref: {providerId: "synthetic", modelId: "synthetic"}, label: "Synthetic",
    reasoning: {levels: [{value: "disabled", label: "disabled"}], defaultLevel: "disabled"}}]}},
  projection: {sessionId: "sess_fixture", status: s.running ? "running" : "idle",
    target: s.target && {sessionId: "sess_fixture", targetId: s.target.id, objective: s.target.objective, status: s.target.status}},
  runtime: {stateRevision: s.revision}});
const send = value => process.stdout.write(JSON.stringify(value) + "\n");
readline.createInterface({input: process.stdin}).on("line", line => {
  const r = JSON.parse(line);
  if (r.result !== undefined || r.error !== undefined) return;
  if (r.method === "runtime/capabilities") return send({id: r.id, result: {independentPlanState: true}});
  if (["session/create", "session/resume", "session/read"].includes(r.method)) return send({id: r.id, result: snapshot()});
  if (r.method !== "session/goal") return send({id: r.id, error: {code: -32601, message: "unsupported"}});
  if (r.params.expectedRevision !== s.revision) return send({id: r.id, error: {code: -32009, message: "CAS rejected"}});
  const a = r.params.action;
  if (a === "set") { s.target = {id: "goal-" + (s.revision + 1), objective: r.params.objective.trim(), status: "active"}; s.running = true; }
  if (a === "resume") { s.target.status = "active"; s.running = true; }
  if (a === "pause") { if (s.target) s.target.status = "paused"; s.running = false; }
  if (a === "clear") { s.target = null; s.running = false; }
  s.revision++; save();
  send({id: r.id, result: {response: "", snapshot: snapshot(), startedTurn: a === "set" || a === "resume"}});
});
"""


def _acceptance_document(objective: str) -> dict:
    return {"scope": {"kind": "all_advancement"}, "objective": objective, "non_goals": [], "bindings": [],
            "criteria": [{"id": "proof", "description": "The independent check passes", "validation_argv": ["true"],
                          "validation_timeout_seconds": 5, "validation_files": []}]}


@pytest.fixture
def promoted_native_goal(authority, tmp_path, monkeypatch):
    """A quota-admitted Goal whose acceptance contract lives in a real promoted file authority."""
    import hashlib
    monkeypatch.syspath_prepend(str(Path(__file__).parent / "control_plane"))
    from canonical_authority_fixture import initialize_canonical_authority
    from loopx.control_plane.coordination.local_authority_shadow_projection import canonical_bytes
    from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection

    registry, project, payload = authority
    state_file = project / "state.md"
    state_file.write_text("# Goal\n\n## Current State\n\n- active\n", encoding="utf-8")
    payload["goals"][0].update({
        "state_file": str(state_file), "domain": "delivery", "adapter": {"kind": "generic_project_goal_v0", "status": "connected"},
        "quota": {"compute": 1.0, "window_hours": 24, "slot_minutes": 1, "allowed_slots": 10},
    })
    registry.write_text(json.dumps(payload), encoding="utf-8")
    projection = build_todo_runtime_shadow_projection(goal_id="delivery", todos=[])
    document = _acceptance_document("Original objective")
    projection["goal_acceptance"] = {"schema_version": "loopx_goal_acceptance_v0", "enabled": True, "revision": 1, "bindings": [],
                                     "digest": hashlib.sha256(canonical_bytes(document)).hexdigest(), "document": document, "verification": None}
    runtime_root = Path(payload["common_runtime_root"])
    initialize_canonical_authority(runtime_root, "delivery", projection, state_path=state_file, provider="file")
    stub = tmp_path / "zcode-stub.cjs"
    stub.write_text(_NATIVE_HOST_STUB, encoding="utf-8")
    journal_dir = runtime_root / "zcode-goal"
    yield registry, project, stub, journal_dir
    for endpoint in journal_dir.glob("*.endpoint"):
        _terminate_broker(endpoint)


def _terminate_broker(endpoint: Path) -> None:
    import os
    import signal
    try:
        pid = json.loads(endpoint.read_text(encoding="utf-8"))["pid"]
    except (OSError, ValueError, KeyError):
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    import time
    for _ in range(100):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.1)


def _revise_acceptance(registry: Path, objective: str) -> dict:
    from loopx.control_plane.goals.acceptance import configure_goal_acceptance, inspect_goal_acceptance
    before = inspect_goal_acceptance(registry_path=registry, goal_id="delivery")
    applied = configure_goal_acceptance(registry_path=registry, goal_id="delivery", expected_provider_revision=str(before["provider_revision"]),
                                        document=_acceptance_document(objective), operation_id=f"revise-{objective}", execute=True)
    assert applied["status"] == "applied"
    return bridge._goal_basis(bridge.validate_zcode_binding(registry_path=registry, goal_id="delivery", agent_id="zcode-worker"))


@pytest.mark.parametrize("context_mode", ["on", "off"])
@pytest.mark.parametrize("condition", ["ready", "user_gate", "zero_quota"])
def test_native_admission_matches_core_with_model_context_enabled(
    promoted_native_goal, monkeypatch, context_mode, condition,
):
    import os
    from loopx.todos import add_goal_todo

    registry, project, stub, _ = promoted_native_goal
    monkeypatch.setenv("LOOPX_CONTEXT_DELIVERY", context_mode)
    if condition == "user_gate":
        add_goal_todo(registry_path=registry, goal_id="delivery", role="user",
            text="Confirm the original export destination", task_class="user_gate",
            blocks_agent="zcode-worker")
    elif condition == "zero_quota":
        data = json.loads(registry.read_text(encoding="utf-8"))
        data["goals"][0]["quota"]["allowed_slots"] = 0
        registry.write_text(json.dumps(data), encoding="utf-8")
    source = registry.read_bytes()
    state = (project / "state.md").read_bytes()
    direct = subprocess.run([sys.executable, "-m", "loopx.cli", "--registry", str(registry),
        "--format", "json", "quota", "should-run", "--goal-id", "delivery",
        "--agent-id", "zcode-worker", "--runtime-profile", "generic_cli",
        "--available-capability", "shell", "--available-capability", "filesystem_write"],
        capture_output=True, text=True, check=True,
        env={**os.environ, "LOOPX_CONTEXT_DELIVERY": "off"})
    expected = json.loads(direct.stdout)
    assert expected["should_run"] is (condition == "ready"), expected
    bound = bridge.zcode_goal_operation(action="bind", registry_path=registry,
        goal_id="delivery", agent_id="zcode-worker", project=project, cli_path=str(stub))
    assert bound["ok"] is True
    observed = bridge.zcode_goal_operation(action="start", registry_path=registry,
        goal_id="delivery", agent_id="zcode-worker")
    assert observed["quota"]["should_run"] == expected["should_run"], observed
    assert observed["quota"]["reason"] == expected["reason"], observed
    assert observed["native"]["running"] is (condition == "ready"), observed
    if condition != "ready":
        assert observed["native"]["target_id"] is None
    else:
        assert bridge.zcode_goal_operation(action="stop", registry_path=registry,
            goal_id="delivery", agent_id="zcode-worker")["ok"] is True
    assert os.environ["LOOPX_CONTEXT_DELIVERY"] == context_mode
    assert registry.read_bytes() == source
    assert (project / "state.md").read_bytes() == state


def test_journal_without_recorded_basis_refuses_resume_until_stop_start_records_it(promoted_native_goal):
    registry, project, stub, journal_dir = promoted_native_goal

    def operate(action, **extra):
        return bridge.zcode_goal_operation(action=action, registry_path=registry, goal_id="delivery", agent_id="zcode-worker", **extra)

    assert operate("bind", project=project, cli_path=str(stub))["ok"] is True
    started = operate("start")
    assert started["ok"] is True and started["native"]["running"] is True
    (journal,) = journal_dir.glob("*.json")
    recorded = json.loads(journal.read_text(encoding="utf-8"))
    assert recorded["goal_basis"]["acceptance"]["revision"] == 1
    assert operate("pause")["native"]["status"] == "paused"
    # The previous provider release journaled the same session and target without any basis.
    # Rebuild the broker on that journal exactly as an upgraded install would recover it.
    _terminate_broker(journal.with_name(journal.name + ".endpoint"))
    legacy = {key: value for key, value in recorded.items() if key != "goal_basis"}
    legacy_bytes = (json.dumps(legacy, indent=1, ensure_ascii=False) + "\n").encode("utf-8")
    journal.write_bytes(legacy_bytes)
    current = _revise_acceptance(registry, "Revised objective")
    assert current["acceptance"]["revision"] == 2

    refused = operate("resume")
    assert refused["ok"] is False
    assert refused["reason"] == "goal_basis_unavailable", "an unrecorded basis is never compared as if it were the current one"
    assert refused["native"]["target_id"] == recorded["target_id"]
    assert refused["native"]["status"] == "paused" and refused["native"]["running"] is False
    assert journal.read_bytes() == legacy_bytes, "recovery and a refused resume rewrite nothing"
    status = operate("status")
    assert status["ok"] is True and status["native"]["status"] == "paused"
    assert status["actions"] == ["status", "select_model", "stop", "resume"]
    assert operate("pause")["reason"] == "user_paused"
    stopped = operate("stop")
    assert stopped["ok"] is True and stopped["native"]["target_id"] is None
    assert "goal_basis" not in json.loads(journal.read_text(encoding="utf-8"))

    restarted = operate("start")
    assert restarted["ok"] is True and restarted["native"]["running"] is True
    assert json.loads(journal.read_text(encoding="utf-8"))["goal_basis"] == current
    assert operate("pause")["native"]["status"] == "paused"
    resumed = operate("resume")
    assert resumed["ok"] is True and resumed["native"]["running"] is True
    assert resumed["native"]["target_id"] == restarted["native"]["target_id"]
    assert operate("pause")["native"]["status"] == "paused"
    assert _revise_acceptance(registry, "Revised again")["acceptance"]["revision"] == 3
    changed = operate("resume")
    assert changed["ok"] is False and changed["reason"] == "goal_basis_changed"
    assert changed["native"]["status"] == "paused"
    assert json.loads(journal.read_text(encoding="utf-8"))["goal_basis"] == current, "the recorded basis never follows new intent"
    assert operate("stop")["ok"] is True
