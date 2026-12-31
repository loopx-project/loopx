"""End-to-end tests for OAR Phase 4 PR 1:
- All 16 OAR built-in runtimes exposed via ``loopx turn --host oar --oar-runtime ...``
- Dynamic OAR Chat endpoint discovery & unified ``OarChatAdapter``
- Cross-platform Windows Job Object / POSIX process-group containment on ``OarSessionClient``
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import threading
import time
from typing import Any

import pytest

from loopx.chat.endpoint_catalog import (
    OAR_CHAT_ADAPTER_KIND,
    OAR_CHAT_RUNTIME_SPECS,
    builtin_chat_endpoints,
    oar_chat_endpoints,
)
from loopx.chat.oar_chat_adapter import OarChatAdapter
from loopx.chat.agent import CodexChatAgentError
from loopx.cli_commands.turn_registration import (
    PLANNED_TURN_HOST_CHOICES,
    RUN_ONCE_TURN_HOST_CHOICES,
    register_turn_commands,
    turn_cli_execution_mode,
)
from loopx.control_plane.goals.first_party_host_admission import (
    FirstPartyHostRuntimeRejected,
)
from loopx.control_plane.turn_driver.host_failure import BuiltInHostError
from loopx.control_plane.turn_driver.oar_turn_host import (
    OAR_TURN_RUNTIME_CHOICES,
    normalize_oar_turn_runtime_id,
    run_oar_turn_host,
)
from loopx.hosts.oar_client import (
    OarSessionClient,
    _OarDaemonContainment,
    collect_oar_runtime_readiness,
)
from tests.test_loopx_turn_codex_cli import _request
from tests.test_dsh_goal_mode import _signed_request
from tests.control_plane.test_turn_host_decision_capture import (
    complete_host_request as complete_host_request,
)


def _scripted_client(tmp_path: Path) -> OarSessionClient:
    return OarSessionClient(
        runtime_dir=tmp_path / "oar-host",
        idle_ms=30_000,
        allow_scripted_runtime=True,
    )


def test_turn_cli_registers_oar_host_and_preserves_claude_code_mode_gate() -> None:
    assert "oar" in PLANNED_TURN_HOST_CHOICES
    assert "oar" in RUN_ONCE_TURN_HOST_CHOICES
    assert turn_cli_execution_mode("oar", None) == "isolated-headless"
    assert turn_cli_execution_mode("codex-cli", None) == "interactive-visible"

    with pytest.raises(ValueError, match="interactive-visible"):
        turn_cli_execution_mode("claude-code", "isolated-headless")

    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    register_turn_commands(sub, lambda p: p.add_argument("--format", default="json"))

    planned = parser.parse_args(
        [
            "turn",
            "plan",
            "--goal-id",
            "g-1",
            "--agent-id",
            "a-1",
            "--host",
            "oar",
            "--oar-runtime",
            "kimi",
            "--oar-model",
            "kimi-k2.5",
            "--oar-reasoning-effort",
            "high",
        ]
    )
    assert planned.host == "oar"
    assert planned.oar_runtime == "kimi"
    assert planned.oar_model == "kimi-k2.5"
    assert planned.oar_reasoning_effort == "high"

    run_once = parser.parse_args(
        [
            "turn",
            "run-once",
            "--goal-id",
            "g-1",
            "--agent-id",
            "a-1",
            "--project",
            "/tmp/project",
            "--host",
            "oar",
            "--oar-runtime",
            "opencode",
            "--oar-sandbox",
            "read-only",
            "--oar-executable",
            "/usr/local/bin/opencode",
        ]
    )
    assert run_once.host == "oar"
    assert run_once.oar_runtime == "opencode"
    assert run_once.oar_sandbox == "read-only"
    assert run_once.oar_executable == "/usr/local/bin/opencode"

    default_run_once = parser.parse_args(
        [
            "turn",
            "run-once",
            "--goal-id",
            "g-1",
            "--agent-id",
            "a-1",
            "--project",
            "/tmp/project",
            "--host",
            "oar",
            "--oar-runtime",
            "antigravity",
        ]
    )
    assert default_run_once.oar_sandbox == "workspace-write"

    unrestricted_run_once = parser.parse_args(
        [
            "turn",
            "run-once",
            "--goal-id",
            "g-1",
            "--agent-id",
            "a-1",
            "--project",
            "/tmp/project",
            "--host",
            "oar",
            "--oar-runtime",
            "antigravity",
            "--oar-sandbox",
            "danger-full-access",
        ]
    )
    assert unrestricted_run_once.oar_sandbox == "danger-full-access"

    assert len(OAR_TURN_RUNTIME_CHOICES) == 16
    assert normalize_oar_turn_runtime_id("agy") == "antigravity"
    assert normalize_oar_turn_runtime_id("cursor-cli") == "cursor"
    assert normalize_oar_turn_runtime_id("pi_durable") == "pi-durable"
    with pytest.raises(ValueError, match="Unsupported OAR runtime"):
        normalize_oar_turn_runtime_id("unknown-runtime-xyz")


def test_oar_host_reaches_the_real_turn_planner(complete_host_request) -> None:
    from loopx.control_plane.turn_driver.driver import build_loopx_turn_plan

    _, contract = complete_host_request
    plan = build_loopx_turn_plan(
        contract, host="oar", execution_mode="isolated-headless",
        turn_instance_id="oar-planning-fixture",
    )
    assert plan["host"]["kind"] == "oar"
    assert plan["host"]["scheduler_owner"] == "outer_controller"
    assert plan["route"]["kind"] != "contract_error"


def test_oar_turn_result_satisfies_the_core_result_contract(tmp_path: Path) -> None:
    from loopx.control_plane.turn_driver.executor import validate_loopx_turn_host_result
    request = _signed_request(todo_id="todo_oar_result")
    client = _scripted_client(tmp_path)
    try:
        result = run_oar_turn_host(
            request, runtime_id="scripted", runtime_root=tmp_path / "runtime",
            project=tmp_path, oar_client=client,
            oar_scripted_turns=[{"text": json.dumps({"result_kind": "wait", "summary": "Waiting."})}],
        )
        plan = {"transaction": {"turn_key": request["turn_key"]},
                "turn_envelope": request["turn_envelope"]}
        checked = validate_loopx_turn_host_result(plan, result)
        assert checked["ok"], checked["errors"]
    finally:
        client.shutdown()
        client.close_transport()


def test_oar_turn_rejects_unsigned_authority_before_starting(tmp_path: Path) -> None:
    class UnusedClient:
        def open_session(self, *_args, **_kwargs):
            pytest.fail("unsigned Turn authority must never open a native session")

    with pytest.raises(ValueError, match="signature"):
        run_oar_turn_host(
            _request(), runtime_id="scripted", runtime_root=tmp_path,
            project=tmp_path, oar_client=UnusedClient(),
        )


@pytest.mark.parametrize("deadline", [None, 0.125, 3.0])
def test_oar_runner_preserves_the_cli_deadline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, deadline) -> None:
    from loopx.control_plane.turn_driver import oar_turn_host

    calls = []
    monkeypatch.setattr(oar_turn_host, "run_oar_turn_host", lambda request, **kwargs: calls.append(kwargs) or {})
    runner = oar_turn_host.build_oar_turn_host_runner(
        argparse.Namespace(oar_runtime="kimi", timeout_seconds=deadline),
        runtime_root=tmp_path, registry_path=tmp_path / "registry.json", project=tmp_path,
    )
    runner({})
    assert calls[0]["timeout_seconds"] == deadline


@pytest.mark.parametrize(
    ("oar_sandbox", "expected_permission_mode"),
    [
        (None, "workspace_write"),
        ("read-only", "read_only"),
        ("workspace-write", "workspace_write"),
        ("danger-full-access", "unrestricted_explicit"),
    ],
)
def test_oar_runner_maps_sandbox_to_permission_mode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    oar_sandbox: str | None,
    expected_permission_mode: str,
) -> None:
    from loopx.control_plane.turn_driver import oar_turn_host

    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        oar_turn_host,
        "run_oar_turn_host",
        lambda request, **kwargs: calls.append(kwargs) or {},
    )
    runner = oar_turn_host.build_oar_turn_host_runner(
        argparse.Namespace(oar_runtime="antigravity", oar_sandbox=oar_sandbox),
        runtime_root=tmp_path,
        registry_path=tmp_path / "registry.json",
        project=tmp_path,
    )
    runner({})
    assert calls[0]["permission_mode"] == expected_permission_mode


def test_oar_runner_rejects_unknown_sandbox_value(tmp_path: Path) -> None:
    from loopx.control_plane.turn_driver import oar_turn_host

    with pytest.raises(ValueError, match="Unsupported --oar-sandbox"):
        oar_turn_host.build_oar_turn_host_runner(
            argparse.Namespace(oar_runtime="antigravity", oar_sandbox="allow-all"),
            runtime_root=tmp_path,
            registry_path=tmp_path / "registry.json",
            project=tmp_path,
        )


def test_oar_turn_sandbox_wiring_preserves_fail_closed_default_and_passes_unrestricted_explicit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.control_plane.turn_driver import oar_turn_host
    from loopx.hosts.oar_client import OarHostError

    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    register_turn_commands(sub, lambda p: p.add_argument("--format", default="json"))

    seen_open_params: list[dict[str, Any]] = []

    class _PolicyProbeClient:
        def open_session(self, params: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
            seen_open_params.append(dict(params))
            if params["runtimeId"] == "antigravity" and params["permissionMode"] != "unrestricted_explicit":
                raise OarHostError(
                    "contract_rejected",
                    "OAR runtime 'antigravity' has no verified native enforcement for "
                    f"permissionMode '{params['permissionMode']}'; explicitly authorize 'unrestricted_explicit'",
                    failure_kind="contract_rejected",
                )
            return {"session_key": "probe-session", "native_session_id": "probe-native-1"}

        def prompt_stream(self, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            return {
                "kind": "ended",
                "outcome": {"kind": "completed"},
                "text": json.dumps({"result_kind": "wait", "summary": "Probed."}),
            }

        def close_session(self, *_args: Any, **_kwargs: Any) -> None:
            pass

    probe_client = _PolicyProbeClient()
    monkeypatch.setattr(oar_turn_host, "default_oar_client", lambda: probe_client)
    request = _signed_request(todo_id="todo_oar_sandbox_wiring")

    default_args = parser.parse_args(
        [
            "turn",
            "run-once",
            "--goal-id",
            "g-1",
            "--agent-id",
            "a-1",
            "--project",
            str(tmp_path),
            "--host",
            "oar",
            "--oar-runtime",
            "antigravity",
        ]
    )
    default_args_no_goal = argparse.Namespace(**{**vars(default_args), "goal_id": None})
    default_runner = oar_turn_host.build_oar_turn_host_runner(
        default_args_no_goal,
        runtime_root=tmp_path / "runtime-default",
        registry_path=tmp_path / "registry.json",
        project=tmp_path,
    )
    with pytest.raises(BuiltInHostError) as exc_info:
        default_runner(request)
    assert exc_info.value.failure_kind == "contract_rejected"
    assert "unrestricted_explicit" in str(exc_info.value)
    assert seen_open_params[-1]["runtimeId"] == "antigravity"
    assert seen_open_params[-1]["permissionMode"] == "workspace_write"

    unrestricted_args = parser.parse_args(
        [
            "turn",
            "run-once",
            "--goal-id",
            "g-1",
            "--agent-id",
            "a-1",
            "--project",
            str(tmp_path),
            "--host",
            "oar",
            "--oar-runtime",
            "antigravity",
            "--oar-sandbox",
            "danger-full-access",
        ]
    )
    unrestricted_args_no_goal = argparse.Namespace(**{**vars(unrestricted_args), "goal_id": None})
    unrestricted_runner = oar_turn_host.build_oar_turn_host_runner(
        unrestricted_args_no_goal,
        runtime_root=tmp_path / "runtime-unrestricted",
        registry_path=tmp_path / "registry.json",
        project=tmp_path,
    )
    result = unrestricted_runner(request)
    assert result["result_kind"] == "wait"
    assert seen_open_params[-1]["runtimeId"] == "antigravity"
    assert seen_open_params[-1]["permissionMode"] == "unrestricted_explicit"


def test_oar_complete_turn_resumes_through_the_public_plan(
    complete_host_request, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import patch

    from loopx.control_plane.turn_driver import oar_turn_host
    from loopx.control_plane.turn_driver.executor import (
        build_loopx_turn_host_request,
        validate_loopx_turn_host_result,
    )
    from tests.control_plane.test_turn_host_decision_capture import _fixture_module

    _, source = complete_host_request
    fixture = _fixture_module()
    runtime_root = Path(source["runtime_root"])
    client = _scripted_client(tmp_path)
    open_params = []
    real_open = client.open_session

    def scripted_open(params, **kwargs):
        open_params.append(dict(params))
        return real_open({**params, "runtimeId": "scripted", "scriptedTurns": [
            {"text": json.dumps({"result_kind": "wait", "summary": "Awaiting the next input."})},
        ]}, **kwargs)

    monkeypatch.setattr(client, "open_session", scripted_open)
    argv = ["--registry", source["registry"], "--runtime-root", str(runtime_root),
            "--format", "json", "turn", "plan", "--goal-id", source["goal_id"],
            "--agent-id", fixture.AGENT_ID, "--host", "oar", "--oar-runtime", "codex",
            "--include-transaction-detail"]
    try:
        for index, expected_action in enumerate(("start_new", "resume")):
            with patch.object(
                oar_turn_host, "codex_cli_session_binding", wraps=oar_turn_host.codex_cli_session_binding,
            ) as binding:
                code, plan = fixture._run_cli([*argv, "--turn-instance-id", f"oar-fixture-{index}"])
            assert code == 0, plan
            assert binding.call_args.kwargs["read_only"] is True
            assert plan["session"]["action"] == expected_action
            request = build_loopx_turn_host_request(plan)
            assert request["schema_version"] == "loopx_turn_host_request_v1"
            assert "turn_envelope" not in request
            result = run_oar_turn_host(
                request, runtime_id="codex", runtime_root=runtime_root,
                project=tmp_path, oar_client=client,
            )
            checked = validate_loopx_turn_host_result(plan, result)
            assert checked["ok"], checked["errors"]
        assert "resume" not in open_params[0]
        assert open_params[1]["resume"]
        sessions = list(runtime_root.glob(f"goals/{source['goal_id']}/turn-sessions/*.oar-codex.json"))
        assert len(sessions) == 1
        stored = json.loads(sessions[0].read_text())
        assert stored["goal_id"] == source["goal_id"]
        assert stored["agent_id"] == fixture.AGENT_ID
        assert stored["session_id"] == open_params[1]["resume"]
    finally:
        client.shutdown()
        client.close_transport()


def test_registered_chat_endpoint_keeps_its_command_when_oar_cli_appears(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys
    from loopx.chat.endpoints import AgentEndpointRegistry
    from loopx.chat.runtime import ChatRuntimeController
    from loopx.chat.store import ChatSessionStore

    store = ChatSessionStore(tmp_path / "chat")
    registry = AgentEndpointRegistry(store.root)
    command = [sys.executable, "-u", "custom-acp-fixture.py"]
    registry.upsert({"agent_id": "kimi", "display_name": "Configured Kimi", "command": command})
    controller = ChatRuntimeController(store=store, endpoint_registry=registry, codex_bin="missing-codex")
    monkeypatch.setattr("loopx.chat.endpoint_catalog.shutil.which", lambda name: sys.executable)
    selected = [row for row in controller.capabilities() if row["agent_id"] == "kimi"]
    assert len(selected) == 1
    assert selected[0]["adapter_kind"] == "acp"
    calls = []
    sentinel = object()
    monkeypatch.setattr(controller, "_start_acp_adapter", lambda **kwargs: calls.append(kwargs) or sentinel)
    monkeypatch.setattr(OarChatAdapter, "start", lambda **kwargs: pytest.fail("registered command was replaced"))
    assert controller._start_adapter(
        agent_id="kimi", work_dir=tmp_path, goal_id=None, objective="Use the configured endpoint",
    ) is sentinel
    assert calls[0]["command"] == tuple(command)


def test_run_oar_turn_host_executes_resumes_and_enforces_goal_admission(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    runtime_root = tmp_path / "runtime"
    client = _scripted_client(tmp_path)

    valid_answer = json.dumps(
        {
            "result_kind": "validated_progress",
            "classification": "oar_generic_turn_ok",
            "summary": "Completed turn on OAR runtime.",
            "next_action": "Continue.",
            "recommended_action": "Verify output.",
            "vision_unchanged_reason": "Goal unchanged.",
            "evidence": ["oar-turn-host-verified"],
        }
    )

    try:
        # 1) Normal start persists native session id and returns validated result.
        req1 = _signed_request(todo_id="todo_oar_resume")
        res1 = run_oar_turn_host(
            req1,
            runtime_id="scripted",
            runtime_root=runtime_root,
            project=project,
            oar_client=client,
            oar_scripted_turns=[{"text": valid_answer}],
        )
        assert res1["result_kind"] == "validated_progress"
        session_path = next(runtime_root.glob("goals/*/turn-sessions/*.oar-scripted.json"))
        first_session_id = json.loads(session_path.read_text())["session_id"]
        assert first_session_id

        # 2) Resume reuses persisted native session id.
        req2 = _signed_request(todo_id="todo_oar_resume")
        req2["session"]["action"] = "resume"
        res2 = run_oar_turn_host(
            req2,
            runtime_id="scripted",
            runtime_root=runtime_root,
            project=project,
            oar_client=client,
            oar_scripted_turns=[{"text": valid_answer}],
        )
        assert res2["result_kind"] == "validated_progress"
        assert json.loads(session_path.read_text())["session_id"] == first_session_id

        # 3) Goal pause mid-turn triggers live abort and raises FirstPartyHostRuntimeRejected.
        class _RevokingAdmission:
            def __init__(self) -> None:
                self._calls = 0

            def require_running(self, *, operation: str = "") -> None:
                self._calls += 1
                if self._calls >= 2:
                    raise FirstPartyHostRuntimeRejected("goal paused mid-turn")

            def launch_lifetime(self, *, operation: str = ""):
                from contextlib import nullcontext

                return nullcontext()

            def select_state(self, *, read_state, goal_ref_of, read_only=False):
                assert read_only is False
                return read_state()

            def require_current(self) -> None:
                pass

            def accept_result(self, commit):
                return commit()

        with pytest.raises(FirstPartyHostRuntimeRejected):
            run_oar_turn_host(
                _signed_request(todo_id="todo_oar_paused"),
                runtime_id="scripted",
                runtime_root=runtime_root,
                project=project,
                goal_admission=_RevokingAdmission(),  # type: ignore[arg-type]
                oar_client=client,
                oar_scripted_turns=[{"delayMs": 5_000, "text": valid_answer}],
            )

        # 4) Failed runtime exit maps to BuiltInHostError.
        with pytest.raises(BuiltInHostError):
            run_oar_turn_host(
                _signed_request(todo_id="todo_oar_failed"),
                runtime_id="scripted",
                runtime_root=runtime_root,
                project=project,
                oar_client=client,
                oar_scripted_turns=[{"exitCode": 1}],
            )
    finally:
        assert client.list_sessions()["active_sessions"] == 0
        client.shutdown()
        client.close_transport()


def test_oar_chat_endpoint_discovery_and_adapter_streaming_and_failure_rejection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Discovery: only installed OAR CLIs appear in default builtin_chat_endpoints,
    # while include_unavailable=True exposes all 10 additional built-in OAR CLI specs.
    all_oar = oar_chat_endpoints(include_unavailable=True)
    assert len(all_oar) == len(OAR_CHAT_RUNTIME_SPECS)
    assert all(row["adapter_kind"] == OAR_CHAT_ADAPTER_KIND for row in all_oar)
    assert all(row["source"] == "builtin_oar" for row in all_oar)

    with monkeypatch.context() as mp:
        mp.setattr(
            "loopx.chat.endpoint_catalog.shutil.which",
            lambda exe: "/usr/local/bin/kimi" if exe == "kimi" else None,
        )
        rows = builtin_chat_endpoints(
            codex_bin="missing-codex",
            claude_bin="missing-claude",
            kiro_cli_bin="missing-kiro",
            runtime_root=tmp_path,
        )
    by_id = {row["agent_id"]: row for row in rows}
    assert "kimi" in by_id
    assert by_id["kimi"]["available"] is False
    assert by_id["kimi"]["unavailable_reason"] == "oar_read_only_unavailable"
    assert by_id["kimi"]["oar_runtime_id"] == "kimi"
    assert "opencode" not in by_id

    # Adapter streaming, interrupt, and failure rejection over real OarSessionHost.
    client = _scripted_client(tmp_path)
    adapter = OarChatAdapter.start(
        runtime_id="scripted",
        display_name="Kimi Code",
        work_dir=tmp_path,
        context_summary="Test OAR Chat adapter",
        oar_client=client,
        oar_scripted_turns=[
            {"thought": "checking files", "chunks": ["Hello ", "from OAR Chat!"]},
            {"delayMs": 5_000, "text": "never finished"},
        ],
    )
    try:
        assert adapter.healthcheck() is True
        assert adapter.capabilities()["adapter_kind"] == "oar_runtime"
        events: list[tuple[str, dict[str, Any]]] = []
        reply = adapter.start_turn("Greet me.", lambda kind, payload: events.append((kind, payload)))
        assert reply["message"] == "Hello from OAR Chat!"
        assert any(kind == "answer.delta" for kind, _ in events)
        assert any(kind == "answer.final" for kind, _ in events)

        # Interrupt must reject and NEVER emit answer.final.
        events2: list[tuple[str, dict[str, Any]]] = []
        caught: list[BaseException] = []

        def _run_second() -> None:
            try:
                adapter.start_turn("Slow turn.", lambda kind, payload: events2.append((kind, payload)))
            except BaseException as exc:  # pragma: no cover
                caught.append(exc)

        t = threading.Thread(target=_run_second)
        t.start()
        time.sleep(0.15)
        adapter.interrupt_turn()
        t.join(timeout=10.0)
        assert not t.is_alive()
        assert caught and isinstance(caught[0], CodexChatAgentError)
        assert caught[0].error_code == "interrupted"
        assert not any(kind == "answer.final" for kind, _ in events2)
    finally:
        adapter.close_session()
        assert client.list_sessions()["active_sessions"] == 0
        client.shutdown()
        client.close_transport()


@pytest.mark.parametrize("surface", ["builtin", "claude", "dsh"])
def test_oar_chat_stop_before_dispatch_never_reaches_the_runtime(tmp_path: Path, surface: str) -> None:
    import sys
    from uuid import UUID

    from loopx.chat.dsh import DshChatAdapter
    from loopx.chat.providers import ClaudeCodeAdapter

    client = _scripted_client(tmp_path)
    opened = client.open_session({
        "runtimeId": "scripted", "cwd": str(tmp_path), "permissionMode": "read_only",
        "scriptedTurns": [{"text": "first native prompt"}, {"text": "second native prompt"}],
    })
    native_id = str(opened["native_session_id"])
    if surface == "builtin":
        adapter = OarChatAdapter(runtime_id="scripted", display_name="Fixture", work_dir=tmp_path,
                                 session_id=native_id, oar_client=client)
    elif surface == "claude":
        adapter = ClaudeCodeAdapter(claude_bin=sys.executable, work_dir=tmp_path, session_id=native_id, oar_client=client)
    else:
        adapter = DshChatAdapter(objective="", work_dir=tmp_path, provider="deepseek-official",
                                 model="fixture", reasoning_effort="high", session_id=native_id, oar_client=client)
    adapter._oar_session_key = str(opened["session_key"])
    started = []

    def stop_on_start(kind, payload):
        if kind == "turn.started":
            started.append(payload["upstream_turn_id"])
            adapter.interrupt_turn(started[-1])

    def stop_previous_turn(kind, payload):
        if kind == "turn.started":
            started.append(payload["upstream_turn_id"])
            adapter.interrupt_turn(started[0])

    try:
        with pytest.raises(CodexChatAgentError) as stopped:
            adapter.start_turn("Cancel before dispatch", stop_on_start)
        assert stopped.value.error_code == "interrupted"
        assert adapter.healthcheck()
        assert adapter.start_turn("Continue", stop_previous_turn)["message"] == "first native prompt"
        assert len(set(started)) == 2
        records = client.read_records(str(opened["session_key"]))["records"]
        dispatched = [r["body"]["inputId"] for r in records
                      if r["kind"] == "request" and r["body"]["kind"] == "prompt"]
        assert dispatched == [str(UUID(started[1]))]
    finally:
        adapter.close_session()
        client.shutdown()
        client.close_transport()


@pytest.mark.parametrize("terminal", [
    {"kind": "handled", "outcome": {"kind": "completed"}},
    {"kind": "ended"},
    {"kind": "ended", "outcome": {"kind": "unknown"}},
    {"kind": "unknown", "outcome": {"kind": "completed"}},
])
@pytest.mark.parametrize("surface", ["chat", "turn"])
def test_oar_surfaces_require_explicit_completion(tmp_path: Path, terminal, surface) -> None:
    class TerminalClient:
        closed = []

        def open_session(self, _params, **_kwargs):
            return {"session_key": "terminal-fixture", "native_session_id": "fixture-native"}

        def prompt_stream(self, _params, **_kwargs):
            return {**terminal, "text": json.dumps({"result_kind": "wait", "summary": "Partial result."})}

        def close_session(self, key, *, existing_host_only=False):
            self.closed.append(key)

    client = TerminalClient()
    if surface == "turn":
        with pytest.raises(BuiltInHostError, match="did not complete") as caught:
            run_oar_turn_host(
                _signed_request(todo_id="todo_completion_fixture"), runtime_id="scripted", runtime_root=tmp_path / "runtime",
                project=tmp_path, oar_client=client,
            )
        assert caught.value.failure_kind == "contract_rejected"
    else:
        adapter = OarChatAdapter.start(
            runtime_id="scripted", display_name="Fixture", work_dir=tmp_path, oar_client=client,
        )
        events = []
        try:
            with pytest.raises(CodexChatAgentError, match="did not complete") as caught:
                adapter.start_turn("Status", lambda kind, _payload: events.append(kind))
            assert caught.value.error_code == "protocol_error"
            assert "answer.final" not in events
            assert adapter.resumed is False
        finally:
            adapter.close_session()
    assert client.closed == ["terminal-fixture"]


def test_oar_chat_healthcheck_detects_a_removed_native_session(tmp_path: Path) -> None:
    client = _scripted_client(tmp_path)
    adapter = OarChatAdapter.start(
        runtime_id="scripted", display_name="Fixture", work_dir=tmp_path, oar_client=client,
    )
    try:
        assert adapter.healthcheck() is True
        client.close_session(adapter._oar_session_key)
        assert adapter.healthcheck() is False
    finally:
        adapter.close_session()
        client.shutdown()
        client.close_transport()


@pytest.mark.parametrize(("code", "can_reuse"), [
    ("runtime_exited", False), ("session_released", False), ("session_not_found", False), ("disposed", False), ("busy", True),
    ("unsupported", True),
])
def test_oar_chat_terminal_rejection_prevents_reuse(tmp_path: Path, code: str, can_reuse: bool) -> None:
    class RejectedClient:
        def open_session(self, _params):
            return {"session_key": "known", "native_session_id": "native"}

        def prompt_stream(self, *_args, **_kwargs):
            return {"kind": "rejected", "code": code, "reason": "input_too_large",
                    **({"failure": "input_too_large"} if code == "unsupported" else {})}

        def session_telemetry(self, key, *, status_only, timeout):
            assert key == "known" and status_only and timeout == 5.0
            return {"session_key": key, "status": {"kind": "idle"}}

    adapter = OarChatAdapter.start(runtime_id="scripted", display_name="Fixture", work_dir=tmp_path,
                                   oar_client=RejectedClient())
    with pytest.raises(CodexChatAgentError, match="rejected") as caught:
        adapter.start_turn("Hello", lambda *_: None)
    assert caught.value.error_code == ("input_too_large" if code == "unsupported" else "protocol_error")
    assert adapter.healthcheck() is can_reuse


@pytest.mark.parametrize(("status", "exited", "expected"), [
    ({"kind": "idle"}, None, True),
    ({"kind": "running"}, None, True),
    ({"kind": "idle", "released": True}, None, False),
    ({"kind": "idle"}, {"code": 1}, False),
    ({"kind": "unrecognized"}, None, False),
    (None, None, False),
])
def test_oar_chat_healthcheck_requires_live_native_status(tmp_path: Path, status, exited, expected) -> None:
    class StatusClient:
        def session_telemetry(self, key, *, status_only, timeout):
            assert key == "inventory-fixture" and status_only and timeout == 5.0
            return {"session_key": key, "status": status, "exited": exited is not None}

    adapter = OarChatAdapter(
        runtime_id="scripted", display_name="Fixture", work_dir=tmp_path,
        session_id="fixture-native", oar_client=StatusClient(),
    )
    adapter._oar_session_key = "inventory-fixture"
    assert adapter.healthcheck() is expected


@pytest.mark.parametrize("action", ["healthcheck", "close_session"])
def test_disconnected_chat_handle_never_starts_a_replacement_daemon(tmp_path, monkeypatch, action):
    runtime_dir = tmp_path / "oar"
    owner = OarSessionClient(runtime_dir=runtime_dir, allow_scripted_runtime=True)
    peer = OarSessionClient(runtime_dir=runtime_dir, allow_scripted_runtime=True)
    try:
        adapter = OarChatAdapter.start(runtime_id="scripted", display_name="Fixture", work_dir=tmp_path,
                                       oar_client=owner)
        assert adapter.healthcheck()
        assert peer.health()["pid"] == owner.health()["pid"]
        peer.shutdown()
        # Model an observed disconnect while retaining the adapter's bound session.
        owner.close_transport()
        restarts = []
        def unexpected_reconnect(*args, **kwargs):
            restarts.append(True)
            raise AssertionError("a stale Chat handle tried to restart the host")
        monkeypatch.setattr(owner, "_ensure_daemon", unexpected_reconnect)
        if action == "healthcheck":
            assert not adapter.healthcheck()
        else:
            adapter.close_session()
        assert not restarts
    finally:
        owner.close_transport()
        peer.close_transport()


def test_oar_daemon_windows_job_object_containment_lifecycle() -> None:
    events: list[tuple[str, object]] = []

    class _FakeJob:
        name = "Local\\LoopXHost-00000000000000000000000000000001"

        def assign(self, proc: Any) -> None:
            events.append(("assign", proc.pid))

        def transfer_lifetime_to(self, proc: Any) -> None:
            events.append(("transfer", proc.pid))

        def __exit__(self, *exc: object) -> None:
            events.append(("exit", self.name))

    class _FakeProc:
        pid = 424242

        def poll(self):
            return None

        def kill(self):
            events.append(("kill", self.pid))

        def wait(self, timeout):
            events.append(("wait", timeout))

    win_containment = _OarDaemonContainment(
        platform_name="nt",
        windows_job_factory=_FakeJob,
    )
    assert win_containment.mode == "windows_job_object"
    kwargs = win_containment.popen_kwargs()
    assert "creationflags" in kwargs
    assert "start_new_session" not in kwargs

    win_containment.attach(_FakeProc())  # type: ignore[arg-type]
    assert events == [("assign", 424242), ("transfer", 424242)]

    win_containment.terminate_and_close()
    assert events == [
        ("assign", 424242),
        ("transfer", 424242),
        ("kill", 424242),
        ("wait", 5),
    ]

    # Readiness snapshot reports active platform containment mode.
    readiness = collect_oar_runtime_readiness()
    assert readiness["process_containment"] in {"windows_job_object", "posix_process_group"}


def test_chat_stream_keeps_child_text_out_of_parent_answer(tmp_path: Path) -> None:
    class ChatClient:
        def open_session(self, *_args, **_kwargs):
            return {"session_key": "fixture-key", "native_session_id": "root"}

        def prompt_stream(self, *_args, on_event, **_kwargs):
            for session_id, path, text in (
                ("child", [], "Child session reply. "),
                ("root", ["worker"], "Nested agent reply. "),
                ("root", [], "Root answer."),
            ):
                on_event({"kind": "text_delta", "sessionId": session_id, "agentPath": path, "text": text})
            return {"kind": "ended", "outcome": {"kind": "completed"}, "text": "Root answer."}

        def close_session(self, _key, *, existing_host_only=False):
            pass

    adapter = OarChatAdapter.start(
        runtime_id="scripted", display_name="Fixture", work_dir=tmp_path, oar_client=ChatClient(),
    )
    events = []
    try:
        response = adapter.start_turn("Status", lambda kind, data: events.append((kind, data)))
        assert response["message"] == "Root answer."
        assert "".join(data["text"] for kind, data in events if kind == "answer.delta") == "Root answer."
    finally:
        adapter.close_session()
