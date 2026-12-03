"""End-to-end Phase 2 tests for OAR-backed DSH, ACP, Codex, and doctor surfaces."""
from __future__ import annotations

import json
import queue
import threading
import time
from pathlib import Path

import pytest

from loopx.chat import acp as chat_acp
from loopx.chat import dsh as chat_dsh
from loopx.chat_agent import CodexChatAgentError
from loopx.control_plane.turn_driver import host_failure
from loopx.doctor import render_doctor_markdown
from loopx.hosts.dsh import turn_host_adapter
from loopx.hosts.dsh.host_failure_map import classify_dsh_failure
from loopx.hosts.oar_client import (
    OarHostError,
    OarSessionClient,
    collect_oar_runtime_readiness,
)


def _scripted_client(tmp_path: Path) -> OarSessionClient:
    return OarSessionClient(
        runtime_dir=tmp_path / "oar-host",
        idle_ms=30_000,
        allow_scripted_runtime=True,
    )


def test_dsh_chat_adapter_streams_reuses_session_and_supports_native_abort(tmp_path: Path) -> None:
    client = _scripted_client(tmp_path)
    opened = client.open_session(
        {
            "runtimeId": "scripted",
            "cwd": str(tmp_path),
            "permissionMode": "read_only",
            "scriptedTurns": [
                {"chunks": ["Hel", "lo ", "DSH!"]},
                {"text": "Second turn on same session."},
                {"delayMs": 5_000, "text": "Should be aborted."},
            ],
        }
    )
    adapter = chat_dsh.DshChatAdapter(
        work_dir=tmp_path,
        session_id="dsh-chat-e2e",
        objective="Steward DSH E2E",
        provider="deepseek-official",
        model="deepseek-reasoner",
        reasoning_effort="high",
        oar_client=client,
    )
    adapter._oar_session_key = str(opened["session_key"])
    assert adapter.capabilities()["streaming"] is True
    assert adapter.capabilities()["interrupt"] is True

    events_1: list[tuple[str, dict[str, object]]] = []
    events_2: list[tuple[str, dict[str, object]]] = []
    try:
        answer_1 = adapter.start_turn(
            "Greet me.",
            lambda kind, payload: events_1.append((kind, payload)),
        )
        assert answer_1["message"] == "Hello DSH!"
        assert any(kind == "answer.delta" for kind, _ in events_1)
        assert any(
            kind == "answer.final"
            and isinstance(payload.get("response"), dict)
            and payload["response"].get("message") == "Hello DSH!"
            for kind, payload in events_1
        )

        answer_2 = adapter.start_turn(
            "Follow up.",
            lambda kind, payload: events_2.append((kind, payload)),
        )
        assert answer_2["message"] == "Second turn on same session."
        assert adapter._oar_session_key == str(opened["session_key"])

        abort_errors: list[BaseException] = []
        abort_events: list[tuple[str, dict[str, object]]] = []

        def run_third() -> None:
            try:
                adapter.start_turn(
                    "Long running turn.",
                    lambda kind, payload: abort_events.append((kind, payload)),
                )
            except BaseException as exc:  # pragma: no cover - captured for assertion
                abort_errors.append(exc)

        worker = threading.Thread(target=run_third)
        worker.start()
        time.sleep(0.15)
        adapter.interrupt_turn()
        worker.join(timeout=10.0)
        assert not worker.is_alive()
        if abort_errors:
            assert isinstance(abort_errors[0], CodexChatAgentError)
    finally:
        adapter.close_session()
        sessions = client.list_sessions()
        assert sessions["active_sessions"] == 0
        client.shutdown()
        client.close_transport()


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (("kimi", "acp"), "kimi"),
        (("/usr/local/bin/opencode", "acp"), "opencode"),
        (("agy", "acp"), "antigravity"),
        (("antigravity", "acp"), "antigravity"),
        (("qwen", "--acp"), "qwen"),
        (("devin", "acp"), "devin"),
        (("codebuddy", "acp"), "codebuddy"),
        (("qoder", "acp"), "qoder"),
        (("factory", "acp"), "factory"),
        (("droid", "acp"), "factory"),
        (("kiro-cli", "acp"), None),
        (("python3", "/tmp/custom_acp.py"), None),
    ],
)
def test_acp_runtime_promotion_resolution(
    command: tuple[str, ...],
    expected: str | None,
) -> None:
    assert chat_acp.resolve_oar_acp_runtime(command) == expected


def test_acp_adapter_oar_backed_streaming_and_close(tmp_path: Path) -> None:
    client = _scripted_client(tmp_path)
    opened = client.open_session(
        {
            "runtimeId": "scripted",
            "cwd": str(tmp_path),
            "permissionMode": "read_only",
            "scriptedTurns": [
                {"chunks": ["ACP ", "via ", "OAR!"]},
            ],
        }
    )
    adapter = chat_acp.ACPStdioAdapter(
        process=None,
        messages=queue.Queue(),
        session_id=str(opened["native_session_id"]),
        work_dir=tmp_path,
        agent_work_dir=tmp_path,
        agent_capabilities={"loadSession": True, "oar_runtime_id": "scripted"},
        _oar_client=client,
        _oar_session_key=str(opened["session_key"]),
        _oar_runtime_id="scripted",
    )
    events: list[tuple[str, dict[str, object]]] = []
    try:
        reply = adapter.start_turn(
            "Hello ACP",
            lambda kind, payload: events.append((kind, payload)),
        )
        assert reply["message"] == "ACP via OAR!"
        assert any(kind == "answer.delta" for kind, _ in events)
        assert any(
            kind == "answer.final"
            and isinstance(payload.get("response"), dict)
            and payload["response"].get("message") == "ACP via OAR!"
            for kind, payload in events
        )
    finally:
        adapter.close_session()
        assert client.list_sessions()["active_sessions"] == 0
        client.shutdown()
        client.close_transport()


def test_dsh_turn_host_adapter_runs_real_oar_session_end_to_end(tmp_path: Path, monkeypatch) -> None:
    client = _scripted_client(tmp_path)
    answer = json.dumps(
        {
            "result_kind": "wait",
            "classification": "oar_dsh_turn_verified",
            "summary": "DSH turn executed through OAR session host.",
        }
    )
    dsh_params = turn_host_adapter.build_oar_dsh_session_params(
        provider="deepseek-official",
        model="deepseek-reasoner",
        reasoning_effort="high",
        workspace=tmp_path,
        dsh_home=tmp_path / "dsh-home",
        max_tokens=2048,
        cordis=None,
        runtime_bin=None,
    )
    assert dsh_params["runtimeId"] == "dsh"
    assert dsh_params["permissionMode"] == "workspace_write"
    assert dsh_params["sessionLogUpload"] == "off"
    assert dsh_params["provider"] == "deepseek-official"

    orig_builder = turn_host_adapter.build_oar_dsh_session_params
    try:
        def _scripted_params(*args, **kwargs):
            built = dict(orig_builder(*args, **kwargs))
            built["runtimeId"] = "scripted"
            built.pop("sessionLogUpload", None)
            built["scriptedTurns"] = [{"text": answer}]
            return built

        turn_host_adapter.build_oar_dsh_session_params = _scripted_params  # type: ignore[assignment]
        opened_ids = []
        open_session = client.open_session

        def record_open(params):
            opened = open_session(params)
            opened_ids.append(opened["native_session_id"])
            return opened

        monkeypatch.setattr(client, "open_session", record_open)
        stored_ids = []
        outcome = turn_host_adapter.run_dsh_turn(
            prompt="Analyze state and emit JSON.",
            session_id="dsh-e2e-session",
            workspace=tmp_path,
            session_root=tmp_path / "dsh-home",
            provider="deepseek-official",
            model="deepseek-reasoner",
            reasoning_effort="high",
            max_tokens=2048,
            cordis=None,
            runtime_bin=None,
            request_timeout_seconds=30.0,
            oar_client=client,
            store_created_session=stored_ids.append,
        )
        assert stored_ids == opened_ids
        assert stored_ids[0] != "dsh-e2e-session"
        assert outcome["final_response"] == answer
        assert outcome["finish_reason"] == "stop"
        assert turn_host_adapter.terminal_error_reason(outcome) is None
    finally:
        turn_host_adapter.build_oar_dsh_session_params = orig_builder  # type: ignore[assignment]
        client.shutdown()
        client.close_transport()


@pytest.mark.parametrize("resume", [False, True])
def test_dsh_open_reports_missing_executable_before_session_restore(tmp_path: Path, resume: bool):
    client = _scripted_client(tmp_path)
    try:
        with pytest.raises(host_failure.BuiltInHostError) as caught:
            turn_host_adapter.run_dsh_turn(
                prompt="unused", session_id="fixture", workspace=tmp_path,
                session_root=tmp_path / "sessions", provider="deepseek-official",
                model="deepseek-reasoner", reasoning_effort="high", max_tokens=2048,
                cordis=None, runtime_bin=str(tmp_path / "missing-dsh"),
                request_timeout_seconds=5, resume_existing=resume, oar_client=client,
            )
        assert caught.value.reason == "oar_runtime_unavailable"
        assert caught.value.failure_kind == "contract_rejected"
    finally:
        client.shutdown()
        client.close_transport()


def test_oar_failure_mapping_surfaces_into_dsh_host_failure_map() -> None:
    auth_err = OarHostError("oar_auth", "expired token", failure_kind="auth_failed")
    assert classify_dsh_failure(auth_err) == "auth_failed"

    rate_err = OarHostError("oar_rate", "429 too many requests", failure_kind="rate_limited")
    assert classify_dsh_failure(rate_err) == "rate_limited"

    assert classify_dsh_failure(auth_err) in host_failure.HOST_FAILURE_KINDS
    assert classify_dsh_failure(rate_err) in host_failure.HOST_FAILURE_KINDS


def test_doctor_oar_runtime_readiness_and_markdown_rendering() -> None:
    readiness = collect_oar_runtime_readiness()
    assert readiness["schema_version"] == "loopx_oar_readiness_v0"
    assert readiness["ready"] is True
    assert readiness["engine_selected"] is True
    assert isinstance(readiness["oar_version"], str) and readiness["oar_version"]

    markdown = render_doctor_markdown(
        {
            "ok": True,
            "agent_type": "codex",
            "oar_runtime": readiness,
            "checks": [],
        }
    )
    assert "- oar_runtime: `ready=True`" in markdown
    assert f"version=`{readiness['oar_version']}`" in markdown


@pytest.mark.parametrize(
    ("returned_id", "resume", "reason"),
    [(None, False, "dsh_session_identity_missing"), ("different", True, "dsh_session_restore_failed")],
)
def test_bound_dsh_turn_rejects_unusable_open_before_prompt(tmp_path, returned_id, resume, reason):
    from unittest.mock import Mock

    client = Mock(spec=OarSessionClient)
    client.open_session.return_value = {"session_key": "opened", "native_session_id": returned_id}
    stored = []
    with pytest.raises(host_failure.BuiltInHostError, match=reason):
        turn_host_adapter.run_dsh_turn(
            prompt="Continue", session_id="selected", workspace=tmp_path, session_root=tmp_path,
            provider="deepseek-official", model="fixture-model", reasoning_effort="high",
            max_tokens=2048, cordis=None, runtime_bin=None, request_timeout_seconds=5,
            resume_existing=resume, store_created_session=stored.append, oar_client=client,
        )
    client.prompt.assert_not_called()
    client.close_session.assert_called_once_with("opened")
    assert stored == []


def test_cancelled_resume_closes_open_handle_before_dispatch(tmp_path):
    from unittest.mock import Mock

    client = Mock(spec=OarSessionClient)
    client.open_session.return_value = {"session_key": "handle", "native_session_id": "selected"}
    before_prompt = Mock()

    def confirm_resume():
        client.open_session.assert_called_once()
        raise host_failure.BuiltInHostError("dsh_session_binding_changed", failure_kind="contract_rejected")

    with pytest.raises(host_failure.BuiltInHostError, match="dsh_session_binding_changed"):
        turn_host_adapter.run_dsh_turn(
            prompt="Continue", session_id="selected", workspace=tmp_path, session_root=tmp_path,
            provider="deepseek-official", model="fixture-model", reasoning_effort="high",
            max_tokens=2048, cordis=None, runtime_bin=None, request_timeout_seconds=5,
            resume_existing=True, confirm_resume=confirm_resume, before_prompt=before_prompt, oar_client=client,
        )
    before_prompt.assert_not_called()
    client.prompt.assert_not_called()
    client.close_session.assert_called_once_with("handle")


def test_resume_without_identity_rejects_before_open(tmp_path):
    from unittest.mock import Mock

    client = Mock(spec=OarSessionClient)
    with pytest.raises(host_failure.BuiltInHostError, match="dsh_session_binding_missing"):
        turn_host_adapter.run_dsh_turn(
            prompt="Continue", session_id=None, workspace=tmp_path, session_root=tmp_path,
            provider="deepseek-official", model="fixture-model", reasoning_effort=None,
            max_tokens=None, cordis=None, runtime_bin=None, request_timeout_seconds=5,
            resume_existing=True, oar_client=client,
        )
    client.open_session.assert_not_called()
