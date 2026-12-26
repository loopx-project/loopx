"""Migration parity at the shipped host/Chat entrypoints and OAR wire boundary."""
from __future__ import annotations

from contextlib import nullcontext
import json
import queue
import sys
import threading
from types import SimpleNamespace

import pytest

from loopx.chat import acp, dsh, providers
from loopx.chat.agent import CodexChatAgentError, CodexChatTimeoutError
from loopx.cli_commands import turn_dsh_host
from loopx.control_plane.turn_driver import codex_cli, host_binding
from loopx.control_plane.turn_driver.host_failure import BuiltInHostError
from loopx.hosts.dsh import turn_host_adapter
from loopx.hosts.oar_client import OarHostError
from tests.test_dsh_goal_mode import _signed_request
from tests.test_loopx_turn_codex_cli import _request


ANSWER = json.dumps({"result_kind": "wait", "classification": "fixture_wait", "summary": "Await the next instruction."})


class ResultClient:
    def __init__(self, result):
        self.result = result
        self.opens = []
        self.closed = []
        self.aborted = []
        self.guarded_dispatch = False
        self.read_timeout = ...
        self.prompt_timeout_ms = None
        self.idle_timeout = None

    def open_session(self, params, **_kwargs):
        self.opens.append(params)
        return {"session_key": "fixture-handle", "native_session_id": "fixture-native"}

    def prompt(self, _params, **_kwargs):
        return self.result

    def prompt_stream(self, _params, *, on_event=None, timeout=None, idle_timeout=None, launch_guard=None):
        self.read_timeout = timeout
        self.idle_timeout = idle_timeout
        with launch_guard() if launch_guard is not None else nullcontext():
            self.guarded_dispatch = launch_guard is not None
            resolved = _params() if callable(_params) else _params
            self.prompt_timeout_ms = resolved.get("timeoutMs")
        if isinstance(self.result, Exception):
            raise self.result
        if on_event and self.result.get("text"):
            on_event({"sessionId": "fixture-native", "agentPath": [], "kind": "text_delta", "text": self.result["text"]})
        return self.result

    def close_session(self, key, **_kwargs):
        self.closed.append(key)

    def abort(self, key):
        self.aborted.append(key)


def test_ordinary_dsh_host_runs_single_track_on_oar_and_rejects_legacy_engine(tmp_path, monkeypatch):
    monkeypatch.delenv("LOOPX_EXECUTION_ENGINE", raising=False)
    client = ResultClient({"kind": "ended", "outcome": {"kind": "completed"}, "text": ANSWER})
    monkeypatch.setattr(turn_host_adapter, "default_oar_client", lambda: client)
    config = turn_host_adapter.DshHostConfig(workspace=tmp_path)
    result = turn_host_adapter.run_dsh_host(_signed_request(), config=config)
    assert result["result_kind"] == "wait"
    assert len(client.opens) == 1

    monkeypatch.setenv("LOOPX_EXECUTION_ENGINE", "legacy")
    monkeypatch.setattr(turn_host_adapter, "default_oar_client", lambda: pytest.fail("legacy engine must fail fast"))
    with pytest.raises(OarHostError, match="has been removed") as exc:
        turn_host_adapter.run_dsh_host(_signed_request(), config=config)
    assert exc.value.code == "oar_legacy_engine_removed"


def test_oar_dsh_session_profile_rejects_legacy_engine_and_preserves_native_binding(tmp_path, monkeypatch):
    monkeypatch.delenv("LOOPX_EXECUTION_ENGINE", raising=False)
    runtime = tmp_path / "runtime"
    lineage = {"goal_id": "fixture-goal", "agent_id": "fixture-agent", "todo_id": "todo_fixture"}
    request = {"work_contract": {}, "session": {"action": "start_new", "context_policy": {"mode": "resume"}}}
    arguments = dict(provider="deepseek-official", model="fixture-model", reasoning_effort="high", max_tokens=2048,
                     workspace=tmp_path, session_root=tmp_path / "dsh", session_id="fixture-lineage", env={})
    created = turn_dsh_host._prepare_dsh_session(runtime, None, request, lineage, arguments)
    assert created is not None and created.session_id is None
    client = ResultClient({"kind": "ended", "outcome": {"kind": "completed"}, "text": ANSWER})
    monkeypatch.setattr(turn_host_adapter, "default_oar_client", lambda: client)
    turn_host_adapter.run_dsh_turn(
        **{**arguments, "session_id": created.session_id}, prompt="First task", cordis=None,
        runtime_bin=None, request_timeout_seconds=10, store_created_session=created.store_created,
    )
    request["session"]["action"] = "resume"
    restored = turn_dsh_host._prepare_dsh_session(runtime, None, request, lineage, arguments)
    assert restored is not None and restored.session_id == "fixture-native"
    turn_host_adapter.run_dsh_turn(
        **{**arguments, "session_id": restored.session_id}, prompt="Continue", cordis=None,
        runtime_bin=None, request_timeout_seconds=10, resume_existing=True,
        confirm_resume=restored.confirm_resume,
    )
    assert client.opens[-1].get("resume") == "fixture-native"
    monkeypatch.setenv("LOOPX_EXECUTION_ENGINE", "legacy")
    with pytest.raises(OarHostError) as exc:
        turn_dsh_host._prepare_dsh_session(runtime, None, request, lineage, arguments)
    assert exc.value.code == "oar_legacy_engine_removed"


@pytest.mark.parametrize(
    ("provider_code", "reason", "kind"),
    [
        ("oar_session_not_found", "dsh_session_history_missing", "session_missing"),
        ("oar_resume_cwd_mismatch", "dsh_session_restore_failed", "contract_rejected"),
    ],
)
def test_dsh_resume_keeps_the_bound_session_when_oar_cannot_restore_it(
    tmp_path, monkeypatch, provider_code, reason, kind,
):
    monkeypatch.delenv("LOOPX_EXECUTION_ENGINE", raising=False)
    runtime = tmp_path / "runtime"
    lineage = {"goal_id": "fixture-goal", "agent_id": "fixture-agent", "todo_id": "todo_fixture"}
    request = {"work_contract": {}, "session": {"action": "start_new", "context_policy": {"mode": "resume"}}}
    arguments = dict(provider="deepseek-official", model="fixture-model", reasoning_effort="high", max_tokens=2048,
                     workspace=tmp_path, session_root=tmp_path / "dsh", session_id="fixture-lineage", env={})
    created = turn_dsh_host._prepare_dsh_session(runtime, None, request, lineage, arguments)
    created.store_created("fixture-native")
    request["session"]["action"] = "resume"
    restored = turn_dsh_host._prepare_dsh_session(runtime, None, request, lineage, arguments)
    calls = []

    def missing(params):
        calls.append(params)
        raise OarHostError(provider_code, "fixture restore unavailable")

    client = ResultClient({"kind": "ended", "outcome": {"kind": "completed"}, "text": ANSWER})
    monkeypatch.setattr(client, "open_session", missing)
    with pytest.raises(BuiltInHostError, match=reason) as failed:
        turn_host_adapter.run_dsh_turn(
            **{**arguments, "session_id": restored.session_id}, prompt="Continue", cordis=None,
            runtime_bin=None, request_timeout_seconds=10, resume_existing=True,
            confirm_resume=restored.confirm_resume, oar_client=client,
            before_prompt=lambda: pytest.fail("restore failure must stop before prompt"),
        )
    assert failed.value.failure_kind == kind
    assert len(calls) == 1 and calls[0]["resume"] == "fixture-native"
    assert turn_dsh_host._prepare_dsh_session(runtime, None, request, lineage, arguments).session_id == "fixture-native"


def test_dsh_chat_and_binding_reject_retired_legacy_engine(tmp_path, monkeypatch):
    monkeypatch.setenv("LOOPX_EXECUTION_ENGINE", "legacy")
    adapter = dsh.DshChatAdapter(objective="Status", work_dir=tmp_path, provider="deepseek-official",
                                 model="fixture-model", reasoning_effort="high")
    assert adapter.capabilities()["streaming"] is True
    assert adapter.capabilities()["interrupt"] is True
    with pytest.raises(OarHostError) as dsh_exc:
        adapter.start_turn("Status", lambda *_args: None)
    assert dsh_exc.value.code == "oar_legacy_engine_removed"
    with pytest.raises(OarHostError) as exc:
        host_binding.managed_executor_binding_from_host_args(
            ["--host", "dsh"],
            environ={"LOOPX_EXECUTION_ENGINE": "legacy", "DEEPSEEK_API_KEY": "fixture-token"},
        )
    assert exc.value.code == "oar_legacy_engine_removed"


def test_claude_chat_runs_single_track_on_oar_and_rejects_legacy_engine(tmp_path, monkeypatch):
    monkeypatch.setenv("LOOPX_EXECUTION_ENGINE", "legacy")
    binary = tmp_path / "claude"
    binary.write_text(f"#!{sys.executable}\nraise SystemExit(9)\n")
    binary.chmod(0o700)
    adapter = providers.ClaudeCodeAdapter.start(claude_bin=str(binary), work_dir=tmp_path)
    assert not hasattr(adapter, "_start_turn_legacy")
    assert not hasattr(adapter, "current_process")
    with pytest.raises(OarHostError) as exc:
        adapter.start_turn("Question", lambda *_args: None)
    assert exc.value.code == "oar_legacy_engine_removed"


INCOMPLETE = [
    {"kind": "rejected", "code": "busy"},
    {"kind": "handled", "disposition": {}},
    {"kind": "ended", "outcome": {"kind": "aborted"}},
    {"kind": "interrupted", "outcome": {"kind": "completed"}, "interrupted_by": "signal"},
]


@pytest.mark.parametrize("terminal", INCOMPLETE)
def test_dsh_host_never_accepts_partial_json_from_noncompleted_turn(tmp_path, monkeypatch, terminal):
    monkeypatch.setenv("LOOPX_EXECUTION_ENGINE", "oar")
    client = ResultClient({**terminal, "text": ANSWER})
    monkeypatch.setattr(turn_host_adapter, "default_oar_client", lambda: client)
    with pytest.raises(BuiltInHostError):
        turn_host_adapter.run_dsh_host(_signed_request(), config=turn_host_adapter.DshHostConfig(workspace=tmp_path))
    assert client.closed == ["fixture-handle"]


@pytest.mark.parametrize("adapter_kind", ["dsh", "acp", "claude"])
@pytest.mark.parametrize("terminal", INCOMPLETE)
def test_chat_never_finalizes_noncompleted_oar_output(tmp_path, adapter_kind, terminal):
    client = ResultClient({**terminal, "text": "Partial answer."})
    if adapter_kind == "dsh":
        adapter = dsh.DshChatAdapter(objective="Status", work_dir=tmp_path, provider="deepseek-official",
                                     model="fixture-model", reasoning_effort="high", oar_client=client)
    elif adapter_kind == "acp":
        adapter = acp.ACPStdioAdapter(process=None, messages=queue.Queue(), session_id="fixture-native",
                                     work_dir=tmp_path, agent_work_dir=tmp_path, agent_capabilities={},
                                     _oar_client=client, _oar_session_key="fixture-handle")
    else:
        adapter = providers.ClaudeCodeAdapter(claude_bin="fixture-claude", work_dir=tmp_path,
                                              session_id="fixture-native", oar_client=client)
    events = []
    try:
        adapter.start_turn("Status", lambda kind, _payload: events.append(kind))
    except CodexChatAgentError:
        pass
    assert "answer.final" not in events
    if adapter_kind == "dsh":
        assert adapter.history == []


@pytest.mark.parametrize("adapter_kind", ["dsh", "acp", "claude"])
def test_chat_streams_only_text_from_the_current_root_session(tmp_path, adapter_kind):
    class MixedSessionClient(ResultClient):
        def prompt_stream(self, _params, *, on_event, timeout, idle_timeout=None):
            self.read_timeout = timeout
            self.idle_timeout = idle_timeout
            for lane in [
                {"sessionId": "other", "agentPath": []},
                {"sessionId": "fixture-native", "agentPath": ["worker"]},
                {},
            ]:
                on_event({**lane, "kind": "text_delta", "text": "Unrelated output."})
            on_event({"sessionId": "fixture-native", "agentPath": [], "kind": "text_delta", "text": "Root answer."})
            return self.result

    client = MixedSessionClient({"kind": "ended", "outcome": {"kind": "completed"}, "text": "Root answer."})
    if adapter_kind == "dsh":
        adapter = dsh.DshChatAdapter(objective="Status", work_dir=tmp_path, provider="deepseek-official",
                                     model="fixture-model", reasoning_effort="high", oar_client=client)
    elif adapter_kind == "acp":
        adapter = acp.ACPStdioAdapter(process=None, messages=queue.Queue(), session_id="fixture-native",
                                     work_dir=tmp_path, agent_work_dir=tmp_path, agent_capabilities={},
                                     _oar_client=client, _oar_session_key="fixture-handle")
    else:
        adapter = providers.ClaudeCodeAdapter(claude_bin="fixture-claude", work_dir=tmp_path,
                                              session_id="fixture-native", oar_client=client)
    deltas = []
    def record_delta(kind, data):
        if kind == "answer.delta":
            deltas.append(data["text"])

    response = adapter.start_turn("Status", record_delta)
    assert response["message"] == "Root answer."
    assert "".join(deltas) == "Root answer."
    assert client.read_timeout is client.idle_timeout is None
    if adapter_kind == "claude":
        adapter = providers.ClaudeCodeAdapter.start(
            claude_bin=__file__, work_dir=tmp_path, oar_client=client,
            hard_timeout_sec=31.0, idle_timeout_sec=17.0,
        )
        adapter.start_turn("Status", record_delta)
        assert (client.read_timeout, client.idle_timeout) == (31.0, 17.0)


@pytest.mark.parametrize(("timeout", "read_timeout"), [(None, None), (0.05, 15.05), (2.0, 17.0)])
def test_dsh_oar_uses_the_configured_turn_deadline(tmp_path, monkeypatch, timeout, read_timeout):
    client = ResultClient({"kind": "ended", "outcome": {"kind": "completed"}, "text": ANSWER})
    monkeypatch.setattr(turn_host_adapter, "default_oar_client", lambda: client)
    monkeypatch.setenv("LOOPX_EXECUTION_ENGINE", "oar")
    result = turn_host_adapter.run_dsh_host(
        _signed_request(),
        config=turn_host_adapter.DshHostConfig(workspace=tmp_path, request_timeout_seconds=timeout),
    )
    assert result["result_kind"] == "wait"
    assert client.read_timeout == read_timeout
    assert client.prompt_timeout_ms == (int(timeout * 1000) if timeout is not None else None)


@pytest.mark.parametrize("terminal", INCOMPLETE)
def test_bounded_codex_never_accepts_partial_json_from_noncompleted_turn(tmp_path, terminal):
    client = ResultClient({**terminal, "text": ANSWER})
    with pytest.raises(BuiltInHostError, match="codex_cli_turn_not_completed"):
        codex_cli.run_codex_cli_host(_request(), runtime_root=tmp_path / "runtime", project=tmp_path, oar_client=client)
    assert client.guarded_dispatch is True
    assert client.closed == ["fixture-handle"]


@pytest.mark.parametrize("timeout", [None, 2.0])
def test_codex_oar_stream_respects_the_requested_turn_deadline(tmp_path, timeout):
    client = ResultClient({"kind": "ended", "outcome": {"kind": "completed"}, "text": ANSWER})
    codex_cli.run_codex_cli_host(
        _request(), runtime_root=tmp_path / "runtime", project=tmp_path,
        oar_client=client, timeout_seconds=timeout,
    )
    if timeout is None:
        assert client.read_timeout is None
        assert client.prompt_timeout_ms is None
    else:
        assert 0 < client.prompt_timeout_ms <= int(timeout * 1000)
        assert timeout < client.read_timeout <= timeout + 15.0


def test_bounded_codex_native_timeout_retains_the_recoverable_session(tmp_path):
    client = ResultClient({"kind": "interrupted", "interrupted_by": "timeout",
                           "outcome": {"kind": "aborted"}, "text": ANSWER})
    with pytest.raises(BuiltInHostError, match="codex_cli_timeout") as caught:
        codex_cli.run_codex_cli_host(_request(), runtime_root=tmp_path / "runtime", project=tmp_path, oar_client=client)
    assert caught.value.failure_kind == "executor_timeout"
    assert caught.value.recovery_kind == "resume_session"
    assert client.closed == ["fixture-handle"]


def test_dsh_oar_rejects_unsupported_cordis_instead_of_dropping_it(tmp_path, monkeypatch):
    monkeypatch.setenv("LOOPX_EXECUTION_ENGINE", "oar")
    monkeypatch.setattr(turn_host_adapter, "default_oar_client", lambda: pytest.fail("unsupported overlay launched OAR"))
    config = turn_host_adapter.DshHostConfig(workspace=tmp_path, cordis=tmp_path / "custom-patch.json")
    with pytest.raises(BuiltInHostError, match="dsh_cordis_requires_operation_module"):
        turn_host_adapter.run_dsh_host(_signed_request(), config=config)


@pytest.mark.parametrize("hard_limit", [0.5, 60])
def test_acp_timeout_reports_the_stream_deadline_without_a_second_abort(tmp_path, hard_limit):
    client = ResultClient(OarHostError("oar_idle_timeout", "OAR prompt stopped producing activity", failure_kind="executor_timeout"))
    adapter = acp.ACPStdioAdapter(process=None, messages=queue.Queue(), session_id="fixture-native",
                                 work_dir=tmp_path, agent_work_dir=tmp_path, agent_capabilities={},
                                 _oar_client=client, _oar_session_key="fixture-handle",
                                 idle_timeout_sec=0.25, hard_timeout_sec=hard_limit)
    with pytest.raises(CodexChatTimeoutError) as caught:
        adapter.start_turn("Status", lambda *_args: None)
    assert caught.value.error_code == "idle_timeout"
    assert 0 < client.read_timeout <= hard_limit
    assert 0 < client.prompt_timeout_ms <= hard_limit * 1000
    assert client.idle_timeout == 0.25
    assert client.aborted == []

    # Non-idle oar_prompt_timeout before hard_limit must not be mislabeled as idle_timeout.
    prompt_timeout_client = ResultClient(
        OarHostError("oar_prompt_timeout", "OAR prompt connection timed out", failure_kind="executor_timeout")
    )
    prompt_timeout_adapter = acp.ACPStdioAdapter(
        process=None, messages=queue.Queue(), session_id="fixture-native",
        work_dir=tmp_path, agent_work_dir=tmp_path, agent_capabilities={},
        _oar_client=prompt_timeout_client, _oar_session_key="fixture-handle",
        idle_timeout_sec=0.25, hard_timeout_sec=hard_limit,
    )
    with pytest.raises(CodexChatTimeoutError) as prompt_caught:
        prompt_timeout_adapter.start_turn("Status", lambda *_args: None)
    assert prompt_caught.value.error_code == "executor_timeout"
    assert "stopped producing activity" not in str(prompt_caught.value)
    assert prompt_timeout_client.aborted == []


def test_dsh_chat_keeps_visible_history_when_its_first_dispatch_expires(tmp_path, monkeypatch):
    from loopx.hosts import oar_deadline

    now = [100.0]
    monkeypatch.setattr(oar_deadline, "time", SimpleNamespace(monotonic=lambda: now[0]))
    sent = []

    class SlowFirstOpen(ResultClient):
        def open_session(self, params, *, timeout):
            assert 0 < timeout <= 0.05
            if not self.opens:
                now[0] += 0.5
            return super().open_session(params)

        def prompt_stream(self, params, **kwargs):
            sent.append(params()["input"])
            return self.result

    client = SlowFirstOpen({"kind": "ended", "outcome": {"kind": "completed"}, "text": "Ready."})
    adapter = dsh.DshChatAdapter(work_dir=tmp_path, objective="Remember this project.", provider="deepseek-official",
                                 model="fixture", reasoning_effort="high", timeout_sec=0.05, oar_client=client,
                                 history=[{"role": "user", "content": "Prior request."}])
    with pytest.raises(CodexChatTimeoutError) as timeout:
        adapter.start_turn("Late question", lambda *_: None)
    assert timeout.value.error_code == dsh.MANAGED_HOST_CHAT_TIMEOUT
    assert client.closed == ["fixture-handle"] and sent == []
    assert adapter.start_turn("Retry", lambda *_: None)["message"] == "Ready."
    assert len(client.opens) == 2
    assert len(sent) == 1 and "Prior request." in sent[0]


@pytest.mark.parametrize("agent", ["acp", "dsh"])
def test_chat_hard_limit_prevents_dispatch_after_a_slow_stream_connection(tmp_path, agent):
    from loopx.hosts.oar_client import OarSessionClient

    client = OarSessionClient(runtime_dir=tmp_path / "host", allow_scripted_runtime=True)
    try:
        opened = client.open_session({
            "runtimeId": "scripted", "cwd": str(tmp_path),
            "scriptedTurns": [{"text": "First native turn."}, {"text": "Second native turn."}],
        })
        native_id, key = str(opened["native_session_id"]), str(opened["session_key"])
        if agent == "acp":
            adapter = acp.ACPStdioAdapter(process=None, messages=queue.Queue(), session_id=native_id,
                                          work_dir=tmp_path, agent_work_dir=tmp_path, agent_capabilities={},
                                          _oar_client=client, _oar_session_key=key, hard_timeout_sec=0.05)
            expected_timeout = "hard_timeout"
        else:
            adapter = dsh.DshChatAdapter(work_dir=tmp_path, objective="Help", provider="deepseek-official",
                                         model="fixture", reasoning_effort="high", timeout_sec=0.05, oar_client=client)
            adapter.session_id, adapter._oar_session_key = native_id, key
            expected_timeout = dsh.MANAGED_HOST_CHAT_TIMEOUT
        # Endpoint refresh is serialized across callers. A finite hard limit
        # must also cover the wait for that shared connection.
        client._endpoint_lock.acquire()
        unlock = threading.Timer(0.45, client._endpoint_lock.release)
        unlock.start()
        try:
            with pytest.raises(CodexChatTimeoutError) as timed_out:
                adapter.start_turn("Should expire before dispatch", lambda *_: None)
            assert timed_out.value.error_code == expected_timeout
        finally:
            unlock.join()
        if agent == "acp":
            adapter.hard_timeout_sec = 2
        else:
            adapter.timeout_sec = 2
        assert adapter.start_turn("Retry", lambda *_: None)["message"] == "First native turn."
    finally:
        client.shutdown()
        client.close_transport()


def test_acp_stream_receipt_timeout_releases_the_native_turn_for_retry(tmp_path):
    from loopx.hosts.oar_client import OarSessionClient

    client = OarSessionClient(runtime_dir=tmp_path / "host", allow_scripted_runtime=True)
    try:
        opened = client.open_session({
            "runtimeId": "scripted", "cwd": str(tmp_path),
            "scriptedTurns": [{"thought": "working", "chunks": ["late"], "chunkDelayMs": 3_000},
                              {"text": "Ready for the next question."}],
        })
        key = str(opened["session_key"])
        adapter = acp.ACPStdioAdapter(process=None, messages=queue.Queue(), session_id=str(opened["native_session_id"]),
                                      work_dir=tmp_path, agent_work_dir=tmp_path, agent_capabilities={},
                                      _oar_client=client, _oar_session_key=key, idle_timeout_sec=6)

        def timeout_on_native_activity(kind, payload):
            if kind == "agent.phase" and payload["label"] == "ACP Agent 正在分析":
                raise TimeoutError("event storage timed out")

        with pytest.raises(CodexChatTimeoutError):
            adapter.start_turn("First question", timeout_on_native_activity)
        assert client.session_telemetry(key, status_only=True)["status"]["kind"] == "idle"
        assert adapter.start_turn("Next question", lambda *_args: None)["message"] == "Ready for the next question."
    finally:
        client.shutdown()
        client.close_transport()


def test_custom_acp_arguments_retain_the_exact_stdio_invocation(tmp_path, monkeypatch):
    monkeypatch.setenv("LOOPX_EXECUTION_ENGINE", "oar")
    assert not hasattr(acp.ACPStdioAdapter, "_start_via_oar")
    executable = tmp_path / "opencode"
    executable.touch()
    observed = []

    def launch(argv, **_kwargs):
        observed.append(argv)
        raise OSError("fixture stops before native process launch")

    monkeypatch.setattr(acp.subprocess, "Popen", launch)
    with pytest.raises(CodexChatAgentError):
        acp.ACPStdioAdapter.start(command=(str(executable), "acp", "--profile", "work"), work_dir=tmp_path)
    assert observed == [(str(executable), "acp", "--profile", "work")]


@pytest.mark.parametrize("hard_timeout_sec", [None, 10])
def test_acp_inactivity_timeout_resets_on_real_stream_events_and_aborts_on_silence(tmp_path, hard_timeout_sec):
    from loopx.hosts.oar_client import OarSessionClient

    client = OarSessionClient(runtime_dir=tmp_path / "oar-host", allow_scripted_runtime=True)
    opened = client.open_session({
        "runtimeId": "scripted", "cwd": str(tmp_path), "permissionMode": "read_only",
        "scriptedTurns": [
            # Total duration exceeds the idle budget, but each chunk is activity.
            {"chunks": ["one ", "two ", "three ", "four"], "chunkDelayMs": 120},
            {"delayMs": 2_000, "text": "Should never be finalized."},
        ],
    })
    adapter = acp.ACPStdioAdapter(process=None, messages=queue.Queue(), session_id=str(opened["native_session_id"]),
                                 work_dir=tmp_path, agent_work_dir=tmp_path, agent_capabilities={},
                                 _oar_client=client, _oar_session_key=str(opened["session_key"]),
                                 idle_timeout_sec=0.35, hard_timeout_sec=hard_timeout_sec)
    events = []
    try:
        reply = adapter.start_turn("Stream slowly.", lambda kind, _payload: events.append(kind))
        assert reply["message"] == "one two three four"
        assert "answer.final" in events
        events.clear()
        with pytest.raises(CodexChatTimeoutError) as caught:
            adapter.start_turn("Go silent.", lambda kind, _payload: events.append(kind))
        assert caught.value.error_code == "idle_timeout"
        assert "answer.final" not in events
    finally:
        adapter.close_session()
        client.shutdown()
        client.close_transport()


def test_dsh_chat_invalidates_released_oar_session_and_recovers_on_next_message(
    tmp_path, monkeypatch,
):
    from loopx.hosts.oar_client import OarSessionClient

    client = OarSessionClient(runtime_dir=tmp_path / "oar-dsh-recovery", allow_scripted_runtime=True)

    def scripted_open_params(**_kwargs):
        return {
            "runtimeId": "scripted",
            "cwd": str(tmp_path),
            "permissionMode": "read_only",
            "scriptedTurns": [
                {"text": "First answer."},
                {"text": "Recovered answer."},
            ],
        }

    monkeypatch.setattr(dsh, "build_oar_dsh_session_params", scripted_open_params)
    adapter = dsh.DshChatAdapter(
        objective="Status",
        work_dir=tmp_path,
        provider="deepseek-official",
        model="fixture-model",
        reasoning_effort="high",
        oar_client=client,
    )
    try:
        first = adapter.start_turn("Hello", lambda *_args: None)
        assert first["message"] == "First answer."
        assert adapter.healthcheck() is True
        opened_key = adapter._oar_session_key
        assert opened_key is not None

        # Simulate the OAR host releasing the session independently.
        client.close_session(opened_key)

        # The failed turn surfaces the error and marks the adapter unhealthy so
        # Chat evicts/rebinds instead of reusing the missing handle forever.
        with pytest.raises(CodexChatAgentError):
            adapter.start_turn("Second message", lambda *_args: None)
        assert adapter.healthcheck() is False
        assert adapter._oar_session_key is None

        # A subsequent user message reopens a fresh session and recovers cleanly.
        recovered = adapter.start_turn("Retry message", lambda *_args: None)
        assert recovered["message"] == "First answer."
        assert adapter.healthcheck() is True
        assert adapter._oar_session_key is not None and adapter._oar_session_key != opened_key
    finally:
        adapter.close_session()
        client.shutdown()
        client.close_transport()


def test_dsh_chat_keeps_session_healthy_on_transient_errors(tmp_path):
    class TransientErrorClient(ResultClient):
        def prompt_stream(self, _params, *, on_event, timeout):
            del on_event, timeout
            raise OarHostError("rate_limited", "temporary 429", failure_kind="rate_limited")

    client = TransientErrorClient({"kind": "ended", "outcome": {"kind": "completed"}, "text": "unused"})
    adapter = dsh.DshChatAdapter(
        objective="Status",
        work_dir=tmp_path,
        provider="deepseek-official",
        model="fixture-model",
        reasoning_effort="high",
        oar_client=client,
    )
    with pytest.raises(CodexChatAgentError):
        adapter.start_turn("Status", lambda *_args: None)
    assert adapter.healthcheck() is True
    assert adapter._oar_session_key == "fixture-handle"


def test_oar_codex_timeout_preserves_native_session_sha256_and_blocks_replaced_binding(tmp_path):
    from loopx.control_plane.turn_driver.session_recovery import (
        assess_failed_turn_retry_request,
        build_host_recovery_record,
        native_session_digest,
    )

    class TimeoutClient(ResultClient):
        def open_session(self, _params, *, timeout=None):
            return {"session_key": "sk-timeout", "native_session_id": "native-codex-123"}

        def prompt_stream(self, params, *, on_event=None, timeout=None, launch_guard=None):
            del on_event, timeout, launch_guard
            if callable(params):
                params()
            raise OarHostError("oar_prompt_timeout", "timed out", failure_kind="executor_timeout")

    req = _request()
    with pytest.raises(BuiltInHostError) as exc_info:
        codex_cli.run_codex_cli_host(
            req,
            runtime_root=tmp_path / "runtime",
            project=tmp_path,
            timeout_seconds=1.0,
            oar_client=TimeoutClient({}),
            oar_runtime_id="scripted",
        )
    err = exc_info.value
    assert err.failure_kind == "executor_timeout"
    assert err.recovery_kind == "resume_session"
    assert err.native_session_sha256 == native_session_digest("native-codex-123")

    journal = {
        "receipt": {"failed_phase": "host_execute"},
        "host_recovery": build_host_recovery_record(
            err.recovery_kind,
            native_session_sha256=err.native_session_sha256,
        ),
    }
    _, check, rejection = assess_failed_turn_retry_request(
        req,
        journal,
        session_binding_resolver=lambda _env: {
            "schema_version": "loopx_turn_session_binding_v0",
            "goal_id": req["turn_envelope"]["goal_id"],
            "agent_id": req["turn_envelope"]["agent_id"],
            "todo_id": req["turn_envelope"]["action"]["selected_todo"]["todo_id"],
            "native_session_sha256": native_session_digest("replaced-other-session"),
        },
    )
    assert rejection is not None
    assert check is not None
    assert check["reason"] == "session_binding_identity_mismatch"


@pytest.mark.parametrize("failure", [
    OarHostError("oar_prompt_timeout", "deadline"),
    {"kind": "ended", "outcome": {"kind": "failed"},
     "loopx_failure": {"session_invalidated": True, "failure_kind": "session_missing"}},
])
def test_failed_fresh_oar_epoch_never_discards_or_publishes_a_resume_handle(tmp_path, failure):
    from tests.test_loopx_turn_codex_cli import _session_files

    req = _request()
    root = tmp_path / "runtime"
    success = ResultClient({"kind": "ended", "outcome": {"kind": "completed"}, "text": ANSWER})
    codex_cli.run_codex_cli_host(req, runtime_root=root, project=tmp_path, oar_client=success)
    binding, = _session_files(root)
    previous = binding.read_bytes()
    req["session"]["context_policy"] = {"mode": "fresh"}
    req["epoch_prefetch"] = {"operator": "EpochReset"}
    with pytest.raises(BuiltInHostError) as failed:
        codex_cli.run_codex_cli_host(req, runtime_root=root, project=tmp_path, oar_client=ResultClient(failure))
    assert failed.value.native_session_sha256 is None
    assert binding.read_bytes() == previous


def test_oar_codex_defers_finalize_request_until_prompt_send_and_reports_usage(tmp_path):
    events: list[str] = []
    sent_inputs: list[str] = []
    observed_usage: list[dict[str, object]] = []

    class RecordingClient(ResultClient):
        def open_session(self, _params, *, timeout=None):
            events.append("open_session")
            return {"session_key": "sk-usage", "native_session_id": "native-usage-1"}

        def prompt_stream(self, params, *, on_event=None, timeout=None, launch_guard=None):
            del on_event, timeout
            if launch_guard is not None:
                with launch_guard():
                    resolved = params() if callable(params) else params
            else:
                resolved = params() if callable(params) else params
            events.append("prompt_stream")
            sent_inputs.append(str(resolved.get("input") or ""))
            return {
                "kind": "ended",
                "outcome": {"kind": "completed"},
                "text": ANSWER,
                "model": "gpt-5.4",
                "usage": {"input": 1202, "output": 62, "cacheRead": 100},
            }

    def finalize(req):
        events.append("finalize_request")
        updated = dict(req)
        updated["detail_ref"] = {
            **dict(req.get("detail_ref") or {}),
            "fresh_context_marker": "revalidated-after-open",
        }
        return updated

    codex_cli.run_codex_cli_host(
        _request(),
        runtime_root=tmp_path / "runtime",
        project=tmp_path,
        model="gpt-5.4",
        oar_client=RecordingClient({}),
        oar_runtime_id="scripted",
        finalize_request=finalize,
        on_usage_observed=lambda payload: observed_usage.append(dict(payload)),
    )
    assert events == ["open_session", "finalize_request", "prompt_stream"]
    assert len(sent_inputs) == 1
    assert observed_usage == [
        {
            "input_tokens": 1202,
            "output_tokens": 62,
            "cache_tokens": 100,
            "model": "gpt-5.4",
        }
    ]


def test_claude_chat_recovers_after_oar_session_not_found_and_marks_unhealthy_on_loss(tmp_path):
    from loopx.chat.providers import ClaudeCodeAdapter

    opened_calls: list[dict[str, object]] = []
    prompt_calls = 0

    class RecoveringClaudeClient:
        def open_session(self, params):
            opened_calls.append(dict(params))
            idx = len(opened_calls)
            return {
                "session_key": f"claude-sk-{idx}",
                "native_session_id": params.get("resume") or "claude-native-1",
            }

        def prompt_stream(self, params, *, on_event=None, timeout=None):
            nonlocal prompt_calls
            del on_event, timeout
            prompt_calls += 1
            if prompt_calls == 2:
                raise OarHostError("oar_session_not_found", "session gone")
            return {
                "kind": "ended",
                "outcome": {"kind": "completed"},
                "native_session_id": "claude-native-1",
                "text": f"reply-{prompt_calls}",
            }

        def abort(self, _key):
            return {}

        def close_session(self, _key, *, existing_host_only=False):
            return {}

    fake_bin = tmp_path / "claude"
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    adapter = ClaudeCodeAdapter.start(
        claude_bin=str(fake_bin),
        work_dir=tmp_path,
        oar_client=RecoveringClaudeClient(),
    )
    first = adapter.start_turn("Turn 1", lambda *_args: None)
    assert first["message"] == "reply-1"
    assert adapter.session_id == "claude-native-1"
    assert adapter.healthcheck() is True

    # Turn 2 hits oar_session_not_found, clears stale key, reopens with resume=claude-native-1, and succeeds.
    second = adapter.start_turn("Turn 2", lambda *_args: None)
    assert second["message"] == "reply-3"
    assert len(opened_calls) == 2
    assert opened_calls[1].get("resume") == "claude-native-1"
    assert adapter.healthcheck() is True

    # If the daemon stays broken and cannot reopen, adapter clears key, marks unhealthy, and does not blame login.
    class DeadClient(RecoveringClaudeClient):
        def open_session(self, _params):
            raise OarHostError("transport_lost", "daemon exited", failure_kind="transport_lost")

        def prompt_stream(self, _params, *, on_event=None, timeout=None):
            del on_event, timeout
            raise OarHostError("oar_session_not_found", "session gone")

    adapter.oar_client = DeadClient()
    with pytest.raises(CodexChatAgentError) as exc_info:
        adapter.start_turn("Turn 3", lambda *_args: None)
    assert "Sign in to Claude Code" not in str(exc_info.value)
    assert adapter._oar_session_key is None
    assert adapter.healthcheck() is False


def test_dsh_chat_does_not_duplicate_history_on_reused_oar_session(tmp_path):
    sent_prompts: list[str] = []

    class CapturingDshClient(ResultClient):
        def open_session(self, _params, *, timeout=None):
            return {"session_key": "dsh-sk-1", "native_session_id": "dsh-native-1"}

        def prompt_stream(self, params, *, on_event=None, timeout=None):
            del on_event, timeout
            sent_prompts.append(str(params().get("input") or ""))
            return {
                "kind": "ended",
                "outcome": {"kind": "completed"},
                "text": f"ans-{len(sent_prompts)}",
            }

    adapter = dsh.DshChatAdapter(
        objective="Be helpful",
        work_dir=tmp_path,
        provider="deepseek-official",
        model="fixture-model",
        reasoning_effort="high",
        history=[{"role": "user", "content": "Prior question"}, {"role": "assistant", "content": "Prior answer"}],
        oar_client=CapturingDshClient({}),
    )
    adapter.start_turn("First turn", lambda *_args: None)
    adapter.history.append({"role": "user", "content": "First turn"})
    adapter.history.append({"role": "assistant", "content": "ans-1"})
    adapter.start_turn("Second turn", lambda *_args: None)

    assert len(sent_prompts) == 2
    assert "Previous visible Chat messages:" in sent_prompts[0]
    assert "Prior question" in sent_prompts[0]
    assert "Previous visible Chat messages:" not in sent_prompts[1]
    assert "Prior question" not in sent_prompts[1]
    assert "Second turn" in sent_prompts[1]


def test_builtin_oar_chat_endpoints_do_not_falsely_claim_read_only(monkeypatch):
    from loopx.chat.endpoint_catalog import oar_chat_endpoints

    monkeypatch.setattr("loopx.chat.endpoint_catalog.shutil.which", lambda name: f"/usr/bin/{name}")
    rows = oar_chat_endpoints(include_unavailable=True)
    by_id = {row["agent_id"]: row for row in rows}
    for agent_id in ("qwen", "grok", "kimi", "opencode"):
        assert by_id[agent_id]["trust_scope"] == "unrestricted_native"
        assert by_id[agent_id]["read_only_enforced"] is False


@pytest.mark.parametrize(("code", "emitted_tool"), [
    ("transport_lost", False),
    ("transport_lost", True),
    ("oar_session_not_found", True),
])
def test_claude_chat_does_not_replay_a_possibly_dispatched_prompt(tmp_path, code, emitted_tool):
    from loopx.chat.providers import ClaudeCodeAdapter

    class DisconnectedClient(ResultClient):
        prompts = 0

        def prompt_stream(self, _params, *, on_event, timeout):
            self.prompts += 1
            if emitted_tool:
                on_event({"kind": "tool_call_started", "sessionId": "fixture-native", "agentPath": [], "tool": "write"})
            raise OarHostError(code, "connection lost", failure_kind="transport_lost" if code == "transport_lost" else None)

    client = DisconnectedClient(None)
    executable = tmp_path / "claude"
    executable.write_text("#!/bin/sh\n", encoding="utf-8")
    adapter = ClaudeCodeAdapter.start(claude_bin=str(executable), work_dir=tmp_path, oar_client=client)
    with pytest.raises(CodexChatAgentError):
        adapter.start_turn("Change the file", lambda *_: None)
    assert client.prompts == 1
    assert len(client.opens) == 1
    assert not adapter.healthcheck()


def test_expired_codex_probe_neither_launches_legacy_nor_caches_a_negative_result(tmp_path, monkeypatch):
    from loopx.hosts import oar_deadline

    executable = tmp_path / "codex"
    executable.write_text("fixture native executable")
    now = [100.0]
    monkeypatch.setattr(oar_deadline, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setenv("LOOPX_EXECUTION_ENGINE", "oar")

    def slow_probe(*args, timeout, **kwargs):
        assert timeout == pytest.approx(0.05)
        now[0] += 1
        return {"available": False}

    monkeypatch.setattr(codex_cli, "default_oar_client", lambda: SimpleNamespace(probe_runtime=slow_probe))
    with pytest.raises(BuiltInHostError) as failed:
        codex_cli.run_codex_cli_host(_request(), runtime_root=tmp_path / "runtime", project=tmp_path,
                                     codex_bin=str(executable), timeout_seconds=0.05)
    assert failed.value.failure_kind == "executor_timeout"
    assert (str(executable), executable.stat().st_mtime_ns) not in codex_cli._OAR_CODEX_BINARY_CACHE


def test_bounded_codex_does_not_dispatch_after_open_consumes_its_deadline(tmp_path, monkeypatch):
    from loopx.hosts import oar_deadline

    now = [100.0]
    monkeypatch.setattr(oar_deadline, "time", SimpleNamespace(monotonic=lambda: now[0]))

    class SlowOpen(ResultClient):
        def open_session(self, params, **kwargs):
            # The handshake won the race to acknowledge, but its receipt reached
            # the caller after the Turn budget. It must still release the handle.
            now[0] += 1.4
            return super().open_session(params, **kwargs)

        def prompt_stream(self, *args, **kwargs):
            pytest.fail("prompt dispatched after the execution deadline")

    client = SlowOpen({})
    with pytest.raises(BuiltInHostError) as exc:
        codex_cli.run_codex_cli_host(_request(), runtime_root=tmp_path / "runtime",
                                     project=tmp_path, timeout_seconds=1.0, oar_client=client)
    assert exc.value.failure_kind == "executor_timeout"
    assert client.closed == ["fixture-handle"]


def test_codex_chat_enforces_subsecond_deadline_on_native_stream(tmp_path):
    from loopx.hosts.oar_client import OarSessionClient
    from loopx.chat.agent import CodexChatAgentSession

    client = OarSessionClient(runtime_dir=tmp_path / "host", allow_scripted_runtime=True)
    session = CodexChatAgentSession.start(
        codex_bin="codex", work_dir=tmp_path, goal_id="bounded-chat", objective="Respect deadline",
        hard_timeout_sec=0.05, oar_client=client, oar_runtime_id="scripted",
        oar_scripted_turns=[{"delayMs": 450, "text": "after deadline"}],
    )
    events = []
    try:
        with pytest.raises(CodexChatTimeoutError) as exc:
            session.send("Brief turn", on_event=lambda kind, payload: events.append(kind))
        assert exc.value.error_code == "hard_timeout"
        assert "answer.final" not in events
    finally:
        session.close()
        client.shutdown()
        client.close_transport()
