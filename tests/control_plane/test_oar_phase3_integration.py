"""End-to-end Phase 3 tests: OAR native-child observation, unified Goal Worker CLI, and Codex Chat decoupling."""
from __future__ import annotations

import argparse
import base64
from contextlib import closing, contextmanager, nullcontext
import json
import os
import queue
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from loopx.capabilities.multi_subagent.native_child_receipts import (
    load_native_child_activity,
)
from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter
from loopx.capabilities.native_chat.model_settings import observed_model_settings
from loopx.chat import CHAT_REVIEW_CLOSE_TAG, CHAT_REVIEW_OPEN_TAG
from loopx.chat.oar_codex_chat import is_ordinary_oar_codex_chat_eligible
from loopx.chat.agent import (
    CodexChatAgentError,
    CodexChatAgentSession,
    CodexChatTimeoutError,
)
from loopx.cli_commands.opencode2_goal_worker import (
    _GoalQuotaLoopbackBridge,
    _GoalQuotaLoopbackHandler,
    evaluate_goal_quota_in_process,
    handle_opencode2_goal_worker_command,
    register_opencode2_goal_worker_command,
)
from loopx.control_plane.turn_driver.codex_cli import run_codex_cli_host
from loopx.hosts.oar_client import OarHostError, OarSessionClient
from loopx.rollout_event_log import load_rollout_events, rollout_event_log_path
from tests.capabilities.test_native_child_receipts import AGENT, GOAL, TURN, _admit
from tests.test_loopx_turn_codex_cli import _request


def _scripted_client(tmp_path: Path) -> OarSessionClient:
    return OarSessionClient(
        runtime_dir=tmp_path / "oar-host",
        idle_ms=30_000,
        allow_scripted_runtime=True,
    )


def test_oar_codex_cli_host_observes_sanitized_native_child_receipts(tmp_path: Path) -> None:
    _admit(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    request = _request()
    request["turn_instance_id"] = TURN
    request["host_attempt"] = 1
    request["turn_envelope"].update(
        goal_id=GOAL,
        agent_id=AGENT,
        agent_context={
            "contributions": [
                {"capability_id": "multi_subagent", "facts": {"max_children": 3}}
            ]
        },
    )
    request["turn_envelope"]["action"]["selected_todo"]["todo_id"] = "todo_native_oar_1"

    parent_session = "parent-oar-1"
    client = _scripted_client(tmp_path)
    answer = json.dumps(
        {
            "result_kind": "validated_progress",
            "classification": "oar_native_child_verified",
            "summary": "Parent completed after observing OAR-streamed child receipt.",
            "next_action": "Continue.",
            "recommended_action": "Verify receipts.",
            "vision_unchanged_reason": "Goal unchanged.",
            "evidence": ["oar-native-child-verified"],
            "child_execution_receipts": [],
        }
    )
    try:
        # Pre-seed an explicit resume id so scripted session uses parent_session as session.id
        # by supplying a matching `senderThreadId` on our scripted child items via a direct
        # session open + prompt OR using `resume` on scriptedRuntime (which adopts resume as session.id!).
        from loopx.control_plane.turn_driver.codex_sessions import _lineage, _store_codex_cli_session

        _store_codex_cli_session(
            tmp_path,
            lineage=_lineage(request),
            session_id=parent_session,
            session_scope="todo",
            session_profile_digest=None,
            goal_ref=None,
        )
        request["session"]["action"] = "resume"

        result = run_codex_cli_host(
            request,
            runtime_root=tmp_path,
            project=project,
            codex_bin="codex",
            oar_client=client,
            oar_runtime_id="scripted",
            oar_scripted_turns=[
                {
                    "nativeChildItems": [
                        {
                            "type": "collabAgentToolCall",
                            "id": "call-oar-1",
                            "senderThreadId": parent_session,
                            "tool": "spawnAgent",
                            "status": "completed",
                            "receiverThreadIds": ["child-oar-1"],
                            "prompt": "TOP_SECRET_CHILD_PROMPT",
                            "agentsStates": {"child-oar-1": {"status": "running"}},
                        },
                        {
                            "type": "collabAgentToolCall",
                            "id": "wait-oar-1",
                            "senderThreadId": parent_session,
                            "tool": "wait",
                            "status": "completed",
                            "agentsStates": {
                                "child-oar-1": {
                                    "status": "completed",
                                    "message": "private child summary",
                                }
                            },
                        },
                    ],
                    "text": answer,
                }
            ],
        )
    finally:
        client.shutdown()
        client.close_transport()

    assert result["result_kind"] == "validated_progress"
    activity = load_native_child_activity(
        tmp_path, goal_id=GOAL, agent_id=AGENT, turn_instance_id=TURN, configured_limit=3
    )
    assert activity["observation"] == "host_observed"
    assert activity["host_attested"] is True
    assert activity["launched_count"] == 1
    assert activity["operations"][0]["result"] == "completed"
    events = load_rollout_events(rollout_event_log_path(tmp_path, GOAL))
    serialized_events = json.dumps(events)
    assert "TOP_SECRET_CHILD_PROMPT" not in serialized_events
    assert "private child summary" not in serialized_events


def test_opencode2_goal_worker_cli_routes_oar_engine_while_keeping_api_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command")
    register_opencode2_goal_worker_command(sub)

    default_parsed = parser.parse_args(
        ["opencode2-goal-worker", "--goal-id", "g1", "--directory", "/tmp"]
    )
    assert default_parsed.engine == "api"
    assert default_parsed.runtime is None

    oar_parsed = parser.parse_args(
        [
            "opencode2-goal-worker",
            "--goal-id",
            "g1",
            "--directory",
            "/tmp",
            "--engine",
            "oar",
            "--runtime",
            "pi",
            "--model",
            "gpt-5",
            "--reasoning-effort",
            "high",
        ]
    )
    assert oar_parsed.engine == "oar"
    assert oar_parsed.runtime == "pi"

    launched: list[list[str]] = []
    launched_envs: list[dict[str, str] | None] = []

    class _FakeProc:
        returncode = 0
        stderr = iter(())

        def communicate(self) -> tuple[str, None]:
            return (
                json.dumps(
                    {
                        "version": 1,
                        "operation": "opencode2_goal_worker",
                        "ok": True,
                        "result": {"kind": "completed"},
                    }
                ),
                None,
            )

    def _fake_popen(argv: list[str], **kwargs: object) -> _FakeProc:
        launched.append(argv)
        env = kwargs.get("env")
        launched_envs.append(dict(env) if isinstance(env, dict) else None)
        return _FakeProc()

    from loopx.control_plane.runtime.node_probe import NodeProbe, NodeProbeOutcome

    monkeypatch.setattr(
        "loopx.cli_commands.opencode2_goal_worker.probe_node",
        lambda **_kwargs: NodeProbe(NodeProbeOutcome.READY, "/fake/bin/node", "24.21.0"),
    )
    monkeypatch.setattr(
        "loopx.cli_commands.opencode2_goal_worker.subprocess.Popen", _fake_popen
    )
    outputs: list[dict[str, object]] = []
    args = SimpleNamespace(
        format="json",
        registry=None,
        goal_id="g1",
        directory="/tmp",
        agent_id=None,
        capability=[],
        session_id=None,
        task_body="Work.",
        max_turns=10,
        max_duration_minutes=None,
        force_resume=False,
        state_dir=None,
        engine="oar",
        runtime="pi",
        model="gpt-5",
        reasoning_effort="high",
    )
    rc = handle_opencode2_goal_worker_command(
        args, lambda payload, _fmt, _r: outputs.append(payload)
    )
    assert rc == 0
    assert outputs[0]["ok"] is True
    assert launched and Path(launched[0][0]).stem.lower() == "node"
    assert any(part.endswith("goal_worker.ts") for part in launched[0])
    assert "--runtime" in launched[0] and "pi" in launched[0]
    assert "--model" in launched[0] and "gpt-5" in launched[0]
    assert "--discard-uncertain-dispatch" not in launched[0]
    assert launched_envs[0] is not None
    assert launched_envs[0].get("LOOPX_OAR_QUOTA_BRIDGE_HOST") == "127.0.0.1"
    assert launched_envs[0].get("LOOPX_OAR_QUOTA_BRIDGE_PORT", "").isdigit()
    assert len(launched_envs[0].get("LOOPX_OAR_QUOTA_BRIDGE_TOKEN", "")) >= 32

    # Explicit uncertain-dispatch override forwards only for --engine oar and fails closed for --engine api.
    launched.clear()
    launched_envs.clear()
    outputs.clear()
    args.discard_uncertain_dispatch = True
    rc_oar = handle_opencode2_goal_worker_command(
        args, lambda payload, _fmt, _r: outputs.append(payload)
    )
    assert rc_oar == 0
    assert "--discard-uncertain-dispatch" in launched[0]

    launched.clear()
    launched_envs.clear()
    outputs.clear()
    args.engine = "api"
    rc_api = handle_opencode2_goal_worker_command(
        args, lambda payload, _fmt, _r: outputs.append(payload)
    )
    assert rc_api == 1
    assert outputs[0]["ok"] is False
    assert outputs[0]["error_kind"] == "invalid_argument"
    assert launched == []


def test_oar_goal_worker_uses_parent_loopback_quota_bridge_without_loopx_cli_fork(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import socket

    calls: list[dict[str, object]] = []

    def _fake_evaluator(
        *,
        goal_id: str,
        directory: str | None = None,
        agent_id: str | None = None,
        registry_path: str | None = None,
        available_capabilities: list[str] | tuple[str, ...] = (),
    ) -> dict[str, object]:
        calls.append(
            {
                "goal_id": goal_id,
                "directory": directory,
                "agent_id": agent_id,
                "registry_path": registry_path,
                "available_capabilities": list(available_capabilities),
            }
        )
        if len(calls) == 1:
            return {
                "ok": True,
                "should_run": True,
                "scheduler_hint": {"action": "run_now"},
            }
        return {
            "ok": True,
            "should_run": False,
            "effective_action": "terminal_no_followup",
            "goal_frontier_projection": {
                "terminal_state": {
                    "schema_version": "goal_terminal_state_v0",
                    "kind": "no_followup",
                    "derived": True,
                    "source": "validated_goal_closure",
                },
                "source_completeness": {
                    "schema_version": "goal_terminal_source_completeness_v0",
                    "user_todos": "valid",
                    "agent_todos": "valid",
                },
            },
        }

    # Verify auth & goal_id scoping on the loopback bridge directly.
    with _GoalQuotaLoopbackBridge(expected_goal_id="goal-bridge-py-e2e", evaluator=_fake_evaluator) as bridge:
        with socket.create_connection(("127.0.0.1", bridge.port), timeout=5.0) as sock:
            sock.sendall(
                (json.dumps({"request_id": "bad-tok", "token": "wrong", "goal_id": "goal-bridge-py-e2e"}) + "\n").encode("utf-8")
            )
            bad_tok = json.loads(sock.makefile("r", encoding="utf-8").readline())
            assert bad_tok["ok"] is False
            assert bad_tok["error"]["code"] == "unauthorized"

        with socket.create_connection(("127.0.0.1", bridge.port), timeout=5.0) as sock:
            sock.sendall(
                (
                    json.dumps(
                        {
                            "request_id": "bad-goal",
                            "token": bridge.token,
                            "goal_id": "foreign-goal",
                            "keep_alive": False,
                        }
                    )
                    + "\n"
                ).encode("utf-8")
            )
            bad_goal = json.loads(sock.makefile("r", encoding="utf-8").readline())
            assert bad_goal["ok"] is False
            assert bad_goal["error"]["code"] == "goal_scope_mismatch"

    # Run the real Node goal_worker.ts CLI against the real Python parent bridge with a
    # poison `loopx` shim first on PATH (and no LOOPX_BIN override), proving zero
    # `execFile("loopx", ["quota", "should-run"])` subprocess spawns occur.
    calls.clear()
    monkeypatch.setattr(
        "loopx.cli_commands.opencode2_goal_worker.evaluate_goal_quota_in_process",
        _fake_evaluator,
    )
    monkeypatch.setenv("LOOPX_OAR_ALLOW_SCRIPTED_RUNTIME", "1")
    monkeypatch.delenv("LOOPX_BIN", raising=False)
    poison_bin = tmp_path / "poison-bin"
    poison_bin.mkdir()
    poison_loopx = poison_bin / "loopx"
    poison_loopx.write_text("#!/bin/sh\necho 'must-not-exec-loopx' >&2\nexit 99\n", encoding="utf-8")
    poison_loopx.chmod(0o755)
    monkeypatch.setenv("PATH", f"{poison_bin}{os.pathsep}{os.environ.get('PATH', '')}")

    outputs: list[dict[str, object]] = []
    args = SimpleNamespace(
        format="json",
        registry=str(tmp_path / "reg.json"),
        goal_id="goal-bridge-py-e2e",
        directory=str(tmp_path),
        agent_id="agent-e2e",
        capability=["cap_one"],
        session_id=None,
        task_body="Run one scripted turn via parent quota bridge.",
        max_turns=5,
        max_duration_minutes=5,
        force_resume=False,
        discard_uncertain_dispatch=False,
        state_dir=str(tmp_path / "worker-state"),
        engine="oar",
        runtime="scripted",
        model=None,
        reasoning_effort=None,
    )
    rc = handle_opencode2_goal_worker_command(
        args, lambda payload, _fmt, _r: outputs.append(payload)
    )
    assert rc == 0, outputs
    assert outputs[0]["ok"] is True
    assert outputs[0]["result"]["kind"] == "completed"
    assert outputs[0]["result"]["turns"] == 1
    assert len(calls) == 2
    assert calls[0]["goal_id"] == "goal-bridge-py-e2e"
    assert calls[0]["agent_id"] == "agent-e2e"
    assert calls[0]["available_capabilities"] == ["cap_one"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_quota_bridge_only_records_complete_correlated_polls(tmp_path, monkeypatch, provider):
    import secrets
    import socket

    from canonical_authority_fixture import isolate_sqlite_runtime
    from loopx.control_plane.quota.host_poll_receipts import read_host_poll_receipt, receipt_path_for_goal
    from tests.control_plane.test_quota_settlement_cli import AGENT_ID, GOAL_ID, _spend_run_count, _write_fixture

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_fixture(tmp_path, provider=provider)
    goal = json.loads(registry.read_text())["goals"][0]
    receipt = receipt_path_for_goal(goal, project / goal["state_file"])
    assert receipt is not None
    server = SimpleNamespace(**{
        "expected_goal_id": GOAL_ID, "token": secrets.token_hex(16), "evaluator": evaluate_goal_quota_in_process,
    })
    poll = {
        "token": server.token, "goal_id": GOAL_ID, "agent_id": AGENT_ID, "keep_alive": True,
        "registry_path": str(registry), "directory": str(project),
    }

    def exchange(*frames):
        client, parent = socket.socketpair()
        with client, parent:
            parent.settimeout(5)
            client.settimeout(5)
            client.sendall(b"".join(frames))
            client.shutdown(socket.SHUT_WR)
            _GoalQuotaLoopbackHandler(parent, None, server)
            parent.shutdown(socket.SHUT_WR)
            with client.makefile("rb") as replies:
                return [json.loads(line) for line in replies]

    def frame(**fields):
        return json.dumps({**poll, **fields}).encode() + b"\n"

    # Even a syntactically complete JSON object can be an unfinished NDJSON frame.
    complete = frame(request_id="first")
    truncated = frame(request_id="second")[:-1]
    first, = exchange(complete, truncated)
    assert first["request_id"] == "first" and first["ok"] is True
    saved = read_host_poll_receipt(receipt)
    assert saved and saved["poll_count"] == 1
    for invalid in [frame(), frame(request_id=" "), frame(request_id=1), b"[]\n", b"bad\n"]:
        error, = exchange(invalid)
        assert error["error"]["code"] == "invalid_request"
    denied, = exchange(frame(**{"request_id": "invalid-token", "token": server.token + "非"}))
    assert denied["error"]["code"] == "unauthorized"
    assert read_host_poll_receipt(receipt) == saved

    # A scope error preserves the connection. Only the next valid poll advances the receipt.
    wrong, fresh = exchange(frame(request_id="foreign", goal_id="other"), frame(request_id="third"))
    assert wrong["request_id"] == "foreign" and wrong["error"]["code"] == "goal_scope_mismatch"
    assert fresh["request_id"] == "third" and fresh["ok"] is True
    updated = read_host_poll_receipt(receipt)
    assert updated and updated["poll_count"] == 2
    assert _spend_run_count(runtime) == 0


def test_parent_quota_probe_requires_the_worker_directory(tmp_path: Path) -> None:
    reg = tmp_path / "registry.json"
    reg.write_text('{"version":1,"goals":[]}\n', encoding="utf-8")
    with pytest.raises(FileNotFoundError):
        evaluate_goal_quota_in_process(
            goal_id="test-goal",
            registry_path=str(reg),
            directory=str(tmp_path / "removed-worktree"),
        )


def test_evaluate_goal_quota_in_process_invokes_real_quota_authority(
    tmp_path: Path,
) -> None:
    reg = tmp_path / "registry.json"
    reg.write_text(json.dumps({"version": 1, "goals": []}) + "\n", encoding="utf-8")
    decision = evaluate_goal_quota_in_process(
        goal_id="unregistered-goal-check",
        directory=str(tmp_path),
        registry_path=str(reg),
    )
    assert isinstance(decision, dict)
    assert decision.get("status") == "goal_not_found"
    assert decision.get("should_run") is False


@pytest.mark.parametrize(
    ("override_key", "override_val"),
    [
        ("selected_sandbox", "danger-full-access"),
        ("permissions_profile", "loopx_workspace_only_read"),
        ("worker_identity", object()),
        ("dynamic_tools", [{"name": "loopx_operation"}]),
        ("api_transport", object()),
        ("retain_transport", True),
        ("provider_override", "custom-provider"),
        ("read_only_review", True),
        ("metadata_review_context", {"kind": "meta"}),
        ("answer_review_context", {"kind": "answer"}),
        ("owner_git_write", True),
        ("codex_home", Path("/tmp/isolated-codex-home")),
        ("compatibility_catalog_path", Path("/tmp/catalog.json")),
        ("fork_thread_id", "thread-fork-1"),
        ("host_config", {"features": {"apps": False}}),
        ("execution_mode", True),
        ("has_history_import", True),
        ("requires_native_turn_options", True),
    ],
)
def test_codex_chat_oar_eligibility_fails_closed_for_every_isolation_flag(
    override_key: str,
    override_val: object,
) -> None:
    base: dict[str, object] = {
        "resolved_binary": "/usr/local/bin/codex",
        "selected_sandbox": "read-only",
        "permissions_profile": None,
        "worker_identity": None,
        "dynamic_tools": None,
        "api_transport": None,
        "retain_transport": False,
        "provider_override": "",
        "read_only_review": False,
        "metadata_review_context": None,
        "answer_review_context": None,
        "owner_git_write": False,
        "codex_home": None,
        "compatibility_catalog_path": None,
        "fork_thread_id": None,
        "account_runtime_root": Path("/tmp/accounts"),
        "host_config": None,
        "execution_mode": False,
        "has_history_import": False,
        "oar_client": object(),
    }
    assert is_ordinary_oar_codex_chat_eligible(**base) is True  # type: ignore[arg-type]
    base[override_key] = override_val
    assert is_ordinary_oar_codex_chat_eligible(**base) is False  # type: ignore[arg-type]


@pytest.mark.parametrize("kind", ["completed", "rejected", "failed", "aborted", "unconfirmed"])
def test_oar_codex_compaction_requires_native_completion(tmp_path, kind):
    checks = []

    def compact(key, *, timeout_ms):
        assert key == "bound-key"
        return {"session_key": key, "outcome": {"kind": kind}}

    session = CodexChatAgentSession(
        process=None, messages=queue.Queue(), thread_id="native-thread", work_dir=tmp_path,
        _oar_client=SimpleNamespace(compact=compact), _oar_session_key="bound-key",
    )
    if kind == "completed":
        # The completion frame does not report available context tokens.
        assert session.compact_history(check=lambda: checks.append("checked")) is None
    else:
        with pytest.raises(CodexChatAgentError, match="compaction"):
            session.compact_history(check=lambda: checks.append("checked"))
    assert checks == ["checked", "checked"]


@pytest.mark.parametrize("close_at", ["before_dispatch", "awaiting_response"])
def test_oar_codex_compaction_does_not_acknowledge_a_closed_session(tmp_path, close_at):
    dispatched = []

    def compact(key, **kwargs):
        dispatched.append(key)
        if close_at == "awaiting_response":
            session.close()
        return {"session_key": key, "outcome": {"kind": "completed"}}

    session = CodexChatAgentSession(
        process=None, messages=queue.Queue(), thread_id="native-thread", work_dir=tmp_path,
        _oar_client=SimpleNamespace(compact=compact, close_session=lambda *args, **kwargs: None),
        _oar_session_key="bound-key",
    )
    check = session.close if close_at == "before_dispatch" else None
    with pytest.raises(CodexChatAgentError, match="compaction"):
        session.compact_history(check=check)
    assert dispatched == ([] if close_at == "before_dispatch" else ["bound-key"])


def test_oar_codex_chat_reports_only_current_turn_envelope_intents(tmp_path: Path) -> None:
    client = _scripted_client(tmp_path)
    packet = {"message": "Understood.", "context_handoff": {"agent_id": "test-agent"}}
    session = CodexChatAgentSession.start(
        codex_bin="codex", work_dir=tmp_path, goal_id="goal-intents", objective="Inspect intents",
        oar_client=client, oar_runtime_id="scripted", oar_scripted_turns=[
            {"text": CHAT_REVIEW_OPEN_TAG + json.dumps(packet) + CHAT_REVIEW_CLOSE_TAG},
            {"text": "Plain reply."},
        ],
    )
    try:
        intents = {"stale": True}
        session.send("Describe the handoff.", envelope_intents=intents)
        assert intents["context_handoff"] is True and intents["protected_action"] is False
        assert "stale" not in intents
        session.send("Reply in plain text.", envelope_intents=intents)
        assert intents == {}
    finally:
        session.close()
        client.shutdown()
        client.close_transport()


@pytest.mark.parametrize("transport_error", [TimeoutError("lost open reply"), OarHostError("lost", "lost open reply", failure_kind="transport_lost")])
def test_codex_chat_abandoned_open_releases_only_its_allocated_session(tmp_path, transport_error):
    class LostOpenClient:
        def __init__(self):
            self.live = {"unrelated-session"}
            self.opened_key = None

        def open_session(self, params, **kwargs):
            assert params["cancelOpenOnDisconnect"] is True
            assert kwargs["timeout"] >= 30.0
            assert kwargs["client_environment"] is not None
            self.opened_key = params["sessionKey"]
            self.live.add(self.opened_key)
            raise transport_error

        def close_session(self, key, *, timeout):
            assert timeout == 0.25
            self.live.remove(key)

    client = LostOpenClient()
    with pytest.raises((TimeoutError, CodexChatAgentError)):
        CodexChatAgentSession.start(
            codex_bin="codex",
            work_dir=tmp_path,
            goal_id="goal-chat-oar",
            objective="Recover an abandoned opening handshake",
            oar_client=client,
            oar_runtime_id="scripted",
        )
    assert client.opened_key and client.opened_key.startswith("oar_")
    assert client.live == {"unrelated-session"}


def test_codex_chat_agent_session_ordinary_oar_streaming_steer_interrupt_and_close(
    tmp_path: Path,
) -> None:
    client = _scripted_client(tmp_path)
    observed_native_items: list[dict[str, object]] = []
    events_1: list[tuple[str, dict[str, object]]] = []
    session = CodexChatAgentSession.start(
        codex_bin="codex",
        work_dir=tmp_path,
        goal_id="goal-chat-oar",
        objective="Ordinary Codex Chat over OAR",
        oar_client=client,
        oar_runtime_id="scripted",
        oar_scripted_turns=[
            {
                "chunks": ["Hello ", "from OAR Codex Chat!"],
                "nativeChildItems": [
                    {
                        "type": "collabAgentToolCall",
                        "id": "chat-child-1",
                        "senderThreadId": "t-1",
                        "tool": "spawnAgent",
                        "status": "completed",
                        "receiverThreadIds": ["c-1"],
                        "prompt": "SECRET_NEVER_FORWARDED",
                    }
                ],
            },
            {"delayMs": 5_000, "text": "Should be interrupted."},
        ],
    )
    try:
        assert session._oar_session_key is not None
        assert session.process is None

        reply = session.send(
            "Say hello.",
            on_event=lambda kind, payload: events_1.append((kind, payload)),
            on_native_item=lambda item: observed_native_items.append(item),
        )
        assert reply["message"] == "Hello from OAR Codex Chat!"
        assert any(kind == "turn.started" for kind, _ in events_1)
        assert any(kind == "answer.delta" for kind, _ in events_1)
        assert any(
            kind == "answer.final"
            and isinstance(payload.get("response"), dict)
            and payload["response"].get("message") == "Hello from OAR Codex Chat!"
            for kind, payload in events_1
        )
        assert len(observed_native_items) == 1
        assert "prompt" not in observed_native_items[0]

        caught: list[BaseException] = []

        def run_second() -> None:
            try:
                session.send("Long turn.")
            except BaseException as exc:  # pragma: no cover - captured for assertion
                caught.append(exc)

        worker = threading.Thread(target=run_second)
        worker.start()
        time.sleep(0.15)
        steered_id = session.steer("Focus on tests.", expected_turn_id=session.current_turn_id or "t-2")
        assert steered_id
        session.interrupt()
        worker.join(timeout=10.0)
        assert not worker.is_alive()
        assert caught and isinstance(caught[0], CodexChatAgentError)
        assert caught[0].error_code == "interrupted"
    finally:
        session.close()
        assert client.list_sessions()["active_sessions"] == 0
        client.shutdown()
        client.close_transport()


def _write_fake_direct_codex_app_server(
    tmp_path: Path, log_path: Path, *, answer_items: list[dict[str, str]] | None = None,
    image_reply_turn: str | None = None,
) -> Path:
    from loopx.capabilities.steward_memory.runtime import OPENVIKING_SCRUB_ENV_KEYS

    if answer_items is None:
        answer_items = [{"text": "Ready."}]
    script = tmp_path / "fake-codex-app-server.py"
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        f"LOG = {str(log_path)!r}\n"
        f"ITEMS = {answer_items!r}\n"
        f"WAIT = {image_reply_turn!r}\n"
        f"private_keys = {(*OPENVIKING_SCRUB_ENV_KEYS, 'LOOPX_WORKBENCH_TOKEN', 'CALLI_HUB_TOKEN', 'LOOCHAT_TOKEN')!r}\n"
        "def record(method, params=None):\n"
        "    with open(LOG, 'a', encoding='utf-8') as fh:\n"
        "        print(json.dumps({'method': method, 'params': params, 'home': os.getenv('CODEX_HOME'),\n"
        "                          'private_keys': [k for k in private_keys if k in os.environ]}), file=fh)\n"
        "if '--version' in sys.argv: record('version'); print('codex-cli 0.170.0'); sys.exit()\n"
        "if '--help' in sys.argv: record('help'); print('Usage: codex app-server'); sys.exit()\n"
        "record('launch', sys.argv[1:])\n"
        "for raw in sys.stdin:\n"
        "    line = raw.strip()\n"
        "    if not line:\n"
        "        continue\n"
        "    msg = json.loads(line)\n"
        "    method = msg.get('method')\n"
        "    record(method, msg.get('params'))\n"
        "    req_id = msg.get('id')\n"
        "    if req_id is None:\n"
        "        continue\n"
        "    if method == 'initialize':\n"
        "        result = {'userAgent': 'fake-codex/0.120.0'}\n"
        "    elif method in {'thread/start', 'thread/resume'}:\n"
        "        result = {'thread': {'id': 'direct-thread-1'}, 'sandbox': {'type': 'readOnly'},\n"
        "                  'model': 'gpt-5.4', 'reasoningEffort': 'medium'}\n"
        "    elif method == 'turn/start':\n"
        "        if WAIT:\n"
        "            import time\n"
        "            time.sleep(0.25)  # Hold native startup across the steering request.\n"
        "        result = {'turn': {'id': 'direct-turn-1'}}\n"
        "    elif method == 'turn/steer' and WAIT:\n"
        "        image, = msg['params']['input']\n"
        "        with open(image['path'], 'rb') as f: record('readImage', f.read().hex())\n"
        "        result = {'turnId': WAIT}\n"
        "    elif method in {'thread/name/set', 'thread/inject_items'}:\n"
        "        result = {}\n"
        "    else:\n"
        "        result = {}\n"
        "    sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'id': req_id, 'result': result}) + '\\n')\n"
        "    if WAIT and method == 'turn/start':\n"
        "        print(json.dumps({'method': 'turn/started', 'params': {'threadId': 'direct-thread-1',\n"
        "              'turn': {'id': 'direct-turn-1', 'status': 'inProgress', 'items': []}}}))\n"
        "    elif method == ('turn/steer' if WAIT else 'turn/start'):\n"
        "        turn = {'id': 'direct-turn-1', 'status': 'inProgress', 'items': []}\n"
        "        events = [] if WAIT else [('turn/started', {'turn': {**turn, 'items': []}})]\n"
        "        for n, value in enumerate(ITEMS):\n"
        "            item = {'id': str(n), 'type': 'agentMessage', **value}\n"
        "            turn['items'].append(item)\n"
        "            events += [('item/agentMessage/delta', {'itemId': str(n), 'delta': item['text']}),\n"
        "                       ('item/completed', {'item': item})]\n"
        "        events.append(('turn/completed', {'turn': {**turn, 'status': 'completed'}}))\n"
        "        for method, params in events:\n"
        "            params.update(threadId='direct-thread-1', turnId='direct-turn-1')\n"
        "            print(json.dumps({'method': method, 'params': params}))\n"
        "    sys.stdout.flush()\n",
        encoding="utf-8",
    )
    os.chmod(script, 0o755)
    return script


@pytest.mark.skipif(os.name == "nt", reason="uses executable Codex fixture")
@pytest.mark.parametrize("final_phase", ["commentary_only", "final_answer", None])
def test_oar_codex_chat_uses_completed_native_answer(tmp_path: Path, final_phase: str | None) -> None:
    commentary = "Plan.\n" + CHAT_REVIEW_OPEN_TAG + json.dumps({
        "proposals": [{"kind": "todo", "text": "intermediate candidate"}],
    }) + CHAT_REVIEW_CLOSE_TAG
    items = [{"phase": "commentary", "text": commentary}]
    if final_phase != "commentary_only":
        items.append({"text": "Ready.", **({"phase": final_phase} if final_phase else {})})
    executable = _write_fake_direct_codex_app_server(tmp_path, tmp_path / "rpc.jsonl", answer_items=items)
    client = OarSessionClient(runtime_dir=tmp_path / "oar")
    try:
        with CodexChatAgentSession.start(
            codex_bin=str(executable), work_dir=tmp_path, goal_id=None, objective="Chat", oar_client=client,
        ) as session:
            reply = session.send("Answer.")
            assert reply["message"] == ("" if final_phase == "commentary_only" else "Ready.")
            assert reply["proposals"] == []
    finally:
        client.shutdown()
        client.close_transport()


@pytest.mark.skipif(os.name == "nt", reason="uses executable Codex fixture")
@pytest.mark.parametrize("ack", ["direct-turn-1", "different-turn"])
def test_oar_live_image_reaches_existing_native_turn_without_queuing(tmp_path: Path, ack: str) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from uuid import uuid4

    input_id = str(uuid4())
    log = tmp_path / "rpc.jsonl"
    executable = _write_fake_direct_codex_app_server(tmp_path, log, image_reply_turn=ack)
    client = OarSessionClient(runtime_dir=tmp_path / "oar")
    try:
        with ThreadPoolExecutor(max_workers=1) as worker, CodexChatAgentSession.start(
            codex_bin=str(executable), work_dir=tmp_path, goal_id=None, objective="Chat", oar_client=client,
        ) as session:
            assert session._oar_session_key is not None
            reply = worker.submit(session.send, "Check this diagram")
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if log.exists() and '"turn/start"' in log.read_text():
                    break
                time.sleep(0.01)
            assert '"turn/start"' in log.read_text()
            target = session.current_turn_id
            assert target
            images = [{"data_url": "data:image/png;base64,AQID"}]
            if ack == "direct-turn-1":
                assert session.steer("", expected_turn_id=target, client_message_id=input_id, attachments=images) == target
            else:
                with pytest.raises(CodexChatAgentError) as mismatch:
                    session.steer("", expected_turn_id=target, client_message_id=input_id, attachments=images)
                assert mismatch.value.error_code == "steer_turn_mismatch"
            assert reply.result(timeout=8)["message"] == "Ready."
        rows = [json.loads(line) for line in log.read_text().splitlines()]
        assert len([r for r in rows if r["method"] == "turn/start"]) == 1
        steer, = [r["params"] for r in rows if r["method"] == "turn/steer"]
        assert steer["expectedTurnId"] == "direct-turn-1" and steer["clientUserMessageId"] == input_id
        assert [r["params"] for r in rows if r["method"] == "readImage"] == ["010203"]
        assert not Path(steer["input"][0]["path"]).exists()
    finally:
        client.shutdown()
        client.close_transport()


@pytest.mark.skipif(os.name == "nt", reason="uses executable probe fixtures")
def test_default_oar_goal_worker_dispatches_a_workspace_scoped_turn(tmp_path, monkeypatch):
    import subprocess

    quota = tmp_path / "quota"
    decision = {"ok": True, "should_run": True, "scheduler_hint": {"action": "run_now"}}
    quota.write_text(f"#!{sys.executable}\nprint({json.dumps(decision)!r})\n")
    quota.chmod(0o755)
    monkeypatch.setenv("LOOPX_BIN", str(quota))
    log = tmp_path / "native.jsonl"
    binary = _write_fake_direct_codex_app_server(tmp_path, log)
    monkeypatch.setenv("OAR_CODEX_BIN", str(binary))
    opencode = tmp_path / "opencode"
    opencode.write_text(f"#!{sys.executable}\nimport sys\nprint('opencode v2.2.7' if '--version' in sys.argv else 'OpenCode command line interface')\n")
    opencode.chmod(0o755)
    monkeypatch.setenv("OAR_OPENCODE_BIN", str(opencode))
    argv = [sys.executable, "-m", "loopx.entrypoint", "--format", "json", "opencode2-goal-worker",
            "--engine", "oar", "--goal-id", "worker-default", "--directory", str(tmp_path),
            "--state-dir", str(tmp_path / "state"), "--task-body", "Read the task", "--max-turns", "1"]
    run = subprocess.run(argv, capture_output=True, text=True, timeout=20)
    assert run.returncode == 0, run.stdout + run.stderr
    records = [json.loads(line) for line in log.read_text().splitlines()]
    assert [row["method"] for row in records].count("turn/start") == 1
    result = json.loads(run.stdout)["result"]
    assert (result["runtimeId"], result["turns"], result["sessionId"], result["lastText"]) == (
        "codex", 1, "direct-thread-1", "Ready.",
    )
    first_turn, = [row for row in records if row["method"] == "turn/start"]
    assert "Read the task" in str(first_turn["params"])
    launch_args = next(row["params"] for row in records if row["method"] == "launch")
    assert 'sandbox_mode="workspace-write"' in launch_args
    assert 'approval_policy="never"' in launch_args

    # A saved native session keeps its original runtime on upgrade.
    state_file, = (tmp_path / "state").glob("*.json")
    saved = json.loads(state_file.read_text())
    saved["runtimeId"] = "opencode"
    state_file.write_text(json.dumps(saved))
    resumed = subprocess.run(argv, capture_output=True, text=True, timeout=20)
    assert resumed.returncode == 0, resumed.stdout + resumed.stderr
    assert json.loads(resumed.stdout)["result"]["runtimeId"] == "opencode"
    mismatch = subprocess.run([*argv, "--runtime", "codex"], capture_output=True, text=True, timeout=20)
    assert mismatch.returncode == 1 and "belongs to 'opencode'" in mismatch.stdout
    assert json.loads(state_file.read_text())["nativeSessionId"] == result["sessionId"]


def test_codex_chat_defaults_to_direct_app_server_without_explicit_oar_opt_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    log_path = tmp_path / "direct-default.jsonl"
    executable = _write_fake_direct_codex_app_server(tmp_path, log_path)
    monkeypatch.setenv("LOOPX_EXECUTION_ENGINE", "oar")
    monkeypatch.delenv("LOOPX_OAR_CODEX_CHAT", raising=False)
    monkeypatch.setattr(
        "loopx.chat.oar_codex_chat._codex_binary_supports_oar",
        lambda *_args, **_kwargs: pytest.fail("default Codex chat must not probe OAR without opt-in"),
    )
    monkeypatch.setattr(
        "loopx.chat.oar_codex_chat.default_oar_client",
        lambda: pytest.fail("default Codex chat must not wake OAR daemon without opt-in"),
    )
    base: dict[str, object] = {
        "resolved_binary": str(executable),
        "selected_sandbox": "read-only",
        "permissions_profile": None,
        "worker_identity": None,
        "dynamic_tools": None,
        "api_transport": None,
        "retain_transport": False,
        "provider_override": "",
        "read_only_review": False,
        "metadata_review_context": None,
        "answer_review_context": None,
        "owner_git_write": False,
        "codex_home": None,
        "compatibility_catalog_path": None,
        "fork_thread_id": None,
        "account_runtime_root": None,
        "host_config": None,
        "execution_mode": False,
        "has_history_import": False,
        "oar_client": None,
    }
    assert is_ordinary_oar_codex_chat_eligible(**base) is False  # type: ignore[arg-type]
    assert is_ordinary_oar_codex_chat_eligible(**{**base, "oar_scripted_turns": [{"text": "ok"}]}) is True  # type: ignore[arg-type]

    session = CodexChatAgentSession.start(
        codex_bin=str(executable),
        work_dir=tmp_path,
        goal_id=None,
        objective="Default direct app-server",
    )
    try:
        assert session._oar_session_key is None
        assert session.process is not None
        assert session.thread_id == "direct-thread-1"
    finally:
        session.close()


@pytest.mark.parametrize("probe_failure", ["transport", "socket_timeout", "unavailable"])
def test_new_codex_chat_uses_recovered_oar_without_process_restart(tmp_path, monkeypatch, probe_failure):
    executable = _write_fake_direct_codex_app_server(tmp_path, tmp_path / "native.jsonl")
    monkeypatch.setenv("LOOPX_EXECUTION_ENGINE", "oar")
    monkeypatch.setenv("LOOPX_OAR_CODEX_CHAT", "1")
    client = OarSessionClient(runtime_dir=tmp_path / "oar")
    monkeypatch.setattr("loopx.hosts.oar_client._DEFAULT_CLIENT", client)
    real_probe = client.probe_runtime
    attempts = []

    def probe(*args, **kwargs):
        attempts.append(kwargs["executable_path"])
        if len(attempts) == 1:
            if probe_failure == "transport":
                raise OarHostError("host_unavailable", "test host restarting", failure_kind="transport_lost")
            if probe_failure == "socket_timeout":
                raise TimeoutError("test probe transport timed out")
            return {"available": False}
        return real_probe(*args, **kwargs)

    monkeypatch.setattr(client, "probe_runtime", probe)
    try:
        for expected_shared in (False, True, True):
            session = CodexChatAgentSession.start(
                codex_bin=str(executable), work_dir=tmp_path, goal_id=None, objective="Ordinary chat",
            )
            try:
                assert (session._oar_session_key is not None) == expected_shared
            finally:
                session.close()
        assert attempts == [str(executable)] * 2
    finally:
        client.shutdown()
        client.close_transport()


@pytest.mark.parametrize("home_variable", [None, "CODEX_HOME", "LOOPX_CHAT_CODEX_HOME"])
def test_project_codex_chat_routes_its_bound_account_on_open_and_resume(tmp_path, monkeypatch, home_variable):
    from loopx.capabilities.native_chat.project_context import ChatProjectContexts
    from loopx.capabilities.steward_memory.runtime import OPENVIKING_SCRUB_ENV_KEYS
    from loopx.chat.runtime import ChatRuntimeController
    from loopx.chat.store import ChatSessionStore

    workspace = tmp_path / "notes"
    workspace.mkdir()
    log = tmp_path / "native.jsonl"
    executable = _write_fake_direct_codex_app_server(tmp_path, log)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.delenv("LOOPX_CHAT_CODEX_HOME", raising=False)
    monkeypatch.setenv("LOOPX_EXECUTION_ENGINE", "oar")
    monkeypatch.setenv("LOOPX_OAR_CODEX_CHAT", "1")
    for key in OPENVIKING_SCRUB_ENV_KEYS:
        monkeypatch.setenv(key, "private-test-marker")
    if home_variable is None:
        monkeypatch.setenv("LOOPX_WORKBENCH_TOKEN", "private-test-marker")
        monkeypatch.setenv("CALLI_HUB_TOKEN", "private-test-marker")
        monkeypatch.setenv("LOOCHAT_TOKEN", "private-test-marker")
    home = tmp_path / (".codex" if home_variable is None else "isolated-account")
    if home_variable:
        monkeypatch.setenv(home_variable, str(home))
    contexts = ChatProjectContexts([workspace], workspace_grant="workspace_read", filesystem_scope="host_default")
    project_ref = contexts.available()[0]["project_ref"]
    client = OarSessionClient(runtime_dir=tmp_path / "oar")
    monkeypatch.setattr("loopx.hosts.oar_client._DEFAULT_CLIENT", client)
    store = ChatSessionStore(tmp_path / "runtime")
    try:
        for mode in ["new", "resume_latest"]:
            with closing(ChatRuntimeController(store=store, codex_bin=str(executable), project_contexts=contexts)) as runtime:
                with monkeypatch.context() as ambient:
                    ambient.setenv("CODEX_HOME", str(tmp_path / "different-account"))
                    session, resumed = runtime.open_session(goal_id=None, agent_id="codex", work_dir=workspace,
                        objective="Ordinary project", mode=mode, project_ref=project_ref)
                assert resumed == (mode == "resume_latest")
                assert session["upstream_thread_id"] == "direct-thread-1"
                assert session["codex_home"] == str(home)
                shared = home_variable is None and mode == "new"
                assert (runtime.adapters[session["session_id"]].session._oar_session_key is not None) == shared
                if shared:
                    assert [row["native_session_id"] for row in client.list_sessions()["sessions"]] == ["direct-thread-1"]
        events = [json.loads(line) for line in log.read_text().splitlines()]
        assert not any(set(event["private_keys"]).intersection(OPENVIKING_SCRUB_ENV_KEYS) for event in events)
        if home_variable is None:
            assert any(event["method"] == "help" for event in events)
            # Initial discovery and OAR spawn both strip the managed host tokens.
            assert all(not event["private_keys"] for event in events if event["method"] in {"help", "version", "thread/start"})
        opens = [(event["method"], event["home"]) for event in events
                 if event["method"] in {"thread/start", "thread/resume"}]
        assert opens == [("thread/start", str(home)), ("thread/resume", str(home))]
    finally:
        client.shutdown()
        client.close_transport()


def test_codex_app_server_adapter_start_oar_empty_history_and_direct_fallback_for_history_import(
    tmp_path: Path,
) -> None:
    client = _scripted_client(tmp_path)
    try:
        # 1) Fresh session with empty history starts cleanly over OAR without crashing
        # in _restore_native_history / materialize_codex_thread.
        adapter = CodexAppServerAdapter.start(
            codex_bin="codex",
            work_dir=tmp_path,
            goal_id="goal-adapter-oar",
            objective="Fresh ordinary session via adapter",
            history=[],
            oar_client=client,
            oar_runtime_id="scripted",
            oar_scripted_turns=[{"text": "Adapter OAR reply."}],
        )
        try:
            assert adapter.session._oar_session_key is not None
            assert adapter.session.process is None
            assert adapter.healthcheck() is True
            events: list[tuple[str, dict[str, object]]] = []
            reply = adapter.start_turn(
                "Ping via adapter.",
                lambda kind, payload: events.append((kind, payload)),
            )
            assert reply["message"] == "Adapter OAR reply."
        finally:
            adapter.close_session()

        # 2) Resumed session also starts cleanly over OAR and preserves thread_id.
        resumed = CodexAppServerAdapter.start(
            codex_bin="codex",
            work_dir=tmp_path,
            goal_id="goal-adapter-resume",
            objective="Resumed ordinary session via adapter",
            resume_thread_id="resumed-thread-99",
            oar_client=client,
            oar_runtime_id="scripted",
            oar_scripted_turns=[{"text": "Resumed reply."}],
        )
        try:
            assert resumed.session._oar_session_key is not None
            assert resumed.upstream_thread_id == "resumed-thread-99"
        finally:
            resumed.close_session()

        # 3) Non-empty imported history falls back cleanly to direct codex app-server
        # so thread/inject_items succeeds instead of crashing with process=None.
        rpc_log = tmp_path / "direct_rpc.jsonl"
        fake_codex = _write_fake_direct_codex_app_server(tmp_path, rpc_log)
        imported = CodexAppServerAdapter.start(
            codex_bin=str(fake_codex),
            work_dir=tmp_path,
            goal_id="goal-adapter-history",
            objective="Session with imported history",
            history=[
                {"role": "user", "content": "Earlier user prompt"},
                {"role": "assistant", "content": "Earlier assistant reply"},
            ],
            oar_client=client,
            oar_runtime_id="scripted",
        )
        try:
            assert imported.session._oar_session_key is None
            assert imported.session.process is not None
            assert not any("LOOPX_EFFECT_RUNTIME_TRANSPORT" in arg for arg in imported.session.process.args)
            assert imported.upstream_thread_id == "direct-thread-1"
        finally:
            imported.close_session()

        recorded = [
            json.loads(line)
            for line in rpc_log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        methods = [row["method"] for row in recorded]
        assert "thread/name/set" in methods
        assert "thread/inject_items" in methods
        injected = next(row for row in recorded if row["method"] == "thread/inject_items")
        assert len(injected["params"]["items"]) == 2
    finally:
        client.shutdown()
        client.close_transport()


def test_managed_native_turn_options_reach_the_direct_codex_host(tmp_path: Path) -> None:
    rpc_log = tmp_path / "native.jsonl"
    adapter = CodexAppServerAdapter.start(
        codex_bin=str(_write_fake_direct_codex_app_server(tmp_path, rpc_log)),
        work_dir=tmp_path, goal_id="managed", objective="Read the source",
        requires_native_turn_options=True, oar_client=object(), hard_timeout_sec=5,
    )
    policy = {"type": "readOnly", "networkAccess": False}
    try:
        args = adapter.session.process.args
        override = 'shell_environment_policy.set.LOOPX_EFFECT_RUNTIME_TRANSPORT="stdio"'
        assert (("-c", override) in zip(args, args[1:])) == (os.name == "posix")
        adapter.session._launch_guard = nullcontext
        reply = adapter.start_native_task_turn("Read the source.", lambda *_: None, policy)
        assert reply["message"] == "Ready."
        calls = [json.loads(line) for line in rpc_log.read_text().splitlines()]
        turn = next(call["params"] for call in calls if call["method"] == "turn/start")
        assert turn["sandboxPolicy"] == policy
    finally:
        adapter.close_session()


def test_ordinary_oar_chat_rejects_unsupported_turn_options_before_publication(tmp_path: Path) -> None:
    client = _scripted_client(tmp_path)
    adapter = CodexAppServerAdapter.start(
        codex_bin="codex", work_dir=tmp_path, goal_id="ordinary", objective="Read the source",
        oar_client=client, oar_runtime_id="scripted", oar_scripted_turns=[{"text": "Ready."}],
    )
    events = []
    try:
        with pytest.raises(CodexChatAgentError) as exc:
            adapter.session.send("Read the source.", sandbox_policy={"type": "readOnly", "networkAccess": False},
                                 on_event=lambda kind, _payload: events.append(kind))
        assert exc.value.error_code == "unsupported_configuration"
        assert events == []
        assert adapter.start_turn("Continue.", lambda *_: None)["message"] == "Ready."
    finally:
        adapter.close_session()
        client.shutdown()
        client.close_transport()


@pytest.mark.parametrize("native_exit", [False, True])
def test_codex_oar_healthcheck_detects_a_lost_native_session(tmp_path: Path, native_exit: bool) -> None:
    client = _scripted_client(tmp_path)
    adapter = CodexAppServerAdapter.start(
        codex_bin="codex",
        work_dir=tmp_path,
        goal_id="goal-chat-health",
        objective="Recover a lost native session",
        oar_client=client,
        oar_runtime_id="scripted",
        oar_scripted_turns=[{"exitCode": 2}],
    )
    try:
        assert adapter.healthcheck() is True
        session_key = adapter.session._oar_session_key
        assert session_key is not None
        if native_exit:
            with pytest.raises(CodexChatAgentError):
                adapter.start_turn("Exit the native runtime.", lambda *_: None)
        else:
            client.close_session(session_key)
        assert adapter.healthcheck() is False
    finally:
        adapter.close_session()
        client.shutdown()
        client.close_transport()


def test_codex_oar_native_inventory_readbacks_remain_unverified(tmp_path: Path) -> None:
    client = _scripted_client(tmp_path)
    adapter = CodexAppServerAdapter.start(
        codex_bin="codex",
        work_dir=tmp_path,
        goal_id="goal-chat-inventory",
        objective="Keep unsupported native readback out of recovery evidence",
        oar_client=client,
        oar_runtime_id="scripted",
    )
    try:
        assert adapter.healthcheck() is True
        with pytest.raises(CodexChatAgentError) as exc_info:
            adapter.steering_delivery_readback("oar-turn-unverified")
        assert exc_info.value.error_code == "unsupported_configuration"
        assert adapter.completed_work_observation(
            thread_ids=[adapter.upstream_thread_id], turn_id="oar-turn-unverified",
        ) is None
        assert adapter.answer_review_replaceable() is False
        assert not adapter.session._response_waiters
    finally:
        adapter.close_session()
        client.shutdown()
        client.close_transport()


@pytest.mark.parametrize(
    ("observed", "confirmed"),
    [
        ({"model": "selected-model", "effort": "high"}, True),
        ({}, False),
        ({"model": "selected-model"}, False),
        ({"effort": "high"}, False),
        ({"model": "different-model", "effort": "high"}, False),
    ],
)
def test_codex_oar_model_confirmation_requires_observed_settings(
    tmp_path: Path, observed: dict[str, str], confirmed: bool,
) -> None:
    class OpenClient:
        def open_session(self, _params: object, **_kwargs: object) -> dict[str, object]:
            return {"session_key": "settings-session", "native_session_id": "settings-thread", **observed}

        def close_session(self, _session_key: str, *, existing_host_only=False) -> dict[str, object]:
            return {"closed": True}

    adapter = CodexAppServerAdapter.start(
        codex_bin="codex",
        work_dir=tmp_path,
        goal_id="goal-chat-settings",
        objective="Confirm the native model before sending",
        model="selected-model",
        reasoning_effort="high",
        oar_client=OpenClient(),
    )
    try:
        if confirmed:
            assert observed_model_settings(
                adapter, requested_model="selected-model", requested_effort="high",
            )["agent_reasoning_effort"] == "high"
        else:
            with pytest.raises(CodexChatAgentError) as exc_info:
                observed_model_settings(adapter, requested_model="selected-model", requested_effort="high")
            assert exc_info.value.error_code == "unsupported_configuration"
    finally:
        adapter.close_session()


@pytest.mark.parametrize("terminal", [
    {"kind": "handled", "disposition": {}},
    {"kind": "ended"},
])
def test_codex_chat_oar_requires_a_completed_turn_before_publishing(
    tmp_path: Path, terminal: dict[str, object],
) -> None:
    class IncompleteClient:
        def open_session(self, *_args, **_kwargs):
            return {"session_key": "fixture-key", "native_session_id": "fixture-thread"}

        def prompt_stream(self, *_args, on_event, **_kwargs):
            on_event({"kind": "text_delta", "text": "Partial reply."})
            return terminal

        def close_session(self, _key, *, existing_host_only=False):
            pass

    adapter = CodexAppServerAdapter.start(
        codex_bin="codex", work_dir=tmp_path, goal_id="fixture", objective="Check completion",
        oar_client=IncompleteClient(),
    )
    events = []
    try:
        with pytest.raises(CodexChatAgentError) as exc:
            adapter.start_turn("Status", lambda kind, _payload: events.append(kind))
        assert exc.value.error_code == "protocol_error"
        assert "answer.final" not in events
    finally:
        adapter.close_session()


def test_codex_chat_oar_forwards_text_and_image_attachments(tmp_path: Path) -> None:
    client = _scripted_client(tmp_path)
    png_bytes = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
    )
    txt_bytes = b"important attachment body\nline two"
    attachments = [
        {
            "name": "notes.txt",
            "mime_type": "text/plain",
            "size": len(txt_bytes),
            "data_url": f"data:text/plain;base64,{base64.b64encode(txt_bytes).decode('ascii')}",
        },
        {
            "name": "pixel.png",
            "mime_type": "image/png",
            "size": len(png_bytes),
            "data_url": f"data:image/png;base64,{base64.b64encode(png_bytes).decode('ascii')}",
        },
    ]

    adapter = CodexAppServerAdapter.start(
        codex_bin="codex",
        work_dir=tmp_path,
        goal_id="goal-chat-attach",
        objective="Forward attachments over OAR",
        oar_client=client,
        oar_runtime_id="scripted",
        oar_scripted_turns=[{"echoAttachments": True}],
    )
    try:
        events: list[tuple[str, dict[str, object]]] = []
        reply = adapter.start_turn_with_attachments(
            "Inspect both attachments.",
            lambda kind, payload: events.append((kind, payload)),
            attachments,
        )
        echoed = json.loads(str(reply["message"]))
        decoded_input = base64.b64decode(echoed["inputBase64"]).decode("utf-8")
        assert "notes.txt" in decoded_input
        assert "important attachment body" in decoded_input
        assert echoed["images"] == [
            {"exists": True, "size": len(png_bytes), "mediaType": "image/png"}
        ]
    finally:
        adapter.close_session()
        client.shutdown()
        client.close_transport()


def test_codex_chat_oar_inactivity_timeout_resets_on_stream_events_and_aborts_on_silence(
    tmp_path: Path,
) -> None:
    client = _scripted_client(tmp_path)
    session = CodexChatAgentSession.start(
        codex_bin="codex",
        work_dir=tmp_path,
        goal_id="goal-chat-idle-timeout",
        objective="Verify inactivity timeout semantics",
        idle_timeout_sec=0.35,
        hard_timeout_sec=5.0,
        oar_client=client,
        oar_runtime_id="scripted",
        oar_scripted_turns=[
            # Total duration ~480ms exceeds idle_timeout_sec (350ms), but each
            # chunk arrives every 120ms so inactivity deadline keeps resetting.
            {"chunks": ["one ", "two ", "three ", "four"], "chunkDelayMs": 120},
            # Silent turn stays quiet longer than idle_timeout_sec and must abort.
            {"delayMs": 3_000, "text": "too late"},
        ],
    )
    try:
        reply = session.send("Stream slowly.")
        assert reply["message"] == "one two three four"

        started = time.monotonic()
        with pytest.raises(CodexChatTimeoutError) as exc_info:
            session.send("Go silent.")
        elapsed = time.monotonic() - started
        assert exc_info.value.error_code == "idle_timeout"
        assert elapsed < 2.0
    finally:
        session.close()
        client.shutdown()
        client.close_transport()


def test_codex_chat_oar_holds_turn_start_guard_across_prompt_dispatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _scripted_client(tmp_path)
    guard_active = False
    guard_state_at_send: list[bool] = []
    orig_open_dedicated = client._open_dedicated_socket

    class _SpySocket:
        def __init__(self, inner: object) -> None:
            self._inner = inner

        def sendall(self, data: bytes) -> None:
            guard_state_at_send.append(guard_active)
            return self._inner.sendall(data)  # type: ignore[attr-defined]

        def __getattr__(self, name: str) -> object:
            return getattr(self._inner, name)

    def _wrapped_open_dedicated(timeout: float) -> tuple[object, object]:
        endpoint, sock = orig_open_dedicated(timeout)
        return endpoint, _SpySocket(sock)

    monkeypatch.setattr(client, "_open_dedicated_socket", _wrapped_open_dedicated)

    @contextmanager
    def _turn_fence() -> Iterator[None]:
        nonlocal guard_active
        guard_active = True
        try:
            yield
        finally:
            guard_active = False

    session = CodexChatAgentSession.start(
        codex_bin="codex",
        work_dir=tmp_path,
        goal_id="goal-chat-fence",
        objective="Verify turn launch fence held during dispatch",
        oar_client=client,
        oar_runtime_id="scripted",
        oar_scripted_turns=[{"text": "Fenced reply."}],
    )
    try:
        reply = session.send("Run fenced turn.", turn_start_guard=_turn_fence)
        assert reply["message"] == "Fenced reply."
        assert guard_state_at_send == [True]
        assert guard_active is False
    finally:
        session.close()
        client.shutdown()
        client.close_transport()


def test_codex_chat_oar_steer_enforces_expected_turn_id_and_rejects_stale_targets(
    tmp_path: Path,
) -> None:
    client = _scripted_client(tmp_path)
    session = CodexChatAgentSession.start(
        codex_bin="codex",
        work_dir=tmp_path,
        goal_id="goal-chat-steer",
        objective="Verify expected turn identity on steering",
        oar_client=client,
        oar_runtime_id="scripted",
        oar_scripted_turns=[{"delayMs": 4_000, "text": "Delayed turn."}],
    )
    try:
        caught: list[BaseException] = []

        def _run_turn() -> None:
            try:
                session.send("Start long turn.")
            except BaseException as exc:  # pragma: no cover - captured for assertion
                caught.append(exc)

        worker = threading.Thread(target=_run_turn)
        worker.start()
        deadline = time.monotonic() + 3.0
        while not session.current_turn_id and time.monotonic() < deadline:
            time.sleep(0.02)
        active_turn_id = session.current_turn_id
        assert active_turn_id
        # Give OAR host a brief moment to register the in-flight prompt.
        time.sleep(0.15)

        # Wrong turn ID fails closed with steer_turn_mismatch.
        with pytest.raises(CodexChatAgentError) as mismatch_exc:
            session.steer("wrong target", expected_turn_id="oar-turn-stale-999")
        assert mismatch_exc.value.error_code == "steer_turn_mismatch"

        # A delayed stop from the previous turn cannot interrupt this prompt.
        session.interrupt("oar-turn-stale-999")
        assert session._oar_session_key is not None
        with pytest.raises(OarHostError) as stale_abort:
            client.abort(session._oar_session_key, expected_turn_id="oar-turn-stale-999")
        assert stale_abort.value.code == "oar_turn_mismatch"

        # Matching active turn ID succeeds and returns exact confirmed turn_id.
        confirmed = session.steer("focus on edge cases", expected_turn_id=active_turn_id)
        assert confirmed == active_turn_id

        session.interrupt()
        worker.join(timeout=10.0)
        assert not worker.is_alive()
        assert caught and isinstance(caught[0], CodexChatAgentError)

        # Once the turn finishes, steering with the old turn ID must fail closed
        # both locally and even if local current_turn_id were stale vs hub state.
        with pytest.raises(CodexChatAgentError) as finished_exc:
            session.steer("too late", expected_turn_id=active_turn_id)
        assert finished_exc.value.error_code == "steer_turn_mismatch"

        session.current_turn_id = active_turn_id
        try:
            with pytest.raises(CodexChatAgentError) as hub_mismatch_exc:
                session.steer("stale vs hub", expected_turn_id=active_turn_id)
            assert hub_mismatch_exc.value.error_code == "steer_turn_mismatch"
        finally:
            session.current_turn_id = ""
    finally:
        session.close()
        client.shutdown()
        client.close_transport()


def test_chat_stream_keeps_child_text_out_of_parent_answer(tmp_path: Path) -> None:
    class ChatClient:
        def open_session(self, *_args, **_kwargs):
            return {"session_key": "fixture-key", "native_session_id": "root"}

        def prompt_stream(self, *_args, on_event, **_kwargs):
            assert _kwargs["timeout"] is None
            for session_id, path, text in (
                ("child", [], "Child session reply. "),
                ("root", ["worker"], "Nested agent reply. "),
                ("root", [], "Root answer."),
            ):
                on_event({"kind": "text_delta", "sessionId": session_id, "agentPath": path, "text": text})
            return {"kind": "ended", "outcome": {"kind": "completed"}, "text": "Root answer."}

        def close_session(self, _key, *, existing_host_only=False):
            pass

    adapter = CodexAppServerAdapter.start(
        codex_bin="codex", work_dir=tmp_path, goal_id="fixture", objective="Check answer",
        oar_client=ChatClient(),
    )
    events = []
    try:
        response = adapter.start_turn("Status", lambda kind, data: events.append((kind, data)))
        assert response["message"] == "Root answer."
        assert "".join(data["text"] for kind, data in events if kind == "answer.delta") == "Root answer."
    finally:
        adapter.close_session()


def test_codex_chat_retire_missing_session_while_host_still_lists_it(tmp_path: Path) -> None:
    class MissingClient:
        def open_session(self, *_args, **_kwargs):
            return {"session_key": "fixture-key", "native_session_id": "root"}

        def prompt_stream(self, *_args, **_kwargs):
            return {"kind": "rejected", "code": "session_not_found"}

        def session_telemetry(self, key, *, status_only, timeout):
            assert key == "fixture-key" and status_only and timeout == 5.0
            return {"session_key": key, "status": {"kind": "idle"}}

        def close_session(self, _key, *, existing_host_only=False):
            pass

    adapter = CodexAppServerAdapter.start(
        codex_bin="codex", work_dir=tmp_path, goal_id="fixture",
        objective="Recover session", oar_client=MissingClient(),
    )
    try:
        assert adapter.healthcheck()
        with pytest.raises(CodexChatAgentError, match="rejected prompt"):
            adapter.start_turn("Continue", lambda *_: None)
        assert not adapter.healthcheck()
    finally:
        adapter.close_session()


@pytest.mark.parametrize(
    ("flag", "value", "expected_msg"),
    [
        ("--max-turns", "0", "--max-turns must be a positive integer"),
        ("--max-duration-minutes", "0", "--max-duration-minutes must be a positive number"),
    ],
)
def test_oar_goal_worker_cli_preserves_explicit_zero_budgets_and_rejects_before_quota_probe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    flag: str,
    value: str,
    expected_msg: str,
) -> None:
    probe_marker = tmp_path / "quota-probe-called.txt"
    fake_loopx = tmp_path / "fake-loopx.py"
    fake_loopx.write_text(
        f"#!{sys.executable}\n"
        f"from pathlib import Path\n"
        f"Path({str(probe_marker)!r}).write_text('called', encoding='utf-8')\n"
        "print('{\"action\":\"terminate\",\"reason\":\"fixture\"}')\n",
        encoding="utf-8",
    )
    os.chmod(fake_loopx, 0o755)
    monkeypatch.setenv("LOOPX_BIN", str(fake_loopx))
    monkeypatch.setenv("LOOPX_OAR_ALLOW_SCRIPTED_RUNTIME", "1")

    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command")
    register_opencode2_goal_worker_command(sub)
    parsed = parser.parse_args(
        [
            "opencode2-goal-worker",
            "--engine",
            "oar",
            "--runtime",
            "scripted",
            "--goal-id",
            "goal-zero-budget",
            "--directory",
            str(tmp_path),
            "--state-dir",
            str(tmp_path / "state"),
            flag,
            value,
        ]
    )
    parsed.format = "json"
    parsed.registry = None

    outputs: list[dict[str, object]] = []
    rc = handle_opencode2_goal_worker_command(
        parsed, lambda payload, _fmt, _r: outputs.append(payload)
    )
    assert rc == 1
    assert outputs and outputs[0]["ok"] is False
    assert expected_msg in json.dumps(outputs[0])
    assert not probe_marker.exists(), "explicit zero budget must be rejected before quota probing"


def test_codex_chat_security_shell_separation_blocks_every_high_isolation_hook(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.chat.oar_codex_chat import (
        CodexChatSecurityShellRequirements,
        OAR_CODEX_CHAT_UPSTREAM_BLOCKERS,
        select_codex_chat_backend,
    )

    monkeypatch.setenv("LOOPX_OAR_CODEX_CHAT", "1")
    monkeypatch.setattr(
        "loopx.chat.oar_codex_chat._codex_binary_supports_oar",
        lambda *_a, **_kw: True,
    )

    ordinary = CodexChatSecurityShellRequirements(selected_sandbox="read-only")
    assert ordinary.blocking_reasons() == ()
    route = select_codex_chat_backend(ordinary, resolved_binary="codex")
    assert route.uses_oar is True
    assert route.requires_security_shell is False

    # Opt-in disabled keeps ordinary Codex Chat on direct app-server with explicit upstream blockers.
    monkeypatch.delenv("LOOPX_OAR_CODEX_CHAT", raising=False)
    default_route = select_codex_chat_backend(ordinary, resolved_binary="codex")
    assert default_route.uses_oar is False
    assert default_route.requires_security_shell is False
    assert "oar_opt_in_not_enabled" in default_route.reasons
    for blocker in OAR_CODEX_CHAT_UPSTREAM_BLOCKERS:
        assert blocker in default_route.reasons

    # Every high-isolation / native-only requirement MUST stay on direct app-server
    # even when LOOPX_OAR_CODEX_CHAT=1 and an explicit oar_client is supplied.
    monkeypatch.setenv("LOOPX_OAR_CODEX_CHAT", "1")
    client = _scripted_client(tmp_path)
    try:
        cases = [
            ("permissions_profile", {"permissions_profile": "workspace_only"}),
            ("worker_identity_setpriv", {"worker_identity": object()}),
            ("owner_git_write", {"owner_git_write": True}),
            ("custom_codex_home", {"codex_home": tmp_path / "custom-home"}),
            ("unsupported_sandbox", {"selected_sandbox": "danger-full-access"}),
            ("codex_auth_transport", {"api_transport": object()}),
            ("codex_auth_transport", {"retain_transport": True}),
            ("provider_override", {"provider_override": "custom-provider"}),
            ("compatibility_catalog", {"compatibility_catalog_path": tmp_path / "catalog.json"}),
            ("host_config", {"host_config": {"service_tier": "fast"}}),
            ("dynamic_tools", {"dynamic_tools": [{"name": "read_ctx"}]}),
            ("review_mode", {"read_only_review": True}),
            ("review_mode", {"metadata_review_context": {"workspace_path": str(tmp_path)}}),
            ("review_mode", {"answer_review_context": {"workspace_path": str(tmp_path)}}),
            ("fork_thread", {"fork_thread_id": "thread-1"}),
            ("execution_mode", {"execution_mode": True}),
            ("history_import", {"has_history_import": True}),
            ("native_turn_options", {"requires_native_turn_options": True}),
        ]
        for expected_reason, overrides in cases:
            req = CodexChatSecurityShellRequirements(
                selected_sandbox=str(overrides.pop("selected_sandbox", "read-only")),
                **overrides,  # type: ignore[arg-type]
            )
            isolated = select_codex_chat_backend(
                req,
                resolved_binary="codex",
                oar_client=client,
                oar_scripted_turns=[{"text": "never"}],
            )
            assert isolated.uses_oar is False, expected_reason
            assert isolated.requires_security_shell is True, expected_reason
            assert expected_reason in isolated.reasons, (expected_reason, isolated.reasons)

        # OAR-backed CodexAppServerAdapter fails closed on direct app-server readback helpers.
        adapter = CodexAppServerAdapter.start(
            codex_bin="codex",
            work_dir=tmp_path,
            goal_id="goal-readback-guard",
            objective="Guard readback",
            oar_client=client,
            oar_runtime_id="scripted",
            oar_scripted_turns=[{"text": "ok"}],
        )
        try:
            assert adapter.uses_oar_backend is True
            assert adapter.completed_work_observation(
                thread_ids=[adapter.upstream_thread_id], turn_id="turn-1"
            ) is None
            assert adapter.answer_review_replaceable() is False
            with pytest.raises(CodexChatAgentError) as exc:
                adapter.steering_delivery_readback("turn-1")
            assert exc.value.error_code == "unsupported_configuration"
        finally:
            adapter.close_session()
    finally:
        client.shutdown()
        client.close_transport()
