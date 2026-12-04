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
from loopx.chat_agent import CodexChatAgentError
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

    assert len(OAR_TURN_RUNTIME_CHOICES) == 16
    assert normalize_oar_turn_runtime_id("agy") == "antigravity"
    assert normalize_oar_turn_runtime_id("cursor-cli") == "cursor"
    assert normalize_oar_turn_runtime_id("pi_durable") == "pi-durable"
    with pytest.raises(ValueError, match="Unsupported OAR runtime"):
        normalize_oar_turn_runtime_id("unknown-runtime-xyz")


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
        req1 = _request()
        res1 = run_oar_turn_host(
            req1,
            runtime_id="scripted",
            runtime_root=runtime_root,
            project=project,
            oar_client=client,
            oar_scripted_turns=[{"text": valid_answer}],
        )
        assert res1["result_kind"] == "validated_progress"
        first_session_id = str(res1["session"]["session_id"])
        assert first_session_id

        # 2) Resume reuses persisted native session id.
        req2 = _request()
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
        assert res2["session"]["session_id"] == first_session_id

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

        with pytest.raises(FirstPartyHostRuntimeRejected):
            run_oar_turn_host(
                _request(),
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
                _request(),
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
    assert by_id["kimi"]["available"] is True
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


def test_oar_daemon_windows_job_object_containment_lifecycle() -> None:
    events: list[tuple[str, object]] = []

    class _FakeJob:
        name = "Local\\LoopXHost-00000000000000000000000000000001"

        def assign(self, proc: Any) -> None:
            events.append(("assign", proc.pid))

        def finish(self) -> None:
            events.append(("finish", self.name))

        def __exit__(self, *exc: object) -> None:
            events.append(("exit", self.name))

    class _FakeProc:
        pid = 424242

    win_containment = _OarDaemonContainment(
        platform_name="nt",
        windows_job_factory=_FakeJob,
    )
    assert win_containment.mode == "windows_job_object"
    kwargs = win_containment.popen_kwargs()
    assert "creationflags" in kwargs
    assert "start_new_session" not in kwargs

    win_containment.attach(_FakeProc())  # type: ignore[arg-type]
    assert events == [("assign", 424242)]

    win_containment.terminate_and_close()
    assert events == [
        ("assign", 424242),
        ("finish", _FakeJob.name),
        ("exit", _FakeJob.name),
    ]

    # Readiness snapshot reports active platform containment mode.
    readiness = collect_oar_runtime_readiness()
    assert readiness["process_containment"] in {"windows_job_object", "posix_process_group"}
